"""F03.2 事件归一：GitHubEvent 原始时间线 → 语义事件
（docs/F03-plan.md §2「截点前最后有效关闭与重开事件须可排序」）。

- 语义事件：CLOSED / REOPENED / CROSS_REFERENCED / MERGED / REFERENCED /
  LABELED / UNLABELED，其余事件不参与 F03 关联；
- 时间语义沿用 F02 的 timestamp_source：UNKNOWN 时间的事件可以计数，
  但绝不进入精确排序（截点前后无法判定，标记 review_needed）；
- 排序键为 (event_time, source_id)：同一时刻的事件按来源稳定排序，
  保证顺序扰动后结果稳定（F03.4 验收口径）。
"""
from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Iterator, List, Optional, Tuple

from analysis.models import CollectionRun, GitHubEvent

SEMANTIC_TYPES = {
    "closed": "CLOSED",
    "reopened": "REOPENED",
    "cross-referenced": "CROSS_REFERENCED",
    "merged": "MERGED",
    "referenced": "REFERENCED",
    "labeled": "LABELED",
    "unlabeled": "UNLABELED",
}

CLOSING_KINDS = {"CLOSED", "REOPENED"}

# 无时间事件的排序占位：排在所有有时间事件之后，且不参与截点判定
_UNKNOWN_SENTINEL = datetime.max.replace(tzinfo=timezone.utc)


@dataclass
class SemanticEvent:
    kind: str
    target_kind: str
    target_number: int
    source_id: str
    source: dict
    event_time: Optional[datetime]
    timestamp_source: str
    generated: bool


def _source_for(kind: str, payload: dict) -> dict:
    if kind in ("CLOSED", "MERGED", "REFERENCED"):
        return {"commit_id": payload.get("commit_id") or ""}
    if kind == "CROSS_REFERENCED":
        src = payload.get("source") or {}
        issue = src.get("issue") or {}
        repo = issue.get("repository") or {}
        return {
            "source_type": src.get("type") or "",
            "number": issue.get("number"),
            "owner": (repo.get("owner") or {}).get("login") or "",
            "name": repo.get("name") or "",
        }
    if kind in ("LABELED", "UNLABELED"):
        return {"label": (payload.get("label") or {}).get("name") or ""}
    return {}


def normalize(ev: GitHubEvent) -> Optional[SemanticEvent]:
    """把一条 GitHubEvent 归一为语义事件；非语义事件返回 None。"""
    kind = SEMANTIC_TYPES.get(ev.type)
    if kind is None:
        return None
    return SemanticEvent(
        kind=kind,
        target_kind=ev.target_kind or "",
        target_number=ev.target_number or 0,
        source_id=ev.source_id,
        source=_source_for(kind, ev.payload or {}),
        event_time=ev.created_at,
        timestamp_source=ev.timestamp_source or "UNKNOWN",
        generated=ev.source_id_generated,
    )


def iter_semantic(run: CollectionRun,
                  target_kind: Optional[str] = None) -> Iterator[SemanticEvent]:
    qs = GitHubEvent.objects.filter(run=run)
    if target_kind:
        qs = qs.filter(target_kind=target_kind)
    for ev in qs.order_by("pk").iterator():
        semantic = normalize(ev)
        if (semantic and run.window_end and semantic.event_time
                and semantic.event_time >= run.window_end):
            continue
        if semantic is not None:
            yield semantic


def sort_key(ev: SemanticEvent) -> Tuple:
    """确定性排序键：时间已知者按 (时间, 来源)；时间未知者排在最后。"""
    if ev.event_time is None:
        return (_UNKNOWN_SENTINEL, ev.source_id)
    return (ev.event_time, ev.source_id)


def ordered(events: List[SemanticEvent]) -> List[SemanticEvent]:
    return sorted(events, key=sort_key)


def closing_sequence(events: List[SemanticEvent]) -> Tuple[List, List]:
    """关闭/重开事件分为可排序（时间已知）与不可排序（时间未知）两组。

    截点前最后有效关闭只允许在可排序组内判定；不可排序组非空时必须
    标记复核（review_needed），不得静默推断。
    """
    closings = [e for e in events if e.kind in CLOSING_KINDS]
    known = [e for e in closings if e.event_time is not None]
    unknown = [e for e in closings if e.event_time is None]
    return ordered(known), ordered(unknown)


def last_effective_closing(events: List[SemanticEvent]) -> dict:
    """目标对象的最后有效关闭状态。

    返回 {closed, review_needed, reason}：
    - closed=True/False：可排序事件序列的最终状态；
    - closed=None：没有任何关闭/重开事件；
    - review_needed=True：存在时间未知的关闭/重开事件，顺序无法判定。
    """
    known, unknown = closing_sequence(events)
    closed = None
    for ev in known:
        closed = ev.kind == "CLOSED"
    review_needed = bool(unknown)
    if unknown:
        reason = "关闭/重开事件存在时间未知条目，截点顺序需人工复核"
    elif not known:
        reason = ""
    else:
        reason = "按事件时间排序取最后有效状态"
    return {"closed": closed, "review_needed": review_needed, "reason": reason}
