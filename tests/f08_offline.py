"""F08 离线边界协作者：供 RealAdapter 注入，不重写 F01–F05 判定公式。

- RealAdapter 的控制逻辑（绑定/恢复校验、ctx 写入、anchor 读取与传递、guard、
  digest、暂存/复核/发布）全部保留；本模块只提供被注入的外部动作：
  本地临时 git 仓库、夹具区块盖章产物、桩化采集/证据、离线历史生成。
- STAGE_SNAPSHOT / VALIDATE / PUBLISH 及其 guard 走 RealAdapter 真实代码路径。
- 测试与子进程必须重定向 PYREPO_SNAPSHOT_DIR / PYREPO_WORKSPACE_DIR /
  PYREPO_RAW_PAYLOAD_DIR 到临时目录，结束后不遗留仓库根 UUID 目录。
"""
from __future__ import annotations

import os
import shutil
import subprocess
from pathlib import Path
from typing import Any, Dict, Optional

from django.conf import settings
from django.utils import timezone as dj_tz

from analysis.models import (
    ChangeAnalysisRun, CollectionRun, Repository, TraceRun,
)
from analysis.services import contracts as C
from analysis.services import storage
from analysis.services.adapters import RealAdapter
from analysis.services.readers import read_json

FIXTURE = Path(settings.PYREPO_FIXTURE_DIR) / "normal"

_HISTORY_SPECS = [
    {"name": "history.json", "kind": "history_summary", "schema": C.HISTORY_SCHEMA,
     "content_type": "application/json"},
    {"name": "commits.csv", "kind": "history_commits", "schema": "csv",
     "content_type": "text/csv"},
    {"name": "touches.csv", "kind": "history_touches", "schema": "csv",
     "content_type": "text/csv"},
    {"name": "months.csv", "kind": "history_months", "schema": "csv",
     "content_type": "text/csv"},
    {"name": "hotspots.csv", "kind": "history_hotspots", "schema": "csv",
     "content_type": "text/csv"},
]


# ----------------------------------------------------------------------
# 本地 git 仓库与夹具区块副本
# ----------------------------------------------------------------------
def _seed_git_repo(dest: Path, repo_slug: str) -> tuple[str, str]:
    """在工作区初始化离线 git 仓库并返回 (git_path, anchor_sha)；幂等。"""
    dest.mkdir(parents=True, exist_ok=True)
    if not (dest / ".git").exists():
        subprocess.run(["git", "init", "-q", str(dest)], check=True)
        subprocess.run(["git", "-C", str(dest), "config", "user.email", "t@t.dev"],
                       check=True)
        subprocess.run(["git", "-C", str(dest), "config", "user.name", "t"],
                       check=True)
        (dest / "alpha.py").write_text(
            "def add(a, b):\n    return a + b\n", encoding="utf-8")
        subprocess.run(["git", "-C", str(dest), "add", "alpha.py"], check=True)
        subprocess.run(["git", "-C", str(dest), "commit", "-q", "-m", "init"],
                       check=True)
    anchor = subprocess.run(
        ["git", "-C", str(dest), "rev-parse", "HEAD"],
        capture_output=True, text=True, check=True).stdout.strip()
    return str(dest), anchor


def _copy_fixture(block: str, dest: Path, anchor_sha: str) -> Path:
    """复制夹具区块到临时目录，并把摘要中的锚点盖章为冻结 SHA。"""
    src = FIXTURE / block
    if dest.exists():
        shutil.rmtree(dest)
    shutil.copytree(src, dest)
    summary = dest / "summary.json"
    if summary.is_file():
        import json
        body = json.loads(summary.read_text(encoding="utf-8"))
        if "git_anchor_sha" in body:
            body["git_anchor_sha"] = anchor_sha
        if "anchor" in body:
            body["anchor"] = anchor_sha
        summary.write_text(C.canonical_json(body).decode("utf-8"), encoding="utf-8")
    history = dest / "history.json"
    if history.is_file():
        import json
        body = json.loads(history.read_text(encoding="utf-8"))
        body["anchor"] = anchor_sha
        history.write_text(C.canonical_json(body).decode("utf-8"), encoding="utf-8")
    return dest


def offline_generate_history(snapshot_id: str, *, git_path: str = "",
                             write: bool = True) -> Dict[str, Any]:
    """离线 HISTORY 产物：复制夹具历史区块并盖章锚点（替代 F06 在线遍历）。"""
    from analysis.models import AnalysisSnapshot
    from analysis.services import snapshots as snapshot_service

    snap = AnalysisSnapshot.objects.get(pk=snapshot_id)
    anchor = snap.git_anchor_sha
    history_body: Dict[str, Any] = {}
    if write:
        revision = storage.next_revision(snap.id, "history")
        staging = storage.new_staging_dir(snap.id)
        try:
            shutil.copytree(FIXTURE / "history", staging, dirs_exist_ok=True)
            history_json = staging / "history.json"
            import json
            body = json.loads(history_json.read_text(encoding="utf-8"))
            body["anchor"] = anchor
            history_json.write_text(C.canonical_json(body).decode("utf-8"),
                                     encoding="utf-8")
            storage.publish_section(snap.id, "history", revision, staging, _HISTORY_SPECS)
            history_body = body
        finally:
            storage.discard_staging(staging)
    return {"snapshot_id": str(snap.id), "revision": revision if write else None,
            "reused": False, "protocol_digest": C.digest_obj({"snapshot": str(snap.id)}),
            "history": history_body}


# ----------------------------------------------------------------------
# 离线协作者（被 RealAdapter 注入；真实控制逻辑不在此重写）
# ----------------------------------------------------------------------
def _offline_fetch_repo(owner: str, name: str, dest: str) -> Dict[str, Any]:
    path, anchor = _seed_git_repo(Path(dest), f"{owner}/{name}")
    return {"path": path, "anchor_sha": anchor}


def _offline_collect_repo(run: CollectionRun, owner: str, name: str) -> Dict[str, Any]:
    # 协议哈希/配置摘要由工厂初始化，离线协作者只结算终态
    run.state = "SUCCESS"
    run.finished_at = dj_tz.now()
    run.save(update_fields=["state", "finished_at"])
    return {"issues": 0, "prs": 0}


class _OfflineEvidenceCollector:
    """桩化证据采集：不发起网络请求。"""

    def collect(self, owner: str, name: str) -> Dict[str, Any]:
        return {"evidence": [], "issues": 0, "prs": 0}


class _OfflineTraceContext:
    """TRACE 上下文替身：get_or_create TraceRun，记录收到的冻结锚点。"""

    def __init__(self, *, collection_run_id: Optional[int], manifest_path: str,
                 expected_sha256: str, git_path: str, git_anchor: str,
                 mode: str = "RESEARCH"):
        self.collection_run_id = collection_run_id
        self.git_path = git_path
        self.git_anchor = git_anchor
        collection_run = CollectionRun.objects.get(pk=collection_run_id)
        self._trace_run, _ = TraceRun.objects.get_or_create(
            collection_run=collection_run,
            manifest_sha256="offline-trace-manifest",
            evidence_manifest_sha256="offline-evidence",
            rule_version="F03/1.4",
            defaults=dict(
                git_anchor=f"{git_path}@{git_anchor}",
                mode=mode, state="SUCCESS",
                started_at=dj_tz.now(), finished_at=dj_tz.now()))

    @property
    def trace_run(self) -> TraceRun:
        return self._trace_run

    def begin(self) -> None:
        pass

    def finish(self, ok: bool) -> None:
        pass

    def abort(self, error: str) -> None:
        pass


def _offline_trace_export(ctx: _OfflineTraceContext, trace_dir: str) -> Dict[str, Any]:
    _copy_fixture("trace", Path(trace_dir), ctx.git_anchor)
    return {"dir": str(trace_dir)}


class _OfflineChangeInput:
    """CHANGES 准入替身：空记录集，保留 git_path 供下游读取。"""

    def __init__(self, trace_run: TraceRun, git_path: str):
        self.records: list = []
        self.rejections: list = []
        self.git_path = git_path


def _offline_open_change_run(trace_run: TraceRun, digest: str):
    run, created = ChangeAnalysisRun.objects.get_or_create(
        trace_run=trace_run, rule_version="F04/1.1", input_digest=digest,
        defaults=dict(tool_versions={}, state="SUCCESS",
                      started_at=dj_tz.now(), finished_at=dj_tz.now()))
    return run, not created


def _offline_finish_change_run(run: ChangeAnalysisRun, success: bool,
                               error: str = "") -> None:
    pass


def _offline_analyze_changeset(run: ChangeAnalysisRun, record: Any,
                               git_path: str) -> None:
    pass


def _offline_change_export(change_run: ChangeAnalysisRun, out_dir: str,
                           failures=(), rejections=()) -> Dict[str, Any]:
    anchor = (change_run.trace_run.git_anchor or "").split("@")[-1]
    _copy_fixture("changes", Path(out_dir), anchor)
    return {"dir": str(out_dir)}


def _offline_report(change_run_id: int, out_dir: str,
                    mode: str = "RESEARCH") -> tuple[Dict[str, Any], Dict[str, Any]]:
    out = Path(out_dir)
    _copy_fixture("research", out, "")
    summary = read_json(out / "summary.json") if (out / "summary.json").is_file() else {}
    return summary, {"dir": str(out)}


def _offline_receipt_builder(run: CollectionRun) -> Dict[str, Any]:
    """离线 F02 回执替身：不读取原始采集页/证据表，摘要基于绑定身份生成。"""
    from analysis.management.commands import collection_manifest as cm
    snapshot = {
        "schema": "F02-receipt-1", "run_id": run.pk, "state": run.state,
        "repository": run.repository.slug, "profile": run.profile,
        "protocol_hash": run.protocol_hash, "config_summary": run.config_summary,
    }
    body = cm.serialize_receipt(snapshot)
    return {"sha256": C.sha256_bytes(body), "snapshot": snapshot, "body": body}


class _OfflineRealAdapter(RealAdapter):
    """RealAdapter 注入离线协作者；保留受控故障退出钩子（测试专用）。"""

    def __init__(self, **kwargs: Any):
        super().__init__(**kwargs)
        self._fail_after_stage = os.environ.get("PYREPO_FAIL_AFTER_STAGE") or None
        self.last_trace_context: Optional[_OfflineTraceContext] = None

    def run_stage(self, job, stage: str, ctx) -> Any:
        result = super().run_stage(job, stage, ctx)
        if self._fail_after_stage and stage == self._fail_after_stage:
            os._exit(137)
        return result


def build_offline_adapter() -> RealAdapter:
    """构造跑在离线协作者上的 RealAdapter（控制逻辑为真实代码）。"""
    adapter = _OfflineRealAdapter()

    def _trace_factory(**kwargs: Any) -> _OfflineTraceContext:
        ctx = _OfflineTraceContext(**kwargs)
        adapter.last_trace_context = ctx
        return ctx

    adapter._fetch_repo = _offline_fetch_repo
    adapter._collect_repo = _offline_collect_repo
    adapter._evidence_collector_factory = lambda client, run: _OfflineEvidenceCollector()
    adapter._receipt_builder = _offline_receipt_builder
    adapter._trace_context_factory = _trace_factory
    adapter._trace_actions = {
        "build": lambda ctx: None,
        "build_landings": lambda ctx: None,
        "apply_grades": lambda ctx: None,
        "export": _offline_trace_export,
    }
    adapter._change_actions = {
        "build_input": lambda trace_run, git_path: _OfflineChangeInput(
            trace_run, git_path),
        "open_change_run": _offline_open_change_run,
        "finish_change_run": _offline_finish_change_run,
        "analyze_changeset": _offline_analyze_changeset,
        "export": _offline_change_export,
    }
    adapter._report_runner = _offline_report
    adapter._history_fn = offline_generate_history
    return adapter
