"""F08 跨进程测试 runner（独立 OS 进程入口）。

用法（由测试通过 subprocess 调用，不直接面向用户）：
    python f08_runner.py seed     # 入队一个 ANALYZE 任务，打印 JOB_ID=...
    python f08_runner.py worker   # 领取并执行任务，打印 RESULT=<json>
    python f08_runner.py inspect  # 打印任务/步骤状态

环境变量：
    PYREPO_TEST_DB              临时 SQLite 文件路径（独立于测试库）
    PYREPO_SNAPSHOT_DIR / PYREPO_WORKSPACE_DIR / PYREPO_RAW_PAYLOAD_DIR 临时目录
    PYREPO_REPO / PYREPO_WINDOW_START / PYREPO_WINDOW_END / PYREPO_TEST_REQUEST
    PYREPO_JOB_ID               worker/inspect 目标任务
    PYREPO_FAIL_AFTER_STAGE     测试钩子：该阶段成功后 os._exit(137)（生产默认关闭）
"""
from __future__ import annotations

import json
import os
import sys
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(PROJECT_ROOT))

os.environ.setdefault("DJANGO_SETTINGS_MODULE", "config.settings")

import django  # noqa: E402
django.setup()

from django.conf import settings  # noqa: E402
from django.core.management import call_command  # noqa: E402
from django.db import connection  # noqa: E402

# 独立临时数据库：覆盖默认 qwerty.sqlite3
settings.DATABASES["default"]["NAME"] = os.environ["PYREPO_TEST_DB"]
connection.close()
call_command("migrate", run_syncdb=True, verbosity=0)


def _spec() -> dict:
    return {
        "kind": "ANALYZE",
        "repo": os.environ["PYREPO_REPO"],
        "window_start": os.environ["PYREPO_WINDOW_START"],
        "window_end": os.environ["PYREPO_WINDOW_END"],
    }


def _load_job():
    from analysis.models import PipelineJob
    return PipelineJob.objects.get(pk=os.environ["PYREPO_JOB_ID"])


def main() -> None:
    mode = sys.argv[1] if len(sys.argv) > 1 else "worker"

    if mode == "seed":
        from analysis.services import jobs
        created = jobs.submit(_spec(), request_id=os.environ["PYREPO_TEST_REQUEST"])
        print(f"JOB_ID={created['job_id']}")
        return

    if mode == "inspect":
        from analysis.models import (
            Artifact, ChangeAnalysisRun, CollectionRun, PipelineStep, TraceRun,
        )
        job = _load_job()
        steps = list(PipelineStep.objects.filter(job=job).values(
            "stage", "state", "error_code"))
        sections = sorted(Artifact.objects.filter(snapshot=job.snapshot_id).values_list(
            "section", flat=True)) if job.snapshot_id else []
        snap = job.snapshot
        print(json.dumps({"state": job.state, "stage": job.stage,
                          "snapshot_id": str(job.snapshot_id) if job.snapshot_id else None,
                          "collection_run_id": snap.collection_run_id if snap else None,
                          "trace_run_id": snap.trace_run_id if snap else None,
                          "change_run_id": snap.change_run_id if snap else None,
                          "collection_runs": CollectionRun.objects.count(),
                          "trace_runs": TraceRun.objects.count(),
                          "change_runs": ChangeAnalysisRun.objects.count(),
                          "sections": sections, "steps": steps}))
        return

    # worker：RealAdapter 注入离线协作者；中断态先重试恢复
    from analysis.services import jobs as jobs_service
    from analysis.services import pipeline
    from tests.f08_offline import build_offline_adapter

    from datetime import timedelta
    from django.utils import timezone as dj_tz

    job = _load_job()
    # 失联任务先按租约过期回收为 INTERRUPTED，再重试恢复（步骤/上下文保留）。
    # 测试模拟旧进程已崩溃退出：对遗留 RUNNING 直接按“租约已过期”回收，
    # 避免依赖 1 秒租约等待时序；其他状态仍按真实当前时间回收。
    if job.state == "RUNNING":
        pipeline.recover_interrupted(
            now=dj_tz.now() + timedelta(seconds=pipeline._lease_seconds() + 5))
    else:
        pipeline.recover_interrupted()
    job.refresh_from_db()
    if job.state in ("INTERRUPTED", "FAILED", "PARTIAL"):
        jobs_service.retry(str(job.id), request_id=os.environ["PYREPO_TEST_REQUEST"])
        job.refresh_from_db()
    pipeline.execute_job(job, adapter=build_offline_adapter())

    job.refresh_from_db()
    result = {
        "state": job.state,
        "stage": job.stage,
        "snapshot_id": str(job.snapshot_id) if job.snapshot_id else None,
        "collection_run_id": job.snapshot.collection_run_id if job.snapshot_id else None,
        "trace_run_id": job.snapshot.trace_run_id if job.snapshot_id else None,
        "change_run_id": job.snapshot.change_run_id if job.snapshot_id else None,
        "error_code": job.error_code,
        "result": job.result,
    }
    print(f"RESULT={json.dumps(result)}")


if __name__ == "__main__":
    main()
