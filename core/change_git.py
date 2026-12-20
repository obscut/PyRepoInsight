"""F04.2 本地 Git 只读访问（docs/F04-plan.md §2 Git 快照与差异）。

原则：
- 只读命令（rev-parse / cat-file / diff-tree），绝不 checkout/reset/write；
- 文本输出 utf-8、errors=replace（路径名可能含非 UTF-8 字节），文件内容用
  二进制安全读取，由调用方判定编码；
- before_sha = 落地边界的基线（落地提交首个的第一父），after_sha = 末个
  落地提交；文件差异以 git diff-tree -M 检测重命名；
- 重命名两侧路径不依赖 git 版本在 -z 下的输出顺序差异：以树成员关系核实
  （旧路径存在于 before 树、新路径存在于 after 树）。
"""
from __future__ import annotations

import subprocess
from dataclasses import dataclass
from pathlib import Path
from typing import List, Optional


def run_git(git_path: str, *args, timeout: int = 30) -> Optional[str]:
    """只读 git 命令（文本）；失败返回 None（缺失对象即缺失，不抛异常）。"""
    if not git_path or not Path(git_path).exists():
        return None
    try:
        out = subprocess.run(
            ["git", "-C", git_path, *args],
            capture_output=True, text=True, timeout=timeout,
            encoding="utf-8", errors="replace")
    except (OSError, subprocess.TimeoutExpired):
        return None
    if out.returncode != 0:
        return None
    return out.stdout


def run_git_bytes(git_path: str, *args, timeout: int = 30) -> Optional[bytes]:
    """只读 git 命令（二进制安全，用于 blob 读取与 -z 输出解析）。"""
    if not git_path or not Path(git_path).exists():
        return None
    try:
        out = subprocess.run(
            ["git", "-C", git_path, *args],
            capture_output=True, timeout=timeout)
    except (OSError, subprocess.TimeoutExpired):
        return None
    if out.returncode != 0:
        return None
    return out.stdout


def git_failure(git_path: str, *args, timeout: int = 30) -> str:
    """失败原因：stderr 文本（failure_reason 用），命令成功返回空串。"""
    if not git_path or not Path(git_path).exists():
        return "本地 Git 目录不存在"
    try:
        out = subprocess.run(
            ["git", "-C", git_path, *args],
            capture_output=True, text=True, timeout=timeout,
            encoding="utf-8", errors="replace")
    except (OSError, subprocess.TimeoutExpired) as exc:
        return f"git 执行异常：{exc}"
    return "" if out.returncode == 0 else (out.stderr.strip() or "未知 git 错误")


def rev_parse_verify(git_path: str, ref: str) -> str:
    out = run_git(git_path, "rev-parse", "--verify", ref)
    return (out or "").strip().lower()


def commit_exists(git_path: str, sha: str) -> bool:
    return bool(rev_parse_verify(git_path, f"{sha}^{{commit}}"))


def tree_has_path(git_path: str, sha: str, path: str) -> bool:
    return run_git(git_path, "cat-file", "-e", f"{sha}:{path}") is not None


def read_blob(git_path: str, sha: str, path: str) -> Optional[bytes]:
    """读取 sha 树中 path 的文件内容（二进制安全）；失败返回 None。"""
    return run_git_bytes(git_path, "cat-file", "-p", f"{sha}:{path}")


@dataclass
class FileDiffEntry:
    status: str            # A/D/M/R/C/T
    path: str              # 新路径（非重命名即唯一路径）
    old_path: str          # RENAMED 时旧路径
    added_lines: Optional[int]   # None=二进制（numstat "-"）
    deleted_lines: Optional[int]
    binary: bool

    @property
    def added(self) -> int:
        return self.added_lines or 0

    @property
    def deleted(self) -> int:
        return self.deleted_lines or 0


def _decode(b: bytes) -> str:
    return b.decode("utf-8", errors="replace")


def _parse_name_status(raw: bytes) -> List[tuple]:
    """解析 diff-tree -r -M --name-status -z。

    返回 [(status, path, old_path|None)]；重命名条目路径顺序以树成员关系
    在 diff_tree 中核实。
    """
    entries = []
    tokens = raw.split(b"\0")
    i = 0
    while i < len(tokens):
        status = _decode(tokens[i]).strip()
        if not status:
            i += 1
            continue
        if status[0] in ("R", "C"):
            if i + 2 >= len(tokens):
                break
            entries.append((status, _decode(tokens[i + 1]),
                            _decode(tokens[i + 2])))
            i += 3
        else:
            if i + 1 >= len(tokens):
                break
            entries.append((status, _decode(tokens[i + 1]), None))
            i += 2
    return entries


def _parse_numstat(raw: bytes) -> tuple:
    """解析 diff-tree -r -M --numstat -z。

    返回 (normal, renames)：normal = {path: (added|None, deleted|None)}；
    renames = [(p1, p2, added, deleted)]（路径顺序未经核实）。
    """
    normal = {}
    renames = []
    tokens = raw.split(b"\0")
    i = 0
    while i < len(tokens):
        field = tokens[i]
        i += 1
        if not field:
            continue
        parts = field.split(b"\t")
        if len(parts) == 3 and parts[2] == b"" and i + 1 < len(tokens):
            # 重命名条目：added\tdeleted\t + 旧路径 + 新路径（顺序待核实）
            old_or_new1, old_or_new2 = _decode(tokens[i]), _decode(tokens[i + 1])
            i += 2
            r_added = None if parts[0].strip() == b"-" else int(parts[0] or b"0")
            r_deleted = None if parts[1].strip() == b"-" else int(parts[1] or b"0")
            renames.append((old_or_new1, old_or_new2, r_added, r_deleted))
            continue
        if len(parts) != 3:
            continue
        added_raw, deleted_raw, path_raw = parts
        added = None if added_raw.strip() == b"-" else int(added_raw or b"0")
        deleted = None if deleted_raw.strip() == b"-" else int(deleted_raw or b"0")
        normal[_decode(path_raw)] = (added, deleted)
    return normal, renames


def diff_tree(git_path: str, before: str, after: str):
    """before..after 的文件差异（重命名检测 -M）。

    返回 (entries, error)；error 非空表示 git 失败（对象缺失等），entries=[]。
    """
    ns = run_git_bytes(git_path, "diff-tree", "-r", "-M", "--name-status",
                       "-z", "--no-commit-id", before, after)
    nu = run_git_bytes(git_path, "diff-tree", "-r", "-M", "--numstat",
                       "-z", "--no-commit-id", before, after)
    if ns is None or nu is None:
        return [], (git_failure(git_path, "diff-tree", "-r", "-M", before, after)
                    or "git diff-tree 失败（对象缺失或历史不可达）")
    normal, renames = _parse_numstat(nu)
    rename_by_pair = {}
    for p1, p2, added, deleted in renames:
        rename_by_pair[frozenset((p1, p2))] = (added, deleted)
    entries: List[FileDiffEntry] = []
    for status, p1, p2 in _parse_name_status(ns):
        added = deleted = None
        old_path = ""
        if status[0] in ("R", "C"):
            pair = frozenset((p1, p2))
            counts = rename_by_pair.get(pair, (None, None))
            added, deleted = counts
            # 树成员关系核实：旧路径存在于 before 树
            if tree_has_path(git_path, before, p1) and \
                    tree_has_path(git_path, after, p2):
                old_path, path = p1, p2
            elif tree_has_path(git_path, before, p2) and \
                    tree_has_path(git_path, after, p1):
                old_path, path = p2, p1
            else:
                # 无法核实（如双侧同时存在）：保守取 (p1, p2)，保留重命名信息
                old_path, path = p1, p2
        else:
            path = p1
            counts = normal.get(path)
            if counts is not None:
                added, deleted = counts
        binary = added is None or deleted is None
        entries.append(FileDiffEntry(
            status=status[0], path=path, old_path=old_path,
            added_lines=added, deleted_lines=deleted, binary=binary))
    entries.sort(key=lambda e: (e.path, e.old_path))
    return entries, ""
