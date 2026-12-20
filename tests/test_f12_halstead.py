"""F12 C3：函数级 Halstead（Volume / Difficulty / Effort）与文件级 Maintainability Index。

覆盖：
- Halstead 三指标与 radon h_visit 口径一致，Volume = N·log2(h)；不可估返回 null + reason；
- 文件级 MI（radon mi_visit，归一化 0–100）+ mi_rank；非 Python / AST 失败 → null；
- 案例文档序列化补 Halstead / MI 字段，契约校验通过；
- #758 详情页渲染 Halstead 行与文件级 MI 行；#1032 非 Python 显示“不可估”而非 0。

纯离线：不联网、不读 var/ 历史产物；页面断言走 Django 测试客户端。
"""
from __future__ import annotations

import csv
import json
import math
import os
import subprocess
from pathlib import Path

import pytest
from django.test import Client

from core import case_metrics
from core.case_export import build_document, validate_case_document

FIXED_ENV = {
    "GIT_AUTHOR_NAME": "tester",
    "GIT_AUTHOR_EMAIL": "t@example.com",
    "GIT_COMMITTER_NAME": "tester",
    "GIT_COMMITTER_EMAIL": "t@example.com",
    "GIT_AUTHOR_DATE": "2020-01-01T00:00:00Z",
    "GIT_COMMITTER_DATE": "2020-01-01T00:00:00Z",
}

PY_SOURCE_BEFORE = (
    "def add(a, b):\n"
    "    c = a + b\n"
    "    if c > 0:\n"
    "        return c\n"
    "    return 0\n"
)
PY_SOURCE_AFTER = (
    "def add(a, b):\n"
    "    c = a + b\n"
    "    if c > 0:\n"
    "        return c\n"
    "    if c < -1:\n"
    "        return -c\n"
    "    return 0\n"
)


# --------------------------------------------------------------------------- #
# 本地只读 Git 夹具（与 test_f12_cases 同模式）
# --------------------------------------------------------------------------- #

def _git_init(repo: Path) -> dict:
    repo.mkdir(parents=True, exist_ok=True)
    env = dict(os.environ)
    env.update(FIXED_ENV)
    subprocess.run(["git", "init", "-q", str(repo)], check=True,
                   env=env, capture_output=True)
    return env


def _commit(repo: Path, env: dict, files: dict, msg: str) -> str:
    for name, content in files.items():
        p = repo / name
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(content, encoding="utf-8")
    subprocess.run(["git", "-C", str(repo), "add", "-A"], check=True,
                   env=env, capture_output=True)
    subprocess.run(
        ["git", "-C", str(repo), "-c", "commit.gpgsign=false", "commit",
         "-m", msg], check=True, env=env, capture_output=True)
    out = subprocess.run(
        ["git", "-C", str(repo), "rev-parse", "HEAD"], check=True,
        capture_output=True, text=True)
    return out.stdout.strip()


def _write_f04(root: Path, changesets: list, files: list) -> None:
    root.mkdir(parents=True, exist_ok=True)
    cs_cols = ["pr", "issue_numbers", "base_sha", "head_sha", "merge_strategy",
               "landed_commits", "production_churn", "test_churn", "other_churn"]
    with (root / "changesets.csv").open("w", encoding="utf-8", newline="") as fh:
        w = csv.DictWriter(fh, fieldnames=cs_cols)
        w.writeheader()
        for row in changesets:
            w.writerow({k: row.get(k, "") for k in cs_cols})
    f_cols = ["pr", "path", "old_path", "change_type", "file_category",
              "before_sha", "after_sha", "added_lines", "deleted_lines",
              "before_loc", "after_loc", "before_sloc", "after_sloc",
              "before_max_block_cc", "before_max_function_cc", "analysis_status",
              "failure_reason"]
    with (root / "files.csv").open("w", encoding="utf-8", newline="") as fh:
        w = csv.DictWriter(fh, fieldnames=f_cols)
        w.writeheader()
        for row in files:
            w.writerow({k: row.get(k, "") for k in f_cols})
    (root / "summary.json").write_text(json.dumps({
        "repository": "encode/httpx", "trace_run": 12, "collection_run": 7,
        "git_anchor_sha": None,
        "window_start": "2020-01-01T00:00:00Z",
        "window_end": "2020-04-01T00:00:00Z",
    }), encoding="utf-8")


def _make_doc(tmp_path: Path, repo: Path, env: dict, changesets: list,
              files: list, anchor: str, cases=None):
    changes_dir = tmp_path / "f04"
    _write_f04(changes_dir, changesets, files)
    return build_document(
        changes_dir=changes_dir, trace_dir=None, git_path=str(repo),
        repo="encode/httpx", anchor_sha=anchor, cases=cases,
        origin="REAL", generated_from={"trace_run": 12, "collection_run": 7})


def _row(pr, path, old_path, change_type, category, added, deleted,
         base, head, status="OK"):
    return {"pr": pr, "path": path, "old_path": old_path or "",
            "change_type": change_type, "file_category": category,
            "before_sha": base, "after_sha": head, "added_lines": added,
            "deleted_lines": deleted, "analysis_status": status}


# --------------------------------------------------------------------------- #
# 单元：Halstead 公式与口径
# --------------------------------------------------------------------------- #

def test_halstead_matches_radon_volume_difficulty_effort():
    h = case_metrics.halstead_of(PY_SOURCE_BEFORE)
    from radon.metrics import h_visit
    rep = h_visit(PY_SOURCE_BEFORE).total
    assert h["reason"] == ""
    assert h["volume"] == round(rep.volume, 2)
    assert h["difficulty"] == round(rep.difficulty, 2)
    assert h["effort"] == round(rep.effort, 2)
    # Volume = N * log2(h)，N = N1 + N2，h = h1 + h2
    n = rep.N1 + rep.N2
    h_vocab = rep.h1 + rep.h2
    if h_vocab != 0:
        assert abs(rep.volume - n * math.log2(h_vocab)) < 1e-9
    # Difficulty = h1/2 * N2/h2；Effort = D * V
    difficulty = (rep.h1 * rep.N2) / float(2 * rep.h2) if rep.h2 != 0 else 0
    assert abs(rep.difficulty - difficulty) < 1e-9
    assert abs(rep.effort - rep.difficulty * rep.volume) < 1e-9


def test_halstead_empty_source_null_not_zero():
    h = case_metrics.halstead_of("")
    assert h == {"volume": None, "difficulty": None, "effort": None,
                 "reason": case_metrics.REASON_EMPTY_SOURCE}
    h2 = case_metrics.halstead_of("   \n")
    assert h2["volume"] is None and h2["difficulty"] is None
    assert h2["effort"] is None


def test_halstead_invalid_python_null_with_reason():
    h = case_metrics.halstead_of("def f(:\n")
    assert h["volume"] is None and h["difficulty"] is None
    assert h["effort"] is None
    assert h["reason"].startswith(case_metrics.REASON_HALSTEAD_UNAVAILABLE)


# --------------------------------------------------------------------------- #
# 单元：文件级 MI
# --------------------------------------------------------------------------- #

def test_maintainability_file_level_normalized():
    fm = case_metrics.analyze_source(PY_SOURCE_BEFORE, "mod.py")
    assert fm.mi is not None
    assert fm.mi["reason"] == ""
    assert 0.0 <= fm.mi["mi"] <= 100.0
    assert fm.mi["mi_rank"] in ("A", "B", "C")


def test_non_python_mi_null_but_loc_kept():
    fm = case_metrics.analyze_source("# title\n\nbody\n", "docs/advanced.md")
    assert fm.loc == 3
    assert fm.mi == {"mi": None, "mi_rank": None,
                     "reason": case_metrics.REASON_NOT_PYTHON}
    assert fm.control is None and fm.max_nesting is None


def test_ast_error_mi_null():
    fm = case_metrics.analyze_source("def f(:\n", "mod.py")
    assert fm.analysis_status == case_metrics.STATUS_AST_ERROR
    assert fm.mi["mi"] is None and fm.mi["mi_rank"] is None
    assert fm.mi["reason"] == case_metrics.REASON_AST_ERROR


def test_function_metrics_carry_halstead():
    fm = case_metrics.analyze_source(PY_SOURCE_BEFORE, "mod.py")
    assert fm.functions, "应解析出函数"
    fn = fm.functions[0]
    assert fn["halstead"]["reason"] == ""
    assert fn["halstead"]["volume"] is not None
    assert fn["halstead"]["difficulty"] is not None
    assert fn["halstead"]["effort"] is not None


def test_pair_delta_halstead_and_mi():
    before = case_metrics.analyze_source(PY_SOURCE_BEFORE, "mod.py")
    after = case_metrics.analyze_source(PY_SOURCE_AFTER, "mod.py")
    b_fn = dict(before.functions[0])
    a_fn = dict(after.functions[0])
    delta = case_metrics.pair_delta(b_fn, a_fn)
    assert delta["halstead"]["volume"] is not None
    assert delta["halstead"]["difficulty"] is not None
    assert delta["halstead"]["effort"] is not None
    # 文件级 MI 子 delta
    f_delta = case_metrics.pair_delta(
        {"loc": before.loc, "sloc": before.sloc, "control": before.control,
         "mi": before.mi},
        {"loc": after.loc, "sloc": after.sloc, "control": after.control,
         "mi": after.mi})
    assert f_delta["maintainability"]["mi"] is not None


# --------------------------------------------------------------------------- #
# 序列化：案例文档补字段 + 契约校验
# --------------------------------------------------------------------------- #

def test_document_serializes_halstead_and_mi(tmp_path):
    repo = tmp_path / "repo"
    env = _git_init(repo)
    base = _commit(repo, env, {"httpx/a.py": PY_SOURCE_BEFORE}, "base")
    head = _commit(repo, env, {"httpx/a.py": PY_SOURCE_AFTER}, "head")

    changeset = {"pr": 758, "issue_numbers": "756", "base_sha": base,
                 "head_sha": head, "merge_strategy": "SQUASH",
                 "landed_commits": head, "production_churn": 1}
    row = _row(758, "httpx/a.py", "", "MODIFIED", "PRODUCTION", 1, 0, base, head)
    doc = _make_doc(tmp_path, repo, env, [changeset], [row], anchor=head)

    entry = doc["cases"][0]["files"][0]
    # 文件级 MI 落在 side
    assert entry["before"]["mi"]["mi"] is not None
    assert entry["after"]["mi"]["mi"] is not None
    assert entry["before"]["mi"]["mi_rank"] in ("A", "B", "C")
    # 函数级 Halstead 落在配对 before/after
    pair = entry["pair"]
    for side in ("before", "after"):
        hal = pair[side]["halstead"]
        assert hal["reason"] == ""
        assert hal["volume"] is not None
        assert hal["difficulty"] is not None
        assert hal["effort"] is not None
    # 子 delta 存在
    assert pair["delta"]["halstead"]["volume"] is not None
    assert entry["delta"]["maintainability"]["mi"] is not None
    # 契约校验通过（只增字段，向后兼容）
    validate_case_document(doc)


def test_document_non_python_mi_null_not_zero(tmp_path):
    repo = tmp_path / "repo"
    env = _git_init(repo)
    base = _commit(repo, env, {"docs/advanced.md": "# title\n\nbody\n"}, "base")
    head = _commit(repo, env, {"docs/advanced.md": "# title\n\nbody line\n"}, "head")
    changeset = {"pr": 1032, "issue_numbers": "777", "base_sha": base,
                 "head_sha": head, "merge_strategy": "SQUASH",
                 "landed_commits": head, "production_churn": 0}
    row = _row(1032, "docs/advanced.md", "", "MODIFIED", "DOCUMENTATION",
               1, 0, base, head)
    doc = _make_doc(tmp_path, repo, env, [changeset], [row], anchor=head)
    entry = doc["cases"][0]["files"][0]
    assert entry["before"]["loc"] == 3
    assert entry["before"]["mi"]["mi"] is None
    assert entry["before"]["mi"]["mi_rank"] is None
    assert entry["before"]["mi"]["reason"] == "NOT_PYTHON"
    validate_case_document(doc)


# --------------------------------------------------------------------------- #
# 页面：#758 两行渲染 / #1032 不可估
# --------------------------------------------------------------------------- #

@pytest.fixture
def real_gw(tmp_path, settings, db):
    from analysis.services import snapshots as snapshot_service
    from analysis.services import gateway
    settings.PYREPO_SNAPSHOT_DIR = tmp_path / "snapshots"
    for case in ("normal", "normal-peer", "empty", "partial", "gamma"):
        snapshot_service.register_from_fixture(case)
    gateway.set_gateway(gateway.RealGateway())
    yield
    gateway.reset_gateway()


def _sid(gateway, repo: str) -> str:
    env = gateway.list_snapshots(repo=repo)
    assert env["error"] is None
    return env["data"]["items"][0]["snapshot_id"]


def test_case_758_renders_halstead_and_mi_rows(real_gw):
    from analysis.services import gateway
    sid = _sid(gateway, "fixture/alpha")
    resp = Client().get(f"/app/snapshots/{sid}/cases/758/")
    assert resp.status_code == 200
    html = resp.content.decode()
    # 文件级 MI 行（表头 + 前后数值）
    assert "MI（0–100）" in html
    assert "84.49" in html
    # 函数级 Halstead 行（表头 V/D/E）
    assert "Halstead V" in html
    assert "Halstead D" in html
    assert "Halstead E" in html
    # 夹具代表性片段 Halstead 值
    assert "2.0" in html and "0.5" in html and "1.0" in html
    # 既有断言不回归
    assert "DeflateDecoder.decode" in html
    assert "ΔCC 1" in html and "ΔLOC 5" in html


def test_case_1032_mi_unavailable_not_zero(real_gw):
    from analysis.services import gateway
    sid = _sid(gateway, "fixture/alpha")
    resp = Client().get(f"/app/snapshots/{sid}/cases/1032/")
    assert resp.status_code == 200
    html = resp.content.decode()
    assert "不可估" in html
    # 非 Python：MI 两侧均不可估，不得出现补零
    assert "NOT_PYTHON" in html
