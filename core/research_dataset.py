"""F05.2 研究样本构建、去重与分组（B1/B3，docs/F05.1-method-revision.md §4）。

输入：core/research_input.ResearchInput（冻结后的 F04 行表 + RQ1 三集合事实）。
输出：ResearchDataset（统计单位 + 分组 + 分类来源 + 排除清单 + 计数）。

研究资格三概念分离（B1）：
- 关联可信度：A 级边（F03 准入，core/trace_eligibility），事实保留；
- 业务分类：BUG_FIX / FEATURE / MIXED / OTHER / UNCLASSIFIED；
- 研究资格：是否满足特定 RQ 样本条件（本模块与资格层判定）。
禁止用降低关联等级的方式解决样本筛选。

RQ1（Issue 单位）三集合：
- STRICT_LABEL：快照标签命中，主分析；
- KEYWORD_FALLBACK：仅关键词回退，敏感性分析，独立分母/分子；
- MANUAL_REVIEW：混合 / 否定 / 无信号，需人工复核。

RQ2（生产 Python 文件 / PR 单位）：
- 正式分母仅 file_category == PRODUCTION；测试 / 文档 / 配置 / 生成 /
  第三方 / 其他单列排除；ADDED 无旧侧、DELETED、AST_ERROR、READ_ERROR、
  无块 CC、无函数 CC 分别记录原因。

RQ3（PR 单位）：
- 生产范围指标；纯测试 / 纯配置 / 纯文档 / 无生产变更 PR 按资格排除并
  列出原因，不得变成 0 值混入。

纯数据逻辑：不访问 Django ORM、网络或本地文件。
"""
from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass, field
from typing import Dict, List, Optional, Tuple

from core.research_input import (
    ResearchInput, SOURCE_LABEL, SOURCE_KEYWORD_FALLBACK, SOURCE_MIXED,
    SOURCE_UNCLASSIFIED, SOURCE_MANUAL_REVIEW,
    SET_STRICT_LABEL, SET_KEYWORD_FALLBACK, SET_MANUAL_REVIEW,
)

GROUP_BUG = "BUG_FIX"
GROUP_FEATURE = "FEATURE"
GROUPS = (GROUP_BUG, GROUP_FEATURE)

UNITS = ("ISSUE", "PR", "FILE", "FUNCTION")
PAIRED_FUNCTION_TYPES = ("MODIFIED", "RENAMED")

# 文件分层类别（core/file_category.py 同源）
CAT_PRODUCTION = "PRODUCTION"
CAT_TEST = "TEST"
CAT_DOCUMENTATION = "DOCUMENTATION"
CAT_CONFIGURATION = "CONFIGURATION"
CAT_GENERATED = "GENERATED"
CAT_VENDORED = "VENDORED"
CAT_OTHER = "OTHER"

_NON_PRODUCTION_REASON = {
    CAT_TEST: "NON_PRODUCTION_TEST",
    CAT_DOCUMENTATION: "NON_PRODUCTION_DOC",
    CAT_CONFIGURATION: "NON_PRODUCTION_CONFIG",
    CAT_GENERATED: "NON_PRODUCTION_GENERATED",
    CAT_VENDORED: "NON_PRODUCTION_VENDORED",
    CAT_OTHER: "NON_PRODUCTION_OTHER",
}


def _canonical(obj) -> bytes:
    return json.dumps(obj, sort_keys=True, separators=(",", ":"),
                      ensure_ascii=False).encode("utf-8")


@dataclass(frozen=True)
class Sample:
    unit: str
    key: str
    pr: int
    issues: tuple
    classification: str
    values: dict = field(default_factory=dict)
    # B1：分类来源与所属样本集合
    source: str = ""
    sample_set: str = ""

    def to_dict(self) -> dict:
        return dict(unit=self.unit, key=self.key, pr=self.pr,
                    issues=list(self.issues),
                    classification=self.classification,
                    source=self.source, sample_set=self.sample_set,
                    values=self.values)


@dataclass
class ResearchDataset:
    input_digest: str
    samples: Dict[str, Tuple[Sample, ...]]
    exclusions: Tuple[dict, ...]
    counts: dict

    def unit(self, unit: str) -> Tuple[Sample, ...]:
        return self.samples.get(unit, ())

    def of(self, unit: str, group: Optional[str] = None) -> List[Sample]:
        rows = list(self.unit(unit))
        if group is not None:
            rows = [s for s in rows if s.classification == group]
        return rows

    def by_source(self, unit: str, source: str) -> List[Sample]:
        return [s for s in self.unit(unit) if s.source == source]

    def digest(self) -> str:
        body = dict(
            input_digest=self.input_digest,
            counts=self.counts,
            exclusions=sorted(
                self.exclusions,
                key=lambda d: (d["unit"], d["key"], d["reason"])),
            samples={unit: [s.to_dict() for s in self.samples.get(unit, ())]
                     for unit in UNITS})
        return hashlib.sha256(_canonical(body)).hexdigest()

    def to_dict(self) -> dict:
        return dict(
            input_digest=self.input_digest,
            counts=self.counts,
            exclusions=sorted(self.exclusions,
                              key=lambda d: (d["unit"], d["key"], d["reason"])),
            samples={unit: [s.to_dict() for s in self.samples.get(unit, ())]
                     for unit in UNITS})


def _delta(after, before):
    if after is None or before is None:
        return None
    return after - before


def file_baseline_reason(row) -> str:
    """生产文件变更前基线缺失原因（分别单列，不合并）。"""
    if row.change_type == "ADDED":
        return "ADDED_NO_BEFORE"
    if row.change_type == "DELETED":
        return "DELETED_FILE"
    if row.analysis_status == "AST_ERROR":
        return "AST_ERROR"
    if row.analysis_status == "READ_ERROR":
        return "READ_ERROR"
    if row.before_max_block_cc is None:
        return "NO_BLOCK_CC"
    if row.before_max_function_cc is None:
        return "NO_FUNCTION_CC"
    return "OK"


def file_loc_reason(row) -> str:
    """生产文件变更前行数基线缺失原因（与块 CC 有效性独立，F05.1.1 / REV-10）。"""
    if row.change_type == "ADDED":
        return "ADDED_NO_BEFORE"
    if row.change_type == "DELETED":
        return "DELETED_FILE"
    if row.analysis_status == "AST_ERROR":
        return "AST_ERROR"
    if row.analysis_status == "READ_ERROR":
        return "READ_ERROR"
    if row.before_loc is None:
        return "NO_BEFORE_LOC"
    if row.before_sloc is None:
        return "NO_BEFORE_SLOC"
    return "OK"


def _pr_scope_reason(categories: List[str], has_production: bool) -> str:
    """RQ2/RQ3 PR 级范围排除原因。

    PR 样本资格只按「分类来源=LABEL 且有生产变更」判定；生产变更前基线缺失的 PR
    仍留在样本中，按指标各自报告 n_valid/n_missing，不因某指标缺失整条排除
    （`NO_VALID_BASELINE` 不再作为 PR 样本排除原因，仅作缺失提示 / flags）。
    """
    if not categories:
        return "NO_PRODUCTION_CHANGE"
    if not has_production:
        if all(c == CAT_TEST for c in categories):
            return "TEST_ONLY"
        if all(c == CAT_CONFIGURATION for c in categories):
            return "CONFIG_ONLY"
        if all(c == CAT_DOCUMENTATION for c in categories):
            return "DOC_ONLY"
        return "NO_PRODUCTION_CHANGE"
    return "OK"


def build(input_obj: ResearchInput) -> ResearchDataset:
    exclusions: List[dict] = []
    valid_changesets = []

    # 1. PR 级准入：分类分组 + 分类来源 + 变更集无失败
    for cs in sorted(input_obj.changesets, key=lambda c: c.pr):
        if cs.error_reason:
            exclusions.append(dict(unit="PR", key=f"pr:{cs.pr}",
                                   reason="CHANGESET_ERROR"))
            continue
        if cs.classification not in GROUPS:
            exclusions.append(dict(unit="PR", key=f"pr:{cs.pr}",
                                   reason="CLASSIFICATION_NOT_GROUPED"))
            continue
        if cs.classification_source == SOURCE_KEYWORD_FALLBACK:
            # 关键词回退：敏感性分析样本，不进主分组样本
            exclusions.append(dict(unit="PR", key=f"pr:{cs.pr}",
                                   reason="KEYWORD_FALLBACK_SENSITIVITY"))
            continue
        if cs.classification_source in (SOURCE_MIXED, SOURCE_UNCLASSIFIED,
                                         SOURCE_MANUAL_REVIEW):
            exclusions.append(dict(unit="PR", key=f"pr:{cs.pr}",
                                   reason="MANUAL_REVIEW_CLASSIFICATION"))
            continue
        valid_changesets.append(cs)

    valid_prs = {cs.pr for cs in valid_changesets}
    group_by_pr = {cs.pr: cs.classification for cs in valid_changesets}
    issues_by_pr = {cs.pr: tuple(sorted(set(cs.issues))) for cs in valid_changesets}

    # 先按 PR 汇总文件分层类别，计算范围排除原因（RQ2/RQ3 同源）
    files_by_pr: Dict[int, List[FileRow]] = {}
    for f in sorted(input_obj.files, key=lambda r: (r.pr, r.path, r.old_path)):
        if f.pr in valid_prs:
            files_by_pr.setdefault(f.pr, []).append(f)

    scope_reason_by_pr: Dict[int, str] = {}
    main_changesets = []
    for cs in valid_changesets:
        cats = [f.file_category for f in files_by_pr.get(cs.pr, [])]
        has_prod = CAT_PRODUCTION in cats
        reason = _pr_scope_reason(cats, has_prod)
        scope_reason_by_pr[cs.pr] = reason
        if reason == "OK":
            main_changesets.append(cs)
        else:
            exclusions.append(dict(unit="PR", key=f"pr:{cs.pr}", reason=reason))

    # 2. PR 单位（RQ3 主单位；生产范围指标；纯范围 PR 已排除）
    pr_samples: List[Sample] = []
    for cs in main_changesets:
        pr_samples.append(Sample(
            unit="PR", key=f"pr:{cs.pr}", pr=cs.pr,
            issues=issues_by_pr[cs.pr], classification=cs.classification,
            source=cs.classification_source, sample_set=SET_STRICT_LABEL,
            values=dict(
                issues_count=len(issues_by_pr[cs.pr]),
                merge_strategy=cs.merge_strategy,
                # 全部文本口径（事实保留，非 RQ3 主指标）
                total_files=cs.total_files, total_churn=cs.total_churn,
                # 生产范围（RQ3 主指标）
                production_files=cs.production_files,
                production_added_lines=cs.production_added_lines,
                production_deleted_lines=cs.production_deleted_lines,
                production_churn=cs.production_churn,
                production_changed_functions=cs.production_changed_functions,
                # 测试 / 其他分层
                test_files=cs.test_files, test_churn=cs.test_churn,
                test_changed_functions=cs.test_changed_functions,
                other_files=cs.other_files, other_churn=cs.other_churn,
                # F04 旧口径（参与 AST 分析的 Python 文件数，事实保留）
                changed_files=cs.changed_files,
                changed_functions=cs.changed_functions,
                added_functions=cs.added_functions,
                deleted_functions=cs.deleted_functions,
                matched_functions=cs.matched_functions)))

    # 3. ISSUE 单位（RQ1 三集合）
    issue_samples: List[Sample] = []
    coverage = input_obj.coverage or {}
    issue_to_prs: Dict[int, List[int]] = {}
    for cs in valid_changesets:
        for n in issues_by_pr[cs.pr]:
            issue_to_prs.setdefault(n, []).append(cs.pr)

    def _add_issue_rows(rows: list, sample_set: str):
        for row in rows:
            number = row["number"]
            prs = issue_to_prs.get(number, [])
            if len(set(prs)) > 1:
                exclusions.append(dict(unit="ISSUE", key=f"issue:{number}",
                                       reason="ISSUE_MULTI_PR"))
                continue
            issue_samples.append(Sample(
                unit="ISSUE", key=f"issue:{number}",
                pr=prs[0] if prs else 0, issues=(number,),
                classification=row["classification"],
                source=row["source"], sample_set=sample_set,
                values=dict(has_a_edge=row["has_a_edge"],
                            basis=row["basis"], reason=row["reason"])))

    _add_issue_rows(coverage.get("strict_label", {}).get("issues", []),
                    SET_STRICT_LABEL)
    _add_issue_rows(coverage.get("keyword_fallback", {}).get("issues", []),
                    SET_KEYWORD_FALLBACK)
    _add_issue_rows(coverage.get("manual_review", {}).get("issues", []),
                    SET_MANUAL_REVIEW)

    # 4. FILE 单位（RQ2：仅生产文件进正式分母；其余分层排除）
    main_prs = {cs.pr for cs in main_changesets}
    file_samples: List[Sample] = []
    seen_file: set = set()
    for f in sorted(input_obj.files, key=lambda r: (r.pr, r.path, r.old_path)):
        if f.pr not in valid_prs:
            continue
        key = f"file:{f.pr}:{f.path}"
        if (f.pr, f.path) in seen_file:
            exclusions.append(dict(unit="FILE", key=key,
                                   reason="FILE_DUPLICATE"))
            continue
        seen_file.add((f.pr, f.path))
        if f.file_category != CAT_PRODUCTION:
            exclusions.append(dict(
                unit="FILE", key=key,
                reason=_NON_PRODUCTION_REASON.get(f.file_category,
                                                  "NON_PRODUCTION_OTHER")))
            continue
        reason = file_baseline_reason(f)
        loc_reason = file_loc_reason(f)
        file_samples.append(Sample(
            unit="FILE", key=key, pr=f.pr, issues=issues_by_pr[f.pr],
            classification=group_by_pr[f.pr], source=SOURCE_LABEL,
            sample_set=SET_STRICT_LABEL,
            values=dict(
                path=f.path, old_path=f.old_path, file_category=f.file_category,
                change_type=f.change_type, analysis_status=f.analysis_status,
                added_lines=f.added_lines, deleted_lines=f.deleted_lines,
                before_loc=f.before_loc, after_loc=f.after_loc,
                before_sloc=f.before_sloc, after_sloc=f.after_sloc,
                before_max_block_cc=f.before_max_block_cc,
                before_max_function_cc=f.before_max_function_cc,
                baseline_reason=reason,
                baseline_valid=reason == "OK",
                loc_reason=loc_reason,
                loc_valid=loc_reason == "OK",
                delta_loc=_delta(f.after_loc, f.before_loc),
                delta_sloc=_delta(f.after_sloc, f.before_sloc))))

    # RQ2 PR 样本：范围准入已在上面完成，这里仅按生产文件基线有效集合登记
    production_files_by_pr: Dict[int, List[Sample]] = {}
    for s in file_samples:
        production_files_by_pr.setdefault(s.pr, []).append(s)
    rq2_pr_samples: List[Sample] = []
    for cs in main_changesets:
        prod_files = production_files_by_pr.get(cs.pr, [])
        rq2_pr_samples.append(Sample(
            unit="PR", key=f"pr:{cs.pr}", pr=cs.pr,
            issues=issues_by_pr[cs.pr], classification=cs.classification,
            source=cs.classification_source, sample_set=SET_STRICT_LABEL,
            values=dict(scope="RQ2", production_files=len(prod_files))))

    # 5. FUNCTION 单位：仅 PRODUCTION 文件的函数（F05.1.1 / REV-09）。
    #    测试/文档/配置文件的函数不进入函数级配对与资格门禁；逐函数行仅作
    #    分层描述，不充当独立重复。
    function_samples: List[Sample] = []
    seen_fn: Dict[tuple, int] = {}
    excluded_non_production_functions = 0
    for fn in input_obj.functions:
        if fn.pr not in main_prs:
            continue
        if fn.file_category != CAT_PRODUCTION:
            excluded_non_production_functions += 1
            continue
        base = (fn.pr, fn.path, fn.qualified_name, fn.change_type)
        idx = seen_fn.get(base, 0)
        seen_fn[base] = idx + 1
        key = f"fn:{fn.pr}:{fn.path}:{fn.qualified_name}:{fn.change_type}#{idx}"
        paired_cc = (fn.change_type in PAIRED_FUNCTION_TYPES
                     and fn.before_cc is not None and fn.after_cc is not None)
        paired_loc = (fn.change_type in PAIRED_FUNCTION_TYPES
                      and fn.before_loc is not None and fn.after_loc is not None)
        function_samples.append(Sample(
            unit="FUNCTION", key=key, pr=fn.pr, issues=issues_by_pr[fn.pr],
            classification=group_by_pr[fn.pr], source=SOURCE_LABEL,
            sample_set=SET_STRICT_LABEL,
            values=dict(
                path=fn.path, file_category=fn.file_category,
                qualified_name=fn.qualified_name,
                change_type=fn.change_type, match_method=fn.match_method,
                before_cc=fn.before_cc, after_cc=fn.after_cc,
                delta_cc=_delta(fn.after_cc, fn.before_cc),
                before_loc=fn.before_loc, after_loc=fn.after_loc,
                delta_loc=_delta(fn.after_loc, fn.before_loc),
                before_sloc=fn.before_sloc, after_sloc=fn.after_sloc,
                delta_sloc=_delta(fn.after_sloc, fn.before_sloc),
                text_changed=fn.text_changed, logic_changed=fn.logic_changed,
                unmatched_reason=fn.unmatched_reason,
                paired_cc=paired_cc, paired_loc=paired_loc)))

    samples = {
        "ISSUE": tuple(issue_samples),
        "PR": tuple(pr_samples),
        "FILE": tuple(file_samples),
        "FUNCTION": tuple(function_samples),
    }
    exclusions.sort(key=lambda d: (d["unit"], d["key"], d["reason"]))
    counts = _counts(samples, exclusions, rq2_pr_samples)
    counts["excluded_non_production_functions"] = \
        excluded_non_production_functions
    return ResearchDataset(
        input_digest=input_obj.digest(),
        samples=samples, exclusions=tuple(exclusions), counts=counts)


def _counts(samples: Dict[str, Tuple[Sample, ...]],
            exclusions: List[dict], rq2_pr_samples: List[Sample]) -> dict:
    out = dict(units={}, exclusions={}, total_samples=0)
    for unit in UNITS:
        rows = samples[unit]
        by_group = {g: 0 for g in GROUPS}
        for s in rows:
            by_group[s.classification] = by_group.get(s.classification, 0) + 1
        out["units"][unit] = dict(total=len(rows), by_group=by_group)
        out["total_samples"] += len(rows)
    out["units"]["PR"]["rq2_valid"] = len(rq2_pr_samples)
    for ex in exclusions:
        out["exclusions"][ex["reason"]] = out["exclusions"].get(
            ex["reason"], 0) + 1
    return out
