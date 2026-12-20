"""F03 输入适配：冻结采集快照的只读准入与清单验证（docs/F03-plan.md §1）。

原则：
- 不联网、不回写 F02 采集表与旧表 qwerty；
- 清单 = collection_manifest 命令导出的 F02 完整性回执（schema "F02-receipt-1"，
  含逐表 SHA-256 摘要与逐页原文摘要）；SHA-256 在首次读取与完成前各复核一次，
  漂移即终止；
- 绝不自动切换到最新 CollectionRun（run id 由调用方显式传入并须与清单一致）；
- research/SUCCESS/四项覆盖为 true/数字 ID 与窗口可核实/页面可回放，方为正式路径；
- PARTIAL、basic、sample 仅允许显式 DIAGNOSTIC 模式，结果不得进入主统计；
- 跨协议或目标归属未知的旧事件不得借用同号对象，列入补采清单。
"""
from __future__ import annotations

import hashlib
import json
import subprocess
from dataclasses import dataclass, field
from pathlib import Path
from typing import Optional

from django.db import models
from django.utils import timezone

from analysis.management.commands.collection_manifest import digest
from analysis.models import (
    CollectionRun,
    GitHubEvent,
    IssueSnapshot,
    PullRequestSnapshot,
    TraceRun,
)
from core import evidence_manifest, raw_payloads

RULE_VERSION = "F03/1.4"
RECEIPT_SCHEMA = "F02-receipt-1"

# 回执中参与漂移复核的表（与 collection_manifest 一致）
RECEIPT_TABLES = (
    "repo_snapshots", "issue_snapshots", "pr_snapshots", "pr_commits",
    "events", "collection_evidence", "stream_coverages",
)


class TraceInputError(Exception):
    """输入准入失败，携带机器可读原因码（输出与测试断言用）。"""

    def __init__(self, reason: str, message: str):
        super().__init__(f"[{reason}] {message}")
        self.reason = reason
        self.message = message


def sha256_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def sha256_file(path) -> str:
    return sha256_bytes(Path(path).read_bytes())


def load_manifest(path, expected_sha256: str) -> dict:
    """读取并校验回执清单：内容哈希必须与预期一致（篡改即终止）。"""
    raw = Path(path).read_bytes()
    actual = sha256_bytes(raw)
    if expected_sha256 and actual != expected_sha256:
        raise TraceInputError(
            "MANIFEST_TAMPERED",
            f"清单 SHA-256 不符：预期 {expected_sha256}，实际 {actual}")
    try:
        manifest = json.loads(raw.decode("utf-8"))
    except (ValueError, UnicodeDecodeError) as exc:
        raise TraceInputError("MANIFEST_INVALID", f"清单不是合法 JSON：{exc}")
    if not isinstance(manifest, dict):
        raise TraceInputError("MANIFEST_INVALID", "清单顶层必须是对象")
    if manifest.get("schema") != RECEIPT_SCHEMA:
        raise TraceInputError(
            "MANIFEST_SCHEMA_UNSUPPORTED",
            f"清单 schema {manifest.get('schema')!r} 不是 {RECEIPT_SCHEMA}")
    return manifest


@dataclass
class Gaps:
    """补采清单：由 F02 新建运行补齐，禁止在分析路径中发请求。

    F03.1 三类（窗口外 PR / 目标缺失事件 / 缺关闭事件）；
    F03.2 追加四类：跨仓引用、引用对象缺失、交叉引用归属未知、
    已删 Fork（head_ref 形如 owner:branch 但 head 仓库信息缺失）。
    """
    out_of_window_prs: list = field(default_factory=list)
    targetless_events: list = field(default_factory=list)
    missing_closing_events: list = field(default_factory=list)
    cross_repo_references: list = field(default_factory=list)
    missing_referenced_objects: list = field(default_factory=list)
    unowned_references: list = field(default_factory=list)
    fork_deleted_prs: list = field(default_factory=list)

    def as_dict(self) -> dict:
        return dict(
            out_of_window_prs=self.out_of_window_prs,
            targetless_events=self.targetless_events,
            missing_closing_events=self.missing_closing_events,
            cross_repo_references=self.cross_repo_references,
            missing_referenced_objects=self.missing_referenced_objects,
            unowned_references=self.unowned_references,
            fork_deleted_prs=self.fork_deleted_prs,
        )

    def is_empty(self) -> bool:
        return not (self.out_of_window_prs or self.targetless_events
                    or self.missing_closing_events or self.cross_repo_references
                    or self.missing_referenced_objects or self.unowned_references
                    or self.fork_deleted_prs)


class FrozenCollection:
    """对一次冻结 CollectionRun 的只读视图 + 回执清单准入校验。"""

    def __init__(self, run: CollectionRun, receipt: dict, mode: str):
        self.run = run
        self.receipt = receipt
        self.mode = mode
        self._fingerprint: Optional[dict] = None

    # ------------------------------------------------------------------
    # 准入校验
    # ------------------------------------------------------------------
    def validate(self) -> Gaps:
        r = self.receipt
        if r.get("run_id") != self.run.id:
            raise TraceInputError(
                "MANIFEST_RUN_MISMATCH",
                f"清单 run_id={r.get('run_id')} 与请求运行 {self.run.id} 不符")
        if r.get("repository") != self.run.repository.slug:
            raise TraceInputError(
                "REPO_IDENTITY_MISMATCH",
                f"清单仓库 {r.get('repository')!r} 与运行 {self.run.repository.slug} 不符")
        if (r.get("github_id") is not None
                and self.run.repository.github_id is not None
                and int(r["github_id"]) != self.run.repository.github_id):
            raise TraceInputError(
                "REPO_IDENTITY_MISMATCH",
                f"清单数字 ID {r['github_id']} 与运行 {self.run.repository.github_id} 不符")
        # 清单必须与运行当前状态一致（清单过期即拒绝，绝不静默切换）
        if r.get("state") != self.run.state:
            raise TraceInputError(
                "MANIFEST_STALE",
                f"清单状态 {r.get('state')!r} 与运行当前 {self.run.state} 不符")
        if r.get("profile") and r.get("profile") != self.run.profile:
            raise TraceInputError(
                "PROFILE_MISMATCH",
                f"清单 Profile {r.get('profile')!r} 与运行 {self.run.profile!r} 不符")

        # 协议：清单、运行记录、当前采集器协议三者一致（F02 落库为
        # _protocol_hash() 的 SHA-256 形态），跨协议拒绝
        protocol = r.get("protocol_hash", "")
        from core.collector import _protocol_hash
        expected = _protocol_hash()
        if protocol != expected or self.run.protocol_hash != expected:
            raise TraceInputError(
                "PROTOCOL_MISMATCH",
                f"清单协议 {protocol!r} / 运行 {self.run.protocol_hash!r} "
                f"/ 当前 {expected!r} 不一致")
        if r.get("api_version") and r["api_version"] != self.run.api_version:
            raise TraceInputError(
                "API_VERSION_MISMATCH",
                f"清单 API 版本 {r['api_version']} 与运行 {self.run.api_version} 不符")

        # 窗口可核实：清单窗口必须与运行完全一致（回执经 str() 序列化，解析后比较）
        from django.utils.dateparse import parse_datetime
        r_window = r.get("window")
        r_start = parse_datetime(r_window[0]) if r_window and r_window[0] else None
        r_end = parse_datetime(r_window[1]) if r_window and r_window[1] else None
        if (r_start != self.run.window_start) or (r_end != self.run.window_end):
            raise TraceInputError(
                "WINDOW_MISMATCH",
                f"清单窗口 {r_window} 与运行窗口 "
                f"[{self.run.window_start}, {self.run.window_end}] 不符")

        # 状态与 Profile 准入
        state = self.run.state
        profile = self.run.profile
        if self.mode == "RESEARCH":
            if state != "SUCCESS":
                raise TraceInputError(
                    "RUN_NOT_SUCCESS",
                    f"正式路径要求 SUCCESS，实际 {state}；"
                    f"PARTIAL/basic/sample 仅允许显式 DIAGNOSTIC")
            if profile != "research":
                raise TraceInputError(
                    "PROFILE_NOT_RESEARCH",
                    f"正式路径要求 research，实际 {profile!r}")
        else:  # DIAGNOSTIC
            if state not in ("SUCCESS", "PARTIAL"):
                raise TraceInputError(
                    "RUN_STATE_UNUSABLE", f"诊断模式不接受状态 {state}")
            if profile not in ("research", "basic", "sample"):
                raise TraceInputError(
                    "PROFILE_UNKNOWN", f"未知 Profile {profile!r}")

        # 四项覆盖：正式路径全部为 true，且清单与库表一致
        cov = getattr(self.run, "coverage", None)
        if cov is None:
            raise TraceInputError("COVERAGE_MISSING", "运行缺少 CollectionCoverage")
        actual = {attr: getattr(cov, attr) for attr in (
            "execution_success", "scope_complete",
            "population_complete", "evidence_complete")}
        if r.get("coverage") != actual:
            raise TraceInputError(
                "COVERAGE_MISMATCH",
                f"清单 coverage {r.get('coverage')} 与库表 {actual} 不符")
        if self.mode == "RESEARCH" and not all(actual.values()):
            raise TraceInputError(
                "COVERAGE_NOT_COMPLETE",
                f"{actual}，正式路径要求全部为 true")

        # 页面原文可回放：回执逐页摘要必须能读回一致字节
        bad_pages = []
        for page in r.get("pages", []):
            sha = page.get("sha256", "")
            location = f"file:{sha}.bin"
            if (not sha or not raw_payloads.verify(location)):
                bad_pages.append(
                    (page.get("stream"), page.get("target"), page.get("index")))
        if bad_pages:
            raise TraceInputError(
                "PAYLOAD_NOT_REPLAYABLE",
                f"{len(bad_pages)} 个审计页原始响应不可回放，"
                f"示例：{bad_pages[:3]}")

        self.check_receipt()
        # 逐对象核对：事件目标归属缺失列入补采清单
        gaps = Gaps()
        for ev in GitHubEvent.objects.filter(run=self.run):
            if not ev.target_kind or ev.target_number is None:
                gaps.targetless_events.append(
                    dict(source_id=ev.source_id, type=ev.type,
                         reason="目标归属未知，禁止借用同号对象"))
        if self.run.window_start or self.run.window_end:
            cond = models.Q()
            if self.run.window_start:
                cond |= models.Q(created_at__lt=self.run.window_start)
            if self.run.window_end:
                cond |= models.Q(created_at__gt=self.run.window_end)
            qs = PullRequestSnapshot.objects.filter(run=self.run).filter(cond)
            for pr in qs:
                gaps.out_of_window_prs.append(
                    dict(number=pr.number, created_at=pr.created_at.isoformat(),
                         reason="PR 创建时间在窗口外，需新建采集运行补采"))
        # F03.2: 已删 Fork——head_ref 形如 owner:branch（fork 分支命名规则）
        # 但 head 仓库信息缺失（head.repo 为 null），落地范围验证需人工复核。
        for pr in PullRequestSnapshot.objects.filter(run=self.run).filter(
                head_repository_id__isnull=True).exclude(head_ref=""):
            if ":" in pr.head_ref:
                gaps.fork_deleted_prs.append(dict(
                    number=pr.number, head_ref=pr.head_ref,
                    reason="PR 来源为 fork 但 head 仓库信息缺失（fork 可能已删除），"
                           "落地范围验证需人工复核"))
        gaps.missing_closing_events = self._missing_closing_events()
        return gaps

    def _missing_closing_events(self) -> list:
        """已关闭但时间线无 closed/reopened 事件的 Issue（补采清单候选）。"""
        event_types = set(
            GitHubEvent.objects.filter(run=self.run, target_kind="issue")
            .values_list("target_number", "type"))
        closed_issues = IssueSnapshot.objects.filter(
            run=self.run, is_pull_request=False, closed_at__isnull=False)
        missing = []
        for issue in closed_issues:
            if (issue.number, "closed") not in event_types and \
                    (issue.number, "reopened") not in event_types:
                missing.append(dict(
                    number=issue.number,
                    reason="Issue 已关闭但时间线缺少 closed/reopened 事件"))
        return missing

    # ------------------------------------------------------------------
    # 漂移复核（完成前必须重验）
    # ------------------------------------------------------------------
    def check_receipt(self):
        from analysis.management.commands.collection_manifest import snapshot
        from django.core.management.base import CommandError
        try:
            actual = json.loads(json.dumps(snapshot(self.run.pk), default=str))
        except CommandError as exc:
            raise TraceInputError("PAYLOAD_NOT_REPLAYABLE", str(exc)) from exc
        if actual != self.receipt:
            raise TraceInputError("MANIFEST_STALE", "清单与当前数据、覆盖率或页摘要不一致")

    def fingerprint(self) -> dict:
        """内容指纹：回执逐表 SHA-256 摘要 + 审计页摘要（重算，与清单无关）。

        F03/1.2：补采证据表 ClosingEvidence 不进入 F02 回执 schema
        （协议冻结），但纳入本地漂移指纹，防止运行中途补采数据漂移；
        F03/1.3：另有独立证据清单摘要（evidence_manifest.digest）进入运行身份。
        """
        out = {}
        for name in RECEIPT_TABLES:
            out[name] = digest(getattr(self.run, name).all())
        out["pages"] = digest(self.run.pages.all())
        from analysis.models import ClosingEvidence
        out["closing_evidences"] = digest(ClosingEvidence.objects.filter(
            run=self.run))
        return out

    def check_drift(self, captured: dict) -> None:
        now = self.fingerprint()
        if now != captured:
            raise TraceInputError(
                "INPUT_DRIFTED",
                f"运行中途数据漂移：开始 {captured} 现为 {now}，终止")


class TraceContext:
    """一次 F03 分析会话：准入 → 运行 → 完成前复核 → 终态。

    同一输入（采集运行 × 清单哈希 × 规则版本）复用同一 TraceRun；
    SUCCESS 结果只读，重复执行不产生新行、不修改任何 F02 表。
    """

    def __init__(self, collection_run_id: int, manifest_path,
                 expected_sha256: str, git_path: str = "",
                 git_anchor: str = "", mode: str = "RESEARCH"):
        self.collection_run_id = collection_run_id
        self.manifest_path = manifest_path
        self.expected_sha256 = expected_sha256
        self.git_path = git_path
        self.git_anchor_sha = git_anchor
        self.mode = mode
        self.receipt: Optional[dict] = None
        self.frozen: Optional[FrozenCollection] = None
        self.trace_run: Optional[TraceRun] = None
        self.gaps: Optional[Gaps] = None
        self._fp: Optional[dict] = None

    # ------------------------------------------------------------------
    def begin(self) -> TraceRun:
        """准入并打开（或复用）TraceRun；返回 trace_run。"""
        self.receipt = load_manifest(self.manifest_path, self.expected_sha256)
        run = CollectionRun.objects.filter(id=self.collection_run_id).first()
        if run is None:
            raise TraceInputError(
                "RUN_NOT_FOUND", f"采集运行 {self.collection_run_id} 不存在")
        self.frozen = FrozenCollection(run, self.receipt, self.mode)
        self.gaps = self.frozen.validate()

        # F03/1.3（P0-02）：补采证据清单摘要进入运行身份。
        # 同一 F02 回执 + 不同补采结果 → 不同 TraceRun，互不复用、不覆盖历史运行。
        evidence_sha = evidence_manifest.digest(run)
        self.trace_run, created = TraceRun.objects.get_or_create(
            collection_run=run,
            manifest_sha256=sha256_file(self.manifest_path),
            evidence_manifest_sha256=evidence_sha,
            rule_version=RULE_VERSION,
            defaults=dict(git_anchor=self._git_anchor(), mode=self.mode))
        if not created and self.trace_run.state == "FAILED" and self.trace_run.git_anchor != self._git_anchor():
            raise TraceInputError("GIT_ANCHOR_CONFLICT", "重试不得更换原 Git 锚点")
        if self.trace_run.state == "SUCCESS":
            raise TraceInputError(
                "TRACE_RUN_READONLY",
                "该输入已有 SUCCESS 结果，只读；不得重复执行")
        if not created and self.trace_run.mode != self.mode:
            raise TraceInputError(
                "MODE_CONFLICT",
                f"既有 TraceRun mode={self.trace_run.mode} 与请求 {self.mode} 冲突")
        self.trace_run.state = "RUNNING"
        self.trace_run.started_at = timezone.now()
        self.trace_run.save(update_fields=["state", "started_at"])
        self._fp = self.frozen.fingerprint()
        return self.trace_run

    def finish(self, success: bool, error: str = "") -> TraceRun:
        """完成前复核清单与数据指纹，漂移即终止并置 FAILED。"""
        assert self.trace_run is not None and self.frozen is not None
        try:
            load_manifest(self.manifest_path, self.trace_run.manifest_sha256)
            self.frozen.check_drift(self._fp)
            self.frozen.check_receipt()
            if evidence_manifest.digest(self.frozen.run) != \
                    self.trace_run.evidence_manifest_sha256:
                raise TraceInputError(
                    "INPUT_DRIFTED", "补采证据清单摘要与运行开始时不一致，终止")
        except TraceInputError as exc:
            self.trace_run.state = "FAILED"
            self.trace_run.error = f"完成前复核失败：{exc}"
            self.trace_run.finished_at = timezone.now()
            self.trace_run.save(update_fields=["state", "error", "finished_at"])
            raise
        self.trace_run.state = "SUCCESS" if success else "FAILED"
        self.trace_run.error = error
        self.trace_run.finished_at = timezone.now()
        self.trace_run.save(update_fields=["state", "error", "finished_at"])
        return self.trace_run

    def abort(self, error: str) -> None:
        """中途失败终止：仅当 begin 已完成（指纹已捕获）才改写 RUNNING 终态；
        begin 失败或已有终态时不动 TraceRun。"""
        if self.trace_run is None or self._fp is None:
            return
        if self.trace_run.state != "RUNNING":
            return
        try:
            self.finish(False, error)
        except TraceInputError:
            pass

    # ------------------------------------------------------------------
    def _git_anchor(self) -> str:
        if not self.git_path:
            return ""
        sha = self.git_anchor_sha
        if not sha:
            # 未显式锚定：解析本地仓库当前 HEAD（首次运行时记录，供 F04 复现）
            sha = self._git_rev_parse("HEAD")
        if not sha or not self._git_rev_parse(f"{sha}^{{commit}}"):
            raise TraceInputError(
                "GIT_ANCHOR_INVALID",
                f"Git 对象目录 {self.git_path} 无法核实锚点 SHA {sha}")
        return f"{self.git_path}@{sha}"

    def _git_rev_parse(self, ref: str) -> str:
        """离线核实：本地 Git 目录存在且 ref 解析为完整提交对象。"""
        if not Path(self.git_path).exists():
            return ""
        try:
            out = subprocess.run(
                ["git", "-C", self.git_path, "rev-parse", "--verify", ref],
                capture_output=True, text=True, timeout=30)
            if out.returncode == 0:
                return out.stdout.strip()
        except (OSError, subprocess.TimeoutExpired):
            pass
        return ""
