"""F05.1 研究输入冻结与准入（docs/F05-plan.md §2、docs/F05.1-method-revision.md）。

F05 只读消费 F04 冻结结果（ChangeAnalysisRun SUCCESS）与 F03 冻结覆盖率事实，
不联网、不回写 F02/F03/F04 任何表，不修改本地 Git。

数据契约 F05-input-2（与合成数据夹具共用 from_dict / to_dict）：
- 元信息：trace_run / collection_run / change_run / repository /
  f03_rule_version / f04_rule_version / f04_input_digest / git_anchor_sha /
  tool_versions / audit（人工盲审状态）/ coverage（RQ1 三集合事实）；
- 三张行表：changesets（PR 级）、files（文件级）、functions（函数级）。

RQ1 样本三集合（B1）：
- STRICT_LABEL：仅「当前采集快照标签命中 BUG_LABELS / FEATURE_LABELS」，
  主分析口径；不含关键词回退；
- KEYWORD_FALLBACK：仅关键词回退判定，独立分母/分子，仅作敏感性分析；
- MANUAL_REVIEW：混合 / 否定表述 / 无信号，需人工复核。
标签口径只是快照标签，不冒充历史窗口内的标签状态。

准入（整批级，失败抛 ResearchInputError 带机器可读原因码）：
- ChangeAnalysisRun 必须存在且 state == SUCCESS；
- TraceRun.state 必须为 SUCCESS；mode != RESEARCH（DIAGNOSTIC）不进主统计。
旧规则版本运行允许只读回放/工程校验，但不得进入主统计（资格层判定，B2）。
"""
from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass, field
from typing import Optional

from analysis.models import ChangeAnalysisRun, IssuePREdge, IssueSnapshot, TraceRun
from core import trace_eligibility
from core.file_category import RULE_VERSION as FILE_CATEGORY_RULE_VERSION
from core.trace_classify import (
    BUG_LABELS, FEATURE_LABELS, CATEGORY_BUG, CATEGORY_FEATURE, CATEGORY_MIXED,
    classify_issue, label_names,
)

RULE_VERSION = "F05/1.2"
INPUT_SCHEMA = "F05-input-2"

# 分类来源（B1）：标签命中 / 关键词回退 / 混合信号 / 无信号 / 需人工复核
SOURCE_LABEL = "LABEL"
SOURCE_KEYWORD_FALLBACK = "KEYWORD_FALLBACK"
SOURCE_MIXED = "MIXED"
SOURCE_UNCLASSIFIED = "UNCLASSIFIED"
SOURCE_MANUAL_REVIEW = "MANUAL_REVIEW"
CLASSIFICATION_SOURCES = (
    SOURCE_LABEL, SOURCE_KEYWORD_FALLBACK, SOURCE_MIXED,
    SOURCE_UNCLASSIFIED, SOURCE_MANUAL_REVIEW,
)

# 三集合名（RQ1）
SET_STRICT_LABEL = "STRICT_LABEL"
SET_KEYWORD_FALLBACK = "KEYWORD_FALLBACK"
SET_MANUAL_REVIEW = "MANUAL_REVIEW"


class ResearchInputError(Exception):
    """研究输入准入失败（机器可读原因码）。"""

    def __init__(self, reason: str, message: str):
        super().__init__(f"[{reason}] {message}")
        self.reason = reason
        self.message = message


def canonical_bytes(obj) -> bytes:
    """规范化 JSON 字节：键排序、无额外空白、UTF-8。"""
    return json.dumps(obj, sort_keys=True, separators=(",", ":"),
                      ensure_ascii=False).encode("utf-8")


def digest_of(obj) -> str:
    return hashlib.sha256(canonical_bytes(obj)).hexdigest()


# ----------------------------------------------------------------------
# Issue 分类来源判定（B1）
# ----------------------------------------------------------------------
def _label_set(issue) -> set:
    return {str(l).strip().lower() for l in label_names(issue)}


def classify_issue_source(issue) -> dict:
    """判定单个 Issue 的业务分类与分类来源（不做样本筛选，只保留事实）。

    返回：
      classification: BUG_FIX / FEATURE / MIXED / OTHER / UNCLASSIFIED
      source: LABEL / KEYWORD_FALLBACK / MIXED / MANUAL_REVIEW / UNCLASSIFIED
      basis: [{source, value, role}] 分类依据（可回溯）
      needs_review: 是否需人工复核（混合 / 否定表述）
    """
    labels = _label_set(issue)
    bug_label = sorted(labels & BUG_LABELS)
    feat_label = sorted(labels & FEATURE_LABELS)
    cls = classify_issue(issue)
    basis = [dict(b) for b in cls.basis]
    negated = any(
        phrase in f"{issue.title}\n{issue.body}".lower()
        for phrase in (
            "not a bug", "no bug", "works as intended", "working as intended",
            "by design", "wontfix", "won't fix", "not an issue",
        ))

    if bug_label and feat_label:
        return dict(classification="MIXED", source=SOURCE_MIXED, basis=basis,
                    needs_review=True)
    if bug_label:
        source = SOURCE_LABEL
        classification = "BUG_FIX"
    elif feat_label:
        source = SOURCE_LABEL
        classification = "FEATURE"
    elif cls.category == CATEGORY_BUG:
        source = SOURCE_KEYWORD_FALLBACK
        classification = "BUG_FIX"
    elif cls.category == CATEGORY_FEATURE:
        source = SOURCE_KEYWORD_FALLBACK
        classification = "FEATURE"
    elif cls.category == CATEGORY_MIXED:
        return dict(classification="MIXED", source=SOURCE_MIXED, basis=basis,
                    needs_review=True)
    else:
        source = SOURCE_MANUAL_REVIEW if (negated or cls.needs_review) \
            else SOURCE_UNCLASSIFIED
        classification = cls.category or "UNCLASSIFIED"

    if negated:
        return dict(classification=classification, source=SOURCE_MANUAL_REVIEW,
                    basis=basis, needs_review=True)
    return dict(classification=classification, source=source, basis=basis,
                needs_review=cls.needs_review)


# ----------------------------------------------------------------------
# 行契约（纯数据，无 Django 依赖）
# ----------------------------------------------------------------------
@dataclass(frozen=True)
class ChangesetRow:
    pr: int
    issues: tuple
    classification: str
    classification_source: str
    merge_strategy: str
    changed_files: int
    added_lines: int
    deleted_lines: int
    churn: int
    changed_functions: int
    added_functions: int
    deleted_functions: int
    matched_functions: int
    # F04.1 分层聚合（全部文本 / 生产 / 测试 / 其他）
    total_files: int = 0
    total_churn: int = 0
    production_files: int = 0
    production_added_lines: int = 0
    production_deleted_lines: int = 0
    production_churn: int = 0
    production_changed_functions: int = 0
    test_files: int = 0
    test_churn: int = 0
    test_changed_functions: int = 0
    other_files: int = 0
    other_churn: int = 0
    issue_sources: dict = field(default_factory=dict)
    error_reason: str = ""

    def to_dict(self) -> dict:
        return dict(
            pr=self.pr, issues=list(self.issues),
            classification=self.classification,
            classification_source=self.classification_source,
            merge_strategy=self.merge_strategy,
            changed_files=self.changed_files,
            added_lines=self.added_lines, deleted_lines=self.deleted_lines,
            churn=self.churn, changed_functions=self.changed_functions,
            added_functions=self.added_functions,
            deleted_functions=self.deleted_functions,
            matched_functions=self.matched_functions,
            total_files=self.total_files, total_churn=self.total_churn,
            production_files=self.production_files,
            production_added_lines=self.production_added_lines,
            production_deleted_lines=self.production_deleted_lines,
            production_churn=self.production_churn,
            production_changed_functions=self.production_changed_functions,
            test_files=self.test_files, test_churn=self.test_churn,
            test_changed_functions=self.test_changed_functions,
            other_files=self.other_files, other_churn=self.other_churn,
            issue_sources=self.issue_sources,
            error_reason=self.error_reason or "")

    @classmethod
    def from_dict(cls, d: dict) -> "ChangesetRow":
        return cls(
            pr=int(d["pr"]), issues=tuple(int(x) for x in (d.get("issues") or [])),
            classification=d.get("classification") or "",
            classification_source=d.get("classification_source") or SOURCE_UNCLASSIFIED,
            merge_strategy=d.get("merge_strategy") or "UNKNOWN",
            changed_files=int(d.get("changed_files") or 0),
            added_lines=int(d.get("added_lines") or 0),
            deleted_lines=int(d.get("deleted_lines") or 0),
            churn=int(d.get("churn") or 0),
            changed_functions=int(d.get("changed_functions") or 0),
            added_functions=int(d.get("added_functions") or 0),
            deleted_functions=int(d.get("deleted_functions") or 0),
            matched_functions=int(d.get("matched_functions") or 0),
            total_files=int(d.get("total_files") or 0),
            total_churn=int(d.get("total_churn") or 0),
            production_files=int(d.get("production_files") or 0),
            production_added_lines=int(d.get("production_added_lines") or 0),
            production_deleted_lines=int(d.get("production_deleted_lines") or 0),
            production_churn=int(d.get("production_churn") or 0),
            production_changed_functions=int(d.get("production_changed_functions") or 0),
            test_files=int(d.get("test_files") or 0),
            test_churn=int(d.get("test_churn") or 0),
            test_changed_functions=int(d.get("test_changed_functions") or 0),
            other_files=int(d.get("other_files") or 0),
            other_churn=int(d.get("other_churn") or 0),
            issue_sources=dict(d.get("issue_sources") or {}),
            error_reason=d.get("error_reason") or "")


@dataclass(frozen=True)
class FileRow:
    pr: int
    path: str
    old_path: str
    file_category: str
    change_type: str
    analysis_status: str
    added_lines: int = 0
    deleted_lines: int = 0
    before_loc: Optional[int] = None
    after_loc: Optional[int] = None
    before_sloc: Optional[int] = None
    after_sloc: Optional[int] = None
    before_max_block_cc: Optional[int] = None
    before_max_function_cc: Optional[int] = None

    def to_dict(self) -> dict:
        return dict(
            pr=self.pr, path=self.path, old_path=self.old_path,
            file_category=self.file_category, change_type=self.change_type,
            analysis_status=self.analysis_status,
            added_lines=self.added_lines, deleted_lines=self.deleted_lines,
            before_loc=self.before_loc, after_loc=self.after_loc,
            before_sloc=self.before_sloc, after_sloc=self.after_sloc,
            before_max_block_cc=self.before_max_block_cc,
            before_max_function_cc=self.before_max_function_cc)

    @classmethod
    def from_dict(cls, d: dict) -> "FileRow":
        return cls(
            pr=int(d["pr"]), path=d["path"],
            old_path=d.get("old_path") or "",
            file_category=d.get("file_category") or "OTHER",
            change_type=d.get("change_type") or "",
            analysis_status=d.get("analysis_status") or "",
            added_lines=int(d.get("added_lines") or 0),
            deleted_lines=int(d.get("deleted_lines") or 0),
            before_loc=d.get("before_loc"), after_loc=d.get("after_loc"),
            before_sloc=d.get("before_sloc"), after_sloc=d.get("after_sloc"),
            before_max_block_cc=d.get("before_max_block_cc"),
            before_max_function_cc=d.get("before_max_function_cc"))


@dataclass(frozen=True)
class FunctionRow:
    pr: int
    path: str
    file_category: str
    qualified_name: str
    change_type: str
    match_method: str
    before_cc: Optional[int] = None
    after_cc: Optional[int] = None
    before_loc: Optional[int] = None
    after_loc: Optional[int] = None
    before_sloc: Optional[int] = None
    after_sloc: Optional[int] = None
    text_changed: Optional[bool] = None
    logic_changed: Optional[bool] = None
    unmatched_reason: str = ""

    def to_dict(self) -> dict:
        return dict(
            pr=self.pr, path=self.path, file_category=self.file_category,
            qualified_name=self.qualified_name,
            change_type=self.change_type, match_method=self.match_method,
            before_cc=self.before_cc, after_cc=self.after_cc,
            before_loc=self.before_loc, after_loc=self.after_loc,
            before_sloc=self.before_sloc, after_sloc=self.after_sloc,
            text_changed=self.text_changed, logic_changed=self.logic_changed,
            unmatched_reason=self.unmatched_reason)

    @classmethod
    def from_dict(cls, d: dict) -> "FunctionRow":
        return cls(
            pr=int(d["pr"]), path=d["path"],
            file_category=d.get("file_category") or "OTHER",
            qualified_name=d["qualified_name"],
            change_type=d.get("change_type") or "",
            match_method=d.get("match_method") or "UNMATCHED",
            before_cc=d.get("before_cc"), after_cc=d.get("after_cc"),
            before_loc=d.get("before_loc"), after_loc=d.get("after_loc"),
            before_sloc=d.get("before_sloc"), after_sloc=d.get("after_sloc"),
            text_changed=d.get("text_changed"), logic_changed=d.get("logic_changed"),
            unmatched_reason=d.get("unmatched_reason") or "")


@dataclass(frozen=True)
class ResearchInput:
    trace_run: int
    collection_run: int
    change_run: int
    repository: str
    f03_rule_version: str
    f04_rule_version: str
    f04_input_digest: str
    git_anchor_sha: str
    tool_versions: dict = field(default_factory=dict)
    audit: dict = field(default_factory=dict)
    coverage: Optional[dict] = None
    changesets: tuple = ()
    files: tuple = ()
    functions: tuple = ()
    schema: str = INPUT_SCHEMA

    # ------------------------------------------------------------------
    def to_dict(self) -> dict:
        return dict(
            schema=self.schema,
            trace_run=self.trace_run, collection_run=self.collection_run,
            change_run=self.change_run, repository=self.repository,
            f03_rule_version=self.f03_rule_version,
            f04_rule_version=self.f04_rule_version,
            f04_input_digest=self.f04_input_digest,
            git_anchor_sha=self.git_anchor_sha,
            tool_versions=self.tool_versions, audit=self.audit,
            coverage=self.coverage,
            changesets=[r.to_dict() for r in self.changesets],
            files=[r.to_dict() for r in self.files],
            functions=[r.to_dict() for r in self.functions])

    @classmethod
    def from_dict(cls, d: dict) -> "ResearchInput":
        if d.get("schema") != INPUT_SCHEMA:
            raise ResearchInputError(
                "INPUT_SCHEMA_UNSUPPORTED",
                f"输入 schema {d.get('schema')!r} 不是 {INPUT_SCHEMA}")
        return cls(
            trace_run=int(d["trace_run"]), collection_run=int(d["collection_run"]),
            change_run=int(d["change_run"]), repository=d["repository"],
            f03_rule_version=d.get("f03_rule_version") or "",
            f04_rule_version=d.get("f04_rule_version") or "",
            f04_input_digest=d.get("f04_input_digest") or "",
            git_anchor_sha=d.get("git_anchor_sha") or "",
            tool_versions=dict(d.get("tool_versions") or {}),
            audit=dict(d.get("audit") or {}),
            coverage=d.get("coverage"),
            changesets=tuple(ChangesetRow.from_dict(x)
                             for x in d.get("changesets") or []),
            files=tuple(FileRow.from_dict(x) for x in d.get("files") or []),
            functions=tuple(FunctionRow.from_dict(x)
                            for x in d.get("functions") or []))

    def digest(self) -> str:
        return digest_of(self.to_dict())


# ----------------------------------------------------------------------
# F03 覆盖率（RQ1）事实：三集合同源重算，只读
# ----------------------------------------------------------------------
def _in_window(issue, w_start, w_end) -> bool:
    if not issue.created_at and (w_start or w_end):
        return False
    if w_start and issue.created_at and issue.created_at < w_start:
        return False
    if w_end and issue.created_at and issue.created_at >= w_end:
        return False
    return True


def coverage_from_trace(trace_run: TraceRun) -> dict:
    """RQ1 三集合覆盖率事实（B1）。

    - STRICT_LABEL：快照标签命中 Bug/Feature 标签字典；
    - KEYWORD_FALLBACK：仅关键词回退判定（独立分母/分子，敏感性分析）；
    - MANUAL_REVIEW：混合 / 否定 / 无信号，需人工复核。
    标签为采集快照标签，不推断历史窗口内的标签状态。
    """
    run = trace_run.collection_run
    w_start, w_end = run.window_start, run.window_end

    a_edge_issues: set = set()
    for edge in IssuePREdge.objects.filter(run=trace_run):
        if edge.grade == "A" and not edge.revoked:
            a_edge_issues.add(edge.issue_snapshot.number)

    strict, keyword, manual = [], [], []
    for issue in IssueSnapshot.objects.filter(run=run, is_pull_request=False):
        if not _in_window(issue, w_start, w_end):
            continue
        verdict = classify_issue_source(issue)
        row = dict(
            number=issue.number, classification=verdict["classification"],
            source=verdict["source"], has_a_edge=issue.number in a_edge_issues,
            basis=verdict["basis"],
            reason="needs_review" if verdict["needs_review"] else "")
        if verdict["source"] == SOURCE_LABEL:
            strict.append(row)
        elif verdict["source"] == SOURCE_KEYWORD_FALLBACK:
            keyword.append(row)
        else:
            manual.append(row)

    cov = getattr(run, "coverage", None)
    population_complete = bool(cov and cov.population_complete)
    coverage_reported = (trace_run.mode == "RESEARCH" and population_complete)

    def _block(rows: list) -> dict:
        denom = len(rows)
        num = sum(1 for r in rows if r["has_a_edge"])
        by_group = {}
        for group in ("BUG_FIX", "FEATURE"):
            grow = [r for r in rows if r["classification"] == group]
            gnum = sum(1 for r in grow if r["has_a_edge"])
            by_group[group] = dict(
                denominator=len(grow), numerator=gnum,
                coverage=round(gnum / len(grow), 4)
                if (coverage_reported and len(grow) > 0) else None)
        return dict(
            denominator=denom, numerator=num,
            coverage=round(num / denom, 4) if (coverage_reported and denom > 0) else None,
            coverage_reported=coverage_reported and denom > 0,
            by_group=by_group, issues=rows)

    return dict(
        time_semantics=("标签为采集快照时留存的标签；不重建、不冒充历史窗口内"
                        "该 Issue 的标签状态"),
        strict_label=_block(strict),
        keyword_fallback=_block(keyword),
        manual_review=dict(count=len(manual), issues=manual))


# ----------------------------------------------------------------------
# 准入与加载
# ----------------------------------------------------------------------
def load(change_run_id: int) -> ResearchInput:
    """从 F04 冻结运行加载研究输入（只读；准入失败抛 ResearchInputError）。"""
    change_run = ChangeAnalysisRun.objects.select_related(
        "trace_run__collection_run__repository").filter(
        pk=change_run_id).first()
    if change_run is None:
        raise ResearchInputError(
            "CHANGE_RUN_NOT_FOUND", f"F04 运行 {change_run_id} 不存在")
    if change_run.state != "SUCCESS":
        raise ResearchInputError(
            "CHANGE_RUN_NOT_SUCCESS",
            f"F04 运行 {change_run_id} 状态为 {change_run.state}，仅 SUCCESS 可进入研究")
    trace_run = change_run.trace_run
    if trace_run.mode != "RESEARCH":
        raise ResearchInputError(
            "TRACE_RUN_NOT_RESEARCH",
            f"TraceRun {trace_run.pk} mode={trace_run.mode}，DIAGNOSTIC 不进主统计")
    if trace_run.state != "SUCCESS":
        raise ResearchInputError(
            "TRACE_RUN_NOT_SUCCESS",
            f"TraceRun {trace_run.pk} 状态为 {trace_run.state}，仅 SUCCESS 可进入研究")

    # 分类来源：只取 F03 A 级未撤销边；按 Issue 聚合后回填 PR。
    # 关联可信度（A 级）/ 业务分类 / 研究资格三概念分离：这里只回填前两者，
    # 研究资格由资格层（research_qualification）与数据集层判定。
    issues_by_pr: dict = {}
    source_by_issue: dict = {}
    edge_class_by_issue: dict = {}
    for edge in IssuePREdge.objects.filter(
            run=trace_run, grade="A", revoked=False).select_related(
            "pr_snapshot", "issue_snapshot"):
        issues_by_pr.setdefault(edge.pr_snapshot.number, set()).add(
            edge.issue_snapshot.number)
        edge_class_by_issue[edge.issue_snapshot.number] = edge.classification
    # Issue 级分类来源（快照标签 vs 关键词回退 vs 混合/复核）
    for issue in IssueSnapshot.objects.filter(run=trace_run.collection_run):
        verdict = classify_issue_source(issue)
        source_by_issue[issue.number] = verdict

    changesets = []
    for cs in change_run.changesets.all().order_by("pr_number"):
        issue_nums = tuple(sorted(issues_by_pr.get(
            cs.pr_number,
            {int(x) for x in (cs.issue_numbers or [])})))
        issue_sources = {
            str(n): source_by_issue[n]["source"] for n in issue_nums
            if n in source_by_issue}
        # PR 分类聚合：优先 F03 边分类；同 PR 多 Issue 分类不一致记 MIXED；
        # 来源聚合：含关键词回退即标 MIXED_SOURCE（标签 + 回退混合）。
        classes = {edge_class_by_issue.get(n) or source_by_issue[n]["classification"]
                   for n in issue_nums if n in source_by_issue}
        sources = {source_by_issue[n]["source"] for n in issue_nums
                   if n in source_by_issue}
        if len(classes) == 1:
            classification = next(iter(classes))
        elif len(classes) > 1:
            classification = "MIXED"
        else:
            classification = "UNCLASSIFIED"
        if sources == {SOURCE_LABEL}:
            classification_source = SOURCE_LABEL
        elif sources == {SOURCE_KEYWORD_FALLBACK}:
            classification_source = SOURCE_KEYWORD_FALLBACK
        elif not sources:
            classification_source = SOURCE_UNCLASSIFIED
        else:
            classification_source = SOURCE_MIXED
        changesets.append(ChangesetRow(
            pr=cs.pr_number, issues=issue_nums,
            classification=classification,
            classification_source=classification_source,
            merge_strategy=cs.merge_strategy,
            changed_files=cs.changed_files,
            added_lines=cs.added_lines, deleted_lines=cs.deleted_lines,
            churn=cs.churn, changed_functions=cs.changed_functions,
            added_functions=cs.added_functions,
            deleted_functions=cs.deleted_functions,
            matched_functions=cs.matched_functions,
            total_files=cs.total_files, total_churn=cs.total_churn,
            production_files=cs.production_files,
            production_added_lines=cs.production_added_lines,
            production_deleted_lines=cs.production_deleted_lines,
            production_churn=cs.production_churn,
            production_changed_functions=cs.production_changed_functions,
            test_files=cs.test_files, test_churn=cs.test_churn,
            test_changed_functions=cs.test_changed_functions,
            other_files=cs.other_files, other_churn=cs.other_churn,
            issue_sources=issue_sources,
            error_reason=cs.error_reason or ""))

    files = tuple(
        FileRow(
            pr=fc.changeset.pr_number, path=fc.path, old_path=fc.old_path or "",
            file_category=fc.file_category, change_type=fc.change_type,
            analysis_status=fc.analysis_status,
            added_lines=fc.added_lines, deleted_lines=fc.deleted_lines,
            before_loc=fc.before_loc, after_loc=fc.after_loc,
            before_sloc=fc.before_sloc, after_sloc=fc.after_sloc,
            before_max_block_cc=fc.before_max_block_cc,
            before_max_function_cc=fc.before_max_function_cc)
        for fc in _iter_files(change_run))
    functions = tuple(
        FunctionRow(
            pr=fn.file.changeset.pr_number, path=fn.file.path,
            file_category=fn.file.file_category,
            qualified_name=fn.qualified_name, change_type=fn.change_type,
            match_method=fn.match_method,
            before_cc=fn.before_cc, after_cc=fn.after_cc,
            before_loc=fn.before_loc, after_loc=fn.after_loc,
            before_sloc=fn.before_sloc, after_sloc=fn.after_sloc,
            text_changed=fn.text_changed, logic_changed=fn.logic_changed,
            unmatched_reason=fn.unmatched_reason or "")
        for fn in _iter_functions(change_run))

    anchor_sha = (trace_run.git_anchor or "").rpartition("@")[2]
    audit = dict(
        audit_status=trace_run.audit_status,
        audit_reviewer=trace_run.audit_reviewer or "",
        audit_sample_count=trace_run.audit_sample_count,
        audit_correct_count=trace_run.audit_correct_count,
        audit_notes=trace_run.audit_notes or "")
    return ResearchInput(
        trace_run=trace_run.pk,
        collection_run=trace_run.collection_run_id,
        change_run=change_run.pk,
        repository=trace_run.collection_run.repository.slug,
        f03_rule_version=trace_run.rule_version,
        f04_rule_version=change_run.rule_version,
        f04_input_digest=change_run.input_digest,
        git_anchor_sha=anchor_sha,
        tool_versions=dict(change_run.tool_versions or {}),
        audit=audit,
        coverage=coverage_from_trace(trace_run),
        changesets=tuple(changesets),
        files=files, functions=functions)


def _iter_files(change_run):
    from analysis.models import FileChange
    return FileChange.objects.filter(
        changeset__run=change_run).select_related("changeset").order_by(
        "changeset__pr_number", "path", "old_path", "pk")


def _iter_functions(change_run):
    from analysis.models import FunctionChange
    return FunctionChange.objects.filter(
        file__changeset__run=change_run).select_related(
        "file", "file__changeset").order_by(
        "file__changeset__pr_number", "file__path",
        "qualified_name", "change_type", "pk")


# 供资格层复用的规则版本快照（只读）
def rule_version_snapshot() -> dict:
    return dict(
        eligibility=trace_eligibility.RULE_VERSION,
        file_category=FILE_CATEGORY_RULE_VERSION,
        f05_input=INPUT_SCHEMA)
