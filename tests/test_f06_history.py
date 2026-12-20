"""F06 历史服务测试（analysis.services.history）。

在 tmp_path 下用 git 命令创建真实临时仓库，直接构造 ORM 快照；
不依赖开发库原数据、var/ 或外网。
"""
from __future__ import annotations

import csv
import io
import os
import subprocess
import uuid
from datetime import datetime, timezone
from pathlib import Path

import pytest
from django.test import override_settings

from analysis.models import AnalysisSnapshot
from analysis.services import history as history_service
from analysis.services.contracts import GatewayError
from analysis.services.readers import read_csv

UTC = timezone.utc

pytestmark = pytest.mark.django_db


def git(repo: Path, *args: str, env: dict | None = None) -> subprocess.CompletedProcess:
    environment = dict(os.environ)
    if env:
        environment.update(env)
    return subprocess.run(
        ["git", "-C", str(repo), *args], check=True, capture_output=True,
        text=True, env=environment)


def init_repo(tmp_path: Path, name: str = "repo") -> Path:
    repo = tmp_path / name
    repo.mkdir(parents=True, exist_ok=True)
    subprocess.run(["git", "init", "-b", "main", str(repo)], check=True,
                    capture_output=True, text=True)
    git(repo, "config", "user.email", "test@example.com")
    git(repo, "config", "user.name", "Test")
    return repo


def add_commit(repo: Path, path: str | None, content: str | None, message: str,
               when: str, *, allow_empty: bool = False) -> str:
    if content is not None and path is not None:
        target = repo / path
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(content, encoding="utf-8")
        git(repo, "add", path)
    args = ["commit", "-m", message]
    if allow_empty:
        args.append("--allow-empty")
    git(repo, *args, env={"GIT_AUTHOR_DATE": when, "GIT_COMMITTER_DATE": when})
    return git(repo, "rev-parse", "HEAD").stdout.strip()


def _make_snapshot(repo: Path, anchor: str, *, source: str = "REAL",
                   repository: str = "tmp/demo") -> AnalysisSnapshot:
    return AnalysisSnapshot.objects.create(
        source=source, repository=repository,
        window_start=datetime(2020, 1, 1, tzinfo=UTC),
        window_end=datetime(2020, 4, 1, tzinfo=UTC),
        git_anchor_sha=anchor, git_path=str(repo),
        manifest_sha256="0" * 64, input_key=uuid.uuid4().hex,
        versions={"f03": "F03/1.4", "f04": "F04/1.1", "f05": "F05/1.2",
                  "file_category": "file-category-1"})


@pytest.fixture
def snapshot_root(tmp_path, settings):
    settings.PYREPO_SNAPSHOT_DIR = str(tmp_path / "snapshots")
    return tmp_path / "snapshots"


def _build_window_repo(tmp_path: Path) -> Path:
    repo = init_repo(tmp_path)
    add_commit(repo, "old-outside.py", "x\n", "outside", "2019-12-28T10:00:00Z")
    add_commit(repo, "a.py", "line1\nline2\n", "jan", "2020-01-05T10:00:00Z")
    add_commit(repo, "a.py", "line1\nline2\nline3\n", "feb-a",
               "2020-02-10T10:00:00Z")
    add_commit(repo, "b.py", "bb\n", "feb-b", "2020-02-11T10:00:00Z")
    (repo / "logo.png").write_bytes(b"\x00\x01\x02")
    git(repo, "add", "logo.png")
    add_commit(repo, None, None, "mar-binary", "2020-03-08T10:00:00Z",
               allow_empty=True)
    return repo


def test_generate_history_complete(snapshot_root, tmp_path):
    repo = _build_window_repo(tmp_path)
    anchor = git(repo, "rev-parse", "HEAD").stdout.strip()
    snap = _make_snapshot(repo, anchor)

    result = history_service.generate_history(str(snap.id))
    history = result["history"]
    totals = history["totals"]

    assert totals["commits"] == 4
    assert totals["merges"] == 0
    assert totals["months"] == 3
    assert totals["paths"] == 3
    assert totals["touches"] == 4
    assert totals["added"] == 4
    assert totals["deleted"] == 0
    assert totals["text_churn"] == 4
    assert totals["binary_touches"] == 1
    assert totals["binary_files_not_counted"] == 1

    # 月度补零由 months.csv 产物校验
    from analysis.services import storage
    months_art = storage.latest_artifact(snap.id, "history_months")
    months_rows = __import__("analysis.services.readers", fromlist=["read_csv"])\
        .read_csv(storage.artifact_path(months_art))
    assert [r["month"] for r in months_rows] == ["2020-01", "2020-02", "2020-03"]
    assert [r["commits"] for r in months_rows] == ["1", "2", "1"]

    bug = history["metrics"]["bugs_per_100_landings"]
    assert bug["available"] is False and bug["reason"] == "F05_UNAVAILABLE"

    # 独立 git 复核：窗口内第一父提交数
    independent = subprocess.run(
        ["git", "-C", str(repo), "rev-list", "--first-parent", "--timestamp", anchor],
        capture_output=True, text=True, check=True)
    window_commits = 0
    for line in independent.stdout.splitlines():
        ts = int(line.split()[0])
        dt = datetime.fromtimestamp(ts, UTC)
        if datetime(2020, 1, 1, tzinfo=UTC) <= dt < datetime(2020, 4, 1, tzinfo=UTC):
            window_commits += 1
    assert window_commits == totals["commits"]


def test_reuse_identical_input_no_new_revision(snapshot_root, tmp_path):
    repo = _build_window_repo(tmp_path)
    anchor = git(repo, "rev-parse", "HEAD").stdout.strip()
    snap = _make_snapshot(repo, anchor)

    first = history_service.generate_history(str(snap.id))
    second = history_service.generate_history(str(snap.id))
    assert first["revision"] == second["revision"] == 1
    assert second["reused"] is True

    from analysis.models import Artifact
    assert Artifact.objects.filter(snapshot=snap, kind="history_summary").count() == 1


def test_head_moved_after_anchor_unchanged(snapshot_root, tmp_path):
    repo = _build_window_repo(tmp_path)
    anchor = git(repo, "rev-parse", "HEAD").stdout.strip()
    snap = _make_snapshot(repo, anchor)
    first = history_service.generate_history(str(snap.id))

    # 锚点之后 HEAD 继续前进（模拟新合并），旧锚点结果不应受影响
    add_commit(repo, "c.py", "late\n", "after-anchor",
               "2020-03-20T10:00:00Z")
    second = history_service.generate_history(str(snap.id))
    assert second["reused"] is True
    assert second["history"]["totals"]["commits"] == first["history"]["totals"]["commits"]


def test_missing_git_path_raises(snapshot_root, tmp_path):
    repo = _build_window_repo(tmp_path)
    anchor = git(repo, "rev-parse", "HEAD").stdout.strip()
    snap = AnalysisSnapshot.objects.create(
        source="REAL", repository="tmp/demo-missing",
        window_start=datetime(2020, 1, 1, tzinfo=UTC),
        window_end=datetime(2020, 4, 1, tzinfo=UTC),
        git_anchor_sha=anchor, git_path="",
        manifest_sha256="0" * 64, input_key=uuid.uuid4().hex)
    with pytest.raises(GatewayError) as exc:
        history_service.generate_history(str(snap.id))
    assert exc.value.code == "HISTORY_MISSING"


def test_shallow_repo_raises(snapshot_root, tmp_path):
    source = init_repo(tmp_path, "source")
    add_commit(source, "a.py", "x\n", "c1", "2020-01-05T10:00:00Z")
    add_commit(source, "a.py", "y\n", "c2", "2020-01-06T10:00:00Z")
    shallow = tmp_path / "shallow"
    git(tmp_path, "clone", "--depth", "1", f"file://{source}", str(shallow))
    anchor = git(shallow, "rev-parse", "HEAD").stdout.strip()
    snap = AnalysisSnapshot.objects.create(
        source="REAL", repository="tmp/demo-shallow",
        window_start=datetime(2020, 1, 1, tzinfo=UTC),
        window_end=datetime(2020, 4, 1, tzinfo=UTC),
        git_anchor_sha=anchor, git_path=str(shallow),
        manifest_sha256="0" * 64, input_key=uuid.uuid4().hex)
    with pytest.raises(GatewayError) as exc:
        history_service.generate_history(str(snap.id))
    assert exc.value.code == "HISTORY_INCOMPLETE"


def test_published_files_match_spec(snapshot_root, tmp_path):
    repo = _build_window_repo(tmp_path)
    anchor = git(repo, "rev-parse", "HEAD").stdout.strip()
    snap = _make_snapshot(repo, anchor)
    history_service.generate_history(str(snap.id))

    from analysis.services import storage
    for kind in ("history_summary", "history_commits", "history_touches",
                 "history_months", "history_hotspots"):
        art = storage.latest_artifact(snap.id, kind)
        assert art is not None
        assert storage.artifact_path(art).exists()

    commits_art = storage.latest_artifact(snap.id, "history_commits")
    commits_rows = __import__("analysis.services.readers", fromlist=["read_csv"])\
        .read_csv(storage.artifact_path(commits_art))
    assert set(commits_rows[0].keys()) == {
        "sha", "first_parent", "committed_at_utc", "month", "is_merge", "strict_bug"}
    assert all(r["strict_bug"] == "no" for r in commits_rows)


def test_zero_commit_window_zero_filled(snapshot_root, tmp_path):
    repo = init_repo(tmp_path)
    add_commit(repo, "a.py", "x\n", "outside", "2019-12-01T10:00:00Z")
    anchor = git(repo, "rev-parse", "HEAD").stdout.strip()
    snap = _make_snapshot(repo, anchor)
    result = history_service.generate_history(str(snap.id))
    history = result["history"]
    assert history["totals"]["commits"] == 0
    from analysis.services import storage
    months_art = storage.latest_artifact(snap.id, "history_months")
    months_rows = __import__("analysis.services.readers", fromlist=["read_csv"])\
        .read_csv(storage.artifact_path(months_art))
    assert [r["commits"] for r in months_rows] == ["0", "0", "0"]
    assert history["metrics"]["bugs_per_100_landings"]["available"] is False


# --- FIX-02 严格标签 Bug 指标回归 -------------------------------------------

PR_SAMPLE_COLUMNS = ["pr", "classification", "classification_source",
                     "exclusion_reason"]
EDGE_COLUMNS = ["pr", "grade", "classification", "revoked"]
LANDING_COLUMNS = ["pr", "scope_status", "landed_commits"]


def _write_csv_rows(path: Path, rows: list, columns: list) -> None:
    buffer = io.StringIO()
    writer = csv.DictWriter(buffer, fieldnames=columns, lineterminator="\n")
    writer.writeheader()
    for row in rows:
        writer.writerow({col: row.get(col, "") for col in columns})
    path.write_text(buffer.getvalue(), encoding="utf-8", newline="")


def _seed_trace_research(snap, *, pr_rows, edge_rows, landing_rows,
                          pr_columns=PR_SAMPLE_COLUMNS):
    """把合成的 trace edges/landings 与 F05 pr_samples 产物登记到快照副本。"""
    from analysis.services import storage
    staging = storage.new_staging_dir(snap.id)
    try:
        (staging / "summary.json").write_text("{}", encoding="utf-8")
        specs_research = [
            {"name": "summary.json", "kind": "research_summary",
             "schema": "csv", "content_type": "application/json"}]
        if pr_rows is not None:
            _write_csv_rows(staging / "pr_samples.csv", pr_rows, pr_columns)
            specs_research.append(
                {"name": "pr_samples.csv", "kind": "research_pr_samples",
                 "schema": "csv", "content_type": "text/csv"})
        _write_csv_rows(staging / "edges.csv", edge_rows, EDGE_COLUMNS)
        _write_csv_rows(staging / "landings.csv", landing_rows,
                         LANDING_COLUMNS)
        storage.publish_section(snap.id, "research", 1, staging, specs_research)
        storage.publish_section(snap.id, "trace", 1, staging, [
            {"name": "edges.csv", "kind": "trace_edges", "schema": "csv",
             "content_type": "text/csv"},
            {"name": "landings.csv", "kind": "trace_landings", "schema": "csv",
             "content_type": "text/csv"},
        ])
    finally:
        storage.discard_staging(staging)


def _window_shas(repo: Path) -> list:
    anchor = git(repo, "rev-parse", "HEAD").stdout.strip()
    return git(repo, "rev-list", "--first-parent", "--reverse", anchor)\
        .stdout.split()


def test_keyword_fallback_excluded_from_main_metric(snapshot_root, tmp_path):
    """(a) 关键词回退 BUG_FIX（A 级、CONFIRMED、窗口内）不计入主分子。"""
    repo = _build_window_repo(tmp_path)
    shas = _window_shas(repo)
    snap = _make_snapshot(repo, git(repo, "rev-parse", "HEAD").stdout.strip())
    _seed_trace_research(
        snap,
        pr_rows=[{"pr": "100", "classification": "BUG_FIX",
                  "classification_source": "LABEL", "exclusion_reason": ""}],
        edge_rows=[
            {"pr": "100", "grade": "A", "classification": "BUG_FIX",
             "revoked": "no"},
            {"pr": "200", "grade": "A", "classification": "BUG_FIX",
             "revoked": "no"}],
        landing_rows=[
            {"pr": "100", "scope_status": "CONFIRMED", "landed_commits": shas[1]},
            {"pr": "200", "scope_status": "CONFIRMED", "landed_commits": shas[2]}])

    result = history_service.generate_history(str(snap.id))
    bug = result["history"]["metrics"]["bugs_per_100_landings"]
    diag = result["history"]["metrics"][
        "bugs_per_100_landings_keyword_fallback_diagnostic"]

    assert bug["available"] is True and bug["reason"] == "OK"
    assert bug["numerator"] == 1 and bug["denominator"] == 4
    assert bug["strict_bug_prs"] == [100]
    # 诊断块为 edges 合格 BUG_FIX 全集（严格 + 关键词回退）
    assert diag["available"] is True
    assert diag["numerator"] == 2 and diag["qualified_bug_prs"] == [100, 200]
    assert diag["note"] != bug["note"]


def test_strict_label_bug_landed_in_window_counted(snapshot_root, tmp_path):
    """(b) 严格 LABEL BUG_FIX + A + CONFIRMED + 窗口内 → 计入分子。"""
    repo = _build_window_repo(tmp_path)
    shas = _window_shas(repo)
    snap = _make_snapshot(repo, git(repo, "rev-parse", "HEAD").stdout.strip())
    _seed_trace_research(
        snap,
        pr_rows=[{"pr": "100", "classification": "BUG_FIX",
                  "classification_source": "LABEL", "exclusion_reason": ""}],
        edge_rows=[{"pr": "100", "grade": "A", "classification": "BUG_FIX",
                    "revoked": "no"}],
        landing_rows=[
            {"pr": "100", "scope_status": "CONFIRMED",
             "landed_commits": shas[1]}])

    result = history_service.generate_history(str(snap.id))
    bug = result["history"]["metrics"]["bugs_per_100_landings"]
    assert bug["available"] is True
    assert bug["numerator"] == 1 and bug["denominator"] == 4
    assert bug["value"] == round(100.0 / 4, 2)
    assert bug["strict_bug_prs"] == [100]


def test_outside_window_sha_not_counted(snapshot_root, tmp_path):
    """(c) 落地 SHA 在窗口外 → 不计入分子。"""
    repo = _build_window_repo(tmp_path)
    shas = _window_shas(repo)
    snap = _make_snapshot(repo, git(repo, "rev-parse", "HEAD").stdout.strip())
    _seed_trace_research(
        snap,
        pr_rows=[{"pr": "100", "classification": "BUG_FIX",
                  "classification_source": "LABEL", "exclusion_reason": ""}],
        edge_rows=[{"pr": "100", "grade": "A", "classification": "BUG_FIX",
                    "revoked": "no"}],
        landing_rows=[
            {"pr": "100", "scope_status": "CONFIRMED",
             "landed_commits": shas[0]}])  # 2019-12-28，窗口外

    result = history_service.generate_history(str(snap.id))
    bug = result["history"]["metrics"]["bugs_per_100_landings"]
    assert bug["available"] is True
    assert bug["numerator"] == 0 and bug["value"] == 0.0
    assert bug["strict_bug_prs"] == [100]


def test_two_strict_prs_same_sha_dedup(snapshot_root, tmp_path):
    """(d) 两个严格 PR 指向同一落地 SHA → 分子去重为 1。"""
    repo = _build_window_repo(tmp_path)
    shas = _window_shas(repo)
    snap = _make_snapshot(repo, git(repo, "rev-parse", "HEAD").stdout.strip())
    _seed_trace_research(
        snap,
        pr_rows=[
            {"pr": "100", "classification": "BUG_FIX",
             "classification_source": "LABEL", "exclusion_reason": ""},
            {"pr": "101", "classification": "BUG_FIX",
             "classification_source": "LABEL", "exclusion_reason": ""}],
        edge_rows=[
            {"pr": "100", "grade": "A", "classification": "BUG_FIX",
             "revoked": "no"},
            {"pr": "101", "grade": "A", "classification": "BUG_FIX",
             "revoked": "no"}],
        landing_rows=[
            {"pr": "100", "scope_status": "CONFIRMED", "landed_commits": shas[1]},
            {"pr": "101", "scope_status": "CONFIRMED", "landed_commits": shas[1]}])

    result = history_service.generate_history(str(snap.id))
    bug = result["history"]["metrics"]["bugs_per_100_landings"]
    assert bug["available"] is True
    assert bug["numerator"] == 1
    assert bug["strict_bug_prs"] == [100, 101]


def test_missing_source_column_metric_unavailable(snapshot_root, tmp_path):
    """(e) pr_samples 缺 classification_source 列 → 主指标不可用，禁止回退关键词。"""
    repo = _build_window_repo(tmp_path)
    shas = _window_shas(repo)
    snap = _make_snapshot(repo, git(repo, "rev-parse", "HEAD").stdout.strip())
    # 表头故意去掉 classification_source 列
    _seed_trace_research(
        snap,
        pr_rows=[{"pr": "100", "classification": "BUG_FIX",
                  "exclusion_reason": ""}],
        pr_columns=["pr", "classification", "exclusion_reason"],
        edge_rows=[{"pr": "100", "grade": "A", "classification": "BUG_FIX",
                    "revoked": "no"}],
        landing_rows=[
            {"pr": "100", "scope_status": "CONFIRMED", "landed_commits": shas[1]}])

    result = history_service.generate_history(str(snap.id))
    bug = result["history"]["metrics"]["bugs_per_100_landings"]
    diag = result["history"]["metrics"][
        "bugs_per_100_landings_keyword_fallback_diagnostic"]
    assert bug["available"] is False
    assert bug["reason"] == "STRICT_SOURCE_UNAVAILABLE"
    assert bug["numerator"] is None and bug["value"] is None
    assert diag["available"] is False
    assert diag["reason"] == "STRICT_SOURCE_UNAVAILABLE"
    assert diag["qualified_bug_prs"] == []


def test_no_research_block_f05_unavailable(snapshot_root, tmp_path):
    """(f) 缺 research 区块 → F05_UNAVAILABLE（不记 0、不回退口径）。"""
    repo = _build_window_repo(tmp_path)
    snap = _make_snapshot(repo, git(repo, "rev-parse", "HEAD").stdout.strip())
    result = history_service.generate_history(str(snap.id))
    bug = result["history"]["metrics"]["bugs_per_100_landings"]
    assert bug["available"] is False
    assert bug["reason"] == "F05_UNAVAILABLE"
    assert bug["value"] is None and bug["numerator"] is None

