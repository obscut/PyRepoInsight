"""FIX-08/09/10/12/13 回归测试：共享序列化、CollectionRun 工厂、产物清单校验、
异常落终态、心跳续租与租约保护。离线桩化，不联网。
"""
from __future__ import annotations

import json
from datetime import datetime, timezone
from pathlib import Path

import pytest
from django.utils import timezone as dj_tz

from analysis.models import PipelineJob, PipelineStep
from analysis.services import jobs, pipeline
from analysis.services.adapters import RunContext, StageResult
from analysis.services.collection_runs import (
    CollectionBindingError, create_collection_run, validate_resume_run,
)


# ----------------------------------------------------------------------
# FIX-08：共享 Collection Manifest 序列化
# ----------------------------------------------------------------------
def test_receipt_serialization_matches_command_with_datetime():
    from analysis.management.commands import collection_manifest as cm

    snap = {
        "schema": "F02-receipt-1", "run_id": 1, "state": "SUCCESS",
        "window": [datetime(2026, 1, 1, tzinfo=timezone.utc), None],
        "started_at": datetime(2026, 1, 1, 10, 0, tzinfo=timezone.utc),
        "tables": {"issues": {"rows": 1, "sha256": "x"}},
    }
    body = cm.serialize_receipt(snap)
    expected = json.dumps(snap, indent=2, sort_keys=True, default=str).encode("utf-8")
    assert body == expected
    # datetime 经 default=str 序列化，不抛 TypeError
    assert cm.receipt_digest is not None


# ----------------------------------------------------------------------
# FIX-09：共享 CollectionRun 工厂与恢复校验
# ----------------------------------------------------------------------
@pytest.mark.django_db
def test_create_run_initializes_protocol_and_config():
    from core.collector import _config_summary, _protocol_hash
    from core.github_client import REST_API_VERSION

    ws = datetime(2026, 1, 1, tzinfo=timezone.utc)
    we = datetime(2026, 4, 1, tzinfo=timezone.utc)
    run = create_collection_run("Acme/Widget", profile="research",
                                window_start=ws, window_end=we)
    assert run.api_version == REST_API_VERSION
    assert run.protocol_hash == _protocol_hash()
    assert run.config_summary == _config_summary(
        "acme/widget", "research", ws, we, REST_API_VERSION)
    assert run.repository.slug == "acme/widget"

    # 同仓库不同 Profile/窗口各自独立
    run2 = create_collection_run("acme/widget", profile="basic",
                                 window_start=None, window_end=None)
    assert run2.pk != run.pk and run2.profile == "basic"


@pytest.mark.django_db
def test_validate_resume_run_rejects_mismatch():
    ws = datetime(2026, 1, 1, tzinfo=timezone.utc)
    we = datetime(2026, 4, 1, tzinfo=timezone.utc)
    run = create_collection_run("acme/widget", profile="research",
                                window_start=ws, window_end=we)

    with pytest.raises(CollectionBindingError, match="Profile 不一致"):
        validate_resume_run(run, slug="acme/widget", profile="basic",
                            window_start=ws, window_end=we,
                            start_given=True, end_given=True)
    with pytest.raises(CollectionBindingError, match="仓库身份"):
        validate_resume_run(run, slug="other/repo", profile="research",
                            window_start=ws, window_end=we,
                            start_given=True, end_given=True)
    # 协议版本被篡改
    run.protocol_hash = "0" * 64
    run.save(update_fields=["protocol_hash"])
    with pytest.raises(CollectionBindingError, match="协议版本"):
        validate_resume_run(run, slug="acme/widget", profile="research",
                            window_start=ws, window_end=we,
                            start_given=True, end_given=True)


# ----------------------------------------------------------------------
# FIX-10：产物清单逐项校验
# ----------------------------------------------------------------------
def test_verify_recorded_files_detects_tamper_missing_extra(tmp_path: Path):
    (tmp_path / "summary.json").write_text('{"v": 1}')
    (tmp_path / "edges.csv").write_text("a,b\n1,2\n")
    files = pipeline._scan_dir(str(tmp_path))
    pipeline._verify_recorded_files(str(tmp_path), files)  # 完好通过

    # 改内容（文件保留）→ 摘要不符
    (tmp_path / "summary.json").write_text('{"v": 2}')
    with pytest.raises(ValueError, match="摘要不符"):
        pipeline._verify_recorded_files(str(tmp_path), files)
    (tmp_path / "summary.json").write_text('{"v": 1}')

    # 删除单个非摘要文件 → 文件集合不一致
    (tmp_path / "edges.csv").unlink()
    with pytest.raises(ValueError, match="文件集合"):
        pipeline._verify_recorded_files(str(tmp_path), files)

    # 新增多余文件 → 文件集合不一致
    (tmp_path / "edges.csv").write_text("a,b\n")
    (tmp_path / "extra.txt").write_text("x")
    with pytest.raises(ValueError, match="文件集合"):
        pipeline._verify_recorded_files(str(tmp_path), files)


# ----------------------------------------------------------------------
# FIX-12：未预期异常落 FAILED 终态
# ----------------------------------------------------------------------
class _BoomAdapter:
    def __init__(self):
        self.calls = []

    def run_stage(self, job, stage, ctx):
        self.calls.append(stage)
        if stage == "PREPARE":
            raise RuntimeError("boom /secret/path/to/file 触发")
        return StageResult(output_digest=f"d-{stage}", outputs={}, upstream_ids={})


@pytest.mark.django_db
def test_unexpected_exception_marks_failed(job=None):
    created = jobs.submit({"kind": "ANALYZE", "repo": "fixture/alpha",
                           "window_start": "2020-01-01T00:00:00Z",
                           "window_end": "2020-04-01T00:00:00Z"}, "req-fix12")
    job = PipelineJob.objects.get(pk=created["job_id"])
    pipeline.execute_job(job, adapter=_BoomAdapter())
    job.refresh_from_db()
    assert job.state == "FAILED"
    assert job.error_code == "UNEXPECTED_ERROR"
    assert "RuntimeError" in job.error
    assert job.finished is not None
    assert job.lease_owner == ""
    step = PipelineStep.objects.get(job=job, stage="PREPARE")
    assert step.state == "FAILED"
    assert step.error_code == "UNEXPECTED_ERROR"

    # 另一个任务仍可正常执行（worker 不被前一个异常拖垮）
    created2 = jobs.submit({"kind": "ANALYZE", "repo": "fixture/alpha",
                            "window_start": "2020-01-01T00:00:00Z",
                            "window_end": "2020-04-01T00:00:00Z"}, "req-fix12-b")
    job2 = PipelineJob.objects.get(pk=created2["job_id"])
    pipeline.execute_job(job2, adapter=_BoomAdapter())
    job2.refresh_from_db()
    assert job2.state == "FAILED"


# ----------------------------------------------------------------------
# FIX-13：心跳续租与租约保护
# ----------------------------------------------------------------------
@pytest.mark.django_db
def test_fresh_heartbeat_not_reclaimed():
    created = jobs.submit({"kind": "ANALYZE", "repo": "fixture/alpha",
                           "window_start": "2020-01-01T00:00:00Z",
                           "window_end": "2020-04-01T00:00:00Z"}, "req-fix13-a")
    job = PipelineJob.objects.get(pk=created["job_id"])
    job.state = "RUNNING"
    job.lease_owner = "owner-a"
    job.heartbeat = dj_tz.now()
    job.save(update_fields=["state", "lease_owner", "heartbeat"])
    assert pipeline.recover_interrupted() == 0
    job.refresh_from_db()
    assert job.state == "RUNNING"


@pytest.mark.django_db
def test_lease_lost_detection_and_conditional_refresh():
    created = jobs.submit({"kind": "ANALYZE", "repo": "fixture/alpha",
                           "window_start": "2020-01-01T00:00:00Z",
                           "window_end": "2020-04-01T00:00:00Z"}, "req-fix13-b")
    job = PipelineJob.objects.get(pk=created["job_id"])
    job.state = "RUNNING"
    job.lease_owner = "owner-a"
    job.heartbeat = dj_tz.now()
    job.save(update_fields=["state", "lease_owner", "heartbeat"])

    # 持有者本人续租成功
    assert pipeline._refresh_lease(job, "owner-a") is True
    # 被抢占后他人续租失败，租约不再归属自己
    job.lease_owner = "owner-b"
    job.save(update_fields=["lease_owner"])
    assert pipeline._refresh_lease(job, "owner-a") is False
    assert pipeline._lease_held(job, "owner-a") is False
