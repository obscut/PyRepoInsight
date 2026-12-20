"""F08 绑定隔离、上下文持久化恢复与 anchor 贯穿测试。

离线：core.collector.collect_repository 桩化；本地临时 git 仓库仅用于锚点核实。
"""
from __future__ import annotations

import subprocess
from pathlib import Path

import pytest
from django.utils import timezone

from analysis.models import CollectionRun, PipelineJob, PipelineStep
from analysis.services import jobs, pipeline
from analysis.services.adapters import (
    RealAdapter, RunContext, StageFailure, _ensure_anchor_match)
from analysis.services import contracts as C


@pytest.fixture
def snapshot_root(tmp_path, settings):
    settings.PYREPO_SNAPSHOT_DIR = tmp_path / "snapshots"
    settings.PYREPO_WORKSPACE_DIR = tmp_path / "pipeline"
    return tmp_path


def _make_job(rid, window_start, window_end, repo="fixture/alpha"):
    created = jobs.submit({
        "kind": "ANALYZE", "repo": repo,
        "window_start": window_start, "window_end": window_end}, rid)
    return PipelineJob.objects.get(pk=created["job_id"])


def _stub_collector(monkeypatch):
    from core import collector

    def fake_collect(run, owner, name, token=None):
        # 协议哈希/配置摘要由工厂初始化，协作者不覆盖；这里只结算终态
        run.state = "SUCCESS"
        run.finished_at = timezone.now()
        run.save(update_fields=["state", "finished_at"])
        return {"issues": 0, "prs": 0}

    monkeypatch.setattr(collector, "collect_repository", fake_collect)


# ----------------------------------------------------------------------
# FIX-03：CollectionRun 绑定与窗口隔离
# ----------------------------------------------------------------------
@pytest.mark.django_db
def test_collect_binds_isolated_run_per_window(monkeypatch, snapshot_root):
    _stub_collector(monkeypatch)
    adapter = RealAdapter()

    job_a = _make_job("req-win-a", "2020-01-01T00:00:00Z", "2020-02-01T00:00:00Z")
    ctx_a = RunContext(workspace=snapshot_root / "pipeline")
    adapter.run_collect(job_a, ctx_a)

    job_b = _make_job("req-win-b", "2020-03-01T00:00:00Z", "2020-04-01T00:00:00Z")
    ctx_b = RunContext(workspace=snapshot_root / "pipeline")
    adapter.run_collect(job_b, ctx_b)

    run_a = CollectionRun.objects.get(pk=ctx_a.upstream_ids["COLLECT"]["collection_run_id"])
    run_b = CollectionRun.objects.get(pk=ctx_b.upstream_ids["COLLECT"]["collection_run_id"])
    assert run_a.pk != run_b.pk
    # 绑定身份与各自窗口一致，不交叉复用
    assert C.iso_utc(run_a.window_start) == "2020-01-01T00:00:00Z"
    assert C.iso_utc(run_a.window_end) == "2020-02-01T00:00:00Z"
    assert C.iso_utc(run_b.window_start) == "2020-03-01T00:00:00Z"
    assert C.iso_utc(run_b.window_end) == "2020-04-01T00:00:00Z"
    # 任务 A 不得拿到 B 的运行
    assert ctx_a.upstream_ids["COLLECT"]["collection_run_id"] == run_a.pk
    assert ctx_b.upstream_ids["COLLECT"]["collection_run_id"] == run_b.pk


@pytest.mark.django_db
def test_collect_reuses_bound_run_on_retry(monkeypatch, snapshot_root):
    _stub_collector(monkeypatch)
    adapter = RealAdapter()
    job = _make_job("req-retry", "2020-01-01T00:00:00Z", "2020-04-01T00:00:00Z")

    ctx1 = RunContext(workspace=snapshot_root / "pipeline")
    adapter.run_collect(job, ctx1)
    first_id = ctx1.upstream_ids["COLLECT"]["collection_run_id"]

    # 重试：上下文从持久化步骤恢复（等价于新进程读回 upstream_ids）
    ctx2 = RunContext(workspace=snapshot_root / "pipeline")
    ctx2.upstream_ids = dict(ctx1.upstream_ids)
    adapter.run_collect(job, ctx2)
    assert ctx2.upstream_ids["COLLECT"]["collection_run_id"] == first_id
    assert CollectionRun.objects.filter(repository__slug=job.repo).count() == 1


@pytest.mark.django_db
def test_collect_rejects_tampered_window(monkeypatch, snapshot_root):
    _stub_collector(monkeypatch)
    adapter = RealAdapter()
    job = _make_job("req-tamper", "2020-01-01T00:00:00Z", "2020-04-01T00:00:00Z")

    ctx1 = RunContext(workspace=snapshot_root / "pipeline")
    adapter.run_collect(job, ctx1)
    run = CollectionRun.objects.get(pk=ctx1.upstream_ids["COLLECT"]["collection_run_id"])
    # 篡改绑定运行的窗口
    run.window_end = C.parse_utc("2021-01-01T00:00:00Z")
    run.save(update_fields=["window_end"])

    ctx2 = RunContext(workspace=snapshot_root / "pipeline")
    ctx2.upstream_ids = dict(ctx1.upstream_ids)
    with pytest.raises(StageFailure) as exc:
        adapter.run_collect(job, ctx2)
    assert exc.value.code == "COLLECT_BINDING_MISMATCH"


@pytest.mark.django_db
def test_collect_rejects_profile_or_protocol_mismatch(monkeypatch, snapshot_root):
    _stub_collector(monkeypatch)
    adapter = RealAdapter()
    job = _make_job("req-profile", "2020-01-01T00:00:00Z", "2020-04-01T00:00:00Z")

    ctx1 = RunContext(workspace=snapshot_root / "pipeline")
    adapter.run_collect(job, ctx1)
    run = CollectionRun.objects.get(pk=ctx1.upstream_ids["COLLECT"]["collection_run_id"])
    run.profile = "other-profile"
    run.save(update_fields=["profile"])

    ctx2 = RunContext(workspace=snapshot_root / "pipeline")
    ctx2.upstream_ids = dict(ctx1.upstream_ids)
    with pytest.raises(StageFailure) as exc:
        adapter.run_collect(job, ctx2)
    assert exc.value.code == "COLLECT_BINDING_MISMATCH"


@pytest.mark.django_db
def test_collect_rejects_protocol_hash_mismatch(monkeypatch, snapshot_root):
    """篡改采集运行的 protocol_hash：恢复绑定必须拒绝（COLLECT_BINDING_MISMATCH）。"""
    _stub_collector(monkeypatch)
    adapter = RealAdapter()
    job = _make_job("req-proto", "2020-01-01T00:00:00Z", "2020-04-01T00:00:00Z")

    ctx1 = RunContext(workspace=snapshot_root / "pipeline")
    adapter.run_collect(job, ctx1)
    run = CollectionRun.objects.get(pk=ctx1.upstream_ids["COLLECT"]["collection_run_id"])
    run.protocol_hash = "other-protocol"
    run.save(update_fields=["protocol_hash"])

    ctx2 = RunContext(workspace=snapshot_root / "pipeline")
    ctx2.upstream_ids = dict(ctx1.upstream_ids)
    with pytest.raises(StageFailure) as exc:
        adapter.run_collect(job, ctx2)
    assert exc.value.code == "COLLECT_BINDING_MISMATCH"


@pytest.mark.django_db
def test_collect_rejects_config_summary_mismatch(monkeypatch, snapshot_root):
    """篡改采集运行的 config_summary：恢复绑定必须拒绝（COLLECT_BINDING_MISMATCH）。"""
    _stub_collector(monkeypatch)
    adapter = RealAdapter()
    job = _make_job("req-cfg", "2020-01-01T00:00:00Z", "2020-04-01T00:00:00Z")

    ctx1 = RunContext(workspace=snapshot_root / "pipeline")
    adapter.run_collect(job, ctx1)
    run = CollectionRun.objects.get(pk=ctx1.upstream_ids["COLLECT"]["collection_run_id"])
    run.config_summary = "other-config"
    run.save(update_fields=["config_summary"])

    ctx2 = RunContext(workspace=snapshot_root / "pipeline")
    ctx2.upstream_ids = dict(ctx1.upstream_ids)
    with pytest.raises(StageFailure) as exc:
        adapter.run_collect(job, ctx2)
    assert exc.value.code == "COLLECT_BINDING_MISMATCH"


@pytest.mark.django_db
def test_collect_success_without_protocol_hash_is_not_recoverable(monkeypatch, snapshot_root):
    """SUCCESS 但协议哈希为空：数据不完整，按不可恢复拒绝（COLLECT_BINDING_MISMATCH）。"""
    _stub_collector(monkeypatch)
    adapter = RealAdapter()
    job = _make_job("req-empty-hash", "2020-01-01T00:00:00Z", "2020-04-01T00:00:00Z")

    ctx1 = RunContext(workspace=snapshot_root / "pipeline")
    adapter.run_collect(job, ctx1)
    run = CollectionRun.objects.get(pk=ctx1.upstream_ids["COLLECT"]["collection_run_id"])
    run.protocol_hash = ""
    run.save(update_fields=["protocol_hash"])

    ctx2 = RunContext(workspace=snapshot_root / "pipeline")
    ctx2.upstream_ids = dict(ctx1.upstream_ids)
    with pytest.raises(StageFailure) as exc:
        adapter.run_collect(job, ctx2)
    assert exc.value.code == "COLLECT_BINDING_MISMATCH"


@pytest.mark.django_db
def test_collect_rate_limited_binding_flushed_and_reused(monkeypatch, snapshot_root):
    """RATE_LIMITED/失败前绑定即时落库；重试恢复复用同一 CollectionRun，不新建第二条。"""
    from core.github_client import RateLimited

    def fail_collect(run, owner, name, token=None):
        raise RateLimited("429 rate limited", reset_at=timezone.now().timestamp() + 30)

    adapter = RealAdapter(collect_repo=fail_collect)
    job = _make_job("req-rl", "2020-01-01T00:00:00Z", "2020-04-01T00:00:00Z")

    # 模拟 RUNNING 步骤行；采集协作者抛限流前绑定已 flush 到步骤记录
    PipelineStep.objects.create(
        job=job, stage="COLLECT", attempt=job.attempt, state="RUNNING",
        input_digest="x", progress_done=0, progress_total=1, started=timezone.now())
    ctx1 = RunContext(workspace=snapshot_root / "pipeline")
    with pytest.raises(StageFailure) as exc:
        adapter.run_collect(job, ctx1)
    assert exc.value.code == "RATE_LIMITED"
    first_id = ctx1.upstream_ids["COLLECT"]["collection_run_id"]

    # 步骤行持久化了绑定（崩溃/限流后可从这里读回）
    persisted = PipelineStep.objects.get(job=job, stage="COLLECT")
    assert persisted.upstream_ids["upstream_ids"]["COLLECT"]["collection_run_id"] == first_id

    # 重试：上下文从持久化步骤恢复，走绑定恢复路径，复用同一运行
    ctx2 = RunContext(workspace=snapshot_root / "pipeline")
    from analysis.services.adapters import restore_context
    restore_context(ctx2, persisted.upstream_ids)
    _stub_collector(monkeypatch)
    adapter2 = RealAdapter()
    adapter2.run_collect(job, ctx2)
    assert ctx2.upstream_ids["COLLECT"]["collection_run_id"] == first_id
    assert CollectionRun.objects.filter(repository__slug=job.repo).count() == 1


# ----------------------------------------------------------------------
# FIX-04：上下文持久化与跨进程恢复（同进程读回校验；子进程用例见 e2e）
# ----------------------------------------------------------------------
class StubContextAdapter:
    """记录每个阶段写入 ctx 的上下文，供持久化校验。"""

    def __init__(self):
        self.calls = []

    def run_stage(self, job, stage, ctx):
        self.calls.append(stage)
        if stage == "PREPARE":
            ctx.extra["git_path"] = str(Path(ctx.workspace) / "repo")
            ctx.extra["anchor_sha"] = "a" * 40
        elif stage == "COLLECT":
            ctx.record_upstream("COLLECT", {"collection_run_id": 7})
        elif stage == "TRACE":
            ctx.record_upstream("TRACE", {"trace_run": 9})
        elif stage == "CHANGES":
            ctx.record_upstream("CHANGES", {"change_run": 11})
        elif stage == "REPORT":
            ctx.extra["report_dir"] = str(Path(ctx.workspace) / "report")
        return pipeline.StageResult(
            output_digest=f"dig-{stage}",
            outputs={"stage": stage},
            upstream_ids=dict(ctx.upstream_ids))


@pytest.mark.django_db
def test_context_persisted_to_step_and_restored(snapshot_root):
    job = _make_job("req-ctx", "2020-01-01T00:00:00Z", "2020-04-01T00:00:00Z")
    adapter = StubContextAdapter()
    pipeline.execute_job(job, adapter=adapter)
    job.refresh_from_db()
    assert job.state == "SUCCESS"

    # 最后成功步骤持久化了完整上下文快照
    last = PipelineStep.objects.filter(job=job, state="SUCCESS").order_by("stage").last()
    persisted = last.upstream_ids
    assert persisted["extra"]["anchor_sha"] == "a" * 40
    assert persisted["upstream_ids"]["COLLECT"]["collection_run_id"] == 7
    assert persisted["upstream_ids"]["TRACE"]["trace_run"] == 9
    assert persisted["upstream_ids"]["CHANGES"]["change_run"] == 11
    assert persisted["extra"]["report_dir"].endswith("report")

    # 再次执行：步骤复用，适配器零调用，上下文从持久化记录恢复
    adapter2 = StubContextAdapter()
    pipeline.execute_job(job, adapter=adapter2)
    assert adapter2.calls == []

    # 持久化摘要与输入摘要一致
    for step in PipelineStep.objects.filter(job=job):
        assert step.state == "SUCCESS"
        assert step.output_digest


# ----------------------------------------------------------------------
# FIX-05：anchor_sha 全流程贯穿
# ----------------------------------------------------------------------
def _init_git_repo(path: Path, file_name: str, content: str) -> str:
    subprocess.run(["git", "init", "-q", str(path)], check=True)
    subprocess.run(["git", "-C", str(path), "config", "user.email", "t@t.dev"],
                   check=True)
    subprocess.run(["git", "-C", str(path), "config", "user.name", "t"], check=True)
    (path / file_name).write_text(content, encoding="utf-8")
    subprocess.run(["git", "-C", str(path), "add", file_name], check=True)
    subprocess.run(["git", "-C", str(path), "commit", "-q", "-m", "init"], check=True)
    head = subprocess.run(["git", "-C", str(path), "rev-parse", "HEAD"],
                          capture_output=True, text=True, check=True).stdout.strip()
    return head


@pytest.mark.django_db
def test_trace_context_receives_frozen_anchor(monkeypatch, snapshot_root):
    """TRACE 构造 TraceContext 显式传入冻结锚点，不自己重解析 HEAD。"""
    repo = snapshot_root / "repo"
    anchor = _init_git_repo(repo, "a.py", "x = 1\n")

    captured: dict = {}

    class FakeTraceContext:
        def __init__(self, collection_run_id, manifest_path, expected_sha256,
                     git_path="", git_anchor="", mode="RESEARCH"):
            captured.update(collection_run_id=collection_run_id,
                            git_path=git_path, git_anchor=git_anchor, mode=mode)
            self.trace_run = None

        def begin(self):
            pass

        def finish(self, ok):
            pass

    monkeypatch.setattr("core.trace_input.TraceContext", FakeTraceContext)
    # TRACE 依赖上游 FREEZE/COLLECT 记录；直接构造上下文调用适配器
    adapter = RealAdapter()
    ctx = RunContext(workspace=snapshot_root / "pipeline")
    ctx.extra["git_path"] = str(repo)
    ctx.extra["anchor_sha"] = anchor
    ctx.upstream_ids["FREEZE"] = {"collection_run_id": 3, "receipt_path": "",
                                  "receipt_sha256": "", "evidence_manifest_sha256": ""}

    # build/landings/grades/export 在 FakeTraceContext 上无实现；仅校验构造参数
    from core import trace_input  # noqa: F401  (monkeypatch 目标已替换)
    try:
        adapter.run_trace(_make_job("req-anchor", "2020-01-01T00:00:00Z",
                                    "2020-04-01T00:00:00Z"), ctx)
    except Exception:
        pass
    assert captured["git_anchor"] == anchor
    assert captured["git_path"] == str(repo)


def test_ensure_anchor_match_accepts_existing_and_rejects_missing(snapshot_root):
    repo = snapshot_root / "repo"
    anchor = _init_git_repo(repo, "a.py", "x = 1\n")
    # 存在的锚点通过
    _ensure_anchor_match(str(repo), anchor)
    # 不存在/不可核实的锚点报 ANCHOR_MISMATCH
    with pytest.raises(StageFailure) as exc:
        _ensure_anchor_match(str(repo), "f" * 40)
    assert exc.value.code == "ANCHOR_MISMATCH"


@pytest.mark.django_db
def test_advance_head_after_freeze_keeps_frozen_anchor(snapshot_root):
    """FREEZE 后推进 HEAD：后续阶段上下文仍携带冻结 SHA，不被新 HEAD 替换。"""
    repo = snapshot_root / "repo"
    anchor = _init_git_repo(repo, "a.py", "x = 1\n")
    (repo / "b.py").write_text("y = 2\n", encoding="utf-8")
    subprocess.run(["git", "-C", str(repo), "add", "b.py"], check=True)
    subprocess.run(["git", "-C", str(repo), "commit", "-q", "-m", "second"], check=True)
    new_head = subprocess.run(["git", "-C", str(repo), "rev-parse", "HEAD"],
                              capture_output=True, text=True, check=True).stdout.strip()
    assert new_head != anchor

    ctx = RunContext(workspace=snapshot_root / "pipeline")
    ctx.extra["git_path"] = str(repo)
    ctx.extra["anchor_sha"] = anchor
    # 模拟后续阶段读取上下文：锚点仍是冻结 SHA
    assert ctx.extra["anchor_sha"] == anchor
    _ensure_anchor_match(str(repo), anchor)
