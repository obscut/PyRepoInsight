"""FIX-11 真实业务离线集成测试：11 阶段全链路，仅替换外部网络边界。

被测对象：默认 :class:`RealAdapter` + 真实 F02→F08 业务实现：
- F02 真实采集器（Repository/Issue/PR/MergeSHA/Timeline/Commits/Compare）
  + F02.2 真实 ClosingEvidenceCollector（GraphQL 补采）；
- 共享 CollectionRun 工厂与 Collection Manifest 序列化（FIX-08/FIX-09）；
- F03 真实 TraceContext / trace_links / trace_landings / trace_grades / trace_report；
- F04 真实 change_input / change_metrics（AST + Radon）/ change_report；
- F05 真实 research_report.report；
- F08 真实暂存登记 / HISTORY / VALIDATE / PUBLISH；
- 独立 EXPORT 任务真实 core.bundle + verify_bundle --recompute 离线复算。

注入边界仅两处（外部网络 / 远端 Git）：
- ``github_client``：替代 GitHub HTTP（REST/GraphQL），返回固定的离线响应；
- ``fetch_repo``：替代克隆远端 Git，指向本地临时 git 仓库与冻结锚点。
不注入任何业务协作者（collect_repo/evidence/receipt/trace/change/report/history
全部走真实默认实现，测试开头显式断言）。
"""
from __future__ import annotations

import json
import os
import subprocess
from pathlib import Path

import pytest
from django.core.management import call_command

from analysis.models import (
    Artifact,
    ChangeAnalysisRun,
    ChangeSet,
    ClosingEvidence,
    CollectionCoverage,
    CollectionPage,
    CollectionRun,
    FileChange,
    IssuePREdge,
    IssueSnapshot,
    Landing,
    PipelineJob,
    PullRequestSnapshot,
    TraceRun,
)
from analysis.services import gateway, jobs, pipeline, storage
from analysis.services.adapters import RealAdapter
from analysis.services.jobs import is_provisional
from analysis.services.readers import read_csv, read_json
from analysis.services import snapshots as snapshot_service
from core import bundle, raw_payloads
from core.collector import _protocol_hash
from core.github_client import ApiResponse

OWNER, NAME = "acme", "widget"
REPO = f"{OWNER}/{NAME}"
WINDOW_START = "2026-01-01T00:00:00Z"
WINDOW_END = "2026-04-01T00:00:00Z"

# 窗口内的三个时间点（提交时间 / PR 合并与 Issue 关闭时间）
T_BASE = "2026-01-05T10:00:00+00:00"
T_HEAD = "2026-01-12T10:00:00+00:00"
T_MERGE = "2026-01-15T12:00:00+00:00"
MERGED_AT = "2026-01-15T12:00:00Z"
ISSUE_CREATED = "2026-01-06T00:00:00Z"
PR_CREATED = "2026-01-10T00:00:00Z"

# 修复前/后生产源码：add() 增加分支（CC↑）、新增 guard()（ADDED）
CALC_BEFORE = '''\
"""demo calculator."""


def add(a, b):
    return a + b


def unchanged(x):
    return x + 1
'''

CALC_AFTER = '''\
"""demo calculator."""


def add(a, b):
    if a is None or b is None:
        return 0
    return a + b


def unchanged(x):
    return x + 1


def guard(value):
    return value if value is not None else 0
'''


# ----------------------------------------------------------------------
# 本地 git 仓库（远端 Git 边界替身；仅用真实 git 对象构造合并历史）
# ----------------------------------------------------------------------
def _git(repo: Path, *args: str, env: dict | None = None) -> str:
    proc = subprocess.run(
        ["git", "-C", str(repo), *args],
        capture_output=True, text=True, env=env)
    if proc.returncode != 0:
        raise RuntimeError(f"git {' '.join(args)} -> {proc.returncode}: {proc.stderr}")
    return proc.stdout.strip()


def _commit(repo: Path, message: str, date: str) -> str:
    env = os.environ.copy()
    env.update({
        "GIT_AUTHOR_NAME": "Dev", "GIT_AUTHOR_EMAIL": "dev@example.com",
        "GIT_COMMITTER_NAME": "Dev", "GIT_COMMITTER_EMAIL": "dev@example.com",
        "GIT_AUTHOR_DATE": date, "GIT_COMMITTER_DATE": date,
    })
    _git(repo, "add", "-A", env=env)
    _git(repo, "commit", "-q", "-m", message, env=env)
    return _git(repo, "rev-parse", "HEAD", env=env)


def _build_git_repo(tmp_path: Path):
    """构造带普通双父合并提交的本地仓库，返回 (path, base, head, merge)。"""
    repo = tmp_path / "origin"
    repo.mkdir()
    _git(repo, "init", "-q")
    _git(repo, "checkout", "-q", "-b", "main")
    (repo / "src").mkdir()
    (repo / "src" / "__init__.py").write_text("", encoding="utf-8")
    (repo / "src" / "calc.py").write_text(CALC_BEFORE, encoding="utf-8")
    base = _commit(repo, "chore: base calculator", T_BASE)

    _git(repo, "checkout", "-q", "-b", "fix-none")
    (repo / "src" / "calc.py").write_text(CALC_AFTER, encoding="utf-8")
    head = _commit(repo, "fix: handle None inputs in add (#1)", T_HEAD)

    _git(repo, "checkout", "-q", "main")
    env = os.environ.copy()
    env.update({
        "GIT_AUTHOR_NAME": "Dev", "GIT_AUTHOR_EMAIL": "dev@example.com",
        "GIT_COMMITTER_NAME": "Dev", "GIT_COMMITTER_EMAIL": "dev@example.com",
        "GIT_AUTHOR_DATE": T_MERGE, "GIT_COMMITTER_DATE": T_MERGE,
    })
    _git(repo, "merge", "--no-ff", "fix-none", "-m",
         "Merge pull request #1 from acme/fix-none", env=env)
    merge = _git(repo, "rev-parse", "HEAD", env=env)
    return repo, base, head, merge


# ----------------------------------------------------------------------
# GitHub HTTP 边界替身（仅网络层；响应体为离线固定 JSON）
# ----------------------------------------------------------------------
class _FakeGitHubClient:
    """替代 GitHub REST/GraphQL HTTP：只返回固定响应，不含业务判定。"""

    def __init__(self, *, base_sha: str, head_sha: str, merge_sha: str):
        self.base_sha = base_sha
        self.head_sha = head_sha
        self.merge_sha = merge_sha
        self.calls: list = []
        repo_slug = f"{OWNER}/{NAME}"
        repo_ref = {"id": 424242, "fork": False, "name": NAME,
                    "owner": {"login": OWNER}}
        issue_item = {
            "number": 1, "node_id": "I_1",
            "title": "Crash when add receives None",
            "body": "add() crashes when an argument is None.",
            "created_at": ISSUE_CREATED, "closed_at": MERGED_AT,
            "updated_at": MERGED_AT,
            "labels": [{"name": "bug"}],
        }
        pr_item = {
            "number": 1, "state": "closed", "node_id": "PR_1",
            "title": "Fix crash on None input",
            "body": "Fixes #1",
            "labels": [{"name": "bug"}],
            "created_at": PR_CREATED, "merged_at": MERGED_AT,
            "updated_at": MERGED_AT,
            "base": {"sha": base_sha, "ref": "main", "repo": repo_ref},
            "head": {"sha": head_sha, "ref": "fix-none", "repo": repo_ref},
        }
        # Issue #1 与 PR #1 共用 GitHub 的 issue timeline 端点（仅此一个 PR/Issue 样本）
        timeline_events = [{
            "id": 9001, "event": "closed", "created_at": MERGED_AT,
            "commit_id": merge_sha, "actor": {"login": "acme-bot"},
        }]
        compare_body = {
            "status": "ahead", "ahead_by": 1, "behind_by": 0,
            "total_commits": 1,
            "base_commit": {"sha": base_sha},
            "merge_base_commit": {"sha": base_sha},
            "commits": [{"sha": head_sha}],
        }
        self._gets = {
            f"/repos/{OWNER}/{NAME}": {
                "id": 424242, "name": NAME, "default_branch": "main",
                "fork": False, "owner": {"login": OWNER},
                "updated_at": MERGED_AT,
            },
        }
        self._pages = {
            f"/repos/{OWNER}/{NAME}/issues": [issue_item],
            f"/repos/{OWNER}/{NAME}/pulls": [pr_item],
            f"/repos/{OWNER}/{NAME}/issues/1/timeline": timeline_events,
            f"/repos/{OWNER}/{NAME}/pulls/1/commits": [
                {"sha": head_sha, "commit": {"message": "fix: handle None inputs"}},
            ],
            f"/repos/{OWNER}/{NAME}/compare/{base_sha}...{head_sha}": compare_body,
        }
        self.repo_slug = repo_slug

    @staticmethod
    def _resp(payload, url: str) -> ApiResponse:
        body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        return ApiResponse(status=200, body=body, headers={}, url=url)

    def get(self, path, params=None):
        self.calls.append(("get", path))
        if path not in self._gets:
            raise AssertionError(f"unexpected GET {path}")
        return self._resp(self._gets[path], f"https://api.github.com{path}")

    def paginate(self, path, params=None, max_pages=500, start_cursor=""):
        self.calls.append(("paginate", path))
        if path not in self._pages:
            raise AssertionError(f"unexpected paginate {path}")
        yield self._resp(self._pages[path], f"https://api.github.com{path}")

    def graphql(self, query, variables=None):
        variables = variables or {}
        number = variables.get("number")
        self.calls.append(("graphql", number))
        if "mergeCommit" in query:
            assert number == 1
            payload = {"data": {"repository": {"pullRequest": {
                "id": "PR_1", "number": 1, "headRefOid": self.head_sha,
                "mergeCommit": {"oid": self.merge_sha},
                "commits": {"totalCount": 1},
            }}}}
        elif "closingIssuesReferences" in query:
            assert number == 1
            payload = {"data": {"repository": {"pullRequest": {
                "number": 1,
                "closingIssuesReferences": {
                    "totalCount": 1,
                    "nodes": [{"number": 1,
                               "repository": {"nameWithOwner": self.repo_slug}}],
                    "pageInfo": {"hasNextPage": False, "endCursor": None},
                },
            }}}}
        elif "closedByPullRequestsReferences" in query:
            assert number == 1
            payload = {"data": {"repository": {"issue": {
                "number": 1,
                "closedByPullRequestsReferences": {
                    "totalCount": 1,
                    "nodes": [{"number": 1,
                               "repository": {"nameWithOwner": self.repo_slug}}],
                    "pageInfo": {"hasNextPage": False, "endCursor": None},
                },
            }}}}
        elif "timelineItems" in query:
            assert number == 1
            payload = {"data": {"repository": {"issue": {
                "number": 1,
                "timelineItems": {
                    "totalCount": 1,
                    "nodes": [{
                        "__typename": "ClosedEvent", "id": "CE_1",
                        "createdAt": MERGED_AT, "actor": {"login": "acme-bot"},
                        "closer": {
                            "__typename": "PullRequest", "number": 1,
                            "repository": {"nameWithOwner": self.repo_slug},
                        },
                    }],
                    "pageInfo": {"hasNextPage": False, "endCursor": None},
                },
            }}}}
        else:
            raise AssertionError(f"unexpected graphql query: {query[:80]}")
        return self._resp(payload, "https://api.github.com/graphql")


# ----------------------------------------------------------------------
# 11 阶段全链路 + 独立 EXPORT / bundle 复算
# ----------------------------------------------------------------------
@pytest.mark.django_db
def test_real_business_eleven_stages_then_bundle_recompute(tmp_path, settings):
    settings.PYREPO_SNAPSHOT_DIR = tmp_path / "snapshots"
    settings.PYREPO_WORKSPACE_DIR = tmp_path / "pipeline"
    settings.PYREPO_RAW_PAYLOAD_DIR = tmp_path / "raw"

    repo_path, base_sha, head_sha, merge_sha = _build_git_repo(tmp_path)
    fake = _FakeGitHubClient(base_sha=base_sha, head_sha=head_sha,
                             merge_sha=merge_sha)
    fetched: dict = {}

    def local_fetch(owner: str, name: str, dest: str):
        """远端 Git 边界替身：返回本地只读仓库路径与冻结锚点。"""
        fetched.update(owner=owner, name=name, dest=dest)
        return {"path": str(repo_path), "anchor_sha": merge_sha}

    adapter = RealAdapter(fetch_repo=local_fetch, github_client=fake)
    # 仅替换外部边界：所有业务协作者均为真实默认实现
    assert adapter._collect_repo is None
    assert adapter._evidence_client is None
    assert adapter._evidence_collector_factory is None
    assert adapter._receipt_builder is None
    assert adapter._trace_context_factory is None
    assert adapter._trace_actions == {}
    assert adapter._change_actions == {}
    assert adapter._report_runner is None
    assert adapter._history_fn is None

    created = jobs.submit({
        "kind": "ANALYZE", "repo": REPO,
        "window_start": WINDOW_START, "window_end": WINDOW_END,
    }, "req-fix11-real")
    job = PipelineJob.objects.get(pk=created["job_id"])
    running = pipeline.execute_job(job, adapter=adapter)
    job.refresh_from_db()
    assert job.state == "SUCCESS", job.error
    assert running is not None
    assert adapter.calls == list(jobs.ANALYZE_STAGES)
    assert len(adapter.calls) == 11
    assert fetched["owner"] == OWNER and fetched["name"] == NAME
    assert fetched["dest"].endswith("acme__widget")

    # ---- F02 真实采集 + F02.2 真实证据补采 + FIX-08/09 ----
    run = CollectionRun.objects.get(repository__slug=REPO)
    assert run.state == "SUCCESS"
    assert run.protocol_hash == _protocol_hash()
    assert run.api_version
    coverage = CollectionCoverage.objects.get(run=run)
    assert (coverage.execution_success, coverage.scope_complete,
            coverage.population_complete, coverage.evidence_complete) == (
        True, True, True, True)
    assert IssueSnapshot.objects.filter(run=run, is_pull_request=False).count() == 1
    pr = PullRequestSnapshot.objects.get(run=run, number=1)
    assert pr.observed_base_sha == base_sha
    assert pr.observed_head_sha == head_sha
    assert pr.observed_merge_sha == merge_sha
    assert pr.declared_commit_count == 1
    assert pr.merge_sha_status == "AVAILABLE"
    assert ClosingEvidence.objects.filter(
        run=run, availability_status="AVAILABLE").count() == 3
    pages = list(CollectionPage.objects.filter(run=run, rate_limited=False))
    assert len(pages) >= 10
    assert all(raw_payloads.verify(p.raw_payload_location) for p in pages)

    # ---- F03 真实关联 / 落地 / 分级 / 导出 ----
    trace = TraceRun.objects.get(collection_run=run)
    assert trace.state == "SUCCESS"
    assert trace.git_anchor == f"{repo_path}@{merge_sha}"
    edge = IssuePREdge.objects.get(run=trace)
    assert edge.grade == "A"
    assert edge.classification == "BUG_FIX"
    assert "等级 A" in edge.reason
    landing = Landing.objects.get(run=trace, pr_snapshot=pr)
    assert landing.scope_status == "CONFIRMED"
    assert landing.merge_strategy == "MERGE"
    assert landing.landed_commits == [merge_sha]

    # ---- F04 真实 AST/Radon 变更分析 ----
    change_run = ChangeAnalysisRun.objects.get(trace_run=trace)
    assert change_run.state == "SUCCESS"
    changeset = ChangeSet.objects.get(run=change_run)
    assert changeset.pr_number == 1
    assert changeset.issue_numbers == [1]
    calc = FileChange.objects.get(changeset=changeset, path="src/calc.py")
    assert calc.change_type == "MODIFIED"
    assert calc.analysis_status == "OK"
    assert calc.file_category == "PRODUCTION"
    assert changeset.production_changed_functions >= 1

    # ---- F05 真实研究报告（严格标签样本） + 暂存/历史/校验/发布 ----
    snapshot = job.snapshot
    assert snapshot is not None
    assert snapshot.git_anchor_sha == merge_sha
    assert snapshot.collection_run_id == run.pk
    assert snapshot.trace_run_id == trace.pk
    assert snapshot.change_run_id == change_run.pk
    assert not is_provisional(snapshot)
    assert {"trace", "changes", "research", "history"} <= set(
        snapshot_service.available_sections(snapshot.id))

    sample_art = storage.latest_artifact(snapshot.id, "research_pr_samples")
    assert sample_art is not None
    rows = read_csv(storage.artifact_path(sample_art))
    assert len(rows) == 1
    assert rows[0]["pr"] == "1"
    assert rows[0]["classification"] == "BUG_FIX"
    assert rows[0]["classification_source"] == "LABEL"
    assert (rows[0]["exclusion_reason"] or "") == ""

    history = read_json(storage.artifact_path(
        storage.latest_artifact(snapshot.id, "history_summary")))
    assert history["anchor"] == merge_sha
    bug = history["metrics"]["bugs_per_100_landings"]
    assert bug["available"] is True
    assert bug["strict_bug_prs"] == [1]
    assert bug["numerator"] == 1
    assert bug["denominator"] == 2
    assert bug["value"] == 50.0

    listing = gateway.list_snapshots()["data"]["items"]
    assert any(item["snapshot_id"] == str(snapshot.id) for item in listing)
    detail = gateway.get_snapshot(str(snapshot.id))["data"]
    assert detail["meta"]["repo"] == REPO
    assert detail["meta"]["git_anchor_sha"] == merge_sha

    # ---- 独立 EXPORT 任务：真实 bundle + verify_bundle --recompute ----
    export_created = jobs.submit({"kind": "EXPORT",
                                  "snapshot_id": str(snapshot.id)},
                                 "req-fix11-real-export")
    export_job = PipelineJob.objects.get(pk=export_created["job_id"])
    export_adapter = RealAdapter()  # 不联网、不注入任何协作者
    pipeline.execute_job(export_job, adapter=export_adapter)
    export_job.refresh_from_db()
    assert export_job.state == "SUCCESS", export_job.error
    assert export_adapter.calls == ["EXPORT"]

    bundle_art = Artifact.objects.filter(
        snapshot_id=snapshot.id, section="bundle").order_by("-pk").first()
    assert bundle_art is not None
    zip_path = storage.artifact_path(bundle_art)
    assert zip_path.is_file()
    verified = bundle.verify_bundle(zip_path)
    assert verified["manifest"]["digest"]
    recomputed = bundle.recompute_summary(zip_path)
    computed = recomputed["computed"]
    assert computed["history_totals"]["commits"] == 2
    assert computed["history_bugs_per_100_landings"] == {
        "numerator": 1, "denominator": 2, "value": 50.0}
    call_command("verify_bundle", str(zip_path), "--recompute")