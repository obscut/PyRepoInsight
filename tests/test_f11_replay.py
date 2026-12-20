"""F11 · B2 最小反例一键重放复核测试（replay.py）。

依赖未安装时整体 skip。覆盖：
- 跨平台 CLI 命令构造（模块调用形式、相对解释器、无绝对路径）；
- 进程内复核：缺陷版复现同一违反，修正版通过无违反；
- 复核产物字段完整（输入、期望/实际、双版本命令）。
"""
import json
from types import SimpleNamespace
from pathlib import Path

import pytest

try:
    from tools.experiments import replay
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

#: 三条性质对应的已知最小反例（与 examples docstring 缺陷标注一致）
KNOWN_COUNTEREXAMPLES = {
    "units_roundtrip": 1,
    "bucket_conservation": [12],
    "group_order_independent": [[1, 1], [1, 0]],
}


def test_cli_command_cross_platform_relative():
    cmd = replay.cli_command(
        "units_roundtrip", "buggy", "minimal_inputs/x.json")
    assert cmd.startswith('".venv\\Scripts\\python.exe"')
    assert "-m tools.experiments.runner --replay units_roundtrip" in cmd
    assert "--version buggy" in cmd
    assert "--input-json" in cmd
    assert "D:\\" not in cmd and "D:/" not in cmd


def test_verify_records_buggy_reproduces_fixed_passes(tmp_path: Path):
    records = []
    for spec in PROPERTIES:
        inp = KNOWN_COUNTEREXAMPLES[spec.property_id]
        sub = tmp_path / "minimal_inputs"
        sub.mkdir(parents=True, exist_ok=True)
        rel = f"minimal_inputs/{spec.property_id}.json"
        (tmp_path / rel).write_text(json.dumps(inp), encoding="utf-8")
        records.append(SimpleNamespace(
            property_id=spec.property_id, title=spec.title, seed=1,
            scenario="counterexample", status="FAIL_VIOLATION",
            minimal_input_file=rel))

    payload = replay.verify_records(records, tmp_path, run_cli=False)
    assert payload["summary"]["cases"] == len(PROPERTIES)
    assert payload["summary"]["all_buggy_reproduced"] is True
    assert payload["summary"]["all_fixed_pass"] is True

    by_id = {c["property_id"]: c for c in payload["cases"]}
    for spec in PROPERTIES:
        case = by_id[spec.property_id]
        assert case["input"] == KNOWN_COUNTEREXAMPLES[spec.property_id]
        assert case["buggy_replay"]["status"] == "VIOLATION"
        assert case["buggy_replay"]["reproduced"] is True
        assert case["fixed_replay"]["status"] == "OK"
        assert case["fixed_replay"]["passes"] is True
        assert case["replay_command_buggy"]
        assert case["replay_command_fixed"]


def test_replay_unknown_property_raises(tmp_path: Path):
    with pytest.raises(KeyError):
        replay.verify_records(
            [SimpleNamespace(
                property_id="nope", title="", seed=1, scenario="x",
                status="FAIL_VIOLATION", minimal_input_file="x.json")],
            tmp_path, run_cli=False)
