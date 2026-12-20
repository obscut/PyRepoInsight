"""F03.1 首批验收清单 T01-T12（docs/F03-plan.md §4）与 fetchrepo。

全部离线：trace 路径零网络；fetchrepo 用 file:// 本地 Git 远端。
清单 = collection_manifest 导出的 F02 完整性回执。
"""
import hashlib
import json
import subprocess
from datetime import datetime, timezone

import pytest
from django.db import IntegrityError, transaction

from analysis.management.commands.collection_manifest import snapshot
from analysis.models import (
    Repository,
    CollectionRun,
    CollectionCoverage,
    CollectionPage,
    IssueSnapshot,
    PullRequestSnapshot,
    GitHubEvent,
    AnalysisRun,
    TraceRun,
    TraceEvidence,
    IssuePREdge,
    PRCommitEdge,
    Landing,
)
from core import raw_payloads
from core.collector import _protocol_hash
from core.github_client import REST_API_VERSION
from core.trace_input import (
    RULE_VERSION,
    RECEIPT_SCHEMA,
    TraceContext,
    TraceInputError,
    load_manifest,
    sha256_file,
)

pytestmark = pytest.mark.django_db

OWNER, NAME = "acme", "widget"
NOW = datetime(2026, 12, 1, tzinfo=timezone.utc)
_counter = [0]


def _repo(github_id=None, slug=None):
    _counter[0] += 1
    if github_id is None:
        github_id = 400000 + _counter[0]
    if slug is None:
        slug = f"{OWNER}/{NAME}-{_counter[0]}"
    return Repository.objects.create(
        slug=slug, github_id=github_id, node_id=f"n{_counter[0]}")


def _run(state="SUCCESS", profile="research", window=(None, None),
         coverage=True, repo=None, protocol=_protocol_hash(), pages=True):
    repo = repo or _repo()
    run = CollectionRun.objects.create(
        repository=repo, state=state, profile=profile,
        window_start=window[0], window_end=window[1],
        protocol_hash=protocol, api_version=REST_API_VERSION)
    if coverage:
        CollectionCoverage.objects.create(
            run=run, execution_success=True, scope_complete=True,
            population_complete=True, evidence_complete=True)
    if pages:
        _page(run)
    return run


def _page(run, stream="issues", page_index=1, status=200):
    body = json.dumps([{"n": page_index}]).encode()
    h = hashlib.sha256(body).hexdigest()
    location = raw_payloads.save(body, h)
    return CollectionPage.objects.create(
        run=run, stream=stream, target_key=f"{run.repository.slug}#{stream}",
        page_index=page_index, request_url="https://api.github.com/x",
        http_status=status, raw_payload_location=location,
        raw_payload_hash=h, fetched_at=NOW)


def _receipt(run, tmp_path, **overrides):
    m = snapshot(run.id)
    m.update(overrides)
    path = tmp_path / "receipt.json"
    path.write_text(json.dumps(m, default=str), encoding="utf-8")
    return path


def _ctx(run, tmp_path, mode="RESEARCH", git_path="", git_anchor="",
         **overrides):
    path = _receipt(run, tmp_path, **overrides)
    return TraceContext(run.id, str(path), sha256_file(path),
                        git_path=git_path, git_anchor=git_anchor,
                        mode=mode), path


def _snapshot(run, number, is_pr=False, closed=True):
    kwargs = dict(
        run=run, repository=run.repository, number=number,
        collected_at=NOW, payload_hash="p" * 64)
    if is_pr:
        return PullRequestSnapshot.objects.create(
            **kwargs, state="closed" if closed else "open",
            merged_at=NOW if closed else None, created_at=NOW)
    return IssueSnapshot.objects.create(
        **kwargs, is_pull_request=False,
        created_at=NOW, closed_at=NOW if closed else None)


# ----------------------------------------------------------------------
# T01-T03 输入准入
# ----------------------------------------------------------------------

def test_t01_clean_import_research_success(tmp_path):
    """T01：同仓正常导入，准入-运行-完成前复核-终态全链路。"""
    run = _run()
    ctx, _ = _ctx(run, tmp_path)

    trace_run = ctx.begin()

    assert trace_run.state == "RUNNING"
    assert trace_run.mode == "RESEARCH"
    assert trace_run.collection_run_id == run.id
    assert ctx.gaps.as_dict() == dict(
        out_of_window_prs=[], targetless_events=[], missing_closing_events=[],
        cross_repo_references=[], missing_referenced_objects=[],
        unowned_references=[], fork_deleted_prs=[])
    ctx.finish(True)
    trace_run.refresh_from_db()
    assert trace_run.state == "SUCCESS"


def test_t02_manifest_tampered_aborts(tmp_path):
    """T02：清单篡改（内容哈希不符）立即终止。"""
    run = _run()
    path = _receipt(run, tmp_path)
    sha = sha256_file(path)
    path.write_text(path.read_text() + '{"x":1}', encoding="utf-8")

    with pytest.raises(TraceInputError) as excinfo:
        TraceContext(run.id, str(path), sha).begin()
    assert excinfo.value.reason == "MANIFEST_TAMPERED"
    assert not TraceRun.objects.exists()


def test_t03_target_ownership_missing_and_identity(tmp_path):
    """T03：目标归属缺失事件列入补采清单（禁止借用同号对象）；
    仓库身份不符（slug 或数字 ID）拒绝。"""
    run = _run()
    GitHubEvent.objects.create(
        run=run, source_id="e1", type="renamed", payload={},
        collected_at=NOW, timestamp_source="UNKNOWN", payload_hash="p" * 64)
    ctx, _ = _ctx(run, tmp_path)
    ctx.begin()
    gaps = ctx.gaps.as_dict()
    assert len(gaps["targetless_events"]) == 1
    assert gaps["targetless_events"][0]["reason"] == "目标归属未知，禁止借用同号对象"
    ctx.finish(True)

    # slug 不符：清单声称 other/widget，与运行仓库身份不一致
    run2 = _run()
    ctx2, _ = _ctx(run2, tmp_path, repository="other/widget")
    with pytest.raises(TraceInputError) as excinfo:
        ctx2.begin()
    assert excinfo.value.reason == "REPO_IDENTITY_MISMATCH"

    # 数字 ID 不符
    run3 = _run()
    ctx3, _ = _ctx(run3, tmp_path, github_id=999999)
    with pytest.raises(TraceInputError) as excinfo:
        ctx3.begin()
    assert excinfo.value.reason == "REPO_IDENTITY_MISMATCH"


# ----------------------------------------------------------------------
# T04-T06 诊断隔离 / 旧协议 / 中途漂移
# ----------------------------------------------------------------------

def test_t04_partial_basic_sample_diagnostic_only(tmp_path):
    """T04：PARTIAL/basic/sample 仅显式 DIAGNOSTIC，不得进入正式路径。"""
    for state, profile in [("PARTIAL", "research"), ("SUCCESS", "basic"),
                           ("SUCCESS", "sample")]:
        run = _run(state=state, profile=profile)
        ctx, _ = _ctx(run, tmp_path, mode="RESEARCH")
        with pytest.raises(TraceInputError):
            ctx.begin()
    run = _run(state="PARTIAL")
    ctx, _ = _ctx(run, tmp_path, mode="DIAGNOSTIC")
    trace_run = ctx.begin()
    assert trace_run.mode == "DIAGNOSTIC"
    ctx.finish(True)


def test_t05_old_protocol_rejected(tmp_path):
    """T05：旧协议（清单或运行记录与当前采集器协议不一致）拒绝。"""
    run = _run()
    ctx, _ = _ctx(run, tmp_path, protocol_hash="PyRepoInsight/F02.1/V0.9")
    with pytest.raises(TraceInputError) as excinfo:
        ctx.begin()
    assert excinfo.value.reason == "PROTOCOL_MISMATCH"

    run2 = _run(protocol="PyRepoInsight/F02.1/V0.9")
    ctx2, _ = _ctx(run2, tmp_path)
    with pytest.raises(TraceInputError) as excinfo:
        ctx2.begin()
    assert excinfo.value.reason == "PROTOCOL_MISMATCH"


def test_t06_midrun_data_drift_terminates(tmp_path):
    """T06：运行中途数据漂移（新增审计页）完成前复核失败，TraceRun 置 FAILED。"""
    run = _run()
    ctx, _ = _ctx(run, tmp_path)
    trace_run = ctx.begin()

    _page(run, page_index=99)  # 漂移：新写入 F02 数据

    with pytest.raises(TraceInputError) as excinfo:
        ctx.finish(True)
    assert excinfo.value.reason == "INPUT_DRIFTED"
    trace_run.refresh_from_db()
    assert trace_run.state == "FAILED"
    assert "完成前复核失败" in trace_run.error


# ----------------------------------------------------------------------
# T07-T09 多对多 / 跨仓同号 / 证据幂等
# ----------------------------------------------------------------------

def test_t07_many_to_many_edges_and_duplicate_rejected(tmp_path):
    """T07：Issue-PR 多对多成立；同一对象对重复建边被唯一约束拒绝。"""
    run = _run()
    i1, i2 = _snapshot(run, 1), _snapshot(run, 2)
    p1, p2 = _snapshot(run, 11, is_pr=True), _snapshot(run, 12, is_pr=True)
    ctx, _ = _ctx(run, tmp_path)
    trace_run = ctx.begin()

    IssuePREdge.objects.create(run=trace_run, issue_snapshot=i1, pr_snapshot=p1)
    IssuePREdge.objects.create(run=trace_run, issue_snapshot=i1, pr_snapshot=p2)
    IssuePREdge.objects.create(run=trace_run, issue_snapshot=i2, pr_snapshot=p1)

    assert i1.pr_edges.count() == 2
    assert p1.issue_edges.count() == 2
    with pytest.raises(IntegrityError):
        with transaction.atomic():
            IssuePREdge.objects.create(
                run=trace_run, issue_snapshot=i1, pr_snapshot=p1)
    ctx.finish(True)


def test_t08_cross_repo_same_number_isolated(tmp_path):
    """T08：跨仓同号隔离——不同仓库的同号快照不得互借（run 一致性校验）。"""
    run = _run()
    other_run = _run(repo=_repo(slug="acme/other"))
    issue = _snapshot(run, 7)
    other_pr = _snapshot(other_run, 7, is_pr=True)
    ctx, _ = _ctx(run, tmp_path)
    trace_run = ctx.begin()

    edge = IssuePREdge(run=trace_run, issue_snapshot=issue, pr_snapshot=other_pr)
    with pytest.raises(Exception) as excinfo:
        edge.clean()
    assert "不属于同一次" in str(excinfo.value)
    ctx.finish(True)


def test_t09_evidence_dedup_idempotent(tmp_path):
    """T09：重复证据按（来源流、来源键、定位哈希）去重，不重复计数。"""
    run = _run()
    ctx, _ = _ctx(run, tmp_path)
    trace_run = ctx.begin()
    locator = {"path": ["payload", "source", "issue", "number"], "value": 1}
    locator_hash = hashlib.sha256(
        json.dumps(locator, sort_keys=True).encode()).hexdigest()
    kw = dict(run=trace_run, evidence_type="CLOSING_EVENT",
              source_stream="issue_timeline", target_kind="issue",
              target_number=1, source_key="ev-1", locator=locator,
              locator_hash=locator_hash)

    _, created1 = TraceEvidence.objects.get_or_create(**kw)
    _, created2 = TraceEvidence.objects.get_or_create(**kw)

    assert created1 is True and created2 is False
    assert TraceEvidence.objects.filter(run=trace_run).count() == 1
    ctx.finish(True)


# ----------------------------------------------------------------------
# T10-T12 复现 / 无网络 / 零写入
# ----------------------------------------------------------------------

def test_t10_frozen_run_reproducible_and_readonly(tmp_path):
    """T10：同一输入重复执行复用同一 TraceRun；SUCCESS 后只读。"""
    run = _run()
    path = _receipt(run, tmp_path)
    sha = sha256_file(path)

    ctx = TraceContext(run.id, str(path), sha)
    first = ctx.begin()
    ctx.finish(True)
    first.refresh_from_db()
    assert first.state == "SUCCESS"

    with pytest.raises(TraceInputError) as excinfo:
        TraceContext(run.id, str(path), sha).begin()
    assert excinfo.value.reason == "TRACE_RUN_READONLY"
    assert TraceRun.objects.count() == 1


def test_t11_no_network_execution(tmp_path, monkeypatch):
    """T11：trace 全链路零网络（任何 urlopen 调用即失败）。"""
    import urllib.request

    def _boom(*args, **kwargs):
        raise AssertionError("trace 路径禁止网络请求")

    monkeypatch.setattr(urllib.request, "urlopen", _boom)
    run = _run()
    ctx, _ = _ctx(run, tmp_path)
    ctx.begin()
    ctx.finish(True)


def test_t12_f02_tables_and_qwerty_zero_writes(tmp_path):
    """T12：正式导入 + 建边全程对 F02 表与旧表 qwerty 零写入。"""
    run = _run()
    _snapshot(run, 1)
    pr = _snapshot(run, 11, is_pr=True)
    ctx, _ = _ctx(run, tmp_path)

    before = dict(
        pages=CollectionPage.objects.count(),
        issues=IssueSnapshot.objects.count(),
        prs=PullRequestSnapshot.objects.count(),
        events=GitHubEvent.objects.count(),
        qwerty=AnalysisRun.objects.count())
    trace_run = ctx.begin()
    issue = IssueSnapshot.objects.get(run=run)
    IssuePREdge.objects.create(
        run=trace_run, issue_snapshot=issue, pr_snapshot=pr)
    PRCommitEdge.objects.create(
        run=trace_run, pr_snapshot=pr, sha="a" * 40, role="PR_MEMBER")
    Landing.objects.create(
        run=trace_run, pr_snapshot=pr, base_sha="b" * 40, head_sha="a" * 40)
    ctx.finish(True)
    after = dict(
        pages=CollectionPage.objects.count(),
        issues=IssueSnapshot.objects.count(),
        prs=PullRequestSnapshot.objects.count(),
        events=GitHubEvent.objects.count(),
        qwerty=AnalysisRun.objects.count())

    assert after == before


# ----------------------------------------------------------------------
# 其他准入分支
# ----------------------------------------------------------------------

def test_manifest_schema_unsupported_and_run_not_found(tmp_path):
    run = _run()
    path = _receipt(run, tmp_path, schema="F02-receipt-0")
    with pytest.raises(TraceInputError) as excinfo:
        TraceContext(run.id, str(path), sha256_file(path)).begin()
    assert excinfo.value.reason == "MANIFEST_SCHEMA_UNSUPPORTED"

    path2 = _receipt(run, tmp_path)
    with pytest.raises(TraceInputError) as excinfo:
        TraceContext(999999, str(path2), sha256_file(path2)).begin()
    assert excinfo.value.reason == "RUN_NOT_FOUND"


def test_manifest_stale_and_window_and_api_mismatch(tmp_path):
    run = _run()
    ctx, _ = _ctx(run, tmp_path, state="PARTIAL")
    with pytest.raises(TraceInputError) as excinfo:
        ctx.begin()
    assert excinfo.value.reason == "MANIFEST_STALE"

    run2 = _run(window=(NOW, NOW))
    ctx2, _ = _ctx(run2, tmp_path, window=[None, None])
    with pytest.raises(TraceInputError) as excinfo:
        ctx2.begin()
    assert excinfo.value.reason == "WINDOW_MISMATCH"

    ctx3, _ = _ctx(run2, tmp_path, window=[NOW.isoformat(), NOW.isoformat()],
                   api_version="2025-01-01")
    with pytest.raises(TraceInputError) as excinfo:
        ctx3.begin()
    assert excinfo.value.reason == "API_VERSION_MISMATCH"


def test_payload_not_replayable_rejected(tmp_path):
    """页面原文可回放：回执中的页摘要必须能读回一致字节。"""
    run = _run()
    ctx, _ = _ctx(run, tmp_path, pages=[
        dict(stream="issues", target=f"{run.repository.slug}#issues",
             index=7, sha256="f" * 64)])
    with pytest.raises(TraceInputError) as excinfo:
        ctx.begin()
    assert excinfo.value.reason == "PAYLOAD_NOT_REPLAYABLE"


def test_coverage_mismatch_or_incomplete_rejected(tmp_path):
    run = _run()
    ctx, _ = _ctx(run, tmp_path, coverage=dict(
        execution_success=True, scope_complete=True,
        population_complete=True, evidence_complete=False))
    with pytest.raises(TraceInputError) as excinfo:
        ctx.begin()
    assert excinfo.value.reason == "COVERAGE_MISMATCH"

    run2 = _run()
    cov = CollectionCoverage.objects.get(run=run2)
    cov.evidence_complete = False
    cov.save(update_fields=["evidence_complete"])
    ctx2, _ = _ctx(run2, tmp_path)
    with pytest.raises(TraceInputError) as excinfo:
        ctx2.begin()
    assert excinfo.value.reason == "COVERAGE_NOT_COMPLETE"


def test_gaps_out_of_window_and_missing_closing(tmp_path):
    run = _run(window=(NOW, NOW))
    late = PullRequestSnapshot.objects.create(
        run=run, repository=run.repository, number=3, state="closed",
        merged_at=NOW, created_at=datetime(2027, 1, 1, tzinfo=timezone.utc),
        collected_at=NOW, payload_hash="p" * 64)
    inside = PullRequestSnapshot.objects.create(
        run=run, repository=run.repository, number=4, state="closed",
        merged_at=NOW, created_at=NOW, collected_at=NOW, payload_hash="p" * 64)
    IssueSnapshot.objects.create(
        run=run, repository=run.repository, number=5, is_pull_request=False,
        created_at=NOW, closed_at=NOW, collected_at=NOW, payload_hash="p" * 64)
    ctx, _ = _ctx(run, tmp_path)
    ctx.begin()
    gaps = ctx.gaps.as_dict()
    assert [g["number"] for g in gaps["out_of_window_prs"]] == [late.number]
    assert inside.number not in [g["number"] for g in gaps["out_of_window_prs"]]
    assert [g["number"] for g in gaps["missing_closing_events"]] == [5]
    ctx.finish(True)


def test_git_anchor_verified_offline(tmp_path):
    """git 段：本地仓库存在且锚点 SHA 为完整提交对象才接受。"""
    origin, sha = _make_origin(tmp_path, name="gitanchor")

    run = _run()
    ctx, _ = _ctx(run, tmp_path, git_path=str(origin))
    trace_run = ctx.begin()
    assert trace_run.git_anchor == f"{origin}@{sha}"
    ctx.finish(True)

    bad = _run()
    ctx2, _ = _ctx(bad, tmp_path, git_path=str(tmp_path / "nope"),
                   git_anchor=sha)
    with pytest.raises(TraceInputError) as excinfo:
        ctx2.begin()
    assert excinfo.value.reason == "GIT_ANCHOR_INVALID"


def test_receipt_manifest_roundtrip(tmp_path):
    run = _run(window=(NOW, NOW))
    m = snapshot(run.id)
    assert m["schema"] == RECEIPT_SCHEMA
    assert m["run_id"] == run.id
    assert m["repository"] == run.repository.slug
    assert m["protocol_hash"] == _protocol_hash()
    assert m["window"] == [NOW, NOW]

    path = tmp_path / "r.json"
    path.write_text(json.dumps(m, default=str), encoding="utf-8")
    # JSON 往返后 datetime 变为 str（回执序列化语义），按往返结果比较
    roundtrip = json.loads(json.dumps(m, default=str))
    assert load_manifest(str(path), sha256_file(path)) == roundtrip
    with pytest.raises(TraceInputError) as excinfo:
        load_manifest(str(path), "0" * 64)
    assert excinfo.value.reason == "MANIFEST_TAMPERED"


# ----------------------------------------------------------------------
# fetchrepo：file:// 本地远端离线测试
# ----------------------------------------------------------------------

def _make_origin(tmp_path, name="origin", branch="main"):
    origin = tmp_path / name
    subprocess.run(["git", "init", "-b", branch, str(origin)],
                   capture_output=True, check=True)
    for key, value in (("user.email", "t@t"), ("user.name", "t")):
        subprocess.run(["git", "-C", str(origin), "config", key, value],
                       capture_output=True, check=True)
    (origin / "f.txt").write_text("hello", encoding="utf-8")
    subprocess.run(["git", "-C", str(origin), "add", "."], capture_output=True, check=True)
    subprocess.run(["git", "-C", str(origin), "commit", "-m", "init"],
                   capture_output=True, check=True)
    sha = subprocess.run(
        ["git", "-C", str(origin), "rev-parse", "HEAD"],
        capture_output=True, text=True, check=True).stdout.strip()
    return origin, sha


def test_fetchrepo_clone_from_file_remote(tmp_path):
    from core.fetchrepo import fetch_repository
    origin, sha = _make_origin(tmp_path)
    dest = tmp_path / "dest"

    result = fetch_repository(
        OWNER, NAME, str(dest), remote_url=origin.as_uri())

    assert (dest / NAME).exists()
    assert result["anchor_sha"] == sha
    assert result["default_branch"] == "main"
    # file:// 远端没有 PR 引用，失败被显式记录而非致命
    assert "pr_refs_warning" in result


def test_fetchrepo_auth_rejected_falls_back_to_anonymous(tmp_path, monkeypatch):
    """令牌无 Git 访问权限（仅 API）时，GitHub HTTPS 克隆匿名回退。"""
    from core import fetchrepo as mod
    from core.fetchrepo import FetchRepoError, fetch_repository
    calls = []

    def fake_run(args, cwd=None, timeout=600.0, env=None):
        calls.append(dict(args=args, env=env))
        if args[0] == "clone" and env and env.get("GIT_CONFIG_COUNT"):
            raise FetchRepoError("git clone 失败：remote: invalid credentials")
        if args[0] == "ls-remote":
            return "ref: refs/heads/main\tHEAD"
        if args[0] == "rev-parse":
            return "abc123"
        return ""

    monkeypatch.setattr(mod, "_run", fake_run)
    # 令牌只从环境读取：显式注入，避免依赖本机环境变量（干净环境/CI 下也能独立运行）
    monkeypatch.setenv("GITHUB_TOKEN", "fake-token-for-test")
    monkeypatch.delenv("GH_TOKEN", raising=False)
    result = fetch_repository(OWNER, NAME, str(tmp_path / "dest"))

    clones = [c for c in calls if c["args"][0] == "clone"]
    assert len(clones) == 2
    assert clones[0]["env"].get("GIT_CONFIG_COUNT") == "1"
    assert "GIT_CONFIG_COUNT" not in (clones[1]["env"] or {})
    assert result["anchor_sha"] == "abc123"


def test_fetchrepo_non_auth_failure_no_fallback(tmp_path, monkeypatch):
    """网络类失败不得静默匿名重试，必须原样抛出。"""
    from core import fetchrepo as mod
    from core.fetchrepo import FetchRepoError, fetch_repository
    calls = []

    def fake_run(args, cwd=None, timeout=600.0, env=None):
        calls.append(args[0])
        raise FetchRepoError("git clone 失败：network unreachable")

    monkeypatch.setattr(mod, "_run", fake_run)
    with pytest.raises(FetchRepoError):
        fetch_repository(OWNER, NAME, str(tmp_path / "dest"))
    assert calls == ["clone"]


def test_fetchrepo_refetch_is_idempotent_update(tmp_path):
    from core.fetchrepo import fetch_repository
    origin, sha1 = _make_origin(tmp_path)
    dest = tmp_path / "dest"

    first = fetch_repository(OWNER, NAME, str(dest), remote_url=origin.as_uri())
    # 远端前进一个提交 → 再次 fetch 拿到新锚点（增量更新语义）
    (origin / "g.txt").write_text("more", encoding="utf-8")
    subprocess.run(["git", "-C", str(origin), "add", "."], capture_output=True, check=True)
    subprocess.run(["git", "-C", str(origin), "commit", "-m", "second"],
                   capture_output=True, check=True)
    sha2 = subprocess.run(
        ["git", "-C", str(origin), "rev-parse", "HEAD"],
        capture_output=True, text=True, check=True).stdout.strip()

    second = fetch_repository(OWNER, NAME, str(dest), remote_url=origin.as_uri())

    assert first["anchor_sha"] == sha1
    assert second["anchor_sha"] == sha2


def test_fetchrepo_git_uses_basic_auth_and_never_prompts(monkeypatch):
    """真实联网回归：GitHub git smart HTTP 拒绝 Bearer 头并退回交互式凭据提示，
    无桌面环境会卡死。必须使用 Basic(x-access-token:<token>)、禁用凭据助手与终端提示。"""
    import base64
    from core import fetchrepo as mod

    monkeypatch.setenv("GITHUB_TOKEN", "fake-token-for-test")
    monkeypatch.delenv("GH_TOKEN", raising=False)
    monkeypatch.delenv("GIT_TERMINAL_PROMPT", raising=False)
    monkeypatch.delenv("GCM_INTERACTIVE", raising=False)
    env = mod._git_env()
    header = env["GIT_CONFIG_VALUE_0"]
    assert header.startswith("Authorization: basic ")
    assert header.split()[-1] == base64.b64encode(
        b"x-access-token:fake-token-for-test").decode("ascii")
    assert "Bearer" not in header
    assert env["GIT_TERMINAL_PROMPT"] == "0"
    assert env["GCM_INTERACTIVE"] == "never"
    # 匿名路径同样禁用提示
    anon = mod._no_prompt_env()
    assert anon["GIT_TERMINAL_PROMPT"] == "0"
    assert "GIT_CONFIG_COUNT" not in anon

    captured = {}

    class FakeProc:
        returncode = 0
        def communicate(self, timeout=None):
            return ("ok", "")
        def kill(self):
            pass

    def fake_popen(cmd, **kwargs):
        captured["cmd"] = cmd
        captured["kwargs"] = kwargs
        return FakeProc()

    monkeypatch.setattr(mod.subprocess, "Popen", fake_popen)
    assert mod._run(["ls-remote", "x", "HEAD"]) == "ok"
    assert captured["cmd"][:3] == ["git", "-c", "credential.helper="]
    assert captured["cmd"][3:] == ["ls-remote", "x", "HEAD"]
    assert captured["kwargs"]["env"]["GIT_TERMINAL_PROMPT"] == "0"


def test_fetchrepo_command_outputs_json_no_token(tmp_path, monkeypatch):
    from django.core.management import call_command
    from io import StringIO
    from core import fetchrepo as fetchrepo_mod

    origin, sha = _make_origin(tmp_path)
    monkeypatch.setenv("GITHUB_TOKEN", "secret-token-never-printed")
    captured = {"out": ""}

    def fake_fetch(owner, name, dest, branch=None, timeout=1200.0,
                   remote_url=None):
        assert remote_url is None  # 命令使用默认 GitHub URL（fake 阶段不联网）
        return dict(path=dest, remote_url=f"https://github.com/{owner}/{name}.git",
                    default_branch="main", anchor_sha=sha)

    monkeypatch.setattr(fetchrepo_mod, "fetch_repository", fake_fetch)
    out = StringIO()
    call_command("fetchrepo", f"{OWNER}/{NAME}", "--dest",
                 str(tmp_path / "dest"), stdout=out)
    captured["out"] = out.getvalue()

    assert "secret-token" not in captured["out"]
    assert sha in captured["out"]
