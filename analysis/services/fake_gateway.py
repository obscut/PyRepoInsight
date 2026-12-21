"""FakeGateway：基于 tests/fixtures/v3 的内存网关（离线、无数据库、无 var 依赖）。

用途：
- F07 Web 开发与测试注入点：`gateway.set_gateway(FakeGateway())`；
- C0 契约测试：同一组断言分别跑 FakeGateway 与真实 RealGateway；
- 课堂断网演示的夹具数据源。

行为与 RealGateway 对齐：相同方法名、相同 data 结构、相同 GatewayError 语义。
夹具快照 UUID 为确定性 uuid5，测试请通过 list_snapshots() 获取而非硬编码。
"""
from __future__ import annotations

import hashlib
import json
import re
import uuid
from pathlib import Path
from typing import Dict, List, Optional

from django.conf import settings

from analysis.services import contracts as C
from analysis.services import rows as row_service
from analysis.services.contracts import GatewayError
from analysis.services.readers import read_csv, read_json

SNAPSHOT_ORDER = ("normal", "normal-peer", "empty", "partial", "gamma")
CREATED_AT = {
    "gamma": "2020-04-01T00:00:00Z",
    "partial": "2020-04-02T00:00:00Z",
    "empty": "2020-04-03T00:00:00Z",
    "normal-peer": "2020-04-04T00:00:00Z",
    "normal": "2020-04-05T00:00:00Z",
}
METRIC_ORDER = ["commits", "merges", "paths", "touches", "text_churn",
                "binary_touches", "bugs_per_100_landings"]
METRIC_META = {
    "commits": ("提交数", "commits"),
    "merges": ("合并提交数", "commits"),
    "paths": ("触达路径数", "paths"),
    "touches": ("文件触达次数", "touches"),
    "text_churn": ("文本变更行数", "lines"),
    "binary_touches": ("二进制触达数", "files"),
    "bugs_per_100_landings": ("每百次落地的已核验 Bug 提交数", "per_100_landings"),
}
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


def fixture_snapshot_id(case: str) -> str:
    return str(uuid.uuid5(uuid.NAMESPACE_URL, f"pyrepoinsight:fixture:v3:{case}"))


def _artifact_id(case: str, kind: str, revision: int = 1) -> str:
    return str(uuid.uuid5(uuid.NAMESPACE_URL,
                          f"pyrepoinsight:fixture:v3:{case}:{kind}:{revision}"))


class FakeGateway:
    def __init__(self, root=None, cases=None):
        self.root = Path(root) if root else Path(settings.PYREPO_FIXTURE_DIR)
        self.cases = list(cases) if cases is not None else list(SNAPSHOT_ORDER)
        self.records: Dict[str, dict] = {}
        self._jobs: Dict[str, dict] = {}
        self._requests: Dict[str, str] = {}
        self._provisional: set[str] = set()
        for case in self.cases:
            self._load(case)

    # ------------------------------------------------------------------
    # 夹具装载
    # ------------------------------------------------------------------
    def _load(self, case: str) -> None:
        base = self.root / case
        if not (base / "snapshot.json").is_file():
            return
        meta = read_json(base / "snapshot.json")
        sid = fixture_snapshot_id(case)
        files_by_kind: Dict[str, Path] = {}
        artifacts: List[dict] = []
        sections_present = set()
        for section, specs in C.ARTIFACT_SPECS.items():
            section_dir = base / section
            if not section_dir.is_dir():
                continue
            if not all((section_dir / name).is_file() for name in specs):
                continue
            sections_present.add(section)
            for name, (kind, ctype, _schema) in specs.items():
                path = section_dir / name
                body = path.read_bytes()
                schema = ""
                if name.endswith(".json"):
                    schema = str(json.loads(body.decode("utf-8")).get("schema") or "")
                else:
                    schema = "csv"
                files_by_kind[kind] = path
                artifacts.append({
                    "artifact_id": _artifact_id(case, kind, 1),
                    "snapshot_id": sid, "section": section, "kind": kind,
                    "revision": 1, "filename": name, "content_type": ctype,
                    "bytes": len(body),
                    "sha256": hashlib.sha256(body).hexdigest(),
                    "schema": schema, "visibility": "PUBLIC",
                    "created_at": CREATED_AT.get(case, "2020-04-01T00:00:00Z"),
                })
        self.records[sid] = dict(
            id=sid, case=case, dir=base, meta=meta,
            sections=sections_present, artifacts=artifacts,
            files=files_by_kind)
        # 逆序插入使 dict 顺序稳定（按创建时间升序）
        self.records = dict(reversed(list(self.records.items())))

    def mark_provisional(self, snapshot_id) -> None:
        """把登记记录标记为暂存（测试/离线演示用），与 RealGateway 语义一致。"""
        try:
            sid = str(uuid.UUID(str(snapshot_id)))
        except (ValueError, TypeError, AttributeError):
            raise GatewayError("INVALID_UUID", "snapshot_id 不是合法 UUID",
                               field="snapshot_id")
        self._provisional.add(sid)

    def _record(self, snapshot_id) -> dict:
        try:
            sid = str(uuid.UUID(str(snapshot_id)))
        except (ValueError, TypeError, AttributeError):
            raise GatewayError("INVALID_UUID", "snapshot_id 不是合法 UUID",
                               field="snapshot_id")
        record = self.records.get(sid)
        if record is None or sid in self._provisional:
            raise GatewayError("NOT_FOUND", "快照不存在或暂存中不可用", field="snapshot_id")
        return record

    def _json(self, record: dict, kind: str) -> Optional[dict]:
        path = record["files"].get(kind)
        if path is None:
            return None
        return read_json(path)

    def _csv(self, record: dict, kind: str) -> List[dict]:
        path = record["files"].get(kind)
        if path is None:
            return []
        return read_csv(path)

    def _available(self, record: dict) -> List[str]:
        return [b for b in C.BLOCKS if b in record["sections"]]

    # ------------------------------------------------------------------
    # 契约方法
    # ------------------------------------------------------------------
    def _item(self, record: dict) -> dict:
        meta = record["meta"]
        versions = meta.get("versions") or {}
        qual = meta.get("qualification") or {}
        history = self._json(record, "history_summary")
        return {
            "snapshot_id": record["id"],
            "repo": meta["repository"],
            "window_start": meta["window_start"],
            "window_end": meta["window_end"],
            "source": meta.get("source", "FIXTURE"),
            "git_anchor_sha": meta.get("git_anchor_sha", ""),
            "collection_run": meta.get("collection_run"),
            "trace_run": meta.get("trace_run"),
            "change_run": meta.get("change_run"),
            "f03_rule_version": versions.get("f03"),
            "f04_rule_version": versions.get("f04"),
            "f05_rule_version": versions.get("f05"),
            "tier": qual.get("tier"),
            "main_statistics_allowed": bool(qual.get("main_statistics_allowed", False)),
            "history_version": 1 if history else None,
            "available_sections": self._available(record),
            "created_at": CREATED_AT.get(record["case"], "2020-04-01T00:00:00Z"),
        }

    def list_snapshots(self, repo=None, page=1, size=25) -> dict:
        p, s = C.validate_paging(page, size)
        items = [r for r in self.records.values() if r["id"] not in self._provisional]
        if repo not in (None, ""):
            try:
                slug = C.normalize_repo_slug(str(repo))
            except ValueError as exc:
                raise GatewayError("INVALID_PARAM", str(exc), field="repo")
            items = [r for r in items if r["meta"]["repository"] == slug]
        items.sort(key=lambda r: (CREATED_AT.get(r["case"], ""), r["id"]), reverse=True)
        total = len(items)
        offset = (p - 1) * s
        return {"items": [self._item(r) for r in items[offset:offset + s]],
                "total": total, "page": p, "size": s}

    def get_snapshot(self, snapshot_id) -> dict:
        record = self._record(snapshot_id)
        meta = record["meta"]
        versions = meta.get("versions") or {}
        qual = dict(meta.get("qualification") or {})
        qual["main_statistics_allowed"] = bool(qual.get("main_statistics_allowed", False))
        available = self._available(record)
        trace = self._json(record, "trace_summary")
        change = self._json(record, "change_summary")
        research = self._json(record, "research_summary")
        history = self._json(record, "history_summary")
        edges = self._csv(record, "trace_edges") if "trace" in available else []
        landings = self._csv(record, "trace_landings") if "trace" in available else []
        exclusions = self._csv(record, "trace_exclusions") if "trace" in available else []
        changesets = self._csv(record, "change_changesets") if "changes" in available else []
        files = self._csv(record, "change_files") if "changes" in available else []
        functions = self._csv(record, "change_functions") if "changes" in available else []
        pr_samples = self._csv(record, "research_pr_samples") if "research" in available else []
        file_metrics = self._csv(record, "research_file_metrics") if "research" in available else []
        function_pairs = self._csv(record, "research_function_pairs") if "research" in available else []
        issues = self._csv(record, "research_rq1_issues") if "research" in available else []

        has_trace = "trace" in available
        has_changes = "changes" in available
        has_research = "research" in available
        has_history = "history" in available
        counts = {
            "edges": len(edges) if has_trace else None,
            "grades": ({
                g: sum(1 for r in edges if (r.get("grade") or "").upper() == g)
                for g in ("A", "B", "C", "CONFLICT", "UNKNOWN")} if has_trace else None),
            "landings": len(landings) if has_trace else None,
            "landings_confirmed": (sum(1 for r in landings
                                       if r.get("scope_status") == "CONFIRMED")
                                   if has_trace else None),
            "exclusions": len(exclusions) if has_trace else None,
            "changesets": len(changesets) if has_changes else None,
            "files": len(files) if has_changes else None,
            "functions": len(functions) if has_changes else None,
            "production_files": ((change or {}).get("counts", {}).get("production_files")
                                 if has_changes else None),
            "production_churn": ((change or {}).get("counts", {}).get("production_churn")
                                 if has_changes else None),
            "pr_samples": len(pr_samples) if has_research else None,
            "file_metrics": len(file_metrics) if has_research else None,
            "function_pairs": len(function_pairs) if has_research else None,
            "issues": len(issues) if has_research else None,
            "main_pr_samples": (sum(1 for r in pr_samples
                                    if not (r.get("exclusion_reason") or "").strip())
                                if has_research else None),
            "history_commits": None, "history_months": None,
            "history_hotspots": None, "history_binary_touches": None,
        }
        history_meta = None
        if has_history and history:
            totals = history.get("totals") or {}
            counts["history_commits"] = totals.get("commits")
            counts["history_months"] = len(self._csv(record, "history_months"))
            counts["history_hotspots"] = len(self._csv(record, "history_hotspots"))
            counts["history_binary_touches"] = totals.get("binary_touches")
            history_meta = {
                "version": 1,
                "protocol_digest": history.get("protocol_digest"),
                "history_rule": history.get("history_rule"),
                "completeness": history.get("completeness") or {},
                "totals": totals,
                "metrics": history.get("metrics") or {},
            }
        warnings = []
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

        coverage = dict(meta.get("coverage") or {})
        coverage["history"] = history_meta
        meta_out = {
            "snapshot_id": record["id"],
            "repo": meta["repository"],
            "window_start": meta["window_start"],
            "window_end": meta["window_end"],
            "git_anchor_sha": meta.get("git_anchor_sha", ""),
            "collection_run": meta.get("collection_run"),
            "trace_run": meta.get("trace_run"),
            "change_run": meta.get("change_run"),
            "input_digest": (meta.get("f05_input_digest")
                             or meta.get("f04_input_digest") or ""),
            "f04_input_digest": meta.get("f04_input_digest", ""),
            "f05_input_digest": meta.get("f05_input_digest", ""),
            "snapshot_digest": (history.get("input_digest") if history else ""),
            "versions": versions,
            "f03_rule_version": versions.get("f03"),
            "f04_rule_version": versions.get("f04"),
            "f05_rule_version": versions.get("f05"),
            "stats_method_version": versions.get("stats_method"),
            "file_category_version": versions.get("file_category"),
            "source": meta.get("source", "FIXTURE"),
            "history_version": 1 if history_meta else None,
            "history_protocol_digest": (history_meta["protocol_digest"]
                                        if history_meta else None),
            "created_at": CREATED_AT.get(record["case"], "2020-04-01T00:00:00Z"),
            "published_at": CREATED_AT.get(record["case"], "2020-04-01T00:00:00Z"),
        }
        sections = {block: block in available for block in C.BLOCKS}
        cases_doc = self._json(record, "cases_summary") if "cases" in record["sections"] else None
        sections["cases"] = cases_doc is not None
        counts["cases"] = len((cases_doc or {}).get("cases") or []) if cases_doc else None
        return {"meta": meta_out, "coverage": coverage, "counts": counts,
                "qualification": qual, "sections": sections,
                "available_sections": available,
                "artifacts": list(record["artifacts"]), "warnings": warnings}

    # ---- F12 静态案例（与 RealGateway 同语义，docs/F12-F13-cases-contract.md） ----
    _CASE_ID_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,31}$")

    def _cases_document(self, snapshot_id):
        record = self._record(snapshot_id)
        doc = self._json(record, "cases_summary") if "cases" in record["sections"] else None
        if doc is None:
            raise GatewayError("SECTION_UNAVAILABLE",
                               "该快照未生成 F12 静态案例（cases 区块不可用）",
                               field="cases", extra={"block": "cases"})
        if doc.get("schema") != C.CASES_SCHEMA:
            raise GatewayError("ARTIFACT_CORRUPT",
                               f"cases.json schema 必须为 {C.CASES_SCHEMA}")
        return record, doc

    def list_cases(self, snapshot_id) -> dict:
        record, doc = self._cases_document(snapshot_id)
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
            "snapshot_id": record["id"],
            "repo": record["meta"].get("repository"),
            "origin": doc.get("origin") or record["meta"].get("source", "FIXTURE"),
            "rule_version": doc.get("rule_version") or C.CASE_RULE_VERSION,
            "items": items,
            "total": len(items),
        }

    def get_case(self, snapshot_id, case_id) -> dict:
        if not isinstance(case_id, str) or not self._CASE_ID_RE.match(case_id.strip()):
            raise GatewayError("INVALID_PARAM", "case_id 格式非法", field="case_id")
        cid = case_id.strip()
        record, doc = self._cases_document(snapshot_id)
        for case in doc.get("cases") or []:
            if str(case.get("case_id")) == cid:
                return {
                    "snapshot_id": record["id"],
                    "repo": record["meta"].get("repository"),
                    "origin": doc.get("origin") or record["meta"].get("source", "FIXTURE"),
                    "rule_version": doc.get("rule_version") or C.CASE_RULE_VERSION,
                    "case": case,
                }
        raise GatewayError("NOT_FOUND", f"案例不存在：{cid}", field="case_id")

    def get_rows(self, snapshot_id, section, filters=None, page=1, size=25,
                 sort=None) -> dict:
        record = self._record(snapshot_id)
        if section not in C.SECTIONS:
            raise GatewayError("INVALID_PARAM",
                               f"section 必须为 {', '.join(C.SECTIONS)} 之一",
                               field="section")
        block = C.SECTION_SOURCE[section]
        if block not in record["sections"]:
            raise GatewayError("SECTION_UNAVAILABLE",
                               f"该快照未生成 {block} 结果，无法查看 {section}",
                               field="section",
                               extra={"section": section, "block": block})
        kind_map = {
            "edges": "trace_edges", "landings": "trace_landings",
            "changesets": "change_changesets", "files": "change_files",
            "functions": "change_functions", "issues": "research_rq1_issues",
            "months": "history_months", "hotspots": "history_hotspots",
        }
        kind = kind_map[section]
        raw = self._csv(record, kind)
        data = row_service.process_rows(
            section, raw,
            landings_rows=(self._csv(record, "trace_landings")
                           if section == "edges" else None),
            exclusions_rows=(self._csv(record, "trace_exclusions")
                             if section == "edges" else None),
            filters=filters, page=page, size=size, sort=sort)
        data["revision"] = 1
        data["snapshot_id"] = record["id"]
        return data

    def get_report(self, snapshot_id) -> dict:
        record = self._record(snapshot_id)
        summary = self._json(record, "research_summary")
        if summary is None:
            raise GatewayError("REPORT_UNAVAILABLE",
                               "该快照未生成 F05 研究结果，无法查看统计报告",
                               field="report")
        return {
            "snapshot_id": record["id"],
            "repo": record["meta"]["repository"],
            "rq1": summary.get("rq1"), "rq2": summary.get("rq2"),
            "rq3": summary.get("rq3"), "quality": summary.get("quality"),
            "qualification": summary.get("qualification") or {},
            "exclusions": (summary.get("dataset") or {}).get("exclusions") or [],
            "research_ready": summary.get("research_ready") or {},
            "inference_ready": summary.get("inference_ready") or {},
            "record_counts": summary.get("record_counts") or {},
            "dataset": summary.get("dataset") or {},
            "input": summary.get("input") or {},
            "mode": summary.get("mode"),
            "rule_version": summary.get("rule_version"),
            "stats_method_version": summary.get("stats_method_version"),
            "main_statistics_allowed": bool(summary.get("main_statistics_allowed", False)),
            "notes": dict(_NOTES),
        }

    def compare_snapshots(self, ids) -> dict:
        if not isinstance(ids, (list, tuple)) or len(ids) < 2:
            raise GatewayError("INVALID_PARAM", "至少选择两个快照进行比较", field="ids")
        records = []
        for value in ids:
            records.append(self._record(value))
        prov = [r["id"] for r in records if r["id"] in self._provisional]
        if prov:
            raise GatewayError("NOT_FOUND", f"快照暂存中不可用：{', '.join(prov)}",
                               field="ids")
        if len({r["id"] for r in records}) != len(records):
            raise GatewayError("INVALID_PARAM", "参与比较的快照不得重复", field="ids")
        repos = [r["meta"]["repository"].lower() for r in records]
        if len(set(repos)) != len(repos):
            raise GatewayError("DUPLICATE_REPOSITORY",
                               "参与比较的仓库重复（仓库名忽略大小写）", field="ids")
        sources = {r["meta"].get("source", "FIXTURE") for r in records}
        if "FIXTURE" in sources and len(sources) > 1:
            raise GatewayError("MIXED_SOURCE", "正式来源与示例夹具不得混合比较", field="ids")
        if len(sources) > 1:
            raise GatewayError("MIXED_SOURCE", "参与比较的快照来源不一致", field="ids")
        histories = []
        for r in records:
            h = self._json(r, "history_summary")
            if h is None:
                raise GatewayError("HISTORY_MISSING",
                                   f"仓库 {r['meta']['repository']} 缺少 F06 历史结果",
                                   field="ids")
            comp = h.get("completeness") or {}
            if not (comp.get("commits_completed") and comp.get("diffs_completed")):
                raise GatewayError("HISTORY_INCOMPLETE",
                                   f"仓库 {r['meta']['repository']} 历史不完整，不能参与比较",
                                   field="ids")
            histories.append(h)
        windows = {(r["meta"]["window_start"], r["meta"]["window_end"]) for r in records}
        if len(windows) != 1:
            raise GatewayError("INCOMPATIBLE_WINDOW",
                               "参与比较的快照 UTC 窗口（精确到秒）不一致", field="ids")
        digests = {h.get("protocol_digest") for h in histories}
        if len(digests) != 1:
            raise GatewayError("INCOMPATIBLE_PROTOCOL",
                               "参与比较的快照历史协议/版本/规则不一致", field="ids")
        protocol = histories[0].get("protocol") or {}
        rows, warnings = [], []
        for r, h in zip(records, histories):
            totals = h.get("totals") or {}
            hist_metrics = h.get("metrics") or {}
            metrics = {}
            for name in METRIC_ORDER:
                label, unit = METRIC_META[name]
                if name == "bugs_per_100_landings":
                    block = hist_metrics.get(name) or {}
                    metrics[name] = {
                        "label": label, "unit": unit,
                        "value": block.get("value"), "available": bool(block.get("available")),
                        "reason": block.get("reason", "MISSING_METRIC"),
                        "n": block.get("denominator"),
                        "numerator": block.get("numerator"),
                        "denominator": block.get("denominator"),
                    }
                else:
                    metrics[name] = {
                        "label": label, "unit": unit,
                        "value": totals.get(name), "available": totals.get(name) is not None,
                        "reason": "OK" if totals.get(name) is not None else "MISSING_METRIC",
                        "n": None, "numerator": None, "denominator": None,
                    }
            rows.append({
                "snapshot_id": r["id"], "repo": r["meta"]["repository"],
                "source": r["meta"].get("source", "FIXTURE"),
                "window_start": r["meta"]["window_start"],
                "window_end": r["meta"]["window_end"],
                "anchor": r["meta"].get("git_anchor_sha", ""),
                "history_version": 1,
                "f05_rule_version": (r["meta"].get("versions") or {}).get("f05"),
                "sample_warning": "小样本夹具，仅用于描述性并排比较；不合并函数或 p 值。",
                "metrics": metrics,
            })
            if "FIXTURE" in r["meta"].get("source", "FIXTURE"):
                warnings.append("数据来源为自包含示例夹具（FIXTURE），非真实仓库运行")
        return {"protocol": protocol, "protocol_digest": histories[0].get("protocol_digest"),
                "snapshots": [r["id"] for r in records], "metric_order": METRIC_ORDER,
                "rows": rows, "reasons": [], "warnings": warnings}

    # ---- 任务（内存实现） ----
    def _job_payload(self, job: dict) -> dict:
        done, total = job["progress_done"], job["progress_total"]
        progress = None
        if total:
            progress = {"done": done, "total": total,
                        "percent": round(100.0 * done / total, 1)}
        return {
            "job_id": job["job_id"], "kind": job["kind"], "state": job["state"],
            "stage": job["stage"], "attempt": job["attempt"], "repo": job.get("repo", ""),
            "window_start": job.get("window_start"), "window_end": job.get("window_end"),
            "profile": job.get("profile", ""), "progress": progress,
            "retry_at": job.get("retry_at"),
            "error": ({"code": job["error_code"], "message": job["error"]}
                      if job.get("error_code") else None),
            "created_at": job["created_at"], "started_at": job.get("started_at"),
            "finished_at": job.get("finished_at"), "updated_at": job["created_at"],
            "snapshot_id": job.get("snapshot_id"), "result": job.get("result") or {},
            "steps": job.get("steps") or [],
        }

    def submit(self, spec, request_id) -> dict:
        if not isinstance(spec, dict):
            raise GatewayError("INVALID_PARAM", "spec 必须为对象", field="spec")
        request_id = str(request_id or "").strip()
        if not re.fullmatch(r"[A-Za-z0-9_-]{1,64}", request_id):
            raise GatewayError("INVALID_PARAM",
                               "request_id 必须为 1–64 位字母数字或 _ -", field="request_id")
        kind = str(spec.get("kind") or "ANALYZE").upper()
        if kind not in ("ANALYZE", "EXPORT", "HISTORY"):
            raise GatewayError("INVALID_PARAM", f"不支持的 kind：{kind}", field="kind")
        normalized = {"kind": kind}
        if kind == "ANALYZE":
            try:
                repo = C.normalize_repo_slug(str(spec.get("repo") or ""))
            except ValueError as exc:
                raise GatewayError("INVALID_PARAM", str(exc), field="repo")
            ws = C.parse_utc(spec.get("window_start"), field="window_start")
            we = C.parse_utc(spec.get("window_end"), field="window_end")
            if we <= ws:
                raise GatewayError("INVALID_PARAM", "结束时间必须晚于开始时间",
                                   field="window_end")
            if str(spec.get("profile") or "research") != "research":
                raise GatewayError("INVALID_PARAM", "profile 仅支持 research", field="profile")
            normalized.update(repo=repo, window_start=C.iso_utc(ws),
                              window_end=C.iso_utc(we), profile="research")
        else:
            sid = str(spec.get("snapshot_id") or "")
            self._record(sid)
            normalized["snapshot_id"] = sid
        digest = C.digest_obj(normalized)
        existing_id = self._requests.get(request_id)
        if existing_id:
            job = self._jobs[existing_id]
            if job["spec_digest"] != digest:
                raise GatewayError("CONFLICT", "同一 request_id 对应不同参数", field="request_id")
            return {"job_id": existing_id, "state": job["state"], "reused": True,
                    "stage": job["stage"], "kind": job["kind"]}
        job_id = str(uuid.uuid4())
        job = {"job_id": job_id, "kind": kind, "spec": normalized,
               "spec_digest": digest, "state": "QUEUED", "stage": "QUEUED",
               "attempt": 1, "progress_done": 0, "progress_total": 0,
               "repo": normalized.get("repo", ""),
               "window_start": normalized.get("window_start"),
               "window_end": normalized.get("window_end"),
               "profile": normalized.get("profile", ""),
               "created_at": "2020-04-05T00:00:00Z",
               "steps": [{"stage": "QUEUED", "attempt": 1, "state": "QUEUED",
                          "progress": None, "error_code": "", "error": "",
                          "started_at": None, "finished_at": None}]}
        self._jobs[job_id] = job
        self._requests[request_id] = job_id
        return {"job_id": job_id, "state": "QUEUED", "reused": False,
                "stage": "QUEUED", "kind": kind}

    def retry(self, job_id, request_id) -> dict:
        try:
            jid = str(uuid.UUID(str(job_id)))
        except (ValueError, TypeError, AttributeError):
            raise GatewayError("NOT_FOUND", "任务不存在", field="job_id")
        job = self._jobs.get(jid)
        if job is None:
            raise GatewayError("NOT_FOUND", "任务不存在", field="job_id")
        request_id = str(request_id or "").strip()
        if not re.fullmatch(r"[A-Za-z0-9_-]{1,64}", request_id):
            raise GatewayError("INVALID_PARAM",
                               "request_id 必须为 1–64 位字母数字或 _ -", field="request_id")
        if job["state"] not in ("FAILED", "INTERRUPTED", "PARTIAL"):
            raise GatewayError("CONFLICT",
                               f"任务状态 {job['state']} 不可重试（仅 FAILED/INTERRUPTED/PARTIAL）",
                               field="job_id")
        existing_id = self._requests.get(request_id)
        if existing_id and existing_id != jid:
            raise GatewayError("CONFLICT", "request_id 已被其他任务使用", field="request_id")
        job["attempt"] += 1
        job["state"] = "QUEUED"
        job["stage"] = "QUEUED"
        job["error_code"] = ""
        job["error"] = ""
        self._requests[request_id] = jid
        return {"job_id": jid, "state": "QUEUED", "reused": False,
                "stage": "QUEUED", "kind": job["kind"]}

    def get_job(self, job_id) -> dict:
        try:
            jid = str(uuid.UUID(str(job_id)))
        except (ValueError, TypeError, AttributeError):
            raise GatewayError("NOT_FOUND", "任务不存在", field="job_id")
        job = self._jobs.get(jid)
        if job is None:
            raise GatewayError("NOT_FOUND", "任务不存在", field="job_id")
        return self._job_payload(job)

    def list_jobs(self, page=1, size=25) -> dict:
        p, s = C.validate_paging(page, size)
        jobs = sorted(self._jobs.values(), key=lambda j: (j["created_at"], j["job_id"]),
                      reverse=True)
        total = len(jobs)
        offset = (p - 1) * s
        items = []
        for job in jobs[offset:offset + s]:
            payload = self._job_payload(job)
            items.append({k: payload[k] for k in (
                "job_id", "kind", "state", "stage", "attempt", "repo",
                "window_start", "window_end", "profile", "progress", "error",
                "created_at", "started_at", "finished_at", "snapshot_id")})
        return {"items": items, "total": total, "page": p, "size": s}

    # ---- 产物 ----
    def list_artifacts(self, snapshot_id) -> dict:
        record = self._record(snapshot_id)
        order = {"trace": 0, "changes": 1, "research": 2, "history": 3,
                 "comparison": 4, "bundle": 5, "report": 6}
        items = sorted(record["artifacts"],
                       key=lambda a: (order.get(a["section"], 9), a["revision"],
                                      a["kind"], a["filename"]))
        return {"snapshot_id": record["id"], "items": items, "total": len(items)}

    def open_artifact(self, snapshot_id, artifact_id) -> dict:
        record = self._record(snapshot_id)
        try:
            aid = str(uuid.UUID(str(artifact_id)))
        except (ValueError, TypeError, AttributeError):
            raise GatewayError("INVALID_UUID", "artifact_id 不是合法 UUID",
                               field="artifact_id")
        artifact = next((a for a in record["artifacts"]
                         if a["artifact_id"] == aid), None)
        if artifact is None:
            raise GatewayError("NOT_FOUND", "产物不存在或不属于该快照",
                               field="artifact_id")
        path = record["files"].get(artifact["kind"])
        if path is None or not Path(path).is_file():
            raise GatewayError("ARTIFACT_CORRUPT", "产物文件缺失", field="artifact_id")
        body = Path(path).read_bytes()
        if (len(body) != artifact["bytes"]
                or hashlib.sha256(body).hexdigest() != artifact["sha256"]):
            raise GatewayError("ARTIFACT_CORRUPT", "产物摘要不一致", field="artifact_id")
        return {"artifact": artifact, "path": str(path),
                "filename": artifact["filename"],
                "content_type": artifact["content_type"],
                "bytes": artifact["bytes"], "sha256": artifact["sha256"]}