"""生成 tests/fixtures/v3 自包含脱敏夹具（确定性、可重复）。

运行：python tests/fixtures/v3/build_fixtures.py
夹具全部为合成数据，不含真实仓库内容、令牌或个人数据：
- normal/        fixture/alpha：完整 trace + changes + research + history
- normal-peer/   fixture/beta ：同窗口、同协议、同版本的第二仓库（比较通过）
- empty/         fixture/empty：空结果（0 边 / 0 落地 / 窗口内 0 提交；缺 changes/research）
- partial/       fixture/partial：缺 research（F05 未生成）+ 历史不完整（缺对象）
- gamma/         fixture/gamma：窗口与版本不同、LEGACY 来源（比较应被拒绝）
"""
from __future__ import annotations

import csv
import hashlib
import json
import shutil
import statistics
from pathlib import Path

ROOT = Path(__file__).resolve().parent


def h(text) -> str:
    return hashlib.sha1(f"fixture-v3:{text}".encode()).hexdigest()


def cj(obj) -> bytes:
    return json.dumps(obj, ensure_ascii=False, sort_keys=True,
                      separators=(",", ":")).encode("utf-8")


def sha256_hex(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def protocol_for(repo_meta: dict) -> dict:
    """与 contracts.history_protocol 完全同构（夹具构建期不依赖 Django）。"""
    versions = repo_meta["versions"]
    return {
        "compare_protocol": "compare-1",
        "history_rule": "history-1",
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
        "group_definition": "BUG_FIX|FEATURE strict-label primary; others excluded",
        "window_start": repo_meta["window_start"],
        "window_end": repo_meta["window_end"],
    }


def write_json(path: Path, obj) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with open(path, "w", encoding="utf-8", newline="\n") as f:
        json.dump(obj, f, ensure_ascii=False, indent=2, sort_keys=True)
        f.write("\n")


def write_csv(path: Path, columns: list, rows: list) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)

    def cell(v):
        if v is None:
            return ""
        if isinstance(v, bool):
            return "yes" if v else "no"
        if isinstance(v, (list, tuple)):
            return " ".join(str(x) for x in v)
        return v

    with open(path, "w", encoding="utf-8", newline="") as f:
        w = csv.writer(f, lineterminator="\n")
        w.writerow(columns)
        for row in rows:
            w.writerow([cell(row.get(c)) for c in columns])


def describe(values):
    vals = sorted(float(v) for v in values if v is not None)
    n_valid = len(vals)
    base = dict(n_total=len(values), n_valid=n_valid,
                n_missing=len(values) - n_valid)
    if not vals:
        base.update(mean=None, median=None, q1=None, q3=None, iqr=None,
                    min=None, max=None)
        return base

    def quantile(p):
        if len(vals) == 1:
            return vals[0]
        k = (len(vals) - 1) * p
        lo, hi = int(k), min(int(k) + 1, len(vals) - 1)
        return round(vals[lo] + (vals[hi] - vals[lo]) * (k - lo), 4)

    q1, q3 = quantile(0.25), quantile(0.75)
    base.update(mean=round(sum(vals) / n_valid, 4),
                median=round(statistics.median(vals), 4),
                q1=q1, q3=q3, iqr=round(q3 - q1, 4),
                min=vals[0], max=vals[-1])
    return base


def base_meta(name, repo, anchor, cr, tr, ch, versions, qualification,
              window=("2020-01-01T00:00:00Z", "2020-04-01T00:00:00Z")):
    return {
        "schema": "v3-fixture-1", "fixture": name, "source": "FIXTURE",
        "repository": repo, "window_start": window[0], "window_end": window[1],
        "git_anchor_sha": anchor, "collection_run": cr, "trace_run": tr,
        "change_run": ch, "git_path": "",
        "versions": versions, "qualification": qualification,
        "f04_input_digest": sha256_hex(cj(["f04", repo, anchor])),
        "f05_input_digest": sha256_hex(cj(["f05", repo, anchor])),
    }


# ----------------------------------------------------------------------
# F03 / F04 / F05 区块构建
# ----------------------------------------------------------------------
EDGE_COLUMNS = ["issue", "pr", "grade", "classification", "revoked",
                "evidence_types", "evidence_count", "reason", "conflict_reason"]
LANDING_COLUMNS = ["pr", "base_sha", "head_sha", "merge_strategy",
                   "verification_method", "scope_status", "landed_commits",
                   "error_reason"]
EXCLUSION_COLUMNS = ["category", "key", "reason"]
CHANGESET_COLUMNS = ["pr", "issue_numbers", "base_sha", "head_sha",
                     "merge_strategy", "landed_commits", "changed_files",
                     "added_lines", "deleted_lines", "churn",
                     "changed_functions", "added_functions",
                     "deleted_functions", "matched_functions", "total_files",
                     "total_churn", "production_files",
                     "production_added_lines", "production_deleted_lines",
                     "production_churn", "production_changed_functions",
                     "test_files", "test_churn", "test_changed_functions",
                     "other_files", "other_churn", "error_reason"]
FILE_COLUMNS = ["pr", "path", "old_path", "change_type", "file_category",
                "before_sha", "after_sha", "added_lines", "deleted_lines",
                "before_loc", "after_loc", "before_sloc", "after_sloc",
                "before_max_block_cc", "before_max_function_cc",
                "analysis_status", "failure_reason"]
FUNCTION_COLUMNS = ["pr", "path", "qualified_name", "class_name", "is_async",
                    "change_type", "match_method", "text_changed",
                    "logic_changed", "unmatched_reason", "start_line_before",
                    "end_line_before", "start_line_after", "end_line_after",
                    "before_cc", "after_cc", "delta_cc", "before_loc",
                    "after_loc", "delta_loc", "before_sloc", "after_sloc",
                    "decorators"]
PR_COLUMNS = ["pr", "issues", "classification", "classification_source",
              "merge_strategy", "total_files", "total_churn",
              "production_files", "production_added_lines",
              "production_deleted_lines", "production_churn",
              "production_changed_functions", "test_files", "test_churn",
              "test_changed_functions", "other_files", "other_churn",
              "changed_files", "changed_functions", "before_max_cc",
              "before_max_block_cc", "before_max_function_cc", "after_max_cc",
              "delta_max_cc", "has_before_baseline", "exclusion_reason"]
FILE_METRIC_COLUMNS = ["pr", "classification", "source", "path", "old_path",
                       "file_category", "change_type", "analysis_status",
                       "added_lines", "deleted_lines", "before_loc",
                       "before_sloc", "after_loc", "after_sloc", "delta_loc",
                       "delta_sloc", "before_max_block_cc",
                       "before_max_function_cc", "baseline_reason", "loc_reason"]
FUNCTION_PAIR_COLUMNS = ["pr", "classification", "source", "path",
                         "file_category", "qualified_name", "change_type",
                         "match_method", "before_cc", "after_cc", "delta_cc",
                         "before_loc", "after_loc", "delta_loc", "paired_cc",
                         "paired_loc", "text_changed", "logic_changed",
                         "unmatched_reason"]
RQ1_COLUMNS = ["issue", "pr", "classification", "source", "sample_set",
               "has_a_edge", "reason", "basis"]
GROUP_COLUMNS = ["rq", "unit", "metric", "group", "n_total", "n_valid",
                 "n_missing", "mean", "median", "q1", "q3", "iqr", "min", "max"]


def _delta(after, before):
    if after is None or before is None:
        return None
    return after - before


def write_trace(base: Path, meta: dict, prs: list) -> dict:
    """prs: 参与 F04 的 A 级 PR 列表（含 issue/classification/landed_commit）；
    额外边（B/C/CONFLICT）由调用方通过 extra_edges 参数传入。"""
    raise NotImplementedError


def build_trace_changes_research(base: Path, meta: dict, prs: list,
                                 extra_edges=None, extra_landings=None,
                                 extra_exclusions=None, qualification_tier="DESCRIPTIVE_READY",
                                 legacy_replay=False, include_research=True,
                                 f05_rule_override=None):
    """写入 trace/ changes/ research/ 三个区块并返回派生统计。

    prs 每项：
      {pr, issue, classification, source(=LABEL/KEYWORD_FALLBACK), merge_strategy,
       landed_commit, files: [{path, change_type, category, added, deleted,
                               before_loc, after_loc, before_sloc, after_sloc,
                               before_max_block_cc, before_max_function_cc,
                               analysis_status, failure_reason, old_path,
                               functions: [...]}]}
    """
    extra_edges = extra_edges or []
    extra_landings = extra_landings or []
    extra_exclusions = extra_exclusions or []
    repo = meta["repository"]
    anchor = meta["git_anchor_sha"]
    versions = meta["versions"]
    f03_rule = versions["f03"]
    f04_rule = versions["f04"]
    f05_rule = f05_rule_override or versions["f05"]
    stats_version = versions.get("stats_method", "F05-stats-3")

    # ---------------- trace ----------------
    edges, landings, exclusions = [], [], []
    f04_input = []
    for p in prs:
        pr, issue = p["pr"], p["issue"]
        evidence_types = ["BODY_REFERENCE", "CLOSED_BY_PR_REF", "CLOSER_PR",
                          "CLOSING_ISSUES_REF", "LABEL"]
        edges.append(dict(
            issue=issue, pr=pr, grade="A", classification=p["classification"],
            revoked="no", evidence_types=",".join(evidence_types),
            evidence_count=len(evidence_types),
            reason=("正文引用（关闭关键词）；GraphQL 关闭关联定位该 PR；"
                    "等级 A：关闭事件+PR 已合并+落地范围已核实+分类明确"),
            conflict_reason=""))
        landings.append(dict(
            pr=pr, base_sha=h(f"base-{pr}"), head_sha=h(f"head-{pr}"),
            merge_strategy=p.get("merge_strategy", "SQUASH"),
            verification_method="SQUASH_SINGLE_PARENT_PR_MESSAGE",
            scope_status="CONFIRMED", landed_commits=p["landed_commit"],
            error_reason=""))
        f04_input.append(dict(
            issues=[issue], issue=issue, pr=pr, repository=repo,
            classification=p["classification"],
            base_sha=h(f"base-{pr}"), head_sha=h(f"head-{pr}"),
            before_sha=h(f"before-{pr}"), after_sha=h(f"after-{pr}"),
            verification_method="SQUASH_SINGLE_PARENT_PR_MESSAGE",
            landed_commits=[p["landed_commit"]],
            evidence=[dict(type=t, source_stream="fixture",
                           source_key=h(f"{pr}-{t}"), locator_hash=h(f"loc-{pr}-{t}"))
                      for t in evidence_types]))
    edges.extend(extra_edges)
    landings.extend(extra_landings)
    exclusions.extend(extra_exclusions)

    grade_counts = {g: sum(1 for e in edges if e["grade"] == g)
                    for g in ("A", "B", "C", "CONFLICT", "UNKNOWN")}
    trace_dir = base / "trace"
    write_csv(trace_dir / "edges.csv", EDGE_COLUMNS, edges)
    write_csv(trace_dir / "landings.csv", LANDING_COLUMNS, landings)
    write_csv(trace_dir / "exclusions.csv", EXCLUSION_COLUMNS, exclusions)
    trace_summary = {
        "schema": "F03-summary-1",
        "collection_run": meta["collection_run"], "repository": repo,
        "trace_run": meta["trace_run"], "rule_version": f03_rule,
        "mode": "RESEARCH",
        "manifest_sha256": sha256_hex(cj(["f02-manifest", repo])),
        "evidence_manifest_sha256": sha256_hex(cj(["f02-evidence", repo])),
        "git_anchor_sha": anchor,
        "counts": {
            "edges": len(edges), "grade_a": grade_counts["A"],
            "grade_b": grade_counts["B"], "grade_c": grade_counts["C"],
            "grade_conflict": grade_counts["CONFLICT"],
            "grade_unknown": grade_counts["UNKNOWN"],
            "landings": len(landings),
            "landings_confirmed": sum(1 for x in landings
                                      if x["scope_status"] == "CONFIRMED"),
            "f04_input": len(prs), "exclusions": len(exclusions),
            "gaps": 0,
        },
        "gaps": {"out_of_window_prs": [], "targetless_events": [],
                 "missing_closing_events": [], "cross_repo_references": [],
                 "missing_referenced_objects": [], "unowned_references": [],
                 "fork_deleted_prs": []},
        "rq1": {"sample_set": "STRICT_LABEL",
                "denominator": len(prs),
                "numerator": len(prs), "coverage_reported": True,
                "coverage": 1.0 if prs else None,
                "keyword_fallback": {"denominator": 0, "numerator": 0,
                                     "coverage_reported": False, "coverage": None},
                "manual_review_count": 0},
        "evidence_audit": {"observed_issue_closures": 0,
                           "closures_with_commit_id": 0,
                           "issues_with_closing_event_link": 0,
                           "b_with_confirmed_landing": 0},
        "f04_input": f04_input,
        "audit": {"reviewer": "", "bug_sample": [], "feature_sample": [],
                  "sample_count": 0, "correct_count": None, "notes": ""},
    }
    write_json(trace_dir / "summary.json", trace_summary)

    # ---------------- changes ----------------
    changesets, files_rows, functions_rows = [], [], []
    for p in prs:
        pr = p["pr"]
        agg = dict(total_files=0, total_churn=0, production_files=0,
                   production_added_lines=0, production_deleted_lines=0,
                   production_churn=0, production_changed_functions=0,
                   test_files=0, test_churn=0, test_changed_functions=0,
                   other_files=0, other_churn=0)
        added_functions = deleted_functions = matched_functions = 0
        changed_functions = 0
        for f in p["files"]:
            cat = f["category"]
            added, deleted = f.get("added", 0), f.get("deleted", 0)
            churn = added + deleted
            agg["total_files"] += 1
            agg["total_churn"] += churn
            if cat == "PRODUCTION":
                agg["production_files"] += 1
                agg["production_added_lines"] += added
                agg["production_deleted_lines"] += deleted
                agg["production_churn"] += churn
            elif cat == "TEST":
                agg["test_files"] += 1
                agg["test_churn"] += churn
            else:
                agg["other_files"] += 1
                agg["other_churn"] += churn
            change_type = f["change_type"]
            status = f.get("analysis_status", "OK")
            files_rows.append(dict(
                pr=pr, path=f["path"], old_path=f.get("old_path", ""),
                change_type=change_type, file_category=cat,
                before_sha=h(f"{pr}-before-{f['path']}"),
                after_sha=h(f"{pr}-after-{f['path']}"),
                added_lines=added, deleted_lines=deleted,
                before_loc=f.get("before_loc"), after_loc=f.get("after_loc"),
                before_sloc=f.get("before_sloc"), after_sloc=f.get("after_sloc"),
                before_max_block_cc=f.get("before_max_block_cc"),
                before_max_function_cc=f.get("before_max_function_cc"),
                analysis_status=status,
                failure_reason=f.get("failure_reason", "")))
            for fn in f.get("functions", []):
                ct = fn["change_type"]
                method = fn.get("match_method", "P1" if ct != "UNMATCHED"
                                else "UNMATCHED")
                b_cc, a_cc = fn.get("before_cc"), fn.get("after_cc")
                b_loc, a_loc = fn.get("before_loc"), fn.get("after_loc")
                b_sloc, a_sloc = fn.get("before_sloc"), fn.get("after_sloc")
                single = ct in ("ADDED", "DELETED", "UNMATCHED")
                functions_rows.append(dict(
                    pr=pr, path=f["path"], qualified_name=fn["name"],
                    class_name=fn.get("cls", ""),
                    is_async=bool(fn.get("is_async", False)),
                    change_type=ct, match_method=method,
                    text_changed=None if single else bool(fn.get("text_changed", ct == "MODIFIED")),
                    logic_changed=None if single else bool(fn.get("logic_changed", ct == "MODIFIED")),
                    unmatched_reason=fn.get("unmatched_reason", ""),
                    start_line_before=fn.get("slb"), end_line_before=fn.get("elb"),
                    start_line_after=fn.get("sla"), end_line_after=fn.get("ela"),
                    before_cc=b_cc, after_cc=a_cc,
                    delta_cc=_delta(a_cc, b_cc),
                    before_loc=b_loc, after_loc=a_loc,
                    delta_loc=_delta(a_loc, b_loc),
                    before_sloc=b_sloc, after_sloc=a_sloc,
                    decorators=fn.get("decorators", "")))
                if ct == "ADDED":
                    added_functions += 1
                elif ct == "DELETED":
                    deleted_functions += 1
                if ct in ("MODIFIED", "ADDED", "DELETED", "RENAMED", "UNMATCHED"):
                    changed_functions += 1
                if ct in ("MODIFIED", "RENAMED", "UNCHANGED"):
                    matched_functions += 1
                if cat == "PRODUCTION":
                    agg["production_changed_functions"] += 1 if ct in (
                        "MODIFIED", "ADDED", "DELETED", "RENAMED", "UNMATCHED") else 0
                    if cat == "TEST":
                        pass
                if cat == "TEST" and ct in (
                        "MODIFIED", "ADDED", "DELETED", "RENAMED", "UNMATCHED"):
                    agg["test_changed_functions"] += 1
        changesets.append(dict(
            pr=pr, issue_numbers=p["issue"],
            base_sha=h(f"before-{pr}"), head_sha=p["landed_commit"],
            merge_strategy=p.get("merge_strategy", "SQUASH"),
            landed_commits=p["landed_commit"],
            changed_files=agg["total_files"],
            added_lines=sum(f.get("added", 0) for f in p["files"]),
            deleted_lines=sum(f.get("deleted", 0) for f in p["files"]),
            churn=agg["total_churn"],
            changed_functions=changed_functions,
            added_functions=added_functions, deleted_functions=deleted_functions,
            matched_functions=matched_functions,
            **agg, error_reason=""))
    change_dir = base / "changes"
    write_csv(change_dir / "changesets.csv", CHANGESET_COLUMNS, changesets)
    write_csv(change_dir / "files.csv", FILE_COLUMNS, files_rows)
    write_csv(change_dir / "functions.csv", FUNCTION_COLUMNS, functions_rows)

    def cat_count(cat):
        return sum(1 for f in files_rows if f["file_category"] == cat)

    total_churn = sum(c["total_churn"] for c in changesets)
    prod_churn = sum(c["production_churn"] for c in changesets)
    test_churn = sum(c["test_churn"] for c in changesets)
    other_churn = sum(c["other_churn"] for c in changesets)
    production_files = [f for f in files_rows if f["file_category"] == "PRODUCTION"]
    valid_baseline = sum(
        1 for f in production_files
        if f["change_type"] not in ("ADDED", "DELETED")
        and f["analysis_status"] in ("OK", "SKIPPED_BINARY", "SKIPPED_NON_PYTHON")
        and f["before_max_block_cc"] is not None)
    reason_counts = {}
    for f in production_files:
        if f["change_type"] == "ADDED":
            reason = "ADDED"
        elif f["change_type"] == "DELETED":
            reason = "DELETED"
        elif f["analysis_status"] == "READ_ERROR":
            reason = "READ_ERROR"
        elif f["analysis_status"] == "AST_ERROR":
            reason = "AST_ERROR"
        elif f["before_max_block_cc"] is None:
            reason = "NO_BLOCKS"
        else:
            reason = "OK"
        reason_counts[reason] = reason_counts.get(reason, 0) + 1
    skipped = [dict(pr=f["pr"], path=f["path"], status=f["analysis_status"],
                    reason=f["failure_reason"]) for f in files_rows
               if f["analysis_status"] != "OK" and f["file_category"] != "PRODUCTION"]
    change_summary = {
        "schema": "F04-summary-2",
        "trace_run": meta["trace_run"], "collection_run": meta["collection_run"],
        "repository": repo, "rule_version": f04_rule,
        "f03_rule_version": f03_rule,
        "tool_versions": {"python": "3.13.15", "radon": "6.0.1"},
        "input_digest": meta["f04_input_digest"],
        "git_anchor_sha": anchor, "state": "SUCCESS",
        "counts": {
            "changesets": len(changesets), "changesets_failed": 0,
            "issues_mapped": len(changesets),
            "files": sum(1 for f in files_rows if f["analysis_status"] == "OK"),
            "binary_files": sum(1 for f in files_rows
                                if f["analysis_status"] == "SKIPPED_BINARY"),
            "non_python_files": sum(1 for f in files_rows
                                    if f["analysis_status"] == "SKIPPED_NON_PYTHON"),
            "read_error_files": sum(1 for f in files_rows
                                    if f["analysis_status"] == "READ_ERROR"),
            "ast_error_files": sum(1 for f in files_rows
                                   if f["analysis_status"] == "AST_ERROR"),
            "added_lines": sum(c["added_lines"] for c in changesets),
            "deleted_lines": sum(c["deleted_lines"] for c in changesets),
            "churn": total_churn,
            "functions": len(functions_rows),
            "changed_functions": sum(
                1 for f in functions_rows
                if f["change_type"] in ("MODIFIED", "ADDED", "DELETED",
                                        "RENAMED", "UNMATCHED")),
            "added_functions": sum(1 for f in functions_rows
                                   if f["change_type"] == "ADDED"),
            "deleted_functions": sum(1 for f in functions_rows
                                     if f["change_type"] == "DELETED"),
            "modified_functions": sum(1 for f in functions_rows
                                      if f["change_type"] == "MODIFIED"),
            "renamed_functions": sum(1 for f in functions_rows
                                     if f["change_type"] == "RENAMED"),
            "unchanged_functions": sum(1 for f in functions_rows
                                       if f["change_type"] == "UNCHANGED"),
            "unmatched_functions": sum(1 for f in functions_rows
                                       if f["change_type"] == "UNMATCHED"),
            "matched_functions": sum(1 for f in functions_rows
                                     if f["match_method"] in ("P1", "P2")),
            "total_files": len(files_rows), "total_churn": total_churn,
            "production_files": cat_count("PRODUCTION"),
            "production_churn": prod_churn,
            "production_changed_functions": sum(
                c["production_changed_functions"] for c in changesets),
            "test_files": cat_count("TEST"), "test_churn": test_churn,
            "test_changed_functions": sum(
                c["test_changed_functions"] for c in changesets),
            "other_files": sum(1 for f in files_rows
                               if f["file_category"] not in ("PRODUCTION", "TEST")),
            "other_churn": other_churn,
            "file_categories": {
                "PRODUCTION": cat_count("PRODUCTION"),
                "TEST": cat_count("TEST"),
                "DOCUMENTATION": cat_count("DOCUMENTATION"),
                "CONFIGURATION": cat_count("CONFIGURATION"),
            },
            "logic_changed_functions": sum(
                1 for f in functions_rows if f["logic_changed"] is True),
        },
        "before_snapshot": {
            "scope": "PRODUCTION", "files": len(production_files),
            "valid": valid_baseline,
            "validity_rate": round(valid_baseline / len(production_files), 4)
            if production_files else None,
            "reasons": reason_counts,
            "files_detail": [dict(pr=f["pr"], path=f["path"],
                                  reason=("OK" if f["before_max_block_cc"] is not None
                                          else "NO_BLOCKS"))
                             for f in production_files],
        },
        "unmatched_function_rows": [],
        "failures": [], "skipped": skipped, "rejections": [],
    }
    write_json(change_dir / "summary.json", change_summary)

    if not include_research:
        return {"trace": trace_summary, "change": change_summary,
                "research": None}

    # ---------------- research ----------------
    research_dir = base / "research"
    main = [p for p in prs if p.get("source", "LABEL") == "LABEL"]
    pr_rows, file_metric_rows, pair_rows = [], [], []
    for p in prs:
        pr = p["pr"]
        cs = next(c for c in changesets if c["pr"] == pr)
        excluded = p.get("source", "LABEL") != "LABEL"
        prod_files = [f for f in p["files"] if f["category"] == "PRODUCTION"]
        before_block_ccs = [f.get("before_max_block_cc") for f in p["files"]
                            if f["category"] == "PRODUCTION"
                            and f.get("before_max_block_cc") is not None]
        before_func_ccs = [f.get("before_max_function_cc") for f in p["files"]
                           if f["category"] == "PRODUCTION"
                           and f.get("before_max_function_cc") is not None]
        before_ccs = before_block_ccs or before_func_ccs
        after_block_ccs = [max([fn["after_cc"] for fn in f.get("functions", [])
                                if fn.get("after_cc") is not None], default=None)
                           for f in p["files"] if f["category"] == "PRODUCTION"]
        after_block_ccs = [v for v in after_block_ccs if v is not None]
        pr_rows.append(dict(
            pr=pr, issues=p["issue"], classification=p["classification"],
            classification_source=p.get("source", "LABEL"),
            merge_strategy=cs["merge_strategy"],
            total_files=cs["total_files"], total_churn=cs["total_churn"],
            production_files=cs["production_files"],
            production_added_lines=cs["production_added_lines"],
            production_deleted_lines=cs["production_deleted_lines"],
            production_churn=cs["production_churn"],
            production_changed_functions=cs["production_changed_functions"],
            test_files=cs["test_files"], test_churn=cs["test_churn"],
            test_changed_functions=cs["test_changed_functions"],
            other_files=cs["other_files"], other_churn=cs["other_churn"],
            changed_files=cs["changed_files"],
            changed_functions=cs["changed_functions"],
            before_max_cc=max(before_ccs) if before_ccs else None,
            before_max_block_cc=max(before_block_ccs) if before_block_ccs else None,
            before_max_function_cc=(max(before_func_ccs) if before_func_ccs
                                    else None),
            after_max_cc=max(after_block_ccs) if after_block_ccs else None,
            delta_max_cc=_delta(max(after_block_ccs) if after_block_ccs else None,
                                max(before_ccs) if before_ccs else None),
            has_before_baseline="yes" if before_ccs else "no",
            exclusion_reason="KEYWORD_FALLBACK_SENSITIVITY" if excluded else ""))
        for f in prod_files:
            file_metric_rows.append(dict(
                pr=pr, classification=p["classification"],
                source=p.get("source", "LABEL"), path=f["path"],
                old_path=f.get("old_path", ""), file_category="PRODUCTION",
                change_type=f["change_type"],
                analysis_status=f.get("analysis_status", "OK"),
                added_lines=f.get("added", 0), deleted_lines=f.get("deleted", 0),
                before_loc=f.get("before_loc"), before_sloc=f.get("before_sloc"),
                after_loc=f.get("after_loc"), after_sloc=f.get("after_sloc"),
                delta_loc=_delta(f.get("after_loc"), f.get("before_loc")),
                delta_sloc=_delta(f.get("after_sloc"), f.get("before_sloc")),
                before_max_block_cc=f.get("before_max_block_cc"),
                before_max_function_cc=f.get("before_max_function_cc"),
                baseline_reason=("OK" if f.get("before_max_block_cc") is not None
                                 else ("ADDED" if f["change_type"] == "ADDED"
                                       else "NO_BLOCKS")),
                loc_reason="OK" if f.get("before_loc") is not None else f["change_type"]))
            for fn in f.get("functions", []):
                ct = fn["change_type"]
                method = fn.get("match_method",
                                "P1" if ct != "UNMATCHED" else "UNMATCHED")
                b_cc, a_cc = fn.get("before_cc"), fn.get("after_cc")
                b_loc, a_loc = fn.get("before_loc"), fn.get("after_loc")
                paired_cc = bool(ct in ("MODIFIED", "RENAMED") and b_cc is not None
                                 and a_cc is not None)
                paired_loc = bool(ct in ("MODIFIED", "RENAMED") and b_loc is not None
                                  and a_loc is not None)
                single = ct in ("ADDED", "DELETED", "UNMATCHED")
                pair_rows.append(dict(
                    pr=pr, classification=p["classification"],
                    source=p.get("source", "LABEL"), path=f["path"],
                    file_category="PRODUCTION", qualified_name=fn["name"],
                    change_type=ct, match_method=method,
                    before_cc=b_cc, after_cc=a_cc,
                    delta_cc=_delta(a_cc, b_cc),
                    before_loc=b_loc, after_loc=a_loc,
                    delta_loc=_delta(a_loc, b_loc),
                    paired_cc="yes" if paired_cc else "no",
                    paired_loc="yes" if paired_loc else "no",
                    text_changed=(None if single else bool(
                        fn.get("text_changed", ct == "MODIFIED"))),
                    logic_changed=(None if single else bool(
                        fn.get("logic_changed", ct == "MODIFIED"))),
                    unmatched_reason=fn.get("unmatched_reason", "")))

    # rq1 issues：所有出现过的 issue（主 PR + extra edges）
    rq1_rows = []
    seen_issues = set()
    for p in prs:
        rows_for_issue = [e for e in edges if e["issue"] == p["issue"]]
        is_strict = p.get("source", "LABEL") == "LABEL"
        if p["issue"] in seen_issues:
            continue
        seen_issues.add(p["issue"])
        rq1_rows.append(dict(
            issue=p["issue"], pr=p["pr"], classification=p["classification"],
            source=("LABEL" if is_strict else "KEYWORD_FALLBACK"),
            sample_set=("STRICT_LABEL" if is_strict else "KEYWORD_FALLBACK"),
            has_a_edge="yes",
            reason="",
            basis=cj({"source": "label" if is_strict else "keyword",
                      "value": p["classification"]}).decode()))
    for e in extra_edges:
        if e["issue"] in seen_issues:
            continue
        seen_issues.add(e["issue"])
        sample_set = ("STRICT_LABEL" if e["grade"] == "A" else "MANUAL_REVIEW")
        rq1_rows.append(dict(
            issue=e["issue"], pr=e["pr"], classification=e["classification"],
            source=e["classification"], sample_set=sample_set,
            has_a_edge="yes" if e["grade"] == "A" else "no",
            reason=e.get("conflict_reason", ""),
            basis=cj({"source": "edge", "grade": e["grade"]}).decode()))

    strict_rows = [r for r in rq1_rows if r["sample_set"] == "STRICT_LABEL"]
    keyword_rows = [r for r in rq1_rows if r["sample_set"] == "KEYWORD_FALLBACK"]
    manual_rows = [r for r in rq1_rows if r["sample_set"] == "MANUAL_REVIEW"]
    strict_num = sum(1 for r in strict_rows if r["has_a_edge"] == "yes")
    keyword_num = sum(1 for r in keyword_rows if r["has_a_edge"] == "yes")

    def by_group_coverage(rows, num_key="has_a_edge"):
        groups = {}
        for g in ("BUG_FIX", "FEATURE", "OTHER", "MIXED", "UNCLASSIFIED"):
            sub = [r for r in rows if r["classification"] == g]
            if sub:
                groups[g] = {"denominator": len(sub),
                             "numerator": sum(1 for r in sub
                                              if r[num_key] == "yes")}
        return groups

    write_csv(research_dir / "pr_samples.csv", PR_COLUMNS, pr_rows)
    write_csv(research_dir / "file_metrics.csv", FILE_METRIC_COLUMNS, file_metric_rows)
    write_csv(research_dir / "function_pairs.csv", FUNCTION_PAIR_COLUMNS, pair_rows)
    write_csv(research_dir / "rq1_issues.csv", RQ1_COLUMNS, rq1_rows)

    # --- 描述统计 ---
    group_summary_rows = []

    def add_group_row(rq, unit, metric, group, values):
        desc = describe(values)
        group_summary_rows.append(dict(rq=rq, unit=unit, metric=metric,
                                       group=group, **desc))

    def pr_values(field, group=None):
        return [r[field] for r in pr_rows
                if (group is None or r["classification"] == group)]

    def file_values(field, group=None):
        return [r[field] for r in file_metric_rows
                if (group is None or r["classification"] == group)]

    rq2_metrics = {}
    for unit, field, rows_fn, getter in (
            ("PR", "before_max_cc", pr_rows, lambda: [r["before_max_cc"] for r in pr_rows]),
            ("PR", "before_max_block_cc", pr_rows, lambda: [r["before_max_block_cc"] for r in pr_rows]),
            ("FILE", "before_loc", file_metric_rows, lambda: [r["before_loc"] for r in file_metric_rows]),
            ("FILE", "before_sloc", file_metric_rows, lambda: [r["before_sloc"] for r in file_metric_rows])):
        all_vals = getter()
        by_group = {}
        for g in ("BUG_FIX", "FEATURE"):
            vals = [r[field] for r in rows_fn if r["classification"] == g]
            by_group[g] = describe(vals)
            add_group_row("RQ2", unit, field, g, vals)
        add_group_row("RQ2", unit, field, "ALL", all_vals)
        rq2_metrics.setdefault(field, {})
        rq2_metrics[field] = {"unit": unit,
                              "missing_rule": "缺失值为 null，不记 0；分母为生产范围记录数",
                              "descriptive": describe(all_vals),
                              "by_group": by_group, "group": "ALL"}

    def validity(vals):
        valid = sum(1 for v in vals if v is not None)
        return {"n_total": len(vals), "n_valid": valid,
                "n_missing": len(vals) - valid,
                "validity_rate": round(valid / len(vals), 4) if vals else None}

    file_validity = {
        "before_loc": validity([r["before_loc"] for r in file_metric_rows]),
        "before_sloc": validity([r["before_sloc"] for r in file_metric_rows]),
        "before_max_block_cc": validity([r["before_max_block_cc"] for r in file_metric_rows]),
        "before_max_function_cc": validity([r["before_max_function_cc"] for r in file_metric_rows]),
    }
    rq2_block = {
        "ready": True, "reason": "OK",
        "file_categories": {"PRODUCTION": len(file_metric_rows)},
        "missing_reasons": {
            "OK": sum(1 for r in file_metric_rows
                      if r["before_max_block_cc"] is not None),
            "NO_BLOCK_CC": sum(1 for r in file_metric_rows
                               if r["change_type"] not in ("ADDED", "DELETED")
                               and r["before_max_block_cc"] is None),
            "ADDED": sum(1 for r in file_metric_rows
                         if r["change_type"] == "ADDED"),
        },
        "loc_missing_reasons": {
            "OK": sum(1 for r in file_metric_rows if r["before_loc"] is not None),
            "ADDED": sum(1 for r in file_metric_rows
                         if r["change_type"] == "ADDED"),
        },
        "file_validity": file_validity,
        "metrics": {k: rq2_metrics[k] for k in
                    ("before_max_cc", "before_max_block_cc",
                     "before_loc", "before_sloc")},
    }

    pr_metric_names = ("production_churn", "production_files",
                       "production_changed_functions", "before_max_cc")
    rq3_pr_metrics = {}
    for metric in pr_metric_names:
        bug_vals = [r[metric] for r in pr_rows if r["classification"] == "BUG_FIX"]
        feat_vals = [r[metric] for r in pr_rows if r["classification"] == "FEATURE"]
        add_group_row("RQ3", "PR", metric, "BUG_FIX", bug_vals)
        add_group_row("RQ3", "PR", metric, "FEATURE", feat_vals)
        add_group_row("RQ3", "PR", metric, "ALL", pr_values(metric))
        rq3_pr_metrics[metric] = {
            "unit": "PR",
            "missing_rule": "无生产有效值为 null，不记 0",
            "groups": {"BUG_FIX": describe(bug_vals),
                       "FEATURE": describe(feat_vals)},
            "comparison": {
                "method": "mann_whitney_u_normal",
                "method_version": stats_version,
                "n1": len(bug_vals), "n2": len(feat_vals),
                "required_min_n": 5,
                "estimable": False, "p_value": None, "z": None,
                "effect_size": None, "reason": "INSUFFICIENT_SAMPLE"},
            "cluster_bootstrap": {
                "method": "cluster_bootstrap_pr_median_diff",
                "method_version": stats_version,
                "n_pr_bug": len(bug_vals), "n_pr_feat": len(feat_vals),
                "alpha": 0.05, "resamples": 2000, "seed": 20260101,
                "estimable": False, "estimate": None, "ci_low": None,
                "ci_high": None, "reason": "INSUFFICIENT_SAMPLE"},
        }

    paired = {}
    for metric, before_key, after_key in (
            ("delta_cc", "before_cc", "after_cc"),
            ("delta_loc", "before_loc", "after_loc")):
        pair_flag = "paired_cc" if metric == "delta_cc" else "paired_loc"
        pairs = [r for r in pair_rows if r[pair_flag] == "yes"]
        diffs = [r[metric] for r in pairs if r[metric] is not None]
        by_group = {}
        for g in ("BUG_FIX", "FEATURE"):
            gd = [r[metric] for r in pairs
                  if r["classification"] == g and r[metric] is not None]
            by_group[g] = {
                "descriptive": describe(gd),
                "test": {"method": "wilcoxon_signed_rank_normal",
                         "method_version": stats_version,
                         "n_pairs": len(gd),
                         "n_nonzero": sum(1 for v in gd if v != 0),
                         "required_min_n": 5, "estimable": False,
                         "p_value": None, "z": None, "effect_size": None,
                         "reason": "INSUFFICIENT_SAMPLE"},
            }
            add_group_row("RQ3", "FUNCTION", metric, g, gd)
        add_group_row("RQ3", "FUNCTION", metric, "ALL", diffs)
        n_nonzero = sum(1 for v in diffs if v != 0)
        paired[metric] = {
            "unit": "FUNCTION",
            "missing_rule": ("任一侧 CC 为 null 或非配对类型 → null，不参与 CC 配对统计"
                             if metric == "delta_cc"
                             else "任一侧 LOC 为 null 或非配对类型 → null，不参与配对统计"),
            "n_pairs": len(diffs),
            "before": describe([r[before_key] for r in pairs]),
            "after": describe([r[after_key] for r in pairs]),
            "delta": describe(diffs),
            "by_group": by_group,
            "cluster_bootstrap_pr": {
                "method": "cluster_bootstrap_pr_median_diff",
                "method_version": stats_version, "alpha": 0.05,
                "resamples": 2000, "seed": 20260101,
                "n_pr_bug": len({r["pr"] for r in pairs
                                 if r["classification"] == "BUG_FIX"}),
                "n_pr_feat": len({r["pr"] for r in pairs
                                  if r["classification"] == "FEATURE"}),
                "estimable": False, "estimate": None, "ci_low": None,
                "ci_high": None, "reason": "INSUFFICIENT_SAMPLE"},
            "test": {"method": "wilcoxon_signed_rank_normal",
                     "method_version": stats_version,
                     "n_pairs": len(diffs), "n_nonzero": n_nonzero,
                     "required_min_n": 5,
                     "estimable": n_nonzero >= 5,
                     "p_value": None, "z": None, "effect_size": None,
                     "reason": "OK" if n_nonzero >= 5 else "INSUFFICIENT_SAMPLE"},
        }

    def exploratory(metric):
        pair_flag = "paired_cc" if metric == "delta_cc" else "paired_loc"
        pairs = [r for r in pair_rows if r[pair_flag] == "yes"
                 and r[metric] is not None]
        diffs = [r[metric] for r in pairs]
        counts = {}
        for r in pairs:
            counts[r["pr"]] = counts.get(r["pr"], 0) + 1
        max_pr = max(counts, key=counts.get) if counts else None
        return {"metric": metric, "exploratory": True,
                "n_functions": len(pairs), "n_prs": len(counts),
                "cluster": {"n_functions": len(pairs), "n_prs": len(counts),
                            "max_pr_share": {"pr": max_pr,
                                             "count": counts.get(max_pr, 0),
                                             "share": (round(counts[max_pr] / len(pairs), 4)
                                                       if pairs else None)}},
                "test": {"method": "wilcoxon_signed_rank_normal",
                         "method_version": stats_version,
                         "n_pairs": len(diffs),
                         "n_nonzero": sum(1 for v in diffs if v != 0),
                         "estimable": False, "p_value": None,
                         "reason": "EXPLORATORY_ONLY"},
                "note": "函数级合并结果仅作探索性描述；同一 PR 多函数不是独立重复，主推断以 PR 为单位。"}

    bug_prs = [r for r in pr_rows if r["classification"] == "BUG_FIX"]
    feat_prs = [r for r in pr_rows if r["classification"] == "FEATURE"]
    gates = {
        "RQ3_PR": {"min_n": 5, "n_bug": len(bug_prs),
                   "n_feature": len(feat_prs),
                   "ready": len(bug_prs) >= 5 and len(feat_prs) >= 5},
        "RQ3_PAIRED_CC": {"min_n": 5,
                          "n_nonzero": paired["delta_cc"]["test"]["n_nonzero"],
                          "ready": paired["delta_cc"]["test"]["n_nonzero"] >= 5,
                          "scope": "PRODUCTION_FUNCTIONS"},
        "RQ3_PAIRED_LOC": {"min_n": 5,
                           "n_nonzero": paired["delta_loc"]["test"]["n_nonzero"],
                           "ready": paired["delta_loc"]["test"]["n_nonzero"] >= 5,
                           "scope": "PRODUCTION_FUNCTIONS"},
    }
    tier = qualification_tier
    qualification = {
        "tier": tier,
        "main_statistics_allowed": False,
        "mode": "RESEARCH",
        "legacy_replay": bool(legacy_replay),
        "gates": gates,
        "audit": {"audit_status": "PENDING", "audit_reviewer": "",
                  "audit_sample_count": None, "audit_correct_count": None,
                  "audit_notes": ""},
        "tiers": {
            "ENGINEERING_VALID": {"passed": True, "checks": [
                {"code": "TRACE_RUN_SUCCESS", "passed": True,
                 "detail": "TraceRun.state=SUCCESS"}, {"code": "RULE_VERSIONS_PRESENT",
                                                       "passed": True,
                                                       "detail": f"f03='{f03_rule}' f04='{f04_rule}'"}]},
            "DESCRIPTIVE_READY": {"passed": tier in ("DESCRIPTIVE_READY", "INFERENCE_READY"),
                                  "checks": [
                {"code": "RULE_VERSION_CURRENT",
                 "passed": not legacy_replay,
                 "detail": "规则版本为当前版本" if not legacy_replay else "旧版本回放"},
                {"code": "AUDIT_NOT_REJECTED", "passed": True,
                 "detail": "盲审状态=PENDING"}]},
            "INFERENCE_READY": {"passed": False, "checks": [
                {"code": "AUDIT_APPROVED", "passed": False,
                 "detail": "盲审状态=PENDING；INFERENCE 需 APPROVED"},
                {"code": "INFERENCE_GATES", "passed": False,
                 "detail": "分组或配对小样本，不满足推断门槛"}]},
            "PRIMARY_ANALYSIS_APPROVED": {"passed": False, "checks": [
                {"code": "MAIN_STATISTICS", "passed": False,
                 "detail": "主统计未获批"}]},
        },
        "rule_versions": {"eligibility": "F03-eligibility-1", "f03": f03_rule,
                          "f04": f04_rule, "f05_input": "F05-input-2",
                          "file_category": versions.get("file_category",
                                                        "file-category-1"),
                          "stats_method": stats_version},
    }

    strict_cov = (strict_num / len(strict_rows)) if strict_rows else None
    keyword_cov = (keyword_num / len(keyword_rows)) if keyword_rows else None
    rq1_block = {
        "ready": bool(strict_rows),
        "reason": "OK" if strict_rows else "NO_STRICT_LABEL_ISSUES",
        "strict_label": {"denominator": len(strict_rows), "numerator": strict_num,
                         "coverage": strict_cov,
                         "coverage_reported": bool(strict_rows),
                         "by_group": by_group_coverage(strict_rows),
                         "issues": strict_rows},
        "keyword_fallback": {"denominator": len(keyword_rows),
                             "numerator": keyword_num,
                             "coverage": keyword_cov,
                             "coverage_reported": bool(keyword_rows),
                             "by_group": by_group_coverage(keyword_rows),
                             "issues": keyword_rows},
        "manual_review": {"count": len(manual_rows), "issues": manual_rows},
        "time_semantics": "标签为采集快照时留存的标签；不重建、不冒充历史窗口内该 Issue 的标签状态",
    }
    research_ready = {
        "RQ1": {"ready": bool(strict_rows), "reason": "OK" if strict_rows else "NO_STRICT_LABEL_ISSUES",
                "denominator": len(strict_rows), "numerator": strict_num},
        "RQ2": {"ready": bool(file_metric_rows), "reason": "OK" if file_metric_rows else "NO_VALID_BASELINE",
                "n_valid_pr": len({r["pr"] for r in pr_rows
                                   if r["before_max_cc"] is not None})},
        "RQ3": {"ready": bool(bug_prs and feat_prs),
                "reason": "OK" if (bug_prs and feat_prs) else "MISSING_GROUP",
                "n_bug": len(bug_prs), "n_feature": len(feat_prs)},
    }
    flags = [{"code": "AUDIT_PENDING",
              "detail": "A 级关联尚未完成人工盲审，不得进入主统计"}]
    unmatched = sum(1 for r in pair_rows if r["change_type"] == "UNMATCHED")
    if unmatched:
        flags.append({"code": "UNMATCHED_FUNCTIONS",
                      "detail": f"UNMATCHED 函数 {unmatched} 个（歧义不推断），不参与配对统计"})
    if legacy_replay:
        flags.append({"code": "LEGACY_RULE_REPLAY",
                      "detail": "规则版本为旧版本，仅只读回放/工程校验，不得进主统计"})
    if keyword_rows:
        flags.append({"code": "KEYWORD_FALLBACK_SAMPLES",
                      "detail": f"{len(keyword_rows)} 个 PR 仅由关键词回退分类，列入敏感性分析，不进主分组样本"})
    quality = {
        "exclusions": {
            "KEYWORD_FALLBACK_SENSITIVITY": len(keyword_rows),
            "NON_PRODUCTION_DOC": sum(1 for f in files_rows
                                      if f["file_category"] == "DOCUMENTATION"),
            "NON_PRODUCTION_TEST": sum(1 for f in files_rows
                                       if f["file_category"] == "TEST"),
            "NON_PRODUCTION_CONFIGURATION": sum(
                1 for f in files_rows if f["file_category"] == "CONFIGURATION"),
        },
        "file_categories": {"PRODUCTION": len(file_metric_rows)},
        "file_status": {"OK": sum(1 for f in file_metric_rows
                                  if f["analysis_status"] == "OK")},
        "flags": flags,
        "function_change_types": {
            ct: sum(1 for r in pair_rows if r["change_type"] == ct)
            for ct in ("MODIFIED", "ADDED", "DELETED", "UNCHANGED", "UNMATCHED")
            if any(r["change_type"] == ct for r in pair_rows)},
        "function_match_methods": {
            mm: sum(1 for r in pair_rows if r["match_method"] == mm)
            for mm in ("P1", "P2", "UNMATCHED")
            if any(r["match_method"] == mm for r in pair_rows)},
        "group_pr_counts": {"BUG_FIX": len(bug_prs), "FEATURE": len(feat_prs)},
        "missing": {},
        "missing_rate_threshold": 0.2,
    }
    dataset_exclusions = []
    for r in pr_rows:
        if r["exclusion_reason"]:
            dataset_exclusions.append({"unit": "PR", "key": f"pr:{r['pr']}",
                                       "reason": r["exclusion_reason"]})
    for f in files_rows:
        if f["file_category"] == "TEST":
            dataset_exclusions.append({"unit": "FILE",
                                       "key": f"file:{f['pr']}:{f['path']}",
                                       "reason": "NON_PRODUCTION_TEST"})
        elif f["file_category"] == "DOCUMENTATION":
            dataset_exclusions.append({"unit": "FILE",
                                       "key": f"file:{f['pr']}:{f['path']}",
                                       "reason": "NON_PRODUCTION_DOC"})
        elif f["file_category"] not in ("PRODUCTION", "TEST", "DOCUMENTATION"):
            dataset_exclusions.append({"unit": "FILE",
                                       "key": f"file:{f['pr']}:{f['path']}",
                                       "reason": "NON_PRODUCTION_OTHER"})

    def group_count(rows, key="classification"):
        out = {}
        for r in rows:
            out[r[key]] = out.get(r[key], 0) + 1
        return out

    dataset = {
        "digest": sha256_hex(cj(["dataset", repo, anchor])),
        "counts": {
            "total_samples": len(pr_rows) + len(file_metric_rows)
            + len(pair_rows) + len(rq1_rows),
            "units": {
                "PR": {"total": len(pr_rows),
                       "by_group": {"BUG_FIX": len(bug_prs),
                                    "FEATURE": len(feat_prs),
                                    "EXCLUDED": len(pr_rows) - len(bug_prs) - len(feat_prs)}},
                "FILE": {"total": len(file_metric_rows),
                         "by_group": group_count(file_metric_rows)},
                "FUNCTION": {"total": len(pair_rows),
                             "by_group": group_count(pair_rows)},
                "ISSUE": {"total": len(rq1_rows),
                          "by_group": group_count(rq1_rows)},
            },
            "exclusions": {
                "KEYWORD_FALLBACK_SENSITIVITY": len(keyword_rows),
                "NON_PRODUCTION_DOC": sum(1 for f in files_rows
                                          if f["file_category"] == "DOCUMENTATION"),
                "NON_PRODUCTION_TEST": sum(1 for f in files_rows
                                           if f["file_category"] == "TEST"),
                "NON_PRODUCTION_OTHER": sum(
                    1 for f in files_rows
                    if f["file_category"] not in ("PRODUCTION", "TEST", "DOCUMENTATION")),
            },
            "excluded_non_production_functions": 0,
        },
        "exclusions": dataset_exclusions,
    }

    research_summary = {
        "schema": "F05-summary-3",
        "rule_version": f05_rule,
        "stats_method_version": stats_version,
        "mode": "RESEARCH",
        "main_statistics_allowed": False,
        "qualification": qualification,
        "input": {
            "trace_run": meta["trace_run"],
            "collection_run": meta["collection_run"],
            "change_run": meta["change_run"],
            "repository": repo,
            "f03_rule_version": f03_rule,
            "f04_rule_version": f04_rule,
            "f04_input_digest": meta["f04_input_digest"],
            "git_anchor_sha": anchor,
            "tool_versions": {"python": "3.13.15", "radon": "6.0.1"},
            "input_digest": meta["f05_input_digest"],
        },
        "dataset": dataset,
        "record_counts": {
            "pr_records": len(pr_rows),
            "file_records": len(file_metric_rows),
            "function_records": len(pair_rows),
            "issue_records": len(rq1_rows),
            "independent_unit": "PR",
            "note": ("函数 / 文件 / Issue 记录数为粒度计数，不是独立样本；"
                     "独立重复以 PR 为单位，同 PR 多函数已按 PR 聚类处理。"),
        },
        "research_ready": research_ready,
        "inference_ready": gates,
        "rq1": rq1_block,
        "rq2": rq2_block,
        "rq3": {
            "ready": bool(bug_prs and feat_prs),
            "reason": "OK" if (bug_prs and feat_prs) else "MISSING_GROUP",
            "pr_metrics": rq3_pr_metrics,
            "paired": paired,
            "exploratory": {"delta_cc": exploratory("delta_cc"),
                            "delta_loc": exploratory("delta_loc")},
        },
        "quality": quality,
    }
    write_csv(research_dir / "group_summary.csv", GROUP_COLUMNS, group_summary_rows)
    write_json(research_dir / "summary.json", research_summary)
    return {"trace": trace_summary, "change": change_summary,
            "research": research_summary}


# ----------------------------------------------------------------------
# F06 history 区块
# ----------------------------------------------------------------------
HISTORY_COLUMNS = {
    "commits": ["sha", "first_parent", "committed_at_utc", "month",
                "is_merge", "strict_bug"],
    "touches": ["sha", "path", "old_path", "status", "category", "binary",
                "added", "deleted"],
    "months": ["month", "partial_month", "commits", "paths", "touches",
               "added", "deleted", "binary_count", "coverage"],
    "hotspots": ["path", "category", "commit_count", "text_churn",
                 "binary_count", "last_commit_at"],
}


def _truthy(v) -> bool:
    """把 yes/no 字符串与布尔统一成布尔（CSV 风格标记）。"""
    if isinstance(v, str):
        return v.strip().lower() in ("yes", "true", "1")
    return bool(v)


def write_history(base: Path, meta: dict, commits: list, touches: list,
                  months: list, hotspots: list, *, completeness=None,
                  gaps=None, totals=None, metrics=None, first_parent_extra=None,
                  protocol_override=None):
    """commits: [{sha, first_parent, committed_at_utc, month, is_merge, strict_bug}]
    touches: [{sha, path, old_path, status, category, binary, added, deleted}]
    months / hotspots 由调用方给出（或由 helper 生成）。"""
    hist_dir = base / "history"
    history_protocol = protocol_override or protocol_for(meta)
    protocol_digest = sha256_hex(cj(history_protocol))
    completeness = completeness or {
        "commits_completed": True, "diffs_completed": True,
        "missing_objects": [], "affected_metrics": [], "reasons": []}
    gaps = gaps if gaps is not None else []
    if totals is None:
        text_touches = [t for t in touches if not _truthy(t.get("binary"))]
        totals = {
            "commits": len(commits),
            "merges": sum(1 for c in commits if _truthy(c["is_merge"])),
            "months": len(months),
            "paths": len(hotspots),
            "touches": len(touches),
            "added": sum(t.get("added") or 0 for t in text_touches),
            "deleted": sum(t.get("deleted") or 0 for t in text_touches),
            "binary_touches": sum(1 for t in touches if _truthy(t.get("binary"))),
            "binary_files_not_counted": len({t["path"] for t in touches
                                              if _truthy(t.get("binary"))}),
        }
        totals["text_churn"] = totals["added"] + totals["deleted"]
    if metrics is None:
        metrics = {}
    history = {
        "schema": "F06-history-1",
        "repo": meta["repository"],
        "anchor": meta["git_anchor_sha"],
        "window": {"start": meta["window_start"], "end": meta["window_end"]},
        "history_rule": "history-1",
        "protocol": history_protocol,
        "protocol_digest": protocol_digest,
        "input_digest": sha256_hex(cj(["history-input", meta["repository"],
                                        meta["git_anchor_sha"],
                                        meta["window_start"], meta["window_end"]])),
        "completeness": completeness,
        "gaps": gaps,
        "totals": totals,
        "metrics": metrics,
        "git_version": "git version 2.55.0",
        "source": {"collection_run": meta["collection_run"],
                   "trace_run": meta["trace_run"],
                   "change_run": meta["change_run"]},
    }
    write_json(hist_dir / "history.json", history)
    write_csv(hist_dir / "commits.csv", HISTORY_COLUMNS["commits"], commits)
    write_csv(hist_dir / "touches.csv", HISTORY_COLUMNS["touches"], touches)
    write_csv(hist_dir / "months.csv", HISTORY_COLUMNS["months"], months)
    write_csv(hist_dir / "hotspots.csv", HISTORY_COLUMNS["hotspots"], hotspots)
    return history


def monthly_rows(window_start="2020-01-01", window_end="2020-04-01"):
    """生成窗口内自然月骨架（2020-01..2020-03）。"""
    return [
        dict(month="2020-01", partial_month=False, commits=0, paths=0,
             touches=0, added=0, deleted=0, binary_count=0, coverage="COMPLETE"),
        dict(month="2020-02", partial_month=False, commits=0, paths=0,
             touches=0, added=0, deleted=0, binary_count=0, coverage="COMPLETE"),
        dict(month="2020-03", partial_month=False, commits=0, paths=0,
             touches=0, added=0, deleted=0, binary_count=0, coverage="COMPLETE"),
    ]


def aggregate_months(commits, touches, base_months=None):
    months = base_months or monthly_rows()
    by_month = {m["month"]: m for m in months}
    for m in months:
        m.update(commits=0, paths=0, touches=0, added=0, deleted=0,
                 binary_count=0)
    paths_by_month = {}
    for c in commits:
        m = by_month.get(c["month"])
        if m is None:
            continue
        m["commits"] += 1
    for t in touches:
        c = next((x for x in commits if x["sha"] == t["sha"]), None)
        if c is None:
            continue
        m = by_month.get(c["month"])
        if m is None:
            continue
        m["touches"] += 1
        paths_by_month.setdefault(c["month"], set()).add(t["path"])
        if _truthy(t.get("binary")):
            m["binary_count"] += 1
        else:
            m["added"] = (m["added"] or 0) + (t.get("added") or 0)
            m["deleted"] = (m["deleted"] or 0) + (t.get("deleted") or 0)
    for m in months:
        m["paths"] = len(paths_by_month.get(m["month"], set()))
    return months


def aggregate_hotspots(touches):
    HOT = {}
    for t in touches:
        path = t["path"]
        row = HOT.setdefault(path, dict(path=path, category=t["category"],
                                        commit_count=0, text_churn=0,
                                        binary_count=0, last_commit_at="",
                                        _shas=set(), _binary=False))
        row["_shas"].add(t["sha"])
        if _truthy(t.get("binary")):
            row["binary_count"] += 1
            row["_binary"] = True
        else:
            row["text_churn"] = (row["text_churn"] or 0) + (t.get("added") or 0) + (t.get("deleted") or 0)
    out = []
    for row in HOT.values():
        row["commit_count"] = len(row.pop("_shas"))
        if row.pop("_binary") and row["text_churn"] == 0:
            row["text_churn"] = None
        row["last_commit_at"] = ""
        out.append(row)
    out.sort(key=lambda r: (-r["commit_count"],
                            (1, 0) if r["text_churn"] is None else (0, -r["text_churn"]),
                            r["path"]))
    return out


# ----------------------------------------------------------------------
# 夹具定义
# ----------------------------------------------------------------------
def make_alpha():
    versions = {"f03": "F03/1.4", "f04": "F04/1.1", "f05": "F05/1.2",
                "stats_method": "F05-stats-3", "file_category": "file-category-1"}
    meta = base_meta("normal", "fixture/alpha", "1" * 40, 1, 1, 1, versions,
                     {"tier": "DESCRIPTIVE_READY",
                      "main_statistics_allowed": False, "mode": "RESEARCH",
                      "legacy_replay": False})
    prs = [
        {"pr": 11, "issue": 101, "classification": "BUG_FIX", "source": "LABEL",
         "merge_strategy": "SQUASH", "landed_commit": h("c1"),
         "files": [
             {"path": "alpha/core.py", "change_type": "MODIFIED",
              "category": "PRODUCTION", "added": 2, "deleted": 1,
              "before_loc": 120, "after_loc": 121, "before_sloc": 90,
              "after_sloc": 91, "before_max_block_cc": 6,
              "before_max_function_cc": 6,
              "functions": [
                  {"name": "alpha.core.handle", "cls": "", "change_type": "MODIFIED",
                   "match_method": "P1", "before_cc": 6, "after_cc": 7,
                   "before_loc": 20, "after_loc": 21, "before_sloc": 15,
                   "after_sloc": 16, "slb": 10, "elb": 29, "sla": 10, "ela": 30,
                   "text_changed": True, "logic_changed": True},
                  {"name": "alpha.core.cleanup", "cls": "", "change_type": "UNCHANGED",
                   "match_method": "P1", "before_cc": 2, "after_cc": 2,
                   "before_loc": 8, "after_loc": 8, "before_sloc": 6,
                   "after_sloc": 6, "slb": 32, "elb": 39, "sla": 33, "ela": 40,
                   "text_changed": False, "logic_changed": False},
              ]},
             {"path": "tests/test_core.py", "change_type": "MODIFIED",
              "category": "TEST", "added": 4, "deleted": 0,
              "before_loc": 50, "after_loc": 54, "before_sloc": 40,
              "after_sloc": 44, "before_max_block_cc": 2, "before_max_function_cc": 2,
              "functions": [
                  {"name": "tests.test_core.test_handle", "cls": "",
                   "change_type": "MODIFIED", "match_method": "P1",
                   "before_cc": 2, "after_cc": 2, "before_loc": 9, "after_loc": 13,
                   "before_sloc": 8, "after_sloc": 12, "slb": 1, "elb": 9,
                   "sla": 1, "ela": 13, "text_changed": True, "logic_changed": True},
              ]},
         ]},
        {"pr": 12, "issue": 102, "classification": "BUG_FIX", "source": "LABEL",
         "merge_strategy": "SQUASH", "landed_commit": h("c2"),
         "files": [
             {"path": "alpha/util.py", "change_type": "MODIFIED",
              "category": "PRODUCTION", "added": 3, "deleted": 2,
              "before_loc": 80, "after_loc": 81, "before_sloc": 60,
              "after_sloc": 61, "before_max_block_cc": 4,
              "before_max_function_cc": 4,
              "functions": [
                  {"name": "alpha.util.split", "cls": "", "change_type": "MODIFIED",
                   "match_method": "P1", "before_cc": 4, "after_cc": 4,
                   "before_loc": 18, "after_loc": 19, "before_sloc": 14,
                   "after_sloc": 15, "slb": 5, "elb": 22, "sla": 5, "ela": 23,
                   "text_changed": True, "logic_changed": True},
                  {"name": "alpha.util.extra", "cls": "", "change_type": "ADDED",
                   "match_method": "UNMATCHED", "before_cc": None, "after_cc": 2,
                   "before_loc": None, "after_loc": 7, "before_sloc": None,
                   "after_sloc": 5, "slb": None, "elb": None, "sla": 25,
                   "ela": 31},
              ]},
             {"path": "alpha/new_mod.py", "change_type": "ADDED",
              "category": "PRODUCTION", "added": 12, "deleted": 0,
              "before_loc": None, "after_loc": 12, "before_sloc": None,
              "after_sloc": 9, "before_max_block_cc": None,
              "before_max_function_cc": None,
              "functions": [
                  {"name": "alpha.new_mod.build", "cls": "", "change_type": "ADDED",
                   "match_method": "UNMATCHED", "before_cc": None, "after_cc": 3,
                   "before_loc": None, "after_loc": 12, "before_sloc": None,
                   "after_sloc": 9, "slb": None, "elb": None, "sla": 1,
                   "ela": 12},
              ]},
             {"path": "README.md", "change_type": "MODIFIED",
              "category": "DOCUMENTATION", "added": 2, "deleted": 0,
              "before_loc": None, "after_loc": None, "before_sloc": None,
              "after_sloc": None, "before_max_block_cc": None,
              "before_max_function_cc": None, "analysis_status": "SKIPPED_NON_PYTHON",
              "failure_reason": "非 Python 文件，保留 diff 统计（LOC 增删）跳过 AST",
              "functions": []},
         ]},
        {"pr": 13, "issue": 103, "classification": "FEATURE", "source": "LABEL",
         "merge_strategy": "SQUASH", "landed_commit": h("c3"),
         "files": [
             {"path": "alpha/feature.py", "change_type": "MODIFIED",
              "category": "PRODUCTION", "added": 5, "deleted": 4,
              "before_loc": 40, "after_loc": 41, "before_sloc": 30,
              "after_sloc": 31, "before_max_block_cc": 5,
              "before_max_function_cc": 5,
              "functions": [
                  {"name": "alpha.feature.plan", "cls": "", "change_type": "MODIFIED",
                   "match_method": "P1", "before_cc": 5, "after_cc": 4,
                   "before_loc": 15, "after_loc": 14, "before_sloc": 12,
                   "after_sloc": 11, "slb": 3, "elb": 17, "sla": 3, "ela": 16,
                   "text_changed": True, "logic_changed": True},
                  {"name": "alpha.feature.render", "cls": "", "change_type": "MODIFIED",
                   "match_method": "P2", "before_cc": 3, "after_cc": 5,
                   "before_loc": 12, "after_loc": 14, "before_sloc": 9,
                   "after_sloc": 11, "slb": 19, "elb": 30, "sla": 44, "ela": 57,
                   "text_changed": True, "logic_changed": True},
                  {"name": "alpha.feature.legacy", "cls": "", "change_type": "UNMATCHED",
                   "match_method": "UNMATCHED", "before_cc": None, "after_cc": 1,
                   "before_loc": None, "after_loc": 4, "before_sloc": None,
                   "after_sloc": 2, "slb": None, "elb": None, "sla": 59,
                   "ela": 62, "unmatched_reason": "AMBIGUOUS_NAME"},
              ]},
             {"path": "tests/test_feature.py", "change_type": "MODIFIED",
              "category": "TEST", "added": 6, "deleted": 1,
              "before_loc": 30, "after_loc": 35, "before_sloc": 24,
              "after_sloc": 28, "before_max_block_cc": 2, "before_max_function_cc": 2,
              "functions": [
                  {"name": "tests.test_feature.test_plan", "cls": "",
                   "change_type": "MODIFIED", "match_method": "P1",
                   "before_cc": 2, "after_cc": 2, "before_loc": 8, "after_loc": 9,
                   "before_sloc": 7, "after_sloc": 8, "slb": 1, "elb": 8,
                   "sla": 1, "ela": 9, "text_changed": True, "logic_changed": True},
              ]},
             {"path": "setup.cfg", "change_type": "NON_PYTHON",
              "category": "CONFIGURATION", "added": 1, "deleted": 0,
              "before_loc": None, "after_loc": None, "before_sloc": None,
              "after_sloc": None, "before_max_block_cc": None,
              "before_max_function_cc": None, "analysis_status": "SKIPPED_NON_PYTHON",
              "failure_reason": "非 Python 文件，保留 diff 统计（LOC 增删）跳过 AST",
              "functions": []},
         ]},
    ]
    extra_edges = [
        dict(issue=104, pr=14, grade="B", classification="BUG_FIX", revoked="no",
             evidence_types="BODY_REFERENCE,CLOSED_BY_PR_REF", evidence_count=2,
             reason="正文引用（关闭关键词）；GraphQL 关闭关联无事件时间，最高 B；落地范围未确认",
             conflict_reason=""),
        dict(issue=105, pr=15, grade="C", classification="UNCLASSIFIED", revoked="no",
             evidence_types="BODY_REFERENCE", evidence_count=1,
             reason="正文引用；等级 C：仅有普通引用/交叉引用，不推断修复",
             conflict_reason=""),
        dict(issue=106, pr=16, grade="CONFLICT", classification="MIXED", revoked="yes",
             evidence_types="BODY_REFERENCE,LABEL", evidence_count=2,
             reason="证据冲突：正文引用关闭 PR 与标签分类不一致",
             conflict_reason="关闭引用与标签分类冲突（已撤销）"),
    ]
    extra_landings = [
        dict(pr=14, base_sha=h("base-14"), head_sha=h("head-14"),
             merge_strategy="SQUASH", verification_method="SQUASH_SINGLE_PARENT_PR_MESSAGE",
             scope_status="UNVERIFIED", landed_commits="", error_reason="PR 未通过合并核验"),
        dict(pr=15, base_sha=h("base-15"), head_sha=h("head-15"),
             merge_strategy="UNKNOWN", verification_method="",
             scope_status="REJECTED", landed_commits="", error_reason="PR 未合并"),
    ]
    extra_exclusions = [
        dict(category="grade", key="issue#104-pr#14", reason="等级 B 非 A 级直接关联"),
        dict(category="classification", key="issue#104-pr#14",
             reason="分类来源 KEYWORD_FALLBACK，不进主分组"),
        dict(category="grade", key="issue#105-pr#15", reason="等级 C 非 A 级直接关联"),
        dict(category="landing_status", key="issue#105-pr#15", reason="落地状态 REJECTED"),
        dict(category="grade", key="issue#106-pr#16", reason="证据冲突 CONFLICT"),
        dict(category="mixed", key="issue#106-pr#16", reason="混合分类 MIXED，需人工复核"),
    ]
    (ROOT / "normal").mkdir(parents=True, exist_ok=True)
    write_json(ROOT / "normal" / "snapshot.json", meta)
    build_trace_changes_research(ROOT / "normal", meta, prs, extra_edges,
                                 extra_landings, extra_exclusions)

    # history（alpha）
    commits = [
        dict(sha=h("c1"), first_parent=h("c0"), committed_at_utc="2020-01-10T09:00:00Z",
             month="2020-01", is_merge="no", strict_bug="yes"),
        dict(sha=h("c2"), first_parent=h("c1"), committed_at_utc="2020-01-20T10:30:00Z",
             month="2020-01", is_merge="yes", strict_bug="yes"),
        dict(sha=h("c3"), first_parent=h("c2"), committed_at_utc="2020-03-05T08:15:00Z",
             month="2020-03", is_merge="no", strict_bug="no"),
        dict(sha=h("c4"), first_parent=h("c3"), committed_at_utc="2020-03-18T14:45:00Z",
             month="2020-03", is_merge="no", strict_bug="no"),
    ]
    touches = [
        dict(sha=h("c1"), path="alpha/core.py", old_path="", status="A",
             category="PRODUCTION", binary="no", added=2, deleted=0),
        dict(sha=h("c2"), path="alpha/core.py", old_path="", status="M",
             category="PRODUCTION", binary="no", added=4, deleted=1),
        dict(sha=h("c2"), path="tests/test_core.py", old_path="", status="A",
             category="TEST", binary="no", added=4, deleted=0),
        dict(sha=h("c3"), path="alpha/core.py", old_path="", status="M",
             category="PRODUCTION", binary="no", added=2, deleted=1),
        dict(sha=h("c3"), path="alpha/util.py", old_path="alpha/util_old.py",
             status="R", category="PRODUCTION", binary="no", added=0, deleted=0),
        dict(sha=h("c4"), path="README.md", old_path="", status="A",
             category="DOCUMENTATION", binary="no", added=3, deleted=0),
        dict(sha=h("c4"), path="assets/logo.png", old_path="", status="A",
             category="OTHER", binary="yes", added=None, deleted=None),
    ]
    months = aggregate_months(commits, touches)
    hotspots = aggregate_hotspots(touches)
    last = {"alpha/core.py": "2020-03-05T08:15:00Z",
            "tests/test_core.py": "2020-01-20T10:30:00Z",
            "alpha/util.py": "2020-03-05T08:15:00Z",
            "README.md": "2020-03-18T14:45:00Z",
            "assets/logo.png": "2020-03-18T14:45:00Z"}
    for row in hotspots:
        row["last_commit_at"] = last[row["path"]]
    totals = {
        "commits": 4, "merges": 1, "months": 3, "paths": 5, "touches": 7,
        "added": 15, "deleted": 2, "text_churn": 17,
        "binary_touches": 1, "binary_files_not_counted": 1,
    }
    metrics = {"bugs_per_100_landings": {
        "value": 50.0, "numerator": 2, "denominator": 4,
        "unit": "per_100_landings", "available": True, "reason": "OK",
        "scope": "all_first_parent_commits",
        "strict_bug_prs": [11, 12],
        "note": "100 × 严格标签 BUG_FIX 合格 PR 已核验落地 SHA 与窗口第一父集合交集去重数 / 窗口第一父提交去重数；不受生产文件过滤。",
    }}
    write_history(ROOT / "normal", meta, commits, touches, months, hotspots,
                  totals=totals, metrics=metrics)


def make_beta():
    versions = {"f03": "F03/1.4", "f04": "F04/1.1", "f05": "F05/1.2",
                "stats_method": "F05-stats-3", "file_category": "file-category-1"}
    meta = base_meta("normal-peer", "fixture/beta", "2" * 40, 2, 2, 2, versions,
                     {"tier": "DESCRIPTIVE_READY",
                      "main_statistics_allowed": False, "mode": "RESEARCH",
                      "legacy_replay": False})
    prs = [
        {"pr": 21, "issue": 201, "classification": "BUG_FIX", "source": "LABEL",
         "merge_strategy": "SQUASH", "landed_commit": h("d1"),
         "files": [
             {"path": "beta/api.py", "change_type": "MODIFIED",
              "category": "PRODUCTION", "added": 4, "deleted": 2,
              "before_loc": 200, "after_loc": 202, "before_sloc": 150,
              "after_sloc": 152, "before_max_block_cc": 8,
              "before_max_function_cc": 8,
              "functions": [
                  {"name": "beta.api.fetch", "cls": "", "change_type": "MODIFIED",
                   "match_method": "P1", "before_cc": 8, "after_cc": 7,
                   "before_loc": 30, "after_loc": 29, "before_sloc": 22,
                   "after_sloc": 21, "slb": 10, "elb": 40, "sla": 10, "ela": 39,
                   "text_changed": True, "logic_changed": True},
                  {"name": "beta.api.decode", "cls": "", "change_type": "UNCHANGED",
                   "match_method": "P1", "before_cc": 3, "after_cc": 3,
                   "before_loc": 12, "after_loc": 12, "before_sloc": 9,
                   "after_sloc": 9, "slb": 42, "elb": 54, "sla": 41, "ela": 53,
                   "text_changed": False, "logic_changed": False},
              ]},
             {"path": "tests/test_api.py", "change_type": "MODIFIED",
              "category": "TEST", "added": 3, "deleted": 0,
              "before_loc": 40, "after_loc": 43, "before_sloc": 32,
              "after_sloc": 35, "before_max_block_cc": 2, "before_max_function_cc": 2,
              "functions": [
                  {"name": "tests.test_api.test_fetch", "cls": "",
                   "change_type": "MODIFIED", "match_method": "P1",
                   "before_cc": 2, "after_cc": 2, "before_loc": 10,
                   "after_loc": 13, "before_sloc": 9, "after_sloc": 12,
                   "slb": 1, "elb": 10, "sla": 1, "ela": 13,
                   "text_changed": True, "logic_changed": True},
              ]},
         ]},
        {"pr": 22, "issue": 202, "classification": "FEATURE", "source": "LABEL",
         "merge_strategy": "SQUASH", "landed_commit": h("d2"),
         "files": [
             {"path": "beta/cache.py", "change_type": "MODIFIED",
              "category": "PRODUCTION", "added": 8, "deleted": 1,
              "before_loc": 60, "after_loc": 67, "before_sloc": 45,
              "after_sloc": 51, "before_max_block_cc": 4,
              "before_max_function_cc": 4,
              "functions": [
                  {"name": "beta.cache.get", "cls": "", "change_type": "MODIFIED",
                   "match_method": "P1", "before_cc": 4, "after_cc": 5,
                   "before_loc": 14, "after_loc": 18, "before_sloc": 11,
                   "after_sloc": 14, "slb": 5, "elb": 18, "sla": 5, "ela": 22,
                   "text_changed": True, "logic_changed": True},
              ]},
             {"path": "README.md", "change_type": "MODIFIED",
              "category": "DOCUMENTATION", "added": 1, "deleted": 0,
              "before_loc": None, "after_loc": None, "before_sloc": None,
              "after_sloc": None, "before_max_block_cc": None,
              "before_max_function_cc": None, "analysis_status": "SKIPPED_NON_PYTHON",
              "failure_reason": "非 Python 文件，保留 diff 统计（LOC 增删）跳过 AST",
              "functions": []},
         ]},
    ]
    base = ROOT / "normal-peer"
    base.mkdir(parents=True, exist_ok=True)
    write_json(base / "snapshot.json", meta)
    build_trace_changes_research(base, meta, prs)
    commits = [
        dict(sha=h("d1"), first_parent=h("d0"), committed_at_utc="2020-01-15T12:00:00Z",
             month="2020-01", is_merge="no", strict_bug="yes"),
        dict(sha=h("d2"), first_parent=h("d1"), committed_at_utc="2020-02-20T16:00:00Z",
             month="2020-02", is_merge="no", strict_bug="no"),
    ]
    touches = [
        dict(sha=h("d1"), path="beta/api.py", old_path="", status="M",
             category="PRODUCTION", binary="no", added=4, deleted=2),
        dict(sha=h("d1"), path="tests/test_api.py", old_path="", status="M",
             category="TEST", binary="no", added=3, deleted=0),
        dict(sha=h("d2"), path="beta/cache.py", old_path="", status="M",
             category="PRODUCTION", binary="no", added=8, deleted=1),
        dict(sha=h("d2"), path="README.md", old_path="", status="M",
             category="DOCUMENTATION", binary="no", added=1, deleted=0),
    ]
    months = aggregate_months(commits, touches)
    hotspots = aggregate_hotspots(touches)
    for row in hotspots:
        row["last_commit_at"] = ("2020-01-15T12:00:00Z"
                                 if row["path"].startswith(("beta/api", "tests"))
                                 else "2020-02-20T16:00:00Z")
    totals = {
        "commits": 2, "merges": 0, "months": 3, "paths": 4, "touches": 4,
        "added": 16, "deleted": 3, "text_churn": 19,
        "binary_touches": 0, "binary_files_not_counted": 0,
    }
    metrics = {"bugs_per_100_landings": {
        "value": 50.0, "numerator": 1, "denominator": 2,
        "unit": "per_100_landings", "available": True, "reason": "OK",
        "scope": "all_first_parent_commits", "strict_bug_prs": [21],
        "note": "100 × 严格标签 BUG_FIX 合格 PR 已核验落地 SHA 与窗口第一父集合交集去重数 / 窗口第一父提交去重数；不受生产文件过滤。",
    }}
    write_history(base, meta, commits, touches, months, hotspots,
                  totals=totals, metrics=metrics)


def make_empty():
    versions = {"f03": "F03/1.4", "f04": "F04/1.1", "f05": "F05/1.2",
                "stats_method": "F05-stats-3", "file_category": "file-category-1"}
    meta = base_meta("empty", "fixture/empty", "3" * 40, 3, 3, 3, versions,
                     {"tier": None, "main_statistics_allowed": False,
                      "mode": "RESEARCH", "legacy_replay": False})
    base = ROOT / "empty"
    base.mkdir(parents=True, exist_ok=True)
    write_json(base / "snapshot.json", meta)
    trace_dir = base / "trace"
    write_csv(trace_dir / "edges.csv", EDGE_COLUMNS, [])
    write_csv(trace_dir / "landings.csv", LANDING_COLUMNS, [])
    write_csv(trace_dir / "exclusions.csv", EXCLUSION_COLUMNS, [])
    trace_summary = {
        "schema": "F03-summary-1", "collection_run": 3,
        "repository": "fixture/empty", "trace_run": 3,
        "rule_version": "F03/1.4", "mode": "RESEARCH",
        "manifest_sha256": sha256_hex(cj(["f02-manifest", "fixture/empty"])),
        "evidence_manifest_sha256": sha256_hex(cj(["f02-evidence", "fixture/empty"])),
        "git_anchor_sha": "3" * 40,
        "counts": {"edges": 0, "grade_a": 0, "grade_b": 0, "grade_c": 0,
                   "grade_conflict": 0, "grade_unknown": 0, "landings": 0,
                   "landings_confirmed": 0, "f04_input": 0, "exclusions": 0,
                   "gaps": 0},
        "gaps": {"out_of_window_prs": [], "targetless_events": [],
                 "missing_closing_events": [], "cross_repo_references": [],
                 "missing_referenced_objects": [], "unowned_references": [],
                 "fork_deleted_prs": []},
        "rq1": {"sample_set": "STRICT_LABEL", "denominator": 0,
                "numerator": 0, "coverage_reported": False, "coverage": None,
                "keyword_fallback": {"denominator": 0, "numerator": 0,
                                     "coverage_reported": False,
                                     "coverage": None},
                "manual_review_count": 0},
        "evidence_audit": {"observed_issue_closures": 0,
                           "closures_with_commit_id": 0,
                           "issues_with_closing_event_link": 0,
                           "b_with_confirmed_landing": 0},
        "f04_input": [],
        "audit": {"reviewer": "", "bug_sample": [], "feature_sample": [],
                  "sample_count": 0, "correct_count": None, "notes": ""},
    }
    write_json(trace_dir / "summary.json", trace_summary)
    months = monthly_rows()
    totals = {"commits": 0, "merges": 0, "months": 3, "paths": 0, "touches": 0,
              "added": 0, "deleted": 0, "text_churn": 0,
              "binary_touches": 0, "binary_files_not_counted": 0}
    metrics = {"bugs_per_100_landings": {
        "value": None, "numerator": None, "denominator": 0,
        "unit": "per_100_landings", "available": False,
        "reason": "F05_UNAVAILABLE",
        "note": "缺少 F05 研究结果，无法确定严格标签 Bug 合格 PR 落地集合；分母 0 且分子范围不明，记为 null。",
    }}
    write_history(base, meta, [], [], months, [], totals=totals, metrics=metrics)


def make_partial():
    versions = {"f03": "F03/1.4", "f04": "F04/1.1", "f05": "F05/1.2",
                "stats_method": "F05-stats-3", "file_category": "file-category-1"}
    meta = base_meta("partial", "fixture/partial", "4" * 40, 4, 4, 4, versions,
                     {"tier": None, "main_statistics_allowed": False,
                      "mode": "RESEARCH", "legacy_replay": False})
    base = ROOT / "partial"
    base.mkdir(parents=True, exist_ok=True)
    write_json(base / "snapshot.json", meta)
    prs = [
        {"pr": 31, "issue": 301, "classification": "BUG_FIX", "source": "LABEL",
         "merge_strategy": "SQUASH", "landed_commit": h("e1"),
         "files": [
             {"path": "partial/mod.py", "change_type": "MODIFIED",
              "category": "PRODUCTION", "added": 3, "deleted": 1,
              "before_loc": 70, "after_loc": 72, "before_sloc": 52,
              "after_sloc": 54, "before_max_block_cc": 5,
              "before_max_function_cc": 5,
              "functions": [
                  {"name": "partial.mod.run", "cls": "", "change_type": "MODIFIED",
                   "match_method": "P1", "before_cc": 5, "after_cc": 6,
                   "before_loc": 16, "after_loc": 18, "before_sloc": 12,
                   "after_sloc": 14, "slb": 4, "elb": 19, "sla": 4, "ela": 21,
                   "text_changed": True, "logic_changed": True},
              ]},
             {"path": "tests/test_mod.py", "change_type": "MODIFIED",
              "category": "TEST", "added": 2, "deleted": 0,
              "before_loc": 20, "after_loc": 22, "before_sloc": 16,
              "after_sloc": 18, "before_max_block_cc": 2, "before_max_function_cc": 2,
              "functions": []},
         ]},
    ]
    build_trace_changes_research(base, meta, prs, include_research=False)
    commits = [
        dict(sha=h("e1"), first_parent=h("e0"), committed_at_utc="2020-02-11T09:00:00Z",
             month="2020-02", is_merge="no", strict_bug="no"),
    ]
    months = monthly_rows()
    for m in months:
        m.update(commits=0, paths=0, touches=0, added=None, deleted=None,
                 binary_count=0, coverage="INCOMPLETE")
    months[1].update(commits=1)
    completeness = {
        "commits_completed": True, "diffs_completed": False,
        "missing_objects": [h("missing-parent")],
        "affected_metrics": ["touches", "months.added", "months.deleted",
                             "hotspots", "bugs_per_100_landings"],
        "reasons": ["git diff-tree 失败：缺少父对象（浅克隆或对象缺失），"
                    "受影响指标不可比较；提交遍历已完成"],
    }
    gaps = [{"code": "MISSING_OBJECT", "sha": h("missing-parent"),
             "affected_metrics": ["touches", "hotspots"],
             "reason": "差分明细缺失，未用 0 代替"}]
    totals = {"commits": 1, "merges": 0, "months": 3, "paths": None,
              "touches": None, "added": None, "deleted": None,
              "text_churn": None, "binary_touches": None,
              "binary_files_not_counted": None}
    metrics = {"bugs_per_100_landings": {
        "value": None, "numerator": None, "denominator": None,
        "unit": "per_100_landings", "available": False,
        "reason": "HISTORY_INCOMPLETE",
        "note": "差分明细不完整且缺少 F05，指标不可用，不记为 0。",
    }}
    write_history(base, meta, commits, [], months, [], completeness=completeness,
                  gaps=gaps, totals=totals, metrics=metrics)


def make_gamma():
    versions = {"f03": "F03/1.4", "f04": "F04/1.1", "f05": "F05/1.1",
                "stats_method": "F05-stats-2", "file_category": "file-category-1"}
    meta = base_meta("gamma", "fixture/gamma", "5" * 40, 5, 5, 5, versions,
                     {"tier": "ENGINEERING_VALID",
                      "main_statistics_allowed": False, "mode": "RESEARCH",
                      "legacy_replay": True},
                     window=("2020-02-01T00:00:00Z", "2020-05-01T00:00:00Z"))
    prs = [
        {"pr": 41, "issue": 401, "classification": "FEATURE", "source": "LABEL",
         "merge_strategy": "SQUASH", "landed_commit": h("g1"),
         "files": [
             {"path": "gamma/stream.py", "change_type": "MODIFIED",
              "category": "PRODUCTION", "added": 6, "deleted": 3,
              "before_loc": 90, "after_loc": 93, "before_sloc": 66,
              "after_sloc": 69, "before_max_block_cc": 3,
              "before_max_function_cc": 3,
              "functions": [
                  {"name": "gamma.stream.read", "cls": "", "change_type": "MODIFIED",
                   "match_method": "P1", "before_cc": 3, "after_cc": 4,
                   "before_loc": 20, "after_loc": 22, "before_sloc": 15,
                   "after_sloc": 17, "slb": 8, "elb": 27, "sla": 8, "ela": 29,
                   "text_changed": True, "logic_changed": True},
              ]},
         ]},
    ]
    base = ROOT / "gamma"
    base.mkdir(parents=True, exist_ok=True)
    write_json(base / "snapshot.json", meta)
    build_trace_changes_research(base, meta, prs, qualification_tier="ENGINEERING_VALID",
                                 legacy_replay=True, f05_rule_override="F05/1.1")
    commits = [
        dict(sha=h("g1"), first_parent=h("g0"), committed_at_utc="2020-02-14T10:00:00Z",
             month="2020-02", is_merge="no", strict_bug="no"),
        dict(sha=h("g2"), first_parent=h("g1"), committed_at_utc="2020-04-02T10:00:00Z",
             month="2020-04", is_merge="no", strict_bug="no"),
    ]
    touches = [
        dict(sha=h("g1"), path="gamma/stream.py", old_path="", status="M",
             category="PRODUCTION", binary="no", added=6, deleted=3),
        dict(sha=h("g2"), path="gamma/stream.py", old_path="", status="M",
             category="PRODUCTION", binary="no", added=1, deleted=1),
    ]
    months = [
        dict(month="2020-02", partial_month=False, commits=0, paths=0,
             touches=0, added=0, deleted=0, binary_count=0, coverage="COMPLETE"),
        dict(month="2020-03", partial_month=False, commits=0, paths=0,
             touches=0, added=0, deleted=0, binary_count=0, coverage="COMPLETE"),
        dict(month="2020-04", partial_month=False, commits=0, paths=0,
             touches=0, added=0, deleted=0, binary_count=0, coverage="COMPLETE"),
    ]
    months = aggregate_months(commits, touches, months)
    hotspots = aggregate_hotspots(touches)
    for row in hotspots:
        row["last_commit_at"] = "2020-04-02T10:00:00Z"
    totals = {"commits": 2, "merges": 0, "months": 3, "paths": 1, "touches": 2,
              "added": 7, "deleted": 4, "text_churn": 11,
              "binary_touches": 0, "binary_files_not_counted": 0}
    metrics = {"bugs_per_100_landings": {
        "value": 0.0, "numerator": 0, "denominator": 2,
        "unit": "per_100_landings", "available": True, "reason": "OK",
        "scope": "all_first_parent_commits", "strict_bug_prs": [],
        "note": "旧版本回放：仅工程校验与历史展示，不参与主统计。",
    }}
    write_history(base, meta, commits, touches, months, hotspots,
                  totals=totals, metrics=metrics)


def main():
    for name in ("normal", "normal-peer", "empty", "partial", "gamma"):
        target = ROOT / name
        if target.exists():
            shutil.rmtree(target)
    make_alpha()
    make_beta()
    make_empty()
    make_partial()
    make_gamma()
    print("fixtures rebuilt:", ", ".join(
        sorted(p.name for p in ROOT.iterdir() if p.is_dir())))


if __name__ == "__main__":
    main()