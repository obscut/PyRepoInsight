"""F11 · B1 自有教学模糊实验测试（runner.py / properties.py）。

依赖（hypothesis / coverage）未安装时整体 skip，并给出安装命令；
本机 .venv 已安装时正常执行。覆盖验收场景：
最小反例重放、修正版通过、预期异常、预算耗尽、零发现；
另测未安装实验依赖时的退出码与提示、产物相对路径与隔离边界。
"""
import importlib
import json
from collections import defaultdict
from pathlib import Path

import pytest

try:
    from tools.experiments import runner
    from tools.experiments.properties import (
        PROPERTIES, get_property, missing_dependencies)
except ImportError as exc:
    pytest.skip(
        f"实验模块导入失败：{exc}；请执行 "
        ".venv\\Scripts\\python.exe -m pip install -r requirements-lab.txt",
        allow_module_level=True)

if missing_dependencies():
    pytest.skip(
        "缺少 hypothesis/coverage；安装命令："
        ".venv\\Scripts\\python.exe -m pip install -r requirements-lab.txt",
        allow_module_level=True)


def _read_cases(output: Path) -> list[dict]:
    text = (output / "cases.jsonl").read_text(encoding="utf-8")
    return [json.loads(line) for line in text.splitlines() if line.strip()]


def _run_full(tmp_path: Path, **overrides: str) -> Path:
    output = tmp_path / "F11-lab"
    args = ["--output", str(output), "--max-examples", "30",
            "--time-budget", "5", "--budget-examples", "3", "--budget-time", "1"]
    for key, value in overrides.items():
        args += [key, value]
    rc = runner.main(args)
    assert rc == 0
    return output


def test_full_experiment_scenarios(tmp_path):
    output = _run_full(tmp_path)
    experiment = json.loads((output / "experiment.json").read_text(encoding="utf-8"))
    cases = _read_cases(output)
    assert experiment["summary"], "experiment.json 必须含状态汇总"

    by_prop: dict[str, list[dict]] = defaultdict(list)
    for case in cases:
        by_prop[case["property_id"]].append(case)

    for spec in PROPERTIES:
        rows = by_prop[spec.property_id]
        buggy = [r for r in rows if r["version"] == "buggy"
                 and r["scenario"] == "counterexample"]
        fixed = [r for r in rows if r["version"] == "fixed"
                 and r["scenario"] == "zero_discovery"]
        expected = [r for r in rows if r["scenario"] == "expected_error"]
        budget = [r for r in rows if r["scenario"] == "budget"]

        # 缺陷版：3 个固定种子均发现反例
        assert len(buggy) == 3
        assert all(r["status"] == "FAIL_VIOLATION"
                   and r["counterexample"] is not None for r in buggy)
        # 修正版：3 个种子零发现
        assert len(fixed) == 3
        assert all(r["status"] == "PASS_ZERO_DISCOVERY"
                   and r["counterexample"] is None for r in fixed)
        # 文档化非法输入：缺陷版/修正版均抛文档化异常
        assert len(expected) == 2
        assert all(r["status"] == "EXPECTED_ERROR" for r in expected)
        # 预算耗尽：小预算内未违反，记录实际数量与原因
        assert len(budget) == 1
        assert budget[0]["status"] == "BUDGET_EXHAUSTED"
        assert budget[0]["stop_reason"] == "MAX_EXAMPLES_EXHAUSTED"
        assert budget[0]["examples"] == 3


def _norm_jsonable(value):
    if isinstance(value, dict):
        return {str(k): _norm_jsonable(v) for k, v in value.items()}
    if isinstance(value, list):
        return [_norm_jsonable(v) for v in value]
    return value


def test_minimal_counterexample_replay_reproduces(tmp_path):
    output = _run_full(tmp_path)
    cases = _read_cases(output)
    violations = [c for c in cases if c["status"] == "FAIL_VIOLATION"]
    assert violations, "至少应有一条缺陷版违反记录"

    for case in violations:
        spec = get_property(case["property_id"])
        module = spec.load_module(case["version"])
        input_path = output / case["minimal_input_file"]
        value = json.loads(input_path.read_text(encoding="utf-8"))
        result = spec.check(module, value)
        # 用记录的最小输入直接重放，必须复现同一违反
        assert result.status == "VIOLATION"
        assert _norm_jsonable(result.expected) == case["expected"]
        # CLI 回放入口退出码 0 表示复现违反
        assert runner.replay(case["property_id"], case["version"],
                              input_path) == 0


def test_property_metadata_and_replay_verification(tmp_path):
    output = _run_full(tmp_path)
    experiment = json.loads((output / "experiment.json").read_text(encoding="utf-8"))
    by_id = {p["property_id"]: p for p in experiment["properties"]}
    for spec in PROPERTIES:
        meta = by_id[spec.property_id]
        # 正确性属性：自然语言描述 + 依据（不变量/规格/数学性质）+ 出处
        assert meta["description"], f"{spec.property_id} 缺少形式化性质描述"
        assert meta["correctness_basis"], f"{spec.property_id} 缺少正确性依据"
        assert meta["docstring_ref"], f"{spec.property_id} 缺少规格出处"

    verification = json.loads(
        (output / "replay_verification.json").read_text(encoding="utf-8"))
    assert verification["summary"]["all_buggy_reproduced"] is True
    assert verification["summary"]["all_fixed_pass"] is True
    for case in verification["cases"]:
        assert case["buggy_replay"]["reproduced"] is True
        assert case["fixed_replay"]["passes"] is True
        # 跨平台一键命令：模块调用形式，相对解释器路径
        assert "-m tools.experiments.runner" in case["replay_command_buggy"]
        assert "-m tools.experiments.runner" in case["replay_command_fixed"]
        assert "D:\\" not in case["replay_command_buggy"]
        assert "D:\\" not in case["replay_command_fixed"]


def test_expected_error_inputs_recorded(tmp_path):
    output = _run_full(tmp_path)
    cases = _read_cases(output)
    for case in cases:
        if case["scenario"] != "expected_error":
            continue
        assert case["status"] == "EXPECTED_ERROR"
        assert "ValueError" in case["actual"]
        assert case["counterexample"] is not None
        # 非法输入单独存放在 invalid_inputs/，不与反例文件混用
        norm_path = case["minimal_input_file"].replace("\\", "/")
        assert norm_path.startswith("invalid_inputs/")


def test_budget_exhausted_records_count_and_reason(tmp_path):
    output = _run_full(tmp_path)
    cases = _read_cases(output)
    budget = [c for c in cases if c["scenario"] == "budget"]
    assert len(budget) == len(PROPERTIES)
    for case in budget:
        assert case["status"] == "BUDGET_EXHAUSTED"
        assert case["stop_reason"] in {"MAX_EXAMPLES_EXHAUSTED",
                                       "TIME_BUDGET_EXHAUSTED"}
        assert case["examples"] >= 0
        assert case["counterexample"] is None


def test_zero_discovery_fixed_has_no_counterexample(tmp_path):
    output = _run_full(tmp_path)
    cases = _read_cases(output)
    fixed = [c for c in cases if c["scenario"] == "zero_discovery"]
    assert fixed
    for case in fixed:
        assert case["status"] == "PASS_ZERO_DISCOVERY"
        assert case["counterexample"] is None
        assert case["minimal_input_file"] == ""
        assert case["replay_command"] == ""


def test_missing_dependency_exit_code_and_message(monkeypatch, capsys, tmp_path):
    importlib_import_module = importlib.import_module

    def fake_import(name, *args, **kwargs):
        if name == "hypothesis":
            raise ImportError("simulated missing dependency")
        return importlib_import_module(name, *args, **kwargs)

    monkeypatch.setattr(importlib, "import_module", fake_import)
    rc = runner.main(["--output", str(Path(tmp_path) / "x")])
    assert rc == 2
    err = capsys.readouterr().err
    assert "hypothesis" in err
    assert "requirements-lab.txt" in err


def test_artifacts_use_relative_paths_and_no_locals(tmp_path):
    output = _run_full(tmp_path)
    for path in output.rglob("*"):
        if not path.is_file():
            continue
        text = path.read_text(encoding="utf-8")
        # 不采集 / 不落绝对路径
        assert "D:\\" not in text and "D:/" not in text
        assert "locals" not in text.lower()
        assert "f_locals" not in text


def test_experiment_package_does_not_import_django():
    root = Path(__file__).resolve().parents[1] / "tools" / "experiments"
    for py in root.rglob("*.py"):
        for line in py.read_text(encoding="utf-8").splitlines():
            stripped = line.strip()
            assert not stripped.startswith("import django"), f"{py.name} 不得导入 Django"
            assert not stripped.startswith("from django"), f"{py.name} 不得导入 Django"
