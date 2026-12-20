"""只读解析辅助：JSON 与 UTF-8 CSV（容忍 BOM）。不访问数据库。"""
from __future__ import annotations

import csv
import json
from pathlib import Path


def read_json(path) -> dict:
    with open(Path(path), "r", encoding="utf-8") as stream:
        return json.load(stream)


def read_csv(path) -> list:
    """返回 list[dict]（全部字符串值，保留原列顺序）。"""
    with open(Path(path), "r", encoding="utf-8-sig", newline="") as stream:
        return list(csv.DictReader(stream))


def csv_header(path) -> list:
    with open(Path(path), "r", encoding="utf-8-sig", newline="") as stream:
        reader = csv.reader(stream)
        try:
            return next(reader)
        except StopIteration:
            return []