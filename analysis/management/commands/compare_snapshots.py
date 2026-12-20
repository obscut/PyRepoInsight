"""compare_snapshots：多仓快照并排比较（compare-1）。

用法：
    # 表格输出到终端
    python manage.py compare_snapshots --snapshots <uuid1> <uuid2>

    # JSON / CSV 落盘到目录
    python manage.py compare_snapshots --snapshots <uuid1> <uuid2> \
        --format json --output var/tmp/compare_out
    python manage.py compare_snapshots --snapshots <uuid1> <uuid2> \
        --format csv --output var/tmp/compare_out --persist

拒绝整次比较时打印 [错误码]：INCOMPATIBLE_WINDOW / INCOMPATIBLE_PROTOCOL /
DUPLICATE_REPOSITORY / HISTORY_INCOMPLETE / MIXED_SOURCE / HISTORY_MISSING /
INVALID_PARAM / NOT_FOUND。单指标不可用不拒绝，行内指标置空并附原因。
"""
from __future__ import annotations

import csv
import json
from pathlib import Path

from django.core.management.base import BaseCommand, CommandError

from analysis.services import compare as compare_service
from analysis.services.contracts import GatewayError

TABLE_METRICS = ["commits", "merges", "paths", "touches", "text_churn",
                 "binary_touches", "bugs_per_100_landings"]


def _fmt(value) -> str:
    return "—" if value is None else str(value)


class Command(BaseCommand):
    help = "多仓快照并排比较（历史 / 热点 / Bug 落地指标）"

    def add_arguments(self, parser):
        parser.add_argument("--snapshots", nargs="+", required=True,
                            help="参与比较的快照 UUID（≥2 个）")
        parser.add_argument("--format", choices=["table", "json", "csv"],
                            default="table", help="输出格式")
        parser.add_argument("--output", default="",
                            help="输出目录（json/csv 落盘位置；默认输出到终端）")
        parser.add_argument("--persist", action="store_true",
                            help="把比较结果登记为首个快照的 comparison 产物")

    def handle(self, *args, **options):
        try:
            result = compare_service.compare_snapshots(
                options["snapshots"], persist=options["persist"])
        except GatewayError as exc:
            raise CommandError(f"[{exc.code}] {exc.message}")

        fmt = options["format"]
        out_dir = Path(options["output"]) if options["output"] else None
        if out_dir is not None:
            out_dir.mkdir(parents=True, exist_ok=True)

        if fmt == "json":
            text = json.dumps(result, ensure_ascii=False, indent=2,
                              sort_keys=False)
            if out_dir is not None:
                (out_dir / "comparison.json").write_text(text, encoding="utf-8")
                self.stdout.write(f"comparison.json -> {out_dir / 'comparison.json'}")
            else:
                self.stdout.write(text)
            return

        if fmt == "csv":
            columns = ["snapshot_id", "repo", "source", "window_start",
                       "window_end", "anchor", "history_version",
                       "f05_rule_version"]
            for name in TABLE_METRICS:
                columns.extend([f"{name}.value", f"{name}.available",
                                f"{name}.reason"])
            buffer = (out_dir / "comparison.csv").open(
                "w", encoding="utf-8", newline="") if out_dir else None
            writer = csv.DictWriter(buffer, fieldnames=columns,
                                    lineterminator="\n")
            writer.writeheader()
            for row in result["rows"]:
                record = {
                    "snapshot_id": row["snapshot_id"], "repo": row["repo"],
                    "source": row["source"], "window_start": row["window_start"],
                    "window_end": row["window_end"], "anchor": row["anchor"],
                    "history_version": row["history_version"],
                    "f05_rule_version": row["f05_rule_version"],
                }
                for name in TABLE_METRICS:
                    block = row["metrics"][name]
                    record[f"{name}.value"] = _fmt(block["value"])
                    record[f"{name}.available"] = (
                        "yes" if block["available"] else "no")
                    record[f"{name}.reason"] = block["reason"]
                writer.writerow(record)
            if buffer is not None:
                buffer.close()
                self.stdout.write(f"comparison.csv -> {out_dir / 'comparison.csv'}")
            else:
                self.stdout.write(buffer.getvalue() if buffer else "")
            return

        # table
        header = ["repo", "source", "window"] + TABLE_METRICS
        self.stdout.write(" | ".join(header))
        self.stdout.write("-" * 72)
        for row in result["rows"]:
            cells = [
                row["repo"], row["source"],
                f"{row['window_start']}..{row['window_end']}",
            ]
            for name in TABLE_METRICS:
                cells.append(_fmt(row["metrics"][name]["value"]))
            self.stdout.write(" | ".join(cells))
        for warning in result["warnings"]:
            self.stdout.write(f"note: {warning}")
        return None
