"""F08 阶段适配器：把 F02–F06 既有命令/核心函数封装为统一 stage 调用。

设计要点：
- 每个阶段输入 = job 规范参数 + 上游产物（ctx.outputs / ctx.upstream_ids）；
  输出 = StageResult（输出摘要 digest、产物字典、上游 ID、是否部分完成）。
- 错误分类：适配器抛 :class:`StageFailure`，携带机器可读 code：
  - `RATE_LIMITED`：触发 GitHub 限流，任务转 WAITING_RATE_LIMIT 并按 retry_at 延后；
  - `COLLECT_BINDING_MISMATCH`：重试恢复时绑定的采集运行身份不一致；
  - `ANCHOR_MISMATCH`：锚点在阶段间/快照间不一致；
  - `VALIDATE_FAILED` / `HISTORY_MISSING`：转正复核不通过；
  - 其他 code（如 `PREPARE_FAILED`、`TRACE_INPUT`）：任务 FAILED（脱敏）。
- 联网阶段（PREPARE/COLLECT/EVIDENCE）仅在 ANALYZE 显式提交时调用；
  REGISTER/EXPORT/HISTORY 不初始化 GitHub 客户端。
- 上下文（git_path、anchor_sha、各 run_id、receipt_path、产物目录）由 pipeline
  持久化到步骤记录，跨进程恢复；适配器只从执行上下文取 run_id，不从 job.spec 读。
- 可测试性：pipeline 接受注入 adapter；离线测试用桩/离线适配器，不联网、不读 var/。
"""
from __future__ import annotations

import json
import shutil
import uuid
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Dict, Optional

from django.conf import settings
from django.utils import timezone as dj_tz

from analysis.models import (
    AnalysisSnapshot, Artifact, CollectionRun, PipelineStep, TraceRun,
)
from analysis.services import contracts as C
from analysis.services import collection_runs as collect_runs
from analysis.services import snapshots as snapshot_service
from analysis.services import storage
from analysis.services.readers import read_json

# 可恢复复用的采集运行状态（SUCCESS 视为已完成，FAILED/CANCELLED 终止）
_RECOVERABLE_COLLECT_STATES = {
    "PENDING", "RUNNING", "WAITING_RATE_LIMIT", "PAUSED", "PARTIAL", "SUCCESS",
}
_TERMINATED_COLLECT_STATES = {"FAILED", "CANCELLED"}


class StageFailure(Exception):
    """阶段执行失败：code/message/partial/retry_at 由 pipeline 落库。"""

    def __init__(self, code: str, message: str, *, partial: bool = False,
                 retry_at: Optional[datetime] = None):
        super().__init__(message)
        self.code = code
        self.message = message
        self.partial = partial
        self.retry_at = retry_at


class StageResult:
    """单个阶段的成功结果。"""

    def __init__(self, output_digest: str, outputs: Optional[Dict[str, Any]] = None,
                 upstream_ids: Optional[Dict[str, Any]] = None,
                 partial: bool = False):
        self.output_digest = output_digest
        self.outputs = outputs or {}
        self.upstream_ids = upstream_ids or {}
        self.partial = partial


class RunContext:
    """一次任务执行的上下文：工作目录、上游产物与运行 ID 在阶段间累积。"""

    def __init__(self, workspace: Path):
        self.workspace = workspace
        self.outputs: Dict[str, Any] = {}
        self.upstream_ids: Dict[str, Any] = {}
        self.digests: Dict[str, str] = {}
        self.snapshot: Optional[AnalysisSnapshot] = None
        self.extra: Dict[str, Any] = {}

    def set_output(self, stage: str, value: Any, *, digest: str = "") -> None:
        self.outputs[stage] = value
        if digest:
            self.digests[stage] = digest

    def record_upstream(self, stage: str, ids: Dict[str, Any]) -> None:
        self.upstream_ids[stage] = ids


def serialize_context(ctx: RunContext) -> Dict[str, Any]:
    """把执行上下文快照化为可落库的 JSON（步骤恢复用，含本阶段 outputs/快照 ID）。"""
    return {
        "extra": dict(ctx.extra),
        "upstream_ids": dict(ctx.upstream_ids),
        "outputs": dict(ctx.outputs),
        "digests": dict(ctx.digests),
        "snapshot_id": str(ctx.snapshot.id) if ctx.snapshot else None,
    }


def restore_context(ctx: RunContext, persisted: Dict[str, Any]) -> None:
    """从步骤持久化记录恢复上下文（extra/upstream_ids/outputs/digests/快照）。"""
    ctx.extra.update(persisted.get("extra") or {})
    ctx.upstream_ids.update(persisted.get("upstream_ids") or {})
    ctx.outputs.update(persisted.get("outputs") or {})
    ctx.digests.update(persisted.get("digests") or {})
    snap_id = persisted.get("snapshot_id")
    if snap_id and ctx.snapshot is None:
        ctx.snapshot = AnalysisSnapshot.objects.filter(pk=snap_id).first()


# ----------------------------------------------------------------------
# 工具
# ----------------------------------------------------------------------
def _workspace_dir() -> Path:
    root = Path(settings.PYREPO_WORKSPACE_DIR)
    root.mkdir(parents=True, exist_ok=True)
    return root


def _slug_parts(repo_slug: str) -> tuple[str, str]:
    owner, _, name = repo_slug.partition("/")
    return owner, name


def _rate_limit_retry_at(exc: Exception) -> Optional[datetime]:
    reset_at = getattr(exc, "reset_at", None)
    if reset_at is None:
        return dj_tz.now() + timedelta(seconds=30)
    try:
        return datetime.fromtimestamp(float(reset_at), tz=timezone.utc)
    except (TypeError, ValueError, OSError):
        return dj_tz.now() + timedelta(seconds=30)


def _safe_msg(exc: Exception) -> str:
    msg = str(exc)
    if len(msg) > 300:
        msg = msg[:300] + "…"
    return f"{type(exc).__name__}: {msg}"


def _ensure_lease(ctx: RunContext) -> None:
    """F08.3 BUG-02：若上下文带租约守卫，写库/发布前必须确认租约仍属于自己。"""
    guard = getattr(ctx, "lease_guard", None)
    if guard is not None and not guard():
        raise StageFailure("LEASE_LOST", "任务租约已失效，停止执行")


def _scan_export_files(root: Path) -> list:
    """扫描目录内全部常规文件（相对路径/字节数/SHA-256），用于产物一致性复核。"""
    files = []
    if not root.is_dir():
        return files
    for f in sorted(root.rglob("*")):
        if f.is_file():
            data = f.read_bytes()
            files.append({"name": f.relative_to(root).as_posix(),
                          "bytes": len(data), "sha256": C.sha256_bytes(data)})
    return files


def _check_collect_binding(run: CollectionRun, job, bound: Dict[str, Any]) -> None:
    """校验重试恢复时绑定的采集运行与任务身份完全一致。

    比对仓库/窗口/Profile/状态，以及持久化绑定记录中的 protocol_hash、
    config_summary；SUCCESS 但协议哈希为空视为数据不完整，按不可恢复拒绝。
    """
    if run.repository.slug != job.repo:
        raise StageFailure("COLLECT_BINDING_MISMATCH", "采集运行仓库与任务不一致")
    if C.iso_utc(run.window_start) != C.iso_utc(job.window_start) or \
            C.iso_utc(run.window_end) != C.iso_utc(job.window_end):
        raise StageFailure("COLLECT_BINDING_MISMATCH", "采集运行窗口与任务不一致")
    if (run.profile or "") != (job.profile or ""):
        raise StageFailure("COLLECT_BINDING_MISMATCH", "采集运行 Profile 与任务不一致")
    if run.state in _TERMINATED_COLLECT_STATES:
        raise StageFailure("COLLECT_BINDING_MISMATCH",
                           f"采集运行已终止（{run.state}），不可恢复")
    if run.state == "SUCCESS" and not (run.protocol_hash or ""):
        raise StageFailure("COLLECT_BINDING_MISMATCH",
                           "采集运行已完成但协议哈希为空，数据不完整，不可恢复")
    if bound.get("protocol_hash") is not None and \
            str(run.protocol_hash or "") != str(bound["protocol_hash"] or ""):
        raise StageFailure("COLLECT_BINDING_MISMATCH",
                           "采集运行协议哈希与绑定记录不一致")
    if bound.get("config_summary") is not None and \
            str(run.config_summary or "") != str(bound["config_summary"] or ""):
        raise StageFailure("COLLECT_BINDING_MISMATCH",
                           "采集运行配置摘要与绑定记录不一致")
    # 当前采集器协议/配置摘要一致性：跨协议或配置漂移不可恢复
    from core.collector import _protocol_hash
    if run.protocol_hash != _protocol_hash():
        raise StageFailure("COLLECT_BINDING_MISMATCH",
                           "采集运行研究协议版本与当前协议不一致")
    expected_config = collect_runs._expected_config(
        run.repository.slug, run.profile or "research",
        run.window_start, run.window_end)
    if run.config_summary != expected_config:
        raise StageFailure("COLLECT_BINDING_MISMATCH",
                           "采集运行配置摘要与当前配置不一致")


# ----------------------------------------------------------------------
# 真实适配器（联网阶段走核心函数；离线/只读阶段走服务层）
# ----------------------------------------------------------------------
class RealAdapter:
    """对接 F02–F06 既有实现的默认适配器。

    每个方法签名为 ``run_<stage>(job, ctx) -> StageResult``；pipeline 按 stage 名
    分发。控制逻辑（绑定/恢复校验、ctx 写入、anchor 读取与传递、guard、digest、
    暂存/复核/发布）保留在本类；真正的外部动作（拉取仓库、采集、证据、TRACE 链路、
    CHANGES 分析、报告生成、历史生成）委托给可注入协作者，默认即现有真实 core
    实现，无参 ``RealAdapter()`` 行为不变。
    """

    def __init__(self, *, fetch_repo=None, collect_repo=None,
                 evidence_client=None, evidence_collector_factory=None,
                 receipt_builder=None, trace_context_factory=None,
                 trace_actions=None, change_actions=None, report_runner=None,
                 history_fn=None, github_client=None):
        self._fetch_repo = fetch_repo
        self._collect_repo = collect_repo
        self._github_client = github_client
        self._evidence_client = evidence_client
        self._evidence_collector_factory = evidence_collector_factory
        self._receipt_builder = receipt_builder
        self._trace_context_factory = trace_context_factory
        self._trace_actions = trace_actions or {}
        self._change_actions = change_actions or {}
        self._report_runner = report_runner
        self._history_fn = history_fn
        # 经真实代码路径执行过的阶段名（测试断言用）
        self.calls: List[str] = []

    def run_stage(self, job, stage: str, ctx: RunContext) -> StageResult:
        self.calls.append(stage)
        _ensure_lease(ctx)
        method = getattr(self, f"run_{stage.lower()}", None)
        if method is None:
            raise StageFailure("STAGE_UNKNOWN", f"未知阶段：{stage}")
        return method(job, ctx)

    # -- PREPARE：固定默认分支 SHA 与 Git 对象位置 --------------------
    def run_prepare(self, job, ctx: RunContext) -> StageResult:
        from core.fetchrepo import fetch_repository, FetchRepoError

        owner, name = _slug_parts(job.repo)
        dest = ctx.workspace / job.repo.replace("/", "__")
        fetch = self._fetch_repo or fetch_repository
        try:
            result = fetch(owner, name, str(dest))
        except FetchRepoError as exc:
            raise StageFailure("PREPARE_FAILED", _safe_msg(exc)) from exc
        ctx.extra["git_path"] = result["path"]
        ctx.extra["anchor_sha"] = result["anchor_sha"]
        digest = C.digest_obj({"path": result["path"], "anchor": result["anchor_sha"]})
        return StageResult(output_digest=digest, outputs=result,
                           upstream_ids={"git_path": result["path"]})

    # -- COLLECT：绑定本次任务的 CollectionRun（禁止最近未完成推断） --
    def run_collect(self, job, ctx: RunContext) -> StageResult:
        from core.collector import collect_repository
        from core.github_client import RateLimited

        owner, name = _slug_parts(job.repo)
        bound = ctx.upstream_ids.get("COLLECT") or {}
        collection_run_id = bound.get("collection_run_id")
        if collection_run_id is not None:
            run = CollectionRun.objects.filter(pk=collection_run_id).first()
            if run is None:
                raise StageFailure("COLLECT_BINDING_MISMATCH", "绑定的采集运行不存在")
            _check_collect_binding(run, job, bound)
        else:
            run = collect_runs.create_collection_run(
                job.repo, profile=job.profile or "research",
                window_start=job.window_start, window_end=job.window_end)
            binding = {
                "collection_run_id": run.pk, "repo": run.repository.slug,
                "window_start": C.iso_utc(job.window_start),
                "window_end": C.iso_utc(job.window_end),
                "profile": run.profile or "",
                "protocol_hash": run.protocol_hash,
                "config_summary": run.config_summary,
            }
            ctx.record_upstream("COLLECT", binding)
            # 绑定即时落库：进程崩溃 / RATE_LIMITED / FAILED 后恢复仍能读回同一运行
            self._flush_context_to_step(job, "COLLECT", ctx)

        collect = self._collect_repo
        try:
            if collect is not None:
                summary = collect(run, owner, name)
            elif self._github_client is not None:
                summary = collect_repository(run, owner, name,
                                             client=self._github_client)
            else:
                summary = collect_repository(run, owner, name)
        except RateLimited as exc:
            raise StageFailure("RATE_LIMITED", "触发 GitHub 限流，等待恢复",
                               retry_at=_rate_limit_retry_at(exc)) from exc
        if run.state in _TERMINATED_COLLECT_STATES:
            raise StageFailure("COLLECT_FAILED", f"采集未完成：state={run.state}")

        # 采集后回填协议/配置到绑定记录（协作者可能在 run 上写入这些字段）
        binding = ctx.upstream_ids["COLLECT"]
        binding["protocol_hash"] = run.protocol_hash
        binding["config_summary"] = run.config_summary
        digest = C.digest_obj({"run": run.pk, "state": run.state, "binding": binding})
        return StageResult(output_digest=digest, outputs=summary, upstream_ids=binding)

    @staticmethod
    def _flush_context_to_step(job, stage: str, ctx: RunContext) -> None:
        """把当前 RUNNING 步骤的上下文绑定立即落库（崩溃/限流前可恢复）。"""
        step = PipelineStep.objects.filter(
            job=job, stage=stage, state="RUNNING").order_by(
            "-attempt", "-updated").first()
        if step is not None:
            step.upstream_ids = serialize_context(ctx)
            step.save(update_fields=["upstream_ids", "updated"])

    # -- EVIDENCE：补采 GraphQL 直接关闭证据 --------------------------
    def run_evidence(self, job, ctx: RunContext) -> StageResult:
        from core.evidence_collect import ClosingEvidenceCollector
        from core.github_client import GitHubClient, RateLimited

        collection_run_id = ctx.upstream_ids.get("COLLECT", {}).get("collection_run_id")
        if collection_run_id is None:
            raise StageFailure("EVIDENCE_INPUT_MISSING", "缺少上游采集运行 ID")
        run = CollectionRun.objects.get(pk=collection_run_id)
        owner, name = _slug_parts(job.repo)
        client = self._evidence_client or self._github_client or GitHubClient()
        factory = self._evidence_collector_factory or (
            lambda c, r: ClosingEvidenceCollector(c, r))
        collector = factory(client, run)
        try:
            stats = collector.collect(owner, name)
        except RateLimited as exc:
            raise StageFailure("RATE_LIMITED", "触发限流（证据补采）",
                               retry_at=_rate_limit_retry_at(exc)) from exc
        digest = C.digest_obj({"run": run.pk, "evidence": stats.get("evidence")})
        return StageResult(output_digest=digest, outputs=stats,
                           upstream_ids={"collection_run_id": run.pk})

    # -- FREEZE：采集回执 + 证据清单，分别保存摘要；锚点贯穿 ------------
    def run_freeze(self, job, ctx: RunContext) -> StageResult:
        from core import evidence_manifest
        from django.core.management.base import CommandError

        collection_run_id = ctx.upstream_ids.get("COLLECT", {}).get("collection_run_id")
        run = CollectionRun.objects.get(pk=collection_run_id)
        receipt_builder = self._receipt_builder or _collection_receipt
        try:
            receipt = receipt_builder(run)
        except CommandError as exc:
            raise StageFailure("FREEZE_FAILED", f"回执生成失败：{exc}") from exc
        evidence_bytes = evidence_manifest.dump(run)
        evidence_digest = C.sha256_bytes(evidence_bytes)
        receipt_path = ctx.workspace / f"receipt-{run.pk}.json"
        body = receipt["body"]
        receipt_path.write_bytes(body)
        # 写盘字节必须 == 摘要输入字节；以实际字节复核
        receipt_sha256 = C.sha256_bytes(body)
        if receipt.get("sha256") and receipt["sha256"] != receipt_sha256:
            raise StageFailure("FREEZE_FAILED", "回执摘要与写出字节不一致")
        ctx.extra["anchor_sha"] = ctx.extra.get("anchor_sha", "")
        ctx.record_upstream("FREEZE", {
            "collection_run_id": run.pk,
            "receipt_path": str(receipt_path),
            "receipt_sha256": receipt_sha256,
            "evidence_manifest_sha256": evidence_digest,
        })
        digest = C.digest_obj({
            "receipt": receipt_sha256, "evidence": evidence_digest,
            "anchor_sha": ctx.extra["anchor_sha"]})
        # body 是写盘字节，不进入持久化上下文（避免 bytes 序列化失败）；
        # 回执快照含 window/started_at 等 datetime（默认 str 序列化），
        # 转入步骤上下文前做同样的 JSON 归一化，避免 JSONField 写入 TypeError。
        receipt_public = json.loads(json.dumps(
            {k: v for k, v in receipt.items() if k != "body"}, default=str))
        return StageResult(output_digest=digest, outputs={
            "receipt": receipt_public, "receipt_path": str(receipt_path),
            "evidence_manifest_sha256": evidence_digest})

    # -- TRACE：F03 离线关联（显式传入冻结锚点，不重解析 HEAD） --------
    def _reexport_trace_readonly(self, job, ctx: RunContext, upstream: Dict[str, Any],
                                 collection_run_id, anchor_sha: str,
                                 trace_run: TraceRun) -> StageResult:
        """F08.3 BUG-01：既有 SUCCESS TraceRun 的只读重新导出恢复。

        - 不新建/不修改 TraceRun，不重跑采集/关联/落地/分级；
        - 先校验冻结输入（回执、补采证据摘要、DB 回执、锚点）未漂移，漂移即拒绝；
        - 从已冻结 DB 记录重新生成与首次导出一致的四个文件，并与原始产物清单
          逐文件核对字节与摘要。
        """
        from core.trace_input import (
            FrozenCollection, TraceInputError, load_manifest, sha256_file,
        )
        from core import evidence_manifest, trace_report
        from core.trace_input import RULE_VERSION as _RULE_VERSION

        if trace_run.state != "SUCCESS":
            raise StageFailure("TRACE_INPUT", "既有 TraceRun 非 SUCCESS，不能只读重导出")
        if trace_run.collection_run_id != collection_run_id:
            raise StageFailure("TRACE_INPUT", "冻结输入发生漂移，拒绝恢复：采集运行不一致，请新建任务")
        try:
            run = CollectionRun.objects.get(pk=collection_run_id)
        except CollectionRun.DoesNotExist as exc:
            raise StageFailure("TRACE_INPUT", "冻结输入发生漂移，拒绝恢复：采集运行不存在，请新建任务") from exc
        if trace_run.rule_version != _RULE_VERSION or trace_run.mode != "RESEARCH":
            raise StageFailure("TRACE_INPUT", "冻结输入发生漂移，拒绝恢复：规则版本或模式不一致，请新建任务")
        git_path = ctx.extra.get("git_path", "")
        expected_anchor = f"{git_path}@{anchor_sha}" if (git_path or anchor_sha) else ""
        if (trace_run.git_anchor or "") != expected_anchor:
            raise StageFailure("TRACE_INPUT", "冻结输入发生漂移，拒绝恢复：冻结锚点与既有 TraceRun 不一致，请新建任务")

        expected_sha = upstream.get("receipt_sha256", "") or ""
        if expected_sha and expected_sha != trace_run.manifest_sha256:
            raise StageFailure("TRACE_INPUT", "冻结输入发生漂移，拒绝恢复：清单摘要与既有 TraceRun 不一致，请新建任务")
        manifest_path = upstream.get("receipt_path", "")
        try:
            if manifest_path and Path(manifest_path).is_file():
                if sha256_file(manifest_path) != trace_run.manifest_sha256:
                    raise StageFailure(
                        "TRACE_INPUT",
                        "冻结输入发生漂移，拒绝恢复：清单文件摘要与既有 TraceRun 不一致，请新建任务")
                receipt = load_manifest(manifest_path, trace_run.manifest_sha256)
            else:
                # 清单文件缺失：只读从 DB 重建；必须与冻结摘要逐字节一致
                from analysis.management.commands import collection_manifest as cm
                body = cm.serialize_receipt(cm.snapshot(run.pk))
                if C.sha256_bytes(body) != trace_run.manifest_sha256:
                    raise StageFailure(
                        "TRACE_INPUT",
                        "冻结输入发生漂移，拒绝恢复：清单文件缺失且数据库回执已变化，请新建任务")
                receipt = json.loads(body.decode("utf-8"))
        except StageFailure:
            raise
        except TraceInputError as exc:
            raise StageFailure(
                "TRACE_INPUT", f"冻结输入发生漂移，拒绝恢复：{_safe_msg(exc)}；请新建任务") from exc

        try:
            evidence_sha = evidence_manifest.digest(run)
        except Exception as exc:
            raise StageFailure(
                "TRACE_INPUT", f"冻结输入校验失败，拒绝恢复：{_safe_msg(exc)}") from exc
        if evidence_sha != trace_run.evidence_manifest_sha256:
            raise StageFailure(
                "TRACE_INPUT",
                "冻结输入发生漂移，拒绝恢复：补采证据清单摘要与既有 TraceRun 不一致，请新建任务")

        try:
            frozen = FrozenCollection(run, receipt, trace_run.mode)
            gaps = frozen.validate()  # 复核回执与当前 DB 一致、审计页可回放
        except TraceInputError as exc:
            raise StageFailure(
                "TRACE_INPUT", f"冻结输入发生漂移，拒绝恢复：{_safe_msg(exc)}；请新建任务") from exc

        new_dir = ctx.workspace / f"trace-{uuid.uuid4().hex[:8]}"
        new_dir.mkdir(parents=True, exist_ok=True)
        try:
            staged = trace_report.export_from_db(
                trace_run, new_dir, frozen=frozen, gaps=gaps)
        except Exception as exc:
            shutil.rmtree(new_dir, ignore_errors=True)
            raise StageFailure(
                "TRACE_INPUT", f"TRACE 只读重新导出失败：{_safe_msg(exc)}") from exc

        expected_files = ((ctx.extra.get("artifacts") or {}).get("TRACE") or {}).get("files")
        actual_files = _scan_export_files(new_dir)
        if expected_files:
            exp_map = {f["name"]: (int(f["bytes"]), f["sha256"]) for f in expected_files}
            act_map = {f["name"]: (int(f["bytes"]), f["sha256"]) for f in actual_files}
            if exp_map != act_map:
                shutil.rmtree(new_dir, ignore_errors=True)
                raise StageFailure(
                    "TRACE_INPUT", "重新导出产物与原始产物清单不一致，拒绝恢复")
        elif {f["name"] for f in actual_files} != {
                "edges.csv", "landings.csv", "exclusions.csv", "summary.json"}:
            shutil.rmtree(new_dir, ignore_errors=True)
            raise StageFailure("TRACE_INPUT", "重新导出产物集合不完整，拒绝恢复")

        trace_run_id = trace_run.id
        ctx.record_upstream("TRACE", {"trace_run": trace_run_id})
        ctx.extra["trace_dir"] = str(new_dir)
        digest = C.digest_obj({"run": trace_run_id, "anchor_sha": anchor_sha})
        return StageResult(output_digest=digest, outputs={"files": staged},
                           upstream_ids={"trace_run": trace_run_id})

    def run_trace(self, job, ctx: RunContext) -> StageResult:
        from core.trace_input import TraceContext, TraceInputError
        from core import trace_links, trace_landings, trace_grades, trace_report

        upstream = ctx.upstream_ids.get("FREEZE") or ctx.upstream_ids.get("COLLECT")
        collection_run_id = upstream.get("collection_run_id")
        anchor_sha = ctx.extra.get("anchor_sha", "")
        # F08.3 BUG-01：真实业务路径下，既有 SUCCESS TraceRun 禁止重复执行；
        # 仅在产品恢复校验检出产物损坏/目录丢失后由 pipeline 路由到本阶段时，
        # 从已冻结 DB 记录只读重新导出（不新建 TraceRun、不重跑关联）。
        if not self._trace_context_factory and not self._trace_actions:
            existing_id = (ctx.upstream_ids.get("TRACE") or {}).get("trace_run")
            if existing_id is not None:
                existing = TraceRun.objects.filter(pk=existing_id).first()
                if existing is not None and existing.state == "SUCCESS":
                    return self._reexport_trace_readonly(
                        job, ctx, upstream, collection_run_id, anchor_sha, existing)

        trace_dir = ctx.workspace / f"trace-{uuid.uuid4().hex[:8]}"
        trace_dir.mkdir(parents=True, exist_ok=True)
        factory = self._trace_context_factory or TraceContext
        trace_ctx = factory(
            collection_run_id=collection_run_id,
            manifest_path=upstream.get("receipt_path", ""),
            expected_sha256=upstream.get("receipt_sha256", ""),
            git_path=ctx.extra.get("git_path", ""),
            git_anchor=anchor_sha, mode="RESEARCH")
        actions = self._trace_actions
        build = actions.get("build") or trace_links.build
        build_landings = actions.get("build_landings") or trace_landings.build_landings
        apply_grades = actions.get("apply_grades") or trace_grades.apply_grades
        export = actions.get("export") or trace_report.export
        try:
            trace_ctx.begin()
            build(trace_ctx)
            build_landings(trace_ctx)
            apply_grades(trace_ctx)
            staged = export(trace_ctx, trace_dir)
            trace_ctx.finish(True)
        except TraceInputError as exc:
            trace_ctx.abort(str(exc))
            raise StageFailure("TRACE_INPUT", _safe_msg(exc)) from exc
        trace_run_id = trace_ctx.trace_run.id
        ctx.record_upstream("TRACE", {"trace_run": trace_run_id})
        ctx.extra["trace_dir"] = str(trace_dir)
        digest = C.digest_obj({"run": trace_run_id, "anchor_sha": anchor_sha})
        return StageResult(output_digest=digest, outputs={"files": staged},
                           upstream_ids={"trace_run": trace_run_id})

    # -- CHANGES：F04 修复前后代码分析（显式锚点） -------------------
    def run_changes(self, job, ctx: RunContext) -> StageResult:
        from core import change_input, change_metrics, change_report
        from core.change_input import ChangeInputError

        trace_run_id = ctx.upstream_ids.get("TRACE", {}).get("trace_run")
        trace_run = TraceRun.objects.get(pk=trace_run_id)
        ca = self._change_actions
        build_input = ca.get("build_input") or change_input.build_input
        open_change_run = ca.get("open_change_run") or change_input.open_change_run
        finish_change_run = ca.get("finish_change_run") or change_input.finish_change_run
        analyze_changeset = ca.get("analyze_changeset") or change_metrics.analyze_changeset
        change_export = ca.get("export") or change_report.export
        try:
            result = build_input(trace_run, ctx.extra.get("git_path", ""))
        except ChangeInputError as exc:
            raise StageFailure("CHANGE_INPUT", _safe_msg(exc)) from exc
        digest = change_input.input_digest(result.records)
        change_run, reused = open_change_run(trace_run, digest)
        failures: list[dict] = []
        if not reused:
            try:
                for record in result.records:
                    try:
                        analyze_changeset(change_run, record, result.git_path)
                    except Exception as exc:  # 单 PR 失败不中断整批
                        failures.append(dict(pr=record.pr_number,
                                             reason=f"{type(exc).__name__}: {exc}"))
                finish_change_run(change_run, not failures,
                                  error="；".join(f"pr#{f['pr']}: {f['reason']}"
                                                  for f in failures))
            except Exception:
                finish_change_run(change_run, False, error="未预期异常，终止")
                raise
        out_dir = ctx.workspace / f"changes-{uuid.uuid4().hex[:8]}"
        out_dir.mkdir(parents=True, exist_ok=True)
        staged = change_export(change_run, out_dir, failures=failures,
                               rejections=result.rejections)
        ctx.record_upstream("CHANGES", {"change_run": change_run.pk})
        ctx.extra["change_dir"] = str(out_dir)
        out_digest = C.digest_obj({"run": change_run.pk, "digest": digest})
        return StageResult(output_digest=out_digest, outputs={
            "files": staged, "failures": failures},
            upstream_ids={"change_run": change_run.pk})

    # -- REPORT：F05 研究数据集与统计（资格原样传递） -----------------
    def run_report(self, job, ctx: RunContext) -> StageResult:
        from core.research_report import report
        from core.research_input import ResearchInputError

        change_run_id = ctx.upstream_ids.get("CHANGES", {}).get("change_run")
        out_dir = ctx.workspace / f"report-{uuid.uuid4().hex[:8]}"
        out_dir.mkdir(parents=True, exist_ok=True)
        report_runner = self._report_runner or report
        try:
            summary, staged = report_runner(change_run_id, out_dir, mode="RESEARCH")
        except ResearchInputError as exc:
            raise StageFailure("REPORT_INPUT", _safe_msg(exc)) from exc
        ctx.extra["report_dir"] = str(out_dir)
        digest = C.digest_obj({"run": change_run_id,
                               "input": (summary.get("input") or {}).get("input_digest")})
        ctx.record_upstream("REPORT", {"change_run": change_run_id})
        return StageResult(output_digest=digest, outputs={
            "summary": summary, "files": staged})

    # -- STAGE_SNAPSHOT：登记暂存快照（trace/changes/research 受控副本） --
    def run_stage_snapshot(self, job, ctx: RunContext) -> StageResult:
        trace_dir = ctx.extra.get("trace_dir")
        change_dir = ctx.extra.get("change_dir")
        report_dir = ctx.extra.get("report_dir")
        if not (trace_dir and change_dir and report_dir):
            raise StageFailure("SNAPSHOT_INPUT_MISSING", "缺少上游产物目录")
        snapshot = _register_provisional(job, ctx, Path(trace_dir), Path(change_dir),
                                         Path(report_dir))
        ctx.snapshot = snapshot
        ctx.record_upstream("STAGE_SNAPSHOT", {"snapshot_id": str(snapshot.id)})
        digest = snapshot.manifest_sha256
        return StageResult(output_digest=digest, outputs={
            "snapshot_id": str(snapshot.id), "provisional": True,
            "sections": snapshot_service.available_sections(snapshot.id)})

    # -- HISTORY：基于暂存快照生成 F06 历史（延迟 import，可 monkeypatch） --
    def run_history(self, job, ctx: RunContext) -> StageResult:
        if job.kind == "HISTORY":
            # 独立 HISTORY 任务：job.snapshot 指向已发布快照（提交时已校验非暂存）；
            # 执行时复核快照存在且非暂存，暂存按 NOT_FOUND 拒绝。
            if not job.snapshot_id:
                raise StageFailure("HISTORY_INPUT_MISSING", "缺少快照 ID")
            snap = AnalysisSnapshot.objects.filter(pk=job.snapshot_id).first()
            if snap is None:
                raise StageFailure("NOT_FOUND", "快照不存在")
            from analysis.services.jobs import is_provisional
            if is_provisional(snap):
                raise StageFailure("NOT_FOUND", "快照暂存中不可用")
            snapshot_id = str(snap.id)
        else:
            snapshot_id = ctx.upstream_ids.get("STAGE_SNAPSHOT", {}).get("snapshot_id")
            if not snapshot_id:
                raise StageFailure("HISTORY_INPUT_MISSING", "缺少暂存快照 ID")
        git_path = ctx.extra.get("git_path", "")
        anchor_sha = ctx.extra.get("anchor_sha", "")
        # 调用前校验本地仓库锚点可核实且与冻结锚点一致；不一致 → ANCHOR_MISMATCH
        if git_path and anchor_sha:
            _ensure_anchor_match(git_path, anchor_sha)
        from analysis.services import history as history_service

        history_fn = self._history_fn or history_service.generate_history
        _ensure_lease(ctx)
        lease_guard = getattr(ctx, "lease_guard", None)
        if self._history_fn is None:
            # F08.4 BUG-03：真实历史服务在最终发布事务内再次校验租约
            try:
                result = history_fn(snapshot_id, git_path=git_path, write=True,
                                    lease_guard=lease_guard)
            except C.GatewayError as exc:
                if exc.code == "LEASE_LOST":
                    raise StageFailure("LEASE_LOST", exc.message) from exc
                raise
        else:
            result = history_fn(snapshot_id, git_path=git_path, write=True)
        digest = result.get("protocol_digest") or C.digest_obj(
            {"snapshot": str(snapshot_id), "revision": result.get("revision")})
        ctx.record_upstream("HISTORY", {"snapshot_id": str(snapshot_id)})
        return StageResult(output_digest=digest, outputs=result,
                           upstream_ids={"snapshot_id": str(snapshot_id)})

    # -- VALIDATE：产物/锚点/摘要一致性复核；资格不放宽 ----------------
    def run_validate(self, job, ctx: RunContext) -> StageResult:
        snapshot_id = ctx.upstream_ids.get("STAGE_SNAPSHOT", {}).get("snapshot_id")
        if not snapshot_id:
            raise StageFailure("VALIDATE_FAILED", "缺少暂存快照 ID")
        snapshot = AnalysisSnapshot.objects.filter(pk=snapshot_id).first()
        if snapshot is None:
            raise StageFailure("VALIDATE_FAILED", "暂存快照不存在")

        artifacts = list(Artifact.objects.filter(snapshot_id=snapshot.id))
        if not artifacts:
            raise StageFailure("VALIDATE_FAILED", "快照尚无登记产物")
        # 产物落盘且摘要一致
        for art in artifacts:
            try:
                storage.verify_artifact(art)
            except storage.ArtifactIntegrityError as exc:
                raise StageFailure("VALIDATE_FAILED", f"产物损坏：{art.filename}") from exc

        # 锚点跨区块一致
        anchor = (snapshot.git_anchor_sha or "").lower()
        sections = snapshot_service.available_sections(snapshot.id)
        for block in ("trace", "changes", "research"):
            if block not in sections:
                raise StageFailure("VALIDATE_FAILED", f"缺少 {block} 区块产物")
        if "history" not in sections:
            raise StageFailure("HISTORY_MISSING", "快照缺少 F06 历史产物")

        trace_summary = _section_summary(snapshot.id, "trace_summary")
        change_summary = _section_summary(snapshot.id, "change_summary")
        research_summary = _section_summary(snapshot.id, "research_summary")
        history_json = _section_summary(snapshot.id, "history_summary")
        for label, summary in (("trace", trace_summary), ("changes", change_summary),
                              ("research", research_summary)):
            got = (summary.get("git_anchor_sha") or "").lower() if summary else ""
            if anchor and got and got != anchor:
                raise StageFailure("ANCHOR_MISMATCH",
                                   f"{label} 区块锚点与快照不一致：snapshot={anchor} got={got}")
        if history_json:
            got = (history_json.get("anchor") or "").lower()
            if anchor and got and got != anchor:
                raise StageFailure("ANCHOR_MISMATCH",
                                   f"history 锚点与快照不一致：snapshot={anchor} got={got}")

        # 清单摘要与磁盘一致：快照登记时的清单摘要覆盖 trace/changes/research
        # 受控产物；HISTORY 区块在登记之后追加，逐条校验其 sha256 即可。
        core_rows = list(Artifact.objects.filter(
            snapshot_id=snapshot.id).exclude(section="history").values(
            "path", "bytes", "sha256", "kind"))
        if storage.compute_manifest_digest(core_rows) != snapshot.manifest_sha256:
            raise StageFailure("VALIDATE_FAILED", "快照清单摘要与磁盘不一致")

        # 资格原样传递：main_statistics_allowed 不放宽（仅读取，不提升）
        qual = snapshot.qualification or {}
        _ = research_summary and research_summary.get("main_statistics_allowed")
        return StageResult(output_digest=snapshot.manifest_sha256, outputs={
            "snapshot_id": str(snapshot.id), "sections": sections,
            "main_statistics_allowed": bool(qual.get("main_statistics_allowed", False))})

    # -- PUBLISH：追加发布回执，暂存转正式（只追加，不改写快照行） ------
    def run_publish(self, job, ctx: RunContext) -> StageResult:
        snapshot_id = ctx.upstream_ids.get("STAGE_SNAPSHOT", {}).get("snapshot_id")
        if not snapshot_id:
            raise StageFailure("PUBLISH_FAILED", "缺少暂存快照 ID")
        snapshot = AnalysisSnapshot.objects.filter(pk=snapshot_id).first()
        if snapshot is None:
            raise StageFailure("PUBLISH_FAILED", "暂存快照不存在")

        # F08.3 BUG-02：发布回执与落盘必须在仍持有租约时原子完成；租约已丢失
        # 则抛出 LEASE_LOST，不写任何发布产物。
        from django.db import transaction

        with transaction.atomic():
            _ensure_lease(ctx)
            receipt = {
                "snapshot_id": str(snapshot.id),
                "job_id": str(job.id),
                "published_at": C.iso_utc(dj_tz.now()),
                "sections": snapshot_service.available_sections(snapshot.id),
                "git_anchor_sha": snapshot.git_anchor_sha,
                "qualification": dict(snapshot.qualification or {}),
            }
            revision = storage.next_revision(snapshot.id, "report")
            staging = storage.new_staging_dir(snapshot.id)
            try:
                filename = "snapshot_published.json"
                (staging / filename).write_bytes(C.canonical_json(receipt))
                specs = [dict(name=filename, kind="snapshot_published",
                              schema="snapshot-receipt-1", content_type="application/json")]
                storage.publish_section(snapshot.id, "report", revision, staging, specs)
            finally:
                storage.discard_staging(staging)

        ctx.snapshot = snapshot
        return StageResult(output_digest=snapshot.manifest_sha256, outputs={
            "snapshot_id": str(snapshot.id), "published": True, "revision": revision})

    # -- EXPORT：从已发布快照构建交付包（core.bundle） ---------------
    def run_export(self, job, ctx: RunContext) -> StageResult:
        from core import bundle

        snapshot_id = str(job.snapshot_id) if job.snapshot_id else (
            job.spec or {}).get("snapshot_id")
        if not snapshot_id:
            raise StageFailure("EXPORT_INPUT_MISSING", "缺少快照 ID")
        target = ctx.workspace / f"bundle-{uuid.uuid4().hex[:8]}.zip"
        built = bundle.build_bundle(snapshot_id, target)
        digest = built["manifest"]["digest"]
        return StageResult(output_digest=digest, outputs=built,
                           upstream_ids={"snapshot_id": snapshot_id})


# ----------------------------------------------------------------------
# 暂存快照登记（内部）
# ----------------------------------------------------------------------
def _section_summary(snapshot_id, kind: str) -> Optional[dict]:
    art = storage.latest_artifact(snapshot_id, kind)
    if art is None:
        return None
    return read_json(storage.artifact_path(art))


def _ensure_anchor_match(git_path: str, anchor_sha: str) -> None:
    """核实本地仓库锚点对象存在；锚点与 HEAD 不一致仅在锚点缺失时报 ANCHOR_MISMATCH。

    F06 generate_history 内部再做 check_repo 复核；此处在调用前提前失败并定位。
    """
    import subprocess

    try:
        proc = subprocess.run(
            ["git", "-C", git_path, "cat-file", "-t", anchor_sha],
            capture_output=True, text=True, timeout=10)
    except (OSError, subprocess.SubprocessError) as exc:
        raise StageFailure("ANCHOR_MISMATCH", f"锚点核实失败：{_safe_msg(exc)}") from exc
    if proc.returncode != 0:
        raise StageFailure("ANCHOR_MISMATCH",
                           f"冻结锚点 {anchor_sha} 在本地仓库不存在或不可核实")


def _collection_receipt(run: CollectionRun) -> dict:
    """读取/生成 F02 回执（collection_manifest 共享序列化口径，FIX-08）。

    返回 ``sha256``/``snapshot``/``body``；写盘字节即摘要输入字节，保证一致。
    """
    from analysis.management.commands import collection_manifest

    snapshot = collection_manifest.snapshot(run.pk)
    body = collection_manifest.serialize_receipt(snapshot)
    return {"sha256": C.sha256_bytes(body), "snapshot": snapshot, "body": body}


def _register_provisional(job, ctx: RunContext, trace_dir: Path,
                          change_dir: Path, report_dir: Path) -> AnalysisSnapshot:
    """把 trace/changes/research 受控副本登记为暂存快照（provisional）。

    复用 snapshots 服务的产物计划与发布；资格 JSON 中标记 provisional=true 与
    job_id；转正由 PUBLISH 阶段追加发布回执完成，快照行本身不可变。
    """
    _ensure_lease(ctx)
    plans = (snapshot_service._plan_section_files(trace_dir, "trace")
             + snapshot_service._plan_section_files(change_dir, "changes")
             + snapshot_service._plan_section_files(report_dir, "research"))
    if not plans:
        raise StageFailure("SNAPSHOT_INPUT_MISSING", "无可登记的产物计划")

    trace_summary = _section_summary_from_dir(trace_dir / "summary.json")
    change_summary = _section_summary_from_dir(change_dir / "summary.json")
    research_summary = _section_summary_from_dir(report_dir / "summary.json")

    versions: Dict[str, Any] = {}
    if trace_summary:
        versions["f03"] = trace_summary.get("rule_version")
    if change_summary:
        versions["f04"] = change_summary.get("rule_version")
    if research_summary:
        versions["f05"] = research_summary.get("rule_version")
        versions["stats_method"] = research_summary.get("stats_method_version")
    versions = {k: v for k, v in versions.items() if v not in (None, "")}
    qualification = dict(snapshot_service._qualification_from_summary(research_summary))
    qualification["provisional"] = True
    qualification["job_id"] = str(job.id)
    coverage: Dict[str, Any] = {}
    if trace_summary:
        coverage["trace_counts"] = trace_summary.get("counts") or {}

    anchor_sha = ctx.extra.get("anchor_sha", "")
    if not anchor_sha and trace_summary:
        anchor_sha = trace_summary.get("git_anchor_sha", "")

    manifest_items = [dict(path=f"{p['section']}/v1/{p['name']}", bytes=p["bytes"],
                           sha256=p["sha256"], kind=p["kind"]) for p in plans]
    manifest_sha = storage.compute_manifest_digest(manifest_items)
    input_material = dict(
        source="REAL", repository=job.repo,
        window_start=C.iso_utc(job.window_start),
        window_end=C.iso_utc(job.window_end), git_anchor_sha=anchor_sha,
        collection_run_id=ctx.upstream_ids.get("COLLECT", {}).get("collection_run_id"),
        trace_run_id=ctx.upstream_ids.get("TRACE", {}).get("trace_run"),
        change_run_id=ctx.upstream_ids.get("CHANGES", {}).get("change_run"),
        versions=versions, content_digest=manifest_sha,
    )
    input_key = C.digest_obj(input_material)
    existing = AnalysisSnapshot.objects.filter(input_key=input_key).first()
    if existing is not None:
        return existing

    _ensure_lease(ctx)
    snapshot = AnalysisSnapshot(
        id=uuid.uuid4(), source="REAL", repository=job.repo,
        window_start=job.window_start, window_end=job.window_end,
        git_anchor_sha=anchor_sha, git_path=ctx.extra.get("git_path", ""),
        collection_run_id=input_material["collection_run_id"],
        trace_run_id=input_material["trace_run_id"],
        change_run_id=input_material["change_run_id"],
        versions=versions, qualification=qualification, coverage=coverage,
        manifest_sha256=manifest_sha, input_key=input_key,
    )
    snapshot.save()

    by_section: Dict[str, list] = {}
    for item in plans:
        by_section.setdefault(item["section"], []).append(item)
    try:
        for section in ("trace", "changes", "research"):
            items = by_section.get(section)
            if not items:
                continue
            _ensure_lease(ctx)
            staging = storage.new_staging_dir(snapshot.id)
            try:
                specs = []
                for item in items:
                    shutil.copyfile(item["src"], staging / item["name"])
                    specs.append(dict(name=item["name"], kind=item["kind"],
                                      schema=item["schema"],
                                      content_type=item["content_type"]))
                storage.publish_section(snapshot.id, section, 1, staging, specs)
            finally:
                storage.discard_staging(staging)
    except Exception:
        snapshot_service._rollback_snapshot(snapshot.id)
        raise
    return snapshot


def _section_summary_from_dir(path: Path) -> Optional[dict]:
    if not path.is_file():
        return None
    return read_json(path)
