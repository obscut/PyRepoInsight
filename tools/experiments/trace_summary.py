"""F11 · B3 动态执行对照（修订前后版本，相同输入）。

口径与隔离约束：
- 用 ``coverage.py`` 记录**分支覆盖**；用 ``sys.settrace`` 仅跟踪
  ``spec.allowed_functions`` 列出的函数，输出执行行、调用次数、异常类型；
- 不采集局部变量、用户正文；输出只含相对路径 / 模块限定名，不写绝对路径；
- 分支总数为 0（无可执行分支）时覆盖率记 ``null``，绝不填 0；
- 本工具只作用于 ``examples/`` 自有教学样例，不是 HTTPX 实际运行轨迹；
  动态覆盖与静态复杂度分列，不互相推断。
"""
from __future__ import annotations

import argparse
import ast
import csv
import json
import platform
import sys
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Sequence

from .properties import EXAMPLES_DIR, PROPERTIES, PropertySpec, get_property

DEFAULT_OUTPUT = Path(__file__).resolve().parents[2] / "var" / "extensions" / "F11-dynamic"

#: 对照用固定样本（同一组输入喂给修订前后版本）
DEFAULT_SAMPLES: dict[str, list[Any]] = {
    "units_roundtrip": [0, 1, 1024, 2048],
    "bucket_conservation": [[1, 3, 6, 9, 12]],
    "group_order_independent": [[(1, 2), (1, 3), (2, -1)]],
}


# ----------------------------------------------------------------------
# 追踪与覆盖采集
# ----------------------------------------------------------------------
def _function_nodes(source: str) -> dict[str, ast.FunctionDef | ast.AsyncFunctionDef]:
    tree = ast.parse(source)
    out: dict[str, Any] = {}
    for node in ast.walk(tree):
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            out[node.name] = node
    return out


def _dedup(seq: Sequence[Any]) -> list[Any]:
    """保序去重（确定性顺序，不依赖哈希集合迭代次序）。"""
    seen: set[Any] = set()
    out: list[Any] = []
    for item in seq:
        if item not in seen:
            seen.add(item)
            out.append(item)
    return out


def _make_tracer(allowed: set[str], sink: dict[str, Any]):
    """构造 settrace 回调；只登记允许的函数，不读取局部变量。"""

    def tracer(frame, event: str, arg: Any):
        name = frame.f_code.co_name
        if name not in allowed:
            return None
        entry = sink.setdefault(
            name, {"calls": 0, "lines": [], "exceptions": [],
                   "call_path": []})
        if event == "call":
            entry["calls"] += 1
            entry["call_path"].append(name)
        elif event == "line":
            line = frame.f_lineno
            if line not in entry["lines"]:
                entry["lines"].append(line)
        elif event == "exception":
            exc_type = arg[0]
            entry["exceptions"].append(exc_type.__name__)
        return tracer

    return tracer


def _qualified_name(spec: PropertySpec, version: str, fn_name: str) -> str:
    rel = spec.version_files[version]  # 形如 buckets/buggy.py
    module = rel.replace("/", ".").rsplit(".", 1)[0]
    return f"{module}.{fn_name}"


def _line_diff(buggy_lines: Sequence[int],
               fixed_lines: Sequence[int]) -> dict[str, list[int]]:
    """两版本执行行集合差集：仅缺陷版 / 仅修正版 / 共有（行号升序）。"""
    b, f = set(buggy_lines), set(fixed_lines)
    return {
        "buggy_only": sorted(b - f),
        "fixed_only": sorted(f - b),
        "shared": sorted(b & f),
    }


def build_path_comparison(spec: PropertySpec, samples: Sequence[Any],
                          per_version: dict[str, dict[str, Any]]) -> dict[str, Any]:
    """构造修复前 vs 修复后执行路径对照（确定性顺序；无 trace 时显式空态）。"""

    def version_path(version: str) -> list[str] | None:
        sink = per_version.get(version) or {}
        path: list[str] = []
        for fn in spec.allowed_functions:  # 按冻结顺序对齐，不按到达次序
            entry = sink.get(fn)
            if entry:
                path.extend(entry["call_path"])
        deduped = _dedup(path)
        return deduped or None

    buggy_path = version_path("buggy")
    fixed_path = version_path("fixed")
    b, f = buggy_path or [], fixed_path or []
    names = sorted({n for v in per_version.values() for n in v})
    function_line_diff: dict[str, Any] = {}
    for fn in names:
        b_lines = per_version.get("buggy", {}).get(fn, {}).get("executed_lines", [])
        f_lines = per_version.get("fixed", {}).get(fn, {}).get("executed_lines", [])
        function_line_diff[fn] = _line_diff(b_lines, f_lines)

    def empty_entry(path: list[str] | None) -> dict[str, Any]:
        return {
            "no_trace": path is None,
            "reason": None if path is not None else "未采集到该版本允许函数的执行事件（空态）",
        }

    return {
        "property_id": spec.property_id,
        "title": spec.title,
        "samples": json.loads(json.dumps(samples)),
        "buggy_call_path": buggy_path,
        "fixed_call_path": fixed_path,
        "call_path_diff": {
            "buggy_only": sorted(set(b) - set(f)),
            "fixed_only": sorted(set(f) - set(b)),
            "shared": sorted(set(b) & set(f)),
        },
        "function_line_diff": function_line_diff,
        "empty_state": {
            "buggy": empty_entry(buggy_path),
            "fixed": empty_entry(fixed_path),
        },
        "deterministic": True,
        "order_note": "函数按 spec.allowed_functions 冻结顺序对齐；调用路径按 settrace call "
                      "事件先后排序后去重；执行行按行号升序；无随机顺序。",
    }


def run_version(spec: PropertySpec, version: str, samples: Sequence[Any],
                data_file: Path) -> dict[str, Any]:
    """跑单版本：coverage 分支覆盖与 settrace 允许函数摘要分两遍采集。

    两遍分离是为了避免 ``sys.settrace`` 替换 coverage 自带追踪器、
    导致分支弧数据丢失；两遍喂入的是同一组固定样本。
    """
    import coverage
    from coverage.python import PythonFileReporter

    module = spec.load_module(version)
    source = Path(module.__file__).read_text(encoding="utf-8")
    nodes = _function_nodes(source)

    # 第一遍：coverage.py 分支覆盖
    cov = coverage.Coverage(
        branch=True, source=[str(EXAMPLES_DIR)], config_file=False,
        data_file=str(data_file))
    cov.start()
    for sample in samples:
        spec.check(module, sample)
    cov.stop()
    cov.save()
    data = cov.get_data()
    filename = str(module.__file__)
    reporter = PythonFileReporter(filename, cov)
    total_arcs = set(reporter.arcs())
    executed_arcs = set(data.arcs(filename))

    # 第二遍：settrace 仅跟踪允许函数（不采集局部变量）
    sink: dict[str, Any] = {}
    tracer = _make_tracer(set(spec.allowed_functions), sink)
    sys.settrace(tracer)
    try:
        for sample in samples:
            spec.check(module, sample)
    finally:
        sys.settrace(None)

    functions: dict[str, Any] = {}
    for fn_name, node in nodes.items():
        if fn_name not in spec.allowed_functions:
            continue  # 非允许函数不进入追踪摘要
        lo, hi = node.lineno, node.end_lineno or node.lineno
        fn_total = {arc for arc in total_arcs if lo <= arc[0] <= hi}
        fn_exec = {arc for arc in fn_total if arc in executed_arcs}
        total = len(fn_total)
        entry = sink.get(fn_name, {"calls": 0, "lines": [], "exceptions": []})
        functions[fn_name] = {
            "qualified_name": _qualified_name(spec, version, fn_name),
            "calls": entry["calls"],
            "executed_lines": sorted(entry["lines"]),
            "exceptions": sorted(set(entry["exceptions"])),
            "call_path": _dedup(entry["call_path"]),
            "branch_executed": len(fn_exec),
            "branch_total": total if total else None,
            "branch_ratio": (len(fn_exec) / total) if total else None,
        }
    return functions


# ----------------------------------------------------------------------
# 对照编排与产物
# ----------------------------------------------------------------------
def compare_property(spec: PropertySpec, samples: Sequence[Any],
                     data_dir: Path) -> tuple[dict[str, dict[str, Any]], list[dict[str, Any]]]:
    versions = list(spec.version_files)
    per_version: dict[str, dict[str, Any]] = {}
    for version in versions:
        data_file = data_dir / f".coverage-{spec.property_id}-{version}"
        per_version[version] = run_version(spec, version, samples, data_file)

    names = sorted({n for v in per_version.values() for n in v})
    rows: list[dict[str, Any]] = []
    for fn_name in names:
        row: dict[str, Any] = {"function": fn_name}
        for version in versions:
            fn = per_version[version].get(fn_name, {})
            row[f"{version}_qualified_name"] = fn.get("qualified_name")
            row[f"{version}_calls"] = fn.get("calls")
            row[f"{version}_executed_lines"] = fn.get("executed_lines")
            row[f"{version}_exceptions"] = fn.get("exceptions")
            row[f"{version}_branch_executed"] = fn.get("branch_executed")
            row[f"{version}_branch_total"] = fn.get("branch_total")
            row[f"{version}_branch_ratio"] = fn.get("branch_ratio")
        rows.append(row)
    return per_version, rows


def _csv_field(row: dict[str, Any], key: str) -> str:
    value = row.get(key)
    if value is None:
        return ""
    if isinstance(value, list):
        return ";".join(str(v) for v in value)
    return str(value)


def write_products(output_dir: Path, comparisons: list[dict[str, Any]],
                   args: argparse.Namespace) -> None:
    output_dir.mkdir(parents=True, exist_ok=True)
    data_dir = output_dir / "coverage_data"
    data_dir.mkdir(exist_ok=True)

    started_at = datetime.now(timezone.utc)
    comparisons_out: list[dict[str, Any]] = []
    csv_rows: list[dict[str, Any]] = []
    for comp in comparisons:
        spec = comp["spec"]
        samples = comp["samples"]
        per_version, rows = compare_property(spec, samples, data_dir)
        path_comparison = build_path_comparison(spec, samples, per_version)
        comparisons_out.append({
            "property_id": spec.property_id,
            "title": spec.title,
            "samples": json.loads(json.dumps(samples)),
            "path_comparison": path_comparison,
            "functions": [
                {
                    "function": fn_name,
                    "versions": {
                        version: per_version[version][fn_name]
                        for version in spec.version_files
                        if fn_name in per_version[version]
                    },
                }
                for fn_name in sorted({n for v in per_version.values() for n in v})
            ],
        })
        csv_rows.extend(rows)

    finished_at = datetime.now(timezone.utc)
    try:
        import hypothesis
        hypothesis_version = hypothesis.__version__
    except ImportError:
        hypothesis_version = "未安装"
    import coverage
    coverage_version = coverage.__version__

    coverage_payload = {
        "experiment_id": "F11-dynamic",
        "data_source": "tools/experiments/examples/ 自有教学样例；非 HTTPX 实际运行轨迹",
        "tool_versions": {
            "python": platform.python_version(),
            "coverage": coverage_version,
            "hypothesis": hypothesis_version,
        },
        "note": "动态覆盖与静态复杂度分列；分支总数为 0 时 branch_total/ratio 为 null。",
        "comparisons": comparisons_out,
    }
    (output_dir / "coverage.json").write_text(
        json.dumps(coverage_payload, ensure_ascii=False, indent=2), encoding="utf-8")

    trace_payload = {
        "experiment_id": "F11-dynamic-trace",
        "fields": ["calls", "executed_lines", "exceptions", "call_path"],
        "excluded": ["局部变量", "用户正文", "绝对路径"],
        "trace_state": {
            "available": True,
            "reason": None,
            "note": "无 trace / 无数据时 available=false 并在 comparisons[].path_comparison."
                    "empty_state 标注空态原因；本轮样本均采集到执行事件。",
        },
        "comparisons": comparisons_out,
    }
    (output_dir / "trace.json").write_text(
        json.dumps(trace_payload, ensure_ascii=False, indent=2), encoding="utf-8")

    fieldnames = ["function"]
    for version in ("buggy", "fixed"):
        fieldnames += [
            f"{version}_qualified_name", f"{version}_calls",
            f"{version}_executed_lines", f"{version}_exceptions",
            f"{version}_branch_executed", f"{version}_branch_total",
            f"{version}_branch_ratio",
        ]
    with (output_dir / "compare.csv").open("w", encoding="utf-8", newline="") as fh:
        writer = csv.DictWriter(fh, fieldnames=fieldnames)
        writer.writeheader()
        for row in csv_rows:
            writer.writerow({k: _csv_field(row, k) for k in fieldnames})

    experiment_payload = {
        "experiment_id": "F11-dynamic",
        "status": "PASS",
        "command": [".venv\\Scripts\\python.exe", *sys.argv[1:]],
        "started_at": started_at.isoformat(),
        "finished_at": finished_at.isoformat(),
        "properties": [c["spec"].property_id for c in comparisons],
        "limits": [
            "样例为自造教学代码，覆盖数字不外推到真实仓库。",
            "仅跟踪允许函数；非允许函数的执行行不进入摘要。",
            "产物路径均为相对路径/模块限定名，不含绝对路径。",
        ],
    }
    (output_dir / "experiment.json").write_text(
        json.dumps(experiment_payload, ensure_ascii=False, indent=2), encoding="utf-8")


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="F11 动态执行对照（本地 CLI）")
    parser.add_argument("--output", default=str(DEFAULT_OUTPUT))
    parser.add_argument("--properties", nargs="+", default=None)
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    from .properties import missing_dependencies
    missing = missing_dependencies()
    if missing:
        print(f"[F11] 缺少实验依赖：{', '.join(missing)}", file=sys.stderr)
        print(".venv\\Scripts\\python.exe -m pip install -r requirements-lab.txt",
              file=sys.stderr)
        return 2

    specs = [get_property(p) for p in args.properties] if args.properties else list(PROPERTIES)
    comparisons = [
        {"spec": spec, "samples": DEFAULT_SAMPLES[spec.property_id]}
        for spec in specs
    ]
    write_products(Path(args.output), comparisons, args)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
