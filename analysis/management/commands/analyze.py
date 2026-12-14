import hashlib
import json
import platform
import re
from pathlib import Path

import radon
from django.core.management.base import BaseCommand, CommandError
from django.db import transaction, IntegrityError

from analysis.models import Repository, AnalysisRun, FixCommit, IssueFixLink, FileSnapshotMetric
from core.git_reader import inspect
from core.traceability import classify


class Command(BaseCommand):
    help = "从本地完整 Git 仓库和离线 PR 记录建立候选样本"

    def add_arguments(self, parser):
        parser.add_argument("repo", type=Path)
        parser.add_argument("manifest", type=Path)

    def handle(self, repo, manifest, **options):
        try:
            raw = manifest.read_bytes()
            data = json.loads(raw.decode("utf-8-sig"))
            slug = data["repository"].lower()
            if not re.fullmatch(r"[a-z0-9-]{1,100}/[a-z0-9_.-]{1,100}", slug):
                raise ValueError("仓库格式应为 owner/name")
            rows = data["samples"]
            if not isinstance(rows, list) or not rows:
                raise ValueError("请提供非空 samples")
        except (OSError, ValueError, TypeError, KeyError, AttributeError) as exc:
            raise CommandError(str(exc)) from exc
        repository, _ = Repository.objects.get_or_create(slug=slug)
        run = AnalysisRun.objects.create(repository=repository,
            source_hash=hashlib.sha256(raw).hexdigest(),
            version=f"offline-v1 / Python {platform.python_version()} / Radon {radon.__version__}")
        try:
            run.state = "RUNNING"
            run.save(update_fields=["state"])
            seen = set()
            for row in rows:
                grade, kind = classify(row)
                sha = row["sha"]
                if sha in seen:
                    raise ValueError("重复 SHA，请先合并或排除多义样本")
                seen.add(sha)
                meta, files = inspect(repo, sha)
                with transaction.atomic():
                    commit = FixCommit.objects.create(run=run, sha=sha, kind=kind, **meta)
                    IssueFixLink.objects.create(commit=commit, issue=row["issue"], pr=row["pr"],
                                                grade=grade, evidence=row)
                    FileSnapshotMetric.objects.bulk_create(
                        [FileSnapshotMetric(commit=commit, **file) for file in files])
            run.state = "SUCCESS"
            run.save(update_fields=["state"])
        except Exception as exc:
            run.error = "写入冲突，请检查运行中的任务" if isinstance(exc, IntegrityError) else str(exc)
            run.state = "FAILED"
            run.save(update_fields=["state", "error"])
            raise CommandError(run.error) from exc
        self.stdout.write(f"Run {run.pk} SUCCESS")
