"""C0 共享契约 v1（gateway-1）——F06 / F07 / F08 共同依赖的常量与工具。

本模块不访问数据库、文件系统或网络。所有响应统一为信封：

    {"schema": "gateway-1", "data": <data|null>, "warnings": [...], "error": null | {...}}

失败时 data=null，error 含 code、message、field（可为 null）。HTTP 映射：
参数 400、CSRF 403（Web 层）、对象不存在 404、冲突/资格不足/不可用 409、
已入队 202、内部异常 500。领域层不耦合 HTTP。

契约字段、单位、口径变更必须升级 GATEWAY_SCHEMA 并同步夹具、页面与导出。
"""
from __future__ import annotations

import hashlib
import json
from datetime import datetime, timezone as _tz
from typing import Any, Optional

GATEWAY_SCHEMA = "gateway-1"
FIXTURE_SCHEMA = "v3-fixture-1"
HISTORY_SCHEMA = "F06-history-1"
HISTORY_PROTOCOL = "history-1"
COMPARE_PROTOCOL = "compare-1"
COMPARE_SCHEMA = "F06-comparison-1"
BUNDLE_SCHEMA = "bundle-1"
# F12：静态案例区块（可选；不改变核心四区块 available_sections 语义）
CASES_SCHEMA = "F12-cases-1"
CASE_RULE_VERSION = "F12-metrics-1"

DEFAULT_PAGE_SIZE = 25
MAX_PAGE_SIZE = 100

# 行数据 section 白名单；每个 section 依赖的快照区块
SECTIONS = ("edges", "landings", "changesets", "files", "functions",
            "issues", "months", "hotspots")
SECTION_SOURCE = {
    "edges": "trace",
    "landings": "trace",
    "changesets": "changes",
    "files": "changes",
    "functions": "changes",
    "issues": "research",
    "months": "history",
    "hotspots": "history",
}

# 快照区块（available_sections 的顺序）
BLOCKS = ("trace", "changes", "research", "history")

# 各区块的规范产物规格：文件名 -> (artifact kind, content_type, schema 或 None=从内容读取)
ARTIFACT_SPECS = {
    "trace": {
        "summary.json": ("trace_summary", "application/json", None),
        "edges.csv": ("trace_edges", "text/csv", "csv"),
        "exclusions.csv": ("trace_exclusions", "text/csv", "csv"),
        "landings.csv": ("trace_landings", "text/csv", "csv"),
    },
    "changes": {
        "summary.json": ("change_summary", "application/json", None),
        "changesets.csv": ("change_changesets", "text/csv", "csv"),
        "files.csv": ("change_files", "text/csv", "csv"),
        "functions.csv": ("change_functions", "text/csv", "csv"),
    },
    "research": {
        "summary.json": ("research_summary", "application/json", None),
        "pr_samples.csv": ("research_pr_samples", "text/csv", "csv"),
        "file_metrics.csv": ("research_file_metrics", "text/csv", "csv"),
        "function_pairs.csv": ("research_function_pairs", "text/csv", "csv"),
        "rq1_issues.csv": ("research_rq1_issues", "text/csv", "csv"),
        "group_summary.csv": ("research_group_summary", "text/csv", "csv"),
    },
    "history": {
        "history.json": ("history_summary", "application/json", None),
        "commits.csv": ("history_commits", "text/csv", "csv"),
        "touches.csv": ("history_touches", "text/csv", "csv"),
        "months.csv": ("history_months", "text/csv", "csv"),
        "hotspots.csv": ("history_hotspots", "text/csv", "csv"),
    },
    # F12 可选区块：静态案例（docs/F12-F13-cases-contract.md）。不属于 BLOCKS 核心四区块。
    "cases": {
        "cases.json": ("cases_summary", "application/json", None),
    },
}

# 可选扩展区块（可出现在快照中，但不改变 available_sections / warnings 语义）
OPTIONAL_BLOCKS = ("cases",)

# 产物 kind -> (section, filename, content_type)
ARTIFACT_KINDS = {}
for _section, _files in ARTIFACT_SPECS.items():
    for _filename, (_kind, _ctype, _schema) in _files.items():
        ARTIFACT_KINDS[_kind] = (_section, _filename, _ctype)

BLOCK_PRIMARY_KIND = {
    "trace": "trace_summary",
    "changes": "change_summary",
    "research": "research_summary",
    "history": "history_summary",
    "cases": "cases_summary",
}

# 错误码 -> 默认 HTTP 状态
ERROR_HTTP = {
    "INVALID_PARAM": 400,
    "INVALID_UUID": 400,
    "NOT_FOUND": 404,
    "CONFLICT": 409,
    "SECTION_UNAVAILABLE": 409,
    "REPORT_UNAVAILABLE": 409,
    "BUNDLE_UNAVAILABLE": 409,
    "INCOMPATIBLE_SNAPSHOTS": 409,
    "INCOMPATIBLE_WINDOW": 409,
    "INCOMPATIBLE_PROTOCOL": 409,
    "DUPLICATE_REPOSITORY": 409,
    "HISTORY_INCOMPLETE": 409,
    "MIXED_SOURCE": 409,
    "HISTORY_MISSING": 409,
    "NOT_ELIGIBLE": 409,
    "ARTIFACT_CORRUPT": 409,
    "ARTIFACT_FORBIDDEN": 403,
    "DEMO_MODE_RESTRICTED": 403,
    "INPUT_DRIFT": 409,
    "RATE_LIMITED": 409,
    "NOT_IMPLEMENTED": 501,
    "INTERNAL": 500,
}


class GatewayError(Exception):
    """网关领域错误：携带机器可读 code、可展示 message、可选 field 与状态码。"""

    def __init__(self, code: str, message: str, *, field: Optional[str] = None,
                 http_status: Optional[int] = None, extra: Optional[dict] = None):
        super().__init__(message)
        self.code = code
        self.message = message
        self.field = field
        self.http_status = http_status or ERROR_HTTP.get(code, 400)
        self.extra = extra or {}

    def to_dict(self) -> dict:
        payload = {"code": self.code, "message": self.message, "field": self.field}
        if self.extra:
            payload.update(self.extra)
        return payload


def ok(data: Any, warnings: Optional[list] = None) -> dict:
    return {"schema": GATEWAY_SCHEMA, "data": data,
            "warnings": list(warnings or []), "error": None}


def fail(error: GatewayError, warnings: Optional[list] = None) -> dict:
    return {"schema": GATEWAY_SCHEMA, "data": None,
            "warnings": list(warnings or []), "error": error.to_dict()}


def error_status(envelope: dict) -> int:
    """信封对应的 HTTP 状态码（成功为 200）。"""
    err = envelope.get("error")
    if not err:
        return 200
    return ERROR_HTTP.get(err.get("code"), 400)


# ----------------------------------------------------------------------
# 规范化 / 摘要 / 时间
# ----------------------------------------------------------------------
def canonical_json(obj: Any) -> bytes:
    """稳定排序的 UTF-8 规范化 JSON（摘要与幂等键唯一口径）。"""
    return json.dumps(obj, ensure_ascii=False, sort_keys=True,
                      separators=(",", ":")).encode("utf-8")


def sha256_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def sha256_file(path) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as stream:
        for chunk in iter(lambda: stream.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def digest_obj(obj: Any) -> str:
    return sha256_bytes(canonical_json(obj))


def iso_utc(value: Optional[datetime]) -> Optional[str]:
    """UTC ISO-8601，秒精度，Z 后缀（如 2020-01-01T00:00:00Z）。"""
    if value is None:
        return None
    if value.tzinfo is None:
        value = value.replace(tzinfo=_tz.utc)
    value = value.astimezone(_tz.utc)
    if value.microsecond:
        return value.strftime("%Y-%m-%dT%H:%M:%S.%f").rstrip("0").rstrip(".") + "Z"
    return value.strftime("%Y-%m-%dT%H:%M:%SZ")


def parse_utc(text: Any, *, field: str = "time") -> datetime:
    """解析带时区的 ISO-8601 时间；无时区/非法格式抛 GatewayError(INVALID_PARAM)。"""
    if isinstance(text, datetime):
        dt = text
    elif isinstance(text, str) and text.strip():
        raw = text.strip()
        if raw.endswith("Z"):
            raw = raw[:-1] + "+00:00"
        try:
            dt = datetime.fromisoformat(raw)
        except ValueError:
            raise GatewayError("INVALID_PARAM", f"{field} 不是合法 ISO-8601 时间",
                               field=field)
    else:
        raise GatewayError("INVALID_PARAM", f"{field} 缺失或格式非法", field=field)
    if dt.tzinfo is None:
        raise GatewayError("INVALID_PARAM", f"{field} 必须带时区（如 Z 或 +00:00）",
                           field=field)
    return dt.astimezone(_tz.utc)


# ----------------------------------------------------------------------
# 分页 / 参数校验
# ----------------------------------------------------------------------
def validate_paging(page: Any = 1, size: Any = DEFAULT_PAGE_SIZE):
    def _int(value, name, default, lo, hi):
        if value is None or value == "":
            return default
        try:
            if isinstance(value, bool):
                raise ValueError
            n = int(value)
        except (TypeError, ValueError):
            raise GatewayError("INVALID_PARAM", f"{name} 必须为整数", field=name)
        if n < lo or n > hi:
            raise GatewayError("INVALID_PARAM", f"{name} 超出范围 [{lo}, {hi}]", field=name)
        return n

    p = _int(page, "page", 1, 1, 100000)
    s = _int(size, "size", DEFAULT_PAGE_SIZE, 1, MAX_PAGE_SIZE)
    return p, s


def paginate(items: list, page: int, size: int) -> dict:
    total = len(items)
    start = (page - 1) * size
    return {"items": items[start:start + size], "total": total,
            "page": page, "size": size}


def normalize_repo_slug(value: str) -> str:
    """规范仓库 slug：owner/name 小写。非法抛 ValueError。"""
    import re
    if not isinstance(value, str):
        raise ValueError("仓库必须为字符串")
    text = value.strip()
    m = re.fullmatch(r"([A-Za-z0-9][A-Za-z0-9_.-]{0,99})/([A-Za-z0-9][A-Za-z0-9_.-]{0,99})", text)
    if not m:
        raise ValueError("仓库必须为 owner/name 形式（仅字母数字与 _ . -）")
    owner, name = m.group(1).lower(), m.group(2).lower()
    if name in (".", ".."):
        raise ValueError("仓库名非法")
    return f"{owner}/{name}"


GROUP_DEFINITION = "BUG_FIX|FEATURE strict-label primary; others excluded"


def history_protocol(window_start, window_end, versions: dict) -> dict:
    """F06 历史/比较协议规范结构（history.json["protocol"] 与此完全一致）。

    协议摘要 = digest_obj(protocol)。包含窗口、时间字段、第一父链、重命名阈值、
    分类规则、版本字典与分组定义；不包含仓库名、运行 ID、锚点、采集时间、
    内容哈希（这些作为来源信息另存）。
    """
    versions = versions or {}
    return {
        "compare_protocol": COMPARE_PROTOCOL,
        "history_rule": HISTORY_PROTOCOL,
        "first_parent": True,
        "time_field": "committer_date_utc",
        "rename_threshold": 50,
        "file_category_rule": versions.get("file_category", "file-category-1"),
        "versions": {
            "f03": versions.get("f03"),
            "f04": versions.get("f04"),
            "f05": versions.get("f05"),
            "stats_method": versions.get("stats_method"),
        },
        "group_definition": GROUP_DEFINITION,
        "window_start": window_start,
        "window_end": window_end,
    }


def protocol_digest(protocol: dict) -> str:
    return digest_obj(protocol)


# 行数据解析辅助：CSV 文本 -> 类型化 JSON
TRUE_WORDS = {"yes", "true", "1", "y"}
FALSE_WORDS = {"no", "false", "0", "n", ""}


def parse_bool(value: Any, *, blank_none: bool = False) -> Optional[bool]:
    if isinstance(value, bool):
        return value
    if value is None:
        return None if blank_none else False
    text = str(value).strip().lower()
    if text in TRUE_WORDS:
        return True
    if text in FALSE_WORDS:
        return False if (text != "" or not blank_none) else None
    return None if blank_none else bool(text)


def parse_int(value: Any, *, blank_none: bool = True) -> Optional[int]:
    if value is None:
        return None
    if isinstance(value, bool):
        return int(value)
    if isinstance(value, int):
        return value
    text = str(value).strip()
    if text == "":
        return None if blank_none else 0
    try:
        return int(text)
    except ValueError:
        try:
            f = float(text)
            return int(f) if f.is_integer() else None
        except ValueError:
            return None


def parse_float(value: Any, *, blank_none: bool = True) -> Optional[float]:
    if value is None:
        return None
    if isinstance(value, (int, float)) and not isinstance(value, bool):
        return float(value)
    text = str(value).strip()
    if text == "":
        return None if blank_none else 0.0
    try:
        return float(text)
    except ValueError:
        return None