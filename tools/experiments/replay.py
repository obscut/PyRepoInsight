"""F11 · B2 最小反例一键重放与复核（跨平台 CLI，本地离线）。

复核口径（对应审查要求「最小反例一键重放实测」）：
- 每条缺陷版最小反例，先在 ``buggy`` 版本重放，必须复现同一 ``VIOLATION``；
- 同一输入再在 ``fixed`` 版本重放，必须为 ``OK``（修正版无违反）；
- 一键命令以模块调用形式给出，仓库根目录下可直接复制运行（Windows PowerShell /
  POSIX shell 均可）；同时实际执行 CLI 子进程，把退出码与输出记入证据；
- 子进程环境剔除令牌、禁用代理、阻断网络（复用 ``runner.sanitized_env``），
  不采集局部变量，产物只含相对路径 / 模块限定名。

本模块不被应用 / Web 导入，不接收上传代码，只作用于 ``examples/`` 自有教学样例。
"""
from __future__ import annotations

import json
import subprocess
import sys
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Sequence

from .properties import CheckResult, PropertySpec, get_property

REPO_ROOT = Path(__file__).resolve().parents[2]


#: 产物命令中记录的解释器（仓库根目录相对路径，不落绝对路径）
REL_PYTHON = ".venv\\Scripts\\python.exe"


# ----------------------------------------------------------------------
# 命令构造（跨平台）
# ----------------------------------------------------------------------
def cli_argv(property_id: str, version: str, input_file: str,
             *, python: str | None = None) -> list[str]:
    """构造 CLI 参 Argv（模块调用形式，仓库根目录执行；子进程用实际解释器）。"""
    py = python or sys.executable
    return [
        py, "-m", "tools.experiments.runner",
        "--replay", property_id,
        "--version", version,
        "--input-json", input_file,
    ]


def display_input(output_dir: Path, rel: str) -> str:
    """产物目录相对仓库根的输入路径（供一键命令从仓库根目录直接解析）。

    实验可能跑在隔离 worktree 内、产物写到主仓库 ``var/extensions/`` 下；
    依次尝试 worktree 根与主仓库根，都不包含时退回产物目录相对路径。
    """
    roots = [REPO_ROOT]
    if len(REPO_ROOT.parents) > 2:
        roots.append(REPO_ROOT.parents[2])
    for root in roots:
        try:
            return str(output_dir.relative_to(root) / rel)
        except ValueError:
            continue
    return rel


def cli_command(property_id: str, version: str, input_file: str,
                *, python: str | None = None) -> str:
    """可读的一键重放命令字符串（相对解释器路径；解释器与含空格参数加引号）。"""
    py = python or REL_PYTHON
    argv = [py, "-m", "tools.experiments.runner", "--replay", property_id,
            "--version", version, "--input-json", input_file]
    return " ".join(
        f'"{arg}"' if (arg is py or " " in arg) else arg for arg in argv)


def _sanitize(text: str) -> str:
    """剥离产物中可能出现的仓库绝对路径（替换为相对标记）。"""
    if not text:
        return ""
    return text.replace(str(REPO_ROOT), ".")


def _run_cli(argv: Sequence[str]) -> dict[str, Any]:
    """在隔离环境实际执行一次 CLI 重放，记录退出码与清洗后的输出。"""
    from . import runner  # 延迟导入，避免模块级循环依赖

    env = runner.sanitized_env()
    proc = subprocess.run(
        list(argv), env=env, capture_output=True, text=True, cwd=str(REPO_ROOT))
    return {
        "exit_code": proc.returncode,
        "stdout": _sanitize(proc.stdout.strip()),
        "stderr": _sanitize(proc.stderr.strip()),
    }


# ----------------------------------------------------------------------
# 复核编排
# ----------------------------------------------------------------------
def _result_summary(result: CheckResult) -> dict[str, Any]:
    return {
        "status": result.status,
        "expected": result.expected,
        "actual": result.actual,
        "message": result.message,
    }


def verify_records(records: Sequence[Any], output_dir: Path,
                   *, run_cli: bool = True) -> dict[str, Any]:
    """对全部 ``FAIL_VIOLATION`` 记录做 buggy 复现 / fixed 通过复核。

    返回结构化复核产物（不抛异常）；``run_cli=False`` 时只做进程内判定，
    不启动子进程（测试与离线快速复核场景）。
    """
    cases: list[dict[str, Any]] = []
    for rec in records:
        if rec.status != "FAIL_VIOLATION":
            continue
        spec = get_property(rec.property_id)
        input_path = output_dir / rec.minimal_input_file
        value = json.loads(input_path.read_text(encoding="utf-8"))

        buggy_module = spec.load_module("buggy")
        buggy_result = spec.check(buggy_module, value)
        fixed_module = spec.load_module("fixed")
        fixed_result = spec.check(fixed_module, value)

        abs_input = str(output_dir / rec.minimal_input_file)
        display_rel = display_input(output_dir, rec.minimal_input_file)
        buggy_argv = cli_argv(rec.property_id, "buggy", abs_input)
        fixed_argv = cli_argv(rec.property_id, "fixed", abs_input)
        cli_buggy = _run_cli(buggy_argv) if run_cli else None
        cli_fixed = _run_cli(fixed_argv) if run_cli else None

        cases.append({
            "property_id": rec.property_id,
            "title": rec.title,
            "seed": rec.seed,
            "scenario": rec.scenario,
            "input_file": rec.minimal_input_file,
            "input": value,
            "buggy_replay": {
                **_result_summary(buggy_result),
                "reproduced": buggy_result.status == "VIOLATION",
            },
            "fixed_replay": {
                **_result_summary(fixed_result),
                "passes": fixed_result.status == "OK",
            },
            "replay_command_buggy": cli_command(
                rec.property_id, "buggy", display_rel),
            "replay_command_fixed": cli_command(
                rec.property_id, "fixed", display_rel),
            "cli_buggy": cli_buggy,
            "cli_fixed": cli_fixed,
        })

    reproduced = sum(c["buggy_replay"]["reproduced"] for c in cases)
    fixed_passes = sum(c["fixed_replay"]["passes"] for c in cases)
    return {
        "experiment_id": "F11-lab-replay-verification",
        "title": "F11 B2 最小反例一键重放复核（缺陷版复现 / 修正版通过）",
        "generated_at": datetime.now(timezone.utc).isoformat(),
        "method": "每条最小反例先在缺陷版重放（必须复现同一 VIOLATION），再在修正版"
                  "重放（必须 OK 无违反）；命令为仓库根目录下跨平台可复制的模块调用形式；"
                  "CLI 子进程在剔除令牌、禁用代理、阻断网络的隔离环境中实际执行。",
        "cases": cases,
        "summary": {
            "cases": len(cases),
            "buggy_reproduced": reproduced,
            "fixed_passes": fixed_passes,
            "all_buggy_reproduced": reproduced == len(cases),
            "all_fixed_pass": fixed_passes == len(cases),
        },
        "limits": [
            "反例均来自自有教学样例的预设缺陷，不计为真实开源项目新 Bug。",
            "重放输入即最小反例本身；种子不替代输入样本。",
            "未采集局部变量；产物路径均为相对路径 / 模块限定名。",
        ],
    }


def write_verification(output_dir: Path, records: Sequence[Any],
                        *, run_cli: bool = True) -> dict[str, Any]:
    """生成复核产物并落盘到 ``output_dir/replay_verification.json``。"""
    payload = verify_records(records, output_dir, run_cli=run_cli)
    output_dir.mkdir(parents=True, exist_ok=True)
    (output_dir / "replay_verification.json").write_text(
        json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
    return payload
