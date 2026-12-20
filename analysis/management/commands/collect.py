import re

from django.core.management.base import BaseCommand, CommandError
from django.utils.dateparse import parse_datetime

from analysis.models import CollectionRun
from analysis.services.collection_runs import (
    CollectionBindingError, create_collection_run, validate_profile,
    validate_resume_run,
)
from core.collector import collect_repository


class Command(BaseCommand):
    help = "采集指定 GitHub 仓库的 Repository / Issue / PR 基础数据"

    def add_arguments(self, parser):
        parser.add_argument("owner_repo", type=str, help="owner/name 形式")
        parser.add_argument("--run-id", type=int, default=None,
                            help="复用已有 CollectionRun；缺省新建")
        parser.add_argument("--window-start", type=str, default=None,
                            help="窗口起始 ISO 时间（可选，需带时区，如 ...Z）")
        parser.add_argument("--window-end", type=str, default=None,
                            help="窗口结束 ISO 时间（可选，需带时区）")
        parser.add_argument("--profile", type=str, default="research",
                            help="采集 Profile：sample/basic/research")

    @staticmethod
    def _parse_window(raw, label):
        if raw is None:
            return None
        dt = parse_datetime(raw)
        if dt is None:
            raise CommandError(f"非法时间字符串：{label}={raw}")
        if dt.tzinfo is None:
            raise CommandError(f"{label} 必须带时区（UTC 建议使用 'Z' 后缀）")
        return dt

    def handle(self, owner_repo, **options):
        m = re.fullmatch(r"([^/]+)/([^/]+)", owner_repo)
        if not m:
            raise CommandError("仓库应为 owner/name 形式")
        owner, name = m.group(1), m.group(2)
        slug = f"{owner.lower()}/{name.lower()}"

        try:
            profile = validate_profile(options.get("profile"))
        except CollectionBindingError as exc:
            raise CommandError(exc.message) from exc
        start_raw = options.get("window_start")
        end_raw = options.get("window_end")
        window_start = self._parse_window(start_raw, "window-start")
        window_end = self._parse_window(end_raw, "window-end")
        if window_start and window_end and window_start >= window_end:
            raise CommandError("反向时间窗口：window-start 必须早于 window-end")

        run_id = options.get("run_id")
        if run_id:
            try:
                run = CollectionRun.objects.get(pk=run_id)
            except CollectionRun.DoesNotExist:
                raise CommandError(f"run {run_id} 不存在")
            try:
                run = validate_resume_run(
                    run, slug=slug, profile=profile,
                    window_start=window_start, window_end=window_end,
                    start_given=start_raw is not None,
                    end_given=end_raw is not None)
            except CollectionBindingError as exc:
                raise CommandError(exc.message) from exc
        else:
            run = create_collection_run(
                slug, profile=profile,
                window_start=window_start, window_end=window_end)

        try:
            result = collect_repository(run, owner, name)
        except Exception as exc:
            raise CommandError(f"采集失败：{exc}") from exc

        # 终态与覆盖率由 collect_repository 写入（SUCCESS / PARTIAL）
        run.refresh_from_db()
        self.stdout.write(
            f"Run {run.pk} {run.state}: issues={result['issues']} prs={result['prs']} "
            f"issue_timeline={result['issue_timeline']} pr_timeline={result['pr_timeline']} "
            f"pr_commits={result['pr_commits']} compare={result['compare']} "
            f"merge_sha={result['merge_sha']}")
