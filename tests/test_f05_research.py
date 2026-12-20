"""F05.1 研究数据集与统计分析：合成数据 + DB 准入测试（docs/F05.1-method-revision.md）。

覆盖（对照审查报告 P0 与 REV-01~08）：
- B1：严格标签 / 关键词回退 / 人工复核三集合分离；分类来源
  （LABEL / KEYWORD_FALLBACK / MIXED / UNCLASSIFIED / MANUAL_REVIEW）；
  可信度 / 业务分类 / 研究资格三概念分离；
- B2：四级资格 ENGINEERING_VALID → DESCRIPTIVE_READY → INFERENCE_READY →
  PRIMARY_ANALYSIS_APPROVED；版本与盲审准入；main_statistics_allowed；
  旧版本仅回放、诊断模式不进主统计；
- B3：RQ1 Issue 单位双口径；RQ2 生产文件/PR 单位（old_path/file_category/
  before_max_block_cc、缺失原因单列）；RQ3 PR 单位（纯测试/配置/文档 PR 排除，
  非零值不混入）；F05-input-2 契约；
- B4：PR 主单位；配对按 Bug/Feature 分层；paired_cc/paired_loc 解耦（REV-07）；
  门禁一致性（REV-06）；PR 聚类自助；探索性合并检验标注；粒度计数（REV-08）；
  导出字节确定性。
"""
import csv
import json
from datetime import datetime, timezone
from io import StringIO
from pathlib import Path
from types import SimpleNamespace

import pytest
from django.core.management import call_command
from django.core.management.base import CommandError

from analysis.models import (
    ChangeAnalysisRun, ChangeSet, CollectionCoverage, CollectionRun,
    FileChange, FunctionChange, IssuePREdge, IssueSnapshot,
    PullRequestSnapshot, Repository, TraceRun,
)
from core import research_input, research_metrics, research_quality, research_report
from core.research_dataset import (
    GROUP_BUG, GROUP_FEATURE, CAT_PRODUCTION, CAT_TEST, CAT_DOCUMENTATION,
    CAT_CONFIGURATION, build,
)
from core.research_input import (
    ChangesetRow, FileRow, FunctionRow, ResearchInput, ResearchInputError,
    SOURCE_LABEL, SOURCE_KEYWORD_FALLBACK, SOURCE_MIXED,
    SOURCE_UNCLASSIFIED, SOURCE_MANUAL_REVIEW,
    SET_STRICT_LABEL, SET_KEYWORD_FALLBACK, SET_MANUAL_REVIEW,
)
from core.research_metrics import METRICS, compute
from core.research_qualification import (
    ENGINEERING_VALID, DESCRIPTIVE_READY, INFERENCE_READY,
    PRIMARY_ANALYSIS_APPROVED, evaluate,
)
from core.research_statistics import (
    METHOD_VERSION, PRIMARY_MIN_N_PER_GROUP, bootstrap_median_diff,
    cluster_bootstrap_pr, compare_groups, describe, mann_whitney_u,
    paired_gate, quartiles, wilcoxon_signed_rank,
)
from core.collector import _protocol_hash
from core.github_client import REST_API_VERSION

NOW = datetime(2026, 12, 1, tzinfo=timezone.utc)


# ----------------------------------------------------------------------
# 合成输入夹具
# ----------------------------------------------------------------------
def _issue(number, classification, source, has_a_edge=False, reason=""):
    return dict(number=number, classification=classification, source=source,
                has_a_edge=has_a_edge, basis=[], reason=reason)


def make_coverage(issues) -> dict:
    strict = [i for i in issues if i["source"] == SOURCE_LABEL]
    keyword = [i for i in issues if i["source"] == SOURCE_KEYWORD_FALLBACK]
    manual = [i for i in issues if i["source"] not in
              (SOURCE_LABEL, SOURCE_KEYWORD_FALLBACK)]

    def block(rows):
        denom = len(rows)
        num = sum(1 for r in rows if r["has_a_edge"])
        by_group = {}
        for group in (GROUP_BUG, GROUP_FEATURE):
            grow = [r for r in rows if r["classification"] == group]
            gnum = sum(1 for r in grow if r["has_a_edge"])
            by_group[group] = dict(
                denominator=len(grow), numerator=gnum,
                coverage=round(gnum / len(grow), 4) if grow else None)
        return dict(denominator=denom, numerator=num,
                    coverage=round(num / denom, 4) if denom else None,
                    coverage_reported=denom > 0, by_group=by_group, issues=rows)

    return dict(
        time_semantics="标签为采集快照标签；不重建历史窗口标签状态",
        strict_label=block(strict), keyword_fallback=block(keyword),
        manual_review=dict(count=len(manual), issues=manual))


def make_input(changesets=(), files=(), functions=(), *, coverage=None,
               repository="acme/widget", f03="F03/1.4", f04="F04/1.1",
               audit_status="PENDING", audit_sample_count=None,
               audit_correct_count=None) -> ResearchInput:
    return ResearchInput(
        trace_run=1, collection_run=1, change_run=1, repository=repository,
        f03_rule_version=f03, f04_rule_version=f04,
        f04_input_digest="f" * 64, git_anchor_sha="a" * 40,
        tool_versions={"python": "3.13", "radon": "6.0"},
        audit=dict(audit_status=audit_status, audit_reviewer="",
                    audit_sample_count=audit_sample_count,
                    audit_correct_count=audit_correct_count, audit_notes=""),
        coverage=coverage if coverage is not None else make_coverage([]),
        changesets=tuple(changesets), files=tuple(files),
        functions=tuple(functions))


def cs(pr, issues=(), classification=GROUP_BUG, source=SOURCE_LABEL, *,
       churn=100, changed_files=2, changed_functions=3, error_reason="",
       production_files=1, production_churn=None,
       production_changed_functions=None,
       test_files=0, test_churn=0, test_changed_functions=0,
       other_files=0, other_churn=0, total_files=1, total_churn=None) -> ChangesetRow:
    if production_churn is None:
        production_churn = churn
    if production_changed_functions is None:
        production_changed_functions = changed_functions
    if total_churn is None:
        total_churn = churn
    return ChangesetRow(
        pr=pr, issues=tuple(issues), classification=classification,
        classification_source=source, merge_strategy="SQUASH",
        changed_files=changed_files, added_lines=churn // 2,
        deleted_lines=churn - churn // 2, churn=churn,
        changed_functions=changed_functions, added_functions=0,
        deleted_functions=0, matched_functions=1,
        total_files=total_files, total_churn=total_churn,
        production_files=production_files, production_added_lines=churn // 2,
        production_deleted_lines=churn - churn // 2,
        production_churn=production_churn,
        production_changed_functions=production_changed_functions,
        test_files=test_files, test_churn=test_churn,
        test_changed_functions=test_changed_functions,
        other_files=other_files, other_churn=other_churn,
        issue_sources={str(i): source for i in issues},
        error_reason=error_reason)


def fr(pr, path, category=CAT_PRODUCTION, change_type="MODIFIED",
       status="OK", *, old_path="", before_loc=100, after_loc=120,
       before_sloc=80, after_sloc=95, before_max_block_cc=10,
       before_max_function_cc=8, added_lines=30, deleted_lines=10) -> FileRow:
    return FileRow(
        pr=pr, path=path, old_path=old_path, file_category=category,
        change_type=change_type, analysis_status=status,
        added_lines=added_lines, deleted_lines=deleted_lines,
        before_loc=before_loc, after_loc=after_loc,
        before_sloc=before_sloc, after_sloc=after_sloc,
        before_max_block_cc=before_max_block_cc,
        before_max_function_cc=before_max_function_cc)


def fn(pr, path, name, category=CAT_PRODUCTION, change_type="MODIFIED", *,
       before_cc=10, after_cc=12, before_loc=20, after_loc=25,
       before_sloc=15, after_sloc=18, match_method="P1",
       text_changed=True, logic_changed=True) -> FunctionRow:
    return FunctionRow(
        pr=pr, path=path, file_category=category, qualified_name=name,
        change_type=change_type, match_method=match_method,
        before_cc=before_cc, after_cc=after_cc,
        before_loc=before_loc, after_loc=after_loc,
        before_sloc=before_sloc, after_sloc=after_sloc,
        text_changed=text_changed, logic_changed=logic_changed,
        unmatched_reason="")


def build_all(inp):
    ds = build(inp)
    m = compute(ds)
    q = research_quality.assess(inp, ds, m)
    s = research_report.build_summary(inp, ds, m, q)
    return dict(inp=inp, ds=ds, metrics=m, quality=q, summary=s)


def _reasons(ds):
    return [(e["unit"], e["key"], e["reason"]) for e in ds.exclusions]


def _flags(quality):
    return [f["code"] for f in quality["flags"]]


# ----------------------------------------------------------------------
# 1. B1：RQ1 三集合分离与分类来源
# ----------------------------------------------------------------------
def test_rq1_strict_label_vs_keyword_fallback_split():
    # 19 个标签命中 Bug，其中 5 条有 A 级边；7 个关键词回退 Bug，2 条有 A 级边
    issues = [_issue(i, GROUP_BUG, SOURCE_LABEL, has_a_edge=(i <= 5))
              for i in range(1, 20)]
    issues += [_issue(i, GROUP_BUG, SOURCE_KEYWORD_FALLBACK,
                      has_a_edge=(i in (20, 21))) for i in range(20, 27)]
    issues += [_issue(30, GROUP_FEATURE, SOURCE_LABEL, has_a_edge=True),
               _issue(31, "MIXED", SOURCE_MIXED),
               _issue(32, "OTHER", SOURCE_MANUAL_REVIEW, reason="negation")]
    inp = make_input(coverage=make_coverage(issues))
    out = build_all(inp)
    rq1 = out["summary"]["rq1"]
    strict = rq1["strict_label"]
    assert strict["denominator"] == 20  # 19 Bug + 1 Feature 标签命中
    assert strict["numerator"] == 6
    assert strict["coverage"] == round(6 / 20, 4)
    bug_strict = strict["by_group"][GROUP_BUG]
    assert bug_strict["denominator"] == 19 and bug_strict["numerator"] == 5
    assert bug_strict["coverage"] == 0.2632  # 5/19 复算
    kw = rq1["keyword_fallback"]
    assert kw["denominator"] == 7 and kw["numerator"] == 2
    assert kw["by_group"][GROUP_BUG]["coverage"] == round(2 / 7, 4)
    assert rq1["manual_review"]["count"] == 2
    # 时间语义明确：快照标签口径
    assert "快照" in rq1["time_semantics"]


def test_keyword_fallback_pr_excluded_from_main_group():
    # 关键词回退分类的 PR（对应 #768/#792/#822/#824/#850/#862/#879 类）
    # 不得进入主分组样本，单列敏感性分析并保留事实。
    issues = [_issue(1, GROUP_BUG, SOURCE_LABEL),
              _issue(2, GROUP_BUG, SOURCE_KEYWORD_FALLBACK),
              _issue(3, GROUP_FEATURE, SOURCE_MIXED),
              _issue(4, "UNCLASSIFIED", SOURCE_UNCLASSIFIED)]
    inp = make_input(
        [cs(100, (1,), GROUP_BUG, SOURCE_LABEL),
         cs(101, (2,), GROUP_BUG, SOURCE_KEYWORD_FALLBACK, churn=80),
         cs(102, (3,), GROUP_FEATURE, SOURCE_MIXED),
         cs(103, (4,), "UNCLASSIFIED", SOURCE_UNCLASSIFIED)],
        [fr(100, "core/a.py")], [fn(100, "core/a.py", "a.f")],
        coverage=make_coverage(issues))
    out = build_all(inp)
    ds = out["ds"]
    assert sorted(s.pr for s in ds.of("PR")) == [100]
    reasons = _reasons(ds)
    assert ("PR", "pr:101", "KEYWORD_FALLBACK_SENSITIVITY") in reasons
    assert ("PR", "pr:102", "MANUAL_REVIEW_CLASSIFICATION") in reasons
    assert ("PR", "pr:103", "CLASSIFICATION_NOT_GROUPED") in reasons
    # 回退事实保留在 Issue 行
    issue_rows = {r["issue"]: r for r in out["metrics"].issue_rows}
    assert issue_rows[2]["source"] == SOURCE_KEYWORD_FALLBACK
    assert issue_rows[2]["sample_set"] == SET_KEYWORD_FALLBACK
    assert issue_rows[1]["sample_set"] == SET_STRICT_LABEL


def test_classify_issue_source_label_keyword_mixed_negation():
    def snap(title, body, labels):
        return SimpleNamespace(title=title, body=body, labels=labels)

    label_bug = snap("Crash on startup", "traceback", ["bug"])
    v = research_input.classify_issue_source(label_bug)
    assert v["classification"] == GROUP_BUG and v["source"] == SOURCE_LABEL

    label_feat = snap("Add retry option", "please support", ["enhancement"])
    v = research_input.classify_issue_source(label_feat)
    assert v["classification"] == GROUP_FEATURE and v["source"] == SOURCE_LABEL

    kw_bug = snap("It crashes here", "broken behavior", [])
    v = research_input.classify_issue_source(kw_bug)
    assert v["classification"] == GROUP_BUG and v["source"] == SOURCE_KEYWORD_FALLBACK

    kw_feat = snap("Add support for proxy", "request for feature", [])
    v = research_input.classify_issue_source(kw_feat)
    assert v["classification"] == GROUP_FEATURE and v["source"] == SOURCE_KEYWORD_FALLBACK

    mixed = snap("Bug and feature", "error should support option", [])
    v = research_input.classify_issue_source(mixed)
    assert v["classification"] == "MIXED" and v["source"] == SOURCE_MIXED
    assert v["needs_review"] is True

    negated = snap("Not a bug", "working as intended", ["bug"])
    v = research_input.classify_issue_source(negated)
    assert v["source"] == SOURCE_MANUAL_REVIEW and v["needs_review"] is True

    none = snap("Question about usage", "how to configure", ["question"])
    v = research_input.classify_issue_source(none)
    assert v["source"] == SOURCE_MANUAL_REVIEW
    assert v["classification"] == "OTHER"


def test_three_concepts_separated_grade_classification_eligibility():
    # 关联可信度（A 级边）/ 业务分类 / 研究资格不互相替代：
    # 关键词回退 PR 不因为 A 级关联而进入主分组；排除原因不是等级降级。
    inp = make_input(
        [cs(100, (1,), GROUP_BUG, SOURCE_LABEL),
         cs(101, (2,), GROUP_BUG, SOURCE_KEYWORD_FALLBACK)],
        [fr(100, "core/a.py"), fr(101, "core/b.py")],
        [fn(100, "core/a.py", "a.f"), fn(101, "core/b.py", "b.g")])
    out = build_all(inp)
    reasons = dict((k, r) for _, k, r in _reasons(out["ds"]))
    assert reasons["pr:101"] == "KEYWORD_FALLBACK_SENSITIVITY"
    # 主分组样本只含标签命中 PR
    assert [r["pr"] for r in out["metrics"].pr_rows] == [100]


# ----------------------------------------------------------------------
# 2. B2：四级资格体系与版本/盲审准入
# ----------------------------------------------------------------------
def _standard_prs(n_bug=6, n_feat=6, churn_bug=None, churn_feat=None):
    changesets, files, functions = [], [], []
    for i in range(n_bug):
        pr = 100 + i
        changesets.append(cs(pr, (i + 1,), GROUP_BUG, churn=churn_bug[i] if churn_bug else 50 + i))
        files.append(fr(pr, f"core/m{i}.py"))
        functions.append(fn(pr, f"core/m{i}.py", f"m{i}.f",
                            before_cc=10, after_cc=11 + (i % 3)))
    for i in range(n_feat):
        pr = 200 + i
        changesets.append(cs(pr, (100 + i,), GROUP_FEATURE, churn=churn_feat[i] if churn_feat else 120 + i))
        files.append(fr(pr, f"core/f{i}.py"))
        functions.append(fn(pr, f"core/f{i}.py", f"f{i}.f",
                            before_cc=8, after_cc=7 - (i % 2)))
    return changesets, files, functions


def test_qualification_pending_audit_caps_descriptive_ready():
    changesets, files, functions = _standard_prs()
    inp = make_input(changesets, files, functions, audit_status="PENDING")
    ds = build(inp)
    m = compute(ds)
    qual = evaluate(inp, ds, m, mode="RESEARCH")
    assert qual["tier"] == DESCRIPTIVE_READY
    assert qual["main_statistics_allowed"] is False
    assert qual["tiers"]["DESCRIPTIVE_READY"]["passed"] is True
    assert qual["tiers"]["INFERENCE_READY"]["passed"] is False
    audit_check = next(c for c in qual["tiers"]["INFERENCE_READY"]["checks"]
                       if c["code"] == "AUDIT_APPROVED")
    assert audit_check["passed"] is False


def test_qualification_rejected_caps_engineering():
    changesets, files, functions = _standard_prs()
    inp = make_input(changesets, files, functions, audit_status="REJECTED")
    ds = build(inp)
    m = compute(ds)
    qual = evaluate(inp, ds, m, mode="RESEARCH")
    assert qual["tier"] == ENGINEERING_VALID
    assert qual["main_statistics_allowed"] is False
    assert qual["tiers"]["DESCRIPTIVE_READY"]["passed"] is False
    rej = next(c for c in qual["tiers"]["DESCRIPTIVE_READY"]["checks"]
               if c["code"] == "AUDIT_NOT_REJECTED")
    assert rej["passed"] is False


def test_qualification_legacy_rule_version_replay_only():
    changesets, files, functions = _standard_prs()
    inp = make_input(changesets, files, functions, f03="F03/1.0", f04="F04/1.0",
                     audit_status="APPROVED", audit_sample_count=15,
                     audit_correct_count=14)
    ds = build(inp)
    m = compute(ds)
    qual = evaluate(inp, ds, m, mode="RESEARCH")
    assert qual["legacy_replay"] is True
    assert qual["tier"] == ENGINEERING_VALID
    assert qual["main_statistics_allowed"] is False
    rule_check = next(c for c in qual["tiers"]["DESCRIPTIVE_READY"]["checks"]
                      if c["code"] == "RULE_VERSION_CURRENT")
    assert rule_check["passed"] is False


def test_qualification_approved_inference_gate_and_primary():
    changesets, files, functions = _standard_prs()
    # APPROVED 但抽检样本未登记 → 停在 INFERENCE_READY
    inp = make_input(changesets, files, functions, audit_status="APPROVED",
                     audit_sample_count=None, audit_correct_count=None)
    ds = build(inp)
    m = compute(ds)
    qual = evaluate(inp, ds, m, mode="RESEARCH")
    assert qual["tier"] == INFERENCE_READY
    assert qual["main_statistics_allowed"] is False
    primary = next(c for c in qual["tiers"]["PRIMARY_ANALYSIS_APPROVED"]["checks"]
                   if c["code"] == "AUDIT_COMPLETE")
    assert primary["passed"] is False

    # 盲审完整 + RESEARCH + 当前版本 → PRIMARY，主统计放行
    inp2 = make_input(changesets, files, functions, audit_status="APPROVED",
                      audit_sample_count=15, audit_correct_count=15)
    ds2 = build(inp2)
    m2 = compute(ds2)
    qual2 = evaluate(inp2, ds2, m2, mode="RESEARCH")
    assert qual2["tier"] == PRIMARY_ANALYSIS_APPROVED
    assert qual2["main_statistics_allowed"] is True


def test_main_statistics_allowed_diagnostic_and_mode():
    changesets, files, functions = _standard_prs()
    inp = make_input(changesets, files, functions, audit_status="APPROVED",
                     audit_sample_count=15, audit_correct_count=15)
    ds = build(inp)
    m = compute(ds)
    qual_diag = evaluate(inp, ds, m, mode="DIAGNOSTIC")
    assert qual_diag["main_statistics_allowed"] is False
    assert qual_diag["tiers"]["PRIMARY_ANALYSIS_APPROVED"]["passed"] is False
    mode_check = next(c for c in qual_diag["tiers"]["PRIMARY_ANALYSIS_APPROVED"]["checks"]
                      if c["code"] == "MODE_RESEARCH")
    assert mode_check["passed"] is False


def test_summary_main_statistics_follows_qualification():
    changesets, files, functions = _standard_prs()
    inp = make_input(changesets, files, functions, audit_status="PENDING")
    out = build_all(inp)
    s = out["summary"]
    assert s["main_statistics_allowed"] is False
    assert s["qualification"]["tier"] == DESCRIPTIVE_READY
    assert s["qualification"]["rule_versions"]["stats_method"] == METHOD_VERSION


# ----------------------------------------------------------------------
# 3. B3：RQ2 生产筛选、文件字段与缺失原因
# ----------------------------------------------------------------------
def test_rq2_production_only_denominator_and_fields():
    inp = make_input(
        [cs(100, (1,), GROUP_BUG, production_files=1, total_files=4)],
        [fr(100, "core/a.py", old_path="core/old_a.py",
            before_max_block_cc=11, before_loc=100),
         fr(100, "tests/test_a.py", CAT_TEST, before_max_block_cc=5),
         fr(100, "docs/changelog.md", CAT_DOCUMENTATION),
         fr(100, "setup.cfg", CAT_CONFIGURATION, before_max_block_cc=2)],
        [fn(100, "core/a.py", "a.f", before_cc=9)])
    out = build_all(inp)
    m = out["metrics"]
    # 正式分母仅生产文件
    assert [(r["pr"], r["path"]) for r in m.file_rows] == [(100, "core/a.py")]
    reasons = _reasons(out["ds"])
    assert ("FILE", "file:100:tests/test_a.py", "NON_PRODUCTION_TEST") in reasons
    assert ("FILE", "file:100:docs/changelog.md", "NON_PRODUCTION_DOC") in reasons
    assert ("FILE", "file:100:setup.cfg", "NON_PRODUCTION_CONFIG") in reasons
    # old_path / file_category / before_max_block_cc 导出
    row = m.file_rows[0]
    assert row["old_path"] == "core/old_a.py"
    assert row["file_category"] == CAT_PRODUCTION
    assert row["before_max_block_cc"] == 11
    # PR 级块 CC 取生产文件最大块 CC
    assert m.pr_rows[0]["before_max_block_cc"] == 11
    assert m.pr_rows[0]["before_max_function_cc"] == 9


def test_rq2_file_missing_reasons_listed_separately():
    inp = make_input(
        [cs(100, (1,), GROUP_BUG, production_files=5)],
        [fr(100, "core/added.py", change_type="ADDED", before_loc=None,
            before_sloc=None, before_max_block_cc=None,
            before_max_function_cc=None),
         fr(100, "core/deleted.py", change_type="DELETED", after_loc=None,
            after_sloc=None),
         fr(100, "core/bad_ast.py", status="AST_ERROR", before_loc=50,
            before_sloc=40, before_max_block_cc=4),
         fr(100, "core/bad_read.py", status="READ_ERROR", before_loc=None,
            before_sloc=None, before_max_block_cc=None),
         fr(100, "core/noblock.py", before_max_block_cc=None,
            before_max_function_cc=None)],
        [])
    out = build_all(inp)
    reasons = {r["path"]: r["baseline_reason"] for r in out["metrics"].file_rows}
    assert reasons["core/added.py"] == "ADDED_NO_BEFORE"
    assert reasons["core/deleted.py"] == "DELETED_FILE"
    assert reasons["core/bad_ast.py"] == "AST_ERROR"
    assert reasons["core/bad_read.py"] == "READ_ERROR"
    assert reasons["core/noblock.py"] == "NO_BLOCK_CC"
    # 失败/缺失文件 LOC/SLOC 不输出有效值
    ast_row = next(r for r in out["metrics"].file_rows if r["path"] == "core/bad_ast.py")
    assert ast_row["before_loc"] is None and ast_row["before_sloc"] is None


def test_production_pr_missing_baseline_stays_sample_not_zero_filled():
    # 生产 PR 变更前基线缺失：整条保留在样本中，按指标报 n_valid/n_missing，
    # 不因某指标缺失整条排除；before_max_cc=null，不填 0。
    inp = make_input(
        [cs(100, (1,), GROUP_BUG, production_files=1, production_churn=60),
         cs(101, (2,), GROUP_BUG, production_files=1, production_churn=2)],
        [fr(100, "core/ok.py", before_max_block_cc=7, before_loc=100),
         fr(101, "core/none.py", before_max_block_cc=None,
            before_max_function_cc=None, before_loc=None, before_sloc=None)],
        [fn(100, "core/ok.py", "ok.f")])
    out = build_all(inp)
    pr_rows = {r["pr"]: r for r in out["metrics"].pr_rows}
    # 缺基线的 101 仍在 PR 样本中
    assert sorted(pr_rows) == [100, 101]
    # 基线指标缺失保持 None，不填 0；生产变更行数事实保留
    assert pr_rows[101]["before_max_cc"] is None
    assert pr_rows[101]["before_max_block_cc"] is None
    assert pr_rows[101]["production_churn"] == 2
    assert pr_rows[100]["before_max_cc"] == 10
    # 文件级缺失原因单列；PR 级不再出现 NO_VALID_BASELINE 排除原因
    file_reason = {r["path"]: r["baseline_reason"] for r in out["metrics"].file_rows}
    assert file_reason["core/none.py"] == "NO_BLOCK_CC"
    assert "NO_VALID_BASELINE" not in [r for _, _, r in _reasons(out["ds"])]
    assert "NO_VALID_BASELINE_PRS" in _flags(out["quality"])
    # 指标缺失计数：101 的 before_max_cc 计入 n_missing
    b101 = next(r for r in out["metrics"].pr_rows if r["pr"] == 101)
    assert b101["has_before_baseline"] is False


# ----------------------------------------------------------------------
# 4. B3：RQ3 纯测试/配置/文档 PR 排除，非零值不混入
# ----------------------------------------------------------------------
def test_rq3_pure_scope_prs_excluded_not_zero_filled():
    inp = make_input(
        [cs(100, (1,), GROUP_BUG, production_files=1, production_churn=60,
            total_files=1),
         cs(101, (2,), GROUP_BUG, production_files=0, test_files=1,
            test_churn=30, total_files=1, production_churn=0,
            production_changed_functions=0),
         cs(102, (3,), GROUP_FEATURE, production_files=0,
            other_files=1, other_churn=10, total_files=1,
            production_churn=0),
         cs(103, (4,), GROUP_FEATURE, production_files=0,
            test_files=1, test_churn=8, total_files=1, production_churn=0)],
        [fr(100, "core/a.py"),
         fr(101, "tests/test_x.py", CAT_TEST),
         fr(102, "docs/readme.md", CAT_DOCUMENTATION),
         fr(103, "setup.cfg", CAT_CONFIGURATION)],
        [fn(100, "core/a.py", "a.f")])
    out = build_all(inp)
    reasons = dict((k, r) for _, k, r in _reasons(out["ds"]))
    assert reasons["pr:101"] == "TEST_ONLY"
    assert reasons["pr:102"] == "DOC_ONLY"
    assert reasons["pr:103"] == "CONFIG_ONLY"
    # 纯范围 PR 不得变成 0 值进入 RQ3 主样本
    assert [r["pr"] for r in out["metrics"].pr_rows] == [100]
    rq3 = out["summary"]["rq3"]
    assert rq3["ready"] is False  # 仅 Bug 组，Feature 缺组
    # 排除清单保留事实
    assert any(e["reason"] == "TEST_ONLY" for e in out["ds"].exclusions)


def test_rq3_production_metrics_and_group_comparison():
    changesets, files, functions = _standard_prs(
        churn_bug=[10, 20, 30, 40, 50, 60], churn_feat=[200, 210, 220, 230, 240, 250])
    inp = make_input(changesets, files, functions, audit_status="APPROVED",
                     audit_sample_count=15, audit_correct_count=15)
    out = build_all(inp)
    pr_metrics = out["summary"]["rq3"]["pr_metrics"]
    for name in ("production_churn", "production_files",
                 "production_changed_functions", "before_max_cc"):
        assert name in pr_metrics
    comp = pr_metrics["production_churn"]["comparison"]
    assert comp["estimable"] is True and comp["p_value"] is not None
    # Bug churn 低 → rank-biserial 为负
    assert comp["effect_size"] == -1.0
    cluster = pr_metrics["production_churn"]["cluster_bootstrap"]
    assert cluster["estimable"] is True
    assert cluster["ci_low"] <= cluster["ci_high"]


# ----------------------------------------------------------------------
# 5. B4：配对解耦、门禁一致、PR 主单位、聚类自助、粒度计数
# ----------------------------------------------------------------------
def test_paired_cc_and_loc_decoupled():
    # CC 双侧缺失但 LOC 双侧可用 → paired_loc=True / paired_cc=False
    inp = make_input(
        [cs(100, (1,), GROUP_BUG)],
        [fr(100, "core/a.py")],
        [fn(100, "core/a.py", "a.f", before_cc=None, after_cc=None,
            before_loc=20, after_loc=25)])
    out = build_all(inp)
    row = out["metrics"].function_rows[0]
    assert row["paired_cc"] is False and row["paired_loc"] is True
    assert row["delta_cc"] is None and row["delta_loc"] == 5
    # 反向：LOC 缺、CC 可用
    inp2 = make_input(
        [cs(100, (1,), GROUP_BUG)],
        [fr(100, "core/b.py")],
        [fn(100, "core/b.py", "b.g", before_cc=10, after_cc=12,
            before_loc=None, after_loc=None)])
    out2 = build_all(inp2)
    row2 = out2["metrics"].function_rows[0]
    assert row2["paired_cc"] is True and row2["paired_loc"] is False
    assert row2["delta_cc"] == 2 and row2["delta_loc"] is None


def test_gate_consistency_inference_ready_and_paired_gate():
    changesets, files, functions = _standard_prs()
    # 把 ΔLOC 全部置零（CC 非零）→ LOC 门禁不达标，CC 门禁达标
    for f in functions:
        object.__setattr__(f, "before_loc", 20)
        object.__setattr__(f, "after_loc", 20)
    inp = make_input(changesets, files, functions, audit_status="APPROVED",
                     audit_sample_count=15, audit_correct_count=15)
    ds = build(inp)
    m = compute(ds)
    qual = evaluate(inp, ds, m, mode="RESEARCH")
    gates = qual["gates"]
    # 门禁与 paired_gate 同一非零判定（REV-06）
    loc_nonzero = sum(1 for r in m.function_rows
                      if r["delta_loc"] is not None and r["delta_loc"] != 0)
    cc_nonzero = sum(1 for r in m.function_rows
                     if r["delta_cc"] is not None and r["delta_cc"] != 0)
    assert gates["RQ3_PAIRED_LOC"]["n_nonzero"] == loc_nonzero
    assert gates["RQ3_PAIRED_CC"]["n_nonzero"] == cc_nonzero
    assert gates["RQ3_PAIRED_LOC"]["ready"] is False
    assert gates["RQ3_PAIRED_CC"]["ready"] is True
    loc_test = paired_gate([r["delta_loc"] for r in m.function_rows])
    cc_test = paired_gate([r["delta_cc"] for r in m.function_rows])
    assert loc_test["estimable"] is False
    assert cc_test["estimable"] is True


def test_pr_is_primary_independent_unit():
    # 同 PR 多函数：函数行按 PR 归组，不充当独立重复；PR 数为独立单位计数
    changesets = [cs(100, (1,), GROUP_BUG, changed_functions=3),
                  cs(101, (2,), GROUP_FEATURE, changed_functions=2)]
    files = [fr(100, "core/a.py"), fr(101, "core/b.py")]
    functions = [
        fn(100, "core/a.py", "a.f1", before_cc=10, after_cc=11),
        fn(100, "core/a.py", "a.f2", before_cc=4, after_cc=3),
        fn(100, "core/a.py", "a.f3", before_cc=8, after_cc=9),
        fn(101, "core/b.py", "b.g1", before_cc=6, after_cc=5),
        fn(101, "core/b.py", "b.g2", before_cc=7, after_cc=8),
    ]
    inp = make_input(changesets, files, functions)
    out = build_all(inp)
    m = out["metrics"]
    assert len(m.pr_rows) == 2
    assert len(m.function_rows) == 5
    # 函数级结果标注分层描述；探索性合并检验记录聚类事实
    expl = out["summary"]["rq3"]["exploratory"]["delta_cc"]
    assert expl["exploratory"] is True
    assert expl["cluster"]["n_functions"] == 5
    assert expl["cluster"]["n_prs"] == 2
    # 单 PR 最大占比（对应 #963 16/33 类事实）
    assert expl["cluster"]["max_pr_share"]["count"] == 3
    assert expl["cluster"]["max_pr_share"]["share"] == round(3 / 5, 4)


def test_cluster_bootstrap_pr_deterministic_and_insufficient():
    bug = [10, 20, 30, 40, 50]
    feat = [60, 70, 80, 90, 100]
    r1 = cluster_bootstrap_pr(bug, feat, resamples=500, seed=7)
    r2 = cluster_bootstrap_pr(bug, feat, resamples=500, seed=7)
    assert r1 == r2 and r1["estimable"] is True
    assert r1["ci_low"] <= r1["ci_high"]
    # 样本不足 → 不可估，不给 CI
    small = cluster_bootstrap_pr([1, 2], feat, resamples=500, seed=7)
    assert small["estimable"] is False and small["reason"] == "INSUFFICIENT_SAMPLE"
    empty = cluster_bootstrap_pr([], feat)
    assert empty["estimable"] is False and empty["reason"] == "EMPTY_GROUP"


def test_record_counts_by_unit_with_independent_unit_label():
    changesets, files, functions = _standard_prs(n_bug=2, n_feat=2)
    inp = make_input(changesets, files, functions)
    out = build_all(inp)
    rc = out["summary"]["record_counts"]
    assert rc["pr_records"] == 4
    assert rc["function_records"] == 4
    assert rc["file_records"] == 4
    assert rc["independent_unit"] == "PR"
    assert "不是独立样本" in rc["note"]


def test_effect_size_note_corrected():
    r = wilcoxon_signed_rank([1, 2, 3, 4, 5])
    assert r["effect_size"] == 1.0
    assert "不代表所有函数" in r["effect_size_note"]


# ----------------------------------------------------------------------
# 6. 统计引擎数值正确性（保留既有回归）
# ----------------------------------------------------------------------
def test_describe_quartiles_type7():
    assert quartiles([1, 2, 3, 4, 5]) == (2.0, 4.0)
    assert quartiles([]) == (None, None)
    assert quartiles([7]) == (7.0, 7.0)
    d = describe([1, 2, 3, 4, 5, None, None])
    assert d["n_total"] == 7 and d["n_valid"] == 5 and d["n_missing"] == 2
    assert d["median"] == 3.0 and d["iqr"] == 2.0
    assert describe([None, None])["median"] is None


def test_mann_whitney_known_values():
    r = mann_whitney_u([1, 2, 3, 4, 5], [6, 7, 8, 9, 10])
    assert r["estimable"] is True and r["u1"] == 0 and r["u"] == 0
    assert r["effect_size"] == -1.0
    assert r["z"] == pytest.approx(2.506718, abs=1e-4)
    assert r["p_value"] == pytest.approx(0.012186, abs=1e-4)
    deg = mann_whitney_u([5] * 5, [5] * 5)
    assert deg["estimable"] is False and deg["reason"] == "DEGENERATE_ALL_EQUAL"
    assert mann_whitney_u([], [1, 2])["reason"] == "EMPTY_GROUP"


def test_wilcoxon_known_values():
    r = wilcoxon_signed_rank([1, 2, 3, 4, 5])
    assert r["estimable"] is True and r["w_plus"] == 15.0 and r["w_minus"] == 0.0
    assert r["n_nonzero"] == 5 and r["effect_size"] == 1.0
    assert r["p_value"] == pytest.approx(0.059391, abs=1e-3)
    r0 = wilcoxon_signed_rank([0, 0, 1, 2, 3, 4, 5])
    assert r0["n_zero"] == 2 and r0["n_nonzero"] == 5
    assert wilcoxon_signed_rank([0, 0, 0])["reason"] == "NO_NONZERO_PAIR"


def test_bootstrap_deterministic():
    a = [10, 20, 30, 40, 50, 60]
    b = [1, 2, 3, 4, 5, 6]
    r1 = bootstrap_median_diff(a, b, resamples=500, seed=7)
    r2 = bootstrap_median_diff(a, b, resamples=500, seed=7)
    assert r1 == r2 and r1["estimable"] is True
    assert r1["ci_low"] <= r1["ci_high"]


def test_compare_groups_gate_threshold():
    ok = compare_groups([10, 20, 30, 40, 50], [1, 2, 3, 4, 5])
    assert ok["estimable"] is True and ok["p_value"] is not None
    small = compare_groups([10, 20, 30, 40], [1, 2, 3, 4, 5])
    assert small["estimable"] is False and small["reason"] == "INSUFFICIENT_SAMPLE"
    assert small["p_value"] is None and small["ci"] is not None
    assert paired_gate([1, 2, 3, 4])["estimable"] is False
    assert paired_gate([1, 2, 3, 4, 5])["estimable"] is True


# ----------------------------------------------------------------------
# 7. 摘要结构、导出确定性与空数据集
# ----------------------------------------------------------------------
def test_summary_structure_new_contract():
    changesets, files, functions = _standard_prs()
    inp = make_input(changesets, files, functions, audit_status="PENDING")
    out = build_all(inp)
    s = out["summary"]
    assert s["schema"] == "F05-summary-3"
    assert s["rule_version"] == "F05/1.2"
    assert s["stats_method_version"] == METHOD_VERSION == "F05-stats-3"
    assert s["mode"] == "RESEARCH"
    assert s["main_statistics_allowed"] is False
    assert s["qualification"]["tier"] == DESCRIPTIVE_READY
    assert s["input"]["input_digest"] == inp.digest()
    assert s["dataset"]["digest"] == out["ds"].digest()
    # RQ1 三集合齐备
    assert set(s["rq1"]) >= {"strict_label", "keyword_fallback", "manual_review"}
    # 摘要 JSON 可序列化
    json.dumps(s, ensure_ascii=False, sort_keys=True)


def test_export_deterministic_and_csv_semantics(tmp_path):
    changesets, files, functions = _standard_prs()
    inp = make_input(changesets, files, functions)
    out = build_all(inp)
    p1 = research_report.export(out["summary"], out["metrics"], out["ds"], tmp_path / "r1")
    p2 = research_report.export(out["summary"], out["metrics"], out["ds"], tmp_path / "r2")
    for name in ("pr_samples", "file_metrics", "function_pairs", "rq1_issues",
                 "group_summary", "summary"):
        assert Path(p1[name]).read_bytes() == Path(p2[name]).read_bytes()

    rows = list(csv.DictReader(open(p1["pr_samples"], encoding="utf-8", newline="")))
    by_pr = {int(r["pr"]): r for r in rows}
    sample = by_pr[100]
    assert sample["classification_source"] == SOURCE_LABEL
    assert sample["production_churn"] == "50"

    files = list(csv.DictReader(open(p1["file_metrics"], encoding="utf-8", newline="")))
    assert files[0]["old_path"] == ""
    assert files[0]["file_category"] == CAT_PRODUCTION

    group_rows = list(csv.DictReader(
        open(p1["group_summary"], encoding="utf-8", newline="")))
    assert any(r["rq"] == "RQ3" and r["metric"] == "production_churn"
               for r in group_rows)


def test_export_empty_dataset(tmp_path):
    inp = make_input([], [], [])
    out = build_all(inp)
    assert out["summary"]["research_ready"]["RQ2"]["ready"] is False
    assert out["summary"]["research_ready"]["RQ3"]["ready"] is False
    paths = research_report.export(out["summary"], out["metrics"], out["ds"], tmp_path)
    rows = list(csv.DictReader(open(paths["pr_samples"], encoding="utf-8")))
    assert rows == []
    g = list(csv.DictReader(open(paths["group_summary"], encoding="utf-8")))
    assert all(r["n_valid"] == "0" and r["median"] == "" for r in g)


def test_diagnostic_mode_marks_not_main_statistics():
    changesets, files, functions = _standard_prs()
    inp = make_input(changesets, files, functions)
    ds = build(inp)
    m = compute(ds)
    q = research_quality.assess(inp, ds, m)
    s = research_report.build_summary(inp, ds, m, q, mode="DIAGNOSTIC")
    assert s["main_statistics_allowed"] is False
    assert s["mode"] == "DIAGNOSTIC"


# ----------------------------------------------------------------------
# 8. 输入契约序列化与 digest 稳定性
# ----------------------------------------------------------------------
def test_input_serialization_roundtrip_and_digest():
    changesets, files, functions = _standard_prs(n_bug=1, n_feat=1)
    inp = make_input(changesets, files, functions)
    d = inp.to_dict()
    restored = ResearchInput.from_dict(json.loads(json.dumps(d)))
    assert restored.digest() == inp.digest()
    assert restored.schema == "F05-input-2"

    inp2 = make_input(changesets[:-1], files, functions)
    assert build(inp2).digest() != build(inp).digest()


def test_schema_unsupported_rejected():
    d = make_input().to_dict()
    d["schema"] = "F05-input-1"
    with pytest.raises(ResearchInputError) as exc:
        ResearchInput.from_dict(d)
    assert exc.value.reason == "INPUT_SCHEMA_UNSUPPORTED"


# ----------------------------------------------------------------------
# 9. DB 准入（research_input.load）与管理命令端到端
# ----------------------------------------------------------------------
_seq = [0]


def _db_run():
    _seq[0] += 1
    repo = Repository.objects.create(
        slug="acme/widget", github_id=700000 + _seq[0], node_id=f"f05n{_seq[0]}")
    run = CollectionRun.objects.create(
        repository=repo, state="SUCCESS", profile="research",
        protocol_hash=_protocol_hash(), api_version=REST_API_VERSION)
    CollectionCoverage.objects.create(
        run=run, execution_success=True, scope_complete=True,
        population_complete=True, evidence_complete=True)
    return run


def _trace(run, *, mode="RESEARCH", state="SUCCESS", sha="b" * 64,
           rule="F03/1.4", audit="PENDING"):
    return TraceRun.objects.create(
        collection_run=run, manifest_sha256=sha,
        rule_version=rule, mode=mode, state=state,
        git_anchor="/repo@" + "c" * 40, audit_status=audit)


def _snapshot(run, number, *, pr=False):
    if pr:
        return PullRequestSnapshot.objects.create(
            run=run, repository=run.repository, number=number, state="closed",
            title="", body="", labels=[], created_at=NOW, merged_at=NOW,
            collected_at=NOW, payload_hash="p" * 64)
    return IssueSnapshot.objects.create(
        run=run, repository=run.repository, number=number,
        is_pull_request=False, title="", body="", labels=["bug"],
        created_at=NOW, closed_at=NOW, collected_at=NOW, payload_hash="p" * 64)


@pytest.mark.django_db
def test_load_admission_errors_and_success():
    run = _db_run()
    trace = _trace(run)

    with pytest.raises(ResearchInputError) as exc:
        research_input.load(999999)
    assert exc.value.reason == "CHANGE_RUN_NOT_FOUND"

    cr = ChangeAnalysisRun.objects.create(
        trace_run=trace, rule_version="F04/1.1",
        tool_versions={"python": "3.13"}, input_digest="d" * 64,
        state="FAILED")
    with pytest.raises(ResearchInputError) as exc:
        research_input.load(cr.pk)
    assert exc.value.reason == "CHANGE_RUN_NOT_SUCCESS"

    diag_trace = TraceRun.objects.create(
        collection_run=run, manifest_sha256="9" * 64, rule_version="F03/1.4",
        mode="DIAGNOSTIC", state="SUCCESS")
    cr_diag = ChangeAnalysisRun.objects.create(
        trace_run=diag_trace, rule_version="F04/1.1", input_digest="8" * 64,
        state="SUCCESS")
    with pytest.raises(ResearchInputError) as exc:
        research_input.load(cr_diag.pk)
    assert exc.value.reason == "TRACE_RUN_NOT_RESEARCH"

    fail_trace = TraceRun.objects.create(
        collection_run=run, manifest_sha256="7" * 64, rule_version="F03/1.4",
        mode="RESEARCH", state="FAILED")
    cr_fail = ChangeAnalysisRun.objects.create(
        trace_run=fail_trace, rule_version="F04/1.1", input_digest="6" * 64,
        state="SUCCESS")
    with pytest.raises(ResearchInputError) as exc:
        research_input.load(cr_fail.pk)
    assert exc.value.reason == "TRACE_RUN_NOT_SUCCESS"

    # 正常路径：A 级标签命中 Bug 边
    ok_trace = _trace(run, sha="5" * 64)
    issue1 = _snapshot(run, 1)
    pr = _snapshot(run, 100, pr=True)
    IssuePREdge.objects.create(run=ok_trace, issue_snapshot=issue1,
                               pr_snapshot=pr, classification="BUG_FIX",
                               grade="A")
    cr_ok = ChangeAnalysisRun.objects.create(
        trace_run=ok_trace, rule_version="F04/1.1",
        tool_versions={"radon": "6.0"}, input_digest="1" * 64,
        state="SUCCESS")
    ChangeSet.objects.create(
        run=cr_ok, pr_number=100, base_sha="a" * 40, head_sha="b" * 40,
        issue_numbers=[1], merge_strategy="SQUASH", changed_files=1,
        added_lines=10, deleted_lines=5, churn=15, changed_functions=1,
        matched_functions=1, production_files=1, production_churn=15)
    fc = FileChange.objects.create(
        changeset=ChangeSet.objects.get(pr_number=100), path="a.py",
        old_path="old_a.py", file_category="PRODUCTION",
        change_type="MODIFIED", added_lines=10, deleted_lines=5,
        before_loc=40, after_loc=45, before_sloc=30, after_sloc=33,
        before_max_block_cc=9, before_max_function_cc=8,
        analysis_status="OK")
    FunctionChange.objects.create(
        file=fc, qualified_name="a.f", change_type="MODIFIED",
        match_method="P1", before_cc=10, after_cc=9, before_loc=10,
        after_loc=11, before_sloc=8, after_sloc=8)

    inp = research_input.load(cr_ok.pk)
    assert inp.repository == "acme/widget"
    assert inp.f03_rule_version == "F03/1.4"
    assert inp.f04_rule_version == "F04/1.1"
    assert inp.audit["audit_status"] == "PENDING"
    row = inp.changesets[0]
    assert row.classification == "BUG_FIX"
    assert row.classification_source == SOURCE_LABEL
    assert inp.files[0].old_path == "old_a.py"
    assert inp.files[0].file_category == "PRODUCTION"
    assert inp.files[0].before_max_block_cc == 9

    ds = build(inp)
    m = compute(ds)
    assert [s.pr for s in ds.of("PR")] == [100]
    assert m.pr_rows[0]["before_max_block_cc"] == 9
    assert ResearchInput.from_dict(inp.to_dict()).digest() == inp.digest()


@pytest.mark.django_db
def test_load_classification_source_from_edges():
    run = _db_run()
    trace = _trace(run, sha="2" * 64)
    i1 = IssueSnapshot.objects.create(
        run=run, repository=run.repository, number=31,
        is_pull_request=False, title="", body="", labels=["enhancement"],
        created_at=NOW, closed_at=NOW, collected_at=NOW, payload_hash="q" * 64)
    pr_a = _snapshot(run, 400, pr=True)
    IssuePREdge.objects.create(run=trace, issue_snapshot=i1, pr_snapshot=pr_a,
                               classification="FEATURE", grade="A")
    cr = ChangeAnalysisRun.objects.create(
        trace_run=trace, rule_version="F04/1.1", input_digest="5" * 64,
        state="SUCCESS")
    ChangeSet.objects.create(run=cr, pr_number=400, base_sha="a" * 40,
                             head_sha="b" * 40, issue_numbers=[31],
                             merge_strategy="SQUASH", churn=10,
                             production_files=1, production_churn=10)
    inp = research_input.load(cr.pk)
    row = inp.changesets[0]
    assert row.classification == "FEATURE"
    assert row.classification_source == SOURCE_LABEL


@pytest.mark.django_db
def test_research_report_command_end_to_end(tmp_path):
    run = _db_run()
    trace = _trace(run, sha="3" * 64)
    issue = _snapshot(run, 21)
    pr = _snapshot(run, 300, pr=True)
    IssuePREdge.objects.create(run=trace, issue_snapshot=issue,
                               pr_snapshot=pr, classification="FEATURE",
                               grade="A")
    cr = ChangeAnalysisRun.objects.create(
        trace_run=trace, rule_version="F04/1.1", input_digest="3" * 64,
        tool_versions={"python": "3.13"}, state="SUCCESS")
    cs_row = ChangeSet.objects.create(
        run=cr, pr_number=300, base_sha="a" * 40, head_sha="b" * 40,
        issue_numbers=[21], merge_strategy="SQUASH", changed_files=1,
        added_lines=20, deleted_lines=4, churn=24, changed_functions=1,
        matched_functions=1, production_files=1, production_churn=24)
    fc = FileChange.objects.create(
        changeset=cs_row, path="pkg/m.py", old_path="pkg/old_m.py",
        file_category="PRODUCTION", change_type="MODIFIED",
        added_lines=20, deleted_lines=4, before_loc=50, after_loc=70,
        before_sloc=40, after_sloc=55, before_max_block_cc=6,
        before_max_function_cc=6, analysis_status="OK")
    FunctionChange.objects.create(
        file=fc, qualified_name="pkg.m.run", change_type="MODIFIED",
        match_method="P1", before_cc=6, after_cc=9, before_loc=20,
        after_loc=30, before_sloc=15, after_sloc=22)

    out = tmp_path / "report"
    buf = StringIO()
    call_command("research_report", cr.pk, "--output", str(out), stdout=buf)
    for name in ("pr_samples.csv", "file_metrics.csv", "function_pairs.csv",
                 "rq1_issues.csv", "group_summary.csv", "summary.json"):
        assert (out / name).is_file(), name
    summary = json.loads((out / "summary.json").read_text("utf-8"))
    assert summary["mode"] == "RESEARCH"
    # PENDING 盲审 → 描述级，主统计不放行
    assert summary["main_statistics_allowed"] is False
    assert summary["qualification"]["tier"] == DESCRIPTIVE_READY
    assert summary["research_ready"]["RQ2"]["ready"] is True
    assert summary["research_ready"]["RQ3"]["ready"] is False
    rows = list(csv.DictReader(open(out / "pr_samples.csv", encoding="utf-8")))
    assert len(rows) == 1
    assert rows[0]["classification"] == "FEATURE"
    assert rows[0]["before_max_block_cc"] == "6"
    file_rows = list(csv.DictReader(
        open(out / "file_metrics.csv", encoding="utf-8")))
    assert file_rows[0]["old_path"] == "pkg/old_m.py"

    # 诊断模式
    out2 = tmp_path / "diag"
    call_command("research_report", cr.pk, "--output", str(out2),
                 "--mode", "diagnostic", stdout=StringIO())
    s2 = json.loads((out2 / "summary.json").read_text("utf-8"))
    assert s2["main_statistics_allowed"] is False
    assert not any(p.is_dir() for p in out.iterdir())

    # 非 SUCCESS / 不存在 → CommandError
    cr_bad = ChangeAnalysisRun.objects.create(
        trace_run=trace, rule_version="F04/1.1", input_digest="4" * 64,
        state="RUNNING")
    with pytest.raises(CommandError) as exc:
        call_command("research_report", cr_bad.pk, "--output", str(out),
                     stdout=StringIO())
    assert "CHANGE_RUN_NOT_SUCCESS" in str(exc.value)
    with pytest.raises(CommandError) as exc:
        call_command("research_report", 987654, "--output", str(out),
                     stdout=StringIO())
    assert "CHANGE_RUN_NOT_FOUND" in str(exc.value)


# ----------------------------------------------------------------------
# 8. F05.1.1：REV-09 函数配对仅生产代码 / REV-10 行数有效性与块 CC 解耦
# ----------------------------------------------------------------------
def test_rev09_function_pairs_exclude_test_functions(tmp_path):
    # 同一 PR 内含生产函数与测试函数：函数级样本/配对/门禁只统计 PRODUCTION。
    changesets = [cs(100, (1,), GROUP_BUG, production_files=1,
                     production_churn=10, test_files=1, test_churn=5,
                     total_files=2),
                  cs(101, (2,), GROUP_FEATURE, production_files=1,
                     production_churn=8)]
    files = [fr(100, "core/a.py"), fr(100, "tests/test_a.py", CAT_TEST),
             fr(101, "core/b.py")]
    functions = [
        fn(100, "core/a.py", "a.f", before_cc=10, after_cc=12,
           before_loc=20, after_loc=25),
        # 测试函数：CC 变化 + LOC 变化都明显，但不得进入函数级指标/门禁/导出
        fn(100, "tests/test_a.py", "tests.test_a.test_f", CAT_TEST,
           before_cc=1, after_cc=15, before_loc=20, after_loc=26),
        fn(101, "core/b.py", "b.g", before_cc=8, after_cc=8,
           before_loc=10, after_loc=12),
    ]
    inp = make_input(changesets, files, functions)
    out = build_all(inp)
    ds, m, s = out["ds"], out["metrics"], out["summary"]

    # 函数样本只保留生产函数；测试函数被排除并计数
    assert [(r["pr"], r["path"], r["file_category"]) for r in m.function_rows] == [
        (100, "core/a.py", CAT_PRODUCTION), (101, "core/b.py", CAT_PRODUCTION)]
    assert s["dataset"]["counts"]["excluded_non_production_functions"] == 1
    assert s["record_counts"]["function_records"] == 2

    # 配对表 / 描述统计不含测试函数
    paired = s["rq3"]["paired"]["delta_cc"]
    assert paired["n_pairs"] == 2
    assert paired["by_group"][GROUP_BUG]["descriptive"]["n_valid"] == 1
    assert paired["by_group"][GROUP_FEATURE]["descriptive"]["n_valid"] == 1

    # 资格门禁只计生产非零：CC 非零 1（测试函数 +14 不计）、LOC 非零 2
    gates = s["qualification"]["gates"]
    assert gates["RQ3_PAIRED_CC"]["n_nonzero"] == 1
    assert gates["RQ3_PAIRED_LOC"]["n_nonzero"] == 2
    assert gates["RQ3_PAIRED_CC"]["scope"] == "PRODUCTION_FUNCTIONS"
    assert gates["RQ3_PAIRED_LOC"]["scope"] == "PRODUCTION_FUNCTIONS"
    assert gates["RQ3_PAIRED_CC"]["ready"] is False

    # 导出 CSV 不含测试函数行
    paths = research_report.export(s, m, ds, tmp_path / "r")
    rows = list(csv.DictReader(open(paths["function_pairs"], encoding="utf-8",
                                   newline="")))
    assert [r["path"] for r in rows] == ["core/a.py", "core/b.py"]
    assert all(r["file_category"] == CAT_PRODUCTION for r in rows)


def test_rev10_loc_validity_independent_of_block_cc(tmp_path):
    # 生产文件无块 CC（before_max_block_cc=None）但行数有效：行数不得被置空。
    inp = make_input(
        [cs(100, (1,), GROUP_BUG, production_files=2, production_churn=20)],
        [fr(100, "core/__init__.py", before_max_block_cc=None,
            before_max_function_cc=None, before_loc=86, before_sloc=85,
            after_loc=90, after_sloc=88),
         fr(100, "core/ok.py", before_max_block_cc=9,
            before_max_function_cc=9, before_loc=100, before_sloc=80,
            after_loc=110, after_sloc=88)],
        [fn(100, "core/ok.py", "ok.f")])
    out = build_all(inp)
    m, s = out["metrics"], out["summary"]
    rows = {r["path"]: r for r in m.file_rows}
    init = rows["core/__init__.py"]
    assert init["before_max_block_cc"] is None and init["cc_ok"] is False
    assert init["loc_reason"] == "OK" and init["loc_ok"] is True
    assert init["before_loc"] == 86 and init["before_sloc"] == 85
    assert init["after_loc"] == 90 and init["delta_loc"] == 4
    assert init["delta_sloc"] == 3
    # 块 CC 有效性与行数有效性各自独立
    ok = rows["core/ok.py"]
    assert ok["before_max_block_cc"] == 9 and ok["before_loc"] == 100

    fv = s["rq2"]["file_validity"]
    assert (fv["before_max_block_cc"]["n_valid"], fv["before_max_block_cc"]["n_total"]) == (1, 2)
    assert fv["before_max_block_cc"]["validity_rate"] == 0.5
    assert (fv["before_loc"]["n_valid"], fv["before_loc"]["n_total"]) == (2, 2)
    assert fv["before_loc"]["validity_rate"] == 1.0
    assert fv["before_sloc"]["validity_rate"] == 1.0
    assert s["rq2"]["missing_reasons"] == {"OK": 1, "NO_BLOCK_CC": 1}
    assert s["rq2"]["loc_missing_reasons"] == {"OK": 2}
    assert s["rq2"]["metrics"]["before_loc"]["descriptive"]["n_valid"] == 2

    # 导出 file_metrics.csv：行数保留、缺块 CC 写空串而非 0
    paths = research_report.export(s, m, out["ds"], tmp_path / "r")
    exported = {r["path"]: r for r in csv.DictReader(
        open(paths["file_metrics"], encoding="utf-8", newline=""))}
    assert exported["core/__init__.py"]["before_loc"] == "86"
    assert exported["core/__init__.py"]["before_max_block_cc"] == ""
    assert exported["core/__init__.py"]["loc_reason"] == "OK"
