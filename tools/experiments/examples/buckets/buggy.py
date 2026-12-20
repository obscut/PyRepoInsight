"""教学缺陷版 · 月份分桶计数守恒（性质 P2）。

定义域（冻结，见 properties.py / docs/F11-experiments.md）：
    months 为整数列表，长度 0..20，每个月份 m ∈ {1, ..., 12}。

精确期望：
    1. sum(count_by_quarter(months).values()) == len(months)（计数守恒，不丢月份）；
    2. 每个月份恰好落入 4 个季度桶之一（桶编号 0..3）。

缺陷标注：
    桶编号误用 ``m // 3``：月份 3/6/9/12 被错分到 1/2/3/4，其中 12 落到桶 4，
    计数时被越界丢弃，导致总和小于输入长度。仅用于教学演示，非真实代码。
"""


def _validate_month(m: int) -> None:
    if not isinstance(m, int) or isinstance(m, bool):
        raise ValueError("月份必须是整数")
    if not 1 <= m <= 12:
        raise ValueError("月份必须在 1..12 之间")


def bucket_month(m: int) -> int:
    """返回季度桶编号 0..3；非法月份抛 ValueError。"""
    _validate_month(m)
    return m // 3  # 缺陷：正确写法为 (m - 1) // 3


def count_by_quarter(months: list[int]) -> dict[int, int]:
    """按季度计数；越界桶（缺陷引入的桶 4）被静默丢弃。"""
    counts = {0: 0, 1: 0, 2: 0, 3: 0}
    for m in months:
        b = bucket_month(m)
        if b in counts:  # 缺陷：本应覆盖 0..3，越界项被丢弃
            counts[b] += 1
    return counts
