"""F11 · B2 静态指标 × 动态结果 × 最小反例 联合展示数据（只读展示）。

口径与隔离约束：
- 静态指标取自 ``examples/`` 自有教学样例源码 AST 统计（LOC / SLOC / 函数 CC，
  复用 ``core.change_ast`` / ``core.case_metrics``）；
- 动态结果取自 F11-dynamic 产物（分支覆盖、调用路径、执行行）；
- 最小反例取自 F11-lab 产物（仅缺陷版有违反记录；修正版零发现）；
- 三块数据并列呈现，互不推断；教学样例结论不外推到真实仓库；
- 不采集局部变量，产物只含相对路径 / 模块限定名，不写绝对路径。

本模块不被应用 / Web 导入，不接收上传代码。
"""
from __future__ import annotations

import argparse
import json
import platform
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Sequence

from core.change_ast import collect_functions, function_cc
from core.case_metrics import loc_of, sloc_of

from .properties import PROPERTIES, PropertySpec

REPO_ROOT = Path(__file__).resolve().parents[2]
DEFAULT_LAB = REPO_ROOT / "var" / "extensions" / "F11-lab"
DEFAULT_DYNAMIC = REPO_ROOT / "var" / "extensions" / "F11-dynamic"
DEFAULT_OUTPUT = REPO_ROOT / "var" / "extensions" / "F11-joint-view"


def _qualified_name(spec: PropertySpec, version: str, fn_name: str) -> str:
    rel = spec.version_files[version]  # 形如 buckets/buggy.py
    module = rel.replace("/", ".").rsplit(".", 1)[0]
    return f"{module}.{fn_name}"


# ----------------------------------------------------------------------
# 静态指标（源码 AST 统计）
# ----------------------------------------------------------------------
def static_metrics(spec: PropertySpec, version: str) -> dict[str, Any]:
    module = spec.load_module(version)
    source = Path(module.__file__).read_text(encoding="utf-8")
    mod = collect_functions(source)
    functions: list[dict[str, Any]] = []
    for fi in mod.functions:
        if fi.name not in spec.allowed_functions:
            continue  # 非允许函数不进入联合展示
        functions.append({
            "name": fi.name,
            "qualified_name": _qualified_name(spec, version, fi.name),
            "loc": fi.end_lineno - fi.lineno + 1,
            "cc": function_cc(fi.node),
        })
    return {
        "loc": loc_of(source),
        "sloc": sloc_of(source),
        "functions": functions,
    }


# ----------------------------------------------------------------------
# 动态结果与反例（读取既有产物；缺数据时显式空态）
# ----------------------------------------------------------------------
def _read_product(path: Path, filename: str) -> dict[str, Any] | None:
    """读取产物目录下指定 JSON；传入文件时直接读取。缺数据返回 None。"""
    target = path / filename if path.is_dir() else path
    if not target.exists():
        return None
    return json.loads(target.read_text(encoding="utf-8"))


def dynamic_metrics(coverage: dict[str, Any] | None, spec: PropertySpec,
                    ) -> tuple[dict[str, Any], dict[str, Any] | None]:
    if coverage is None:
        return {v: None for v in spec.version_files}, None
    comp = next((c for c in coverage["comparisons"]
                 if c["property_id"] == spec.property_id), None)
    if comp is None:
        return {v: None for v in spec.version_files}, None
    dynamic: dict[str, Any] = {}
    for version in spec.version_files:
        per_fn: dict[str, Any] = {}
        for fn in comp["functions"]:
            entry = fn["versions"].get(version)
            if entry:
                per_fn[fn["function"]] = {
                    "calls": entry["calls"],
                    "executed_lines": entry["executed_lines"],
                    "call_path": entry.get("call_path"),
                    "branch_executed": entry["branch_executed"],
                    "branch_total": entry["branch_total"],
                    "branch_ratio": entry["branch_ratio"],
                }
        dynamic[version] = per_fn
    return dynamic, comp.get("path_comparison")


def findings_metrics(lab: dict[str, Any] | None, spec: PropertySpec) -> dict[str, Any]:
    if lab is None:
        return {}
    out: dict[str, Any] = {}
    for run in lab.get("runs", []):
        if run["property_id"] != spec.property_id:
            continue
        if run["version"] in ("buggy", "fixed") and run["scenario"] in (
                "counterexample", "zero_discovery"):
            out[run["version"]] = {
                "status": run["status"],
                "counterexample": run["counterexample"],
                "expected": run["expected"],
                "actual": run["actual"],
                "message": run["message"],
                "minimal_input_file": run["minimal_input_file"],
            }
    return out


# ----------------------------------------------------------------------
# 联合展示编排
# ----------------------------------------------------------------------
def build_joint(lab_path: Path, dynamic_path: Path) -> dict[str, Any]:
    lab = _read_product(lab_path, "experiment.json")
    coverage = _read_product(dynamic_path, "coverage.json")

    properties_out: list[dict[str, Any]] = []
    for spec in PROPERTIES:
        dynamic, path_comparison = dynamic_metrics(coverage, spec)
        findings = findings_metrics(lab, spec)
        properties_out.append({
            "property_id": spec.property_id,
            "title": spec.title,
            "description": spec.description,
            "correctness_basis": spec.correctness_basis,
            "docstring_ref": spec.docstring_ref,
            "versions": {
                version: {
                    "static": static_metrics(spec, version),
                    "dynamic": dynamic.get(version),
                    "findings": findings.get(version),
                    "empty_state": {
                        "dynamic": dynamic.get(version) is None,
                        "findings": version not in findings,
                        "reason": None if dynamic.get(version) is not None
                        else "未读取到该版本动态产物（空态）",
                    },
                }
                for version in spec.version_files
            },
            "path_comparison": path_comparison,
        })

    return {
        "experiment_id": "F11-joint-view",
        "title": "静态指标 × 动态结果 × 最小反例 联合展示（自有教学样例，不外推）",
        "generated_at": datetime.now(timezone.utc).isoformat(),
        "data_source": "静态指标取自 examples/ 源码 AST 统计；动态结果取自 F11-dynamic 产物；"
                       "最小反例取自 F11-lab 产物；非上游仓库、非真实项目执行轨迹。",
        "tool_versions": {"python": platform.python_version()},
        "properties": properties_out,
        "field_notes": [
            "static.loc/sloc/functions[].loc/cc：源码规模与圈复杂度（radon 口径）。",
            "dynamic：分支覆盖、调用次数、执行行、调用路径；branch_total 为 0 时为 null。",
            "findings：仅缺陷版记录违反反例；修正版为 PASS_ZERO_DISCOVERY，counterexample 为 null。",
            "path_comparison：修复前 vs 修复后执行路径对照，空态见 empty_state。",
        ],
        "limits": [
            "样例为自造教学代码，静态 / 动态数字均不外推到真实仓库。",
            "联合展示只读引用既有实验产物，不重新执行模糊测试。",
        ],
    }


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="F11 静态×动态联合展示数据生成（本地 CLI）")
    parser.add_argument("--lab", default=str(DEFAULT_LAB))
    parser.add_argument("--dynamic", default=str(DEFAULT_DYNAMIC))
    parser.add_argument("--output", default=str(DEFAULT_OUTPUT))
    args = parser.parse_args(argv)

    payload = build_joint(Path(args.lab), Path(args.dynamic))
    out = Path(args.output)
    out.mkdir(parents=True, exist_ok=True)
    (out / "joint_view.json").write_text(
        json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
