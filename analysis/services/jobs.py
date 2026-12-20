"""F08 统一任务服务：ANALYZE / REGISTER / EXPORT / HISTORY 共用。

对外接口（gateway 委托 / F07 表单 / 管理命令共用）：

    submit(spec: dict, request_id: str) -> dict
        spec 按 kind 规范化：
          ANALYZE: {"kind":"ANALYZE","repo":"owner/name","window_start":ISO UTC,
                    "window_end":ISO UTC,"profile":"research"}
          EXPORT:  {"kind":"EXPORT","snapshot_id":"<uuid>"}
          HISTORY: {"kind":"HISTORY","snapshot_id":"<uuid>"}
          REGISTER:仅管理命令/内部编排使用（Web 不可提交，submit 拒绝该 kind）
        request_id: 非空、<=64 字符、仅 [A-Za-z0-9_-]（幂等键）。
        返回 {"job_id": str, "state": "QUEUED", "reused": bool, "stage": "...",
              "kind": "..."}。
        - 同 request_id + 同规范化 spec → 返回原 Job（reused=True）；
        - 同 request_id + 不同 spec → GatewayError("CONFLICT", ...)；
        - 非法参数 → GatewayError("INVALID_PARAM", message, field=...)。

    retry(job_id: str, request_id: str) -> dict
        仅 FAILED / INTERRUPTED / PARTIAL 可重试：保留旧 attempt 记录，attempt+1，
        state=QUEUED，stage 从失败阶段恢复；其余状态 → GatewayError("CONFLICT")。
        返回同 submit。

    get_job_payload(job_id: str) -> dict
        返回 {"job_id","kind","state","stage","attempt","repo","window_start",
              "window_end","profile","progress":{"done","total","percent"}|null,
              "retry_at","error":{"code","message"}|null,"created_at","started_at",
              "finished_at","updated_at","snapshot_id","result",
              "steps":[{"stage","attempt","state","progress","error_code",
                        "error","started_at","finished_at"}]}；
        不存在/非法 UUID → GatewayError("NOT_FOUND"/"INVALID_PARAM")。

    list_jobs_payload(page: int, size: int) -> dict
        返回 {"items":[任务摘要...],"total","page","size"}，按 created 降序 + id。
"""
from __future__ import annotations

import re
import uuid
from typing import Any, Dict, List, Optional

from analysis.models import AnalysisSnapshot, Artifact, PipelineJob, PipelineStep
from analysis.services import contracts as C
from analysis.services.contracts import GatewayError

_REQUEST_ID_RE = re.compile(r"[A-Za-z0-9_-]{1,64}")
_WEB_KINDS = {"ANALYZE", "EXPORT", "HISTORY"}
ALL_KINDS = {"ANALYZE", "REGISTER", "EXPORT", "HISTORY"}
RETRYABLE_STATES = {"FAILED", "INTERRUPTED", "PARTIAL"}

# ANALYZE 阶段计划（pipeline 编排顺序；适配器逐阶段执行）
# STAGE_SNAPSHOT：把已完成的 trace/changes/research 受控产物登记为暂存快照；
# HISTORY：基于暂存快照生成 F06 历史；VALIDATE：产物/锚点/摘要一致性复核；
# PUBLISH：追加发布回执，暂存转正式。
ANALYZE_STAGES = [
    "PREPARE", "COLLECT", "EVIDENCE", "FREEZE", "TRACE",
    "CHANGES", "REPORT", "STAGE_SNAPSHOT", "HISTORY", "VALIDATE", "PUBLISH",
]


def is_provisional(snap: AnalysisSnapshot) -> bool:
    """快照是否为暂存记录：资格 JSON 中 provisional=true 且无发布回执。

    暂存快照不得被普通页面/EXPORT/HISTORY 任务当作已完成结果读取；
    转正 = PUBLISH 阶段追加发布回执（Artifact kind=snapshot_published），
    快照行本身不可变。
    """
    qual = snap.qualification or {}
    if qual.get("provisional") is not True:
        return False
    receipt = Artifact.objects.filter(
        snapshot=snap, kind="snapshot_published").first()
    return receipt is None


# ----------------------------------------------------------------------
# 规范化与校验
# ----------------------------------------------------------------------
def _normalize_request_id(value: Any, *, field: str = "request_id") -> str:
    text = str(value or "").strip()
    if not _REQUEST_ID_RE.fullmatch(text):
        raise GatewayError("INVALID_PARAM",
                           "request_id 必须为 1–64 位字母数字或 _ -", field=field)
    return text


def _parse_snapshot_id(value: Any, *, field: str = "snapshot_id") -> uuid.UUID:
    if value is None or value == "":
        raise GatewayError("INVALID_PARAM", f"{field} 缺失", field=field)
    try:
        return uuid.UUID(str(value))
    except (ValueError, TypeError, AttributeError):
        raise GatewayError("INVALID_UUID", f"{field} 不是合法 UUID", field=field)


def _validate_snapshot_exists(sid: uuid.UUID) -> AnalysisSnapshot:
    snap = AnalysisSnapshot.objects.filter(pk=sid).first()
    if snap is None or is_provisional(snap):
        raise GatewayError("NOT_FOUND", "快照不存在或暂存中不可用", field="snapshot_id")
    return snap


def normalize_spec(spec: Any, *, allow_register: bool = False) -> Dict[str, Any]:
    """把提交的 spec 规范化为可摘要、可落库的字典；非法抛 GatewayError。"""
    if not isinstance(spec, dict):
        raise GatewayError("INVALID_PARAM", "spec 必须为对象", field="spec")
    kind = str(spec.get("kind") or "ANALYZE").upper()
    if kind not in ALL_KINDS:
        raise GatewayError("INVALID_PARAM", f"不支持的 kind：{kind}", field="kind")
    if kind == "REGISTER" and not allow_register:
        raise GatewayError("INVALID_PARAM",
                           "REGISTER 任务仅可由管理命令/内部编排提交", field="kind")

    normalized: Dict[str, Any] = {"kind": kind}

    if kind == "ANALYZE":
        try:
            repo = C.normalize_repo_slug(str(spec.get("repo") or ""))
        except ValueError as exc:
            raise GatewayError("INVALID_PARAM", str(exc), field="repo")
        ws = C.parse_utc(spec.get("window_start"), field="window_start")
        we = C.parse_utc(spec.get("window_end"), field="window_end")
        if we <= ws:
            raise GatewayError("INVALID_PARAM", "结束时间必须晚于开始时间",
                               field="window_end")
        profile = str(spec.get("profile") or "research")
        if profile != "research":
            raise GatewayError("INVALID_PARAM", "profile 仅支持 research",
                               field="profile")
        normalized.update(
            repo=repo, window_start=C.iso_utc(ws),
            window_end=C.iso_utc(we), profile="research")
    elif kind in ("EXPORT", "HISTORY"):
        sid = _parse_snapshot_id(spec.get("snapshot_id"))
        _validate_snapshot_exists(sid)
        normalized["snapshot_id"] = str(sid)
    elif kind == "REGISTER":
        # 内部编排使用：登记既有 F03/F04/F05 运行或夹具；字段原样透传并校验类型。
        for key in ("collection_run", "trace_run", "change_run"):
            raw = spec.get(key)
            if raw is not None and not isinstance(raw, int):
                raise GatewayError("INVALID_PARAM", f"{key} 必须为整数", field=key)
        for key in ("trace_dir", "change_dir", "report_dir", "fixture"):
            raw = spec.get(key)
            if raw is not None and not isinstance(raw, str):
                raise GatewayError("INVALID_PARAM", f"{key} 必须为字符串", field=key)
        normalized.update({k: spec.get(k) for k in (
            "collection_run", "trace_run", "change_run", "trace_dir",
            "change_dir", "report_dir", "fixture", "source")})
    return normalized


# ----------------------------------------------------------------------
# 任务记录构造
# ----------------------------------------------------------------------
def _job_from_spec(spec: Dict[str, Any], request_id: str) -> PipelineJob:
    digest = C.digest_obj(spec)
    job = PipelineJob(
        kind=spec["kind"], request_id=request_id, spec=spec, spec_digest=digest,
        repo=spec.get("repo", ""), profile=spec.get("profile", ""),
        state="QUEUED", stage="QUEUED", attempt=1,
        progress_done=0, progress_total=len(ANALYZE_STAGES)
        if spec["kind"] == "ANALYZE" else 0,
    )
    if spec["kind"] == "ANALYZE":
        job.window_start = C.parse_utc(spec["window_start"], field="window_start")
        job.window_end = C.parse_utc(spec["window_end"], field="window_end")
    elif spec["kind"] in ("EXPORT", "HISTORY"):
        snap = AnalysisSnapshot.objects.get(pk=spec["snapshot_id"])
        job.snapshot = snap
        job.repo = snap.repository
        job.window_start = snap.window_start
        job.window_end = snap.window_end
    return job


def submit(spec: dict, request_id: str) -> dict:
    """入队一个新任务；幂等键重复提交返回原任务（reused=True）。"""
    rid = _normalize_request_id(request_id)
    normalized = normalize_spec(spec, allow_register=False)
    from analysis.services import demo
    demo.ensure_submittable(normalized["kind"])  # F09：演示模式仅允许 EXPORT
    digest = C.digest_obj(normalized)

    existing = PipelineJob.objects.filter(request_id=rid).first()
    if existing is not None:
        if existing.spec_digest != digest:
            raise GatewayError("CONFLICT", "同一 request_id 对应不同参数",
                               field="request_id")
        return {"job_id": str(existing.id), "state": existing.state,
                "reused": True, "stage": existing.stage, "kind": existing.kind}

    job = _job_from_spec(normalized, rid)
    job.save()
    return {"job_id": str(job.id), "state": job.state, "reused": False,
            "stage": job.stage, "kind": job.kind}


def submit_register(spec: dict, request_id: str) -> dict:
    """内部/管理命令入口：允许 REGISTER kind（Web 不经过此函数）。"""
    rid = _normalize_request_id(request_id)
    normalized = normalize_spec(spec, allow_register=True)
    digest = C.digest_obj(normalized)
    existing = PipelineJob.objects.filter(request_id=rid).first()
    if existing is not None:
        if existing.spec_digest != digest:
            raise GatewayError("CONFLICT", "同一 request_id 对应不同参数",
                               field="request_id")
        return {"job_id": str(existing.id), "state": existing.state,
                "reused": True, "stage": existing.stage, "kind": existing.kind}
    job = _job_from_spec(normalized, rid)
    job.save()
    return {"job_id": str(job.id), "state": job.state, "reused": False,
            "stage": job.stage, "kind": job.kind}


def retry(job_id: str, request_id: str) -> dict:
    """重试可恢复任务：保留旧 attempt 步骤记录，attempt+1 后回 QUEUED。"""
    rid = _normalize_request_id(request_id)
    try:
        jid = uuid.UUID(str(job_id))
    except (ValueError, TypeError, AttributeError):
        raise GatewayError("NOT_FOUND", "任务不存在", field="job_id")
    job = PipelineJob.objects.filter(pk=jid).first()
    if job is None:
        raise GatewayError("NOT_FOUND", "任务不存在", field="job_id")
    if job.state not in RETRYABLE_STATES:
        raise GatewayError(
            "CONFLICT",
            f"任务状态 {job.state} 不可重试（仅 FAILED/INTERRUPTED/PARTIAL）",
            field="job_id")
    from analysis.services import demo
    demo.ensure_submittable(job.kind)  # F09：演示模式仅允许重试 EXPORT
    other = PipelineJob.objects.filter(request_id=rid).exclude(pk=job.pk).first()
    if other is not None:
        raise GatewayError("CONFLICT", "request_id 已被其他任务使用",
                           field="request_id")

    job.attempt += 1
    job.state = "QUEUED"
    job.stage = "QUEUED"
    job.lease_owner = ""
    job.heartbeat = None
    job.retry_at = None
    job.error_code = ""
    job.error = ""
    job.started = None
    job.finished = None
    job.save(update_fields=[
        "attempt", "state", "stage", "lease_owner", "heartbeat", "retry_at",
        "error_code", "error", "started", "finished", "updated"])
    return {"job_id": str(job.id), "state": job.state, "reused": False,
            "stage": job.stage, "kind": job.kind}


# ----------------------------------------------------------------------
# 载荷构造
# ----------------------------------------------------------------------
def _progress_block(done: int, total: int) -> Optional[dict]:
    if not total:
        return None
    return {"done": int(done), "total": int(total),
            "percent": round(100.0 * done / total, 1)}


def _step_payload(step: PipelineStep) -> dict:
    return {
        "stage": step.stage,
        "attempt": step.attempt,
        "state": step.state,
        "progress": _progress_block(step.progress_done, step.progress_total),
        "error_code": step.error_code,
        "error": step.error,
        "started_at": C.iso_utc(step.started),
        "finished_at": C.iso_utc(step.finished),
    }


def get_job_payload(job_id: str) -> dict:
    try:
        jid = uuid.UUID(str(job_id))
    except (ValueError, TypeError, AttributeError):
        raise GatewayError("NOT_FOUND", "任务不存在", field="job_id")
    job = PipelineJob.objects.filter(pk=jid).first()
    if job is None:
        raise GatewayError("NOT_FOUND", "任务不存在", field="job_id")
    return _payload(job)


def _payload(job: PipelineJob) -> dict:
    steps = list(PipelineStep.objects.filter(job=job).order_by("attempt", "stage"))
    error = ({"code": job.error_code, "message": job.error}
             if job.error_code else None)
    return {
        "job_id": str(job.id),
        "kind": job.kind,
        "state": job.state,
        "stage": job.stage,
        "attempt": job.attempt,
        "repo": job.repo,
        "window_start": C.iso_utc(job.window_start),
        "window_end": C.iso_utc(job.window_end),
        "profile": job.profile,
        "progress": _progress_block(job.progress_done, job.progress_total),
        "retry_at": C.iso_utc(job.retry_at),
        "error": error,
        "created_at": C.iso_utc(job.created),
        "started_at": C.iso_utc(job.started),
        "finished_at": C.iso_utc(job.finished),
        "updated_at": C.iso_utc(job.updated),
        "snapshot_id": str(job.snapshot_id) if job.snapshot_id else None,
        "result": job.result or {},
        "steps": [_step_payload(s) for s in steps],
    }


def list_jobs_payload(page: int, size: int) -> dict:
    p, s = C.validate_paging(page, size)
    qs = PipelineJob.objects.all().order_by("-created", "id")
    total = qs.count()
    offset = (p - 1) * s
    items: List[dict] = []
    for job in qs[offset:offset + s]:
        full = _payload(job)
        items.append({k: full[k] for k in (
            "job_id", "kind", "state", "stage", "attempt", "repo",
            "window_start", "window_end", "profile", "progress", "error",
            "created_at", "started_at", "finished_at", "snapshot_id")})
    return {"items": items, "total": total, "page": p, "size": s}
