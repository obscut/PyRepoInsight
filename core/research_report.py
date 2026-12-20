"""F05.6 研究数据集报告与导出（B1–B4，docs/F05.1-method-revision.md §8）。

产物（schema F05-summary-2）：
- pr_samples.csv：PR 单位样本表（RQ2/RQ3 主表，生产范围指标）；
- file_metrics.csv：文件单位度量（仅生产文件进 RQ2 正式分母）；
- function_pairs.csv：函数配对表（ΔCC / ΔLOC，配对资格解耦）；
- rq1_issues.csv：RQ1 三集合 Issue 事实表；
- group_summary.csv：分组描述统计；
- summary.json：资格等级、版本/盲审检查、RQ1/RQ2/RQ3 结果块与质量评估。

约束：
- 研究资格四级体系：main_statistics_allowed 仅当 PRIMARY_ANALYSIS_APPROVED
  且 mode=RESEARCH；诊断模式永不进主统计；旧版本仅回放；
- 推断门禁：任一组有效 n < PRIMARY_MIN_N_PER_GROUP → estimable=False，p 值 null；
- 字节级确定性：稳定排序、不含运行时间戳；缺失写空串（"" ≠ 0）；
- 不输出源码正文、令牌或本地路径。
"""
from __future__ import annotations

import csv
import json
from collections import Counter
from pathlib import Path
from statistics import median as _median
from typing import List, Optional

from core.research_dataset import (
    GROUP_BUG, GROUP_FEATURE, GROUPS, ResearchDataset,
)
from core.research_input import ResearchInput, RULE_VERSION
from core.research_metrics import METRICS, MetricsResult, compute
from core.research_qualification import evaluate as evaluate_qualification
from core.research_statistics import (
    METHOD_VERSION, PRIMARY_MIN_N_PER_GROUP, bootstrap_median_diff,
    cluster_bootstrap_pr, compare_groups, describe, exploratory_paired_summary,
    paired_gate, record_counts,
)

SUMMARY_SCHEMA = "F05-summary-3"

PR_COLUMNS = ["pr", "issues", "classification", "classification_source",
              "merge_strategy", "total_files", "total_churn",
              "production_files", "production_added_lines",
              "production_deleted_lines", "production_churn",
              "production_changed_functions", "test_files", "test_churn",
              "test_changed_functions", "other_files", "other_churn",
              "changed_files", "changed_functions", "before_max_cc",
              "before_max_block_cc", "before_max_function_cc", "after_max_cc",
              "delta_max_cc", "has_before_baseline", "exclusion_reason"]
FILE_COLUMNS = ["pr", "classification", "source", "path", "old_path",
                "file_category", "change_type", "analysis_status",
                "added_lines", "deleted_lines", "before_loc", "before_sloc",
                "after_loc", "after_sloc", "delta_loc", "delta_sloc",
                "before_max_block_cc", "before_max_function_cc",
                "baseline_reason", "loc_reason"]
FUNCTION_COLUMNS = ["pr", "classification", "source", "path", "file_category",
                    "qualified_name", "change_type", "match_method",
                    "before_cc", "after_cc", "delta_cc", "before_loc",
                    "after_loc", "delta_loc", "paired_cc", "paired_loc",
                    "text_changed", "logic_changed", "unmatched_reason"]
RQ1_ISSUES_COLUMNS = ["issue", "pr", "classification", "source",
                      "sample_set", "has_a_edge", "reason", "basis"]
GROUP_SUMMARY_COLUMNS = ["rq", "unit", "metric", "group", "n_total",
                         "n_valid", "n_missing", "mean", "median", "q1",
                         "q3", "iqr", "min", "max"]


# ----------------------------------------------------------------------
# research_ready：按 RQ 独立计算
# ----------------------------------------------------------------------
def research_ready(input_obj: ResearchInput, dataset: ResearchDataset,
                   metrics: MetricsResult) -> dict:
    ready = {}
    # RQ1：严格标签覆盖率可报 = 分母完整且为 RESEARCH 路径
    cov = input_obj.coverage or {}
    strict = cov.get("strict_label") or {}
    if not cov:
        ready["RQ1"] = dict(ready=False, reason="NO_COVERAGE_INPUT")
    elif strict.get("coverage_reported"):
        ready["RQ1"] = dict(
            ready=True, reason="OK",
            denominator=strict.get("denominator"),
            numerator=strict.get("numerator"))
    else:
        ready["RQ1"] = dict(
            ready=False, reason="DENOMINATOR_INCOMPLETE",
            denominator=strict.get("denominator"),
            numerator=strict.get("numerator"))

    # RQ2：至少 1 个生产 PR 有变更前复杂度基线
    valid_baseline = [r for r in metrics.pr_rows
                      if r["before_max_cc"] is not None
                      or r["before_max_block_cc"] is not None]
    ready["RQ2"] = dict(
        ready=len(valid_baseline) >= 1,
        reason="OK" if valid_baseline else "NO_VALID_BASELINE",
        n_valid_pr=len(valid_baseline))

    # RQ3：Bug Fix 与 Feature 两组都至少有 1 个 PR 样本（描述统计资格）
    by_group = {g: sum(1 for r in metrics.pr_rows
                       if r["classification"] == g) for g in GROUPS}
    missing = [g for g in GROUPS if by_group[g] == 0]
    ready["RQ3"] = dict(
        ready=not missing,
        reason="OK" if not missing else f"MISSING_GROUP:{','.join(missing)}",
        n_bug=by_group[GROUP_BUG], n_feature=by_group[GROUP_FEATURE])
    return ready


def _merge_qualification_flags(quality: dict, qualification: dict) -> None:
    """把资格层的旧版本回放 / 盲审状态并入质量 flags（去重）。"""
    codes = {f["code"] for f in quality["flags"]}
    if qualification.get("legacy_replay") and "LEGACY_RULE_REPLAY" not in codes:
        quality["flags"].append(dict(
            code="LEGACY_RULE_REPLAY",
            detail="规则版本为旧版本，仅只读回放/工程校验，不得进主统计"))
    audit = qualification.get("audit") or {}
    status = audit.get("audit_status")
    if status == "PENDING" and "AUDIT_PENDING" not in codes:
        quality["flags"].append(dict(
            code="AUDIT_PENDING",
            detail="A 级关联尚未完成人工盲审，不得进入主统计"))
    elif status == "REJECTED" and "AUDIT_REJECTED" not in codes:
        quality["flags"].append(dict(
            code="AUDIT_REJECTED",
            detail="人工盲审否决，不得产出研究统计"))


def _exclusion_reason_map(dataset: ResearchDataset) -> dict:
    out: dict = {}
    for ex in dataset.exclusions:
        out.setdefault(ex["key"], []).append(ex["reason"])
    return out


# ----------------------------------------------------------------------
# 结果块
# ----------------------------------------------------------------------
def _group_series(metrics: MetricsResult, unit: str, metric: str,
                  group: Optional[str]) -> List:
    return [v for g, v in metrics.series(unit, metric)
            if group is None or g == group]


def _group_block(metrics: MetricsResult, unit: str, metric: str) -> dict:
    out = {"unit": unit, "group": "ALL",
           "descriptive": describe(_group_series(metrics, unit, metric, None)),
           "by_group": {}}
    for g in GROUPS:
        out["by_group"][g] = describe(
            _group_series(metrics, unit, metric, g))
    return out


def _rq1_block(input_obj: ResearchInput, ready: dict) -> dict:
    cov = input_obj.coverage or {}
    strict = cov.get("strict_label") or {}
    keyword = cov.get("keyword_fallback") or {}
    manual = cov.get("manual_review") or {}

    def _set_block(block: dict) -> dict:
        return dict(
            denominator=block.get("denominator"),
            numerator=block.get("numerator"),
            coverage=block.get("coverage"),
            coverage_reported=bool(block.get("coverage_reported")),
            by_group=block.get("by_group", {}),
            issues=block.get("issues", []))

    return {
        "ready": ready["ready"], "reason": ready["reason"],
        "time_semantics": cov.get("time_semantics", ""),
        "strict_label": _set_block(strict),
        "keyword_fallback": _set_block(keyword),
        "manual_review": dict(count=manual.get("count", 0),
                              issues=manual.get("issues", [])),
    }


def _file_metric_validity(metrics: MetricsResult) -> dict:
    """RQ2 文件级各度量独立有效率（F05.1.1 / REV-10：行数不与块 CC 绑定）。"""
    out = {}
    for metric in ("before_max_block_cc", "before_max_function_cc",
                   "before_loc", "before_sloc"):
        vals = [r.get(metric) for r in metrics.file_rows]
        n_total = len(vals)
        n_valid = sum(1 for v in vals if v is not None)
        out[metric] = dict(
            n_total=n_total, n_valid=n_valid, n_missing=n_total - n_valid,
            validity_rate=(round(n_valid / n_total, 4) if n_total else None))
    return out


def _rq2_block(ready: dict, metrics: MetricsResult) -> dict:
    if not ready["ready"]:
        return {"ready": False, "reason": ready["reason"], "metrics": {},
                "file_status": {}, "missing_reasons": {}, "file_validity": {}}
    reason_counts = Counter(f["baseline_reason"] for f in metrics.file_rows)
    loc_reason_counts = Counter(f.get("loc_reason") for f in metrics.file_rows)
    category_counts = Counter(f["file_category"] for f in metrics.file_rows)
    return {
        "ready": True, "reason": "OK",
        "file_categories": dict(category_counts),
        "missing_reasons": dict(reason_counts),
        "loc_missing_reasons": dict(loc_reason_counts),
        "file_validity": _file_metric_validity(metrics),
        "metrics": {
            "before_max_cc": _group_block(metrics, "PR", "before_max_cc"),
            "before_max_block_cc": _group_block(metrics, "PR", "before_max_block_cc"),
            "before_loc": _group_block(metrics, "FILE", "before_loc"),
            "before_sloc": _group_block(metrics, "FILE", "before_sloc"),
        }}


def _rq3_block(ready: dict, metrics: MetricsResult) -> dict:
    if not ready["ready"]:
        return {"ready": False, "reason": ready["reason"],
                "pr_metrics": {}, "paired": {}, "exploratory": {}}

    pr_metrics = {}
    pr_metric_names = ("production_churn", "production_files",
                        "production_changed_functions", "before_max_cc")
    for metric in pr_metric_names:
        mdef = METRICS[metric]
        bug_valid = metrics.valid_series("PR", metric, GROUP_BUG)
        feat_valid = metrics.valid_series("PR", metric, GROUP_FEATURE)
        pr_metrics[metric] = {
            "unit": mdef.unit,
            "missing_rule": mdef.missing_rule,
            "groups": {
                GROUP_BUG: describe(_group_series(metrics, "PR", metric, GROUP_BUG)),
                GROUP_FEATURE: describe(_group_series(metrics, "PR", metric, GROUP_FEATURE)),
            },
            "comparison": compare_groups(bug_valid, feat_valid),
            "cluster_bootstrap": cluster_bootstrap_pr(bug_valid, feat_valid),
        }

    paired = {}
    for metric in ("delta_cc", "delta_loc"):
        mdef = METRICS[metric]
        pairs = [r for r in metrics.function_rows
                 if (r["paired_cc"] if metric == "delta_cc" else r["paired_loc"])]
        diffs = [r[metric] for r in pairs if r.get(metric) is not None]
        before_key = "before_cc" if metric == "delta_cc" else "before_loc"
        after_key = "after_cc" if metric == "delta_cc" else "after_loc"
        by_group = {}
        for g in GROUPS:
            gd = [r[metric] for r in pairs
                  if r["classification"] == g and r.get(metric) is not None]
            by_group[g] = {
                "descriptive": describe(gd),
                "test": paired_gate(gd),
            }
        # PR 聚类配对：按 PR 取中位 Δ，再做 PR 级 cluster bootstrap
        pr_class = {r["pr"]: r["classification"] for r in metrics.pr_rows}
        pr_diffs: dict = {}
        for r in pairs:
            if r.get(metric) is not None:
                pr_diffs.setdefault(r["pr"], []).append(r[metric])
        bug_pr_med = [_median(v) for pr, v in pr_diffs.items()
                      if pr_class.get(pr) == GROUP_BUG]
        feat_pr_med = [_median(v) for pr, v in pr_diffs.items()
                       if pr_class.get(pr) == GROUP_FEATURE]
        paired[metric] = {
            "unit": mdef.unit,
            "missing_rule": mdef.missing_rule,
            "n_pairs": len(diffs),
            "before": describe([r[before_key] for r in pairs
                                if r.get(metric) is not None]),
            "after": describe([r[after_key] for r in pairs
                               if r.get(metric) is not None]),
            "delta": describe(diffs),
            "by_group": by_group,
            "cluster_bootstrap_pr": cluster_bootstrap_pr(bug_pr_med, feat_pr_med),
            "test": paired_gate(diffs),
        }

    exploratory = {
        "delta_cc": exploratory_paired_summary(metrics.function_rows, "delta_cc"),
        "delta_loc": exploratory_paired_summary(metrics.function_rows, "delta_loc"),
    }
    return {"ready": True, "reason": "OK", "pr_metrics": pr_metrics,
            "paired": paired, "exploratory": exploratory}


def build_summary(input_obj: ResearchInput, dataset: ResearchDataset,
                  metrics: MetricsResult, quality: dict,
                  *, mode: str = "RESEARCH") -> dict:
    ready = research_ready(input_obj, dataset, metrics)
    qualification = evaluate_qualification(
        input_obj, dataset, metrics, mode=mode)
    # 质量层补充资格/版本/盲审 flags
    quality = dict(quality)
    quality["flags"] = list(quality.get("flags", []))
    _merge_qualification_flags(quality, qualification)
    summary = {
        "schema": SUMMARY_SCHEMA,
        "rule_version": RULE_VERSION,
        "stats_method_version": METHOD_VERSION,
        "mode": mode,
        "main_statistics_allowed": qualification["main_statistics_allowed"],
        "qualification": qualification,
        "input": {
            "trace_run": input_obj.trace_run,
            "collection_run": input_obj.collection_run,
            "change_run": input_obj.change_run,
            "repository": input_obj.repository,
            "f03_rule_version": input_obj.f03_rule_version,
            "f04_rule_version": input_obj.f04_rule_version,
            "f04_input_digest": input_obj.f04_input_digest,
            "git_anchor_sha": input_obj.git_anchor_sha,
            "tool_versions": input_obj.tool_versions,
            "input_digest": input_obj.digest(),
        },
        "dataset": {
            "digest": dataset.digest(),
            "counts": dataset.counts,
            "exclusions": [dict(e) for e in dataset.exclusions],
        },
        "record_counts": record_counts(metrics),
        "research_ready": {rq: dict(block) for rq, block in ready.items()},
        "inference_ready": qualification["gates"],
        "rq1": _rq1_block(input_obj, ready["RQ1"]),
        "rq2": _rq2_block(ready["RQ2"], metrics),
        "rq3": _rq3_block(ready["RQ3"], metrics),
        "quality": quality,
    }
    return summary


# ----------------------------------------------------------------------
# 导出
# ----------------------------------------------------------------------
def _csv_cell(value) -> str:
    if value is None:
        return ""
    if isinstance(value, bool):
        return "yes" if value else "no"
    if isinstance(value, (list, tuple)):
        return " ".join(str(x) for x in value)
    if isinstance(value, dict):
        return json.dumps(value, ensure_ascii=False, sort_keys=True)
    return str(value)


def _write_csv(path: Path, columns: List[str], rows: List[dict]) -> str:
    with open(path, "w", newline="", encoding="utf-8") as f:
        writer = csv.DictWriter(f, fieldnames=columns)
        writer.writeheader()
        for row in rows:
            writer.writerow({c: _csv_cell(row.get(c)) for c in columns})
    return str(path)


def _pr_export_rows(metrics: MetricsResult, dataset: ResearchDataset) -> List[dict]:
    reason_map = _exclusion_reason_map(dataset)
    rows = []
    for r in metrics.pr_rows:
        row = dict(r)
        row["exclusion_reason"] = ";".join(reason_map.get(f"pr:{r['pr']}", []))
        rows.append(row)
    return rows


def _group_summary_rows(metrics: MetricsResult) -> List[dict]:
    rows = []
    rq2_pr = ("before_max_cc", "before_max_block_cc")
    rq2_file = ("before_loc", "before_sloc")
    rq3_pr = ("production_churn", "production_files",
              "production_changed_functions", "before_max_cc")
    for rq, unit, names in (
            ("RQ2", "PR", rq2_pr), ("RQ2", "FILE", rq2_file),
            ("RQ3", "PR", rq3_pr)):
        for metric in names:
            mdef = METRICS[metric]
            for group in (None,) + GROUPS:
                desc = describe(_group_series(metrics, mdef.unit, metric, group))
                rows.append(dict(rq=rq, unit=mdef.unit, metric=metric,
                                 group=group or "ALL", **desc))
    for metric in ("delta_cc", "delta_loc"):
        mdef = METRICS[metric]
        pairs = [r for r in metrics.function_rows
                 if (r["paired_cc"] if metric == "delta_cc" else r["paired_loc"])]
        for group in (None,) + GROUPS:
            vals = [r[metric] for r in pairs
                    if (group is None or r["classification"] == group)
                    and r.get(metric) is not None]
            rows.append(dict(rq="RQ3", unit=mdef.unit, metric=metric,
                             group=group or "ALL", **describe(vals)))
    rows.sort(key=lambda r: (r["rq"], r["unit"], r["metric"], r["group"]))
    return rows


def export(summary: dict, metrics: MetricsResult, dataset: ResearchDataset,
           output_dir) -> dict:
    """写出五张 CSV 与 summary.json；返回 {name: path}。"""
    out = Path(output_dir)
    out.mkdir(parents=True, exist_ok=True)
    paths = {}
    paths["pr_samples"] = _write_csv(
        out / "pr_samples.csv", PR_COLUMNS,
        _pr_export_rows(metrics, dataset))
    paths["file_metrics"] = _write_csv(
        out / "file_metrics.csv", FILE_COLUMNS, metrics.file_rows)
    paths["function_pairs"] = _write_csv(
        out / "function_pairs.csv", FUNCTION_COLUMNS, metrics.function_rows)
    paths["rq1_issues"] = _write_csv(
        out / "rq1_issues.csv", RQ1_ISSUES_COLUMNS, metrics.issue_rows)
    paths["group_summary"] = _write_csv(
        out / "group_summary.csv", GROUP_SUMMARY_COLUMNS,
        _group_summary_rows(metrics))
    paths["summary"] = str(out / "summary.json")
    with open(paths["summary"], "w", encoding="utf-8") as f:
        json.dump(summary, f, ensure_ascii=False, indent=2, sort_keys=True)
    return paths


def report(change_run_id: int, output_dir, *, mode: str = "RESEARCH") -> tuple:
    """F05 报告主流程：加载 → 数据集 → 指标 → 质量 → 摘要 → 导出。"""
    from core import research_input, research_dataset, research_quality

    input_obj = research_input.load(change_run_id)
    dataset = research_dataset.build(input_obj)
    metrics = compute(dataset)
    # 先算资格，再把资格结论带入质量 flags
    qualification = evaluate_qualification(
        input_obj, dataset, metrics, mode=mode)
    quality = research_quality.assess(
        input_obj, dataset, metrics, qualification=qualification)
    summary = build_summary(input_obj, dataset, metrics, quality, mode=mode)
    paths = export(summary, metrics, dataset, output_dir)
    return summary, paths
