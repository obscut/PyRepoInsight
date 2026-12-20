"""verify_bundle：离线流式校验交付包（bundle-1）。

用法：
    python manage.py verify_bundle var/exports/demo.zip

不解压到工作区；逐条核对：绝对路径 / 父目录段 / 反斜杠、重复条目、符号链接、
大小上限、清单覆盖（无清单外/缺失文件）、逐文件大小与 SHA-256、清单摘要。
校验通过退出码 0；任一失败退出码 1 并打印机器可读 code。
"""
from __future__ import annotations

import sys

from django.core.management.base import BaseCommand, CommandError

from core import bundle


class Command(BaseCommand):
    help = "离线校验 F08 交付包 ZIP（路径安全 / 清单 / 大小 / SHA-256）"

    def add_arguments(self, parser):
        parser.add_argument("zip_path", type=str, help="交付包 ZIP 路径")
        parser.add_argument("--recompute", action="store_true",
                            help="校验通过后打印清单内最小统计数据（离线复算）")

    def handle(self, zip_path, **options):
        try:
            result = bundle.verify_bundle(zip_path)
            recomputed = None
            if options["recompute"]:
                recomputed = bundle.recompute_summary(zip_path)
        except bundle.BundleVerifyError as exc:
            self.stderr.write(f"[{exc.code}] {exc.message}")
            sys.exit(1)
        self.stdout.write(
            f"OK：{result['file_count']} 个条目，{result['total_bytes']} 字节\n"
            f"manifest digest: {result['digest']}")
        if recomputed is not None:
            self.stdout.write(bundle.json_dumps(recomputed))
        return None
