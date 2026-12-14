import csv
import hashlib
import io
import json
from pathlib import Path
from zipfile import ZipFile, ZIP_DEFLATED

from django.core.management.base import BaseCommand, CommandError

from analysis.models import AnalysisRun
from analysis.reporting import samples_for
from core.research import describe


def table(header, rows):
    buf = io.StringIO(newline="")
    writer = csv.writer(buf, lineterminator="\n")
    writer.writerow(header.split())
    writer.writerows(rows)
    return buf.getvalue().encode("utf-8")


class Command(BaseCommand):
    help = "导出离线候选研究包，不含原文或源码"

    def add_arguments(self, parser):
        parser.add_argument("run", type=int)
        parser.add_argument("output", type=Path)

    def handle(self, run, output, **options):
        try:
            obj = AnalysisRun.objects.select_related("repository").get(pk=run, state="SUCCESS")
        except AnalysisRun.DoesNotExist as exc:
            raise CommandError("需要成功任务") from exc
        rows = list(samples_for(obj))
        files = {
            "commits.csv": table("sha parent month merge issue pr grade kind max_cc",
                ((c.sha, c.parent, c.month, int(c.merge), c.link.issue, c.link.pr,
                  c.link.grade, c.kind, score) for c, score in rows)),
            "file_snapshot_metrics.csv": table("sha ordinal change status loc max_cc mi",
                ((c.sha, i, f.change, f.status, f.metrics.get("loc"),
                  f.metrics.get("max_cc"), f.metrics.get("mi"))
                 for c, _ in rows for i, f in enumerate(sorted(c.files.all(), key=lambda x: x.pk), 1))),
            "summary.csv": table("kind candidates valid median_max_cc", describe(rows)),
            "README.md": "仅供复算离线候选分组。无全量分母，无法核验 GitHub 关联。不得据此推断仓库缺陷率。\n".encode(),
            "data_dictionary.md": (
                "UTF-8 CSV，空字段表示缺失。sha 为提交，parent 为第一父提交，month 为 UTC 提交月，"
                "merge=1 为合并。issue/pr 为导入编号，grade 为证据等级，kind 为分类。"
                "ordinal 是提交内文件序号，change 是 Git 变更码，status 是测量状态。"
                "loc 为旧文件物理行数，mi 为可维护性指数。max_cc 为最大块圈复杂度，提交取有效文件的最大值。"
                "candidates 是同类 B 级提交数，valid 是有值数，median_max_cc 为有效提交的中位数。\n"
            ).encode(),
        }
        meta = dict(schema="3.0-offline.1", scope="candidate_only", complete=False,
                    window=None, collected_at=None, run_id=run, repository=obj.repository.slug,
                    analyzed_at=obj.created.isoformat(), toolchain=obj.version, source_sha256=obj.source_hash,
                    unit="commit", baseline="first_parent", included_grade="B",
                    sha256={k: hashlib.sha256(v).hexdigest() for k, v in files.items()})
        files["metadata.json"] = json.dumps(meta, indent=2, sort_keys=True).encode()
        try:
            with ZipFile(output, "x", compression=ZIP_DEFLATED) as archive:
                for name, payload in files.items():
                    archive.writestr(name, payload)
        except OSError as exc:
            raise CommandError(str(exc)) from exc
        self.stdout.write(str(output))
