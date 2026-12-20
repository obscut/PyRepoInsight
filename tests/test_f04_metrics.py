"""F04.3 度量计算与落库单元测试（core/change_metrics.py）。

覆盖（断言到数据库字段级）：
- ChangeSet / FileChange / FunctionChange 落库：PR 边界、Issue 映射、文件类型、
  双侧 LOC/SLOC、函数限定名与匹配方式；
- ΔCC/ΔLOC 只在可匹配函数（MODIFIED/RENAMED/UNCHANGED）双侧度量均非空时计算；
- 新增/删除函数缺失侧 CC/LOC/SLOC 为 null，绝不填零；
- AST 解析失败（AST_ERROR）不产出函数行、不计零复杂度；
- 非 Python 与二进制文件跳过 AST，保留 diff 统计；
- 缺失 Git 对象记录 error_reason，不产出文件行；
- 幂等：同一 ChangeAnalysisRun 重建先清产物，两次结果一致；SUCCESS 复用、
  FAILED/残留清空重建。

合成 Git 仓库由 tmp_path + git init/commit 构造，全程离线。
"""
import subprocess

import pytest

from analysis.models import (
    ChangeAnalysisRun,
    ChangeSet,
    CollectionRun,
    FileChange,
    FunctionChange,
    Repository,
    TraceRun,
)
from core.change_input import RULE_VERSION, InputRecord, open_change_run
from core.change_metrics import analyze_changeset
from core.change_report import build_summary

pytestmark = pytest.mark.django_db

CORE_BEFORE = '''\
def keep():
    return 1

def old_fn():
    return 2

def calc(x):
    if x:
        return 1
    return 0
'''

CORE_AFTER = '''\
def keep():
    return 1

def new_fn():
    return 9

def calc(x):
    if x:
        return 1
    elif x < 0:
        return -1
    return 0
'''

GONE = "def g():\n    return 3\n"
STABLE = "def stable():\n    return 4\n"
BAD = "def broken(:\n    pass\n"

BEFORE_FILES = {
    "core.py": CORE_BEFORE,
    "gone.py": GONE,
    "old.py": STABLE,
    "note.txt": "hello\n",
    "blob.dat": b"\x00\x01\x02",
}

AFTER_FILES = {
    "core.py": CORE_AFTER,
    "new.py": STABLE,
    "note.txt": "world\n",
    "blob.dat": b"\x00\x09\x08",
    "bad.py": BAD,
}
# old.py -> new.py 内容一致；gone.py 删除
REMOVED = ("gone.py", "old.py")


def _git(d, *args):
    out = subprocess.run(["git", "-C", d, *args],
                         capture_output=True, text=True)
    if out.returncode != 0:
        raise RuntimeError(f"git {' '.join(args)} -> {out.returncode}: "
                           f"{out.stderr}")
    return out.stdout.strip()


def _write(repo, rel, content):
    path = repo / rel
    path.parent.mkdir(parents=True, exist_ok=True)
    if isinstance(content, bytes):
        path.write_bytes(content)
    else:
        path.write_text(content, encoding="utf-8")


def _build_repo(tmp_path):
    repo = tmp_path / "repo"
    repo.mkdir()
    _git(str(repo), "init", "-q", "-b", "main")
    _git(str(repo), "config", "user.email", "t@t.example.com")
    _git(str(repo), "config", "user.name", "tester")
    for rel, content in BEFORE_FILES.items():
        _write(repo, rel, content)
    _git(str(repo), "add", "-A")
    _git(str(repo), "commit", "-q", "-m", "base")
    c1 = _git(str(repo), "rev-parse", "HEAD")

    for rel in REMOVED:
        p = repo / rel
        if p.exists():
            p.unlink()
    for rel, content in AFTER_FILES.items():
        _write(repo, rel, content)
    _git(str(repo), "add", "-A")
    _git(str(repo), "commit", "-q", "-m", "fix")
    c2 = _git(str(repo), "rev-parse", "HEAD")
    return str(repo), c1, c2


def _trace_run(git_path, head_sha):
    repo = Repository.objects.create(slug="acme/widget", github_id=990003,
                                     node_id="n3")
    run = CollectionRun.objects.create(repository=repo, state="SUCCESS",
                                       profile="research")
    return TraceRun.objects.create(
        collection_run=run, manifest_sha256="a" * 64, rule_version="F03/1.2",
        git_anchor=f"{git_path}@{head_sha}", mode="RESEARCH", state="SUCCESS")


def _record(base_sha, head_sha, issues=(720,)):
    return InputRecord(
        pr_number=721, issue_numbers=list(issues), base_sha=base_sha,
        head_sha=head_sha, landed_commits=[head_sha],
        merge_strategy="SQUASH", verification_method="MERGE_COMMIT_PARENTS")


def _new_run(trace_run, digest="digest-main"):
    return ChangeAnalysisRun.objects.create(
        trace_run=trace_run, rule_version=RULE_VERSION,
        input_digest=digest, state="RUNNING")


# ======================================================================
# 全链路落库：文件类型 / 双侧度量 / 函数匹配 / 汇总指标
# ======================================================================
def test_full_chain_persists_field_level(tmp_path):
    git_path, c1, c2 = _build_repo(tmp_path)
    trace = _trace_run(git_path, c2)
    run = _new_run(trace)
    stats = analyze_changeset(run, _record(c1, c2), git_path)

    cs = ChangeSet.objects.get(run=run)
    assert cs.pr_number == 721
    assert cs.issue_numbers == [720]
    assert cs.base_sha == c1
    assert cs.head_sha == c2
    assert cs.landed_commits == [c2]
    assert cs.merge_strategy == "SQUASH"
    assert cs.error_reason == ""

    files = {fc.path: fc for fc in FileChange.objects.filter(changeset=cs)}
    assert set(files) == {
        "core.py", "gone.py", "new.py", "note.txt", "blob.dat", "bad.py"}

    # MODIFIED：双侧 LOC/SLOC 均非空
    core = files["core.py"]
    assert core.change_type == "MODIFIED"
    assert core.analysis_status == "OK"
    assert core.before_loc is not None and core.after_loc is not None
    assert core.before_sloc is not None and core.after_sloc is not None

    # DELETED：缺失侧 LOC/SLOC 为 null，after_sha 为空，绝不填零
    gone = files["gone.py"]
    assert gone.change_type == "DELETED"
    assert gone.before_loc is not None
    assert gone.after_loc is None and gone.after_sloc is None
    assert gone.after_sha == ""

    # RENAMED：保留新旧路径与双侧 SHA
    renamed = files["new.py"]
    assert renamed.change_type == "RENAMED"
    assert renamed.old_path == "old.py"
    assert renamed.before_sha == c1 and renamed.after_sha == c2

    # NON_PYTHON：跳过 AST，保留 diff 统计，LOC/SLOC 为 null
    note = files["note.txt"]
    assert note.change_type == "NON_PYTHON"
    assert note.analysis_status == "SKIPPED_NON_PYTHON"
    assert note.before_loc is None and note.after_loc is None
    assert note.added_lines == 1 and note.deleted_lines == 1

    # BINARY：跳过，不产出 LOC/SLOC/函数
    blob = files["blob.dat"]
    assert blob.change_type == "BINARY"
    assert blob.analysis_status == "SKIPPED_BINARY"

    # AST_ERROR：记录失败原因，不产出函数行
    bad = files["bad.py"]
    assert bad.analysis_status == "AST_ERROR"
    assert "解析失败" in bad.failure_reason
    assert FunctionChange.objects.filter(file=bad).count() == 0

    # ---- 函数级落库（core.py）----
    fns = {fn.qualified_name: fn for fn in FunctionChange.objects.filter(file=core)}
    assert set(fns) == {"core.keep", "core.old_fn", "core.calc", "core.new_fn"}

    keep = fns["core.keep"]
    assert keep.change_type == "UNCHANGED" and keep.match_method == "P1"
    assert keep.before_cc == keep.after_cc
    assert keep.before_loc == keep.after_loc

    old = fns["core.old_fn"]
    assert old.change_type == "DELETED" and old.match_method == "UNMATCHED"
    assert old.after_cc is None and old.after_loc is None and old.after_sloc is None
    assert old.start_line_after is None
    assert old.before_cc is not None and old.before_loc is not None

    calc = fns["core.calc"]
    assert calc.change_type == "MODIFIED" and calc.match_method == "P1"
    # before: 1 个 if = 2；after: if + elif = 3
    assert calc.before_cc == 2 and calc.after_cc == 3
    assert calc.after_cc > calc.before_cc
    assert calc.before_loc is not None and calc.after_loc is not None

    new = fns["core.new_fn"]
    assert new.change_type == "ADDED" and new.match_method == "UNMATCHED"
    assert new.before_cc is None and new.before_loc is None and new.before_sloc is None
    assert new.start_line_before is None
    assert new.after_cc is not None and new.after_loc is not None

    # 删除函数（gone.py）
    gone_fns = FunctionChange.objects.filter(file=gone)
    assert [f.change_type for f in gone_fns] == ["DELETED"]
    assert gone_fns[0].after_cc is None and gone_fns[0].after_loc is None

    # 重命名文件（new.py）：P2 配对，函数原文未动 → UNCHANGED（F04/1.1）
    renamed_fns = FunctionChange.objects.filter(file=renamed)
    assert [f.change_type for f in renamed_fns] == ["UNCHANGED"]
    assert renamed_fns[0].match_method == "P2"
    assert renamed_fns[0].before_cc is not None
    assert renamed_fns[0].after_cc is not None

    # ---- 汇总指标 ----
    assert stats["added_functions"] == 1
    assert stats["deleted_functions"] == 2
    assert stats["modified_functions"] == 1
    assert stats["renamed_functions"] == 0
    assert stats["unchanged_functions"] == 2
    assert stats["matched_functions"] == 3
    assert cs.changed_functions == 4
    assert cs.matched_functions == 3
    assert cs.churn == cs.added_lines + cs.deleted_lines


def test_missing_side_fields_never_zero(tmp_path):
    """新增/删除函数缺失侧必须为 None；DB 层不得出现 0 填充。"""
    git_path, c1, c2 = _build_repo(tmp_path)
    trace = _trace_run(git_path, c2)
    run = _new_run(trace, digest="digest-null")
    analyze_changeset(run, _record(c1, c2), git_path)

    for fn in FunctionChange.objects.filter(file__changeset__run=run):
        if fn.change_type == "ADDED":
            assert fn.before_cc is None
            assert fn.before_loc is None
            assert fn.before_sloc is None
            assert fn.start_line_before is None
        elif fn.change_type == "DELETED":
            assert fn.after_cc is None
            assert fn.after_loc is None
            assert fn.after_sloc is None
            assert fn.start_line_after is None
        # 配对函数双侧度量均非空
        elif fn.change_type in ("MODIFIED", "RENAMED", "UNCHANGED"):
            assert fn.before_cc is not None and fn.after_cc is not None
            assert fn.before_loc is not None and fn.after_loc is not None


def test_ast_error_file_produces_no_zero_complexity(tmp_path):
    """AST 失败文件：无函数行，也不得留下 CC=0 的记录。"""
    git_path, c1, c2 = _build_repo(tmp_path)
    trace = _trace_run(git_path, c2)
    run = _new_run(trace, digest="digest-ast")
    analyze_changeset(run, _record(c1, c2), git_path)

    bad = FileChange.objects.get(changeset__run=run, path="bad.py")
    assert bad.analysis_status == "AST_ERROR"
    rows = FunctionChange.objects.filter(file=bad)
    assert rows.count() == 0
    assert not any(f.before_cc == 0 or f.after_cc == 0 for f in rows)


def test_read_error_side_recorded_no_functions(tmp_path, monkeypatch):
    """单侧 blob 读取失败 → READ_ERROR，不产出函数行、不计零度量。"""
    import core.change_diff as diff_mod
    git_path, c1, c2 = _build_repo(tmp_path)
    trace = _trace_run(git_path, c2)
    run = _new_run(trace, digest="digest-readerr")

    original = diff_mod.read_blob

    def _missing(gp, sha, path):
        if path == "core.py":
            return None
        return original(gp, sha, path)

    monkeypatch.setattr(diff_mod, "read_blob", _missing)
    analyze_changeset(run, _record(c1, c2), git_path)

    core = FileChange.objects.get(changeset__run=run, path="core.py")
    assert core.analysis_status == "READ_ERROR"
    assert "侧" in core.failure_reason
    assert FunctionChange.objects.filter(file=core).count() == 0


def test_missing_git_object_records_error_no_files(tmp_path):
    git_path, c1, c2 = _build_repo(tmp_path)
    trace = _trace_run(git_path, c2)
    run = _new_run(trace, digest="digest-missing")
    record = _record("f" * 40, c2)
    stats = analyze_changeset(run, record, git_path)

    cs = ChangeSet.objects.get(run=run)
    assert cs.error_reason
    assert stats["files"] == 0
    assert stats["functions"] == 0
    assert FileChange.objects.filter(changeset=cs).count() == 0
    assert FunctionChange.objects.filter(file__changeset=cs).count() == 0


def test_idempotent_rebuild_clears_products(tmp_path):
    git_path, c1, c2 = _build_repo(tmp_path)
    trace = _trace_run(git_path, c2)
    run = _new_run(trace, digest="digest-rebuild")
    record = _record(c1, c2)

    analyze_changeset(run, record, git_path)
    files1 = FileChange.objects.filter(changeset__run=run).count()
    fns1 = FunctionChange.objects.filter(file__changeset__run=run).count()
    assert files1 > 0 and fns1 > 0

    # 残留/失败运行重建：先清空本运行全部产物再建
    run.changesets.all().delete()
    assert FileChange.objects.filter(changeset__run=run).count() == 0
    analyze_changeset(run, record, git_path)
    files2 = FileChange.objects.filter(changeset__run=run).count()
    fns2 = FunctionChange.objects.filter(file__changeset__run=run).count()

    assert files1 == files2
    assert fns1 == fns2
    # 无重复文件/函数行
    assert FileChange.objects.filter(changeset__run=run).count() == files2
    assert FunctionChange.objects.filter(file__changeset__run=run).count() == fns2


def test_open_change_run_reuses_success():
    trace = _trace_run("D:/no-such-git-dir-xyz", "f" * 40)
    digest = "digest-reuse"
    run1, created1 = open_change_run(trace, digest)
    assert created1 is False
    run1.state = "SUCCESS"
    run1.save(update_fields=["state"])

    run2, reused = open_change_run(trace, digest)
    assert reused is True
    assert run2.pk == run1.pk


def test_open_change_run_clears_failed_residual():
    trace = _trace_run("D:/no-such-git-dir-xyz", "f" * 40)
    digest = "digest-failed"
    run, _ = open_change_run(trace, digest)
    ChangeSet.objects.create(run=run, pr_number=721,
                             base_sha="b" * 40, head_sha="h" * 40)
    run.state = "FAILED"
    run.save(update_fields=["state"])

    run2, reused = open_change_run(trace, digest)
    assert reused is False
    assert ChangeSet.objects.filter(run=run2).count() == 0
    assert run2.state == "RUNNING"


# ----------------------------------------------------------------------
# F04.1 旧侧快照：old_path / before_max_block_cc / before_max_function_cc
# ----------------------------------------------------------------------
def test_before_snapshot_fields_on_existing_files(tmp_path):
    git_path, c1, c2 = _build_repo(tmp_path)
    trace = _trace_run(git_path, c2)
    run = _new_run(trace, digest="digest-snapshot")
    analyze_changeset(run, _record(c1, c2), git_path)

    files = {fc.path: fc for fc in FileChange.objects.filter(changeset__run=run)}
    core = files["core.py"]
    # 旧侧可解析：max block CC 与 max function CC 均非空
    assert core.before_max_block_cc is not None
    assert core.before_max_function_cc is not None
    # core.py 旧侧：calc 含 1 个 if → 函数 CC 2；无类块，块 CC 同为 2
    assert core.before_max_function_cc == 2
    assert core.before_max_block_cc == 2

    gone = files["gone.py"]
    # DELETED：旧侧存在且解析成功，before_max_* 非空（绝不填零）
    assert gone.change_type == "DELETED"
    assert gone.before_max_function_cc is not None
    assert gone.before_max_block_cc is not None

    bad = files["bad.py"]
    # AST_ERROR：旧侧快照缺失，before_max_* 为 null
    assert bad.analysis_status == "AST_ERROR"
    assert bad.before_max_block_cc is None
    assert bad.before_max_function_cc is None

    renamed = files["new.py"]
    assert renamed.old_path == "old.py"
    assert renamed.before_max_function_cc is not None


def _dup_repo(tmp_path):
    """base：两个同名 dup；tip：一个 dup（制造歧义 UNMATCHED）。"""
    repo = tmp_path / "dup_repo"
    repo.mkdir()
    _git(str(repo), "init", "-q", "-b", "main")
    _git(str(repo), "config", "user.email", "t@t.example.com")
    _git(str(repo), "config", "user.name", "tester")
    (repo / "core.py").write_text(
        "def dup():\n    return 1\n\n\ndef dup():\n    return 2\n",
        encoding="utf-8")
    _git(str(repo), "add", "-A")
    _git(str(repo), "commit", "-q", "-m", "base")
    c1 = _git(str(repo), "rev-parse", "HEAD")
    (repo / "core.py").write_text("def dup():\n    return 3\n", encoding="utf-8")
    _git(str(repo), "add", "-A")
    _git(str(repo), "commit", "-q", "-m", "tip")
    c2 = _git(str(repo), "rev-parse", "HEAD")
    return str(repo), c1, c2


def test_unmatched_functions_listed_in_summary(tmp_path):
    """REV-03：UNMATCHED 函数在 summary 中单列清单（pr/path/qualified_name/原因）。"""
    git_path, c1, c2 = _dup_repo(tmp_path)
    trace = _trace_run(git_path, c2)
    run = _new_run(trace, digest="digest-unmatched")
    analyze_changeset(run, _record(c1, c2), git_path)

    unmatched = FunctionChange.objects.filter(
        file__changeset__run=run, change_type="UNMATCHED")
    assert unmatched.count() == 3

    changesets, files, functions = (
        ChangeSet.objects.filter(run=run),
        FileChange.objects.filter(changeset__run=run),
        FunctionChange.objects.filter(file__changeset__run=run),
    )
    summary = build_summary(run, list(changesets), list(files), list(functions))
    rows = summary["unmatched_function_rows"]
    assert len(rows) == 3
    for row in rows:
        assert row["pr"] == 721
        assert row["path"] == "core.py"
        assert row["qualified_name"] == "core.dup"
        assert row["unmatched_reason"] == "AMBIGUOUS_NAME"
    assert summary["counts"]["unmatched_functions"] == 3

    # 旧侧快照：唯一生产文件旧侧可解析，原因 OK
    snap = summary["before_snapshot"]
    assert snap["scope"] == "PRODUCTION"
    assert snap["files"] == 1
    assert snap["valid"] == 1
    assert snap["reasons"]["OK"] == 1
