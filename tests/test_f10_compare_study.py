"""F10 比较研究脚本测试（离线、自包含）。

用 tmp_path 直接构造 history-1 口径的 CSV/JSON 历史产物，覆盖：
正常双仓比较；窗口差 1 秒拒绝；协议/版本不一致拒绝；历史不完整拒绝；
同仓重复拒绝；分母为零输出空；生产路径少于 10 个标注；严格 Bug 与关键词
回退分列；重跑字节一致；observations 数值与 CSV 对账；缺产物与非法计数拒绝。
"""
from __future__ import annotations

import json
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "scripts"))

import compare_study as CS  # noqa: E402

WINDOW = ("2020-01-01T00:00:00Z", "2020-04-01T00:00:00Z")
ANCHOR_A = "a" * 40
ANCHOR_B = "b" * 40

DEFAULT_VERSIONS = {
    "f03": "F03/1.4", "f04": "F04/1.1", "f05": "F05/1.2",
    "stats_method": "F05-stats-3",
}


def _protocol(start: str, end: str, versions: dict | None = None) -> dict:
    return {
        "compare_protocol": "compare-1",
        "history_rule": "history-1",
        "first_parent": True,
        "time_field": "committer_date_utc",
        "rename_threshold": 50,
        "file_category_rule": "file-category-1",
        "versions": versions or DEFAULT_VERSIONS,
        "group_definition": "BUG_FIX|FEATURE strict-label primary; others excluded",
        "window_start": start,
        "window_end": end,
    }


def _default_commits() -> list[dict]:
    return [
        {"sha": "111", "first_parent": "",
         "committed_at_utc": "2020-01-05T10:00:00Z", "month": "2020-01",
         "is_merge": "no", "strict_bug": "yes"},
        {"sha": "222", "first_parent": "111",
         "committed_at_utc": "2020-01-20T10:00:00Z", "month": "2020-01",
         "is_merge": "no", "strict_bug": "no"},
        {"sha": "333", "first_parent": "222",
         "committed_at_utc": "2020-02-10T10:00:00Z", "month": "2020-02",
         "is_merge": "no", "strict_bug": "no"},
    ]


def _default_touches() -> list[dict]:
    return [
        {"sha": "111", "path": "a.py", "old_path": "", "status": "A",
         "category": "PRODUCTION", "binary": "no", "added": "2", "deleted": "0"},
        {"sha": "222", "path": "a.py", "old_path": "", "status": "M",
         "category": "PRODUCTION", "binary": "no", "added": "1", "deleted": "1"},
        {"sha": "333", "path": "b.py", "old_path": "", "status": "A",
         "category": "PRODUCTION", "binary": "no", "added": "1", "deleted": "0"},
        {"sha": "333", "path": "tests/test_x.py", "old_path": "", "status": "A",
         "category": "TEST", "binary": "no", "added": "1", "deleted": "0"},
    ]


def _default_months() -> list[dict]:
    return [
        {"month": "2020-01", "partial_month": "no", "commits": "2",
         "paths": "1", "touches": "2", "added": "3", "deleted": "1",
         "binary_count": "0", "coverage": "COMPLETE"},
        {"month": "2020-02", "partial_month": "no", "commits": "1",
         "paths": "2", "touches": "2", "added": "2", "deleted": "0",
         "binary_count": "0", "coverage": "COMPLETE"},
        {"month": "2020-03", "partial_month": "no", "commits": "0",
         "paths": "0", "touches": "0", "added": "0", "deleted": "0",
         "binary_count": "0", "coverage": "COMPLETE"},
    ]


def _default_hotspots() -> list[dict]:
    return [
        {"path": "a.py", "category": "PRODUCTION", "commit_count": "2",
         "text_churn": "4", "binary_count": "0",
         "last_commit_at": "2020-01-20T10:00:00Z"},
        {"path": "b.py", "category": "PRODUCTION", "commit_count": "1",
         "text_churn": "1", "binary_count": "0",
         "last_commit_at": "2020-02-10T10:00:00Z"},
        {"path": "tests/test_x.py", "category": "TEST", "commit_count": "1",
         "text_churn": "1", "binary_count": "0",
         "last_commit_at": "2020-02-10T10:00:00Z"},
    ]


def _default_totals() -> dict:
    return {
        "commits": 3, "merges": 0, "months": 3, "paths": 3, "touches": 4,
        "added": 5, "deleted": 1, "text_churn": 6, "binary_touches": 0,
        "binary_files_not_counted": 0,
    }


def _default_bug() -> dict:
    return {
        "available": True, "numerator": 1, "denominator": 3, "value": 33.33,
        "reason": "OK", "unit": "per_100_landings", "strict_bug_prs": [100],
    }


def _default_diag() -> dict:
    return {
        "available": True, "numerator": 2, "denominator": 3, "value": 66.67,
        "reason": "OK", "unit": "per_100_landings",
        "qualified_bug_prs": [100, 200],
    }


def build_history(dir_path: Path, repo: str, anchor: str, *,
                  window: tuple[str, str] = WINDOW, digest: str = "digest-1",
                  complete: bool = True, totals: dict | None = None,
                  bug: dict | None = None, diag: dict | None = None,
                  commits_rows: list[dict] | None = None,
                  touches_rows: list[dict] | None = None,
                  months_rows: list[dict] | None = None,
                  hotspots_rows: list[dict] | None = None,
                  versions: dict | None = None) -> Path:
    dir_path.mkdir(parents=True, exist_ok=True)
    protocol = _protocol(window[0], window[1], versions)
    history = {
        "schema": "F06-history-1",
        "repo": repo,
        "anchor": anchor,
        "window": {"start": window[0], "end": window[1]},
        "history_rule": "history-1",
        "protocol": protocol,
        "protocol_digest": digest,
        "completeness": {
            "commits_completed": True,
            "diffs_completed": complete,
            "missing_objects": [],
            "affected_metrics": [] if complete else ["touches", "hotspots"],
            "reasons": [] if complete else ["差异不完整"],
        },
        "gaps": [],
        "totals": totals or _default_totals(),
        "metrics": {
            "bugs_per_100_landings": bug if bug is not None else _default_bug(),
            CS.KEYWORD_DIAGNOSTIC_KEY: diag if diag is not None else _default_diag(),
        },
        "git_version": "git version 2.55.0",
        "source": {"collection_run": 1, "trace_run": 1, "change_run": 1},
    }
    (dir_path / "history.json").write_text(
        json.dumps(history, ensure_ascii=False, indent=2), encoding="utf-8")

    def _write(name: str, rows: list[dict], columns: list[str]) -> None:
        buf = __import__("io").StringIO()
        writer = __import__("csv").DictWriter(buf, fieldnames=columns,
                                              lineterminator="\n")
        writer.writeheader()
        for row in rows:
            writer.writerow({c: row.get(c, "") for c in columns})
        (dir_path / name).write_text(buf.getvalue(), encoding="utf-8",
                                     newline="")

    _write("commits.csv",
           commits_rows if commits_rows is not None else _default_commits(),
           ["sha", "first_parent", "committed_at_utc", "month", "is_merge",
            "strict_bug"])
    _write("touches.csv",
           touches_rows if touches_rows is not None else _default_touches(),
           ["sha", "path", "old_path", "status", "category", "binary",
            "added", "deleted"])
    _write("months.csv",
           months_rows if months_rows is not None else _default_months(),
           ["month", "partial_month", "commits", "paths", "touches", "added",
            "deleted", "binary_count", "coverage"])
    _write("hotspots.csv",
           hotspots_rows if hotspots_rows is not None else _default_hotspots(),
           ["path", "category", "commit_count", "text_churn", "binary_count",
            "last_commit_at"])
    return dir_path


def run_study(tmp_path: Path, repos: list[tuple[str, Path]], *,
              experiment_id: str = "E1", generated_at: str = "",
              extra: list[str] | None = None) -> tuple[int, dict, Path]:
    out = tmp_path / "out"
    argv = ["--output", str(out), "--experiment-id", experiment_id]
    if generated_at:
        argv += ["--generated-at", generated_at]
    for label, path in repos:
        argv += ["--repo", f"{label}={path}"]
    if extra:
        argv += extra
    code = CS.main(argv)
    envelope = {"schema": CS.SCHEMA, "data": None, "error": None}
    return code, envelope, out


def _read_comparison(out: Path) -> list[dict]:
    return CS.read_csv(out / "comparison.csv")


# ---------------------------------------------------------------------------


def test_normal_two_repos_passes(tmp_path):
    a = build_history(tmp_path / "httpx", "encode/httpx", ANCHOR_A)
    b = build_history(tmp_path / "requests", "psf/requests", ANCHOR_B,
                      digest="digest-1")
    code, _, out = run_study(tmp_path, [("encode/httpx", a),
                                         ("psf/requests", b)],
                             generated_at="2026-12-20T00:00:00Z")
    assert code == 0

    rows = {r["repo"]: r for r in _read_comparison(out)}
    assert set(rows) == {"encode/httpx", "psf/requests"}
    row = rows["encode/httpx"]
    assert row["commits"] == "3"
    assert row["text_churn"] == "6"
    assert row["per_commit_text_churn"] == "2.0"
    assert row["production_path_count"] == "2"
    assert row["production_path_count_lt_ten"] == "yes"
    assert row["production_top10_touches"] == "3"
    assert row["production_all_touches"] == "3"
    assert row["production_hotspot_concentration"] == "1.0"
    # 补充 Top3 份额：夹具仅 2 个生产路径（不足 3），触达样本偏小
    assert row["production_path_count_lt_three"] == "yes"
    assert row["production_top3_touches"] == "3"
    assert row["production_top3_concentration"] == "1.0"
    assert "不足 3" in row["production_top3_note"]
    assert "样本偏小" in row["production_top3_note"]
    # 严格标签与关键词回退分列
    assert row["bug_strict_value"] == "33.33"
    assert row["bug_strict_numerator"] == "1"
    assert row["bug_keyword_value"] == "66.67"
    assert row["bug_keyword_numerator"] == "2"

    months = CS.read_csv(out / "months.csv")
    assert len(months) == 6
    hotspots = CS.read_csv(out / "hotspots.csv")
    assert len(hotspots) == 6
    prod = [h for h in hotspots if h["category"] == "PRODUCTION"]
    assert {h["in_top10_production"] for h in prod} == {"yes"}
    assert {h["rank_production"] for h in prod} == {"1", "2"}

    experiment = json.loads((out / "experiment.json").read_text(encoding="utf-8"))
    assert experiment["schema"] == CS.SCHEMA
    assert experiment["status"] == "OK"
    assert experiment["window"] == {"start": WINDOW[0], "end": WINDOW[1],
                                    "timezone": "UTC"}
    assert len(experiment["repositories"]) == 2
    for repo_meta in experiment["repositories"]:
        assert repo_meta["anchor"]
        assert repo_meta["protocol_digest"]
        for name, meta in repo_meta["input_files"].items():
            assert len(meta["sha256"]) == 64


def test_window_off_by_one_second_rejected(tmp_path):
    a = build_history(tmp_path / "httpx", "encode/httpx", ANCHOR_A)
    b = build_history(tmp_path / "requests", "psf/requests", ANCHOR_B,
                      window=(WINDOW[0], "2020-04-01T00:00:01Z"))
    code, _, _ = run_study(tmp_path, [("encode/httpx", a),
                                      ("psf/requests", b)])
    assert code == CS.EXIT_CODES["INCOMPATIBLE_WINDOW"]


def test_protocol_mismatch_rejected(tmp_path):
    a = build_history(tmp_path / "httpx", "encode/httpx", ANCHOR_A)
    b = build_history(tmp_path / "requests", "psf/requests", ANCHOR_B,
                      digest="digest-2",
                      versions={**DEFAULT_VERSIONS, "f05": "F05/1.3"})
    code, _, _ = run_study(tmp_path, [("encode/httpx", a),
                                      ("psf/requests", b)])
    assert code == CS.EXIT_CODES["INCOMPATIBLE_PROTOCOL"]


def test_history_incomplete_rejected(tmp_path):
    a = build_history(tmp_path / "httpx", "encode/httpx", ANCHOR_A)
    b = build_history(tmp_path / "requests", "psf/requests", ANCHOR_B,
                      complete=False)
    code, _, _ = run_study(tmp_path, [("encode/httpx", a),
                                      ("psf/requests", b)])
    assert code == CS.EXIT_CODES["HISTORY_INCOMPLETE"]


def test_duplicate_repository_rejected(tmp_path):
    a = build_history(tmp_path / "repo1", "encode/httpx", ANCHOR_A)
    b = build_history(tmp_path / "repo2", "encode/httpx", ANCHOR_B)
    code, _, _ = run_study(tmp_path, [("encode/httpx", a),
                                      ("encode/httpx", b)])
    assert code == CS.EXIT_CODES["DUPLICATE_REPOSITORY"]


def test_single_repo_invalid_param(tmp_path):
    a = build_history(tmp_path / "httpx", "encode/httpx", ANCHOR_A)
    code, _, _ = run_study(tmp_path, [("encode/httpx", a)])
    assert code == CS.EXIT_CODES["INVALID_PARAM"]


def test_missing_history_file_rejected(tmp_path):
    a = build_history(tmp_path / "httpx", "encode/httpx", ANCHOR_A)
    b = build_history(tmp_path / "requests", "psf/requests", ANCHOR_B)
    (b / "months.csv").unlink()
    code, _, _ = run_study(tmp_path, [("encode/httpx", a),
                                      ("psf/requests", b)])
    assert code == CS.EXIT_CODES["HISTORY_MISSING"]


def test_illegal_count_rejected(tmp_path):
    a = build_history(tmp_path / "httpx", "encode/httpx", ANCHOR_A)
    bad_totals = _default_totals()
    bad_totals["commits"] = 4  # 与 commits.csv 去重数 3 不一致
    b = build_history(tmp_path / "requests", "psf/requests", ANCHOR_B,
                      totals=bad_totals)
    code, _, _ = run_study(tmp_path, [("encode/httpx", a),
                                      ("psf/requests", b)])
    assert code == CS.EXIT_CODES["ILLEGAL_COUNT"]


def test_zero_denominator_outputs_blank(tmp_path):
    empty_commits: list[dict] = []
    empty_touches: list[dict] = []
    empty_months = [
        {"month": "2020-01", "partial_month": "no", "commits": "0",
         "paths": "0", "touches": "0", "added": "0", "deleted": "0",
         "binary_count": "0", "coverage": "COMPLETE"},
        {"month": "2020-02", "partial_month": "no", "commits": "0",
         "paths": "0", "touches": "0", "added": "0", "deleted": "0",
         "binary_count": "0", "coverage": "COMPLETE"},
        {"month": "2020-03", "partial_month": "no", "commits": "0",
         "paths": "0", "touches": "0", "added": "0", "deleted": "0",
         "binary_count": "0", "coverage": "COMPLETE"},
    ]
    empty_hotspots: list[dict] = []
    empty_totals = {
        "commits": 0, "merges": 0, "months": 3, "paths": 0, "touches": 0,
        "added": 0, "deleted": 0, "text_churn": 0, "binary_touches": 0,
        "binary_files_not_counted": 0,
    }
    zero_bug = {
        "available": False, "numerator": None, "denominator": 0,
        "value": None, "reason": "ZERO_DENOMINATOR",
        "unit": "per_100_landings", "strict_bug_prs": [],
    }
    zero_diag = {
        "available": False, "numerator": None, "denominator": 0,
        "value": None, "reason": "ZERO_DENOMINATOR",
        "unit": "per_100_landings", "qualified_bug_prs": [],
    }
    a = build_history(tmp_path / "httpx", "encode/httpx", ANCHOR_A)
    b = build_history(tmp_path / "empty", "tmp/empty", ANCHOR_B,
                      totals=empty_totals, bug=zero_bug, diag=zero_diag,
                      commits_rows=empty_commits, touches_rows=empty_touches,
                      months_rows=empty_months, hotspots_rows=empty_hotspots)
    code, _, out = run_study(tmp_path, [("encode/httpx", a),
                                        ("tmp/empty", b)])
    assert code == 0
    rows = {r["repo"]: r for r in _read_comparison(out)}
    empty = rows["tmp/empty"]
    assert empty["commits"] == "0"
    assert empty["per_commit_text_churn"] == ""
    assert empty["production_path_count"] == "0"
    assert empty["production_all_touches"] == "0"
    assert empty["production_hotspot_concentration"] == ""
    assert empty["production_top3_touches"] == "0"
    assert empty["production_top3_concentration"] == ""
    assert empty["production_path_count_lt_three"] == "yes"
    assert empty["bug_strict_available"] == "no"
    assert empty["bug_strict_reason"] == "ZERO_DENOMINATOR"
    assert empty["bug_strict_value"] == ""
    assert empty["bug_keyword_available"] == "no"
    empty_obs = [o for o in json.loads(
        (out / "observations.json").read_text(encoding="utf-8")
    )["observations"] if o["evidence"]["repo"] == "tmp/empty"]
    assert empty_obs
    for o in empty_obs:
        if "落地密度" in o["statement"]:
            assert "覆盖率" not in o["statement"]


def test_strict_and_keyword_not_merged(tmp_path):
    a = build_history(tmp_path / "httpx", "encode/httpx", ANCHOR_A)
    b = build_history(tmp_path / "requests", "psf/requests", ANCHOR_B)
    code, _, out = run_study(tmp_path, [("encode/httpx", a),
                                        ("psf/requests", b)])
    assert code == 0
    rows = _read_comparison(out)
    for row in rows:
        assert row["bug_strict_numerator"] != row["bug_keyword_numerator"]
        assert row["bug_strict_value"] != row["bug_keyword_value"]
    obs = json.loads((out / "observations.json").read_text(encoding="utf-8"))
    strict_obs = [o for o in obs["observations"]
                  if "严格 Bug 落地密度" in o["statement"]]
    assert strict_obs
    for o in strict_obs:
        assert o["numerator"] is not None
        # 口径纠正：落地密度指标不得再误用“覆盖率”措辞
        assert "覆盖率" not in o["statement"]


def test_top3_concentration_supplementary(tmp_path):
    rich_hotspots = [
        {"path": "p1.py", "category": "PRODUCTION", "commit_count": "10",
         "text_churn": "20", "binary_count": "0",
         "last_commit_at": "2020-01-20T10:00:00Z"},
        {"path": "p2.py", "category": "PRODUCTION", "commit_count": "8",
         "text_churn": "16", "binary_count": "0",
         "last_commit_at": "2020-01-20T10:00:00Z"},
        {"path": "p3.py", "category": "PRODUCTION", "commit_count": "6",
         "text_churn": "12", "binary_count": "0",
         "last_commit_at": "2020-01-20T10:00:00Z"},
        {"path": "p4.py", "category": "PRODUCTION", "commit_count": "2",
         "text_churn": "4", "binary_count": "0",
         "last_commit_at": "2020-01-20T10:00:00Z"},
    ]
    a = build_history(tmp_path / "httpx", "encode/httpx", ANCHOR_A,
                      hotspots_rows=rich_hotspots)
    b = build_history(tmp_path / "requests", "psf/requests", ANCHOR_B,
                      digest="digest-1", hotspots_rows=rich_hotspots)
    code, _, out = run_study(tmp_path, [("encode/httpx", a),
                                        ("psf/requests", b)])
    assert code == 0
    rows = {r["repo"]: r for r in _read_comparison(out)}
    row = rows["encode/httpx"]
    assert row["production_path_count"] == "4"
    assert row["production_path_count_lt_three"] == "no"
    # Top10 对 4 个路径饱和为 1.0；Top3 = (10+8+6)/26 = 0.9231
    assert row["production_top10_touches"] == "26"
    assert row["production_hotspot_concentration"] == "1.0"
    assert row["production_top3_touches"] == "24"
    assert row["production_top3_concentration"] == "0.9231"
    assert row["production_top3_note"] == ""

    obs = json.loads((out / "observations.json").read_text(encoding="utf-8"))
    top3_obs = [o for o in obs["observations"]
                if "production_top3_touches" in o["evidence"]["fields"]]
    assert len(top3_obs) == 2
    for o in top3_obs:
        assert o["numerator"] == 24
        assert o["denominator"] == 26


def test_rerun_byte_identical(tmp_path):
    a = build_history(tmp_path / "httpx", "encode/httpx", ANCHOR_A)
    b = build_history(tmp_path / "requests", "psf/requests", ANCHOR_B)
    repos = [("encode/httpx", a), ("psf/requests", b)]

    code1, _, out1 = run_study(tmp_path / "run1", repos,
                               generated_at="2026-12-20T00:00:00Z")
    code2, _, out2 = run_study(tmp_path / "run2", repos,
                               generated_at="2026-12-20T00:00:00Z")
    assert code1 == 0 and code2 == 0
    for name in ("experiment.json", "comparison.csv", "months.csv",
                 "hotspots.csv", "observations.json"):
        assert (out1 / name).read_bytes() == (out2 / name).read_bytes(), name

    # 不固定时间时，仅 generated_at 允许不同，其余字节一致
    code3, _, out3 = run_study(tmp_path / "run3", repos)
    assert code3 == 0
    exp1 = json.loads((out1 / "experiment.json").read_text(encoding="utf-8"))
    exp3 = json.loads((out3 / "experiment.json").read_text(encoding="utf-8"))
    exp1.pop("generated_at")
    exp3.pop("generated_at")
    exp1.pop("generated_at_source")
    exp3.pop("generated_at_source")
    assert exp1 == exp3
    for name in ("comparison.csv", "months.csv", "hotspots.csv",
                 "observations.json"):
        assert (out1 / name).read_bytes() == (out3 / name).read_bytes(), name


def test_observations_reconcile_with_csv(tmp_path):
    a = build_history(tmp_path / "httpx", "encode/httpx", ANCHOR_A)
    b = build_history(tmp_path / "requests", "psf/requests", ANCHOR_B)
    code, _, out = run_study(tmp_path, [("encode/httpx", a),
                                        ("psf/requests", b)])
    assert code == 0
    rows = {r["repo"]: r for r in _read_comparison(out)}
    obs = json.loads((out / "observations.json").read_text(encoding="utf-8"))
    assert len(obs["observations"]) >= 3

    for o in obs["observations"]:
        evidence = o["evidence"]
        if evidence["file"] != "comparison.csv":
            continue
        row = rows[evidence["repo"]]
        fields = evidence["fields"]
        if "text_churn" in fields:
            assert o["numerator"] == int(row["text_churn"])
            assert o["denominator"] == int(row["commits"])
        if "production_top3_touches" in fields:
            assert o["numerator"] == int(row["production_top3_touches"])
            assert o["denominator"] == int(row["production_all_touches"])
        elif "production_top10_touches" in fields:
            assert o["numerator"] == int(row["production_top10_touches"])
            assert o["denominator"] == int(row["production_all_touches"])
        if "bug_strict_numerator" in fields:
            assert o["numerator"] == int(row["bug_strict_numerator"])
            assert o["denominator"] == int(row["bug_strict_denominator"])
