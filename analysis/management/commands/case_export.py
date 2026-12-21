"""case_export：F12 静态案例导出（docs/F12-F13-cases-contract.md）。

用法：
    python manage.py case_export --repo-dir var/trace_repos/httpx \
        --changes-dir var/f04/run7_f041_f0314 [--trace-dir var/trace/run7_f0314] \
        --cases 758,721,1032,793,814 --output var/extensions/F12-cases/

流程：读取冻结 F04/F03 产物 → 只读 Git 对象构建 F12-cases-1 文档 →
validate_case_document 自检 → 落盘 cases.json / experiment.json / replay.txt。

约束：离线；不回写历史结果；不写根 DB（--publish-snapshot 除外，仅走
storage.publish_section 追加新区块版本）。

P0-01（锚点一致性）：actual（冻结事实锚点）/ expected（命令参数）/
resolved（本地 Git 解析结果）三值分离校验，期望值不得覆盖事实值；repo
只能来自冻结产物元数据，缺失即失败，不再默认 encode/httpx。

P0-02（发布守卫）：显式 --publish-snapshot 发布前，对照目标快照校验
repository / git_anchor_sha / window / collection_run / trace_run /
change_run / origin / schema / 暂存状态与重复发布；任一不通过则命令以
CommandError 非零退出，并在 experiment.json 的 publish 字段记录原因。
未请求发布时保持原行为（记录跳过，不阻断主交付）。
"""
from __future__ import annotations

import json
import platform
from datetime import datetime, timezone
from pathlib import Path
from typing import List, Optional, Tuple

from django.core.management.base import BaseCommand, CommandError

from analysis.models import AnalysisSnapshot, Artifact
from analysis.services import contracts as C
from analysis.services import gateway as gateway_mod
from analysis.services import storage
from core.case_export import (
    AnchorValidationError,
    CaseExportError,
    build_document,
    evaluate_anchor,
    normalize_window,
    validate_case_document,
    window_from_meta,
)


def resolve_window(meta: dict, trace_meta: Optional[dict], repo: str):
    """从冻结产物/冻结采集运行解析窗口；返回 (window, source)。

    优先级：F04 摘要窗口 → F03 摘要窗口（二者冲突即 WINDOW_CONFLICT）→
    TraceRun/CollectionRun 数据库记录的窗口（仅旧产物缺窗口时查询）。
    无窗口或非法一律抛 CaseExportError，禁止固定日期回退。
    """
    f04_window = window_from_meta(meta)
    f03_window = window_from_meta(trace_meta) if trace_meta else None
    if f04_window and f03_window and f04_window != f03_window:
        raise CaseExportError(
            "WINDOW_CONFLICT",
            f"F03 窗口 {f03_window} 与 F04 窗口 {f04_window} 不一致")
    if f04_window:
        return f04_window, "f04_summary"
    if f03_window:
        return f03_window, "f03_summary"

    trace_id = meta.get("trace_run")
    collection_id = meta.get("collection_run")
    if trace_id is None or collection_id is None:
        raise CaseExportError(
            "WINDOW_MISSING",
            "冻结产物缺少采集窗口且无 trace_run/collection_run 可回溯")
    try:
        from analysis.models import TraceRun
        trace = TraceRun.objects.select_related(
            "collection_run__repository").filter(pk=int(trace_id)).first()
    except Exception:
        trace = None
    if trace is None:
        raise CaseExportError(
            "WINDOW_MISSING",
            f"冻结产物缺少采集窗口，且无法从 TraceRun {trace_id} 解析")
    if trace.collection_run_id != int(collection_id):
        raise CaseExportError(
            "SOURCE_COLLECTION_RUN_MISMATCH",
            f"TraceRun {trace_id} 绑定 CollectionRun "
            f"{trace.collection_run_id}，与 F04 collection_run={collection_id} 不一致")
    slug = getattr(getattr(trace.collection_run, "repository", None), "slug", "")
    if repo and str(slug).lower() != str(repo).lower():
        raise CaseExportError(
            "SOURCE_REPOSITORY_MISMATCH",
            f"冻结采集运行仓库 {slug} 与 F04 仓库 {repo} 不一致")
    start = trace.collection_run.window_start
    end = trace.collection_run.window_end
    if start is None or end is None:
        raise CaseExportError(
            "WINDOW_MISSING",
            f"CollectionRun {collection_id} 缺少 window_start/window_end")
    return normalize_window({"start": start.isoformat(),
                             "end": end.isoformat()}), "collection_run"


def resolve_change_run(meta: dict, repo: str) -> Tuple[Optional[int], dict]:
    """读取真实 change_run；旧版摘要缺字段时按 input_digest + 运行关系唯一匹配。

    不读取/复制目标快照的运行编号；无法唯一确认时返回 None（由发布守卫
    RUN_MISSING 拒绝发布）。
    """
    raw = meta.get("change_run")
    if raw is not None and str(raw).strip() != "":
        try:
            value = int(raw)
        except (TypeError, ValueError):
            return None, {"status": "INVALID", "source": "summary",
                          "reason": f"change_run 非整数：{raw!r}"}
        return value, {"status": "OK", "source": "summary",
                       "reason": "来自 F04 摘要 change_run"}
    info = {"status": "UNRESOLVED", "source": "none", "reason": ""}
    trace_id, collection_id = meta.get("trace_run"), meta.get("collection_run")
    digest = str(meta.get("input_digest") or "").strip()
    if trace_id is None or collection_id is None or not digest:
        info["reason"] = "旧版产物缺少 change_run 且 trace_run/collection_run/input_digest 不完整"
        return None, info
    try:
        from analysis.models import ChangeAnalysisRun
        qs = ChangeAnalysisRun.objects.filter(
            trace_run_id=int(trace_id),
            trace_run__collection_run_id=int(collection_id),
            trace_run__collection_run__repository__slug__iexact=str(repo),
            input_digest=digest,
            state="SUCCESS",
        ).order_by("pk")
        rule_version = meta.get("rule_version")
        if rule_version:
            qs = qs.filter(rule_version=str(rule_version))
        ids = list(qs.values_list("pk", flat=True))
    except Exception as exc:
        info["reason"] = f"数据库不可用或查询失败：{type(exc).__name__}"
        return None, info
    if len(ids) == 1:
        info.update(status="OK", source="db_unique_match",
                    reason="旧版产物按 input_digest 与冻结运行关系唯一匹配")
        return int(ids[0]), info
    if not ids:
        info["reason"] = "旧版产物按 input_digest 与冻结运行关系未匹配到 ChangeAnalysisRun"
    else:
        info["reason"] = f"旧版产物匹配到多条 ChangeAnalysisRun {ids}，不唯一"
    return None, info


class Command(BaseCommand):
    help = "导出 F12 静态案例文档（F12-cases-1）"

    def add_arguments(self, parser):
        parser.add_argument("--repo-dir", required=True,
                            help="本地只读 Git 仓库目录")
        parser.add_argument("--changes-dir", required=True,
                            help="F04 变更产物目录（changesets/files/functions/summary）")
        parser.add_argument("--trace-dir", default="",
                            help="可选 F03 trace 产物目录（edges/landings/summary）")
        parser.add_argument("--cases", default="",
                            help="逗号分隔的 PR/Issue 编号；留空导出全部 PR")
        parser.add_argument("--output", required=True, help="输出目录")
        parser.add_argument("--expect-anchor", default="",
                            help="期望锚点 SHA；与产物事实锚点不一致即拒绝")
        parser.add_argument("--publish-snapshot", default="",
                            help="可选快照 UUID；发布 cases 区块（须通过发布守卫校验）")
        parser.add_argument("--origin", default="REAL",
                            choices=["REAL", "FIXTURE"], help="产物来源标记")

    def handle(self, *args, **options):
        changes_dir = Path(options["changes_dir"])
        trace_dir = Path(options["trace_dir"]) if options["trace_dir"] else None
        repo_dir = options["repo_dir"]
        out_dir = Path(options["output"])
        out_dir.mkdir(parents=True, exist_ok=True)
        expect_anchor = (options["expect_anchor"] or "").strip() or None
        publish_snapshot = (options["publish_snapshot"] or "").strip() or None
        origin = options["origin"]
        cases_raw = options["cases"]
        output_arg = options["output"]

        cases: Optional[List[int]] = None
        if cases_raw.strip():
            cases = [int(x) for x in cases_raw.split(",") if x.strip()]

        summary_path = changes_dir / "summary.json"
        meta: dict = {}
        if summary_path.is_file():
            meta = json.loads(summary_path.read_text(encoding="utf-8"))
        repo = (meta.get("repository") or "").strip()
        actual_anchor = (meta.get("git_anchor_sha") or "").strip()

        generated_from = {
            "snapshot_id": None,
            "change_run": None,
            "trace_run": meta.get("trace_run"),
            "collection_run": meta.get("collection_run"),
        }

        # P0-01：repo 只能来自冻结产物元数据，缺失即失败，不做默认归属。
        if not repo:
            self._fail_export(
                out_dir, None, None,
                "REPOSITORY_MISSING",
                "冻结 F04 产物缺少 repository 元数据；禁止默认归属 encode/httpx",
                meta, repo_dir, changes_dir, trace_dir, cases_raw, output_arg)

        anchor_report = evaluate_anchor(repo_dir, actual_anchor, expect_anchor)
        if anchor_report["status"] != "OK":
            self._fail_export(
                out_dir, None, anchor_report,
                anchor_report["status"], anchor_report["reason"],
                meta, repo_dir, changes_dir, trace_dir, cases_raw, output_arg)

        # FIX-02：窗口只能来自冻结采集运行/可信产物，禁止固定日期回退。
        trace_meta = None
        if trace_dir and (trace_dir / "summary.json").is_file():
            try:
                trace_meta = json.loads(
                    (trace_dir / "summary.json").read_text(encoding="utf-8"))
            except (OSError, ValueError):
                trace_meta = None
        try:
            window, window_source = resolve_window(meta, trace_meta, repo)
        except CaseExportError as exc:
            self._fail_export(
                out_dir, None, anchor_report, exc.code, str(exc),
                meta, repo_dir, changes_dir, trace_dir, cases_raw, output_arg)
        # FIX-01：读取真实 change_run；旧产物按 input_digest 唯一匹配。
        change_run_id, change_run_info = resolve_change_run(meta, repo)
        generated_from["change_run"] = change_run_id

        try:
            doc = build_document(
                changes_dir=changes_dir, trace_dir=trace_dir, git_path=repo_dir,
                repo=repo, anchor_sha=actual_anchor, cases=cases, origin=origin,
                expect_anchor=expect_anchor, generated_from=generated_from,
                window=window)
        except CaseExportError as exc:
            self._fail_export(
                out_dir, None, exc.report or anchor_report, exc.code, str(exc),
                meta, repo_dir, changes_dir, trace_dir, cases_raw, output_arg)

        validate_case_document(doc)

        cases_path = out_dir / "cases.json"
        cases_path.write_text(
            json.dumps(doc, ensure_ascii=False, indent=2), encoding="utf-8")

        experiment = self._experiment(
            doc, meta, repo_dir, changes_dir, trace_dir, anchor_report,
            cases_raw, output_arg, repo)
        experiment["source_resolution"] = {
            "window": {"source": window_source, "window": window},
            "change_run": change_run_info,
        }
        (out_dir / "experiment.json").write_text(
            json.dumps(experiment, ensure_ascii=False, indent=2),
            encoding="utf-8")
        (out_dir / "replay.txt").write_text(
            self._replay(doc, repo_dir, cases_raw, output_arg,
                         str(changes_dir),
                         str(trace_dir) if trace_dir else None),
            encoding="utf-8")

        published, pub_code, pub_msg = self._publish(publish_snapshot, out_dir, doc)
        experiment["publish"] = {
            "attempted": bool(publish_snapshot),
            "published": published,
            "section": "cases" if published else None,
            "reason": pub_code,
            "note": pub_msg if published else
            "cases 区块未通过发布守卫校验，已拒绝发布。",
        }
        (out_dir / "experiment.json").write_text(
            json.dumps(experiment, ensure_ascii=False, indent=2),
            encoding="utf-8")

        if publish_snapshot and not published:
            raise CommandError(
                f"cases 区块发布失败：{pub_code}: {pub_msg}")

        self.stdout.write(
            f"cases: {len(doc['cases'])} -> {cases_path}")
        self.stdout.write(
            f"anchor={anchor_report['actual'][:12]} origin={doc['origin']} "
            f"publish={published}")
        return None

    # ------------------------------------------------------------------ #
    # 失败记录
    # ------------------------------------------------------------------ #
    def _fail_export(self, out_dir: Path, doc: Optional[dict],
                     anchor_report: Optional[dict], reason_code: str,
                     reason: str, meta: dict, repo_dir: str,
                     changes_dir: Path, trace_dir: Optional[Path],
                     cases_raw: str, output_arg: str) -> None:
        """记录失败实验产物后以 CommandError 非零退出（不产出可冒充真实数据的 REAL 文档）。"""
        experiment = self._experiment(
            doc, meta, repo_dir, changes_dir, trace_dir, anchor_report,
            cases_raw, output_arg,
            (doc or {}).get("repo") or "")
        experiment["status"] = "FAILURE"
        experiment["failure"] = {"code": reason_code, "reason": reason}
        experiment["publish"] = {
            "attempted": False,
            "published": False,
            "section": None,
            "reason": reason_code,
            "note": reason,
        }
        (out_dir / "experiment.json").write_text(
            json.dumps(experiment, ensure_ascii=False, indent=2),
            encoding="utf-8")
        raise CommandError(f"{reason_code}: {reason}")

    def _experiment(self, doc: Optional[dict], meta: dict, repo_dir: str,
                    changes_dir: Path, trace_dir: Optional[Path],
                    anchor_report: Optional[dict], cases_raw: str,
                    output_arg: str, repo: str) -> dict:
        import radon
        missing: List[str] = []
        total_files = 0
        production_churn = 0
        if doc is not None:
            missing = sorted({m for c in doc["cases"] for m in c["summary"]["missing"]})
            total_files = sum(c["summary"]["files_total"] for c in doc["cases"])
            production_churn = sum(
                c["summary"]["production_churn"] for c in doc["cases"])
        anchor_info = anchor_report or {
            "actual": "", "expected": None, "resolved": None,
            "status": "ANCHOR_MISSING", "reason": "",
        }
        return {
            "experiment_id": "F12-cases",
            "schema": "F12-experiment-1",
            "data_source": {
                "repository": repo,
                "changes_dir": str(changes_dir),
                "trace_dir": str(trace_dir) if trace_dir else None,
                "repo_dir": repo_dir,
                "anchor": anchor_info,
            },
            "tool_versions": {
                "python": platform.python_version(),
                "radon": radon.__version__,
                "django": self._django_version(),
            },
            "rule_version": (doc or {}).get("rule_version"),
            "generated_at_utc": datetime.now(timezone.utc).isoformat(),
            "status": "SUCCESS" if not missing else "PARTIAL",
            "summary": {
                "cases_total": len(doc["cases"]) if doc is not None else 0,
                "files_total": total_files,
                "production_churn": production_churn,
                "missing": missing,
            },
            "command": [
                "python", "manage.py", "case_export",
                "--repo-dir", repo_dir,
                "--changes-dir", str(changes_dir),
            ] + (["--trace-dir", str(trace_dir)] if trace_dir else [])
            + ["--cases", cases_raw or "", "--output", output_arg],
            "constraints": [
                "离线运行，不联网；只读本地 Git 对象，不 checkout/reset/fetch。",
                "不回写 var/f04、var/trace 等历史产物；不写根 DB。",
                "缺失对象只保留元数据并标注原因码，不补零。",
            ],
            "limits": [
                "关闭/合并时间未随 F03 CSV 导出，evidence 时间字段记 null。",
                "P1 仅文本/逻辑签名匹配，未做结构相似度匹配；歧义不配对。",
                "Halstead（V/D/E）与文件级 MI 采用 radon 6.0.1 口径；radon HalsteadVisitor "
            "算子/操作数覆盖有限，简单片段可能计为 0；不可估时为 null + reason，不补零。",
            ],
        }

    @staticmethod
    def _django_version() -> str:
        try:
            import django
            return django.get_version()
        except Exception:
            return "unknown"

    def _replay(self, doc: dict, repo_dir: str, cases_raw: str,
                output_arg: str, changes_dir: str,
                trace_dir: Optional[str]) -> str:
        replay_cmd = [
            "python", "manage.py", "case_export",
            "--repo-dir", repo_dir, "--changes-dir", changes_dir]
        if trace_dir:
            replay_cmd += ["--trace-dir", trace_dir]
        replay_cmd += ["--cases", cases_raw or "", "--output", output_arg]
        lines = [
            "# F12 案例回放（只读；禁止 checkout/reset/fetch）",
            f"# repo: {repo_dir}",
            "",
            "$ " + " ".join(replay_cmd),
            "",
        ]
        for case in doc["cases"]:
            lines.append(f"## case {case['case_id']}  PR #{case['pr_number']}")
            shas = case["shas"]
            lines.append(f"git -C {repo_dir} rev-parse --verify "
                         f"{shas['base']}^{{commit}}")
            lines.append(f"git -C {repo_dir} rev-parse --verify "
                         f"{shas['head']}^{{commit}}")
            for entry in case["files"]:
                lines.append(
                    f"git -C {repo_dir} diff --no-ext-diff --no-textconv "
                    f"{shas['base']} {shas['head']} -- {entry['new_path']}")
            lines.append("")
        return "\n".join(lines)

    # ------------------------------------------------------------------ #
    # P0-02：发布守卫
    # ------------------------------------------------------------------ #
    def _publish(self, snapshot_id: Optional[str], out_dir: Path,
                 doc: dict) -> Tuple[bool, str, str]:
        """发布 cases 区块；返回 (published, reason_code, reason_message)。"""
        if not snapshot_id:
            return False, "", "未请求发布 cases 区块"
        try:
            snapshot = AnalysisSnapshot.objects.get(pk=snapshot_id)
        except (AnalysisSnapshot.DoesNotExist, ValueError, TypeError):
            return False, "NOT_FOUND", "目标快照不存在"

        issues = validate_publish_target(snapshot, doc)
        if issues:
            code, message = issues[0]
            self.stderr.write(f"发布 cases 区块拒绝：{code}: {message}")
            return False, code, message

        try:
            specs = [{
                "name": "cases.json", "kind": "cases_summary",
                "schema": C.CASES_SCHEMA, "content_type": "application/json",
            }]
            revision = storage.next_revision(snapshot.id, "cases")
            storage.publish_section(snapshot.id, "cases", revision, str(out_dir),
                                    specs)
            return True, "", "cases 区块发布成功"
        except storage.ArtifactConflictError as exc:
            return False, "DUPLICATE_SECTION", exc.message
        except storage.StorageError as exc:
            return False, exc.code, exc.message


def validate_publish_target(snapshot, doc: dict) -> List[Tuple[str, str]]:
    """发布前一致性守卫：对照目标快照校验文档身份、来源、窗口、运行追溯与状态。

    返回 (code, message) 列表；空列表表示通过。校验项与 F12-F13 契约 §2 对齐。
    """
    issues: List[Tuple[str, str]] = []

    # schema 必须为受支持的契约版本
    if doc.get("schema") != C.CASES_SCHEMA:
        issues.append(("INVALID_SCHEMA",
                       f"cases.json schema 必须为 {C.CASES_SCHEMA}，"
                       f"实际 {doc.get('schema')!r}"))

    # origin：FIXTURE 合成夹具不得冒充真实数据发布；仅 REAL 可对 REAL 快照发布
    if doc.get("origin") != "REAL":
        issues.append(("INVALID_ORIGIN",
                       "仅允许 REAL 真实数据发布；FIXTURE 合成夹具不得发布"))
    elif snapshot.source != "REAL":
        issues.append(("ORIGIN_MISMATCH",
                       f"快照来源 {snapshot.source} 与文档 origin REAL 不一致"))

    # 仓库身份
    try:
        doc_repo = C.normalize_repo_slug(doc.get("repo") or "")
    except ValueError as exc:
        issues.append(("INVALID_REPOSITORY", str(exc)))
    else:
        if doc_repo != snapshot.repository:
            issues.append(("REPOSITORY_MISMATCH",
                           f"cases.json 仓库 {doc_repo} 与快照仓库 "
                           f"{snapshot.repository} 不一致"))

    # 锚点
    doc_anchor = (doc.get("anchor_sha") or "").lower()
    snap_anchor = (snapshot.git_anchor_sha or "").lower()
    if doc_anchor != snap_anchor:
        issues.append(("ANCHOR_MISMATCH",
                       f"cases.json 锚点 {doc_anchor[:12]} 与快照锚点 "
                       f"{snap_anchor[:12]} 不一致"))

    # 窗口
    doc_window = doc.get("window") or {}
    try:
        doc_start = C.parse_utc(doc_window.get("start"), field="window.start")
        doc_end = C.parse_utc(doc_window.get("end"), field="window.end")
    except C.GatewayError as exc:
        issues.append(("INVALID_WINDOW", str(exc)))
    else:
        snap_start = snapshot.window_start.astimezone(timezone.utc)
        snap_end = snapshot.window_end.astimezone(timezone.utc)
        if doc_start != snap_start or doc_end != snap_end:
            issues.append(("WINDOW_MISMATCH",
                           "cases.json 窗口与快照采集窗口不一致"))

    # 冻结来源运行追溯：缺失或错配一律拒绝
    gf = doc.get("generated_from") or {}
    for label, doc_key, snap_attr in (
        ("collection_run", "collection_run", "collection_run_id"),
        ("trace_run", "trace_run", "trace_run_id"),
        ("change_run", "change_run", "change_run_id"),
    ):
        doc_val = gf.get(doc_key)
        snap_val = getattr(snapshot, snap_attr)
        if doc_val is None:
            issues.append(("RUN_MISSING",
                           f"案例文档缺少 {label}，无法追溯冻结来源"))
        elif doc_val != snap_val:
            issues.append(("RUN_MISMATCH",
                           f"{label} 文档值 {doc_val} 与快照值 {snap_val} 不一致"))

    # 快照暂存状态：暂存且无发布回执不可发布
    if gateway_mod._is_provisional(snapshot):
        issues.append(("SNAPSHOT_PROVISIONAL",
                       "快照暂存中（无发布回执），不可发布 cases 区块"))

    # 重复发布：同一快照只允许一个 cases 区块版本
    if Artifact.objects.filter(snapshot=snapshot,
                               kind="cases_summary").exists():
        issues.append(("DUPLICATE_SECTION",
                       "该快照已存在 cases 区块产物，禁止重复发布"))

    return issues
