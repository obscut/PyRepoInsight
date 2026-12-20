"""F03.2 分类规则：Bug Fix / Feature 判定（docs/F03-plan.md §2）。

- 标签优先于关键词：标签命中即定类，关键词仅作旁证或缺失标签时的回退；
- Bug 与 Feature 信号同时出现（含同一 PR 涉及相反类别）→ MIXED 单列复核；
- 否定/预期行为表述（"not a bug"、"working as intended" 等）不推翻标签，
  但置 needs_review；
- 每一条判定都保留 basis 条目（标签名或命中的关键词），供证据行与
  classification_reason 引用，满足「保留每个判断依据」的退出条件。
"""
from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import List

from analysis.models import IssueSnapshot, PullRequestSnapshot

CATEGORY_BUG = "BUG"
CATEGORY_FEATURE = "FEATURE"
CATEGORY_OTHER = "OTHER"
CATEGORY_MIXED = "MIXED"
CATEGORY_UNCLASSIFIED = "UNCLASSIFIED"

EDGE_BUG_FIX = "BUG_FIX"
EDGE_FEATURE = "FEATURE"
EDGE_OTHER = "OTHER"
EDGE_MIXED = "MIXED"
EDGE_UNCLASSIFIED = "UNCLASSIFIED"

BUG_LABELS = {
    "bug", "bugs", "defect", "regression", "bugfix", "bug-fix",
    "type: bug", "type:bug", "kind/bug", "kind: bug",
}
FEATURE_LABELS = {
    "feature", "features", "enhancement", "new feature", "feature request",
    "type: feature", "type:feature", "type: enhancement",
    "kind/feature", "kind/enhancement",
}

BUG_KEYWORDS = (
    "bug", "crash", "crashes", "broken", "error", "errors", "failure",
    "fails", "incorrect", "malfunction", "defect", "regression",
    "does not work", "doesn't work", "not working", "wrong result",
)
FEATURE_KEYWORDS = (
    "feature", "add support", "support for", "implement", "implements",
    "enhancement", "enhance", "new option", "proposal", "request for",
    "should support", "would be nice",
)
OTHER_TITLE_MARKERS = (
    "question", "documentation", "docs", "chore", "ci:", "deps",
)
NEGATION_PHRASES = (
    "not a bug", "no bug", "works as intended", "working as intended",
    "by design", "wontfix", "won't fix", "not an issue",
)


@dataclass
class Classification:
    category: str
    basis: List[dict] = field(default_factory=list)
    needs_review: bool = False


def label_names(snapshot) -> List[str]:
    labels = snapshot.labels or []
    if labels and isinstance(labels[0], dict):
        return [str(l.get("name", "")) for l in labels]
    return [str(l) for l in labels]


def _label_hits(labels: List[str]) -> (List[str], List[str]):
    bug, feature = [], []
    for label in labels:
        key = label.strip().lower()
        if key in BUG_LABELS:
            bug.append(label)
        elif key in FEATURE_LABELS:
            feature.append(label)
    return bug, feature


def _keyword_hits(text: str) -> (List[str], List[str]):
    lowered = (text or "").lower()
    bug = [kw for kw in BUG_KEYWORDS if re.search(r"\b" + re.escape(kw) + r"\b", lowered)]
    feature = [kw for kw in FEATURE_KEYWORDS if re.search(r"\b" + re.escape(kw) + r"\b", lowered)]
    return bug, feature


def _has_negation(text: str) -> bool:
    lowered = (text or "").lower()
    return any(phrase in lowered for phrase in NEGATION_PHRASES)


def _fallback_category(title: str, body: str) -> (str, List[dict]):
    if (re.match(r"^\s*(?:(?:version|release)\s+v?\d|changelog\b|docs?\b|documentation\b|question\b|chore\b|ci:|deps\b)", title or "", re.I)
            or _has_negation(f"{title}\n{body}")):
        return CATEGORY_OTHER, [{"source": "marker", "value": "非功能类标题或否定表述，禁止关键词回退"}]
    bug_kw, feature_kw = _keyword_hits(f"{title}\n{body}")
    if bug_kw and feature_kw:
        return CATEGORY_MIXED, [
            {"source": "keyword", "value": kw, "role": "bug"} for kw in bug_kw
        ] + [
            {"source": "keyword", "value": kw, "role": "feature"} for kw in feature_kw
        ]
    if bug_kw:
        return CATEGORY_BUG, [
            {"source": "keyword", "value": kw, "role": "bug"} for kw in bug_kw]
    if feature_kw:
        return CATEGORY_FEATURE, [
            {"source": "keyword", "value": kw, "role": "feature"} for kw in feature_kw]
    lowered_title = (title or "").lower()
    if any(marker in lowered_title for marker in OTHER_TITLE_MARKERS):
        return CATEGORY_OTHER, [
            {"source": "marker", "value": "标题含非功能类标记"}]
    return CATEGORY_UNCLASSIFIED, [
        {"source": "marker", "value": "无标签且无关键词命中"}]


def classify_issue(issue: IssueSnapshot) -> Classification:
    """Issue 级分类：标签优先，缺失时关键词回退，否定表述置复核。"""
    labels = label_names(issue)
    bug_labels, feature_labels = _label_hits(labels)
    if bug_labels and feature_labels:
        return Classification(
            category=CATEGORY_MIXED,
            basis=[{"source": "label", "value": l, "role": "bug"} for l in bug_labels]
                  + [{"source": "label", "value": l, "role": "feature"} for l in feature_labels],
            needs_review=True)
    if bug_labels or feature_labels:
        category = CATEGORY_BUG if bug_labels else CATEGORY_FEATURE
        hits = bug_labels or feature_labels
        role = "bug" if bug_labels else "feature"
        basis = [{"source": "label", "value": l, "role": role} for l in hits]
        negated = _has_negation(f"{issue.title}\n{issue.body}")
        if negated:
            basis.append({"source": "marker", "value": "正文含否定/预期行为表述"})
        return Classification(category=category, basis=basis, needs_review=negated)
    category, basis = _fallback_category(issue.title, issue.body)
    return Classification(
        category=category, basis=basis,
        needs_review=category in (CATEGORY_MIXED, CATEGORY_OTHER))


def classify_edge(issue: IssueSnapshot, pr: PullRequestSnapshot,
                  issue_class: Classification) -> Classification:
    """链路级分类：Issue 定类为准，PR 侧相反类别信号 → MIXED 单列复核。

    仅 PR 标签与 PR 标题关键词参与冲突判定（PR 正文噪声大，
    如 bugfix 里出现 "implement" 属正常表述，不据此判 Feature）。
    """
    if issue_class.category in (CATEGORY_MIXED, CATEGORY_UNCLASSIFIED):
        return Classification(
            category=EDGE_MIXED if issue_class.category == CATEGORY_MIXED
            else EDGE_UNCLASSIFIED,
            basis=list(issue_class.basis),
            needs_review=True)

    pr_bug_labels, pr_feature_labels = _label_hits(label_names(pr))
    pr_bug_kw, pr_feature_kw = _keyword_hits(pr.title or "")
    basis = list(issue_class.basis)

    if issue_class.category == CATEGORY_BUG:
        if pr_feature_labels:
            basis += [{"source": "label", "value": l, "role": "feature",
                       "side": "pr"} for l in pr_feature_labels]
            return Classification(category=EDGE_MIXED, basis=basis,
                                  needs_review=True)
        if pr_bug_labels or pr_bug_kw:
            basis.append({"source": "marker",
                          "value": "PR 侧含 bug 修复信号，与 Issue 一致"})
        return Classification(category=EDGE_BUG_FIX, basis=basis,
                              needs_review=issue_class.needs_review)

    if issue_class.category == CATEGORY_FEATURE:
        if pr_bug_labels:
            basis += [{"source": "label", "value": l, "role": "bug",
                       "side": "pr"} for l in pr_bug_labels]
            return Classification(category=EDGE_MIXED, basis=basis,
                                  needs_review=True)
        if pr_feature_kw:
            basis.append({"source": "marker",
                          "value": "PR 侧含功能类信号，与 Issue 一致"})
        return Classification(category=EDGE_FEATURE, basis=basis,
                              needs_review=issue_class.needs_review)

    # OTHER：文档/问题类 Issue 的链路不做 Bug Fix 推断
    return Classification(category=EDGE_OTHER, basis=basis,
                          needs_review=issue_class.needs_review)
