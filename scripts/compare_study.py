"""F10 真实开源仓库比较研究脚本（compare-1 / history-1，纯离线、可复现）。

输入：两个或更多仓库各自的 F06 历史版本目录（history.json / commits.csv /
touches.csv / months.csv / hotspots.csv），可选 F05 研究摘要 summary.json。

输出（--output 目录）：
- experiment.json    实验元数据：窗口、锚点、协议与摘要、标签字典、样本单位与
                      排除规则、输入文件 SHA-256、依赖版本、运行命令、状态、摘要、限制；
- comparison.csv     每仓一行：F06 历史指标、每提交文本 churn、生产热点集中度（Top10）
                      与补充的 Top3 份额、严格 Bug 落地密度（每百次第一父落地提交）
                      与关键词回退诊断（严格与关键词口径分列）；
- months.csv         每仓 × 窗口内自然月：提交数、触达数、文本 churn；
- hotspots.csv       每仓生产/全路径触达排行，标注是否进入生产前十分子；
- observations.json  ≥3 条由计算结果生成并可与 CSV 对账的描述性观察。

校验（复用 core.history_compare 的协议一致性谓词，拒绝码非零退出，不静默降级）：
INVALID_PARAM / HISTORY_MISSING / HISTORY_INCOMPLETE / INCOMPATIBLE_WINDOW /
INCOMPATIBLE_PROTOCOL / DUPLICATE_REPOSITORY / MIXED_SOURCE / ILLEGAL_COUNT。

口径（docs/F10-F14-enhancement-plan.md §A 与 docs/F06-development.md §2）：
- 窗口精确到秒（UTC 半开 [start, end)）；协议摘要按规范化 JSON 取 SHA-256；
- 每提交文本 churn = 窗口文本 churn / 窗口第一父去重提交数；分母为 0 输出空；
- 生产热点集中度（Top10）= 前十个生产路径触达次数之和 / 全部生产路径触达次数；
  路径不足十个标注实际路径数；分母为 0 输出空。**Top10 对生产路径 ≤10 的仓库会
  饱和为 1.0，不可据此跨仓直接比较集中度**；
- 补充 Top3 份额 = 前三个生产路径触达次数之和 / 全部生产路径触达次数（分母同为
  全部生产触达）；路径不足 3 个或触达样本偏小时在 `production_top3_note` 标注，
  仅作描述、不作排名；
- 严格 Bug 落地密度（每百次第一父落地提交）复用 F06 bugs_per_100_landings 的分子/分母/值；关键词回退仅进
  诊断块，绝不与主指标合并；
- 跨仓只并排列示，不做函数合并推断，不凭活跃度推断项目质量，不排名。

用法：
    python scripts/compare_study.py \
        --repo encode/httpx=var/snapshots/<id>/history/v1 \
        --repo psf/requests=var/snapshots/<id>/history/v1 \
        --output var/extensions/F10-study/ \
        --experiment-id F10-httpx-requests-2020H1 \
        [--summary encode/httpx=var/f05/run7_f0511/summary.json] \
        [--generated-at 2026-12-20T00:00:00Z]
"""
from __future__ import annotations

import argparse
import csv
import hashlib
import importlib.metadata as metadata
import io
import json
import platform
import sys
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Optional, Tuple

SCRIPTS_DIR = Path(__file__).resolve().parent
PROJECT_ROOT = SCRIPTS_DIR.parent
for _p in (str(SCRIPTS_DIR), str(PROJECT_ROOT)):
    if _p not in sys.path:
        sys.path.insert(0, _p)

from core import history_compare as HC  # noqa: E402
from core import history_git  # noqa: E402
from core.file_category import PRODUCTION  # noqa: E402
from analysis.services.readers import read_csv, read_json  # noqa: E402

SCHEMA = "F10-compare-study-1"
REQUIRED_FILES = (
    "history.json", "commits.csv", "touches.csv", "months.csv", "hotspots.csv",
)
HOTSPOT_TOP_N = 10
TOP3_N = 3
# 描述性小样本阈值（生产触达次数）：仅用于在 Top3 备注中标注样本偏小，
# 不是排名闸门，也不改变既有 Top10 集中度口径。
SMALL_PRODUCTION_TOUCHES = 20

EXIT_CODES = {
    "INVALID_PARAM": 2,
    "HISTORY_MISSING": 3,
    "HISTORY_INCOMPLETE": 4,
    "INCOMPATIBLE_WINDOW": 5,
    "INCOMPATIBLE_PROTOCOL": 6,
    "DUPLICATE_REPOSITORY": 7,
    "MIXED_SOURCE": 8,
    "ILLEGAL_COUNT": 9,
}

KEYWORD_DIAGNOSTIC_KEY = "bugs_per_100_landings_keyword_fallback_diagnostic"

COMPARISON_COLUMNS = [
    "repo", "anchor", "source", "commits", "merges", "paths", "touches",
    "text_churn", "binary_touches", "months_count", "per_commit_text_churn",
    "production_path_count", "production_path_count_lt_ten",
    "production_top10_touches", "production_all_touches",
    "production_hotspot_concentration",
    "bug_strict_value", "bug_strict_numerator", "bug_strict_denominator",
    "bug_strict_available", "bug_strict_reason",
    "bug_keyword_value", "bug_keyword_numerator", "bug_keyword_denominator",
    "bug_keyword_available", "bug_keyword_reason",
    # 补充字段（向后兼容：追加在既有列之后，既有列名与顺序不变）
    "production_top3_touches", "production_top3_concentration",
    "production_path_count_lt_three", "production_top3_note",
]

MONTH_COLUMNS = [
    "repo", "month", "partial_month", "commits", "paths", "touches",
    "added", "deleted", "binary_count", "coverage",
]

HOTSPOT_COLUMNS = [
    "repo", "path", "category", "commit_count", "text_churn", "binary_count",
    "last_commit_at", "rank_production", "in_top10_production",
]


class StudyError(Exception):
    """比较研究领域错误：携带机器可读 code 与 message。"""

    def __init__(self, code: str, message: str, field: Optional[str] = None):
        super().__init__(message)
        self.code = code
        self.message = message
        self.field = field

    def to_dict(self) -> dict:
        payload: dict[str, Any] = {"code": self.code, "message": self.message}
        if self.field:
            payload["field"] = self.field
        return payload


def _sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as stream:
        for chunk in iter(lambda: stream.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def _int_cell(value: Any, field: str, repo: str) -> Optional[int]:
    """CSV 单元格转整数；空值为 None；非法计数抛 ILLEGAL_COUNT。"""
    if value is None or value == "":
        return None
    try:
        return int(str(value).strip())
    except ValueError as exc:
        raise StudyError(
            "ILLEGAL_COUNT", f"仓库 {repo} 字段 {field} 非法计数：{value!r}",
            field=field) from exc


def _iso_now() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _dep_versions() -> dict:
    versions: dict[str, Any] = {"python": platform.python_version()}
    for pkg in ("Django", "radon"):
        try:
            versions[pkg] = metadata.version(pkg)
        except metadata.PackageNotFoundError:
            versions[pkg] = "not-installed"
    versions["git"] = history_git.git_version()
    return versions


def _parse_repo_arg(arg: str) -> Tuple[str, Path]:
    if "=" in arg:
        label, path = arg.split("=", 1)
        return label.strip(), Path(path)
    return "", Path(arg)


def _load_summary(summary_path: Optional[Path]) -> dict:
    if summary_path is None:
        return {"available": False, "reason": "SUMMARY_NOT_PROVIDED", "files": []}
    if not summary_path.is_file():
        raise StudyError(
            "HISTORY_MISSING", f"F05 摘要不存在：{summary_path}",
            field="summary")
    body = read_json(summary_path)
    keep = {
        key: body.get(key)
        for key in ("schema", "rule_version", "stats_method_version", "mode",
                    "record_counts", "research_ready", "inference_ready",
                    "main_statistics_allowed")
        if key in body
    }
    return {
        "available": True,
        "reason": "OK",
        "path": str(summary_path),
        "sha256": _sha256_file(summary_path),
        "fields": keep,
    }


def _validate_counts(history: dict, commits: list, touches: list,
                     months: list, repo: str) -> dict:
    """校验计数自洽；不一致抛 ILLEGAL_COUNT。返回 totals。"""
    totals = history.get("totals") or {}
    commit_shas = {row.get("sha", "") for row in commits}
    commits_n = _int_cell(totals.get("commits"), "totals.commits", repo) or 0

    if len(commit_shas) != commits_n:
        raise StudyError(
            "ILLEGAL_COUNT",
            f"仓库 {repo} commits.csv 去重提交数 {len(commit_shas)} 与 "
            f"totals.commits {commits_n} 不一致",
            field="commits")

    month_commits = 0
    for row in months:
        month_commits += _int_cell(row.get("commits"), "months.commits", repo) or 0
    if month_commits != commits_n:
        raise StudyError(
            "ILLEGAL_COUNT",
            f"仓库 {repo} months.csv 提交数合计 {month_commits} 与 "
            f"totals.commits {commits_n} 不一致",
            field="months")

    added = deleted = 0
    for row in touches:
        if (row.get("binary") or "no").lower() == "yes":
            continue
        added += _int_cell(row.get("added"), "touches.added", repo) or 0
        deleted += _int_cell(row.get("deleted"), "touches.deleted", repo) or 0
    churn = added + deleted
    totals_churn = totals.get("text_churn")
    if totals_churn is not None and churn != totals_churn:
        raise StudyError(
            "ILLEGAL_COUNT",
            f"仓库 {repo} touches.csv 文本 churn {churn} 与 "
            f"totals.text_churn {totals_churn} 不一致",
            field="touches")

    bug = (history.get("metrics") or {}).get("bugs_per_100_landings") or {}
    denom = bug.get("denominator")
    numer = bug.get("numerator")
    if numer is not None and denom not in (None, 0) and numer > denom:
        raise StudyError(
            "ILLEGAL_COUNT",
            f"仓库 {repo} 严格 Bug 分子 {numer} 大于分母 {denom}",
            field="bugs_per_100_landings")
    if bug.get("available") and denom is not None and denom != commits_n:
        raise StudyError(
            "ILLEGAL_COUNT",
            f"仓库 {repo} 严格 Bug 分母 {denom} 与窗口第一父提交数 {commits_n} 不一致",
            field="bugs_per_100_landings")

    return totals


def _load_repo(label: str, history_dir: Path, summary: dict) -> dict:
    if not history_dir.is_dir():
        raise StudyError(
            "HISTORY_MISSING", f"历史目录不存在：{history_dir}",
            field="history_dir")

    input_files: dict[str, dict] = {}
    for name in REQUIRED_FILES:
        path = history_dir / name
        if not path.is_file():
            raise StudyError(
                "HISTORY_MISSING", f"缺少历史产物 {name}：{path}",
                field=name)
        input_files[name] = {"path": str(path), "sha256": _sha256_file(path)}

    history = read_json(history_dir / "history.json")
    commits = read_csv(history_dir / "commits.csv")
    touches = read_csv(history_dir / "touches.csv")
    months = read_csv(history_dir / "months.csv")
    hotspots = read_csv(history_dir / "hotspots.csv")

    repo = (history.get("repo") or "").strip()
    if not repo:
        raise StudyError("HISTORY_MISSING", "history.json 缺少 repo 字段",
                         field="repo")
    anchor = (history.get("anchor") or "").strip()
    if not anchor:
        raise StudyError("HISTORY_MISSING", "history.json 缺少 anchor 字段",
                         field="anchor")

    if not HC.history_is_complete(history):
        raise StudyError(
            "HISTORY_INCOMPLETE",
            f"仓库 {repo} 历史不完整（提交遍历或文件差异未完成），不能参与比较",
            field="history")

    totals = _validate_counts(history, commits, touches, months, repo)

    source = history.get("source")
    if not isinstance(source, str):
        # 历史产物中的 source 为运行号字典；来源字符串由快照登记层记录，
        # 历史目录不可得时记 UNKNOWN，不擅自推定 REAL/FIXTURE。
        source = "UNKNOWN"

    # ---- 生产热点集中度 ----
    prod_rows = [row for row in hotspots if row.get("category") == PRODUCTION]
    prod_sorted = sorted(
        prod_rows,
        key=lambda r: (-(_int_cell(r.get("commit_count"), "hotspots.commit_count", repo) or 0),
                        r.get("path", "")))
    top10 = prod_sorted[:HOTSPOT_TOP_N]
    all_touches = sum(
        _int_cell(r.get("commit_count"), "hotspots.commit_count", repo) or 0
        for r in prod_rows)
    top10_touches = sum(
        _int_cell(r.get("commit_count"), "hotspots.commit_count", repo) or 0
        for r in top10)
    concentration = round(top10_touches / all_touches, 4) if all_touches else ""

    # ---- 补充 Top3 份额（分母同为全部生产触达）----
    top3 = prod_sorted[:TOP3_N]
    top3_touches = sum(
        _int_cell(r.get("commit_count"), "hotspots.commit_count", repo) or 0
        for r in top3)
    top3_concentration = (round(top3_touches / all_touches, 4)
                          if all_touches else "")
    lt_three = len(prod_rows) < TOP3_N
    small_sample = all_touches < SMALL_PRODUCTION_TOUCHES
    top3_notes: list[str] = []
    if lt_three:
        top3_notes.append(
            "生产路径不足 3 个，Top3 份额按实际路径计算，不作跨仓集中度比较")
    if small_sample:
        top3_notes.append(
            "生产触达样本偏小，Top3 份额仅供参考")
    top3_note = "；".join(top3_notes)

    # ---- 严格 Bug 落地密度（复用 F06 分子/分母/值）----
    metrics = history.get("metrics") or {}
    bug_block = metrics.get("bugs_per_100_landings") or {}
    diag_block = metrics.get(KEYWORD_DIAGNOSTIC_KEY)
    if diag_block is None:
        diag_block = {
            "available": False, "reason": "DIAGNOSTIC_MISSING",
            "numerator": None, "denominator": None, "value": None,
        }

    commits_n = totals.get("commits") or 0
    text_churn = totals.get("text_churn")
    per_commit = (round(text_churn / commits_n, 4)
                  if commits_n and text_churn is not None else "")

    record: dict[str, Any] = {
        "cli_label": label,
        "repo": repo,
        "anchor": anchor,
        "source": source,
        "history": history,
        "window": history.get("window"),
        "protocol": history.get("protocol"),
        "protocol_digest": history.get("protocol_digest"),
        "completeness": history.get("completeness"),
        "totals": totals,
        "input_files": input_files,
        "summary": summary,
        "commits_rows": commits,
        "touches_rows": touches,
        "months_rows": months,
        "hotspots_rows": hotspots,
        "row": {
            "repo": repo,
            "anchor": anchor,
            "source": source,
            "commits": commits_n,
            "merges": totals.get("merges"),
            "paths": totals.get("paths"),
            "touches": totals.get("touches"),
            "text_churn": text_churn,
            "binary_touches": totals.get("binary_touches"),
            "months_count": totals.get("months"),
            "per_commit_text_churn": per_commit,
            "production_path_count": len(prod_rows),
            "production_path_count_lt_ten": "yes" if len(prod_rows) < HOTSPOT_TOP_N else "no",
            "production_top10_touches": top10_touches,
            "production_all_touches": all_touches,
            "production_hotspot_concentration": concentration,
            "production_top3_touches": top3_touches,
            "production_top3_concentration": top3_concentration,
            "production_path_count_lt_three": "yes" if lt_three else "no",
            "production_top3_note": top3_note,
            "bug_strict_value": bug_block.get("value"),
            "bug_strict_numerator": bug_block.get("numerator"),
            "bug_strict_denominator": bug_block.get("denominator"),
            "bug_strict_available": "yes" if bug_block.get("available") else "no",
            "bug_strict_reason": bug_block.get("reason", "MISSING_METRIC"),
            "bug_keyword_value": diag_block.get("value"),
            "bug_keyword_numerator": diag_block.get("numerator"),
            "bug_keyword_denominator": diag_block.get("denominator"),
            "bug_keyword_available": "yes" if diag_block.get("available") else "no",
            "bug_keyword_reason": diag_block.get("reason", "MISSING_METRIC"),
        },
    }
    return record


def _compare(repos: list[dict]) -> None:
    if len(repos) < 2:
        raise StudyError("INVALID_PARAM", "至少需要两个仓库进行比较", field="repos")

    keys = [HC.repo_key(r["repo"]) for r in repos]
    if len(set(keys)) != len(keys):
        raise StudyError(
            "DUPLICATE_REPOSITORY",
            "参与比较的仓库重复（仓库名忽略大小写）", field="repos")

    if not HC.sources_match([r["source"] for r in repos]):
        raise StudyError(
            "MIXED_SOURCE", "正式来源与示例夹具不得混合比较", field="repos")

    base = repos[0]
    for other in repos[1:]:
        if not HC.windows_match(base["history"], other["history"]):
            raise StudyError(
                "INCOMPATIBLE_WINDOW",
                "参与比较的快照 UTC 窗口（精确到秒）不一致", field="window")
        if not HC.protocols_match(base["history"], other["history"]):
            raise StudyError(
                "INCOMPATIBLE_PROTOCOL",
                "参与比较的快照历史协议/版本/规则不一致", field="protocol")


def _write_csv(path: Path, rows: list[dict], columns: list[str]) -> None:
    buffer = io.StringIO()
    writer = csv.DictWriter(buffer, fieldnames=columns, lineterminator="\n")
    writer.writeheader()
    for row in rows:
        writer.writerow({col: row.get(col, "") for col in columns})
    path.write_text(buffer.getvalue(), encoding="utf-8", newline="")


def _build_observations(rows: list[dict]) -> list[dict]:
    """由计算结果生成描述性观察；数值全部取自比较行，不硬编码。"""
    observations: list[dict] = []
    counter = 0

    def next_id() -> str:
        nonlocal counter
        counter += 1
        return f"OBS-{counter}"

    for row in rows:
        repo = row["repo"]
        commits = row["commits"]
        churn = row["text_churn"]
        per_commit = row["per_commit_text_churn"]
        observations.append({
            "id": next_id(),
            "statement": (
                f"仓库 {repo} 在窗口内第一父去重提交 {commits} 个，"
                f"文本 churn {churn} 行，每提交文本 churn {per_commit} 行。"),
            "evidence": {
                "file": "comparison.csv", "repo": repo,
                "fields": ["commits", "text_churn", "per_commit_text_churn"],
            },
            "unit": "commits / lines per commit",
            "numerator": churn,
            "denominator": commits,
            "limitations": "仅描述窗口内提交与文本变更频率；不推断缺陷风险或项目质量。",
        })

        prod_n = row["production_path_count"]
        denom = row["production_all_touches"]
        numer = row["production_top10_touches"]
        conc = row["production_hotspot_concentration"]
        note = ("生产路径不足十个，集中度按实际生产路径数计算。"
                if row["production_path_count_lt_ten"] == "yes" else "")
        observations.append({
            "id": next_id(),
            "statement": (
                f"仓库 {repo} 生产路径共 {prod_n} 个，前十个生产路径触达 {numer} 次，"
                f"占全部生产路径触达 {denom} 次，集中度 {conc}。{note}").strip(),
            "evidence": {
                "file": "comparison.csv", "repo": repo,
                "fields": ["production_path_count", "production_top10_touches",
                           "production_all_touches",
                           "production_hotspot_concentration"],
            },
            "unit": "share of production path touches",
            "numerator": numer,
            "denominator": denom,
            "limitations": (
                "热点只表示修改频率；跨仓路径结构与目录划分不同，集中度不做排名；"
                "分母为 0 时集中度为空；Top10 对生产路径 ≤10 的仓库会饱和为 1.0，"
                "不可据此跨仓直接比较集中度，补充份额见 Top3 观察。"),
        })

        top3 = row["production_top3_touches"]
        top3_conc = row["production_top3_concentration"]
        top3_note = row["production_top3_note"]
        observations.append({
            "id": next_id(),
            "statement": (
                f"仓库 {repo} 生产 Top3 路径触达 {top3} 次，占全部生产触达 "
                f"{denom} 次，Top3 份额 {top3_conc}。{top3_note}").strip(),
            "evidence": {
                "file": "comparison.csv", "repo": repo,
                "fields": ["production_top3_touches",
                           "production_top3_concentration",
                           "production_all_touches"],
            },
            "unit": "share of production path touches (top 3)",
            "numerator": top3,
            "denominator": denom,
            "limitations": (
                "Top3 为 Top10 饱和后的补充份额，分母为全部生产触达；"
                "生产路径不足 3 个或触达样本偏小时仅作描述，不跨仓排名。"),
        })

        strict_avail = row["bug_strict_available"] == "yes"
        if strict_avail:
            statement = (
                f"仓库 {repo} 严格 Bug 落地密度（每百次第一父落地提交）"
                f"{row['bug_strict_value']} "
                f"（分子 {row['bug_strict_numerator']} / 分母 "
                f"{row['bug_strict_denominator']}，窗口第一父提交口径）。")
        else:
            statement = (
                f"仓库 {repo} 严格 Bug 落地密度不可用，原因 "
                f"{row['bug_strict_reason']}；未记为 0。")
        observations.append({
            "id": next_id(),
            "statement": statement,
            "evidence": {
                "file": "comparison.csv", "repo": repo,
                "fields": ["bug_strict_value", "bug_strict_numerator",
                           "bug_strict_denominator", "bug_strict_available",
                           "bug_strict_reason"],
            },
            "unit": "per_100_landings",
            "numerator": row["bug_strict_numerator"],
            "denominator": row["bug_strict_denominator"],
            "limitations": (
                "严格标签主样本口径；关键词回退仅进诊断块，未并入主指标；"
                "该指标不受生产文件过滤。"),
        })

    # 月度趋势观察（每仓）：触达最多月份 vs 首末月提交
    for row in rows:
        repo = row["repo"]
        month_rows = row["_months_rows"]
        if not month_rows:
            continue
        def _m_int(key: str, r: dict) -> int:
            return _int_cell(r.get(key), f"months.{key}", repo) or 0
        peak = max(month_rows, key=lambda r: (_m_int("touches", r), r.get("month", "")))
        first, last = month_rows[0], month_rows[-1]
        observations.append({
            "id": next_id(),
            "statement": (
                f"仓库 {repo} 窗口内触达最多的月份为 {peak['month']}"
                f"（触达 {_m_int('touches', peak)} 次，提交 "
                f"{_m_int('commits', peak)} 个）；首月 {first['month']} 提交 "
                f"{_m_int('commits', first)} 个，末月 {last['month']} 提交 "
                f"{_m_int('commits', last)} 个。"),
            "evidence": {
                "file": "months.csv", "repo": repo,
                "fields": ["month", "commits", "touches"],
            },
            "unit": "commits / touches per month",
            "numerator": _m_int("touches", peak),
            "denominator": len(month_rows),
            "limitations": "月度趋势为并排描述；不跨仓合并，不据活跃度推断质量。",
        })

    return observations


def run(args: argparse.Namespace) -> dict:
    repos: list[dict] = []
    summaries: dict[str, dict] = dict(args.summary or [])
    for repo_arg in args.repo:
        label, history_dir = _parse_repo_arg(repo_arg)
        summary = summaries.get(label) or summaries.get(history_dir.name) \
            or {"available": False, "reason": "SUMMARY_NOT_PROVIDED", "files": []}
        repos.append(_load_repo(label, history_dir, summary))

    _compare(repos)

    # 确定性排序：按规范仓库名
    repos.sort(key=lambda r: HC.repo_key(r["repo"]))
    rows = [r["row"] for r in repos]
    for record, row in zip(repos, rows):
        row["_months_rows"] = record["months_rows"]

    observations = _build_observations(rows)

    out_dir = Path(args.output)
    out_dir.mkdir(parents=True, exist_ok=True)

    # ---- comparison.csv ----
    _write_csv(out_dir / "comparison.csv", rows, COMPARISON_COLUMNS)

    # ---- months.csv ----
    month_out: list[dict] = []
    for record in repos:
        for m in record["months_rows"]:
            month_out.append({"repo": record["repo"], **m})
    _write_csv(out_dir / "months.csv", month_out, MONTH_COLUMNS)

    # ---- hotspots.csv ----
    hotspot_out: list[dict] = []
    for record in repos:
        prod_rank = {
            r.get("path", ""): i + 1
            for i, r in enumerate(sorted(
                [h for h in record["hotspots_rows"]
                 if h.get("category") == PRODUCTION],
                key=lambda h: (-(_int_cell(h.get("commit_count"), "commit_count", record["repo"]) or 0),
                               h.get("path", ""))))
        }
        for h in record["hotspots_rows"]:
            path = h.get("path", "")
            rank = prod_rank.get(path, "")
            if h.get("category") == PRODUCTION:
                in_top = "yes" if isinstance(rank, int) and rank <= HOTSPOT_TOP_N else "no"
            else:
                in_top = "na"
            hotspot_out.append({
                "repo": record["repo"],
                "path": path,
                "category": h.get("category", ""),
                "commit_count": h.get("commit_count", ""),
                "text_churn": h.get("text_churn", ""),
                "binary_count": h.get("binary_count", ""),
                "last_commit_at": h.get("last_commit_at", ""),
                "rank_production": rank,
                "in_top10_production": in_top,
            })
    _write_csv(out_dir / "hotspots.csv", hotspot_out, HOTSPOT_COLUMNS)

    # ---- observations.json ----
    (out_dir / "observations.json").write_text(
        json.dumps({"schema": SCHEMA, "observations": observations},
                   ensure_ascii=False, indent=2, sort_keys=True),
        encoding="utf-8")

    window = repos[0]["window"]
    shared_protocol = repos[0]["protocol"]
    total_commits = sum(r["commits"] for r in rows)
    total_churn = sum(r["text_churn"] or 0 for r in rows)

    experiment = {
        "schema": SCHEMA,
        "experiment_id": args.experiment_id,
        "status": "OK",
        "window": {"start": window.get("start"), "end": window.get("end"),
                   "timezone": "UTC"},
        "generated_at": args.generated_at or _iso_now(),
        "generated_at_source": "cli" if args.generated_at else "current_utc",
        "reproducibility": {
            "note": "除 generated_at 外，全部字段由输入历史产物确定；重跑相同输入 "
                    "结果一致。输入文件 SHA-256 见 repositories[].input_files。",
            "deterministic_fields": ["comparison.csv", "months.csv",
                                      "hotspots.csv", "observations.json"],
        },
        "repositories": [
            {
                "repo": r["repo"],
                "cli_label": r["cli_label"],
                "anchor": r["anchor"],
                "source": r["source"],
                "window": r["window"],
                "protocol": r["protocol"],
                "protocol_digest": r["protocol_digest"],
                "completeness": r["completeness"],
                "input_files": r["input_files"],
                "f05_summary": r["summary"],
            }
            for r in repos
        ],
        "comparison_protocol": "compare-1",
        "history_rule": "history-1",
        "protocol": shared_protocol,
        "protocol_digest": repos[0]["protocol_digest"],
        "label_dictionary": {
            "strict": "BUG_FIX / FEATURE strict-label primary; others excluded",
            "keyword_fallback": "关键词回退 PR 仅进诊断块，不计入严格 Bug 主指标",
            "categories": ["PRODUCTION", "TEST", "DOCUMENTATION",
                           "CONFIGURATION", "GENERATED", "VENDORED", "OTHER"],
        },
        "sample_units": {
            "commit": "窗口第一父链去重 SHA（committer 时间 UTC，半开窗口）",
            "touch": "(SHA, path) 去重",
            "path": "热点路径；生产路径仅统计 category=PRODUCTION",
        },
        "exclusion_rules": [
            "侧支提交不重复计入第一父链；合并提交只计一次",
            "二进制文件单列，不计入文本 churn",
            "纯改名计触达、churn=0；删除按旧路径分类",
            "缺 F05 或严格来源不可读时，严格 Bug 指标置空并附原因，不记 0",
            "跨仓只并排列示，不做函数合并、p 值或质量排名",
        ],
        "dependencies": _dep_versions(),
        "command": sys.argv,
        "summary": {
            "repo_count": len(repos),
            "total_commits": total_commits,
            "total_text_churn": total_churn,
            "observations_count": len(observations),
        },
        "limitations": [
            "本研究为描述性并排比较，样本量与窗口有限，不推断项目质量或缺陷概率。",
            "各仓目录结构、标签口径与语言分布不同，热点集中度不可直接排名；"
            "Top10 对生产路径 ≤10 的仓库会饱和为 1.0，跨仓比较请参考补充 Top3 份额。",
            "真实第二仓未完成采集时，对应结论记 NOT_RUN/BLOCKED，不以夹具冒充。",
        ],
    }

    (out_dir / "experiment.json").write_text(
        json.dumps(experiment, ensure_ascii=False, indent=2, sort_keys=True),
        encoding="utf-8")

    return experiment


def _build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="F10 真实开源仓库比较研究（离线、可复现）")
    parser.add_argument("--repo", action="append", default=[],
                        help="owner/name=历史目录（可重复，≥2）")
    parser.add_argument("--summary", action="append", default=[],
                        help="owner/name=F05 summary.json（可重复，可选）")
    parser.add_argument("--output", required=True, help="输出目录")
    parser.add_argument("--experiment-id", required=True, help="实验 ID")
    parser.add_argument("--generated-at", default="",
                        help="固定生成时间 ISO-8601 UTC（可复现）")
    return parser


def main(argv: Optional[list[str]] = None) -> int:
    parser = _build_parser()
    args = parser.parse_args(argv)

    if not args.repo:
        err = StudyError("INVALID_PARAM", "至少通过 --repo 提供两个仓库历史目录",
                         field="repo")
        print(json.dumps({"schema": SCHEMA, "data": None,
                           "error": err.to_dict()}, ensure_ascii=False))
        return EXIT_CODES[err.code]

    # summary 参数解析为 {label: summary}
    parsed_summary: dict[str, dict] = {}
    for item in args.summary:
        label, path = _parse_repo_arg(item)
        parsed_summary[label] = _load_summary(Path(path))
    args.summary = list(parsed_summary.items())

    try:
        experiment = run(args)
    except StudyError as exc:
        print(json.dumps({"schema": SCHEMA, "data": None,
                          "error": exc.to_dict()}, ensure_ascii=False))
        return EXIT_CODES[exc.code]

    print(json.dumps({
        "schema": SCHEMA,
        "data": {"experiment_id": experiment["experiment_id"],
                 "status": experiment["status"],
                 "output": str(Path(args.output).resolve()),
                 "repositories": [r["repo"] for r in experiment["repositories"]]},
        "warnings": [],
        "error": None,
    }, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
