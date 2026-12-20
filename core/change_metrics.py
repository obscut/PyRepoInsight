"""F04.3 度量计算与 ChangeSet/FileChange/FunctionChange 落库
（docs/F04-plan.md §3 AST 与复杂度）。

P0 指标：LOC / SLOC / CC / Added Lines / Deleted Lines / Churn(=Added+Deleted)
/ Changed Files / Changed Functions；ΔCC=CC_after-CC_before、ΔLOC=LOC_after-
LOC_before 仅对可匹配函数（导出侧计算，缺失侧 null）；
- 新增/删除函数缺失侧 CC/LOC/SLOC 为 null，绝不填零；
- AST 解析失败（语法错误/编码异常/版本不兼容）→ FileChange.analysis_status
  =AST_ERROR + failure_reason，不产出函数行、不计复杂度；
- 幂等：同一 ChangeAnalysisRun 重建时先清空产物（open_change_run 负责）。
"""
from __future__ import annotations

import textwrap
from typing import Dict, List, Optional, Tuple

from analysis.models import ChangeSet, FileChange, FunctionChange
from core.change_ast import (
    FunctionInfo,
    cc_map,
    collect_functions,
    function_cc,
    max_block_cc,
    max_function_cc,
    module_name_from_path,
)
from core.change_diff import SideContent, build_file_change, file_diffs
from core.change_match import MatchOutcome, match_functions
from core.file_category import (
    DOCUMENTATION, CONFIGURATION, GENERATED, OTHER, PRODUCTION, TEST,
    VENDORED,
)

CHANGED_FUNCTION_TYPES = ("MODIFIED", "ADDED", "DELETED", "RENAMED")
MATCHED_FUNCTION_TYPES = ("MODIFIED", "RENAMED", "UNCHANGED")
_OTHER_CATEGORIES = (DOCUMENTATION, CONFIGURATION, GENERATED, VENDORED, OTHER)


def _function_sloc(fn: FunctionInfo) -> Optional[int]:
    """函数 SLOC：对函数源码切片 textwrap.dedent 后按 radon.raw 口径。"""
    try:
        from radon.raw import analyze
        return analyze(textwrap.dedent(fn.source)).sloc
    except Exception:
        return None


def _function_loc(fn: FunctionInfo) -> int:
    return fn.end_lineno - fn.lineno + 1


def _function_cc(fn: FunctionInfo, ccs: Dict[Tuple[str, int], int]) -> Optional[int]:
    cc = ccs.get((fn.name, fn.lineno))
    if cc is not None:
        return int(cc)
    return function_cc(fn.node)


def _function_row(file_change: FileChange, outcome: MatchOutcome,
                  before_ccs: dict, after_ccs: dict,
                  module_before: str, module_after: str) -> FunctionChange:
    b, a = outcome.before, outcome.after
    ref = a if a is not None else b
    qualified = ".".join(
        p for p in (module_after if a is not None else module_before,
                    ref.local_name) if p)
    row = FunctionChange(
        file=file_change,
        qualified_name=qualified,
        class_name=ref.class_name,
        decorators=list(ref.decorators),
        is_async=(a.is_async if a is not None else b.is_async),
        change_type=outcome.change_type,
        match_method=outcome.match_method,
        text_changed=outcome.text_changed,
        logic_changed=outcome.logic_changed,
        unmatched_reason=outcome.unmatched_reason or "")
    if b is not None:
        row.start_line_before = b.lineno
        row.end_line_before = b.end_lineno
        row.before_cc = _function_cc(b, before_ccs)
        row.before_loc = _function_loc(b)
        row.before_sloc = _function_sloc(b)
    if a is not None:
        row.start_line_after = a.lineno
        row.end_line_after = a.end_lineno
        row.after_cc = _function_cc(a, after_ccs)
        row.after_loc = _function_loc(a)
        row.after_sloc = _function_sloc(a)
    return row


def _analyze_side(side: SideContent):
    """一侧 AST 收集：返回 (functions, ccs, tree, error)。"""
    if side.text is None:
        return [], {}, None, ""
    info = collect_functions(side.text)
    if info.error:
        return [], {}, None, info.error
    return info.functions, cc_map(info.tree), info.tree, ""


def analyze_changeset(change_run, record, git_path: str) -> dict:
    """分析一个 PR 的修复前后差异并落库；返回统计 dict（summary 聚合用）。"""
    changeset = ChangeSet.objects.create(
        run=change_run, pr_number=record.pr_number,
        base_sha=record.base_sha, head_sha=record.head_sha,
        landed_commits=list(record.landed_commits),
        issue_numbers=list(record.issue_numbers),
        merge_strategy=record.merge_strategy)
    stats = dict(
        files=0, binary_files=0, non_python_files=0, ast_error_files=0,
        read_error_files=0, functions=0, added_functions=0,
        deleted_functions=0, modified_functions=0, renamed_functions=0,
        unchanged_functions=0, unmatched_functions=0, matched_functions=0,
        added_lines=0, deleted_lines=0,
        total_files=0, total_churn=0,
        production_files=0, production_added_lines=0,
        production_deleted_lines=0, production_churn=0,
        production_changed_functions=0,
        test_files=0, test_churn=0, test_changed_functions=0,
        other_files=0, other_churn=0)

    entries, error = file_diffs(git_path, record.base_sha, record.head_sha)
    if error:
        changeset.error_reason = error
        changeset.save(update_fields=["error_reason"])
        return stats

    pending = []  # (file_change, before_side, after_side)
    for entry in entries:
        file_change, before_side, after_side = build_file_change(
            changeset, entry, git_path, record.base_sha, record.head_sha)
        pending.append((file_change, before_side, after_side))
    FileChange.objects.bulk_create(fc for fc, _, _ in pending)

    # F04.1 分层计数：全部文件（含 BINARY/NON_PYTHON）与生产/测试/其他三桶
    for file_change, _b, _a in pending:
        churn = file_change.added_lines + file_change.deleted_lines
        stats["total_files"] += 1
        stats["total_churn"] += churn
        cat = file_change.file_category
        if cat == PRODUCTION:
            stats["production_files"] += 1
            stats["production_added_lines"] += file_change.added_lines
            stats["production_deleted_lines"] += file_change.deleted_lines
            stats["production_churn"] += churn
        elif cat == TEST:
            stats["test_files"] += 1
            stats["test_churn"] += churn
        elif cat in _OTHER_CATEGORIES:
            stats["other_files"] += 1
            stats["other_churn"] += churn

    function_rows: List[FunctionChange] = []
    for file_change, before_side, after_side in pending:
        if file_change.analysis_status == "SKIPPED_BINARY":
            stats["binary_files"] += 1
            continue
        if file_change.analysis_status == "SKIPPED_NON_PYTHON":
            stats["non_python_files"] += 1
            continue
        stats["files"] += 1
        stats["added_lines"] += file_change.added_lines
        stats["deleted_lines"] += file_change.deleted_lines
        if file_change.analysis_status == "READ_ERROR":
            stats["read_error_files"] += 1
            continue
        renamed = file_change.change_type == "RENAMED"
        before_fns, before_ccs, before_tree, before_err = _analyze_side(
            before_side)
        after_fns, after_ccs, after_tree, after_err = _analyze_side(
            after_side)
        if before_err or after_err:
            file_change.analysis_status = "AST_ERROR"
            reasons = []
            if before_err:
                reasons.append(f"before 侧解析失败：{before_err}")
            if after_err:
                reasons.append(f"after 侧解析失败：{after_err}")
            file_change.failure_reason = "；".join(reasons)
            file_change.save(update_fields=["analysis_status", "failure_reason"])
            stats["ast_error_files"] += 1
            continue
        # F04.1 逐旧文件最大块 CC / 最大函数 CC（仅在旧侧存在且 AST 可解析时）
        if before_tree is not None:
            file_change.before_max_block_cc = max_block_cc(before_tree)
            file_change.before_max_function_cc = max_function_cc(before_tree)
            file_change.save(update_fields=[
                "before_max_block_cc", "before_max_function_cc"])
        outcomes = match_functions(before_fns, after_fns, renamed_file=renamed)
        module_before = module_name_from_path(
            file_change.old_path or file_change.path)
        module_after = module_name_from_path(file_change.path)
        for outcome in outcomes:
            row = _function_row(file_change, outcome, before_ccs, after_ccs,
                                module_before, module_after)
            function_rows.append(row)
            kind = row.change_type
            stats["functions"] += 1
            if kind == "ADDED":
                stats["added_functions"] += 1
            elif kind == "DELETED":
                stats["deleted_functions"] += 1
            elif kind == "MODIFIED":
                stats["modified_functions"] += 1
            elif kind == "RENAMED":
                stats["renamed_functions"] += 1
            elif kind == "UNCHANGED":
                stats["unchanged_functions"] += 1
            else:
                stats["unmatched_functions"] += 1
            if kind in MATCHED_FUNCTION_TYPES:
                stats["matched_functions"] += 1
            if kind in CHANGED_FUNCTION_TYPES:
                if file_change.file_category == PRODUCTION:
                    stats["production_changed_functions"] += 1
                elif file_change.file_category == TEST:
                    stats["test_changed_functions"] += 1
    if function_rows:
        FunctionChange.objects.bulk_create(function_rows)

    changed_functions = (stats["modified_functions"] + stats["added_functions"]
                         + stats["deleted_functions"]
                         + stats["renamed_functions"])
    changeset.changed_files = stats["files"]
    changeset.added_lines = stats["added_lines"]
    changeset.deleted_lines = stats["deleted_lines"]
    changeset.churn = stats["added_lines"] + stats["deleted_lines"]
    changeset.changed_functions = changed_functions
    changeset.added_functions = stats["added_functions"]
    changeset.deleted_functions = stats["deleted_functions"]
    changeset.matched_functions = stats["matched_functions"]
    changeset.total_files = stats["total_files"]
    changeset.total_churn = stats["total_churn"]
    changeset.production_files = stats["production_files"]
    changeset.production_added_lines = stats["production_added_lines"]
    changeset.production_deleted_lines = stats["production_deleted_lines"]
    changeset.production_churn = stats["production_churn"]
    changeset.production_changed_functions = stats[
        "production_changed_functions"]
    changeset.test_files = stats["test_files"]
    changeset.test_churn = stats["test_churn"]
    changeset.test_changed_functions = stats["test_changed_functions"]
    changeset.other_files = stats["other_files"]
    changeset.other_churn = stats["other_churn"]
    changeset.save(update_fields=[
        "changed_files", "added_lines", "deleted_lines", "churn",
        "changed_functions", "added_functions", "deleted_functions",
        "matched_functions", "total_files", "total_churn",
        "production_files", "production_added_lines",
        "production_deleted_lines", "production_churn",
        "production_changed_functions", "test_files", "test_churn",
        "test_changed_functions", "other_files", "other_churn"])
    stats["churn"] = changeset.churn
    return stats
