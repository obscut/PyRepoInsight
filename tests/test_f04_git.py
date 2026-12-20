"""F04.2 本地 Git 只读访问单元测试（core/change_git.py）。

覆盖：
- 只读辅助：rev-parse --verify、commit_exists、tree_has_path、read_blob（二进制安全）；
- diff-tree -M 解析 M / A / D / R 四类状态；
- numstat 二进制："-" → added/deleted=None、binary=True；
- 重命名条目新旧路径以树成员关系核实；
- 失败路径：缺失对象 / 目录不存在 → 返回 None 或错误原因，不抛异常；
- 全程离线：tmp_path 合成仓库，不访问 GitHub。

纯 Git 工具模块，不依赖 Django 数据库。
"""
import subprocess

import pytest

from core.change_git import (
    commit_exists,
    diff_tree,
    git_failure,
    read_blob,
    rev_parse_verify,
    run_git,
    tree_has_path,
)

_FAKE_SHA = "f" * 40

BEFORE = {
    "mod.py": "def keep():\n    return 1\n",
    "gone.py": "def g():\n    return 2\n",
    "old.py": "def stable():\n    return 3\n",
    "note.txt": "hello\n",
    "blob.dat": b"\x00\x01\x02",
}

AFTER = {
    "mod.py": "def keep():\n    return 42\n",
    "new.py": "def stable():\n    return 3\n",
    "added.py": "def f():\n    return 5\n",
    "note.txt": "world\n",
    "blob.dat": b"\x00\x09\x08",
}
# old.py -> new.py 内容一致，由 git -M 识别为重命名
RENAMES = {"old.py": "new.py"}


def _git(d, *args):
    out = subprocess.run(["git", "-C", d, *args],
                         capture_output=True, text=True)
    if out.returncode != 0:
        raise RuntimeError(f"git {' '.join(args)} -> {out.returncode}: "
                           f"{out.stderr}")
    return out.stdout.strip()


def _write(repo, rel, content):
    path = repo / rel
    path.parent.mkdir(parents=True, exist_ok=True)
    if isinstance(content, bytes):
        path.write_bytes(content)
    else:
        path.write_text(content, encoding="utf-8")


def _build_repo(tmp_path):
    repo = tmp_path / "repo"
    repo.mkdir()
    _git(str(repo), "init", "-q", "-b", "main")
    _git(str(repo), "config", "user.email", "t@t.example.com")
    _git(str(repo), "config", "user.name", "tester")
    for rel, content in BEFORE.items():
        _write(repo, rel, content)
    _git(str(repo), "add", "-A")
    _git(str(repo), "commit", "-q", "-m", "base")
    before = _git(str(repo), "rev-parse", "HEAD")

    # 删除：gone.py、old.py（old.py 以 new.py 重命名出现）
    for rel in ("gone.py", "old.py"):
        p = repo / rel
        if p.exists():
            p.unlink()
    for rel, content in AFTER.items():
        _write(repo, rel, content)
    _git(str(repo), "add", "-A")
    _git(str(repo), "commit", "-q", "-m", "fix")
    after = _git(str(repo), "rev-parse", "HEAD")
    return str(repo), before, after


def _by_path(entries):
    return {e.path: e for e in entries}


# ======================================================================
# 只读辅助函数
# ======================================================================
def test_rev_parse_and_commit_exists(tmp_path):
    git_path, before, after = _build_repo(tmp_path)
    assert commit_exists(git_path, before) is True
    assert commit_exists(git_path, after) is True
    assert commit_exists(git_path, _FAKE_SHA) is False
    assert rev_parse_verify(git_path, before) == before
    # 缺失引用：run_git 返回 None，不抛异常（40 位十六进制会被原样回显）
    assert run_git(git_path, "rev-parse", "--verify",
                   "refs/heads/no-such-branch") is None


def test_tree_has_path_and_read_blob(tmp_path):
    git_path, before, _ = _build_repo(tmp_path)
    assert tree_has_path(git_path, before, "old.py") is True
    assert tree_has_path(git_path, before, "nope.py") is False
    blob = read_blob(git_path, before, "old.py")
    assert blob is not None
    assert blob.decode("utf-8") == BEFORE["old.py"]
    # 缺失路径返回 None
    assert read_blob(git_path, before, "nope.py") is None


def test_read_blob_binary_safe(tmp_path):
    git_path, _, after = _build_repo(tmp_path)
    blob = read_blob(git_path, after, "blob.dat")
    assert blob == AFTER["blob.dat"]


# ======================================================================
# diff-tree 状态解析：M / A / D / R
# ======================================================================
def test_diff_modified_entry(tmp_path):
    git_path, before, after = _build_repo(tmp_path)
    entries, error = diff_tree(git_path, before, after)
    assert error == ""
    mod = _by_path(entries)["mod.py"]
    assert mod.status == "M"
    assert mod.path == "mod.py"
    assert mod.old_path == ""
    assert mod.binary is False
    assert isinstance(mod.added_lines, int)
    assert isinstance(mod.deleted_lines, int)
    # 内容改 1 行：增删各 1（numstat 口径）
    assert mod.added_lines == 1
    assert mod.deleted_lines == 1


def test_diff_added_entry(tmp_path):
    git_path, before, after = _build_repo(tmp_path)
    entries, _ = diff_tree(git_path, before, after)
    added = _by_path(entries)["added.py"]
    assert added.status == "A"
    assert added.old_path == ""
    assert added.binary is False
    assert added.added_lines == 2
    assert added.deleted_lines == 0


def test_diff_deleted_entry(tmp_path):
    git_path, before, after = _build_repo(tmp_path)
    entries, _ = diff_tree(git_path, before, after)
    gone = _by_path(entries)["gone.py"]
    assert gone.status == "D"
    assert gone.old_path == ""
    assert gone.binary is False
    assert gone.added_lines == 0
    assert gone.deleted_lines == 2


def test_diff_rename_resolves_paths(tmp_path):
    git_path, before, after = _build_repo(tmp_path)
    entries, _ = diff_tree(git_path, before, after)
    renamed = _by_path(entries)["new.py"]
    assert renamed.status == "R"
    # 树成员关系核实：旧路径在 before 树、新路径在 after 树
    assert renamed.old_path == "old.py"
    assert renamed.path == "new.py"
    # 内容一致：numstat 0/0，非二进制
    assert renamed.added_lines == 0
    assert renamed.deleted_lines == 0
    assert renamed.binary is False


def test_binary_numstat_counts_none(tmp_path):
    git_path, before, after = _build_repo(tmp_path)
    entries, _ = diff_tree(git_path, before, after)
    blob = _by_path(entries)["blob.dat"]
    assert blob.status == "M"
    # 二进制 numstat 为 "-"：增删行数记 None，绝不填零
    assert blob.added_lines is None
    assert blob.deleted_lines is None
    assert blob.binary is True


def test_non_python_entry_retained(tmp_path):
    git_path, before, after = _build_repo(tmp_path)
    entries, _ = diff_tree(git_path, before, after)
    note = _by_path(entries)["note.txt"]
    assert note.path == "note.txt"
    assert note.binary is False
    assert note.added_lines == 1
    assert note.deleted_lines == 1


# ======================================================================
# 失败路径：缺失对象 / 目录不存在
# ======================================================================
def test_diff_tree_missing_object_returns_error(tmp_path):
    git_path, before, after = _build_repo(tmp_path)
    entries, error = diff_tree(git_path, _FAKE_SHA, after)
    assert entries == []
    assert error  # 非空失败原因


def test_diff_tree_missing_between_object(tmp_path):
    git_path, before, after = _build_repo(tmp_path)
    entries, error = diff_tree(git_path, before, _FAKE_SHA)
    assert entries == []
    assert error


def test_run_git_missing_dir_returns_none():
    assert run_git("D:/no-such-git-dir-xyz", "rev-parse", "HEAD") is None
    assert read_blob("D:/no-such-git-dir-xyz", "HEAD", "x.py") is None


def test_git_failure_reason_missing_dir(tmp_path):
    reason = git_failure("D:/no-such-git-dir-xyz", "diff-tree", "HEAD")
    assert "本地 Git 目录不存在" in reason


def test_git_failure_reason_missing_object(tmp_path):
    git_path, _, after = _build_repo(tmp_path)
    reason = git_failure(git_path, "diff-tree", _FAKE_SHA, after)
    assert reason  # stderr 或未知错误，非空
