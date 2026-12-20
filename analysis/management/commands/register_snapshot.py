"""register_snapshot：F08.1 运行登记（C0 骨架）。

用法：
    # 登记既有 F03/F04/F05 结果的受控副本（只读源目录，不联网）
    python manage.py register_snapshot --collection 7 --trace 12 --change 6 \
        --trace-dir var/trace/run7_f0314 \
        --change-dir var/f04/run7_f041_f0314 \
        --report-dir var/f05/run7_f0511

    # 登记自包含脱敏夹具（tests/fixtures/v3/<name>）
    python manage.py register_snapshot --fixture normal

相同输入复用既有快照（输出 reused=True），不重复复制。
"""
from pathlib import Path

from django.core.management.base import BaseCommand, CommandError

from analysis.models import AnalysisSnapshot
from analysis.services import snapshots as snapshot_service
from analysis.services.snapshots import SnapshotRegistrationError


class Command(BaseCommand):
    help = "登记既有分析结果为冻结快照（F08.1）；或登记自包含夹具"

    def add_arguments(self, parser):
        parser.add_argument("--collection", type=int, help="CollectionRun id")
        parser.add_argument("--trace", type=int, help="TraceRun id")
        parser.add_argument("--change", type=int, help="ChangeAnalysisRun id")
        parser.add_argument("--trace-dir", type=str, default="", help="F03 产物目录")
        parser.add_argument("--change-dir", type=str, default="", help="F04 产物目录")
        parser.add_argument("--report-dir", type=str, default="", help="F05 产物目录")
        parser.add_argument("--fixture", type=str, default="",
                            help="夹具名（tests/fixtures/v3/<name>）或夹具目录路径")
        parser.add_argument("--source", type=str, default="",
                            choices=["", "REAL", "LEGACY"],
                            help="覆盖来源标记（REAL/LEGACY；FIXTURE 由夹具固定）")

    def handle(self, *args, **options):
        try:
            if options["fixture"]:
                snapshot, reused = snapshot_service.register_from_fixture(
                    options["fixture"])
            else:
                missing = [name for name in ("collection", "trace", "change",
                                             "trace_dir", "change_dir", "report_dir")
                           if not options.get(name)]
                if missing:
                    raise CommandError(
                        "缺少参数：" + ", ".join("--" + m.replace("_", "-")
                                                for m in missing))
                snapshot, reused = snapshot_service.register_from_runs(
                    options["collection"], options["trace"], options["change"],
                    Path(options["trace_dir"]), Path(options["change_dir"]),
                    Path(options["report_dir"]),
                    source=options["source"] or None)
        except SnapshotRegistrationError as exc:
            raise CommandError(f"[{exc.code}] {exc.message}")

        sections = snapshot_service.available_sections(snapshot.id)
        self.stdout.write(
            f"snapshot: {snapshot.id}\n"
            f"repo: {snapshot.repository}\n"
            f"source: {snapshot.source}\n"
            f"window: {snapshot.window_start.isoformat()} .. "
            f"{snapshot.window_end.isoformat()}\n"
            f"anchor: {snapshot.git_anchor_sha}\n"
            f"sections: {','.join(sections) or '-'}\n"
            f"manifest_sha256: {snapshot.manifest_sha256}\n"
            f"reused: {str(reused).lower()}")
        return None