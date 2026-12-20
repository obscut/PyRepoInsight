"""P0-01 锚点与仓库元数据一致性回归测试（case_export 命令 + core/case_export）。

覆盖验收场景：
a. actual == expected 且本地 Git 可解析 → 正常导出；
b. expected 为本地存在的错误 SHA → 拒绝真实度量（CommandError，不产出 REAL 文档）；
c. expected 为本地不存在的 SHA → 拒绝真实度量；
d. F04 summary.json 缺 git_anchor_sha → 标记锚点缺失并失败；
e. F04 summary.json 缺 repository → 不得自动归属 encode/httpx；
f. 未指定 --expect-anchor → 用冻结事实锚点并在本地 Git 验证；
附加：事实锚点不可解析、期望锚点格式非法、三值在报告中分别留痕。

离线自包含：tmp_path 内 git init，不写主目录真实库或既有快照目录。
"""
from __future__ import annotations

import csv
import json
import os
import subprocess
from pathlib import Path

import pytest
from django.core.management import call_command
from django.core.management.base import CommandError

from core.case_export import AnchorValidationError, evaluate_anchor

FIXED_ENV = {
    "GIT_AUTHOR_NAME": "tester",
    "GIT_AUTHOR_EMAIL": "t@example.com",
    "GIT_COMMITTER_NAME": "tester",
    "GIT_COMMITTER_EMAIL": "t@example.com",
    "GIT_AUTHOR_DATE": "2020-01-01T00:00:00Z",
    "GIT_COMMITTER_DATE": "2020-01-01T00:00:00Z",
}

REPO = "encode/httpx"
MISSING_SHA = "0" * 40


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


def _write_f04(changes_dir: Path, summary: dict, changesets: list,
               files: list) -> None:
    changes_dir.mkdir(parents=True, exist_ok=True)
    cs_cols = ["pr", "issue_numbers", "base_sha", "head_sha", "merge_strategy",
               "landed_commits", "production_churn", "test_churn",
               "other_churn"]
    with (changes_dir / "changesets.csv").open("w", encoding="utf-8", newline="") as fh:
        w = csv.DictWriter(fh, fieldnames=cs_cols)
        w.writeheader()
        for row in changesets:
            w.writerow({k: row.get(k, "") for k in cs_cols})
    f_cols = ["pr", "path", "old_path", "change_type", "file_category",
              "before_sha", "after_sha", "added_lines", "deleted_lines",
              "before_loc", "after_loc", "before_sloc", "after_sloc",
              "before_max_block_cc", "before_max_function_cc", "analysis_status",
              "failure_reason"]
    with (changes_dir / "files.csv").open("w", encoding="utf-8", newline="") as fh:
        w = csv.DictWriter(fh, fieldnames=f_cols)
        w.writeheader()
        for row in files:
            w.writerow({k: row.get(k, "") for k in f_cols})
    summary = dict(summary)
    summary.setdefault("window_start", "2020-01-01T00:00:00Z")
    summary.setdefault("window_end", "2020-04-01T00:00:00Z")
    (changes_dir / "summary.json").write_text(
        json.dumps(summary), encoding="utf-8")


def _row(pr, path, old_path, change_type, category, added, deleted,
         base, head):
    return {"pr": pr, "path": path, "old_path": old_path or "",
            "change_type": change_type, "file_category": category,
            "before_sha": base, "after_sha": head, "added_lines": added,
            "deleted_lines": deleted, "analysis_status": "OK"}


def _scenario_repo(tmp_path: Path):
    """构建含一次修改提交的本地仓库，返回 (repo_dir, env, base, head)。"""
    repo = tmp_path / "repo"
    env = _git_init(repo)
    base = _commit(repo, env, {"httpx/a.py": "def f(x):\n"
                                "    if x:\n"
                                "        return 1\n"
                                "    return 2\n"}, "base")
    head = _commit(repo, env, {"httpx/a.py": "def f(x):\n"
                               "    if x:\n"
                               "        return 1\n"
                               "    if x > 2:\n"
                               "        return 3\n"
                               "    return 2\n"}, "head")
    return repo, env, base, head


def _changesets(base: str, head: str) -> list:
    return [{"pr": 758, "issue_numbers": "756", "base_sha": base,
             "head_sha": head, "merge_strategy": "SQUASH",
             "landed_commits": head, "production_churn": 1}]


def _files(base: str, head: str) -> list:
    return [_row(758, "httpx/a.py", "", "MODIFIED", "PRODUCTION", 1, 0,
                 base, head)]


def _run_command(tmp_path: Path, repo_dir: str, changes_dir: Path,
                expect_anchor=None, origin="REAL") -> dict:
    out_dir = tmp_path / "out"
    kwargs = dict(repo_dir=repo_dir, changes_dir=str(changes_dir),
                  output=str(out_dir), origin=origin)
    if expect_anchor is not None:
        kwargs["expect_anchor"] = expect_anchor
    call_command("case_export", **kwargs)
    return {"out_dir": out_dir,
            "cases": json.loads((out_dir / "cases.json").read_text("utf-8")),
            "experiment": json.loads(
                (out_dir / "experiment.json").read_text("utf-8"))}


# --------------------------------------------------------------------------- #
# a. actual == expected 且本地 Git 可解析 → 正常导出
# --------------------------------------------------------------------------- #
def test_scenario_a_anchor_match_passes(tmp_path):
    repo, env, base, head = _scenario_repo(tmp_path)
    summary = {"repository": REPO, "git_anchor_sha": head,
               "trace_run": 12, "collection_run": 7, "change_run": 6}
    changes_dir = tmp_path / "f04"
    _write_f04(changes_dir, summary, _changesets(base, head), _files(base, head))

    result = _run_command(tmp_path, str(repo), changes_dir, expect_anchor=head)
    doc = result["cases"]
    assert doc["repo"] == REPO
    anchor = doc["anchor"]
    assert anchor["status"] == "OK"
    assert anchor["actual"] == head
    assert anchor["expected"] == head
    assert anchor["resolved"] == head
    case = doc["cases"][0]
    assert case["files"], "通过校验时应输出真实文件度量"
    assert case["summary"]["missing"] == []
    assert result["experiment"]["data_source"]["repository"] == REPO


# --------------------------------------------------------------------------- #
# b. expected 为本地存在的错误 SHA → 拒绝真实度量
# --------------------------------------------------------------------------- #
def test_scenario_b_expected_existing_wrong_sha_rejected(tmp_path):
    repo, env, base, head = _scenario_repo(tmp_path)
    summary = {"repository": REPO, "git_anchor_sha": head,
               "trace_run": 12, "collection_run": 7, "change_run": 6}
    changes_dir = tmp_path / "f04"
    _write_f04(changes_dir, summary, _changesets(base, head), _files(base, head))

    out_dir = tmp_path / "out"
    with pytest.raises(CommandError) as exc:
        call_command("case_export", repo_dir=str(repo),
                     changes_dir=str(changes_dir), output=str(out_dir),
                     expect_anchor=base)  # base 存在于本地 Git，但与事实锚点不符
    assert "ANCHOR_MISMATCH" in str(exc.value)
    experiment = json.loads((out_dir / "experiment.json").read_text("utf-8"))
    assert experiment["status"] == "FAILURE"
    assert experiment["failure"]["code"] == "ANCHOR_MISMATCH"
    assert experiment["publish"]["attempted"] is False
    assert not (out_dir / "cases.json").exists(), "失败时不得产出 REAL 案例文档"


# --------------------------------------------------------------------------- #
# c. expected 为本地不存在的 SHA → 拒绝真实度量
# --------------------------------------------------------------------------- #
def test_scenario_c_expected_nonexistent_sha_rejected(tmp_path):
    repo, env, base, head = _scenario_repo(tmp_path)
    summary = {"repository": REPO, "git_anchor_sha": head,
               "trace_run": 12, "collection_run": 7, "change_run": 6}
    changes_dir = tmp_path / "f04"
    _write_f04(changes_dir, summary, _changesets(base, head), _files(base, head))

    out_dir = tmp_path / "out"
    with pytest.raises(CommandError) as exc:
        call_command("case_export", repo_dir=str(repo),
                     changes_dir=str(changes_dir), output=str(out_dir),
                     expect_anchor=MISSING_SHA)
    assert "EXPECTED_ANCHOR_UNRESOLVABLE" in str(exc.value)
    experiment = json.loads((out_dir / "experiment.json").read_text("utf-8"))
    assert experiment["failure"]["code"] == "EXPECTED_ANCHOR_UNRESOLVABLE"
    assert not (out_dir / "cases.json").exists()


# --------------------------------------------------------------------------- #
# d. F04 summary.json 缺 git_anchor_sha → 标记锚点缺失并失败
# --------------------------------------------------------------------------- #
def test_scenario_d_missing_anchor_rejected(tmp_path):
    repo, env, base, head = _scenario_repo(tmp_path)
    summary = {"repository": REPO, "trace_run": 12,
               "collection_run": 7, "change_run": 6}
    changes_dir = tmp_path / "f04"
    _write_f04(changes_dir, summary, _changesets(base, head), _files(base, head))

    out_dir = tmp_path / "out"
    with pytest.raises(CommandError) as exc:
        call_command("case_export", repo_dir=str(repo),
                     changes_dir=str(changes_dir), output=str(out_dir))
    assert "ANCHOR_MISSING" in str(exc.value)
    experiment = json.loads((out_dir / "experiment.json").read_text("utf-8"))
    assert experiment["failure"]["code"] == "ANCHOR_MISSING"
    assert experiment["data_source"]["anchor"]["status"] == "ANCHOR_MISSING"
    assert not (out_dir / "cases.json").exists()


# --------------------------------------------------------------------------- #
# e. F04 summary.json 缺 repository → 不得自动归属 encode/httpx
# --------------------------------------------------------------------------- #
def test_scenario_e_missing_repository_rejected(tmp_path):
    repo, env, base, head = _scenario_repo(tmp_path)
    summary = {"git_anchor_sha": head, "trace_run": 12,
               "collection_run": 7, "change_run": 6}
    changes_dir = tmp_path / "f04"
    _write_f04(changes_dir, summary, _changesets(base, head), _files(base, head))

    out_dir = tmp_path / "out"
    with pytest.raises(CommandError) as exc:
        call_command("case_export", repo_dir=str(repo),
                     changes_dir=str(changes_dir), output=str(out_dir))
    assert "REPOSITORY_MISSING" in str(exc.value)
    experiment = json.loads((out_dir / "experiment.json").read_text("utf-8"))
    assert experiment["data_source"]["repository"] == ""
    assert not (out_dir / "cases.json").exists()


# --------------------------------------------------------------------------- #
# f. 未指定 --expect-anchor → 用冻结事实锚点并在本地 Git 验证
# --------------------------------------------------------------------------- #
def test_scenario_f_no_expect_anchor_verifies_fact(tmp_path):
    repo, env, base, head = _scenario_repo(tmp_path)
    summary = {"repository": REPO, "git_anchor_sha": head,
               "trace_run": 12, "collection_run": 7, "change_run": 6}
    changes_dir = tmp_path / "f04"
    _write_f04(changes_dir, summary, _changesets(base, head), _files(base, head))

    result = _run_command(tmp_path, str(repo), changes_dir)
    anchor = result["cases"]["anchor"]
    assert anchor["status"] == "OK"
    assert anchor["expected"] is None
    assert anchor["resolved"] == head


# --------------------------------------------------------------------------- #
# 附加：事实锚点本地不可解析 → 拒绝；期望锚点格式非法 → 明确失败原因
# --------------------------------------------------------------------------- #
def test_fact_anchor_unverifiable_rejected(tmp_path):
    repo, env, base, head = _scenario_repo(tmp_path)
    summary = {"repository": REPO, "git_anchor_sha": MISSING_SHA,
               "trace_run": 12, "collection_run": 7, "change_run": 6}
    changes_dir = tmp_path / "f04"
    _write_f04(changes_dir, summary, _changesets(base, head), _files(base, head))

    out_dir = tmp_path / "out"
    with pytest.raises(CommandError) as exc:
        call_command("case_export", repo_dir=str(repo),
                     changes_dir=str(changes_dir), output=str(out_dir))
    assert "ANCHOR_UNVERIFIABLE" in str(exc.value)
    assert not (out_dir / "cases.json").exists()


def test_expected_anchor_malformed_rejected(tmp_path):
    repo, env, base, head = _scenario_repo(tmp_path)
    summary = {"repository": REPO, "git_anchor_sha": head,
               "trace_run": 12, "collection_run": 7, "change_run": 6}
    changes_dir = tmp_path / "f04"
    _write_f04(changes_dir, summary, _changesets(base, head), _files(base, head))

    out_dir = tmp_path / "out"
    with pytest.raises(CommandError) as exc:
        call_command("case_export", repo_dir=str(repo),
                     changes_dir=str(changes_dir), output=str(out_dir),
                     expect_anchor="not-a-sha")
    assert "EXPECTED_ANCHOR_INVALID" in str(exc.value)
    assert not (out_dir / "cases.json").exists()


# --------------------------------------------------------------------------- #
# core 层：三值分离结构与 AnchorValidationError
# --------------------------------------------------------------------------- #
def test_evaluate_anchor_reports_three_values(tmp_path):
    repo, env, base, head = _scenario_repo(tmp_path)
    report = evaluate_anchor(str(repo), head, head)
    assert report["status"] == "OK"
    assert report["actual"] == head
    assert report["expected"] == head
    assert report["resolved"] == head

    report_mismatch = evaluate_anchor(str(repo), head, base)
    assert report_mismatch["status"] == "ANCHOR_MISMATCH"
    assert report_mismatch["actual"] == head
    assert report_mismatch["expected"] == base


def test_build_document_rejects_missing_repo(tmp_path):
    repo, env, base, head = _scenario_repo(tmp_path)
    changes_dir = tmp_path / "f04"
    _write_f04(changes_dir, {"repository": REPO, "git_anchor_sha": head},
               _changesets(base, head), _files(base, head))
    from core.case_export import build_document
    with pytest.raises(AnchorValidationError) as exc:
        build_document(changes_dir=changes_dir, trace_dir=None,
                       git_path=str(repo), repo="", anchor_sha=head)
    assert exc.value.code == "REPOSITORY_MISSING"
