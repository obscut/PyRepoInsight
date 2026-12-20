"""F04.5 联调验收：F03 冻结输入 → analyze_changes 命令 → 度量产物
（docs/F04-plan.md §5 导出与审计；docs/F03-F04-contract-v1.md 输入契约）。

覆盖：
- 合成 Git 仓库（Squash 落地边界）：MODIFIED/ADDED/DELETED/RENAMED/
  BINARY/NON_PYTHON 全类型，函数级 MODIFIED/ADDED/DELETED 与 ΔCC/ΔLOC；
- 同一 PR 关联两个 Issue 只计一次变更且保留全部映射；
- 输入拒绝（B 级边）与空输入（零有效样本）都能正常结束；
- 幂等：同输入重跑复用同一 ChangeAnalysisRun，四份产物字节一致；
- F03 冻结结果（IssuePREdge/Landing）零改写；
- 不联网、不 checkout：只用 rev-parse/cat-file/diff-tree。
"""
import csv
import json
import subprocess

import pytest
from django.core.management import call_command
from django.core.management.base import CommandError
from django.utils import timezone

from analysis.models import (
    ChangeAnalysisRun,
    ChangeSet,
    CollectionRun,
    FileChange,
    FunctionChange,
    IssuePREdge,
    IssueSnapshot,
    Landing,
    PullRequestSnapshot,
    Repository,
    TraceRun,
)
from core.change_report import SUMMARY_SCHEMA

pytestmark = pytest.mark.django_db

OWNER, NAME = "acme", "widget"

CORE_BEFORE = '''\
"""demo core."""


class Calc:
    def add(self, a, b):
        return a + b


def helper(x):
    if x:
        return x
    return None
'''
CORE_AFTER = '''\
"""demo core."""


class Calc:
    def add(self, a, b):
        if a is None or b is None:
            return 0
        return a + b


def helper(x):
    if x:
        return x
    return None


def added_fn(x):
    return x * 2
'''
GONE = "def removed_fn():\n    return 1\n"
RENAMED = "def stable():\n    return 42\n"


def _git(d, *args):
    out = subprocess.run(["git", "-C", d, *args],
                         capture_output=True, text=True)
    if out.returncode != 0:
        raise RuntimeError(f"git {' '.join(args)} -> {out.returncode}: {out.stderr}")
    return out.stdout.strip()


def _commit(d, message):
    _git(d, "-c", "user.email=t@example.com", "-c", "user.name=tester",
         "commit", "-q", "-m", message)
    return _git(d, "rev-parse", "HEAD")


def _build_repo(tmp_path):
    """两个提交：c1 基线、c2 落地（Squash 语义）。"""
    d = tmp_path / "repo"
    d.mkdir()
    _git(str(d), "init", "-q")
    (d / "pkg").mkdir()
    (d / "pkg" / "__init__.py").write_text("", encoding="utf-8")
    (d / "pkg" / "core.py").write_text(CORE_BEFORE, encoding="utf-8")
    (d / "pkg" / "gone.py").write_text(GONE, encoding="utf-8")
    (d / "pkg" / "old.py").write_text(RENAMED, encoding="utf-8")
    _git(str(d), "add", "-A")
    c1 = _commit(d, "base")

    (d / "pkg" / "core.py").write_text(CORE_AFTER, encoding="utf-8")
    (d / "pkg" / "gone.py").unlink()
    (d / "pkg" / "old.py").rename(d / "pkg" / "newname.py")
    (d / "README.md").write_text("# demo\n", encoding="utf-8")
    (d / "logo.bin").write_bytes(b"\x00\x01\x02binary")
    _git(str(d), "add", "-A")
    c2 = _commit(d, "fix: squash landing")
    return str(d), c1, c2


def _frozen_chain(git_path, base_sha, head_sha, issue_numbers=(720,),
                  grade="A", merged=True, state="SUCCESS", mode="RESEARCH"):
    """构造最小 F03 冻结链；返回 (trace_run, issue, pr, landing)。"""
    repo = Repository.objects.create(slug=f"{OWNER}/{NAME}",
                                     github_id=990001, node_id="n1")
    now = timezone.now()
    run = CollectionRun.objects.create(repository=repo, state="SUCCESS",
                                       profile="research")
    trace = TraceRun.objects.create(
        collection_run=run, manifest_sha256="a" * 64, rule_version="F03/1.2",
        git_anchor=f"{git_path}@{head_sha}", mode=mode, state=state)
    pr = PullRequestSnapshot.objects.create(
        run=run, repository=repo, number=721, state="closed",
        merged_at=now if merged else None, collected_at=now,
        payload_hash="b" * 64)
    landing = Landing.objects.create(
        run=trace, pr_snapshot=pr, base_sha=base_sha, head_sha=head_sha,
        merge_strategy="SQUASH", verification_method="merge_commit_sha",
        scope_status="CONFIRMED", landed_commits=[head_sha])
    issue = None
    for number in issue_numbers:
        issue = IssueSnapshot.objects.create(
            run=run, repository=repo, number=number, is_pull_request=False,
            title="bug", collected_at=now, payload_hash="c" * 64)
        IssuePREdge.objects.create(
            run=trace, issue_snapshot=issue, pr_snapshot=pr, grade=grade,
            classification="BUG_FIX", reason="合成样本")
    return trace, issue, pr, landing


def _read_csv(path):
    with open(path, newline="", encoding="utf-8") as f:
        return list(csv.DictReader(f))


def test_full_chain_types_and_metrics(tmp_path):
    git_path, c1, c2 = _build_repo(tmp_path)
    trace, issue, pr, landing = _frozen_chain(git_path, c1, c2)
    out = tmp_path / "out"
    call_command("analyze_changes", trace_run=trace.pk, output=str(out))

    change_run = ChangeAnalysisRun.objects.get(trace_run=trace)
    assert change_run.state == "SUCCESS"
    assert change_run.rule_version == "F04/1.1"
    assert change_run.tool_versions["radon"] and change_run.tool_versions["python"]
    changeset = ChangeSet.objects.get(run=change_run)
    assert changeset.pr_number == 721
    assert changeset.issue_numbers == [720]
    assert changeset.base_sha == c1 and changeset.head_sha == c2
    assert changeset.landed_commits == [c2]

    files = {fc.path: fc for fc in FileChange.objects.filter(changeset=changeset)}
    assert files["pkg/core.py"].change_type == "MODIFIED"
    assert files["pkg/core.py"].analysis_status == "OK"
    assert files["pkg/gone.py"].change_type == "DELETED"
    assert files["pkg/newname.py"].change_type == "RENAMED"
    assert files["pkg/newname.py"].old_path == "pkg/old.py"
    assert files["README.md"].change_type == "NON_PYTHON"
    assert files["README.md"].analysis_status == "SKIPPED_NON_PYTHON"
    assert files["logo.bin"].change_type == "BINARY"
    assert files["logo.bin"].analysis_status == "SKIPPED_BINARY"
    # 缺失侧 LOC/SLOC 为 null，绝不填零
    assert files["pkg/gone.py"].after_loc is None
    assert files["pkg/gone.py"].after_sloc is None

    core = files["pkg/core.py"]
    fns = {fn.qualified_name: fn for fn in FunctionChange.objects.filter(file=core)}
    add = fns["pkg.core.Calc.add"]
    assert add.change_type == "MODIFIED" and add.match_method == "P1"
    assert add.before_cc == 1 and add.after_cc == 3  # 两个 or + if 分支
    assert add.after_loc > add.before_loc
    assert fns["pkg.core.helper"].change_type == "UNCHANGED"
    added = fns["pkg.core.added_fn"]
    assert added.change_type == "ADDED"
    assert added.before_cc is None and added.before_loc is None

    gone_fns = FunctionChange.objects.filter(file=files["pkg/gone.py"])
    assert [(f.change_type, f.after_cc, f.after_loc) for f in gone_fns] == [
        ("DELETED", None, None)]
    renamed_fns = FunctionChange.objects.filter(file=files["pkg/newname.py"])
    # F04/1.1：纯文件重命名 + 函数原文未动 → UNCHANGED（P2），不再计 changed_functions
    assert [f.change_type for f in renamed_fns] == ["UNCHANGED"]
    assert renamed_fns[0].match_method == "P2"

    assert changeset.changed_files == 3  # core/gone/newname（Python 文件）
    # MODIFIED + ADDED + DELETED（纯文件重命名 / UNCHANGED 不计）
    assert changeset.changed_functions == 3
    assert changeset.total_files == 5  # 含 README.md 与 logo.bin
    assert changeset.production_files == 3
    assert changeset.test_files == 0 and changeset.other_files == 2

    summary = json.loads((out / "summary.json").read_text(encoding="utf-8"))
    assert summary["schema"] == SUMMARY_SCHEMA
    assert summary["change_run"] == change_run.pk
    assert summary["trace_run"] == trace.pk
    assert summary["collection_run"] == trace.collection_run_id
    assert summary["window_start"] is None and summary["window_end"] is None
    assert summary["rule_version"] == "F04/1.1"
    assert summary["counts"]["changesets"] == 1
    assert summary["counts"]["binary_files"] == 1
    assert summary["counts"]["non_python_files"] == 1
    assert summary["counts"]["matched_functions"] >= 2
    assert summary["rejections"] == []

    rows = _read_csv(out / "functions.csv")
    by_name = {r["qualified_name"]: r for r in rows}
    assert by_name["pkg.core.Calc.add"]["delta_cc"] == "2"
    # 新增/删除函数差值列留空，绝不写 0
    assert by_name["pkg.core.added_fn"]["delta_cc"] == ""
    assert by_name["pkg.core.added_fn"]["before_cc"] == ""
    assert by_name["pkg.gone.removed_fn"]["after_cc"] == ""
    assert {r["change_type"] for r in _read_csv(out / "files.csv")} >= {
        "MODIFIED", "DELETED", "RENAMED", "NON_PYTHON", "BINARY"}


def test_same_pr_two_issues_counted_once(tmp_path):
    git_path, c1, c2 = _build_repo(tmp_path)
    trace, _, pr, _ = _frozen_chain(git_path, c1, c2, issue_numbers=(720, 722))
    out = tmp_path / "out"
    call_command("analyze_changes", trace_run=trace.pk, output=str(out))

    change_run = ChangeAnalysisRun.objects.get(trace_run=trace)
    assert ChangeSet.objects.filter(run=change_run).count() == 1
    changeset = ChangeSet.objects.get(run=change_run)
    assert changeset.issue_numbers == [720, 722]
    summary = json.loads((out / "summary.json").read_text(encoding="utf-8"))
    assert summary["counts"]["issues_mapped"] == 2
    assert summary["counts"]["changesets"] == 1


def test_rerun_is_idempotent(tmp_path):
    git_path, c1, c2 = _build_repo(tmp_path)
    trace, _, _, _ = _frozen_chain(git_path, c1, c2)
    first = tmp_path / "first"
    second = tmp_path / "second"
    call_command("analyze_changes", trace_run=trace.pk, output=str(first))
    call_command("analyze_changes", trace_run=trace.pk, output=str(second))

    assert ChangeAnalysisRun.objects.filter(trace_run=trace).count() == 1
    change_run = ChangeAnalysisRun.objects.get(trace_run=trace)
    assert ChangeSet.objects.filter(run=change_run).count() == 1
    for name in ("changesets.csv", "files.csv", "functions.csv", "summary.json"):
        assert (first / name).read_bytes() == (second / name).read_bytes()


def test_rejections_and_empty_input(tmp_path):
    git_path, c1, c2 = _build_repo(tmp_path)
    trace, _, _, _ = _frozen_chain(git_path, c1, c2, grade="B")
    out = tmp_path / "out"
    call_command("analyze_changes", trace_run=trace.pk, output=str(out))

    change_run = ChangeAnalysisRun.objects.get(trace_run=trace)
    assert change_run.state == "SUCCESS"
    assert not ChangeSet.objects.filter(run=change_run).exists()
    summary = json.loads((out / "summary.json").read_text(encoding="utf-8"))
    assert summary["counts"]["changesets"] == 0
    assert summary["counts"]["files"] == 0
    assert len(summary["rejections"]) == 1
    assert summary["rejections"][0]["pr"] == 721


def test_rejects_non_success_trace_run(tmp_path):
    git_path, c1, c2 = _build_repo(tmp_path)
    trace, _, _, _ = _frozen_chain(git_path, c1, c2, state="FAILED")
    with pytest.raises(CommandError, match="SUCCESS"):
        call_command("analyze_changes", trace_run=trace.pk,
                     output=str(tmp_path / "out"))


def test_never_modifies_frozen_f03_rows(tmp_path):
    git_path, c1, c2 = _build_repo(tmp_path)
    trace, issue, pr, landing = _frozen_chain(git_path, c1, c2)
    before = dict(
        grade=IssuePREdge.objects.get(run=trace).grade,
        reason=IssuePREdge.objects.get(run=trace).reason,
        scope=landing.scope_status, commits=list(landing.landed_commits),
        state=trace.state, anchor=trace.git_anchor)
    call_command("analyze_changes", trace_run=trace.pk,
                 output=str(tmp_path / "out"))
    edge = IssuePREdge.objects.get(run=trace)
    landing.refresh_from_db()
    trace.refresh_from_db()
    assert (edge.grade, edge.reason) == (before["grade"], before["reason"])
    assert (landing.scope_status, landing.landed_commits) == (
        before["scope"], before["commits"])
    assert (trace.state, trace.git_anchor) == (before["state"], before["anchor"])
    # 工作区 HEAD 不变：只读 git 命令不改变检出位置
    assert _git(git_path, "rev-parse", "HEAD") == c2