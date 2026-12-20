"""history：为登记快照生成不可变的 F06 仓库历史版本（history-1）。

用法：
    # 生成 / 复算历史（相同输入复用既有版本，不回写旧目录）
    python manage.py history --snapshot <uuid>
    python manage.py history --snapshot <uuid> --git var/trace_repos/httpx

    # 仅计算不落盘（调试用）
    python manage.py history --snapshot <uuid> --no-write

退出非零并打印 [错误码] 信息：HISTORY_MISSING / HISTORY_INCOMPLETE /
NOT_FOUND / INVALID_PARAM。
"""
from __future__ import annotations

from django.core.management.base import BaseCommand, CommandError

from analysis.services import history as history_service
from analysis.services.contracts import GatewayError


class Command(BaseCommand):
    help = "生成 F06 仓库历史（提交链 / 月度 / 热点 / Bug 落地指标）"

    def add_arguments(self, parser):
        parser.add_argument("--snapshot", required=True, help="快照 UUID")
        parser.add_argument("--git", default="",
                            help="本地 Git 对象目录（默认取快照登记的 git_path）")
        parser.add_argument("--no-write", action="store_true",
                            help="仅计算，不发布历史产物")

    def handle(self, *args, **options):
        try:
            result = history_service.generate_history(
                options["snapshot"], git_path=options["git"],
                write=not options["no_write"])
        except GatewayError as exc:
            raise CommandError(f"[{exc.code}] {exc.message}")

        history = result["history"]
        totals = history.get("totals") or {}
        completeness = history.get("completeness") or {}
        self.stdout.write(
            f"snapshot: {result['snapshot_id']}\n"
            f"repo: {history.get('repo')}\n"
            f"revision: {result['revision']}\n"
            f"reused: {str(result['reused']).lower()}\n"
            f"protocol_digest: {result['protocol_digest']}\n"
            f"window: {history['window']['start']} .. {history['window']['end']}\n"
            f"commits: {totals.get('commits')} merges: {totals.get('merges')} "
            f"touches: {totals.get('touches')} text_churn: {totals.get('text_churn')}\n"
            f"completeness: commits_completed={completeness.get('commits_completed')} "
            f"diffs_completed={completeness.get('diffs_completed')} "
            f"missing={len(completeness.get('missing_objects') or [])}")
        return None
