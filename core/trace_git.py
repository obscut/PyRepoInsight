"""F03.3 本地 Git 落地验证（docs/F03-plan.md §2 落地规则）。

原则：
- 只读：仅 rev-parse / cat-file / rev-list / log / diff-tree 等，绝不写仓库；
- 单凭 Compare 候选、GraphQL OID（observed_merge_sha 字段）或当前默认分支
  HEAD 均不能证明落地范围——必须由本地 Git 对象结构（父关系、可达性、
  补丁等价）证实；
- 普通合并：合并提交双父、第一父链可达基线、第二父与 PR HEAD 一致；
- Squash：单父 + 提交消息含 "(#N)" + 基线可达；
- Rebase：第一父链连续（无嵌套合并）、链长与成员数一致、逐提交补丁等价
  （归一化 index 行后全文比对），不得仅凭相似提交标题；
- 回滚：落地提交之后的第一父历史出现 Revert（消息或正文含落地 SHA）→
  ROLLBACK，净变更范围为空；
- 缺失历史 / BASE 已包含 HEAD / 未合并 → 不输出落地范围。
"""
from __future__ import annotations

import re
import subprocess
from dataclasses import dataclass, field
from pathlib import Path
from typing import List, Optional

_MERGE = "MERGE"
_SQUASH = "SQUASH"
_REBASE = "REBASE"
_UNKNOWN = "UNKNOWN"

_CONFIRMED = "CONFIRMED"
_UNVERIFIED = "UNVERIFIED"
_REJECTED = "REJECTED"
_MISSING_HISTORY = "MISSING_HISTORY"
_ROLLBACK = "ROLLBACK"


@dataclass
class LandingDecision:
    merge_strategy: str
    scope_status: str
    verification_method: str
    landed_commits: List[str] = field(default_factory=list)
    error_reason: str = ""


def run_git(git_path: str, *args, timeout: int = 30) -> Optional[str]:
    """只读 git 命令；失败返回 None（缺失对象/历史即缺失，不抛异常）。"""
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


def git_exists(git_path: str, sha: str) -> bool:
    return run_git(git_path, "cat-file", "-e", f"{sha}^{{commit}}") is not None


def commit_parents(git_path: str, sha: str) -> Optional[List[str]]:
    out = run_git(git_path, "rev-list", "--parents", "-n", "1", sha)
    if out is None:
        return None
    parts = out.split()
    return [p.lower() for p in parts[1:]]


def is_ancestor(git_path: str, ancestor: str, descendant: str) -> bool:
    return run_git(git_path, "merge-base", "--is-ancestor",
                   ancestor, descendant) is not None


def first_parent_chain(git_path: str, base: str, tip: str) -> Optional[List[str]]:
    """base..tip 的第一父链（旧→新，不含 base，含 tip）。"""
    out = run_git(git_path, "rev-list", "--reverse", "--first-parent",
                  f"{base}..{tip}")
    if out is None:
        return None
    return [s.lower() for s in out.split()]


def commit_message(git_path: str, sha: str) -> str:
    return (run_git(git_path, "log", "-1", "--format=%B", sha) or "")


def commit_patch(git_path: str, sha: str) -> Optional[str]:
    """提交补丁，归一化 index 行（rebase 重写后对象 id 必然变化）。"""
    out = run_git(git_path, "diff-tree", "--no-commit-id", "-p", "--root", sha)
    if out is None:
        return None
    lines = [ln for ln in out.splitlines()
             if not ln.startswith(("index ", "diff --git", "commit "))]
    return "\n".join(lines)


def find_revert(git_path: str, landed_shas: List[str], after_sha: str, anchor="HEAD") -> Optional[str]:
    """在 after_sha..HEAD 的第一父历史中查找回滚提交（消息或正文含落地 SHA）。

    单次 git log 读取全部第一父消息（逐提交子进程在长历史上不可行）；
    记录以 RS（0x1e）分隔（提交消息不会含控制符，NUL 会被 %B 的换行干扰）。
    """
    out = run_git(git_path, "log", "--first-parent",
                  "--format=%H%x1e%B%x1e", f"{after_sha}..{anchor}", timeout=120)
    if out is None:
        return None
    landed_lower = {s.lower() for s in landed_shas}
    parts = out.split("\x1e")
    # 每两条一组：[sha, body, "", sha, body, ...]
    for i in range(0, len(parts) - 1, 2):
        sha, body = parts[i].strip(), parts[i + 1]
        if not sha or "revert" not in body.lower():
            continue
        for landed in landed_lower:
            if re.search(r"(?im)^this reverts commit\s+" + re.escape(landed) + r"\b", body):
                return sha
    return None


def verify_landing(git_path: str, pr, members: List[str], anchor="HEAD") -> LandingDecision:
    """核验一个 PR 的落地范围。

    members：F02 采集的 PR 成员提交 SHA（PR Commits/Compare），
    Rebase 补丁等价验证的对照集。
    """
    base = (pr.observed_base_sha or "").lower()
    head = (pr.observed_head_sha or "").lower()
    merge = (pr.observed_merge_sha or "").lower()
    number = pr.number

    if not pr.merged_at:
        return LandingDecision(_UNKNOWN, _REJECTED, "", error_reason="PR 未合并")
    # 已删 Fork：head 仓库信息缺失，无法核实 fork 侧对象，需人工复核
    if pr.head_repository_id is None and pr.head_ref and ":" in pr.head_ref:
        return LandingDecision(
            _UNKNOWN, _UNVERIFIED, "",
            error_reason="PR 来源为 fork 但 head 仓库信息缺失（fork 可能已删除），"
                         "落地范围验证需人工复核")
    if not all(re.fullmatch("[0-9a-f]{40}", value) for value in (base, head, merge)):
        return LandingDecision(_UNKNOWN, _UNVERIFIED, "",
                               error_reason="缺少 BASE/HEAD/合并 SHA，无法核验")
    # B5-04 历史锚点保护：BASE 已包含 HEAD（merge_base == head，
    # 即 HEAD_ANCESTOR_OF_BASE）→ 锚点无法界定净变更范围
    compare = pr.collection_evidence.filter(
        collection_method="COMPARE_API").first()
    if compare and compare.base_head_relation == "HEAD_ANCESTOR_OF_BASE":
        return LandingDecision(_UNKNOWN, _REJECTED, "",
                               error_reason="BASE 已包含 HEAD，无法界定净变更范围")
    if not git_path:
        return LandingDecision(_UNKNOWN, _UNVERIFIED, "",
                               error_reason="未提供本地 Git 对象目录")
    if not git_exists(git_path, merge):
        return LandingDecision(_UNKNOWN, _MISSING_HISTORY, "",
                               error_reason="本地 Git 缺少合并 SHA，无法核验落地")
    if not git_exists(git_path, base):
        return LandingDecision(_UNKNOWN, _MISSING_HISTORY, "",
                               error_reason="本地 Git 缺少基线 SHA，无法核验落地")

    if not is_ancestor(git_path, merge, anchor):
        return LandingDecision(_UNKNOWN, _UNVERIFIED, "", error_reason="落地对象不在冻结锚点历史中")
    parents = commit_parents(git_path, merge)
    decision = _decide_by_structure(git_path, pr, base, head, merge,
                                    parents, members)
    if decision.scope_status == _CONFIRMED and decision.landed_commits:
        revert = find_revert(git_path, decision.landed_commits, merge, anchor)
        if revert:
            decision.scope_status = _ROLLBACK
            decision.error_reason = (
                f"检测到回滚提交 {revert[:12]}，净变更范围为空")
            decision.landed_commits = []
    return decision


def _decide_by_structure(git_path, pr, base, head, merge,
                         parents, members) -> LandingDecision:
    number = pr.number
    if parents is None:
        return LandingDecision(_UNKNOWN, _UNVERIFIED, "",
                               error_reason="无法读取合并提交父关系")
    if len(parents) == 2:
        if not is_ancestor(git_path, base, parents[0]):
            return LandingDecision(_UNKNOWN, _UNVERIFIED, "",
                                   error_reason="合并提交第一父链不含基线 SHA")
        if parents[1] != head:
            return LandingDecision(_UNKNOWN, _UNVERIFIED, "",
                                   error_reason="合并提交第二父与 PR HEAD 不一致")
        return LandingDecision(
            _MERGE, _CONFIRMED, "MERGE_COMMIT_PARENTS",
            landed_commits=[merge],
            error_reason="")
    if len(parents) == 1:
        if not is_ancestor(git_path, base, merge):
            return LandingDecision(_UNKNOWN, _UNVERIFIED, "",
                                   error_reason="单父提交不可达基线 SHA")
        message = commit_message(git_path, merge)
        if f"(#{number})" in message:
            return LandingDecision(
                _SQUASH, _CONFIRMED, "SQUASH_SINGLE_PARENT_PR_MESSAGE",
                landed_commits=[merge], error_reason="")
        return _decide_rebase(git_path, base, merge, members)
    return LandingDecision(_UNKNOWN, _UNVERIFIED, "",
                           error_reason=f"合并提交父数为 {len(parents)}，结构异常")


def _decide_rebase(git_path, base, merge, members) -> LandingDecision:
    chain = first_parent_chain(git_path, base, merge) or []
    if not chain:
        return LandingDecision(_UNKNOWN, _UNVERIFIED, "",
                               error_reason="基线到合并 SHA 之间没有第一父链")
    if not members:
        return LandingDecision(
            _REBASE, _UNVERIFIED, "",
            error_reason="缺少 PR 成员提交对照集，无法证明连续落地范围")
    if len(chain) < len(members):
        return LandingDecision(
            _REBASE, _UNVERIFIED, "",
            error_reason=f"第一父链长 {len(chain)} 小于成员数 {len(members)}，"
                         "无法证明连续落地范围")
    # main 可能在基线后推进过：PR 落地提交必须是链末的连续段
    suffix = chain[-len(members):]
    member_patches = {}
    for sha in members:
        patch = commit_patch(git_path, sha)
        if patch is None:
            return LandingDecision(
                _REBASE, _UNVERIFIED, "",
                error_reason="成员提交对象缺失，无法比对补丁")
        member_patches.setdefault(patch, 0)
        member_patches[patch] += 1
    for sha in suffix:
        parents = commit_parents(git_path, sha)
        if parents is None or len(parents) != 1:
            return LandingDecision(
                _REBASE, _UNVERIFIED, "",
                error_reason="落地段包含嵌套合并，无法证明连续落地范围")
        patch = commit_patch(git_path, sha)
        if patch is None or not member_patches.get(patch):
            return LandingDecision(
                _REBASE, _UNVERIFIED, "",
                error_reason="落地提交与成员提交补丁等价性未证实")
        member_patches[patch] -= 1
    return LandingDecision(
        _REBASE, _CONFIRMED, "REBASE_PATCH_EQUIVALENCE",
        landed_commits=list(suffix), error_reason="")
