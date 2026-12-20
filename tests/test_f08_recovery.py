"""F08.3 异常恢复专项测试（BUG-01 / BUG-02，TEST-01~04 + 漂移拒绝）。

- TEST-01/02 + 漂移拒绝：真实业务离线集成环境（仅替换 GitHub HTTP 与远端 Git
  边界），TRACE SUCCESS 后修改 edges.csv / 删除整个 TRACE 目录 / 修改冻结输入，
  在 CHANGES 中断重试，验证只读重导出恢复与漂移拒绝；
- TEST-03/04 + EXPORT 租约：真实 claim_next → execute_job 全路径，阶段执行中
  租约转移给 Worker B，旧 Worker A 不得写入 SUCCESS/FAILED、不得发布快照、
  不得登记 bundle/Artifact。
"""
from __future__ import annotations

import shutil
from datetime import timedelta
from pathlib import Path

import pytest
from django.utils import timezone as dj_tz

from analysis.models import (
    AnalysisSnapshot,
    Artifact,
    IssueSnapshot,
    PipelineJob,
    PipelineStep,
    TraceRun,
)
from analysis.services import gateway, history as history_service, jobs, pipeline, storage
from analysis.services.adapters import RealAdapter, StageFailure
from analysis.services.jobs import is_provisional
from tests.f08_offline import build_offline_adapter
from tests.test_f08_integration_real import (
    REPO,
    WINDOW_END,
    WINDOW_START,
    _FakeGitHubClient,
    _build_git_repo,
)


# ----------------------------------------------------------------------
# 真实业务离线环境工具（仅替换两个外部边界）
# ----------------------------------------------------------------------
class _CrashAtStage(RealAdapter):
    """在指定阶段模拟中断（真实业务实现之前抛 StageFailure）。"""

    def __init__(self, crash_stage: str, **kwargs):
        super().__init__(**kwargs)
        self.crash_stage = crash_stage

    def run_stage(self, job, stage, ctx):
        if stage == self.crash_stage:
            self.calls.append(stage)
            raise StageFailure("SIMULATED_CRASH", f"模拟 {stage} 阶段中断")
        return super().run_stage(job, stage, ctx)


def _real_env(tmp_path, settings):
    settings.PYREPO_SNAPSHOT_DIR = tmp_path / "snapshots"
    settings.PYREPO_WORKSPACE_DIR = tmp_path / "pipeline"
    settings.PYREPO_RAW_PAYLOAD_DIR = tmp_path / "raw"
    repo_path, base_sha, head_sha, merge_sha = _build_git_repo(tmp_path)
    fake = _FakeGitHubClient(base_sha=base_sha, head_sha=head_sha,
                             merge_sha=merge_sha)

    def local_fetch(owner: str, name: str, dest: str):
        return {"path": str(repo_path), "anchor_sha": merge_sha}

    return local_fetch, fake


def _real_analyze_until_changes(tmp_path, settings, request_id: str):
    """真实业务跑到 CHANGES 阶段前中断，保留 TRACE SUCCESS 产物与上下文。"""
    local_fetch, fake = _real_env(tmp_path, settings)
    created = jobs.submit({
        "kind": "ANALYZE", "repo": REPO,
        "window_start": WINDOW_START, "window_end": WINDOW_END,
    }, request_id)
    job = PipelineJob.objects.get(pk=created["job_id"])
    crash_adapter = _CrashAtStage(
        "CHANGES", fetch_repo=local_fetch, github_client=fake)
    pipeline.execute_job(job, adapter=crash_adapter)
    job.refresh_from_db()
    assert job.state == "FAILED"
    assert job.error_code == "SIMULATED_CRASH"
    assert "CHANGES" in crash_adapter.calls
    assert "TRACE" in crash_adapter.calls

    trace_step = PipelineStep.objects.filter(
        job=job, stage="TRACE", state="SUCCESS").order_by("-attempt").first()
    assert trace_step is not None
    manifest = trace_step.upstream_ids["extra"]["artifacts"]["TRACE"]
    old_dir = Path(manifest["root"])
    old_files = list(manifest["files"])
    old_map = {f["name"]: (int(f["bytes"]), f["sha256"]) for f in old_files}
    assert set(old_map) == {
        "edges.csv", "landings.csv", "exclusions.csv", "summary.json"}

    run = TraceRun.objects.get().collection_run
    return job, local_fetch, fake, old_dir, old_files, old_map, run


def _retry_and_execute(job, local_fetch, fake, request_id):
    jobs.retry(str(job.id), request_id=request_id)
    job.refresh_from_db()
    assert job.state == "QUEUED"
    assert job.attempt >= 2
    adapter = RealAdapter(fetch_repo=local_fetch, github_client=fake)
    pipeline.execute_job(job, adapter=adapter)
    job.refresh_from_db()
    return adapter


def _assert_reexport_success(job, adapter, old_dir, old_files, old_map, run):
    assert job.state == "SUCCESS", job.error
    assert "TRACE" in adapter.calls
    # 无第二条 TraceRun，原记录保持 SUCCESS 只读
    traces = TraceRun.objects.filter(collection_run=run)
    assert traces.count() == 1
    trace = traces.first()
    assert trace.state == "SUCCESS"

    new_step = PipelineStep.objects.filter(
        job=job, stage="TRACE", state="SUCCESS").order_by("-attempt").first()
    assert new_step is not None and new_step.attempt == job.attempt
    manifest = new_step.upstream_ids["extra"]["artifacts"]["TRACE"]
    new_dir = Path(manifest["root"])
    assert new_dir != old_dir and new_dir.is_dir()
    new_files = list(manifest["files"])
    assert new_files == old_files
    assert {f["name"]: (int(f["bytes"]), f["sha256"])
            for f in new_files} == old_map
    for f in new_files:
        data = (new_dir / f["name"]).read_bytes()
        assert len(data) == f["bytes"]

    snapshot = AnalysisSnapshot.objects.get()
    assert job.snapshot_id == snapshot.id
    assert not is_provisional(snapshot)
    detail = gateway.get_snapshot(str(snapshot.id))["data"]
    assert {"trace", "changes", "research", "history"} <= set(
        detail["available_sections"])


@pytest.mark.django_db
def test_bug01_tampered_edges_reexport_readonly_and_recover(tmp_path, settings):
    """TEST-01：真实业务 edges.csv 被改内容后中断重试 → 只读重导出恢复成功。"""
    job, local_fetch, fake, old_dir, old_files, old_map, run = \
        _real_analyze_until_changes(tmp_path, settings, "req-f083-t01")

    edges = old_dir / "edges.csv"
    original = edges.read_bytes()
    edges.write_text("corrupted-edges-content\n", encoding="utf-8")
    assert edges.read_bytes() != original

    adapter = _retry_and_execute(
        job, local_fetch, fake, "req-f083-t01-retry")
    _assert_reexport_success(job, adapter, old_dir, old_files, old_map, run)
    # 重新导出文件内容与原始摘要一致（损坏的是旧目录，新目录完好）
    new_root = Path(PipelineStep.objects.filter(
        job=job, stage="TRACE", state="SUCCESS", attempt=job.attempt).first()
        .upstream_ids["extra"]["artifacts"]["TRACE"]["root"])
    assert (new_root / "edges.csv").read_bytes() == original


@pytest.mark.django_db
def test_bug01_missing_whole_trace_dir_rebuilt_and_recovered(tmp_path, settings):
    """TEST-02：整个 TRACE 目录丢失 → 自动重建并只读重导出成功。"""
    job, local_fetch, fake, old_dir, old_files, old_map, run = \
        _real_analyze_until_changes(tmp_path, settings, "req-f083-t02")

    shutil.rmtree(old_dir)
    assert not old_dir.exists()

    adapter = _retry_and_execute(
        job, local_fetch, fake, "req-f083-t02-retry")
    _assert_reexport_success(job, adapter, old_dir, old_files, old_map, run)


@pytest.mark.django_db
def test_bug01_frozen_input_drift_refuses_recovery(tmp_path, settings):
    """冻结输入发生漂移（DB 快照表变化）→ 拒绝恢复，要求新建任务。"""
    job, local_fetch, fake, old_dir, _old_files, _old_map, run = \
        _real_analyze_until_changes(tmp_path, settings, "req-f083-drift")
    # 破坏旧 TRACE 产物，强制进入恢复校验/只读重导出路径
    (old_dir / "edges.csv").write_text("corrupted\n", encoding="utf-8")
    # 冻结输入漂移：已冻结的 IssueSnapshot 内容被改写
    IssueSnapshot.objects.filter(run=run, is_pull_request=False).update(
        title="drifted title after freeze")

    adapter = _retry_and_execute(
        job, local_fetch, fake, "req-f083-drift-retry")
    assert job.state == "FAILED"
    assert job.error_code == "TRACE_INPUT"
    assert "漂移" in job.error and "拒绝恢复" in job.error
    assert "TRACE" in adapter.calls
    # TraceRun 保持 SUCCESS 只读且无第二条；不产生快照
    traces = TraceRun.objects.filter(collection_run=run)
    assert traces.count() == 1 and traces.first().state == "SUCCESS"
    assert not AnalysisSnapshot.objects.exists()


@pytest.mark.django_db
def test_history_mid_takeover_blocks_artifact_publish(
        tmp_path, settings, monkeypatch):
    """F08.4 BUG-03：HISTORY 分析中租约被 B 接管，A 不得登记 history_* 产物。"""
    local_fetch, fake = _real_env(tmp_path, settings)
    created = jobs.submit({
        "kind": "ANALYZE", "repo": REPO,
        "window_start": WINDOW_START, "window_end": WINDOW_END,
    }, "req-f084-history-takeover")
    job = PipelineJob.objects.get(pk=created["job_id"])
    claimed = pipeline.claim_next("worker-a#lease")
    assert claimed is not None and claimed.id == job.id
    assert claimed.state == "RUNNING" and claimed.lease_owner == "worker-a#lease"

    triggered = {"count": 0}
    original_list = history_service.history_git.list_first_parent

    def list_with_takeover(*args, **kwargs):
        out = original_list(*args, **kwargs)
        if triggered["count"] == 0:
            triggered["count"] += 1
            # 真实历史分析执行中：A 租约过期 → B 接管任务
            _takeover_to_worker_b(
                claimed.id, "req-f084-history-takeover-b")
        return out

    monkeypatch.setattr(
        history_service.history_git, "list_first_parent", list_with_takeover)

    adapter_a = RealAdapter(fetch_repo=local_fetch, github_client=fake)
    result = pipeline.execute_job(
        claimed, adapter=adapter_a, lease_owner="worker-a#lease")
    result.refresh_from_db()
    assert triggered["count"] == 1
    assert "HISTORY" in adapter_a.calls
    # A 不得覆盖 B 的 RUNNING/lease_owner，也不得写终态或发布状态
    assert result.state == "RUNNING"
    assert result.lease_owner == "worker-b#lease"
    assert result.finished is None and result.error_code == ""
    snapshot = AnalysisSnapshot.objects.get()
    assert not Artifact.objects.filter(
        snapshot_id=snapshot.id, section="history").exists()
    assert is_provisional(snapshot)
    staging_root = storage.snapshot_root() / ".staging"
    assert not staging_root.exists() or not any(staging_root.iterdir())

    # B 接管后重试：正常完成 HISTORY 并登记 5 条历史产物
    adapter_b = RealAdapter(fetch_repo=local_fetch, github_client=fake)
    pipeline.execute_job(
        result, adapter=adapter_b, lease_owner="worker-b#lease")
    result.refresh_from_db()
    assert result.state == "SUCCESS", result.error
    assert "HISTORY" in adapter_b.calls
    history_arts = Artifact.objects.filter(
        snapshot_id=snapshot.id, section="history")
    assert history_arts.count() == 5
    assert set(history_arts.values_list("kind", flat=True)) == {
        "history_summary", "history_commits", "history_touches",
        "history_months", "history_hotspots",
    }
    snapshot.refresh_from_db()
    assert not is_provisional(snapshot)


# ----------------------------------------------------------------------
# BUG-02：真实 claim_next → execute_job 租约转移全路径
# ----------------------------------------------------------------------
def _offline_dirs(tmp_path, settings):
    settings.PYREPO_SNAPSHOT_DIR = tmp_path / "snapshots"
    settings.PYREPO_WORKSPACE_DIR = tmp_path / "pipeline"
    settings.PYREPO_RAW_PAYLOAD_DIR = tmp_path / "raw"


def _takeover_to_worker_b(job_id, request_id: str) -> PipelineJob:
    """真实租约转移：A 过期回收 → jobs.retry → Worker B claim_next 领取。"""
    future = dj_tz.now() + timedelta(seconds=pipeline._lease_seconds() + 5)
    assert pipeline.recover_interrupted(now=future) == 1
    jobs.retry(str(job_id), request_id=request_id)
    claimed_b = pipeline.claim_next("worker-b#lease")
    assert claimed_b is not None and str(claimed_b.id) == str(job_id)
    assert claimed_b.state == "RUNNING"
    assert claimed_b.lease_owner == "worker-b#lease"
    return claimed_b


class _TakeoverAdapter:
    """包装离线适配器：在指定阶段前/后把租约真实转移给 Worker B。"""

    def __init__(self, inner, trigger_stage: str, *, when: str = "after",
                 request_id: str = "req-takeover", raise_exc=None):
        assert when in ("before", "after")
        self.inner = inner
        self.trigger_stage = trigger_stage
        self.when = when
        self.request_id = request_id
        self.raise_exc = raise_exc
        self.done = False
        self.calls: list = []

    def run_stage(self, job, stage, ctx):
        self.calls.append(stage)
        if not self.done and stage == self.trigger_stage:
            self.done = True
            if self.when == "before":
                _takeover_to_worker_b(job.id, self.request_id)
            if self.raise_exc is not None:
                raise self.raise_exc
            result = self.inner.run_stage(job, stage, ctx)
            if self.when == "after":
                _takeover_to_worker_b(job.id, self.request_id)
            return result
        return self.inner.run_stage(job, stage, ctx)


def _submit_and_claim(request_id: str, spec: dict | None = None):
    payload = spec or {
        "kind": "ANALYZE", "repo": "fixture/alpha",
        "window_start": "2020-01-01T00:00:00Z",
        "window_end": "2020-04-01T00:00:00Z",
    }
    created = jobs.submit(payload, request_id)
    job = PipelineJob.objects.get(pk=created["job_id"])
    claimed = pipeline.claim_next("worker-a#lease")
    assert claimed is not None and claimed.id == job.id
    assert claimed.state == "RUNNING"
    assert claimed.lease_owner == "worker-a#lease"
    return claimed


@pytest.mark.django_db
def test_bug02_old_worker_cannot_write_success_after_takeover(tmp_path, settings):
    """TEST-03：A claim_next 后执行中租约转 B，A 阶段返回仍不能写 SUCCESS。"""
    _offline_dirs(tmp_path, settings)
    claimed = _submit_and_claim("req-f083-t03")
    adapter = _TakeoverAdapter(
        build_offline_adapter(), "TRACE", when="after",
        request_id="req-f083-t03-takeover")
    result = pipeline.execute_job(
        claimed, adapter=adapter, lease_owner="worker-a#lease")
    result.refresh_from_db()
    assert result.state == "RUNNING"
    assert result.lease_owner == "worker-b#lease"
    assert result.stage != "DONE" and result.error_code == ""
    assert result.snapshot_id is None
    # A 在租约丢失后立即停止：后续阶段未执行、TRACE 步骤未被写成 SUCCESS
    assert "TRACE" in adapter.calls
    assert "CHANGES" not in adapter.calls
    assert "STAGE_SNAPSHOT" not in adapter.calls
    trace_step = PipelineStep.objects.filter(
        job=result, stage="TRACE").order_by("-pk").first()
    assert trace_step is None or trace_step.state != "SUCCESS"
    assert not AnalysisSnapshot.objects.exists()


@pytest.mark.django_db
def test_bug02_old_worker_cannot_write_failed_after_takeover(tmp_path, settings):
    """TEST-03 补充：租约被接管后 A 抛 StageFailure 也不得写 FAILED 终态。"""
    _offline_dirs(tmp_path, settings)
    claimed = _submit_and_claim("req-f083-t03-fail")
    adapter = _TakeoverAdapter(
        build_offline_adapter(), "CHANGES", when="before",
        request_id="req-f083-t03-fail-takeover",
        raise_exc=StageFailure("BOOM", "旧 Worker 阶段失败"))
    result = pipeline.execute_job(
        claimed, adapter=adapter, lease_owner="worker-a#lease")
    result.refresh_from_db()
    assert result.state == "RUNNING"
    assert result.lease_owner == "worker-b#lease"
    assert result.error_code == "" and result.error == ""
    assert "CHANGES" in adapter.calls
    assert "CHANGES" not in adapter.inner.calls
    step = PipelineStep.objects.filter(
        job=result, stage="CHANGES").order_by("-pk").first()
    # 步骤在租约转移时被回收为 INTERRUPTED，A 的失败分支不得改写它
    assert step is not None and step.state == "INTERRUPTED"
    assert not AnalysisSnapshot.objects.exists()


@pytest.mark.django_db
def test_bug02_publish_lease_lost_blocks_publish_and_bundle(tmp_path, settings):
    """TEST-04：PUBLISH 阶段租约失效 → 禁止发布快照/登记 bundle。"""
    _offline_dirs(tmp_path, settings)
    claimed = _submit_and_claim("req-f083-t04")
    adapter = _TakeoverAdapter(
        build_offline_adapter(), "PUBLISH", when="before",
        request_id="req-f083-t04-takeover")
    result = pipeline.execute_job(
        claimed, adapter=adapter, lease_owner="worker-a#lease")
    result.refresh_from_db()
    assert result.state == "RUNNING"
    assert result.lease_owner == "worker-b#lease"
    assert "PUBLISH" in adapter.calls
    # 已进入 RealAdapter.run_stage 入口，但发布前租约守卫（_ensure_lease）拒绝
    assert "PUBLISH" in adapter.inner.calls

    # 不产生已发布快照：无 snapshot_published 回执，快照仍暂存且网关不可见
    snapshot = AnalysisSnapshot.objects.get()
    assert is_provisional(snapshot)
    assert not Artifact.objects.filter(
        snapshot_id=snapshot.id, kind="snapshot_published").exists()
    assert not Artifact.objects.filter(section="bundle").exists()
    listing = gateway.list_snapshots()["data"]["items"]
    assert not any(item["snapshot_id"] == str(snapshot.id) for item in listing)
    publish_step = PipelineStep.objects.filter(
        job=result, stage="PUBLISH").order_by("-pk").first()
    assert publish_step is not None and publish_step.state != "SUCCESS"
    assert result.snapshot_id is None


@pytest.mark.django_db
def test_bug02_export_lease_lost_does_not_register_bundle(tmp_path, settings):
    """最终成功/发布前租约失效：EXPORT 不登记 bundle Artifact，不写 SUCCESS。"""
    _offline_dirs(tmp_path, settings)
    # 先完整发布一个离线快照（另一任务，正常持有租约）
    created = jobs.submit({
        "kind": "ANALYZE", "repo": "fixture/alpha",
        "window_start": "2020-01-01T00:00:00Z",
        "window_end": "2020-04-01T00:00:00Z",
    }, "req-f083-export-base")
    base_job = PipelineJob.objects.get(pk=created["job_id"])
    pipeline.execute_job(base_job, adapter=build_offline_adapter())
    base_job.refresh_from_db()
    assert base_job.state == "SUCCESS"
    snapshot_id = str(base_job.snapshot_id)

    claimed = _submit_and_claim(
        "req-f083-export-loss", {"kind": "EXPORT", "snapshot_id": snapshot_id})
    adapter = _TakeoverAdapter(
        build_offline_adapter(), "EXPORT", when="after",
        request_id="req-f083-export-loss-takeover")
    result = pipeline.execute_job(
        claimed, adapter=adapter, lease_owner="worker-a#lease")
    result.refresh_from_db()
    assert result.state == "RUNNING"
    assert result.lease_owner == "worker-b#lease"
    assert result.stage != "DONE"
    assert not Artifact.objects.filter(
        snapshot_id=snapshot_id, section="bundle").exists()