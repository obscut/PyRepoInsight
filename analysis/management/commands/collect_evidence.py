"""collect_evidence：F02.2 GraphQL 直接关闭证据补采（docs/F02.2-evidence-design.md）。

挂在既有冻结 CollectionRun 上补采：只写入 ClosingEvidence 新表与
evidence_graphql 审计页，不改动该 Run 任何既有行、state 与 coverage。
补采完成后用 collection_manifest 重新导出 F02 回执，并用 evidence_manifest
导出证据清单；两者叠加构成 F03/1.3 的独立输入版本。
"""
import re

from django.core.management.base import BaseCommand, CommandError

from analysis.models import CollectionRun
from core.evidence_collect import ClosingEvidenceCollector
from core.github_client import GitHubClient


class Command(BaseCommand):
    help = "对既有 CollectionRun 补采 GraphQL 直接关闭证据（只读）"

    def add_arguments(self, parser):
        parser.add_argument("owner_repo", type=str, help="owner/name 形式")
        parser.add_argument("--run-id", type=int, required=True,
                            help="挂载的既有冻结 CollectionRun")

    def handle(self, owner_repo, **options):
        m = re.fullmatch(r"([^/]+)/([^/]+)", owner_repo)
        if not m:
            raise CommandError("仓库应为 owner/name 形式")
        owner, name = m.group(1), m.group(2)
        slug = f"{owner.lower()}/{name.lower()}"
        try:
            run = CollectionRun.objects.get(pk=options["run_id"])
        except CollectionRun.DoesNotExist:
            raise CommandError(f"run {options['run_id']} 不存在")
        if run.repository.slug != slug:
            raise CommandError(
                f"run {run.pk} 仓库身份不一致：{run.repository.slug} != {slug}")
        if run.state not in ("SUCCESS", "PARTIAL"):
            raise CommandError(
                f"补采只允许挂在 SUCCESS/PARTIAL 的冻结运行上，当前 {run.state}")
        if (run.profile or "research") != "research":
            raise CommandError("补采只允许 research Profile")

        client = GitHubClient()
        # 真实客户端必定带 token 属性（缺环境变量时为空串）；测试注入的假客户端
        # 无该属性，视为已显式注入，不做环境变量前置校验。
        token = getattr(client, "token", None)
        if token is not None and not token:
            raise CommandError("缺少 GITHUB_TOKEN/GH_TOKEN 环境变量")
        stats = ClosingEvidenceCollector(client, run).collect(owner, name)
        self.stdout.write(
            f"run {run.pk}: prs={stats['prs']} issues={stats['issues']} "
            f"evidence={stats['evidence']}")
