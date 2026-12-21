"""F03.4 导出模块（docs/F03-plan.md §3 命令输出）。

- edges.csv / landings.csv / exclusions.csv / summary.json；
- 稳定排序、排除易变时间戳：同一输入重复导出字节一致；
- 输出不含令牌与完整正文（仅 curated 依据文本，绝不携带快照 body/payload）；
- summary.json schema "F03-summary-1"，含 counts / gaps / rq1 / f04_input / audit；
- F04 仅接收：A 级 + 未撤销 + 分类明确（BUG_FIX/FEATURE）+ Landing CONFIRMED
  + 该 Issue 的 A 级 PR 唯一；不满足者进 exclusions.csv 单列原因。
"""
from __future__ import annotations

import csv
import json
from collections import Counter
from pathlib import Path

from analysis.models import GitHubEvent, IssuePREdge, IssueSnapshot, Landing
from core import trace_eligibility
from core.trace_classify import (
    BUG_KEYWORDS, BUG_LABELS, CATEGORY_BUG, classify_issue, label_names,
)
from core.trace_input import RULE_VERSION, FrozenCollection
from core.trace_git import commit_parents
from core.trace_landings import git_path_from_anchor

SUMMARY_SCHEMA = "F03-summary-1"
F04_CLASSIFICATIONS = ("BUG_FIX", "FEATURE")

EDGE_COLUMNS = ["issue", "pr", "grade", "classification", "revoked",
                "evidence_types", "evidence_count", "reason",
                "conflict_reason"]
LANDING_COLUMNS = ["pr", "base_sha", "head_sha", "merge_strategy",
                   "verification_method", "scope_status", "landed_commits",
                   "error_reason"]
EXCLUSION_COLUMNS = ["category", "key", "reason"]


def _stable(items) -> list:
    return sorted(items, key=lambda d: json.dumps(
        d, sort_keys=True, ensure_ascii=False))


def _edge_row(edge) -> dict:
    ev_types = sorted({ev.evidence_type for ev in edge.evidence.all()})
    return dict(
        issue=edge.issue_snapshot.number, pr=edge.pr_snapshot.number,
        grade=edge.grade, classification=edge.classification,
        revoked="yes" if edge.revoked else "no",
        evidence_types=",".join(ev_types),
        evidence_count=edge.evidence.count(),
        reason=edge.reason, conflict_reason=edge.conflict_reason)


def _landing_row(landing) -> dict:
    return dict(
        pr=landing.pr_snapshot.number, base_sha=landing.base_sha,
        head_sha=landing.head_sha, merge_strategy=landing.merge_strategy,
        verification_method=landing.verification_method,
        scope_status=landing.scope_status,
        landed_commits=" ".join(landing.landed_commits),
        error_reason=landing.error_reason)


def _evidence_rows(edge) -> list:
    rows = []
    for ev in edge.evidence.all().order_by("evidence_type", "source_key",
                                           "locator_hash"):
        rows.append(dict(type=ev.evidence_type,
                         source_stream=ev.source_stream,
                         source_key=ev.source_key,
                         locator_hash=ev.locator_hash))
    return rows


def _landing_of(ctx, edge):
    return Landing.objects.filter(
        run=ctx.trace_run, pr_snapshot=edge.pr_snapshot).first()


def _exclusion_rows(evaluation, gaps) -> list:
    """排除清单与 f04_input 同源于 trace_eligibility 评估结果，禁止本地另立规则。"""
    rows = []
    for item in evaluation["excluded"]:
        if item["category"] == "multi_pr":
            key = f"issue#{item['issue']}"
        else:
            key = f"issue#{item['issue']}-pr#{item['pr']}"
        rows.append(dict(category=item["category"], key=key, reason=item["reason"]))
    for name, items in gaps.as_dict().items():
        for item in _stable(items):
            rows.append(dict(
                category=f"gap:{name}",
                key=json.dumps(item, sort_keys=True, ensure_ascii=False),
                reason=json.dumps(item, sort_keys=True, ensure_ascii=False)))
    return sorted(rows, key=lambda r: (r["category"], r["key"], r["reason"]))


def _f04_input(ctx, evaluation) -> list:
    if ctx.mode != "RESEARCH":
        return []
    by_pr: dict = {}
    for item in evaluation["eligible"]:
        by_pr.setdefault(item.pr, []).append(item)
    records = []
    for pr_number in sorted(by_pr):
        items = by_pr[pr_number]
        landing = items[0].landing
        parents = commit_parents(git_path_from_anchor(ctx.trace_run.git_anchor),
                                 landing.landed_commits[0])
        if not parents:
            raise ValueError("无法确认 F04 变更前第一父提交")
        classes = sorted({it.classification for it in items})
        records.append(dict(
            issues=sorted(it.issue for it in items),
            before_sha=parents[0], after_sha=landing.landed_commits[-1],
            repository=ctx.frozen.run.repository.slug,
            issue=items[0].issue,
            pr=pr_number,
            classification=classes[0] if len(classes) == 1 else "MIXED",
            base_sha=landing.base_sha,
            head_sha=landing.head_sha,
            verification_method=landing.verification_method,
            landed_commits=list(landing.landed_commits),
            evidence=[row for it in items for row in _evidence_rows(it.edge)]))
    return records


def _in_window(issue, w_start, w_end) -> bool:
    if not issue.created_at and (w_start or w_end):
        return False
    if w_start and issue.created_at and issue.created_at < w_start:
        return False
    if w_end and issue.created_at and issue.created_at >= w_end:
        return False
    return True


def _rq1(ctx, edges) -> dict:
    """RQ1：主口径 = 严格 Bug 标签（Bug 标签字典命中，不用关键词回退）；
    关键词回退集合单列为敏感性分析，不进入主口径。"""
    run = ctx.frozen.run
    w_start, w_end = run.window_start, run.window_end
    strict = set()
    keyword_all = set()
    manual_review = 0
    for issue in IssueSnapshot.objects.filter(run=run, is_pull_request=False):
        if not _in_window(issue, w_start, w_end):
            continue
        labels = {str(l).strip().lower() for l in label_names(issue)}
        if labels & BUG_LABELS:
            strict.add(issue.number)
        cls = classify_issue(issue)
        if cls.category == CATEGORY_BUG:
            keyword_all.add(issue.number)
            if not (labels & BUG_LABELS):
                # 关键词回退判定为 Bug：敏感性样本
                pass
        elif cls.needs_review and issue.number not in strict:
            manual_review += 1
    a_edges = [e for e in edges if e.grade == "A" and not e.revoked]
    strict_num = {e.issue_snapshot.number for e in a_edges
                  if e.issue_snapshot.number in strict}
    kw_num = {e.issue_snapshot.number for e in a_edges
              if e.issue_snapshot.number in keyword_all}
    cov = getattr(run, "coverage", None)
    population_complete = bool(cov and cov.population_complete)
    coverage_reported = (ctx.mode == "RESEARCH" and population_complete
                         and len(strict) > 0)

    def _cov(den, num):
        reported = (ctx.mode == "RESEARCH" and population_complete and den > 0)
        return dict(denominator=den, numerator=num,
                    coverage_reported=reported,
                    coverage=round(num / den, 4) if reported else None)

    return dict(
        sample_set="STRICT_LABEL",
        denominator=len(strict), numerator=len(strict_num),
        coverage_reported=coverage_reported,
        coverage=round(len(strict_num) / len(strict), 4)
        if coverage_reported else None,
        keyword_fallback=_cov(len(keyword_all), len(kw_num)),
        manual_review_count=manual_review)


def _write_csv(path, columns, rows) -> str:
    with open(path, "w", newline="", encoding="utf-8") as f:
        writer = csv.DictWriter(f, fieldnames=columns)
        writer.writeheader()
        for row in rows:
            writer.writerow({c: row.get(c, "") for c in columns})
    return str(path)


def export(ctx, output_dir) -> dict:
    """导出全部产物；返回 {name: path}。字节级确定性：重复调用结果一致。"""
    assert ctx.trace_run is not None and ctx.frozen is not None
    out = Path(output_dir)
    out.mkdir(parents=True, exist_ok=True)

    edges = list(IssuePREdge.objects.filter(run=ctx.trace_run)
                 .select_related("issue_snapshot", "pr_snapshot")
                 .order_by("issue_snapshot__number", "pr_snapshot__number"))
    landings = list(Landing.objects.filter(run=ctx.trace_run)
                    .select_related("pr_snapshot").order_by("pr_snapshot__number"))
    gaps = ctx.gaps.as_dict() if ctx.gaps else {}
    gaps = {k: _stable(v) for k, v in gaps.items()}
    evaluation = trace_eligibility.evaluate(ctx.trace_run)
    exclusions = _exclusion_rows(evaluation, ctx.gaps)
    f04 = _f04_input(ctx, evaluation)
    rq1 = _rq1(ctx, edges)

    closure_rows = GitHubEvent.objects.filter(
        run=ctx.frozen.run, target_kind="issue", type="closed")
    if ctx.frozen.run.window_end:
        closure_rows = closure_rows.filter(created_at__lt=ctx.frozen.run.window_end)
    closure_payloads = list(closure_rows.values_list("payload", flat=True))
    grade_counts = Counter(e.grade for e in edges)
    scope_counts = Counter(l.scope_status for l in landings)
    summary = {
        "schema": SUMMARY_SCHEMA,
        "collection_run": ctx.collection_run_id,
        "repository": ctx.frozen.run.repository.slug,
        "trace_run": ctx.trace_run.id,
        "window_start": (ctx.frozen.run.window_start.isoformat()
                         if ctx.frozen.run.window_start else None),
        "window_end": (ctx.frozen.run.window_end.isoformat()
                       if ctx.frozen.run.window_end else None),
        "rule_version": RULE_VERSION,
        "mode": ctx.mode,
        "manifest_sha256": ctx.trace_run.manifest_sha256,
        "evidence_manifest_sha256": ctx.trace_run.evidence_manifest_sha256,
        "git_anchor_sha": ctx.trace_run.git_anchor.rpartition("@")[2],
        "counts": {
            "edges": len(edges),
            "grade_a": grade_counts.get("A", 0),
            "grade_b": grade_counts.get("B", 0),
            "grade_c": grade_counts.get("C", 0),
            "grade_conflict": grade_counts.get("CONFLICT", 0),
            "grade_unknown": grade_counts.get("UNKNOWN", 0),
            "landings": len(landings),
            "landings_confirmed": scope_counts.get("CONFIRMED", 0),
            "f04_input": len(f04),
            "exclusions": len(exclusions),
            "gaps": sum(len(v) for v in gaps.values()),
        },
        "gaps": gaps,
        "rq1": rq1,
        "evidence_audit": {
            "observed_issue_closures": len(closure_payloads),
            "closures_with_commit_id": sum(bool(row.get("commit_id")) for row in closure_payloads),
            "issues_with_closing_event_link": len({e.issue_snapshot_id for e in edges
                if any(ev.evidence_type == "CLOSING_EVENT" for ev in e.evidence.all())}),
            "b_with_confirmed_landing": sum(
                e.grade == "B" and not e.revoked and e.classification in F04_CLASSIFICATIONS
                and getattr(_landing_of(ctx, e), "scope_status", "") == "CONFIRMED" for e in edges),
        },
        "f04_input": f04,
        "audit": {
            "reviewer": ctx.trace_run.audit_reviewer or "",
            "bug_sample": [],
            "feature_sample": [],
            "sample_count": ctx.trace_run.audit_sample_count or 0,
            "correct_count": ctx.trace_run.audit_correct_count,
            "notes": ctx.trace_run.audit_notes or "",
        },
    }

    paths = {}
    paths["edges"] = _write_csv(
        out / "edges.csv", EDGE_COLUMNS, [_edge_row(e) for e in edges])
    paths["landings"] = _write_csv(
        out / "landings.csv", LANDING_COLUMNS,
        [_landing_row(l) for l in landings])
    paths["exclusions"] = _write_csv(
        out / "exclusions.csv", EXCLUSION_COLUMNS, exclusions)
    paths["summary"] = str(out / "summary.json")
    with open(paths["summary"], "w", encoding="utf-8") as f:
        json.dump(summary, f, ensure_ascii=False, indent=2)
    return paths


def export_from_db(trace_run, output_dir, *, frozen=None, gaps=None) -> dict:
    """只读重新导出：基于已冻结的 TraceRun 数据库记录重建导出视图。

    F08.3 BUG-01：已有 SUCCESS TraceRun 的 CSV/目录损坏或丢失时，不新建
    TraceRun、不重跑关联/落地/分级，只从既有 DB 记录（edges/landings/事件/
    Issue/PR 快照）重新生成四个产物；调用方负责先校验冻结输入未漂移。
    导出逻辑与首次 ``export(ctx, output_dir)`` 完全同源，字节级一致。
    """
    from types import SimpleNamespace

    run = trace_run.collection_run
    if frozen is None:
        from analysis.management.commands import collection_manifest
        body = collection_manifest.serialize_receipt(
            collection_manifest.snapshot(run.pk))
        receipt = json.loads(body.decode("utf-8"))
        frozen = FrozenCollection(run, receipt, trace_run.mode)
    if gaps is None:
        gaps = frozen.validate()
    view = SimpleNamespace(
        trace_run=trace_run,
        collection_run_id=run.pk,
        mode=trace_run.mode,
        frozen=frozen,
        gaps=gaps,
    )
    return export(view, output_dir)
