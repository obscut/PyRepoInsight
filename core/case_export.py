"""F12 案例文档导出（docs/F12-F13-cases-contract.md §2–§6）。

从冻结的 F04 变更产物（changesets/files/functions/summary）与可选 F03 trace
产物读取事实，只读访问本地 Git 对象（rev-parse / cat-file / diff，禁用
checkout/reset/fetch 与外部 diff/textconv），构建 `F12-cases-1` 文档并提供
`validate_case_document()` 自检。

约束：
- 不回写历史结果；不写根 DB（发布快照区块除外，由命令层调用 storage）；
- 缺失对象只保留元数据并标 OLD_OBJECT_MISSING / NEW_OBJECT_MISSING，不补零；
- 不输出绝对路径、用户名、令牌、机器名或仓库副本；
- 仓库锚点不一致（REPO_ANCHOR_MISMATCH）时只保留元数据，不输出真实度量值。
"""
from __future__ import annotations

import csv
import json
import re
import subprocess
from dataclasses import dataclass, field
from pathlib import Path
from typing import Dict, List, Optional, Tuple

from core import case_metrics
from core.case_metrics import (
    FileMetrics,
    STATUS_AST_ERROR,
    STATUS_BINARY,
    STATUS_MISSING_SOURCE,
    STATUS_SKIPPED_NON_PYTHON,
)

SCHEMA = "F12-cases-1"
RULE_VERSION = case_metrics.RULE_VERSION
MAX_DIFF_LINES = 400

VALID_LABELS = ("main", "small", "feature", "p2-counter", "fixture")
VALID_STATUS = ("M", "A", "D", "R", "AMBIGUOUS", "MISSING_SOURCE")
VALID_CATEGORIES = ("PRODUCTION", "TEST", "DOCUMENTATION", "CONFIGURATION",
                    "GENERATED", "VENDORED", "OTHER")
VALID_PAIR_STATUS = ("matched", "added", "deleted", "ambiguous", "unmatched")

MISSING_OLD = "OLD_OBJECT_MISSING"
MISSING_NEW = "NEW_OBJECT_MISSING"
MISSING_NON_PYTHON = "NOT_PYTHON"
MISSING_AST = "AST_ERROR"
MISSING_BINARY = "BINARY"
MISSING_BLOCK_CC = "BLOCK_CC_UNAVAILABLE"
MISSING_FN_AMBIGUOUS = "FUNCTION_AMBIGUOUS"
MISSING_NO_PAIR = "NO_FUNCTION_PAIR"
MISSING_ANCHOR = "REPO_ANCHOR_MISMATCH"
MISSING_EXCLUDED = "SOURCE_EXCLUDED_PRODUCTION"

ANCHOR_SHA_RE = re.compile(r"[0-9a-f]{40}")
ANCHOR_STATUSES = (
    "OK", "ANCHOR_MISSING", "ANCHOR_INVALID",
    "EXPECTED_ANCHOR_INVALID", "EXPECTED_ANCHOR_UNRESOLVABLE",
    "ANCHOR_MISMATCH", "ANCHOR_UNVERIFIABLE",
)


class AnchorValidationError(ValueError):
    """锚点/仓库元数据校验失败：code 与结构化 report 可被命令层记录。"""

    def __init__(self, code: str, message: str,
                 report: Optional[dict] = None):
        super().__init__(message)
        self.code = code
        self.report = report

# 主案例标签（PR 号 → 标签）；其余按 F03 分类归 feature。
LABEL_BY_PR = {758: "main", 721: "small", 1032: "feature", 793: "p2-counter",
               814: "feature"}

# 契约 §6 案例编号：p2-counter 以 Issue 792 为 case_id（PR 793）。
CASE_ID_OVERRIDE = {793: "792"}

# --------------------------------------------------------------------------- #
# Git 只读访问
# --------------------------------------------------------------------------- #

def _git(git_path: str, args: List[str], binary: bool = False,
         timeout: int = 30) -> Tuple[Optional[bytes], str]:
    """只读 git 命令；返回 (stdout|None, stderr 文本)。绝不写仓库。"""
    if not git_path or not Path(git_path).exists():
        return None, "Git 目录不存在"
    cmd = ["git", "-C", git_path, "-c", "core.autocrlf=false", *args]
    try:
        out = subprocess.run(cmd, capture_output=True, timeout=timeout)
    except (OSError, subprocess.TimeoutExpired) as exc:
        return None, f"git 执行异常：{exc}"
    if out.returncode != 0:
        err = out.stderr.decode("utf-8", errors="replace").strip()
        return None, err or "git 命令失败"
    return (out.stdout if binary else out.stdout.decode("utf-8", errors="replace")), ""


def evaluate_anchor(git_path: str, actual: str,
                     expected: Optional[str] = None) -> dict:
    """三值分离校验：actual（冻结事实锚点）/ expected（--expect-anchor 参数）/
    resolved（在本地 Git 对象中 rev-parse 解析出的提交 SHA）。

    期望值绝不覆盖事实值；任一环节不通过均给出明确 status 与 reason。
    """
    report: dict = {
        "actual": (actual or "").strip(),
        "expected": (expected or "").strip() or None,
        "resolved": None,
        "status": "OK",
        "reason": "",
    }

    def _fail(status: str, reason: str) -> dict:
        report["status"] = status
        report["reason"] = reason
        return report

    if not report["actual"]:
        return _fail("ANCHOR_MISSING",
                     "冻结 F04 产物 summary.json 缺少 git_anchor_sha")
    if not ANCHOR_SHA_RE.fullmatch(report["actual"].lower()):
        return _fail("ANCHOR_INVALID", "事实锚点不是 40 位小写十六进制 SHA")

    if report["expected"]:
        expected_value = report["expected"]
        if not ANCHOR_SHA_RE.fullmatch(expected_value.lower()):
            return _fail("EXPECTED_ANCHOR_INVALID",
                         "--expect-anchor 不是 40 位十六进制 SHA")
        out, err = _git(git_path, ["rev-parse", "--verify",
                                   f"{expected_value}^{{commit}}"])
        if out is None:
            return _fail("EXPECTED_ANCHOR_UNRESOLVABLE",
                         f"期望锚点在本地 Git 对象中不存在或非提交：{err}")
        if expected_value.lower() != report["actual"].lower():
            return _fail("ANCHOR_MISMATCH",
                         f"期望锚点 {expected_value[:12]} 与事实锚点 "
                         f"{report['actual'][:12]} 不一致")

    out, err = _git(git_path, ["rev-parse", "--verify",
                               f"{report['actual']}^{{commit}}"])
    if out is None:
        return _fail("ANCHOR_UNVERIFIABLE",
                     f"事实锚点无法在本地 Git 对象解析：{err}")
    report["resolved"] = out.strip()
    return report


def verify_anchor(git_path: str, anchor_sha: str) -> bool:
    """锚点 SHA 可 rev-parse 为提交对象即视为一致（向后兼容封装）。"""
    return evaluate_anchor(git_path, anchor_sha)["status"] == "OK"


def read_blob(git_path: str, sha: str, path: str) -> Optional[bytes]:
    if not sha or not path:
        return None
    data, _ = _git(git_path, ["cat-file", "-p", f"{sha}:{path}"], binary=True)
    return data


def _git_diff(git_path: str, base: str, head: str, path: str) -> str:
    out, _ = _git(git_path, [
        "diff", "--no-ext-diff", "--no-textconv", base, head, "--", path])
    return out or ""


# --------------------------------------------------------------------------- #
# CSV 读取
# --------------------------------------------------------------------------- #

def _read_csv(path: Path) -> List[dict]:
    if not path.is_file():
        return []
    with path.open("r", encoding="utf-8", newline="") as fh:
        return list(csv.DictReader(fh))


def _split_issues(raw: str) -> List[int]:
    if not raw:
        return []
    parts = re.split(r"[;|,]", raw)
    out: List[int] = []
    for p in parts:
        p = p.strip()
        if p:
            try:
                out.append(int(p))
            except ValueError:
                pass
    return out


def _to_int(raw: str) -> Optional[int]:
    raw = (raw or "").strip()
    if raw == "":
        return None
    try:
        return int(raw)
    except ValueError:
        return None


@dataclass
class CaseInput:
    pr: int
    issues: List[int]
    base_sha: str
    head_sha: str
    merge_strategy: str
    verification_method: str
    landed_commits: List[str]
    evidence_types: List[str]
    classification: str
    files: List[dict] = field(default_factory=list)


def load_inputs(changes_dir: Path, trace_dir: Optional[Path]) -> Tuple[
        List[CaseInput], dict]:
    changesets = {int(r["pr"]): r for r in _read_csv(changes_dir / "changesets.csv")}
    files_by_pr: Dict[int, List[dict]] = {}
    for row in _read_csv(changes_dir / "files.csv"):
        files_by_pr.setdefault(int(row["pr"]), []).append(row)

    edges: Dict[int, dict] = {}
    landings: Dict[int, dict] = {}
    if trace_dir and Path(trace_dir).is_dir():
        for row in _read_csv(Path(trace_dir) / "edges.csv"):
            edges[int(row["pr"])] = row
        for row in _read_csv(Path(trace_dir) / "landings.csv"):
            landings[int(row["pr"])] = row

    cases: List[CaseInput] = []
    for pr, row in sorted(changesets.items()):
        land = landings.get(pr, {})
        edge = edges.get(pr, {})
        cases.append(CaseInput(
            pr=pr,
            issues=_split_issues(row.get("issue_numbers", "")),
            base_sha=row.get("base_sha", "").strip(),
            head_sha=row.get("head_sha", "").strip(),
            merge_strategy=row.get("merge_strategy", "").strip()
            or land.get("merge_strategy", "").strip(),
            verification_method=land.get("verification_method", "").strip(),
            landed_commits=_split_issues(row.get("landed_commits", "")),
            evidence_types=[e for e in
                            (edge.get("evidence_types", "") or "").split(",") if e],
            classification=edge.get("classification", "").strip(),
            files=files_by_pr.get(pr, []),
        ))

    meta: dict = {}
    summary_path = changes_dir / "summary.json"
    if summary_path.is_file():
        meta = json.loads(summary_path.read_text(encoding="utf-8"))
    return cases, meta


# --------------------------------------------------------------------------- #
# 结构构建
# --------------------------------------------------------------------------- #

def _side_dict(metrics: FileMetrics, sha: str, path: str) -> Optional[dict]:
    """一侧结构；缺对象/不可解析返回 None（契约 §4：before/after 可为 null）。"""
    if metrics.analysis_status == STATUS_MISSING_SOURCE:
        return None
    return {
        "sha": sha or None,
        "exists": True,
        "path": path,
        "loc": metrics.loc,
        "sloc": metrics.sloc,
        "max_nesting": metrics.max_nesting,
        "max_block_cc": metrics.max_block_cc,
        "max_function_cc": metrics.max_function_cc,
        "control": metrics.control,
        "mi": metrics.mi,
        "analysis_status": metrics.analysis_status,
    }


def _file_side_metrics(metrics: FileMetrics) -> Optional[dict]:
    if metrics.analysis_status == STATUS_MISSING_SOURCE:
        return None
    return {
        "loc": metrics.loc,
        "sloc": metrics.sloc,
        "max_nesting": metrics.max_nesting,
        "control": metrics.control,
        "mi": metrics.mi,
    }


def _parse_diff(diff_text: str) -> Tuple[List[dict], bool]:
    """解析 unified diff；返回 (hunks, truncated)。"""
    hunks: List[dict] = []
    truncated = False
    lines = diff_text.split("\n")
    current: Optional[dict] = None
    old_no = new_no = 0
    kept = 0
    for raw in lines:
        if raw.startswith("@@"):
            m = re.match(r"@@ -(\d+)(?:,(\d+))? \+(\d+)(?:,(\d+))? @@", raw)
            if not m:
                continue
            old_start, old_lines = int(m.group(1)), _to_int(m.group(2)) or 0
            new_start, new_lines = int(m.group(3)), _to_int(m.group(4)) or 0
            current = {"old_start": old_start, "old_lines": old_lines,
                       "new_start": new_start, "new_lines": new_lines,
                       "lines": []}
            old_no, new_no = old_start, new_start
            hunks.append(current)
            continue
        if current is None:
            continue
        if raw.startswith("diff --git") or raw.startswith("index ") \
                or raw.startswith("---") or raw.startswith("+++") \
                or raw.startswith("\\"):
            continue
        tag = raw[:1]
        text = raw[1:] if tag in (" ", "-", "+") else raw
        if tag == "-":
            entry = {"tag": "-", "old_no": old_no, "new_no": None, "text": text}
            old_no += 1
        elif tag == "+":
            entry = {"tag": "+", "old_no": None, "new_no": new_no, "text": text}
            new_no += 1
        else:
            entry = {"tag": " ", "old_no": old_no, "new_no": new_no, "text": text}
            old_no += 1
            new_no += 1
        if kept >= MAX_DIFF_LINES:
            truncated = True
            continue
        current["lines"].append(entry)
        kept += 1
    return hunks, truncated


def _build_diff(git_path: str, base: str, head: str, path: str,
                before_m: FileMetrics, after_m: FileMetrics,
                status: str, churn: dict) -> dict:
    unavailable_reason = ""
    if before_m.analysis_status == STATUS_BINARY or \
            after_m.analysis_status == STATUS_BINARY:
        unavailable_reason = "BINARY"
    elif before_m.analysis_status == STATUS_MISSING_SOURCE or \
            after_m.analysis_status == STATUS_MISSING_SOURCE:
        unavailable_reason = "NO_OBJECT"
    elif not base or not head:
        unavailable_reason = "NO_OBJECT"

    if unavailable_reason:
        return {"available": False, "origin": "local-git", "format": "unified",
                "truncated": False, "max_lines": MAX_DIFF_LINES, "hunks": [],
                "reason": unavailable_reason}

    if status == "R" and churn["added"] == 0 and churn["deleted"] == 0:
        return {"available": False, "origin": "local-git", "format": "unified",
                "truncated": False, "max_lines": MAX_DIFF_LINES, "hunks": [],
                "reason": "PURE_RENAME"}

    diff_text = _git_diff(git_path, base, head, path)
    if not diff_text.strip():
        reason = "PURE_RENAME" if status == "R" and churn["added"] == 0 \
            and churn["deleted"] == 0 else "NO_DIFF"
        return {"available": False, "origin": "local-git", "format": "unified",
                "truncated": False, "max_lines": MAX_DIFF_LINES, "hunks": [],
                "reason": reason}
    hunks, truncated = _parse_diff(diff_text)
    if not hunks:
        return {"available": False, "origin": "local-git", "format": "unified",
                "truncated": False, "max_lines": MAX_DIFF_LINES, "hunks": [],
                "reason": "NO_DIFF"}
    return {"available": True, "origin": "local-git", "format": "unified",
            "truncated": truncated, "max_lines": MAX_DIFF_LINES,
            "hunks": hunks, "reason": ""}


def _load_functions(text: str) -> Tuple[list, dict]:
    from core.change_ast import collect_functions, cc_map
    info = collect_functions(text)
    if info.error or info.tree is None:
        return [], {}
    return info.functions, cc_map(info.tree)


def _file_entry(git_path: str, case: CaseInput, row: dict,
                anchor_ok: bool) -> dict:
    old_path = row.get("old_path", "") or ""
    new_path = row["path"]
    status_raw = row["change_type"]
    category = row["file_category"]
    added = _to_int(row.get("added_lines", "")) or 0
    deleted = _to_int(row.get("deleted_lines", "")) or 0
    churn = {"added": added, "deleted": deleted}

    missing: List[str] = []
    before_blob = read_blob(git_path, case.base_sha, old_path or new_path) \
        if status_raw != "ADDED" else None
    after_blob = read_blob(git_path, case.head_sha, new_path) \
        if status_raw != "DELETED" else None

    before_m = case_metrics.analyze_blob(
        before_blob, old_path or new_path)
    after_m = case_metrics.analyze_blob(
        after_blob, new_path)

    # 缺对象：ADDED 无旧侧 / DELETED 无新侧属正常；其余缺失记原因码。
    before_missing = before_m.analysis_status == STATUS_MISSING_SOURCE and \
        status_raw != "ADDED"
    after_missing = after_m.analysis_status == STATUS_MISSING_SOURCE and \
        status_raw != "DELETED"
    if before_missing:
        missing.append(MISSING_OLD)
    if after_missing:
        missing.append(MISSING_NEW)
    if before_m.analysis_status == STATUS_BINARY or \
            after_m.analysis_status == STATUS_BINARY:
        missing.append(MISSING_BINARY)
    if before_m.analysis_status == STATUS_AST_ERROR or \
            after_m.analysis_status == STATUS_AST_ERROR:
        missing.append(MISSING_AST)
    if before_m.analysis_status == STATUS_SKIPPED_NON_PYTHON or \
            after_m.analysis_status == STATUS_SKIPPED_NON_PYTHON:
        missing.append(MISSING_NON_PYTHON)

    # 状态映射（契约 §4）：A/D/R/M/AMBIGUOUS；缺对象/不可解析 → MISSING_SOURCE。
    if before_missing or after_missing or \
            before_m.analysis_status == STATUS_AST_ERROR or \
            after_m.analysis_status == STATUS_AST_ERROR:
        status = "MISSING_SOURCE"
    elif status_raw == "ADDED":
        status = "A"
    elif status_raw == "DELETED":
        status = "D"
    elif status_raw == "RENAMED":
        status = "R"
    else:
        status = "M"

    # 函数配对：双侧可解析走 P1/P2；新增/删除侧可为空函数表。
    pairs: List[dict] = []
    b_fns: list = []
    a_fns: list = []
    b_ccs: dict = {}
    a_ccs: dict = {}
    before_text = _decode(before_blob)
    after_text = _decode(after_blob)
    if before_m.is_python and before_m.analysis_status == "OK" and \
            before_text is not None:
        b_fns, b_ccs = _load_functions(before_text)
    if after_m.is_python and after_m.analysis_status == "OK" and \
            after_text is not None:
        a_fns, a_ccs = _load_functions(after_text)
    if (before_text is not None or status_raw == "ADDED") and \
            (after_text is not None or status_raw == "DELETED"):
        pairs = case_metrics.pair_functions(
            b_fns, a_fns, renamed_file=(status_raw == "RENAMED"),
            before_ccs=b_ccs, after_ccs=a_ccs)
        if any(p["status"] == "ambiguous" for p in pairs):
            missing.append(MISSING_FN_AMBIGUOUS)
            status = "AMBIGUOUS"
        matched = [p for p in pairs if p["status"] == "matched"]
        if pairs and not matched and \
                not any(p["status"] == "ambiguous" for p in pairs):
            missing.append(MISSING_NO_PAIR)

    file_before = _file_side_metrics(before_m)
    file_after = _file_side_metrics(after_m)
    file_delta = case_metrics.pair_delta(file_before, file_after)
    if status == "R":
        file_delta = None  # 纯改名：无内容差异，delta 为 null

    diff = _build_diff(git_path, case.base_sha, case.head_sha, new_path,
                       before_m, after_m, status, churn)
    if diff.get("truncated"):
        missing.append("DIFF_TRUNCATED")

    # 块 CC 不可估（loc 可得但 max_block_cc 为空）。
    for side in (before_m, after_m):
        if side.loc is not None and side.is_python and \
                side.max_block_cc is None and side.analysis_status == "OK":
            missing.append(MISSING_BLOCK_CC)
            break

    primary = _primary_pair(pairs)
    entry = {
        "old_path": old_path or None,
        "new_path": new_path,
        "status": status,
        "category": category,
        "churn": churn,
        "before": _side_dict(before_m, case.base_sha, old_path or new_path),
        "after": _side_dict(after_m, case.head_sha, new_path),
        "delta": file_delta,
        "pair": primary,
        "pairs": pairs,
        "diff": diff,
        "missing": sorted(set(missing)),
    }
    return entry


def _primary_pair(pairs: List[dict]) -> Optional[dict]:
    """主配对：优先含非零 delta 的 matched，其次 matched，否则首个非空配对。"""
    if not pairs:
        return None

    def _changed(p: dict) -> bool:
        return p["delta"] is not None and any(
            v not in (0, None) for v in p["delta"].values())

    def _score(p: dict) -> int:
        if p["delta"] is None:
            return 0
        return sum(1 for v in p["delta"].values() if v not in (0, None))

    changed_matched = [p for p in pairs
                       if p["status"] == "matched" and _changed(p)]
    if changed_matched:
        return max(changed_matched, key=_score)
    matched = [p for p in pairs if p["status"] == "matched"]
    if matched:
        return matched[0]
    return pairs[0]


def _decode(data: Optional[bytes]) -> Optional[str]:
    if data is None:
        return None
    if b"\x00" in data:
        return None
    return data.decode("utf-8", errors="replace")


def _evidence(case: CaseInput, repo: str) -> dict:
    issue = case.issues[0] if case.issues else None
    pr = case.pr
    def url(kind: str, n: int) -> str:
        return f"https://github.com/{repo}/{kind}/{n}"
    return {
        "issue_url": url("issues", issue) if issue else None,
        "pr_url": url("pull", pr) if pr else None,
        "closed_at_utc": None,
        "merged_at_utc": None,
        "merge_method": case.merge_strategy or None,
        "evidence_type": ",".join(case.evidence_types) or None,
        "landing_method": case.verification_method or None,
        "note": "本地离线 F03/F04 产物；关闭/合并时间未随 CSV 导出，记 null。",
    }


def build_case(git_path: str, case: CaseInput, repo: str,
               anchor_report: dict) -> dict:
    anchor_ok = anchor_report["status"] == "OK"
    if not anchor_ok:
        # 锚点不一致：只保留元数据，不输出真实度量值。
        return {
            "case_id": CASE_ID_OVERRIDE.get(case.pr, str(case.pr)),
            "label": LABEL_BY_PR.get(case.pr, "feature"),
            "title": f"PR #{case.pr}（Issue #{case.issues[0] if case.issues else '-'}）",
            "issue_number": case.issues[0] if case.issues else None,
            "pr_number": case.pr,
            "evidence": _evidence(case, repo),
            "shas": {"base": case.base_sha or None, "head": case.head_sha or None},
            "files": [],
            "summary": {"files_total": 0, "production_files": 0,
                        "production_churn": 0, "functions_changed": 0,
                        "missing_count": 1, "missing": [MISSING_ANCHOR]},
        }

    entries: List[dict] = []
    for row in case.files:
        entries.append(_file_entry(git_path, case, row, anchor_ok))
    entries.sort(key=lambda e: (e["new_path"] or e["old_path"] or ""))

    production = [e for e in entries if e["category"] == "PRODUCTION"]
    production_churn = sum(e["churn"]["added"] + e["churn"]["deleted"]
                           for e in production)
    functions_changed = sum(
        1 for e in entries for p in e["pairs"]
        if p["status"] in ("matched", "added", "deleted") and p["delta"] is not
        None and any(v not in (0, None) for v in p["delta"].values()))

    missing_codes: List[str] = []
    for e in entries:
        missing_codes.extend(e["missing"])
    # 测试说明/拼写变化、生产分析排除：在案例级标注。
    if case.classification == "BUG_FIX" and not production:
        missing_codes.append(MISSING_EXCLUDED)

    return {
        "case_id": CASE_ID_OVERRIDE.get(case.pr, str(case.pr)),
        "label": LABEL_BY_PR.get(case.pr, "feature"),
        "title": f"PR #{case.pr}（Issue #{case.issues[0] if case.issues else '-'}）",
        "issue_number": case.issues[0] if case.issues else None,
        "pr_number": case.pr,
        "evidence": _evidence(case, repo),
        "shas": {"base": case.base_sha or None, "head": case.head_sha or None},
        "files": entries,
        "summary": {
            "files_total": len(entries),
            "production_files": len(production),
            "production_churn": production_churn,
            "functions_changed": functions_changed,
            "missing_count": len(missing_codes),
            "missing": sorted(set(missing_codes)),
        },
    }


def build_document(changes_dir: Path, trace_dir: Optional[Path],
                   git_path: str, repo: str, anchor_sha: str,
                   cases: Optional[List[int]] = None,
                   window: Optional[dict] = None,
                   origin: str = "REAL",
                   expect_anchor: Optional[str] = None,
                   generated_from: Optional[dict] = None) -> dict:
    case_inputs, meta = load_inputs(Path(changes_dir),
                                    Path(trace_dir) if trace_dir else None)
    if cases is not None:
        wanted = set(cases)
        case_inputs = [c for c in case_inputs if c.pr in wanted]

    repo = (repo or "").strip()
    if not repo:
        raise AnchorValidationError(
            "REPOSITORY_MISSING",
            "冻结产物缺少 repository 元数据；禁止默认归属 encode/httpx")

    anchor_report = evaluate_anchor(git_path, anchor_sha, expect_anchor)
    if anchor_report["status"] != "OK":
        raise AnchorValidationError(
            anchor_report["status"], anchor_report["reason"], anchor_report)

    f03 = meta.get("trace_run")
    collection = meta.get("collection_run")
    doc = {
        "schema": SCHEMA,
        "rule_version": RULE_VERSION,
        "repo": repo,
        "origin": origin,
        "anchor_sha": anchor_report["actual"],
        "anchor": anchor_report,
        "window": window or {"start": "2020-01-01T00:00:00Z",
                             "end": "2020-07-01T00:00:00Z"},
        "generated_from": generated_from or {
            "snapshot_id": None,
            "change_run": meta.get("change_run"),
            "trace_run": f03,
            "collection_run": collection,
        },
        "notes": ["默认只导出指标与行号；diff 片段为本地按需读取，公开前核对许可。"],
        "cases": [build_case(git_path, c, repo, anchor_report)
                  for c in case_inputs],
    }
    validate_case_document(doc)
    return doc


# --------------------------------------------------------------------------- #
# 校验
# --------------------------------------------------------------------------- #

_ABS_PATH_RE = re.compile(
    r"([A-Za-z]:\\)|([A-Za-z]:/(?=[^\s/]))|((^|[/\\])(home|Users|root|tmp)[/\\])")
_TOKEN_RE = re.compile(r"(ghp_[A-Za-z0-9]{20,}|gho_[A-Za-z0-9]{20,})")


def _fail(msg: str, errors: List[str]) -> None:
    errors.append(msg)


def validate_case_document(doc: dict) -> None:
    """校验契约结构；不合法抛 ValueError（逐条聚合消息）。"""
    errors: List[str] = []
    if not isinstance(doc, dict):
        raise ValueError("文档必须为 JSON 对象")
    if doc.get("schema") != SCHEMA:
        _fail(f"非法 schema：{doc.get('schema')!r}（应为 {SCHEMA}）", errors)
    if doc.get("rule_version") != RULE_VERSION:
        _fail(f"非法 rule_version：{doc.get('rule_version')!r}", errors)
    if doc.get("origin") not in ("REAL", "FIXTURE"):
        _fail(f"非法 origin：{doc.get('origin')!r}", errors)
    if not str(doc.get("repo") or "").strip():
        _fail("repo 缺失：冻结产物必须提供 repository", errors)
    anchor = doc.get("anchor_sha") or ""
    if anchor and not re.fullmatch(r"[0-9a-f]{40}", anchor):
        _fail("anchor_sha 必须为 40 位小写十六进制", errors)
    anchor_block = doc.get("anchor")
    if anchor_block is not None:
        if not isinstance(anchor_block, dict):
            _fail("anchor 必须为对象", errors)
        else:
            if anchor_block.get("status") not in ANCHOR_STATUSES:
                _fail(f"anchor.status 非法：{anchor_block.get('status')!r}",
                      errors)
            for key in ("actual", "expected", "resolved", "reason"):
                if key not in anchor_block:
                    _fail(f"anchor 缺少 {key} 字段", errors)

    seen_ids = set()
    cases = doc.get("cases")
    if not isinstance(cases, list):
        _fail("cases 必须为列表", errors)
        cases = []
    for idx, case in enumerate(cases):
        prefix = f"cases[{idx}]"
        if case.get("case_id") in seen_ids:
            _fail(f"{prefix}: case_id 重复", errors)
        seen_ids.add(case.get("case_id"))
        if case.get("label") not in VALID_LABELS:
            _fail(f"{prefix}: 非法 label {case.get('label')!r}", errors)
        if not isinstance(case.get("files"), list):
            _fail(f"{prefix}: files 必须为列表", errors)
        for fi, entry in enumerate(case.get("files") or []):
            fp = f"{prefix}.files[{fi}]"
            if entry.get("status") not in VALID_STATUS:
                _fail(f"{fp}: 非法 status {entry.get('status')!r}", errors)
            if entry.get("category") not in VALID_CATEGORIES:
                _fail(f"{fp}: 非法 category {entry.get('category')!r}", errors)
            _validate_side(entry.get("before"), f"{fp}.before", errors)
            _validate_side(entry.get("after"), f"{fp}.after", errors)
            pair = entry.get("pair")
            if pair is not None:
                if pair.get("status") not in VALID_PAIR_STATUS:
                    _fail(f"{fp}.pair: 非法 pair.status {pair.get('status')!r}", errors)
                if pair["status"] != "matched" and not pair.get("reason"):
                    _fail(f"{fp}.pair: 非 matched 配对 reason 必填", errors)
                _validate_side(pair.get("before"), f"{fp}.pair.before", errors)
                _validate_side(pair.get("after"), f"{fp}.pair.after", errors)
            for pi, pair in enumerate(entry.get("pairs", [])):
                pp = f"{fp}.pairs[{pi}]"
                if pair.get("status") not in VALID_PAIR_STATUS:
                    _fail(f"{pp}: 非法 pair.status {pair.get('status')!r}", errors)
                if pair["status"] != "matched" and not pair.get("reason"):
                    _fail(f"{pp}: 非 matched 配对 reason 必填", errors)
                _validate_side(pair.get("before"), f"{pp}.before", errors)
                _validate_side(pair.get("after"), f"{pp}.after", errors)
            _validate_diff(entry.get("diff"), fp, errors)
            for bad in _ABS_PATH_RE.findall(json.dumps(entry, ensure_ascii=False)):
                _fail(f"{fp}: 检测到绝对路径", errors)
        if _TOKEN_RE.search(json.dumps(case, ensure_ascii=False)):
            _fail(f"{prefix}: 检测到令牌", errors)

    if errors:
        raise ValueError("; ".join(errors))


def _validate_side(side: Optional[dict], prefix: str,
                   errors: List[str]) -> None:
    if side is None:
        return
    for key in ("loc", "sloc", "max_nesting", "max_block_cc",
                "max_function_cc"):
        if side.get(key) is not None and not isinstance(side[key], int):
            _fail(f"{prefix}.{key} 必须为整数或 null", errors)
    if side.get("control") is not None:
        if not isinstance(side["control"], dict):
            _fail(f"{prefix}.control 必须为对象", errors)
    _validate_mi(side.get("mi"), f"{prefix}.mi", errors)
    _validate_halstead(side.get("halstead"), f"{prefix}.halstead", errors)


def _validate_mi(mi: Optional[dict], prefix: str,
                 errors: List[str]) -> None:
    if mi is None:
        return
    if not isinstance(mi, dict):
        _fail(f"{prefix} 必须为对象或 null", errors)
        return
    if mi.get("mi") is not None and not isinstance(mi["mi"], (int, float)):
        _fail(f"{prefix}.mi 必须为数值或 null", errors)
    if mi.get("mi_rank") is not None and not isinstance(mi["mi_rank"], str):
        _fail(f"{prefix}.mi_rank 必须为字符串或 null", errors)
    if not isinstance(mi.get("reason", ""), str):
        _fail(f"{prefix}.reason 必须为字符串", errors)


def _validate_halstead(hal: Optional[dict], prefix: str,
                       errors: List[str]) -> None:
    if hal is None:
        return
    if not isinstance(hal, dict):
        _fail(f"{prefix} 必须为对象或 null", errors)
        return
    for key in ("volume", "difficulty", "effort"):
        if hal.get(key) is not None and not isinstance(hal[key], (int, float)):
            _fail(f"{prefix}.{key} 必须为数值或 null", errors)
    if not isinstance(hal.get("reason", ""), str):
        _fail(f"{prefix}.reason 必须为字符串", errors)


def _validate_diff(diff: Optional[dict], prefix: str,
                   errors: List[str]) -> None:
    if diff is None:
        return
    for key in ("available", "origin", "format", "truncated", "max_lines"):
        if key not in diff:
            _fail(f"{prefix}.diff 缺少 {key}", errors)
    if diff.get("origin") not in ("local-git", "synthetic"):
        _fail(f"{prefix}.diff: 非法 origin {diff.get('origin')!r}", errors)
    for h in diff.get("hunks", []):
        for line in h.get("lines", []):
            if line.get("tag") not in (" ", "-", "+"):
                _fail(f"{prefix}.diff: 非法行 tag", errors)
            if line["tag"] == "-" and line.get("new_no") is not None:
                _fail(f"{prefix}.diff: 删除行 new_no 应为 null", errors)
            if line["tag"] == "+" and line.get("old_no") is not None:
                _fail(f"{prefix}.diff: 新增行 old_no 应为 null", errors)
