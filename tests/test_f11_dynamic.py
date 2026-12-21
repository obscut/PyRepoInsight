"""F11 · B3 动态执行对照测试（trace_summary.py）。

依赖未安装时整体 skip；本机 .venv 已安装时正常执行。断言：
- 仅允许函数被追踪；输出字段不含局部变量；不含绝对路径；
- 分支总数为 0 时覆盖率为 null（不填 0）；
- 修订前后按函数对齐，差异符合样例事实；
- 动态覆盖与静态复杂度分列，教学样例不标为 HTTPX 轨迹。
"""
import csv
import json
from pathlib import Path

import pytest

try:
    from tools.experiments import trace_summary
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

ALLOWED_FIELDS = {
    "qualified_name", "calls", "executed_lines", "exceptions", "call_path",
    "branch_executed", "branch_total", "branch_ratio",
}


def _run_full(tmp_path: Path) -> Path:
    output = tmp_path / "F11-dynamic"
    rc = trace_summary.main(["--output", str(output)])
    assert rc == 0
    return output


def test_dynamic_products_written_and_aligned(tmp_path):
    output = _run_full(tmp_path)
    coverage = json.loads((output / "coverage.json").read_text(encoding="utf-8"))
    trace = json.loads((output / "trace.json").read_text(encoding="utf-8"))

    assert coverage["experiment_id"] == "F11-dynamic"
    assert "HTTPX" in coverage["data_source"]  # 明确标注非上游轨迹
    by_id = {c["property_id"]: c for c in coverage["comparisons"]}
    trace_by_id = {c["property_id"]: c for c in trace["comparisons"]}

    for spec in PROPERTIES:
        comp = by_id[spec.property_id]
        names = [f["function"] for f in comp["functions"]]
        # 仅允许函数进入追踪摘要
        assert set(names) <= set(spec.allowed_functions)
        # 修订前后按函数对齐
        for fn in comp["functions"]:
            versions = fn["versions"]
            assert set(versions) == set(spec.version_files)
            for entry in versions.values():
                assert set(entry) == ALLOWED_FIELDS
                # 零分母：分支总数为 0 时覆盖率必须为 null
                if entry["branch_total"] is None:
                    assert entry["branch_ratio"] is None
                else:
                    assert 0 <= entry["branch_ratio"] <= 1
        # trace.json 与 coverage.json 函数集合一致
        trace_names = [f["function"] for f in trace_by_id[spec.property_id]["functions"]]
        assert sorted(trace_names) == sorted(names)


def test_no_local_vars_or_absolute_paths(tmp_path):
    output = _run_full(tmp_path)
    for path in output.rglob("*"):
        if not path.is_file() or "coverage_data" in path.parts:
            continue
        text = path.read_text(encoding="utf-8")
        assert "D:\\" not in text and "D:/" not in text
        assert "locals" not in text.lower()
        assert "f_locals" not in text


def test_trace_only_allows_functions(tmp_path):
    output = _run_full(tmp_path)
    coverage = json.loads((output / "coverage.json").read_text(encoding="utf-8"))
    for spec in PROPERTIES:
        comp = next(c for c in coverage["comparisons"]
                    if c["property_id"] == spec.property_id)
        for fn in comp["functions"]:
            assert fn["function"] in spec.allowed_functions
            for entry in fn["versions"].values():
                # 异常类型只记录类名，不附带局部变量
                assert isinstance(entry["exceptions"], list)


def test_before_after_differences_match_sample_facts(tmp_path):
    _run_full(tmp_path)
    # 样例事实：[1,3,6,9,12] 中月份 12 被缺陷版丢弃 → 计数不守恒；修正版守恒
    spec = get_property("bucket_conservation")
    buggy = spec.load_module("buggy")
    fixed = spec.load_module("fixed")
    sample = [1, 3, 6, 9, 12]
    r_buggy = spec.check(buggy, sample)
    r_fixed = spec.check(fixed, sample)
    assert r_buggy.status == "VIOLATION"
    # 月份 12 被缺陷版越界丢弃：5 个输入只计入 4 个
    assert r_buggy.expected == 5 and r_buggy.actual == 4
    assert r_fixed.status == "OK"

    # 分组样例：两版本调用次数一致；缺陷版结果依赖顺序
    group_spec = get_property("group_order_independent")
    g_buggy = group_spec.load_module("buggy")
    g_fixed = group_spec.load_module("fixed")
    items = [(1, 2), (1, 3), (2, -1)]
    assert group_spec.check(g_buggy, items).status == "VIOLATION"
    assert group_spec.check(g_fixed, items).status == "OK"


def test_path_comparison_present_and_deterministic(tmp_path):
    output = _run_full(tmp_path)
    coverage = json.loads((output / "coverage.json").read_text(encoding="utf-8"))
    trace = json.loads((output / "trace.json").read_text(encoding="utf-8"))

    assert trace["trace_state"]["available"] is True
    for spec in PROPERTIES:
        comp = next(c for c in coverage["comparisons"]
                    if c["property_id"] == spec.property_id)
        pc = comp["path_comparison"]
        # 修复前 vs 修复后调用路径对照
        assert pc["buggy_call_path"] is not None
        assert pc["fixed_call_path"] is not None
        assert pc["call_path_diff"].keys() == {"buggy_only", "fixed_only", "shared"}
        assert set(pc["function_line_diff"]) <= set(spec.allowed_functions)
        # 确定性顺序与显式空态
        assert pc["deterministic"] is True
        assert pc["empty_state"]["buggy"]["no_trace"] is False
        assert pc["empty_state"]["fixed"]["no_trace"] is False
        # trace.json 与 coverage.json 的路径对照一致
        trace_comp = next(c for c in trace["comparisons"]
                          if c["property_id"] == spec.property_id)
        assert trace_comp["path_comparison"]["buggy_call_path"] == pc["buggy_call_path"]
        # 函数级 call_path 字段存在且为有序去重列表
        for fn in comp["functions"]:
            for entry in fn["versions"].values():
                assert entry["call_path"] == sorted(set(entry["call_path"])) or \
                    entry["call_path"] == list(dict.fromkeys(entry["call_path"]))


def test_compare_csv_matches_coverage_json(tmp_path):
    output = _run_full(tmp_path)
    coverage = json.loads((output / "coverage.json").read_text(encoding="utf-8"))
    with (output / "compare.csv").open(encoding="utf-8", newline="") as fh:
        rows = list(csv.DictReader(fh))
    csv_names = {r["function"] for r in rows}
    json_names = {f["function"] for c in coverage["comparisons"] for f in c["functions"]}
    assert csv_names == json_names
    for row in rows:
        # CSV 中空值对应 null 分母，不填 0
        if row["buggy_branch_total"] == "":
            assert row["buggy_branch_ratio"] == ""
        if row["fixed_branch_total"] == "":
            assert row["fixed_branch_ratio"] == ""
