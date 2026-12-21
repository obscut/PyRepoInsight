"""教学修正版 · 字节 ↔ KiB 换算（性质 P1：整数单位换算往返）。

定义域（冻结，见 properties.py / docs/F11-experiments.md）：
    n 为整数，0 <= n <= 1_000_000 字节。

精确期望：
    to_bytes(*to_kib(n)) == n  （往返后字节数与输入相等）

修正点：1 KiB = 1024 字节，商与余数一并保存，往返恒等。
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
    return n // FACTOR, n % FACTOR


def to_bytes(kib: int, rem: int) -> int:
    """由 (KiB, 剩余字节) 还原字节数。"""
    return kib * FACTOR + rem
