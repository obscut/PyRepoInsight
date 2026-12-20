"""F04 输入适配单元测试（core/change_input.py）。

覆盖：
- TraceRun 非 SUCCESS / mode 非 RESEARCH 整次拒绝（ChangeInputError 原因码）；
- git_anchor 缺失 / 目录不存在 / SHA 不可核实；
- 逐条准入拒绝：等级非 A、链路撤销、Landing 非 CONFIRMED（ROLLBACK 排除）、
  base/head SHA 不齐、landed_commits 为空、落地提交父关系不可核实；
- 同一 PR 关联两个 Issue 只产生一条 InputRecord，issue_numbers 保留两个；
- 空输入正常结束（records=[] 不是错误）；
- 输入指纹确定性、与输入内容绑定、Issue 顺序无关；
- 全程离线：合成 Git 仓库 tmp_path + git init/commit，不访问 GitHub。
"""
import subprocess
from datetime import datetime, timezone

import pytest

from analysis.models import (
    CollectionRun,
    IssuePREdge,
    IssueSnapshot,
    Landing,
    PullRequestSnapshot,
    Repository,
    TraceRun,
)
from core.change_input import (
    ChangeInputError,
    InputRecord,
    build_input,
    input_digest,
    resolve_anchor,
)

pytestmark = pytest.mark.django_db

NOW = datetime(2026, 12, 18, tzinfo=timezone.utc)
_FAKE_SHA = "f" * 40


def _git(d, *args):
    out = subprocess.run(["git", "-C", d, *args],
                         capture_output=True, text=True)
    if out.returncode != 0:
        raise RuntimeError(f"git {' '.join(args)} -> {out.returncode}: "
                           f"{out.stderr}")
    return out.stdout.strip()


def _make_repo(tmp_path):
    """合成仓库：base 提交 → tip 落地提交。"""
    repo = tmp_path / "repo"
    repo.mkdir()
    _git(str(repo), "init", "-q", "-b", "main")
    _git(str(repo), "config", "user.email", "t@t.example.com")
    _git(str(repo), "config", "user.name", "tester")
    (repo / "old.py").write_text("def old_fn():\n    return 1\n",
                                 encoding="utf-8")
    _git(str(repo), "add", "-A")
    _git(str(repo), "commit", "-q", "-m", "base")
    base = _git(str(repo), "rev-parse", "HEAD")
    (repo / "old.py").write_text("def old_fn():\n    return 2\n",
                                 encoding="utf-8")
    _git(str(repo), "add", "-A")
    _git(str(repo), "commit", "-q", "-m", "fix")
    tip = _git(str(repo), "rev-parse", "HEAD")
    return str(repo), base, tip


def _bare_trace(git_anchor, state="SUCCESS", mode="RESEARCH"):
    repo = Repository.objects.create(slug="acme/widget", github_id=990001,
                                      node_id="n1")
    run = CollectionRun.objects.create(repository=repo, state="SUCCESS",
                                       profile="research")
    return TraceRun.objects.create(
        collection_run=run, manifest_sha256="a" * 64, rule_version="F03/1.2",
        git_anchor=git_anchor, mode=mode, state=state)


def _chain(git_path, anchor_sha, *, state="SUCCESS", mode="RESEARCH",
           grade="A", revoked=False, landing_status="CONFIRMED",
           base_sha="", head_sha="", landed=None, issues=(1,)):
    """构造最小 F03 冻结链：CollectionRun/TraceRun/Issue/PR/Edge/Landing。"""
    repo = Repository.objects.create(slug="acme/widget", github_id=990002,
                                      node_id="n2")
    run = CollectionRun.objects.create(repository=repo, state="SUCCESS",
                                       profile="research")
    trace = TraceRun.objects.create(
        collection_run=run, manifest_sha256="a" * 64, rule_version="F03/1.2",
        git_anchor=f"{git_path}@{anchor_sha}", mode=mode, state=state)
    pr = PullRequestSnapshot.objects.create(
        run=run, repository=repo, number=11, state="closed", merged_at=NOW,
        collected_at=NOW, payload_hash="b" * 64)
    for number in issues:
        issue = IssueSnapshot.objects.create(
            run=run, repository=repo, number=number, is_pull_request=False,
            title="bug", collected_at=NOW, payload_hash="c" * 64)
        IssuePREdge.objects.create(
            run=trace, issue_snapshot=issue, pr_snapshot=pr, grade=grade,
            revoked=revoked, classification="BUG_FIX", reason="合成样本")
    landing = Landing.objects.create(
        run=trace, pr_snapshot=pr, base_sha=base_sha, head_sha=head_sha,
        merge_strategy="MERGE", verification_method="MERGE_COMMIT_PARENTS",
        scope_status=landing_status, landed_commits=list(landed or []))
    return dict(trace=trace, pr=pr, landing=landing)


# ======================================================================
# 整次运行准入：TraceRun 状态 / 模式 / Git 锚点
# ======================================================================
def test_rejects_trace_run_not_success(tmp_path):
    git_path, _, tip = _make_repo(tmp_path)
    trace = _bare_trace(f"{git_path}@{tip}", state="FAILED")
    with pytest.raises(ChangeInputError, match="TRACE_RUN_NOT_SUCCESS"):
        build_input(trace, git_path=git_path)


def test_rejects_trace_run_not_research(tmp_path):
    git_path, _, tip = _make_repo(tmp_path)
    trace = _bare_trace(f"{git_path}@{tip}", mode="DIAGNOSTIC")
    with pytest.raises(ChangeInputError, match="TRACE_RUN_NOT_RESEARCH"):
        build_input(trace, git_path=git_path)


def test_anchor_missing_raises():
    trace = _bare_trace("")
    with pytest.raises(ChangeInputError, match="GIT_ANCHOR_MISSING"):
        build_input(trace, git_path="")


def test_anchor_dir_missing_raises(tmp_path):
    missing = str(tmp_path / "no-such-git-dir")
    trace = _bare_trace(f"{missing}@{_FAKE_SHA}")
    with pytest.raises(ChangeInputError, match="GIT_ANCHOR_DIR_MISSING"):
        resolve_anchor(trace, "")


def test_anchor_sha_invalid_raises(tmp_path):
    git_path, _, _ = _make_repo(tmp_path)
    trace = _bare_trace(f"{git_path}@{_FAKE_SHA}")
    with pytest.raises(ChangeInputError, match="GIT_ANCHOR_SHA_INVALID"):
        resolve_anchor(trace, git_path)


def test_resolve_anchor_path_override(tmp_path):
    git_path, _, tip = _make_repo(tmp_path)
    # 锚点内 PATH 不存在，--git 覆盖后以覆盖目录核实 SHA
    trace = _bare_trace(f"old/path@{tip}")
    path, sha = resolve_anchor(trace, git_path_override=git_path)
    assert path == git_path
    assert sha == tip


# ======================================================================
# 逐条拒绝原因（不中断整次运行，记入 rejections）
# ======================================================================
def test_reject_non_a_grade(tmp_path):
    git_path, base, tip = _make_repo(tmp_path)
    chain = _chain(git_path, tip, grade="B", base_sha=base, head_sha=tip,
                   landed=[tip])
    result = build_input(chain["trace"], git_path=git_path)
    assert result.records == []
    assert len(result.rejections) == 1
    rej = result.rejections[0]
    assert rej["pr"] == 11 and rej["issue"] == 1
    assert "等级 B 非 A" in rej["reason"]


def test_reject_revoked_edge(tmp_path):
    git_path, base, tip = _make_repo(tmp_path)
    chain = _chain(git_path, tip, revoked=True, base_sha=base, head_sha=tip,
                   landed=[tip])
    result = build_input(chain["trace"], git_path=git_path)
    assert result.records == []
    assert "链路已撤销" in result.rejections[0]["reason"]


def test_reject_landing_rollback(tmp_path):
    git_path, base, tip = _make_repo(tmp_path)
    chain = _chain(git_path, tip, landing_status="ROLLBACK",
                   base_sha=base, head_sha=tip, landed=[tip])
    result = build_input(chain["trace"], git_path=git_path)
    assert result.records == []
    assert "非 CONFIRMED" in result.rejections[0]["reason"]


def test_reject_landing_unverified(tmp_path):
    git_path, base, tip = _make_repo(tmp_path)
    chain = _chain(git_path, tip, landing_status="UNVERIFIED",
                   base_sha=base, head_sha=tip, landed=[tip])
    result = build_input(chain["trace"], git_path=git_path)
    assert result.records == []
    assert "UNVERIFIED" in result.rejections[0]["reason"]


def test_reject_sha_missing(tmp_path):
    git_path, _, tip = _make_repo(tmp_path)
    # CONFIRMED 但 base_sha 缺失（head_sha 保留 tip）
    chain = _chain(git_path, tip, base_sha="", head_sha=tip, landed=[tip])
    result = build_input(chain["trace"], git_path=git_path)
    assert result.records == []
    assert "base_sha/head_sha 不齐" in result.rejections[0]["reason"]


def test_reject_landed_commits_empty(tmp_path):
    git_path, base, tip = _make_repo(tmp_path)
    chain = _chain(git_path, tip, base_sha=base, head_sha=tip, landed=[])
    result = build_input(chain["trace"], git_path=git_path)
    assert result.records == []
    assert "landed_commits 为空" in result.rejections[0]["reason"]


def test_reject_landed_commit_parent_unverifiable(tmp_path):
    git_path, _, tip = _make_repo(tmp_path)
    # 锚点 SHA 可核实；landed_commits 指向本地不存在的提交，第一父无法核实
    chain = _chain(git_path, tip, base_sha=_FAKE_SHA,
                   head_sha=_FAKE_SHA, landed=[_FAKE_SHA])
    result = build_input(chain["trace"], git_path=git_path)
    assert result.records == []
    assert "第一父" in result.rejections[0]["reason"]


# ======================================================================
# 合格记录 / 多 Issue 单 PR 去重 / 空输入
# ======================================================================
def test_valid_record_fields(tmp_path):
    git_path, base, tip = _make_repo(tmp_path)
    chain = _chain(git_path, tip, base_sha=base, head_sha=tip, landed=[tip])
    result = build_input(chain["trace"], git_path=git_path)

    assert result.rejections == []
    assert result.git_path == git_path
    assert result.anchor_sha == tip
    assert len(result.records) == 1
    rec = result.records[0]
    assert rec.pr_number == 11
    assert rec.issue_numbers == [1]
    # before = 落地提交首个的第一父（变更前基线），after = 末个落地提交
    assert rec.base_sha == base
    assert rec.head_sha == tip
    assert rec.landed_commits == [tip]
    assert rec.merge_strategy == "MERGE"
    assert rec.verification_method == "MERGE_COMMIT_PARENTS"


def test_single_pr_two_issues_deduplicated(tmp_path):
    git_path, base, tip = _make_repo(tmp_path)
    chain = _chain(git_path, tip, base_sha=base, head_sha=tip, landed=[tip],
                   issues=(1, 2))
    result = build_input(chain["trace"], git_path=git_path)

    # 同一 PR 只计一次变更，issue_numbers 保留两个且升序
    assert len(result.records) == 1
    rec = result.records[0]
    assert rec.issue_numbers == [1, 2]
    assert rec.base_sha == base and rec.head_sha == tip
    assert result.rejections == []


def test_empty_input_is_not_error(tmp_path):
    git_path, _, tip = _make_repo(tmp_path)
    trace = _bare_trace(f"{git_path}@{tip}")
    result = build_input(trace, git_path=git_path)
    assert result.records == []
    assert result.rejections == []


# ======================================================================
# 输入指纹确定性
# ======================================================================
def _rec(pr, issues, base, head, commits):
    return InputRecord(
        pr_number=pr, issue_numbers=list(issues), base_sha=base,
        head_sha=head, landed_commits=list(commits),
        merge_strategy="MERGE", verification_method="MERGE_COMMIT_PARENTS")


def test_digest_deterministic_issue_order_independent():
    r1 = _rec(11, [1, 2], "b" * 40, "h" * 40, ["c1"])
    r2 = _rec(11, [2, 1], "b" * 40, "h" * 40, ["c1"])
    assert input_digest([r1]) == input_digest([r2])


def test_digest_binds_to_input_content():
    r1 = _rec(11, [1], "b" * 40, "h" * 40, ["c1"])
    r2 = _rec(11, [2], "b" * 40, "h" * 40, ["c1"])
    r3 = _rec(11, [1], "b" * 40, "h" * 40, ["c2"])
    assert input_digest([r1]) != input_digest([r2])
    assert input_digest([r1]) != input_digest([r3])


def test_digest_empty_records_stable():
    assert input_digest([]) == input_digest([])
