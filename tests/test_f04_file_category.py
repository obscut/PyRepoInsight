"""F04.1 A2 文件分层规则测试（core/file_category.py，file-category-1）。

覆盖：
- 七类规则判定：PRODUCTION / TEST / DOCUMENTATION / CONFIGURATION / GENERATED /
  VENDORED / OTHER；
- 纯测试 PR、纯配置 PR、纯文档 PR 跨层计数：生产桶必须为 0；
- 非 Python 删除（如只删 setup.cfg 3 行）不得冒充零变更：total_files=1、
  total_churn=3、production_files=0、production_churn=0。

全程离线：合成 Git 仓库 + Mock 数据库。
"""
import subprocess
from datetime import datetime, timezone

import pytest

from analysis.models import (
    ChangeAnalysisRun, ChangeSet, CollectionRun, FileChange,
    PullRequestSnapshot, Repository, TraceRun,
)
from core.change_input import InputRecord, open_change_run
from core.change_metrics import analyze_changeset
from core.file_category import (
    CONFIGURATION, DOCUMENTATION, GENERATED, OTHER, PRODUCTION, TEST,
    VENDORED, classify_file,
)

pytestmark = pytest.mark.django_db
NOW = datetime(2026, 12, 18, tzinfo=timezone.utc)


# ----------------------------------------------------------------------
# 规则单测
# ----------------------------------------------------------------------
@pytest.mark.parametrize("path,category", [
    ("httpx/_client.py", PRODUCTION),
    ("src/core/queue.py", PRODUCTION),
    ("httpx/dispatch/connection_pool.py", PRODUCTION),
    ("tests/client/test_auth.py", TEST),
    ("tests/test_decoders.py", TEST),
    ("test_redirects.py", TEST),
    ("docs/advanced.md", DOCUMENTATION),
    ("docs/api.md", DOCUMENTATION),
    ("README.md", DOCUMENTATION),
    ("CHANGELOG.rst", DOCUMENTATION),
    ("setup.cfg", CONFIGURATION),
    ("pyproject.toml", CONFIGURATION),
    (".github/workflows/ci.yml", CONFIGURATION),
    ("Dockerfile", CONFIGURATION),
    ("Makefile", CONFIGURATION),
    ("analysis/migrations/0010_initial.py", GENERATED),
    ("httpx/_transports/_pb2.py", GENERATED),
    ("third_party/vendor/lib.py", VENDORED),
    ("vendor/bundled/helper.py", VENDORED),
    ("docs/img/banner.png", DOCUMENTATION),
    ("notes.txt", DOCUMENTATION),
    ("binary.dat", OTHER),
])
def test_classify_file_rules(path, category):
    assert classify_file(path) == category


# ----------------------------------------------------------------------
# 合成仓库工具
# ----------------------------------------------------------------------
def _git(d, *args):
    out = subprocess.run(["git", "-C", d, *args], capture_output=True,
                         text=True)
    if out.returncode != 0:
        raise RuntimeError(f"git {' '.join(args)} -> {out.returncode}: "
                           f"{out.stderr}")
    return out.stdout.strip()


def _repo_with_base(tmp_path, base_files: dict, tip_files: dict):
    repo = tmp_path / "repo"
    repo.mkdir()
    _git(str(repo), "init", "-q", "-b", "main")
    _git(str(repo), "config", "user.email", "t@t.example.com")
    _git(str(repo), "config", "user.name", "tester")
    for path, content in base_files.items():
        p = repo / path
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(content, encoding="utf-8")
    _git(str(repo), "add", "-A")
    _git(str(repo), "commit", "-q", "-m", "base")
    base = _git(str(repo), "rev-parse", "HEAD")
    for path, content in tip_files.items():
        p = repo / path
        if content is None:
            p.unlink()
        else:
            p.parent.mkdir(parents=True, exist_ok=True)
            p.write_text(content, encoding="utf-8")
    _git(str(repo), "add", "-A")
    _git(str(repo), "commit", "-q", "-m", "tip")
    tip = _git(str(repo), "rev-parse", "HEAD")
    return str(repo), base, tip


def _trace_run(git_path, head_sha):
    repo = Repository.objects.create(slug="acme/widget", github_id=990010,
                                     node_id="n-cat")
    run = CollectionRun.objects.create(repository=repo, state="SUCCESS",
                                       profile="research")
    return TraceRun.objects.create(
        collection_run=run, manifest_sha256="a" * 64, rule_version="F03/1.4",
        git_anchor=f"{git_path}@{head_sha}", mode="RESEARCH", state="SUCCESS")


def _record(base, tip):
    return InputRecord(
        pr_number=721, issue_numbers=[720], base_sha=base, head_sha=tip,
        landed_commits=[tip], merge_strategy="MERGE",
        verification_method="MERGE_COMMIT_PARENTS")


def _analyze(tmp_path, base_files, tip_files):
    git_path, base, tip = _repo_with_base(tmp_path, base_files, tip_files)
    trace = _trace_run(git_path, tip)
    run, _ = open_change_run(trace, "digest-category")
    analyze_changeset(run, _record(base, tip), git_path)
    cs = ChangeSet.objects.get(run=run)
    return cs, FileChange.objects.filter(changeset=cs)


# ----------------------------------------------------------------------
# 跨层集成：纯测试 / 纯配置 / 纯文档 PR
# ----------------------------------------------------------------------
def test_pure_test_pr_has_zero_production(tmp_path):
    cs, files = _analyze(
        tmp_path,
        {"tests/test_x.py": "def test_a():\n    assert True\n"},
        {"tests/test_x.py": "def test_a():\n    assert False\n"})
    assert cs.total_files == 1
    assert cs.production_files == 0
    assert cs.production_churn == 0
    assert cs.test_files == 1
    assert cs.test_churn == cs.total_churn
    assert files[0].file_category == TEST


def test_pure_config_deletion_not_zero_change(tmp_path):
    """#851 复核：只删 setup.cfg 3 行 → total_files=1、churn=3，生产桶为空。"""
    cs, files = _analyze(
        tmp_path,
        {"setup.cfg": "[metadata]\nname = x\nversion = 1\n"},
        {"setup.cfg": None})
    assert cs.total_files == 1
    assert cs.total_churn == 3
    assert cs.production_files == 0
    assert cs.production_churn == 0
    assert cs.other_files == 1
    assert cs.other_churn == 3
    fc = files[0]
    assert fc.change_type == "NON_PYTHON"
    assert fc.analysis_status == "SKIPPED_NON_PYTHON"
    assert fc.file_category == CONFIGURATION
    assert fc.added_lines == 0 and fc.deleted_lines == 3


def test_pure_doc_pr_has_zero_production(tmp_path):
    cs, files = _analyze(
        tmp_path,
        {"docs/advanced.md": "# Advanced\nold\n"},
        {"docs/advanced.md": "# Advanced\nnew\n"})
    assert cs.total_files == 1
    assert cs.production_files == 0
    assert cs.production_churn == 0
    assert cs.other_files == 1
    assert files[0].file_category == DOCUMENTATION


def test_mixed_pr_keeps_all_layers_facts(tmp_path):
    """混合 PR：生产/测试/文档三类事实全部保留，不在 F04 层做筛选降级。"""
    cs, files = _analyze(
        tmp_path,
        {
            "httpx/_client.py": "def client():\n    return 1\n",
            "tests/test_client.py": "def test_client():\n    assert True\n",
            "docs/advanced.md": "# Advanced\nold\n",
        },
        {
            "httpx/_client.py": "def client():\n    return 2\n",
            "tests/test_client.py": "def test_client():\n    assert False\n",
            "docs/advanced.md": "# Advanced\nnew\n",
        })
    assert cs.total_files == 3
    assert cs.production_files == 1
    assert cs.test_files == 1
    assert cs.other_files == 1
    by_cat = {f.file_category: f for f in files}
    assert set(by_cat) == {PRODUCTION, TEST, DOCUMENTATION}
