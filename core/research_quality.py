"""F05.5 缺失、偏差与完整性评估（B2/B3，docs/F05.1-method-revision.md §7）。

对数据集与指标做只读体检，输出机器可读 flags：
- 缺失率：按 (单位, 指标) 统计 n_total / n_valid / n_missing / missing_rate；
- 样本损失：dataset.exclusions 按原因汇总；文件分层类别分布；
  函数 change_type / match_method 分布；
- 偏差提示：单仓库、缺组、多 Issue PR、高缺失率（> 阈值）、AST/READ 失败、
  函数歧义未匹配、旧版本回放、盲审未完成、关键词回退样本、纯范围 PR。

质量评估只给事实与告警，不改写数据、不填补缺失。
"""
from __future__ import annotations

from collections import Counter
from typing import Optional

from core.research_dataset import (
    GROUP_BUG, GROUP_FEATURE, GROUPS, ResearchDataset,
)
from core.research_input import ResearchInput
from core.research_metrics import MetricsResult, METRICS

MISSING_RATE_THRESHOLD = 0.20


def _missing_block(metrics: MetricsResult, unit: str, metric: str) -> dict:
    total = valid = 0
    for _group, value in metrics.series(unit, metric):
        total += 1
        if value is not None:
            valid += 1
    return dict(n_total=total, n_valid=valid, n_missing=total - valid,
                missing_rate=round((total - valid) / total, 4) if total else None)


def _metric_pairs() -> list:
    out = []
    for name, m in METRICS.items():
        if m.unit == "FUNCTION" and name not in ("delta_cc", "delta_loc"):
            continue
        out.append((m.unit, name))
    return out


def assess(input_obj: ResearchInput, dataset: ResearchDataset,
           metrics: MetricsResult,
           *, missing_threshold: float = MISSING_RATE_THRESHOLD,
           qualification: Optional[dict] = None) -> dict:
    flags = []

    # 1. 缺失率
    missing = {}
    for unit, metric in _metric_pairs():
        block = _missing_block(metrics, unit, metric)
        missing[f"{unit}.{metric}"] = block
        rate = block["missing_rate"]
        if rate is not None and rate > missing_threshold and block["n_total"]:
            flags.append(dict(
                code=f"HIGH_MISSING_RATE:{unit}.{metric}",
                detail=f"缺失率 {rate:.2%} > {missing_threshold:.0%}，"
                       f"{block['n_missing']}/{block['n_total']} 缺失"))

    # 2. 样本损失：排除原因
    exclusions = dict(Counter(e["reason"] for e in dataset.exclusions))
    if exclusions.get("ISSUE_MULTI_PR", 0):
        flags.append(dict(
            code="ISSUE_MULTI_PR_EXCLUDED",
            detail=f"{exclusions['ISSUE_MULTI_PR']} 个 Issue 出现在多个 PR，"
                   "已按唯一性冲突排除"))

    keyword_n = exclusions.get("KEYWORD_FALLBACK_SENSITIVITY", 0)
    if keyword_n:
        flags.append(dict(
            code="KEYWORD_FALLBACK_SAMPLES",
            detail=f"{keyword_n} 个 PR 仅由关键词回退分类，列入敏感性分析，"
                   "不进主分组样本"))

    pure_scope = {k: exclusions.get(k, 0) for k in (
        "TEST_ONLY", "CONFIG_ONLY", "DOC_ONLY", "NO_PRODUCTION_CHANGE")}
    if any(pure_scope.values()):
        flags.append(dict(
            code="PURE_SCOPE_PRS",
            detail="纯测试/纯配置/纯文档/无生产变更 PR 已按资格排除："
                   + ", ".join(f"{k}={v}" for k, v in pure_scope.items() if v)))

    # 生产 PR 变更前基线缺失（不整条排除，按指标报 n_valid/n_missing）
    baseline_missing = [r["pr"] for r in metrics.pr_rows
                        if not r.get("has_before_baseline")]
    if baseline_missing:
        flags.append(dict(
            code="NO_VALID_BASELINE_PRS",
            detail=f"{len(baseline_missing)} 个生产 PR 缺变更前基线："
                   f"{baseline_missing}；相关指标记缺失，不填 0"))

    # 3. 文件分层与函数分布
    file_categories = dict(Counter(s.values.get("file_category")
                                   for s in dataset.of("FILE")))
    file_status = dict(Counter(s.values.get("analysis_status")
                               for s in dataset.of("FILE")))
    fn_change = dict(Counter(s.values.get("change_type")
                             for s in dataset.of("FUNCTION")))
    fn_match = dict(Counter(s.values.get("match_method")
                            for s in dataset.of("FUNCTION")))
    bad_files = sum(file_status.get(k, 0)
                    for k in ("READ_ERROR", "AST_ERROR"))
    if bad_files:
        flags.append(dict(
            code="ANALYSIS_ERROR_FILES",
            detail=f"READ_ERROR/AST_ERROR 文件 {bad_files} 个，相关度量缺失"))
    if fn_change.get("UNMATCHED", 0):
        flags.append(dict(
            code="UNMATCHED_FUNCTIONS",
            detail=f"UNMATCHED 函数 {fn_change['UNMATCHED']} 个（歧义不推断），"
                   "不参与配对统计"))

    # 4. 分组与偏差提示
    pr_by_group = {g: len(dataset.of("PR", g)) for g in GROUPS}
    for g in GROUPS:
        if pr_by_group[g] == 0:
            flags.append(dict(code=f"NO_{g}_SAMPLES",
                              detail=f"PR 单位 {g} 组样本数为 0，无法做组间比较"))
    multi_issue = [r for r in metrics.pr_rows if len(r["issues"]) > 1]
    if multi_issue:
        flags.append(dict(
            code="MULTI_ISSUE_PRS",
            detail=f"{len(multi_issue)} 个 PR 关联多个 Issue（PR/FILE/FUNCTION "
                   "单位按 PR 去重只计一次；ISSUE 单位逐 Issue 展开）"))

    # 5. 资格 / 版本 / 盲审提示（来自资格层结果）
    if qualification:
        if qualification.get("legacy_replay"):
            flags.append(dict(
                code="LEGACY_RULE_REPLAY",
                detail="规则版本为旧版本，仅只读回放/工程校验，不得进主统计"))
        audit = qualification.get("audit") or {}
        status = audit.get("audit_status")
        if status == "PENDING":
            flags.append(dict(
                code="AUDIT_PENDING",
                detail="A 级关联尚未完成人工盲审，不得进入主统计"))
        elif status == "REJECTED":
            flags.append(dict(
                code="AUDIT_REJECTED",
                detail="人工盲审否决，不得产出研究统计"))

    flags.append(dict(
        code="SINGLE_REPOSITORY_SCOPE",
        detail=f"当前输入仅含仓库 {input_obj.repository}，"
               "不得据此做跨仓库合并推断"))

    return dict(
        missing=missing,
        exclusions=exclusions,
        file_categories=file_categories,
        file_status=file_status,
        function_change_types=fn_change,
        function_match_methods=fn_match,
        group_pr_counts=pr_by_group,
        flags=flags,
        missing_rate_threshold=missing_threshold)


def blocking_flags(quality: dict) -> list:
    """阻断性告警：缺组、旧版本回放、盲审否决/未完成。"""
    blocking_codes = {
        "NO_BUG_FIX_SAMPLES", "NO_FEATURE_SAMPLES",
        "LEGACY_RULE_REPLAY", "AUDIT_REJECTED", "AUDIT_PENDING",
    }
    return [f for f in quality.get("flags", [])
            if f.get("code") in blocking_codes]


def missing_rate(quality: dict, unit: str, metric: str) -> Optional[float]:
    block = quality.get("missing", {}).get(f"{unit}.{metric}")
    return None if block is None else block.get("missing_rate")
