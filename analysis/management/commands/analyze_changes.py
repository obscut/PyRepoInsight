"""analyze_changes：F04 修复前后代码分析命令（docs/F04-plan.md §5）。

用法：
    python manage.py analyze_changes --trace-run ID [--git PATH] [--output DIR]

流程：build_input（F03 冻结结果准入/逐条拒绝原因）→ input_digest（输入指纹）
→ open_change_run（同输入同规则复用；失败/残留运行先清空本运行产物）
→ analyze_changeset（每 PR：Git 差异 → 文件变更 → AST → 匹配 → 度量落库）
→ finish → export（changesets/files/functions.csv + summary.json）。

约束：全程离线；只读 F02/F03 表与本地 Git（仅 rev-parse/cat-file/diff-tree，
绝不 checkout/reset）；零写入 qwerty 旧表；空输入正常结束并报告零有效样本；
单 PR 未预期异常不中断整批，记入 summary.failures。
"""
from pathlib import Path
from tempfile import TemporaryDirectory

from django.core.management.base import BaseCommand, CommandError

from analysis.models import TraceRun
from core.change_input import (
    ChangeInputError,
    build_input,
    finish_change_run,
    input_digest,
    open_change_run,
)
from core.change_metrics import analyze_changeset
from core.change_report import export


class Command(BaseCommand):
    help = "对 F03 冻结结果执行修复前后代码分析并导出度量（F04）"

    def add_arguments(self, parser):
        parser.add_argument("--trace-run", type=int, required=True,
                            help="F03 TraceRun id（必须 SUCCESS + RESEARCH）")
        parser.add_argument("--git", type=str, default="",
                            help="本地 Git 对象目录（可覆盖 git_anchor 中的 PATH）")
        parser.add_argument("--output", type=str, default=".",
                            help="输出目录（changesets/files/functions/summary）")

    def handle(self, *args, **options):
        try:
            trace_run = TraceRun.objects.select_related(
                "collection_run__repository").get(pk=options["trace_run"])
        except TraceRun.DoesNotExist:
            raise CommandError(f"TraceRun {options['trace_run']} 不存在")

        try:
            result = build_input(trace_run, options["git"])
        except ChangeInputError as exc:
            raise CommandError(str(exc))

        digest = input_digest(result.records)
        change_run, reused = open_change_run(trace_run, digest)
        failures = []
        if not reused:
            try:
                for record in result.records:
                    try:
                        analyze_changeset(change_run, record, result.git_path)
                    except Exception as exc:  # 单 PR 失败不中断整批
                        failures.append(dict(
                            pr=record.pr_number,
                            reason=f"{type(exc).__name__}: {exc}"))
                finish_change_run(
                    change_run, not failures,
                    error="；".join(f"pr#{f['pr']}: {f['reason']}"
                                    for f in failures))
            except Exception:
                finish_change_run(change_run, False, error="未预期异常，终止")
                raise

        out = Path(options["output"])
        out.mkdir(parents=True, exist_ok=True)
        # 校验完成前不发布临时结果。summary 最后发布。
        with TemporaryDirectory(dir=out) as staging:
            staged = export(change_run, staging, failures=failures,
                            rejections=result.rejections)
            paths = {}
            for key, filename in staged.items():
                target = out / Path(filename).name
                Path(filename).replace(target)
                paths[key] = target

        for name in ("changesets", "files", "functions", "summary"):
            self.stdout.write(f"{name}: {paths[name]}")
        self.stdout.write(
            f"run {change_run.pk}: state={change_run.state} "
            f"reused={reused} "
            f"records={len(result.records)} rejections={len(result.rejections)} "
            f"failures={len(failures)}")
        return None