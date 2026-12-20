"""教学缺陷版 · 字节 ↔ KiB 换算（性质 P1：整数单位换算往返）。

定义域（冻结，见 properties.py / docs/F11-experiments.md）：
    n 为整数，0 <= n <= 1_000_000 字节。

精确期望：
    to_bytes(*to_kib(n)) == n  （往返后字节数与输入相等）

缺陷标注：
    本版本在 ``to_kib`` 中丢弃余数（余数恒记为 0），还原时只按 KiB 乘回，
    余数非零的输入无法回到原值。仅用于教学演示「性质失败 → 修正后通过」，
    不是任何真实系统的代码。
"""

FACTOR = 1024


def _validate(n: int) -> None:
    if not isinstance(n, int) or isinstance(n, bool):
        raise ValueError("bytes 必须是整数")
    if n < 0:
        raise ValueError("bytes 必须是非负整数")


def to_kib(n: int) -> tuple[int, int]:
    """返回 (KiB, 剩余字节)；非法输入抛 ValueError。"""
    _validate(n)
    return n // FACTOR, 0  # 缺陷：余数应为 n % FACTOR


def to_bytes(kib: int, rem: int) -> int:
    """由 (KiB, 剩余字节) 还原字节数。"""
    return kib * FACTOR + rem
