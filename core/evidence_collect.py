"""F02.2 关联证据补采（docs/F02.2-evidence-design.md §6，A2）。

GraphQL 三个直接关闭数据源 → ClosingEvidence（F02 只存事实，不判级）：
- PullRequest.closingIssuesReferences → CLOSING_ISSUES_REF（PR 侧关闭关联）；
- Issue.closedByPullRequestsReferences(includeClosedPrs: true) → CLOSED_BY_PR_REF
  （Issue 侧反查；默认口径会漏部分关联，必须显式 includeClosedPrs）；
- Issue.timelineItems(CLOSED_EVENT).closer → CLOSER_PR / CLOSER_COMMIT
  （关闭执行者；closer 可为 null，手动关闭不得冒充 PR 关闭）。

原则：
- 补采挂既有冻结 CollectionRun：新表 + 新审计页，不改该 Run 任何既有行；
  证据清单（core/evidence_manifest.py）摘要构成独立、可追溯的新输入版本，
  TraceRun 以「F02 回执 SHA + 证据清单 SHA + 规则版本」确定运行身份；
- 事件时间缺失（event_at=None）绝不用采集时间冒充历史时间；
- 关联对象身份 = 所属仓库 + 编号：三个查询都取 repository.nameWithOwner
  落 related_repository；空值表示归属未知，F03 不得借用本仓库同号对象；
- ClosedEvent 取全局 node id 落 event_node_id：同一 PR 多次关闭（关闭→重开→
  再关闭）各自成行，重复采集按同键幂等合并；
- 幂等：同键 get_or_create，重复执行不产生新行；
- 原始响应沿用 record_page 落盘（file: 可回放）与 SHA-256 摘要；
- 限流/权限/失败落负向可用性行（availability_status），GraphQL 部分失败
  不得伪装成完整。
"""
from __future__ import annotations

from typing import Optional

from django.utils import timezone as dj_timezone

from analysis.models import ClosingEvidence
from core.collector import Collector
from core.github_client import Forbidden, GitHubError, RateLimited

STREAM_EVIDENCE = "evidence_graphql"

# 分页：GitHub GraphQL 不接受显式 null 的 after，cursor 直接内插字符串字面量
# （cursor 来自 GitHub 响应，无注入面）。
_CLOSING_ISSUES_TMPL = """
query($owner: String!, $name: String!, $number: Int!) {
  repository(owner: $owner, name: $name) {
    pullRequest(number: $number) {
      number
      closingIssuesReferences(first: 100%(after)s) {
        totalCount
        nodes { number repository { nameWithOwner } }
        pageInfo { hasNextPage endCursor }
      }
    }
  }
}
"""

_CLOSED_BY_TMPL = """
query($owner: String!, $name: String!, $number: Int!) {
  repository(owner: $owner, name: $name) {
    issue(number: $number) {
      number
      closedByPullRequestsReferences(first: 100, includeClosedPrs: true%(after)s) {
        totalCount
        nodes { number repository { nameWithOwner } }
        pageInfo { hasNextPage endCursor }
      }
    }
  }
}
"""

_CLOSED_EVENT_TMPL = """
query($owner: String!, $name: String!, $number: Int!) {
  repository(owner: $owner, name: $name) {
    issue(number: $number) {
      number
      timelineItems(first: 100, itemTypes: [CLOSED_EVENT]%(after)s) {
        totalCount
        nodes {
          __typename
          ... on ClosedEvent {
            id
            createdAt
            actor { login }
            closer { __typename
              ... on PullRequest { number repository { nameWithOwner } }
              ... on Commit { oid repository { nameWithOwner } }
            }
          }
        }
        pageInfo { hasNextPage endCursor }
      }
    }
  }
}
"""


def _node_repo(node: dict) -> str:
    """关联对象所属仓库 owner/name（缺省空串=归属未知，绝不默认本仓库）。"""
    repo = (node or {}).get("repository") or {}
    return (repo.get("nameWithOwner") or "").strip()


def _query(tmpl: str, cursor: str) -> str:
    after = f', after: "{cursor}"' if cursor else ""
    return tmpl % {"after": after}


def _page_info(conn: dict) -> tuple:
    pi = conn.get("pageInfo") or {}
    return bool(pi.get("hasNextPage")), pi.get("endCursor") or ""


class ClosingEvidenceCollector(Collector):
    """GraphQL 直接关闭证据补采（只读，幂等，可断点续采）。"""

    STREAM = STREAM_EVIDENCE

    def collect(self, owner: str, name: str) -> dict:
        prs = list(self.run.pr_snapshots.filter(merged_at__isnull=False)
                   .order_by("number"))
        issues = list(self.run.issue_snapshots.filter(
            is_pull_request=False, closed_at__isnull=False).order_by("number"))
        stats = dict(prs=len(prs), issues=len(issues), evidence=0)
        for pr in prs:
            try:
                stats["evidence"] += self.collect_pr(owner, name, pr)
            except RateLimited:
                raise
        for issue in issues:
            try:
                stats["evidence"] += self.collect_issue(owner, name, issue)
            except RateLimited:
                raise
        return stats

    # ------------------------------------------------------------------
    def collect_pr(self, owner: str, name: str, pr) -> int:
        """closingIssuesReferences 全分页 → CLOSING_ISSUES_REF 行。"""
        target_key = f"{owner}/{name}#pr{pr.number}#closing_issues"
        return self._collect_connection(
            owner, name, pr.number, target_key, _CLOSING_ISSUES_TMPL,
            node_path=("repository", "pullRequest", "closingIssuesReferences"),
            evidence_type="CLOSING_ISSUES_REF", object_side="pr")

    def collect_issue(self, owner: str, name: str, issue) -> int:
        """closedByPullRequestsReferences + CLOSED_EVENT closer → 证据行。"""
        count = 0
        target_key = f"{owner}/{name}#issue{issue.number}#closed_by"
        count += self._collect_connection(
            owner, name, issue.number, target_key, _CLOSED_BY_TMPL,
            node_path=("repository", "issue", "closedByPullRequestsReferences"),
            evidence_type="CLOSED_BY_PR_REF", object_side="issue")
        target_key = f"{owner}/{name}#issue{issue.number}#closed_event"
        count += self._collect_closed_events(owner, name, issue.number, target_key)
        return count

    # ------------------------------------------------------------------
    def _collect_connection(self, owner, name, number, target_key, tmpl,
                            node_path, evidence_type, object_side) -> int:
        """分页收集 connection（closingIssuesReferences / closedBy）。

        分页异常必须覆盖到逐页迭代本身（_paginate_graphql 是生成器，异常在
        迭代时抛出）：限流向上抛并把重置时间记入 Checkpoint；权限不足/失败
        落负向可用性行。已采到的页保留为 AVAILABLE 证据行，失败另记一行，
        绝不把部分失败伪装成完整。
        """
        count = 0
        try:
            for nodes, resp in self._paginate_graphql(
                    owner, name, number, target_key, tmpl, node_path):
                for node in nodes:
                    target_no = (node or {}).get("number")
                    if target_no is None:
                        continue
                    self._record_evidence(
                        evidence_type=evidence_type,
                        issue_number=target_no if object_side == "pr" else number,
                        pr_number=number if object_side == "pr" else target_no,
                        closer_type="PullRequest", event_at=None,
                        source=f"GRAPHQL/{evidence_type}",
                        payload_hash=resp.body_hash,
                        related_repository=_node_repo(node))
                    count += 1
        except RateLimited as exc:
            self.handle_rate_limit(self.STREAM, target_key, exc)
            raise
        except Forbidden:
            self._record_availability(
                evidence_type, object_side, number, None, "ACCESS_DENIED")
            return count
        except GitHubError:
            self._record_availability(
                evidence_type, object_side, number, None, "FAILED")
            return count
        if count == 0:
            self._record_availability(
                evidence_type, object_side, number, None, "EMPTY")
        return count

    def _collect_closed_events(self, owner, name, number, target_key) -> int:
        """CLOSED_EVENT.closer 分页 → CLOSER_PR / CLOSER_COMMIT 行。"""
        count = 0
        try:
            for nodes, resp in self._paginate_graphql(
                    owner, name, number, target_key, _CLOSED_EVENT_TMPL,
                    ("repository", "issue", "timelineItems")):
                for node in nodes:
                    closer = node.get("closer") or {}
                    kind = closer.get("__typename")
                    created = node.get("createdAt")
                    # A4.1 P0-04：ClosedEvent 全局 node id 区分同一 PR 多次关闭事件
                    event_id = node.get("id") or ""
                    closer_repo = _node_repo(closer)
                    if kind == "PullRequest":
                        pr_no = closer.get("number")
                        if pr_no is None:
                            continue
                        self._record_evidence(
                            evidence_type="CLOSER_PR",
                            issue_number=number, pr_number=pr_no,
                            closer_type="PullRequest",
                            event_at=self._parse_event_time(created),
                            source="GRAPHQL/CLOSED_EVENT",
                            payload_hash=resp.body_hash,
                            related_repository=closer_repo,
                            event_node_id=event_id)
                        count += 1
                    elif kind == "Commit":
                        sha = (closer.get("oid") or "").lower()
                        if not sha:
                            continue
                        self._record_evidence(
                            evidence_type="CLOSER_COMMIT",
                            issue_number=number, pr_number=None,
                            closer_type="Commit", commit_sha=sha,
                            event_at=self._parse_event_time(created),
                            source="GRAPHQL/CLOSED_EVENT",
                            payload_hash=resp.body_hash,
                            related_repository=closer_repo,
                            event_node_id=event_id)
                        count += 1
                    # closer 为 null（手动关闭等）：只记录时间线事实于审计页，
                    # 不产生证据行、不冒充 PR 关闭。
        except RateLimited as exc:
            self.handle_rate_limit(self.STREAM, target_key, exc)
            raise
        except Forbidden:
            self._record_availability("CLOSER", "issue", number, None,
                                      "ACCESS_DENIED")
            return count
        except GitHubError:
            self._record_availability("CLOSER", "issue", number, None, "FAILED")
            return count
        if count == 0:
            self._record_availability("CLOSER", "issue", number, None, "EMPTY")
        return count

    # ------------------------------------------------------------------
    def _paginate_graphql(self, owner, name, number, target_key, tmpl,
                          node_path):
        """按 GraphQL pageInfo 分页，逐页 yield (节点列表, ApiResponse)。"""
        cursor = ""
        page_index = self.get_page_start(self.STREAM, target_key)
        while True:
            resp = self.client.graphql(
                _query(tmpl, cursor),
                variables={"owner": owner, "name": name, "number": number})
            self.record_page(self.STREAM, target_key, page_index, resp,
                             cursor=cursor)
            data = resp.json()
            if data.get("errors"):
                raise GitHubError("graphql errors")
            node = ((data.get("data") or {}).get("repository") or {})
            for step in node_path[1:]:
                node = (node or {}).get(step) or {}
            nodes = node.get("nodes") or []
            has_next, cursor = _page_info(node)
            yield nodes, resp
            if not has_next:
                return
            page_index += 1

    @staticmethod
    def _parse_event_time(value: Optional[str]):
        if not value:
            return None
        from core.collector import _parse_iso
        return _parse_iso(value)

    # ------------------------------------------------------------------
    def _record_evidence(self, *, evidence_type: str, issue_number: int,
                         pr_number: Optional[int], closer_type: str,
                         event_at, source: str, payload_hash: str,
                         commit_sha: str = "", event_node_id: str = "",
                         related_repository: str = ""):
        ClosingEvidence.objects.get_or_create(
            run=self.run, repository=self.run.repository,
            evidence_type=evidence_type,
            issue_number=issue_number, pr_number=pr_number,
            commit_sha=commit_sha, event_node_id=event_node_id,
            related_repository=related_repository,
            defaults=dict(
                closer_type=closer_type, event_at=event_at,
                observed_at=dj_timezone.now(), source=source,
                raw_payload_sha256=payload_hash,
                availability_status="AVAILABLE"))

    def _record_availability(self, evidence_type: str, object_side: str,
                             number: int, pr_number: Optional[int],
                             status: str):
        """负向可用性行：权限不足/失败/明确空结果，均需可审计。"""
        ClosingEvidence.objects.get_or_create(
            run=self.run, repository=self.run.repository,
            evidence_type=evidence_type,
            issue_number=number if object_side == "issue" else None,
            pr_number=pr_number if pr_number is not None else (
                number if object_side == "pr" else None),
            commit_sha="", event_node_id="", related_repository="",
            defaults=dict(
                closer_type="", event_at=None, observed_at=dj_timezone.now(),
                source=f"GRAPHQL/{evidence_type}", raw_payload_sha256="",
                availability_status=status))
