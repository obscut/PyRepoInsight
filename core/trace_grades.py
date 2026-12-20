"""F03.3 证据等级判定（docs/F03-plan.md §2 判定表；F03/1.2 增强）。

F03/1.1 口径（保留）：
A：有效关闭事件直接指向目标 PR（或关闭事件 SHA 与已验证落地 SHA 一致）、
   PR 已合并、落地范围 CONFIRMED、分类明确（BUG_FIX/FEATURE）、未撤销、
   时间与身份无冲突；
B：明确关闭引用（关闭事件或关闭关键词正文引用）并有对应 PR/提交记录，
   缺合并 / 落地 / 分类 / 直接关闭证据中任一环节；
C：普通提及、仅 cross-referenced 或普通正文引用，不推断修复；
CONFLICT：撤销（重新打开未解决）、关闭事件早于合并时间等矛盾；
UNKNOWN：无任何证据（占位，正常构建不会出现）。

F03/1.3 收紧（docs/F03.5-plan.md §3 决策表，A4.1 P0-01）：
- 只有【带事件时间】的 GraphQL 关闭执行者才能作为 A 级直接证据：
  - 带时间且窗口内的 CLOSER_PR 定位到边 PR → 满足「有效关闭事件直接指向目标 PR」；
  - 带时间且窗口内的 CLOSER_COMMIT 的 SHA 与已验证落地 SHA 一致 →
    满足「关闭事件 SHA 与已验证落地 SHA 一致」；
- 无事件时间的 CLOSING_ISSUES_REF / CLOSED_BY_PR_REF / CLOSER_PR /
  CLOSER_COMMIT 只是关联关系，观察窗口之后是否仍成立无法核实，
  最高 B（防观察窗口后的信息泄漏）；
- 带事件时间的 CLOSER_PR 合成 CLOSED 语义事件并入时间线，参与
  「最后有效关闭」判定（多关闭来源冲突不自动升级）；
- 事件时间在观察窗口之后的 GraphQL 证据排除（不参与任何判定）；
- 仅有正文 Fixes / 交叉引用仍最高 B（F03/1.1 不变）。

判定依据追加进 edge.reason（幂等：重跑先剥除旧后缀），
CONFLICT 的冲突原因单独存 conflict_reason。
"""
from __future__ import annotations

import re

from analysis.models import IssuePREdge
from core.trace_classify import classify_issue
from core.trace_events import SemanticEvent, closing_sequence, iter_semantic

_GRADE_SUFFIX_RE = re.compile(r"；等级 [ABCUNKNOWN]+：.*$")

_CLASSIFICATIONS_CLEAR = ("BUG_FIX", "FEATURE")

# 带事件时间的 GraphQL 关闭执行者（唯一可作 A 级直接证据的 PR 侧类型）
_DIRECT_PR_EVIDENCE = ("CLOSER_PR",)
# 无事件时间的 GraphQL 关闭关联（connection）：只证明关联关系，最高 B
_ASSOCIATION_EVIDENCE = ("CLOSING_ISSUES_REF", "CLOSED_BY_PR_REF")


def _timed_in_window(ev, window_end) -> bool:
    """事件时间存在且在观察窗口截止前（缺失时间不得冒充历史时间）。"""
    return ev.event_time is not None and not (
        window_end and ev.event_time >= window_end)


def _graphql_closers(edge, timeline):
    """带事件时间的 GraphQL 直接关闭证据 → 合成 CLOSED 语义事件。

    返回新列表（不修改共享时间线，同 Issue 多条边互不污染）；
    窗口之后的证据排除（附件 A-03：关闭事件发生在窗口之后 → 排除该事件）。
    """
    out = list(timeline)
    window_end = edge.run.collection_run.window_end
    for ev in edge.evidence.all():
        if ev.evidence_type != "CLOSER_PR" or ev.event_time is None:
            continue
        if window_end and ev.event_time >= window_end:
            continue
        out.append(SemanticEvent(
            kind="CLOSED", target_kind="issue",
            target_number=ev.locator.get("issue", 0),
            source_id=f"gql:{ev.pk}", source={},
            event_time=ev.event_time, timestamp_source="GRAPHQL",
            generated=False))
    return out


def _decide(edge, timeline, closer_commits, closer_prs=()) -> tuple:
    pr = edge.pr_snapshot
    evidence = list(edge.evidence.all())
    closing_events = [e for e in evidence
                      if e.evidence_type == "CLOSING_EVENT"]
    window_end = edge.run.collection_run.window_end
    # F03/1.3：只有带事件时间且在窗口内的 CLOSER_PR 可直接定位 PR；
    # 无时间的 CLOSER_PR / CLOSING_ISSUES_REF / CLOSED_BY_PR_REF 只是关联关系。
    timed_pr = [e for e in evidence
                if e.evidence_type in _DIRECT_PR_EVIDENCE
                and _timed_in_window(e, window_end)]
    untimed_pr = [e for e in evidence
                  if e.evidence_type in _DIRECT_PR_EVIDENCE
                  and not _timed_in_window(e, window_end)]
    association = [e for e in evidence
                   if e.evidence_type in _ASSOCIATION_EVIDENCE]
    closing_body = [e for e in evidence
                    if e.evidence_type == "BODY_REFERENCE"
                    and e.locator.get("closing")]
    plain = any(e.evidence_type in ("CROSS_REFERENCE", "BODY_REFERENCE")
                for e in evidence)
    landing = pr.landings.filter(run=edge.run).first()

    # closer_commits：{timed: set(sha), untimed: bool}（兼容直接传 set 的调用）
    if isinstance(closer_commits, dict):
        timed_commits = set(closer_commits.get("timed") or ())
        has_untimed_commit = bool(closer_commits.get("untimed"))
    else:
        timed_commits, has_untimed_commit = set(closer_commits or ()), False

    if edge.revoked:
        return ("CONFLICT", "Issue 关闭后重新打开未再关闭，链路撤销",
                "重新打开未解决")
    if pr.merged_at:
        for ev in closing_events:
            if ev.event_time and ev.event_time < pr.merged_at:
                return ("CONFLICT",
                        f"关闭事件 {ev.source_key} 早于 PR 合并时间",
                        "时间冲突：关闭早于合并")
    if not (closing_events or closing_body or timed_pr or untimed_pr
            or association or timed_commits or has_untimed_commit):
        if plain:
            return "C", "仅有普通引用/交叉引用，不推断修复", ""
        return "UNKNOWN", "无关联证据", ""

    deficiencies = []
    known, unknown = closing_sequence(timeline)
    latest = known[-1] if known else None

    # 直接关闭证据判定（F03/1.3，保留 F03/1.1 既有路径）：
    # 0) REST 时间线关闭事件（CLOSING_EVENT 由 commit_id 精确匹配 PR 合并 SHA 生成）
    #    且该事件为截点前最后有效关闭 → 直接定位该 PR；
    # 1) 带事件时间且在窗口内的 CLOSER_PR 定位边 PR；
    # 2) 带事件时间且在窗口内的 CLOSER_COMMIT 的 SHA 与已验证落地 SHA 一致。
    # 无事件时间的 GraphQL 证据最高 B，禁止升级 A。
    timeline_closing_ok = bool(closing_events) and not (
        unknown or not latest or latest.kind != "CLOSED"
        or not any(e.event_time == latest.event_time for e in closing_events)
        or any(e.kind == "REOPENED" and e.event_time == latest.event_time
               for e in known))
    direct_ok = bool(timed_pr) or timeline_closing_ok
    closer_commit_ok = False
    if not direct_ok and timed_commits:
        landed = set(landing.landed_commits or []) if landing else set()
        if landed and (timed_commits & landed):
            closer_commit_ok = True
        else:
            deficiencies.append("关闭提交 SHA 与已验证落地 SHA 不一致")

    if not (direct_ok or closer_commit_ok):
        reason = "无直接关闭证据定位该 PR"
        if association:
            reason += "（GraphQL 关闭关联无事件时间，最高 B）"
        elif untimed_pr:
            reason += "（GraphQL 关闭执行者缺少事件时间，最高 B）"
        elif has_untimed_commit and not timed_commits:
            reason += "（GraphQL 关闭提交缺少事件时间，最高 B）"
        deficiencies.append(reason)
        if closing_events and not timeline_closing_ok:
            deficiencies.append("最后有效关闭事件不明确或不属于该 PR")

    # 多关闭来源冲突（A-03「多个关闭来源冲突 → 保留冲突，禁止自动升级」）：
    # closer_prs 为该 Issue 全部带事件时间的 CLOSER_PR 证据（跨边汇总），
    # 最后有效关闭属于其他 PR，或同一 Issue 曾由多个 PR 关闭 → 不升级。
    timed_closers = [(t, n) for t, n in closer_prs if t is not None]
    if direct_ok and timed_closers:
        last_time = max(t for t, _ in timed_closers)
        last_prs = {n for t, n in timed_closers if t == last_time}
        if pr.number not in last_prs:
            deficiencies.append("最后有效关闭执行者与边 PR 不一致")
        elif len({n for _, n in timed_closers}) > 1:
            deficiencies.append("同一 Issue 存在多个关闭 PR，关闭来源冲突")

    if classify_issue(edge.issue_snapshot).needs_review:
        deficiencies.append("分类需复核")
    if not pr.merged_at:
        deficiencies.append("PR 未合并")
    if landing is None or landing.scope_status != "CONFIRMED":
        deficiencies.append("落地范围未确认")
    if edge.classification not in _CLASSIFICATIONS_CLEAR:
        deficiencies.append(f"分类不明确（{edge.classification}）")
    if pr.merged_at and window_end and pr.merged_at >= window_end:
        deficiencies.append("合并时间不在观察截止前")
    if not deficiencies:
        return "A", "关闭事件+PR 已合并+落地范围已核实+分类明确", ""
    return "B", "；".join(deficiencies), ""


def apply_grades(ctx) -> int:
    """对全部 Issue-PR 边执行等级判定并落库；返回边数。"""
    trace_run = ctx.trace_run
    edges = list(IssuePREdge.objects.filter(run=trace_run).select_related(
        "issue_snapshot", "pr_snapshot"))
    classes = {}
    for edge in edges:
        if edge.classification in _CLASSIFICATIONS_CLEAR and not edge.revoked:
            classes.setdefault(edge.pr_snapshot_id, set()).add(edge.classification)
    timelines = {}
    for event in iter_semantic(ctx.frozen.run, "issue"):
        timelines.setdefault(event.target_number, []).append(event)
    closer_commits: dict = {}
    window_end = ctx.frozen.run.window_end
    for ev in ctx.trace_run.evidence.filter(
            evidence_type="CLOSER_COMMIT", target_kind="issue"):
        sha = (ev.locator.get("sha") or "").lower()
        if not sha:
            continue
        slot = closer_commits.setdefault(
            ev.target_number, {"timed": set(), "untimed": False})
        if ev.event_time is None:
            slot["untimed"] = True
        elif not (window_end and ev.event_time >= window_end):
            slot["timed"].add(sha)
    # 该 Issue 全部带事件时间的 GraphQL 关闭执行者（跨边汇总，供冲突判定）
    closer_prs: dict = {}
    for ev in ctx.trace_run.evidence.filter(evidence_type="CLOSER_PR"):
        issue_no, pr_no = ev.locator.get("issue"), ev.locator.get("pr")
        if issue_no is None or pr_no is None:
            continue
        if ev.event_time is not None and window_end and ev.event_time >= window_end:
            continue
        closer_prs.setdefault(issue_no, []).append((ev.event_time, pr_no))
    count = 0
    for edge in edges:
        if len(classes.get(edge.pr_snapshot_id, ())) > 1:
            edge.classification = "MIXED"
            edge.classification_reason = "同一 PR 涉及相反类别"
            edge.save(update_fields=["classification", "classification_reason"])
        timeline = _graphql_closers(edge, timelines.get(edge.issue_snapshot.number, []))
        grade, basis, conflict = _decide(
            edge, timeline,
            closer_commits.get(edge.issue_snapshot.number,
                               {"timed": set(), "untimed": False}),
            closer_prs.get(edge.issue_snapshot.number, []))
        base_reason = _GRADE_SUFFIX_RE.sub("", edge.reason or "").rstrip("；")
        edge.grade = grade
        edge.conflict_reason = conflict
        edge.reason = f"{base_reason}；等级 {grade}：{basis}".strip("；")
        edge.save(update_fields=["grade", "conflict_reason", "reason"])
        count += 1
    return count
