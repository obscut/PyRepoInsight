"""F02.1 Batch 5 测试：API 版本/限流解析、声明提交数、Compare 晋升门槛、
Profile 语义、断点结算回溯、Timeline 410/去重、原始响应落盘、命令校验。

全部离线 Mock，不联网。真实 API 联调见 tests/test_f02_live.py（live 标记）。
"""
import hashlib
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
    GitHubEvent,
)
from core import raw_payloads
from core.collector import (
    IssueCollector,
    IssueTimelineCollector,
    PRCommitCollector,
    CompareCollector,
    collect_repository,
    _finalize_run,
    _config_summary,
    _protocol_hash,
    PROTOCOL_VERSION,
)
from core.github_client import (
    ApiResponse,
    GitHubClient,
    RateLimited,
    REST_API_VERSION,
)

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


def _run(profile="research"):
    return CollectionRun.objects.create(
        repository=_repo(), state="PENDING", profile=profile)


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


def _direct(run, pr, shas):
    for sha in shas:
        PullRequestCommit.objects.create(
            run=run, pr=pr, sha=sha, role="member",
            source="PR_COMMITS_API", observed_at=NOW, payload_hash="p" * 64)


def _resp(body, status=200, headers=None, url="https://api.github.com/x"):
    return ApiResponse(status=status, body=json.dumps(body).encode(),
                       headers=headers or {}, url=url)


def _page(body, next_url=""):
    headers = {}
    if next_url:
        headers["Link"] = f'<{next_url}>; rel="next"'
    return _resp(body, headers=headers)


def _compare_body(status="ahead", total=2, commits=(), base_sha=B, merge_base=B):
    return {
        "status": status, "ahead_by": total, "behind_by": 0,
        "total_commits": total,
        "base_commit": {"sha": base_sha},
        "merge_base_commit": {"sha": merge_base},
        "commits": [{"sha": s, "commit": {"message": "m"}} for s in commits],
    }


def _compare_client(name, payload, next_pages=None, head=H):
    pages = [payload] + (next_pages or [])
    return RoutesClient(pages={
        f"/repos/{OWNER}/{name}/compare/{B}...{head}": pages})


class RoutesClient:
    """path → 单响应(get) / 分页列表(paginate) / 异常；记录调用参数。"""

    def __init__(self, pages=None, gets=None, graphql_resp=None):
        self.pages = pages or {}
        self.gets = gets or {}
        self.graphql_resp = graphql_resp
        self.paginate_calls = []

    def get(self, path, params=None):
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
        if self.graphql_resp is None:
            raise AssertionError("graphql called unexpectedly")
        return self.graphql_resp


class EmptyClient:
    """无 Issue / 无 PR 的最小仓库：GraphQL 不应被调用。"""

    def get(self, path, params=None):
        return ApiResponse(
            status=200,
            body=json.dumps({
                "name": "widget", "default_branch": "main", "fork": False,
                "owner": {"login": "acme"},
                "updated_at": "2026-12-01T00:00:00Z"}).encode(),
            headers={}, url="https://api.github.com" + path)

    def paginate(self, path, params=None, max_pages=500, start_cursor=""):
        if False:
            yield
        return

    def graphql(self, query, variables=None):
        raise AssertionError("无 PR，不应调用 graphql")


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


# ----------------------------------------------------------------------
# B5-01：REST API 版本 2026-03-10 与 resources.core 解析
# ----------------------------------------------------------------------

def test_rest_request_carries_api_version_header(monkeypatch):
    captured = {}

    def fake_urlopen(req, timeout):
        captured.update({k.lower(): v for k, v in req.header_items()})
        return _FakeResp(200, _headers(), b"{}")

    monkeypatch.setattr("core.github_client.urllib.request.urlopen", fake_urlopen)
    GitHubClient(token="").get("/repos/a/b")

    assert captured.get("x-github-api-version") == "2026-03-10"


def test_graphql_request_sends_no_api_version_header(monkeypatch):
    captured = {}

    def fake_urlopen(req, timeout):
        captured.update({k.lower(): v for k, v in req.header_items()})
        return _FakeResp(200, _headers(), b'{"data": {}}')

    monkeypatch.setattr("core.github_client.urllib.request.urlopen", fake_urlopen)
    GitHubClient(token="").graphql("query { viewer { login } }")

    assert "x-github-api-version" not in captured


def test_rate_limit_parses_core_resources(monkeypatch):
    def fake_urlopen(req, timeout):
        return _FakeResp(200, _headers(), json.dumps({
            "resources": {"core": {"limit": 5000, "remaining": 4999,
                                   "reset": 1790000000}}}).encode())

    monkeypatch.setattr("core.github_client.urllib.request.urlopen", fake_urlopen)
    core = GitHubClient(token="").rate_limit()

    assert core == {"limit": 5000, "remaining": 4999, "reset": 1790000000}


def test_429_without_reset_uses_core_reset_fallback(monkeypatch):
    epoch = time.time() + 30

    def fake_urlopen(req, timeout):
        if req.full_url.endswith("/rate_limit"):
            return _FakeResp(200, _headers(), json.dumps({
                "resources": {"core": {"limit": 5000, "remaining": 0,
                                       "reset": int(epoch)}}}).encode())
        raise _http_error(429, _headers())

    monkeypatch.setattr("core.github_client.urllib.request.urlopen", fake_urlopen)
    client = GitHubClient(token="", max_retries=2)
    sleeps = []
    client._sleep = sleeps.append

    with pytest.raises(RateLimited) as excinfo:
        client.get("/repos/a/b")

    assert excinfo.value.reset_at == pytest.approx(epoch, abs=1)
    assert sleeps == [pytest.approx(30.0, abs=2.0)]


def test_collect_repository_records_api_version(monkeypatch):
    run = _run()
    run.api_version = ""
    run.save(update_fields=["api_version"])
    monkeypatch.setattr("core.collector.GitHubClient",
                        lambda token=None: EmptyClient())

    collect_repository(run, OWNER, _name())

    run.refresh_from_db()
    assert run.api_version == REST_API_VERSION


# ----------------------------------------------------------------------
# B5-02：PR 声明提交数（GraphQL totalCount）与 250 条截断检测
# ----------------------------------------------------------------------

def test_pr_commits_250_cap_declared_320_is_truncated():
    run = _run()
    pr = _pr(run, head=("c" * 40), declared=320)
    name = _name()
    shas = [f"{i:040d}" for i in range(250)]  # 250 条上限截断，head 不在其中
    client = RoutesClient(pages={
        f"/repos/{OWNER}/{name}/pulls/1/commits": [
            _page([{"sha": s} for s in shas])]})

    result = PRCommitCollector(client, run).collect(OWNER, name)

    ev = PRCommitCollectionEvidence.objects.get(pr=pr, collection_method="PR_COMMITS_API")
    assert ev.coverage_status == "TRUNCATED"
    assert ev.expected_commit_count == 320
    assert "声明 320" in ev.error_reason
    assert result["truncated"] == 1
    cov = CollectionStreamCoverage.objects.get(run=run, stream="pr_commits")
    assert cov.coverage_status == "PARTIAL"


def test_pr_commits_declared_unknown_is_unverified():
    run = _run()
    pr = _pr(run, head=H)  # declared=None：无法验证完整性，绝不标 COMPLETE
    name = _name()
    client = RoutesClient(pages={
        f"/repos/{OWNER}/{name}/pulls/1/commits": [
            _page([{"sha": H}])]})

    PRCommitCollector(client, run).collect(OWNER, name)

    ev = PRCommitCollectionEvidence.objects.get(pr=pr, collection_method="PR_COMMITS_API")
    assert ev.coverage_status == "UNVERIFIED"
    assert ev.expected_commit_count is None
    assert "声明" in ev.error_reason


def test_pr_commits_more_than_declared_is_unverified():
    run = _run()
    pr = _pr(run, head=S3, declared=1)
    name = _name()
    client = RoutesClient(pages={
        f"/repos/{OWNER}/{name}/pulls/1/commits": [
            _page([{"sha": S1}, {"sha": S3}])]})

    PRCommitCollector(client, run).collect(OWNER, name)

    ev = PRCommitCollectionEvidence.objects.get(pr=pr, collection_method="PR_COMMITS_API")
    assert ev.coverage_status == "UNVERIFIED"
    assert "超过声明" in ev.error_reason


# ----------------------------------------------------------------------
# B5-03 / B5-04：Compare 完整性晋升门槛与历史锚点保护
# ----------------------------------------------------------------------

def test_compare_declared_mismatch_never_complete():
    run = _run()
    pr = _pr(run, declared=5)
    _direct(run, pr, [S1, H])
    name = _name()
    client = _compare_client(name, _page(_compare_body(total=2, commits=[S1, H])))

    result = CompareCollector(client, run).collect(OWNER, name)

    ev = PRCommitCollectionEvidence.objects.get(pr=pr, collection_method="COMPARE_API")
    assert ev.coverage_status == "UNVERIFIED"
    assert ev.expected_commit_count == 5
    assert "声明 5" in ev.error_reason
    assert result == dict(targets=1, ok=0, failed=1)


def test_compare_head_ancestor_of_base_never_complete():
    """B5-04：BASE 已包含 HEAD（merge_base == head）时历史比较范围无效，
    即使集合数量自洽也不得晋升 COMPLETE。"""
    run = _run()
    pr = _pr(run, head=S2, declared=2)
    _direct(run, pr, [S1, S2])
    name = _name()
    client = _compare_client(
        name, _page(_compare_body(commits=[S1, S2], merge_base=S2)), head=S2)

    result = CompareCollector(client, run).collect(OWNER, name)

    ev = PRCommitCollectionEvidence.objects.get(pr=pr, collection_method="COMPARE_API")
    assert ev.base_head_relation == "HEAD_ANCESTOR_OF_BASE"
    assert ev.historical_anchor_verified is False
    assert ev.coverage_status == "UNVERIFIED"
    assert "历史比较范围" in ev.error_reason
    assert result == dict(targets=1, ok=0, failed=1)


def test_compare_diverged_with_valid_anchors_is_complete():
    """DIVERGED 关系允许晋升：历史比较范围有效。"""
    run = _run()
    pr = _pr(run, declared=2)
    _direct(run, pr, [S1, H])
    name = _name()
    client = _compare_client(
        name, _page(_compare_body(status="diverged", commits=[S1, H],
                                  merge_base=S2)))

    result = CompareCollector(client, run).collect(OWNER, name)

    ev = PRCommitCollectionEvidence.objects.get(pr=pr, collection_method="COMPARE_API")
    assert ev.base_head_relation == "DIVERGED"
    assert ev.historical_anchor_verified is True
    assert ev.coverage_status == "COMPLETE_DIRECT"
    assert result == dict(targets=1, ok=1, failed=0)


# ----------------------------------------------------------------------
# B5-05：Profile 语义与四项完整性字段
# ----------------------------------------------------------------------

def test_finalize_basic_profile_evidence_none():
    run = _run(profile="basic")
    for stream in ("issues", "pull_requests"):
        CollectionStreamCoverage.objects.create(
            run=run, stream=stream, coverage_status="COMPLETE")

    assert _finalize_run(run) is True

    run.refresh_from_db()
    assert run.state == "SUCCESS"
    cov = CollectionCoverage.objects.get(run=run)
    assert cov.population_complete is True
    assert cov.evidence_complete is None  # basic 不要求证据
    assert cov.scope_complete is True


def test_finalize_sample_profile_population_false():
    run = _run(profile="sample")
    CollectionStreamCoverage.objects.create(
        run=run, stream="issues", coverage_status="COMPLETE")

    assert _finalize_run(run) is False

    run.refresh_from_db()
    assert run.state == "PARTIAL"
    cov = CollectionCoverage.objects.get(run=run)
    assert cov.population_complete is False  # 样本非全量
    assert cov.scope_complete is False


def test_finalize_research_missing_stream_blocks_success():
    """research：必需流缺一（从未执行，无 coverage 行）即不得 SUCCESS。"""
    run = _run()
    for stream in ("issues", "pull_requests", "pr_commits", "compare",
                   "issue_timeline"):
        CollectionStreamCoverage.objects.create(
            run=run, stream=stream, coverage_status="COMPLETE")
    # pr_timeline 从未执行

    assert _finalize_run(run) is False

    run.refresh_from_db()
    assert run.state == "PARTIAL"
    cov = CollectionCoverage.objects.get(run=run)
    assert cov.scope_complete is False
    assert cov.evidence_complete is False


def test_finalize_success_despite_merge_sha_failure():
    """GraphQL merge SHA 是可选补采：失败不阻塞整体 SUCCESS。"""
    run = _run()
    pr = _pr(run)
    pr.merge_sha_status = "FAILED"
    pr.save(update_fields=["merge_sha_status"])
    for stream in ("issues", "pull_requests", "pr_commits", "compare",
                   "issue_timeline", "pr_timeline"):
        CollectionStreamCoverage.objects.create(
            run=run, stream=stream, coverage_status="EMPTY")

    assert _finalize_run(run) is True

    run.refresh_from_db()
    assert run.state == "SUCCESS"


# ----------------------------------------------------------------------
# B5-06：断点恢复后从持久化数据重建集合结算
# ----------------------------------------------------------------------

def test_pr_commit_settlement_rebuilds_from_db():
    """续采结算必须从 DB 重建完整集合，不能只算本次续采页。"""
    run = _run()
    pr = _pr(run, head=S3, declared=2)
    # 上一轮已采 S1，断点指向第 2 页
    PullRequestCommit.objects.create(
        run=run, pr=pr, sha=S1, role="member", source="PR_COMMITS_API",
        observed_at=NOW, payload_hash="p" * 64)
    name = _name()
    cursor = "https://api.github.com/x?page=2"
    Checkpoint.objects.create(run=run, stream="pr_commits",
                              target_key=f"{OWNER}/{name}#pr1#commits",
                              cursor=cursor)
    client = RoutesClient(pages={
        f"/repos/{OWNER}/{name}/pulls/1/commits": [_page([{"sha": S3}])]})

    result = PRCommitCollector(client, run).collect(OWNER, name)

    assert client.paginate_calls[0][2] == cursor  # 从断点 URL 续采
    ev = PRCommitCollectionEvidence.objects.get(pr=pr, collection_method="PR_COMMITS_API")
    assert ev.direct_commit_count == 2  # DB 重建：S1 + S3
    assert ev.collected_unique_count == 2
    assert ev.coverage_status == "COMPLETE_DIRECT"
    assert ev.anchor_verified is True
    assert result["commits"] == 2


# ----------------------------------------------------------------------
# B5-08：Timeline 410 Gone 识别与无 id 事件确定性去重
# ----------------------------------------------------------------------

def test_timeline_gone_marks_partial_with_reason():
    from core.github_client import Gone
    run = _run()
    _issue(run, number=1)
    name = _name()
    client = RoutesClient(pages={
        f"/repos/{OWNER}/{name}/issues/1/timeline":
            Gone("gone", status=410)})

    result = IssueTimelineCollector(client, run).collect(OWNER, name)

    assert result == dict(targets=1, ok=0, failed=1, events=0)
    cov = CollectionStreamCoverage.objects.get(run=run, stream="issue_timeline")
    assert cov.coverage_status == "PARTIAL"
    assert "410 Gone" in cov.error_reason
    cp = Checkpoint.objects.get(run=run, stream="issue_timeline")
    assert cp.cursor == ""  # 资源永久消失，清空续采点


def test_timeline_event_without_id_gets_generated_dedup_key():
    run = _run()
    _issue(run, number=1)
    name = _name()
    items = [{"event": "referenced", "commit_id": "x"}]
    pages = {f"/repos/{OWNER}/{name}/issues/1/timeline": [_page(items)]}

    result = IssueTimelineCollector(RoutesClient(pages=pages), run).collect(OWNER, name)
    assert result["events"] == 1

    ev = GitHubEvent.objects.get(run=run)
    assert ev.source_id.startswith("gen:")
    assert ev.source_id_generated is True
    assert ev.created_at is None
    assert ev.timestamp_source == "UNKNOWN"
    assert ev.collected_at is not None
    assert ev.target_kind == "issue" and ev.target_number == 1

    # 确定性键：重复采集不重复
    result2 = IssueTimelineCollector(
        RoutesClient(pages=pages), run).collect(OWNER, name)
    assert result2["events"] == 0
    assert GitHubEvent.objects.filter(run=run).count() == 1


# ----------------------------------------------------------------------
# B5-09：原始响应落盘与回放校验
# ----------------------------------------------------------------------

def test_raw_payload_saved_and_verifiable(settings, tmp_path):
    settings.PYREPO_RAW_PAYLOAD_DIR = tmp_path / "raw"
    body = b'{"a": 1}'
    h = hashlib.sha256(body).hexdigest()

    loc = raw_payloads.save(body, h)

    assert loc == f"file:{h}.bin"
    assert (tmp_path / "raw" / f"{h}.bin").read_bytes() == body
    assert raw_payloads.load(loc) == body
    assert raw_payloads.verify(loc) is True
    assert raw_payloads.verify("file:deadbeef.bin") is False  # 不存在
    assert raw_payloads.verify("blob:abc") is False  # 非 file: 不可回放


def test_raw_payload_hash_collision_raises(settings, tmp_path):
    settings.PYREPO_RAW_PAYLOAD_DIR = tmp_path / "raw"
    body = b"content"
    h = hashlib.sha256(body).hexdigest()
    (tmp_path / "raw").mkdir(parents=True)
    (tmp_path / "raw" / f"{h}.bin").write_bytes(b"different")

    with pytest.raises(RuntimeError):
        raw_payloads.save(body, h)


def test_collection_page_location_is_file_and_verifiable():
    run = _run()
    name = _name()
    body = json.dumps([{
        "number": 1,
        "created_at": "2026-11-01T00:00:00Z", "closed_at": None,
        "updated_at": "2026-11-01T00:00:00Z", "labels": []}]).encode()
    resp = ApiResponse(status=200, body=body, headers={},
                       url="https://api.github.com/x")
    client = RoutesClient(pages={f"/repos/{OWNER}/{name}/issues": [resp]})

    IssueCollector(client, run).collect(OWNER, name)

    page = CollectionPage.objects.get(run=run, stream="issues")
    assert page.raw_payload_location.startswith("file:")
    assert page.raw_payload_hash == hashlib.sha256(body).hexdigest()
    assert raw_payloads.verify(page.raw_payload_location) is True
    assert raw_payloads.load(page.raw_payload_location) == body


# ----------------------------------------------------------------------
# B5-10：collect 命令参数与 run-id 恢复配置校验
# ----------------------------------------------------------------------

from django.core.management import call_command
from django.core.management.base import CommandError


def test_command_rejects_bad_profile():
    with pytest.raises(CommandError, match="Profile"):
        call_command("collect", "Acme/Widget", profile="bogus")


def test_command_rejects_naive_window():
    with pytest.raises(CommandError, match="时区"):
        call_command("collect", "Acme/Widget", window_start="2026-01-01T00:00:00")


def test_command_rejects_reversed_window():
    with pytest.raises(CommandError, match="反向"):
        call_command("collect", "Acme/Widget",
                     window_start="2026-02-01T00:00:00Z",
                     window_end="2026-01-01T00:00:00Z")


def test_command_resume_unknown_run():
    with pytest.raises(CommandError, match="不存在"):
        call_command("collect", "Acme/Widget", run_id=999999)


def test_command_resume_validates_consistency():
    repo = Repository.objects.create(slug="acme/widget")
    summary = _config_summary("acme/widget", "basic", None, None,
                              REST_API_VERSION)
    run = CollectionRun.objects.create(
        repository=repo, state="WAITING_RATE_LIMIT", profile="basic",
        api_version=REST_API_VERSION, protocol_hash=_protocol_hash(),
        config_summary=summary)

    with pytest.raises(CommandError, match="Profile 不一致"):
        call_command("collect", "Acme/Widget", run_id=run.pk)  # 默认 research

    run.config_summary = "0" * 64
    run.save(update_fields=["config_summary"])
    with pytest.raises(CommandError, match="配置摘要"):
        call_command("collect", "Acme/Widget", run_id=run.pk, profile="basic")

    run.config_summary = summary
    run.api_version = ""
    run.save(update_fields=["config_summary", "api_version"])
    with pytest.raises(CommandError, match="API 版本"):
        call_command("collect", "Acme/Widget", run_id=run.pk, profile="basic")


def test_command_new_run_records_config_and_runs(monkeypatch):
    monkeypatch.setattr("core.collector.GitHubClient",
                        lambda token=None: EmptyClient())

    call_command("collect", "Acme/Widget")

    repo = Repository.objects.get(slug="acme/widget")
    run = CollectionRun.objects.get(repository=repo)
    assert run.api_version == REST_API_VERSION
    assert run.protocol_hash == _protocol_hash()
    assert run.config_summary == _config_summary(
        "acme/widget", "research", None, None, REST_API_VERSION)
    assert run.state == "SUCCESS"
    assert PROTOCOL_VERSION == "PyRepoInsight/F02.1/V1.2.1"


def test_command_resume_same_config_reruns(monkeypatch):
    repo = Repository.objects.create(slug="acme/widget")
    run = CollectionRun.objects.create(
        repository=repo, state="PARTIAL", profile="research",
        api_version=REST_API_VERSION, protocol_hash=_protocol_hash(),
        config_summary=_config_summary("acme/widget", "research", None, None,
                                       REST_API_VERSION))
    monkeypatch.setattr("core.collector.GitHubClient",
                        lambda token=None: EmptyClient())

    call_command("collect", "Acme/Widget", run_id=run.pk)

    run.refresh_from_db()
    assert run.state == "SUCCESS"
    assert CollectionRun.objects.filter(repository=repo).count() == 1  # 未新建


@pytest.mark.parametrize("profile,population", [("sample", False), ("basic", True)])
def test_list_profiles_skip_evidence(monkeypatch, profile, population):
    run = _run(profile)
    monkeypatch.setattr("core.collector.GitHubClient", lambda **kw: EmptyClient())
    result = collect_repository(run, OWNER, _name())
    assert result["compare"] is None
    assert run.state == "SUCCESS"
    assert run.coverage.scope_complete is True
    assert run.coverage.population_complete is population
    assert run.coverage.evidence_complete is None


@pytest.mark.parametrize("head,declared,expected", [(S1, 2, True), (H, 2, False), (S1, None, False)])
def test_direct_membership_requires_head_and_count(head, declared, expected):
    run = _run()
    pr = _pr(run, head=head, declared=declared)
    name = _name()
    client = RoutesClient(pages={
        f"/repos/{OWNER}/{name}/pulls/1/commits": [_page([{"sha": S1}, {"sha": S2}])]})
    PRCommitCollector(client, run).collect(OWNER, name)
    assert pr.collection_evidence.get().membership_verified is expected
    assert (run.stream_coverages.get().coverage_status == "COMPLETE") is expected


def test_compare_without_total_never_complete():
    run = _run()
    pr = _pr(run, declared=2)
    _direct(run, pr, [S1, H])
    body = _compare_body(commits=[S1, H])
    del body["total_commits"]
    CompareCollector(_compare_client(_name(), _page(body)), run).collect(OWNER, _name())
    assert pr.collection_evidence.get().coverage_status == "UNVERIFIED"


def test_manifest_detects_changed_rows_and_missing_payload(monkeypatch, tmp_path, settings):
    from django.core.management import call_command, CommandError
    run = _run("basic")
    monkeypatch.setattr("core.collector.GitHubClient", lambda **kw: EmptyClient())
    collect_repository(run, OWNER, _name())
    args = ("collection_manifest", run.pk, tmp_path / "manifest.json")
    call_command(*args)
    call_command(*args, verify=True)
    extra = _issue(run)
    with pytest.raises(CommandError, match="不一致"):
        call_command(*args, verify=True)
    extra.delete()
    next(settings.PYREPO_RAW_PAYLOAD_DIR.glob("*.bin")).unlink()
    with pytest.raises(CommandError, match="原始响应"):
        call_command(*args, verify=True)


def test_timeline_identity_scoped_by_target():
    run = _run()
    _issue(run, 1)
    _issue(run, 2)
    client = RoutesClient(pages={
        f"/repos/{OWNER}/{_name()}/issues/{n}/timeline": [
            _page([{"event": "referenced", "id": 23}, {"event": "commented"}])]
        for n in (1, 2)})
    collector = IssueTimelineCollector(client, run)
    for _ in range(2):
        collector.collect(OWNER, _name())
    assert sorted(run.events.values_list("target_number", flat=True)) == [1, 1, 2, 2]
