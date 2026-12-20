"""原始 API 响应可回放存储（B5-09）。

响应体按 SHA-256 摘要命名落盘到 PYREPO_RAW_PAYLOAD_DIR，文件名即摘要，
存储与校验闭环：保存后必须能按摘要读回一致字节，否则不可信。
CollectionPage.raw_payload_location 记录 file:<相对路径>。
"""
from __future__ import annotations

import hashlib
import os
import tempfile
from pathlib import Path
from typing import Optional

from django.conf import settings


def _dir() -> Path:
    path = Path(settings.PYREPO_RAW_PAYLOAD_DIR)
    path.mkdir(parents=True, exist_ok=True)
    return path


def _filename(body_hash: str) -> str:
    return f"{body_hash}.bin"


def save(body: bytes, body_hash: str) -> str:
    """保存响应体，返回 file:<相对路径> 定位串；写入失败抛异常（不允许静默丢证据）。"""
    root = _dir()
    relative = _filename(body_hash)
    target = root / relative
    if target.exists():
        if target.read_bytes() == body:
            return f"file:{relative}"
        # 摘要碰撞但内容不同：异常情况，覆盖会破坏可回放性，直接失败
        raise RuntimeError(f"raw payload hash collision: {relative}")
    fd, tmp_name = tempfile.mkstemp(dir=root, prefix=".tmp-", suffix=".bin")
    os.close(fd)  # Windows 下打开句柄会阻塞 os.replace
    tmp = Path(tmp_name)
    try:
        tmp.write_bytes(body)
        os.replace(tmp, target)
    finally:
        if tmp.exists():
            tmp.unlink()
    return f"file:{relative}"


def load(location: str) -> Optional[bytes]:
    """按定位串读回原始响应；不存在返回 None。"""
    if not location.startswith("file:"):
        return None
    return _read(location[len("file:"):])


def verify(location: str) -> bool:
    """校验定位串指向的文件内容与记录摘要一致（摘要即文件名）。"""
    if not location.startswith("file:"):
        return False
    relative = location[len("file:"):]
    expected = Path(relative).stem
    if len(expected) != 64:
        return False
    body = _read(relative)
    if body is None:
        return False
    return hashlib.sha256(body).hexdigest() == expected


def _read(relative: str) -> Optional[bytes]:
    try:
        return (_dir() / relative).read_bytes()
    except OSError:
        return None
