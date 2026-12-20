"""F08 任务服务测试：幂等、冲突、状态校验、载荷字段（离线、tmp_path）。"""
from __future__ import annotations

import pytest

from analysis.models import PipelineJob, PipelineStep
from analysis.services import jobs
from analysis.services import snapshots as snapshot_service
from analysis.services.contracts import GatewayError


@pytest.fixture
def snapshot_root(tmp_path, settings):
    root = tmp_path / "snapshots"
    settings.PYREPO_SNAPSHOT_DIR = root
    return root


@pytest.fixture
def registered(snapshot_root, db):
    snapshot, _ = snapshot_service.register_from_fixture("normal")
    return snapshot


def _analyze_spec():
    return {"kind": "ANALYZE", "repo": "fixture/alpha",
            "window_start": "2020-01-01T00:00:00Z",
            "window_end": "2020-04-01T00:00:00Z", "profile": "research"}


# ----------------------------------------------------------------------
# submit / 幂等 / 冲突
# ----------------------------------------------------------------------
@pytest.mark.django_db
def test_submit_analyze_enqueued():
    result = jobs.submit(_analyze_spec(), "req-001")
    assert result["state"] == "QUEUED"
    assert result["reused"] is False
    assert result["kind"] == "ANALYZE"
    job = PipelineJob.objects.get(pk=result["job_id"])
    assert job.request_id == "req-001"
    assert job.spec_digest == jobs.C.digest_obj(job.spec)


@pytest.mark.django_db
def test_submit_same_spec_reuses_job():
    first = jobs.submit(_analyze_spec(), "req-002")
    second = jobs.submit(_analyze_spec(), "req-002")
    assert second["reused"] is True
    assert second["job_id"] == first["job_id"]


@pytest.mark.django_db
def test_submit_conflicting_spec_conflict():
    jobs.submit(_analyze_spec(), "req-003")
    other = dict(_analyze_spec(), repo="fixture/beta")
    with pytest.raises(GatewayError) as exc:
        jobs.submit(other, "req-003")
    assert exc.value.code == "CONFLICT" and exc.value.field == "request_id"


@pytest.mark.django_db
@pytest.mark.parametrize("bad_rid", ["", "a" * 65, "bad rid!", "中文id"])
def test_submit_invalid_request_id(bad_rid):
    with pytest.raises(GatewayError) as exc:
        jobs.submit(_analyze_spec(), bad_rid)
    assert exc.value.code == "INVALID_PARAM" and exc.value.field == "request_id"


@pytest.mark.django_db
@pytest.mark.parametrize("spec", [
    {"kind": "ANALYZE", "repo": "not-a-repo", "window_start": "2020-01-01T00:00:00Z",
     "window_end": "2020-04-01T00:00:00Z"},
    {"kind": "ANALYZE", "repo": "fixture/alpha", "window_start": "2020-01-01",
     "window_end": "2020-04-01T00:00:00Z"},
    {"kind": "ANALYZE", "repo": "fixture/alpha", "window_start": "2020-04-01T00:00:00Z",
     "window_end": "2020-01-01T00:00:00Z"},
    {"kind": "ANALYZE", "repo": "fixture/alpha", "window_start": "2020-01-01T00:00:00Z",
     "window_end": "2020-04-01T00:00:00Z", "profile": "diagnostic"},
])
def test_submit_invalid_spec(spec):
    with pytest.raises(GatewayError) as exc:
        jobs.submit(spec, "req-bad")
    assert exc.value.code == "INVALID_PARAM"


@pytest.mark.django_db
def test_submit_register_rejected_on_web_path():
    spec = {"kind": "REGISTER", "fixture": "normal"}
    with pytest.raises(GatewayError) as exc:
        jobs.submit(spec, "req-reg")
    assert exc.value.code == "INVALID_PARAM" and exc.value.field == "kind"


@pytest.mark.django_db
def test_submit_register_internal_allowed():
    spec = {"kind": "REGISTER", "fixture": "normal"}
    result = jobs.submit_register(spec, "req-reg")
    assert result["reused"] is False and result["kind"] == "REGISTER"


@pytest.mark.django_db
def test_export_history_validate_snapshot(registered):
    ok = jobs.submit({"kind": "EXPORT", "snapshot_id": str(registered.id)}, "req-exp")
    assert ok["state"] == "QUEUED"
    with pytest.raises(GatewayError) as exc:
        jobs.submit({"kind": "HISTORY", "snapshot_id": "00000000-0000-0000-0000-000000000000"},
                    "req-hist")
    assert exc.value.code == "NOT_FOUND"


# ----------------------------------------------------------------------
# retry
# ----------------------------------------------------------------------
@pytest.mark.django_db
def test_retry_failed_job_requeues_with_attempt():
    created = jobs.submit(_analyze_spec(), "req-retry")
    job = PipelineJob.objects.get(pk=created["job_id"])
    PipelineStep.objects.create(job=job, stage="PREPARE", attempt=1, state="FAILED",
                                error_code="STAGE_FAILED", error="boom")
    job.state = "FAILED"
    job.error_code = "STAGE_FAILED"
    job.error = "boom"
    job.save()

    result = jobs.retry(str(job.id), "req-retry")
    assert result["state"] == "QUEUED"
    job.refresh_from_db()
    assert job.attempt == 2
    assert job.error_code == "" and job.error == ""
    assert job.retry_at is None
    # 旧步骤记录保留
    assert PipelineStep.objects.filter(job=job, attempt=1).count() == 1


@pytest.mark.django_db
@pytest.mark.parametrize("state", ["QUEUED", "RUNNING", "SUCCESS", "WAITING_RATE_LIMIT"])
def test_retry_non_retryable_conflict(state):
    created = jobs.submit(_analyze_spec(), f"req-{state}")
    job = PipelineJob.objects.get(pk=created["job_id"])
    job.state = state
    job.save()
    with pytest.raises(GatewayError) as exc:
        jobs.retry(str(job.id), f"req-{state}")
    assert exc.value.code == "CONFLICT"


@pytest.mark.django_db
def test_retry_unknown_job_not_found():
    with pytest.raises(GatewayError) as exc:
        jobs.retry("00000000-0000-0000-0000-000000000000", "req-missing")
    assert exc.value.code == "NOT_FOUND"


@pytest.mark.django_db
def test_retry_request_id_bound_to_other_conflict():
    first = jobs.submit(_analyze_spec(), "req-shared")
    other = jobs.submit({"kind": "ANALYZE", "repo": "fixture/beta",
                         "window_start": "2020-01-01T00:00:00Z",
                         "window_end": "2020-04-01T00:00:00Z"}, "req-other")
    job = PipelineJob.objects.get(pk=other["job_id"])
    job.state = "FAILED"
    job.save()
    with pytest.raises(GatewayError) as exc:
        jobs.retry(str(job.id), "req-shared")
    assert exc.value.code == "CONFLICT"


# ----------------------------------------------------------------------
# 载荷
# ----------------------------------------------------------------------
@pytest.mark.django_db
def test_get_job_payload_fields(registered):
    created = jobs.submit({"kind": "EXPORT", "snapshot_id": str(registered.id)},
                          "req-payload")
    payload = jobs.get_job_payload(created["job_id"])
    expected = {"job_id", "kind", "state", "stage", "attempt", "repo",
                "window_start", "window_end", "profile", "progress", "retry_at",
                "error", "created_at", "started_at", "finished_at", "updated_at",
                "snapshot_id", "result", "steps"}
    assert expected <= set(payload)
    assert payload["kind"] == "EXPORT"
    assert payload["snapshot_id"] == str(registered.id)
    assert payload["progress"] is None
    assert payload["steps"] == []


@pytest.mark.django_db
def test_get_job_bad_uuid_not_found():
    with pytest.raises(GatewayError) as exc:
        jobs.get_job_payload("not-a-uuid")
    assert exc.value.code == "NOT_FOUND"


@pytest.mark.django_db
def test_list_jobs_pagination():
    for i in range(3):
        jobs.submit(_analyze_spec(), f"req-list-{i}")
    page = jobs.list_jobs_payload(1, 2)
    assert page["total"] == 3 and len(page["items"]) == 2
    page2 = jobs.list_jobs_payload(2, 2)
    assert len(page2["items"]) == 1
    for item in page["items"]:
        assert {"job_id", "kind", "state", "stage", "attempt", "repo",
                "created_at", "snapshot_id"} <= set(item)
