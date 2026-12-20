"""F03.2 证据边构建：语义事件与引用解析 → TraceEvidence → IssuePREdge
（docs/F03-plan.md §2「先解析来源边，再聚合同一对象对」）。

- 关闭事件：Issue 时间线 closed.commit_id 与 PR observed_merge_sha 精确匹配
  （小写、完整 40 位）→ CLOSING_EVENT 证据与 Issue-PR 边；
- 交叉引用：cross-referenced 事件来源（同仓 + 编号可核实）→ CROSS_REFERENCE；
  跨仓、归属未知、对象缺失 → 补采清单（绝不借用同号对象）；
- 正文引用：Issue/PR 正文 BODY_REFERENCE（忽略代码块/引用块/否定句），
  裸 #n 对照快照消歧（Issue 与 PR 共用编号序列）；
- 重开撤销：关闭后重开且未再关闭 → 边置 revoked；时间未知条目 → 复核标记；
- 成员边：PullRequestCommit → PRCommitEdge(PR_MEMBER)，来源保留，
  不以成员 SHA 代替落地 SHA（F03.3）；
- 幂等：全部 get_or_create，同一 TraceRun 重复执行不产生新行、
  不重复计数（F03.2 退出条件）。
"""
from __future__ import annotations

import hashlib
import json
from collections import defaultdict
from typing import Dict, List, Optional

from analysis.models import (
    ClosingEvidence,
    IssueSnapshot,
    IssuePREdge,
    PRCommitEdge,
    PullRequestCommit,
    PullRequestSnapshot,
    TraceEvidence,
    TraceRun,
)
from core.trace_classify import classify_edge, classify_issue
from core.trace_events import iter_semantic, last_effective_closing
from core.trace_refs import Reference, scan_references


def locator_hash(locator: dict) -> str:
    return hashlib.sha256(json.dumps(
        locator, sort_keys=True, separators=(",", ":"),
        default=str).encode()).hexdigest()


def member_membership(pr: PullRequestSnapshot) -> str:
    """PR 成员提交完整性（B5-02 声明数与实际数对比），F03.3 落地验证消费。"""
    ev = pr.collection_evidence.filter(
        collection_method="PR_COMMITS_API").first()
    if ev is None:
        return "NO_DATA"
    return ev.coverage_status or "NO_DATA"


def membership_truncated(pr: PullRequestSnapshot) -> bool:
    """250 条上限等残缺成员检测：声明数大于实际采集数。"""
    return member_membership(pr) == "TRUNCATED"


def _record_evidence(trace_run: TraceRun, *, evidence_type: str,
                     source_stream: str, target_kind: str,
                     target_number: Optional[int], source_key: str,
                     locator: dict, event_time=None,
                     match_span: Optional[dict] = None) -> TraceEvidence:
    return TraceEvidence.objects.get_or_create(
        run=trace_run, evidence_type=evidence_type,
        source_stream=source_stream, source_key=source_key,
        locator_hash=locator_hash(locator),
        defaults=dict(target_kind=target_kind, target_number=target_number,
                      locator=locator, match_span=match_span or {},
                      event_time=event_time))[0]


def _snapshot_key(snapshot) -> str:
    return snapshot.node_id or f"{snapshot.__class__.__name__}:{snapshot.pk}"


class EdgeBuilder:
    """一次 TraceRun 会话的证据边构建器（幂等，可重复调用）。"""

    def __init__(self, ctx):
        self.ctx = ctx
        self.trace_run: TraceRun = ctx.trace_run
        self.run = ctx.frozen.run
        self.repo_owner, self.repo_name = self.run.repository.slug.split("/")
        self.gaps = ctx.gaps
        # (issue_pk, pr_pk) -> [TraceEvidence]
        self.pairs: Dict[tuple, List[TraceEvidence]] = defaultdict(list)
        self.issues = {
            i.number: i for i in IssueSnapshot.objects.filter(
                run=self.run, is_pull_request=False).order_by("number")}
        self.prs = {
            p.number: p for p in PullRequestSnapshot.objects.filter(
                run=self.run).order_by("number")}
        self.merge_sha_to_pr = {}
        for pr in self.prs.values():
            sha = (pr.observed_merge_sha or "").lower()
            if sha:
                # 同一个 SHA 对应多个 PR 时不能按遍历顺序任取一个。
                self.merge_sha_to_pr[sha] = None if sha in self.merge_sha_to_pr else pr
        self.issue_class_cache: Dict[int, object] = {}

    # ------------------------------------------------------------------
    def build(self) -> dict:
        self.build_member_edges()
        self.build_event_edges()
        self.build_body_edges()
        self.build_graphql_edges()
        edges = self.aggregate_edges()
        return dict(
            member_edges=PRCommitEdge.objects.filter(
                run=self.trace_run, role="PR_MEMBER").count(),
            evidence=TraceEvidence.objects.filter(run=self.trace_run).count(),
            edges=edges,
            gaps=self.gaps.as_dict(),
        )

    # ------------------------------------------------------------------
    def build_graphql_edges(self):
        """F03.5/F03.1.3：ClosingEvidence（F02.2 GraphQL 补采）→ TraceEvidence 与边。

        - CLOSER_PR / CLOSING_ISSUES_REF / CLOSED_BY_PR_REF：定位 PR，
          进 pairs 与证据行（事件时间仅 CLOSER_PR 有；无时间者最高 B，
          等级判定在 core/trace_grades.py）；
        - CLOSER_COMMIT：SHA 定位在 F03.3 与已验证落地 SHA 比对，
          此处仅建证据行（target_kind=issue），不挂边；
        - A4.1 P0-03：关联对象所属仓库必须与本次采集仓库一致；跨仓单独记入
          gaps.cross_repo_references，缺少所属仓库记入 gaps.unowned_references，
          绝不借用本仓库同号 Issue/PR；
        - 补采对象不在快照（issue/pr 缺失）→ 补采清单，绝不借用同号对象。
        """
        self_repo = self.run.repository.slug.lower()
        for row in ClosingEvidence.objects.filter(
                run=self.run, availability_status="AVAILABLE").order_by("pk"):
            # A-03：关闭事件发生在观察窗口之后 → 排除该事件（不参与任何判定）
            if row.event_at is not None and self.run.window_end \
                    and row.event_at >= self.run.window_end:
                self.gaps.missing_closing_events.append(dict(
                    target_kind="issue", target_number=row.issue_number,
                    via=f"evidence_graphql {row.source}",
                    reason="关闭证据事件时间在观察窗口截止之后，排除该事件"))
                continue
            # A4.1 P0-03：关联对象身份 = 仓库 + 编号，缺一不可
            if row.evidence_type == "CLOSING_ISSUES_REF":
                rel_kind, rel_number = "issue", row.issue_number
            elif row.evidence_type in ("CLOSED_BY_PR_REF", "CLOSER_PR"):
                rel_kind, rel_number = "pr", row.pr_number
            else:  # CLOSER_COMMIT：关联对象是提交
                rel_kind, rel_number = "commit", None
            rel_repo = (row.related_repository or "").strip()
            if not rel_repo:
                self.gaps.unowned_references.append(dict(
                    evidence_type=row.evidence_type, target_kind=rel_kind,
                    target_number=rel_number,
                    via=f"evidence_graphql {row.source}",
                    reason="GraphQL 关闭证据缺少关联对象所属仓库，"
                           "禁止借用本仓库同号对象"))
                continue
            if rel_repo.lower() != self_repo:
                self.gaps.cross_repo_references.append(dict(
                    evidence_type=row.evidence_type, target_kind=rel_kind,
                    target_repo=rel_repo, target_number=rel_number,
                    via=f"evidence_graphql {row.source}",
                    reason=f"GraphQL 关闭证据指向其他仓库 {rel_repo}，需补采该仓库"))
                continue
            if row.evidence_type == "CLOSER_COMMIT":
                if row.issue_number not in self.issues:
                    self.gaps.missing_referenced_objects.append(dict(
                        target_kind="issue", target_number=row.issue_number,
                        via=f"evidence_graphql {row.source}",
                        reason="GraphQL 关闭提交证据的 Issue 不在采集快照中"))
                    continue
                _record_evidence(
                    self.trace_run, evidence_type="CLOSER_COMMIT",
                    source_stream="evidence_graphql", target_kind="issue",
                    target_number=row.issue_number,
                    source_key=f"gql:{row.pk}",
                    locator={"event": "closer", "sha": row.commit_sha,
                             "issue": row.issue_number},
                    event_time=row.event_at)
                continue
            if row.issue_number not in self.issues:
                self.gaps.missing_referenced_objects.append(dict(
                    target_kind="issue", target_number=row.issue_number,
                    via=f"evidence_graphql {row.source}",
                    reason="GraphQL 关闭证据的 Issue 不在采集快照中"))
                continue
            if row.pr_number not in self.prs:
                self.gaps.missing_referenced_objects.append(dict(
                    target_kind="pr", target_number=row.pr_number,
                    via=f"evidence_graphql {row.source}",
                    reason="GraphQL 关闭证据的 PR 不在采集快照中"))
                continue
            issue = self.issues[row.issue_number]
            pr = self.prs[row.pr_number]
            evid = _record_evidence(
                self.trace_run, evidence_type=row.evidence_type,
                source_stream="evidence_graphql", target_kind="pr",
                target_number=row.pr_number, source_key=f"gql:{row.pk}",
                locator={"event": "closer" if row.evidence_type == "CLOSER_PR"
                         else row.evidence_type.lower(),
                         "pr": row.pr_number, "issue": row.issue_number},
                event_time=row.event_at)
            self.pairs[(issue.pk, pr.pk)].append(evid)

    # ------------------------------------------------------------------
    def build_member_edges(self):
        for row in PullRequestCommit.objects.filter(run=self.run).select_related("pr"):
            PRCommitEdge.objects.get_or_create(
                run=self.trace_run, pr_snapshot=row.pr, sha=row.sha,
                role="PR_MEMBER", defaults={"source": row.source})

    # ------------------------------------------------------------------
    def build_event_edges(self):
        events_by_target = defaultdict(list)
        for ev in iter_semantic(self.run):
            events_by_target[(ev.target_kind, ev.target_number)].append(ev)

        revoke: Dict[int, str] = {}
        review: Dict[int, str] = {}
        for number, issue in self.issues.items():
            evs = events_by_target.get(("issue", number), [])
            for ev in evs:
                if ev.kind != "CLOSED":
                    continue
                sha = (ev.source.get("commit_id") or "").lower()
                if len(sha) != 40:
                    continue
                pr = self.merge_sha_to_pr.get(sha)
                if pr is None:
                    self.gaps.missing_referenced_objects.append(dict(
                        target_kind="pr", target_number=None,
                        via=f"issue #{number} 关闭事件 commit {sha[:12]}",
                        reason="关闭事件 commit 无法对应任何已采集 PR"))
                    continue
                evid = _record_evidence(
                    self.trace_run, evidence_type="CLOSING_EVENT",
                    source_stream="issue_timeline", target_kind="pr",
                    target_number=pr.number, source_key=ev.source_id,
                    locator={"event": "closed", "commit_id": sha,
                             "issue": number},
                    event_time=ev.event_time)
                self.pairs[(issue.pk, pr.pk)].append(evid)
            closing = last_effective_closing(evs)
            if closing["closed"] is False:
                revoke[issue.pk] = "Issue 关闭后重新打开且未再关闭，链路撤销"
            elif closing["review_needed"]:
                review[issue.pk] = "关闭/重开事件存在时间未知条目，截点顺序需人工复核"

        for (kind, number), evs in events_by_target.items():
            if kind not in ("issue", "pr"):
                continue
            for ev in evs:
                if ev.kind != "CROSS_REFERENCED":
                    continue
                self._handle_cross_reference(kind, number, ev)

        self.revoke = revoke
        self.review = review

    def _handle_cross_reference(self, kind: str, number: int, ev):
        src = ev.source
        src_number = src.get("number")
        if src_number is None:
            self.gaps.unowned_references.append(dict(
                target_number=number, via=ev.source_id,
                reason="交叉引用事件缺少来源编号，禁止借用同号对象"))
            return
        owner = (src.get("owner") or "").lower()
        name = (src.get("name") or "").lower()
        if not owner or not name:
            self.gaps.unowned_references.append(dict(
                target_number=number, source_number=src_number,
                via=ev.source_id,
                reason="交叉引用事件缺少来源仓库信息，禁止借用同号对象"))
            return
        if (owner, name) != (self.repo_owner.lower(), self.repo_name.lower()):
            self.gaps.cross_repo_references.append(dict(
                evidence_type="CROSS_REFERENCE",
                target_repo=f"{owner}/{name}", target_number=src_number,
                via=ev.source_id,
                reason=f"交叉引用指向其他仓库 {owner}/{name}，需补采该仓库"))
            return
        src_type = src.get("source_type") or ""
        stream = "issue_timeline" if kind == "issue" else "pr_timeline"
        locator = {"event": "cross-referenced", "source_type": src_type,
                   "source_number": src_number, "target_number": number,
                   "target_kind": kind}
        if src_type == "pull_request":
            pr = self.prs.get(src_number)
            if pr is None:
                self.gaps.missing_referenced_objects.append(dict(
                    target_kind="pr", target_number=src_number,
                    via=ev.source_id,
                    reason=f"交叉引用来源 PR #{src_number} 不在采集快照中"))
                return
            evid = _record_evidence(
                self.trace_run, evidence_type="CROSS_REFERENCE",
                source_stream=stream, target_kind="pr",
                target_number=src_number, source_key=ev.source_id,
                locator=locator, event_time=ev.event_time)
            if kind == "issue" and number in self.issues:
                self.pairs[(self.issues[number].pk, pr.pk)].append(evid)
            elif kind == "pr":
                # PR 交叉引用 PR：无 Issue-PR 边，仅保留证据
                pass
        elif src_type == "issue":
            issue = self.issues.get(src_number)
            if issue is None:
                self.gaps.missing_referenced_objects.append(dict(
                    target_kind="issue", target_number=src_number,
                    via=ev.source_id,
                    reason=f"交叉引用来源 Issue #{src_number} 不在采集快照中"))
                return
            evid = _record_evidence(
                self.trace_run, evidence_type="CROSS_REFERENCE",
                source_stream=stream, target_kind="issue",
                target_number=src_number, source_key=ev.source_id,
                locator=locator, event_time=ev.event_time)
            if kind == "pr" and number in self.prs:
                self.pairs[(issue.pk, self.prs[number].pk)].append(evid)

    # ------------------------------------------------------------------
    def build_body_edges(self):
        for number, issue in self.issues.items():
            for ref in scan_references(issue.body, self.repo_owner, self.repo_name):
                self._handle_body_ref(ref, host_kind="issue", host_number=number)
        for number, pr in self.prs.items():
            for ref in scan_references(pr.body, self.repo_owner, self.repo_name):
                self._handle_body_ref(ref, host_kind="pr", host_number=number)

    def _handle_body_ref(self, ref: Reference, *, host_kind: str, host_number: int):
        if ref.negated or ref.kind == "commit":
            return
        if (ref.owner.lower(), ref.name.lower()) != \
                (self.repo_owner.lower(), self.repo_name.lower()):
            self.gaps.cross_repo_references.append(dict(
                evidence_type="BODY_REFERENCE",
                target_repo=ref.slug, target_number=ref.number,
                via=f"{host_kind} #{host_number} 正文",
                reason=f"正文显式引用其他仓库 {ref.slug}，需补采该仓库"))
            return
        resolved = self._resolve(ref)
        if resolved is None:
            self.gaps.missing_referenced_objects.append(dict(
                target_kind=ref.kind or "unknown", target_number=ref.number,
                via=f"{host_kind} #{host_number} 正文",
                reason=f"正文引用 #{ref.number} 不在采集快照中"))
            return
        target_kind, target_snapshot = resolved
        if target_kind == host_kind and target_snapshot.number == host_number:
            return  # 自引用不产生证据
        stream = "issues" if host_kind == "issue" else "pull_requests"
        host = self.issues[host_number] if host_kind == "issue" else self.prs[host_number]
        locator = {"path": ["body"], "ref": ref.raw,
                   "number": ref.number,
                   "explicit_kind": ref.kind or "any",
                   "closing": ref.closing, "keyword": ref.keyword}
        evid = _record_evidence(
            self.trace_run, evidence_type="BODY_REFERENCE",
            source_stream=stream, target_kind=target_kind,
            target_number=target_snapshot.number,
            source_key=_snapshot_key(host), locator=locator,
            match_span={"start": ref.start, "end": ref.end})
        if host_kind == "issue" and target_kind == "pr":
            self.pairs[(host.pk, target_snapshot.pk)].append(evid)
        elif host_kind == "pr" and target_kind == "issue":
            self.pairs[(target_snapshot.pk, host.pk)].append(evid)

    def _resolve(self, ref: Reference):
        if ref.kind == "pr":
            return ("pr", self.prs[ref.number]) if ref.number in self.prs else None
        if ref.kind == "issue":
            return ("issue", self.issues[ref.number]) if ref.number in self.issues else None
        if ref.number in self.prs:
            return ("pr", self.prs[ref.number])
        if ref.number in self.issues:
            return ("issue", self.issues[ref.number])
        return None

    # ------------------------------------------------------------------
    def aggregate_edges(self) -> int:
        for (issue_pk, pr_pk), evids in sorted(self.pairs.items()):
            issue = IssueSnapshot.objects.get(pk=issue_pk)
            pr = PullRequestSnapshot.objects.get(pk=pr_pk)
            edge, _ = IssuePREdge.objects.get_or_create(
                run=self.trace_run, issue_snapshot=issue, pr_snapshot=pr)
            edge.evidence.set(evids)
            edge.reason = self._reason(evids, issue, pr)
            edge.revoked = issue_pk in self.revoke
            edge.revoked_reason = self.revoke.get(issue_pk, "")
            if issue_pk in self.review:
                edge.reason += f"；{self.review[issue_pk]}"
            self._apply_classification(edge, issue, pr)
            edge.save()
        return IssuePREdge.objects.filter(run=self.trace_run).count()

    def _reason(self, evids, issue, pr) -> str:
        parts = []
        for evid in sorted(evids, key=lambda e: (e.evidence_type, e.source_stream,
                                                 e.locator_hash)):
            if evid.evidence_type == "CLOSING_EVENT":
                parts.append(f"关闭事件定位 PR #{pr.number}")
            elif evid.evidence_type == "CLOSER_PR":
                parts.append("GraphQL 关闭执行者定位该 PR")
            elif evid.evidence_type in ("CLOSING_ISSUES_REF", "CLOSED_BY_PR_REF"):
                parts.append("GraphQL 关闭关联定位该 PR")
            elif evid.evidence_type == "CROSS_REFERENCE":
                parts.append(f"交叉引用（{evid.source_stream}）")
            elif evid.evidence_type == "BODY_REFERENCE":
                closing = "（关闭关键词）" if evid.locator.get("closing") else ""
                parts.append(f"正文引用{closing}")
            else:
                parts.append(evid.evidence_type)
        return "；".join(dict.fromkeys(parts))

    def _apply_classification(self, edge, issue, pr):
        issue_class = self.issue_class_cache.get(issue.pk)
        if issue_class is None:
            issue_class = classify_issue(issue)
            self.issue_class_cache[issue.pk] = issue_class
        chain = classify_edge(issue, pr, issue_class)
        edge.classification = chain.category
        edge.classification_reason = "；".join(
            f"{b.get('source')}:{b.get('value')}" for b in chain.basis)
        if chain.needs_review:
            edge.classification_reason += "；需人工复核"
        self._record_label_evidence(edge, chain.basis)

    def _record_label_evidence(self, edge, basis):
        """标签判定依据 → LABEL 证据行（判断依据可回溯）。"""
        for item in basis:
            if item.get("source") != "label":
                continue
            side = item.get("side", "issue")
            if side == "pr":
                target_kind, target_number, snapshot = (
                    "pr", edge.pr_snapshot.number, edge.pr_snapshot)
            else:
                target_kind, target_number, snapshot = (
                    "issue", edge.issue_snapshot.number, edge.issue_snapshot)
            evid = _record_evidence(
                self.trace_run, evidence_type="LABEL",
                source_stream=("pull_requests" if side == "pr" else "issues"),
                target_kind=target_kind, target_number=target_number,
                source_key=_snapshot_key(snapshot),
                locator={"label": item.get("value"), "role": item.get("role")})
            edge.evidence.add(evid)


def build(ctx) -> dict:
    """入口：对已 begin() 的 TraceContext 执行证据边构建。"""
    assert ctx.trace_run is not None, "必须先 ctx.begin()"
    return EdgeBuilder(ctx).build()
