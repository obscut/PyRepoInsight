"""A4.1 证据完整性回归测试（P0-02 / P0-03 / P0-04；docs/A4.1-fix-notes.md）。

- P0-02：补采证据清单摘要进入 TraceRun 输入身份；同一 F02 回执 + 不同补采结果
  → 新 TraceRun，不复用、不覆盖历史运行；原有 F02 回执文件不被改写；
  运行期间证据变化 → finish 失败并置 FAILED；evidence_manifest 命令导出一致；
  summary 带 evidence_manifest_sha256；
- P0-03：跨仓 / 归属未知的 GraphQL 关闭证据单独记入 gaps，不挂边、不借用
  本仓库同号 Issue/PR；
- P0-04：同一 PR 多次关闭事件（不同 ClosedEvent node id）保留为多条证据，
  不因事件合并误判关闭来源冲突。

全部离线：Mock 数据库 + 本地夹具，不联网、不写 F02 采集表。
"""
import hashlib
import json
from datetime import datetime, timedelta, timezone
from io import StringIO

import pytest
from django.core.management import call_command
from django.core.management.base import CommandError

from analysis.management.commands.collection_manifest import snapshot
from analysis.models import (
    ClosingEvidence,
    CollectionCoverage,
    CollectionPage,
    CollectionRun,
    IssuePREdge,
    IssueSnapshot,
    Landing,
    PullRequestSnapshot,
    Repository,
    TraceEvidence,
    TraceRun,
)
from core import evidence_manifest, raw_payloads
from core.collector import _protocol_hash
from core.github_client import REST_API_VERSION
from core.trace_grades import apply_grades
from core.trace_input import TraceContext, TraceInputError, sha256_file
from core.trace_links import build
from core.trace_report import export

pytestmark = pytest.mark.django_db

OWNER, NAME = "acme", "widget"
NOW = datetime(2026, 12, 1, tzinfo=timezone.utc)
_counter = [0]


# ----------------------------------------------------------------------
def _repo():
    _counter[0] += 1
    return Repository.objects.create(
        slug=f"{OWNER}/{NAME}", github_id=500000 + _counter[0],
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


def _issue(run, number, labels=None):
    return IssueSnapshot.objects.create(
        run=run, repository=run.repository, number=number,
        is_pull_request=False, title="", body="", labels=labels or ["bug"],
        created_at=NOW, closed_at=NOW, collected_at=NOW, payload_hash="p" * 64)


def _pr(run, number, merge_sha="", merged_at=NOW):
    status, source = ("AVAILABLE", "GRAPHQL_MERGE_COMMIT") if merge_sha else ("", "")
    return PullRequestSnapshot.objects.create(
        run=run, repository=run.repository, number=number, state="closed",
        title="", body="", labels=[], created_at=NOW,
        merged_at=merged_at, observed_merge_sha=merge_sha,
        merge_sha_status=status, merge_sha_source=source,
        collected_at=NOW, payload_hash="p" * 64)


def _close_evidence(run, *, evidence_type, issue_number, pr_number=None,
                    event_at=None, commit_sha="", related_repository=None,
                    event_node_id=""):
    return ClosingEvidence.objects.create(
        run=run, repository=run.repository, issue_number=issue_number,
        pr_number=pr_number,
        related_repository=(run.repository.slug if related_repository is None
                            else related_repository),
        event_node_id=event_node_id, evidence_type=evidence_type,
        closer_type="PullRequest", commit_sha=commit_sha, event_at=event_at,
        observed_at=NOW, source=f"GRAPHQL/{evidence_type}",
        raw_payload_sha256="", availability_status="AVAILABLE")


def _receipt(run, tmp_path, name="receipt.json"):
    path = tmp_path / name
    path.write_text(json.dumps(snapshot(run.id), default=str), encoding="utf-8")
    return path


def _confirmed_landing(ctx, pr, landed_commits):
    return Landing.objects.create(
        run=ctx.trace_run, pr_snapshot=pr, base_sha="", head_sha="",
        merge_strategy="MERGE", verification_method="LOCAL_GIT",
        scope_status="CONFIRMED", landed_commits=landed_commits, verified_at=NOW)


# ======================================================================
# P0-02 证据清单进入 TraceRun 输入身份
# ======================================================================
def test_same_receipt_different_evidence_creates_new_trace_run(tmp_path):
    run = _run()
    _issue(run, 1)
    _pr(run, 11, merge_sha="b" * 40, merged_at=NOW - timedelta(hours=2))
    receipt = _receipt(run, tmp_path)
    receipt_bytes = receipt.read_bytes()

    ctx1 = TraceContext(run.id, str(receipt), sha256_file(receipt))
    t1 = ctx1.begin()
    assert t1.rule_version == "F03/1.4"
    assert t1.evidence_manifest_sha256 == evidence_manifest.digest(run)
    empty_digest = t1.evidence_manifest_sha256
    ctx1.finish(True)

    # 同一 F02 回执下补采到新证据 → 不同证据清单摘要 → 新 TraceRun
    _close_evidence(run, evidence_type="CLOSER_PR", issue_number=1, pr_number=11,
                    event_at=NOW - timedelta(hours=1), event_node_id="CE_1")
    ctx2 = TraceContext(run.id, str(receipt), sha256_file(receipt))
    t2 = ctx2.begin()
    assert t2.pk != t1.pk
    assert t2.evidence_manifest_sha256 != empty_digest
    assert t2.evidence_manifest_sha256 == evidence_manifest.digest(run)

    # 历史运行保持只读、不被覆盖；F02 回执文件未被改写
    t1.refresh_from_db()
    assert t1.state == "SUCCESS"
    assert t1.evidence_manifest_sha256 == empty_digest
    assert receipt.read_bytes() == receipt_bytes

    # 同证据同回执再次运行 → 身份复用，命中既有 SUCCESS 只读
    ctx2.finish(True)
    with pytest.raises(TraceInputError) as exc:
        TraceContext(run.id, str(receipt), sha256_file(receipt)).begin()
    assert exc.value.reason == "TRACE_RUN_READONLY"
    assert TraceRun.objects.filter(collection_run=run).count() == 2


def test_evidence_change_during_run_invalidates_finish(tmp_path):
    run = _run()
    _issue(run, 1)
    _pr(run, 11, merge_sha="b" * 40, merged_at=NOW - timedelta(hours=2))
    receipt = _receipt(run, tmp_path)
    ctx = TraceContext(run.id, str(receipt), sha256_file(receipt))
    ctx.begin()

    _close_evidence(run, evidence_type="CLOSER_PR", issue_number=1, pr_number=11,
                    event_at=NOW - timedelta(hours=1))

    with pytest.raises(TraceInputError) as exc:
        ctx.finish(True)
    assert exc.value.reason == "INPUT_DRIFTED"
    tr = TraceRun.objects.get(pk=ctx.trace_run.pk)
    assert tr.state == "FAILED"


def test_evidence_manifest_command_exports_and_verifies(tmp_path):
    run = _run()
    _issue(run, 1)
    _pr(run, 11, merge_sha="b" * 40, merged_at=NOW - timedelta(hours=2))
    _close_evidence(run, evidence_type="CLOSER_PR", issue_number=1, pr_number=11,
                    event_at=NOW - timedelta(hours=1), event_node_id="CE_1")
    path = tmp_path / "evidence_manifest.json"

    out = StringIO()
    call_command("evidence_manifest", run.id, str(path), stdout=out)
    assert out.getvalue().strip() == f"SHA256 {evidence_manifest.digest(run)}"

    payload = json.loads(path.read_text(encoding="utf-8"))
    assert payload["schema"] == "F02-evidence-manifest-1"
    assert payload["row_count"] == 1
    assert payload["rows"][0]["event_node_id"] == "CE_1"
    assert payload["rows"][0]["related_repository"] == "acme/widget"

    call_command("evidence_manifest", run.id, str(path), "--verify",
                 stdout=StringIO())
    path.write_text(path.read_text(encoding="utf-8") + "\n", encoding="utf-8")
    with pytest.raises(CommandError):
        call_command("evidence_manifest", run.id, str(path), "--verify")


def test_evidence_manifest_digest_changes_with_evidence_facts(tmp_path):
    run = _run()
    _issue(run, 1)
    _pr(run, 11, merge_sha="b" * 40, merged_at=NOW - timedelta(hours=2))
    empty = evidence_manifest.digest(run)
    _close_evidence(run, evidence_type="CLOSER_PR", issue_number=1, pr_number=11,
                    event_at=NOW - timedelta(hours=1), event_node_id="CE_1")
    one = evidence_manifest.digest(run)
    assert one != empty
    _close_evidence(run, evidence_type="CLOSER_PR", issue_number=1, pr_number=11,
                    event_at=NOW - timedelta(hours=1), event_node_id="CE_2")
    two = evidence_manifest.digest(run)
    assert two != one


def test_summary_carries_evidence_manifest_sha256(tmp_path):
    run = _run()
    _issue(run, 1)
    pr = _pr(run, 11, merge_sha="b" * 40, merged_at=NOW - timedelta(hours=3))
    _close_evidence(run, evidence_type="CLOSER_PR", issue_number=1, pr_number=11,
                    event_at=NOW - timedelta(hours=1), event_node_id="CE_1")
    receipt = _receipt(run, tmp_path)
    # DIAGNOSTIC：导出不构造 F04 输入（本用例不提供本地 Git 锚点）
    ctx = TraceContext(run.id, str(receipt), sha256_file(receipt),
                       mode="DIAGNOSTIC")
    ctx.begin()
    build(ctx)
    _confirmed_landing(ctx, pr, ["b" * 40])
    apply_grades(ctx)
    paths = export(ctx, tmp_path / "out")
    summary = json.loads(open(paths["summary"], encoding="utf-8").read())
    assert summary["rule_version"] == "F03/1.4"
    assert summary["evidence_manifest_sha256"] == \
        ctx.trace_run.evidence_manifest_sha256 == evidence_manifest.digest(run)
    ctx.finish(True)


# ======================================================================
# P0-03 跨仓 / 归属未知：单独记录，不挂边
# ======================================================================
@pytest.mark.parametrize("evidence_type,event_at", [
    ("CLOSER_PR", NOW - timedelta(hours=1)),
    ("CLOSING_ISSUES_REF", None),
    ("CLOSED_BY_PR_REF", None),
    ("CLOSER_COMMIT", NOW - timedelta(hours=1)),
])
def test_cross_repo_evidence_goes_to_gap_not_edge(tmp_path, evidence_type,
                                                  event_at):
    run = _run()
    _issue(run, 1)
    _pr(run, 11, merge_sha="b" * 40, merged_at=NOW - timedelta(hours=2))
    _close_evidence(run, evidence_type=evidence_type, issue_number=1,
                    pr_number=None if evidence_type == "CLOSER_COMMIT" else 11,
                    commit_sha="b" * 40 if evidence_type == "CLOSER_COMMIT" else "",
                    event_at=event_at, related_repository="other/fork",
                    event_node_id=f"E_{evidence_type}")

    receipt = _receipt(run, tmp_path)
    ctx = TraceContext(run.id, str(receipt), sha256_file(receipt))
    ctx.begin()
    build(ctx)
    apply_grades(ctx)

    # 跨仓证据不得借用本仓库同号 Issue/PR：不挂边、不产生 TraceEvidence
    assert IssuePREdge.objects.filter(run=ctx.trace_run).count() == 0
    assert TraceEvidence.objects.filter(run=ctx.trace_run).count() == 0
    gaps = ctx.gaps.as_dict()
    assert any(g["target_repo"] == "other/fork"
               and g["evidence_type"] == evidence_type
               for g in gaps["cross_repo_references"])
    ctx.finish(True)


@pytest.mark.parametrize("evidence_type", [
    "CLOSER_PR", "CLOSING_ISSUES_REF", "CLOSED_BY_PR_REF",
])
def test_missing_object_repository_is_unowned_gap_not_edge(tmp_path,
                                                           evidence_type):
    """旧口径（无 related_repository）证据归属未知，禁止默认本仓库。"""
    run = _run()
    _issue(run, 1)
    _pr(run, 11, merge_sha="b" * 40, merged_at=NOW - timedelta(hours=2))
    _close_evidence(run, evidence_type=evidence_type, issue_number=1, pr_number=11,
                    event_at=(NOW - timedelta(hours=1)
                              if evidence_type == "CLOSER_PR" else None),
                    related_repository="")

    receipt = _receipt(run, tmp_path)
    ctx = TraceContext(run.id, str(receipt), sha256_file(receipt))
    ctx.begin()
    build(ctx)
    apply_grades(ctx)

    assert IssuePREdge.objects.filter(run=ctx.trace_run).count() == 0
    gaps = ctx.gaps.as_dict()
    assert any(g["evidence_type"] == evidence_type
               and "缺少关联对象所属仓库" in g["reason"]
               for g in gaps["unowned_references"])
    ctx.finish(True)


def test_same_repo_evidence_still_builds_edge(tmp_path):
    """同仓证据（repository 大小写不同）仍正常挂边。"""
    run = _run()
    _issue(run, 1)
    pr = _pr(run, 11, merge_sha="b" * 40, merged_at=NOW - timedelta(hours=2))
    _close_evidence(run, evidence_type="CLOSER_PR", issue_number=1, pr_number=11,
                    event_at=NOW - timedelta(hours=1),
                    related_repository="ACME/Widget", event_node_id="CE_1")

    receipt = _receipt(run, tmp_path)
    ctx = TraceContext(run.id, str(receipt), sha256_file(receipt))
    ctx.begin()
    build(ctx)
    _confirmed_landing(ctx, pr, ["b" * 40])
    apply_grades(ctx)

    edge = IssuePREdge.objects.get(run=ctx.trace_run, issue_snapshot__number=1)
    assert edge.grade == "A"
    ctx.finish(True)


# ======================================================================
# P0-04 同一 PR 多次关闭事件：不同 node id 各自保留，不误判冲突
# ======================================================================
def test_two_closer_events_same_pr_kept_and_not_conflict(tmp_path):
    run = _run()
    _issue(run, 1)
    pr = _pr(run, 11, merge_sha="b" * 40, merged_at=NOW - timedelta(hours=5))
    # 关闭 → 重开 → 再关闭：同一 PR 两个 ClosedEvent（CE_1 / CE_2）
    _close_evidence(run, evidence_type="CLOSER_PR", issue_number=1, pr_number=11,
                    event_at=NOW - timedelta(hours=3), event_node_id="CE_1")
    _close_evidence(run, evidence_type="CLOSER_PR", issue_number=1, pr_number=11,
                    event_at=NOW - timedelta(hours=1), event_node_id="CE_2")

    receipt = _receipt(run, tmp_path)
    ctx = TraceContext(run.id, str(receipt), sha256_file(receipt))
    ctx.begin()
    build(ctx)
    _confirmed_landing(ctx, pr, ["b" * 40])
    apply_grades(ctx)

    edge = IssuePREdge.objects.get(run=ctx.trace_run, issue_snapshot__number=1)
    assert edge.grade == "A"
    assert edge.evidence.filter(evidence_type="CLOSER_PR").count() == 2
    assert "关闭来源冲突" not in edge.reason
    ctx.finish(True)