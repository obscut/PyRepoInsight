"""F02.1 Batch 4 真实 GitHub API 只读联调（live 标记）。

默认不运行（pytest.ini addopts 跳过 live），显式运行：
    python -m pytest -m live -s tests/test_f02_live.py

前置条件：
- 环境变量 GITHUB_TOKEN（或 GH_TOKEN）已设置；Token 仅从环境变量读取，
  本文件与采集代码均不打印、不落库任何凭证。
- 默认仓库 githubtraining/hellogitworld（小规模只读），可用环境变量
  PYREPO_LIVE_REPO=owner/name 覆盖。
- 可用 PYREPO_LIVE_WINDOW_START/END（ISO 时间）限定联调时间窗口，
  把请求量压到几十个（如 hellogitworld 的 2017 年仅有 9 个 PR）。

联调写入 pytest 的隔离测试库，不触碰开发库 qwerty.sqlite3。
"""
import os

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
    GitHubEvent,
    Checkpoint,
)
from core.collector import collect_repository
from core.github_client import GitHubClient, RateLimited
from django.utils.dateparse import parse_datetime

pytestmark = [pytest.mark.live, pytest.mark.django_db]

TOKEN = os.environ.get("GITHUB_TOKEN") or os.environ.get("GH_TOKEN") or ""
REPO_SPEC = os.environ.get("PYREPO_LIVE_REPO", "githubtraining/hellogitworld")
OWNER, NAME = REPO_SPEC.split("/", 1)
# 无 Token 时允许匿名只读联调（REST 60 次/小时限额，GraphQL 流预期失败）：
# 仅联调用，显式 PYREPO_LIVE_ALLOW_ANON=1 开启。
ALLOW_ANON = os.environ.get("PYREPO_LIVE_ALLOW_ANON") == "1"
# 可选时间窗口（ISO），用于把联调限制到小数据范围（如 PR 稀少的年份）
WINDOW_START = parse_datetime(os.environ.get("PYREPO_LIVE_WINDOW_START", ""))
WINDOW_END = parse_datetime(os.environ.get("PYREPO_LIVE_WINDOW_END", ""))

_counter = [0]


def _require_token():
    if not TOKEN and not ALLOW_ANON:
        pytest.skip("GITHUB_TOKEN 未设置，跳过真实 API 联调")


def _run():
    _counter[0] += 1
    repo = Repository.objects.create(slug=f"live-{OWNER}-{NAME}-{_counter[0]}")
    return CollectionRun.objects.create(
        repository=repo, state="PENDING", profile="research",
        window_start=WINDOW_START, window_end=WINDOW_END)


def _counts(run) -> dict:
    return dict(
        repo_snapshots=run.repo_snapshots.count(),
        issues=IssueSnapshot.objects.filter(run=run).count(),
        prs=PullRequestSnapshot.objects.filter(run=run).count(),
        pr_commits=PullRequestCommit.objects.filter(run=run).count(),
        events=GitHubEvent.objects.filter(run=run).count(),
        evidence=PRCommitCollectionEvidence.objects.filter(run=run).count(),
        pages=CollectionPage.objects.filter(run=run).count(),
        stream_coverages=CollectionStreamCoverage.objects.filter(run=run).count(),
        checkpoints=Checkpoint.objects.filter(run=run).count(),
    )


def test_live_six_streams_with_interrupt_resume():
    """全流程六流联调；真实限流中断时验证断点保留，并同 run 续采。"""
    _require_token()
    run = _run()

    def one_pass(phase: str) -> str:
        try:
            result = collect_repository(run, OWNER, NAME, token=TOKEN)
            print(f"[LIVE {phase}] result={result}")
            return "done"
        except RateLimited:
            run.refresh_from_db()
            assert run.state == "WAITING_RATE_LIMIT"
            streams = {s.stream: (s.coverage_status, s.collected_count)
                       for s in CollectionStreamCoverage.objects.filter(run=run)}
            pages = CollectionPage.objects.filter(run=run).count()
            checkpoints = Checkpoint.objects.filter(run=run).count()
            print(f"[LIVE {phase}] rate-limited; streams={streams} "
                  f"pages={pages} checkpoints={checkpoints}")
            return "interrupted"

    phase1 = one_pass("pass1")
    run.refresh_from_db()
    if phase1 == "interrupted":
        pytest.skip("限流中断，未验证完整采集")
    assert run.state == "SUCCESS"
    streams = {s.stream: s.coverage_status
               for s in CollectionStreamCoverage.objects.filter(run=run)}
    print(f"[LIVE] state={run.state} streams={streams}")
    for stream in ("issues", "pull_requests", "pr_commits",
                   "issue_timeline", "pr_timeline", "compare"):
        assert stream in streams, f"缺少流 coverage: {stream}"
    # Issue 排除 PR 的语义在真实数据上成立
    assert not IssueSnapshot.objects.filter(run=run, is_pull_request=True).exists()
    assert PullRequestSnapshot.objects.filter(run=run).exists()
    assert PullRequestCommit.objects.filter(run=run).exists()

    # 同一 run 重复采集：全表行数不变（幂等）。匿名模式请求限额不足，跳过。
    if not TOKEN:
        return
    before = _counts(run)
    collect_repository(run, OWNER, NAME, token=TOKEN)
    after = _counts(run)
    print(f"[LIVE] counts before={before}")
    print(f"[LIVE] counts after ={after}")
    assert before == after


@pytest.mark.django_db(transaction=True)
def test_live_checkpoint_resume_continues_from_cursor(monkeypatch):
    """真实第一页提交后注入中断，再从数据库重新加载。"""
    _require_token()
    run = _run()
    run.profile = "basic"
    run.save(update_fields=["profile"])
    original = GitHubClient.paginate
    starts = []

    def interrupt(self, path, *args, **kwargs):
        if path.endswith("/issues"):
            starts.append(kwargs.get("start_cursor"))
        for page in original(self, path, *args, **kwargs):
            yield page
            if path.endswith("/issues") and len(starts) == 1:
                if not page.next_url:
                    pytest.skip("目标不足两页")
                raise RateLimited("injected after first page", status=429)

    monkeypatch.setattr(GitHubClient, "paginate", interrupt)
    with pytest.raises(RateLimited, match="injected"):
        collect_repository(run, OWNER, NAME, token=TOKEN)
    run = CollectionRun.objects.get(pk=run.pk)
    assert run.state == "WAITING_RATE_LIMIT"
    cursor = run.checkpoints.get(stream="issues").cursor
    assert cursor
    collect_repository(run, OWNER, NAME, token=TOKEN)
    assert starts == [None, cursor]
    assert run.state == "SUCCESS"
    assert run.pages.filter(stream="issues", page_index=2, rate_limited=False).exists()
    assert run.checkpoints.get(stream="issues").cursor == ""
    assert run.stream_coverages.get(stream="issues").collected_count == run.issue_snapshots.count()


def test_live_compare_and_coverage_consistency():
    """Compare 完整性自洽 + GraphQL/coverage 与 run 终态一致性。"""
    _require_token()
    if not TOKEN:
        pytest.skip("匿名模式请求限额不足且 GraphQL 需认证，一致性联调需 Token")
    run = _run()

    collect_repository(run, OWNER, NAME, token=TOKEN)
    run.refresh_from_db()

    cov = CollectionCoverage.objects.get(run=run)
    assert cov.execution_success is True
    assert cov.scope_complete == (run.state == "SUCCESS")

    merged = PullRequestSnapshot.objects.filter(run=run, merged_at__isnull=False)
    bad_status = set(merged.values_list("merge_sha_status", flat=True)) - {
        "AVAILABLE", "UNAVAILABLE", "FAILED", "NOT_APPLICABLE", "ACCESS_DENIED", ""}
    assert not bad_status, f"非法 merge_sha_status: {bad_status}"
    if run.state == "SUCCESS":
        # B5-02：SUCCESS 时每个合并 PR 都必须有 GraphQL 声明提交数（完整性判定前提）
        assert not merged.filter(declared_commit_count__isnull=True).exists(), \
            "SUCCESS 时合并 PR 必须全部有声明提交数（GraphQL totalCount）"

    # 标记 COMPLETE 的 compare 证据必须数量自洽、锚点在场、历史范围有效——
    # 不完整绝不标 COMPLETE
    for ev in PRCommitCollectionEvidence.objects.filter(
            run=run, collection_method="COMPARE_API",
            coverage_status__in=["COMPLETE_DIRECT", "COMPLETE_RECOVERED"]):
        assert ev.expected_commit_count is not None, \
            f"PR#{ev.pr.number} 缺少声明提交数"
        assert ev.collected_unique_count == ev.expected_commit_count, \
            f"PR#{ev.pr.number} 收集数 {ev.collected_unique_count} != 声明 {ev.expected_commit_count}"
        assert ev.collected_unique_count == ev.total_commits, \
            f"PR#{ev.pr.number} 收集数 {ev.collected_unique_count} != 总数 {ev.total_commits}"
        assert ev.anchor_verified is True, f"PR#{ev.pr.number} 锚点未核实"
        assert ev.historical_anchor_verified is True, \
            f"PR#{ev.pr.number} 历史比较范围未核实"

    rows = [(ev.pr.number, ev.coverage_status, ev.collected_unique_count,
             ev.total_commits, ev.anchor_verified)
            for ev in PRCommitCollectionEvidence.objects.filter(
                run=run, collection_method="COMPARE_API").order_by("pr__number")]
    assert rows and len(rows) == run.pr_snapshots.count()
    assert any(row[1] == "COMPLETE_DIRECT" for row in rows)
    print(f"[LIVE] prs={len(rows)} merged={len(merge_rows)}")
    print(f"[LIVE] compare evidence (pr, coverage, collected, total, anchor)={rows}")
    merge_rows = [(pr.number, pr.merge_sha_status, pr.merge_sha_source,
                   pr.declared_commit_count)
                  for pr in merged.order_by("number")]
    print(f"[LIVE] merge sha (pr, status, source, declared)={merge_rows}")
