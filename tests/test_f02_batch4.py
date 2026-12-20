"""F02.1 Batch 4 测试：403 二次限流区分、Compare 完整性、状态一致性。

全部离线 Mock，不联网。真实 API 联调见 tests/test_f02_live.py（live 标记）。
"""
import io
import json
import time
from datetime import datetime, timezone
from email.message import Message

import pytest
import urllib.error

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
)
from core import collector as collector_mod
from core.collector import (
    IssueCollector,
    CompareCollector,
    MergeCommitShaCollector,
    collect_repository,
    _finalize_run,
)
from core.github_client import (
    ApiResponse,
    GitHubClient,
    GitHubError,
    RateLimited,
    Forbidden,
    NotFound,
)

pytestmark = pytest.mark.django_db

OWNER = "acme"
B = "b" * 40
H = "h" * 40
S1, S2 = "1" * 40, "2" * 40
NOW = datetime(2026, 12, 1, tzinfo=timezone.utc)
_counter = [0]


def _repo():
    _counter[0] += 1
    return Repository.objects.create(slug=f"acme/widget{_counter[0]}")


def _name():
    return f"widget{_counter[0]}"


def _run():
    return CollectionRun.objects.create(
        repository=_repo(), state="PENDING", profile="research")


def _pr(run, number=1, base=B, head=H, merged=True, declared=None):
    return PullRequestSnapshot.objects.create(
        run=run, repository=run.repository, number=number,
        state="closed" if merged else "open",
        merged_at=NOW if merged else None,
        observed_base_sha=base, observed_head_sha=head,
        base_ref="main", head_ref="feat",
        declared_commit_count=declared,
        collected_at=NOW, payload_hash="p" * 64)


def _direct(run, pr, shas):
    for sha in shas:
        PullRequestCommit.objects.create(
            run=run, pr=pr, sha=sha, source="PR_COMMITS_API",
            role="member", observed_at=NOW, payload_hash="p" * 64)


def _resp(body, status=200, headers=None, url="https://api.github.com/x"):
    return ApiResponse(status=status, body=json.dumps(body).encode(),
                       headers=headers or {}, url=url)


def _page(body, next_url=""):
    headers = {}
    if next_url:
        headers["Link"] = f'<{next_url}>; rel="next"'
    return _resp(body, headers=headers)


def _compare_body(total=1, commits=(), merge_base=B, status="ahead"):
    return dict(total_commits=total, status=status,
                ahead_by=total, behind_by=0,
                base_commit={"sha": B}, merge_base_commit={"sha": merge_base},
                commits=[{"sha": s} for s in commits])


def _compare_client(name, first, next_pages=(), base=B, head=H):
    pages = {f"/repos/{OWNER}/{name}/compare/{base}...{head}": [first, *next_pages]}
    return _RoutesClient(pages=pages)


class _RoutesClient:
    def __init__(self, pages=None, gets=None, graphql_resp=None):
        self.pages = pages or {}
        self.gets = gets or {}
        self.graphql_resp = graphql_resp

    def get(self, path, params=None):
        entry = self.gets.get(path)
        if entry is None:
            raise AssertionError(f"unexpected get: {path}")
        if isinstance(entry, Exception):
            raise entry
        return entry

    def paginate(self, path, params=None, max_pages=500, start_cursor=""):
        entry = self.pages.get(path)
        if entry is None:
            raise AssertionError(f"unexpected paginate: {path}")
        if isinstance(entry, Exception):
            raise entry
        for resp in entry:
            yield resp

    def graphql(self, query, variables=None):
        if isinstance(self.graphql_resp, Exception):
            raise self.graphql_resp
        return self.graphql_resp


# ----------------------------------------------------------------------
# 403 二次限流 vs 普通权限错误（github_client）
# ----------------------------------------------------------------------

def _headers(**kw):
    msg = Message()
    for key, value in kw.items():
        msg[key] = value
    return msg


def _http_error(status, headers=None, body=b'{"message": "denied"}'):
    return urllib.error.HTTPError(
        "https://api.github.com/x", status, "error", headers or _headers(),
        io.BytesIO(body))


class _FakeResp:
    def __init__(self, status=200, headers=None, body=b"{}"):
        self.status = status
        self.headers = headers or _headers()
        self._body = body

    def read(self):
        return self._body

    def __enter__(self):
        return self

    def __exit__(self, *args):
        return False


def test_403_with_retry_after_is_rate_limited(monkeypatch):
    monkeypatch.setattr(
        "core.github_client.urllib.request.urlopen",
        lambda req, timeout: (_ for _ in ()).throw(
            _http_error(403, _headers(**{"Retry-After": "60"}))))
    client = GitHubClient(token="")
    # B5-11：注入模拟等待，Mock 测试绝不真实睡眠
    sleeps = []
    client._sleep = sleeps.append

    with pytest.raises(RateLimited) as excinfo:
        client.get("/repos/a/b")
    exc = excinfo.value
    assert exc.status == 403
    assert exc.reset_at is not None
    assert 55 <= exc.reset_at - time.time() <= 65
    assert sleeps == [pytest.approx(60.0, abs=5.0)] * 2  # 3 次尝试中等待 2 次


def test_403_with_remaining_zero_is_rate_limited(monkeypatch):
    monkeypatch.setattr(
        "core.github_client.urllib.request.urlopen",
        lambda req, timeout: (_ for _ in ()).throw(
            _http_error(403, _headers(**{"X-RateLimit-Remaining": "0"}))))
    client = GitHubClient(token="")

    with pytest.raises(RateLimited):
        client.get("/repos/a/b")


def test_403_plain_permission_error_stays_forbidden(monkeypatch):
    hdrs = _headers(**{"X-RateLimit-Remaining": "4999"})
    monkeypatch.setattr(
        "core.github_client.urllib.request.urlopen",
        lambda req, timeout: (_ for _ in ()).throw(_http_error(403, hdrs)))
    client = GitHubClient(token="")

    with pytest.raises(Forbidden) as excinfo:
        client.get("/repos/a/b")
    assert excinfo.value.status == 403
    assert excinfo.value.headers.get("x-ratelimit-remaining") == "4999"


def test_403_with_reset_only_stays_forbidden(monkeypatch):
    """B5-07：单独存在 X-RateLimit-Reset（Remaining>0 且无其他限流证据）不能证明限流。"""
    far_reset = str(int(time.time()) + 3600)
    monkeypatch.setattr(
        "core.github_client.urllib.request.urlopen",
        lambda req, timeout: (_ for _ in ()).throw(
            _http_error(403, _headers(**{"X-RateLimit-Reset": far_reset,
                                         "X-RateLimit-Remaining": "100"}))))
    client = GitHubClient(token="")

    with pytest.raises(Forbidden):
        client.get("/repos/a/b")


def test_403_secondary_hint_in_body_is_rate_limited(monkeypatch):
    """B5-07：响应体明示 secondary rate limit 时按限流处理。"""
    monkeypatch.setattr(
        "core.github_client.urllib.request.urlopen",
        lambda req, timeout: (_ for _ in ()).throw(
            _http_error(403, _headers(), b'{"message": "You have exceeded a '
                        b'secondary rate limit"}')))

    with pytest.raises(RateLimited):
        GitHubClient(token="").get("/repos/a/b")


def test_410_gone_is_identified(monkeypatch):
    """B5-08：410 独立识别为 Gone，不落入通用 GitHubError。"""
    from core.github_client import Gone
    monkeypatch.setattr(
        "core.github_client.urllib.request.urlopen",
        lambda req, timeout: (_ for _ in ()).throw(_http_error(410)))
    client = GitHubClient(token="")

    with pytest.raises(Gone) as excinfo:
        client.get("/repos/a/b/issues/1/timeline")
    assert excinfo.value.status == 410


def test_long_reset_rate_limit_fails_fast_without_sleep(monkeypatch):
    """reset 远在 max_wait_seconds 之外（主限额耗尽）：不挂起等待，快速抛错。"""
    far_reset = str(int(time.time()) + 3600)
    monkeypatch.setattr(
        "core.github_client.urllib.request.urlopen",
        lambda req, timeout: (_ for _ in ()).throw(
            _http_error(403, _headers(**{"X-RateLimit-Reset": far_reset,
                                         "X-RateLimit-Remaining": "0"}))))
    client = GitHubClient(token="", max_retries=3)
    sleeps = []
    client._sleep = sleeps.append

    with pytest.raises(RateLimited) as excinfo:
        client.get("/repos/a/b")

    assert sleeps == []  # 未进入等待，立即失败
    assert excinfo.value.reset_at == float(far_reset)


def test_403_secondary_rate_limit_retries_then_succeeds(monkeypatch):
    calls = []
    sleeps = []

    def fake_urlopen(req, timeout):
        calls.append(1)
        if len(calls) == 1:
            raise _http_error(
                403, _headers(**{"Retry-After": "60", "X-RateLimit-Remaining": "0"}))
        return _FakeResp(status=200, body=b'{"ok": true}')

    monkeypatch.setattr("core.github_client.urllib.request.urlopen", fake_urlopen)
    client = GitHubClient(token="", max_retries=2)
    client._sleep = sleeps.append

    resp = client.get("/repos/a/b")

    assert resp.attempts == 2
    assert resp.rate_limited
    assert [r["status"] for r in resp.retries] == [403]
    assert sleeps == [pytest.approx(60.0, abs=5.0)]


def test_remote_disconnected_midbody_retries_then_succeeds(monkeypatch):
    """B5-12：读取阶段连接被远端关闭（裸 OSError，不经 URLError 包装）须重试。"""
    import http.client
    calls = []
    sleeps = []

    def fake_urlopen(req, timeout):
        calls.append(1)
        if len(calls) < 3:
            raise http.client.RemoteDisconnected(
                "Remote end closed connection without response")
        return _FakeResp(status=200, body=b'{"ok": true}')

    monkeypatch.setattr("core.github_client.urllib.request.urlopen", fake_urlopen)
    client = GitHubClient(token="", max_retries=3, backoff_base=1.0)
    client._sleep = sleeps.append

    resp = client.get("/repos/a/b")

    assert resp.attempts == 3
    assert [r["status"] for r in resp.retries] == [0, 0]
    assert resp.rate_limited is False
    assert sleeps == [1.0, 2.0]


def test_incomplete_read_midbody_retries_then_succeeds(monkeypatch):
    """B5-12：响应体读取中途截断（IncompleteRead，HTTPException 而非 OSError）须重试。"""
    import http.client
    calls = []
    sleeps = []

    class _TruncatedResp(_FakeResp):
        def read(self):
            raise http.client.IncompleteRead(b"partial", 1000)

    def fake_urlopen(req, timeout):
        calls.append(1)
        if len(calls) < 3:
            return _TruncatedResp()
        return _FakeResp(status=200, body=b'{"ok": true}')

    monkeypatch.setattr("core.github_client.urllib.request.urlopen", fake_urlopen)
    client = GitHubClient(token="", max_retries=3, backoff_base=1.0)
    client._sleep = sleeps.append

    resp = client.get("/repos/a/b")

    assert resp.attempts == 3
    assert [r["status"] for r in resp.retries] == [0, 0]
    assert resp.rate_limited is False
    assert sleeps == [1.0, 2.0]


# ----------------------------------------------------------------------
# Compare 完整性：不完整数据绝不标 COMPLETE
# ----------------------------------------------------------------------

def test_compare_truncated_never_complete(monkeypatch):
    run = _run()
    pr = _pr(run, head=S2)
    _direct(run, pr, [S1, S2])
    name = _name()
    client = _compare_client(
        name,
        _page(_compare_body(total=250, commits=[S1]),
              next_url="https://api.github.com/x?page=2"),
        head=S2)
    monkeypatch.setattr(CompareCollector, "MAX_PAGES", 1)

    result = CompareCollector(client, run).collect(OWNER, name)

    ev = PRCommitCollectionEvidence.objects.get(pr=pr, collection_method="COMPARE_API")
    assert ev.coverage_status == "TRUNCATED"
    assert ev.total_commits == 250
    assert ev.collected_unique_count == 1
    assert result == dict(targets=1, ok=0, failed=1)
    cov = CollectionStreamCoverage.objects.get(run=run, stream="compare")
    assert cov.coverage_status == "PARTIAL"


def test_compare_total_mismatch_unverified():
    run = _run()
    pr = _pr(run, head=S2)
    _direct(run, pr, [S1, S2])
    name = _name()
    # API 声称 3 个提交但只返回 2 个，且无下一页 → 总数不符，不得标 COMPLETE
    client = _compare_client(
        name, _page(_compare_body(total=3, commits=[S1, S2])), head=S2)

    result = CompareCollector(client, run).collect(OWNER, name)

    ev = PRCommitCollectionEvidence.objects.get(pr=pr, collection_method="COMPARE_API")
    assert ev.coverage_status == "UNVERIFIED"
    assert result == dict(targets=1, ok=0, failed=1)


def test_pr_collector_head_repo_null_survives():
    """真实场景：历史 PR 的 fork 仓库已删除，head.repo 为 null。"""
    from core.collector import PullRequestCollector
    run = _run()
    name = _name()
    pr_item = dict(
        number=1, state="closed", merged_at="2026-12-01T00:00:00Z",
        created_at="2026-12-01T00:00:00Z", updated_at="2026-12-01T00:00:00Z",
        base={"sha": B, "ref": "main", "repo": {"id": 1}},
        head={"sha": H, "ref": "feat", "repo": None})
    client = _RoutesClient(pages={
        f"/repos/{OWNER}/{name}/pulls": [_page([pr_item])]})

    collected = PullRequestCollector(client, run).collect(OWNER, name)

    assert collected == 1
    snap = PullRequestSnapshot.objects.get(run=run, number=1)
    assert snap.is_fork is False
    assert snap.head_repository_id is None
    assert snap.fork_repo_owner == "" and snap.fork_repo_name == ""
    assert snap.observed_head_sha == H


def test_timeline_event_without_created_at_survives():
    """真实场景：reviewed 事件无顶层 created_at，用 submitted_at 回落；
    B5-08：两者都无时 created_at 为 NULL，绝不把采集时间当历史事件时间。"""
    from core.collector import IssueTimelineCollector
    from analysis.models import IssueSnapshot, GitHubEvent
    run = _run()
    IssueSnapshot.objects.create(
        run=run, repository=run.repository, number=1,
        created_at=NOW, collected_at=NOW, payload_hash="p" * 64)
    name = _name()
    reviewed = dict(id=111, event="reviewed",
                    submitted_at="2026-12-01T00:00:00Z", user={"login": "x"})
    no_ts = dict(id=222, event="renamed")
    client = _RoutesClient(pages={
        f"/repos/{OWNER}/{name}/issues/1/timeline": [_page([reviewed, no_ts])]})

    IssueTimelineCollector(client, run).collect(OWNER, name)

    ev1 = GitHubEvent.objects.get(run=run, source_id="111")
    ev2 = GitHubEvent.objects.get(run=run, source_id="222")
    assert ev1.created_at == NOW
    assert ev1.timestamp_source == "SUBMITTED_AT"
    assert ev2.created_at is None  # B5-08：未知时间允许 NULL
    assert ev2.timestamp_source == "UNKNOWN"
    assert ev2.collected_at is not None  # 采集时间独立记录
    assert ev2.target_kind == "issue" and ev2.target_number == 1
    assert ev2.payload == no_ts


def test_collect_repository_unexpected_error_marks_failed(monkeypatch):
    """非预期异常（如数据形态错误）也必须写 FAILED 终态，不悬挂 RUNNING。"""
    class ExplodingClient:
        def __init__(self, token=None):
            pass

        def get(self, path, params=None):
            raise AttributeError("'NoneType' object has no attribute 'get'")

    monkeypatch.setattr(collector_mod, "GitHubClient", ExplodingClient)
    run = _run()

    with pytest.raises(AttributeError):
        collect_repository(run, OWNER, _name())

    run.refresh_from_db()
    assert run.state == "FAILED"
    assert "AttributeError" in run.error
    cov = CollectionCoverage.objects.get(run=run)
    assert cov.execution_success is False


def test_issue_collector_repeat_run_idempotent():
    """同一 run 重复采集：快照、审计页、checkpoint 均不重复。"""
    run = _run()
    name = _name()
    issue = dict(number=1, created_at="2026-12-01T00:00:00Z",
                 updated_at="2026-12-01T00:00:00Z", labels=[], state="open")
    client = _RoutesClient(pages={
        f"/repos/{OWNER}/{name}/issues": [_page([issue])]})

    first = IssueCollector(client, run).collect(OWNER, name)
    second = IssueCollector(client, run).collect(OWNER, name)

    assert first == 1
    assert second == 0  # 幂等：重复采集不产生新快照
    assert IssueSnapshot.objects.filter(run=run).count() == 1
    assert CollectionPage.objects.filter(run=run, stream="issues").count() == 1
    assert Checkpoint.objects.filter(run=run, stream="issues").count() == 1


# ----------------------------------------------------------------------
# GraphQL 异常与 Coverage 状态一致性
# ----------------------------------------------------------------------

def test_merge_sha_forbidden_marks_access_denied():
    run = _run()
    pr = _pr(run)
    name = _name()
    client = _RoutesClient(graphql_resp=Forbidden(
        "forbidden", status=403, body_hash="f" * 64, headers={"X-RateLimit-Remaining": "10"}))

    result = MergeCommitShaCollector(client, run).collect(OWNER, name)

    pr.refresh_from_db()
    assert pr.merge_sha_status == "ACCESS_DENIED"
    assert pr.declared_commit_count is None  # GraphQL 被拒，声明数无法获得
    assert result == dict(targets=1, available=0, declared=0)


def test_merge_sha_failure_finalizes_partial():
    run = _run()
    pr = _pr(run)
    name = _name()
    client = _RoutesClient(graphql_resp=_resp(
        {"errors": [{"message": "boom"}]}))

    MergeCommitShaCollector(client, run).collect(OWNER, name)
    complete = _finalize_run(run)

    run.refresh_from_db()
    pr.refresh_from_db()
    assert pr.merge_sha_status == "FAILED"
    assert pr.merge_sha_payload_hash
    assert complete is False
    assert run.state == "PARTIAL"
    cov = CollectionCoverage.objects.get(run=run)
    assert cov.execution_success is True
    assert cov.scope_complete is False
    assert cov.evidence_complete is False


def test_collect_repository_failure_writes_negative_coverage(monkeypatch):
    class FailingClient:
        def __init__(self, token=None):
            pass

        def get(self, path, params=None):
            raise GitHubError("network error on /repos/a/b: boom")

    monkeypatch.setattr(collector_mod, "GitHubClient", FailingClient)
    run = _run()

    with pytest.raises(GitHubError):
        collect_repository(run, OWNER, _name())

    run.refresh_from_db()
    assert run.state == "FAILED"
    cov = CollectionCoverage.objects.get(run=run)
    assert cov.execution_success is False
    assert cov.scope_complete is False


def test_rate_limit_waiting_keeps_coverage_unfinalized(monkeypatch):
    """B5-05：WAITING_RATE_LIMIT 非终止状态——不写负向 coverage，
    未结束指标保持 null，续采后由 _finalize_run 统一结算。"""
    class BoomClient:
        def get(self, path, params=None):
            raise RateLimited("rl", status=429, reset_at=time.time() + 60)

    monkeypatch.setattr(collector_mod, "GitHubClient", lambda token=None: BoomClient())
    run = _run()

    with pytest.raises(GitHubError):
        collect_repository(run, OWNER, _name())

    run.refresh_from_db()
    assert run.state == "WAITING_RATE_LIMIT"
    assert not CollectionCoverage.objects.filter(run=run).exists()


def test_success_run_has_positive_coverage():
    """终态 SUCCESS 时 Coverage 全为正向，且与流状态一致。"""
    run = _run()
    pr = _pr(run, head=S2, declared=2)  # B5-02：声明数量是完整性判定的前提
    _direct(run, pr, [S1, S2])
    name = _name()
    client = _RoutesClient(
        pages={
            f"/repos/{OWNER}/{name}/compare/{B}...{S2}": [
                _page(_compare_body(total=2, commits=[S1, S2]))]},
        graphql_resp=_resp(
            {"data": {"repository": {"pullRequest": {"mergeCommit": {"oid": "m" * 40}}}}}))
    # 其余流无数据 → EMPTY，不影响 scope 完整性
    for stream in ("issues", "pull_requests", "pr_commits",
                   "issue_timeline", "pr_timeline"):
        CollectionStreamCoverage.objects.create(
            run=run, stream=stream, coverage_status="EMPTY")

    MergeCommitShaCollector(client, run).collect(OWNER, name)
    CompareCollector(client, run).collect(OWNER, name)
    complete = _finalize_run(run)

    run.refresh_from_db()
    assert complete is True
    assert run.state == "SUCCESS"
    cov = CollectionCoverage.objects.get(run=run)
    assert cov.execution_success is True
    assert cov.scope_complete is True
    assert cov.evidence_complete is True
