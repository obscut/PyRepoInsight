"""F04.1 共享准入回归测试（core/trace_eligibility.py）。

A1 要求：F03 报告/排除清单、f04_input、F04 build_input 同源于同一准入策略，
禁止各模块维护语义不同的筛选规则。覆盖：
- 等级非 A、链路撤销、分类不明确（MIXED/OTHER/UNCLASSIFIED）、缺 Landing、
  Landing 非 CONFIRMED 逐条排除；
- 同一 Issue 多条合格 A 级 PR → 全部排除（multi_pr）；
- 同一 PR 关联多个 Issue → 保留映射，按 PR 只计一次变更；
- 旧规则版本（F03/1.0）冻结结果可回放，准入只认边事实，不按 rule_version 放行；
- exclusions 与 f04_input 使用同一合格边集合。

全程离线：合成 Git 仓库 + Mock 数据库，不联网、不回写 F02 表。
"""
import subprocess
from datetime import datetime, timezone

import pytest

from analysis.models import (
    CollectionRun,
    IssuePREdge,
    IssueSnapshot,
    Landing,
    PullRequestSnapshot,
    Repository,
    TraceRun,
)
from core import trace_eligibility
from core.change_input import build_input

pytestmark = pytest.mark.django_db

NOW = datetime(2026, 12, 18, tzinfo=timezone.utc)
_FAKE_SHA = "f" * 40


def _git(d, *args):
    out = subprocess.run(["git", "-C", d, *args],
                         capture_output=True, text=True)
    if out.returncode != 0:
        raise RuntimeError(f"git {' '.join(args)} -> {out.returncode}: "
                           f"{out.stderr}")
    return out.stdout.strip()


def _make_repo(tmp_path):
    repo = tmp_path / "repo"
    repo.mkdir()
    _git(str(repo), "init", "-q", "-b", "main")
    _git(str(repo), "config", "user.email", "t@t.example.com")
    _git(str(repo), "config", "user.name", "tester")
    (repo / "old.py").write_text("def old_fn():\n    return 1\n",
                                 encoding="utf-8")
    _git(str(repo), "add", "-A")
    _git(str(repo), "commit", "-q", "-m", "base")
    base = _git(str(repo), "rev-parse", "HEAD")
    (repo / "old.py").write_text("def old_fn():\n    return 2\n",
                                 encoding="utf-8")
    _git(str(repo), "add", "-A")
    _git(str(repo), "commit", "-q", "-m", "fix")
    tip = _git(str(repo), "rev-parse", "HEAD")
    return str(repo), base, tip


def _chain(git_path, anchor_sha, *, grade="A", revoked=False,
           classification="BUG_FIX", landing_status="CONFIRMED",
           issues=(1,), pr_number=11, rule_version="F03/1.4"):
    repo = Repository.objects.create(slug="acme/widget", github_id=990101,
                                     node_id="n-e1")
    run = CollectionRun.objects.create(repository=repo, state="SUCCESS",
                                       profile="research")
    trace = TraceRun.objects.create(
        collection_run=run, manifest_sha256="a" * 64,
        rule_version=rule_version, git_anchor=f"{git_path}@{anchor_sha}",
        mode="RESEARCH", state="SUCCESS")
    pr = PullRequestSnapshot.objects.create(
        run=run, repository=repo, number=pr_number, state="closed",
        merged_at=NOW, collected_at=NOW, payload_hash="b" * 64)
    for number in issues:
        issue = IssueSnapshot.objects.create(
            run=run, repository=repo, number=number, is_pull_request=False,
            title="bug", collected_at=NOW, payload_hash="c" * 64)
        IssuePREdge.objects.create(
            run=trace, issue_snapshot=issue, pr_snapshot=pr, grade=grade,
            revoked=revoked, classification=classification, reason="合成样本")
    Landing.objects.create(
        run=trace, pr_snapshot=pr, base_sha=_FAKE_SHA, head_sha=_FAKE_SHA,
        merge_strategy="MERGE", verification_method="MERGE_COMMIT_PARENTS",
        scope_status=landing_status, landed_commits=[anchor_sha])
    return trace


def _excluded_by(evaluation, category):
    return [e for e in evaluation["excluded"] if e["category"] == category]


# ----------------------------------------------------------------------
# 逐条准入失败条件
# ----------------------------------------------------------------------
def test_grade_non_a_excluded(tmp_path):
    git_path, _, tip = _make_repo(tmp_path)
    trace = _chain(git_path, tip, grade="B")
    evaluation = trace_eligibility.evaluate(trace)
    assert evaluation["eligible"] == []
    grade_rows = _excluded_by(evaluation, "grade")
    assert len(grade_rows) == 1
    assert "等级 B 非 A" in grade_rows[0]["reason"]


def test_revoked_edge_excluded(tmp_path):
    git_path, _, tip = _make_repo(tmp_path)
    trace = _chain(git_path, tip, revoked=True)
    evaluation = trace_eligibility.evaluate(trace)
    assert evaluation["eligible"] == []
    revoked = _excluded_by(evaluation, "revoked")
    assert len(revoked) == 1
    assert "链路已撤销" in revoked[0]["reason"]


@pytest.mark.parametrize("classification", ["MIXED", "OTHER", "UNCLASSIFIED"])
def test_unclear_classification_excluded(tmp_path, classification):
    git_path, _, tip = _make_repo(tmp_path)
    trace = _chain(git_path, tip, classification=classification)
    evaluation = trace_eligibility.evaluate(trace)
    assert evaluation["eligible"] == []
    cat = "mixed" if classification == "MIXED" else "classification"
    rows = _excluded_by(evaluation, cat)
    assert len(rows) == 1
    assert classification in rows[0]["reason"]


def test_missing_landing_excluded(tmp_path):
    git_path, _, tip = _make_repo(tmp_path)
    trace = _chain(git_path, tip)
    Landing.objects.filter(run=trace).delete()
    evaluation = trace_eligibility.evaluate(trace)
    assert evaluation["eligible"] == []
    assert _excluded_by(evaluation, "no_landing")


@pytest.mark.parametrize("status", ["ROLLBACK", "REJECTED", "UNVERIFIED"])
def test_landing_not_confirmed_excluded(tmp_path, status):
    git_path, _, tip = _make_repo(tmp_path)
    trace = _chain(git_path, tip, landing_status=status)
    evaluation = trace_eligibility.evaluate(trace)
    assert evaluation["eligible"] == []
    rows = _excluded_by(evaluation, "landing_status")
    assert any(status in r["reason"] for r in rows)


# ----------------------------------------------------------------------
# 同 Issue 多 A / 同 PR 多 Issue
# ----------------------------------------------------------------------
def test_same_issue_two_a_prs_all_excluded(tmp_path):
    git_path, _, tip = _make_repo(tmp_path)
    repo = Repository.objects.create(slug="acme/widget", github_id=990102,
                                     node_id="n-e2")
    run = CollectionRun.objects.create(repository=repo, state="SUCCESS",
                                       profile="research")
    trace = TraceRun.objects.create(
        collection_run=run, manifest_sha256="a" * 64, rule_version="F03/1.4",
        git_anchor=f"{git_path}@{tip}", mode="RESEARCH", state="SUCCESS")
    issue = IssueSnapshot.objects.create(
        run=run, repository=repo, number=1, is_pull_request=False,
        title="bug", collected_at=NOW, payload_hash="c" * 64)
    for pr_no in (11, 12):
        pr = PullRequestSnapshot.objects.create(
            run=run, repository=repo, number=pr_no, state="closed",
            merged_at=NOW, collected_at=NOW, payload_hash="b" * 64)
        IssuePREdge.objects.create(
            run=trace, issue_snapshot=issue, pr_snapshot=pr, grade="A",
            classification="BUG_FIX", reason="合成样本")
        Landing.objects.create(
            run=trace, pr_snapshot=pr, base_sha=_FAKE_SHA,
            head_sha=_FAKE_SHA, merge_strategy="MERGE",
            verification_method="MERGE_COMMIT_PARENTS",
            scope_status="CONFIRMED", landed_commits=[tip])

    evaluation = trace_eligibility.evaluate(trace)
    assert evaluation["eligible"] == []
    multi = _excluded_by(evaluation, "multi_pr")
    assert len(multi) == 2
    assert evaluation["multi_pr_issues"] == {1: [11, 12]}

    result = build_input(trace, git_path=git_path)
    assert result.records == []
    assert any("PR 不唯一" in r["reason"] for r in result.rejections)


def test_same_pr_two_issues_kept_once(tmp_path):
    git_path, base, tip = _make_repo(tmp_path)
    trace = _chain(git_path, tip, issues=(1, 2))
    evaluation = trace_eligibility.evaluate(trace)
    # 合格集合按边保留：两个 Issue 各一条边，但归并到同一 PR 记录
    assert {e.issue for e in evaluation["eligible"]} == {1, 2}
    assert {e.pr for e in evaluation["eligible"]} == {11}

    result = build_input(trace, git_path=git_path)
    assert len(result.records) == 1
    assert result.records[0].issue_numbers == [1, 2]
    assert result.rejections == []


# ----------------------------------------------------------------------
# 旧规则回放 / 同源一致性
# ----------------------------------------------------------------------
def test_old_rule_version_trace_replayable_on_facts(tmp_path):
    """F03/1.0 冻结结果保留只读回放；准入只认边事实，不因 rule_version 放行或拒绝。"""
    git_path, base, tip = _make_repo(tmp_path)
    trace = _chain(git_path, tip, rule_version="F03/1.0")
    evaluation = trace_eligibility.evaluate(trace)
    # 边事实合格 → 合格；旧规则版本不构成准入条件
    assert [e.pr for e in evaluation["eligible"]] == [11]
    result = build_input(trace, git_path=git_path)
    assert len(result.records) == 1
    assert result.records[0].base_sha == base


def test_exclusions_and_f04_input_share_eligible_set(tmp_path):
    """exclusions.csv 与 f04_input 的合格边必须来自同一评估结果。"""
    git_path, _, tip = _make_repo(tmp_path)
    # 一条合格边 + 一条 B 级边 + 一条 MIXED 边
    trace = _chain(git_path, tip, issues=(1,))
    other = PullRequestSnapshot.objects.create(
        run=trace.collection_run, repository=trace.collection_run.repository,
        number=21, state="closed", merged_at=NOW, collected_at=NOW,
        payload_hash="b" * 64)
    issue_b = IssueSnapshot.objects.create(
        run=trace.collection_run, repository=trace.collection_run.repository,
        number=2, is_pull_request=False, title="bug", collected_at=NOW,
        payload_hash="c" * 64)
    IssuePREdge.objects.create(
        run=trace, issue_snapshot=issue_b, pr_snapshot=other, grade="B",
        classification="MIXED", reason="合成样本")
    Landing.objects.create(
        run=trace, pr_snapshot=other, base_sha=_FAKE_SHA, head_sha=_FAKE_SHA,
        merge_strategy="MERGE", verification_method="MERGE_COMMIT_PARENTS",
        scope_status="CONFIRMED", landed_commits=[tip])

    evaluation = trace_eligibility.evaluate(trace)
    eligible_prs = {e.pr for e in evaluation["eligible"]}
    # 被排除的边不得出现在合格集合中
    excluded_prs = {(e["issue"], e["pr"]) for e in evaluation["excluded"]
                    if e["category"] != "multi_pr"}
    assert eligible_prs == {11}
    assert (2, 21) in excluded_prs

    result = build_input(trace, git_path=git_path)
    assert {r.pr_number for r in result.records} == eligible_prs
    rejected_pairs = {(r["issue"], r["pr"]) for r in result.rejections}
    assert rejected_pairs == excluded_prs
