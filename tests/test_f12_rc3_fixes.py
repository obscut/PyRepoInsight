"""RC.3 FIX-01～04 回归测试（真实 RC.2 审查复现的三个 P0）。

覆盖：
- BUG-01：F04 summary 输出真实 change_run/window；F12 读取 change_run；
  旧版产物按 input_digest + 运行关系唯一匹配，无法确认时生成空值并由
  发布守卫 RUN_MISSING 拒绝；不复制目标快照运行编号。
- BUG-02：窗口来自冻结产物；2020H1 / 2021 全年 / 任意 7 天窗口均正确；
  缺失 WINDOW_MISSING；F03/F04 窗口冲突 WINDOW_CONFLICT；目标快照窗口
  不同 WINDOW_MISMATCH。
- BUG-03：真实数据 PR #826/#963/#721 证据选择；同 PR 多 A 级 Issue 完整
  保留；撤销 A 级排除；CSV 行序无关；跨仓/跨运行错误来源拒绝。
- FIX-04：F04 导出 → F12 导出 → 快照发布 → Gateway 读取真实闭环。
"""
from __future__ import annotations

import csv
import json
import os
import subprocess
import uuid
from datetime import datetime, timezone
from pathlib import Path

import pytest
from django.core.management import call_command
from django.core.management.base import CommandError

from analysis.management.commands.case_export import (
    resolve_change_run,
    validate_publish_target,
)
from analysis.models import (
    AnalysisSnapshot,
    ChangeAnalysisRun,
    CollectionRun,
    IssuePREdge,
    IssueSnapshot,
    Landing,
    PullRequestSnapshot,
    Repository,
    TraceRun,
)
from analysis.services import gateway as gateway_mod
from analysis.services import contracts as C
from core.case_export import CaseExportError, build_document, load_inputs

pytestmark = pytest.mark.django_db

FIXED_ENV = {
    "GIT_AUTHOR_NAME": "tester", "GIT_AUTHOR_EMAIL": "t@example.com",
    "GIT_COMMITTER_NAME": "tester", "GIT_COMMITTER_EMAIL": "t@example.com",
    "GIT_AUTHOR_DATE": "2020-01-01T00:00:00Z",
    "GIT_COMMITTER_DATE": "2020-01-01T00:00:00Z",
}
REPO = "encode/httpx"
WINDOW_2020H1 = {"start": "2020-01-01T00:00:00Z", "end": "2020-07-01T00:00:00Z"}
CS_COLS = ["pr", "issue_numbers", "base_sha", "head_sha", "merge_strategy",
           "landed_commits", "production_churn"]
F_COLS = ["pr", "path", "old_path", "change_type", "file_category",
          "before_sha", "after_sha", "added_lines", "deleted_lines",
          "analysis_status"]
EDGE_COLS = ["issue", "pr", "grade", "classification", "revoked",
             "evidence_types", "evidence_count", "reason", "conflict_reason",
             "repository"]
LAND_COLS = ["pr", "merge_strategy", "verification_method"]


def _git(repo: Path, env: dict) -> str:
    repo.mkdir(parents=True, exist_ok=True)
    subprocess.run(["git", "init", "-q", str(repo)], check=True, env=env,
                   capture_output=True)
    (repo / "httpx").mkdir()
    (repo / "httpx" / "a.py").write_text("def f(x):\n    return x\n", encoding="utf-8")
    subprocess.run(["git", "-C", str(repo), "add", "-A"], check=True, env=env,
                   capture_output=True)
    subprocess.run(["git", "-C", str(repo), "-c", "commit.gpgsign=false",
                    "commit", "-q", "-m", "base"], check=True, env=env,
                   capture_output=True)
    (repo / "httpx" / "a.py").write_text(
        "def f(x):\n    if x is None:\n        return 0\n    return x\n",
        encoding="utf-8")
    subprocess.run(["git", "-C", str(repo), "add", "-A"], check=True, env=env,
                   capture_output=True)
    subprocess.run(["git", "-C", str(repo), "-c", "commit.gpgsign=false",
                    "commit", "-q", "-m", "fix"], check=True, env=env,
                   capture_output=True)
    return subprocess.run(["git", "-C", str(repo), "rev-parse", "HEAD"],
                          check=True, capture_output=True, text=True).stdout.strip()


def _write_csv(path: Path, columns: list, rows: list) -> None:
    with path.open("w", encoding="utf-8", newline="") as fh:
        w = csv.DictWriter(fh, fieldnames=columns)
        w.writeheader()
        for row in rows:
            w.writerow({k: row.get(k, "") for k in columns})


def _write_changes(root: Path, head: str, prs: list,
                   summary_extra: dict | None = None) -> Path:
    root.mkdir(parents=True, exist_ok=True)
    summary = {
        "schema": "F04-summary-3", "change_run": 6, "trace_run": 12,
        "collection_run": 7, "repository": REPO, "git_anchor_sha": head,
        "rule_version": "F04/1.1", "input_digest": "d" * 64,
        "window_start": WINDOW_2020H1["start"],
        "window_end": WINDOW_2020H1["end"],
    }
    if summary_extra:
        for key, value in summary_extra.items():
            if value is None:
                summary.pop(key, None)
            else:
                summary[key] = value
    (root / "summary.json").write_text(json.dumps(summary), encoding="utf-8")
    _write_csv(root / "changesets.csv", CS_COLS, [
        {"pr": pr, "issue_numbers": issue, "base_sha": head, "head_sha": head,
         "merge_strategy": "SQUASH", "landed_commits": head,
         "production_churn": 0}
        for pr, issue in prs
    ])
    _write_csv(root / "files.csv", F_COLS, [])
    return root


def _write_trace(root: Path, head: str, edges: list,
                 summary_extra: dict | None = None) -> Path:
    root.mkdir(parents=True, exist_ok=True)
    summary = {
        "schema": "F03-summary-1", "collection_run": 7, "repository": REPO,
        "trace_run": 12, "rule_version": "F03/1.4", "mode": "RESEARCH",
        "git_anchor_sha": head,
        "window_start": WINDOW_2020H1["start"],
        "window_end": WINDOW_2020H1["end"],
    }
    if summary_extra:
        summary.update(summary_extra)
    (root / "summary.json").write_text(json.dumps(summary), encoding="utf-8")
    _write_csv(root / "edges.csv", EDGE_COLS, edges)
    _write_csv(root / "landings.csv", LAND_COLS, [])
    return root


def _edge(issue, pr, grade, cls, revoked="no", types="BODY_REFERENCE"):
    return {"issue": issue, "pr": pr, "grade": grade,
            "classification": cls, "revoked": revoked,
            "evidence_types": types, "evidence_count": 1,
            "reason": "", "conflict_reason": ""}


REAL_EDGES = [
    _edge(720, 721, "A", "BUG_FIX", types="BODY_REFERENCE,CLOSED_BY_PR_REF,CLOSER_PR,CLOSING_ISSUES_REF,LABEL"),
    _edge(824, 826, "A", "BUG_FIX", types="BODY_REFERENCE,CLOSED_BY_PR_REF,CLOSER_PR,CLOSING_ISSUES_REF"),
    _edge(829, 826, "C", "OTHER"),
    _edge(768, 963, "A", "FEATURE", types="BODY_REFERENCE,CLOSED_BY_PR_REF,CLOSER_PR,CLOSING_ISSUES_REF"),
    _edge(965, 963, "C", "UNCLASSIFIED"),
    _edge(966, 963, "C", "UNCLASSIFIED"),
]


def _doc(tmp_path: Path, head: str, edges=None, prs=None,
         changes_extra=None, trace_extra=None, use_trace=True, tag=""):
    repo = tmp_path / "repo"
    changes = _write_changes(tmp_path / f"{tag}f04", head, prs or [
        (721, "720"), (826, "824"), (963, "768")], changes_extra)
    trace = _write_trace(tmp_path / f"{tag}trace", head, edges or REAL_EDGES,
                         trace_extra) if use_trace else None
    return build_document(
        changes_dir=changes, trace_dir=trace, git_path=str(repo),
        repo=REPO, anchor_sha=head, origin="REAL")


# --------------------------------------------------------------------------- #
# BUG-02 窗口
# --------------------------------------------------------------------------- #

def test_window_2020h1_default_sample(tmp_path):
    head = _git(tmp_path / "repo", dict(os.environ, **FIXED_ENV))
    doc = _doc(tmp_path, head)
    assert doc["window"] == WINDOW_2020H1


def test_window_2021_full_year(tmp_path):
    head = _git(tmp_path / "repo", dict(os.environ, **FIXED_ENV))
    w = {"start": "2021-01-01T00:00:00Z", "end": "2022-01-01T00:00:00Z"}
    doc = _doc(tmp_path, head, changes_extra={"window_start": w["start"], "window_end": w["end"]},
               trace_extra={"window_start": w["start"], "window_end": w["end"]})
    assert doc["window"] == w


def test_window_arbitrary_seven_days(tmp_path):
    head = _git(tmp_path / "repo", dict(os.environ, **FIXED_ENV))
    w = {"start": "2020-03-04T00:00:00Z", "end": "2020-03-11T00:00:00Z"}
    doc = _doc(tmp_path, head, changes_extra={"window_start": w["start"], "window_end": w["end"]},
               trace_extra={"window_start": w["start"], "window_end": w["end"]})
    assert doc["window"] == w


def test_window_missing_rejected(tmp_path):
    head = _git(tmp_path / "repo", dict(os.environ, **FIXED_ENV))
    with pytest.raises(CaseExportError) as exc:
        _doc(tmp_path, head, use_trace=False,
             changes_extra={"window_start": None, "window_end": None})
    assert exc.value.code == "WINDOW_MISSING"


def test_window_missing_cli_failure_recorded(tmp_path):
    head = _git(tmp_path / "repo", dict(os.environ, **FIXED_ENV))
    changes = _write_changes(tmp_path / "f04", head, [(721, "720")],
                             {"window_start": None, "window_end": None})
    out = tmp_path / "out"
    with pytest.raises(CommandError) as exc:
        call_command("case_export", repo_dir=str(tmp_path / "repo"),
                     changes_dir=str(changes), output=str(out))
    assert "WINDOW_MISSING" in str(exc.value)
    exp = json.loads((out / "experiment.json").read_text(encoding="utf-8"))
    assert exp["failure"]["code"] == "WINDOW_MISSING"
    assert not (out / "cases.json").exists()


def test_f03_f04_window_conflict_rejected(tmp_path):
    head = _git(tmp_path / "repo", dict(os.environ, **FIXED_ENV))
    with pytest.raises(CaseExportError) as exc:
        _doc(tmp_path, head, trace_extra={"window_end": "2020-08-01T00:00:00Z"})
    assert exc.value.code == "WINDOW_CONFLICT"


def test_snapshot_window_mismatch_rejected(tmp_path, settings):
    settings.PYREPO_SNAPSHOT_DIR = tmp_path / "snapshots"
    head = _git(tmp_path / "repo", dict(os.environ, **FIXED_ENV))
    doc = _doc(tmp_path, head)
    snap = AnalysisSnapshot(
        id=uuid.uuid4(), source="REAL", repository=REPO,
        window_start=datetime(2020, 2, 1, tzinfo=timezone.utc),
        window_end=datetime(2020, 7, 1, tzinfo=timezone.utc),
        git_anchor_sha=head, collection_run_id=7, trace_run_id=12,
        change_run_id=6, manifest_sha256="a" * 64, input_key="b" * 64)
    snap.save()
    codes = [c for c, _ in validate_publish_target(snap, doc)]
    assert "WINDOW_MISMATCH" in codes


# --------------------------------------------------------------------------- #
# BUG-03 多 Issue 证据覆盖
# --------------------------------------------------------------------------- #

def test_real_regressions_826_963_721(tmp_path):
    head = _git(tmp_path / "repo", dict(os.environ, **FIXED_ENV))
    doc = _doc(tmp_path, head)
    by_pr = {c["pr_number"]: c for c in doc["cases"]}
    assert (by_pr[826]["issue_number"], by_pr[826]["evidence"]["issue_links"][0]["classification"]) == (824, "BUG_FIX")
    assert "BUG_FIX" in by_pr[826]["evidence"]["issue_links"][0]["classification"]
    assert (by_pr[963]["issue_number"], by_pr[963]["evidence"]["issue_links"][0]["classification"]) == (768, "FEATURE")
    assert (by_pr[721]["issue_number"], by_pr[721]["evidence"]["issue_links"][0]["classification"]) == (720, "BUG_FIX")
    assert by_pr[826]["evidence"]["issue_links"][0]["issue"] == 824
    assert by_pr[826]["evidence"]["issue_links"][0]["grade"] == "A"
    assert "BODY_REFERENCE" in by_pr[826]["evidence"]["evidence_type"]


def test_multiple_a_links_kept(tmp_path):
    head = _git(tmp_path / "repo", dict(os.environ, **FIXED_ENV))
    edges = [_edge(830, 900, "A", "FEATURE"), _edge(829, 900, "C", "OTHER"),
             _edge(824, 900, "A", "BUG_FIX")]
    doc = _doc(tmp_path, head, edges=edges, prs=[(900, "824 830")])
    case = doc["cases"][0]
    links = case["evidence"]["issue_links"]
    assert [l["issue"] for l in links] == [824, 830]
    assert [l["classification"] for l in links] == ["BUG_FIX", "FEATURE"]
    assert case["issue_number"] == 824
    assert case["evidence"]["issue_numbers"] == [824, 830]


def test_revoked_a_edge_excluded(tmp_path):
    head = _git(tmp_path / "repo", dict(os.environ, **FIXED_ENV))
    edges = [_edge(824, 826, "A", "BUG_FIX", revoked="yes"),
             _edge(829, 826, "C", "OTHER")]
    doc = _doc(tmp_path, head, edges=edges, prs=[(826, "824")])
    case = doc["cases"][0]
    assert case["evidence"]["issue_links"] == []
    assert case["evidence"]["issue_numbers"] == []
    assert case["issue_number"] is None
    assert case["evidence"]["evidence_type"] is None


def test_csv_row_order_does_not_change_output(tmp_path):
    head = _git(tmp_path / "repo", dict(os.environ, **FIXED_ENV))
    doc1 = _doc(tmp_path, head, edges=REAL_EDGES, tag="a_")
    doc2 = _doc(tmp_path, head, edges=list(reversed(REAL_EDGES)), tag="b_")
    assert json.dumps(doc1, ensure_ascii=False, sort_keys=True) == \
        json.dumps(doc2, ensure_ascii=False, sort_keys=True)


def test_other_repo_same_pr_rejected(tmp_path):
    head = _git(tmp_path / "repo", dict(os.environ, **FIXED_ENV))
    with pytest.raises(CaseExportError) as exc:
        _doc(tmp_path, head, trace_extra={"repository": "other/repo"})
    assert exc.value.code == "SOURCE_REPOSITORY_MISMATCH"


def test_other_repo_row_rejected(tmp_path):
    head = _git(tmp_path / "repo", dict(os.environ, **FIXED_ENV))
    edges = [dict(e, repository="other/repo") for e in REAL_EDGES]
    with pytest.raises(CaseExportError) as exc:
        _doc(tmp_path, head, edges=edges)
    assert exc.value.code == "SOURCE_REPOSITORY_MISMATCH"


def test_trace_run_mismatch_rejected(tmp_path):
    head = _git(tmp_path / "repo", dict(os.environ, **FIXED_ENV))
    with pytest.raises(CaseExportError) as exc:
        _doc(tmp_path, head, trace_extra={"trace_run": 99})
    assert exc.value.code == "SOURCE_TRACE_RUN_MISMATCH"


# --------------------------------------------------------------------------- #
# BUG-01 change_run 解析
# --------------------------------------------------------------------------- #

def _run_chain(head: str, window=True):
    repo = Repository.objects.create(slug=REPO, github_id=12345, node_id="n1")
    kw = {}
    if window:
        kw = dict(window_start=datetime(2020, 1, 1, tzinfo=timezone.utc),
                  window_end=datetime(2020, 7, 1, tzinfo=timezone.utc))
    col = CollectionRun.objects.create(repository=repo, state="SUCCESS",
                                       profile="research", **kw)
    trace = TraceRun.objects.create(collection_run=col, manifest_sha256="a" * 64,
                                    rule_version="F03/1.4",
                                    git_anchor=f"x@{head}", mode="RESEARCH",
                                    state="SUCCESS")
    return repo, col, trace


def test_old_summary_change_run_unique_db_match(tmp_path):
    head = _git(tmp_path / "repo", dict(os.environ, **FIXED_ENV))
    repo, col, trace = _run_chain(head)
    change = ChangeAnalysisRun.objects.create(
        trace_run=trace, rule_version="F04/1.1", input_digest="d" * 64,
        state="SUCCESS", tool_versions={})
    meta = {"repository": REPO, "trace_run": trace.id,
            "collection_run": col.id, "input_digest": "d" * 64,
            "rule_version": "F04/1.1"}
    cid, info = resolve_change_run(meta, REPO)
    assert cid == change.id and info["source"] == "db_unique_match"
    assert info["status"] == "OK"


def test_old_summary_change_run_ambiguous_or_missing_is_none(tmp_path):
    head = _git(tmp_path / "repo", dict(os.environ, **FIXED_ENV))
    repo, col, trace = _run_chain(head)
    ChangeAnalysisRun.objects.create(trace_run=trace, rule_version="F04/1.1",
                                     input_digest="d" * 64, state="SUCCESS")
    ChangeAnalysisRun.objects.create(trace_run=trace, rule_version="F04/9.9",
                                     input_digest="d" * 64, state="SUCCESS")
    meta = {"repository": REPO, "trace_run": trace.id,
            "collection_run": col.id, "input_digest": "d" * 64}
    cid, info = resolve_change_run(meta, REPO)
    assert cid is None and info["status"] == "UNRESOLVED"
    meta["input_digest"] = "e" * 64
    cid2, info2 = resolve_change_run(meta, REPO)
    assert cid2 is None and info2["status"] == "UNRESOLVED"


def test_unresolved_change_run_rejected_by_publish_guard(tmp_path, settings):
    settings.PYREPO_SNAPSHOT_DIR = tmp_path / "snapshots"
    head = _git(tmp_path / "repo", dict(os.environ, **FIXED_ENV))
    doc = _doc(tmp_path, head)
    doc["generated_from"]["change_run"] = None
    snap = AnalysisSnapshot(
        id=uuid.uuid4(), source="REAL", repository=REPO,
        window_start=datetime(2020, 1, 1, tzinfo=timezone.utc),
        window_end=datetime(2020, 7, 1, tzinfo=timezone.utc),
        git_anchor_sha=head, collection_run_id=7, trace_run_id=12,
        change_run_id=6, manifest_sha256="a" * 64, input_key="b" * 64)
    snap.save()
    codes = [c for c, _ in validate_publish_target(snap, doc)]
    assert "RUN_MISSING" in codes


# --------------------------------------------------------------------------- #
# FIX-04 F04 导出 → F12 导出 → 快照发布 → Gateway 读取
# --------------------------------------------------------------------------- #

def _commit(path: Path, env: dict, message: str):
    subprocess.run(["git", "-C", str(path), "add", "-A"], check=True, env=env,
                   capture_output=True)
    subprocess.run(["git", "-C", str(path), "-c", "commit.gpgsign=false",
                    "commit", "-q", "-m", message], check=True, env=env,
                   capture_output=True)
    return subprocess.run(["git", "-C", str(path), "rev-parse", "HEAD"],
                          check=True, capture_output=True, text=True).stdout.strip()


def test_closed_loop_f04_f12_publish_gateway(tmp_path, settings):
    settings.PYREPO_SNAPSHOT_DIR = tmp_path / "snapshots"
    repo_dir = tmp_path / "repo"
    env = dict(os.environ, **FIXED_ENV)
    repo_dir.mkdir()
    subprocess.run(["git", "init", "-q", str(repo_dir)], check=True, env=env,
                   capture_output=True)
    (repo_dir / "pkg").mkdir()
    (repo_dir / "pkg" / "core.py").write_text(
        "def f(x):\n    return x\n", encoding="utf-8")
    base = _commit(repo_dir, env, "base")
    (repo_dir / "pkg" / "core.py").write_text(
        "def f(x):\n    if x is None:\n        return 0\n    return x\n",
        encoding="utf-8")
    head = _commit(repo_dir, env, "fix")
    assert base != head

    repo = Repository.objects.create(slug=REPO, github_id=7001, node_id="r1")
    col = CollectionRun.objects.create(
        repository=repo, state="SUCCESS", profile="research",
        window_start=datetime(2020, 1, 1, tzinfo=timezone.utc),
        window_end=datetime(2020, 7, 1, tzinfo=timezone.utc))
    trace = TraceRun.objects.create(
        collection_run=col, manifest_sha256="a" * 64, rule_version="F03/1.4",
        git_anchor=f"{repo_dir}@{head}", mode="RESEARCH", state="SUCCESS")
    now = datetime(2020, 2, 1, tzinfo=timezone.utc)
    issue = IssueSnapshot.objects.create(
        run=col, repository=repo, number=720, is_pull_request=False,
        title="bug", created_at=now, collected_at=now, payload_hash="c" * 64)
    pr = PullRequestSnapshot.objects.create(
        run=col, repository=repo, number=721, state="closed", merged_at=now,
        created_at=now, collected_at=now, payload_hash="b" * 64,
        observed_base_sha=base, observed_head_sha=head)
    Landing.objects.create(
        run=trace, pr_snapshot=pr, base_sha=base, head_sha=head,
        merge_strategy="SQUASH", verification_method="merge_commit_sha",
        scope_status="CONFIRMED", landed_commits=[head])
    IssuePREdge.objects.create(
        run=trace, issue_snapshot=issue, pr_snapshot=pr, grade="A",
        classification="BUG_FIX", reason="合成真实闭环", revoked=False)

    f04_dir = tmp_path / "f04"
    call_command("analyze_changes", trace_run=trace.pk, output=str(f04_dir))
    change = ChangeAnalysisRun.objects.get(trace_run=trace)
    summary = json.loads((f04_dir / "summary.json").read_text(encoding="utf-8"))
    assert summary["change_run"] == change.pk
    assert summary["window_start"] == "2020-01-01T00:00:00Z"
    assert summary["window_end"] == "2020-07-01T00:00:00Z"

    trace_dir = tmp_path / "trace"
    trace_dir.mkdir()
    (trace_dir / "summary.json").write_text(json.dumps({
        "schema": "F03-summary-1", "collection_run": col.id,
        "repository": REPO, "trace_run": trace.id,
        "rule_version": "F03/1.4", "mode": "RESEARCH",
        "git_anchor_sha": head,
        "window_start": "2020-01-01T00:00:00Z",
        "window_end": "2020-07-01T00:00:00Z",
    }), encoding="utf-8")
    _write_csv(trace_dir / "edges.csv", EDGE_COLS, [{
        "issue": 720, "pr": 721, "grade": "A", "classification": "BUG_FIX",
        "revoked": "no", "evidence_types": "BODY_REFERENCE,CLOSER_PR",
        "evidence_count": 2, "reason": "", "conflict_reason": ""}])
    _write_csv(trace_dir / "landings.csv", LAND_COLS, [{
        "pr": 721, "merge_strategy": "SQUASH",
        "verification_method": "merge_commit_sha"}])

    snap = AnalysisSnapshot(
        id=uuid.uuid4(), source="REAL", repository=REPO,
        window_start=col.window_start, window_end=col.window_end,
        git_anchor_sha=head, collection_run_id=col.id,
        trace_run_id=trace.id, change_run_id=change.pk,
        manifest_sha256="a" * 64, input_key="b" * 64)
    snap.save()

    out = tmp_path / "cases"
    call_command("case_export", repo_dir=str(repo_dir),
                 changes_dir=str(f04_dir), trace_dir=str(trace_dir),
                 output=str(out), publish_snapshot=str(snap.id))
    doc = json.loads((out / "cases.json").read_text(encoding="utf-8"))
    assert doc["generated_from"] == {
        "snapshot_id": None, "change_run": change.pk,
        "trace_run": trace.id, "collection_run": col.id}
    assert doc["window"] == WINDOW_2020H1
    assert doc["cases"][0]["issue_number"] == 720
    exp = json.loads((out / "experiment.json").read_text(encoding="utf-8"))
    assert exp["publish"]["published"] is True
    assert exp["source_resolution"]["change_run"]["source"] == "summary"
    assert exp["source_resolution"]["window"]["source"] == "f04_summary"

    gw = gateway_mod.get_gateway()
    listed = gw.list_cases(str(snap.id))
    assert listed["total"] == 1
    assert listed["items"][0]["pr_number"] == 721
    assert listed["items"][0]["issue_number"] == 720
    detail = gw.get_case(str(snap.id), "721")
    assert detail["case"]["evidence"]["issue_links"][0]["issue"] == 720
    assert detail["case"]["evidence"]["issue_links"][0]["grade"] == "A"