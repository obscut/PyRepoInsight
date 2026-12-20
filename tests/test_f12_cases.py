"""F12 案例导出文档级测试（core/case_export.py）。

离线夹具：tmp_path 内 `git init` 固定 author/committer 时间的本地仓库 + 手写
F04 CSV 产物，覆盖契约 §6 状态样例：
- 修改配对 matched；新增 A（before=null）；删除 D（after=null）；纯改名 R；
- 歧义配对 ambiguous；缺对象 MISSING_SOURCE + diff.available=false；非 Python；
- 注释改动不增判断；同输入重跑字节一致。
不依赖 Django 数据库、不联网、不读取 var/ 历史产物。
"""
from __future__ import annotations

import csv
import json
import os
import subprocess
from pathlib import Path

import pytest

from core import case_export
from core.case_export import build_document

FIXED_ENV = {
    "GIT_AUTHOR_NAME": "tester",
    "GIT_AUTHOR_EMAIL": "t@example.com",
    "GIT_COMMITTER_NAME": "tester",
    "GIT_COMMITTER_EMAIL": "t@example.com",
    "GIT_AUTHOR_DATE": "2020-01-01T00:00:00Z",
    "GIT_COMMITTER_DATE": "2020-01-01T00:00:00Z",
}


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
               "landed_commits", "production_churn", "test_churn",
               "other_churn"]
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
# 修改文件：P1 配对 matched
# --------------------------------------------------------------------------- #

def test_modified_file_matched_pair(tmp_path):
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

    changeset = {"pr": 758, "issue_numbers": "756", "base_sha": base,
                 "head_sha": head, "merge_strategy": "SQUASH",
                 "landed_commits": head, "production_churn": 1}
    row = _row(758, "httpx/a.py", "", "MODIFIED", "PRODUCTION", 1, 0,
               base, head)
    doc = _make_doc(tmp_path, repo, env, [changeset], [row], anchor=head)

    assert doc["schema"] == "F12-cases-1"
    case = doc["cases"][0]
    assert case["case_id"] == "758" and case["label"] == "main"
    entry = case["files"][0]
    assert entry["status"] == "M" and entry["category"] == "PRODUCTION"
    assert entry["churn"] == {"added": 1, "deleted": 0}
    assert entry["before"]["exists"] and entry["after"]["exists"]
    pair = entry["pair"]
    assert pair["status"] == "matched" and pair["match_method"] == "P1"
    assert pair["qualified_name"].endswith("f")
    assert pair["before"]["cc"] == 2 and pair["after"]["cc"] == 3
    assert pair["delta"]["loc"] == 2
    assert pair["delta"]["decision"] == 1
    diff = entry["diff"]
    assert diff["available"] is True and diff["origin"] == "local-git"
    assert diff["hunks"]
    assert case["summary"]["production_churn"] == 1
    assert case["summary"]["missing"] == []


# --------------------------------------------------------------------------- #
# 新增 / 删除 / 纯改名
# --------------------------------------------------------------------------- #

def test_added_file_before_null(tmp_path):
    repo = tmp_path / "repo"
    env = _git_init(repo)
    base = _commit(repo, env, {"httpx/.gitkeep": ""}, "base")
    head = _commit(repo, env, {"httpx/new.py": "def f():\n    return 1\n"},
                   "head")
    changeset = {"pr": 759, "issue_numbers": "757", "base_sha": base,
                 "head_sha": head, "merge_strategy": "SQUASH",
                 "landed_commits": head, "production_churn": 1}
    row = _row(759, "httpx/new.py", "", "ADDED", "PRODUCTION", 1, 0,
               base, head)
    doc = _make_doc(tmp_path, repo, env, [changeset], [row], anchor=head)
    entry = doc["cases"][0]["files"][0]
    assert entry["status"] == "A"
    assert entry["before"] is None and entry["after"] is not None
    assert entry["delta"] is None
    assert entry["pair"]["status"] == "added"
    assert entry["pair"]["before"] is None


def test_deleted_file_after_null(tmp_path):
    repo = tmp_path / "repo"
    env = _git_init(repo)
    base = _commit(repo, env, {"httpx/old.py": "def f():\n    return 1\n"},
                   "base")
    # 删除：第二次提交去掉旧文件
    (repo / "httpx" / "old.py").unlink()
    subprocess.run(["git", "-C", str(repo), "add", "-A"], check=True,
                   env=env, capture_output=True)
    subprocess.run(
        ["git", "-C", str(repo), "-c", "commit.gpgsign=false", "commit",
         "-m", "head"], check=True, env=env, capture_output=True)
    out = subprocess.run(["git", "-C", str(repo), "rev-parse", "HEAD"],
                         check=True, capture_output=True, text=True)
    head = out.stdout.strip()

    changeset = {"pr": 760, "issue_numbers": "759", "base_sha": base,
                 "head_sha": head, "merge_strategy": "SQUASH",
                 "landed_commits": head, "production_churn": 1}
    row = _row(760, "httpx/old.py", "", "DELETED", "PRODUCTION", 0, 1,
               base, head)
    doc = _make_doc(tmp_path, repo, env, [changeset], [row], anchor=head)
    entry = doc["cases"][0]["files"][0]
    assert entry["status"] == "D"
    assert entry["after"] is None and entry["before"] is not None
    assert entry["delta"] is None
    assert entry["pair"]["status"] == "deleted"


def test_pure_rename_delta_null(tmp_path):
    repo = tmp_path / "repo"
    env = _git_init(repo)
    base = _commit(repo, env, {"httpx/old.py": "def f():\n    return 1\n"},
                   "base")
    subprocess.run(["git", "-C", str(repo), "mv", "httpx/old.py",
                    "httpx/new.py"], check=True, env=env, capture_output=True)
    subprocess.run(
        ["git", "-C", str(repo), "-c", "commit.gpgsign=false", "commit",
         "-m", "head"], check=True, env=env, capture_output=True)
    out = subprocess.run(["git", "-C", str(repo), "rev-parse", "HEAD"],
                         check=True, capture_output=True, text=True)
    head = out.stdout.strip()

    changeset = {"pr": 761, "issue_numbers": "760", "base_sha": base,
                 "head_sha": head, "merge_strategy": "SQUASH",
                 "landed_commits": head, "production_churn": 0}
    row = _row(761, "httpx/new.py", "httpx/old.py", "RENAMED",
               "PRODUCTION", 0, 0, base, head)
    doc = _make_doc(tmp_path, repo, env, [changeset], [row], anchor=head)
    entry = doc["cases"][0]["files"][0]
    assert entry["status"] == "R"
    assert entry["churn"] == {"added": 0, "deleted": 0}
    assert entry["delta"] is None
    assert entry["diff"]["available"] is False
    assert entry["diff"]["reason"] == "PURE_RENAME"


# --------------------------------------------------------------------------- #
# 歧义 / 缺对象 / 非 Python / 注释改动
# --------------------------------------------------------------------------- #

def test_ambiguous_pair_not_chosen(tmp_path):
    repo = tmp_path / "repo"
    env = _git_init(repo)
    dup = "def dup():\n    return 1\n\ndef dup():\n    return 2\n"
    base = _commit(repo, env, {"httpx/a.py": dup}, "base")
    head = base  # 内容未变，复用基线提交
    changeset = {"pr": 762, "issue_numbers": "761", "base_sha": base,
                 "head_sha": head, "merge_strategy": "SQUASH",
                 "landed_commits": head, "production_churn": 0}
    row = _row(762, "httpx/a.py", "", "MODIFIED", "PRODUCTION", 0, 0,
               base, head)
    doc = _make_doc(tmp_path, repo, env, [changeset], [row], anchor=head)
    entry = doc["cases"][0]["files"][0]
    assert entry["status"] == "AMBIGUOUS"
    assert entry["missing"] == ["FUNCTION_AMBIGUOUS"]
    for pair in entry["pairs"]:
        assert pair["status"] == "ambiguous"
        assert pair["reason"] == "AMBIGUOUS_NAME"
        assert pair["delta"] is None
    assert entry["pair"]["status"] == "ambiguous"


def test_missing_object_marked_not_zero(tmp_path):
    repo = tmp_path / "repo"
    env = _git_init(repo)
    base = _commit(repo, env, {"httpx/a.py": "def f():\n    return 1\n"},
                   "base")
    missing = "0" * 40
    changeset = {"pr": 763, "issue_numbers": "762", "base_sha": missing,
                 "head_sha": missing, "merge_strategy": "SQUASH",
                 "landed_commits": missing, "production_churn": 0}
    row = _row(763, "httpx/a.py", "", "MODIFIED", "PRODUCTION", 0, 0,
               missing, missing)
    doc = _make_doc(tmp_path, repo, env, [changeset], [row], anchor=base)
    entry = doc["cases"][0]["files"][0]
    assert entry["status"] == "MISSING_SOURCE"
    assert entry["before"] is None and entry["after"] is None
    assert entry["diff"]["available"] is False
    assert entry["diff"]["reason"] == "NO_OBJECT"
    assert set(entry["missing"]) >= {"OLD_OBJECT_MISSING", "NEW_OBJECT_MISSING"}


def test_non_python_keeps_loc_sloc(tmp_path):
    repo = tmp_path / "repo"
    env = _git_init(repo)
    base = _commit(repo, env, {"docs/advanced.md": "# title\n\nbody\n"}, "base")
    head = _commit(repo, env, {"docs/advanced.md": "# title\n\nbody line\n"},
                   "head")
    changeset = {"pr": 764, "issue_numbers": "763", "base_sha": base,
                 "head_sha": head, "merge_strategy": "SQUASH",
                 "landed_commits": head, "production_churn": 0}
    row = _row(764, "docs/advanced.md", "", "MODIFIED", "DOCUMENTATION", 1, 0,
               base, head)
    doc = _make_doc(tmp_path, repo, env, [changeset], [row], anchor=head)
    entry = doc["cases"][0]["files"][0]
    assert entry["category"] == "DOCUMENTATION"
    assert entry["before"]["loc"] == 3 and entry["before"]["sloc"] is not None
    assert entry["before"]["control"] is None
    assert "NOT_PYTHON" in entry["missing"]


def test_comment_only_change_no_extra_decision(tmp_path):
    repo = tmp_path / "repo"
    env = _git_init(repo)
    base = _commit(repo, env, {"httpx/a.py": "def f(x):\n    # old\n"
                                "    return x\n"}, "base")
    head = _commit(repo, env, {"httpx/a.py": "def f(x):\n    # new note\n"
                               "    return x\n"}, "head")
    changeset = {"pr": 765, "issue_numbers": "764", "base_sha": base,
                 "head_sha": head, "merge_strategy": "SQUASH",
                 "landed_commits": head, "production_churn": 0}
    row = _row(765, "httpx/a.py", "", "MODIFIED", "PRODUCTION", 0, 0,
               base, head)
    doc = _make_doc(tmp_path, repo, env, [changeset], [row], anchor=head)
    entry = doc["cases"][0]["files"][0]
    pair = entry["pair"]
    assert pair["status"] == "matched"
    assert pair["before"]["control"]["if"] == 0
    assert pair["after"]["control"]["if"] == 0
    assert pair["delta"]["decision"] == 0


def test_rerun_byte_identical(tmp_path):
    repo = tmp_path / "repo"
    env = _git_init(repo)
    base = _commit(repo, env, {"httpx/a.py": "def f(x):\n    return x\n"},
                   "base")
    head = _commit(repo, env, {"httpx/a.py": "def f(x):\n    return x + 1\n"},
                   "head")
    changeset = {"pr": 766, "issue_numbers": "765", "base_sha": base,
                 "head_sha": head, "merge_strategy": "SQUASH",
                 "landed_commits": head, "production_churn": 1}
    row = _row(766, "httpx/a.py", "", "MODIFIED", "PRODUCTION", 1, 0,
               base, head)
    doc1 = _make_doc(tmp_path, repo, env, [changeset], [row], anchor=head)
    doc2 = _make_doc(tmp_path, repo, env, [changeset], [row], anchor=head)
    assert json.dumps(doc1, ensure_ascii=False, sort_keys=True) == \
        json.dumps(doc2, ensure_ascii=False, sort_keys=True)
