"""F09.2 测试：演示配置隔离与演示模式守卫。

- 演示配置（config.demo_settings）通过子进程真实加载，验证路径隔离与越界拒绝；
- 演示模式（PYREPO_DEMO_MODE=True）在服务端拦截 ANALYZE / HISTORY 入队与重试，仅放行 EXPORT；
- 关闭演示模式时行为与 F08 一致。
"""
from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

from analysis.models import PipelineJob
from analysis.services import demo, jobs
from analysis.services import snapshots as snapshot_service
from analysis.services.adapters import StageFailure, StageResult
from analysis.services.contracts import ERROR_HTTP, GatewayError, error_status, fail

PROJECT_ROOT = Path(__file__).resolve().parent.parent
DEMO_DIR = (PROJECT_ROOT / "var" / "demo").resolve()

ANALYZE_SPEC = {
    "kind": "ANALYZE", "repo": "fixture/alpha",
    "window_start": "2020-01-01T00:00:00Z", "window_end": "2020-04-01T00:00:00Z",
}


def _run_with_settings(settings_module: str, code: str, extra_env: dict | None = None):
    env = dict(os.environ)
    env["DJANGO_SETTINGS_MODULE"] = settings_module
    env.update(extra_env or {})
    return subprocess.run([sys.executable, "-c", code], cwd=PROJECT_ROOT, env=env,
                          capture_output=True, text=True, timeout=120)


# ----------------------------------------------------------------------
# 配置加载（子进程）
# ----------------------------------------------------------------------
_DUMP_CODE = (
    "import json, django; django.setup(); from django.conf import settings as s;"
    "print(json.dumps({'db': str(s.DATABASES['default']['NAME']),"
    "'snap': str(s.PYREPO_SNAPSHOT_DIR), 'raw': str(s.PYREPO_RAW_PAYLOAD_DIR),"
    "'ws': str(s.PYREPO_WORKSPACE_DIR), 'static': str(s.STATIC_ROOT),"
    "'logs': str(getattr(s, 'PYREPO_DEMO_LOG_DIR', '')),"
    "'rt': str(getattr(s, 'PYREPO_DEMO_RUNTIME_DIR', '')),"
    "'demo': bool(getattr(s, 'PYREPO_DEMO_MODE', False))}, ensure_ascii=False))"
)


def test_demo_settings_isolates_all_runtime_paths():
    res = _run_with_settings("config.demo_settings", _DUMP_CODE,
                             {"PYREPO_DEMO_MODE": "", "GITHUB_TOKEN": ""})
    assert res.returncode == 0, res.stderr
    data = json.loads(res.stdout.strip().splitlines()[-1])
    assert data["demo"] is True
    for key in ("db", "snap", "raw", "ws", "static", "logs", "rt"):
        path = Path(data[key]).resolve()
        assert path == DEMO_DIR or DEMO_DIR in path.parents, (key, path)
    assert Path(data["db"]).name == "qwerty.sqlite3"


def test_standard_settings_is_not_demo_mode_and_keeps_dev_database():
    res = _run_with_settings("config.settings", _DUMP_CODE)
    assert res.returncode == 0, res.stderr
    data = json.loads(res.stdout.strip().splitlines()[-1])
    assert data["demo"] is False
    assert Path(data["db"]).resolve() == (PROJECT_ROOT / "qwerty.sqlite3").resolve()
    assert DEMO_DIR not in Path(data["snap"]).resolve().parents


@pytest.mark.parametrize("env_name", [
    "PYREPO_SNAPSHOT_DIR", "PYREPO_RAW_PAYLOAD_DIR", "PYREPO_WORKSPACE_DIR",
    "PYREPO_STATIC_ROOT", "PYREPO_DEMO_LOG_DIR", "PYREPO_DEMO_RUNTIME_DIR",
    "PYREPO_DEMO_DB",
])
def test_demo_settings_rejects_path_outside_demo_dir(env_name):
    outside = str(PROJECT_ROOT / "var" / "escaped")
    res = _run_with_settings("config.demo_settings", "import django; django.setup()",
                             {env_name: outside})
    assert res.returncode != 0
    combined = res.stdout + res.stderr
    assert "DEMO_SETTINGS" in combined and env_name in combined
    assert not (PROJECT_ROOT / "var" / "escaped").exists()


def test_demo_settings_rejects_development_database():
    res = _run_with_settings("config.demo_settings", "import django; django.setup()",
                             {"PYREPO_DEMO_DB": str(PROJECT_ROOT / "qwerty.sqlite3")})
    assert res.returncode != 0
    assert "DEMO_SETTINGS" in (res.stdout + res.stderr)


def test_demo_settings_accepts_override_inside_demo_dir(tmp_path):
    res = _run_with_settings("config.demo_settings", _DUMP_CODE,
                             {"PYREPO_SNAPSHOT_DIR": str(DEMO_DIR / "snapshots" / "alt")})
    assert res.returncode == 0, res.stderr
    data = json.loads(res.stdout.strip().splitlines()[-1])
    assert Path(data["snap"]).resolve() == (DEMO_DIR / "snapshots" / "alt").resolve()


# ----------------------------------------------------------------------
# 演示模式守卫（数据库）
# ----------------------------------------------------------------------
@pytest.fixture
def registered_snapshot(tmp_path, settings, db):
    settings.PYREPO_SNAPSHOT_DIR = tmp_path / "snapshots"
    settings.PYREPO_WORKSPACE_DIR = tmp_path / "pipeline"
    snapshot, _ = snapshot_service.register_from_fixture("normal")
    return snapshot


def test_contract_maps_demo_code_to_403():
    assert ERROR_HTTP["DEMO_MODE_RESTRICTED"] == 403
    err = GatewayError("DEMO_MODE_RESTRICTED", "演示模式受限", field="kind")
    assert err.http_status == 403
    envelope = fail(err)
    assert envelope["error"]["code"] == "DEMO_MODE_RESTRICTED"
    assert envelope["error"]["field"] == "kind"
    assert error_status(envelope) == 403


def test_demo_mode_blocks_analyze_submit(settings, db):
    settings.PYREPO_DEMO_MODE = True
    with pytest.raises(GatewayError) as exc:
        jobs.submit(ANALYZE_SPEC, "f09-demo-analyze")
    assert exc.value.code == "DEMO_MODE_RESTRICTED"
    assert exc.value.field == "kind"
    assert exc.value.http_status == 403
    assert not PipelineJob.objects.filter(kind="ANALYZE").exists()


def test_demo_mode_blocks_history_submit(settings, registered_snapshot, db):
    settings.PYREPO_DEMO_MODE = True
    with pytest.raises(GatewayError) as exc:
        jobs.submit({"kind": "HISTORY", "snapshot_id": str(registered_snapshot.id)},
                    "f09-demo-history")
    assert exc.value.code == "DEMO_MODE_RESTRICTED"
    assert not PipelineJob.objects.filter(kind="HISTORY").exists()


def test_demo_mode_allows_export_submit(settings, registered_snapshot, db):
    settings.PYREPO_DEMO_MODE = True
    result = jobs.submit({"kind": "EXPORT", "snapshot_id": str(registered_snapshot.id)},
                         "f09-demo-export")
    assert result["kind"] == "EXPORT"
    assert result["state"] == "QUEUED"
    job = PipelineJob.objects.get(pk=result["job_id"])
    assert job.kind == "EXPORT"


def test_demo_mode_blocks_retry_of_analyze_job(settings, db):
    created = jobs.submit(ANALYZE_SPEC, "f09-demo-retry-src")
    PipelineJob.objects.filter(pk=created["job_id"]).update(state="FAILED", stage="COLLECT")
    settings.PYREPO_DEMO_MODE = True
    with pytest.raises(GatewayError) as exc:
        jobs.retry(created["job_id"], "f09-demo-retry")
    assert exc.value.code == "DEMO_MODE_RESTRICTED"
    job = PipelineJob.objects.get(pk=created["job_id"])
    assert job.state == "FAILED" and job.attempt == 1


def test_demo_mode_allows_retry_of_export_job(settings, registered_snapshot, db):
    created = jobs.submit({"kind": "EXPORT", "snapshot_id": str(registered_snapshot.id)},
                          "f09-demo-export-retry-src")
    PipelineJob.objects.filter(pk=created["job_id"]).update(state="FAILED", stage="EXPORT")
    settings.PYREPO_DEMO_MODE = True
    result = jobs.retry(created["job_id"], "f09-demo-export-retry")
    assert result["state"] == "QUEUED" and result["kind"] == "EXPORT"
    assert PipelineJob.objects.get(pk=created["job_id"]).attempt == 2


def test_demo_mode_off_keeps_analyze_and_history_available(settings, registered_snapshot, db):
    assert demo.is_demo_mode() is False
    created = jobs.submit(ANALYZE_SPEC, "f09-nodemo-analyze")
    assert created["kind"] == "ANALYZE" and created["state"] == "QUEUED"
    history = jobs.submit({"kind": "HISTORY", "snapshot_id": str(registered_snapshot.id)},
                          "f09-nodemo-history")
    assert history["kind"] == "HISTORY" and history["state"] == "QUEUED"


# ----------------------------------------------------------------------
# worker 适配器守卫
# ----------------------------------------------------------------------
def test_demo_guard_adapter_refuses_non_export_kinds():
    adapter = demo.DemoGuardAdapter(inner=object())  # 内部适配器不应被触达
    for kind in ("ANALYZE", "HISTORY", "REGISTER"):
        with pytest.raises(StageFailure) as exc:
            adapter.run_stage(SimpleNamespace(kind=kind), "PREPARE", ctx=None)
        assert exc.value.code == "DEMO_MODE_RESTRICTED"


def test_demo_guard_adapter_passes_export_through():
    sentinel = StageResult(output_digest="digest-export")

    class Inner:
        def __init__(self):
            self.calls = []

        def run_stage(self, job, stage, ctx):
            self.calls.append((job.kind, stage, ctx))
            return sentinel

    inner = Inner()
    adapter = demo.DemoGuardAdapter(inner=inner)
    job = SimpleNamespace(kind="EXPORT")
    assert adapter.run_stage(job, "EXPORT", ctx={"marker": 1}) is sentinel
    assert inner.calls == [("EXPORT", "EXPORT", {"marker": 1})]


def test_demo_allowed_kinds_is_export_only():
    assert demo.DEMO_ALLOWED_KINDS == frozenset({"EXPORT"})