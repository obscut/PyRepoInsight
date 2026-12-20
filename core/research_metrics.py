"""F05.3 RQ 指标计算（B3/B4，docs/F05.1-method-revision.md §5）。

指标只做「按统计单位取值 + 缺失保持 None」，不做填补、不做推断。
所有指标定义登记在 METRICS 注册表（名称、单位、RQ、公式、缺失规则），
报告层只能输出注册表中的指标，防止临时挑指标（选择性报告）。

- RQ1（Issue 单位）：严格标签 / 关键词回退 / 人工复核三集合事实；
- RQ2（生产 Python 文件 / PR 单位）：`before_max_block_cc`（逐旧文件最大块 CC
  → PR 内最大）、`before_max_function_cc`（生产函数最大 CC）、`before_loc` /
  `before_sloc`（仅生产且 analysis_status=OK）；
- RQ3（PR 单位，生产范围）：`production_churn` / `production_files` /
  `production_changed_functions` / `before_max_cc`（仅生产函数）；
- 配对函数（FUNCTION 单位，分层描述 / PR 聚类用）：`delta_cc` 仅双侧 CC 非空，
  `delta_loc` 仅双侧 LOC 非空（REV-07：LOC 配对资格不受 CC 完整性绑定）。
"""
from __future__ import annotations

from dataclasses import dataclass
from typing import Dict, List, Optional

from core.research_input import ResearchInput
from core.research_dataset import (
    ResearchDataset, GROUP_BUG, GROUP_FEATURE, CAT_PRODUCTION,
)

RQ1 = "RQ1"
RQ2 = "RQ2"
RQ3 = "RQ3"


@dataclass(frozen=True)
class MetricDef:
    name: str
    unit: str
    rq: str
    description: str
    missing_rule: str
    allowed_groups: tuple = (GROUP_BUG, GROUP_FEATURE)


# 注册表：报告只允许输出这里登记的指标
METRICS = {
    "production_churn": MetricDef(
        name="production_churn", unit="PR", rq=RQ3,
        description="PR 生产范围净变更行数（生产 added+deleted）",
        missing_rule="不缺失（无生产变更为 0；纯测试/配置/文档 PR 已在数据集层排除）"),
    "production_files": MetricDef(
        name="production_files", unit="PR", rq=RQ3,
        description="PR 生产 Python 文件数",
        missing_rule="不缺失（无生产文件为 0；非生产 PR 已排除）"),
    "production_changed_functions": MetricDef(
        name="production_changed_functions", unit="PR", rq=RQ3,
        description="PR 生产范围变更函数数（MODIFIED/ADDED/DELETED/RENAMED）",
        missing_rule="不缺失（无生产函数为 0）"),
    "before_max_cc": MetricDef(
        name="before_max_cc", unit="PR", rq=RQ2,
        description="PR 内生产函数变更前最大圈复杂度（不填补缺失）",
        missing_rule="无生产 before_cc 有效值为 null，不记 0"),
    "before_max_block_cc": MetricDef(
        name="before_max_block_cc", unit="PR", rq=RQ2,
        description="PR 内生产文件逐旧文件最大块 CC 的最大值",
        missing_rule="无有效块 CC 为 null，不记 0"),
    "before_loc": MetricDef(
        name="before_loc", unit="FILE", rq=RQ2,
        description="生产文件变更前物理行数（仅 analysis_status=OK，独立于块 CC）",
        missing_rule="ADDED/DELETED/AST_ERROR/READ_ERROR 或 before_loc 缺失为 null；无块 CC 不影响行数"),
    "before_sloc": MetricDef(
        name="before_sloc", unit="FILE", rq=RQ2,
        description="生产文件变更前源语句行数（仅 analysis_status=OK，独立于块 CC）",
        missing_rule="ADDED/DELETED/AST_ERROR/READ_ERROR 或 before_sloc 缺失为 null；无块 CC 不影响语句数"),
    "delta_cc": MetricDef(
        name="delta_cc", unit="FUNCTION", rq=RQ3,
        description="配对函数 after_cc - before_cc（仅 MODIFIED/RENAMED 且双侧 CC 非空）",
        missing_rule="任一侧 CC 为 null 或非配对类型 → null，不参与 CC 配对统计"),
    "delta_loc": MetricDef(
        name="delta_loc", unit="FUNCTION", rq=RQ3,
        description="配对函数 after_loc - before_loc（仅 MODIFIED/RENAMED 且双侧 LOC 非空）",
        missing_rule="任一侧 LOC 为 null 或非配对类型 → null；与 CC 完整性解耦"),
}


def _max_or_none(values) -> Optional[int]:
    vals = [v for v in values if v is not None]
    return max(vals) if vals else None


def _delta(after, before):
    if after is None or before is None:
        return None
    return after - before


@dataclass
class MetricsResult:
    pr_rows: List[dict]
    file_rows: List[dict]
    function_rows: List[dict]
    issue_rows: List[dict]

    def series(self, unit: str, metric: str) -> List[tuple]:
        """返回 [(classification, value_or_None), ...]（按样本顺序稳定）。"""
        if unit == "PR":
            return [(r["classification"], r.get(metric)) for r in self.pr_rows]
        if unit == "FILE":
            return [(r["classification"], r.get(metric)) for r in self.file_rows]
        if unit == "FUNCTION":
            return [(r["classification"], r.get(metric))
                    for r in self.function_rows]
        if unit == "ISSUE":
            return [(r["classification"], r.get("has_a_edge"))
                    for r in self.issue_rows]
        raise ValueError(f"unknown unit: {unit}")

    def valid_series(self, unit: str, metric: str,
                     group: Optional[str] = None) -> List:
        """过滤 None 后的数值序列（缺失不补零，也不进入配对统计）。"""
        out = []
        for group_name, value in self.series(unit, metric):
            if group is not None and group_name != group:
                continue
            if value is not None:
                out.append(value)
        return out

    def missing_count(self, unit: str, metric: str,
                      group: Optional[str] = None) -> int:
        total = valid = 0
        for group_name, value in self.series(unit, metric):
            if group is not None and group_name != group:
                continue
            total += 1
            if value is not None:
                valid += 1
        return total - valid


def compute(dataset: ResearchDataset) -> MetricsResult:
    """按统计单位计算注册表指标；缺失侧保持 None。"""
    # 函数行（分层描述 / PR 聚类；ΔCC 与 ΔLOC 配对资格解耦）
    function_rows: List[dict] = []
    func_by_pr: Dict[int, List[dict]] = {}
    for s in dataset.of("FUNCTION"):
        v = s.values
        if v.get("file_category") != CAT_PRODUCTION:
            continue
        paired_cc = bool(v.get("paired_cc"))
        paired_loc = bool(v.get("paired_loc"))
        row = dict(
            pr=s.pr, classification=s.classification, source=s.source,
            path=v["path"], file_category=v["file_category"],
            qualified_name=v["qualified_name"],
            change_type=v["change_type"], match_method=v["match_method"],
            before_cc=v.get("before_cc"), after_cc=v.get("after_cc"),
            delta_cc=v.get("delta_cc") if paired_cc else None,
            before_loc=v.get("before_loc"), after_loc=v.get("after_loc"),
            delta_loc=v.get("delta_loc") if paired_loc else None,
            before_sloc=v.get("before_sloc"), after_sloc=v.get("after_sloc"),
            delta_sloc=v.get("delta_sloc") if paired_loc else None,
            text_changed=v.get("text_changed"), logic_changed=v.get("logic_changed"),
            unmatched_reason=v.get("unmatched_reason"),
            paired_cc=paired_cc, paired_loc=paired_loc)
        function_rows.append(row)
        func_by_pr.setdefault(s.pr, []).append(row)

    # PR 行（RQ3 生产范围 + RQ2 变更前基线，仅生产函数/文件）
    pr_rows: List[dict] = []
    prod_files_by_pr: Dict[int, List[dict]] = {}
    for s in dataset.of("FILE"):
        prod_files_by_pr.setdefault(s.pr, []).append(s.values)
    for s in dataset.of("PR"):
        v = s.values
        fns = func_by_pr.get(s.pr, [])
        prod_fns = [f for f in fns if f["file_category"] == CAT_PRODUCTION]
        prod_files = prod_files_by_pr.get(s.pr, [])
        before_max_cc = _max_or_none(f["before_cc"] for f in prod_fns)
        after_max_cc = _max_or_none(f["after_cc"] for f in prod_fns)
        before_max_block_cc = _max_or_none(
            f["before_max_block_cc"] for f in prod_files)
        before_max_function_cc = _max_or_none(
            f["before_cc"] for f in prod_fns)
        pr_rows.append(dict(
            pr=s.pr, issues=list(s.issues), classification=s.classification,
            source=s.source, classification_source=s.source,
            merge_strategy=v.get("merge_strategy"),
            total_files=v.get("total_files"), total_churn=v.get("total_churn"),
            production_files=v.get("production_files"),
            production_added_lines=v.get("production_added_lines"),
            production_deleted_lines=v.get("production_deleted_lines"),
            production_churn=v.get("production_churn"),
            production_changed_functions=v.get("production_changed_functions"),
            test_files=v.get("test_files"), test_churn=v.get("test_churn"),
            test_changed_functions=v.get("test_changed_functions"),
            other_files=v.get("other_files"), other_churn=v.get("other_churn"),
            changed_files=v.get("changed_files"),
            changed_functions=v.get("changed_functions"),
            added_functions=v.get("added_functions"),
            deleted_functions=v.get("deleted_functions"),
            matched_functions=v.get("matched_functions"),
            before_max_cc=before_max_cc, after_max_cc=after_max_cc,
            delta_max_cc=_delta(after_max_cc, before_max_cc),
            before_max_block_cc=before_max_block_cc,
            before_max_function_cc=before_max_function_cc,
            has_before_baseline=before_max_cc is not None))

    # 文件行（RQ2 正式分母：仅生产文件）。各度量独立判有效（F05.1.1 / REV-10）：
    # 块 CC 可能与行数无关地缺失（如包入口、类型声明文件），行数有效不因无块 CC 被置空。
    file_rows: List[dict] = []
    for s in dataset.of("FILE"):
        v = s.values
        status_ok = v.get("analysis_status") == "OK"
        cc_ok = bool(status_ok and v.get("baseline_valid"))
        loc_ok = bool(status_ok and v.get("loc_valid"))
        file_rows.append(dict(
            pr=s.pr, classification=s.classification, source=s.source,
            path=v["path"], old_path=v["old_path"],
            file_category=v["file_category"],
            change_type=v["change_type"], analysis_status=v["analysis_status"],
            added_lines=v.get("added_lines"), deleted_lines=v.get("deleted_lines"),
            before_loc=v.get("before_loc") if loc_ok else None,
            before_sloc=v.get("before_sloc") if loc_ok else None,
            after_loc=v.get("after_loc") if status_ok else None,
            after_sloc=v.get("after_sloc") if status_ok else None,
            delta_loc=(v.get("delta_loc") if (loc_ok and v.get("after_loc") is not None)
                       else None),
            delta_sloc=(v.get("delta_sloc") if (loc_ok and v.get("after_sloc") is not None)
                        else None),
            before_max_block_cc=v.get("before_max_block_cc") if status_ok else None,
            before_max_function_cc=v.get("before_max_function_cc") if status_ok else None,
            baseline_reason=v.get("baseline_reason"),
            loc_reason=v.get("loc_reason"),
            cc_ok=cc_ok, loc_ok=loc_ok, ok=cc_ok))

    # Issue 行（RQ1 三集合事实）
    issue_rows: List[dict] = []
    for s in dataset.of("ISSUE"):
        v = s.values
        issue_rows.append(dict(
            issue=s.issues[0] if s.issues else 0, pr=s.pr,
            classification=s.classification, source=s.source,
            sample_set=s.sample_set, has_a_edge=bool(v.get("has_a_edge")),
            basis=v.get("basis"), reason=v.get("reason")))

    pr_rows.sort(key=lambda r: r["pr"])
    file_rows.sort(key=lambda r: (r["pr"], r["path"]))
    function_rows.sort(key=lambda r: (r["pr"], r["path"], r["qualified_name"],
                                       r["change_type"]))
    issue_rows.sort(key=lambda r: r["issue"])
    return MetricsResult(pr_rows=pr_rows, file_rows=file_rows,
                         function_rows=function_rows, issue_rows=issue_rows)


def metric_defs_for(rq: str) -> List[MetricDef]:
    return [m for m in METRICS.values() if m.rq == rq]


def paired_function_pairs(result: MetricsResult) -> List[dict]:
    """配对函数前后值列表（CC 与 LOC 配对分别标注）。"""
    return [r for r in result.function_rows
            if r["paired_cc"] or r["paired_loc"]]


def input_summary(input_obj: ResearchInput) -> dict:
    """供报告层复用的输入计数（只读）。"""
    return dict(changesets=len(input_obj.changesets), files=len(input_obj.files),
                functions=len(input_obj.functions))
