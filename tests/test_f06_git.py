"""F06 Git 只读读取测试（core.history_git）。

在 tmp_path 下用 git 命令创建真实临时仓库，覆盖：普通提交、合并提交、侧支提交、
改名、删除、二进制、窗口外提交、无提交月份、空提交、浅克隆、锚点缺失。
不依赖开发库、var/ 或外网。
"""
from __future__ import annotations

import os
import subprocess
from datetime import datetime, timezone
from pathlib import Path

import pytest

from core import history_git
from core.file_category import classify_file

UTC = timezone.utc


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


def test_first_parent_merge_side_commit_not_counted(tmp_path):
    repo = init_repo(tmp_path)
    add_commit(repo, "a.py", "line1\n", "c1", "2020-01-05T10:00:00Z")
    add_commit(repo, "a.py", "line1\nline2\n", "c2", "2020-01-06T10:00:00Z")
    git(repo, "checkout", "-b", "side")
    side_sha = add_commit(repo, "b.py", "side\n", "side-c",
                          "2020-01-07T10:00:00Z")
    git(repo, "checkout", "main")
    git(repo, "merge", "side", "--no-ff", "-m", "merge side",
        env={"GIT_AUTHOR_DATE": "2020-01-07T10:00:00Z",
             "GIT_COMMITTER_DATE": "2020-01-07T10:00:00Z"})
    anchor = git(repo, "rev-parse", "main").stdout.strip()

    commits = history_git.list_first_parent(
        str(repo), anchor, datetime(2020, 1, 1, tzinfo=UTC),
        datetime(2020, 4, 1, tzinfo=UTC))
    shas = [c.sha for c in commits]
    assert len(shas) == 3  # c1, c2, merge；侧支提交不计入第一父链
    assert side_sha not in shas
    assert sum(1 for c in commits if c.is_merge) == 1


def test_window_half_open_start_included_end_excluded(tmp_path):
    repo = init_repo(tmp_path)
    add_commit(repo, "old.py", "x\n", "before", "2019-12-31T23:59:59Z")
    add_commit(repo, "mid.py", "y\n", "inside", "2020-01-15T08:00:00Z")
    add_commit(repo, "end.py", "z\n", "at-end", "2020-04-01T00:00:00Z")
    add_commit(repo, "after.py", "w\n", "after", "2020-04-02T00:00:00Z")
    anchor = git(repo, "rev-parse", "HEAD").stdout.strip()

    commits = history_git.list_first_parent(
        str(repo), anchor, datetime(2020, 1, 1, tzinfo=UTC),
        datetime(2020, 4, 1, tzinfo=UTC))
    assert [c.committed_at.strftime("%Y-%m-%d") for c in commits] == ["2020-01-15"]


def test_pure_rename_touch_churn_zero(tmp_path):
    repo = init_repo(tmp_path)
    add_commit(repo, "old.py", "print(1)\n", "add", "2020-01-05T10:00:00Z")
    git(repo, "mv", "old.py", "new.py")
    add_commit(repo, None, None, "rename", "2020-01-06T10:00:00Z",
               allow_empty=True)
    anchor = git(repo, "rev-parse", "HEAD").stdout.strip()
    commits = history_git.list_first_parent(
        str(repo), anchor, datetime(2020, 1, 1, tzinfo=UTC),
        datetime(2020, 4, 1, tzinfo=UTC))
    entries = history_git.diff_commit(str(repo), commits[0], classify_file)
    rename = next(e for e in entries if e.status == "R")
    assert rename.old_path == "old.py" and rename.path == "new.py"
    assert rename.added == 0 and rename.deleted == 0 and not rename.binary


def test_delete_uses_old_path(tmp_path):
    repo = init_repo(tmp_path)
    add_commit(repo, "gone.py", "rm me\n", "add", "2020-01-05T10:00:00Z")
    git(repo, "rm", "gone.py")
    add_commit(repo, None, None, "delete", "2020-01-06T10:00:00Z",
               allow_empty=True)
    anchor = git(repo, "rev-parse", "HEAD").stdout.strip()
    commits = history_git.list_first_parent(
        str(repo), anchor, datetime(2020, 1, 1, tzinfo=UTC),
        datetime(2020, 4, 1, tzinfo=UTC))
    classify = classify_file
    entries = history_git.diff_commit(str(repo), commits[0], classify)
    deleted = next(e for e in entries if e.status == "D")
    assert deleted.old_path == "gone.py" and deleted.path == "gone.py"


def test_binary_touch_text_churn_null(tmp_path):
    repo = init_repo(tmp_path)
    (repo / "logo.png").write_bytes(b"\x00\x01\x02\x03binary")
    git(repo, "add", "logo.png")
    add_commit(repo, None, None, "binary", "2020-01-05T10:00:00Z",
               allow_empty=True)
    anchor = git(repo, "rev-parse", "HEAD").stdout.strip()
    commits = history_git.list_first_parent(
        str(repo), anchor, datetime(2020, 1, 1, tzinfo=UTC),
        datetime(2020, 4, 1, tzinfo=UTC))
    classify = classify_file
    entries = history_git.diff_commit(str(repo), commits[0], classify)
    binary = next(e for e in entries if e.path == "logo.png")
    assert binary.binary is True and binary.added is None and binary.deleted is None


def test_empty_commit_counts_without_touches(tmp_path):
    repo = init_repo(tmp_path)
    add_commit(repo, "a.py", "x\n", "first", "2020-01-05T10:00:00Z")
    add_commit(repo, None, None, "empty", "2020-01-06T10:00:00Z",
               allow_empty=True)
    anchor = git(repo, "rev-parse", "HEAD").stdout.strip()
    commits = history_git.list_first_parent(
        str(repo), anchor, datetime(2020, 1, 1, tzinfo=UTC),
        datetime(2020, 4, 1, tzinfo=UTC))
    assert len(commits) == 2
    classify = classify_file
    empty_entries = history_git.diff_commit(str(repo), commits[0], classify)
    assert empty_entries == []


def test_shallow_repo_rejected(tmp_path):
    source = init_repo(tmp_path, "source")
    add_commit(source, "a.py", "x\n", "c1", "2020-01-05T10:00:00Z")
    add_commit(source, "a.py", "y\n", "c2", "2020-01-06T10:00:00Z")
    shallow = tmp_path / "shallow"
    git(tmp_path, "clone", "--depth", "1", f"file://{source}", str(shallow))
    with pytest.raises(history_git.HistoryGitError) as exc:
        history_git.check_repo(str(shallow),
                               git(shallow, "rev-parse", "HEAD").stdout.strip())
    assert exc.value.code == "HISTORY_INCOMPLETE"


def test_missing_anchor_rejected(tmp_path):
    repo = init_repo(tmp_path)
    add_commit(repo, "a.py", "x\n", "c1", "2020-01-05T10:00:00Z")
    with pytest.raises(history_git.HistoryGitError) as exc:
        history_git.check_repo(str(repo), "0" * 40)
    assert exc.value.code == "HISTORY_MISSING"


def test_missing_path_rejected(tmp_path):
    with pytest.raises(history_git.HistoryGitError) as exc:
        history_git.check_repo(str(tmp_path / "no-such-repo"), "0" * 40)
    assert exc.value.code == "HISTORY_MISSING"


def test_root_commit_diff_tree(tmp_path):
    repo = init_repo(tmp_path)
    add_commit(repo, "root.py", "root\n", "root", "2020-01-05T10:00:00Z")
    anchor = git(repo, "rev-parse", "HEAD").stdout.strip()
    commits = history_git.list_first_parent(
        str(repo), anchor, datetime(2020, 1, 1, tzinfo=UTC),
        datetime(2020, 4, 1, tzinfo=UTC))
    classify = classify_file
    entries = history_git.diff_commit(str(repo), commits[0], classify)
    assert len(entries) == 1 and entries[0].status == "A"
    assert entries[0].added == 1 and entries[0].deleted == 0

