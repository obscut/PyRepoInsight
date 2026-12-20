"""evidence_manifest：导出/复核 F02.2 补采证据清单（F03/1.3，A4.1 P0-02）。

用法：
    python manage.py evidence_manifest RUN_ID OUTPUT     导出清单
    python manage.py evidence_manifest RUN_ID OUTPUT --verify   复核一致

输出 SHA256 为证据清单摘要（与 trace summary 的 evidence_manifest_sha256、
TraceRun.evidence_manifest_sha256 同一口径）。
"""
from pathlib import Path

from django.core.management.base import BaseCommand, CommandError

from analysis.models import CollectionRun
from core import evidence_manifest


class Command(BaseCommand):
    help = "导出或复核 F02.2 补采证据清单（ClosingEvidence）"

    def add_arguments(self, parser):
        parser.add_argument("run", type=int)
        parser.add_argument("output", type=Path)
        parser.add_argument("--verify", action="store_true")

    def handle(self, run, output, verify, **options):
        try:
            run_obj = CollectionRun.objects.select_related("repository").get(pk=run)
        except CollectionRun.DoesNotExist as exc:
            raise CommandError(f"run {run} 不存在") from exc
        body = evidence_manifest.dump(run_obj)
        try:
            if verify:
                if output.read_bytes() != body:
                    raise CommandError("证据清单与当前补采数据不一致")
            else:
                with output.open("xb") as stream:
                    stream.write(body)
        except OSError as exc:
            raise CommandError(str(exc)) from exc
        self.stdout.write(f"SHA256 {evidence_manifest.digest(run_obj)}")