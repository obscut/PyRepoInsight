"""F06 多仓比较服务（compare-1）。

对外接口（gateway.compare_snapshots / compare_snapshots 管理命令共用）：

    compare_snapshots(ids: list[str], *, persist: bool = False) -> dict
        ids 为 2 个及以上不同快照 UUID（gateway 已校验格式/存在/去重，本服务复核）。
        成功返回 data（gateway-1 信封内）：
          {
            "protocol": {...}, "protocol_digest": "...",
            "snapshots": [<id>, ...],
            "metric_order": ["commits", "merges", ...],
            "rows": [
              {"snapshot_id","repo","source","window_start","window_end",
               "anchor","history_version","f05_rule_version",
               "sample_warning": str,
               "metrics": {<metric>: {"label","unit","value","available",
                                      "reason","n","numerator","denominator"}}}
            ],
            "reasons": [], "warnings": []
          }
        拒绝（同仓大小写重复、重复运行、未知来源、窗口/时间戳/协议不一致、
        历史失败、非法计数、正式/示例混用）：抛 GatewayError，field="ids"，
        典型 code：INCOMPATIBLE_WINDOW / INCOMPATIBLE_PROTOCOL /
        DUPLICATE_REPOSITORY / HISTORY_INCOMPLETE / MIXED_SOURCE /
        HISTORY_MISSING。
        单指标不可用（缺 F05、分母为零、窗口内无提交）不拒绝整次比较：
        value=None, available=False, reason=<机器可读原因>。

    persist=True 时把比较结果登记为首个参与快照的 comparison 区块产物：
    comparison.json（kind=comparison_summary, schema=F06-comparison-1）与
    comparison.csv（kind=comparison_rows, schema=csv）。
"""
from __future__ import annotations

import csv
import io
from typing import List, Optional

from analysis.models import AnalysisSnapshot
from analysis.services import contracts as C
from analysis.services import storage
from analysis.services.snapshots import parse_uuid
from core import history_compare as compare_mod

COMPARISON_SCHEMA = "F06-comparison-1"


def _load_snapshots(ids: List[str]) -> List[AnalysisSnapshot]:
    if not isinstance(ids, (list, tuple)) or len(ids) < 2:
        raise C.GatewayError("INVALID_PARAM", "至少选择两个快照进行比较", field="ids")
    parsed = [parse_uuid(value, field="ids") for value in ids]
    if len(set(parsed)) != len(parsed):
        raise C.GatewayError("INVALID_PARAM", "参与比较的快照不得重复", field="ids")
    found = list(AnalysisSnapshot.objects.filter(pk__in=parsed))
    found_ids = {f.pk for f in found}
    missing = [str(v) for v in parsed if v not in found_ids]
    if missing:
        raise C.GatewayError("NOT_FOUND", f"快照不存在：{', '.join(missing)}",
                             field="ids")
    by = {f.pk: f for f in found}
    return [by[v] for v in parsed]


def _history_version(snapshot: AnalysisSnapshot) -> Optional[int]:
    art = storage.latest_artifact(snapshot.id, "history_summary")
    return art.revision if art else None


def compare_snapshots(ids, *, persist: bool = False) -> dict:
    snaps = _load_snapshots(ids)

    # 来源一致性：正式（REAL/LEGACY）与示例（FIXTURE）不得混用
    if not compare_mod.sources_match([s.source for s in snaps]):
        raise C.GatewayError("MIXED_SOURCE",
                             "正式来源与示例夹具不得混合比较", field="ids")

    # 仓库去重（忽略大小写）
    keys = [compare_mod.repo_key(s.repository) for s in snaps]
    if len(set(keys)) != len(keys):
        raise C.GatewayError("DUPLICATE_REPOSITORY",
                             "参与比较的仓库重复（仓库名忽略大小写）", field="ids")

    # 历史产物存在性与完整性
    histories = []
    for snap in snaps:
        body = latest_history(snap.id)
        if body is None:
            raise C.GatewayError(
                "HISTORY_MISSING",
                f"仓库 {snap.repository} 缺少 F06 历史结果", field="ids")
        if not compare_mod.history_is_complete(body):
            raise C.GatewayError(
                "HISTORY_INCOMPLETE",
                f"仓库 {snap.repository} 历史不完整，不能参与比较", field="ids")
        histories.append(body)

    # 窗口与协议一致性（精确到秒）
    for other in histories[1:]:
        if not compare_mod.windows_match(histories[0], other):
            raise C.GatewayError("INCOMPATIBLE_WINDOW",
                                 "参与比较的快照 UTC 窗口（精确到秒）不一致",
                                 field="ids")
        if not compare_mod.protocols_match(histories[0], other):
            raise C.GatewayError("INCOMPATIBLE_PROTOCOL",
                                 "参与比较的快照历史协议/版本/规则不一致",
                                 field="ids")

    protocol = histories[0].get("protocol") or {}
    protocol_digest = histories[0].get("protocol_digest")
    warnings: List[str] = []
    rows: List[dict] = []

    for snap, history in zip(snaps, histories):
        totals = history.get("totals") or {}
        bug_block = (history.get("metrics") or {}).get(
            "bugs_per_100_landings")
        metrics = {
            name: compare_mod.build_metric_row(name, totals, bug_block)
            for name in compare_mod.METRIC_ORDER
        }
        if snap.source == "FIXTURE":
            warnings.append("数据来源为自包含示例夹具（FIXTURE），非真实仓库运行")
            sample_warning = "小样本夹具，仅用于描述性并排比较；不合并函数或 p 值。"
        else:
            sample_warning = "仅描述性并排比较；不合并函数或 p 值。"
        rows.append({
            "snapshot_id": str(snap.id),
            "repo": snap.repository,
            "source": snap.source,
            "window_start": history["window"]["start"],
            "window_end": history["window"]["end"],
            "anchor": snap.git_anchor_sha,
            "history_version": _history_version(snap),
            "f05_rule_version": (snap.versions or {}).get("f05"),
            "sample_warning": sample_warning,
            "metrics": metrics,
        })

    result = {
        "protocol": protocol,
        "protocol_digest": protocol_digest,
        "snapshots": [str(s.id) for s in snaps],
        "metric_order": compare_mod.METRIC_ORDER,
        "rows": rows,
        "reasons": [],
        "warnings": warnings,
    }

    if persist:
        _persist(snaps[0], result)
    return result


def latest_history(snapshot_id):
    """读取最新历史摘要（复用 history 服务的读取路径）。"""
    from analysis.services.history import latest_history_summary
    return latest_history_summary(snapshot_id)


def _persist(snapshot: AnalysisSnapshot, result: dict) -> None:
    """把比较结果登记为首个快照的 comparison 区块产物（只追加新版本）。"""
    revision = storage.next_revision(snapshot.id, "comparison")
    staging = storage.new_staging_dir(snapshot.id)
    try:
        (staging / "comparison.json").write_text(
            C.canonical_json(result).decode("utf-8"), encoding="utf-8")

        columns = ["snapshot_id", "repo", "source", "window_start",
                   "window_end", "anchor", "history_version", "f05_rule_version"]
        for name in compare_mod.METRIC_ORDER:
            columns.extend([f"{name}.value", f"{name}.available",
                            f"{name}.reason"])
        buffer = io.StringIO()
        writer = csv.DictWriter(buffer, fieldnames=columns, lineterminator="\n")
        writer.writeheader()
        for row in result["rows"]:
            record = {
                "snapshot_id": row["snapshot_id"], "repo": row["repo"],
                "source": row["source"], "window_start": row["window_start"],
                "window_end": row["window_end"], "anchor": row["anchor"],
                "history_version": row["history_version"],
                "f05_rule_version": row["f05_rule_version"],
            }
            for name in compare_mod.METRIC_ORDER:
                block = row["metrics"][name]
                record[f"{name}.value"] = "" if block["value"] is None else block["value"]
                record[f"{name}.available"] = "yes" if block["available"] else "no"
                record[f"{name}.reason"] = block["reason"]
            writer.writerow(record)
        (staging / "comparison.csv").write_text(
            buffer.getvalue(), encoding="utf-8", newline="")

        specs = [
            {"name": "comparison.json", "kind": "comparison_summary",
             "schema": COMPARISON_SCHEMA, "content_type": "application/json"},
            {"name": "comparison.csv", "kind": "comparison_rows",
             "schema": "csv", "content_type": "text/csv"},
        ]
        storage.publish_section(snapshot.id, "comparison", revision, staging, specs)
    finally:
        storage.discard_staging(staging)
