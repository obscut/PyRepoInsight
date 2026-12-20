"""F02.1 Batch 3 测试：PR Commit / Timeline / Compare / merge SHA / 断点与限流。

全部离线 Mock，不联网。
"""
import json
import time
from datetime import datetime, timezone

import pytest

from analysis.models import (
    Repository,
    CollectionRun,
    IssueSnapshot,
    PullRequestSnapshot,
    PullRequestCommit,
    PRCommitCollectionEvidence,
    CollectionCoverage,
    CollectionStreamCoverage,
    CollectionPage,
    Checkpoint,
    GitHubEvent,
)
from core.collector import (
    PRCommitCollector,
    IssueTimelineCollector,
    PRTimelineCollector,
    CompareCollector,
    MergeCommitShaCollector,
    collect_repository,
    _commit_set_hash,
)
from core.github_client import ApiResponse, GitHubClient, GitHubError, RateLimited, NotFound

pytestmark = pytest.mark.django_db

OWNER = "acme"
B = "b" * 40
H = "h" * 40
S1, S2, S3 = "1" * 40, "2" * 40, "3" * 40
NOW = datetime(2026, 12, 1, tzinfo=timezone.utc)
_counter = [0]


def _repo():
    _counter[0] += 1
    return Repository.objects.create(slug=f"acme/widget{_counter[0]}")


def _name():
    return f"widget{_counter[0]}"


def _run(repo=None):
    return CollectionRun.objects.create(
        repository=repo or _repo(), state="PENDING", profile="research")


def _issue(run, number=1):
    return IssueSnapshot.objects.create(
        run=run, repository=run.repository, number=number,
        created_at=NOW, collected_at=NOW, payload_hash="p" * 64)


def _pr(run, number=1, base=B, head=H, merged=True, declared=None):
    return PullRequestSnapshot.objects.create(
        run=run, repository=run.repository, number=number,
        state="closed" if merged else "open",
        merged_at=NOW if merged else None,
        observed_base_sha=base, observed_head_sha=head,
        base_ref="main", head_ref="feat",
        declared_commit_count=declared,
        collected_at=NOW, payload_hash="p" * 64)


def _resp(body, status=200, headers=None, url="https://api.github.com/x"):
    return ApiResponse(status=status, body=json.dumps(body).encode(),
                       headers=headers or {}, url=url)


def _page(body, next_url=""):
    headers = {}
    if next_url:
        headers["Link"] = f'<{next_url}>; rel="next"'
    return _resp(body, headers=headers)


class RoutesClient:
    """path → 单响应(get) / 分页列表(paginate) / 异常；记录调用参数。"""

    def __init__(self, pages=None, gets=None, graphql_resp=None):
        self.pages = pages or {}
        self.gets = gets or {}
        self.graphql_resp = graphql_resp
        self.paginate_calls = []
        self.get_calls = []
        self.graphql_calls = []

    def get(self, path, params=None):
        self.get_calls.append((path, params))
        entry = self.gets.get(path)
        if entry is None:
            raise AssertionError(f"unexpected get: {path}")
        if isinstance(entry, Exception):
            raise entry
        return entry

    def paginate(self, path, params=None, max_pages=500, start_cursor=""):
        self.paginate_calls.append((path, params, start_cursor))
        entry = self.pages.get(path)
        if entry is None:
            raise AssertionError(f"unexpected paginate: {path}")
        if isinstance(entry, Exception):
            raise entry
        for resp in entry:
            yield resp

    def graphql(self, query, variables=None):
        self.graphql_calls.append((query, variables))
        if self.graphql_resp is None:
            raise AssertionError("graphql called unexpectedly")
        return self.graphql_resp


# ----------------------------------------------------------------------
# PR Commit Collector
# ----------------------------------------------------------------------

def test_pr_commit_collector_basic():
    run = _run()
    pr = _pr(run, head=S3, declared=3)
    name = _name()
    client = RoutesClient(pages={
        f"/repos/{OWNER}/{name}/pulls/1/commits": [
            _page([{"sha": S1, "commit": {"message": "a"}},
                   {"sha": S2, "commit": {"message": "b"}}],
                  next_url="https://api.github.com/x?page=2"),
            _page([{"sha": S3, "commit": {"message": "c"}}]),
        ]})

    result = PRCommitCollector(client, run).collect(OWNER, name)

    commits = PullRequestCommit.objects.filter(pr=pr, source="PR_COMMITS_API")
    assert commits.count() == 3
    assert set(commits.values_list("sha", flat=True)) == {S1, S2, S3}
    assert all(c.role == "member" for c in commits)

    ev = PRCommitCollectionEvidence.objects.get(pr=pr, collection_method="PR_COMMITS_API")
    assert ev.request_status == "SUCCESS"
    assert ev.coverage_status == "COMPLETE_DIRECT"
    assert ev.direct_commit_count == 3
    assert ev.collected_unique_count == 3
    assert ev.commit_set_hash == _commit_set_hash([S1, S2, S3])
    assert ev.anchor_verified is True  # 末位提交 == observed_head_sha
    assert ev.page_count == 2

    cov = CollectionStreamCoverage.objects.get(run=run, stream="pr_commits")
    assert cov.coverage_status == "COMPLETE"
    assert cov.expected_count == 1 and cov.collected_count == 1

    # 完成后 checkpoint 清空（无续采点）
    cp = Checkpoint.objects.get(run=run, stream="pr_commits")
    assert cp.cursor == ""
    assert result["commits"] == 3


def test_pr_commit_collector_resume_from_checkpoint():
    run = _run()
    pr = _pr(run, head=S3, declared=1)
    name = _name()
    cursor = "https://api.github.com/x?page=2"
    Checkpoint.objects.create(run=run, stream="pr_commits",
                              target_key=f"{OWNER}/{name}#pr1#commits", cursor=cursor)
    client = RoutesClient(pages={
        f"/repos/{OWNER}/{name}/pulls/1/commits": [
            _page([{"sha": S3, "commit": {"message": "c"}}])]})

    result = PRCommitCollector(client, run).collect(OWNER, name)

    assert client.paginate_calls[0][2] == cursor  # 从断点 URL 续采
    ev = PRCommitCollectionEvidence.objects.get(pr=pr, collection_method="PR_COMMITS_API")
    assert ev.direct_commit_count == 1
    assert ev.anchor_verified is True
    assert ev.coverage_status == "COMPLETE_DIRECT"
    assert result["commits"] == 1


def test_pr_commit_collector_rate_limit_marks_waiting():
    run = _run()
    _pr(run, head=S3)
    name = _name()
    reset_epoch = 1790000000.0
    # 预置断点：限流中断不得清空续采点
    Checkpoint.objects.create(run=run, stream="pr_commits",
                              target_key=f"{OWNER}/{name}#pr1#commits",
                              cursor="https://api.github.com/x?page=2")
    client = RoutesClient(pages={
        f"/repos/{OWNER}/{name}/pulls/1/commits":
            RateLimited("rl", status=429, reset_at=reset_epoch)})

    with pytest.raises(RateLimited):
        PRCommitCollector(client, run).collect(OWNER, name)

    run.refresh_from_db()
    assert run.state == "WAITING_RATE_LIMIT"
    cp = Checkpoint.objects.get(run=run, stream="pr_commits")
    assert cp.rate_limit_reset_at == datetime.fromtimestamp(reset_epoch, tz=timezone.utc)
    assert cp.cursor == "https://api.github.com/x?page=2"  # 断点保留
    assert CollectionStreamCoverage.objects.get(
        run=run, stream="pr_commits").coverage_status == "FAILED"


def test_resume_page_index_continues():
    """续采时审计页码从已记录最大页 + 1 继续，不与旧页撞唯一键。"""
    run = _run()
    _issue(run, number=1)
    name = _name()
    CollectionPage.objects.create(
        run=run, stream="issues", target_key=f"{OWNER}/{name}#issues",
        page_index=1, attempt=1, request_url="https://api.github.com/x?page=1",
        http_status=200, raw_payload_location="blob:old",
        raw_payload_hash="o" * 64, fetched_at=NOW)
    Checkpoint.objects.create(run=run, stream="issues",
                              target_key=f"{OWNER}/{name}#issues",
                              cursor="https://api.github.com/x?page=2")
    client = RoutesClient(pages={
        f"/repos/{OWNER}/{name}/issues": [_page([{
            "number": 2,
            "created_at": "2026-11-02T00:00:00Z", "closed_at": None,
            "updated_at": "2026-11-02T00:00:00Z", "labels": []}])]})

    from core.collector import IssueCollector
    IssueCollector(client, run).collect(OWNER, name)

    indexes = sorted(CollectionPage.objects.filter(
        run=run, stream="issues").values_list("page_index", flat=True))
    assert indexes == [1, 2]  # 旧页 1 + 续采页 2


def test_issue_collector_truncated_marks_partial(monkeypatch):
    """分页触及上限（断页）时流标 PARTIAL，绝不标 COMPLETE，并保留续采点。"""
    from core.collector import IssueCollector
    monkeypatch.setattr(IssueCollector, "MAX_PAGES", 1)
    run = _run()
    name = _name()
    client = RoutesClient(pages={
        f"/repos/{OWNER}/{name}/issues": [_page([{
            "number": 1,
            "created_at": "2026-11-01T00:00:00Z", "closed_at": None,
            "updated_at": "2026-11-01T00:00:00Z", "labels": []}],
            next_url="https://api.github.com/x?page=2")]})

    IssueCollector(client, run).collect(OWNER, name)

    cov = CollectionStreamCoverage.objects.get(run=run, stream="issues")
    assert cov.coverage_status == "PARTIAL"
    assert cov.error_reason
    cp = Checkpoint.objects.get(run=run, stream="issues")
    assert cp.cursor == "https://api.github.com/x?page=2"  # 断页保留续采点


# ----------------------------------------------------------------------
# Timeline Collectors
# ----------------------------------------------------------------------

def test_issue_timeline_collector_and_dedup():
    run = _run()
    _issue(run, number=7)
    name = _name()
    items = [
        {"id": 101, "event": "closed", "created_at": "2026-11-01T00:00:00Z"},
        {"id": 102, "event": "labeled", "created_at": "2026-11-02T00:00:00Z"},
    ]
    client = RoutesClient(pages={
        f"/repos/{OWNER}/{name}/issues/7/timeline": [_page(items)]})

    result = IssueTimelineCollector(client, run).collect(OWNER, name)
    assert result["events"] == 2

    events = GitHubEvent.objects.filter(run=run)
    assert events.count() == 2
    assert set(events.values_list("type", flat=True)) == {"closed", "labeled"}
    assert set(events.values_list("source_id", flat=True)) == {"101", "102"}

    # 重复采集不产生重复事件（source_id 唯一）
    result2 = IssueTimelineCollector(RoutesClient(pages={
        f"/repos/{OWNER}/{name}/issues/7/timeline": [_page(items)]}), run).collect(OWNER, name)
    assert result2["events"] == 0
    assert GitHubEvent.objects.filter(run=run).count() == 2
    cov = CollectionStreamCoverage.objects.get(run=run, stream="issue_timeline")
    assert cov.coverage_status == "COMPLETE"


def test_pr_timeline_collector_targets_prs():
    run = _run()
    _pr(run, number=3)
    name = _name()
    items = [{"id": 201, "event": "merged", "created_at": "2026-11-03T00:00:00Z",
              "commit_id": "abc"}]
    client = RoutesClient(pages={
        f"/repos/{OWNER}/{name}/issues/3/timeline": [_page(items)]})

    result = PRTimelineCollector(client, run).collect(OWNER, name)

    assert result["events"] == 1
    ev = GitHubEvent.objects.get(run=run)
    assert ev.type == "merged"
    assert ev.payload["commit_id"] == "abc"
    cov = CollectionStreamCoverage.objects.get(run=run, stream="pr_timeline")
    assert cov.coverage_status == "COMPLETE"


# ----------------------------------------------------------------------
# Compare Collector
# ----------------------------------------------------------------------

def _compare_body(status="ahead", total=2, commits=(), base_sha=B, merge_base=B):
    return {
        "status": status, "ahead_by": total, "behind_by": 0,
        "total_commits": total,
        "base_commit": {"sha": base_sha},
        "merge_base_commit": {"sha": merge_base},
        "commits": [{"sha": s, "commit": {"message": "m"}} for s in commits],
    }


def _direct(run, pr, shas):
    for sha in shas:
        PullRequestCommit.objects.create(
            run=run, pr=pr, sha=sha, role="member",
            source="PR_COMMITS_API", observed_at=NOW, payload_hash="p" * 64)


def _compare_client(name, payload, next_pages=None):
    pages = [payload] + (next_pages or [])
    return RoutesClient(pages={
        f"/repos/{OWNER}/{name}/compare/{B}...{H}": pages})


def test_compare_collector_complete_direct():
    run = _run()
    pr = _pr(run, declared=2)  # head = H
    _direct(run, pr, [S1, H])
    name = _name()
    client = _compare_client(name, _page(_compare_body(commits=[S1, H])))

    result = CompareCollector(client, run).collect(OWNER, name)

    assert result == dict(targets=1, ok=1, failed=0)
    ev = PRCommitCollectionEvidence.objects.get(pr=pr, collection_method="COMPARE_API")
    assert ev.comparison_status == "AHEAD"
    assert ev.base_head_relation == "BASE_ANCESTOR_OF_HEAD"
    assert ev.response_base_commit_sha == B
    assert ev.merge_base_commit_sha == B
    assert ev.membership_verified is True
    assert ev.anchor_verified is True  # head 在 compare 集合内
    assert ev.historical_anchor_verified is True
    assert ev.missing_count == 0
    assert ev.recovered_unique_count == 0
    assert ev.coverage_status == "COMPLETE_DIRECT"
    assert ev.expected_commit_count == 2  # B5-03：expected 用 PR 声明数
    assert PullRequestCommit.objects.filter(pr=pr, source="COMPARE_API").count() == 2
    assert CollectionStreamCoverage.objects.get(
        run=run, stream="compare").coverage_status == "COMPLETE"


def test_compare_subset_cannot_prove_recovery():
    run = _run()
    pr = _pr(run, declared=2)  # head = H
    _direct(run, pr, [S1])  # direct 缺 H
    name = _name()
    client = _compare_client(name, _page(_compare_body(commits=[S1, H])))

    CompareCollector(client, run).collect(OWNER, name)

    ev = PRCommitCollectionEvidence.objects.get(pr=pr, collection_method="COMPARE_API")
    assert ev.membership_verified is False
    assert ev.missing_count == 0
    assert ev.recovered_unique_count == 1  # compare 找回 direct 缺失成员
    assert ev.coverage_status == "UNVERIFIED"


def test_compare_collector_membership_mismatch():
    run = _run()
    pr = _pr(run)
    _direct(run, pr, [S1])
    name = _name()
    client = _compare_client(name, _page(_compare_body(total=1, commits=[S2])))

    CompareCollector(client, run).collect(OWNER, name)

    ev = PRCommitCollectionEvidence.objects.get(pr=pr, collection_method="COMPARE_API")
    assert ev.membership_verified is False
    assert ev.missing_count == 1  # direct 成员不在 compare 集合
    assert ev.coverage_status == "UNVERIFIED"


def test_compare_collector_pagination():
    run = _run()
    pr = _pr(run, declared=2)  # head = H
    _direct(run, pr, [S1, H])
    name = _name()
    client = _compare_client(
        name,
        _page(_compare_body(commits=[S1]), next_url="https://api.github.com/x?page=2"),
        next_pages=[_page(_compare_body(commits=[H]))])

    CompareCollector(client, run).collect(OWNER, name)

    ev = PRCommitCollectionEvidence.objects.get(pr=pr, collection_method="COMPARE_API")
    assert ev.page_count == 2
    assert ev.collected_unique_count == 2
    assert ev.coverage_status == "COMPLETE_DIRECT"


def test_compare_collector_not_found_continues():
    run = _run()
    pr1 = _pr(run, number=1)
    pr2 = _pr(run, number=2, head=S3, declared=1)
    _direct(run, pr2, [S3])
    name = _name()
    client = RoutesClient(pages={
        f"/repos/{OWNER}/{name}/compare/{B}...{H}": NotFound("gone", status=404),
        f"/repos/{OWNER}/{name}/compare/{B}...{S3}": [
            _page(_compare_body(total=1, commits=[S3], merge_base=B))]})

    result = CompareCollector(client, run).collect(OWNER, name)

    assert result == dict(targets=2, ok=1, failed=1)
    ev1 = PRCommitCollectionEvidence.objects.get(pr=pr1, collection_method="COMPARE_API")
    assert ev1.request_status == "FAILED"
    assert ev1.coverage_status == "UNAVAILABLE"
    assert ev1.error_reason
    ev2 = PRCommitCollectionEvidence.objects.get(pr=pr2, collection_method="COMPARE_API")
    assert ev2.request_status == "SUCCESS"
    assert ev2.coverage_status == "COMPLETE_DIRECT"
    cov = CollectionStreamCoverage.objects.get(run=run, stream="compare")
    assert cov.coverage_status == "PARTIAL"
    assert cov.collected_count == 1 and cov.missing_count == 1


# ----------------------------------------------------------------------
# Merge Commit SHA (GraphQL)
# ----------------------------------------------------------------------

def test_merge_sha_collector_available():
    run = _run()
    pr = _pr(run)
    name = _name()
    client = RoutesClient(graphql_resp=_resp(
        {"data": {"repository": {"pullRequest": {
            "mergeCommit": {"oid": "m" * 40},
            "commits": {"totalCount": 7}}}}}))

    result = MergeCommitShaCollector(client, run).collect(OWNER, name)

    pr.refresh_from_db()
    assert pr.observed_merge_sha == "m" * 40
    assert pr.merge_sha_status == "AVAILABLE"
    assert pr.merge_sha_source == "GRAPHQL_MERGE_COMMIT"
    assert pr.merge_sha_observed_at is not None
    assert pr.merge_sha_payload_hash
    assert pr.declared_commit_count == 7  # B5-02：totalCount 写入声明提交数
    assert result == dict(targets=1, available=1, declared=1)
    # 审计页归入 pull_requests 流
    assert CollectionPage.objects.filter(
        run=run, stream="pull_requests",
        target_key=f"{OWNER}/{name}#pr1#merge_sha").exists()


def test_merge_sha_collector_unavailable():
    run = _run()
    pr = _pr(run)
    name = _name()
    client = RoutesClient(graphql_resp=_resp(
        {"data": {"repository": {"pullRequest": {"mergeCommit": None}}}}))

    MergeCommitShaCollector(client, run).collect(OWNER, name)

    pr.refresh_from_db()
    assert pr.observed_merge_sha == ""
    assert pr.merge_sha_status == "UNAVAILABLE"


def test_merge_sha_collector_graphql_error():
    run = _run()
    pr = _pr(run)
    name = _name()
    client = RoutesClient(graphql_resp=_resp({"errors": [{"message": "boom"}]}))

    MergeCommitShaCollector(client, run).collect(OWNER, name)

    pr.refresh_from_db()
    assert pr.merge_sha_status == "FAILED"
    assert pr.observed_merge_sha == ""


def test_merge_sha_collector_skips_open_and_collected():
    run = _run()
    _pr(run, number=1, merged=False, declared=5)   # 未合并但已有声明数：跳过
    pr2 = _pr(run, number=2, merged=True, declared=5)  # 声明数与 merge sha 都有：跳过
    pr2.observed_merge_sha = "m" * 40
    pr2.merge_sha_status = "AVAILABLE"
    pr2.save(update_fields=["observed_merge_sha", "merge_sha_status"])
    name = _name()

    class NoGraphQLClient(RoutesClient):
        def graphql(self, query, variables=None):
            raise AssertionError("graphql 不应被调用")

    result = MergeCommitShaCollector(NoGraphQLClient(), run).collect(OWNER, name)
    assert result == dict(targets=0, available=0, declared=0)


# ----------------------------------------------------------------------
# 429 退避与 attempt 重试（GitHubClient）
# ----------------------------------------------------------------------

def test_client_429_backoff_uses_reset_header():
    client = GitHubClient(max_retries=3)
    sleeps = []
    client._sleep = sleeps.append
    reset = time.time() + 5
    calls = {"n": 0}

    def fake_request(method, path, params=None, json_body=None):
        calls["n"] += 1
        if calls["n"] < 3:
            raise RateLimited("rl", status=429, reset_at=reset)
        return ApiResponse(status=200, body=b"[]", headers={}, url="u")

    client._request = fake_request
    resp = client.get("/x")

    assert resp.attempts == 3
    assert len(resp.retries) == 2
    assert resp.rate_limited is True
    assert resp.retries[0]["attempt"] == 1
    assert resp.retries[1]["attempt"] == 2
    assert len(sleeps) == 2
    for s in sleeps:
        assert 4.0 <= s <= 6.0  # 等待至 X-RateLimit-Reset（约 5s）


def test_client_429_backoff_exponential_without_header():
    client = GitHubClient(max_retries=3, backoff_base=1.0)
    sleeps = []
    client._sleep = sleeps.append

    def fake_request(method, path, params=None, json_body=None):
        raise RateLimited("rl", status=429)

    client._request = fake_request
    with pytest.raises(RateLimited):
        client.get("/x")
    assert sleeps == [1.0, 2.0]  # 指数退避 1、2，第 3 次失败后抛出


def test_client_network_error_retries_then_succeeds():
    """瞬时网络故障（SSL EOF/连接重置，无 HTTP 状态码）应指数退避重试。"""
    client = GitHubClient(max_retries=3, backoff_base=1.0)
    sleeps = []
    client._sleep = sleeps.append
    calls = {"n": 0}

    def fake_request(method, path, params=None, json_body=None):
        calls["n"] += 1
        if calls["n"] < 3:
            raise GitHubError("network error on u: EOF occurred in violation of protocol")
        return ApiResponse(status=200, body=b"[]", headers={}, url="u")

    client._request = fake_request
    resp = client.get("/x")

    assert resp.attempts == 3
    assert [r["status"] for r in resp.retries] == [0, 0]
    assert resp.rate_limited is False  # 网络重试不算限流
    assert sleeps == [1.0, 2.0]


def test_client_5xx_retries_then_succeeds():
    """5xx 服务端瞬时故障可重试。"""
    client = GitHubClient(max_retries=3, backoff_base=1.0)
    sleeps = []
    client._sleep = sleeps.append
    calls = {"n": 0}

    def fake_request(method, path, params=None, json_body=None):
        calls["n"] += 1
        if calls["n"] == 1:
            raise GitHubError("HTTP 502 on u", status=502, body_hash="a" * 64)
        return ApiResponse(status=200, body=b"[]", headers={}, url="u")

    client._request = fake_request
    resp = client.get("/x")

    assert resp.attempts == 2
    assert [r["status"] for r in resp.retries] == [502]
    assert resp.rate_limited is False
    assert sleeps == [1.0]


def test_client_network_error_exhausts_retries():
    client = GitHubClient(max_retries=2, backoff_base=1.0)
    sleeps = []
    client._sleep = sleeps.append

    def fake_request(method, path, params=None, json_body=None):
        raise GitHubError("network error on u: timeout")

    client._request = fake_request
    with pytest.raises(GitHubError):
        client.get("/x")
    assert sleeps == [1.0]


def test_client_4xx_never_retried():
    """确定性 4xx（403 权限/404/410）不重试，立即抛出。"""
    client = GitHubClient(max_retries=3, backoff_base=1.0)
    sleeps = []
    client._sleep = sleeps.append
    calls = {"n": 0}

    def fake_request(method, path, params=None, json_body=None):
        calls["n"] += 1
        raise NotFound("not found on u", status=404, body_hash="b" * 64)

    client._request = fake_request
    with pytest.raises(NotFound):
        client.get("/x")
    assert calls["n"] == 1
    assert sleeps == []


def test_paginate_start_cursor():
    client = GitHubClient()
    calls = []

    def fake_get(path, params=None):
        calls.append((path, params))
        return ApiResponse(status=200, body=b"[]", headers={},
                           url="https://api.github.com" + path)

    client.get = fake_get
    pages = list(client.paginate(
        "/repos/a/b",
        start_cursor="https://api.github.com/repos/a/b?page=3&per_page=100"))

    assert len(pages) == 1
    assert calls[0] == ("/repos/a/b", {"page": "3", "per_page": "100"})


# ----------------------------------------------------------------------
# 审计与断点
# ----------------------------------------------------------------------

def test_record_page_writes_retry_audit():
    run = _run()
    name = _name()
    resp = _page([{"number": 1,
                   "created_at": "2026-11-01T00:00:00Z", "closed_at": None,
                   "updated_at": "2026-11-01T00:00:00Z", "labels": []}])
    resp.attempts = 2
    resp.retries = [{"attempt": 1, "status": 429, "wait_seconds": 3.0,
                     "reset_at": None, "body_hash": "r" * 64, "url": "https://u/429"}]
    client = RoutesClient(pages={f"/repos/{OWNER}/{name}/issues": [resp]})

    from core.collector import IssueCollector
    IssueCollector(client, run).collect(OWNER, name)

    pages = CollectionPage.objects.filter(run=run, stream="issues")
    assert pages.count() == 2
    ok_page = pages.get(attempt=2)
    assert ok_page.http_status == 200 and ok_page.rate_limited is False
    rl_page = pages.get(attempt=1)
    assert rl_page.http_status == 429 and rl_page.rate_limited is True
    assert rl_page.raw_payload_hash == "r" * 64


def test_record_page_rerun_with_different_attempt_no_new_rows():
    """重跑时网络重试次数变化（attempt 不同）不得新增审计行：幂等按逻辑页。"""
    run = _run()
    name = _name()
    issue = {"number": 1,
             "created_at": "2026-11-01T00:00:00Z", "closed_at": None,
             "updated_at": "2026-11-01T00:00:00Z", "labels": []}
    resp1 = _page([issue])
    resp1.attempts = 2
    resp1.retries = [{"attempt": 1, "status": 429, "wait_seconds": 3.0,
                      "reset_at": None, "body_hash": "r" * 64, "url": "https://u/429"}]
    resp2 = _page([issue])
    resp2.attempts = 1
    resp2.retries = []
    client1 = RoutesClient(pages={f"/repos/{OWNER}/{name}/issues": [resp1]})
    client2 = RoutesClient(pages={f"/repos/{OWNER}/{name}/issues": [resp2]})

    from core.collector import IssueCollector
    IssueCollector(client1, run).collect(OWNER, name)
    IssueCollector(client2, run).collect(OWNER, name)

    pages = CollectionPage.objects.filter(run=run, stream="issues")
    assert pages.count() == 2  # 第二次 attempt=1 与已有逻辑页重复，不新增


def test_record_page_network_retries_not_recorded_as_pages():
    """瞬时网络故障重试（status=0）非限流审计，不得生成 rate_limited 页。"""
    run = _run()
    name = _name()
    resp = _page([{"number": 1,
                   "created_at": "2026-11-01T00:00:00Z", "closed_at": None,
                   "updated_at": "2026-11-01T00:00:00Z", "labels": []}])
    resp.attempts = 3
    resp.retries = [{"attempt": 1, "status": 0, "wait_seconds": 1.0,
                     "reset_at": None, "body_hash": "n" * 64, "url": "https://u/net"},
                    {"attempt": 2, "status": 0, "wait_seconds": 2.0,
                     "reset_at": None, "body_hash": "n" * 64, "url": "https://u/net"}]
    client = RoutesClient(pages={f"/repos/{OWNER}/{name}/issues": [resp]})

    from core.collector import IssueCollector
    IssueCollector(client, run).collect(OWNER, name)

    pages = CollectionPage.objects.filter(run=run, stream="issues")
    assert pages.count() == 1
    assert pages.get().rate_limited is False


def test_issue_collector_resume_from_checkpoint():
    run = _run()
    name = _name()
    cursor = "https://api.github.com/x?page=2"
    Checkpoint.objects.create(run=run, stream="issues",
                              target_key=f"{OWNER}/{name}#issues", cursor=cursor)
    client = RoutesClient(pages={
        f"/repos/{OWNER}/{name}/issues": [_page([{
            "number": 2,
            "created_at": "2026-11-02T00:00:00Z", "closed_at": None,
            "updated_at": "2026-11-02T00:00:00Z", "labels": []}])]})

    from core.collector import IssueCollector
    IssueCollector(client, run).collect(OWNER, name)

    assert client.paginate_calls[0][2] == cursor
    assert IssueSnapshot.objects.get(run=run).number == 2
    # 完成后 cursor 清空
    assert Checkpoint.objects.get(run=run, stream="issues").cursor == ""


# ----------------------------------------------------------------------
# 全流程编排与终态
# ----------------------------------------------------------------------

def _pipeline_client(compare_fails):
    name = _name()
    pages = {
        f"/repos/{OWNER}/{name}/issues": [_page([{
            "number": 1,
            "created_at": "2026-11-01T00:00:00Z", "closed_at": None,
            "updated_at": "2026-11-01T00:00:00Z", "labels": []}])],
        f"/repos/{OWNER}/{name}/pulls": [_page([{
            "number": 1, "state": "closed",
            "merged_at": "2026-11-10T00:00:00Z",
            "created_at": "2026-11-01T00:00:00Z",
            "updated_at": "2026-11-10T00:00:00Z",
            "base": {"sha": B, "ref": "main", "repo": {"id": 1}},
            "head": {"sha": H, "ref": "feat", "repo": {"id": 1, "fork": False}}}])],
        f"/repos/{OWNER}/{name}/issues/1/timeline": [
            _page([{"id": 301, "event": "closed",
                    "created_at": "2026-11-10T00:00:00Z"}])],
        f"/repos/{OWNER}/{name}/pulls/1/commits": [
            _page([{"sha": S1}, {"sha": H}])],
    }
    compare_path = f"/repos/{OWNER}/{name}/compare/{B}...{H}"
    if compare_fails:
        pages[compare_path] = NotFound("gone", status=404)
    else:
        pages[compare_path] = [_page(_compare_body(commits=[S1, H]))]
    gets = {f"/repos/{OWNER}/{name}": _resp({
        "name": name, "default_branch": "main", "fork": False,
        "owner": {"login": OWNER},
        "updated_at": "2026-12-01T00:00:00Z"})}
    graphql_resp = _resp(
        {"data": {"repository": {"pullRequest": {
            "mergeCommit": {"oid": "m" * 40},
            "commits": {"totalCount": 2}}}}})
    return RoutesClient(pages=pages, gets=gets, graphql_resp=graphql_resp), name


@pytest.mark.parametrize("compare_fails,expected_state", [
    (False, "SUCCESS"),
    (True, "PARTIAL"),
])
def test_collect_repository_pipeline(monkeypatch, compare_fails, expected_state):
    run = _run()
    fake, name = _pipeline_client(compare_fails)
    monkeypatch.setattr("core.collector.GitHubClient", lambda token=None: fake)

    result = collect_repository(run, OWNER, name)

    run.refresh_from_db()
    assert run.state == expected_state
    assert result["issues"] == 1
    assert result["prs"] == 1
    assert result["merge_sha"]["available"] == 1
    coverage = CollectionCoverage.objects.get(run=run)
    assert coverage.execution_success is True
    assert coverage.scope_complete is (expected_state == "SUCCESS")
    if compare_fails:
        assert CollectionStreamCoverage.objects.get(
            run=run, stream="compare").coverage_status == "PARTIAL"


def test_collect_repository_rate_limit_waiting(monkeypatch):
    run = _run()
    name = _name()

    class BoomClient:
        def get(self, path, params=None):
            raise RateLimited("rl", status=429, reset_at=time.time() + 60)

    monkeypatch.setattr("core.collector.GitHubClient", lambda token=None: BoomClient())

    with pytest.raises(GitHubError):
        collect_repository(run, OWNER, name)

    run.refresh_from_db()
    assert run.state == "WAITING_RATE_LIMIT"
    assert run.error
