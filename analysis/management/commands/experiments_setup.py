"""FIX-06：加载实验产物到配置目录（只读边界内的本地复制）。

- 默认把随源码包携带的内置示例目录复制到 ``PYREPO_EXPERIMENT_DIR``；
  ``--source <目录>`` 可从外部目录导入已有离线实验产物（每个子目录为一个实验）。
- 本命令不执行实验代码、不调用子进程、不发起网络请求；仅在本地文件系统
  复制 JSON / 文本产物，实验中心页面始终保持只读。
"""
from __future__ import annotations

import shutil
from pathlib import Path

from django.conf import settings
from django.core.management.base import BaseCommand, CommandError


class Command(BaseCommand):
    help = "加载实验产物：复制内置示例（默认）或从外部目录导入到 PYREPO_EXPERIMENT_DIR"

    def add_arguments(self, parser):
        parser.add_argument("--source", type=Path, default=None,
                            help="外部实验产物目录；缺省使用随包内置示例目录")
        parser.add_argument("--force", action="store_true",
                            help="覆盖目标目录下已存在的同名实验子目录")

    def handle(self, source, force, **options):
        if source is not None:
            source = Path(source)
        dest = Path(getattr(
            settings, "PYREPO_EXPERIMENT_DIR",
            settings.BASE_DIR / "var" / "extensions" / "experiments"))
        if source is None:
            source = Path(getattr(
                settings, "PYREPO_EXPERIMENT_SAMPLE_DIR",
                settings.BASE_DIR / "analysis" / "fixtures" / "experiments"))
        if not source.exists() or not source.is_dir():
            raise CommandError(f"来源目录不存在或不是目录：{source}")
        dest.mkdir(parents=True, exist_ok=True)

        copied: list[str] = []
        skipped: list[str] = []
        for child in sorted(source.iterdir()):
            if not child.is_dir():
                continue
            target = dest / child.name
            if target.exists():
                if not force:
                    skipped.append(child.name)
                    continue
                shutil.rmtree(target)
            shutil.copytree(child, target)
            copied.append(child.name)

        self.stdout.write(f"目标目录：{dest}")
        self.stdout.write(f"已复制 {len(copied)} 个实验：{', '.join(copied) if copied else '—'}")
        if skipped:
            self.stdout.write(
                f"跳过已存在 {len(skipped)} 个（加 --force 覆盖）：{', '.join(skipped)}")
