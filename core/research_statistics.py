"""F05.4 描述统计与推断修订（B4/REV-06/07/08，docs/F05.1-method-revision.md §6）。

纯 Python 确定性实现（无 scipy / numpy 依赖，不联网）：
- 描述统计：n_valid / n_missing / mean / median / q1 / q3 / IQR / min / max
  （分位数 type-7，位置 h=(n-1)p，与 numpy 默认一致）；
- 两独立组比较：Mann–Whitney U 正态近似（并列秩校正 + 连续性校正），
  效应量 rank-biserial r（固定正方向：第 1 组 = BUG_FIX 较高为正）；
- 配对比较：Wilcoxon 符号秩（零差值剔除、并列校正、连续性校正），
  效应量 matched-pairs rank-biserial r = (W+ - W-)/(W+ + W-)；
- 区间估计：两组中位数差百分位自助 CI；样本充分时按 PR 聚类重采样
  （cluster bootstrap，PR 为独立单位）；样本不足标不可估。

推断门禁一致性（REV-06）：inference_ready 与 paired_gate 使用同一判定
（非零配对数 ≥ min_n）。ΔLOC 配对资格只依赖 LOC 双侧可用，不受 CC 完整性
绑定（REV-07），paired_cc / paired_loc 分别计数。

独立性（REV-08）：PR 为主要独立统计单位；同 PR 多函数只作分层描述或按
PR 聚类，不得当作独立重复做主推断。1121 等粒度记录数不是独立样本。
"""
from __future__ import annotations

import math
import random
from statistics import mean as _mean, median as _median
from typing import Iterable, List, Optional, Tuple

METHOD_VERSION = "F05-stats-3"
PRIMARY_MIN_N_PER_GROUP = 5
NORMAL_APPROX_MIN_N = 5

EFFECT_SIZE_NOTE = (
    "r=±1.0 仅表示非零差值全部同向，不代表所有函数复杂度均上升；"
    "零差值已从符号秩检验中剔除。")


def _clean(values: Iterable) -> List[float]:
    return [float(v) for v in values if v is not None]


def _r(x: Optional[float]) -> Optional[float]:
    return None if x is None else round(float(x), 6)


def quartiles(values: Iterable) -> tuple:
    """线性插值分位数 (q1, q3)，位置 h=(n-1)p；n=1 时 q1=q3=v。"""
    data = sorted(float(v) for v in values)
    n = len(data)
    if n == 0:
        return None, None
    if n == 1:
        return data[0], data[0]

    def at(p: float) -> float:
        h = (n - 1) * p
        lo = math.floor(h)
        hi = math.ceil(h)
        if lo == hi:
            return data[lo]
        return data[lo] + (h - lo) * (data[hi] - data[lo])

    return at(0.25), at(0.75)


def describe(values: Iterable) -> dict:
    """描述统计；缺失值只计数不填补（null 不等于 0）。"""
    raw = list(values)
    data = _clean(raw)
    n_total = len(raw)
    n_valid = len(data)
    out = dict(n_total=n_total, n_valid=n_valid,
               n_missing=n_total - n_valid,
               mean=None, median=None, q1=None, q3=None, iqr=None,
               min=None, max=None)
    if not data:
        return out
    q1, q3 = quartiles(data)
    out.update(
        mean=_r(_mean(data)), median=_r(_median(data)),
        q1=_r(q1), q3=_r(q3), iqr=_r(q3 - q1) if q1 is not None else None,
        min=_r(min(data)), max=_r(max(data)))
    return out


# ----------------------------------------------------------------------
# 秩工具
# ----------------------------------------------------------------------
def _average_ranks(values: List[float]) -> List[float]:
    order = sorted(range(len(values)), key=lambda i: values[i])
    ranks = [0.0] * len(values)
    i = 0
    while i < len(order):
        j = i
        while j + 1 < len(order) and values[order[j + 1]] == values[order[i]]:
            j += 1
        avg = (i + j) / 2.0 + 1.0
        for k in range(i, j + 1):
            ranks[order[k]] = avg
        i = j + 1
    return ranks


def _tie_groups(values: List[float]) -> List[int]:
    counts: dict = {}
    for v in values:
        counts[v] = counts.get(v, 0) + 1
    return [c for c in counts.values() if c > 1]


def _normal_two_sided_p(z: float) -> float:
    return math.erfc(abs(z) / math.sqrt(2.0))


# ----------------------------------------------------------------------
# Mann–Whitney U（两组独立样本，PR 为单位）
# ----------------------------------------------------------------------
def mann_whitney_u(group1: Iterable, group2: Iterable) -> dict:
    """两组独立样本比较；group1=BUG_FIX 时效应量 > 0 表示 Bug 组较高。

    正态近似：均值 n1*n2/2；方差含并列秩校正；连续性校正 0.5。
    """
    a = _clean(group1)
    b = _clean(group2)
    n1, n2 = len(a), len(b)
    out = dict(method="mann_whitney_u_normal", method_version=METHOD_VERSION,
               n1=n1, n2=n2, u1=None, u2=None, u=None, z=None, p_value=None,
               effect_size=None, estimable=False, reason="")
    if n1 == 0 or n2 == 0:
        out["reason"] = "EMPTY_GROUP"
        return out
    combined = a + b
    ranks = _average_ranks(combined)
    r1 = sum(ranks[:n1])
    u1 = r1 - n1 * (n1 + 1) / 2.0
    u2 = n1 * n2 - u1
    n = n1 + n2
    tie_sum = sum(t ** 3 - t for t in _tie_groups(combined))
    mean_u = n1 * n2 / 2.0
    var_u = (n1 * n2 / 12.0) * ((n + 1) - tie_sum / (n * (n - 1))) if n > 1 else 0.0
    out.update(u1=_r(u1), u2=_r(u2), u=_r(min(u1, u2)))
    if var_u <= 0:
        out["reason"] = "DEGENERATE_ALL_EQUAL"
        return out
    if n1 < NORMAL_APPROX_MIN_N or n2 < NORMAL_APPROX_MIN_N:
        out["reason"] = "SAMPLE_TOO_SMALL_FOR_NORMAL_APPROX"
        return out
    z = (abs(u1 - mean_u) - 0.5) / math.sqrt(var_u)
    if z < 0:
        z = 0.0
    out.update(
        z=_r(z), p_value=_r(_normal_two_sided_p(z)),
        effect_size=_r(2.0 * u1 / (n1 * n2) - 1.0),
        estimable=True, reason="")
    return out


# ----------------------------------------------------------------------
# Wilcoxon 符号秩（配对样本；CC / LOC 分别配对）
# ----------------------------------------------------------------------
def wilcoxon_signed_rank(diffs: Iterable) -> dict:
    """配对差值 after - before 的双侧 Wilcoxon 符号秩检验。

    零差值剔除并计数；并列 |d| 秩平均；效应量 = (W+ - W-)/(W+ + W-)。
    """
    raw = _clean(diffs)
    nonzero = [d for d in raw if d != 0]
    n_zero = len(raw) - len(nonzero)
    n = len(nonzero)
    out = dict(method="wilcoxon_signed_rank_normal",
               method_version=METHOD_VERSION, n_pairs=len(raw),
               n_zero=n_zero, n_nonzero=n, w_plus=None, w_minus=None, w=None,
               z=None, p_value=None, effect_size=None, estimable=False,
               reason="", effect_size_note=EFFECT_SIZE_NOTE)
    if n == 0:
        out["reason"] = "NO_NONZERO_PAIR"
        return out
    abs_vals = [abs(d) for d in nonzero]
    ranks = _average_ranks(abs_vals)
    w_plus = sum(r for r, d in zip(ranks, nonzero) if d > 0)
    w_minus = sum(r for r, d in zip(ranks, nonzero) if d < 0)
    out.update(w_plus=_r(w_plus), w_minus=_r(w_minus),
               w=_r(min(w_plus, w_minus)))
    if n < NORMAL_APPROX_MIN_N:
        out["reason"] = "SAMPLE_TOO_SMALL_FOR_NORMAL_APPROX"
        return out
    mean_w = n * (n + 1) / 4.0
    tie_sum = sum(t ** 3 - t for t in _tie_groups(abs_vals))
    var_w = n * (n + 1) * (2 * n + 1) / 24.0 - tie_sum / 48.0
    if var_w <= 0:
        out["reason"] = "DEGENERATE_ALL_EQUAL"
        return out
    z = (abs(w_plus - mean_w) - 0.5) / math.sqrt(var_w)
    if z < 0:
        z = 0.0
    total = w_plus + w_minus
    out.update(
        z=_r(z), p_value=_r(_normal_two_sided_p(z)),
        effect_size=_r((w_plus - w_minus) / total) if total > 0 else None,
        estimable=True, reason="")
    return out


# ----------------------------------------------------------------------
# 自助法：两组中位数差区间（确定性 seed）
# ----------------------------------------------------------------------
def bootstrap_median_diff(group1: Iterable, group2: Iterable,
                          resamples: int = 2000, seed: int = 20260101,
                          alpha: float = 0.05) -> dict:
    """中位数差（group1 - group2）的百分位自助置信区间。"""
    a = _clean(group1)
    b = _clean(group2)
    out = dict(method="bootstrap_percentile_median_diff",
               method_version=METHOD_VERSION, n1=len(a), n2=len(b),
               estimate=None, ci_low=None, ci_high=None, alpha=alpha,
               resamples=resamples, seed=seed, estimable=False, reason="")
    if not a or not b:
        out["reason"] = "EMPTY_GROUP"
        return out
    rng = random.Random(seed)
    stats = []
    for _ in range(resamples):
        sa = [a[rng.randrange(len(a))] for _ in range(len(a))]
        sb = [b[rng.randrange(len(b))] for _ in range(len(b))]
        stats.append(_median(sa) - _median(sb))
    stats.sort()
    lo_idx = max(0, int(round((alpha / 2) * (resamples - 1))))
    hi_idx = min(resamples - 1,
                 int(round((1 - alpha / 2) * (resamples - 1))))
    out.update(
        estimate=_r(_median(a) - _median(b)),
        ci_low=_r(stats[lo_idx]), ci_high=_r(stats[hi_idx]),
        estimable=True, reason="")
    return out


# ----------------------------------------------------------------------
# PR 聚类自助（独立单位 = PR；同 PR 多函数不重复计数）
# ----------------------------------------------------------------------
def cluster_bootstrap_pr(bug_pr_values: Iterable, feat_pr_values: Iterable,
                         resamples: int = 2000, seed: int = 20260101,
                         alpha: float = 0.05,
                         min_n: int = PRIMARY_MIN_N_PER_GROUP) -> dict:
    """按 PR 为单位重采样的中位数差 CI。

    输入已是 PR 级汇总值；任一组 PR 数 < min_n → 不可估（不做函数级伪重复）。
    """
    a = _clean(bug_pr_values)
    b = _clean(feat_pr_values)
    out = dict(method="cluster_bootstrap_pr_median_diff",
               method_version=METHOD_VERSION, n_pr_bug=len(a), n_pr_feat=len(b),
               estimate=None, ci_low=None, ci_high=None, alpha=alpha,
               resamples=resamples, seed=seed, estimable=False, reason="")
    if not a or not b:
        out["reason"] = "EMPTY_GROUP"
        return out
    if len(a) < min_n or len(b) < min_n:
        out["reason"] = "INSUFFICIENT_SAMPLE"
        return out
    rng = random.Random(seed)
    stats = []
    for _ in range(resamples):
        sa = [a[rng.randrange(len(a))] for _ in range(len(a))]
        sb = [b[rng.randrange(len(b))] for _ in range(len(b))]
        stats.append(_median(sa) - _median(sb))
    stats.sort()
    lo_idx = max(0, int(round((alpha / 2) * (resamples - 1))))
    hi_idx = min(resamples - 1,
                 int(round((1 - alpha / 2) * (resamples - 1))))
    out.update(
        estimate=_r(_median(a) - _median(b)),
        ci_low=_r(stats[lo_idx]), ci_high=_r(stats[hi_idx]),
        estimable=True, reason="")
    return out


# ----------------------------------------------------------------------
# 推断门禁：样本不足禁止输出检验（REV-06 同一判定）
# ----------------------------------------------------------------------
def compare_groups(group1: Iterable, group2: Iterable, *,
                   min_n: int = PRIMARY_MIN_N_PER_GROUP) -> dict:
    """预登记的组间比较入口：先过样本量门禁，再决定是否给 p 值。"""
    a = _clean(group1)
    b = _clean(group2)
    if len(a) < min_n or len(b) < min_n:
        return dict(
            method="mann_whitney_u_normal", method_version=METHOD_VERSION,
            n1=len(a), n2=len(b), estimable=False,
            reason="INSUFFICIENT_SAMPLE",
            required_min_n=min_n, p_value=None, effect_size=None, z=None,
            ci=bootstrap_median_diff(a, b) if (a and b) else None)
    result = mann_whitney_u(a, b)
    result["required_min_n"] = min_n
    result["ci"] = bootstrap_median_diff(a, b)
    return result


def paired_gate(diffs: Iterable, *,
                min_n: int = PRIMARY_MIN_N_PER_GROUP) -> dict:
    """配对检验门禁：非零配对数不足 → 仅报描述，不给 p。

    与 inference_ready 共用同一非零判定（REV-06）；ΔCC / ΔLOC 分别调用，
    互不绑定（REV-07）。
    """
    raw = list(diffs)
    nonzero = [d for d in _clean(raw) if d != 0]
    if len(nonzero) < min_n:
        return dict(
            method="wilcoxon_signed_rank_normal", method_version=METHOD_VERSION,
            n_pairs=len(raw), n_nonzero=len(nonzero), estimable=False,
            reason="INSUFFICIENT_SAMPLE", required_min_n=min_n,
            p_value=None, effect_size=None, z=None,
            effect_size_note=EFFECT_SIZE_NOTE)
    result = wilcoxon_signed_rank(raw)
    result["required_min_n"] = min_n
    return result


def exploratory_paired_summary(function_rows: List[dict],
                               metric: str) -> dict:
    """合并 Bug+Feature 的函数级配对检验（仅探索性结果）。

    主推断以 PR 为单位；函数级合并检验必须显式标注 exploratory，并附聚类
    事实：函数记录数、涉及 PR 数、单 PR 最大占比（如 #963 占 16/33）。
    """
    valid = [r for r in function_rows if r.get(metric) is not None]
    pr_counts: dict = {}
    for r in valid:
        pr_counts[r["pr"]] = pr_counts.get(r["pr"], 0) + 1
    n_fns = len(valid)
    n_prs = len(pr_counts)
    if pr_counts:
        max_pr, max_cnt = max(pr_counts.items(), key=lambda kv: kv[1])
        max_share = dict(pr=max_pr, count=max_cnt,
                         share=round(max_cnt / n_fns, 4) if n_fns else None)
    else:
        max_share = dict(pr=None, count=0, share=None)
    diffs = [r[metric] for r in valid]
    test = paired_gate(diffs)
    return dict(
        exploratory=True,
        metric=metric,
        note=("函数级合并结果仅作探索性描述；同一 PR 多函数不是独立重复，"
              "主推断以 PR 为单位（见 cluster_bootstrap_pr / compare_groups）。"),
        cluster=dict(n_functions=n_fns, n_prs=n_prs, max_pr_share=max_share),
        test=test)


def record_counts(metrics) -> dict:
    """REV-08：按单位分别计数并标注独立单位（粒度记录数 ≠ 独立样本）。"""
    return dict(
        issue_records=len(metrics.issue_rows),
        pr_records=len(metrics.pr_rows),
        file_records=len(metrics.file_rows),
        function_records=len(metrics.function_rows),
        independent_unit="PR",
        note=("函数 / 文件 / Issue 记录数为粒度计数，不是独立样本；"
              "独立重复以 PR 为单位，同 PR 多函数已按 PR 聚类处理。"))
