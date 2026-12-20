"""Export a local integrity receipt for a finished collection."""
import hashlib
import json
import re
from pathlib import Path

from django.core.management.base import BaseCommand, CommandError
from django.db import transaction

from analysis.models import CollectionRun, CollectionCoverage
from core import raw_payloads


def digest(rows):
    h = hashlib.sha256()
    for row in rows.order_by("pk").values().iterator():
        h.update(json.dumps(row, sort_keys=True, default=str).encode() + b"\n")
    return h.hexdigest()


def serialize_receipt(snapshot_dict: dict) -> bytes:
    """唯一的 Collection Manifest 序列化口径（FIX-08）。

    与原命令 handle 完全一致：indent=2、sort_keys、default=str；datetime 等
    类型由 default=str 序列化为字符串。命令写盘、适配器回执与摘要计算共用此函数，
    保证写出字节 == 摘要输入字节。
    """
    return json.dumps(snapshot_dict, indent=2, sort_keys=True,
                      default=str).encode("utf-8")


def receipt_bytes(pk) -> bytes:
    """构造并序列化指定运行的回执快照，返回字节。"""
    return serialize_receipt(snapshot(pk))


def receipt_digest(pk) -> str:
    """回执字节的 SHA-256。"""
    return hashlib.sha256(receipt_bytes(pk)).hexdigest()


@transaction.atomic
def snapshot(pk):
    try:
        run = CollectionRun.objects.select_related("repository").get(pk=pk)
        coverage = run.coverage
    except (CollectionRun.DoesNotExist, CollectionCoverage.DoesNotExist) as exc:
        raise CommandError("找不到任务或完整性记录") from exc
    if run.state not in {"SUCCESS", "PARTIAL", "FAILED"}:
        raise CommandError("仅允许导出已结算的任务")
    pages = []
    for page in run.pages.filter(rate_limited=False).order_by("pk"):
        sha = page.raw_payload_hash
        if (not re.fullmatch("[a-f0-9]{64}", sha)
                or page.raw_payload_location != f"file:{sha}.bin"
                or not raw_payloads.verify(page.raw_payload_location)):
            raise CommandError(f"原始响应缺失或摘要错误，审计页 {page.pk}")
        pages.append(dict(stream=page.stream, target=page.target_key,
                          index=page.page_index, sha256=sha))
    if not pages and run.state == "SUCCESS":
        raise CommandError("缺少采集页")
    tables = {}
    for name in ("repo_snapshots", "issue_snapshots", "pr_snapshots", "pr_commits",
                 "events", "collection_evidence", "stream_coverages"):
        rows = getattr(run, name).all()
        tables[name] = {"rows": rows.count(), "sha256": digest(rows)}
    return dict(schema="F02-receipt-1", run_id=pk, state=run.state,
                repository=run.repository.slug, github_id=run.repository.github_id,
                profile=run.profile, window=[run.window_start, run.window_end],
                started_at=run.started_at, finished_at=run.finished_at,
                api_version=run.api_version, protocol_hash=run.protocol_hash,
                config_summary=run.config_summary, tables=tables, pages=pages,
                rate_limit_attempts=run.pages.filter(rate_limited=True).count(),
                merged_prs=run.pr_snapshots.filter(merged_at__isnull=False).count(),
                coverage={key: getattr(coverage, key) for key in (
                    "execution_success", "scope_complete", "population_complete", "evidence_complete")},
                streams=list(run.stream_coverages.order_by("stream").values(
                    "stream", "coverage_status", "expected_count", "collected_count", "missing_count")))


class Command(BaseCommand):
    help = "核验本地原始响应，导出或复核 F02 任务清单"

    def add_arguments(self, parser):
        parser.add_argument("run", type=int)
        parser.add_argument("output", type=Path)
        parser.add_argument("--verify", action="store_true")

    def handle(self, run, output, verify, **options):
        body = receipt_bytes(run)
        try:
            if verify:
                if output.read_bytes() != body:
                    raise CommandError("清单与当前采集快照不一致")
            else:
                with output.open("xb") as stream:
                    stream.write(body)
        except OSError as exc:
            raise CommandError(str(exc)) from exc
        self.stdout.write(f"SHA256 {hashlib.sha256(body).hexdigest()}")
