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


# ----------------------------------------------------------------------
# 静态案例（F12-cases-1）展示字典
# 页面只消费 gateway 返回的案例结构；未知状态/分类回退原文，不另算指标。
# ----------------------------------------------------------------------
CASE_STATUS_LABELS = {
    "M": "修改", "A": "新增", "D": "删除", "R": "纯改名",
    "AMBIGUOUS": "配对歧义", "MISSING_SOURCE": "无源码",
}

CASE_CATEGORY_LABELS = {
    "PRODUCTION": "生产", "TEST": "测试", "DOCUMENTATION": "文档",
    "CONFIGURATION": "配置", "OTHER": "其他",
}

PAIR_STATUS_LABELS = {
    "matched": "已配对", "added": "新增函数", "deleted": "删除函数",
    "ambiguous": "配对歧义", "unmatched": "无对应",
}

MISSING_REASON_LABELS = {
    "OLD_OBJECT_MISSING": "旧侧 Git 对象缺失",
    "NEW_OBJECT_MISSING": "新侧 Git 对象缺失",
    "NOT_PYTHON": "非 Python 文件",
    "AST_ERROR": "AST 解析失败",
    "BINARY": "二进制文件",
    "DIFF_TRUNCATED": "Diff 已截断",
    "BLOCK_CC_UNAVAILABLE": "块复杂度不可估",
    "FUNCTION_AMBIGUOUS": "函数配对歧义",
    "NO_FUNCTION_PAIR": "无函数配对",
    "REPO_ANCHOR_MISMATCH": "仓库锚点不一致",
    "SOURCE_EXCLUDED_PRODUCTION": "生产分析已排除（关键词回退 / 说明性变化）",
}

CASE_CATEGORY_ORDER = ("PRODUCTION", "TEST", "DOCUMENTATION", "CONFIGURATION", "OTHER")


def case_status_label(status: Optional[str]) -> str:
    return CASE_STATUS_LABELS.get(str(status or ""), str(status or "—"))


def case_category_label(category: Optional[str]) -> str:
    return CASE_CATEGORY_LABELS.get(str(category or ""), str(category or "—"))


def pair_status_label(status: Optional[str]) -> str:
    return PAIR_STATUS_LABELS.get(str(status or ""), str(status or "—"))


def missing_label(code: Optional[str]) -> str:
    return MISSING_REASON_LABELS.get(str(code or ""), str(code or "—"))


def case_file_groups(files: list) -> list[dict]:
    """按文件分类分组（生产 / 测试 / 文档 / 配置 / 其他），生产与测试分列。

    未识别分类归入“其他”；分组顺序固定，便于模板分别渲染。
    """
    groups: list[dict] = []
    for cat in CASE_CATEGORY_ORDER:
        items = [f for f in files if f.get("category") == cat]
        if items:
            groups.append({"category": cat,
                           "label": CASE_CATEGORY_LABELS.get(cat, cat),
                           "files": items})
    known = {g["category"] for g in groups}
    rest = [f for f in files if f.get("category") not in known]
    if rest:
        groups.append({"category": "OTHER", "label": "其他", "files": rest})
    return groups


def _pair_view(pair: Optional[dict]) -> Optional[dict]:
    if not pair:
        return None
    out = dict(pair)
    out["status_label"] = pair_status_label(pair.get("status"))
    return out


def _file_view(file: dict) -> dict:
    out = dict(file)
    out["status_label"] = case_status_label(file.get("status"))
    out["category_label"] = case_category_label(file.get("category"))
    out["pair"] = _pair_view(file.get("pair"))
    # 多函数文件：主配对之外的可选配对列表（元素结构与主配对相同）
    out["pairs"] = [_pair_view(p) for p in (file.get("pairs") or [])]
    out["missing_labels"] = [missing_label(code)
                             for code in (file.get("missing") or [])]
    out["diff"] = file.get("diff")
    return out


def case_view(case: dict) -> dict:
    """规范化案例结构，附上展示标签与文件分组；不重算任何指标。"""
    out = dict(case)
    files = [_file_view(f) for f in (case.get("files") or [])]
    out["files"] = files
    out["groups"] = case_file_groups(files)
    out["has_synthetic_diff"] = any(
        (f.get("diff") or {}).get("origin") == "synthetic" for f in files)
    # 案例汇总层缺失原因码 → 中文标签（与文件层 missing_labels 同口径），主展示中文标签，
    # 原始码保留为次要括注；避免原样把编码重复展示两遍。
    summary = out.get("summary") or {}
    out["summary_missing"] = [
        {"code": code, "label": missing_label(code)}
        for code in (summary.get("missing") or [])
    ]
    return out
