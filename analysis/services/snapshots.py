"""F08.1 运行登记服务（C0 骨架）：把既有 F03/F04/F05 结果或脱敏夹具登记为冻结快照。

- `register_from_runs(...)`：校验 CollectionRun/TraceRun/ChangeAnalysisRun 绑定、
  仓库、锚点、F05 输入摘要与各阶段版本；对照 ORM 与原始 CSV 主键集合、计数；
  以只读方式复制到受控快照目录后再发布（不改写源目录）；
- `register_from_fixture(...)`：登记 tests/fixtures/v3/<case> 自包含夹具
  （source=FIXTURE，无 ORM 对应运行，内部一致性校验）；
- 相同输入（input_key）复用既有快照，不重复复制、不重复建行；
- 旧 F04/F05 规则版本默认标记 source=LEGACY（只允许历史展示）。

任何校验失败抛 SnapshotRegistrationError（code/message/field），不留下半发布状态。
"""
from __future__ import annotations

import shutil
import uuid
from pathlib import Path
from typing import Dict, List, Optional, Tuple

from django.conf import settings
from django.db import transaction

from analysis.models import (
    AnalysisSnapshot,
    Artifact,
    ChangeAnalysisRun,
    ChangeSet,
    CollectionRun,
    FileChange,
    FunctionChange,
    IssuePREdge,
    Landing,
    TraceRun,
)
from analysis.services import contracts as C
from analysis.services import storage
from analysis.services.readers import read_csv, read_json

SNAPSHOT_SECTIONS = ("trace", "changes", "research", "history", "cases")


class SnapshotRegistrationError(Exception):
    """登记校验失败：code/message/field。"""

    def __init__(self, code: str, message: str, *, field: Optional[str] = None):
        super().__init__(message)
        self.code = code
        self.message = message
        self.field = field


def _fail(code: str, message: str, field: Optional[str] = None):
    raise SnapshotRegistrationError(code, message, field=field)


def parse_uuid(value, *, field: str = "snapshot_id") -> uuid.UUID:
    if isinstance(value, uuid.UUID):
        return value
    try:
        return uuid.UUID(str(value))
    except (ValueError, TypeError, AttributeError):
        raise C.GatewayError("INVALID_UUID", f"{field} 不是合法 UUID", field=field)


def available_sections(snapshot_id, *, kinds: Optional[dict] = None) -> List[str]:
    """按 trace/changes/research/history 顺序返回已发布基础区块。"""
    if kinds is None:
        kinds = set(Artifact.objects.filter(snapshot_id=snapshot_id)
                    .values_list("kind", flat=True))
    return [block for block in C.BLOCKS if C.BLOCK_PRIMARY_KIND[block] in kinds]


# ----------------------------------------------------------------------
# 通用：计划（待复制文件）与发布
# ----------------------------------------------------------------------
def _plan_section_files(section_dir: Path, section: str,
                        *, optional: bool = False) -> List[dict]:
    """按 ARTIFACT_SPECS 读取某区块目录的全部规范文件；返回文件计划列表。"""
    specs = C.ARTIFACT_SPECS[section]
    if not section_dir.is_dir():
        if optional:
            return []
        _fail("MISSING_ARTIFACT", f"缺少 {section} 产物目录：{section_dir.name}",
              field=section)
    plan = []
    missing = [name for name in specs if not (section_dir / name).is_file()]
    if missing:
        _fail("MISSING_ARTIFACT",
              f"{section} 目录缺少文件：{', '.join(sorted(missing))}", field=section)
    for name, (kind, ctype, schema) in specs.items():
        src = section_dir / name
        schema_value = schema or ""
        if name.endswith(".json"):
            try:
                body = read_json(src)
            except (OSError, ValueError) as exc:
                _fail("INVALID_ARTIFACT", f"{section}/{name} 不是合法 JSON：{exc}",
                      field=section)
            schema_value = str(body.get("schema") or "")
            if not schema_value:
                _fail("INVALID_ARTIFACT", f"{section}/{name} 缺少 schema 字段",
                      field=section)
        plan.append(dict(
            section=section, name=name, kind=kind, content_type=ctype,
            schema=schema_value, src=src, bytes=src.stat().st_size,
            sha256=C.sha256_file(src)))
    return plan


def _content_digest(plans: List[dict]) -> str:
    rows = sorted(
        (dict(section=p["section"], filename=p["name"], sha256=p["sha256"],
              bytes=p["bytes"]) for p in plans),
        key=lambda r: (r["section"], r["filename"]))
    return C.digest_obj(rows)


def _commit_snapshot(meta: dict, plans: List[dict]) -> Tuple[AnalysisSnapshot, bool]:
    """按计划发布快照；相同 input_key 复用既有记录（reused=True）。"""
    content_digest = _content_digest(plans)
    input_material = dict(
        source=meta["source"], repository=meta["repository"],
        window_start=C.iso_utc(meta["window_start"]),
        window_end=C.iso_utc(meta["window_end"]),
        git_anchor_sha=meta.get("git_anchor_sha", ""),
        collection_run_id=meta.get("collection_run_id"),
        trace_run_id=meta.get("trace_run_id"),
        change_run_id=meta.get("change_run_id"),
        f04_input_digest=meta.get("f04_input_digest", ""),
        f05_input_digest=meta.get("f05_input_digest", ""),
        versions=meta.get("versions", {}),
        content_digest=content_digest,
    )
    input_key = C.digest_obj(input_material)
    existing = AnalysisSnapshot.objects.filter(input_key=input_key).first()
    if existing is not None:
        return existing, True

    manifest_items = [dict(path=f"{p['section']}/v1/{p['name']}", bytes=p["bytes"],
                           sha256=p["sha256"], kind=p["kind"]) for p in plans]
    manifest_sha = storage.compute_manifest_digest(manifest_items)

    snapshot_id = uuid.uuid4()
    snapshot = AnalysisSnapshot(
        id=snapshot_id, source=meta["source"], repository=meta["repository"],
        window_start=meta["window_start"], window_end=meta["window_end"],
        git_anchor_sha=meta.get("git_anchor_sha", ""),
        git_path=meta.get("git_path", ""),
        collection_run_id=meta.get("collection_run_id"),
        trace_run_id=meta.get("trace_run_id"),
        change_run_id=meta.get("change_run_id"),
        f04_input_digest=meta.get("f04_input_digest", ""),
        f05_input_digest=meta.get("f05_input_digest", ""),
        versions=meta.get("versions", {}),
        qualification=meta.get("qualification", {}),
        coverage=meta.get("coverage", {}),
        manifest_sha256=manifest_sha, input_key=input_key,
    )
    try:
        snapshot.save()
    except Exception as exc:  # 包括校验错误与唯一约束冲突（并发）
        if AnalysisSnapshot.objects.filter(input_key=input_key).exists():
            return AnalysisSnapshot.objects.get(input_key=input_key), True
        raise SnapshotRegistrationError("REGISTER_FAILED", f"快照创建失败：{exc}")

    published_sections = []
    try:
        by_section: Dict[str, List[dict]] = {}
        for item in plans:
            by_section.setdefault(item["section"], []).append(item)
        for section in SNAPSHOT_SECTIONS:
            items = by_section.get(section)
            if not items:
                continue
            staging = storage.new_staging_dir(snapshot.id)
            try:
                specs = []
                for item in items:
                    shutil.copyfile(item["src"], staging / item["name"])
                    specs.append(dict(name=item["name"], kind=item["kind"],
                                      schema=item["schema"],
                                      content_type=item["content_type"]))
                storage.publish_section(snapshot.id, section, 1, staging, specs)
                published_sections.append(section)
            finally:
                storage.discard_staging(staging)
        # 核对已发布清单与登记摘要一致
        rows = list(Artifact.objects.filter(snapshot_id=snapshot.id).values(
            "path", "bytes", "sha256", "kind"))
        if storage.compute_manifest_digest(rows) != snapshot.manifest_sha256:
            raise SnapshotRegistrationError("MANIFEST_MISMATCH", "快照清单摘要不一致")
    except Exception:
        _rollback_snapshot(snapshot.id)
        raise
    finally:
        storage.cleanup_empty_staging_root()
    return snapshot, False


def _rollback_snapshot(snapshot_id) -> None:
    """发布失败时清理半成品（仅内部调用；绕过不可删除保护）。"""
    try:
        Artifact.objects.filter(snapshot_id=snapshot_id).delete()
        AnalysisSnapshot.objects.filter(pk=snapshot_id).delete()
    except Exception:
        pass
    try:
        target = storage.snapshot_dir(snapshot_id)
        if target.exists():
            shutil.rmtree(target, ignore_errors=True)
    except Exception:
        pass


# ----------------------------------------------------------------------
# 解析辅助
# ----------------------------------------------------------------------
def _hex64(value) -> bool:
    import re
    return bool(re.fullmatch(r"[a-f0-9]{64}", str(value or "")))


def _hex_sha(value) -> bool:
    import re
    return bool(re.fullmatch(r"[a-f0-9]{40}", str(value or "").lower()))


def _diff(first, second) -> List[str]:
    a, b = set(first), set(second)
    return sorted(map(str, a ^ b))[:8]


def _csv_ints(rows: List[dict], key: str) -> List[int]:
    out = []
    for row in rows:
        value = C.parse_int(row.get(key))
        if value is not None:
            out.append(value)
    return out


def _check_ids(rows: List[dict], key: str, orm_ids, label: str) -> None:
    csv_ids = set(_csv_ints(rows, key))
    orm_ids = set(int(i) for i in orm_ids)
    if csv_ids != orm_ids:
        _fail("ORM_CSV_MISMATCH",
              f"{label} 主键集合与 ORM 不一致（差异 {','.join(_diff(orm_ids, csv_ids))}）",
              field=label)


def _read_fixture_meta(path: Path) -> dict:
    try:
        meta = read_json(path)
    except FileNotFoundError:
        _fail("MISSING_FIXTURE_META", "夹具缺少 snapshot.json", field="fixture")
    except ValueError as exc:
        _fail("INVALID_FIXTURE_META", f"snapshot.json 非法：{exc}", field="fixture")
    if meta.get("schema") != C.FIXTURE_SCHEMA:
        _fail("INVALID_FIXTURE_META", f"夹具 schema 必须为 {C.FIXTURE_SCHEMA}",
              field="fixture")
    for key in ("repository", "window_start", "window_end"):
        if not meta.get(key):
            _fail("INVALID_FIXTURE_META", f"夹具 snapshot.json 缺少 {key}",
                  field=key)
    try:
        slug = C.normalize_repo_slug(meta["repository"])
    except ValueError as exc:
        _fail("INVALID_FIXTURE_META", str(exc), field="repository")
    if slug != meta["repository"]:
        _fail("INVALID_FIXTURE_META", "夹具仓库必须是规范小写 slug",
              field="repository")
    return meta


# ----------------------------------------------------------------------
# 夹具登记
# ----------------------------------------------------------------------
def fixture_dir(name_or_path: str) -> Path:
    candidate = Path(name_or_path)
    if candidate.is_absolute() or candidate.exists():
        return candidate
    return Path(settings.PYREPO_FIXTURE_DIR) / name_or_path


def register_from_fixture(name_or_path: str,
                          source: Optional[str] = None) -> Tuple[AnalysisSnapshot, bool]:
    """登记自包含夹具（trace/changes/research/history 可任意缺失，但存在的需自洽）。"""
    base = fixture_dir(name_or_path)
    if not base.is_dir():
        _fail("FIXTURE_NOT_FOUND", f"夹具目录不存在：{base.name}", field="fixture")
    meta = _read_fixture_meta(base / "snapshot.json")
    src = (source or meta.get("source") or "FIXTURE").upper()
    if src != "FIXTURE":
        _fail("INVALID_FIXTURE_META", "夹具来源必须为 FIXTURE", field="source")
    window_start = C.parse_utc(meta["window_start"], field="window_start")
    window_end = C.parse_utc(meta["window_end"], field="window_end")
    if window_end <= window_start:
        _fail("INVALID_WINDOW", "窗口结束必须晚于开始", field="window_end")

    plans: List[dict] = []
    trace_plan = _plan_section_files(base / "trace", "trace", optional=True)
    changes_plan = _plan_section_files(base / "changes", "changes", optional=True)
    research_plan = _plan_section_files(base / "research", "research", optional=True)
    history_plan = _plan_section_files(base / "history", "history", optional=True)
    cases_plan = _plan_section_files(base / "cases", "cases", optional=True)
    plans = trace_plan + changes_plan + research_plan + history_plan + cases_plan
    if not plans:
        _fail("EMPTY_FIXTURE", "夹具不含任何区块产物", field="fixture")

    expected = dict(
        collection_run=meta.get("collection_run"),
        trace_run=meta.get("trace_run"),
        change_run=meta.get("change_run"),
        repository=meta["repository"],
        git_anchor_sha=meta.get("git_anchor_sha", ""),
    )
    trace_summary = change_summary = research_summary = None
    if trace_plan:
        trace_summary = read_json(base / "trace" / "summary.json")
        _validate_trace_summary(trace_summary, expected, fixture_mode=True)
        _validate_fixture_trace_consistency(base / "trace", trace_summary)
    if changes_plan:
        if trace_summary is None:
            _fail("INVALID_FIXTURE", "存在 changes 区块但缺少 trace 区块", field="changes")
        change_summary = read_json(base / "changes" / "summary.json")
        _validate_change_summary(change_summary, trace_summary, expected,
                                 fixture_mode=True)
        _validate_fixture_change_consistency(base / "changes", change_summary)
    if research_plan:
        if change_summary is None:
            _fail("INVALID_FIXTURE", "存在 research 区块但缺少 changes 区块", field="research")
        research_summary = read_json(base / "research" / "summary.json")
        _validate_research_summary(research_summary, trace_summary, change_summary,
                                   fixture_mode=True)
        _validate_fixture_research_consistency(base / "research", research_summary)
    if history_plan:
        history_json = read_json(base / "history" / "history.json")
        if history_json.get("schema") != C.HISTORY_SCHEMA:
            _fail("INVALID_HISTORY", f"history.json schema 必须为 {C.HISTORY_SCHEMA}",
                  field="history")
        if history_json.get("repo") != meta["repository"]:
            _fail("INVALID_HISTORY", "history.json repo 与快照不一致", field="history")
        if (history_json.get("anchor") or "").lower() != expected["git_anchor_sha"].lower():
            _fail("INVALID_HISTORY", "history.json anchor 与快照不一致", field="history")
        hw = history_json.get("window") or {}
        if (hw.get("start"), hw.get("end")) != (
                C.iso_utc(window_start), C.iso_utc(window_end)):
            _fail("INVALID_HISTORY", "history.json window 与快照不一致", field="history")
    if cases_plan:
        _validate_fixture_cases_consistency(base / "cases", expected)

    versions = dict(meta.get("versions") or {})
    if trace_summary:
        versions.setdefault("f03", trace_summary.get("rule_version"))
    if change_summary:
        versions.setdefault("f04", change_summary.get("rule_version"))
    if research_summary:
        versions.setdefault("f05", research_summary.get("rule_version"))
        versions.setdefault("stats_method", research_summary.get("stats_method_version"))

    qualification = dict(meta.get("qualification") or {})
    if research_summary:
        qualification = _qualification_from_summary(research_summary)

    coverage = dict(meta.get("coverage") or {})
    if trace_summary:
        coverage.setdefault("trace_counts", trace_summary.get("counts") or {})
        coverage.setdefault("gaps", _gap_counts(trace_summary.get("gaps") or {}))

    meta_out = dict(
        source="FIXTURE", repository=meta["repository"],
        window_start=window_start, window_end=window_end,
        git_anchor_sha=expected["git_anchor_sha"], git_path="",
        collection_run_id=expected["collection_run"],
        trace_run_id=expected["trace_run"], change_run_id=expected["change_run"],
        f04_input_digest=(change_summary or {}).get("input_digest", ""),
        f05_input_digest=((research_summary or {}).get("input") or {}).get(
            "input_digest", ""),
        versions=versions, qualification=qualification, coverage=coverage,
    )
    return _commit_snapshot(meta_out, plans)


def _validate_fixture_trace_consistency(trace_dir: Path, summary: dict) -> None:
    edges = read_csv(trace_dir / "edges.csv")
    landings = read_csv(trace_dir / "landings.csv")
    read_csv(trace_dir / "exclusions.csv")
    counts = summary.get("counts") or {}
    if counts.get("edges") != len(edges):
        _fail("FIXTURE_INCONSISTENT",
              f"trace summary counts.edges={counts.get('edges')} 与 edges.csv 行数 {len(edges)} 不一致",
              field="trace")
    if counts.get("landings") != len(landings):
        _fail("FIXTURE_INCONSISTENT",
              f"trace summary counts.landings 与 landings.csv 行数 {len(landings)} 不一致",
              field="trace")
    grade_key = {"A": "grade_a", "B": "grade_b", "C": "grade_c",
                 "CONFLICT": "grade_conflict", "UNKNOWN": "grade_unknown"}
    for grade, key in grade_key.items():
        actual = sum(1 for r in edges if r.get("grade") == grade)
        if key in counts and counts[key] != actual:
            _fail("FIXTURE_INCONSISTENT",
                  f"trace summary counts.{key}={counts[key]} 与 edges.csv 实际 {actual} 不一致",
                  field="trace")


def _validate_fixture_change_consistency(change_dir: Path, summary: dict) -> None:
    changesets = read_csv(change_dir / "changesets.csv")
    files = read_csv(change_dir / "files.csv")
    functions = read_csv(change_dir / "functions.csv")
    counts = summary.get("counts") or {}
    if counts.get("changesets") != len(changesets):
        _fail("FIXTURE_INCONSISTENT",
              f"changes summary counts.changesets 与 changesets.csv 行数 {len(changesets)} 不一致",
              field="changes")
    if counts.get("total_files") not in (None, len(files)):
        _fail("FIXTURE_INCONSISTENT",
              f"changes summary counts.total_files 与 files.csv 行数 {len(files)} 不一致",
              field="changes")
    if counts.get("functions") not in (None, len(functions)):
        _fail("FIXTURE_INCONSISTENT",
              f"changes summary counts.functions 与 functions.csv 行数 {len(functions)} 不一致",
              field="changes")


def _validate_fixture_research_consistency(research_dir: Path, summary: dict) -> None:
    record_counts = summary.get("record_counts") or {}
    expected = {
        "pr_samples.csv": record_counts.get("pr_records"),
        "file_metrics.csv": record_counts.get("file_records"),
        "function_pairs.csv": record_counts.get("function_records"),
        "rq1_issues.csv": record_counts.get("issue_records"),
    }
    for filename, count in expected.items():
        if count is None:
            continue
        actual = len(read_csv(research_dir / filename))
        if actual != count:
            _fail("FIXTURE_INCONSISTENT",
                  f"research {filename} 行数 {actual} 与 record_counts {count} 不一致",
                  field="research")
    if not read_csv(research_dir / "group_summary.csv"):
        _fail("FIXTURE_INCONSISTENT", "group_summary.csv 不得为空", field="research")


def _validate_fixture_cases_consistency(cases_dir: Path, expected: dict) -> None:
    """F12 案例区块夹具校验：schema、仓库、锚点、case_id 唯一与最小字段（docs/F12-F13-cases-contract.md）。"""
    try:
        doc = read_json(cases_dir / "cases.json")
    except (OSError, ValueError) as exc:
        _fail("INVALID_ARTIFACT", f"cases/cases.json 不是合法 JSON：{exc}", field="cases")
    if doc.get("schema") != C.CASES_SCHEMA:
        _fail("INVALID_CASES",
              f"cases.json schema 必须为 {C.CASES_SCHEMA}", field="cases")
    if doc.get("repo") != expected.get("repository"):
        _fail("REPOSITORY_MISMATCH", "cases.json repo 与快照仓库不一致", field="cases")
    anchor = (expected.get("git_anchor_sha") or "").lower()
    got_anchor = str(doc.get("anchor_sha") or "").lower()
    if anchor and got_anchor != anchor:
        _fail("ANCHOR_MISMATCH", "cases.json anchor_sha 与快照锚点不一致", field="cases")
    cases = doc.get("cases")
    if not isinstance(cases, list) or not cases:
        _fail("INVALID_CASES", "cases.json 必须包含非空 cases 列表", field="cases")
    seen = set()
    for item in cases:
        if not isinstance(item, dict):
            _fail("INVALID_CASES", "cases 条目必须为对象", field="cases")
        cid = item.get("case_id")
        if not isinstance(cid, str) or not cid.strip():
            _fail("INVALID_CASES", "案例缺少 case_id", field="cases")
        if cid in seen:
            _fail("INVALID_CASES", f"case_id 重复：{cid}", field="cases")
        seen.add(cid)
        if not isinstance(item.get("files"), list) or not isinstance(
                item.get("summary"), dict):
            _fail("INVALID_CASES", f"案例 {cid} 缺少 files/summary", field="cases")


# ----------------------------------------------------------------------
# 真实运行登记
# ----------------------------------------------------------------------
def _qualification_from_summary(summary: dict) -> dict:
    qual = summary.get("qualification") or {}
    return {
        "tier": qual.get("tier"),
        "main_statistics_allowed": bool(
            qual.get("main_statistics_allowed",
                     summary.get("main_statistics_allowed", False))),
        "mode": summary.get("mode"),
        "legacy_replay": bool(qual.get("legacy_replay", False)),
        "tiers": qual.get("tiers") or {},
        "gates": qual.get("gates") or {},
        "audit": qual.get("audit") or {},
        "rule_versions": qual.get("rule_versions") or {},
    }


def _gap_counts(gaps: dict) -> dict:
    return {k: (len(v) if isinstance(v, (list, dict)) else v) for k, v in gaps.items()}


def _validate_trace_summary(summary: dict, expected: dict, *, fixture_mode: bool) -> None:
    if not str(summary.get("schema") or "").startswith("F03-summary-"):
        _fail("INVALID_TRACE_SUMMARY", "F03 summary schema 不符合 F03-summary-*",
              field="trace")
    if summary.get("trace_run") != expected.get("trace_run"):
        _fail("TRACE_RUN_MISMATCH",
              f"F03 summary trace_run={summary.get('trace_run')} 与快照 trace_run={expected.get('trace_run')} 不一致",
              field="trace")
    if summary.get("collection_run") != expected.get("collection_run"):
        _fail("COLLECTION_RUN_MISMATCH",
              f"F03 summary collection_run={summary.get('collection_run')} 与快照 collection_run={expected.get('collection_run')} 不一致",
              field="trace")
    if summary.get("repository") != expected.get("repository"):
        _fail("REPOSITORY_MISMATCH", "F03 summary repository 与快照仓库不一致",
              field="repository")
    anchor = (expected.get("git_anchor_sha") or "").lower()
    got = (summary.get("git_anchor_sha") or "").lower()
    if anchor and got != anchor:
        _fail("ANCHOR_MISMATCH", "F03 summary git_anchor_sha 与快照锚点不一致",
              field="git_anchor_sha")
    if summary.get("mode") not in ("RESEARCH", "DIAGNOSTIC"):
        _fail("INVALID_TRACE_SUMMARY", "F03 summary mode 非法", field="trace")


def _validate_change_summary(summary: dict, trace_summary: dict, expected: dict,
                             *, fixture_mode: bool) -> None:
    if not str(summary.get("schema") or "").startswith("F04-summary-"):
        _fail("INVALID_CHANGE_SUMMARY", "F04 summary schema 不符合 F04-summary-*",
              field="changes")
    if summary.get("change_run") not in (None, expected.get("change_run")):
        _fail("CHANGE_RUN_MISMATCH",
              f"F04 summary change_run={summary.get('change_run')} 与所选 "
              f"change_run={expected.get('change_run')} 不一致", field="changes")
    if summary.get("trace_run") != expected.get("trace_run"):
        _fail("TRACE_RUN_MISMATCH", "F04 summary trace_run 与快照不一致", field="changes")
    if summary.get("collection_run") != expected.get("collection_run"):
        _fail("COLLECTION_RUN_MISMATCH", "F04 summary collection_run 与快照不一致",
              field="changes")
    if summary.get("repository") != expected.get("repository"):
        _fail("REPOSITORY_MISMATCH", "F04 summary repository 与快照仓库不一致",
              field="repository")
    if summary.get("f03_rule_version") != trace_summary.get("rule_version"):
        _fail("VERSION_MISMATCH", "F04 summary f03_rule_version 与 F03 不一致",
              field="changes")
    if summary.get("git_anchor_sha") != trace_summary.get("git_anchor_sha"):
        _fail("ANCHOR_MISMATCH", "F04 与 F03 锚点不一致", field="git_anchor_sha")
    if summary.get("state") not in (None, "SUCCESS"):
        _fail("CHANGE_RUN_NOT_SUCCESS", "F04 summary state 非 SUCCESS", field="changes")


def _validate_research_summary(summary: dict, trace_summary: dict,
                               change_summary: dict, *, fixture_mode: bool) -> None:
    if not str(summary.get("schema") or "").startswith("F05-summary-"):
        _fail("INVALID_RESEARCH_SUMMARY", "F05 summary schema 不符合 F05-summary-*",
              field="research")
    inp = summary.get("input") or {}
    if inp.get("trace_run") != trace_summary.get("trace_run"):
        _fail("TRACE_RUN_MISMATCH", "F05 input.trace_run 与 F03 不一致", field="research")
    if inp.get("collection_run") != trace_summary.get("collection_run"):
        _fail("COLLECTION_RUN_MISMATCH", "F05 input.collection_run 与 F03 不一致",
              field="research")
    if inp.get("repository") != trace_summary.get("repository"):
        _fail("REPOSITORY_MISMATCH", "F05 input.repository 与快照仓库不一致",
              field="repository")
    if inp.get("f04_input_digest") != change_summary.get("input_digest"):
        _fail("INPUT_DIGEST_MISMATCH", "F05 input.f04_input_digest 与 F04 input_digest 不一致",
              field="research")
    if inp.get("f04_rule_version") != change_summary.get("rule_version"):
        _fail("VERSION_MISMATCH", "F05 input.f04_rule_version 与 F04 不一致",
              field="research")
    if inp.get("f03_rule_version") != trace_summary.get("rule_version"):
        _fail("VERSION_MISMATCH", "F05 input.f03_rule_version 与 F03 不一致",
              field="research")
    if inp.get("git_anchor_sha") != trace_summary.get("git_anchor_sha"):
        _fail("ANCHOR_MISMATCH", "F05 input.git_anchor_sha 与 F03 不一致",
              field="git_anchor_sha")
    if not _hex64(summary.get("dataset", {}).get("digest", "")):
        _fail("INVALID_RESEARCH_SUMMARY", "F05 summary dataset.digest 非法",
              field="research")


def register_from_runs(collection_run_id: int, trace_run_id: int, change_run_id: int,
                       trace_dir, change_dir, report_dir,
                       *, source: Optional[str] = None
                       ) -> Tuple[AnalysisSnapshot, bool]:
    """校验并登记既有 F03/F04/F05 产物的受控副本（默认不联网）。"""
    from core.change_input import RULE_VERSION as F04_RULE_VERSION
    from core.research_input import RULE_VERSION as F05_RULE_VERSION

    try:
        collection = CollectionRun.objects.select_related("repository").get(
            pk=collection_run_id)
    except CollectionRun.DoesNotExist:
        _fail("NOT_FOUND", f"CollectionRun {collection_run_id} 不存在",
              field="collection_run")
    try:
        trace = TraceRun.objects.select_related("collection_run__repository").get(
            pk=trace_run_id)
    except TraceRun.DoesNotExist:
        _fail("NOT_FOUND", f"TraceRun {trace_run_id} 不存在", field="trace_run")
    try:
        change = ChangeAnalysisRun.objects.select_related(
            "trace_run__collection_run__repository").get(pk=change_run_id)
    except ChangeAnalysisRun.DoesNotExist:
        _fail("NOT_FOUND", f"ChangeAnalysisRun {change_run_id} 不存在",
              field="change_run")

    if change.trace_run_id != trace.id:
        _fail("RUN_BINDING_MISMATCH",
              f"ChangeAnalysisRun {change.id} 绑定 TraceRun {change.trace_run_id}，"
              f"不是所选 TraceRun {trace.id}", field="change_run")
    if trace.collection_run_id != collection.id:
        _fail("RUN_BINDING_MISMATCH",
              f"TraceRun {trace.id} 绑定 CollectionRun {trace.collection_run_id}，"
              f"不是所选 CollectionRun {collection.id}", field="trace_run")
    if collection.state != "SUCCESS":
        _fail("RUN_NOT_SUCCESS", f"CollectionRun {collection.id} 状态 {collection.state}，"
                                 "仅 SUCCESS 可登记", field="collection_run")
    if trace.state != "SUCCESS":
        _fail("RUN_NOT_SUCCESS", f"TraceRun {trace.id} 状态 {trace.state}，仅 SUCCESS 可登记",
              field="trace_run")
    if change.state != "SUCCESS":
        _fail("RUN_NOT_SUCCESS", f"ChangeAnalysisRun {change.id} 状态 {change.state}，"
                                 "仅 SUCCESS 可登记", field="change_run")

    slug = collection.repository.slug
    if trace.collection_run.repository.slug != slug or \
            change.trace_run.collection_run.repository.slug != slug:
        _fail("REPOSITORY_MISMATCH", "三个运行绑定的仓库不一致", field="repository")
    try:
        canonical_slug = C.normalize_repo_slug(slug)
    except ValueError as exc:
        _fail("REPOSITORY_MISMATCH", str(exc), field="repository")
    if canonical_slug != slug:
        _fail("REPOSITORY_MISMATCH", "运行仓库 slug 不是规范小写形式", field="repository")

    if collection.window_start is None or collection.window_end is None:
        _fail("WINDOW_MISSING", "CollectionRun 缺少 UTC 窗口", field="window")
    if collection.window_end <= collection.window_start:
        _fail("INVALID_WINDOW", "窗口结束必须晚于开始", field="window")

    anchor = (trace.git_anchor or "").rpartition("@")[2].strip().lower()
    if not anchor:
        _fail("ANCHOR_MISSING", "TraceRun 缺少 git_anchor（PATH@SHA）", field="git_anchor_sha")
    if not _hex_sha(anchor):
        _fail("ANCHOR_INVALID", "git_anchor SHA 非法", field="git_anchor_sha")
    git_path = (trace.git_anchor or "").rpartition("@")[0]

    trace_dir, change_dir, report_dir = Path(trace_dir), Path(change_dir), Path(report_dir)
    plans = (_plan_section_files(trace_dir, "trace")
             + _plan_section_files(change_dir, "changes")
             + _plan_section_files(report_dir, "research"))

    trace_summary = read_json(trace_dir / "summary.json")
    change_summary = read_json(change_dir / "summary.json")
    research_summary = read_json(report_dir / "summary.json")
    expected = dict(collection_run=collection.id, trace_run=trace.id,
                    change_run=change.id, repository=slug, git_anchor_sha=anchor)

    _validate_trace_summary(trace_summary, expected, fixture_mode=False)
    if trace_summary.get("rule_version") != trace.rule_version:
        _fail("VERSION_MISMATCH", "F03 summary rule_version 与 ORM TraceRun 不一致",
              field="trace")
    if trace_summary.get("mode") != trace.mode:
        _fail("VERSION_MISMATCH", "F03 summary mode 与 ORM TraceRun 不一致", field="trace")
    _validate_change_summary(change_summary, trace_summary, expected, fixture_mode=False)
    if change_summary.get("rule_version") != change.rule_version:
        _fail("VERSION_MISMATCH", "F04 summary rule_version 与 ORM ChangeAnalysisRun 不一致",
              field="changes")
    if change_summary.get("input_digest") != change.input_digest:
        _fail("INPUT_DIGEST_MISMATCH", "F04 summary input_digest 与 ORM 不一致",
              field="changes")
    _validate_research_summary(research_summary, trace_summary, change_summary,
                               fixture_mode=False)
    inp = research_summary.get("input") or {}
    if inp.get("change_run") != change.id:
        _fail("CHANGE_RUN_MISMATCH",
              f"F05 input.change_run={inp.get('change_run')} 与所选 change_run={change.id} 不一致",
              field="research")

    # ---- ORM 与原始 CSV 对账（F03） ----
    edges_rows = read_csv(trace_dir / "edges.csv")
    landing_rows = read_csv(trace_dir / "landings.csv")
    exclusion_rows = read_csv(trace_dir / "exclusions.csv")
    tcounts = trace_summary.get("counts") or {}
    orm_edges = IssuePREdge.objects.filter(run=trace)
    if tcounts.get("edges") != edges_rows.__len__() or \
            orm_edges.count() != len(edges_rows):
        _fail("ORM_CSV_MISMATCH",
              f"F03 edges 数量不一致：ORM {orm_edges.count()} / CSV {len(edges_rows)} / "
              f"summary {tcounts.get('edges')}", field="trace")
    # 边以 (issue, pr) 二元组核对主键集合（IssuePREdge 唯一键）
    orm_pairs = set(orm_edges.values_list("issue_snapshot__number", "pr_snapshot__number"))
    csv_pairs = set()
    for row in edges_rows:
        issue = C.parse_int(row.get("issue"))
        pr = C.parse_int(row.get("pr"))
        if issue is None or pr is None:
            _fail("ORM_CSV_MISMATCH", "edges.csv 存在非法 issue/pr", field="trace")
        csv_pairs.add((issue, pr))
    if csv_pairs != orm_pairs:
        _fail("ORM_CSV_MISMATCH", "F03 边主键集合与 ORM 不一致", field="trace")
    for grade, key in (("A", "grade_a"), ("B", "grade_b"), ("C", "grade_c"),
                       ("CONFLICT", "grade_conflict"), ("UNKNOWN", "grade_unknown")):
        csv_n = sum(1 for r in edges_rows if r.get("grade") == grade)
        orm_n = orm_edges.filter(grade=grade).count()
        if csv_n != orm_n or (key in tcounts and tcounts[key] != csv_n):
            _fail("ORM_CSV_MISMATCH",
                  f"F03 等级 {grade} 数量不一致：ORM {orm_n} / CSV {csv_n} / "
                  f"summary {tcounts.get(key)}", field="trace")

    orm_landings = Landing.objects.filter(run=trace)
    if len(landing_rows) != orm_landings.count() or \
            (tcounts.get("landings") not in (None, len(landing_rows))):
        _fail("ORM_CSV_MISMATCH",
              f"F03 landings 数量不一致：ORM {orm_landings.count()} / CSV {len(landing_rows)} / "
              f"summary {tcounts.get('landings')}", field="trace")
    if not exclusion_rows and tcounts.get("exclusions") not in (None, 0):
        _fail("ORM_CSV_MISMATCH", "exclusions.csv 为空但 summary 计数非零", field="trace")

    # ---- ORM 与原始 CSV 对账（F04） ----
    changesets_rows = read_csv(change_dir / "changesets.csv")
    files_rows = read_csv(change_dir / "files.csv")
    functions_rows = read_csv(change_dir / "functions.csv")
    ccounts = change_summary.get("counts") or {}
    orm_changesets = ChangeSet.objects.filter(run=change)
    orm_files = FileChange.objects.filter(changeset__run=change)
    orm_functions = FunctionChange.objects.filter(file__changeset__run=change)
    if len(changesets_rows) != orm_changesets.count() or \
            ccounts.get("changesets") not in (None, len(changesets_rows)):
        _fail("ORM_CSV_MISMATCH",
              f"F04 changesets 数量不一致：ORM {orm_changesets.count()} / CSV {len(changesets_rows)}",
              field="changes")
    if len(files_rows) != orm_files.count() or \
            ccounts.get("total_files") not in (None, len(files_rows)):
        _fail("ORM_CSV_MISMATCH",
              f"F04 files 数量不一致：ORM {orm_files.count()} / CSV {len(files_rows)} / "
              f"summary {ccounts.get('total_files')}", field="changes")
    if len(functions_rows) != orm_functions.count() or \
            ccounts.get("functions") not in (None, len(functions_rows)):
        _fail("ORM_CSV_MISMATCH",
              f"F04 functions 数量不一致：ORM {orm_functions.count()} / CSV {len(functions_rows)} / "
              f"summary {ccounts.get('functions')}", field="changes")
    _check_ids(changesets_rows, "pr",
               orm_changesets.values_list("pr_number", flat=True), "changesets")
    orm_file_keys = set(
        orm_files.values_list("changeset__pr_number", "path", "old_path"))
    csv_file_keys = set()
    for row in files_rows:
        pr = C.parse_int(row.get("pr"))
        csv_file_keys.add((pr, row.get("path") or "", row.get("old_path") or ""))
    if csv_file_keys != orm_file_keys:
        _fail("ORM_CSV_MISMATCH", "F04 文件变更主键集合与 ORM 不一致", field="changes")

    # ---- F05 计数对账 ----
    record_counts = research_summary.get("record_counts") or {}
    for filename, key in (("pr_samples.csv", "pr_records"),
                          ("file_metrics.csv", "file_records"),
                          ("function_pairs.csv", "function_records"),
                          ("rq1_issues.csv", "issue_records")):
        if key in record_counts:
            actual = len(read_csv(report_dir / filename))
            if actual != record_counts[key]:
                _fail("RECORD_COUNT_MISMATCH",
                      f"F05 {filename} 行数 {actual} 与 record_counts.{key}={record_counts[key]} 不一致",
                      field="research")
    read_csv(report_dir / "group_summary.csv")

    # ---- 版本与来源 ----
    f05_rule = research_summary.get("rule_version")
    legacy = bool((research_summary.get("qualification") or {}).get("legacy_replay"))
    if change.rule_version != F04_RULE_VERSION or f05_rule != F05_RULE_VERSION:
        legacy = True
    src = (source or ("LEGACY" if legacy else "REAL")).upper()
    if src not in AnalysisSnapshot.SOURCES:
        _fail("INVALID_SOURCE", f"未知来源：{src}", field="source")
    if src == "FIXTURE":
        _fail("INVALID_SOURCE", "真实运行登记不得标记 FIXTURE", field="source")

    versions = {
        "f03": trace.rule_version, "f04": change.rule_version, "f05": f05_rule,
        "stats_method": research_summary.get("stats_method_version"),
        "file_category": ((research_summary.get("qualification") or {}).get(
            "rule_versions") or {}).get("file_category", "file-category-1"),
        "f03_eligibility": ((research_summary.get("qualification") or {}).get(
            "rule_versions") or {}).get("eligibility", ""),
        "f04_tool_versions": change.tool_versions or {},
    }
    versions = {k: v for k, v in versions.items() if v not in (None, "")}
    qualification = _qualification_from_summary(research_summary)
    coverage = {
        "trace_counts": tcounts,
        "gaps": _gap_counts(trace_summary.get("gaps") or {}),
        "f03_exclusions": len(exclusion_rows),
    }
    meta_out = dict(
        source=src, repository=slug,
        window_start=collection.window_start, window_end=collection.window_end,
        git_anchor_sha=anchor, git_path=git_path,
        collection_run_id=collection.id, trace_run_id=trace.id,
        change_run_id=change.id,
        f04_input_digest=change.input_digest,
        f05_input_digest=inp.get("input_digest", ""),
        versions=versions, qualification=qualification, coverage=coverage,
    )
    return _commit_snapshot(meta_out, plans)