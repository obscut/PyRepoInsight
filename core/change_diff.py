"""F04.2 文件差异组装与 FileChange 构建（docs/F04-plan.md §2 Git 快照与差异）。

分类处理（change_type）：
- BINARY：git numstat 计 "-" 或内容 UTF-8 解码失败/含 NUL，记录跳过；
- NON_PYTHON：非 .py/.pyi 后缀，保留 diff 统计（LOC 增删）跳过 AST；
- RENAMED：保留新旧路径，双侧分析（P2 匹配）；
- MODIFIED 双侧分析；ADDED 仅新侧；DELETED 仅删侧（缺失侧 LOC/SLOC 为 null）；
- 无法读取（git 失败/编码异常）记 analysis_status 与 failure_reason。

LOC/SLOC 口径见 docs/F04-metric-definition.md：LOC=物理行数；SLOC=radon.raw
Module.sloc（空行/注释行/docstring 不计）。绝不把读取失败或 AST 失败计为零。
"""
from __future__ import annotations

from dataclasses import dataclass
from typing import Optional

from analysis.models import FileChange
from core.change_git import FileDiffEntry, diff_tree, read_blob
from core.file_category import classify_file

PYTHON_SUFFIXES = (".py", ".pyi")

# 状态映射：T（类型变更，如文件↔符号链接）按 MODIFIED 处理
_STATUS_MAP = {"A": "ADDED", "D": "DELETED", "R": "RENAMED",
               "M": "MODIFIED", "T": "MODIFIED", "C": "ADDED"}


@dataclass
class SideContent:
    """一侧文件内容与分析结果（BINARY/NON_PYTHON 时 fields 为空）。"""
    text: Optional[str] = None
    loc: Optional[int] = None
    sloc: Optional[int] = None
    read_error: str = ""


def _decode_text(data: bytes):
    """UTF-8 严格解码；失败返回 (None, reason)。含 NUL 视为二进制。"""
    if b"\x00" in data:
        return None, "内容含 NUL 字节，按二进制处理"
    try:
        text = data.decode("utf-8")
    except UnicodeDecodeError as exc:
        return None, f"UTF-8 解码失败：{exc}"
    if "\x00" in text:
        return None, "内容含 NUL 字节，按二进制处理"
    return text, ""


def _loc(text: str) -> int:
    """物理行数：按 \\n 拆分，末尾换行不产生额外空行。"""
    lines = text.split("\n")
    if lines and lines[-1] == "":
        lines.pop()
    return len(lines)


def _sloc(text: str) -> Optional[int]:
    """radon.raw 口径 SLOC；tokenize 失败（语法/缩进异常）返回 None。"""
    try:
        from radon.raw import analyze
        return analyze(text).sloc
    except Exception:
        return None


def _side(git_path: str, sha: str, path: str):
    """读取一侧内容并计算 LOC/SLOC；失败记 read_error。"""
    data = read_blob(git_path, sha, path)
    if data is None:
        return SideContent(read_error=f"无法读取 {sha[:12]}:{path}（对象缺失）")
    text, reason = _decode_text(data)
    if text is None:
        return SideContent(read_error=reason)
    return SideContent(text=text, loc=_loc(text), sloc=_sloc(text))


def classify_change_type(status: str, binary: bool, path: str,
                         old_path: str) -> str:
    """BINARY 优先，其次 NON_PYTHON（重命名信息保留在 old_path），再按状态。"""
    if binary:
        return "BINARY"
    if not path.lower().endswith(PYTHON_SUFFIXES):
        return "NON_PYTHON"
    return _STATUS_MAP.get(status, "MODIFIED")


def build_file_change(changeset, entry: FileDiffEntry, git_path: str,
                      before_sha: str, after_sha: str):
    """组装一条 FileChange 与双侧内容；返回 (file_change, before_side, after_side)。

    file_change 未落库（由调用方批量保存后建立 FunctionChange 外键）。
    """
    change_type = classify_change_type(
        entry.status, entry.binary, entry.path, entry.old_path)
    file_change = FileChange(
        changeset=changeset, path=entry.path, old_path=entry.old_path,
        change_type=change_type,
        file_category=classify_file(entry.path or entry.old_path),
        before_sha=before_sha if change_type not in ("ADDED",) else "",
        after_sha=after_sha if change_type not in ("DELETED",) else "",
        added_lines=entry.added, deleted_lines=entry.deleted,
        analysis_status="OK")
    before_side = SideContent()
    after_side = SideContent()
    if change_type == "BINARY":
        file_change.analysis_status = "SKIPPED_BINARY"
        file_change.failure_reason = "二进制文件，记录跳过（不产出 LOC/SLOC/函数）"
        return file_change, before_side, after_side
    if change_type == "NON_PYTHON":
        file_change.analysis_status = "SKIPPED_NON_PYTHON"
        file_change.failure_reason = "非 Python 文件，保留 diff 统计（LOC 增删）跳过 AST"
        return file_change, before_side, after_side
    if change_type in ("MODIFIED", "RENAMED", "DELETED"):
        before_side = _side(git_path, before_sha, entry.old_path or entry.path)
    if change_type in ("MODIFIED", "RENAMED", "ADDED"):
        after_side = _side(git_path, after_sha, entry.path)
    errors = []
    if before_side.read_error:
        errors.append(f"before 侧：{before_side.read_error}")
    if after_side.read_error:
        errors.append(f"after 侧：{after_side.read_error}")
    if errors:
        file_change.analysis_status = "READ_ERROR"
        file_change.failure_reason = "；".join(errors)
        return file_change, SideContent(), SideContent()
    file_change.before_loc = before_side.loc
    file_change.after_loc = after_side.loc
    file_change.before_sloc = before_side.sloc
    file_change.after_sloc = after_side.sloc
    return file_change, before_side, after_side


def file_diffs(git_path: str, before_sha: str, after_sha: str):
    """before..after 的文件差异入口；返回 (entries, error)。"""
    return diff_tree(git_path, before_sha, after_sha)
