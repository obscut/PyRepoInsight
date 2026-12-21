"""教学修正版 · 分组结果对输入顺序不敏感（性质 P3）。

定义域（冻结，见 properties.py / docs/F11-experiments.md）：
    items 为二元组列表，长度 0..20；键 k ∈ {1, 2, 3}，值 v ∈ [-100, 100]。

精确期望：
    group_by_key(items) 与独立求和基准一致（同键累加，与输入顺序无关）。

修正点：同键值求和，结果与输入顺序无关。
"""

KEYS = (1, 2, 3)


def group_by_key(items: list[tuple[int, int]]) -> dict[int, int]:
    """按键分组求和，结果与输入顺序无关。"""
    result: dict[int, int] = {k: 0 for k in KEYS}
    for key, value in items:
        if key not in result:
            raise ValueError("键必须在 1..3 之间")
        result[key] += value
    return result
