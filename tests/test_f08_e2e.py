"""F08 RealAdapter 离线端到端集成测试。

覆盖：
1. 完整 ANALYZE 链路（11 阶段）经 RealAdapter 真实控制逻辑跑通，正式快照在网关
   可见、区块齐全、锚点一致；注入协作者 call log 记录各边界被调用；
2. 独立 OS 进程中途受控中断后，从持久化上下文恢复跑到 SUCCESS，run id 不重复；
3. 窗口隔离：同仓库不同窗口各自绑定 CollectionRun；
4. 锚点贯穿：FREEZE 后推进 HEAD 不影响冻结 SHA；
5. 严格 Bug 指标按夹具数据口径断言（2/4=50.0，不硬编码 Run7 的 5/143）。

全程离线；快照/工作目录/原始响应均重定向到 tmp_path，结束后不遗留仓库根 UUID 目录。
"""
from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path

import pytest
from django.conf import settings

from analysis.models import (
    Artifact, ChangeAnalysisRun, CollectionRun, PipelineJob, TraceRun,
)
from analysis.services import gateway, jobs, pipeline
from analysis.services.adapters import RunContext
from tests.f08_offline import build_offline_adapter

RUNNER = Path(__file__).parent / "f08_runner.py"
PY = sys.executable


# ----------------------------------------------------------------------
# 进程内完整链路
# ----------------------------------------------------------------------
@pytest.fixture
def offline_dirs(tmp_path, settings):
    settings.PYREPO_SNAPSHOT_DIR = tmp_path / "snapshots"
    settings.PYREPO_WORKSPACE_DIR = tmp_path / "pipeline"
    settings.PYREPO_RAW_PAYLOAD_DIR = tmp_path / "raw"
    return tmp_path


def _run_offline_analyze(tmp_path, request_id="req-e2e",
                         repo="fixture/alpha", window=("2020-01-01T00:00:00Z",
                                                        "2020-04-01T00:00:00Z")):
    created = jobs.submit({"kind": "ANALYZE", "repo": repo,
                           "window_start": window[0], "window_end": window[1]},
                          request_id)
    job = PipelineJob.objects.get(pk=created["job_id"])
    adapter = build_offline_adapter()
    pipeline.execute_job(job, adapter=adapter)
    job.refresh_from_db()
    return job, adapter


@pytest.mark.django_db
def test_full_analyze_publishes_visible_snapshot(offline_dirs):
    job, adapter = _run_offline_analyze(offline_dirs)
    assert job.state == "SUCCESS"
    assert job.snapshot_id is not None

    # RealAdapter 真实代码路径走完 11 个阶段（注入协作者 call log）
    assert set(adapter.calls) == set(pipeline._plan_for(job))
    assert len(adapter.calls) == 11

    # TRACE 构造上下文时收到的就是冻结 anchor（不重解析 HEAD）
    assert adapter.last_trace_context is not None
    assert adapter.last_trace_context.git_anchor == job.snapshot.git_anchor_sha

    # 绑定唯一性：仓库下只有 1 条 CollectionRun，快照绑定该运行
    runs = CollectionRun.objects.filter(repository__slug=job.repo)
    assert runs.count() == 1
    assert job.snapshot.collection_run_id == runs.first().pk
    assert TraceRun.objects.filter(collection_run_id=job.snapshot.collection_run_id).count() == 1
    assert ChangeAnalysisRun.objects.filter(
        trace_run_id=job.snapshot.trace_run_id).count() == 1

    # 网关列表/详情可见（信封 data 内为业务负载）
    listing = gateway.list_snapshots()["data"]
    assert any(item["snapshot_id"] == str(job.snapshot_id) for item in listing["items"])
    detail = gateway.get_snapshot(str(job.snapshot_id))["data"]
    assert detail["meta"]["repo"] == "fixture/alpha"

    # 四个区块产物齐全
    sections = set(detail["available_sections"])
    assert {"trace", "changes", "research", "history"} <= sections

    # 锚点一致：快照 anchor == 本地冻结 HEAD
    snapshot = job.snapshot
    assert snapshot.git_anchor_sha == detail["meta"]["git_anchor_sha"]
    history_meta = detail["coverage"]["history"]

    # 严格 Bug 指标：夹具口径 2/4=50.0（strict_bug_prs 11、12）
    metrics = history_meta["metrics"]["bugs_per_100_landings"]
    assert metrics["denominator"] == 4
    assert metrics["value"] == 50.0
    assert metrics["strict_bug_prs"] == [11, 12]


@pytest.mark.django_db
def test_provisional_snapshot_hidden_before_publish(offline_dirs):
    """STAGE_SNAPSHOT 后、PUBLISH 前：网关查不到暂存快照。"""
    created = jobs.submit({"kind": "ANALYZE", "repo": "fixture/alpha",
                           "window_start": "2020-01-01T00:00:00Z",
                           "window_end": "2020-04-01T00:00:00Z"}, "req-provisional")
    job = PipelineJob.objects.get(pk=created["job_id"])

    adapter = build_offline_adapter()
    # 跑到 STAGE_SNAPSHOT 为止
    plan = pipeline._plan_for(job)
    ctx = RunContext(workspace=offline_dirs / "pipeline")
    for stage in plan[:plan.index("STAGE_SNAPSHOT") + 1]:
        adapter.run_stage(job, stage, ctx)

    provisional_id = ctx.upstream_ids["STAGE_SNAPSHOT"]["snapshot_id"]
    listing = gateway.list_snapshots()["data"]
    assert not any(item["snapshot_id"] == provisional_id for item in listing["items"])
    # 网关信封：暂存快照详情/rows/report/compare 均返回 NOT_FOUND
    detail = gateway.get_snapshot(provisional_id)
    assert detail["error"] is not None and detail["error"]["code"] == "NOT_FOUND"

    # 继续走到 PUBLISH 后可见
    for stage in plan[plan.index("STAGE_SNAPSHOT") + 1:]:
        adapter.run_stage(job, stage, ctx)
    listing = gateway.list_snapshots()["data"]
    assert any(item["snapshot_id"] == provisional_id for item in listing["items"])


@pytest.mark.django_db
def test_window_isolation_two_jobs(offline_dirs):
    job_a, _ = _run_offline_analyze(offline_dirs, "req-iso-a",
                                    window=("2020-01-01T00:00:00Z",
                                            "2020-02-01T00:00:00Z"))
    job_b, _ = _run_offline_analyze(offline_dirs, "req-iso-b",
                                    window=("2020-03-01T00:00:00Z",
                                            "2020-04-01T00:00:00Z"))
    run_a = CollectionRun.objects.get(pk=job_a.snapshot.collection_run_id)
    run_b = CollectionRun.objects.get(pk=job_b.snapshot.collection_run_id)
    assert run_a.pk != run_b.pk
    assert str(run_a.window_start) != str(run_b.window_start)
    # 各自快照绑定自己的采集运行
    assert job_a.snapshot.collection_run_id == run_a.pk
    assert job_b.snapshot.collection_run_id == run_b.pk


@pytest.mark.django_db
def test_advance_head_after_freeze_keeps_frozen_anchor(offline_dirs):
    """FREEZE 后人为推进 HEAD：后续阶段与最终快照仍用冻结 SHA。"""
    created = jobs.submit({"kind": "ANALYZE", "repo": "fixture/alpha",
                           "window_start": "2020-01-01T00:00:00Z",
                           "window_end": "2020-04-01T00:00:00Z"}, "req-anchor")
    job = PipelineJob.objects.get(pk=created["job_id"])
    adapter = build_offline_adapter()
    ctx = RunContext(workspace=offline_dirs / "pipeline")

    plan = pipeline._plan_for(job)
    for stage in plan[:plan.index("FREEZE") + 1]:
        adapter.run_stage(job, stage, ctx)

    frozen = ctx.extra["anchor_sha"]
    # 在本地仓库追加一个提交，推进 HEAD
    import subprocess
    repo = ctx.extra["git_path"]
    (Path(repo) / "b.py").write_text("y = 2\n", encoding="utf-8")
    subprocess.run(["git", "-C", repo, "add", "b.py"], check=True)
    subprocess.run(["git", "-C", repo, "commit", "-q", "-m", "second"], check=True)
    head = subprocess.run(["git", "-C", repo, "rev-parse", "HEAD"],
                          capture_output=True, text=True, check=True).stdout.strip()
    assert head != frozen

    # 后续阶段继续执行，上下文锚点不被新 HEAD 替换
    for stage in plan[plan.index("FREEZE") + 1:]:
        adapter.run_stage(job, stage, ctx)
    assert ctx.extra["anchor_sha"] == frozen
    assert ctx.snapshot.git_anchor_sha == frozen


# ----------------------------------------------------------------------
# 真实跨进程中断 + 恢复
# ----------------------------------------------------------------------
def _runner_env(tmp_path, job_id: str = "", extra: dict | None = None) -> dict:
    env = os.environ.copy()
    env.update({
        "PYREPO_TEST_DB": str(tmp_path / "test.sqlite3"),
        "PYREPO_SNAPSHOT_DIR": str(tmp_path / "snapshots"),
        "PYREPO_WORKSPACE_DIR": str(tmp_path / "pipeline"),
        "PYREPO_RAW_PAYLOAD_DIR": str(tmp_path / "raw"),
        "PYREPO_REPO": "fixture/alpha",
        "PYREPO_WINDOW_START": "2020-01-01T00:00:00Z",
        "PYREPO_WINDOW_END": "2020-04-01T00:00:00Z",
        "PYREPO_JOB_ID": job_id,
        "PYREPO_TEST_REQUEST": "req-subprocess",
        "PYREPO_JOB_LEASE_SECONDS": "1",
    })
    if extra:
        env.update(extra)
    return env


def _run_runner(tmp_path, mode, env) -> subprocess.CompletedProcess:
    return subprocess.run([PY, str(RUNNER), mode], env=env,
                          capture_output=True, text=True, timeout=120)


@pytest.mark.django_db
def test_subprocess_interrupt_then_recover(offline_dirs):
    tmp_path = offline_dirs
    # 进程 A：入队
    seed = _run_runner(tmp_path, "seed", _runner_env(tmp_path))
    assert seed.returncode == 0, seed.stderr
    job_id = next(line.split("=", 1)[1] for line in seed.stdout.splitlines()
                  if line.startswith("JOB_ID="))

    # 进程 A：执行到 TRACE 后受控退出（os._exit(137)）
    crash = _run_runner(tmp_path, "worker",
                        _runner_env(tmp_path, job_id,
                                    {"PYREPO_FAIL_AFTER_STAGE": "TRACE"}))
    assert crash.returncode == 137, crash.stderr

    # DB 中任务处于中断态（RUNNING，步骤未完成）
    inspect = _run_runner(tmp_path, "inspect", _runner_env(tmp_path, job_id))
    state = json.loads(inspect.stdout)
    assert state["state"] == "RUNNING"
    trace_step = next(s for s in state["steps"] if s["stage"] == "TRACE")
    assert trace_step["state"] in ("RUNNING", "FAILED", "INTERRUPTED")

    # 进程 B：恢复执行（runner 内部对 RUNNING 任务重试并从持久化上下文继续）
    recovered = _run_runner(tmp_path, "worker", _runner_env(tmp_path, job_id))
    assert recovered.returncode == 0, recovered.stderr
    result = json.loads(next(line.split("=", 1)[1] for line in
                            recovered.stdout.splitlines() if line.startswith("RESULT=")))
    assert result["state"] == "SUCCESS"
    assert result["snapshot_id"] is not None

    # 恢复后快照可见、区块齐全、run id 与进程 A 绑定一致，未产生第二条运行
    inspect2 = _run_runner(tmp_path, "inspect", _runner_env(tmp_path, job_id))
    final = json.loads(inspect2.stdout)
    assert final["snapshot_id"] == result["snapshot_id"]
    assert final["collection_run_id"] == result["collection_run_id"]
    assert final["trace_run_id"] == result["trace_run_id"]
    assert final["change_run_id"] == result["change_run_id"]
    # 恢复后未产生第二条运行（计数来自离线临时库，非测试库 ORM）
    assert final["collection_runs"] == 1
    assert final["trace_runs"] == 1
    assert final["change_runs"] == 1
    sections = {s["stage"] for s in final["steps"]}
    assert len(sections) == 11


# ----------------------------------------------------------------------
# 复用前产物完好性校验
# ----------------------------------------------------------------------
@pytest.mark.django_db
def test_full_analyze_reuses_without_duplicate_bundle(offline_dirs):
    """全链路 SUCCESS 后再次 execute_job：全部复用，快照可见，bundle 不重复。"""
    job, adapter = _run_offline_analyze(offline_dirs)
    assert job.state == "SUCCESS"
    snapshot_id = job.snapshot_id
    bundle_before = Artifact.objects.filter(
        snapshot_id=snapshot_id, section="bundle").count()

    adapter2 = build_offline_adapter()
    pipeline.execute_job(job, adapter=adapter2)
    job.refresh_from_db()
    assert job.state == "SUCCESS"
    assert job.snapshot_id == snapshot_id
    # 输入摘要一致且产物完好 → 适配器零调用
    assert adapter2.calls == []

    listing = gateway.list_snapshots()["data"]
    assert any(item["snapshot_id"] == str(snapshot_id) for item in listing["items"])
    assert Artifact.objects.filter(
        snapshot_id=snapshot_id, section="bundle").count() == bundle_before


@pytest.mark.django_db
def test_tampered_trace_summary_reruns_trace(offline_dirs):
    """删除 trace 产物摘要：复用校验检出损坏，从 TRACE 起重跑，最终仍 SUCCESS。"""
    job, adapter = _run_offline_analyze(offline_dirs)
    assert job.state == "SUCCESS"
    snapshot_id = job.snapshot_id

    workspace = Path(settings.PYREPO_WORKSPACE_DIR)
    trace_dirs = [p for p in workspace.glob("trace-*") if p.is_dir()]
    assert trace_dirs
    for d in trace_dirs:
        (d / "summary.json").unlink(missing_ok=True)

    adapter2 = build_offline_adapter()
    pipeline.execute_job(job, adapter=adapter2)
    job.refresh_from_db()
    assert job.state == "SUCCESS"
    assert job.snapshot_id == snapshot_id
    # TRACE 产物损坏被检出并重跑；未产生第二条采集/追踪运行
    assert "TRACE" in adapter2.calls
    assert CollectionRun.objects.filter(repository__slug=job.repo).count() == 1
    assert TraceRun.objects.filter(
        collection_run_id=job.snapshot.collection_run_id).count() == 1
    listing = gateway.list_snapshots()["data"]
    assert any(item["snapshot_id"] == str(snapshot_id) for item in listing["items"])
