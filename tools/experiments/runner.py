"""F11 · B1 自有教学实验 CLI 运行器（默认关闭，仅本地使用）。

用法（在仓库根目录）::

    .venv\\Scripts\\python.exe tools\\experiments\\runner.py [选项]

隔离约束（G0 / B1）：
- 不被应用 / Web 导入，不接收 Web 上传代码；
- 不自动运行采集仓库，只作用于 ``examples/`` 自有教学样例；
- 子进程环境剔除 ``GITHUB_TOKEN`` / ``GH_TOKEN`` 等令牌变量，禁用代理、
  阻断套接字，不导入 Django，不写主库、不改 ``var/snapshots``；
- 只写显式 ``--output`` 目录（默认 ``var/extensions/F11-lab/``）。

未安装实验依赖时：打印清晰错误与安装命令，退出码 2，不崩溃。
"""
from __future__ import annotations

import argparse
import json
import os
import platform
import socket
import subprocess
import sys
import time
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Sequence

RUNNER_PATH = Path(__file__).resolve()
REPO_ROOT = RUNNER_PATH.parents[2]
if __package__ in (None, ""):  # 作为脚本直接运行时补齐包路径
    sys.path.insert(0, str(REPO_ROOT))
    from tools.experiments.properties import (  # type: ignore[no-redef]
        PROPERTIES, CheckResult, PropertySpec, get_property, missing_dependencies)
    from tools.experiments import replay as replay_module  # type: ignore[no-redef]
else:
    from .properties import (
        PROPERTIES, CheckResult, PropertySpec, get_property, missing_dependencies)
    from . import replay as replay_module

DEFAULT_OUTPUT = REPO_ROOT / "var" / "extensions" / "F11-lab"

DEFAULT_SEEDS = (1, 2, 3)
DEFAULT_MAX_EXAMPLES = 300
DEFAULT_TIME_BUDGET = 60.0
INSTALL_HINT = (
    "缺少实验独立依赖，请先在仓库根目录执行："
    "`.venv\\Scripts\\python.exe -m pip install -r requirements-lab.txt`"
)

#: 环境中必须剔除的令牌 / 凭据变量名（大小写不敏感）
STRIP_ENV_KEYS = {
    "GITHUB_TOKEN", "GH_TOKEN", "GIT_TOKEN", "GITHUB_ACCESS_TOKEN",
    "ACCESS_TOKEN", "NETRC", "GIT_ASKPASS",
}
PROXY_ENV_KEYS = ("HTTP_PROXY", "HTTPS_PROXY", "http_proxy", "https_proxy",
                  "ALL_PROXY", "all_proxy")


# ----------------------------------------------------------------------
# 数据记录
# ----------------------------------------------------------------------
@dataclass
class RunRecord:
    property_id: str
    title: str
    version: str
    seed: int
    scenario: str
    status: str
    examples: int
    elapsed_seconds: float
    stop_reason: str
    counterexample: Any = None
    expected: Any = None
    actual: Any = None
    message: str = ""
    replay_command: str = ""
    minimal_input_file: str = ""

    def to_dict(self) -> dict[str, Any]:
        return {
            "property_id": self.property_id,
            "title": self.title,
            "version": self.version,
            "seed": self.seed,
            "scenario": self.scenario,
            "status": self.status,
            "examples": self.examples,
            "elapsed_seconds": round(self.elapsed_seconds, 6),
            "stop_reason": self.stop_reason,
            "counterexample": _jsonable(self.counterexample),
            "expected": _jsonable(self.expected),
            "actual": _jsonable(self.actual),
            "message": self.message,
            "replay_command": self.replay_command,
            "minimal_input_file": self.minimal_input_file,
        }


def _jsonable(value: Any) -> Any:
    if isinstance(value, tuple):
        return [_jsonable(v) for v in value]
    if isinstance(value, list):
        return [_jsonable(v) for v in value]
    if isinstance(value, dict):
        return {str(k): _jsonable(v) for k, v in value.items()}
    return value


# ----------------------------------------------------------------------
# 隔离环境
# ----------------------------------------------------------------------
def sanitized_env() -> dict[str, str]:
    """返回剔除令牌、禁用代理的子进程环境（不继承 Django 配置）。"""
    env = os.environ.copy()
    for key in list(env):
        if key.upper() in STRIP_ENV_KEYS:
            env.pop(key)
    for key in PROXY_ENV_KEYS:
        env[key] = ""
    env["NO_PROXY"] = "*"
    env["PYTHONDONTWRITEBYTECODE"] = "1"
    env.pop("DJANGO_SETTINGS_MODULE", None)
    return env


def _block_network() -> None:
    """在工作进程内阻断任何套接字连接（实验为纯本地计算）。"""
    def _blocked(*_args: Any, **_kwargs: Any) -> None:
        raise RuntimeError("F11 实验环境已禁用网络")

    socket.socket = _blocked  # type: ignore[assignment]


# ----------------------------------------------------------------------
# 单次性质运行
# ----------------------------------------------------------------------
class _StopBudget(Exception):
    """时间预算耗尽（探针内抛出）。"""


def _run_property_hypothesis(spec: PropertySpec, version: str, seed: int,
                             max_examples: int, time_budget: float,
                             scenario: str = "counterexample") -> RunRecord:
    """用 Hypothesis 跑一条性质；固定种子、禁用数据库、可复现。"""
    from hypothesis import Phase, given, settings, seed as hypothesis_seed

    module = spec.load_module(version)
    state: dict[str, Any] = {"count": 0, "violation": None,
                             "unexpected": None, "budget": False}
    strategy = spec.make_strategy()
    t0 = time.monotonic()

    @given(strategy)
    @settings(max_examples=max_examples, deadline=None, database=None,
              phases=[Phase.explicit, Phase.reuse, Phase.generate, Phase.shrink])
    @hypothesis_seed(seed)
    def probe(value: Any) -> None:
        state["count"] += 1
        if time.monotonic() - t0 > time_budget:
            state["budget"] = True
            raise _StopBudget()
        result = spec.check(module, value)
        if result.status == "VIOLATION":
            state["violation"] = result
            raise AssertionError(result.message)
        if result.status == "UNEXPECTED_EXCEPTION":
            state["unexpected"] = result
            raise RuntimeError(result.message)

    try:
        probe()
    except (AssertionError, RuntimeError, _StopBudget):
        pass
    elapsed = time.monotonic() - t0

    violation: CheckResult | None = state["violation"]
    unexpected: CheckResult | None = state["unexpected"]
    if violation is not None:
        status, stop_reason = "FAIL_VIOLATION", "VIOLATION_FOUND"
        counterexample = violation.input_value
        expected, actual, message = violation.expected, violation.actual, violation.message
    elif unexpected is not None:
        status, stop_reason = "UNEXPECTED_ERROR", "UNEXPECTED_EXCEPTION"
        counterexample = unexpected.input_value
        expected, actual, message = unexpected.expected, unexpected.actual, unexpected.message
    elif state["budget"]:
        status, stop_reason = "BUDGET_EXHAUSTED", "TIME_BUDGET_EXHAUSTED"
        counterexample = None
        expected = actual = None
        message = "时间预算耗尽，未发现性质违反"
    elif scenario == "budget":
        status, stop_reason = "BUDGET_EXHAUSTED", "MAX_EXAMPLES_EXHAUSTED"
        counterexample = None
        expected = actual = None
        message = "样本数预算耗尽，未发现性质违反"
    else:
        status, stop_reason = "PASS_ZERO_DISCOVERY", "COMPLETED_ZERO_DISCOVERY"
        counterexample = None
        expected = actual = None
        message = "预算内未发现反例"

    return RunRecord(
        property_id=spec.property_id, title=spec.title, version=version,
        seed=seed, scenario=scenario, status=status, examples=state["count"],
        elapsed_seconds=elapsed, stop_reason=stop_reason,
        counterexample=counterexample, expected=expected, actual=actual,
        message=message)


def _run_expected_error(spec: PropertySpec, version: str) -> RunRecord:
    """文档化非法输入场景：必须抛出文档化 ValueError。"""
    module = spec.load_module(version)
    results: list[CheckResult] = [spec.check(module, v) for v in spec.invalid_inputs]
    ok = all(r.status == "EXPECTED_EXCEPTION" for r in results)
    status = "EXPECTED_ERROR" if ok else "UNEXPECTED_ERROR"
    detail = results[0] if results else None
    return RunRecord(
        property_id=spec.property_id, title=spec.title, version=version,
        seed=DEFAULT_SEEDS[0], scenario="expected_error", status=status,
        examples=len(results), elapsed_seconds=0.0,
        stop_reason="EXPECTED_EXCEPTION" if ok else "UNEXPECTED_EXCEPTION",
        counterexample=_jsonable([r.input_value for r in results]),
        expected=(detail.expected if detail else None),
        actual=(detail.actual if detail else None),
        message=(detail.message if detail else "无文档化非法输入"))


# ----------------------------------------------------------------------
# 产物写入
# ----------------------------------------------------------------------
def _write_json_input(output_dir: Path, subdir: str, fname: str,
                      value: Any) -> str:
    sub = output_dir / subdir
    sub.mkdir(parents=True, exist_ok=True)
    path = sub / fname
    path.write_text(
        json.dumps(_jsonable(value), ensure_ascii=False, indent=2),
        encoding="utf-8")
    return str(path.relative_to(output_dir))


def _replay_command(record: RunRecord, output_dir: Path) -> str:
    if not record.minimal_input_file:
        return ""
    return replay_module.cli_command(
        record.property_id, record.version,
        replay_module.display_input(output_dir, record.minimal_input_file))


def build_experiment_payload(records: list[RunRecord], args: argparse.Namespace,
                             started_at: datetime, finished_at: datetime) -> dict[str, Any]:
    summary: dict[str, int] = {}
    for rec in records:
        summary[rec.status] = summary.get(rec.status, 0) + 1
    try:
        import hypothesis
        import coverage
        hypothesis_version = hypothesis.__version__
        coverage_version = coverage.__version__
    except ImportError:
        hypothesis_version = coverage_version = "未安装"

    return {
        "experiment_id": "F11-lab",
        "title": "F11 B1 自有教学模糊实验",
        "data_source": "tools/experiments/examples/ 自有教学样例；非上游仓库、"
                       "非 HTTPX 实际运行轨迹，不代表任何真实项目执行记录",
        "tool_versions": {
            "python": platform.python_version(),
            "hypothesis": hypothesis_version,
            "coverage": coverage_version,
        },
        "environment": {
            "platform": platform.platform(),
            "isolation": {
                "tokens_stripped": True,
                "proxy_disabled": True,
                "socket_blocked": True,
                "django_import": False,
                "database_writes": False,
                "writes_scope": "仅 --output 目录，不触碰 var/snapshots、主库与既有产物",
            },
        },
        "command": [".venv\\Scripts\\python.exe", *sys.argv[1:]],
        "started_at": started_at.isoformat(),
        "finished_at": finished_at.isoformat(),
        "budget": {
            "seeds": list(args.seeds),
            "max_examples": args.max_examples,
            "time_budget_seconds": args.time_budget,
            "early_stop_rule": "达到 max_examples 或时间预算先到为准；"
                               "发现违反即停止并收缩到最小反例",
        },
        "properties": [
            {
                "property_id": spec.property_id,
                "title": spec.title,
                "domain": spec.domain,
                "expectation": spec.expectation,
                "description": spec.description,
                "correctness_basis": spec.correctness_basis,
                "docstring_ref": spec.docstring_ref,
                "allowed_functions": list(spec.allowed_functions),
                "invalid_inputs": [_jsonable(v) for v in spec.invalid_inputs],
                "note": spec.note,
            }
            for spec in PROPERTIES
        ],
        "runs": [rec.to_dict() for rec in records],
        "summary": summary,
        "limits": [
            "样例为自造教学代码，结论不外推到真实仓库。",
            "时间预算在探针内逐例检查；Hypothesis 引擎单次生成过程不可被外部中断。",
            "未采集局部变量、用户正文或绝对路径；产物中路径均为相对路径/模块限定名。",
        ],
    }


def write_products(output_dir: Path, records: list[RunRecord],
                    args: argparse.Namespace,
                    started_at: datetime, finished_at: datetime) -> None:
    output_dir.mkdir(parents=True, exist_ok=True)
    for rec in records:
        if rec.status == "FAIL_VIOLATION":
            rec.minimal_input_file = _write_json_input(
                output_dir, "minimal_inputs",
                f"{rec.property_id}__{rec.version}__seed{rec.seed}.json",
                rec.counterexample)
        elif rec.scenario == "expected_error":
            rec.minimal_input_file = _write_json_input(
                output_dir, "invalid_inputs",
                f"{rec.property_id}__{rec.version}.json", rec.counterexample)
        rec.replay_command = _replay_command(rec, output_dir)

    payload = build_experiment_payload(records, args, started_at, finished_at)
    (output_dir / "experiment.json").write_text(
        json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")

    with (output_dir / "cases.jsonl").open("w", encoding="utf-8") as fh:
        for rec in records:
            fh.write(json.dumps(rec.to_dict(), ensure_ascii=False) + "\n")

    # 一键重放复核：缺陷版必须复现违反，修正版必须通过；结果落 replay_verification.json
    verification = replay_module.write_verification(output_dir, records, run_cli=True)

    replay_lines: list[str] = []
    for case in verification["cases"]:
        replay_lines.append(
            f"# {case['property_id']} / buggy / seed {case['seed']}"
            "（缺陷版复核：应复现同一违反，退出码 0）")
        replay_lines.append(case["replay_command_buggy"])
        replay_lines.append(
            f"# {case['property_id']} / fixed / seed {case['seed']}"
            "（修正版复核：应通过无违反，退出码 3）")
        replay_lines.append(case["replay_command_fixed"])
    (output_dir / "replay_commands.txt").write_text(
        "\n".join(replay_lines) + ("\n" if replay_lines else ""), encoding="utf-8")


# ----------------------------------------------------------------------
# 计划编排
# ----------------------------------------------------------------------
def plan_records(args: argparse.Namespace) -> list[RunRecord]:
    records: list[RunRecord] = []
    specs = [get_property(p) for p in args.properties] if args.properties else list(PROPERTIES)
    for spec in specs:
        # 缺陷版：3 个固定种子，期望发现反例
        for seed in args.seeds:
            records.append(_run_property_hypothesis(
                spec, "buggy", seed, args.max_examples, args.time_budget,
                scenario="counterexample"))
        # 修正版：3 个固定种子，期望零发现
        for seed in args.seeds:
            records.append(_run_property_hypothesis(
                spec, "fixed", seed, args.max_examples, args.time_budget,
                scenario="zero_discovery"))
        # 文档化非法输入场景（缺陷版与修正版行为应一致）
        records.append(_run_expected_error(spec, "buggy"))
        records.append(_run_expected_error(spec, "fixed"))
        # 预算耗尽场景：小预算跑修正版，预算内不违反 → BUDGET_EXHAUSTED
        records.append(_run_property_hypothesis(
            spec, "fixed", args.seeds[0], args.budget_examples,
            args.budget_time, scenario="budget"))
    return records


def _worker(config_path: Path) -> int:
    """子进程入口：读取配置、执行实验、写产物。"""
    _block_network()
    config = json.loads(config_path.read_text(encoding="utf-8"))
    output_dir = Path(config["output"])
    if not output_dir.is_absolute():
        output_dir = REPO_ROOT / output_dir
    args = argparse.Namespace(**config["args"])
    started_at = datetime.now(timezone.utc)
    records = plan_records(args)
    finished_at = datetime.now(timezone.utc)
    write_products(output_dir, records, args, started_at, finished_at)

    with (output_dir / "worker.log").open("w", encoding="utf-8") as fh:
        for rec in records:
            fh.write(json.dumps(rec.to_dict(), ensure_ascii=False) + "\n")
    return 0


# ----------------------------------------------------------------------
# 回放
# ----------------------------------------------------------------------
def replay(property_id: str, version: str, input_json: Path) -> int:
    """用记录的最小输入重放，复现同一反例。退出码：0 复现违反，3 未复现。"""
    spec = get_property(property_id)
    module = spec.load_module(version)
    value = json.loads(input_json.read_text(encoding="utf-8"))
    result = spec.check(module, value)
    print(json.dumps({
        "property_id": property_id, "version": version,
        "input": _jsonable(value), "status": result.status,
        "expected": _jsonable(result.expected),
        "actual": _jsonable(result.actual), "message": result.message,
    }, ensure_ascii=False, indent=2))
    return 0 if result.status == "VIOLATION" else 3


# ----------------------------------------------------------------------
# CLI
# ----------------------------------------------------------------------
def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="F11 自有教学实验运行器（本地 CLI）")
    parser.add_argument("--output", default=str(DEFAULT_OUTPUT),
                        help="产物目录（默认 var/extensions/F11-lab/）")
    parser.add_argument("--seeds", type=int, nargs="+", default=list(DEFAULT_SEEDS))
    parser.add_argument("--max-examples", type=int, default=DEFAULT_MAX_EXAMPLES)
    parser.add_argument("--time-budget", type=float, default=DEFAULT_TIME_BUDGET)
    parser.add_argument("--budget-examples", type=int, default=5,
                        help="预算耗尽场景的 max_examples")
    parser.add_argument("--budget-time", type=float, default=1.0,
                        help="预算耗尽场景的时间预算（秒）")
    parser.add_argument("--properties", nargs="+", default=None,
                        help="限定性质 id（默认全部）")
    parser.add_argument("--worker", action="store_true", help=argparse.SUPPRESS)
    parser.add_argument("--config", default=None, help=argparse.SUPPRESS)
    parser.add_argument("--replay", metavar="PROPERTY_ID", default=None)
    parser.add_argument("--version", default=None)
    parser.add_argument("--input-json", default=None)
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)

    if args.replay:
        if not args.version or not args.input_json:
            parser.error("--replay 需要同时提供 --version 与 --input-json")
        return replay(args.replay, args.version, Path(args.input_json))

    if args.worker:
        return _worker(Path(args.config))

    missing = missing_dependencies()
    if missing:
        print(f"[F11] 缺少实验依赖：{', '.join(missing)}", file=sys.stderr)
        print(INSTALL_HINT, file=sys.stderr)
        return 2

    output_dir = Path(args.output)
    output_dir.mkdir(parents=True, exist_ok=True)
    try:
        out_rel = str(output_dir.relative_to(REPO_ROOT))
    except ValueError:
        out_rel = str(output_dir)
    config = {
        "output": out_rel,
        "args": vars(args),
    }
    config_path = output_dir / "worker-config.json"
    config_path.write_text(json.dumps(config, ensure_ascii=False, indent=2),
                           encoding="utf-8")

    env = sanitized_env()
    proc = subprocess.run(
        [sys.executable, "-m", "tools.experiments.runner", "--worker",
         "--config", str(config_path)],
        env=env, capture_output=True, text=True, cwd=str(REPO_ROOT))
    if proc.stdout:
        print(proc.stdout)
    if proc.stderr:
        print(proc.stderr, file=sys.stderr)
    return proc.returncode


if __name__ == "__main__":
    raise SystemExit(main())
