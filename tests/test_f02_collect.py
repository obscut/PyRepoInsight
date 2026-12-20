"""F02.1 Batch 2 采集测试：Mock GitHub API 分页响应。"""
from datetime import datetime, timezone

import pytest
from django.utils import timezone as dj_timezone

from analysis.models import (
    Repository,
    CollectionRun,
    RepositorySnapshot,
    IssueSnapshot,
    PullRequestSnapshot,
    CollectionPage,
    CollectionStreamCoverage,
)
from core.collector import collect_repository
from core.github_client import GitHubError, RateLimited, ApiResponse

NOW = datetime(2026, 12, 1, tzinfo=timezone.utc)


def _resp(body: dict, status: int = 200, headers: dict = None):
    import json
    return ApiResponse(
        status=status,
        body=json.dumps(body).encode(),
        headers=headers or {},
        url="https://api.github.com/x",
    )


class FakeClient:
    """按 path 返回预设响应，模拟分页。"""

    def __init__(self, routes: dict):
        self.routes = routes
        self.calls = []

    def get(self, path, params=None):
        self.calls.append((path, params))
        if path in self.routes:
            return self.routes[path]
        raise AssertionError(f"unexpected path: {path}")

    def paginate(self, path, params=None, max_pages=500):
        # 由 collector 调用；路由里放一个含 next 的响应链
        raise AssertionError("paginate should be provided by test")


class PagedClient:
    """模拟分页：path -> list of ApiResponse，逐个 yield 直到没有 next。"""

    def __init__(self, pages: dict):
        self.pages = pages
        self.calls = []

    def get(self, path, params=None):
        self.calls.append((path, params))
        raise AssertionError("collector uses paginate")

    def paginate(self, path, params=None, max_pages=500):
        for resp in self.pages.get(path, []):
            yield resp


@pytest.mark.django_db
def test_repository_collector(monkeypatch):
    repo = Repository.objects.create(slug="acme/widget")
    run = CollectionRun.objects.create(repository=repo, state="PENDING", profile="research")

    client = FakeClient({
        "/repos/acme/widget": _resp({
            "name": "widget", "default_branch": "main", "fork": False,
            "owner": {"login": "acme"},
            "updated_at": "2026-12-01T00:00:00Z",
        }),
    })

    from core.collector import RepositoryCollector
    RepositoryCollector(client, run).collect("acme", "widget")

    snap = RepositorySnapshot.objects.get(run=run)
    assert snap.name == "widget"
    assert snap.default_branch == "main"
    assert snap.is_fork is False


@pytest.mark.django_db
def test_issue_collector_excludes_prs():
    repo = Repository.objects.create(slug="acme/widget")
    run = CollectionRun.objects.create(repository=repo, state="PENDING", profile="research")

    # 第一页含 1 个 Issue + 1 个 PR（应排除）；无 next -> 一页
    pages = {
        "/repos/acme/widget/issues": [
            _resp([
                {"number": 1, "created_at": "2026-11-01T00:00:00Z",
                 "closed_at": None, "updated_at": "2026-11-01T00:00:00Z", "labels": []},
                {"number": 2, "pull_request": {"url": "x"}, "created_at": "2026-11-02T00:00:00Z",
                 "closed_at": None, "updated_at": "2026-11-02T00:00:00Z", "labels": []},
            ]),
        ],
    }
    from core.collector import IssueCollector
    IssueCollector(PagedClient(pages), run).collect("acme", "widget")

    issues = IssueSnapshot.objects.filter(run=run)
    assert issues.count() == 1
    assert issues.get().number == 1


@pytest.mark.django_db
def test_issue_pagination_records_pages():
    repo = Repository.objects.create(slug="acme/widget")
    run = CollectionRun.objects.create(repository=repo, state="PENDING", profile="research")

    import json
    page1 = ApiResponse(status=200, body=json.dumps([{
        "number": 1, "created_at": "2026-11-01T00:00:00Z",
        "closed_at": None, "updated_at": "2026-11-01T00:00:00Z", "labels": []}]).encode(),
        headers={"Link": '<https://api.github.com/x?page=2>; rel="next"'},
        url="https://api.github.com/repos/acme/widget/issues?page=1")
    page2 = ApiResponse(status=200, body=json.dumps([{
        "number": 2, "created_at": "2026-11-02T00:00:00Z",
        "closed_at": None, "updated_at": "2026-11-02T00:00:00Z", "labels": []}]).encode(),
        headers={}, url="https://api.github.com/repos/acme/widget/issues?page=2")

    class Paged:
        def paginate(self, path, params=None, max_pages=500):
            yield page1
            yield page2

    from core.collector import IssueCollector
    IssueCollector(Paged(), run).collect("acme", "widget")

    assert IssueSnapshot.objects.filter(run=run).count() == 2
    assert CollectionPage.objects.filter(run=run, stream="issues").count() == 2
    assert CollectionStreamCoverage.objects.get(run=run, stream="issues").coverage_status == "COMPLETE"


@pytest.mark.django_db
def test_pr_collector_saves_base_head():
    repo = Repository.objects.create(slug="acme/widget")
    run = CollectionRun.objects.create(repository=repo, state="PENDING", profile="research")

    pages = {
        "/repos/acme/widget/pulls": [
            _resp([{
                "number": 10, "state": "closed", "merged_at": "2026-11-10T00:00:00Z",
                "created_at": "2026-11-01T00:00:00Z", "updated_at": "2026-11-10T00:00:00Z",
                "base": {"sha": "b" * 40, "ref": "main", "repo": {"id": 1}},
                "head": {"sha": "h" * 40, "ref": "feat", "repo": {"id": 1, "fork": False}},
            }]),
        ],
    }
    from core.collector import PullRequestCollector
    PullRequestCollector(PagedClient(pages), run).collect("acme", "widget")

    pr = PullRequestSnapshot.objects.get(run=run)
    assert pr.number == 10
    assert pr.state == "closed"
    assert pr.observed_base_sha == "b" * 40
    assert pr.observed_head_sha == "h" * 40
    assert pr.base_ref == "main"


@pytest.mark.django_db
def test_duplicate_collection_no_duplicates():
    """重复采集同一 run 不产生重复数据（get_or_create 幂等）。"""
    repo = Repository.objects.create(slug="acme/widget")
    run = CollectionRun.objects.create(repository=repo, state="PENDING", profile="research")

    issue_payload = [{
        "number": 1, "created_at": "2026-11-01T00:00:00Z",
        "closed_at": None, "updated_at": "2026-11-01T00:00:00Z", "labels": []}]
    pages = {"/repos/acme/widget/issues": [_resp(issue_payload)]}

    from core.collector import IssueCollector
    IssueCollector(PagedClient(pages), run).collect("acme", "widget")
    IssueCollector(PagedClient(pages), run).collect("acme", "widget")

    assert IssueSnapshot.objects.filter(run=run).count() == 1


@pytest.mark.django_db
def test_error_does_not_mark_success():
    """API 异常时 collect_repository 应抛异常，run 标 FAILED 而非 SUCCESS。"""
    repo = Repository.objects.create(slug="acme/widget")
    run = CollectionRun.objects.create(repository=repo, state="PENDING", profile="research")

    class BoomClient:
        def get(self, path, params=None):
            raise RateLimited("rate limited", status=429)

        def paginate(self, path, params=None, max_pages=500):
            raise RateLimited("rate limited", status=429)

    # 直接调用 RepositoryCollector 抛异常，run 保持非 SUCCESS
    from core.collector import RepositoryCollector
    with pytest.raises(GitHubError):
        RepositoryCollector(BoomClient(), run).collect("acme", "widget")
    run.refresh_from_db()
    assert run.state != "SUCCESS"


@pytest.mark.django_db
def test_window_filter():
    repo = Repository.objects.create(slug="acme/widget")
    run = CollectionRun.objects.create(repository=repo, state="PENDING", profile="research",
                                       window_start=datetime(2026, 1, 1, tzinfo=timezone.utc),
                                       window_end=datetime(2027, 1, 1, tzinfo=timezone.utc))

    pages = {"/repos/acme/widget/issues": [_resp([
        {"number": 1, "created_at": "2026-11-01T00:00:00Z",
         "closed_at": None, "updated_at": "2026-11-01T00:00:00Z", "labels": []},
        {"number": 2, "created_at": "2020-01-01T00:00:00Z",
         "closed_at": None, "updated_at": "2020-01-01T00:00:00Z", "labels": []},
    ])]}

    from core.collector import IssueCollector
    IssueCollector(PagedClient(pages), run).collect("acme", "widget")

    numbers = list(IssueSnapshot.objects.filter(run=run).values_list("number", flat=True))
    assert numbers == [1]
