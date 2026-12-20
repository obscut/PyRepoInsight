"""case_export：F12 静态案例导出（docs/F12-F13-cases-contract.md）。

用法：
    python manage.py case_export --repo-dir var/trace_repos/httpx \
        --changes-dir var/f04/run7_f041_f0314 [--trace-dir var/trace/run7_f0314] \
        --cases 758,721,1032,793,814 --output var/extensions/F12-cases/

流程：读取冻结 F04/F03 产物 → 只读 Git 对象构建 F12-cases-1 文档 →
validate_case_document 自检 → 落盘 cases.json / experiment.json / replay.txt。

约束：离线；不回写历史结果；不写根 DB（--publish-snapshot 除外，仅走
storage.publish_section 追加新区块版本）；发布区块未就绪时记录跳过，不阻断主交付。
"""
from __future__ import annotations

import json
import platform
from datetime import datetime, timezone
from pathlib import Path
from typing import List, Optional

from django.core.management.base import BaseCommand

from core.case_export import build_document, validate_case_document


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
                            help="期望锚点 SHA；与产物不一致记 REPO_ANCHOR_MISMATCH")
        parser.add_argument("--publish-snapshot", default="",
                            help="可选快照 UUID；发布 cases 区块（F14 契约就绪后可用）")
        parser.add_argument("--origin", default="REAL",
                            choices=["REAL", "FIXTURE"], help="产物来源标记")

    def handle(self, *args, **options):
        changes_dir = Path(options["changes_dir"])
        trace_dir = Path(options["trace_dir"]) if options["trace_dir"] else None
        repo_dir = options["repo_dir"]
        out_dir = Path(options["output"])
        out_dir.mkdir(parents=True, exist_ok=True)
        expect_anchor = options["expect_anchor"]
        publish_snapshot = options["publish_snapshot"]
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
        anchor = expect_anchor or meta.get("git_anchor_sha") or ""
        repo = meta.get("repository") or "encode/httpx"

        generated_from = {
            "snapshot_id": None,
            "change_run": None,
            "trace_run": meta.get("trace_run"),
            "collection_run": meta.get("collection_run"),
        }

        doc = build_document(
            changes_dir=changes_dir, trace_dir=trace_dir, git_path=repo_dir,
            repo=repo, anchor_sha=anchor, cases=cases, origin=origin,
            expect_anchor=expect_anchor or None,
            generated_from=generated_from)
        validate_case_document(doc)

        cases_path = out_dir / "cases.json"
        cases_path.write_text(
            json.dumps(doc, ensure_ascii=False, indent=2), encoding="utf-8")

        experiment = self._experiment(doc, meta, repo_dir, changes_dir,
                                     trace_dir, anchor, cases_raw, output_arg)
        (out_dir / "experiment.json").write_text(
            json.dumps(experiment, ensure_ascii=False, indent=2),
            encoding="utf-8")
        (out_dir / "replay.txt").write_text(
            self._replay(doc, repo_dir, cases_raw, output_arg,
                         str(changes_dir),
                         str(trace_dir) if trace_dir else None),
            encoding="utf-8")

        published = self._publish(publish_snapshot, out_dir, doc)
        experiment["publish"] = {"attempted": bool(publish_snapshot),
                                "published": published,
                                "section": "cases" if published else None,
                                "note": "" if published else
                                "cases 区块契约未就绪或发布失败，已跳过（不阻断主交付）。"}
        (out_dir / "experiment.json").write_text(
            json.dumps(experiment, ensure_ascii=False, indent=2),
            encoding="utf-8")

        self.stdout.write(
            f"cases: {len(doc['cases'])} -> {cases_path}")
        self.stdout.write(
            f"anchor={anchor[:12]} origin={doc['origin']} "
            f"publish={published}")
        return None

    def _experiment(self, doc: dict, meta: dict, repo_dir: str,
                     changes_dir: Path, trace_dir: Optional[Path],
                     anchor: str, cases_raw: str, output_arg: str) -> dict:
        import radon
        missing = sorted({m for c in doc["cases"] for m in c["summary"]["missing"]})
        return {
            "experiment_id": "F12-cases",
            "schema": "F12-experiment-1",
            "data_source": {
                "repository": doc["repo"],
                "changes_dir": str(changes_dir),
                "trace_dir": str(trace_dir) if trace_dir else None,
                "repo_dir": repo_dir,
                "anchor_sha": anchor,
            },
            "tool_versions": {
                "python": platform.python_version(),
                "radon": radon.__version__,
                "django": self._django_version(),
            },
            "rule_version": doc["rule_version"],
            "generated_at_utc": datetime.now(timezone.utc).isoformat(),
            "status": "SUCCESS" if not missing else "PARTIAL",
            "summary": {
                "cases_total": len(doc["cases"]),
                "files_total": sum(c["summary"]["files_total"] for c in doc["cases"]),
                "production_churn": sum(
                    c["summary"]["production_churn"] for c in doc["cases"]),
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

    def _publish(self, snapshot_id: str, out_dir: Path, doc: dict) -> bool:
        if not snapshot_id:
            return False
        try:
            from analysis.services import storage
            specs = [{
                "name": "cases.json", "kind": "cases_summary",
                "schema": "F12-cases-1", "content_type": "application/json",
            }]
            revision = storage.next_revision(snapshot_id, "cases")
            storage.publish_section(snapshot_id, "cases", revision, str(out_dir),
                                   specs)
            return True
        except Exception as exc:  # 区块未就绪/快照不存在等：记录并跳过
            self.stderr.write(f"发布 cases 区块跳过：{type(exc).__name__}: {exc}")
            return False
