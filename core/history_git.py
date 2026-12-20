"""F06 仓库历史 Git 只读读取（history-1 规则）。

口径（docs/F06-development.md §2 计算规则 history-1）：
- 仅标准库 + git 子进程；禁止 checkout / reset / fetch / 运行仓库代码；
- 第一父链（`git rev-list --first-parent --parents --timestamp`），合并提交只计一次，
  侧支提交不重复；committer 时间换算 UTC，半开窗口 [start, end)，在应用层精确过滤，
  不遇到早于窗口的单个提交就提前结束；起点计入、终点排除；
- 校验仓库身份、锚点对象可读、非浅克隆；缺对象 / 浅克隆抛 HistoryGitError，
  由服务层转换为 GatewayError（HISTORY_MISSING / HISTORY_INCOMPLETE）；
- 差异使用 `git diff-tree -r -M50%`（重命名阈值固定 50%），关闭外部 diff、textconv 与
  交互式拉取；参数以数组传递，路径含空格 / 中文 / 制表符可解析。
"""
from __future__ import annotations

import subprocess
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import List, Optional


class HistoryGitError(Exception):
    """Git 读取领域错误：携带机器可读 code 与 message。"""

    def __init__(self, code: str, message: str):
        super().__init__(message)
        self.code = code
        self.message = message


def _decode(raw: bytes) -> str:
    return raw.decode("utf-8", errors="replace")


def _run(git_path: str, *args: str, timeout: int = 60, binary: bool = False) -> bytes:
    """只读 git 命令；returncode 非 0 抛 HistoryGitError(HISTORY_MISSING)。"""
    try:
        out = subprocess.run(
            ["git", "-C", str(git_path), *args],
            capture_output=True, timeout=timeout)
    except OSError as exc:
        raise HistoryGitError("HISTORY_MISSING", f"git 执行异常：{exc}")
    if out.returncode != 0:
        stderr = _decode(out.stderr).strip()
        raise HistoryGitError("HISTORY_MISSING",
                              f"git 命令失败：{stderr or '未知错误'}")
    return out.stdout if binary else _decode(out.stdout)


def git_version() -> str:
    """`git --version` 文本；git 不可用时返回占位文本。"""
    try:
        out = subprocess.run(["git", "--version"], capture_output=True,
                              timeout=15, text=True)
        return out.stdout.strip() or "git unavailable"
    except OSError:
        return "git unavailable"


def check_repo(git_path: str, anchor: str) -> None:
    """校验仓库目录、锚点提交对象与非浅克隆；失败抛 HistoryGitError。"""
    if not git_path or not Path(git_path).exists():
        raise HistoryGitError("HISTORY_MISSING", "Git 仓库路径缺失或不存在")
    if not Path(git_path).is_dir():
        raise HistoryGitError("HISTORY_MISSING", "Git 路径不是目录")
    _run(git_path, "rev-parse", "--git-dir")
    shallow_flag = _run(git_path, "rev-parse", "--is-shallow-repository").strip().lower()
    shallow_file = Path(git_path) / ".git" / "shallow"
    if shallow_flag == "true" or shallow_file.exists():
        raise HistoryGitError("HISTORY_INCOMPLETE",
                              "仓库为浅克隆（shallow），提交历史对象不完整")
    if not anchor:
        raise HistoryGitError("HISTORY_MISSING", "锚点 SHA 缺失")
    kind = _run(git_path, "cat-file", "-t", anchor).strip()
    if kind != "commit":
        raise HistoryGitError(
            "HISTORY_MISSING",
            f"锚点 {anchor[:12]}… 不是提交对象（{kind or '未知'}）")


@dataclass
class Commit:
    """窗口内第一父链上的单个提交。"""

    sha: str
    first_parent: str
    parents: List[str]
    committed_at: datetime
    is_merge: bool

    @property
    def month(self) -> str:
        return self.committed_at.strftime("%Y-%m")


def list_first_parent(git_path: str, anchor: str,
                      start: datetime, end: datetime) -> List[Commit]:
    """遍历锚点第一父链，返回 UTC 半开窗口 [start, end) 内的提交（按时间倒序）。"""
    raw = _run(git_path, "rev-list", "--first-parent", "--parents",
               "--timestamp", anchor)
    commits: List[Commit] = []
    for line in raw.splitlines():
        tokens = line.strip().split()
        if len(tokens) < 2:
            continue
        try:
            ts = int(tokens[0])
        except ValueError:
            continue
        sha = tokens[1]
        parents = tokens[2:]
        dt = datetime.fromtimestamp(ts, timezone.utc)
        if start <= dt < end:
            commits.append(Commit(
                sha=sha, first_parent=parents[0] if parents else "",
                parents=parents, committed_at=dt, is_merge=len(parents) > 1))
    return commits


@dataclass
class DiffEntry:
    """单个提交内一个文件的差异条目。"""

    sha: str
    path: str
    old_path: str
    status: str            # A / M / D / R / C
    category: str          # file_category 分类（删除按旧路径）
    binary: bool
    added: Optional[int]   # 二进制为 None（不计文本 churn）
    deleted: Optional[int]


def _parse_name_status(ns: bytes) -> List[tuple]:
    """解析 `diff-tree --name-status -z`。

    返回 [(status, path, old_path|None)]；R/C 条目为 (status, old, new)。
    """
    tokens = ns.split(b"\0")
    entries: List[tuple] = []
    i = 0
    while i < len(tokens):
        status = _decode(tokens[i]).strip()
        if not status:
            i += 1
            continue
        if status[0] in ("R", "C"):
            if i + 2 >= len(tokens):
                break
            entries.append((status[0], _decode(tokens[i + 1]),
                            _decode(tokens[i + 2])))
            i += 3
        else:
            if i + 1 >= len(tokens):
                break
            entries.append((status[0], _decode(tokens[i + 1]), None))
            i += 2
    return entries


def _parse_numstat(nu: bytes) -> tuple:
    """解析 `diff-tree --numstat -z`。

    返回 (normal, renames)：
    - normal = {path: (added|None, deleted|None)}；
    - renames = [(p1, p2, added, deleted)]（路径顺序未核实，交由名称状态双侧核对）。
    """
    normal: dict = {}
    renames: List[tuple] = []
    tokens = nu.split(b"\0")
    i = 0
    while i < len(tokens):
        field = tokens[i]
        i += 1
        if not field:
            continue
        parts = field.split(b"\t")
        if len(parts) == 3 and parts[2] == b"" and i + 1 < len(tokens):
            old_or_new1 = _decode(tokens[i])
            old_or_new2 = _decode(tokens[i + 1])
            i += 2
            added = None if parts[0].strip() == b"-" else int(parts[0] or b"0")
            deleted = None if parts[1].strip() == b"-" else int(parts[1] or b"0")
            renames.append((old_or_new1, old_or_new2, added, deleted))
            continue
        if len(parts) != 3:
            continue
        added_raw, deleted_raw, path_raw = parts
        added = None if added_raw.strip() == b"-" else int(added_raw or b"0")
        deleted = None if deleted_raw.strip() == b"-" else int(deleted_raw or b"0")
        normal[_decode(path_raw)] = (added, deleted)
    return normal, renames


def diff_commit(git_path: str, commit: Commit,
                 classify) -> List[DiffEntry]:
    """读取单个提交相对第一父（根提交相对空树）的文件差异。

    classify: 路径 -> 文件类别（core.file_category.classify_file）。
    差异读取失败抛 HistoryGitError(HISTORY_INCOMPLETE)，由调用方记录缺失对象。
    """
    common = ["diff-tree", "--no-commit-id", "-r", "-M50%", "-z"]
    if commit.first_parent:
        ns = _run(git_path, *common, "--name-status",
                  commit.first_parent, commit.sha, binary=True)
        nu = _run(git_path, *common, "--numstat",
                  commit.first_parent, commit.sha, binary=True)
    else:
        ns = _run(git_path, *common, "--root", "--name-status",
                  commit.sha, binary=True)
        nu = _run(git_path, *common, "--root", "--numstat",
                  commit.sha, binary=True)

    normal, renames = _parse_numstat(nu)
    rename_by_pair = {frozenset((p1, p2)): (added, deleted)
                      for p1, p2, added, deleted in renames}

    entries: List[DiffEntry] = []
    for status, p1, p2 in _parse_name_status(ns):
        added: Optional[int] = None
        deleted: Optional[int] = None
        old_path = ""
        if status in ("R", "C"):
            added, deleted = rename_by_pair.get(
                frozenset((p1, p2)), (None, None))
            old_path, path = p1, p2
        else:
            path = p1
            old_path = path if status == "D" else ""
            counts = normal.get(path)
            if counts is not None:
                added, deleted = counts
        binary = added is None or deleted is None
        category = classify(old_path if status == "D" else path)
        entries.append(DiffEntry(
            sha=commit.sha, path=path, old_path=old_path, status=status,
            category=category, binary=binary, added=added, deleted=deleted))
    entries.sort(key=lambda e: (e.path, e.old_path))
    return entries
