"""F04.4 导出模块（docs/F04-plan.md §5 导出与审计）。

产物（稳定排序、不含易变时间戳，同一输入重复导出字节一致）：
- changesets.csv：PR 级修复边界与汇总指标；
- files.csv：文件级变更与两侧 LOC/SLOC、分析状态；
- functions.csv：函数级匹配、双侧度量与 ΔCC/ΔLOC；
- summary.json：schema "F04-summary-1"，含 counts / failures / skipped /
  rejections / 可追溯信息（trace_run、输入指纹、规则版本、工具版本、Git 锚点）。

口径：
- ΔCC = CC_after - CC_before、ΔLOC = LOC_after - LOC_before，只对可匹配
  函数（MODIFIED/RENAMED/UNCHANGED 且两侧度量均非空）计算；新增/删除/
  未匹配函数留空，绝不填零参与配对统计；
- 跳过原因（二进制/非 Python/读取失败/AST 失败）逐文件导出，单文件失败
  不影响批次审计记录；
- 不输出令牌、不输出源码正文，只输出路径、名字与度量。
"""
from __future__ import annotations

import csv
import json
from collections import Counter
from pathlib import Path

from analysis.models import ChangeAnalysisRun, ChangeSet, FileChange, FunctionChange

SUMMARY_SCHEMA = "F04-summary-3"


def _iso_utc(value) -> str | None:
    """UTC ISO-8601（Z 后缀）；None 保持 None，不补值。"""
    if value is None:
        return None
    from datetime import timezone
    if value.tzinfo is None:
        value = value.replace(tzinfo=timezone.utc)
    value = value.astimezone(timezone.utc)
    if value.microsecond:
        return value.strftime("%Y-%m-%dT%H:%M:%S.%f").rstrip("0").rstrip(".") + "Z"
    return value.strftime("%Y-%m-%dT%H:%M:%SZ")

CHANGESET_COLUMNS = [
    "pr", "issue_numbers", "base_sha", "head_sha", "merge_strategy",
    "landed_commits", "changed_files", "added_lines", "deleted_lines",
    "churn", "changed_functions", "added_functions", "deleted_functions",
    "matched_functions", "total_files", "total_churn", "production_files",
    "production_added_lines", "production_deleted_lines", "production_churn",
    "production_changed_functions", "test_files", "test_churn",
    "test_changed_functions", "other_files", "other_churn", "error_reason",
]
FILE_COLUMNS = [
    "pr", "path", "old_path", "change_type", "file_category",
    "before_sha", "after_sha", "added_lines", "deleted_lines",
    "before_loc", "after_loc", "before_sloc", "after_sloc",
    "before_max_block_cc", "before_max_function_cc",
    "analysis_status", "failure_reason",
]
FUNCTION_COLUMNS = [
    "pr", "path", "qualified_name", "class_name", "is_async", "change_type",
    "match_method", "text_changed", "logic_changed", "unmatched_reason",
    "start_line_before", "end_line_before",
    "start_line_after", "end_line_after", "before_cc", "after_cc",
    "delta_cc", "before_loc", "after_loc", "delta_loc",
    "before_sloc", "after_sloc", "decorators",
]

PAIRED_TYPES = ("MODIFIED", "RENAMED", "UNCHANGED")
SKIP_STATUSES = ("SKIPPED_BINARY", "SKIPPED_NON_PYTHON", "READ_ERROR", "AST_ERROR")

# 旧侧快照缺失原因分类（RQ2 快照有效率）：ADDED 无旧侧 / DELETED / READ_ERROR /
# AST_ERROR / NO_BLOCKS（旧侧无可统计块）/ NO_FUNCTIONS（旧侧无函数）/ OK
SNAPSHOT_REASONS = ("ADDED", "DELETED", "READ_ERROR", "AST_ERROR",
                    "NO_BLOCKS", "NO_FUNCTIONS", "OK")


def _snapshot_reason(fc) -> str:
    if fc.change_type == "ADDED":
        return "ADDED"
    if fc.change_type == "DELETED":
        return "DELETED"
    if fc.analysis_status == "READ_ERROR":
        return "READ_ERROR"
    if fc.analysis_status == "AST_ERROR":
        return "AST_ERROR"
    if fc.before_max_block_cc is None:
        return "NO_BLOCKS"
    if fc.before_max_function_cc is None:
        return "NO_FUNCTIONS"
    return "OK"


def _blank(value):
    """None → 空串（CSV 与 JSON 的 null 语义区分：CSV 空串不代表 0）。"""
    return "" if value is None else value


def _delta(after, before):
    """配对差值：任一侧缺失返回 None（绝不填零）。"""
    if after is None or before is None:
        return None
    return after - before


def _changeset_row(changeset: ChangeSet) -> dict:
    return dict(
        pr=changeset.pr_number,
        issue_numbers=" ".join(str(n) for n in changeset.issue_numbers),
        base_sha=changeset.base_sha, head_sha=changeset.head_sha,
        merge_strategy=changeset.merge_strategy,
        landed_commits=" ".join(changeset.landed_commits),
        changed_files=changeset.changed_files,
        added_lines=changeset.added_lines,
        deleted_lines=changeset.deleted_lines,
        churn=changeset.churn,
        changed_functions=changeset.changed_functions,
        added_functions=changeset.added_functions,
        deleted_functions=changeset.deleted_functions,
        matched_functions=changeset.matched_functions,
        total_files=changeset.total_files,
        total_churn=changeset.total_churn,
        production_files=changeset.production_files,
        production_added_lines=changeset.production_added_lines,
        production_deleted_lines=changeset.production_deleted_lines,
        production_churn=changeset.production_churn,
        production_changed_functions=changeset.production_changed_functions,
        test_files=changeset.test_files,
        test_churn=changeset.test_churn,
        test_changed_functions=changeset.test_changed_functions,
        other_files=changeset.other_files,
        other_churn=changeset.other_churn,
        error_reason=changeset.error_reason)


def _file_row(pr: int, fc: FileChange) -> dict:
    return dict(
        pr=pr, path=fc.path, old_path=fc.old_path,
        change_type=fc.change_type, file_category=fc.file_category,
        before_sha=fc.before_sha, after_sha=fc.after_sha,
        added_lines=fc.added_lines, deleted_lines=fc.deleted_lines,
        before_loc=_blank(fc.before_loc), after_loc=_blank(fc.after_loc),
        before_sloc=_blank(fc.before_sloc), after_sloc=_blank(fc.after_sloc),
        before_max_block_cc=_blank(fc.before_max_block_cc),
        before_max_function_cc=_blank(fc.before_max_function_cc),
        analysis_status=fc.analysis_status,
        failure_reason=fc.failure_reason)


def _function_row(pr: int, path: str, fn: FunctionChange) -> dict:
    paired = fn.change_type in PAIRED_TYPES
    delta_cc = _delta(fn.after_cc, fn.before_cc) if paired else None
    delta_loc = _delta(fn.after_loc, fn.before_loc) if paired else None
    return dict(
        pr=pr, path=path, qualified_name=fn.qualified_name,
        class_name=fn.class_name, is_async="yes" if fn.is_async else "no",
        change_type=fn.change_type, match_method=fn.match_method,
        text_changed=_blank(fn.text_changed),
        logic_changed=_blank(fn.logic_changed),
        unmatched_reason=fn.unmatched_reason or "",
        start_line_before=_blank(fn.start_line_before),
        end_line_before=_blank(fn.end_line_before),
        start_line_after=_blank(fn.start_line_after),
        end_line_after=_blank(fn.end_line_after),
        before_cc=_blank(fn.before_cc), after_cc=_blank(fn.after_cc),
        delta_cc=_blank(delta_cc),
        before_loc=_blank(fn.before_loc), after_loc=_blank(fn.after_loc),
        delta_loc=_blank(delta_loc),
        before_sloc=_blank(fn.before_sloc), after_sloc=_blank(fn.after_sloc),
        decorators=";".join(fn.decorators))


def _write_csv(path: Path, columns, rows) -> str:
    with open(path, "w", newline="", encoding="utf-8") as f:
        writer = csv.DictWriter(f, fieldnames=columns)
        writer.writeheader()
        for row in rows:
            writer.writerow({c: row.get(c, "") for c in columns})
    return str(path)


def _trace_run_of(run: ChangeAnalysisRun):
    return run.trace_run


def collect_rows(change_run: ChangeAnalysisRun):
    """按稳定顺序读取全部产物行；返回 (changesets, files, functions)。"""
    changesets = list(ChangeSet.objects.filter(run=change_run)
                      .order_by("pr_number"))
    files = list(FileChange.objects.filter(changeset__run=change_run)
                 .select_related("changeset")
                 .order_by("changeset__pr_number", "path", "old_path"))
    functions = list(FunctionChange.objects.filter(file__changeset__run=change_run)
                     .select_related("file", "file__changeset")
                     .order_by("file__changeset__pr_number", "file__path",
                               "qualified_name", "change_type",
                               "start_line_before", "start_line_after"))
    return changesets, files, functions


def build_summary(change_run: ChangeAnalysisRun, changesets, files, functions,
                  failures=(), rejections=()) -> dict:
    """汇总 counts / failures / skipped / rejections 与可追溯信息。"""
    trace_run = _trace_run_of(change_run)
    skip_counts = Counter(fc.analysis_status for fc in files
                          if fc.analysis_status in SKIP_STATUSES)
    fn_counts = Counter(fn.change_type for fn in functions)
    changed_functions = sum(
        fn_counts.get(kind, 0)
        for kind in ("MODIFIED", "ADDED", "DELETED", "RENAMED"))
    changed_files = sum(cs.changed_files for cs in changesets)
    added_lines = sum(cs.added_lines for cs in changesets)
    deleted_lines = sum(cs.deleted_lines for cs in changesets)
    issues = sorted({n for cs in changesets for n in cs.issue_numbers})
    failed_changesets = [cs for cs in changesets if cs.error_reason]

    # RQ2 旧侧快照有效率：范围 = PRODUCTION 文件；有效 = 旧侧解析成功且
    # before_max_function_cc 非空。缺失原因按 ADDED/DELETED/READ_ERROR/
    # AST_ERROR/NO_BLOCKS/NO_FUNCTIONS 分列。
    production_files = [fc for fc in files if fc.file_category == "PRODUCTION"]
    snapshot_reasons = {r: 0 for r in SNAPSHOT_REASONS}
    snapshot_rows = []
    for fc in production_files:
        reason = _snapshot_reason(fc)
        snapshot_reasons[reason] += 1
        snapshot_rows.append(dict(
            pr=fc.changeset.pr_number, path=fc.path, old_path=fc.old_path,
            reason=reason,
            before_max_block_cc=_blank(fc.before_max_block_cc),
            before_max_function_cc=_blank(fc.before_max_function_cc)))
    valid_before = sum(1 for fc in production_files
                       if fc.before_max_function_cc is not None)
    before_snapshot = {
        "scope": "PRODUCTION",
        "files": len(production_files),
        "valid": valid_before,
        "validity_rate": (round(valid_before / len(production_files), 4)
                          if production_files else None),
        "reasons": snapshot_reasons,
        "files_detail": sorted(snapshot_rows,
                               key=lambda d: (d["pr"], d["path"], d["old_path"])),
    }

    unmatched_rows = sorted(
        [dict(pr=fn.file.changeset.pr_number, path=fn.file.path,
              qualified_name=fn.qualified_name,
              unmatched_reason=fn.unmatched_reason or "")
         for fn in functions if fn.change_type == "UNMATCHED"],
        key=lambda d: (d["pr"], d["path"], d["qualified_name"],
                       d["unmatched_reason"]))

    return {
        "schema": SUMMARY_SCHEMA,
        "change_run": change_run.id,
        "trace_run": trace_run.id,
        "collection_run": trace_run.collection_run_id,
        "window_start": _iso_utc(trace_run.collection_run.window_start),
        "window_end": _iso_utc(trace_run.collection_run.window_end),
        "repository": trace_run.collection_run.repository.slug,
        "rule_version": change_run.rule_version,
        "f03_rule_version": trace_run.rule_version,
        "tool_versions": change_run.tool_versions,
        "input_digest": change_run.input_digest,
        "git_anchor_sha": (trace_run.git_anchor or "").rpartition("@")[2],
        "state": change_run.state,
        "counts": {
            "changesets": len(changesets),
            "changesets_failed": len(failed_changesets),
            "issues_mapped": len(issues),
            "files": changed_files,
            "binary_files": skip_counts.get("SKIPPED_BINARY", 0),
            "non_python_files": skip_counts.get("SKIPPED_NON_PYTHON", 0),
            "read_error_files": skip_counts.get("READ_ERROR", 0),
            "ast_error_files": skip_counts.get("AST_ERROR", 0),
            "added_lines": added_lines,
            "deleted_lines": deleted_lines,
            "churn": added_lines + deleted_lines,
            "functions": len(functions),
            "changed_functions": changed_functions,
            "added_functions": fn_counts.get("ADDED", 0),
            "deleted_functions": fn_counts.get("DELETED", 0),
            "modified_functions": fn_counts.get("MODIFIED", 0),
            "renamed_functions": fn_counts.get("RENAMED", 0),
            "unchanged_functions": fn_counts.get("UNCHANGED", 0),
            "unmatched_functions": fn_counts.get("UNMATCHED", 0),
            "matched_functions": sum(
                fn_counts.get(kind, 0)
                for kind in ("MODIFIED", "RENAMED", "UNCHANGED")),
            "total_files": sum(cs.total_files for cs in changesets),
            "total_churn": sum(cs.total_churn for cs in changesets),
            "production_files": sum(cs.production_files for cs in changesets),
            "production_churn": sum(cs.production_churn for cs in changesets),
            "production_changed_functions": sum(
                cs.production_changed_functions for cs in changesets),
            "test_files": sum(cs.test_files for cs in changesets),
            "test_churn": sum(cs.test_churn for cs in changesets),
            "test_changed_functions": sum(
                cs.test_changed_functions for cs in changesets),
            "other_files": sum(cs.other_files for cs in changesets),
            "other_churn": sum(cs.other_churn for cs in changesets),
            "file_categories": dict(Counter(fc.file_category for fc in files)),
            "unmatched_functions": fn_counts.get("UNMATCHED", 0),
            "logic_changed_functions": sum(
                1 for fn in functions if fn.logic_changed is True),
        },
        "before_snapshot": before_snapshot,
        "unmatched_function_rows": unmatched_rows,
        "failures": sorted(
            [dict(pr=cs.pr_number, reason=cs.error_reason)
             for cs in failed_changesets] + list(failures),
            key=lambda d: (d.get("pr") or 0, d.get("reason") or "")),
        "skipped": sorted(
            [dict(pr=fc.changeset.pr_number, path=fc.path,
                  status=fc.analysis_status, reason=fc.failure_reason)
             for fc in files if fc.analysis_status in SKIP_STATUSES],
            key=lambda d: (d["pr"], d["path"], d["status"])),
        "rejections": sorted(list(rejections),
                             key=lambda d: (d.get("pr") or 0,
                                            d.get("issue") or 0,
                                            d.get("reason") or "")),
    }


def export(change_run: ChangeAnalysisRun, output_dir, failures=(),
           rejections=()) -> dict:
    """导出全部产物；返回 {name: path}。"""
    out = Path(output_dir)
    out.mkdir(parents=True, exist_ok=True)
    changesets, files, functions = collect_rows(change_run)
    paths = {}
    paths["changesets"] = _write_csv(
        out / "changesets.csv", CHANGESET_COLUMNS,
        [_changeset_row(cs) for cs in changesets])
    paths["files"] = _write_csv(
        out / "files.csv", FILE_COLUMNS,
        [_file_row(fc.changeset.pr_number, fc) for fc in files])
    paths["functions"] = _write_csv(
        out / "functions.csv", FUNCTION_COLUMNS,
        [_function_row(fn.file.changeset.pr_number, fn.file.path, fn)
         for fn in functions])
    summary = build_summary(change_run, changesets, files, functions,
                            failures=failures, rejections=rejections)
    paths["summary"] = str(out / "summary.json")
    with open(paths["summary"], "w", encoding="utf-8") as f:
        json.dump(summary, f, ensure_ascii=False, indent=2)
    return paths