"""F03.2 验收：引用解析、事件归一、证据边与分类规则
（docs/F03-plan.md §3 F03.2 退出条件：正反例逐条匹配，重复证据不重复计数，
保留每个判断依据；§4 后续回归：普通引用与关闭引用区别、注释和代码块、
重新打开、时区边界、标签冲突、Fork 删除、超过 250 的残缺成员）。

全部离线，Mock 数据库 + 本地夹具；TraceRun 走完整 begin→build→finish。
"""
import hashlib
import json
from datetime import datetime, timedelta, timezone

import pytest

from analysis.management.commands.collection_manifest import snapshot
from analysis.models import (
    Repository,
    CollectionRun,
    CollectionCoverage,
    CollectionPage,
    IssueSnapshot,
    PullRequestSnapshot,
    PullRequestCommit,
    PRCommitCollectionEvidence,
    GitHubEvent,
    TraceEvidence,
    IssuePREdge,
    PRCommitEdge,
    AnalysisRun,
)
from core import raw_payloads
from core.collector import _protocol_hash
from core.github_client import REST_API_VERSION
from core.trace_classify import (
    classify_issue,
    CATEGORY_BUG,
    CATEGORY_FEATURE,
    CATEGORY_MIXED,
    CATEGORY_OTHER,
    CATEGORY_UNCLASSIFIED,
)
from core.trace_events import (
    iter_semantic,
    last_effective_closing,
    normalize,
    ordered,
)
from core.trace_input import TraceContext, sha256_file
from core.trace_links import build, membership_truncated, member_membership
from core.trace_refs import scan_references

pytestmark = pytest.mark.django_db

OWNER, NAME = "acme", "widget"
NOW = datetime(2026, 12, 1, tzinfo=timezone.utc)
_counter = [0]


def _repo(github_id=None, slug=None):
    _counter[0] += 1
    if github_id is None:
        github_id = 400000 + _counter[0]
    if slug is None:
        slug = f"{OWNER}/{NAME}"
    return Repository.objects.create(
        slug=slug, github_id=github_id, node_id=f"n{_counter[0]}")


def _run(state="SUCCESS", profile="research", repo=None):
    repo = repo or _repo()
    run = CollectionRun.objects.create(
        repository=repo, state=state, profile=profile,
        protocol_hash=_protocol_hash(),
        api_version=REST_API_VERSION)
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
        merge_sha="", head_ref="", head_repository_id=None):
    if merge_sha:
        status, source = "AVAILABLE", "GRAPHQL_MERGE_COMMIT"
    else:
        status, source = "", ""
    return PullRequestSnapshot.objects.create(
        run=run, repository=run.repository, number=number,
        state="closed" if merged else "open", title=title, body=body,
        labels=labels or [], created_at=NOW, merged_at=NOW if merged else None,
        observed_merge_sha=merge_sha, merge_sha_status=status,
        merge_sha_source=source, head_ref=head_ref,
        head_repository_id=head_repository_id,
        collected_at=NOW, payload_hash="p" * 64)


def _event(run, kind, number, type_, payload=None, created_at=NOW,
           source_id=None, timestamp_source="CREATED_AT", generated=False):
    _counter[0] += 1
    return GitHubEvent.objects.create(
        run=run, source_id=source_id or f"ev{_counter[0]}", type=type_,
        payload=payload or {}, target_kind=kind, target_number=number,
        created_at=created_at, collected_at=NOW,
        timestamp_source=timestamp_source, source_id_generated=generated,
        payload_hash="e" * 64)


def _receipt(run, tmp_path):
    path = tmp_path / "receipt.json"
    path.write_text(json.dumps(snapshot(run.id), default=str), encoding="utf-8")
    return path


def _ctx(run, tmp_path):
    path = _receipt(run, tmp_path)
    return TraceContext(run.id, str(path), sha256_file(path)), path


def _built(run, tmp_path):
    ctx, _ = _ctx(run, tmp_path)
    ctx.begin()
    stats = build(ctx)
    return ctx, stats


# ======================================================================
# 引用解析：普通引用与关闭引用区别 / 代码块 / 否定句 / 跨仓
# ======================================================================

def test_refs_closing_vs_plain():
    refs = scan_references("Fixes #12 and see #13 for details", OWNER, NAME)
    by_num = {r.number: r for r in refs}
    assert by_num[12].closing and by_num[12].keyword == "fixes"
    assert not by_num[13].closing
    assert all(r.slug == f"{OWNER}/{NAME}" for r in refs)


def test_refs_closing_multiple_and_colon():
    refs = scan_references("Fixed: #12 and #13", OWNER, NAME)
    by_num = {r.number: r for r in refs}
    assert by_num[12].closing and by_num[12].keyword == "fixed"
    # 关键词只作用于紧邻的引用，第二个引用不冒充关闭引用
    assert not by_num[13].closing


def test_refs_url_forms_and_commit():
    refs = scan_references(
        "https://github.com/Acme/Widget/issues/5 and "
        "https://github.com/acme/widget/pull/7 and "
        "https://github.com/acme/widget/commit/" + "a" * 40,
        OWNER, NAME)
    assert len(refs) == 3
    issue, pr, commit = refs
    assert (issue.kind, issue.number, issue.owner) == ("issue", 5, "acme")
    assert (pr.kind, pr.number) == ("pr", 7)
    assert commit.kind == "commit" and commit.sha == "a" * 40


def test_refs_cross_repo_shorthand_and_default():
    refs = scan_references("see acme/other#3 and #9", OWNER, NAME)
    xrepo, plain = refs
    assert xrepo.slug == "acme/other" and xrepo.number == 3
    assert plain.slug == f"{OWNER}/{NAME}" and plain.number == 9


def test_refs_ignore_code_blocks_and_quotes():
    text = "```\n#77\n```\n> #88\n    #99\nreal #12"
    refs = scan_references(text, OWNER, NAME)
    assert [r.number for r in refs] == [12]


def test_refs_negation():
    refs = scan_references(
        "This is not related to #12. not fix #13. fixes #14, not #15.",
        OWNER, NAME)
    by_num = {r.number: r for r in refs}
    assert by_num[12].negated and not by_num[12].closing
    assert by_num[13].negated and not by_num[13].closing
    assert by_num[14].closing and not by_num[14].negated
    assert by_num[15].negated and not by_num[15].closing


def test_refs_boundaries_no_false_positive():
    refs = scan_references("C#123 SHA#1 x #7", OWNER, NAME)
    assert [r.number for r in refs] == [7]


# ======================================================================
# 事件归一：语义事件 / 时间排序 / 时区边界 / 未知时间
# ======================================================================

def test_events_normalize_semantic_kinds():
    run = _run()
    _event(run, "issue", 1, "closed", {"commit_id": "b" * 40})
    _event(run, "issue", 1, "reopened")
    _event(run, "issue", 1, "cross-referenced",
           {"source": {"type": "pull_request",
                       "issue": {"number": 5,
                                 "repository": {"owner": {"login": OWNER},
                                                "name": NAME}}}})
    _event(run, "pr", 5, "merged", {"commit_id": "b" * 40})
    _event(run, "issue", 1, "referenced", {"commit_id": "c" * 40})
    _event(run, "issue", 1, "labeled", {"label": {"name": "bug"}})
    _event(run, "issue", 1, "renamed")  # 非语义事件
    _event(run, "issue", 1, "unknown-type")

    kinds = [e.kind for e in iter_semantic(run)]
    assert kinds == ["CLOSED", "REOPENED", "CROSS_REFERENCED", "MERGED",
                     "REFERENCED", "LABELED"]
    cross = [e for e in iter_semantic(run) if e.kind == "CROSS_REFERENCED"][0]
    assert cross.source["source_type"] == "pull_request"
    assert cross.source["number"] == 5
    assert normalize(GitHubEvent.objects.get(type="renamed")) is None


def test_events_closing_sequence_sorting_and_unknown():
    run = _run()
    t1 = NOW - timedelta(hours=2)
    t2 = NOW - timedelta(hours=1)
    t3 = NOW
    _event(run, "issue", 1, "closed", created_at=t1, source_id="a")
    _event(run, "issue", 1, "reopened", created_at=t2, source_id="b")
    _event(run, "issue", 1, "closed", created_at=t3, source_id="c")

    events = list(iter_semantic(run))
    result = last_effective_closing(events)
    assert result == {"closed": True, "review_needed": False,
                      "reason": "按事件时间排序取最后有效状态"}

    # 时间未知的关闭事件：不得进入精确排序，必须复核
    _event(run, "issue", 1, "reopened", created_at=None, source_id="d",
           timestamp_source="UNKNOWN")
    result = last_effective_closing(list(iter_semantic(run)))
    assert result["review_needed"] is True
    assert "复核" in result["reason"]


def test_events_timezone_boundary_same_instant():
    """不同时区偏移表示同一时刻：按 UTC 时刻排序，同刻按来源稳定排序。"""
    run = _run()
    utc_time = datetime(2026, 12, 1, 12, 0, tzinfo=timezone.utc)
    plus8 = datetime(2026, 12, 1, 20, 0,
                     tzinfo=timezone(timedelta(hours=8)))
    _event(run, "issue", 1, "closed", created_at=plus8, source_id="x")
    _event(run, "issue", 1, "reopened", created_at=utc_time, source_id="y")

    events = ordered(list(iter_semantic(run)))
    # 同一时刻：按 source_id 稳定排序，结果与插入顺序无关
    assert [e.source_id for e in events] == ["x", "y"]
    assert events[0].event_time == events[1].event_time


def test_events_generated_source_id_preserved():
    run = _run()
    _event(run, "issue", 1, "closed", generated=True)
    ev = list(iter_semantic(run))[0]
    assert ev.generated is True


# ======================================================================
# 证据边构建：关闭事件 / 交叉引用 / 正文引用 / 重开 / 成员边
# ======================================================================

def test_closing_event_links_issue_to_pr(tmp_path):
    run = _run()
    issue = _issue(run, 1)
    pr = _pr(run, 11, merge_sha="b" * 40)
    _event(run, "issue", 1, "closed", {"commit_id": "b" * 40})

    ctx, stats = _built(run, tmp_path)

    edge = IssuePREdge.objects.get(
        run=ctx.trace_run, issue_snapshot=issue, pr_snapshot=pr)
    assert edge.evidence.filter(evidence_type="CLOSING_EVENT").count() == 1
    assert "关闭事件定位 PR #11" in edge.reason
    assert stats["edges"] == 1
    ctx.finish(True)


def test_closing_commit_unmatched_is_gap(tmp_path):
    run = _run()
    _issue(run, 1)
    _event(run, "issue", 1, "closed", {"commit_id": "d" * 40})

    ctx, stats = _built(run, tmp_path)

    assert stats["edges"] == 0
    gaps = ctx.gaps.as_dict()
    assert gaps["missing_referenced_objects"] and \
        "关闭事件 commit" in gaps["missing_referenced_objects"][0]["reason"]
    ctx.finish(True)


def test_cross_reference_source_pr_links(tmp_path):
    run = _run()
    issue = _issue(run, 2, closed=False)
    pr = _pr(run, 12)
    _event(run, "issue", 2, "cross-referenced",
           {"source": {"type": "pull_request",
                       "issue": {"number": 12,
                                 "repository": {"owner": {"login": OWNER},
                                                "name": NAME}}}})
    _event(run, "pr", 12, "cross-referenced",
           {"source": {"type": "issue",
                       "issue": {"number": 2,
                                 "repository": {"owner": {"login": OWNER},
                                                "name": NAME}}}})

    ctx, stats = _built(run, tmp_path)

    edge = IssuePREdge.objects.get(
        run=ctx.trace_run, issue_snapshot=issue, pr_snapshot=pr)
    assert edge.evidence.filter(evidence_type="CROSS_REFERENCE").count() == 2
    assert stats["edges"] == 1
    assert ctx.gaps.is_empty()
    ctx.finish(True)


def test_cross_reference_cross_repo_and_unowned_gaps(tmp_path):
    run = _run()
    _issue(run, 2)
    _event(run, "issue", 2, "cross-referenced",
           {"source": {"type": "pull_request",
                       "issue": {"number": 3,
                                 "repository": {"owner": {"login": "other"},
                                                "name": "thing"}}}})
    _event(run, "issue", 2, "cross-referenced",
           {"source": {"type": "pull_request", "issue": {"number": 4}}})

    ctx, stats = _built(run, tmp_path)

    gaps = ctx.gaps.as_dict()
    assert stats["edges"] == 0
    assert [g["target_repo"] for g in gaps["cross_repo_references"]] == ["other/thing"]
    assert len(gaps["unowned_references"]) == 1
    ctx.finish(True)


def test_cross_reference_missing_pr_gap(tmp_path):
    run = _run()
    _issue(run, 2)
    _event(run, "issue", 2, "cross-referenced",
           {"source": {"type": "pull_request",
                       "issue": {"number": 99,
                                 "repository": {"owner": {"login": OWNER},
                                                "name": NAME}}}})
    ctx, stats = _built(run, tmp_path)
    gaps = ctx.gaps.as_dict()
    assert stats["edges"] == 0
    assert [g["target_number"] for g in gaps["missing_referenced_objects"]] == [99]
    ctx.finish(True)


def test_body_reference_issue_to_pr(tmp_path):
    run = _run()
    issue = _issue(run, 1, body="Fixed by #11")
    pr = _pr(run, 11)

    ctx, stats = _built(run, tmp_path)

    edge = IssuePREdge.objects.get(
        run=ctx.trace_run, issue_snapshot=issue, pr_snapshot=pr)
    evid = edge.evidence.get(evidence_type="BODY_REFERENCE")
    assert evid.locator["number"] == 11
    assert evid.match_span["start"] < evid.match_span["end"]
    assert "正文引用" in edge.reason
    assert stats["edges"] == 1
    ctx.finish(True)


def test_body_reference_pr_to_issue_closing(tmp_path):
    run = _run()
    issue = _issue(run, 2)
    pr = _pr(run, 12, body="Fixes #2")

    ctx, _ = _built(run, tmp_path)

    edge = IssuePREdge.objects.get(
        run=ctx.trace_run, issue_snapshot=issue, pr_snapshot=pr)
    evid = edge.evidence.get(evidence_type="BODY_REFERENCE")
    assert evid.locator["closing"] is True
    assert evid.locator["keyword"] == "fixes"
    assert "关闭关键词" in edge.reason
    ctx.finish(True)


def test_body_negated_and_codeblock_excluded(tmp_path):
    run = _run()
    _issue(run, 1, body="not related to #11\n```\n#12\n```\nreal #13")
    _pr(run, 11)
    _pr(run, 12)
    pr13 = _pr(run, 13)

    ctx, stats = _built(run, tmp_path)

    edges = IssuePREdge.objects.filter(run=ctx.trace_run)
    assert edges.count() == 1 and edges.first().pr_snapshot == pr13
    assert stats["edges"] == 1
    ctx.finish(True)


def test_body_cross_repo_and_missing_object_gaps(tmp_path):
    run = _run()
    _issue(run, 1, body="see acme/other#3 and missing #99")
    _pr(run, 11)

    ctx, stats = _built(run, tmp_path)

    gaps = ctx.gaps.as_dict()
    assert stats["edges"] == 0
    assert [g["target_repo"] for g in gaps["cross_repo_references"]] == ["acme/other"]
    assert [g["target_number"] for g in gaps["missing_referenced_objects"]] == [99]
    ctx.finish(True)


def test_evidence_dedup_and_edge_idempotent_rerun(tmp_path):
    run = _run()
    _issue(run, 1, body="Fixed by #11")
    _pr(run, 11)

    ctx, first = _built(run, tmp_path)
    second = build(ctx)

    assert first == second
    assert TraceEvidence.objects.filter(run=ctx.trace_run).count() == \
        second["evidence"]
    assert IssuePREdge.objects.filter(run=ctx.trace_run).count() == 1
    ctx.finish(True)


def test_reopen_revokes_edge(tmp_path):
    run = _run()
    issue = _issue(run, 1)
    pr = _pr(run, 11, merge_sha="b" * 40)
    _event(run, "issue", 1, "closed", {"commit_id": "b" * 40},
           created_at=NOW - timedelta(hours=2), source_id="c1")
    _event(run, "issue", 1, "reopened",
           created_at=NOW - timedelta(hours=1), source_id="r1")

    ctx, _ = _built(run, tmp_path)

    edge = IssuePREdge.objects.get(
        run=ctx.trace_run, issue_snapshot=issue, pr_snapshot=pr)
    assert edge.revoked is True
    assert "重新打开" in edge.revoked_reason
    ctx.finish(True)


def test_reopen_then_reclose_keeps_edge(tmp_path):
    run = _run()
    issue = _issue(run, 1)
    pr = _pr(run, 11, merge_sha="b" * 40)
    _event(run, "issue", 1, "closed", {"commit_id": "b" * 40},
           created_at=NOW - timedelta(hours=3), source_id="c1")
    _event(run, "issue", 1, "reopened",
           created_at=NOW - timedelta(hours=2), source_id="r1")
    _event(run, "issue", 1, "closed", {"commit_id": "b" * 40},
           created_at=NOW - timedelta(hours=1), source_id="c2")

    ctx, _ = _built(run, tmp_path)

    edge = IssuePREdge.objects.get(
        run=ctx.trace_run, issue_snapshot=issue, pr_snapshot=pr)
    assert edge.revoked is False
    ctx.finish(True)


def test_reopen_unknown_time_marks_review(tmp_path):
    run = _run()
    issue = _issue(run, 1)
    pr = _pr(run, 11, merge_sha="b" * 40)
    _event(run, "issue", 1, "closed", {"commit_id": "b" * 40}, source_id="c1")
    _event(run, "issue", 1, "reopened", created_at=None, source_id="r1",
           timestamp_source="UNKNOWN")

    ctx, _ = _built(run, tmp_path)

    edge = IssuePREdge.objects.get(
        run=ctx.trace_run, issue_snapshot=issue, pr_snapshot=pr)
    assert edge.revoked is False
    assert "复核" in edge.reason
    ctx.finish(True)


def test_member_edges_from_pr_commits_and_idempotent(tmp_path):
    run = _run()
    pr = _pr(run, 11)
    for sha, source in (("a" * 40, "PR_COMMITS_API"), ("c" * 40, "COMPARE_API")):
        PullRequestCommit.objects.create(
            run=run, pr=pr, sha=sha, role="member", source=source,
            observed_at=NOW, payload_hash="p" * 64)

    ctx, first = _built(run, tmp_path)
    second = build(ctx)

    edges = PRCommitEdge.objects.filter(run=ctx.trace_run)
    assert {(e.sha, e.source) for e in edges} == {
        ("a" * 40, "PR_COMMITS_API"), ("c" * 40, "COMPARE_API")}
    assert all(e.role == "PR_MEMBER" for e in edges)
    assert first == second  # 重跑不重复计数
    ctx.finish(True)


def test_membership_truncated_detection(tmp_path):
    """超过 250 的残缺成员：声明数大于实际采集数必须可检测。"""
    run = _run()
    pr = _pr(run, 11)
    assert member_membership(pr) == "NO_DATA"

    PRCommitCollectionEvidence.objects.create(
        pr=pr, run=run, collection_method="PR_COMMITS_API",
        request_status="SUCCESS", expected_commit_count=320,
        direct_commit_count=250, collected_unique_count=250,
        coverage_status="TRUNCATED", error_reason="声明 320 条，实际仅 250 条",
        observed_at=NOW)
    assert member_membership(pr) == "TRUNCATED"
    assert membership_truncated(pr) is True

    PRCommitCollectionEvidence.objects.create(
        pr=pr, run=run, collection_method="COMPARE_API",
        requested_base_sha="x" * 40, requested_head_sha="y" * 40,
        request_status="SUCCESS", expected_commit_count=3,
        direct_commit_count=3, collected_unique_count=3,
        coverage_status="COMPLETE_DIRECT", observed_at=NOW)
    assert membership_truncated(pr) is True  # COMPARE_API 的 COMPLETE_DIRECT 不能覆盖 PR_COMMITS_API 的 TRUNCATED


def test_fork_deleted_gap(tmp_path):
    run = _run()
    _pr(run, 11, head_ref="user:feature-branch", head_repository_id=None)
    _pr(run, 12, head_ref="feature", head_repository_id=None)
    _pr(run, 13, head_ref="user:branch", head_repository_id=12345)

    ctx, _ = _built(run, tmp_path)

    gaps = ctx.gaps.as_dict()
    assert [g["number"] for g in gaps["fork_deleted_prs"]] == [11]
    assert "fork 可能已删除" in gaps["fork_deleted_prs"][0]["reason"]
    ctx.finish(True)


# ======================================================================
# 分类规则：标签优先 / 混合单列 / 关键词回退 / PR 相反类别
# ======================================================================

def test_classification_label_priority_over_keywords():
    run = _run()
    issue = _issue(run, 1, title="Add support for YAML",
                   labels=["bug"])  # 关键词为 Feature，标签为 Bug
    result = classify_issue(issue)
    assert result.category == CATEGORY_BUG
    assert any(b["source"] == "label" for b in result.basis)
    assert result.needs_review is False


def test_classification_mixed_labels():
    run = _run()
    issue = _issue(run, 1, labels=["bug", "enhancement"])
    result = classify_issue(issue)
    assert result.category == CATEGORY_MIXED
    assert result.needs_review is True


def test_classification_keyword_fallback():
    run = _run()
    assert classify_issue(_issue(run, 1, title="Crash on startup")).category == CATEGORY_BUG
    assert classify_issue(
        _issue(run, 2, title="Add support for YAML")).category == CATEGORY_FEATURE
    assert classify_issue(
        _issue(run, 3, title="Crash and add support for X")).category == CATEGORY_MIXED
    assert classify_issue(
        _issue(run, 4, title="Question about usage")).category == CATEGORY_OTHER
    assert classify_issue(
        _issue(run, 5, title="")).category == CATEGORY_UNCLASSIFIED


def test_classification_negation_marks_review():
    run = _run()
    issue = _issue(run, 1, title="crash", body="not a bug, by design",
                   labels=["bug"])
    result = classify_issue(issue)
    assert result.category == CATEGORY_BUG  # 标签优先，不推翻
    assert result.needs_review is True


def test_edge_classification_stored_with_basis(tmp_path):
    run = _run()
    issue = _issue(run, 1, title="Crash on startup", labels=["bug"])
    pr = _pr(run, 11, title="Fix crash", body="Fixes #1")

    ctx, _ = _built(run, tmp_path)

    edge = IssuePREdge.objects.get(
        run=ctx.trace_run, issue_snapshot=issue, pr_snapshot=pr)
    assert edge.classification == "BUG_FIX"
    assert "label:bug" in edge.classification_reason
    assert "PR 侧含 bug 修复信号" in edge.classification_reason
    # 判断依据以 LABEL 证据行保留
    assert edge.evidence.filter(evidence_type="LABEL",
                                target_kind="issue").count() == 1
    ctx.finish(True)


def test_edge_classification_pr_opposite_category(tmp_path):
    run = _run()
    issue = _issue(run, 1, title="Crash on startup", labels=["bug"])
    pr = _pr(run, 11, labels=["enhancement"], body="Fixes #1")

    ctx, _ = _built(run, tmp_path)

    edge = IssuePREdge.objects.get(
        run=ctx.trace_run, issue_snapshot=issue, pr_snapshot=pr)
    assert edge.classification == "MIXED"
    assert "需人工复核" in edge.classification_reason
    # PR 侧标签依据同样以 LABEL 证据行保留
    assert edge.evidence.filter(evidence_type="LABEL",
                                target_kind="pr").count() == 1
    ctx.finish(True)


# ======================================================================
# 零写入与补采清单完整性
# ======================================================================

def test_build_zero_writes_f02_and_qwerty(tmp_path):
    run = _run()
    _issue(run, 1, body="Fixed by #11")
    _pr(run, 11)

    before = dict(
        pages=CollectionPage.objects.count(),
        issues=IssueSnapshot.objects.count(),
        prs=PullRequestSnapshot.objects.count(),
        events=GitHubEvent.objects.count(),
        qwerty=AnalysisRun.objects.count())
    ctx, _ = _built(run, tmp_path)
    after = dict(
        pages=CollectionPage.objects.count(),
        issues=IssueSnapshot.objects.count(),
        prs=PullRequestSnapshot.objects.count(),
        events=GitHubEvent.objects.count(),
        qwerty=AnalysisRun.objects.count())

    assert after == before
    ctx.finish(True)


def test_build_full_scenario_stats(tmp_path):
    run = _run()
    _issue(run, 1, title="Crash", labels=["bug"], body="Fixed by #11")
    pr = _pr(run, 11, merge_sha="b" * 40)
    _event(run, "issue", 1, "closed", {"commit_id": "b" * 40})
    _event(run, "issue", 1, "cross-referenced",
           {"source": {"type": "pull_request",
                       "issue": {"number": 11,
                                 "repository": {"owner": {"login": OWNER},
                                                "name": NAME}}}})

    ctx, stats = _built(run, tmp_path)

    edge = IssuePREdge.objects.get(
        run=ctx.trace_run, issue_snapshot__number=1, pr_snapshot=pr)
    types = set(edge.evidence.values_list("evidence_type", flat=True))
    assert types == {"CLOSING_EVENT", "CROSS_REFERENCE",
                     "BODY_REFERENCE", "LABEL"}
    assert stats["edges"] == 1
    assert stats["evidence"] == 4
    assert edge.classification == "BUG_FIX"
    ctx.finish(True)
