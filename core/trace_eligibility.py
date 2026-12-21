"""F03→F04/F05 唯一共享准入策略（docs/F03-F04-contract-v1.md）。

F03 报告（exclusions.csv / f04_input）、F04 输入（build_input）与后续 F05
研究输入都必须通过本模块判定「合格边」，禁止各模块自行维护语义不同的筛选条件。

合格边（F04_ELIGIBLE）同时满足：
1. 等级 grade == "A"；
2. 未撤销 revoked == False；
3. 分类明确：classification ∈ {BUG_FIX, FEATURE}（MIXED / OTHER / UNCLASSIFIED 排除）；
4. 该 PR 的 Landing 存在且 scope_status == "CONFIRMED"；
5. Issue 唯一性：同一 Issue 在全部合格边中只对应一个 PR（多条 A 级 PR → 全部排除）。

保留「同一 PR 关联多个 Issue」：这些 Issue 各自唯一指向该 PR 时全部保留，
在 F04/F05 中按 PR 去重只计一次变更，同时保留完整 (PR, Issue) 映射。

排除记录按失败条件逐条列出（同一侧边可命中多个条件，分别成行，便于审计），
category 取值：
- `grade`：等级非 A；
- `revoked`：链路已撤销；
- `mixed`：分类为 MIXED（Bug/Feature 混合，单列复核）；
- `classification`：分类为 OTHER / UNCLASSIFIED（分类不明确）；
- `no_landing`：缺少 Landing 记录；
- `landing_status`：Landing 存在但 scope_status 非 CONFIRMED；
- `multi_pr`：同一 Issue 多条合格 A 级 PR，PR 不唯一。
"""
from __future__ import annotations

from collections import Counter
from dataclasses import dataclass
from typing import Dict, List, Optional

from analysis.models import IssuePREdge, Landing

RULE_VERSION = "F03-eligibility-1"
RESEARCH_CLASSIFICATIONS = ("BUG_FIX", "FEATURE")
GRADE_ORDER = {"A": 0, "B": 1, "C": 2, "UNKNOWN": 3, "CONFLICT": 4}


def is_research_edge(grade: str, revoked: bool,
                     classification: str) -> bool:
    """共享准入判定（F03 导出 / F04 输入 / F12 证据选择同源）：
    仅 A 级、未撤销、分类明确（BUG_FIX/FEATURE）的边为有效研究关联。"""
    return (grade == "A"
            and not revoked
            and classification in RESEARCH_CLASSIFICATIONS)


def parse_revoked(value) -> bool:
    """CSV/ORM 撤销标记统一解析：yes/true/1/y 为已撤销，其余为否。"""
    if isinstance(value, bool):
        return value
    if value is None:
        return False
    text = str(value).strip().lower()
    return text in ("yes", "true", "1", "y")


@dataclass(frozen=True)
class EligibleEdge:
    edge_id: int
    issue: int
    pr: int
    classification: str
    edge: object
    landing: object


def _base_ok(edge, landing) -> bool:
    return (is_research_edge(edge.grade, edge.revoked, edge.classification)
            and landing is not None
            and landing.scope_status == "CONFIRMED")


def _failure_reasons(edge, landing) -> List[tuple]:
    """逐条返回命中的准入失败条件（category, reason）。"""
    failures: List[tuple] = []
    if edge.grade != "A":
        failures.append(("grade", f"等级 {edge.grade} 非 A（F04 只接受 A 级链路）"))
    if edge.revoked:
        failures.append(("revoked",
                         f"链路已撤销：{edge.revoked_reason or '重新打开未解决'}"))
    if edge.classification not in RESEARCH_CLASSIFICATIONS:
        category = ("mixed" if edge.classification == "MIXED"
                    else "classification")
        failures.append((category,
                         f"分类 {edge.classification} 非 BUG_FIX/FEATURE（需分类明确）"))
    if landing is None:
        failures.append(("no_landing", "缺少 Landing 记录，无法核实落地范围"))
    elif landing.scope_status != "CONFIRMED":
        failures.append(("landing_status",
                         f"落地范围状态 {landing.scope_status}，非 CONFIRMED"
                         "（ROLLBACK 净范围为空，同样排除）"))
    if edge.conflict_reason:
        failures = [(cat, f"{reason}；冲突：{edge.conflict_reason}")
                    for cat, reason in failures]
    return failures


def evaluate(trace_run) -> dict:
    """只读评估 TraceRun 的合格边与排除原因（不写库）。

    返回 dict：
      eligible: List[EligibleEdge]（按 issue, pr 排序）
      excluded: List[dict(edge_id, issue, pr, category, reason)]
      multi_pr_issues: Dict[issue, List[pr]]（同 Issue 多条合格 A 级 PR）
    """
    edges = list(
        IssuePREdge.objects.filter(run=trace_run)
        .select_related("issue_snapshot", "pr_snapshot")
        .order_by("issue_snapshot__number", "pr_snapshot__number", "pk"))
    landings = {
        l.pr_snapshot_id: l
        for l in Landing.objects.filter(run=trace_run)
        .select_related("pr_snapshot").order_by("pk")
    }
    base_ok = []
    excluded: List[dict] = []
    for edge in edges:
        landing = landings.get(edge.pr_snapshot_id)
        failures = _failure_reasons(edge, landing)
        if not failures:
            base_ok.append((edge, landing))
            continue
        for category, reason in failures:
            excluded.append(dict(
                edge_id=edge.pk, issue=edge.issue_snapshot.number,
                pr=edge.pr_snapshot.number, category=category, reason=reason))

    prs_by_issue: Dict[int, List[int]] = {}
    for edge, _landing in base_ok:
        prs_by_issue.setdefault(edge.issue_snapshot.number, []).append(
            edge.pr_snapshot.number)
    multi_pr_issues = {
        issue: sorted(prs) for issue, prs in prs_by_issue.items()
        if len(set(prs)) > 1
    }

    eligible: List[EligibleEdge] = []
    for edge, landing in base_ok:
        issue_no = edge.issue_snapshot.number
        if issue_no in multi_pr_issues:
            excluded.append(dict(
                edge_id=edge.pk, issue=issue_no, pr=edge.pr_snapshot.number,
                category="multi_pr",
                reason=(f"同一 Issue 多条 A 级链"
                        f"（{', '.join(f'issue#{issue_no}-pr#{p}' for p in multi_pr_issues[issue_no])}），"
                        "PR 不唯一，需人工复核")))
            continue
        eligible.append(EligibleEdge(
            edge_id=edge.pk, issue=issue_no, pr=edge.pr_snapshot.number,
            classification=edge.classification, edge=edge, landing=landing))

    eligible.sort(key=lambda e: (e.issue, e.pr, e.edge_id))
    excluded.sort(key=lambda d: (d["issue"], d["pr"], d["category"], d["reason"]))
    return dict(eligible=eligible, excluded=excluded,
                multi_pr_issues=multi_pr_issues)


def eligible_edges(trace_run) -> List[EligibleEdge]:
    return evaluate(trace_run)["eligible"]


def eligible_issue_prs(trace_run) -> Dict[int, set]:
    """Issue 编号 → 合格 PR 编号集合（供 F05 回填实际入选 (PR, Issue)）。"""
    out: Dict[int, set] = {}
    for e in eligible_edges(trace_run):
        out.setdefault(e.issue, set()).add(e.pr)
    return out
