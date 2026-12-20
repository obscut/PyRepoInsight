"""F06 多仓比较协议适配（compare-1）。

职责：
- 协议 / 窗口 / 来源 / 仓库身份的一致性校验谓词；
- 比较指标顺序与展示元数据；
- 跨仓只并排列示，不合并函数或 p 值；缺 F05、分母为零、窗口内无提交等单指标
  不可用不拒绝整次比较（value=null / available=false / reason 机器可读）。

拒绝码（由 analysis.services.compare 抛出 GatewayError）：
INCOMPATIBLE_WINDOW / INCOMPATIBLE_PROTOCOL / DUPLICATE_REPOSITORY /
HISTORY_INCOMPLETE / MIXED_SOURCE / HISTORY_MISSING。
"""
from __future__ import annotations

from typing import Dict, List, Optional

# 比较行指标顺序（与 FakeGateway METRIC_ORDER 对齐）
METRIC_ORDER: List[str] = [
    "commits", "merges", "paths", "touches", "text_churn",
    "binary_touches", "bugs_per_100_landings",
]

METRIC_META: Dict[str, tuple] = {
    "commits": ("提交数", "commits"),
    "merges": ("合并提交数", "commits"),
    "paths": ("触达路径数", "paths"),
    "touches": ("文件触达次数", "touches"),
    "text_churn": ("文本变更行数", "lines"),
    "binary_touches": ("二进制触达数", "files"),
    "bugs_per_100_landings": ("每百次落地的严格标签已核验 Bug 提交数", "per_100_landings"),
}


def repo_key(repo: str) -> str:
    """仓库身份规范键：小写（仓库名忽略大小写）。"""
    return (repo or "").strip().lower()


def history_is_complete(history: dict) -> bool:
    """历史是否可参与比较：提交遍历与文件差异均完整。"""
    comp = history.get("completeness") or {}
    return bool(comp.get("commits_completed") and comp.get("diffs_completed"))


def windows_match(a: dict, b: dict) -> bool:
    """精确比较 UTC 窗口（秒级端点，含时分秒）。"""
    wa, wb = a.get("window") or {}, b.get("window") or {}
    return wa.get("start") == wb.get("start") and wa.get("end") == wb.get("end")


def protocols_match(a: dict, b: dict) -> bool:
    """协议摘要一致（窗口 / 时间字段 / 第一父链 / 重命名阈值 / 分类规则 / 版本）。"""
    return a.get("protocol_digest") == b.get("protocol_digest")


def sources_match(sources: List[str]) -> bool:
    """正式（REAL/LEGACY）与示例（FIXTURE）不得混用；来源集合唯一即通过。"""
    return len({(s or "").upper() for s in sources}) <= 1


def build_metric_row(name: str, totals: dict, bug_block: Optional[dict]) -> dict:
    """组装单个比较指标块。

    totals: history.totals；bug_block: history.metrics.bugs_per_100_landings。
    """
    label, unit = METRIC_META[name]
    if name == "bugs_per_100_landings":
        block = bug_block or {}
        return {
            "label": label, "unit": unit,
            "value": block.get("value"),
            "available": bool(block.get("available")),
            "reason": block.get("reason", "MISSING_METRIC"),
            "n": block.get("denominator"),
            "numerator": block.get("numerator"),
            "denominator": block.get("denominator"),
        }
    value = totals.get(name)
    return {
        "label": label, "unit": unit,
        "value": value,
        "available": value is not None,
        "reason": "OK" if value is not None else "MISSING_METRIC",
        "n": None, "numerator": None, "denominator": None,
    }
