"""F03 本地 Git 对象准备命令（联网，与分析路径物理分离）。

用法：
    python manage.py fetchrepo owner/name --dest DIR [--branch NAME]

输出 JSON（不含任何凭证）：path / remote_url / default_branch / anchor_sha。
首次 clone，之后 fetch 增量更新；另拉 refs/pull/*/head 供落地验证使用。
Token 仅从环境变量 GITHUB_TOKEN/GH_TOKEN 读取。
"""
import json

from django.core.management.base import BaseCommand, CommandError

from core.fetchrepo import FetchRepoError, fetch_repository, emit_result


class Command(BaseCommand):
    help = "克隆/更新 GitHub 仓库到本地并解析默认分支锚点（F03 落地验证输入）"

    def add_arguments(self, parser):
        parser.add_argument("owner_repo", type=str, help="owner/name 形式")
        parser.add_argument("--dest", type=str, required=True,
                            help="本地目标目录（仓库克隆为 dest/<name>）")
        parser.add_argument("--branch", type=str, default=None,
                            help="默认分支名（缺省按远端 symref 解析）")

    def handle(self, owner_repo, **options):
        if "/" not in owner_repo or owner_repo.count("/") != 1:
            raise CommandError("owner_repo 必须为 owner/name 形式")
        owner, name = owner_repo.split("/", 1)
        if not owner or not name:
            raise CommandError("owner 与 name 均不可为空")
        try:
            result = fetch_repository(owner, name, options["dest"],
                                      branch=options["branch"])
        except FetchRepoError as exc:
            raise CommandError(str(exc))
        # 输出不含凭证；pr_refs_warning 为空时省略
        if not result.get("pr_refs_warning"):
            result.pop("pr_refs_warning", None)
        self.stdout.write(emit_result(result))
        return json.dumps(result)
