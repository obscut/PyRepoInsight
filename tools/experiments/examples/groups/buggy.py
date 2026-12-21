"""教学缺陷版 · 分组结果对输入顺序不敏感（性质 P3）。

定义域（冻结，见 properties.py / docs/F11-experiments.md）：
    items 为二元组列表，长度 0..20；键 k ∈ {1, 2, 3}，值 v ∈ [-100, 100]。

精确期望：
    group_by_key(items) 与独立求和基准一致（同键累加，与输入顺序无关）。

缺陷标注：
    本版本对同键条目「后写覆盖」（保留最后一个值），聚合结果偏离求和基准；
    正确做法是对同键值求和。仅用于教学演示，非真实代码。
"""

KEYS = (1, 2, 3)


def group_by_key(items: list[tuple[int, int]]) -> dict[int, int]:
    """按键分组；缺陷版保留同键最后出现的值。"""
    result: dict[int, int] = {k: 0 for k in KEYS}
    for key, value in items:
        if key not in result:
            raise ValueError("键必须在 1..3 之间")
        result[key] = value  # 缺陷：应为 result[key] += value
    return result
