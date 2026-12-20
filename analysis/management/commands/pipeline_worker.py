"""pipeline_worker：F08 本地任务队列工作进程。

用法：
    python manage.py pipeline_worker                 # 常驻轮询（间隔=心跳秒数）
    python manage.py pipeline_worker --once          # 处理完当前可领取任务后退出
    python manage.py pipeline_worker --interval 5    # 空闲轮询间隔（秒）
    python manage.py pipeline_worker --max-jobs 10  # 本次最多处理任务数

启动先回收租约过期的失联任务（RUNNING 心跳早于 LEASE 秒数 → INTERRUPTED）；
领取采用条件更新 + 租约令牌，持租约者逐阶段刷新心跳。不引入 Redis/Celery。
"""
from __future__ import annotations

from django.core.management.base import BaseCommand

from analysis.services import pipeline


class Command(BaseCommand):
    help = "运行 F08 本地任务队列工作进程（单进程、SQLite、租约恢复）"

    def add_arguments(self, parser):
        parser.add_argument("--once", action="store_true",
                            help="处理完当前可领取任务后退出")
        parser.add_argument("--interval", type=float, default=None,
                            help="空闲轮询间隔秒数（默认心跳间隔）")
        parser.add_argument("--max-jobs", type=int, default=None,
                            help="本次最多处理任务数")
        parser.add_argument("--lease-owner", type=str, default=None,
                            help="租约令牌（默认 主机名:PID）")

    def handle(self, *args, **options):
        from analysis.services import demo

        # F09：演示模式（config.demo_settings）只放行本地 EXPORT；
        # 独立配置（config.settings）不设置 PYREPO_DEMO_MODE，adapter 保持 None。
        adapter = demo.DemoGuardAdapter() if demo.is_demo_mode() else None
        processed = pipeline.run_worker(
            adapter=adapter,
            once=options["once"],
            interval=options["interval"],
            max_jobs=options["max_jobs"],
            lease_owner=options["lease_owner"])
        self.stdout.write(f"worker 退出：处理任务 {processed} 个")
        return None
