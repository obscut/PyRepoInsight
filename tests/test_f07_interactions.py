"""F07 写操作与交互：CSRF 强制校验、幂等提交、冲突、重试、轮询 JSON、比较、产物下载。

任务数据一律经 gateway.submit/retry/get_job/list_jobs；比较经 gateway.compare_snapshots；
下载经 gateway.open_artifact。测试使用 FakeGateway 内存夹具，不访问外网与 var/。
"""
from __future__ import annotations

import re
import uuid

import pytest
from django.test import Client

from analysis.services import gateway
from analysis.services.fake_gateway import FakeGateway


@pytest.fixture
def fake_gw():
    gateway.set_gateway(FakeGateway())
    yield
    gateway.reset_gateway()


def _csrf(client: Client) -> str:
    resp = client.get("/app/jobs/")
    assert resp.status_code == 200
    match = re.search(r'name="csrfmiddlewaretoken" value="([^"]+)"', resp.content.decode())
    assert match, "页面未渲染 CSRF token"
    return match.group(1)


def _analyze_payload(token: str, request_id: str, repo: str = "owner/name",
                     end: str = "2020-04-01T00:00:00Z") -> dict:
    return {
        "csrfmiddlewaretoken": token,
        "request_id": request_id,
        "kind": "ANALYZE",
        "repo": repo,
        "window_start": "2020-01-01T00:00:00Z",
        "window_end": end,
        "profile": "research",
    }


def _sid(repo: str) -> str:
    return gateway.list_snapshots(repo=repo)["data"]["items"][0]["snapshot_id"]


# ----------------------------------------------------------------------
# CSRF
# ----------------------------------------------------------------------
def test_post_without_csrf_token_rejected(fake_gw):
    client = Client(enforce_csrf_checks=True)
    resp = client.post("/app/jobs/", _analyze_payload("", str(uuid.uuid4())))
    assert resp.status_code == 403


def test_post_with_csrf_token_accepted(fake_gw):
    client = Client(enforce_csrf_checks=True)
    token = _csrf(client)
    resp = client.post("/app/jobs/", _analyze_payload(token, str(uuid.uuid4())))
    assert resp.status_code == 302
    job_id = resp.url.rstrip("/").split("/")[-1]
    assert uuid.UUID(job_id)


def test_status_endpoint_is_readonly_json(fake_gw):
    client = Client(enforce_csrf_checks=True)
    token = _csrf(client)
    resp = client.post("/app/jobs/", _analyze_payload(token, str(uuid.uuid4())))
    job_id = resp.url.rstrip("/").split("/")[-1]

    status = client.get(f"/app/jobs/{job_id}/status/")
    assert status.status_code == 200
    body = status.json()
    assert body["schema"] == "gateway-1"
    assert body["error"] is None
    assert body["data"]["state"] == "QUEUED"
    assert body["data"]["job_id"] == job_id

    detail = client.get(f"/app/jobs/{job_id}/")
    assert detail.status_code == 200
    assert job_id[:8] in detail.content.decode()


# ----------------------------------------------------------------------
# 幂等 / 冲突
# ----------------------------------------------------------------------
def test_submit_idempotent_same_request_id(fake_gw):
    client = Client(enforce_csrf_checks=True)
    token = _csrf(client)
    request_id = str(uuid.uuid4())
    payload = _analyze_payload(token, request_id)

    first = client.post("/app/jobs/", payload)
    second = client.post("/app/jobs/", payload)
    assert first.status_code == 302 and second.status_code == 302
    assert first.url == second.url

    listing = gateway.list_jobs()
    assert listing["data"]["total"] == 1


def test_submit_conflict_when_request_id_reused_with_diff_spec(fake_gw):
    client = Client(enforce_csrf_checks=True)
    token = _csrf(client)
    request_id = str(uuid.uuid4())

    client.post("/app/jobs/", _analyze_payload(token, request_id, repo="owner/name"))
    resp = client.post("/app/jobs/",
                       _analyze_payload(token, request_id, repo="other/repo",
                                        end="2020-05-01T00:00:00Z"))
    assert resp.status_code == 409
    assert "CONFLICT" in resp.content.decode()


def test_submit_invalid_window_rejected(fake_gw):
    client = Client(enforce_csrf_checks=True)
    token = _csrf(client)
    payload = _analyze_payload(token, str(uuid.uuid4()), end="2019-01-01T00:00:00Z")
    resp = client.post("/app/jobs/", payload)
    assert resp.status_code == 400


# ----------------------------------------------------------------------
# 重试
# ----------------------------------------------------------------------
def test_retry_happy_path(fake_gw):
    gw = gateway.get_gateway()
    env = gateway.submit(
        {"kind": "ANALYZE", "repo": "owner/name",
         "window_start": "2020-01-01T00:00:00Z",
         "window_end": "2020-04-01T00:00:00Z", "profile": "research"},
        str(uuid.uuid4()))
    job_id = env["data"]["job_id"]
    gw._jobs[job_id]["state"] = "FAILED"
    gw._jobs[job_id]["error_code"] = "RUN_FAILED"
    gw._jobs[job_id]["error"] = "执行中断"

    client = Client(enforce_csrf_checks=True)
    token = _csrf(client)
    resp = client.post(f"/app/jobs/{job_id}/retry/",
                       {"csrfmiddlewaretoken": token, "request_id": str(uuid.uuid4())})
    assert resp.status_code == 302

    status = client.get(f"/app/jobs/{job_id}/status/").json()
    assert status["data"]["state"] == "QUEUED"
    assert status["data"]["error"] is None


def test_retry_not_found(fake_gw):
    client = Client(enforce_csrf_checks=True)
    token = _csrf(client)
    resp = client.post("/app/jobs/00000000-0000-0000-0000-000000000000/retry/",
                       {"csrfmiddlewaretoken": token})
    assert resp.status_code == 404


def test_retry_rejected_for_terminal_running_state(fake_gw):
    gw = gateway.get_gateway()
    env = gateway.submit(
        {"kind": "ANALYZE", "repo": "owner/name",
         "window_start": "2020-01-01T00:00:00Z",
         "window_end": "2020-04-01T00:00:00Z", "profile": "research"},
        str(uuid.uuid4()))
    job_id = env["data"]["job_id"]

    client = Client(enforce_csrf_checks=True)
    token = _csrf(client)
    resp = client.post(f"/app/jobs/{job_id}/retry/",
                       {"csrfmiddlewaretoken": token, "request_id": str(uuid.uuid4())})
    assert resp.status_code == 409


# ----------------------------------------------------------------------
# 比较
# ----------------------------------------------------------------------
def test_compare_compatible_two_snapshots(fake_gw):
    alpha = _sid("fixture/alpha")
    beta = _sid("fixture/beta")
    resp = Client().get(f"/app/compare/?snapshot={alpha}&snapshot={beta}")
    assert resp.status_code == 200
    html = resp.content.decode()
    assert "fixture/alpha" in html and "fixture/beta" in html


def test_compare_incompatible_window(fake_gw):
    alpha = _sid("fixture/alpha")
    gamma = _sid("fixture/gamma")
    resp = Client().get(f"/app/compare/?snapshot={alpha}&snapshot={gamma}")
    # ERROR_HTTP 已收录 INCOMPATIBLE_WINDOW 为 409；页面展示网关 code/message。
    assert resp.status_code == 409
    assert "INCOMPATIBLE_WINDOW" in resp.content.decode()


def test_compare_needs_two_snapshots(fake_gw):
    alpha = _sid("fixture/alpha")
    resp = Client().get(f"/app/compare/?snapshot={alpha}")
    assert resp.status_code == 200
    assert "尚未选择快照" in resp.content.decode()


# ----------------------------------------------------------------------
# 产物下载
# ----------------------------------------------------------------------
def test_artifact_download_verified(fake_gw):
    alpha = _sid("fixture/alpha")
    listing = gateway.list_artifacts(alpha)["data"]["items"]
    summary = next(a for a in listing if a["kind"] == "trace_summary")

    resp = Client().get(f"/app/snapshots/{alpha}/artifacts/{summary['artifact_id']}/")
    assert resp.status_code == 200
    assert resp["X-Sha256"] == summary["sha256"]
    assert resp["Content-Type"] == summary["content_type"]


def test_artifact_cross_snapshot_rejected(fake_gw):
    alpha = _sid("fixture/alpha")
    beta = _sid("fixture/beta")
    listing = gateway.list_artifacts(alpha)["data"]["items"]
    summary = next(a for a in listing if a["kind"] == "trace_summary")

    resp = Client().get(f"/app/snapshots/{beta}/artifacts/{summary['artifact_id']}/")
    assert resp.status_code == 404


def test_artifact_invalid_uuid(fake_gw):
    alpha = _sid("fixture/alpha")
    resp = Client().get(f"/app/snapshots/{alpha}/artifacts/not-a-uuid/")
    assert resp.status_code in (400, 404)
