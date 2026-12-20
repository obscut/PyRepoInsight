"""F03 离线追踪命令（docs/F03-plan.md §3 拟议命令）。

用法：
    python manage.py trace --collection ID --manifest PATH
        [--git PATH] [--mode research|diagnostic]
        [--expected-sha256 SHA] [--output DIR]

流程：begin（准入+指纹）→ build（证据边）→ build_landings（落地验证）
→ apply_grades（等级）→ export（edges/landings/exclusions/summary）
→ finish(True)；异常时 abort（仅当 begin 已完成才改写 RUNNING 终态）。

输出不含令牌与完整正文；F02 表与旧表 qwerty 零写入。
"""
from pathlib import Path
from tempfile import TemporaryDirectory

from django.core.management.base import BaseCommand, CommandError

from core.trace_grades import apply_grades
from core.trace_input import TraceContext, TraceInputError
from core.trace_landings import build_landings
from core.trace_links import build
from core.trace_report import export


class Command(BaseCommand):
    help = "离线追踪 Issue-PR-Commit 缺陷修复链路并导出证据产物（F03）"

    def add_arguments(self, parser):
        parser.add_argument("--collection", type=int, required=True,
                            help="CollectionRun id（必须与清单一致）")
        parser.add_argument("--manifest", type=str, required=True,
                            help="collection_manifest 导出的 F02 回执路径")
        parser.add_argument("--expected-sha256", type=str, default="",
                            help="清单 SHA-256（可选，给定则强制一致）")
        parser.add_argument("--git", type=str, default="",
                            help="本地 Git 对象目录（fetchrepo 输出，可缺省）")
        parser.add_argument("--mode", type=str, default="research",
                            choices=["research", "diagnostic"],
                            help="research=正式路径；diagnostic=显式诊断")
        parser.add_argument("--output", type=str, default=".",
                            help="输出目录（edges/landings/exclusions/summary）")

    def handle(self, *args, **options):
        ctx = TraceContext(
            collection_run_id=options["collection"],
            manifest_path=options["manifest"],
            expected_sha256=options["expected_sha256"],
            git_path=options["git"],
            mode=options["mode"].upper())
        try:
            ctx.begin()
            build(ctx)
            build_landings(ctx)
            apply_grades(ctx)
            out = Path(options["output"])
            out.mkdir(parents=True, exist_ok=True)
            # 校验完成前不发布临时结果。summary 最后发布。
            with TemporaryDirectory(dir=out) as staging:
                staged = export(ctx, staging)
                ctx.finish(True)
                paths = {}
                for key, filename in staged.items():
                    target = out / Path(filename).name
                    Path(filename).replace(target)
                    paths[key] = target
        except TraceInputError as exc:
            ctx.abort(str(exc))
            raise CommandError(str(exc))
        except Exception:
            ctx.abort("未预期异常，终止")
            raise
        for name in ("edges", "landings", "exclusions", "summary"):
            self.stdout.write(f"{name}: {paths[name]}")
        return None
