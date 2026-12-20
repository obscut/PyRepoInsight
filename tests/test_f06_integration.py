"""F06 端到端集成测试：管理命令 history / compare_snapshots。

覆盖 CLI 参数、产物落盘、复用幂等与 comparison 区块登记；仅依赖 tmp_path 与夹具。
"""
from __future__ import annotations

import io
import json
import os
import subprocess
import uuid
from datetime import datetime, timezone
from pathlib import Path

import pytest
from django.core.management import call_command

from analysis.models import AnalysisSnapshot, Artifact
from analysis.services import snapshots as snapshot_service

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
               when: str) -> str:
    if content is not None and path is not None:
        target = repo / path
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(content, encoding="utf-8")
        git(repo, "add", path)
    git(repo, "commit", "-m", message,
        env={"GIT_AUTHOR_DATE": when, "GIT_COMMITTER_DATE": when})
    return git(repo, "rev-parse", "HEAD").stdout.strip()


@pytest.fixture
def snapshot_root(tmp_path, settings):
    settings.PYREPO_SNAPSHOT_DIR = str(tmp_path / "snapshots")


def test_history_command_publishes_and_reuses(snapshot_root, tmp_path):
    repo = init_repo(tmp_path)
    add_commit(repo, "a.py", "line1\n", "jan", "2020-01-05T10:00:00Z")
    add_commit(repo, "b.py", "bb\n", "feb", "2020-02-10T10:00:00Z")
    anchor = git(repo, "rev-parse", "HEAD").stdout.strip()
    snap = AnalysisSnapshot.objects.create(
        source="REAL", repository="tmp/demo-cli",
        window_start=datetime(2020, 1, 1, tzinfo=UTC),
        window_end=datetime(2020, 4, 1, tzinfo=UTC),
        git_anchor_sha=anchor, git_path=str(repo),
        manifest_sha256="0" * 64, input_key=uuid.uuid4().hex)

    out = io.StringIO()
    call_command("history", "--snapshot", str(snap.id), stdout=out)
    assert "revision: 1" in out.getvalue()
    assert "reused: false" in out.getvalue()

    out2 = io.StringIO()
    call_command("history", "--snapshot", str(snap.id), stdout=out2)
    assert "reused: true" in out2.getvalue()
    assert Artifact.objects.filter(snapshot=snap, kind="history_summary").count() == 1


def test_compare_command_json_output(snapshot_root, settings, tmp_path):
    settings.PYREPO_SNAPSHOT_DIR = str(tmp_path / "snapshots")
    normal, _ = snapshot_service.register_from_fixture("normal")
    peer, _ = snapshot_service.register_from_fixture("normal-peer")

    out_dir = tmp_path / "compare_out"
    call_command("compare_snapshots", "--snapshots", str(normal.id), str(peer.id),
                 "--format", "json", "--output", str(out_dir))
    result = json.loads((out_dir / "comparison.json").read_text(encoding="utf-8"))
    assert len(result["rows"]) == 2
    commits = [r["metrics"]["commits"]["value"] for r in result["rows"]]
    assert commits == [4, 2]
    bugs = [r["metrics"]["bugs_per_100_landings"]["value"] for r in result["rows"]]
    assert bugs == [50.0, 50.0]


def test_compare_command_persists_comparison_artifact(snapshot_root, settings, tmp_path):
    settings.PYREPO_SNAPSHOT_DIR = str(tmp_path / "snapshots")
    normal, _ = snapshot_service.register_from_fixture("normal")
    peer, _ = snapshot_service.register_from_fixture("normal-peer")

    call_command("compare_snapshots", "--snapshots", str(normal.id), str(peer.id),
                 "--format", "csv", "--output", str(tmp_path / "csv_out"),
                 "--persist")
    kinds = list(Artifact.objects.filter(snapshot=normal).values_list("kind", flat=True))
    assert "comparison_summary" in kinds
    assert "comparison_rows" in kinds


def test_compare_command_table_to_stdout(snapshot_root, settings, tmp_path):
    settings.PYREPO_SNAPSHOT_DIR = str(tmp_path / "snapshots")
    normal, _ = snapshot_service.register_from_fixture("normal")
    peer, _ = snapshot_service.register_from_fixture("normal-peer")
    out = io.StringIO()
    call_command("compare_snapshots", "--snapshots", str(normal.id), str(peer.id),
                 "--format", "table", stdout=out)
    text = out.getvalue()
    assert "fixture/alpha" in text and "fixture/beta" in text
