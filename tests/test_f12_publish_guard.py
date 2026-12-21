"""P0-02 案例发布跨快照一致性守卫回归测试。

发布前对照目标快照校验：repository / git_anchor_sha / window /
collection_run / trace_run / change_run / origin / schema / 暂存状态 /
重复发布。使用 Django 测试库与临时快照目录，不写主目录真实库或既有快照。

覆盖：跨仓、跨窗口、跨锚点、跨运行（collection/trace/change 各一例）、
缺失来源运行、FIXTURE 冒充真实数据、schema 非法、重复发布、成功发布路径，
以及显式 --publish-snapshot 拒绝时命令以 CommandError 结束并留痕。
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
    Command,
    validate_publish_target,
)
from analysis.models import AnalysisSnapshot, Artifact
from analysis.services import snapshots as snapshot_service
from analysis.services import contracts as C

FIXED_ENV = {
    "GIT_AUTHOR_NAME": "tester",
    "GIT_AUTHOR_EMAIL": "t@example.com",
    "GIT_COMMITTER_NAME": "tester",
    "GIT_COMMITTER_EMAIL": "t@example.com",
    "GIT_AUTHOR_DATE": "2020-01-01T00:00:00Z",
    "GIT_COMMITTER_DATE": "2020-01-01T00:00:00Z",
}

REAL_REPO = "demo/real"
SNAP_ANCHOR = "2" * 40
RUN_IDS = {"collection_run": 10, "trace_run": 11, "change_run": 12}


@pytest.fixture
def snapshot_dir(tmp_path, settings):
    root = tmp_path / "snapshots"
    settings.PYREPO_SNAPSHOT_DIR = root
    return root


@pytest.fixture
def registered_fixture(snapshot_dir, db):
    snap, _ = snapshot_service.register_from_fixture("normal")
    return snap


def _make_real_snapshot(snapshot_dir) -> AnalysisSnapshot:
    snap = AnalysisSnapshot(
        id=uuid.uuid4(), source="REAL", repository=REAL_REPO,
        window_start=datetime(2020, 1, 1, tzinfo=timezone.utc),
        window_end=datetime(2020, 4, 1, tzinfo=timezone.utc),
        git_anchor_sha=SNAP_ANCHOR,
        collection_run_id=RUN_IDS["collection_run"],
        trace_run_id=RUN_IDS["trace_run"],
        change_run_id=RUN_IDS["change_run"],
        manifest_sha256="a" * 64, input_key="b" * 64,
    )
    snap.save()
    return snap


@pytest.fixture
def real_snapshot(snapshot_dir, db):
    return _make_real_snapshot(snapshot_dir)


def _real_doc() -> dict:
    return {
        "schema": C.CASES_SCHEMA,
        "repo": REAL_REPO,
        "origin": "REAL",
        "anchor_sha": SNAP_ANCHOR,
        "window": {"start": "2020-01-01T00:00:00Z",
                   "end": "2020-04-01T00:00:00Z"},
        "generated_from": dict(RUN_IDS),
        "cases": [{"case_id": "758", "files": [],
                   "summary": {"missing": []}}],
    }


def _issue_codes(snap, doc) -> list:
    return [code for code, _ in validate_publish_target(snap, doc)]


def _first_code(snap, doc) -> str:
    return validate_publish_target(snap, doc)[0][0]


# --------------------------------------------------------------------------- #
# 来源 / schema
# --------------------------------------------------------------------------- #
def test_guard_rejects_fixture_origin(real_snapshot):
    doc = _real_doc()
    doc["origin"] = "FIXTURE"
    assert _first_code(real_snapshot, doc) == "INVALID_ORIGIN"


def test_guard_rejects_origin_mismatch(registered_fixture):
    doc = _real_doc()  # 快照 source 仍为 FIXTURE
    assert _first_code(registered_fixture, doc) == "ORIGIN_MISMATCH"


def test_guard_rejects_bad_schema(real_snapshot):
    doc = _real_doc()
    doc["schema"] = "F12-cases-0"
    assert _first_code(real_snapshot, doc) == "INVALID_SCHEMA"


# --------------------------------------------------------------------------- #
# 跨仓 / 跨锚点 / 跨窗口
# --------------------------------------------------------------------------- #
def test_guard_rejects_cross_repo(real_snapshot):
    doc = _real_doc()
    doc["repo"] = "fixture/other"
    assert _first_code(real_snapshot, doc) == "REPOSITORY_MISMATCH"


def test_guard_rejects_cross_anchor(real_snapshot):
    doc = _real_doc()
    doc["anchor_sha"] = "3" * 40
    assert _first_code(real_snapshot, doc) == "ANCHOR_MISMATCH"


def test_guard_rejects_cross_window(real_snapshot):
    doc = _real_doc()
    doc["window"]["end"] = "2020-05-01T00:00:00Z"
    assert _first_code(real_snapshot, doc) == "WINDOW_MISMATCH"


# --------------------------------------------------------------------------- #
# 跨运行：collection / trace / change 各一例；缺失运行拒绝
# --------------------------------------------------------------------------- #
@pytest.mark.parametrize("run_key", ["collection_run", "trace_run", "change_run"])
def test_guard_rejects_cross_run(real_snapshot, run_key):
    doc = _real_doc()
    doc["generated_from"][run_key] = 999
    assert _first_code(real_snapshot, doc) == "RUN_MISMATCH"


@pytest.mark.parametrize("run_key", ["collection_run", "trace_run", "change_run"])
def test_guard_rejects_missing_run(real_snapshot, run_key):
    doc = _real_doc()
    doc["generated_from"][run_key] = None
    assert _first_code(real_snapshot, doc) == "RUN_MISSING"


def test_success_path_publishes_cases_section(snapshot_dir, db, tmp_path):
    snap = _make_real_snapshot(snapshot_dir)
    doc = _real_doc()
    assert validate_publish_target(snap, doc) == []

    out_dir = tmp_path / "out"
    out_dir.mkdir()
    (out_dir / "cases.json").write_text(
        json.dumps(doc, ensure_ascii=False), encoding="utf-8")

    cmd = Command()
    published, code, message = cmd._publish(str(snap.id), out_dir, doc)
    assert published is True, message
    assert code == ""
    art = Artifact.objects.get(snapshot=snap, kind="cases_summary")
    assert art.section == "cases" and art.schema == C.CASES_SCHEMA
    assert art.visibility == "PUBLIC"


def test_duplicate_publication_rejected(snapshot_dir, db, tmp_path):
    snap = _make_real_snapshot(snapshot_dir)
    doc = _real_doc()
    out_dir = tmp_path / "out"
    out_dir.mkdir()
    (out_dir / "cases.json").write_text(
        json.dumps(doc, ensure_ascii=False), encoding="utf-8")

    cmd = Command()
    first, _, _ = cmd._publish(str(snap.id), out_dir, doc)
    assert first is True
    second, code, message = cmd._publish(str(snap.id), out_dir, doc)
    assert second is False
    assert code == "DUPLICATE_SECTION"
    assert "已存在 cases 区块" in message


# --------------------------------------------------------------------------- #
# 显式 --publish-snapshot 拒绝 → CommandError 非零退出，experiment.json 留痕
# --------------------------------------------------------------------------- #
def _git_scenario(tmp_path: Path):
    repo = tmp_path / "repo"
    repo.mkdir(parents=True, exist_ok=True)
    env = dict(os.environ)
    env.update(FIXED_ENV)
    subprocess.run(["git", "init", "-q", str(repo)], check=True,
                   env=env, capture_output=True)
    (repo / "httpx").mkdir()
    (repo / "httpx" / "a.py").write_text(
        "def f(x):\n    return x\n", encoding="utf-8")
    subprocess.run(["git", "-C", str(repo), "add", "-A"], check=True,
                   env=env, capture_output=True)
    subprocess.run(
        ["git", "-C", str(repo), "-c", "commit.gpgsign=false", "commit",
         "-m", "head"], check=True, env=env, capture_output=True)
    head = subprocess.run(
        ["git", "-C", str(repo), "rev-parse", "HEAD"], check=True,
        capture_output=True, text=True).stdout.strip()
    return repo, head


def test_publish_rejection_fails_command_and_records(tmp_path, snapshot_dir, db):
    snap = _make_real_snapshot(snapshot_dir)
    repo, head = _git_scenario(tmp_path)

    changes_dir = tmp_path / "f04"
    changes_dir.mkdir()
    summary = {"repository": REAL_REPO, "git_anchor_sha": head,
               "window_start": "2020-01-01T00:00:00Z",
               "window_end": "2020-04-01T00:00:00Z", **RUN_IDS}
    (changes_dir / "summary.json").write_text(
        json.dumps(summary), encoding="utf-8")
    cs_cols = ["pr", "issue_numbers", "base_sha", "head_sha",
               "merge_strategy", "landed_commits", "production_churn"]
    with (changes_dir / "changesets.csv").open("w", encoding="utf-8",
                                               newline="") as fh:
        w = csv.DictWriter(fh, fieldnames=cs_cols)
        w.writeheader()
        w.writerow({"pr": 758, "issue_numbers": "756", "base_sha": head,
                    "head_sha": head, "merge_strategy": "SQUASH",
                    "landed_commits": head, "production_churn": 0})
    with (changes_dir / "files.csv").open("w", encoding="utf-8",
                                          newline="") as fh:
        fh.write("pr,path,old_path,change_type,file_category,before_sha,"
                 "after_sha,added_lines,deleted_lines,analysis_status\n")

    out_dir = tmp_path / "out"
    with pytest.raises(CommandError) as exc:
        call_command("case_export", repo_dir=str(repo),
                     changes_dir=str(changes_dir), output=str(out_dir),
                     publish_snapshot=str(snap.id))
    # 文档锚点为本地 head，快照锚点为 2*40 → 跨锚点拒绝
    assert "ANCHOR_MISMATCH" in str(exc.value)
    experiment = json.loads((out_dir / "experiment.json").read_text("utf-8"))
    assert experiment["publish"]["attempted"] is True
    assert experiment["publish"]["published"] is False
    assert experiment["publish"]["reason"] == "ANCHOR_MISMATCH"
