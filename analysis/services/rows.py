"""gateway 行数据纯函数：类型转换、富化、过滤、稳定排序与分页。

RealGateway（读快照 CSV 产物）与 FakeGateway（读 fixture CSV）共用本模块，
保证两条路径返回完全一致的 section 行结构。
"""
from __future__ import annotations

from typing import Any, Dict, List, Optional

from analysis.services import contracts as C
from analysis.services.contracts import GatewayError

CSV_COLUMNS = {
    "edges": ["issue", "pr", "grade", "classification", "revoked",
              "evidence_types", "evidence_count", "reason", "conflict_reason"],
    "landings": ["pr", "base_sha", "head_sha", "merge_strategy",
                 "verification_method", "scope_status", "landed_commits",
                 "error_reason"],
    "changesets": ["pr", "issue_numbers", "base_sha", "head_sha", "merge_strategy",
                   "landed_commits", "changed_files", "added_lines", "deleted_lines",
                   "churn", "changed_functions", "added_functions",
                   "deleted_functions", "matched_functions", "total_files",
                   "total_churn", "production_files", "production_added_lines",
                   "production_deleted_lines", "production_churn",
                   "production_changed_functions", "test_files", "test_churn",
                   "test_changed_functions", "other_files", "other_churn",
                   "error_reason"],
    "files": ["pr", "path", "old_path", "change_type", "file_category",
              "before_sha", "after_sha", "added_lines", "deleted_lines",
              "before_loc", "after_loc", "before_sloc", "after_sloc",
              "before_max_block_cc", "before_max_function_cc",
              "analysis_status", "failure_reason"],
    "functions": ["pr", "path", "qualified_name", "class_name", "is_async",
                  "change_type", "match_method", "text_changed", "logic_changed",
                  "unmatched_reason", "start_line_before", "end_line_before",
                  "start_line_after", "end_line_after", "before_cc", "after_cc",
                  "delta_cc", "before_loc", "after_loc", "delta_loc",
                  "before_sloc", "after_sloc", "decorators"],
    "issues": ["issue", "pr", "classification", "source", "sample_set",
               "has_a_edge", "reason", "basis"],
    "months": ["month", "partial_month", "commits", "paths", "touches",
               "added", "deleted", "binary_count", "coverage"],
    "hotspots": ["path", "category", "commit_count", "text_churn",
                 "binary_count", "last_commit_at"],
}

_INT_FIELDS = {
    "edges": ["issue", "pr", "evidence_count"],
    "landings": ["pr"],
    "changesets": ["pr", "changed_files", "added_lines", "deleted_lines", "churn",
                   "changed_functions", "added_functions", "deleted_functions",
                   "matched_functions", "total_files", "total_churn",
                   "production_files", "production_added_lines",
                   "production_deleted_lines", "production_churn",
                   "production_changed_functions", "test_files", "test_churn",
                   "test_changed_functions", "other_files", "other_churn"],
    "files": ["pr", "added_lines", "deleted_lines", "before_loc", "after_loc",
              "before_sloc", "after_sloc", "before_max_block_cc",
              "before_max_function_cc"],
    "functions": ["pr", "start_line_before", "end_line_before", "start_line_after",
                  "end_line_after", "before_cc", "after_cc", "delta_cc",
                  "before_loc", "after_loc", "delta_loc", "before_sloc",
                  "after_sloc"],
    "issues": ["issue", "pr"],
    "months": ["commits", "paths", "touches", "added", "deleted", "binary_count"],
    "hotspots": ["commit_count", "text_churn", "binary_count"],
}

_BOOL_FIELDS = {
    "edges": ["revoked"],
    "issues": ["has_a_edge"],
    "months": ["partial_month"],
    "functions": ["is_async"],
}

_BOOL_NULLABLE_FIELDS = {
    "functions": ["text_changed", "logic_changed"],
}

ROW_CONFIG = {
    "edges": {
        "columns": CSV_COLUMNS["edges"],
        "default_sort": [("issue", "asc"), ("pr", "asc")],
        "sortable": ["issue", "pr", "grade", "classification", "revoked",
                     "evidence_count"],
        "filters": {"issue": "int", "pr": "int", "grade": "str",
                    "classification": "str", "revoked": "bool"},
        "search": ["issue", "pr", "grade", "classification", "evidence_types",
                   "reason", "conflict_reason"],
    },
    "landings": {
        "columns": CSV_COLUMNS["landings"],
        "default_sort": [("pr", "asc"), ("base_sha", "asc")],
        "sortable": ["pr", "merge_strategy", "scope_status", "verification_method"],
        "filters": {"pr": "int", "merge_strategy": "str",
                    "scope_status": "str", "verification_method": "str"},
        "search": ["pr", "base_sha", "head_sha", "merge_strategy",
                   "verification_method", "scope_status", "error_reason"],
    },
    "changesets": {
        "columns": CSV_COLUMNS["changesets"],
        "default_sort": [("pr", "asc")],
        "sortable": ["pr", "churn", "changed_files", "changed_functions",
                     "total_churn", "production_churn", "test_churn",
                     "other_churn", "production_files", "total_files"],
        "filters": {"pr": "int", "merge_strategy": "str"},
        "search": ["pr", "issue_numbers", "merge_strategy", "error_reason"],
    },
    "files": {
        "columns": CSV_COLUMNS["files"],
        "default_sort": [("pr", "asc"), ("path", "asc"), ("old_path", "asc")],
        "sortable": ["pr", "path", "added_lines", "deleted_lines",
                     "file_category", "change_type", "analysis_status",
                     "before_loc", "after_loc", "before_max_block_cc"],
        "filters": {"pr": "int", "file_category": "str", "change_type": "str",
                    "analysis_status": "str", "path": "contains"},
        "search": ["pr", "path", "old_path", "change_type", "file_category",
                   "analysis_status", "failure_reason"],
    },
    "functions": {
        "columns": CSV_COLUMNS["functions"],
        "default_sort": [("pr", "asc"), ("path", "asc"),
                         ("start_line_after", "asc"), ("qualified_name", "asc"),
                         ("change_type", "asc")],
        "sortable": ["pr", "path", "qualified_name", "change_type", "match_method",
                     "before_cc", "after_cc", "delta_cc", "delta_loc",
                     "before_loc", "after_loc"],
        "filters": {"pr": "int", "path": "contains", "change_type": "str",
                    "match_method": "str", "file_category": "str",
                    "unmatched_reason": "str"},
        "search": ["pr", "path", "qualified_name", "class_name", "change_type",
                   "match_method", "unmatched_reason"],
    },
    "issues": {
        "columns": CSV_COLUMNS["issues"],
        "default_sort": [("issue", "asc"), ("pr", "asc")],
        "sortable": ["issue", "pr", "classification", "source", "sample_set",
                     "has_a_edge"],
        "filters": {"issue": "int", "pr": "int", "classification": "str",
                    "source": "str", "sample_set": "str", "has_a_edge": "bool"},
        "search": ["issue", "pr", "classification", "source", "sample_set",
                   "reason", "basis"],
    },
    "months": {
        "columns": CSV_COLUMNS["months"],
        "default_sort": [("month", "asc")],
        "sortable": ["month", "commits", "touches", "added", "deleted", "paths"],
        "filters": {"month": "str", "partial_month": "bool"},
        "search": ["month", "coverage"],
    },
    "hotspots": {
        "columns": CSV_COLUMNS["hotspots"],
        "default_sort": [("commit_count", "desc"), ("text_churn", "desc"),
                         ("path", "asc")],
        "sortable": ["path", "category", "commit_count", "text_churn",
                     "binary_count", "last_commit_at"],
        "filters": {"category": "str", "path": "contains"},
        "search": ["path", "category", "last_commit_at"],
    },
}


def _convert_row(section: str, raw: dict) -> dict:
    row: Dict[str, Any] = {}
    columns = CSV_COLUMNS[section]
    for col in columns:
        row[col] = raw.get(col)
    for extra_key, extra_val in raw.items():
        if extra_key not in row:
            row[extra_key] = extra_val
    for col in _INT_FIELDS.get(section, []):
        row[col] = C.parse_int(row.get(col))
    for col in _BOOL_FIELDS.get(section, []):
        row[col] = bool(C.parse_bool(row.get(col)))
    for col in _BOOL_NULLABLE_FIELDS.get(section, []):
        row[col] = C.parse_bool(row.get(col), blank_none=True)
    if section == "edges":
        row["evidence_types_list"] = [
            t.strip() for t in str(row.get("evidence_types") or "").split(",") if t.strip()]
        row["evidence_count"] = (row["evidence_count"]
                                 if row["evidence_count"] is not None
                                 else len(row["evidence_types_list"]))
    if section == "landings" or section == "changesets":
        row["landed_commits_list"] = [
            s for s in str(row.get("landed_commits") or "").split() if s]
    return row


def _exclusion_tokens(key: str) -> set:
    import re
    return {t for t in re.split(r"[-,\s]+", str(key or "")) if t}


def enrich_edges(edges: List[dict], landings: List[dict],
                 exclusions: List[dict]) -> List[dict]:
    """边富化：附带 PR 落地信息（取首个匹配 landing）与关联排除原因。"""
    by_pr: Dict[int, dict] = {}
    for landing in landings:
        pr = C.parse_int(landing.get("pr"))
        if pr is not None and pr not in by_pr:
            by_pr[pr] = landing
    excl = []
    for item in exclusions:
        excl.append((_exclusion_tokens(item.get("key", "")), item))
    for row in edges:
        landing = by_pr.get(row.get("pr"))
        if landing is not None:
            row["landing"] = {
                "merge_strategy": landing.get("merge_strategy") or "",
                "verification_method": landing.get("verification_method") or "",
                "scope_status": landing.get("scope_status") or "",
                "base_sha": landing.get("base_sha") or "",
                "head_sha": landing.get("head_sha") or "",
                "landed_commits": [s for s in str(
                    landing.get("landed_commits") or "").split() if s],
                "error_reason": landing.get("error_reason") or "",
            }
        else:
            row["landing"] = None
        tokens_wanted = {f"issue#{row.get('issue')}", f"pr#{row.get('pr')}"}
        reasons = []
        for tokens, item in excl:
            if tokens & tokens_wanted:
                reasons.append(f"[{item.get('category', '')}] {item.get('reason', '')}")
        row["exclusion_reasons"] = reasons
    return edges


def parse_sort(section: str, sort: Optional[str]):
    cfg = ROW_CONFIG[section]
    if sort in (None, ""):
        return list(cfg["default_sort"]), dict(by=cfg["default_sort"][0][0],
                                              dir=cfg["default_sort"][0][1])
    text = str(sort).strip()
    direction = "asc"
    if text.startswith("-"):
        direction, text = "desc", text[1:]
    elif ":" in text:
        text, raw_dir = text.split(":", 1)
        raw_dir = raw_dir.strip().lower()
        if raw_dir in ("desc", "descending"):
            direction = "desc"
        elif raw_dir in ("asc", "ascending"):
            direction = "asc"
        else:
            raise GatewayError("INVALID_PARAM", f"非法排序方向：{raw_dir}", field="sort")
    if text not in cfg["sortable"]:
        raise GatewayError("INVALID_PARAM", f"不支持的排序字段：{text}", field="sort")
    return [(text, direction)], dict(by=text, dir=direction)


def _filter_value(section: str, key: str, expected: Any, ftype: str):
    if ftype == "int":
        try:
            return int(expected)
        except (TypeError, ValueError):
            raise GatewayError("INVALID_PARAM", f"筛选字段 {key} 必须为整数",
                               field=key)
    if ftype == "bool":
        value = C.parse_bool(expected, blank_none=True)
        if value is None:
            raise GatewayError("INVALID_PARAM", f"筛选字段 {key} 必须为布尔值",
                               field=key)
        return value
    if expected is None:
        return ""
    return str(expected).strip()


def _apply_filters(section: str, rows: List[dict], filters: Optional[dict]) -> List[dict]:
    cfg = ROW_CONFIG[section]
    if filters in (None, ""):
        return rows
    if not isinstance(filters, dict):
        raise GatewayError("INVALID_PARAM", "filters 必须为字典", field="filters")
    allowed = set(cfg["filters"]) | {"q"}
    for key in filters:
        if key not in allowed:
            raise GatewayError("INVALID_PARAM", f"不支持的筛选字段：{key}", field=key)
    result = rows
    for key, raw_expected in filters.items():
        if raw_expected is None or raw_expected == "":
            continue
        if key == "q":
            needle = str(raw_expected).strip().lower()
            if not needle:
                continue
            fields = cfg["search"]
            result = [
                r for r in result
                if any(needle in str(r.get(f) if r.get(f) is not None else "").lower()
                       for f in fields)
            ]
            continue
        ftype = cfg["filters"][key]
        if ftype == "contains":
            needle = str(raw_expected).strip().lower()
            result = [
                r for r in result
                if needle in str(r.get(key) or "").lower()
            ]
            continue
        expected = _filter_value(section, key, raw_expected, ftype)
        if ftype == "int":
            result = [r for r in result if r.get(key) == expected]
        elif ftype == "bool":
            result = [r for r in result if bool(r.get(key)) == expected]
        else:
            expected_l = str(expected).lower()
            result = [
                r for r in result
                if str(r.get(key) if r.get(key) is not None else "").strip().lower()
                == expected_l
            ]
    return result


def _sort_key(value):
    if isinstance(value, str):
        return value.lower()
    if isinstance(value, bool):
        return int(value)
    return value


def _sort_rows(rows: List[dict], keys: List[tuple]) -> List[dict]:
    """多键稳定排序；空值（None）始终排在最后。"""
    result = list(rows)
    for column, direction in reversed(keys):
        non_null = [r for r in result if r.get(column) is not None]
        nulls = [r for r in result if r.get(column) is None]
        try:
            non_null.sort(key=lambda r: _sort_key(r.get(column)),
                          reverse=(direction == "desc"))
        except TypeError:
            non_null.sort(key=lambda r: str(r.get(column)),
                          reverse=(direction == "desc"))
        result = non_null + nulls
    return result


def process_rows(section: str, raw_rows: List[dict], *,
                 landings_rows: Optional[List[dict]] = None,
                 exclusions_rows: Optional[List[dict]] = None,
                 filters: Optional[dict] = None, page: Any = 1, size: Any = 25,
                 sort: Optional[str] = None) -> dict:
    """把原始 CSV 行转为 gateway 行分页结果（data 部分）。"""
    if section not in ROW_CONFIG:
        raise GatewayError("INVALID_PARAM", f"未知 section：{section}", field="section")
    p, s = C.validate_paging(page, size)
    cfg = ROW_CONFIG[section]
    rows = [_convert_row(section, r) for r in raw_rows]
    if section == "edges":
        rows = enrich_edges(rows, list(landings_rows or []),
                            list(exclusions_rows or []))
    rows = _apply_filters(section, rows, filters)
    keys, sort_info = parse_sort(section, sort)
    rows = _sort_rows(rows, keys)
    page_data = C.paginate(rows, p, s)
    return {
        "section": section,
        "block": C.SECTION_SOURCE[section],
        "items": page_data["items"],
        "total": page_data["total"],
        "page": p,
        "size": s,
        "columns": list(cfg["columns"]),
        "sort": sort_info,
        "filters": dict(filters or {}),
    }