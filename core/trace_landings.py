"""F03.3 Landing 构建与 LANDED 提交边（docs/F03-plan.md §2-§3）。

- 对全部 PR 快照核验落地范围（独立于 Issue-PR 关联）；
- 仅 CONFIRMED 输出 landed_commits（无法验证时不输出落地范围），
  并写入 PRCommitEdge(role=LANDED, source=LOCAL_GIT)，与成员边分离；
- Landing 按 (run, pr, base_sha, head_sha) 幂等更新，重复执行不产生新行。
"""
from __future__ import annotations

from django.utils import timezone

from analysis.models import Landing, PRCommitEdge, PullRequestSnapshot
from core.trace_git import verify_landing


def git_path_from_anchor(git_anchor: str) -> str:
    if not git_anchor or "@" not in git_anchor:
        return ""
    return git_anchor.rsplit("@", 1)[0]


def build_landings(ctx) -> dict:
    trace_run = ctx.trace_run
    run = ctx.frozen.run
    git_path = git_path_from_anchor(trace_run.git_anchor)
    confirmed = rows = 0
    landed_edges = 0
    prs = PullRequestSnapshot.objects.filter(run=run).order_by("number")
    for pr in prs:
        members = sorted(set(pr.commits.values_list("sha", flat=True)))
        decision = verify_landing(git_path, pr, members, trace_run.git_anchor.rsplit("@", 1)[-1])
        Landing.objects.update_or_create(
            run=trace_run, pr_snapshot=pr,
            base_sha=pr.observed_base_sha or "",
            head_sha=pr.observed_head_sha or "",
            defaults=dict(
                merge_strategy=decision.merge_strategy,
                verification_method=decision.verification_method,
                scope_status=decision.scope_status,
                landed_commits=decision.landed_commits,
                error_reason=decision.error_reason,
                verified_at=timezone.now()))
        rows += 1
        if decision.scope_status == "CONFIRMED":
            confirmed += 1
            for sha in decision.landed_commits:
                _, created = PRCommitEdge.objects.get_or_create(
                    run=trace_run, pr_snapshot=pr, sha=sha, role="LANDED",
                    defaults={"source": "LOCAL_GIT"})
                if created:
                    landed_edges += 1
    return dict(
        landings=rows,
        confirmed=confirmed,
        landed_edges=PRCommitEdge.objects.filter(
            run=trace_run, role="LANDED").count())
