"""F03.3 验收：本地 Git 落地验证、Landing/LANDED 边构建、证据等级决策
（docs/F03-plan.md §3 F03.3 退出条件：普通合并、Squash、Rebase、回滚及
缺失历史均有测试，无法验证时不输出落地范围；§4 回归：BASE 已包含 HEAD、
Fork 删除、合并策略差异）。

全部离线：本地 file:// 构造真实 Git 仓库 + Mock 数据库。
"""
import hashlib
import json
import subprocess
import types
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
    GitHubEvent,
    IssuePREdge,
    PRCommitEdge,
    Landing,
)
from core import raw_payloads
from core.collector import _protocol_hash
from core.github_client import REST_API_VERSION
from core.trace_git import verify_landing
from core.trace_grades import apply_grades
from core.trace_input import TraceContext, sha256_file
from core.trace_landings import build_landings
from core.trace_links import build

pytestmark = pytest.mark.django_db

OWNER, NAME = "acme", "widget"
NOW = datetime(2026, 12, 1, tzinfo=timezone.utc)
_counter = [0]


# ----------------------------------------------------------------------
# DB 夹具（对齐 batch2）
# ----------------------------------------------------------------------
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


def _pr(run, number, base_sha="", head_sha="", merge_sha="", merged=True,
        merged_at=NOW, head_ref="", head_repository_id=None):
    if merge_sha:
        status, source = "AVAILABLE", "GRAPHQL_MERGE_COMMIT"
    else:
        status, source = "", ""
    return PullRequestSnapshot.objects.create(
        run=run, repository=run.repository, number=number,
        state="closed" if merged else "open", title="", body="",
        labels=[], created_at=NOW, merged_at=merged_at if merged else None,
        observed_base_sha=base_sha, observed_head_sha=head_sha,
        observed_merge_sha=merge_sha, merge_sha_status=status,
        merge_sha_source=source, head_ref=head_ref,
        head_repository_id=head_repository_id,
        collected_at=NOW, payload_hash="p" * 64)


def _member(run, pr, sha):
    return PullRequestCommit.objects.create(
        run=run, pr=pr, sha=sha, source="PR_COMMITS_API", observed_at=NOW)


def _event(run, kind, number, type_, payload=None, created_at=NOW,
           source_id=None, timestamp_source="CREATED_AT"):
    _counter[0] += 1
    return GitHubEvent.objects.create(
        run=run, source_id=source_id or f"ev{_counter[0]}", type=type_,
        payload=payload or {}, target_kind=kind, target_number=number,
        created_at=created_at, collected_at=NOW,
        timestamp_source=timestamp_source, payload_hash="e" * 64)


def _receipt(run, tmp_path):
    path = tmp_path / "receipt.json"
    path.write_text(json.dumps(snapshot(run.id), default=str), encoding="utf-8")
    return path


def _ctx(run, tmp_path, git_path=""):
    path = _receipt(run, tmp_path)
    return TraceContext(run.id, str(path), sha256_file(path), git_path=git_path)


# ----------------------------------------------------------------------
# 本地 Git 仓库构造
# ----------------------------------------------------------------------
def _git(d, *args, check=True):
    out = subprocess.run(["git", "-C", d, *args],
                         capture_output=True, text=True)
    if check and out.returncode != 0:
        raise RuntimeError(f"git {' '.join(args)} -> {out.returncode}: "
                           f"{out.stderr}")
    return out.stdout.strip()


def _new_repo(tmp_path, name="repo"):
    repo = tmp_path / name
    repo.mkdir()
    _git(repo, "init", "-b", "main")
    _git(repo, "config", "user.email", "t@t")
    _git(repo, "config", "user.name", "t")
    return str(repo)


def _commit(repo, msg, file_=None, content=""):
    if file_:
        path = f"{repo}/{file_}"
        with open(path, "w", encoding="utf-8") as f:
            f.write(content)
        _git(repo, "add", file_)
    _git(repo, "commit", "--allow-empty", "-m", msg)
    return _git(repo, "rev-parse", "HEAD")


def _merge_scenario(repo):
    base = _commit(repo, "base", "a.txt", "a\n")
    _git(repo, "checkout", "-b", "f1")
    m1 = _commit(repo, "feat a", "b.txt", "b\n")
    m2 = _commit(repo, "feat b", "c.txt", "c\n")
    head = m2
    _git(repo, "checkout", "main")
    _git(repo, "merge", "--no-ff", "f1", "-m", "Merge PR #11")
    merge = _git(repo, "rev-parse", "HEAD")
    return dict(base=base, head=head, merge=merge, members=[m1, m2])


def _squash_scenario(repo, number=11):
    base = _commit(repo, "base", "a.txt", "a\n")
    _git(repo, "checkout", "-b", "f1")
    m1 = _commit(repo, "feat a", "b.txt", "b\n")
    m2 = _commit(repo, "feat b", "c.txt", "c\n")
    head = m2
    _git(repo, "checkout", "main")
    _git(repo, "merge", "--squash", "f1")
    _git(repo, "commit", "-m", f"Feature work (#{number})")
    merge = _git(repo, "rev-parse", "HEAD")
    return dict(base=base, head=head, merge=merge, members=[m1, m2])


def _rebase_scenario(repo, number=12):
    """main 在 PR 分支建立后推进（squash 落地另一 PR），rebase 产生真实重写。"""
    base = _commit(repo, "base", "a.txt", "a\n")
    _git(repo, "checkout", "-b", "f1")
    m1 = _commit(repo, "feat a", "b.txt", "b\n")
    m2 = _commit(repo, "feat b", "c.txt", "c\n")
    _git(repo, "checkout", "main")
    # 推进 main：模拟另一 PR 的 squash 落地
    _git(repo, "checkout", "-b", "other")
    _commit(repo, "other work", "d.txt", "d\n")
    _git(repo, "checkout", "main")
    _git(repo, "merge", "--squash", "other")
    _git(repo, "commit", "-m", f"Other work (#{number + 100})")
    # rebase f1 到新 main（重写 SHA），fast-forward 合并
    _git(repo, "checkout", "f1")
    _git(repo, "rebase", "main")
    head = _git(repo, "rev-parse", "HEAD")
    _git(repo, "checkout", "main")
    _git(repo, "merge", "--ff-only", "f1")
    merge = _git(repo, "rev-parse", "HEAD")
    return dict(base=base, head=head, merge=merge, members=[m1, m2])


def _rollback_scenario(repo):
    sc = _merge_scenario(repo)
    _git(repo, "revert", "-m", "1", "--no-edit", sc["merge"])
    sc["revert"] = _git(repo, "rev-parse", "HEAD")
    return sc


class _FakeEvidence:
    def __init__(self, relation=None):
        self._relation = relation

    def filter(self, **kw):
        class _QS:
            def first(qself):
                return None if self._relation is None else \
                    types.SimpleNamespace(base_head_relation=self._relation)
        return _QS()


def _mock_pr(base, head, merge, number=11, merged=True, relation=None,
             head_ref="", head_repo_id=1):
    return types.SimpleNamespace(
        observed_base_sha=base, observed_head_sha=head,
        observed_merge_sha=merge, number=number,
        merged_at=NOW if merged else None,
        collection_evidence=_FakeEvidence(relation),
        head_ref=head_ref, head_repository_id=head_repo_id)


# ======================================================================
# verify_landing 单元：四种结构 + 回滚 + 缺失历史 + 拒绝分支
# ======================================================================
def test_landing_merge_confirmed(tmp_path):
    repo = _new_repo(tmp_path)
    sc = _merge_scenario(repo)
    d = verify_landing(repo, _mock_pr(sc["base"], sc["head"], sc["merge"]),
                       sc["members"])
    assert d.merge_strategy == "MERGE"
    assert d.scope_status == "CONFIRMED"
    assert d.verification_method == "MERGE_COMMIT_PARENTS"
    assert d.landed_commits == [sc["merge"]]


def test_landing_squash_confirmed(tmp_path):
    repo = _new_repo(tmp_path)
    sc = _squash_scenario(repo)
    d = verify_landing(repo, _mock_pr(sc["base"], sc["head"], sc["merge"]),
                       sc["members"])
    assert d.merge_strategy == "SQUASH"
    assert d.scope_status == "CONFIRMED"
    assert d.verification_method == "SQUASH_SINGLE_PARENT_PR_MESSAGE"
    assert d.landed_commits == [sc["merge"]]


def test_landing_rebase_confirmed_with_interleaved_main(tmp_path):
    repo = _new_repo(tmp_path)
    sc = _rebase_scenario(repo)
    d = verify_landing(repo, _mock_pr(sc["base"], sc["head"], sc["merge"],
                                      number=12), sc["members"])
    assert d.merge_strategy == "REBASE"
    assert d.scope_status == "CONFIRMED"
    assert d.verification_method == "REBASE_PATCH_EQUIVALENCE"
    # 落地提交是重写后的 SHA（非原成员 SHA），且为链末连续段
    assert len(d.landed_commits) == 2
    assert not set(d.landed_commits) & set(sc["members"])
    assert d.landed_commits[-1] == sc["merge"]


def test_landing_rollback(tmp_path):
    repo = _new_repo(tmp_path)
    sc = _rollback_scenario(repo)
    d = verify_landing(repo, _mock_pr(sc["base"], sc["head"], sc["merge"]),
                       sc["members"])
    assert d.merge_strategy == "MERGE"
    assert d.scope_status == "ROLLBACK"
    assert d.landed_commits == []
    assert "回滚" in d.error_reason


def test_landing_missing_history(tmp_path):
    repo = _new_repo(tmp_path)
    sc = _merge_scenario(repo)
    d = verify_landing(repo, _mock_pr("0" * 40, sc["head"], sc["merge"]),
                       sc["members"])
    assert d.scope_status == "MISSING_HISTORY"
    assert d.landed_commits == []


def test_landing_not_merged_rejected(tmp_path):
    repo = _new_repo(tmp_path)
    sc = _merge_scenario(repo)
    d = verify_landing(repo, _mock_pr(sc["base"], sc["head"], sc["merge"],
                                      merged=False), sc["members"])
    assert d.scope_status == "REJECTED"
    assert "未合并" in d.error_reason


def test_landing_no_git_unverified(tmp_path):
    repo = _new_repo(tmp_path)
    sc = _merge_scenario(repo)
    d = verify_landing("", _mock_pr(sc["base"], sc["head"], sc["merge"]),
                       sc["members"])
    assert d.scope_status == "UNVERIFIED"
    assert d.landed_commits == []


def test_landing_base_contains_head_rejected(tmp_path):
    """B5-04：BASE 已包含 HEAD（merge_base == head，HEAD_ANCESTOR_OF_BASE）
    时锚点无法界定净变更范围 → REJECTED。"""
    repo = _new_repo(tmp_path)
    sc = _merge_scenario(repo)
    d = verify_landing(
        repo, _mock_pr(sc["base"], sc["head"], sc["merge"],
                       relation="HEAD_ANCESTOR_OF_BASE"), sc["members"])
    assert d.scope_status == "REJECTED"
    assert "BASE 已包含 HEAD" in d.error_reason


def test_landing_head_ahead_of_base_proceeds(tmp_path):
    """BASE_ANCESTOR_OF_HEAD（head 领先 base，PR 分支正常形态）
    不触发 B5-04 拒绝，继续结构验证。"""
    repo = _new_repo(tmp_path)
    sc = _merge_scenario(repo)
    d = verify_landing(
        repo, _mock_pr(sc["base"], sc["head"], sc["merge"],
                       relation="BASE_ANCESTOR_OF_HEAD"), sc["members"])
    assert d.merge_strategy == "MERGE"
    assert d.scope_status == "CONFIRMED"


def test_landing_second_parent_mismatch_unverified(tmp_path):
    repo = _new_repo(tmp_path)
    sc = _merge_scenario(repo)
    # head 不是合并提交第二父（指向成员提交）
    d = verify_landing(repo, _mock_pr(sc["base"], sc["members"][0],
                                      sc["merge"]), sc["members"])
    assert d.scope_status == "UNVERIFIED"
    assert "第二父" in d.error_reason
    assert d.landed_commits == []


def test_landing_rebase_member_count_mismatch_unverified(tmp_path):
    repo = _new_repo(tmp_path)
    sc = _rebase_scenario(repo)
    # 成员数多于落地链（伪造成员集合）
    d = verify_landing(repo, _mock_pr(sc["base"], sc["head"], sc["merge"],
                                      number=12),
                       sc["members"] + ["f" * 40])
    assert d.scope_status == "UNVERIFIED"
    assert d.landed_commits == []


def test_landing_fork_deleted_unverified(tmp_path):
    repo = _new_repo(tmp_path)
    sc = _merge_scenario(repo)
    d = verify_landing(
        repo, _mock_pr(sc["base"], sc["head"], sc["merge"],
                       head_ref="owner:fix-1", head_repo_id=None),
        sc["members"])
    assert d.scope_status == "UNVERIFIED"
    assert "fork" in d.error_reason
    assert d.landed_commits == []


# ======================================================================
# build_landings 集成：Landing 落库、LANDED 边、幂等、零写入
# ======================================================================
def test_build_landings_confirmed_writes_landed_edges(tmp_path):
    repo = _new_repo(tmp_path)
    sc = _merge_scenario(repo)
    run = _run()
    pr = _pr(run, 11, base_sha=sc["base"], head_sha=sc["head"],
             merge_sha=sc["merge"])
    for sha in sc["members"]:
        _member(run, pr, sha)
    ctx = _ctx(run, tmp_path, git_path=repo)
    ctx.begin()

    stats = build_landings(ctx)

    landing = Landing.objects.get(run=ctx.trace_run, pr_snapshot=pr)
    assert landing.scope_status == "CONFIRMED"
    assert landing.landed_commits == [sc["merge"]]
    assert stats["landings"] == 1 and stats["confirmed"] == 1
    landed = PRCommitEdge.objects.filter(
        run=ctx.trace_run, pr_snapshot=pr, role="LANDED")
    assert [e.sha for e in landed] == [sc["merge"]]
    assert landed.first().source == "LOCAL_GIT"
    # 成员边与落地边分离
    assert PRCommitEdge.objects.filter(
        run=ctx.trace_run, role="PR_MEMBER").count() == 0
    ctx.finish(True)


def test_build_landings_unverifiable_no_landed_output(tmp_path):
    repo = _new_repo(tmp_path)
    sc = _merge_scenario(repo)
    run = _run()
    _pr(run, 11, base_sha=sc["base"], head_sha=sc["head"],
        merge_sha=sc["merge"])
    ctx = _ctx(run, tmp_path, git_path="")  # 不提供本地 Git
    ctx.begin()

    stats = build_landings(ctx)

    landing = Landing.objects.get(run=ctx.trace_run)
    assert landing.scope_status == "UNVERIFIED"
    assert landing.landed_commits == []
    assert stats["confirmed"] == 0 and stats["landed_edges"] == 0
    assert PRCommitEdge.objects.filter(run=ctx.trace_run).count() == 0
    ctx.finish(True)


def test_build_landings_rollback_no_landed_edges(tmp_path):
    repo = _new_repo(tmp_path)
    sc = _rollback_scenario(repo)
    run = _run()
    pr = _pr(run, 11, base_sha=sc["base"], head_sha=sc["head"],
             merge_sha=sc["merge"])
    for sha in sc["members"]:
        _member(run, pr, sha)
    ctx = _ctx(run, tmp_path, git_path=repo)
    ctx.begin()

    build_landings(ctx)

    landing = Landing.objects.get(run=ctx.trace_run, pr_snapshot=pr)
    assert landing.scope_status == "ROLLBACK"
    assert landing.landed_commits == []
    assert PRCommitEdge.objects.filter(
        run=ctx.trace_run, role="LANDED").count() == 0
    ctx.finish(True)


def test_build_landings_idempotent_rerun(tmp_path):
    repo = _new_repo(tmp_path)
    sc = _merge_scenario(repo)
    run = _run()
    pr = _pr(run, 11, base_sha=sc["base"], head_sha=sc["head"],
             merge_sha=sc["merge"])
    ctx = _ctx(run, tmp_path, git_path=repo)
    ctx.begin()

    build_landings(ctx)
    first = Landing.objects.count()
    build_landings(ctx)

    assert Landing.objects.count() == first
    assert PRCommitEdge.objects.filter(
        run=ctx.trace_run, pr_snapshot=pr, role="LANDED").count() == 1
    ctx.finish(True)


def test_build_landings_zero_writes_f02(tmp_path):
    repo = _new_repo(tmp_path)
    sc = _merge_scenario(repo)
    run = _run()
    pr = _pr(run, 11, base_sha=sc["base"], head_sha=sc["head"],
             merge_sha=sc["merge"])
    ctx = _ctx(run, tmp_path, git_path=repo)
    ctx.begin()
    before = (CollectionRun.objects.count(), IssueSnapshot.objects.count(),
              PullRequestSnapshot.objects.count(),
              PullRequestCommit.objects.count(),
              GitHubEvent.objects.count())

    build_landings(ctx)

    after = (CollectionRun.objects.count(), IssueSnapshot.objects.count(),
             PullRequestSnapshot.objects.count(),
             PullRequestCommit.objects.count(),
             GitHubEvent.objects.count())
    assert before == after
    ctx.finish(True)


# ======================================================================
# 等级判定：A/B/C/UNKNOWN/CONFLICT + 幂等
# ======================================================================
def _pipeline(run, tmp_path, git_path=""):
    ctx = _ctx(run, tmp_path, git_path=git_path)
    ctx.begin()
    build(ctx)
    build_landings(ctx)
    apply_grades(ctx)
    return ctx


def test_grade_a_full_chain(tmp_path):
    repo = _new_repo(tmp_path)
    sc = _merge_scenario(repo)
    run = _run()
    issue = _issue(run, 1, labels=["bug"])
    pr = _pr(run, 11, base_sha=sc["base"], head_sha=sc["head"],
             merge_sha=sc["merge"])
    _event(run, "issue", 1, "closed", {"commit_id": sc["merge"]})
    ctx = _pipeline(run, tmp_path, git_path=repo)

    edge = IssuePREdge.objects.get(
        run=ctx.trace_run, issue_snapshot=issue, pr_snapshot=pr)
    assert edge.grade == "A"
    assert edge.classification == "BUG_FIX"
    assert "等级 A" in edge.reason
    ctx.finish(True)


def test_grade_b_no_landing_confirmation(tmp_path):
    repo = _new_repo(tmp_path)
    sc = _merge_scenario(repo)
    run = _run()
    issue = _issue(run, 1, labels=["bug"])
    pr = _pr(run, 11, base_sha=sc["base"], head_sha=sc["head"],
             merge_sha=sc["merge"])
    _event(run, "issue", 1, "closed", {"commit_id": sc["merge"]})
    ctx = _pipeline(run, tmp_path, git_path="")  # 无本地 Git → 落地未确认

    edge = IssuePREdge.objects.get(
        run=ctx.trace_run, issue_snapshot=issue, pr_snapshot=pr)
    assert edge.grade == "B"
    assert "落地范围未确认" in edge.reason
    ctx.finish(True)


def test_grade_b_unclassified(tmp_path):
    repo = _new_repo(tmp_path)
    sc = _merge_scenario(repo)
    run = _run()
    issue = _issue(run, 1, title="misc", body="misc")  # 无标签无关键词
    pr = _pr(run, 11, base_sha=sc["base"], head_sha=sc["head"],
             merge_sha=sc["merge"])
    _event(run, "issue", 1, "closed", {"commit_id": sc["merge"]})
    ctx = _pipeline(run, tmp_path, git_path=repo)

    edge = IssuePREdge.objects.get(
        run=ctx.trace_run, issue_snapshot=issue, pr_snapshot=pr)
    assert edge.grade == "B"
    assert "分类不明确" in edge.reason
    ctx.finish(True)


def test_grade_b_pr_not_merged(tmp_path):
    repo = _new_repo(tmp_path)
    sc = _merge_scenario(repo)
    run = _run()
    issue = _issue(run, 1, labels=["bug"])
    pr = _pr(run, 11, base_sha=sc["base"], head_sha=sc["head"],
             merge_sha=sc["merge"], merged=False)
    _event(run, "issue", 1, "closed", {"commit_id": sc["merge"]})
    ctx = _pipeline(run, tmp_path, git_path=repo)

    edge = IssuePREdge.objects.get(
        run=ctx.trace_run, issue_snapshot=issue, pr_snapshot=pr)
    assert edge.grade == "B"
    assert "PR 未合并" in edge.reason
    ctx.finish(True)


def test_grade_c_plain_body_reference(tmp_path):
    run = _run()
    issue = _issue(run, 1, body="#11", labels=["bug"])
    _pr(run, 11)
    ctx = _pipeline(run, tmp_path, git_path="")

    edge = IssuePREdge.objects.get(
        run=ctx.trace_run, issue_snapshot=issue)
    assert edge.grade == "C"
    assert "普通引用" in edge.reason
    ctx.finish(True)


def test_grade_c_cross_reference_only(tmp_path):
    run = _run()
    issue = _issue(run, 2, closed=False)
    _pr(run, 12)
    _event(run, "issue", 2, "cross-referenced",
           {"source": {"type": "pull_request",
                       "issue": {"number": 12,
                                 "repository": {"owner": {"login": OWNER},
                                                "name": NAME}}}})
    ctx = _pipeline(run, tmp_path, git_path="")

    edge = IssuePREdge.objects.get(
        run=ctx.trace_run, issue_snapshot=issue)
    assert edge.grade == "C"
    ctx.finish(True)


def test_grade_conflict_revoked(tmp_path):
    repo = _new_repo(tmp_path)
    sc = _merge_scenario(repo)
    run = _run()
    issue = _issue(run, 1, labels=["bug"])
    pr = _pr(run, 11, base_sha=sc["base"], head_sha=sc["head"],
             merge_sha=sc["merge"])
    _event(run, "issue", 1, "closed", {"commit_id": sc["merge"]})
    _event(run, "issue", 1, "reopened", {}, created_at=NOW + timedelta(hours=1))
    ctx = _pipeline(run, tmp_path, git_path=repo)

    edge = IssuePREdge.objects.get(
        run=ctx.trace_run, issue_snapshot=issue, pr_snapshot=pr)
    assert edge.revoked
    assert edge.grade == "CONFLICT"
    assert edge.conflict_reason
    ctx.finish(True)


def test_grade_conflict_closing_before_merge(tmp_path):
    repo = _new_repo(tmp_path)
    sc = _merge_scenario(repo)
    run = _run()
    issue = _issue(run, 1, labels=["bug"])
    pr = _pr(run, 11, base_sha=sc["base"], head_sha=sc["head"],
             merge_sha=sc["merge"])
    # 关闭事件早于合并时间 → 时间冲突
    _event(run, "issue", 1, "closed", {"commit_id": sc["merge"]},
           created_at=NOW - timedelta(days=1))
    ctx = _pipeline(run, tmp_path, git_path=repo)

    edge = IssuePREdge.objects.get(
        run=ctx.trace_run, issue_snapshot=issue, pr_snapshot=pr)
    assert edge.grade == "CONFLICT"
    assert "早于" in edge.conflict_reason
    ctx.finish(True)


def test_grade_unknown_no_evidence(tmp_path):
    run = _run()
    issue = _issue(run, 1)
    pr = _pr(run, 11)
    ctx = _ctx(run, tmp_path)
    ctx.begin()
    edge = IssuePREdge.objects.create(
        run=ctx.trace_run, issue_snapshot=issue, pr_snapshot=pr)

    apply_grades(ctx)
    edge.refresh_from_db()

    assert edge.grade == "UNKNOWN"
    ctx.finish(True)


def test_grades_reason_idempotent_rerun(tmp_path):
    repo = _new_repo(tmp_path)
    sc = _merge_scenario(repo)
    run = _run()
    issue = _issue(run, 1, labels=["bug"])
    pr = _pr(run, 11, base_sha=sc["base"], head_sha=sc["head"],
             merge_sha=sc["merge"])
    _event(run, "issue", 1, "closed", {"commit_id": sc["merge"]})
    ctx = _pipeline(run, tmp_path, git_path=repo)

    edge = IssuePREdge.objects.get(
        run=ctx.trace_run, issue_snapshot=issue, pr_snapshot=pr)
    first_reason = edge.reason
    apply_grades(ctx)
    edge.refresh_from_db()

    assert edge.reason == first_reason
    assert edge.reason.count("等级 A") == 1
    ctx.finish(True)


def test_anchor_excludes_later_revert_and_unreachable_merge(tmp_path):
    repo = _new_repo(tmp_path)
    sc = _merge_scenario(repo)
    pr = _mock_pr(sc["base"], sc["head"], sc["merge"])
    _git(repo, "revert", "-m", "1", "--no-edit", sc["merge"])
    assert verify_landing(repo, pr, sc["members"], sc["base"]).scope_status == "UNVERIFIED"
    assert verify_landing(repo, pr, sc["members"], sc["merge"]).scope_status == "CONFIRMED"
    assert verify_landing(repo, pr, sc["members"]).scope_status == "ROLLBACK"
