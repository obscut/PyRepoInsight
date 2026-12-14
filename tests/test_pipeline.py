import json
import subprocess

import pytest
from django.core.management import call_command
from django.core.management.base import CommandError
from django.db import connection

from analysis.models import AnalysisRun
from core.traceability import classify
from core.git_reader import inspect
from demo import build


@pytest.mark.parametrize("body", ["see #1", "Closes #10", "Fixes elsewhere/project#1", "does not fix #1"])
def test_weak(body):
    sha = "a" * 40
    row = dict(sha=sha, pr_commits=[sha], merged=True, issue=1, pr=2, labels=["bug"], body=body)
    assert classify(row) == ("C", "other")
    assert classify(dict(row, body="Fixes #1", pr_commits=[])) == ("C", "other")
    assert classify(dict(row, body="Fixes #1", labels=["bug", "feature"])) == ("B", "other")


@pytest.mark.django_db
def test_replay(tmp_path, client):
    repo, path = build(tmp_path)
    (repo / "count.py").write_text("raise RuntimeError()")
    call_command("analyze", repo, path)
    assert "qwerty" in connection.introspection.table_names()
    run = AnalysisRun.objects.get()
    assert run.state == "SUCCESS"
    bug = run.commits.get(kind="bug")
    assert bug.files.get(path="count.py").metrics["max_cc"] == 2
    assert bug.files.get(path="broken.py").status == "parse_error"
    assert bug.files.get(path="test_count.py").status == "added"
    feature = run.commits.get(kind="feature")
    assert feature.parent == bug.sha
    assert feature.files.get().metrics["max_cc"] == 1
    assert bug.sha[:12].encode() in client.get("/").content
    assert bug.parent.encode() in client.get(f"/runs/{run.pk}/files.csv").content
    assert client.post("/").status_code == 405


@pytest.mark.django_db
def test_duplicate(tmp_path, client):
    repo, path = build(tmp_path)
    data = json.loads(path.read_text())
    data["samples"] *= 2
    path.write_text(json.dumps(data))
    with pytest.raises(CommandError):
        call_command("analyze", repo, path)
    run = AnalysisRun.objects.get()
    assert run.state == "FAILED"
    assert client.get(f"/runs/{run.pk}/files.csv").status_code == 404


def test_merge_and_rename(tmp_path):
    repo, _ = build(tmp_path)

    def git(*args):
        return subprocess.check_output(["git", "-C", str(repo), "-c", "user.name=Fixture",
            "-c", "user.email=demo@example.invalid", "-c", "commit.gpgsign=false", *args]).decode().strip()

    parent = git("rev-parse", "HEAD")
    git("switch", "-qc", "topic")
    git("mv", "count.py", "new name.py")
    git("commit", "-qm", "rename")
    git("switch", "-q", "main")
    git("merge", "--no-ff", "-qm", "merge", "topic")
    meta, files = inspect(repo, git("rev-parse", "HEAD"))
    assert meta["merge"] and meta["parent"] == parent
    assert files[0]["old_path"] == "count.py"
    assert files[0]["metrics"]["max_cc"] == 1
