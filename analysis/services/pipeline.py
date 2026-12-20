"""F08 统一任务编排：本地队列 + 租约 + 断点恢复 + 步骤复用 + 暂存快照。

执行模型（单进程、SQLite、无 Redis/Celery）：
- :func:`analysis.services.jobs.submit` 只入队（不阻塞 Web 请求）；
- worker 通过 :func:`claim_next` 条件更新领取任务（租约令牌 = lease_owner），
  阶段推进时刷新心跳；租约过期（heartbeat 早于 LEASE 秒数）的 RUNNING 任务
  在恢复时标记 INTERRUPTED，可由 :func:`analysis.services.jobs.retry` 重试；
- 每个成功阶段把执行上下文（git_path、anchor_sha、各 run_id、receipt_path、
  产物目录与路径）与输出摘要持久化到 PipelineStep.upstream_ids / output_digest；
  新进程恢复时从最后一个 SUCCESS 步骤读回并校验输入摘要一致，再从下一阶段继续；
  产物缺失/摘要不符则该阶段起重跑，不带空 ctx 继续；
- 已 SUCCESS 且输入摘要一致的步骤跳过重算；限流阶段置 WAITING_RATE_LIMIT
  并按 retry_at 延后，不阻塞其他任务；
- STAGE_SNAPSHOT 登记暂存（provisional）快照 → HISTORY 写历史产物 → VALIDATE
  复核 → PUBLISH 追加发布回执转正；暂存记录对网关与 EXPORT/HISTORY 不可见。

可测试性：:func:`execute_job` 接受注入的 ``adapter`` 与 ``ctx``；离线测试用桩/
离线适配器返回固定结果，不联网、不读 var/。
"""
from __future__ import annotations

import os
import socket
import threading
import uuid
from datetime import timedelta
from pathlib import Path
from typing import Any, Dict, List, Optional

from django.conf import settings
from django.db import transaction
from django.db.models import F
from django.utils import timezone as dj_tz

from analysis.models import Artifact, AnalysisSnapshot, PipelineJob, PipelineStep
from analysis.services import contracts as C
from analysis.services import jobs as jobs_service
from analysis.services import storage
from analysis.services.adapters import (
    RealAdapter, RunContext, StageFailure, StageResult,
    restore_context, serialize_context,
)

# 任务阶段计划
EXPORT_STAGES = ["EXPORT"]
HISTORY_STAGES = ["HISTORY"]
REGISTER_STAGES = ["PUBLISH"]

_STAGE_PLAN = {
    "ANALYZE": None,  # 来自 jobs.ANALYZE_STAGES（11 阶段）
    "EXPORT": EXPORT_STAGES,
    "HISTORY": HISTORY_STAGES,
    "REGISTER": REGISTER_STAGES,
}


def _lease_seconds() -> int:
    return int(getattr(settings, "PYREPO_JOB_LEASE_SECONDS", 120))


def _heartbeat_seconds() -> int:
    return int(getattr(settings, "PYREPO_JOB_HEARTBEAT_SECONDS", 15))


def default_lease_owner() -> str:
    return f"{socket.gethostname()}:{os.getpid()}"


def new_lease_token(base: Optional[str] = None) -> str:
    """生成单次领取/执行专用的租约令牌（存入 lease_owner，≤64 字符）。

    F08.3 BUG-02：每次领取使用独立令牌，旧 Worker 持有的令牌在租约被接管后
    不再匹配，任何带租约条件的原子更新都会失败。
    """
    base = base or default_lease_owner()
    return f"{base[:51]}#{uuid.uuid4().hex[:12]}"


def _acquire_execution_lease(job: PipelineJob, owner: str) -> bool:
    """取得本次 execute_job 的租约持有权（原子条件更新）。

    - QUEUED / WAITING_RATE_LIMIT：原子领取为 RUNNING；
    - RUNNING：必须已由本次调用持有（owner 与 DB lease_owner 一致）；
    - 终态且 lease_owner 为空：幂等重跑原子接管为 RUNNING；
    - 其余情况（被其他 Worker 持有）返回 False，且不写任何状态。
    """
    now = dj_tz.now()
    job.refresh_from_db()
    if job.state == "RUNNING":
        if (job.lease_owner or "") != owner:
            return False
        return _refresh_lease(job, owner)
    if job.state in ("QUEUED", "WAITING_RATE_LIMIT"):
        updated = PipelineJob.objects.filter(
            pk=job.pk, state=job.state).update(
            state="RUNNING", lease_owner=owner, heartbeat=now,
            started=job.started or now, error_code="", error="",
            retry_at=None, updated=now)
        job.refresh_from_db()
        return updated == 1
    if job.state in ("SUCCESS", "FAILED", "PARTIAL", "INTERRUPTED") and not job.lease_owner:
        updated = PipelineJob.objects.filter(
            pk=job.pk, state=job.state, lease_owner="").update(
            state="RUNNING", lease_owner=owner, heartbeat=now, updated=now)
        job.refresh_from_db()
        return updated == 1
    job.refresh_from_db()
    return False


def _set_progress(job: PipelineJob, owner: str, *, delta: int = 0,
                  total: Optional[int] = None) -> bool:
    """带租约条件的进度写入；影响 0 行说明租约已丢失。"""
    now = dj_tz.now()
    updates: Dict[str, Any] = {"updated": now}
    if total is not None:
        updates.update(progress_total=total, progress_done=0)
    elif delta:
        updates["progress_done"] = F("progress_done") + delta
    updated = PipelineJob.objects.filter(
        pk=job.pk, state="RUNNING", lease_owner=owner).update(**updates)
    if updated:
        job.refresh_from_db()
    return updated == 1


# ----------------------------------------------------------------------
# 恢复与领取
# ----------------------------------------------------------------------
def recover_interrupted(now: Optional[dj_tz.datetime] = None) -> int:
    """把租约过期的 RUNNING 任务标记为 INTERRUPTED，返回标记数量。

    条件更新（state=RUNNING 且 heartbeat 仍早于截止时间）避免覆盖刚续租的任务。
    """
    now = now or dj_tz.now()
    cutoff = now - timedelta(seconds=_lease_seconds())
    expired = PipelineJob.objects.filter(state="RUNNING", heartbeat__lt=cutoff)
    count = 0
    for job in expired:
        updated = PipelineJob.objects.filter(
            pk=job.pk, state="RUNNING", heartbeat__lt=cutoff).update(
            state="INTERRUPTED", error_code="LEASE_EXPIRED",
            error="工作进程失联，租约过期；可重试从失败阶段恢复",
            finished=now, lease_owner="", updated=now)
        if updated != 1:
            continue
        PipelineStep.objects.filter(job_id=job.pk, state="RUNNING").update(
            state="INTERRUPTED", finished=now, updated=now)
        count += 1
    return count


def claim_next(lease_owner: Optional[str] = None,
               now: Optional[dj_tz.datetime] = None) -> Optional[PipelineJob]:
    """条件更新领取一个 QUEUED/限流到期任务；不可领取返回 None。

    ``lease_owner`` 即本次领取的租约令牌；缺省时自动生成独立令牌，worker
    每次领取应传入 :func:`new_lease_token` 生成的新令牌。
    """
    lease_owner = lease_owner or new_lease_token()
    now = now or dj_tz.now()
    with transaction.atomic():
        qs = PipelineJob.objects.select_for_update().filter(
            state__in=["QUEUED", "WAITING_RATE_LIMIT"])
        candidates = [j for j in qs
                      if j.retry_at is None or j.retry_at <= now]
        if not candidates:
            return None
        job = candidates[0]
        updated = PipelineJob.objects.filter(
            pk=job.pk, state__in=["QUEUED", "WAITING_RATE_LIMIT"]).update(
            state="RUNNING", lease_owner=lease_owner, heartbeat=now,
            started=job.started or now, error_code="", error="",
            retry_at=None, updated=now)
        if updated == 0:
            return None
        job.refresh_from_db()
        return job


def heartbeat(job: PipelineJob, now: Optional[dj_tz.datetime] = None) -> None:
    now = now or dj_tz.now()
    job.heartbeat = now
    job.save(update_fields=["heartbeat", "updated"])


def _refresh_lease(job: PipelineJob, owner: str) -> bool:
    """条件续租：仅当任务仍 RUNNING 且租约属于当前执行者时刷新心跳。

    影响 0 行视为租约已丢失（被回收/抢占）。
    """
    updated = PipelineJob.objects.filter(
        pk=job.pk, state="RUNNING", lease_owner=owner).update(
        heartbeat=dj_tz.now(), updated=dj_tz.now())
    return updated == 1


def _lease_held(job: PipelineJob, owner: str) -> bool:
    job.refresh_from_db()
    return job.state == "RUNNING" and job.lease_owner == owner


def _sanitize_error(exc: Exception) -> str:
    """脱敏异常消息：类型名 + 截断消息（≤300），不含 traceback/长路径。"""
    msg = str(exc) or ""
    if len(msg) > 300:
        msg = msg[:300] + "…"
    return f"{type(exc).__name__}: {msg}"


class _LeaseKeeper:
    """阶段执行期间的后台续租线程（FIX-13）。

    周期性条件 UPDATE 心跳；只在租约仍属于自己时刷新。线程内独立关闭旧连接，
    避免线程本地连接泄漏；异常不影响主线程业务。
    """

    def __init__(self, job: PipelineJob, owner: str):
        self._job = job
        self._owner = owner
        self._stop = threading.Event()
        self._thread: Optional[threading.Thread] = None

    def start(self) -> None:
        self._thread = threading.Thread(target=self._loop, daemon=True)
        self._thread.start()

    def _loop(self) -> None:
        from django.db import close_old_connections
        interval = max(0.1, float(_heartbeat_seconds()))
        while not self._stop.wait(interval):
            try:
                _refresh_lease(self._job, self._owner)
            except Exception:
                pass
            finally:
                close_old_connections()

    def stop(self) -> None:
        self._stop.set()
        if self._thread is not None:
            self._thread.join(timeout=1)


def _handle_unexpected_failure(job: PipelineJob, step: Optional[PipelineStep],
                               exc: Exception, owner: Optional[str] = None) -> bool:
    """未预期异常落 FAILED 终态（FIX-12/F08.3）：不悬挂、不抛给 worker。

    仅在仍持有任务租约时写入；租约已丢失则静默返回 False，不覆盖新 Worker 状态。
    """
    now = dj_tz.now()
    msg = _sanitize_error(exc)
    stage = step.stage if step is not None else (job.stage or "UNKNOWN")
    with transaction.atomic():
        if owner is not None and not _refresh_lease(job, owner):
            return False
        updated = PipelineJob.objects.filter(
            pk=job.pk, state="RUNNING", lease_owner=(owner or job.lease_owner)).update(
            state="FAILED", stage=stage, error_code="UNEXPECTED_ERROR", error=msg,
            retry_at=None, finished=now, lease_owner="", updated=now)
        if updated != 1:
            return False
        if step is not None:
            PipelineStep.objects.filter(pk=step.pk).update(
                state="FAILED", error_code="UNEXPECTED_ERROR", error=msg,
                finished=now, updated=now)
        return True


# ----------------------------------------------------------------------
# 上下文持久化 / 恢复
# ----------------------------------------------------------------------
def _plan_for(job: PipelineJob) -> List[str]:
    return _STAGE_PLAN.get(job.kind) or list(jobs_service.ANALYZE_STAGES)


def _input_digest(job: PipelineJob, stage: str, ctx: RunContext) -> str:
    """步骤输入摘要：任务规范参数 + 上游 ID；一致即视为可复用。

    本阶段自己写入的 upstream 记录属于产物，不计入输入摘要，避免恢复后
    摘要与首次执行（阶段执行前计算）不一致而误判重跑。
    """
    upstream = {k: v for k, v in ctx.upstream_ids.items() if k != stage}
    return C.digest_obj({
        "stage": stage, "spec_digest": job.spec_digest,
        "upstream": upstream,
    })


def _persisted_context(ctx: RunContext) -> Dict[str, Any]:
    """把执行上下文快照化为可落库的 JSON（步骤恢复用）。"""
    return serialize_context(ctx)


def _restore_context(ctx: RunContext, persisted: Dict[str, Any]) -> None:
    """从步骤持久化记录恢复上下文（extra/upstream_ids/outputs/digests/快照）。"""
    restore_context(ctx, persisted)


def _latest_step(job: PipelineJob, stage: str) -> Optional[PipelineStep]:
    return PipelineStep.objects.filter(job=job, stage=stage).order_by(
        "-attempt", "-updated").first()


def _reuse_intact(job: PipelineJob, stage: str, prior: PipelineStep,
                  ctx: RunContext) -> bool:
    """复用前校验步骤引用的产物/运行记录存在且摘要相符；任一不符则不复用。

    上下文未引用对应产物的阶段视为内联桩步骤，不做强校验；校验异常一律按
    不完好处理，从该阶段起重跑，不带空/坏 ctx 继续。
    """
    try:
        _verify_stage_inputs(stage, ctx)
        return True
    except Exception:
        return False


def _summary_present(dir_value: Optional[str], name: str = "summary.json") -> bool:
    """目录已建立但摘要文件缺失视为产物损坏；目录从未建立视为桩内联产物。"""
    if not dir_value:
        return True
    d = Path(dir_value)
    if not d.is_dir():
        return True
    return (d / name).is_file()


# 阶段产物目录在 ctx.extra 中的键
_STAGE_DIR_KEY = {"TRACE": "trace_dir", "CHANGES": "change_dir",
                  "REPORT": "report_dir"}


def _scan_dir(root: str) -> List[Dict[str, Any]]:
    """递归记录目录下全部常规文件的相对路径/字节数/SHA-256。"""
    p = Path(root)
    files: List[Dict[str, Any]] = []
    if not p.is_dir():
        return files
    for f in sorted(p.rglob("*")):
        if f.is_file():
            data = f.read_bytes()
            files.append({"name": f.relative_to(p).as_posix(),
                          "bytes": len(data), "sha256": C.sha256_bytes(data)})
    return files


def _record_stage_manifest(ctx: RunContext, stage: str) -> None:
    """阶段成功后把标准产物清单写入上下文（跨进程恢复可用，不进输入摘要）。"""
    key = _STAGE_DIR_KEY.get(stage)
    root = ctx.extra.get(key) if key else None
    if root:
        ctx.extra.setdefault("artifacts", {})[stage] = {
            "root": root, "files": _scan_dir(root)}
    elif stage == "FREEZE":
        upstream = ctx.upstream_ids.get("FREEZE", {})
        receipt_path = upstream.get("receipt_path")
        if receipt_path:
            ctx.extra.setdefault("artifacts", {})[stage] = {
                "root": str(Path(receipt_path).parent),
                "files": [{"name": Path(receipt_path).name,
                           "bytes": Path(receipt_path).stat().st_size,
                           "sha256": upstream.get("receipt_sha256")}]}


def _verify_recorded_files(root: str, files: List[Dict[str, Any]]) -> None:
    """核对实际文件集合与清单完全一致（多/少/内容/字节不符均判损坏）。"""
    p = Path(root)
    if not p.is_dir():
        raise ValueError("产物目录缺失")
    actual = {f.relative_to(p).as_posix(): f for f in p.rglob("*") if f.is_file()}
    expected = {f["name"] for f in files}
    if set(actual) != expected:
        raise ValueError("产物文件集合与清单不一致")
    for f in files:
        fp = actual[f["name"]]
        data = fp.read_bytes()
        if len(data) != f["bytes"]:
            raise ValueError(f"产物字节数不符：{f['name']}")
        if C.sha256_bytes(data) != f["sha256"]:
            raise ValueError(f"产物摘要不符：{f['name']}")


def _reexport_receipt(upstream: Dict[str, Any], path: Path,
                      expected_sha: Optional[str]) -> bool:
    """回执文件缺失时，用共享只读序列化重导出；摘要与清单一致才写回并复用。"""
    rid = upstream.get("collection_run_id")
    if not rid or not expected_sha:
        return False
    try:
        from analysis.management.commands import collection_manifest as cm
        body = cm.receipt_bytes(rid)
    except Exception:
        return False
    if C.sha256_bytes(body) != expected_sha:
        return False
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(body)
    return True


def _verify_stage_inputs(stage: str, ctx: RunContext) -> None:
    upstream = ctx.upstream_ids
    manifest = (ctx.extra.get("artifacts") or {}).get(stage)

    if stage in ("PREPARE", "COLLECT", "EVIDENCE"):
        # 运行记录存在性由下游阶段读取时强校验；此处不阻断桩内联步骤。
        return

    if stage == "FREEZE":
        freeze = upstream.get("FREEZE", {})
        receipt_path = freeze.get("receipt_path")
        if receipt_path:
            p = Path(receipt_path)
            receipt_sha = freeze.get("receipt_sha256")
            if not p.is_file():
                if not _reexport_receipt(freeze, p, receipt_sha):
                    raise ValueError("采集回执缺失")
            elif receipt_sha and C.sha256_bytes(p.read_bytes()) != receipt_sha:
                raise ValueError("采集回执摘要不符")
        return

    if stage in _STAGE_DIR_KEY:
        if manifest and manifest.get("files"):
            _verify_recorded_files(manifest["root"], manifest["files"])
        elif not _summary_present(ctx.extra.get(_STAGE_DIR_KEY[stage])):
            raise ValueError("产物摘要缺失")
        return

    if stage in ("STAGE_SNAPSHOT", "VALIDATE", "PUBLISH"):
        snap_id = upstream.get("STAGE_SNAPSHOT", {}).get("snapshot_id")
        if snap_id is None:
            return
        snapshot = AnalysisSnapshot.objects.filter(pk=snap_id).first()
        if snapshot is None:
            raise ValueError("快照记录缺失")
        for art in Artifact.objects.filter(snapshot_id=snapshot.id):
            storage.verify_artifact(art)
        return

    if stage == "HISTORY":
        snap_id = upstream.get("STAGE_SNAPSHOT", {}).get("snapshot_id")
        if snap_id is not None and not Artifact.objects.filter(
                snapshot_id=snap_id, kind="history_summary").exists():
            raise ValueError("历史产物缺失")
        return

    if stage == "EXPORT":
        built = ctx.outputs.get("EXPORT") or {}
        path = built.get("path")
        if path:
            p = Path(path)
            if not p.is_file():
                raise ValueError("交付包文件缺失")
            if built.get("sha256") and C.sha256_bytes(p.read_bytes()) != built["sha256"]:
                raise ValueError("交付包摘要不符")
        return


def _start_step(job: PipelineJob, stage: str, input_digest: str) -> PipelineStep:
    """取当前 attempt 的步骤行；不存在则新建。

    同一 (job, stage, attempt) 唯一：复用校验未过需要重跑时，重置既有行为
    RUNNING，不重复 INSERT；跨 retry 的历史 attempt 记录保留不动。
    """
    step = PipelineStep.objects.filter(
        job=job, stage=stage, attempt=job.attempt).first()
    if step is None:
        step = PipelineStep(
            job=job, stage=stage, attempt=job.attempt, state="RUNNING",
            input_digest=input_digest, progress_done=0, progress_total=1,
            started=dj_tz.now())
        step.save()
        return step
    step.state = "RUNNING"
    step.input_digest = input_digest
    step.output_digest = ""
    step.error_code = ""
    step.error = ""
    step.progress_done = 0
    step.progress_total = 1
    step.finished = None
    step.started = dj_tz.now()
    step.save(update_fields=[
        "state", "input_digest", "output_digest", "error_code", "error",
        "progress_done", "progress_total", "finished", "started", "updated"])
    return step


# ----------------------------------------------------------------------
# 阶段执行
# ----------------------------------------------------------------------
def execute_job(job: PipelineJob, *, adapter=None,
                ctx: Optional[RunContext] = None,
                lease_owner: Optional[str] = None) -> PipelineJob:
    """执行一个已领取的任务；跑完所有阶段或失败/限流后落库终态。

    F08.3 BUG-02：以实际租约持有关系判断写入权限（条件原子 UPDATE + 检查
    影响行数）；租约失去后旧 Worker 立即停止，不写步骤/终态、不发布快照、
    不登记 bundle/Artifact。未预期异常（非 StageFailure）兜底落 FAILED，
    但同样以仍持有租约为前提。
    """
    adapter = adapter or RealAdapter()
    ctx = ctx or RunContext(workspace=_workspace_dir())
    owner = lease_owner or new_lease_token()
    if not _acquire_execution_lease(job, owner):
        job.refresh_from_db()
        return job
    plan = _plan_for(job)
    current_step: Optional[PipelineStep] = None
    # 仅存于内存的租约守卫：RealAdapter 在写库/发布/登记前调用
    ctx.lease_owner = owner  # type: ignore[attr-defined]
    ctx.lease_guard = lambda: _refresh_lease(job, owner)  # type: ignore[attr-defined]
    if not _set_progress(job, owner, total=len(plan)):
        job.refresh_from_db()
        return job

    try:
        for stage in plan:
            # 阶段开始前确认租约仍属于本次执行
            if not _refresh_lease(job, owner):
                job.refresh_from_db()
                return job
            prior = _latest_step(job, stage)
            # 非成功步骤也读回持久化上下文：绑定/上游 ID 在崩溃/限流前已落库
            if prior and prior.upstream_ids:
                _restore_context(ctx, prior.upstream_ids)
            digest = _input_digest(job, stage, ctx)
            if (prior and prior.state == "SUCCESS" and prior.input_digest == digest
                    and _reuse_intact(job, stage, prior, ctx)):
                # 已验证且产物完好：恢复持久化上下文，不重算
                if not _set_progress(job, owner, delta=1):
                    job.refresh_from_db()
                    return job
                continue

            if not _refresh_lease(job, owner):
                job.refresh_from_db()
                return job
            step = _start_step(job, stage, digest)
            current_step = step
            keeper = _LeaseKeeper(job, owner)
            keeper.start()
            try:
                try:
                    if not _refresh_lease(job, owner):
                        raise StageFailure("LEASE_LOST", "任务租约已失效")
                    result = adapter.run_stage(job, stage, ctx)
                except StageFailure as exc:
                    if exc.code == "LEASE_LOST" or not _lease_held(job, owner):
                        job.refresh_from_db()
                        return job
                    _handle_stage_failure(job, step, exc, owner)
                    job.refresh_from_db()
                    return job
                # 阶段结束：仍持有租约才允许落步骤成功/进度；否则立即停止
                if not _refresh_lease(job, owner):
                    job.refresh_from_db()
                    return job
            except Exception as exc:
                keeper.stop()
                if isinstance(exc, StageFailure):
                    if exc.code == "LEASE_LOST" or not _lease_held(job, owner):
                        job.refresh_from_db()
                        return job
                    _handle_stage_failure(job, step, exc, owner)
                    job.refresh_from_db()
                    return job
                if not _lease_held(job, owner):
                    job.refresh_from_db()
                    return job
                _handle_unexpected_failure(job, step, exc, owner)
                job.refresh_from_db()
                return job
            finally:
                keeper.stop()
            # 先把本阶段 outputs 写入上下文，再随步骤一并持久化（含快照 ID）
            ctx.set_output(stage, result.outputs, digest=result.output_digest)
            if not _complete_step(job, step, result, ctx, owner):
                job.refresh_from_db()
                return job
            # 落盘后再次确认租约（防止刚完成即被接管后继续推进）
            if not _lease_held(job, owner):
                job.refresh_from_db()
                return job
    except Exception as exc:  # 外层兜底：循环外/收尾阶段的意外异常同样落 FAILED
        if _lease_held(job, owner):
            _handle_unexpected_failure(job, current_step, exc, owner)
        job.refresh_from_db()
        return job

    if not _finish_success(job, ctx, owner):
        job.refresh_from_db()
        return job
    job.refresh_from_db()
    return job


def _complete_step(job: PipelineJob, step: PipelineStep, result: StageResult,
                   ctx: RunContext, owner: str) -> bool:
    """带租约条件地记录步骤成功与进度；租约已丢失返回 False 且不写步骤。"""
    with transaction.atomic():
        if not _refresh_lease(job, owner):
            return False
        now = dj_tz.now()
        step.state = "SUCCESS"
        step.output_digest = result.output_digest
        _record_stage_manifest(ctx, step.stage)
        step.upstream_ids = _persisted_context(ctx)
        step.progress_done = 1
        step.progress_total = 1
        step.finished = now
        step.save(update_fields=[
            "state", "output_digest", "upstream_ids", "progress_done",
            "progress_total", "finished", "updated"])
        updated = PipelineJob.objects.filter(
            pk=job.pk, state="RUNNING", lease_owner=owner).update(
            progress_done=F("progress_done") + 1, updated=now)
        if updated != 1:
            transaction.set_rollback(True)
            return False
        return True


def _handle_stage_failure(job: PipelineJob, step: PipelineStep,
                          exc: StageFailure, owner: Optional[str] = None) -> bool:
    """带租约条件地记录阶段失败/限流；租约已丢失时返回 False 且不写任何状态。"""
    now = dj_tz.now()
    is_rate_limited = exc.code == "RATE_LIMITED"
    step_state = "WAITING_RATE_LIMIT" if is_rate_limited else "FAILED"
    job_state = ("WAITING_RATE_LIMIT" if is_rate_limited
                 else ("PARTIAL" if exc.partial else "FAILED"))
    retry_at = (exc.retry_at or (now + timedelta(seconds=30))) if is_rate_limited else None
    finished = None if is_rate_limited else now
    with transaction.atomic():
        if owner is not None and not _refresh_lease(job, owner):
            return False
        updated = PipelineJob.objects.filter(
            pk=job.pk, state="RUNNING", lease_owner=(owner or job.lease_owner)).update(
            state=job_state, stage=step.stage, error_code=exc.code, error=exc.message,
            retry_at=retry_at, finished=finished, lease_owner="", updated=now)
        if updated != 1:
            return False
        PipelineStep.objects.filter(pk=step.pk).update(
            state=step_state, error_code=exc.code, error=exc.message,
            finished=now, updated=now)
        return True


def _finish_success(job: PipelineJob, ctx: RunContext, owner: str) -> bool:
    """带租约条件地落 SUCCESS 终态；bundle 登记与终态写入同一原子事务。"""
    now = dj_tz.now()
    with transaction.atomic():
        if not _refresh_lease(job, owner):
            return False
        if job.kind == "EXPORT":
            _publish_bundle_artifact(job, ctx)
        # 恢复路径上快照可能只以 snapshot_id 持久化：补载到上下文
        if ctx.snapshot is None and job.snapshot_id:
            ctx.snapshot = AnalysisSnapshot.objects.filter(
                pk=job.snapshot_id).first()
        if ctx.snapshot is not None and job.snapshot_id is None:
            job.snapshot = ctx.snapshot
            job.snapshot_id = ctx.snapshot.id

        result = _success_result(job, ctx)
        updated = PipelineJob.objects.filter(
            pk=job.pk, state="RUNNING", lease_owner=owner).update(
            state="SUCCESS", stage="DONE", error_code="", error="",
            retry_at=None, finished=now, lease_owner="",
            progress_done=F("progress_total"), snapshot_id=job.snapshot_id,
            result=result, updated=now)
        if updated != 1:
            transaction.set_rollback(True)
            return False
        return True


def _success_result(job: PipelineJob, ctx: RunContext) -> Dict[str, Any]:
    result: Dict[str, Any] = {"kind": job.kind}
    if job.snapshot_id:
        result["snapshot_id"] = str(job.snapshot_id)
    if job.kind == "EXPORT":
        built = ctx.outputs.get("EXPORT") or {}
        result["bundle"] = {
            "path": built.get("path"),
            "bytes": built.get("bytes"),
            "sha256": built.get("sha256"),
            "manifest": built.get("manifest"),
        }
    return result


# ----------------------------------------------------------------------
# 交付包产物登记（只追加）
# ----------------------------------------------------------------------
def attach_bundle_artifact(snapshot_id, built: Dict[str, Any]) -> Artifact:
    """把已构建交付包以只追加 Artifact 登记（section=bundle，新 revision）。"""
    snapshot = AnalysisSnapshot.objects.filter(pk=snapshot_id).first()
    if snapshot is None:
        raise storage.StorageError("NOT_FOUND", "快照不存在", field="snapshot_id")
    revision = storage.next_revision(snapshot.id, "bundle")
    staging = storage.new_staging_dir(snapshot.id)
    try:
        source = Path(built["path"])
        filename = f"report_bundle_v{revision}.zip"
        target = staging / filename
        target.write_bytes(source.read_bytes())
        specs = [dict(name=filename, kind="report_bundle",
                      schema=C.BUNDLE_SCHEMA, content_type="application/zip")]
        arts = storage.publish_section(snapshot.id, "bundle", revision, staging, specs)
        return arts[0]
    finally:
        storage.discard_staging(staging)


def _publish_bundle_artifact(job: PipelineJob, ctx: RunContext) -> None:
    built = ctx.outputs.get("EXPORT")
    if not built:
        return
    # 已登记过 bundle 的任务重复执行不重复追加（新 EXPORT 任务另行登记）
    if job.result and job.result.get("bundle"):
        return
    attach_bundle_artifact(job.snapshot_id, built)


# ----------------------------------------------------------------------
# worker 循环
# ----------------------------------------------------------------------
def run_worker(*, adapter=None, once: bool = False,
               interval: Optional[float] = None,
               max_jobs: Optional[int] = None,
               lease_owner: Optional[str] = None) -> int:
    """运行 worker；返回处理任务数。

    - ``once``：处理完当前可领取任务后退出（--once）；
    - ``interval``：空闲轮询间隔秒数（默认心跳间隔）；
    - ``max_jobs``：本次最多处理任务数；
    - 启动先回收租约过期的失联任务。
    """
    base_owner = lease_owner or default_lease_owner()
    interval = interval or _heartbeat_seconds()
    recover_interrupted()
    processed = 0
    while True:
        # 每次领取生成独立租约令牌（F08.3 BUG-02）
        token = new_lease_token(base_owner)
        job = claim_next(token)
        if job is None:
            if once or (max_jobs is not None and processed >= max_jobs):
                return processed
            import time
            time.sleep(interval)
            continue
        execute_job(job, adapter=adapter, lease_owner=token)
        processed += 1
        if max_jobs is not None and processed >= max_jobs:
            return processed
        if once:
            return processed


def _workspace_dir() -> Path:
    root = Path(settings.PYREPO_WORKSPACE_DIR)
    root.mkdir(parents=True, exist_ok=True)
    return root
