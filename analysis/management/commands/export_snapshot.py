"""export_snapshot：从已发布快照构建离线交付包（bundle-1）。

用法：
    python manage.py export_snapshot <snapshot_uuid>
    python manage.py export_snapshot <snapshot_uuid> --output var/exports/demo.zip

构建产物以只追加 Artifact 登记到快照的 bundle 区块（kind=report_bundle，
新 revision，不回写旧包）；原 var/trace、var/f04、var/f05 目录不被修改。
"""
from __future__ import annotations

from pathlib import Path

from django.conf import settings
from django.core.management.base import BaseCommand, CommandError

from analysis.services import pipeline
from core import bundle


class Command(BaseCommand):
    help = "导出已发布快照的可校验离线交付包（ZIP, bundle-1）"

    def add_arguments(self, parser):
        parser.add_argument("snapshot_id", type=str, help="快照 UUID")
        parser.add_argument("--output", type=str, default="",
                            help="ZIP 输出路径（默认 var/exports/<uuid>.zip）")

    def handle(self, snapshot_id, **options):
        output = options["output"] or str(
            Path(settings.PYREPO_SNAPSHOT_DIR).parent / "exports"
            / f"{snapshot_id}.zip")
        try:
            built = bundle.build_bundle(snapshot_id, output)
            artifact = pipeline.attach_bundle_artifact(snapshot_id, built)
        except bundle.BundleBuildError as exc:
            raise CommandError(f"[{exc.code}] {exc.message}")

        self.stdout.write(
            f"bundle: {built['path']}\n"
            f"bytes: {built['bytes']}\n"
            f"sha256: {built['sha256']}\n"
            f"artifact: {artifact.id} revision={artifact.revision}\n"
            f"manifest digest: {built['manifest']['digest']}")
        return None
