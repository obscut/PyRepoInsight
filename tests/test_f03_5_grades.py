"""F03.5 离线回归测试：GraphQL 直接关闭证据接入 F03/1.3 等级决策
（docs/F03.5-plan.md；core/trace_grades.py 的 _decide/apply_grades；
core/trace_links.py 的 build_graphql_edges/_record_evidence）。

覆盖点（断言按代码现状，不照抄设计愿望；A4.1 P0-01 后按 F03/1.3 收紧）：
- 带事件时间且在窗口内的 CLOSER_PR 定位目标 PR，PR 已合并 + Landing CONFIRMED
  + 分类明确（BUG_FIX/FEATURE）→ 升 A；
- 无事件时间的 CLOSING_ISSUES_REF / CLOSED_BY_PR_REF（connection）与无时间的
  CLOSER_PR → 最高 B（存在观察窗口后的信息泄漏风险）；
- 带事件时间的 CLOSER_COMMIT 的 SHA 与已验证落地 SHA 一致 → 升 A；不一致 → 降 B 并记录缺陷原因；
  无事件时间的 CLOSER_COMMIT → 最高 B；
- availability_status 非 AVAILABLE 的 GraphQL 证据被忽略；
- 证据指向的 issue/pr 不在快照时进 gaps，不挂边；
- event_time 晚于窗口截止的关闭证据不合成 CLOSED 语义事件；
- 关闭后重新打开（revoked）→ CONFLICT，不升级；
- 正文 Fixes / 交叉引用最高 B；多来源关闭冲突降级 B；
- apply_grades 重跑幂等（reason 不重复追加等级后缀）；
- 全程零写入 F02 采集表。

全部离线：Mock 数据库 + 本地夹具；不联网、不读本地 Git 仓库（Landing 由夹具直接
构造为 CONFIRMED，供等级决策消费）。
"""
import hashlib
import json
from datetime import datetime, timedelta, timezone

import pytest

from analysis.management.commands.collection_manifest import snapshot
from analysis.models import (
    ClosingEvidence,
    CollectionCoverage,
    CollectionPage,
    CollectionRun,
    GitHubEvent,
    IssuePREdge,
    IssueSnapshot,
    Landing,
    PullRequestCommit,
    PullRequestSnapshot,
    Repository,
    TraceEvidence,
)
from core import raw_payloads
from core.collector import _protocol_hash
from core.github_client import REST_API_VERSION
from core.trace_grades import apply_grades
from core.trace_input import TraceContext, sha256_file
from core.trace_links import build

pytestmark = pytest.mark.django_db

OWNER, NAME = "acme", "widget"
NOW = datetime(2026, 12, 1, tzinfo=timezone.utc)
_counter = [0]


# ----------------------------------------------------------------------
# DB 夹具（对齐 tests/test_f03_batch2.py / batch3.py）
# ----------------------------------------------------------------------
def _repo():
    _counter[0] += 1
    return Repository.objects.create(
        slug=f"{OWNER}/{NAME}", github_id=400000 + _counter[0],
        node_id=f"n{_counter[0]}")


def _run():
    repo = _repo()
    run = CollectionRun.objects.create(
        repository=repo, state="SUCCESS", profile="research",
        protocol_hash=_protocol_hash(), api_version=REST_API_VERSION)
    CollectionCoverage.objects.create(
        run=run, execution_success=True, scope_complete=True,
        population_complete=True, evidence_complete=True)
    body = json.dumps([{"n": 1}]).encode()
    h = hashlib.sha256(body).hexdigest()
    CollectionPage.objects.create(
        run=run, stream="issues", target_key=f"{repo.slug}#issues",
        page_index=1, request_url="https://api.github.com/x", http_status=200,
        raw_payload_location=raw_payloads.save(body, h), raw_payload_hash=h,
        fetched_at=NOW)
    return run


def _issue(run, number, body="", title="", labels=None, closed=True):
    return IssueSnapshot.objects.create(
        run=run, repository=run.repository, number=number,
        is_pull_request=False, title=title, body=body,
        labels=labels or [], created_at=NOW,
        closed_at=NOW if closed else None, collected_at=NOW,
        payload_hash="p" * 64)


def _pr(run, number, body="", title="", labels=None, merged=True,
        merge_sha="", merged_at=NOW):
    status, source = ("AVAILABLE", "GRAPHQL_MERGE_COMMIT") if merge_sha else ("", "")
    return PullRequestSnapshot.objects.create(
        run=run, repository=run.repository, number=number,
        state="closed" if merged else "open", title=title, body=body,
        labels=labels or [], created_at=NOW, merged_at=merged_at if merged else None,
        observed_merge_sha=merge_sha, merge_sha_status=status,
        merge_sha_source=source, collected_at=NOW, payload_hash="p" * 64)


def _event(run, kind, number, type_, payload=None, created_at=NOW,
           source_id=None, timestamp_source="CREATED_AT"):
    _counter[0] += 1
    return GitHubEvent.objects.create(
        run=run, source_id=source_id or f"ev{_counter[0]}", type=type_,
        payload=payload or {}, target_kind=kind, target_number=number,
        created_at=created_at, collected_at=NOW,
        timestamp_source=timestamp_source, payload_hash="e" * 64)


def _close_evidence(run, *, evidence_type, issue_number, pr_number=None,
                    event_at=None, availability_status="AVAILABLE",
                    commit_sha="", closer_type="", related_repository=None,
                    event_node_id=""):
    """直接落 F02.2 ClosingEvidence 行（离线夹具，不经采集器）。

    related_repository 缺省为本次采集仓库（A4.1 P0-03：关联对象所属仓库）。
    """
    return ClosingEvidence.objects.create(
        run=run, repository=run.repository, issue_number=issue_number,
        pr_number=pr_number,
        related_repository=(run.repository.slug if related_repository is None
                            else related_repository),
        event_node_id=event_node_id, evidence_type=evidence_type,
        closer_type=closer_type, commit_sha=commit_sha, event_at=event_at,
        observed_at=NOW, source=f"GRAPHQL/{evidence_type}",
        raw_payload_sha256="", availability_status=availability_status)


def _confirmed_landing(ctx, pr, landed_commits):
    """构造 CONFIRMED Landing（夹具直接落库，供等级决策消费）。"""
    return Landing.objects.create(
        run=ctx.trace_run, pr_snapshot=pr,
        base_sha=pr.observed_base_sha or "", head_sha=pr.observed_head_sha or "",
        merge_strategy="MERGE", verification_method="LOCAL_GIT",
        scope_status="CONFIRMED", landed_commits=landed_commits, verified_at=NOW)


def _receipt(run, tmp_path):
    path = tmp_path / "receipt.json"
    path.write_text(json.dumps(snapshot(run.id), default=str), encoding="utf-8")
    return path


def _pipeline(run, tmp_path):
    """begin → build（证据边）→ apply_grades（等级判定）。

    Landing 不在此构造：需要 CONFIRMED 落地的用例显式调用 _confirmed_landing。
    """
    path = _receipt(run, tmp_path)
    ctx = TraceContext(run.id, str(path), sha256_file(path))
    ctx.begin()
    build(ctx)
    apply_grades(ctx)
    return ctx


def _edge(ctx, issue_number, pr_number):
    return IssuePREdge.objects.get(
        run=ctx.trace_run, issue_snapshot__number=issue_number,
        pr_snapshot__number=pr_number)


# ======================================================================
# 一、GraphQL 直接定位 PR 的证据 → 升 A
# ======================================================================
def test_closer_pr_locates_pr_upgrades_a(tmp_path):
    run = _run()
    issue = _issue(run, 1, labels=["bug"])
    pr = _pr(run, 11, merge_sha="b" * 40, merged_at=NOW - timedelta(hours=2))
    _close_evidence(run, evidence_type="CLOSER_PR", issue_number=1, pr_number=11,
                     event_at=NOW - timedelta(hours=1))

    ctx = _pipeline(run, tmp_path)
    _confirmed_landing(ctx, pr, ["b" * 40])
    apply_grades(ctx)

    edge = _edge(ctx, 1, 11)
    assert edge.grade == "A"
    assert edge.classification == "BUG_FIX"
    assert "等级 A" in edge.reason
    assert edge.evidence.filter(evidence_type="CLOSER_PR").count() == 1
    ctx.finish(True)


@pytest.mark.parametrize("evidence_type", [
    "CLOSING_ISSUES_REF", "CLOSED_BY_PR_REF",
])
def test_connection_ref_without_time_max_grade_b(tmp_path, evidence_type):
    """A4.1 P0-01：connection 证据无事件时间，只是关联关系，最高 B（不得升 A）。"""
    run = _run()
    issue = _issue(run, 1, labels=["enhancement"])  # FEATURE
    pr = _pr(run, 11, merge_sha="b" * 40, merged_at=NOW - timedelta(hours=2))
    # connection 无事件时间，不得用采集时间冒充（event_at 保持 None）
    _close_evidence(run, evidence_type=evidence_type, issue_number=1, pr_number=11,
                     event_at=None)

    ctx = _pipeline(run, tmp_path)
    _confirmed_landing(ctx, pr, ["b" * 40])
    apply_grades(ctx)

    edge = _edge(ctx, 1, 11)
    assert edge.grade == "B"
    assert edge.classification == "FEATURE"
    assert edge.evidence.filter(evidence_type=evidence_type).count() == 1
    assert "无直接关闭证据定位该 PR" in edge.reason
    assert "GraphQL 关闭关联无事件时间，最高 B" in edge.reason
    ctx.finish(True)


def test_untimed_closer_pr_max_grade_b(tmp_path):
    """A4.1 P0-01：无事件时间的 CLOSER_PR 存在观察窗口后信息泄漏风险，最高 B。"""
    run = _run()
    _issue(run, 1, labels=["bug"])
    pr = _pr(run, 11, merge_sha="b" * 40, merged_at=NOW - timedelta(hours=2))
    _close_evidence(run, evidence_type="CLOSER_PR", issue_number=1, pr_number=11,
                     event_at=None)

    ctx = _pipeline(run, tmp_path)
    _confirmed_landing(ctx, pr, ["b" * 40])
    apply_grades(ctx)

    edge = _edge(ctx, 1, 11)
    assert edge.grade == "B"
    assert "GraphQL 关闭执行者缺少事件时间，最高 B" in edge.reason
    ctx.finish(True)


# ======================================================================
# 二、CLOSER_COMMIT：SHA 与落地一致升 A；不一致降 B 并记录原因
# ======================================================================
def test_closer_commit_sha_matches_landing_upgrades_a(tmp_path):
    run = _run()
    issue = _issue(run, 1, body="Fixed by #11", labels=["bug"])
    pr = _pr(run, 11, merge_sha="b" * 40, merged_at=NOW - timedelta(hours=2))
    _close_evidence(run, evidence_type="CLOSER_COMMIT", issue_number=1,
                     commit_sha="b" * 40, closer_type="Commit",
                     event_at=NOW - timedelta(hours=1),
                     event_node_id="CE_close_1")

    ctx = _pipeline(run, tmp_path)
    _confirmed_landing(ctx, pr, ["b" * 40])
    apply_grades(ctx)

    edge = _edge(ctx, 1, 11)
    assert edge.grade == "A"
    # CLOSER_COMMIT 仅建证据行（target_kind=issue），不挂边
    assert TraceEvidence.objects.filter(
        run=ctx.trace_run, evidence_type="CLOSER_COMMIT").count() == 1
    ctx.finish(True)


def test_untimed_closer_commit_max_grade_b(tmp_path):
    """A4.1 P0-01：无事件时间的 CLOSER_COMMIT 即使 SHA 一致也最高 B。"""
    run = _run()
    _issue(run, 1, body="Fixed by #11", labels=["bug"])
    pr = _pr(run, 11, merge_sha="b" * 40, merged_at=NOW - timedelta(hours=2))
    _close_evidence(run, evidence_type="CLOSER_COMMIT", issue_number=1,
                     commit_sha="b" * 40, closer_type="Commit", event_at=None)

    ctx = _pipeline(run, tmp_path)
    _confirmed_landing(ctx, pr, ["b" * 40])
    apply_grades(ctx)

    edge = _edge(ctx, 1, 11)
    assert edge.grade == "B"
    assert "GraphQL 关闭提交缺少事件时间，最高 B" in edge.reason
    ctx.finish(True)


def test_closer_commit_sha_mismatch_downgrades_b_with_reason(tmp_path):
    run = _run()
    issue = _issue(run, 1, body="Fixed by #11", labels=["bug"])
    pr = _pr(run, 11, merge_sha="b" * 40, merged_at=NOW - timedelta(hours=2))
    _close_evidence(run, evidence_type="CLOSER_COMMIT", issue_number=1,
                     commit_sha="f" * 40, closer_type="Commit",
                     event_at=NOW - timedelta(hours=1))

    ctx = _pipeline(run, tmp_path)
    _confirmed_landing(ctx, pr, ["b" * 40])
    apply_grades(ctx)

    edge = _edge(ctx, 1, 11)
    assert edge.grade == "B"
    assert "关闭提交 SHA 与已验证落地 SHA 不一致" in edge.reason
    assert "无直接关闭证据定位该 PR" in edge.reason
    ctx.finish(True)


# ======================================================================
# 三、非 AVAILABLE 证据被忽略；缺失对象进 gaps 不挂边
# ======================================================================
def test_unavailable_graphql_evidence_is_ignored(tmp_path):
    run = _run()
    _issue(run, 1)
    _pr(run, 11)
    for status, etype in (("EMPTY", "CLOSER_PR"),
                           ("ACCESS_DENIED", "CLOSING_ISSUES_REF"),
                           ("FAILED", "CLOSED_BY_PR_REF"),
                           ("CONFLICT", "CLOSER_COMMIT")):
        _close_evidence(run, evidence_type=etype, issue_number=1, pr_number=11,
                        availability_status=status)

    ctx = _pipeline(run, tmp_path)

    assert TraceEvidence.objects.filter(run=ctx.trace_run).count() == 0
    assert IssuePREdge.objects.filter(run=ctx.trace_run).count() == 0
    # GraphQL 缺失对象/跨仓/归属未知清单不得出现
    gaps = ctx.gaps.as_dict()
    assert gaps["missing_referenced_objects"] == []
    assert gaps["cross_repo_references"] == []
    assert gaps["unowned_references"] == []
    ctx.finish(True)


def test_missing_issue_or_pr_recorded_as_gap_not_edge(tmp_path):
    run = _run()
    _issue(run, 1)
    _pr(run, 11)
    # Issue 不在快照
    _close_evidence(run, evidence_type="CLOSER_PR", issue_number=99, pr_number=11)
    # PR 不在快照
    _close_evidence(run, evidence_type="CLOSER_PR", issue_number=1, pr_number=98)
    # CLOSER_COMMIT 指向缺失 Issue
    _close_evidence(run, evidence_type="CLOSER_COMMIT", issue_number=97)

    ctx = _pipeline(run, tmp_path)

    gaps = ctx.gaps.as_dict()
    targets = [(g["target_kind"], g["target_number"])
               for g in gaps["missing_referenced_objects"]]
    assert ("issue", 99) in targets
    assert ("pr", 98) in targets
    assert ("issue", 97) in targets
    assert IssuePREdge.objects.filter(run=ctx.trace_run).count() == 0
    ctx.finish(True)


# ======================================================================
# 四、窗口截止：晚于 window_end 的关闭证据彻底排除（不落证据、不挂边、进 gaps）
# ======================================================================
def test_closing_evidence_after_window_end_excluded_from_timeline(tmp_path):
    run = _run()
    run.window_end = NOW
    run.save()
    _issue(run, 1, labels=["bug"])
    _pr(run, 11, merge_sha="b" * 40, merged_at=NOW - timedelta(hours=2))
    _close_evidence(run, evidence_type="CLOSER_PR", issue_number=1, pr_number=11,
                     event_at=NOW + timedelta(days=1))

    ctx = _pipeline(run, tmp_path)

    # 窗口之后的证据不落 TraceEvidence、不挂边
    assert TraceEvidence.objects.filter(
        run=ctx.trace_run, evidence_type="CLOSER_PR").count() == 0
    assert IssuePREdge.objects.filter(run=ctx.trace_run).count() == 0
    # 排除条目写入 missing_closing_events 补采清单
    gaps = ctx.gaps.as_dict()
    assert any("窗口截止之后" in g["reason"]
               for g in gaps["missing_closing_events"])
    ctx.finish(True)


# ======================================================================
# 五、重开撤销 → CONFLICT，不升级
# ======================================================================
def test_reopened_revoked_edge_is_conflict_not_a(tmp_path):
    run = _run()
    issue = _issue(run, 1, labels=["bug"])
    pr = _pr(run, 11, merge_sha="b" * 40, merged_at=NOW - timedelta(hours=3))
    _close_evidence(run, evidence_type="CLOSER_PR", issue_number=1, pr_number=11,
                     event_at=NOW - timedelta(hours=2))
    _event(run, "issue", 1, "reopened", {}, created_at=NOW - timedelta(hours=1))

    ctx = _pipeline(run, tmp_path)
    _confirmed_landing(ctx, pr, ["b" * 40])
    apply_grades(ctx)

    edge = _edge(ctx, 1, 11)
    assert edge.revoked is True
    assert edge.grade == "CONFLICT"
    assert edge.conflict_reason
    assert "重新打开" in edge.revoked_reason
    ctx.finish(True)


# ======================================================================
# 六、正文 Fixes / 交叉引用最高 B；多来源冲突降级 B
# ======================================================================
def test_body_fixes_reference_only_max_grade_b(tmp_path):
    run = _run()
    issue = _issue(run, 1, labels=["bug"])
    pr = _pr(run, 11, body="Fixes #1", merge_sha="b" * 40,
             merged_at=NOW - timedelta(hours=2))

    ctx = _pipeline(run, tmp_path)
    _confirmed_landing(ctx, pr, ["b" * 40])
    apply_grades(ctx)

    edge = _edge(ctx, 1, 11)
    assert edge.grade == "B"
    assert "无直接关闭证据定位该 PR" in edge.reason
    ctx.finish(True)


def test_multiple_closing_sources_downgrades_b(tmp_path):
    """同一 Issue 由两个 PR 先后关闭：最后有效关闭属于其他 PR / 同一 Issue
    存在多个关闭 PR，均记冲突缺陷，两条边最高 B（A-03 多来源冲突不自动升级）。"""
    run = _run()
    _issue(run, 1, labels=["bug"])
    pr11 = _pr(run, 11, merge_sha="b" * 40, merged_at=NOW - timedelta(hours=3))
    pr12 = _pr(run, 12, merge_sha="c" * 40, merged_at=NOW - timedelta(hours=2))
    # PR11 先关闭，PR12 后关闭 → 最后有效关闭执行者为 PR12
    _close_evidence(run, evidence_type="CLOSER_PR", issue_number=1, pr_number=11,
                     event_at=NOW - timedelta(hours=2))
    _close_evidence(run, evidence_type="CLOSER_PR", issue_number=1, pr_number=12,
                     event_at=NOW - timedelta(hours=1))

    ctx = _pipeline(run, tmp_path)
    _confirmed_landing(ctx, pr11, ["b" * 40])
    _confirmed_landing(ctx, pr12, ["c" * 40])
    apply_grades(ctx)

    edge11 = _edge(ctx, 1, 11)
    edge12 = _edge(ctx, 1, 12)
    # 边→11：最后有效关闭属于 PR12，执行者不一致；边→12：同一 Issue 多关闭 PR
    assert edge11.grade == "B"
    assert edge12.grade == "B"
    assert "最后有效关闭执行者与边 PR 不一致" in edge11.reason
    assert "同一 Issue 存在多个关闭 PR，关闭来源冲突" in edge12.reason
    ctx.finish(True)


# ======================================================================
# 七、apply_grades 重跑幂等；零写入 F02 表
# ======================================================================
def test_apply_grades_rerun_is_idempotent(tmp_path):
    run = _run()
    issue = _issue(run, 1, labels=["bug"])
    pr = _pr(run, 11, merge_sha="b" * 40, merged_at=NOW - timedelta(hours=2))
    _close_evidence(run, evidence_type="CLOSER_PR", issue_number=1, pr_number=11,
                     event_at=NOW - timedelta(hours=1))

    ctx = _pipeline(run, tmp_path)
    _confirmed_landing(ctx, pr, ["b" * 40])
    apply_grades(ctx)

    edge = _edge(ctx, 1, 11)
    first_reason = edge.reason
    apply_grades(ctx)
    edge.refresh_from_db()

    assert edge.reason == first_reason
    assert edge.reason.count("等级 A") == 1
    ctx.finish(True)


def test_grades_pipeline_zero_writes_f02_tables(tmp_path):
    run = _run()
    _issue(run, 1, labels=["bug"])
    pr = _pr(run, 11, merge_sha="b" * 40, merged_at=NOW - timedelta(hours=2))
    _close_evidence(run, evidence_type="CLOSER_PR", issue_number=1, pr_number=11,
                     event_at=NOW - timedelta(hours=1))

    before = dict(
        issues=IssueSnapshot.objects.count(),
        prs=PullRequestSnapshot.objects.count(),
        events=GitHubEvent.objects.count(),
        pages=CollectionPage.objects.count(),
        commits=PullRequestCommit.objects.count(),
        closing=ClosingEvidence.objects.count())

    ctx = _pipeline(run, tmp_path)
    _confirmed_landing(ctx, pr, ["b" * 40])
    apply_grades(ctx)

    after = dict(
        issues=IssueSnapshot.objects.count(),
        prs=PullRequestSnapshot.objects.count(),
        events=GitHubEvent.objects.count(),
        pages=CollectionPage.objects.count(),
        commits=PullRequestCommit.objects.count(),
        closing=ClosingEvidence.objects.count())
    assert before == after
    ctx.finish(True)
