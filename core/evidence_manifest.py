"""F03/1.3 补采证据清单（A4.1 P0-02）。

F02 回执（collection_manifest，schema F02-receipt-1）协议冻结，不覆盖、不替代；
F02.2 补采的 ClosingEvidence 构成独立的输入版本，必须有自己的清单与摘要：

    F02 Manifest SHA256 + Evidence Manifest SHA256 + F03 Rule Version
    + Git Anchor SHA  →  Trace Input Digest（TraceRun 唯一约束）

清单只描述证据事实（类型、对象编号、所属仓库、事件 node id、事件时间、
可用性状态、原文摘要），不含采集时刻 observed_at 等非历史事实字段；
行顺序按证据内容稳定排序，与插入顺序和主键无关。
"""
from __future__ import annotations

import hashlib
import json
from collections import Counter

from analysis.models import ClosingEvidence

EVIDENCE_MANIFEST_SCHEMA = "F02-evidence-manifest-1"

# 进入清单的证据事实字段（observed_at 等采集过程字段不进入）
_FACT_FIELDS = (
    "evidence_type", "issue_number", "pr_number", "related_repository",
    "commit_sha", "event_node_id", "closer_type", "event_at",
    "availability_status", "source", "raw_payload_sha256",
)


def canonical_bytes(obj) -> bytes:
    """规范化 JSON 字节（键排序、无多余空白、UTF-8）。"""
    return json.dumps(obj, sort_keys=True, separators=(",", ":"),
                      ensure_ascii=False).encode("utf-8")


def evidence_rows(run) -> list:
    """该 CollectionRun 的全部 ClosingEvidence 事实行（按内容稳定排序）。"""
    rows = []
    for row in ClosingEvidence.objects.filter(run=run).order_by("pk"):
        item = {name: getattr(row, name) for name in _FACT_FIELDS}
        item["event_at"] = row.event_at.isoformat() if row.event_at else None
        rows.append(item)
    rows.sort(key=lambda d: json.dumps(d, sort_keys=True, ensure_ascii=False))
    return rows


def snapshot(run) -> dict:
    """证据清单本体（导出文件内容 = 该对象的 pretty JSON）。"""
    rows = evidence_rows(run)
    by_type = Counter(r["evidence_type"] for r in rows)
    by_status = Counter(r["availability_status"] for r in rows)
    return {
        "schema": EVIDENCE_MANIFEST_SCHEMA,
        "run_id": run.id,
        "repository": run.repository.slug,
        "github_id": run.repository.github_id,
        "row_count": len(rows),
        "counts": {
            "by_type": dict(sorted(by_type.items())),
            "by_status": dict(sorted(by_status.items())),
        },
        "rows": rows,
    }


def digest_of(snap: dict) -> str:
    return hashlib.sha256(canonical_bytes(snap)).hexdigest()


def digest(run) -> str:
    """证据清单 SHA-256（写入 TraceRun.evidence_manifest_sha256）。"""
    return digest_of(snapshot(run))


def dump(run) -> bytes:
    """确定性字节输出（与 collection_manifest 一致的 pretty JSON 约定）。"""
    return json.dumps(snapshot(run), indent=2, sort_keys=True,
                      default=str).encode("utf-8")