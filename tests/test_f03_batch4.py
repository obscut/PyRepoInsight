"""F03.4 验收：导出产物与 trace 管理命令
（docs/F03-plan.md §3 F03.4 退出条件：同一输入顺序扰动后结果稳定；
输出不含令牌和完整正文；F04 仅接收有仓库、唯一 PR、已验证基线与目标 SHA、
类别及出处的记录；RQ1 分母/分子口径；没有完整分母时不报覆盖率）。
"""
import csv
import hashlib
import json
import subprocess
from datetime import datetime, timedelta, timezone

import pytest
from django.core.management import call_command
from django.core.management.base import CommandError

from analysis.management.commands.collection_manifest import snapshot
from analysis.models import (
    Repository,
    CollectionRun,
    CollectionCoverage,
    CollectionPage,
    IssueSnapshot,
    PullRequestSnapshot,
    GitHubEvent,
    TraceRun,
)
from core import raw_payloads
from core.collector import _protocol_hash
from core.github_client import REST_API_VERSION
from core.trace_grades import apply_grades
from core.trace_input import TraceContext, TraceInputError, sha256_file
from core.trace_landings import build_landings
from core.trace_links import build
from core.trace_report import export, SUMMARY_SCHEMA

pytestmark = pytest.mark.django_db

OWNER, NAME = "acme", "widget"
NOW = datetime(2026, 12, 1, tzinfo=timezone.utc)
_counter = [0]


def _repo(github_id=None, slug=None):
    _counter[0] += 1
    if github_id is None:
        github_id = 400000 + _counter[0]
    if slug is None:
        slug = f"{OWNER}/{NAME}"
    return Repository.objects.create(
        slug=slug, github_id=github_id, node_id=f"n{_counter[0]}")


def _run(state="SUCCESS", profile="research", repo=None):
    repo = repo or _repo()
    run = CollectionRun.objects.create(
        repository=repo, state=state, profile=profile,
        protocol_hash=_protocol_hash(),
        api_version=REST_API_VERSION)
    CollectionCoverage.objects.create(
        run=run, execution_success=True, scope_complete=True,
        population_complete=True, evidence_complete=True)
    body = json.dumps([{"n": 1}]).encode()
    h = hashlib.sha256(body).hexdigest()
    CollectionPage.objects.create(
        run=run, stream="issues", target_key=f"{repo.slug}#issues",
        page_index=1, request_url="https://api.github.com/x", http_status=200,
        raw_payload_location=raw_payloads.save(body, h), raw_payload_hash=h,
        fetched_at=NOW)
    return run


def _issue(run, number, body="", title="", labels=None, closed=True,
           created_at=NOW):
    return IssueSnapshot.objects.create(
        run=run, repository=run.repository, number=number,
        is_pull_request=False, title=title, body=body,
        labels=labels or [], created_at=created_at,
        closed_at=NOW if closed else None, collected_at=NOW,
        payload_hash="p" * 64)


def _pr(run, number, base_sha="", head_sha="", merge_sha="", merged=True,
        merged_at=NOW):
    if merge_sha:
        status, source = "AVAILABLE", "GRAPHQL_MERGE_COMMIT"
    else:
        status, source = "", ""
    return PullRequestSnapshot.objects.create(
        run=run, repository=run.repository, number=number,
        state="closed" if merged else "open", title="", body="",
        labels=[], created_at=NOW, merged_at=merged_at if merged else None,
        observed_base_sha=base_sha, observed_head_sha=head_sha,
        observed_merge_sha=merge_sha, merge_sha_status=status,
        merge_sha_source=source, head_ref="", head_repository_id=None,
        collected_at=NOW, payload_hash="p" * 64)


def _event(run, kind, number, type_, payload=None, created_at=NOW,
           source_id=None, timestamp_source="CREATED_AT"):
    _counter[0] += 1
    return GitHubEvent.objects.create(
        run=run, source_id=source_id or f"ev{_counter[0]}", type=type_,
        payload=payload or {}, target_kind=kind, target_number=number,
        created_at=created_at, collected_at=NOW,
        timestamp_source=timestamp_source, payload_hash="e" * 64)


def _receipt(run, tmp_path, name="receipt.json"):
    path = tmp_path / name
    path.write_text(json.dumps(snapshot(run.id), default=str), encoding="utf-8")
    return path


def _git(d, *args, check=True):
    out = subprocess.run(["git", "-C", d, *args],
                         capture_output=True, text=True)
    if check and out.returncode != 0:
        raise RuntimeError(f"git {' '.join(args)} -> {out.returncode}: "
                           f"{out.stderr}")
    return out.stdout.strip()


def _new_repo(tmp_path):
    repo = tmp_path / "repo"
    repo.mkdir()
    _git(repo, "init", "-b", "main")
    _git(repo, "config", "user.email", "t@t")
    _git(repo, "config", "user.name", "t")
    return str(repo)


def _commit(repo, msg, file_=None, content=""):
    if file_:
        with open(f"{repo}/{file_}", "w", encoding="utf-8") as f:
            f.write(content)
        _git(repo, "add", file_)
    _git(repo, "commit", "--allow-empty", "-m", msg)
    return _git(repo, "rev-parse", "HEAD")


def _merge_scenario(repo):
    base = _commit(repo, "base", "a.txt", "a\n")
    _git(repo, "checkout", "-b", "f1")
    _commit(repo, "feat a", "b.txt", "b\n")
    head = _commit(repo, "feat b", "c.txt", "c\n")
    _git(repo, "checkout", "main")
    _git(repo, "merge", "--no-ff", "f1", "-m", "Merge PR #11")
    merge = _git(repo, "rev-parse", "HEAD")
    return dict(base=base, head=head, merge=merge)


def _second_merge_scenario(repo):
    """在已有 merge 基础上再造第二个合并（第二 PR 的落地）。"""
    first_tip = _git(repo, "rev-parse", "HEAD")
    _git(repo, "checkout", "-b", "f2")
    _commit(repo, "feat c", "d.txt", "d\n")
    head = _commit(repo, "feat d", "e.txt", "e\n")
    _git(repo, "checkout", "main")
    _git(repo, "merge", "--no-ff", "f2", "-m", "Merge PR #12")
    merge = _git(repo, "rev-parse", "HEAD")
    return dict(base=first_tip, head=head, merge=merge)


def _pipeline(run, tmp_path, git_path="", mode="RESEARCH", receipt_name="receipt.json"):
    path = _receipt(run, tmp_path, name=receipt_name)
    ctx = TraceContext(run.id, str(path), sha256_file(path),
                       git_path=git_path, mode=mode)
    ctx.begin()
    build(ctx)
    build_landings(ctx)
    apply_grades(ctx)
    return ctx


def _read(path):
    with open(path, encoding="utf-8") as f:
        return f.read()


# ======================================================================
# 导出确定性 / 不含令牌与正文 / CSV 内容
# ======================================================================
def test_export_files_stable_bytes(tmp_path):
    repo = _new_repo(tmp_path)
    sc = _merge_scenario(repo)
    run = _run()
    _issue(run, 1, labels=["bug"])
    _pr(run, 11, base_sha=sc["base"], head_sha=sc["head"],
        merge_sha=sc["merge"])
    _event(run, "issue", 1, "closed", {"commit_id": sc["merge"]})
    ctx = _pipeline(run, tmp_path, git_path=repo)

    out1 = tmp_path / "out1"
    out2 = tmp_path / "out2"
    paths1 = export(ctx, str(out1))
    paths2 = export(ctx, str(out2))

    assert set(paths1) == {"edges", "landings", "exclusions", "summary"}
    for name in paths1:
        assert _read(paths1[name]) == _read(paths2[name])
    ctx.finish(True)


def test_export_no_token_no_body(tmp_path):
    repo = _new_repo(tmp_path)
    sc = _merge_scenario(repo)
    run = _run()
    secret = "ghp_ABC123secretTOKENxyz"
    marker = "LONG_BODY_MARKER_XYZ"
    _issue(run, 1, body=f"Fixes #11 with {secret}\n{marker}",
           labels=["bug"])
    _pr(run, 11, base_sha=sc["base"], head_sha=sc["head"],
        merge_sha=sc["merge"])
    _event(run, "issue", 1, "closed", {"commit_id": sc["merge"],
                                       "token": secret})
    ctx = _pipeline(run, tmp_path, git_path=repo)

    paths = export(ctx, str(tmp_path / "out"))

    for path in paths.values():
        content = _read(path)
        assert secret not in content
        assert marker not in content
    ctx.finish(True)


def test_edges_csv_grade_a_row(tmp_path):
    repo = _new_repo(tmp_path)
    sc = _merge_scenario(repo)
    run = _run()
    _issue(run, 1, labels=["bug"])
    _pr(run, 11, base_sha=sc["base"], head_sha=sc["head"],
        merge_sha=sc["merge"])
    _event(run, "issue", 1, "closed", {"commit_id": sc["merge"]})
    ctx = _pipeline(run, tmp_path, git_path=repo)

    paths = export(ctx, str(tmp_path / "out"))
    rows = _rows_of(paths["edges"])
    row = rows[0]

    assert row["issue"] == "1" and row["pr"] == "11"
    assert row["grade"] == "A"
    assert row["classification"] == "BUG_FIX"
    assert "CLOSING_EVENT" in row["evidence_types"]
    assert "等级 A" in row["reason"]
    ctx.finish(True)


def test_landings_csv_rollback(tmp_path):
    repo = _new_repo(tmp_path)
    sc = _merge_scenario(repo)
    _git(repo, "revert", "-m", "1", "--no-edit", sc["merge"])
    run = _run()
    _pr(run, 11, base_sha=sc["base"], head_sha=sc["head"],
        merge_sha=sc["merge"])
    ctx = _pipeline(run, tmp_path, git_path=repo)

    paths = export(ctx, str(tmp_path / "out"))
    rows = _rows_of(paths["landings"])
    row = rows[0]

    assert row["pr"] == "11"
    assert row["scope_status"] == "ROLLBACK"
    assert row["landed_commits"] == ""
    assert "回滚" in row["error_reason"]
    ctx.finish(True)


# ======================================================================
# exclusions：撤销 / 混合 / 缺口 / 多 PR
# ======================================================================
def _rows_of(path):
    with open(path, newline="", encoding="utf-8") as f:
        return list(csv.DictReader(f))


def test_exclusions_revoked_and_mixed(tmp_path):
    repo = _new_repo(tmp_path)
    sc = _merge_scenario(repo)
    run = _run()
    _issue(run, 1, labels=["bug"])
    _pr(run, 11, base_sha=sc["base"], head_sha=sc["head"],
        merge_sha=sc["merge"])
    _event(run, "issue", 1, "closed", {"commit_id": sc["merge"]})
    _event(run, "issue", 1, "reopened", {}, created_at=NOW + timedelta(hours=1))
    _issue(run, 2, labels=["bug", "enhancement"], closed=False)
    _pr(run, 12)
    _event(run, "issue", 2, "cross-referenced",
           {"source": {"type": "pull_request",
                       "issue": {"number": 12,
                                 "repository": {"owner": {"login": OWNER},
                                                "name": NAME}}}})
    ctx = _pipeline(run, tmp_path, git_path=repo)

    rows = _rows_of(export(ctx, str(tmp_path / "out"))["exclusions"])
    cats = {r["category"] for r in rows}
    assert "revoked" in cats
    assert "mixed" in cats
    revoked = [r for r in rows if r["category"] == "revoked"]
    assert any("issue#1" in r["key"] for r in revoked)
    ctx.finish(True)


def test_exclusions_gaps(tmp_path):
    run = _run()
    _issue(run, 1, labels=["bug"])
    _event(run, "issue", 1, "closed", {"commit_id": "d" * 40})
    ctx = _pipeline(run, tmp_path)

    rows = _rows_of(export(ctx, str(tmp_path / "out"))["exclusions"])
    gap_rows = [r for r in rows if r["category"].startswith("gap:")]
    assert gap_rows
    assert any("missing_referenced_objects" in r["category"]
               for r in gap_rows)
    ctx.finish(True)


def test_exclusions_multi_pr(tmp_path):
    repo = _new_repo(tmp_path)
    sc1 = _merge_scenario(repo)
    sc2 = _second_merge_scenario(repo)
    run = _run()
    _issue(run, 1, labels=["bug"])
    _pr(run, 11, base_sha=sc1["base"], head_sha=sc1["head"],
        merge_sha=sc1["merge"])
    _pr(run, 12, base_sha=sc2["base"], head_sha=sc2["head"],
        merge_sha=sc2["merge"])
    _event(run, "issue", 1, "closed", {"commit_id": sc1["merge"]})
    _event(run, "issue", 1, "closed", {"commit_id": sc2["merge"]})
    ctx = _pipeline(run, tmp_path, git_path=repo)

    paths = export(ctx, str(tmp_path / "out"))
    summary = json.loads(_read(paths["summary"]))

    assert summary["counts"]["f04_input"] == 0
    rows = _rows_of(paths["exclusions"])
    assert any(r["category"] == "multi_pr" for r in rows)
    ctx.finish(True)


# ======================================================================
# summary.json：schema / f04_input / RQ1 / audit
# ======================================================================
def test_summary_schema_and_f04_input(tmp_path):
    repo = _new_repo(tmp_path)
    sc = _merge_scenario(repo)
    run = _run()
    _issue(run, 1, labels=["bug"])
    _pr(run, 11, base_sha=sc["base"], head_sha=sc["head"],
        merge_sha=sc["merge"])
    _event(run, "issue", 1, "closed", {"commit_id": sc["merge"]})
    ctx = _pipeline(run, tmp_path, git_path=repo)

    summary = json.loads(
        _read(export(ctx, str(tmp_path / "out"))["summary"]))

    assert summary["schema"] == SUMMARY_SCHEMA
    assert summary["mode"] == "RESEARCH"
    assert summary["counts"]["grade_a"] == 1
    assert summary["counts"]["f04_input"] == 1
    rec = summary["f04_input"][0]
    assert rec["repository"] == f"{OWNER}/{NAME}"
    assert rec["issue"] == 1 and rec["pr"] == 11
    assert rec["classification"] == "BUG_FIX"
    assert rec["base_sha"] == sc["base"] and rec["head_sha"] == sc["head"]
    assert rec["before_sha"] == sc["base"] and rec["after_sha"] == sc["merge"]
    assert rec["landed_commits"] == [sc["merge"]]
    assert rec["verification_method"] == "MERGE_COMMIT_PARENTS"
    assert any(e["type"] == "CLOSING_EVENT" for e in rec["evidence"])
    audit = summary["audit"]
    assert set(audit) == {"reviewer", "bug_sample", "feature_sample",
                          "sample_count", "correct_count", "notes"}
    ctx.finish(True)


def test_rq1_denominator_numerator(tmp_path):
    repo = _new_repo(tmp_path)
    sc = _merge_scenario(repo)
    run = _run()
    bug1 = _issue(run, 1, labels=["bug"])
    bug2 = _issue(run, 2, labels=["bug"])
    _issue(run, 3, labels=["bug"])          # 无 A 级链
    _issue(run, 4, labels=["enhancement"])  # Feature，不入分母
    _pr(run, 11, base_sha=sc["base"], head_sha=sc["head"],
        merge_sha=sc["merge"])
    _event(run, "issue", 1, "closed", {"commit_id": sc["merge"]})
    _event(run, "issue", 2, "closed", {"commit_id": sc["merge"]})
    ctx = _pipeline(run, tmp_path, git_path=repo)

    summary = json.loads(
        _read(export(ctx, str(tmp_path / "out"))["summary"]))

    assert summary["rq1"]["denominator"] == 3
    assert summary["rq1"]["numerator"] == 2
    assert summary["rq1"]["coverage_reported"] is True
    assert summary["rq1"]["coverage"] == round(2 / 3, 4)
    ctx.finish(True)


def test_rq1_no_denominator_no_coverage(tmp_path):
    repo = _new_repo(tmp_path)
    sc = _merge_scenario(repo)
    run = _run()
    _issue(run, 1, labels=["enhancement"])
    _pr(run, 11, base_sha=sc["base"], head_sha=sc["head"],
        merge_sha=sc["merge"])
    _event(run, "issue", 1, "closed", {"commit_id": sc["merge"]})
    ctx = _pipeline(run, tmp_path, git_path=repo)

    summary = json.loads(
        _read(export(ctx, str(tmp_path / "out"))["summary"]))

    assert summary["rq1"]["denominator"] == 0
    assert summary["rq1"]["coverage_reported"] is False
    assert summary["rq1"]["coverage"] is None
    ctx.finish(True)


def test_rq1_diagnostic_no_coverage(tmp_path):
    repo = _new_repo(tmp_path)
    sc = _merge_scenario(repo)
    run = _run()
    _issue(run, 1, labels=["bug"])
    _pr(run, 11, base_sha=sc["base"], head_sha=sc["head"],
        merge_sha=sc["merge"])
    _event(run, "issue", 1, "closed", {"commit_id": sc["merge"]})
    ctx = _pipeline(run, tmp_path, git_path=repo, mode="DIAGNOSTIC")

    summary = json.loads(
        _read(export(ctx, str(tmp_path / "out"))["summary"]))

    assert summary["f04_input"] == []
    assert summary["rq1"]["denominator"] == 1
    assert summary["rq1"]["numerator"] == 1
    assert summary["rq1"]["coverage_reported"] is False
    ctx.finish(True)


def test_order_perturbation_stable(tmp_path):
    """同一输入（事件插入顺序颠倒）导出结果稳定。"""
    repo = _new_repo(tmp_path)
    sc = _merge_scenario(repo)
    shared = _repo()  # 同一仓库对象承载两次采集运行
    run_a = _run(repo=shared)
    _issue(run_a, 2, closed=False)
    _pr(run_a, 12, base_sha=sc["base"], head_sha=sc["head"],
        merge_sha=sc["merge"])
    _event(run_a, "issue", 2, "closed", {"commit_id": sc["merge"]},
           source_id="ev1")
    _event(run_a, "issue", 2, "cross-referenced",
           {"source": {"type": "pull_request",
                       "issue": {"number": 12,
                                 "repository": {"owner": {"login": OWNER},
                                                "name": NAME}}}},
           source_id="ev2")
    ctx_a = _pipeline(run_a, tmp_path, git_path=repo,
                      receipt_name="receipt_a.json")
    paths_a = export(ctx_a, str(tmp_path / "out_a"))

    run_b = _run(repo=shared)
    _issue(run_b, 2, closed=False)
    _pr(run_b, 12, base_sha=sc["base"], head_sha=sc["head"],
        merge_sha=sc["merge"])
    _event(run_b, "issue", 2, "cross-referenced",
           {"source": {"type": "pull_request",
                       "issue": {"number": 12,
                                 "repository": {"owner": {"login": OWNER},
                                                "name": NAME}}}},
           source_id="ev2")
    _event(run_b, "issue", 2, "closed", {"commit_id": sc["merge"]},
           source_id="ev1")
    ctx_b = _pipeline(run_b, tmp_path, git_path=repo,
                      receipt_name="receipt_b.json")
    paths_b = export(ctx_b, str(tmp_path / "out_b"))

    for name in ("edges", "landings", "exclusions"):
        assert _read(paths_a[name]) == _read(paths_b[name])
    sum_a = json.loads(_read(paths_a["summary"]))
    sum_b = json.loads(_read(paths_b["summary"]))
    assert sum_a["manifest_sha256"] != sum_b["manifest_sha256"]
    for key in ("collection_run", "trace_run", "manifest_sha256",
                "evidence_manifest_sha256"):
        sum_a.pop(key)
        sum_b.pop(key)
    assert sum_a == sum_b
    ctx_a.finish(True)
    ctx_b.finish(True)


# ======================================================================
# trace 管理命令：端到端 / 失败终态 / 零写入 / 只读重跑
# ======================================================================
def test_trace_command_end_to_end(tmp_path):
    repo = _new_repo(tmp_path)
    sc = _merge_scenario(repo)
    run = _run()
    _issue(run, 1, labels=["bug"])
    _pr(run, 11, base_sha=sc["base"], head_sha=sc["head"],
        merge_sha=sc["merge"])
    _event(run, "issue", 1, "closed", {"commit_id": sc["merge"]})
    receipt = _receipt(run, tmp_path)
    outdir = tmp_path / "out"

    paths = call_command(
        "trace", collection=run.id, manifest=str(receipt),
        git=repo, output=str(outdir), mode="research", verbosity=0)

    for name in ("edges", "landings", "exclusions", "summary"):
        assert (outdir / f"{name}.{'json' if name == 'summary' else 'csv'}"
                ).exists()
    tr = TraceRun.objects.get(collection_run=run)
    assert tr.state == "SUCCESS"
    summary = json.loads(_read(outdir / "summary.json"))
    assert summary["counts"]["grade_a"] == 1
    assert summary["counts"]["f04_input"] == 1


def test_trace_command_failure_marks_failed(tmp_path):
    repo = _new_repo(tmp_path)
    sc = _merge_scenario(repo)
    run = _run()
    _issue(run, 1, labels=["bug"])
    _pr(run, 11, base_sha=sc["base"], head_sha=sc["head"],
        merge_sha=sc["merge"])
    _event(run, "issue", 1, "closed", {"commit_id": sc["merge"]})
    receipt = _receipt(run, tmp_path)
    expected = sha256_file(receipt)
    # 篡改清单 → 带 expected-sha256 时 begin 拒绝，TraceRun 不得被创建/改写
    receipt.write_text(receipt.read_text(encoding="utf-8") + "\n",
                       encoding="utf-8")

    with pytest.raises(CommandError):
        call_command("trace", collection=run.id, manifest=str(receipt),
                     expected_sha256=expected, git=repo,
                     output=str(tmp_path / "out"), verbosity=0)

    assert TraceRun.objects.filter(collection_run=run).count() == 0


def test_trace_command_abort_marks_failed(tmp_path, monkeypatch):
    """begin 成功但导出阶段失败 → abort 将 TraceRun 置 FAILED。"""
    repo = _new_repo(tmp_path)
    sc = _merge_scenario(repo)
    run = _run()
    _issue(run, 1, labels=["bug"])
    _pr(run, 11, base_sha=sc["base"], head_sha=sc["head"],
        merge_sha=sc["merge"])
    _event(run, "issue", 1, "closed", {"commit_id": sc["merge"]})
    receipt = _receipt(run, tmp_path)

    def boom(ctx, output_dir):
        raise TraceInputError("EXPORT_FAILED", "导出失败")

    monkeypatch.setattr("analysis.management.commands.trace.export", boom)
    with pytest.raises(CommandError):
        call_command("trace", collection=run.id, manifest=str(receipt),
                     git=repo, output=str(tmp_path / "out"), verbosity=0)

    tr = TraceRun.objects.get(collection_run=run)
    assert tr.state == "FAILED"
    assert "EXPORT_FAILED" in tr.error


def test_trace_command_zero_writes_f02(tmp_path):
    repo = _new_repo(tmp_path)
    sc = _merge_scenario(repo)
    run = _run()
    _issue(run, 1, labels=["bug"])
    _pr(run, 11, base_sha=sc["base"], head_sha=sc["head"],
        merge_sha=sc["merge"])
    _event(run, "issue", 1, "closed", {"commit_id": sc["merge"]})
    receipt = _receipt(run, tmp_path)
    before = (CollectionRun.objects.count(), IssueSnapshot.objects.count(),
              PullRequestSnapshot.objects.count(),
              GitHubEvent.objects.count())

    call_command("trace", collection=run.id, manifest=str(receipt),
                 git=repo, output=str(tmp_path / "out"), verbosity=0)

    after = (CollectionRun.objects.count(), IssueSnapshot.objects.count(),
             PullRequestSnapshot.objects.count(),
             GitHubEvent.objects.count())
    assert before == after


def test_trace_command_rerun_readonly(tmp_path):
    repo = _new_repo(tmp_path)
    sc = _merge_scenario(repo)
    run = _run()
    _issue(run, 1, labels=["bug"])
    _pr(run, 11, base_sha=sc["base"], head_sha=sc["head"],
        merge_sha=sc["merge"])
    _event(run, "issue", 1, "closed", {"commit_id": sc["merge"]})
    receipt = _receipt(run, tmp_path)

    call_command("trace", collection=run.id, manifest=str(receipt),
                 git=repo, output=str(tmp_path / "out1"), verbosity=0)
    with pytest.raises(CommandError):
        call_command("trace", collection=run.id, manifest=str(receipt),
                     git=repo, output=str(tmp_path / "out2"), verbosity=0)

    tr = TraceRun.objects.get(collection_run=run)
    assert tr.state == "SUCCESS"
    assert "只读" not in (tr.error or "")


def test_confirmed_body_only_and_cutoff_are_not_grade_a(tmp_path):
    repo = _new_repo(tmp_path)
    sc = _merge_scenario(repo)
    run = _run()
    run.window_end = NOW + timedelta(days=1)
    run.save()
    _issue(run, 1, labels=["bug"])
    pr = _pr(run, 11, base_sha=sc["base"], head_sha=sc["head"], merge_sha=sc["merge"])
    pr.body = "Fixes #1"
    pr.save()
    _event(run, "issue", 1, "closed", {"commit_id": sc["merge"]}, created_at=run.window_end)
    ctx = _pipeline(run, tmp_path, git_path=repo)
    result = json.loads(_read(export(ctx, tmp_path / "output")["summary"]))
    assert result["counts"]["grade_b"] == 1
    assert result["rq1"]["numerator"] == 0 and not result["f04_input"]
    assert result["evidence_audit"]["b_with_confirmed_landing"] == 1


def test_pr_once_for_two_issues(tmp_path):
    repo = _new_repo(tmp_path)
    sc = _merge_scenario(repo)
    run = _run()
    _pr(run, 11, base_sha=sc["base"], head_sha=sc["head"], merge_sha=sc["merge"])
    for n in (1, 2):
        _issue(run, n, labels=["bug"])
        _event(run, "issue", n, "closed", {"commit_id": sc["merge"]})
    ctx = _pipeline(run, tmp_path, git_path=repo)
    result = json.loads(_read(export(ctx, tmp_path / "output")["summary"]))
    assert result["rq1"]["numerator"] == 2
    assert [row["issues"] for row in result["f04_input"]] == [[1, 2]]


def test_snapshot_drift_before_start(tmp_path):
    run = _run()
    issue = _issue(run, 1)
    receipt = _receipt(run, tmp_path)
    issue.title = "changed"
    issue.save()
    with pytest.raises(TraceInputError, match="MANIFEST_STALE"):
        TraceContext(run.id, receipt, sha256_file(receipt)).begin()


def test_release_and_debug_are_not_bugs():
    from core.trace_classify import classify_issue
    run = _run()
    for n, title in enumerate(["Version 0.11.0", "Documentation", "Not a bug"], 1):
        assert classify_issue(_issue(run, n, title=title, body="errors")).category == "OTHER"
    assert classify_issue(_issue(run, 4, title="debug logger")).category != "BUG"
