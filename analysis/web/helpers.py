"""F07 Web 视图公共辅助：信封解包、错误态渲染、查询参数与展示格式化。

边界约束（与 C0 契约一致）：
- 视图只通过 analysis.services.gateway 的模块级函数取数；
- 领域错误经 contracts.ERROR_HTTP 映射为 400/403/404/409/500，页面不抛 500；
- 缺失值（None）展示“—”，零值正常显示；比例字段 0–1，展示百分比保留两位。
"""
from __future__ import annotations

from urllib.parse import urlencode
from typing import Any, Dict, Optional

from django.http import HttpResponse
from django.shortcuts import render

from analysis.services import contracts as C
from analysis.services import gateway
from analysis.services.rows import ROW_CONFIG

PAGE_SIZE = 25
TEMPLATE_ROOT = "analysis/app"


# ----------------------------------------------------------------------
# 信封解包与错误态
# ----------------------------------------------------------------------
def unwrap(env: dict) -> tuple[Any, Optional[dict], int]:
    """返回 (data, error, http_status)。成功 error=None，http_status=200。"""
    return env.get("data"), env.get("error"), C.error_status(env)


def error_context(env: dict) -> dict:
    err = env.get("error") or {}
    return {
        "code": err.get("code") or "INTERNAL",
        "message": err.get("message") or "请求失败，请稍后重试",
        "field": err.get("field"),
    }


def render_error(request, env: dict, *, status: Optional[int] = None,
                 extra: Optional[dict] = None) -> HttpResponse:
    ctx: Dict[str, Any] = {"error": error_context(env), "is_error": True}
    if extra:
        ctx.update(extra)
    http = status or C.error_status(env)
    return render(request, f"{TEMPLATE_ROOT}/error.html", ctx, status=http)


# ----------------------------------------------------------------------
# 查询参数解析
# ----------------------------------------------------------------------
def get_int(request, name: str, default: int) -> int:
    raw = request.GET.get(name)
    if raw is None or str(raw).strip() == "":
        return default
    try:
        return int(raw)
    except (TypeError, ValueError):
        return default


def row_filters(section: str, request) -> Dict[str, str]:
    """按 ROW_CONFIG 白名单从查询串提取过滤条件；空值忽略。"""
    cfg = ROW_CONFIG[section]
    allowed = set(cfg["filters"]) | {"q"}
    filters: Dict[str, str] = {}
    for key, value in request.GET.items():
        if key in allowed and str(value).strip() != "":
            filters[key] = str(value).strip()
    return filters


def build_url(base: str, request, *, replace: Optional[dict] = None,
              drop: Optional[set] = None) -> str:
    """保留当前查询串，按需覆盖/剔除参数，用于翻页与筛选链接。"""
    params: Dict[str, str] = {k: v for k, v in request.GET.items()}
    for key in drop or []:
        params.pop(key, None)
    if replace:
        params.update({k: str(v) for k, v in replace.items() if v is not None})
    query = urlencode(params)
    return f"{base}?{query}" if query else base


def sort_urls(base: str, request, sortable: list[str]) -> Dict[str, str]:
    """排序字段 → 保留筛选、剔除页码的链接（模板不能调用带参函数）。"""
    return {field: build_url(base, request, replace={"sort": field}, drop={"page"})
            for field in sortable}


def page_urls(base: str, request, page: int, size: int, has_more: bool) -> Dict[str, Optional[str]]:
    """上一页 / 下一页链接；无可用页时为 None。"""
    result: Dict[str, Optional[str]] = {"prev": None, "next": None}
    if page > 1:
        result["prev"] = build_url(base, request, replace={"page": page - 1})
    if has_more:
        result["next"] = build_url(base, request, replace={"page": page + 1})
    return result


# ----------------------------------------------------------------------
# 展示格式化（模板自动转义；这里只做类型/数值格式化）
# ----------------------------------------------------------------------
def fmt(value: Any, none: str = "—") -> Any:
    return none if value is None else value


def fmt_int(value: Any, none: str = "—") -> str:
    if value is None:
        return none
    try:
        return f"{int(value):,}"
    except (TypeError, ValueError):
        return str(value)


def fmt_pct(ratio: Any, none: str = "—") -> str:
    if ratio is None:
        return none
    try:
        return f"{float(ratio) * 100:.2f}%"
    except (TypeError, ValueError):
        return none


def fmt_bytes(size: Any, none: str = "—") -> str:
    if size is None:
        return none
    try:
        n = float(size)
    except (TypeError, ValueError):
        return str(size)
    for unit in ("B", "KB", "MB", "GB"):
        if n < 1024 or unit == "GB":
            return f"{n:.1f} {unit}" if unit != "B" else f"{int(n)} B"
        n /= 1024
    return none


def fmt_list(values: Any, sep: str = "、") -> str:
    if not values:
        return "—"
    return sep.join(str(v) for v in values if v not in (None, ""))


# ----------------------------------------------------------------------
# 快照页头上下文
# ----------------------------------------------------------------------
def snapshot_context(request, snapshot_id: str) -> tuple[Optional[dict], Optional[HttpResponse]]:
    """拉取快照详情作为页头上下文；失败返回 (None, error_response)。"""
    env = gateway.get_snapshot(snapshot_id)
    if env["error"]:
        return None, render_error(request, env, extra={"snapshot_id": snapshot_id})
    return env["data"], None
