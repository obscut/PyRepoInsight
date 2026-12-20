"""F08 管理命令测试：export_snapshot / verify_bundle / pipeline_worker --once。"""
from __future__ import annotations

import zipfile

import pytest
from django.core.management import call_command

from analysis.models import PipelineJob
from analysis.services import jobs, pipeline, snapshots as snapshot_service
from analysis.services.adapters import StageResult
from core import bundle


class StubAdapter:
    def run_stage(self, job, stage, ctx):
        if job.kind == "EXPORT":
            built = ctx.extra.get("built")
            return StageResult(output_digest="d", outputs=built or {},
                               upstream_ids={"snapshot_id": str(job.snapshot_id)})
        return StageResult(output_digest=f"dig-{stage}", outputs={"stage": stage})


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


@pytest.mark.django_db
def test_export_command_creates_zip_and_artifact(registered, tmp_path):
    out = tmp_path / "demo.zip"
    call_command("export_snapshot", str(registered.id), "--output", str(out))
    assert out.is_file()
    artifacts = list(registered.artifacts.filter(section="bundle"))
    assert len(artifacts) == 1
    assert artifacts[0].kind == "report_bundle"
    call_command("verify_bundle", str(out))  # 退出码 0


@pytest.mark.django_db
def test_verify_command_rejects_tampered(registered, tmp_path):
    base = tmp_path / "base.zip"
    bundle.build_bundle(str(registered.id), base)
    with zipfile.ZipFile(base) as zf:
        entries = {i.filename: zf.read(i.filename) for i in zf.infolist()}
    target = next(n for n in entries if n.endswith("edges.csv"))
    entries[target] = entries[target].replace(b"A", b"X", 1)
    evil = tmp_path / "evil.zip"
    with zipfile.ZipFile(evil, "w", zipfile.ZIP_DEFLATED) as zf:
        for name, data in sorted(entries.items()):
            zf.writestr(name, data)
    with pytest.raises(SystemExit) as exc:
        call_command("verify_bundle", str(evil))
    assert exc.value.code == 1


@pytest.mark.django_db
def test_pipeline_worker_once_processes_queued_job(monkeypatch, registered, tmp_path):
    monkeypatch.setattr(pipeline, "RealAdapter", StubAdapter)
    built = bundle.build_bundle(str(registered.id), tmp_path / "bundle.zip")
    created = jobs.submit({"kind": "EXPORT", "snapshot_id": str(registered.id)},
                          "req-cmd-worker")
    job = PipelineJob.objects.get(pk=created["job_id"])
    # 给桩适配器预置产物
    ctx_extra = {}
    # run_worker 内部新建 RunContext；通过替换适配器闭包携带 built
    class ExportStub(StubAdapter):
        def run_stage(self, j, stage, ctx):
            ctx.extra["built"] = built
            return super().run_stage(j, stage, ctx)
    monkeypatch.setattr(pipeline, "RealAdapter", ExportStub)

    call_command("pipeline_worker", "--once")
    job.refresh_from_db()
    assert job.state == "SUCCESS"
    assert job.snapshot_id == registered.id
    assert registered.artifacts.filter(section="bundle").count() == 1
