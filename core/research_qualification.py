"""F05.1 研究资格四级体系与版本准入（B2，docs/F05.1-method-revision.md §3）。

四级资格逐级递进，每一级给出机器可读的通过/未通过原因：

| 等级 | 含义 | 必要条件 |
|---|---|---|
| ENGINEERING_VALID | 工程校验通过，可只读回放 | 运行 SUCCESS、schema 可识别、规则版本字段齐全、准入规则版本一致 |
| DESCRIPTIVE_READY | 可产出描述统计（不得进主统计） | 工程通过 + 规则版本为当前版本（旧版本仅回放）+ 盲审未被否决 + 数据集非空 |
| INFERENCE_READY | 可做推断检验 | 描述通过 + 盲审 APPROVED + 样本量门禁达标（PR 分组 / 配对非零数） |
| PRIMARY_ANALYSIS_APPROVED | 可进论文主统计 | 推断通过 + 盲审样本完整 + mode=RESEARCH + 非旧版本回放 |

规则版本与审核状态综合检查：
- f03_rule_version / f04_rule_version / file_category RULE_VERSION /
  F05 input schema / 统计方法版本；
- TraceRun.audit_status（PENDING / APPROVED / REJECTED）、
  audit_reviewer、audit_sample_count、audit_correct_count、audit_notes。

旧版本运行（如 F03/1.0、F04/1.0）允许只读回放/工程校验，但不得进入主统计；
诊断模式永不进主统计。
"""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Dict, List, Optional

from core.research_input import rule_version_snapshot
from core.research_dataset import CAT_PRODUCTION
from core.research_statistics import METHOD_VERSION, PRIMARY_MIN_N_PER_GROUP

ENGINEERING_VALID = "ENGINEERING_VALID"
DESCRIPTIVE_READY = "DESCRIPTIVE_READY"
INFERENCE_READY = "INFERENCE_READY"
PRIMARY_ANALYSIS_APPROVED = "PRIMARY_ANALYSIS_APPROVED"

TIERS = (ENGINEERING_VALID, DESCRIPTIVE_READY, INFERENCE_READY,
         PRIMARY_ANALYSIS_APPROVED)

# 当前规则版本集合；不在集合内即旧版本回放（只读，不进主统计）
CURRENT_F03_VERSIONS = {"F03/1.4"}
CURRENT_F04_VERSIONS = {"F04/1.1"}
CURRENT_FILE_CATEGORY_VERSIONS = {"file-category-1"}

AUDIT_PENDING = "PENDING"
AUDIT_APPROVED = "APPROVED"
AUDIT_REJECTED = "REJECTED"


@dataclass(frozen=True)
class Check:
    code: str
    passed: bool
    detail: str

    def to_dict(self) -> dict:
        return dict(code=self.code, passed=self.passed, detail=self.detail)


def _check(code: str, passed: bool, detail: str) -> Check:
    return Check(code=code, passed=passed, detail=detail)


def _file_category_version(input_obj) -> str:
    return rule_version_snapshot()["file_category"]


def _legacy_rule_version(input_obj) -> bool:
    """规则版本是否为旧版本（允许只读回放，不得进主统计）。"""
    return (input_obj.f03_rule_version not in CURRENT_F03_VERSIONS
            or input_obj.f04_rule_version not in CURRENT_F04_VERSIONS
            or _file_category_version(input_obj)
            not in CURRENT_FILE_CATEGORY_VERSIONS)


def _paired_nonzero(function_rows: List[dict], metric: str) -> int:
    """配对门禁只统计 PRODUCTION 文件函数（F05.1.1 / REV-09：不得混入测试代码）。"""
    return sum(1 for r in function_rows
               if r.get("file_category") == CAT_PRODUCTION
               and r.get(metric) is not None and r[metric] != 0)


def evaluate(input_obj, dataset, metrics, *, mode: str = "RESEARCH") -> dict:
    """综合资格评估；返回等级、逐级检查、门禁与主统计放行标志。"""
    audit = input_obj.audit or {}
    audit_status = audit.get("audit_status") or AUDIT_PENDING

    # ---- 工程校验层 ----
    eng_checks: List[Check] = [
        _check("TRACE_RUN_SUCCESS", True,
               "TraceRun.state=SUCCESS（准入层已拦截非 SUCCESS）"),
        _check("CHANGE_RUN_SUCCESS", True,
               "ChangeAnalysisRun.state=SUCCESS（准入层已拦截非 SUCCESS）"),
        _check("SCHEMA_RECOGNIZED", input_obj.schema == "F05-input-2",
               f"输入 schema={input_obj.schema!r}，期望 F05-input-2"),
        _check("RULE_VERSIONS_PRESENT",
               bool(input_obj.f03_rule_version and input_obj.f04_rule_version),
               f"f03={input_obj.f03_rule_version!r} f04={input_obj.f04_rule_version!r}"),
        _check("ELIGIBILITY_RULE_VERSION",
               rule_version_snapshot()["eligibility"] == "F03-eligibility-1",
               f"共享准入规则版本={rule_version_snapshot()['eligibility']}"),
    ]
    engineering_passed = all(c.passed for c in eng_checks)

    # ---- 描述统计层 ----
    legacy = _legacy_rule_version(input_obj)
    file_ver = _file_category_version(input_obj)
    desc_checks: List[Check] = [
        _check("ENGINEERING_VALID", engineering_passed,
               "工程校验层全部通过" if engineering_passed else "工程校验层存在未通过项"),
        _check("RULE_VERSION_CURRENT", not legacy,
               "规则版本为当前版本" if not legacy else
               f"旧版本回放：f03={input_obj.f03_rule_version} "
               f"f04={input_obj.f04_rule_version} file_category={file_ver}，"
               "仅只读回放，不进主统计"),
        _check("AUDIT_NOT_REJECTED", audit_status != AUDIT_REJECTED,
               f"盲审状态={audit_status}" if audit_status != AUDIT_REJECTED
               else "盲审 REJECTED，不得产出研究统计"),
        _check("DATASET_NON_EMPTY",
               len(dataset.of("PR")) > 0 or input_obj.coverage is not None,
               f"PR 样本 {len(dataset.of('PR'))} 条；RQ1 覆盖率事实 "
               f"{'存在' if input_obj.coverage else '缺失'}"),
    ]
    descriptive_passed = engineering_passed and all(
        c.passed for c in desc_checks)

    # ---- 推断层 ----
    bug_prs = [r for r in metrics.pr_rows if r["classification"] == "BUG_FIX"]
    feat_prs = [r for r in metrics.pr_rows if r["classification"] == "FEATURE"]
    paired_cc = _paired_nonzero(metrics.function_rows, "delta_cc")
    paired_loc = _paired_nonzero(metrics.function_rows, "delta_loc")
    inf_checks: List[Check] = [
        _check("DESCRIPTIVE_READY", descriptive_passed,
               "描述统计层全部通过" if descriptive_passed else "描述统计层未通过"),
        _check("AUDIT_APPROVED", audit_status == AUDIT_APPROVED,
               f"盲审状态={audit_status}；INFERENCE 需 APPROVED"),
        _check("RQ3_PR_GATE",
               len(bug_prs) >= PRIMARY_MIN_N_PER_GROUP
               and len(feat_prs) >= PRIMARY_MIN_N_PER_GROUP,
               f"Bug PR={len(bug_prs)} Feature PR={len(feat_prs)}，"
               f"门禁 n≥{PRIMARY_MIN_N_PER_GROUP}/组"),
        _check("PAIRED_CC_GATE", paired_cc >= PRIMARY_MIN_N_PER_GROUP,
               f"ΔCC 非零配对={paired_cc}，门禁 n≥{PRIMARY_MIN_N_PER_GROUP}"),
        _check("PAIRED_LOC_GATE", paired_loc >= PRIMARY_MIN_N_PER_GROUP,
               f"ΔLOC 非零配对={paired_loc}，门禁 n≥{PRIMARY_MIN_N_PER_GROUP}"),
    ]
    inference_passed = descriptive_passed and all(
        c.passed for c in inf_checks)

    # ---- 主分析准入层 ----
    sample_count = audit.get("audit_sample_count")
    correct_count = audit.get("audit_correct_count")
    primary_checks: List[Check] = [
        _check("INFERENCE_READY", inference_passed,
               "推断层全部通过" if inference_passed else "推断层未通过"),
        _check("AUDIT_COMPLETE",
               sample_count is not None and sample_count >= 1
               and correct_count is not None,
               f"抽检样本={sample_count} 判定正确={correct_count}"),
        _check("MODE_RESEARCH", mode == "RESEARCH",
               f"mode={mode}；主统计仅 RESEARCH 路径"),
        _check("NOT_LEGACY_REPLAY", not legacy,
               "非旧版本回放" if not legacy else "旧版本回放，禁止进主统计"),
    ]
    primary_passed = inference_passed and all(
        c.passed for c in primary_checks)

    tier_order = [
        (PRIMARY_ANALYSIS_APPROVED, primary_passed),
        (INFERENCE_READY, inference_passed),
        (DESCRIPTIVE_READY, descriptive_passed),
        (ENGINEERING_VALID, engineering_passed),
    ]
    tier = next((name for name, ok in tier_order if ok), ENGINEERING_VALID)
    if not engineering_passed:
        tier = ENGINEERING_VALID

    main_allowed = (tier == PRIMARY_ANALYSIS_APPROVED and mode == "RESEARCH"
                    and not legacy)

    gates = {
        "RQ3_PR": dict(
            ready=len(bug_prs) >= PRIMARY_MIN_N_PER_GROUP
            and len(feat_prs) >= PRIMARY_MIN_N_PER_GROUP,
            n_bug=len(bug_prs), n_feature=len(feat_prs),
            min_n=PRIMARY_MIN_N_PER_GROUP),
        "RQ3_PAIRED_CC": dict(
            ready=paired_cc >= PRIMARY_MIN_N_PER_GROUP,
            n_nonzero=paired_cc, min_n=PRIMARY_MIN_N_PER_GROUP,
            scope="PRODUCTION_FUNCTIONS"),
        "RQ3_PAIRED_LOC": dict(
            ready=paired_loc >= PRIMARY_MIN_N_PER_GROUP,
            n_nonzero=paired_loc, min_n=PRIMARY_MIN_N_PER_GROUP,
            scope="PRODUCTION_FUNCTIONS"),
    }

    return dict(
        tier=tier,
        main_statistics_allowed=main_allowed,
        legacy_replay=legacy,
        mode=mode,
        audit=audit,
        rule_versions=dict(
            f03=input_obj.f03_rule_version, f04=input_obj.f04_rule_version,
            file_category=file_ver,
            eligibility=rule_version_snapshot()["eligibility"],
            f05_input=input_obj.schema, stats_method=METHOD_VERSION),
        tiers=dict(
            ENGINEERING_VALID=dict(passed=engineering_passed,
                                   checks=[c.to_dict() for c in eng_checks]),
            DESCRIPTIVE_READY=dict(passed=descriptive_passed,
                                   checks=[c.to_dict() for c in desc_checks]),
            INFERENCE_READY=dict(passed=inference_passed,
                                  checks=[c.to_dict() for c in inf_checks]),
            PRIMARY_ANALYSIS_APPROVED=dict(passed=primary_passed,
                                            checks=[c.to_dict() for c in primary_checks])),
        gates=gates)
