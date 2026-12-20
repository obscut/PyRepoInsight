"""F07 Web 操作台视图。

所有数据一律经 analysis.services.gateway 模块级函数获取；视图不直读 ORM、
不扫描 var/、不调用 core/*、不在模板中重算统计。写操作（submit/retry）经
gateway 入队；下载经 gateway.open_artifact 校验归属与摘要。
"""
from __future__ import annotations

import logging
import uuid
from typing import Any, Dict, Optional

from django.http import HttpResponse, JsonResponse
from django.shortcuts import redirect, render
from django.views.decorators.http import require_GET, require_POST, require_http_methods

from analysis.services import contracts as C
from analysis.services import gateway
from analysis.services.rows import ROW_CONFIG
from analysis.web import helpers as H

logger = logging.getLogger(__name__)

ROW_SECTIONS = ("edges", "changesets", "files", "functions", "issues",
                "months", "hotspots")


# ----------------------------------------------------------------------
# 静态案例（F12-cases-1，只读）
# ----------------------------------------------------------------------
def _cases_call(method: str, *args) -> dict:
    """案例区块网关调用：F14 接口未就绪时返回可读 409，不向页面抛 500。

    成功 / 领域错误均经网关信封返回；页面不在视图或模板重算指标。
    """
    impl = gateway.get_gateway()
    if not hasattr(impl, method):
        return C.fail(C.GatewayError(
            "SECTION_UNAVAILABLE",
            "案例查询区块尚未随服务发布（F14 接口未就绪）", field="cases"))
    try:
        data = getattr(impl, method)(*args)
    except C.GatewayError as exc:
        return C.fail(exc)
    except Exception:  # noqa: BLE001 - 统一 500 信封，不向页面泄露堆栈
        logger.exception("gateway.%s 内部错误", method)
        return C.fail(C.GatewayError("INTERNAL", "内部错误，请稍后重试"))
    return C.ok(data)


@require_GET
def cases(request, snapshot_id: str):
    snap, err = H.snapshot_context(request, snapshot_id)
    if err is not None:
        return err
    env = _cases_call("list_cases", snapshot_id)
    if env["error"]:
        return H.render_error(request, env, extra={"snapshot": snap})
    data = env["data"]
    items = data.get("items") or []
    return render(request, "analysis/app/cases.html", {
        "snapshot": snap, "cases": data, "items": items,
        "total": data.get("total"),
    })


@require_GET
def case_detail(request, snapshot_id: str, case_id: str):
    snap, err = H.snapshot_context(request, snapshot_id)
    if err is not None:
        return err
    case_id = str(case_id or "").strip()
    env = _cases_call("get_case", snapshot_id, case_id)
    if env["error"]:
        return H.render_error(request, env, extra={"snapshot": snap})
    data = env["data"]
    case = H.case_view(data.get("case") or {})
    return render(request, "analysis/app/case_detail.html", {
        "snapshot": snap, "case": case, "case_meta": data, "groups": case["groups"],
    })


# ----------------------------------------------------------------------
# 1. 数据总览
# ----------------------------------------------------------------------
def _overview_payload(snapshot_id: str) -> tuple[Optional[dict], Optional[HttpResponse]]:
    snap_env = gateway.get_snapshot(snapshot_id)
    if snap_env["error"]:
        return None, H.render_error(None, snap_env)
    snap = snap_env["data"]

    months: list[dict] = []
    months_note: Optional[str] = None
    months_env = gateway.get_rows(snapshot_id, "months", size=100)
    if months_env["error"]:
        months_note = months_env["error"]["message"]
    else:
        months = months_env["data"]["items"]

    hotspots: list[dict] = []
    hotspots_env = gateway.get_rows(snapshot_id, "hotspots", size=10)
    if not hotspots_env["error"]:
        hotspots = hotspots_env["data"]["items"]

    changeset_agg: Dict[str, Any] = {
        "production_files": 0, "test_files": 0, "other_files": 0,
        "production_churn": 0, "test_churn": 0, "other_churn": 0,
    }
    changesets: list[dict] = []
    changes_env = gateway.get_rows(snapshot_id, "changesets", size=100)
    if not changes_env["error"]:
        changesets = changes_env["data"]["items"]
        for row in changesets:
            for key in ("production_files", "test_files", "other_files"):
                changeset_agg[key] += int(row.get(key) or 0)
            for key in ("production_churn", "test_churn", "other_churn"):
                changeset_agg[key] += int(row.get(key) or 0)

    payload = {
        "snapshot": snap,
        "months": months,
        "months_note": months_note,
        "hotspots": hotspots,
        "changesets": changesets,
        "changeset_agg": changeset_agg,
    }
    return payload, None


@require_GET
def overview(request):
    listing = gateway.list_snapshots()
    items = listing["data"]["items"] if not listing["error"] else []

    selected = (request.GET.get("snapshot") or "").strip()
    payload: Dict[str, Any] = {"snapshots": items, "selected_id": selected}

    if selected:
        data, err = _overview_payload(selected)
        if err is not None:
            return err
        payload.update(data)
    elif items:
        payload["selected_id"] = items[0]["snapshot_id"]
        data, err = _overview_payload(items[0]["snapshot_id"])
        if err is not None:
            return err
        payload.update(data)

    return render(request, "analysis/app/overview.html", payload)


@require_GET
def snapshot_detail(request, snapshot_id: str):
    data, err = _overview_payload(snapshot_id)
    if err is not None:
        return err
    listing = gateway.list_snapshots()
    items = listing["data"]["items"] if not listing["error"] else []
    data["snapshots"] = items
    data["selected_id"] = snapshot_id
    return render(request, "analysis/app/overview.html", data)


# ----------------------------------------------------------------------
# 2. 仓库管理
# ----------------------------------------------------------------------
@require_GET
def repos(request):
    repo = (request.GET.get("repo") or "").strip() or None
    page = H.get_int(request, "page", 1)
    env = gateway.list_snapshots(repo=repo, page=page, size=H.PAGE_SIZE)
    if env["error"]:
        return H.render_error(request, env)
    data = env["data"]
    # 仓库筛选下拉候选（按 repo 去重）
    repos_seen: list[str] = []
    for item in data["items"]:
        if item["repo"] not in repos_seen:
            repos_seen.append(item["repo"])
    repos_base = "/app/repos/"
    return render(request, "analysis/app/repos.html", {
        "snapshots": data["items"], "total": data["total"],
        "page": data["page"], "size": data["size"], "repo": repo or "",
        "repos_seen": repos_seen,
        "page_urls": H.page_urls(repos_base, request, data["page"], data["size"],
                                 len(data["items"]) == data["size"]),
    })


# ----------------------------------------------------------------------
# 4/5. 行数据页（edges / changesets / files / functions）
# ----------------------------------------------------------------------
def _rows_page(request, snapshot_id: str, section: str, template: str,
               title: str, extra_ctx: Optional[dict] = None):
    snap, err = H.snapshot_context(request, snapshot_id)
    if err is not None:
        return err

    filters = H.row_filters(section, request)
    sort = (request.GET.get("sort") or "").strip() or None
    page = H.get_int(request, "page", 1)
    env = gateway.get_rows(snapshot_id, section, filters=filters,
                           page=page, size=H.PAGE_SIZE, sort=sort)
    if env["error"]:
        return H.render_error(request, env, extra={"snapshot": snap})
    rows = env["data"]
    base = f"/app/snapshots/{snapshot_id}/{section}/"
    ctx: Dict[str, Any] = {
        "snapshot": snap, "rows": rows, "section": section, "title": title,
        "filters": filters, "sort": sort or "",
        "sort_urls": H.sort_urls(base, request, ROW_CONFIG[section]["sortable"]),
        "page_urls": H.page_urls(base, request, rows["page"], rows["size"],
                                 len(rows["items"]) == rows["size"]),
    }
    if extra_ctx:
        ctx.update(extra_ctx)
    return render(request, template, ctx)


@require_GET
def edges(request, snapshot_id: str):
    return _rows_page(request, snapshot_id, "edges",
                      "analysis/app/edges.html", "缺陷关联")


@require_GET
def changes(request, snapshot_id: str):
    section = (request.GET.get("section") or "changesets").strip()
    if section not in ("changesets", "files", "functions"):
        section = "changesets"
    changes_base = f"/app/snapshots/{snapshot_id}/changes/"
    extra_ctx = {
        "section_options": ("changesets", "files", "functions"),
        "section_urls": {opt: H.build_url(changes_base, request,
                                          replace={"section": opt}, drop={"page"})
                         for opt in ("changesets", "files", "functions")},
        "file_categories": ["PRODUCTION", "TEST", "DOCUMENTATION", "CONFIGURATION", "OTHER"],
        "file_change_types": ["ADDED", "MODIFIED", "UNCHANGED", "UNMATCHED", "NON_PYTHON"],
        "func_change_types": ["ADDED", "MODIFIED", "UNCHANGED", "UNMATCHED"],
        "match_methods": ["P1", "P2", "UNMATCHED"],
    }
    return _rows_page(request, snapshot_id, section,
                      "analysis/app/changes.html", "代码分析", extra_ctx=extra_ctx)


# ----------------------------------------------------------------------
# 6. 统计分析
# ----------------------------------------------------------------------
@require_GET
def research(request, snapshot_id: str):
    snap, err = H.snapshot_context(request, snapshot_id)
    if err is not None:
        return err
    env = gateway.get_report(snapshot_id)
    if env["error"]:
        return H.render_error(request, env, extra={"snapshot": snap})
    report = env["data"]
    rq2 = report.get("rq2") or {}
    fv = rq2.get("file_validity") or {}
    metrics = rq2.get("metrics") or {}
    rq2_rows = [{"metric": metric, "vals": vals, "desc": metrics.get(metric)}
                for metric, vals in fv.items()]
    return render(request, "analysis/app/research.html", {
        "snapshot": snap, "report": report, "rq2_rows": rq2_rows,
    })


# ----------------------------------------------------------------------
# 7. 仓库对比
# ----------------------------------------------------------------------
@require_GET
def compare(request):
    listing = gateway.list_snapshots(size=100)
    items = listing["data"]["items"] if not listing["error"] else []

    selected = [v for v in request.GET.getlist("snapshot") if v.strip()]
    result: Optional[dict] = None
    error: Optional[dict] = None
    metric_rows: list[dict] = []
    months_series: list[dict] = []
    status = 200

    if len(selected) >= 2:
        env = gateway.compare_snapshots(selected)
        if env["error"]:
            error = H.error_context(env)
            status = H.C.error_status(env)
        else:
            result = env["data"]
            for key in result.get("metric_order", []):
                cells: list[dict] = []
                label = unit = None
                for row in result["rows"]:
                    m = row.get("metrics", {}).get(key, {})
                    label = m.get("label") or label
                    unit = m.get("unit") or unit
                    cells.append({
                        "repo": row["repo"], "source": row["source"],
                        "window_start": row["window_start"],
                        "window_end": row["window_end"],
                        "value": m.get("value"), "available": bool(m.get("available")),
                        "reason": m.get("reason"), "n": m.get("n"),
                        "numerator": m.get("numerator"), "denominator": m.get("denominator"),
                    })
                # 归一化指标（每百次落地等）与原始计数指标分组展示
                scale = "normalized" if key == "bugs_per_100_landings" else "raw"
                metric_rows.append({"key": key, "label": label or key,
                                    "unit": unit, "scale": scale, "cells": cells})
            # 各快照 F06 月数据，供同尺度趋势图；缺失月份断线不补零
            repo_by_sid = {r["snapshot_id"]: r["repo"] for r in result["rows"]}
            for sid in selected:
                m_env = gateway.get_rows(sid, "months", size=100)
                if m_env["error"]:
                    continue
                months_series.append({"snapshot_id": sid,
                                      "label": repo_by_sid.get(sid, sid),
                                      "items": m_env["data"]["items"]})

    return render(request, "analysis/app/compare.html", {
        "snapshots": items, "selected": selected,
        "result": result, "error": error, "metric_rows": metric_rows,
        "months_series": months_series,
    }, status=status)


# ----------------------------------------------------------------------
# 8. 数据导出 / 产物下载
# ----------------------------------------------------------------------
@require_GET
def exports(request, snapshot_id: str):
    snap, err = H.snapshot_context(request, snapshot_id)
    if err is not None:
        return err
    env = gateway.list_artifacts(snapshot_id)
    if env["error"]:
        return H.render_error(request, env, extra={"snapshot": snap})
    return render(request, "analysis/app/exports.html", {
        "snapshot": snap, "artifacts": env["data"]["items"],
        "total": env["data"]["total"],
    })


@require_GET
def artifact_download(request, snapshot_id: str, artifact_id: str):
    env = gateway.open_artifact(snapshot_id, artifact_id)
    if env["error"]:
        return H.render_error(request, env, extra={"snapshot_id": snapshot_id})
    data = env["data"]
    artifact = data["artifact"]
    with open(data["path"], "rb") as fh:
        body = fh.read()
    response = HttpResponse(body, content_type=artifact.get("content_type")
                            or "application/octet-stream")
    response["Content-Disposition"] = (
        f'attachment; filename="{artifact.get("filename", artifact_id)}"')
    response["X-Sha256"] = artifact.get("sha256") or ""
    response["X-Artifact-Id"] = str(artifact.get("artifact_id", artifact_id))
    return response


# ----------------------------------------------------------------------
# 3. 采集任务
# ----------------------------------------------------------------------
def _snapshot_options() -> list[dict]:
    env = gateway.list_snapshots(size=100)
    return env["data"]["items"] if not env["error"] else []


@require_http_methods(["GET", "POST"])
def jobs(request):
    if request.method == "POST":
        return job_submit(request)
    page = H.get_int(request, "page", 1)
    env = gateway.list_jobs(page=page, size=H.PAGE_SIZE)
    data = env["data"] if not env["error"] else {"items": [], "total": 0, "page": 1, "size": H.PAGE_SIZE}
    request_id = str(uuid.uuid4())
    return render(request, "analysis/app/jobs.html", {
        "jobs": data["items"], "total": data["total"],
        "page": data["page"], "size": data["size"],
        "snapshots": _snapshot_options(),
        "form_request_id": request_id,
        "form_values": {}, "form_error": None,
    })


def _build_spec(form: Dict[str, str]) -> Dict[str, Any]:
    kind = (form.get("kind") or "ANALYZE").strip().upper()
    if kind not in ("ANALYZE", "EXPORT", "HISTORY"):
        kind = "ANALYZE"
    if kind == "ANALYZE":
        return {
            "kind": kind,
            "repo": form.get("repo", "").strip(),
            "window_start": form.get("window_start", "").strip(),
            "window_end": form.get("window_end", "").strip(),
            "profile": "research",
        }
    return {"kind": kind, "snapshot_id": form.get("snapshot_id", "").strip()}


def _jobs_render(request, *, status: int = 200, error: Optional[dict] = None,
                  form_values: Optional[dict] = None):
    page = H.get_int(request, "page", 1)
    env = gateway.list_jobs(page=page, size=H.PAGE_SIZE)
    data = env["data"] if not env["error"] else {"items": [], "total": 0, "page": 1, "size": H.PAGE_SIZE}
    request_id = (form_values or {}).get("request_id") or str(uuid.uuid4())
    return render(request, "analysis/app/jobs.html", {
        "jobs": data["items"], "total": data["total"],
        "page": data["page"], "size": data["size"],
        "snapshots": _snapshot_options(),
        "form_request_id": request_id,
        "form_values": form_values or {}, "form_error": error,
    }, status=status)


@require_POST
def job_submit(request):
    form = {k: (v if isinstance(v, str) else v) for k, v in request.POST.items()}
    request_id = (form.get("request_id") or "").strip() or str(uuid.uuid4())
    spec = _build_spec(form)
    env = gateway.submit(spec, request_id)
    if env["error"]:
        return _jobs_render(request, status=H.C.error_status(env),
                            error=H.error_context(env), form_values=form)
    job_id = env["data"]["job_id"]
    return redirect(f"/app/jobs/{job_id}/")


@require_GET
def job_detail(request, job_id: str):
    env = gateway.get_job(job_id)
    if env["error"]:
        return H.render_error(request, env)
    job = env["data"]
    retry_request_id = str(uuid.uuid4())
    return render(request, "analysis/app/job_detail.html", {
        "job": job, "retry_request_id": retry_request_id,
    })


@require_GET
def job_status(request, job_id: str):
    """任务状态只读 JSON 端点（轮询用），不做任何变更。"""
    env = gateway.get_job(job_id)
    return JsonResponse(env, status=H.C.error_status(env))


@require_POST
def job_retry(request, job_id: str):
    request_id = (request.POST.get("request_id") or "").strip() or str(uuid.uuid4())
    env = gateway.retry(job_id, request_id)
    if env["error"]:
        return H.render_error(request, env)
    return redirect(f"/app/jobs/{job_id}/")
