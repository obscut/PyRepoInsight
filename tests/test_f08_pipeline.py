"""F08 编排测试：租约领取、失联恢复、步骤复用、限流/失败落库、EXPORT 产物追加。

离线：适配器以桩注入；EXPORT 产物用夹具快照真实构建一次 bundle 验证登记链路。
"""
from __future__ import annotations

from datetime import timedelta

import pytest
from django.utils import timezone

from analysis.models import Artifact, PipelineJob, PipelineStep
from analysis.services import jobs, pipeline, snapshots as snapshot_service
from analysis.services.adapters import (
    RealAdapter, RunContext, StageFailure, StageResult,
)
from core import bundle


class StubAdapter:
    """按阶段返回固定结果；可注入失败/限流。"""

    def __init__(self, outcomes=None, built=None):
        self.calls = []
        self.outcomes = outcomes or {}
        self.built = built

    def run_stage(self, job, stage, ctx):
        self.calls.append(stage)
        if stage in self.outcomes:
            outcome = self.outcomes[stage]
            if isinstance(outcome, StageFailure):
                raise outcome
            return outcome
        if job.kind == "EXPORT":
            return StageResult(output_digest="bundle-digest", outputs=self.built or {},
                               upstream_ids={"snapshot_id": str(job.snapshot_id)})
        if job.kind == "HISTORY":
            return StageResult(output_digest="history-digest",
                               outputs={"revision": 1, "reused": False,
                                        "protocol_digest": "proto-digest"},
                               upstream_ids={"snapshot_id": str(job.snapshot_id)})
        return StageResult(output_digest=f"dig-{stage}", outputs={"stage": stage},
                           upstream_ids={})


@pytest.fixture
def snapshot_root(tmp_path, settings):
    root = tmp_path / "snapshots"
    settings.PYREPO_SNAPSHOT_DIR = root
    settings.PYREPO_WORKSPACE_DIR = tmp_path / "pipeline"
    return root


@pytest.fixture
def registered(snapshot_root, db):
    snapshot, _ = snapshot_service.register_from_fixture("normal")
    return snapshot


def _analyze_job(rid="req-pipe"):
    created = jobs.submit({"kind": "ANALYZE", "repo": "fixture/alpha",
                           "window_start": "2020-01-01T00:00:00Z",
                           "window_end": "2020-04-01T00:00:00Z"}, rid)
    return PipelineJob.objects.get(pk=created["job_id"])


# ----------------------------------------------------------------------
# 恢复与领取
# ----------------------------------------------------------------------
@pytest.mark.django_db
def test_recover_interrupted_old_running_marked():
    job = _analyze_job()
    job.state = "RUNNING"
    job.heartbeat = timezone.now() - timedelta(seconds=200)
    job.save()
    fresh = _analyze_job("req-pipe-fresh")
    fresh.state = "RUNNING"
    fresh.heartbeat = timezone.now()
    fresh.save()

    count = pipeline.recover_interrupted()
    assert count == 1
    job.refresh_from_db()
    fresh.refresh_from_db()
    assert job.state == "INTERRUPTED" and job.error_code == "LEASE_EXPIRED"
    assert fresh.state == "RUNNING"


@pytest.mark.django_db
def test_claim_next_single_winner():
    job = _analyze_job()
    winner = pipeline.claim_next("worker-1")
    assert winner is not None and winner.pk == job.pk
    assert winner.state == "RUNNING" and winner.lease_owner == "worker-1"
    # 第二次领取无可用任务
    assert pipeline.claim_next("worker-2") is None


@pytest.mark.django_db
def test_claim_skips_future_retry_at():
    job = _analyze_job()
    job.state = "WAITING_RATE_LIMIT"
    job.retry_at = timezone.now() + timedelta(minutes=5)
    job.save()
    assert pipeline.claim_next("worker-1") is None


# ----------------------------------------------------------------------
# 执行与步骤复用
# ----------------------------------------------------------------------
@pytest.mark.django_db
def test_execute_analyze_all_success():
    job = _analyze_job()
    adapter = StubAdapter()
    pipeline.execute_job(job, adapter=adapter)
    job.refresh_from_db()
    assert job.state == "SUCCESS"
    assert job.progress_done == job.progress_total == 11
    assert job.stage == "DONE"
    steps = PipelineStep.objects.filter(job=job)
    assert steps.count() == 11
    assert all(s.state == "SUCCESS" for s in steps)
    assert set(adapter.calls) == set(pipeline._plan_for(job))


@pytest.mark.django_db
def test_execute_reuses_successful_steps():
    job = _analyze_job()
    adapter = StubAdapter()
    pipeline.execute_job(job, adapter=adapter)
    first_calls = list(adapter.calls)
    assert len(first_calls) == 11

    # 再次执行：已成功且输入摘要一致的步骤复用，不再调用适配器
    adapter2 = StubAdapter()
    pipeline.execute_job(job, adapter=adapter2)
    job.refresh_from_db()
    assert job.state == "SUCCESS"
    assert adapter2.calls == []


@pytest.mark.django_db
def test_execute_rate_limited_waits():
    job = _analyze_job()
    retry_at = timezone.now() + timedelta(seconds=30)
    failure = StageFailure("RATE_LIMITED", "触发限流", retry_at=retry_at)
    adapter = StubAdapter(outcomes={"COLLECT": failure})
    pipeline.execute_job(job, adapter=adapter)
    job.refresh_from_db()
    assert job.state == "WAITING_RATE_LIMIT"
    assert job.retry_at is not None
    step = PipelineStep.objects.get(job=job, stage="COLLECT")
    assert step.state == "WAITING_RATE_LIMIT"


@pytest.mark.django_db
def test_execute_failure_marks_failed():
    job = _analyze_job()
    failure = StageFailure("TRACE_INPUT", "准入失败")
    adapter = StubAdapter(outcomes={"TRACE": failure})
    pipeline.execute_job(job, adapter=adapter)
    job.refresh_from_db()
    assert job.state == "FAILED"
    assert job.error_code == "TRACE_INPUT"
    step = PipelineStep.objects.get(job=job, stage="TRACE")
    assert step.state == "FAILED"


@pytest.mark.django_db
def test_rate_limited_job_requeued_after_retry_at():
    job = _analyze_job("req-rl-requeue")
    failure = StageFailure("RATE_LIMITED", "限流", retry_at=timezone.now())
    adapter = StubAdapter(outcomes={"COLLECT": failure})
    pipeline.execute_job(job, adapter=adapter)
    job.refresh_from_db()
    assert job.state == "WAITING_RATE_LIMIT"
    # retry_at 已到期 → 可被再次领取
    winner = pipeline.claim_next("worker-1")
    assert winner is not None and winner.pk == job.pk
    assert winner.state == "RUNNING"


@pytest.mark.django_db
def test_execute_partial_when_adapter_marks_partial():
    job = _analyze_job()
    failure = StageFailure("COLLECT_FAILED", "部分流缺失", partial=True)
    adapter = StubAdapter(outcomes={"COLLECT": failure})
    pipeline.execute_job(job, adapter=adapter)
    job.refresh_from_db()
    assert job.state == "PARTIAL"


# ----------------------------------------------------------------------
# EXPORT / HISTORY
# ----------------------------------------------------------------------
@pytest.mark.django_db
def test_export_appends_bundle_artifact(registered, tmp_path):
    built = bundle.build_bundle(str(registered.id), tmp_path / "bundle.zip")
    created = jobs.submit({"kind": "EXPORT", "snapshot_id": str(registered.id)},
                          "req-exp")
    job = PipelineJob.objects.get(pk=created["job_id"])
    adapter = StubAdapter(built=built)
    pipeline.execute_job(job, adapter=adapter)
    job.refresh_from_db()
    assert job.state == "SUCCESS"
    assert job.snapshot_id == registered.id

    artifacts = list(registered.artifacts.filter(section="bundle"))
    assert len(artifacts) == 1
    art = artifacts[0]
    assert art.kind == "report_bundle" and art.revision == 1
    assert art.bytes == built["bytes"] and art.sha256 == built["sha256"]

    # 第二次导出：新 revision 追加，不回写旧包
    built2 = bundle.build_bundle(str(registered.id), tmp_path / "bundle2.zip")
    created2 = jobs.submit({"kind": "EXPORT", "snapshot_id": str(registered.id)},
                           "req-exp2")
    job2 = PipelineJob.objects.get(pk=created2["job_id"])
    pipeline.execute_job(job2, adapter=StubAdapter(built=built2))
    assert registered.artifacts.filter(section="bundle").count() == 2
    revisions = sorted(a.revision for a in registered.artifacts.filter(section="bundle"))
    assert revisions == [1, 2]


@pytest.mark.django_db
def test_export_job_reexecuted_does_not_duplicate_bundle(registered, tmp_path):
    """已 SUCCESS 的 EXPORT 任务再次执行：不重复追加 bundle 产物，结果完整。"""
    built = bundle.build_bundle(str(registered.id), tmp_path / "bundle.zip")
    created = jobs.submit({"kind": "EXPORT", "snapshot_id": str(registered.id)},
                          "req-exp-re")
    job = PipelineJob.objects.get(pk=created["job_id"])
    adapter = StubAdapter(built=built)
    pipeline.execute_job(job, adapter=adapter)
    job.refresh_from_db()
    assert job.state == "SUCCESS"
    assert job.snapshot_id == registered.id
    bundle_before = registered.artifacts.filter(section="bundle").count()

    # 重复执行同一终态任务：复用已校验步骤，bundle 不重复登记
    pipeline.execute_job(job, adapter=StubAdapter(built=built))
    job.refresh_from_db()
    assert job.state == "SUCCESS"
    assert registered.artifacts.filter(section="bundle").count() == bundle_before
    assert job.result["bundle"]["sha256"] == built["sha256"]


@pytest.mark.django_db
def test_history_job_links_snapshot(registered):
    created = jobs.submit({"kind": "HISTORY", "snapshot_id": str(registered.id)},
                          "req-hist")
    job = PipelineJob.objects.get(pk=created["job_id"])
    pipeline.execute_job(job, adapter=StubAdapter())
    job.refresh_from_db()
    assert job.state == "SUCCESS"
    assert job.snapshot_id == registered.id


@pytest.mark.django_db
def test_history_independent_job_succeeds_with_real_adapter(registered, snapshot_root):
    """独立 HISTORY 任务：RealAdapter 从 job.snapshot 取快照（非 STAGE_SNAPSHOT 上游）。"""
    from tests.f08_offline import offline_generate_history

    created = jobs.submit({"kind": "HISTORY", "snapshot_id": str(registered.id)},
                          "req-hist-real")
    job = PipelineJob.objects.get(pk=created["job_id"])
    adapter = RealAdapter(history_fn=offline_generate_history)
    pipeline.execute_job(job, adapter=adapter)
    job.refresh_from_db()
    assert job.state == "SUCCESS"
    assert job.snapshot_id == registered.id
    # 历史产物追加到该快照
    assert Artifact.objects.filter(
        snapshot=registered, kind="history_summary").exists()


@pytest.mark.django_db
def test_analyze_run_history_requires_stage_snapshot_id(snapshot_root):
    """ANALYZE 路径仍必须有 STAGE_SNAPSHOT 快照 ID；缺失报 HISTORY_INPUT_MISSING。"""
    job = _analyze_job("req-hist-miss")
    adapter = RealAdapter()
    ctx = RunContext(workspace=snapshot_root / "pipeline")
    with pytest.raises(StageFailure) as exc:
        adapter.run_history(job, ctx)
    assert exc.value.code == "HISTORY_INPUT_MISSING"


@pytest.mark.django_db
def test_export_job_succeeds_with_real_adapter_default(registered, snapshot_root):
    """EXPORT 任务经 RealAdapter 默认构造跑通，bundle 产物登记到快照。"""
    created = jobs.submit({"kind": "EXPORT", "snapshot_id": str(registered.id)},
                          "req-exp-real")
    job = PipelineJob.objects.get(pk=created["job_id"])
    adapter = RealAdapter()
    pipeline.execute_job(job, adapter=adapter)
    job.refresh_from_db()
    assert job.state == "SUCCESS"
    assert job.snapshot_id == registered.id
    assert registered.artifacts.filter(section="bundle").exists()
