"""F06 历史服务：按冻结锚点与 UTC 半开窗口生成不可变历史产物。

对外接口（gateway / 管理命令 / F08 pipeline 共用）：

    generate_history(snapshot_id, *, git_path="", write=True) -> dict
        为快照生成一个不可变的 F06 历史版本（挂在快照的 history 区块，新 revision）。
        返回 {"snapshot_id": str, "revision": int|None, "reused": bool,
              "protocol_digest": str, "history": <history.json dict>}
        - 相同输入（同快照 + 同锚点 + 同协议摘要 + 同内容摘要）已存在 → reused=True，
          不新建 revision、不回写旧目录；
        - 失败抛 analysis.services.contracts.GatewayError：
          HISTORY_MISSING（路径缺失 / 锚点不存在）、HISTORY_INCOMPLETE（浅克隆 /
          缺对象）、NOT_FOUND（快照不存在）。

    latest_history_summary(snapshot_id) -> dict | None
        读取最新 history_summary 产物内容（无历史返回 None）。

历史产物规格见 contracts.ARTIFACT_SPECS["history"]：
    history.json / commits.csv / touches.csv / months.csv / hotspots.csv
通过 storage.new_staging_dir + storage.publish_section(snapshot_id, "history",
revision, staging, specs) 发布。
"""
from __future__ import annotations

import csv
import io
from typing import Optional

from analysis.models import AnalysisSnapshot
from analysis.services import contracts as C
from analysis.services import storage
from analysis.services.readers import read_csv, read_json
from core import history_git, history_metrics
from core.file_category import classify_file

COMMITS_COLUMNS = ["sha", "first_parent", "committed_at_utc", "month",
                   "is_merge", "strict_bug"]
TOUCH_COLUMNS = ["sha", "path", "old_path", "status", "category", "binary",
                 "added", "deleted"]
MONTH_COLUMNS = ["month", "partial_month", "commits", "paths", "touches",
                 "added", "deleted", "binary_count", "coverage"]
HOTSPOT_COLUMNS = ["path", "category", "commit_count", "text_churn",
                   "binary_count", "last_commit_at"]

SOURCE_LABEL = "LABEL"
STRICT_SAMPLE_SET = "STRICT_LABEL"
BUG_GROUP = "BUG_FIX"
KEYWORD_DIAGNOSTIC_KEY = "bugs_per_100_landings_keyword_fallback_diagnostic"

BUG_NOTE = ("100 × 严格标签（F05 STRICT_LABEL 主样本：classification_source=LABEL、"
            "exclusion_reason 为空）BUG_FIX 合格 PR 已核验落地 SHA 与窗口第一父集合"
            "交集去重数 / 窗口第一父提交去重数；关键词回退 PR 仅进诊断块，不计入主指标。")

DIAG_NOTE = ("关键词回退敏感性诊断：edges 合格 BUG_FIX 全集（含严格标签与关键词"
             "回退），对照主指标的严格口径；数值仅供信息展示，不计入 "
             "bugs_per_100_landings 主指标。")


def _load_snapshot(snapshot_id) -> AnalysisSnapshot:
    try:
        return AnalysisSnapshot.objects.get(pk=snapshot_id)
    except (AnalysisSnapshot.DoesNotExist, ValueError, TypeError):
        raise C.GatewayError("NOT_FOUND", "快照不存在", field="snapshot_id")


def _artifact_rows(snapshot: AnalysisSnapshot, kind: str) -> list:
    art = storage.latest_artifact(snapshot.id, kind)
    if art is None:
        return []
    return read_csv(storage.artifact_path(art))


def _strict_bug_prs(snapshot: AnalysisSnapshot) -> tuple:
    """从 F05 严格样本产物取严格 BUG_FIX PR 集合。

    优先 research_pr_samples（pr_samples.csv）：classification=BUG_FIX、
    classification_source=LABEL、exclusion_reason 为空（与 F05 STRICT_LABEL
    主样本一致）；无 pr_samples 时回退 research_rq1_issues（rq1_issues.csv）中
    sample_set=STRICT_LABEL 的 BUG_FIX 行。
    缺严格样本来源或缺关键列 → 返回 (set(), reason)，主指标不可用；
    绝不静默回退到 edges 关键词口径。
    """
    pr_art = storage.latest_artifact(snapshot.id, "research_pr_samples")
    if pr_art is not None:
        rows = read_csv(storage.artifact_path(pr_art))
        if not rows or "classification_source" not in rows[0]:
            return set(), "STRICT_SOURCE_UNAVAILABLE"
        prs: set = set()
        for row in rows:
            if (row.get("classification") == BUG_GROUP
                    and row.get("classification_source") == SOURCE_LABEL
                    and not (row.get("exclusion_reason") or "").strip()):
                pr = C.parse_int(row.get("pr"))
                if pr is not None:
                    prs.add(pr)
        return prs, None

    rq1_art = storage.latest_artifact(snapshot.id, "research_rq1_issues")
    if rq1_art is not None:
        rows = read_csv(storage.artifact_path(rq1_art))
        if not rows or "sample_set" not in rows[0]:
            return set(), "STRICT_SOURCE_UNAVAILABLE"
        prs = set()
        for row in rows:
            if (row.get("classification") == BUG_GROUP
                    and row.get("sample_set") == STRICT_SAMPLE_SET):
                pr = C.parse_int(row.get("pr"))
                if pr is not None:
                    prs.add(pr)
        return prs, None

    return set(), "STRICT_SOURCE_UNAVAILABLE"


def _bug_metric(snapshot: AnalysisSnapshot, commit_shas: list,
                 diffs_completed: bool) -> tuple:
    """计算每百次落地的已核验 Bug 提交数（严格标签口径，SHA 去重）。

    严格合格 PR：F05 严格样本（classification_source=LABEL、exclusion_reason 空）
    中的 BUG_FIX，且 trace edges grade=A、未撤销；落地 SHA：对应 landing
    scope_status=CONFIRMED 的 landed_commits，与窗口第一父提交集合取交集。
    分子 = 严格合格落地 SHA 去重数；分母 = 窗口第一父提交去重数。
    不在严格样本中的合格 BUG_FIX PR（关键词回退等）只进诊断块，不计入主指标。
    缺 F05 / 严格来源不可读 / 分母为零 / 历史不完整 → value=null 并附机器可读原因，
    绝不记 0。

    返回 (public_block, landed_shas, diagnostic_block)；landed_shas 仅用于
    回填 commits.csv 的 strict_bug 标记；诊断块供敏感性展示。
    """
    research = storage.latest_artifact(snapshot.id, "research_summary")
    landed_shas: set = set()

    if research is None:
        block = {
            "value": None, "numerator": None, "denominator": 0,
            "unit": "per_100_landings", "available": False,
            "reason": "F05_UNAVAILABLE", "scope": "all_first_parent_commits",
            "strict_bug_prs": [], "note": BUG_NOTE,
        }
        return block, landed_shas, None
    if not diffs_completed:
        block = {
            "value": None, "numerator": None, "denominator": None,
            "unit": "per_100_landings", "available": False,
            "reason": "HISTORY_INCOMPLETE", "scope": "all_first_parent_commits",
            "strict_bug_prs": [], "note": BUG_NOTE,
        }
        return block, landed_shas, None

    strict_prs, source_reason = _strict_bug_prs(snapshot)

    edges = _artifact_rows(snapshot, "trace_edges")
    landings = _artifact_rows(snapshot, "trace_landings")
    landing_by_pr: dict = {}
    for row in landings:
        pr = C.parse_int(row.get("pr"))
        if pr is not None and row.get("scope_status") == "CONFIRMED":
            shas = [s for s in (row.get("landed_commits") or "").split() if s]
            landing_by_pr.setdefault(pr, []).extend(shas)

    qualified_strict: list = []
    qualified_fallback: list = []
    for row in edges:
        revoked = (row.get("revoked") or "no").lower() == "yes"
        if (row.get("classification") != BUG_GROUP
                or row.get("grade") != "A" or revoked):
            continue
        pr = C.parse_int(row.get("pr"))
        if pr is None:
            continue
        if pr in strict_prs:
            qualified_strict.append(pr)
        else:
            qualified_fallback.append(pr)
    strict_prs_sorted = sorted(set(qualified_strict))
    fallback_prs_sorted = sorted(set(qualified_fallback))

    strict_landed = {sha for pr in strict_prs_sorted
                     for sha in landing_by_pr.get(pr, [])}
    fallback_landed = {sha for pr in fallback_prs_sorted
                       for sha in landing_by_pr.get(pr, [])}

    commit_set = set(commit_shas)
    strict_hits = strict_landed & commit_set
    fallback_hits = fallback_landed & commit_set
    diag_hits = strict_hits | fallback_hits
    diag_prs_sorted = sorted(set(strict_prs_sorted) | set(fallback_prs_sorted))
    denominator = len(commit_shas)

    base = {"unit": "per_100_landings", "scope": "all_first_parent_commits"}

    if source_reason:
        block = dict(**base, value=None, numerator=None,
                     denominator=denominator, available=False,
                     reason=source_reason, strict_bug_prs=[], note=BUG_NOTE)
        diag = dict(**base, value=None, numerator=None,
                    denominator=denominator, available=False,
                    reason=source_reason, qualified_bug_prs=[], note=DIAG_NOTE)
        return block, landed_shas, diag

    if denominator == 0:
        block = dict(**base, value=None, numerator=None, denominator=0,
                     available=False, reason="ZERO_DENOMINATOR",
                     strict_bug_prs=strict_prs_sorted, note=BUG_NOTE)
        diag = dict(**base, value=None, numerator=None, denominator=0,
                    available=False, reason="ZERO_DENOMINATOR",
                    qualified_bug_prs=diag_prs_sorted, note=DIAG_NOTE)
        return block, landed_shas, diag

    value = round(100.0 * len(strict_hits) / denominator, 2)
    diag_value = round(100.0 * len(diag_hits) / denominator, 2)
    block = dict(**base, value=value, numerator=len(strict_hits),
                 denominator=denominator, available=True, reason="OK",
                 strict_bug_prs=strict_prs_sorted, note=BUG_NOTE)
    diag = dict(**base, value=diag_value, numerator=len(diag_hits),
                denominator=denominator, available=True, reason="OK",
                qualified_bug_prs=diag_prs_sorted, note=DIAG_NOTE)
    return block, strict_hits, diag


def _write_csv(path, rows: list, columns: list) -> None:
    buffer = io.StringIO()
    writer = csv.DictWriter(buffer, fieldnames=columns, lineterminator="\n")
    writer.writeheader()
    for row in rows:
        writer.writerow({col: row.get(col, "") for col in columns})
    path.write_text(buffer.getvalue(), encoding="utf-8", newline="")


def generate_history(snapshot_id, *, git_path: str = "",
                     write: bool = True, lease_guard=None) -> dict:
    """生成/发布历史产物。

    F08.4 BUG-03：``lease_guard`` 为可选回调（默认 None，保持 CLI 与既有调用
    兼容）；仅在最终发布事务内调用，返回 False 时放弃登记并抛
    ``GatewayError("LEASE_LOST")``，不登记 Artifact、不落发布状态。
    """
    snap = _load_snapshot(snapshot_id)
    git_path = git_path or snap.git_path
    start, end = snap.window_start, snap.window_end
    versions = snap.versions or {}

    protocol = C.history_protocol(C.iso_utc(start), C.iso_utc(end), versions)
    protocol_digest = C.protocol_digest(protocol)

    input_material = dict(
        source=snap.source, repository=snap.repository,
        window_start=C.iso_utc(start), window_end=C.iso_utc(end),
        git_anchor_sha=snap.git_anchor_sha,
        collection_run_id=snap.collection_run_id,
        trace_run_id=snap.trace_run_id, change_run_id=snap.change_run_id,
        f04_input_digest=snap.f04_input_digest,
        f05_input_digest=snap.f05_input_digest,
        versions=versions, protocol_digest=protocol_digest)
    input_digest = C.digest_obj(input_material)

    # 相同输入复用既有历史版本：不新建 revision、不回写旧目录
    existing = storage.latest_artifact(snap.id, "history_summary")
    if existing is not None:
        existing_body = read_json(storage.artifact_path(existing))
        if existing_body.get("input_digest") == input_digest:
            return {"snapshot_id": str(snap.id), "revision": existing.revision,
                    "reused": True, "protocol_digest": protocol_digest,
                    "history": existing_body}

    try:
        history_git.check_repo(git_path, snap.git_anchor_sha)
        commits = history_git.list_first_parent(git_path, snap.git_anchor_sha,
                                                start, end)
    except history_git.HistoryGitError as exc:
        raise C.GatewayError(exc.code, exc.message, field="history")

    diffs: dict = {}
    missing_objects: list = []
    diffs_completed = True
    for commit in commits:
        try:
            diffs[commit.sha] = history_git.diff_commit(
                git_path, commit, classify_file)
        except history_git.HistoryGitError:
            diffs[commit.sha] = []
            missing_objects.append(commit.sha)
            diffs_completed = False

    commit_shas = [c.sha for c in commits]
    bug_block, landed_shas, bug_diagnostic = _bug_metric(
        snap, commit_shas, diffs_completed)

    agg = history_metrics.aggregate(commits, diffs, start, end,
                                    diffs_completed=diffs_completed)
    for row in agg["commit_rows"]:
        row["strict_bug"] = "yes" if row["sha"] in landed_shas else "no"

    affected_metrics: list = []
    reasons: list = []
    gaps: list = []
    if not diffs_completed:
        reasons.append(
            "git diff-tree 失败：缺少父对象（浅克隆或对象缺失），受影响指标不可比较；"
            "提交遍历已完成")
        affected_metrics = ["touches", "months.added", "months.deleted",
                           "hotspots", "bugs_per_100_landings"]
        gaps = [{"sha": sha, "code": "MISSING_OBJECT",
                 "reason": "差分明细缺失，未用 0 代替",
                 "affected_metrics": ["touches", "hotspots"]}
                for sha in missing_objects]

    history = {
        "schema": C.HISTORY_SCHEMA,
        "repo": snap.repository,
        "anchor": snap.git_anchor_sha,
        "window": {"start": C.iso_utc(start), "end": C.iso_utc(end)},
        "history_rule": C.HISTORY_PROTOCOL,
        "protocol": protocol,
        "protocol_digest": protocol_digest,
        "input_digest": input_digest,
        "completeness": {
            "commits_completed": True,
            "diffs_completed": diffs_completed,
            "missing_objects": missing_objects,
            "affected_metrics": affected_metrics,
            "reasons": reasons,
        },
        "gaps": gaps,
        "totals": agg["totals"],
        "metrics": {"bugs_per_100_landings": bug_block,
                    KEYWORD_DIAGNOSTIC_KEY: bug_diagnostic},
        "git_version": history_git.git_version(),
        "source": {
            "collection_run": snap.collection_run_id,
            "trace_run": snap.trace_run_id,
            "change_run": snap.change_run_id,
        },
    }

    revision: Optional[int] = None
    if write:
        staging = storage.new_staging_dir(snap.id)
        try:
            _write_csv(staging / "commits.csv", agg["commit_rows"], COMMITS_COLUMNS)
            _write_csv(staging / "touches.csv", agg["touch_rows"], TOUCH_COLUMNS)
            _write_csv(staging / "months.csv", agg["month_rows"], MONTH_COLUMNS)
            _write_csv(staging / "hotspots.csv", agg["hotspot_rows"], HOTSPOT_COLUMNS)
            (staging / "history.json").write_text(
                C.canonical_json(history).decode("utf-8"), encoding="utf-8")
            specs = [
                {"name": "history.json", "kind": "history_summary",
                 "schema": C.HISTORY_SCHEMA, "content_type": "application/json"},
                {"name": "commits.csv", "kind": "history_commits",
                 "schema": "csv", "content_type": "text/csv"},
                {"name": "touches.csv", "kind": "history_touches",
                 "schema": "csv", "content_type": "text/csv"},
                {"name": "months.csv", "kind": "history_months",
                 "schema": "csv", "content_type": "text/csv"},
                {"name": "hotspots.csv", "kind": "history_hotspots",
                 "schema": "csv", "content_type": "text/csv"},
            ]
            if lease_guard is not None:
                from django.db import transaction
                with transaction.atomic():
                    if not lease_guard():
                        raise C.GatewayError(
                            "LEASE_LOST", "任务租约已失效，放弃登记历史产物")
                    revision = storage.next_revision(snap.id, "history")
                    storage.publish_section(
                        snap.id, "history", revision, staging, specs)
            else:
                revision = storage.next_revision(snap.id, "history")
                storage.publish_section(snap.id, "history", revision, staging, specs)
        finally:
            storage.discard_staging(staging)

    return {"snapshot_id": str(snap.id), "revision": revision,
            "reused": False, "protocol_digest": protocol_digest,
            "history": history}


def latest_history_summary(snapshot_id):
    art = storage.latest_artifact(snapshot_id, "history_summary")
    if art is None:
        return None
    return read_json(storage.artifact_path(art))
