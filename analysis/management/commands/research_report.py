"""research_report：F05 研究数据集与统计报告导出（docs/F05-plan.md §8）。

用法：
    python manage.py research_report CHANGE_RUN_ID [--output DIR]
                                      [--mode research|diagnostic]

流程：research_input.load（F04 SUCCESS 准入）→ research_dataset.build
（RQ1 三集合 / RQ2 生产筛选 / RQ3 PR 单位、去重、分组、排除）→
research_metrics.compute → research_qualification.evaluate（四级资格）→
research_quality.assess → research_report.build_summary（research_ready 按
RQ 独立、推断门禁）→ export（pr_samples/file_metrics/function_pairs/
rq1_issues/group_summary.csv + summary.json）。

约束：只读 F03/F04 表；不联网；不修改 qwerty；诊断模式（diagnostic）
`main_statistics_allowed=false`，不得进入论文主统计；旧规则版本仅回放。
"""
from pathlib import Path
from tempfile import TemporaryDirectory

from django.core.management.base import BaseCommand, CommandError

from core.research_input import ResearchInputError
from core.research_report import report


class Command(BaseCommand):
    help = "生成 F05 研究数据集与统计报告（只读 F04 冻结结果）"

    def add_arguments(self, parser):
        parser.add_argument("change_run", type=int,
                            help="F04 ChangeAnalysisRun id（必须 SUCCESS）")
        parser.add_argument("--output", type=str, default=".",
                            help="输出目录")
        parser.add_argument("--mode", choices=["research", "diagnostic"],
                            default="research")

    def handle(self, *args, **options):
        out = Path(options["output"])
        out.mkdir(parents=True, exist_ok=True)
        try:
            with TemporaryDirectory(dir=out) as staging:
                summary, staged = report(
                    options["change_run"], staging,
                    mode=options["mode"].upper())
                paths = {}
                for key, filename in staged.items():
                    target = out / Path(filename).name
                    Path(filename).replace(target)
                    paths[key] = target
        except ResearchInputError as exc:
            raise CommandError(str(exc))

        for name in ("pr_samples", "file_metrics", "function_pairs",
                     "rq1_issues", "group_summary", "summary"):
            self.stdout.write(f"{name}: {paths[name]}")
        ready = summary["research_ready"]
        self.stdout.write(
            f"mode={summary['mode']} "
            f"main_statistics_allowed={summary['main_statistics_allowed']} "
            "research_ready=" + " ".join(
                f"{rq}={block['ready']}" for rq, block in sorted(ready.items())))
        return None