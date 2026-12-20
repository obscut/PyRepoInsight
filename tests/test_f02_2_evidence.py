"""F02.2 GraphQL 直接关闭证据补采测试（离线 Mock，docs/F02.2-evidence-design.md）。"""
import json

import pytest
from django.core.management import call_command
from django.core.management.base import CommandError

from analysis.models import (
    ClosingEvidence,
    CollectionRun,
    IssueSnapshot,
    PullRequestSnapshot,
    Repository,
)
from core.evidence_collect import ClosingEvidenceCollector
from core.github_client import ApiResponse, Forbidden, GitHubError, RateLimited


def _resp(data):
    return ApiResponse(status=200, body=json.dumps({"data": data}).encode(),
                       headers={}, url="https://api.github.com/graphql")


def _conn(nodes, has_next=False, cursor="", repo="acme/widget"):
    """connection 节点：A4.1 P0-03 要求带关联对象所属仓库 nameWithOwner。"""
    return {"totalCount": len(nodes),
            "nodes": [{"number": n,
                       "repository": {"nameWithOwner": repo}
                       if repo is not None else None}
                      for n in nodes],
            "pageInfo": {"hasNextPage": has_next, "endCursor": cursor}}


def _pr_resp(pr, issues, has_next=False, cursor=""):
    return _resp({"repository": {"pullRequest": {
        "number": pr, "closingIssuesReferences": _conn(issues, has_next, cursor)}}})


def _issue_resp(issue, prs, has_next=False, cursor=""):
    return _resp({"repository": {"issue": {
        "number": issue, "closedByPullRequestsReferences":
            _conn(prs, has_next, cursor)}}})


def _timeline_resp(issue, nodes, has_next=False, cursor=""):
    tl = {"totalCount": len(nodes), "nodes": nodes,
          "pageInfo": {"hasNextPage": has_next, "endCursor": cursor}}
    return _resp({"repository": {"issue": {"number": issue, "timelineItems": tl}}})


def _closer_node(created, closer, node_id="CE_1", repo="acme/widget"):
    """ClosedEvent 节点：A4.1 P0-04 带事件全局 id，P0-03 带执行者所属仓库。"""
    if closer is not None and repo is not None and "repository" not in closer:
        closer = dict(closer, repository={"nameWithOwner": repo})
    return {"__typename": "ClosedEvent", "id": node_id, "createdAt": created,
            "actor": {"login": "tester"}, "closer": closer}


class GraphQLClient:
    """按 query 子串路由响应；记录调用参数以断言分页。"""

    def __init__(self, routes=None, errors=None):
        self.routes = routes or {}
        self.errors = errors or {}
        self.calls = []

    def graphql(self, query, variables=None):
        self.calls.append((query, variables))
        for key, exc in self.errors.items():
            if key in query:
                raise exc
        for key, responses in self.routes.items():
            if key in query:
                if not isinstance(responses, list):
                    responses = [responses]
                idx = sum(1 for q, _ in self.calls if key in q) - 1
                return responses[min(idx, len(responses) - 1)]
        raise AssertionError(f"unexpected graphql: {query[:80]}")


@pytest.fixture
def repo(db):
    return Repository.objects.create(slug="acme/widget")


@pytest.fixture
def run(db, repo):
    return CollectionRun.objects.create(
        repository=repo, state="SUCCESS", profile="research")


@pytest.fixture
def snapshots(db, repo, run):
    from django.utils import timezone
    now = timezone.now()
    issue = IssueSnapshot.objects.create(
        run=run, repository=repo, number=10, is_pull_request=False,
        closed_at="2020-03-01T00:00:00Z", collected_at=now,
        payload_hash="c" * 64)
    pr = PullRequestSnapshot.objects.create(
        run=run, repository=repo, number=20, state="closed",
        merged_at="2020-03-01T00:00:00Z", collected_at=now,
        payload_hash="d" * 64)
    return issue, pr


@pytest.fixture
def collector(run):
    return ClosingEvidenceCollector(client=None, run=run)


def _set_client(collector, client):
    collector.client = client
    return client


# ----------------------------------------------------------------------
def test_closer_pr_records_direct_evidence(repo, run, snapshots, collector):
    client = _set_client(collector, GraphQLClient(routes={
        "closingIssuesReferences": _pr_resp(20, []),
        "closedByPullRequestsReferences": _issue_resp(10, []),
        "timelineItems": _timeline_resp(10, [
            _closer_node("2020-03-01T00:00:00Z",
                         {"__typename": "PullRequest", "number": 20})]),
    }))
    stats = collector.collect("acme", "widget")
    ev = ClosingEvidence.objects.get(
        run=run, evidence_type="CLOSER_PR", issue_number=10, pr_number=20)
    assert ev.closer_type == "PullRequest"
    assert ev.event_at.isoformat() == "2020-03-01T00:00:00+00:00"
    assert ev.availability_status == "AVAILABLE"
    assert ev.raw_payload_sha256
    assert ev.observed_at is not None
    assert stats["evidence"] >= 1


def test_closer_commit_records_sha(repo, run, snapshots, collector):
    client = _set_client(collector, GraphQLClient(routes={
        "closingIssuesReferences": _pr_resp(20, []),
        "closedByPullRequestsReferences": _issue_resp(10, []),
        "timelineItems": _timeline_resp(10, [
            _closer_node("2020-03-01T00:00:00Z",
                         {"__typename": "Commit",
                          "oid": "A" * 40})]),
    }))
    collector.collect("acme", "widget")
    ev = ClosingEvidence.objects.get(
        run=run, evidence_type="CLOSER_COMMIT", issue_number=10)
    assert ev.pr_number is None
    assert ev.commit_sha == "a" * 40
    assert ev.closer_type == "Commit"


def test_closer_null_not_pretending_pr_close(repo, run, snapshots, collector):
    """closer=null（手动关闭）不得产生证据行，只留 EMPTY 可用性行。"""
    client = _set_client(collector, GraphQLClient(routes={
        "closingIssuesReferences": _pr_resp(20, []),
        "closedByPullRequestsReferences": _issue_resp(10, []),
        "timelineItems": _timeline_resp(10, [
            _closer_node("2020-03-01T00:00:00Z", None)]),
    }))
    collector.collect("acme", "widget")
    assert not ClosingEvidence.objects.filter(
        run=run, availability_status="AVAILABLE").exists()
    assert ClosingEvidence.objects.get(
        run=run, evidence_type="CLOSER", availability_status="EMPTY")


def test_closing_issues_ref_records_edge(repo, run, snapshots, collector):
    client = _set_client(collector, GraphQLClient(routes={
        "closingIssuesReferences": _pr_resp(20, [10]),
        "closedByPullRequestsReferences": _issue_resp(10, []),
        "timelineItems": _timeline_resp(10, []),
    }))
    collector.collect("acme", "widget")
    ev = ClosingEvidence.objects.get(
        run=run, evidence_type="CLOSING_ISSUES_REF",
        issue_number=10, pr_number=20)
    assert ev.event_at is None  # connection 无事件时间，不得冒充


def test_closed_by_ref_records_edge(repo, run, snapshots, collector):
    client = _set_client(collector, GraphQLClient(routes={
        "closingIssuesReferences": _pr_resp(20, []),
        "closedByPullRequestsReferences": _issue_resp(10, [20]),
        "timelineItems": _timeline_resp(10, []),
    }))
    collector.collect("acme", "widget")
    assert ClosingEvidence.objects.filter(
        run=run, evidence_type="CLOSED_BY_PR_REF",
        issue_number=10, pr_number=20).exists()


def test_pagination_follows_pageinfo(repo, run, snapshots, collector):
    client = _set_client(collector, GraphQLClient(routes={
        "closingIssuesReferences": [
            _pr_resp(20, [10], has_next=True, cursor="cur1"),
            _pr_resp(20, [11]),
        ],
        "closedByPullRequestsReferences": _issue_resp(10, []),
        "timelineItems": _timeline_resp(10, []),
    }))
    collector.collect("acme", "widget")
    queries = [q for q, _ in client.calls if "closingIssuesReferences" in q]
    assert len(queries) == 2
    assert 'after: "cur1"' in queries[1]
    assert ClosingEvidence.objects.filter(
        run=run, evidence_type="CLOSING_ISSUES_REF").count() == 2


def test_forbidden_records_access_denied(repo, run, snapshots, collector):
    client = _set_client(collector, GraphQLClient(
        routes={"closedByPullRequestsReferences": _issue_resp(10, []),
                "timelineItems": _timeline_resp(10, [])},
        errors={"closingIssuesReferences": Forbidden("denied", status=403)}))
    collector.collect("acme", "widget")
    assert ClosingEvidence.objects.get(
        run=run, evidence_type="CLOSING_ISSUES_REF",
        availability_status="ACCESS_DENIED")


def test_graphql_errors_record_failed(repo, run, snapshots, collector):
    client = _set_client(collector, GraphQLClient(
        routes={"closedByPullRequestsReferences": _issue_resp(10, []),
                "timelineItems": _timeline_resp(10, [])},
        errors={"closingIssuesReferences": GitHubError("boom")}))
    collector.collect("acme", "widget")
    assert ClosingEvidence.objects.get(
        run=run, evidence_type="CLOSING_ISSUES_REF",
        availability_status="FAILED")


def test_rate_limited_raises_and_preserves_run_state(repo, run, snapshots,
                                                     collector):
    """限流：向上抛出、不落证据行；冻结运行 state 不可改写，
    重置时间记入 Checkpoint（rate_limit_reset_at）供断点续采。"""
    from analysis.models import Checkpoint
    exc = RateLimited("slow down", reset_at=1_900_000_000.0)
    client = _set_client(collector, GraphQLClient(
        errors={"closingIssuesReferences": exc}))
    with pytest.raises(RateLimited):
        collector.collect("acme", "widget")
    run.refresh_from_db()
    assert run.state == "SUCCESS"  # 冻结运行不可变（F02.2 不覆盖既有行）
    assert not ClosingEvidence.objects.filter(run=run).exists()
    ckpt = Checkpoint.objects.get(run=run, stream="evidence_graphql",
                                  target_key="acme/widget#pr20#closing_issues")
    assert ckpt.rate_limit_reset_at is not None


def test_event_time_missing_stays_null(repo, run, snapshots, collector):
    """事件时间缺失不得用采集时间冒充（observed_at 与 event_at 分离）。"""
    client = _set_client(collector, GraphQLClient(routes={
        "closingIssuesReferences": _pr_resp(20, []),
        "closedByPullRequestsReferences": _issue_resp(10, []),
        "timelineItems": _timeline_resp(10, [
            _closer_node(None, {"__typename": "PullRequest", "number": 20})]),
    }))
    collector.collect("acme", "widget")
    ev = ClosingEvidence.objects.get(
        run=run, evidence_type="CLOSER_PR", issue_number=10, pr_number=20)
    assert ev.event_at is None
    assert ev.observed_at is not None


def test_rerun_is_idempotent(repo, run, snapshots, collector):
    client = _set_client(collector, GraphQLClient(routes={
        "closingIssuesReferences": _pr_resp(20, [10]),
        "closedByPullRequestsReferences": _issue_resp(10, [20]),
        "timelineItems": _timeline_resp(10, [
            _closer_node("2020-03-01T00:00:00Z",
                         {"__typename": "PullRequest", "number": 20})]),
    }))
    collector.collect("acme", "widget")
    first = ClosingEvidence.objects.filter(run=run).count()
    collector.collect("acme", "widget")
    assert ClosingEvidence.objects.filter(run=run).count() == first


def test_never_modifies_frozen_run_rows(repo, run, snapshots, collector):
    client = _set_client(collector, GraphQLClient(routes={
        "closingIssuesReferences": _pr_resp(20, []),
        "closedByPullRequestsReferences": _issue_resp(10, []),
        "timelineItems": _timeline_resp(10, []),
    }))
    before = dict(state=run.state, profile=run.profile)
    issue_pk, pr_pk = snapshots[0].pk, snapshots[1].pk
    collector.collect("acme", "widget")
    run.refresh_from_db()
    assert (run.state, run.profile) == (before["state"], before["profile"])
    assert IssueSnapshot.objects.get(pk=issue_pk).closed_at is not None


# ----------------------------------------------------------------------
def test_command_rejects_non_frozen_run(repo, db):
    run = CollectionRun.objects.create(
        repository=repo, state="PENDING", profile="research")
    with pytest.raises(CommandError, match="冻结"):
        call_command("collect_evidence", "acme/widget", run_id=run.pk)


def test_command_rejects_repo_mismatch(repo, run):
    with pytest.raises(CommandError, match="仓库身份"):
        call_command("collect_evidence", "other/widget", run_id=run.pk)


def test_command_end_to_end(repo, run, snapshots, monkeypatch):
    client = GraphQLClient(routes={
        "closingIssuesReferences": _pr_resp(20, []),
        "closedByPullRequestsReferences": _issue_resp(10, []),
        "timelineItems": _timeline_resp(10, []),
    })
    monkeypatch.setattr(
        "analysis.management.commands.collect_evidence.GitHubClient",
        lambda **kw: client)
    call_command("collect_evidence", "acme/widget", run_id=run.pk)
    assert ClosingEvidence.objects.filter(run=run).count() >= 3


# ----------------------------------------------------------------------
# A4.1 P0-03：关联对象所属仓库 + P0-04：关闭事件唯一标识
# ----------------------------------------------------------------------
def test_queries_request_object_repository_and_event_id(repo, run, snapshots,
                                                         collector):
    """三个查询都必须请求 repository.nameWithOwner 与 ClosedEvent.id。"""
    client = _set_client(collector, GraphQLClient(routes={
        "closingIssuesReferences": _pr_resp(20, []),
        "closedByPullRequestsReferences": _issue_resp(10, []),
        "timelineItems": _timeline_resp(10, []),
    }))
    collector.collect("acme", "widget")
    queries = " ".join(" ".join(q.split()) for q, _ in client.calls)
    assert queries.count("nameWithOwner") >= 4  # 两个 connection + closer 两分支
    assert "... on ClosedEvent { id " in queries
    assert "... on Commit { oid repository { nameWithOwner } }" in queries


def test_closing_evidence_records_related_repository(repo, run, snapshots,
                                                     collector):
    client = _set_client(collector, GraphQLClient(routes={
        "closingIssuesReferences": _pr_resp(20, [10]),
        "closedByPullRequestsReferences": _issue_resp(10, [20]),
        "timelineItems": _timeline_resp(10, [
            _closer_node("2020-03-01T00:00:00Z",
                         {"__typename": "PullRequest", "number": 20})]),
    }))
    collector.collect("acme", "widget")
    for etype in ("CLOSING_ISSUES_REF", "CLOSED_BY_PR_REF", "CLOSER_PR"):
        ev = ClosingEvidence.objects.get(
            run=run, evidence_type=etype, issue_number=10, pr_number=20)
        assert ev.related_repository == "acme/widget"


def test_closer_in_other_repo_records_foreign_repository(repo, run, snapshots,
                                                         collector):
    client = _set_client(collector, GraphQLClient(routes={
        "closingIssuesReferences": _pr_resp(20, []),
        "closedByPullRequestsReferences": _issue_resp(10, []),
        "timelineItems": _timeline_resp(10, [
            _closer_node("2020-03-01T00:00:00Z",
                         {"__typename": "PullRequest", "number": 20},
                         node_id="CE_foreign", repo="other/fork")]),
    }))
    collector.collect("acme", "widget")
    ev = ClosingEvidence.objects.get(run=run, evidence_type="CLOSER_PR")
    assert ev.related_repository == "other/fork"
    assert ev.event_node_id == "CE_foreign"


def test_node_without_repository_leaves_unknown_not_local(repo, run, snapshots,
                                                          collector):
    """缺 nameWithOwner 时留空（归属未知），不得默认填成本仓库。"""
    client = _set_client(collector, GraphQLClient(routes={
        "closingIssuesReferences": _pr_resp(20, [10]),
        "closedByPullRequestsReferences": _issue_resp(10, []),
        "timelineItems": _timeline_resp(10, []),
    }))
    # 覆写 connection 节点为缺 repository 形态
    resp = _pr_resp(20, [10])
    body = json.loads(resp.body)
    body["data"]["repository"]["pullRequest"]["closingIssuesReferences"][
        "nodes"] = [{"number": 10}]
    client.routes["closingIssuesReferences"] = ApiResponse(
        status=200, body=json.dumps(body).encode(), headers={},
        url="https://api.github.com/graphql")
    collector.collect("acme", "widget")
    ev = ClosingEvidence.objects.get(run=run, evidence_type="CLOSING_ISSUES_REF")
    assert ev.related_repository == ""


def test_closed_event_id_persisted(repo, run, snapshots, collector):
    client = _set_client(collector, GraphQLClient(routes={
        "closingIssuesReferences": _pr_resp(20, []),
        "closedByPullRequestsReferences": _issue_resp(10, []),
        "timelineItems": _timeline_resp(10, [
            _closer_node("2020-03-01T00:00:00Z",
                         {"__typename": "PullRequest", "number": 20},
                         node_id="CE_0001")]),
    }))
    collector.collect("acme", "widget")
    ev = ClosingEvidence.objects.get(run=run, evidence_type="CLOSER_PR")
    assert ev.event_node_id == "CE_0001"


def test_close_reopen_close_keeps_distinct_events(repo, run, snapshots,
                                                  collector):
    """关闭 → 重开 → 再关闭：两次 ClosedEvent 各自保留，事件时间不合并。"""
    client = _set_client(collector, GraphQLClient(routes={
        "closingIssuesReferences": _pr_resp(20, []),
        "closedByPullRequestsReferences": _issue_resp(10, []),
        "timelineItems": _timeline_resp(10, [
            _closer_node("2020-02-01T00:00:00Z",
                         {"__typename": "PullRequest", "number": 20},
                         node_id="CE_1"),
            _closer_node("2020-03-01T00:00:00Z",
                         {"__typename": "PullRequest", "number": 20},
                         node_id="CE_2"),
        ]),
    }))
    collector.collect("acme", "widget")
    rows = list(ClosingEvidence.objects.filter(
        run=run, evidence_type="CLOSER_PR").order_by("event_at"))
    assert [r.event_node_id for r in rows] == ["CE_1", "CE_2"]
    assert rows[0].event_at.isoformat() == "2020-02-01T00:00:00+00:00"
    assert rows[1].event_at.isoformat() == "2020-03-01T00:00:00+00:00"


def test_multiple_prs_closing_keep_each_event(repo, run, snapshots, collector):
    """多 PR 先后关闭同一 Issue：事件 ID 不同 → 各自成行，不合并。"""
    client = _set_client(collector, GraphQLClient(routes={
        "closingIssuesReferences": _pr_resp(20, []),
        "closedByPullRequestsReferences": _issue_resp(10, [20, 21]),
        "timelineItems": _timeline_resp(10, [
            _closer_node("2020-02-01T00:00:00Z",
                         {"__typename": "PullRequest", "number": 20},
                         node_id="CE_1"),
            _closer_node("2020-03-01T00:00:00Z",
                         {"__typename": "PullRequest", "number": 21},
                         node_id="CE_2"),
        ]),
    }))
    collector.collect("acme", "widget")
    rows = ClosingEvidence.objects.filter(run=run, evidence_type="CLOSER_PR")
    assert {(r.pr_number, r.event_node_id) for r in rows} == {
        (20, "CE_1"), (21, "CE_2")}


def test_pr_close_followed_by_manual_close_not_merged(repo, run, snapshots,
                                                      collector):
    """PR 关闭后人工再关闭（closer=null）：PR 事件保留，手动关闭不产生证据行。"""
    client = _set_client(collector, GraphQLClient(routes={
        "closingIssuesReferences": _pr_resp(20, []),
        "closedByPullRequestsReferences": _issue_resp(10, []),
        "timelineItems": _timeline_resp(10, [
            _closer_node("2020-02-01T00:00:00Z",
                         {"__typename": "PullRequest", "number": 20},
                         node_id="CE_1"),
            _closer_node("2020-03-01T00:00:00Z", None, node_id="CE_manual"),
        ]),
    }))
    collector.collect("acme", "widget")
    rows = ClosingEvidence.objects.filter(run=run, availability_status="AVAILABLE")
    assert rows.count() == 1
    assert rows.get().event_node_id == "CE_1"


def test_commit_close_then_reopen_keeps_both_commit_events(repo, run,
                                                           snapshots, collector):
    """Commit 关闭后重开再关闭：两条 CLOSER_COMMIT 各自保留（不同 ID/SHA）。"""
    client = _set_client(collector, GraphQLClient(routes={
        "closingIssuesReferences": _pr_resp(20, []),
        "closedByPullRequestsReferences": _issue_resp(10, []),
        "timelineItems": _timeline_resp(10, [
            _closer_node("2020-02-01T00:00:00Z",
                         {"__typename": "Commit", "oid": "a" * 40},
                         node_id="CE_1"),
            _closer_node("2020-03-01T00:00:00Z",
                         {"__typename": "Commit", "oid": "b" * 40},
                         node_id="CE_2"),
        ]),
    }))
    collector.collect("acme", "widget")
    rows = ClosingEvidence.objects.filter(
        run=run, evidence_type="CLOSER_COMMIT").order_by("event_at")
    assert [(r.event_node_id, r.commit_sha) for r in rows] == [
        ("CE_1", "a" * 40), ("CE_2", "b" * 40)]


def test_recollect_with_event_ids_is_idempotent(repo, run, snapshots, collector):
    """相同事件重复采集：同 event_node_id 幂等，不产生新行。"""
    routes = {
        "closingIssuesReferences": _pr_resp(20, [10]),
        "closedByPullRequestsReferences": _issue_resp(10, [20]),
        "timelineItems": _timeline_resp(10, [
            _closer_node("2020-03-01T00:00:00Z",
                         {"__typename": "PullRequest", "number": 20},
                         node_id="CE_1")]),
    }
    _set_client(collector, GraphQLClient(routes=routes))
    collector.collect("acme", "widget")
    first = list(ClosingEvidence.objects.filter(run=run).values_list(
        "pk", "evidence_type", "event_node_id", "related_repository"))
    _set_client(collector, GraphQLClient(routes=routes))
    collector.collect("acme", "widget")
    second = list(ClosingEvidence.objects.filter(run=run).values_list(
        "pk", "evidence_type", "event_node_id", "related_repository"))
    assert first == second
