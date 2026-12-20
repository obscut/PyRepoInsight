"""F04 输入适配（docs/F04-plan.md §1 输入契约）。

原则：
- 正式输入必须来自冻结 F03 结果：TraceRun.state=SUCCESS 且 mode=RESEARCH、
  IssuePREdge.grade=A 且未撤销、Landing.scope_status=CONFIRMED（ROLLBACK 净变更
  范围为空，排除）、Landing.base_sha/head_sha 齐、git_anchor 可核实（本地目录
  存在且锚点 SHA 可 rev-parse）；
- 同一 PR 多个 Issue 只计一次变更但保留全部映射（issue_numbers 去重保序）；
- before_sha = 落地提交首个的第一父（变更前基线），after_sha = 末个落地提交；
- 输入校验失败逐条记录原因（InputResult.rejections），空输入正常结束报零
  有效样本（records=[] 不是错误）；
- 全程离线：不联网、只读 F02/F03 表，绝不写回。
"""
from __future__ import annotations

import hashlib
import json
import subprocess
from dataclasses import dataclass, field
from pathlib import Path
from typing import List, Optional

from analysis.models import (
    IssuePREdge,
    Landing,
    TraceRun,
)
from core import trace_eligibility
from core.trace_git import commit_parents, git_exists

RULE_VERSION = "F04/1.1"


class ChangeInputError(Exception):
    """输入准入失败（整次运行不可用），携带机器可读原因码。"""

    def __init__(self, reason: str, message: str):
        super().__init__(f"[{reason}] {message}")
        self.reason = reason
        self.message = message


@dataclass
class InputRecord:
    """一条合格 F04 输入：一个 PR 的冻结落地边界与 Issue 映射。"""
    pr_number: int
    issue_numbers: List[int]
    base_sha: str
    head_sha: str
    landed_commits: List[str]
    merge_strategy: str
    verification_method: str


@dataclass
class InputResult:
    records: List[InputRecord] = field(default_factory=list)
    # 逐条校验失败记录：{"pr": n, "issue": n, "reason": str}
    rejections: List[dict] = field(default_factory=list)
    git_path: str = ""
    anchor_sha: str = ""


def _rev_parse(git_path: str, ref: str) -> str:
    """离线核实：本地 Git 目录存在且 ref 解析为完整提交对象。"""
    if not git_path or not Path(git_path).exists():
        return ""
    try:
        out = subprocess.run(
            ["git", "-C", git_path, "rev-parse", "--verify", ref],
            capture_output=True, text=True, timeout=30)
        if out.returncode == 0:
            return out.stdout.strip().lower()
    except (OSError, subprocess.TimeoutExpired):
        pass
    return ""


def resolve_anchor(trace_run: TraceRun, git_path_override: str = ""):
    """解析并核实 git_anchor（"PATH@SHA"）；--git 可覆盖 PATH，SHA 必须可核实。

    返回 (git_path, anchor_sha)；失败抛 ChangeInputError。
    """
    anchor = trace_run.git_anchor or ""
    path, _, sha = anchor.rpartition("@")
    if git_path_override:
        path = git_path_override
    if not path or not sha:
        raise ChangeInputError(
            "GIT_ANCHOR_MISSING",
            f"TraceRun {trace_run.id} 缺少 git_anchor（需要 PATH@SHA），无法核实 F04 基线")
    if not Path(path).exists():
        raise ChangeInputError(
            "GIT_ANCHOR_DIR_MISSING",
            f"Git 对象目录不存在：{path}")
    if not _rev_parse(path, f"{sha}^{{commit}}"):
        raise ChangeInputError(
            "GIT_ANCHOR_SHA_INVALID",
            f"Git 目录 {path} 无法 rev-parse 锚点 SHA {sha}")
    return path, sha


def build_input(trace_run: TraceRun, git_path: str = "") -> InputResult:
    """从冻结 TraceRun 收集合格输入记录；逐条失败记录原因，不中断。"""
    if trace_run.state != "SUCCESS":
        raise ChangeInputError(
            "TRACE_RUN_NOT_SUCCESS",
            f"TraceRun {trace_run.id} 状态 {trace_run.state}，非 SUCCESS；"
            f"F04 只接受冻结成功的 F03 结果")
    if trace_run.mode != "RESEARCH":
        raise ChangeInputError(
            "TRACE_RUN_NOT_RESEARCH",
            f"TraceRun {trace_run.id} mode={trace_run.mode}，"
            f"仅 RESEARCH 正式路径可进入 F04 主统计")
    git_path, anchor_sha = resolve_anchor(trace_run, git_path)

    result = InputResult(git_path=git_path, anchor_sha=anchor_sha)

    # F04.1：准入统一由 core.trace_eligibility 判定（与 F03 导出、F05 研究输入同源），
    # 包含 A 级、未撤销、分类明确、Landing CONFIRMED、同一 Issue 唯一 PR 去重。
    evaluation = trace_eligibility.evaluate(trace_run)
    for item in evaluation["excluded"]:
        result.rejections.append(dict(
            pr=item["pr"], issue=item["issue"], reason=item["reason"]))

    by_pr: dict = {}
    for item in evaluation["eligible"]:
        by_pr.setdefault(item.pr, []).append(item)

    for pr_number in sorted(by_pr):
        items = by_pr[pr_number]
        landing = items[0].landing

        def reject_pr(reason: str):
            for it in items:
                result.rejections.append(dict(
                    pr=pr_number, issue=it.issue, reason=reason))

        if not landing.base_sha or not landing.head_sha:
            reject_pr("Landing base_sha/head_sha 不齐，无法界定修复前后边界")
            continue
        if not landing.landed_commits:
            reject_pr("CONFIRMED 但 landed_commits 为空，无落地边界")
            continue
        first = str(landing.landed_commits[0]).lower()
        parents = commit_parents(git_path, first)
        if not parents:
            reject_pr(f"无法确认落地提交首个 {first[:12]} 的第一父（变更前基线）")
            continue
        before = parents[0]
        after = str(landing.landed_commits[-1]).lower()
        if not git_exists(git_path, before):
            reject_pr(f"本地 Git 缺少基线 SHA {before[:12]}")
            continue
        if not git_exists(git_path, after):
            reject_pr(f"本地 Git 缺少落地 SHA {after[:12]}")
            continue
        result.records.append(InputRecord(
            pr_number=pr_number,
            issue_numbers=sorted({it.issue for it in items}),
            base_sha=before, head_sha=after,
            landed_commits=list(landing.landed_commits),
            merge_strategy=landing.merge_strategy,
            verification_method=landing.verification_method))

    result.records.sort(key=lambda r: r.pr_number)
    result.rejections.sort(key=lambda d: (d["pr"], d["issue"], d["reason"]))
    return result


def input_digest(records: List[InputRecord]) -> str:
    """输入指纹：合格记录规范化 JSON 的 SHA-256（同输入同算法版本复用运行）。"""
    payload = json.dumps(
        [dict(pr=r.pr_number, issues=sorted(r.issue_numbers),
              base_sha=r.base_sha, head_sha=r.head_sha,
              landed_commits=list(r.landed_commits),
              merge_strategy=r.merge_strategy,
              verification_method=r.verification_method)
         for r in sorted(records, key=lambda r: r.pr_number)],
        sort_keys=True, ensure_ascii=False, separators=(",", ":"))
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()


def freeze_tool_versions() -> dict:
    """冻结本次运行的工具链版本（口径变更即视为新算法版本）。"""
    import platform
    import radon
    return dict(python=platform.python_version(), radon=radon.__version__)


def open_change_run(trace_run: TraceRun, digest: str):
    """打开（或复用）ChangeAnalysisRun。

    同一 (trace_run, rule_version, input_digest) 复用；SUCCESS 只读（不重建，
    导出字节与首跑一致）；FAILED/RUNNING 残留先清空本运行产物再重建。
    返回 (run, reused)。
    """
    from django.utils import timezone
    from analysis.models import ChangeAnalysisRun

    run, created = ChangeAnalysisRun.objects.get_or_create(
        trace_run=trace_run, rule_version=RULE_VERSION, input_digest=digest,
        defaults=dict(tool_versions=freeze_tool_versions()))
    if not created and run.state == "SUCCESS":
        return run, True
    if not created:
        # 残留/失败运行：清空本运行全部产物后重建（幂等，不触碰 F02/F03 表）
        run.changesets.all().delete()
        run.tool_versions = freeze_tool_versions()
        run.error = ""
        run.state = "RUNNING"
        run.started_at = timezone.now()
        run.save(update_fields=["tool_versions", "error", "state", "started_at"])
    else:
        run.state = "RUNNING"
        run.started_at = timezone.now()
        run.save(update_fields=["state", "started_at"])
    return run, False


def finish_change_run(run, success: bool, error: str = ""):
    from django.utils import timezone
    run.state = "SUCCESS" if success else "FAILED"
    run.error = error
    run.finished_at = timezone.now()
    run.save(update_fields=["state", "error", "finished_at"])
    return run
