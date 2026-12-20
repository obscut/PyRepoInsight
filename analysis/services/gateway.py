"""C0 统一数据查询网关 gateway-1。

Web（F07）与测试只通过本模块读取快照、行数据、报告、比较、任务与产物；
写操作（创建任务、重试、导出）统一经 F08 的 submit/retry 入队。

- 每个模块级方法返回统一信封：{"schema":"gateway-1","data":..., "warnings":[], "error":null}；
- 失败 data=None，error={"code","message","field"}；HTTP 映射见 contracts.ERROR_HTTP；
- 实现对象（RealGateway / FakeGateway）的方法返回 data 或抛 GatewayError；
- 注入点：set_gateway(fake) / reset_gateway()（测试与离线演示）。

契约方法（v1）：
    list_snapshots(repo=None, page=1, size=25)
    get_snapshot(snapshot_id)
    get_rows(snapshot_id, section, filters=None, page=1, size=25, sort=None)
    get_report(snapshot_id)
    compare_snapshots(ids)
    submit(spec, request_id)
    retry(job_id, request_id)
    get_job(job_id)
    list_jobs(page=1, size=25)
    list_artifacts(snapshot_id)
    open_artifact(snapshot_id, artifact_id)
    list_cases(snapshot_id)          # F12（可选 cases 区块）
    get_case(snapshot_id, case_id)   # F12
"""
from __future__ import annotations

import logging
import re
import uuid
from typing import Any, Dict, List, Optional, Tuple

from analysis.models import AnalysisSnapshot, Artifact
from analysis.services import contracts as C
from analysis.services import rows as row_service
from analysis.services import snapshots as snapshot_service
from analysis.services import storage
from analysis.services.contracts import GatewayError
from analysis.services.readers import read_csv, read_json

logger = logging.getLogger(__name__)

SECTION_ORDER = ["trace", "changes", "research", "history", "comparison",
                 "bundle", "report", "cases"]

_NOTES = {
    "units": "比例字段存 0–1，页面展示为百分比并保留两位；计数为整数。",
    "null_semantics": "缺失/未知保留原始 null，页面显示“—”及原因；零值显示 0。",
    "main_statistics": ("资格沿用 F05 原始判定：DESCRIPTIVE_READY 允许查看与导出"
                        "描述性结果；未获批主统计时 main_statistics_allowed=false。"),
    "rq1": "严格标签覆盖率 = 严格标签分母中已核验覆盖数 / 严格标签分母；与 RQ1 关键词回退集合分开。",
    "rq2": "有效率 = 有效值数 / 生产范围分母（样本不足或缺失文件计入缺失，不填零）。",
    "rq3": "仅可匹配的生产函数配对参与 ΔCC/ΔLOC；推断门槛前 p 值必须为 null。",
    "history": "F06 历史为全仓第一父链独立统计，与 F03 关联边 / F04 ChangeSet 数量不是同一口径。",
}


def _is_provisional(snap: AnalysisSnapshot) -> bool:
    """快照是否为暂存记录；已追加发布回执（PUBLISH）视为正式。

    暂存快照对普通页面/导出/比较不可见；转正不改变快照行（不可变约束），
    只通过追加 ``snapshot_published`` 回执 Artifact 标记。
    """
    qual = snap.qualification or {}
    if qual.get("provisional") is not True:
        return False
    receipt = Artifact.objects.filter(
        snapshot=snap, kind="snapshot_published").first()
    return receipt is None


def _artifact_brief(a: Artifact, snapshot_id=None) -> dict:
    return {
        "artifact_id": str(a.id),
        "snapshot_id": str(snapshot_id or a.snapshot_id),
        "section": a.section,
        "kind": a.kind,
        "revision": a.revision,
        "filename": a.filename,
        "content_type": a.content_type,
        "bytes": a.bytes,
        "sha256": a.sha256,
        "schema": a.schema,
        "visibility": a.visibility,
        "created_at": C.iso_utc(a.created),
    }


class RealGateway:
    """基于 Django ORM + 受控快照目录的真实实现。"""

    # ------------------------------------------------------------------
    # 内部读取
    # ------------------------------------------------------------------
    def _get_snapshot(self, snapshot_id) -> AnalysisSnapshot:
        sid = snapshot_service.parse_uuid(snapshot_id, field="snapshot_id")
        try:
            snap = AnalysisSnapshot.objects.get(pk=sid)
        except AnalysisSnapshot.DoesNotExist:
            raise GatewayError("NOT_FOUND", "快照不存在", field="snapshot_id")
        if _is_provisional(snap):
            raise GatewayError("NOT_FOUND", "快照不存在或暂存中不可用", field="snapshot_id")
        return snap

    def _latest_artifacts(self, snapshot_id) -> Dict[str, Artifact]:
        result: Dict[str, Artifact] = {}
        for art in Artifact.objects.filter(snapshot_id=snapshot_id).order_by(
                "kind", "revision"):
            result[art.kind] = art
        return result

    def _artifact_file(self, artifact: Artifact):
        try:
            path = storage.artifact_path(artifact)
        except storage.StorageError as exc:
            raise GatewayError("ARTIFACT_CORRUPT", exc.message)
        if not path.is_file():
            raise GatewayError("ARTIFACT_CORRUPT", f"产物文件缺失：{artifact.filename}")
        return path

    def _read_json(self, artifacts: Dict[str, Artifact], kind: str) -> Optional[dict]:
        art = artifacts.get(kind)
        if art is None:
            return None
        path = self._artifact_file(art)
        try:
            return read_json(path)
        except (OSError, ValueError) as exc:
            raise GatewayError("ARTIFACT_CORRUPT", f"产物无法解析：{art.filename}（{exc}）")

    def _read_csv(self, artifacts: Dict[str, Artifact], kind: str) -> Optional[List[dict]]:
        art = artifacts.get(kind)
        if art is None:
            return None
        path = self._artifact_file(art)
        try:
            return read_csv(path)
        except OSError as exc:
            raise GatewayError("ARTIFACT_CORRUPT", f"产物无法读取：{art.filename}（{exc}）")

    def _available_sections(self, artifacts: Dict[str, Artifact]) -> List[str]:
        kinds = set(artifacts)
        return [b for b in C.BLOCKS if C.BLOCK_PRIMARY_KIND[b] in kinds]

    def _history_revision(self, snapshot_id) -> Optional[int]:
        art = storage.latest_artifact(snapshot_id, "history_summary")
        return art.revision if art else None

    # ------------------------------------------------------------------
    # 契约方法
    # ------------------------------------------------------------------
    def list_snapshots(self, repo=None, page=1, size=25) -> dict:
        p, s = C.validate_paging(page, size)
        qs = AnalysisSnapshot.objects.all().order_by("-created", "id")
        if repo not in (None, ""):
            try:
                slug = C.normalize_repo_slug(str(repo))
            except ValueError as exc:
                raise GatewayError("INVALID_PARAM", str(exc), field="repo")
            qs = qs.filter(repository=slug)
        # Python 侧谓词过滤：不依赖 ORM JSON 键缺失语义（SQLite 缺键取 NULL），
        # 旧行/夹具快照缺 provisional 键时视为正式；暂存且无发布回执的隐藏。
        visible = [s for s in qs if not _is_provisional(s)]
        total = len(visible)
        offset = (p - 1) * s
        snaps = visible[offset:offset + s]
        by_snap: Dict[Any, List[Artifact]] = {}
        if snaps:
            for art in Artifact.objects.filter(
                    snapshot_id__in=[sn.id for sn in snaps]).order_by("kind", "revision"):
                by_snap.setdefault(art.snapshot_id, []).append(art)
        items = []
        for snap in snaps:
            artifacts = {a.kind: a for a in by_snap.get(snap.id, [])}
            items.append(self._snapshot_item(snap, artifacts))
        return {"items": items, "total": total, "page": p, "size": s}

    def _snapshot_item(self, snap: AnalysisSnapshot, artifacts: Dict[str, Artifact]) -> dict:
        versions = snap.versions or {}
        qual = snap.qualification or {}
        history_art = artifacts.get("history_summary")
        return {
            "snapshot_id": str(snap.id),
            "repo": snap.repository,
            "window_start": C.iso_utc(snap.window_start),
            "window_end": C.iso_utc(snap.window_end),
            "source": snap.source,
            "git_anchor_sha": snap.git_anchor_sha,
            "collection_run": snap.collection_run_id,
            "trace_run": snap.trace_run_id,
            "change_run": snap.change_run_id,
            "f03_rule_version": versions.get("f03"),
            "f04_rule_version": versions.get("f04"),
            "f05_rule_version": versions.get("f05"),
            "tier": qual.get("tier"),
            "main_statistics_allowed": bool(qual.get("main_statistics_allowed", False)),
            "history_version": history_art.revision if history_art else None,
            "available_sections": self._available_sections(artifacts),
            "created_at": C.iso_utc(snap.created),
        }

    def get_snapshot(self, snapshot_id) -> dict:
        snap = self._get_snapshot(snapshot_id)
        artifacts = self._latest_artifacts(snap.id)
        available = self._available_sections(artifacts)
        versions = snap.versions or {}
        qual = dict(snap.qualification or {})
        qual["main_statistics_allowed"] = bool(qual.get("main_statistics_allowed", False))

        trace = self._read_json(artifacts, "trace_summary")
        change = self._read_json(artifacts, "change_summary")
        research = self._read_json(artifacts, "research_summary")
        history = self._read_json(artifacts, "history_summary")
        cases_doc = self._read_json(artifacts, "cases_summary")

        edges = self._read_csv(artifacts, "trace_edges") or []
        landings = self._read_csv(artifacts, "trace_landings") or []
        exclusions = self._read_csv(artifacts, "trace_exclusions") or []
        changesets = self._read_csv(artifacts, "change_changesets") or []
        files = self._read_csv(artifacts, "change_files") or []
        functions = self._read_csv(artifacts, "change_functions") or []
        issues = self._read_csv(artifacts, "research_rq1_issues") or []
        pr_samples = self._read_csv(artifacts, "research_pr_samples") or []
        file_metrics = self._read_csv(artifacts, "research_file_metrics") or []
        function_pairs = self._read_csv(artifacts, "research_function_pairs") or []

        has_trace = "trace" in available
        has_changes = "changes" in available
        has_research = "research" in available
        has_history = "history" in available

        counts: Dict[str, Any] = {
            "edges": len(edges) if has_trace else None,
            "grades": None,
            "landings": len(landings) if has_trace else None,
            "landings_confirmed": None,
            "exclusions": len(exclusions) if has_trace else None,
            "changesets": len(changesets) if has_changes else None,
            "files": len(files) if has_changes else None,
            "functions": len(functions) if has_changes else None,
            "production_files": None,
            "production_churn": None,
            "pr_samples": len(pr_samples) if has_research else None,
            "file_metrics": len(file_metrics) if has_research else None,
            "function_pairs": len(function_pairs) if has_research else None,
            "issues": len(issues) if has_research else None,
            "main_pr_samples": None,
            "history_commits": None,
            "history_months": None,
            "history_hotspots": None,
            "history_binary_touches": None,
            "cases": None,
        }
        if has_trace:
            counts["grades"] = {
                g: sum(1 for r in edges if (r.get("grade") or "").upper() == g)
                for g in ("A", "B", "C", "CONFLICT", "UNKNOWN")
            }
            counts["landings_confirmed"] = sum(
                1 for r in landings if (r.get("scope_status") or "") == "CONFIRMED")
        if has_changes:
            ccounts = (change or {}).get("counts") or {}
            counts["production_files"] = ccounts.get(
                "production_files",
                sum(1 for r in files if r.get("file_category") == "PRODUCTION"))
            counts["production_churn"] = ccounts.get(
                "production_churn",
                sum((C.parse_int(r.get("added_lines")) or 0)
                    + (C.parse_int(r.get("deleted_lines")) or 0)
                    for r in files if r.get("file_category") == "PRODUCTION"))
        if has_research:
            counts["main_pr_samples"] = sum(
                1 for r in pr_samples if not (r.get("exclusion_reason") or "").strip())
        history_meta = None
        if has_history and history:
            totals = history.get("totals") or {}
            counts["history_commits"] = totals.get("commits")
            counts["history_months"] = len(
                self._read_csv(artifacts, "history_months") or [])
            counts["history_hotspots"] = len(
                self._read_csv(artifacts, "history_hotspots") or [])
            counts["history_binary_touches"] = totals.get("binary_touches")
            history_meta = {
                "version": (artifacts.get("history_summary").revision
                            if artifacts.get("history_summary") else None),
                "protocol_digest": history.get("protocol_digest"),
                "history_rule": history.get("history_rule"),
                "completeness": history.get("completeness") or {},
                "totals": totals,
                "metrics": history.get("metrics") or {},
            }

        has_cases = "cases_summary" in artifacts and cases_doc is not None
        if has_cases:
            counts["cases"] = len(cases_doc.get("cases") or [])

        warnings: List[str] = []
        if not has_history:
            warnings.append("该快照尚未生成 F06 仓库历史（months/hotspots 不可用）")
        if not has_research:
            warnings.append("该快照缺少 F05 研究结果（统计与导出报告不可用）")
        if not has_changes:
            warnings.append("该快照缺少 F04 代码分析结果")
        if has_history and history and not (
                (history.get("completeness") or {}).get("diffs_completed")
                and (history.get("completeness") or {}).get("commits_completed")):
            warnings.append("F06 历史完整性不完整：受影响指标不可参与跨仓比较")

        coverage = dict(snap.coverage or {})
        coverage["history"] = history_meta

        meta = {
            "snapshot_id": str(snap.id),
            "repo": snap.repository,
            "window_start": C.iso_utc(snap.window_start),
            "window_end": C.iso_utc(snap.window_end),
            "git_anchor_sha": snap.git_anchor_sha,
            "collection_run": snap.collection_run_id,
            "trace_run": snap.trace_run_id,
            "change_run": snap.change_run_id,
            "input_digest": (snap.f05_input_digest or snap.f04_input_digest
                             or snap.manifest_sha256),
            "f04_input_digest": snap.f04_input_digest,
            "f05_input_digest": snap.f05_input_digest,
            "snapshot_digest": snap.manifest_sha256,
            "versions": versions,
            "f03_rule_version": versions.get("f03"),
            "f04_rule_version": versions.get("f04"),
            "f05_rule_version": versions.get("f05"),
            "stats_method_version": versions.get("stats_method"),
            "file_category_version": versions.get("file_category"),
            "source": snap.source,
            "history_version": history_meta["version"] if history_meta else None,
            "history_protocol_digest": (history_meta["protocol_digest"]
                                        if history_meta else None),
            "created_at": C.iso_utc(snap.created),
            "published_at": C.iso_utc(snap.published_at),
        }

        artifacts_brief = [
            _artifact_brief(a, snap.id)
            for a in Artifact.objects.filter(snapshot_id=snap.id).order_by(
                "section", "revision", "kind", "filename")
        ]
        # 按 section 规范顺序排序便于页面展示
        artifacts_brief.sort(key=lambda a: (
            SECTION_ORDER.index(a["section"]) if a["section"] in SECTION_ORDER else 99,
            a["revision"], a["kind"], a["filename"]))

        sections = {block: (block in available) for block in C.BLOCKS}
        sections["cases"] = has_cases
        return {
            "meta": meta,
            "coverage": coverage,
            "counts": counts,
            "qualification": qual,
            "sections": sections,
            "available_sections": available,
            "artifacts": artifacts_brief,
            "warnings": warnings,
        }

    def get_rows(self, snapshot_id, section, filters=None, page=1, size=25,
                 sort=None) -> dict:
        if section not in C.SECTIONS:
            raise GatewayError("INVALID_PARAM",
                               f"section 必须为 {', '.join(C.SECTIONS)} 之一",
                               field="section")
        snap = self._get_snapshot(snapshot_id)
        artifacts = self._latest_artifacts(snap.id)
        block = C.SECTION_SOURCE[section]
        if C.BLOCK_PRIMARY_KIND[block] not in artifacts:
            raise GatewayError(
                "SECTION_UNAVAILABLE",
                f"该快照未生成 {block} 结果，无法查看 {section}",
                field="section", extra={"section": section, "block": block})
        kind_map = {
            "edges": "trace_edges", "landings": "trace_landings",
            "changesets": "change_changesets", "files": "change_files",
            "functions": "change_functions", "issues": "research_rq1_issues",
            "months": "history_months", "hotspots": "history_hotspots",
        }
        kind = kind_map[section]
        raw = self._read_csv(artifacts, kind)
        if raw is None:
            raise GatewayError("SECTION_UNAVAILABLE",
                               f"该快照缺少 {section} 数据产物",
                               field="section")
        data = row_service.process_rows(
            section, raw,
            landings_rows=(self._read_csv(artifacts, "trace_landings") or []
                           if section == "edges" else None),
            exclusions_rows=(self._read_csv(artifacts, "trace_exclusions") or []
                             if section == "edges" else None),
            filters=filters, page=page, size=size, sort=sort)
        art = artifacts.get(kind)
        data["revision"] = art.revision if art else None
        data["snapshot_id"] = str(snap.id)
        return data

    def get_report(self, snapshot_id) -> dict:
        snap = self._get_snapshot(snapshot_id)
        artifacts = self._latest_artifacts(snap.id)
        summary = self._read_json(artifacts, "research_summary")
        if summary is None:
            raise GatewayError("REPORT_UNAVAILABLE",
                               "该快照未生成 F05 研究结果，无法查看统计报告",
                               field="report")
        qualification = summary.get("qualification") or snap.qualification or {}
        return {
            "snapshot_id": str(snap.id),
            "repo": snap.repository,
            "rq1": summary.get("rq1"),
            "rq2": summary.get("rq2"),
            "rq3": summary.get("rq3"),
            "quality": summary.get("quality"),
            "qualification": qualification,
            "exclusions": (summary.get("dataset") or {}).get("exclusions") or [],
            "research_ready": summary.get("research_ready") or {},
            "inference_ready": summary.get("inference_ready") or {},
            "record_counts": summary.get("record_counts") or {},
            "dataset": summary.get("dataset") or {},
            "input": summary.get("input") or {},
            "mode": summary.get("mode"),
            "rule_version": summary.get("rule_version"),
            "stats_method_version": summary.get("stats_method_version"),
            "main_statistics_allowed": bool(
                summary.get("main_statistics_allowed", False)),
            "notes": dict(_NOTES),
        }

    def compare_snapshots(self, ids) -> dict:
        if not isinstance(ids, (list, tuple)) or len(ids) < 2:
            raise GatewayError("INVALID_PARAM", "至少选择两个快照进行比较", field="ids")
        parsed = [snapshot_service.parse_uuid(value, field="ids") for value in ids]
        if len(set(parsed)) != len(parsed):
            raise GatewayError("INVALID_PARAM", "参与比较的快照不得重复", field="ids")
        found = set(AnalysisSnapshot.objects.filter(
            pk__in=parsed).values_list("pk", flat=True))
        missing = [str(v) for v in parsed if v not in found]
        if missing:
            raise GatewayError("NOT_FOUND", f"快照不存在：{', '.join(missing)}",
                               field="ids")
        provisional = [str(v) for v in parsed
                       if v in found and _is_provisional(AnalysisSnapshot.objects.get(pk=v))]
        if provisional:
            raise GatewayError("NOT_FOUND", f"快照暂存中不可用：{', '.join(provisional)}",
                               field="ids")
        from analysis.services import compare as compare_service
        return compare_service.compare_snapshots([str(v) for v in parsed])

    # ---- F12 静态案例（只读；docs/F12-F13-cases-contract.md） ----
    _CASE_ID_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,31}$")

    def _cases_document(self, snapshot_id) -> Tuple[AnalysisSnapshot, dict]:
        snap = self._get_snapshot(snapshot_id)
        artifacts = self._latest_artifacts(snap.id)
        if "cases_summary" not in artifacts:
            raise GatewayError(
                "SECTION_UNAVAILABLE", "该快照未生成 F12 静态案例（cases 区块不可用）",
                field="cases", extra={"block": "cases"})
        doc = self._read_json(artifacts, "cases_summary")
        if not isinstance(doc, dict) or doc.get("schema") != C.CASES_SCHEMA:
            raise GatewayError("ARTIFACT_CORRUPT",
                               f"cases.json schema 必须为 {C.CASES_SCHEMA}")
        return snap, doc

    def list_cases(self, snapshot_id) -> dict:
        snap, doc = self._cases_document(snapshot_id)
        items = []
        for case in doc.get("cases") or []:
            summary = case.get("summary") or {}
            items.append({
                "case_id": case.get("case_id"),
                "label": case.get("label"),
                "title": case.get("title"),
                "issue_number": case.get("issue_number"),
                "pr_number": case.get("pr_number"),
                "files_total": summary.get("files_total"),
                "missing_count": summary.get("missing_count"),
            })
        return {
            "snapshot_id": str(snap.id),
            "repo": snap.repository,
            "origin": doc.get("origin") or snap.source,
            "rule_version": doc.get("rule_version") or C.CASE_RULE_VERSION,
            "items": items,
            "total": len(items),
        }

    def get_case(self, snapshot_id, case_id) -> dict:
        if not isinstance(case_id, str) or not self._CASE_ID_RE.match(case_id.strip()):
            raise GatewayError("INVALID_PARAM", "case_id 格式非法", field="case_id")
        cid = case_id.strip()
        snap, doc = self._cases_document(snapshot_id)
        for case in doc.get("cases") or []:
            if str(case.get("case_id")) == cid:
                return {
                    "snapshot_id": str(snap.id),
                    "repo": snap.repository,
                    "origin": doc.get("origin") or snap.source,
                    "rule_version": doc.get("rule_version") or C.CASE_RULE_VERSION,
                    "case": case,
                }
        raise GatewayError("NOT_FOUND", f"案例不存在：{cid}", field="case_id")

    # ---- F08 任务（委托 analysis.services.jobs） ----
    def _jobs(self):
        from analysis.services import jobs as jobs_service
        return jobs_service

    def submit(self, spec, request_id) -> dict:
        return self._jobs().submit(spec, request_id)

    def retry(self, job_id, request_id) -> dict:
        return self._jobs().retry(job_id, request_id)

    def get_job(self, job_id) -> dict:
        return self._jobs().get_job_payload(job_id)

    def list_jobs(self, page=1, size=25) -> dict:
        p, s = C.validate_paging(page, size)
        return self._jobs().list_jobs_payload(p, s)

    # ---- 产物 ----
    def list_artifacts(self, snapshot_id) -> dict:
        snap = self._get_snapshot(snapshot_id)
        artifacts = list(Artifact.objects.filter(snapshot_id=snap.id).order_by(
            "section", "revision", "kind", "filename"))
        artifacts.sort(key=lambda a: (
            SECTION_ORDER.index(a.section) if a.section in SECTION_ORDER else 99,
            a.revision, a.kind, a.filename))
        items = [_artifact_brief(a, snap.id) for a in artifacts]
        return {"snapshot_id": str(snap.id), "items": items, "total": len(items)}

    def open_artifact(self, snapshot_id, artifact_id) -> dict:
        snap = self._get_snapshot(snapshot_id)
        aid = snapshot_service.parse_uuid(artifact_id, field="artifact_id")
        art = Artifact.objects.filter(pk=aid, snapshot_id=snap.id).first()
        if art is None:
            raise GatewayError("NOT_FOUND",
                               "产物不存在或不属于该快照", field="artifact_id")
        try:
            path = storage.verify_artifact(art)
        except storage.ArtifactIntegrityError as exc:
            raise GatewayError("ARTIFACT_CORRUPT", exc.message, field="artifact_id")
        return {
            "artifact": _artifact_brief(art, snap.id),
            "path": str(path),
            "filename": art.filename,
            "content_type": art.content_type,
            "bytes": art.bytes,
            "sha256": art.sha256,
        }


# ----------------------------------------------------------------------
# 注入点与信封包装
# ----------------------------------------------------------------------
_default_gateway = None


def get_gateway():
    global _default_gateway
    if _default_gateway is None:
        _default_gateway = RealGateway()
    return _default_gateway


def set_gateway(gateway_impl) -> None:
    """注入网关实现（FakeGateway 或测试双）；传 None 恢复真实实现。"""
    global _default_gateway
    _default_gateway = gateway_impl


def reset_gateway() -> None:
    set_gateway(None)


def _call(method: str, *args, **kwargs) -> dict:
    impl = get_gateway()
    try:
        data = getattr(impl, method)(*args, **kwargs)
    except GatewayError as exc:
        return C.fail(exc)
    except Exception:  # noqa: BLE001 - 统一 500 信封，不向页面泄露堆栈
        logger.exception("gateway.%s 内部错误", method)
        return C.fail(GatewayError("INTERNAL", "内部错误，请稍后重试"))
    return C.ok(data)


def list_snapshots(repo=None, page=1, size=25) -> dict:
    return _call("list_snapshots", repo=repo, page=page, size=size)


def get_snapshot(snapshot_id) -> dict:
    return _call("get_snapshot", snapshot_id)


def get_rows(snapshot_id, section, filters=None, page=1, size=25, sort=None) -> dict:
    return _call("get_rows", snapshot_id, section, filters=filters,
                 page=page, size=size, sort=sort)


def get_report(snapshot_id) -> dict:
    return _call("get_report", snapshot_id)


def compare_snapshots(ids) -> dict:
    return _call("compare_snapshots", list(ids) if isinstance(ids, (list, tuple)) else ids)


def submit(spec, request_id) -> dict:
    return _call("submit", spec, request_id)


def retry(job_id, request_id) -> dict:
    return _call("retry", job_id, request_id)


def get_job(job_id) -> dict:
    return _call("get_job", job_id)


def list_jobs(page=1, size=25) -> dict:
    return _call("list_jobs", page=page, size=size)


def list_artifacts(snapshot_id) -> dict:
    return _call("list_artifacts", snapshot_id)


def open_artifact(snapshot_id, artifact_id) -> dict:
    return _call("open_artifact", snapshot_id, artifact_id)


def list_cases(snapshot_id) -> dict:
    return _call("list_cases", snapshot_id)


def get_case(snapshot_id, case_id) -> dict:
    return _call("get_case", snapshot_id, case_id)