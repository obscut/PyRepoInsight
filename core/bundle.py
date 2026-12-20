"""F08 确定性交付包（bundle-1）：从已发布快照构建可离线校验/复算的 ZIP。

包结构（ZIP 内 POSIX 相对路径，稳定排序）::

    README.md            交付说明、来源信息、离线复算与隐私声明
    report.md             人读报告：资格、RQ1/RQ2/RQ3、计数、排除与缺失
    dictionary.md         字段/指标字典
    manifest.json         清单：每文件 bytes/SHA-256、版本、仓库窗口、锚点、
                          资格、缺失与排除说明、统计结果、清单摘要 digest
    trace/                关联边 / 落地 / 排除表（F03 登记产物副本）
    changes/              PR / 文件 / 函数表（F04 登记产物副本）
    research/             F05 六项数据集与摘要
    history/              F06 历史版本（缺失时显式标注，不宣称完整历史）
    comparison/           比较产物（若快照登记过）

确定性规则：UTF-8、LF、条目按路径排序、固定 ZIP 时间戳与 0644 权限；
相同输入重复构建字节一致。安全规则：禁止绝对路径/`..`/符号链接/重复条目；
禁止 Token、原始 API 响应、数据库内容、绝对路径与不必要个人信息进入包内；
文本 CSV 单元格以 ``= + - @`` 开头时前缀单引号，防电子表格公式注入。

离线校验：:func:`verify_bundle` 流式读取 ZIP，不解压到工作区，逐条核对
路径安全、清单覆盖、大小与 SHA-256；失败抛 :class:`BundleVerifyError`（带 code）。
"""
from __future__ import annotations

import csv
import io
import json
import re
import zipfile
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

from analysis.services import contracts as C
from analysis.services import storage
from analysis.services.readers import read_csv, read_json

BUNDLE_SCHEMA = "bundle-1"
# 固定 ZIP 时间戳（1980-01-01），保证重复构建字节一致
FIXED_ZIP_DATE = (1980, 1, 1, 0, 0, 0)
MAX_BUNDLE_BYTES = 100 * 1024 * 1024  # 单包 100 MB 上限
_FORMULA_PREFIXES = ("=", "+", "-", "@")

# 敏感内容扫描：Token 形态 / 绝对路径 / 邮箱
_TOKEN_RE = re.compile(r"(ghp_[A-Za-z0-9]{20,}|gho_[A-Za-z0-9]{20,}|"
                       r"ghu_[A-Za-z0-9]{20,}|ghs_[A-Za-z0-9]{20,}|"
                       r"ghr_[A-Za-z0-9]{20,}|github_pat_[A-Za-z0-9_]{20,})")
# 盘符路径要求字母前不是字母数字（避免把 URL 的 "https://" 中的 "s:/" 误判为盘符）
_ABS_PATH_RE = re.compile(
    r"(?<![A-Za-z0-9])[A-Za-z]:[\\/](?!/)|/(?:home|Users|root|var)/")
_EMAIL_RE = re.compile(r"[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}")


class BundleBuildError(Exception):
    """构建交付包失败：code/message。"""

    def __init__(self, code: str, message: str):
        super().__init__(message)
        self.code = code
        self.message = message


class BundleVerifyError(Exception):
    """离线校验失败：code/message（命令据此返回非零退出码）。"""

    def __init__(self, code: str, message: str):
        super().__init__(message)
        self.code = code
        self.message = message


# ----------------------------------------------------------------------
# 快照产物读取
# ----------------------------------------------------------------------
def _section_files(snapshot_id) -> Dict[str, Dict[str, storage.Artifact]]:
    result: Dict[str, Dict[str, storage.Artifact]] = {}
    for section in C.ARTIFACT_SPECS:
        result[section] = storage.section_files(snapshot_id, section)
    # comparison 区块（F06 登记，规格可能不在 ARTIFACT_SPECS）
    result["comparison"] = {
        a.filename: a for a in storage.Artifact.objects.filter(
            snapshot_id=snapshot_id, section="comparison").order_by("filename")}
    return result


def _artifact_bytes(artifact: storage.Artifact) -> bytes:
    path = storage.artifact_path(artifact)
    return path.read_bytes()


def _escape_cell(value: Any) -> str:
    text = "" if value is None else str(value)
    if text[:1] in _FORMULA_PREFIXES:
        return "'" + text
    return text


def _project_csv(artifact: storage.Artifact) -> bytes:
    """读取登记 CSV，按公式注入防护重写为 UTF-8 LF CSV。"""
    rows = read_csv(storage.artifact_path(artifact))
    if not rows:
        return b""
    header = list(rows[0].keys())
    buffer = io.StringIO(newline="")
    writer = csv.writer(buffer, lineterminator="\n")
    writer.writerow([_escape_cell(h) for h in header])
    for row in rows:
        writer.writerow([_escape_cell(row.get(h, "")) for h in header])
    return buffer.getvalue().encode("utf-8")


def _scan_secret(path: str, text: str) -> None:
    if _TOKEN_RE.search(text):
        raise BundleBuildError("LEAKED_SECRET", f"包内文件 {path} 命中 Token 形态")
    if _ABS_PATH_RE.search(text):
        raise BundleBuildError("LEAKED_ABS_PATH",
                               f"包内文件 {path} 含绝对路径")


# ----------------------------------------------------------------------
# 文本内容生成
# ----------------------------------------------------------------------
def _load_summary(files: Dict[str, storage.Artifact], kind: str) -> Optional[dict]:
    for art in files.values():
        if art.kind == kind:
            return read_json(storage.artifact_path(art))
    return None


def _statistics_block(meta: dict, research: Optional[dict],
                     history: Optional[dict]) -> Dict[str, Any]:
    block: Dict[str, Any] = {"available_sections": meta["available_sections"]}
    if research:
        rq1 = research.get("rq1") or {}
        strict = rq1.get("strict_label") or {}
        block["rq1"] = {
            "numerator": strict.get("numerator"),
            "denominator": strict.get("denominator"),
            "coverage": strict.get("coverage"),
            "ready": rq1.get("ready"), "reason": rq1.get("reason"),
        }
        rq2 = research.get("rq2") or {}
        block["rq2"] = {"ready": rq2.get("ready"), "reason": rq2.get("reason"),
                        "file_validity": rq2.get("file_validity")}
        rq3 = research.get("rq3") or {}
        paired = (rq3.get("paired") or {})
        block["rq3"] = {
            "ready": rq3.get("ready"), "reason": rq3.get("reason"),
            "n_pairs": (paired.get("delta_cc") or {}).get("n_pairs"),
        }
        block["record_counts"] = research.get("record_counts") or {}
        block["qualification"] = research.get("qualification") or {}
    if history:
        block["history_totals"] = history.get("totals") or {}
        metric = (history.get("metrics") or {}).get("bugs_per_100_landings") or {}
        block["history_bugs_per_100_landings"] = {
            "value": metric.get("value"), "available": metric.get("available"),
            "reason": metric.get("reason"), "n": metric.get("denominator"),
        }
    return block


def _report_markdown(meta: dict, research: Optional[dict],
                     history: Optional[dict]) -> str:
    lines: List[str] = []
    lines.append(f"# 分析报告 · {meta['repo']}")
    lines.append("")
    lines.append(f"- 窗口（UTC 半开区间）：{meta['window_start']} .. {meta['window_end']}")
    lines.append(f"- Git 锚点 SHA：{meta['git_anchor_sha'] or '—'}")
    lines.append(f"- 来源：{meta['source']}")
    lines.append(f"- 快照 ID：{meta['snapshot_id']}")
    qual = meta["qualification"] or {}
    lines.append(f"- 资格等级：{qual.get('tier') or '—'}；"
                 f"main_statistics_allowed="
                 f"{'true' if qual.get('main_statistics_allowed') else 'false'}；"
                 f"mode={qual.get('mode') or '—'}")
    lines.append("")

    if not research:
        lines.append("> 该快照缺少 F05 研究结果：本包仅含描述性追踪/代码分析数据，"
                     "统计结论不可用。")
        lines.append("")
    else:
        rq1 = research.get("rq1") or {}
        strict = rq1.get("strict_label") or {}
        lines.append("## RQ1 严格标签覆盖率")
        lines.append(f"- 已核验覆盖：{strict.get('numerator')} / "
                     f"{strict.get('denominator')}（coverage="
                     f"{strict.get('coverage')}）；ready={rq1.get('ready')}")
        lines.append("")
        rq2 = research.get("rq2") or {}
        lines.append("## RQ2 生产范围有效率")
        validity = rq2.get("file_validity") or {}
        for metric, block in validity.items():
            lines.append(f"- {metric}：有效 {block.get('n_valid')} / "
                         f"{block.get('n_total')}，缺失 {block.get('n_missing')}，"
                         f"validity_rate={block.get('validity_rate')}")
        lines.append("")
        rq3 = research.get("rq3") or {}
        lines.append("## RQ3 生产函数配对")
        lines.append(f"- ready={rq3.get('ready')}；reason={rq3.get('reason')}")
        lines.append("")
        counts = research.get("record_counts") or {}
        lines.append("## 记录计数")
        for key in ("pr_records", "file_records", "function_records", "issue_records"):
            if key in counts:
                lines.append(f"- {key}：{counts[key]}")
        lines.append("")
        exclusions = (research.get("dataset") or {}).get("exclusions") or []
        if exclusions:
            lines.append("## 样本排除")
            for item in exclusions:
                lines.append(f"- [{item.get('unit')}] {item.get('key')}："
                             f"{item.get('reason')}")
            lines.append("")

    if history:
        totals = history.get("totals") or {}
        lines.append("## F06 仓库历史（第一父链）")
        for key in ("commits", "merges", "paths", "touches", "text_churn",
                    "binary_touches", "months"):
            if key in totals:
                lines.append(f"- {key}：{totals[key]}")
        lines.append("")

    lines.append("---")
    lines.append("说明：本报告为描述性结果；未获批主统计时 main_statistics_allowed="
                 "false，不得用于论文主统计。缺失值保留 null，不填零。")
    return "\n".join(lines) + "\n"


def _readme_markdown(meta: dict, missing: List[str]) -> str:
    lines = [
        "# PyRepoInsight 交付包（bundle-1）",
        "",
        f"- 仓库：{meta['repo']}",
        f"- 窗口（UTC）：{meta['window_start']} .. {meta['window_end']}",
        f"- Git 锚点 SHA：{meta['git_anchor_sha'] or '—'}",
        f"- 来源：{meta['source']}　快照 ID：{meta['snapshot_id']}",
        f"- 可用区块：{', '.join(meta['available_sections']) or '—'}",
        "",
        "## 目录",
        "- `report.md`：人读分析报告（资格 / RQ1–RQ3 / 计数 / 排除）",
        "- `dictionary.md`：字段与指标字典",
        "- `trace/`：F03 关联边、落地与排除表",
        "- `changes/`：F04 PR / 文件 / 函数变更表",
        "- `research/`：F05 数据集与摘要",
        "- `history/`：F06 全仓历史（缺失时显式标注）",
        "- `comparison/`：跨仓比较产物（若有）",
        "- `manifest.json`：清单（每文件大小 / SHA-256 / 版本 / 统计结果）",
        "",
        "## 离线校验与复算",
        "1. 校验：`python manage.py verify_bundle <本包.zip>`（流式核对路径、清单、"
        "大小与 SHA-256，不解压到工作区）。",
        "2. 复算：依据 `manifest.json` 内 `statistics` 与各 CSV 独立复核 RQ1 覆盖率、"
        "生产文件有效率、函数配对数与 F06 月总量；包内不含源码正文、Token、原始 API "
        "响应、数据库内容与本地绝对路径。",
        "",
    ]
    if missing:
        lines.append(f"## 缺失区块：{', '.join(missing)}")
        lines.append("")
    lines.append("## 隐私与安全")
    lines.append("- 包内文本经 Token / 绝对路径 / 邮箱扫描；CSV 单元格以防公式注入方式导出。")
    lines.append("- 快照资格沿用 F05 原始判定，导出与页面均不提升 main_statistics_allowed。")
    return "\n".join(lines) + "\n"


_DICTIONARY = """# 字段与指标字典

## 口径约定
- 比例字段存 0–1，展示为百分比并保留两位；计数为整数。
- 缺失/未知保留 null（显示“—”），零值显示 0；缺失值不填零。
- 历史（F06）为全仓第一父链独立统计，与 F03 关联边 / F04 ChangeSet 数量不是同一口径。

## trace/（F03 关联追踪）
- `issue` / `pr`：Issue 与 PR 编号（跨仓按仓库身份隔离）。
- `grade`：关联等级 A / B / C / UNKNOWN / CONFLICT。
- `classification`：BUG_FIX / FEATURE / OTHER / MIXED / UNCLASSIFIED。
- `revoked`：关联是否已撤销。
- `reason` / `conflict_reason`：分级与冲突说明。
- landings：`base_sha` / `head_sha` / `merge_strategy` / `scope_status` /
  `landed_commits`；`scope_status=CONFIRMED` 方可进入 F04 基线。
- exclusions：被排除边及排除原因。

## changes/（F04 修复前后代码分析）
- `pr`：PR 编号；`path` / `old_path`：文件路径（重命名保留旧路径）。
- `change_type`：MODIFIED / ADDED / DELETED / RENAMED / BINARY / NON_PYTHON。
- `file_category`：PRODUCTION / TEST / DOCUMENTATION / CONFIGURATION /
  GENERATED / VENDORED / OTHER。
- `added_lines` / `deleted_lines`：diff-tree numstat 口径；二进制计 0。
- `before_loc` / `after_loc` / `before_sloc` / `after_sloc`：LOC/SLOC 双侧，缺失为 null。
- `before_max_block_cc` / `before_max_function_cc`：旧文件最大块/函数圈复杂度。
- `analysis_status`：OK / SKIPPED_BINARY / SKIPPED_NON_PYTHON / READ_ERROR / AST_ERROR。
- functions：`qualified_name` 限定名；`change_type`；`match_method` P1/P2/UNMATCHED；
  `before_cc` / `after_cc` / `before_loc` / `after_loc` 双侧度量。

## research/（F05 研究数据集）
- `pr_samples`：PR 单位样本表（RQ2/RQ3 主表，生产范围指标）。
- `file_metrics`：文件单位度量（仅生产文件进 RQ2 正式分母）。
- `function_pairs`：函数配对表（ΔCC / ΔLOC，配对资格解耦）。
- `rq1_issues`：RQ1 三集合 Issue 事实表。
- `group_summary`：分组描述统计。
- RQ1 严格标签覆盖率 = 严格标签分母中已核验覆盖数 / 严格标签分母。
- RQ2 有效率 = 有效值数 / 生产范围分母（样本不足或缺失文件计入缺失，不填零）。
- RQ3 仅可匹配的生产函数配对参与 ΔCC/ΔLOC；推断门槛前 p 值为 null。

## history/（F06 仓库历史）
- `commits.csv`：`sha, first_parent, committed_at_utc, month, is_merge, strict_bug`。
- `touches.csv`：`sha, path, old_path, status, category, binary, added, deleted`。
- `months.csv`：`month, partial_month, commits, paths, touches, added, deleted,
  binary_count, coverage`（窗口内自然月补零；历史不完整时 coverage=INCOMPLETE）。
- `hotspots.csv`：`path, category, commit_count, text_churn, binary_count,
  last_commit_at`。
- `bugs_per_100_landings`：100 × 严格标签 BUG_FIX 合格 PR 已核验落地 SHA 与窗口
  第一父集合交集去重数 / 窗口第一父提交去重数；不受生产文件过滤。
"""


# ----------------------------------------------------------------------
# 构建
# ----------------------------------------------------------------------
def _meta_from_snapshot(snapshot: storage.AnalysisSnapshot,
                        available: List[str]) -> dict:
    versions = snapshot.versions or {}
    qual = snapshot.qualification or {}
    return {
        "snapshot_id": str(snapshot.id),
        "repo": snapshot.repository,
        "window_start": C.iso_utc(snapshot.window_start),
        "window_end": C.iso_utc(snapshot.window_end),
        "git_anchor_sha": snapshot.git_anchor_sha,
        "source": snapshot.source,
        "collection_run": snapshot.collection_run_id,
        "trace_run": snapshot.trace_run_id,
        "change_run": snapshot.change_run_id,
        "versions": versions,
        "qualification": {
            "tier": qual.get("tier"),
            "main_statistics_allowed": bool(qual.get("main_statistics_allowed", False)),
            "mode": qual.get("mode"),
            "legacy_replay": bool(qual.get("legacy_replay", False)),
        },
        "available_sections": available,
    }


def build_bundle(snapshot_id: str, output_path) -> Dict[str, Any]:
    """从已发布快照构建确定性 ZIP；返回 ``{path, bytes, sha256, manifest}``。"""
    snapshot = storage.AnalysisSnapshot.objects.filter(pk=snapshot_id).first()
    if snapshot is None:
        raise BundleBuildError("NOT_FOUND", "快照不存在", )

    files_by_section = _section_files(snapshot.id)
    available = [b for b in C.BLOCKS if files_by_section.get(b)]
    meta = _meta_from_snapshot(snapshot, available)

    research = _load_summary(files_by_section["research"], "research_summary")
    history = _load_summary(files_by_section["history"], "history_summary")
    missing = [b for b in C.BLOCKS if b not in available]

    entries: Dict[str, bytes] = {}
    manifest_files: List[Dict[str, Any]] = []

    # 登记产物副本（CSV 经公式注入防护重写；JSON 原样复制）
    for section, files in files_by_section.items():
        for filename, art in sorted(files.items(), key=lambda kv: kv[0]):
            rel = f"{section}/{filename}"
            if filename.endswith(".csv"):
                data = _project_csv(art)
            else:
                data = _artifact_bytes(art)
            _scan_secret(rel, data.decode("utf-8", errors="replace"))
            entries[rel] = data
            manifest_files.append({
                "path": rel, "section": section, "kind": art.kind,
                "bytes": len(data), "sha256": C.sha256_bytes(data),
            })

    statistics = _statistics_block(meta, research, history)
    manifest = {
        "schema": BUNDLE_SCHEMA,
        "created": C.iso_utc(snapshot.created),
        "source": meta,
        "available_sections": available,
        "missing_sections": missing,
        "exclusions": (research or {}).get("dataset", {}).get("exclusions") or [],
        "statistics": statistics,
        "files": sorted(manifest_files, key=lambda f: f["path"]),
    }
    manifest["digest"] = C.digest_obj(manifest["files"])

    manifest_bytes = json_dumps(manifest).encode("utf-8")
    _scan_secret("manifest.json", manifest_bytes.decode("utf-8"))
    entries["manifest.json"] = manifest_bytes

    entries["README.md"] = _readme_markdown(meta, missing).encode("utf-8")
    entries["report.md"] = _report_markdown(meta, research, history).encode("utf-8")
    entries["dictionary.md"] = _DICTIONARY.encode("utf-8")

    # 隐私扫描：文本/CSV 内邮箱形态记录到清单（不复制原文）
    emails = sorted({m.group(0) for name, data in entries.items()
                     if name.endswith((".md", ".csv", ".json"))
                     for m in _EMAIL_RE.finditer(data.decode("utf-8", errors="replace"))})
    if emails:
        manifest["personal_info_scan"] = {"emails_found": len(emails)}

    out = Path(output_path)
    if out.exists():
        raise BundleBuildError("TARGET_EXISTS", f"目标已存在，拒绝覆盖：{out}")
    out.parent.mkdir(parents=True, exist_ok=True)
    _write_zip(out, entries)

    body = out.read_bytes()
    return {
        "path": str(out),
        "bytes": len(body),
        "sha256": C.sha256_bytes(body),
        "manifest": manifest,
    }


def json_dumps(obj: Any) -> str:
    import json
    return json.dumps(obj, ensure_ascii=False, sort_keys=True, indent=2)


def _write_zip(out: Path, entries: Dict[str, bytes]) -> None:
    with zipfile.ZipFile(out, "w", zipfile.ZIP_DEFLATED) as zf:
        for name in sorted(entries):
            data = entries[name]
            if len(data) > MAX_BUNDLE_BYTES:
                raise BundleBuildError("FILE_TOO_LARGE", f"条目 {name} 超出大小上限")
            info = zipfile.ZipInfo(name, date_time=FIXED_ZIP_DATE)
            info.compress_type = zipfile.ZIP_DEFLATED
            info.external_attr = 0o644 << 16
            info.internal_attr = 0
            zf.writestr(info, data)


# ----------------------------------------------------------------------
# 离线校验
# ----------------------------------------------------------------------
def _check_path_safe(name: str) -> None:
    if name.startswith("/") or name.startswith("\\") or re.match(r"^[A-Za-z]:", name):
        raise BundleVerifyError("ABSOLUTE_PATH", f"条目为绝对路径：{name}")
    parts = [p for p in name.split("/") if p != ""]
    if any(p in (".", "..") for p in parts):
        raise BundleVerifyError("PATH_TRAVERSAL", f"条目含父目录段：{name}")
    if "\\" in name:
        raise BundleVerifyError("ABSOLUTE_PATH", f"条目含反斜杠：{name}")


def verify_bundle(zip_path) -> Dict[str, Any]:
    """流式校验 ZIP；通过返回摘要，失败抛 :class:`BundleVerifyError`。

    校验项：路径安全（绝对/`..`/反斜杠）、重复条目、符号链接、大小上限、
    清单覆盖（无清单外文件、无缺失文件）、逐文件大小与 SHA-256、清单摘要。
    """
    path = Path(zip_path)
    if not path.is_file():
        raise BundleVerifyError("BAD_ZIP", f"包不存在：{path}")
    try:
        zf = zipfile.ZipFile(path)
    except zipfile.BadZipFile as exc:
        raise BundleVerifyError("BAD_ZIP", f"不是合法 ZIP：{exc}") from exc

    with zf:
        infos = zf.infolist()
        seen: set[str] = set()
        for info in infos:
            name = info.filename
            _check_path_safe(name)
            if name in seen:
                raise BundleVerifyError("DUPLICATE_ENTRY", f"重复条目：{name}")
            seen.add(name)
            # 符号链接：Unix 模式类型 0o120000
            if (info.external_attr >> 16) & 0o170000 == 0o120000:
                raise BundleVerifyError("SYMLINK_ENTRY", f"条目为符号链接：{name}")
            if info.file_size > MAX_BUNDLE_BYTES:
                raise BundleVerifyError("FILE_TOO_LARGE", f"条目超限：{name}")

        if "manifest.json" not in seen:
            raise BundleVerifyError("MANIFEST_MISSING", "包内缺少 manifest.json")
        try:
            manifest = json.loads(zf.read("manifest.json").decode("utf-8"))
        except (OSError, ValueError) as exc:
            raise BundleVerifyError("MANIFEST_INVALID", f"manifest.json 非法：{exc}") from exc
        if manifest.get("schema") != BUNDLE_SCHEMA:
            raise BundleVerifyError("MANIFEST_SCHEMA",
                                    f"manifest schema 必须为 {BUNDLE_SCHEMA}")

        listed = {f["path"]: f for f in manifest.get("files", [])}
        extra = seen - set(listed) - {"manifest.json", "README.md",
                                       "report.md", "dictionary.md"}
        if extra:
            raise BundleVerifyError("UNLISTED_FILE",
                                    f"清单外文件：{', '.join(sorted(extra))}")

        total_bytes = 0
        for rel, entry in sorted(listed.items()):
            if rel not in seen:
                raise BundleVerifyError("UNLISTED_FILE", f"清单文件缺失：{rel}")
            data = zf.read(rel)
            if len(data) != int(entry["bytes"]):
                raise BundleVerifyError("SIZE_MISMATCH",
                                        f"{rel} 大小不符：{len(data)} != {entry['bytes']}")
            if C.sha256_bytes(data) != entry["sha256"]:
                raise BundleVerifyError("DIGEST_MISMATCH", f"{rel} SHA-256 不符")
            total_bytes += len(data)
            text = data.decode("utf-8", errors="replace")
            if _TOKEN_RE.search(text):
                raise BundleVerifyError("LEAKED_SECRET", f"{rel} 命中 Token 形态")
            if _ABS_PATH_RE.search(text):
                raise BundleVerifyError("LEAKED_ABS_PATH", f"{rel} 含绝对路径")

        expected_digest = C.digest_obj(manifest["files"])
        if manifest.get("digest") != expected_digest:
            raise BundleVerifyError("DIGEST_MISMATCH", "manifest 清单摘要不符")

    return {
        "ok": True,
        "file_count": len(seen),
        "total_bytes": total_bytes,
        "manifest": manifest,
        "digest": manifest.get("digest"),
    }


# ----------------------------------------------------------------------
# 离线独立复算（STATISTICS_MISMATCH）
# ----------------------------------------------------------------------
def _read_csv_bytes(text: str) -> List[dict]:
    """从 CSV 文本解析行（与 readers.read_csv 同口径：字符串、保留列顺序）。"""
    return list(csv.DictReader(io.StringIO(text)))


def _entries(zip_path) -> Dict[str, bytes]:
    with zipfile.ZipFile(Path(zip_path)) as zf:
        return {info.filename: zf.read(info.filename) for info in zf.infolist()}


def _csv_entry(entries: Dict[str, bytes], rel: str) -> List[dict]:
    if rel not in entries:
        raise BundleVerifyError(
            "STATISTICS_MISMATCH", f"缺少必要包内产物：{rel}，无法复算对应统计")
    return _read_csv_bytes(entries[rel].decode("utf-8", errors="replace"))


def _strict_label(issues: List[dict]) -> Dict[str, Any]:
    strict = [r for r in issues if (r.get("sample_set") or "").strip() == "STRICT_LABEL"]
    denominator = len(strict)
    numerator = sum(1 for r in strict
                    if (r.get("has_a_edge") or "").strip().lower() == "yes")
    coverage = round(numerator / denominator, 4) if denominator else None
    return {"numerator": numerator, "denominator": denominator, "coverage": coverage}


def _file_validity(files: List[dict]) -> Dict[str, Dict[str, Any]]:
    out: Dict[str, Dict[str, Any]] = {}
    for metric in ("before_max_block_cc", "before_max_function_cc",
                   "before_loc", "before_sloc"):
        vals = [r.get(metric) for r in files]
        n_total = len(vals)
        n_valid = sum(1 for v in vals if (v or "").strip() != "")
        out[metric] = {
            "n_total": n_total, "n_valid": n_valid, "n_missing": n_total - n_valid,
            "validity_rate": round(n_valid / n_total, 4) if n_total else None,
        }
    return out


def _paired_cc_n_pairs(pairs: List[dict]) -> int:
    return sum(1 for r in pairs
               if (r.get("paired_cc") or "").strip().lower() == "yes"
               and (r.get("delta_cc") or "").strip() != "")


def _history_totals(commits: List[dict], touches: List[dict]) -> Dict[str, Any]:
    monthly: Dict[str, int] = {}
    for r in commits:
        monthly[r.get("month") or ""] = monthly.get(r.get("month") or "", 0) + 1
    non_binary = [r for r in touches if (r.get("binary") or "").strip().lower() != "yes"]
    added = sum(int(C.parse_int(r.get("added")) or 0) for r in non_binary)
    deleted = sum(int(C.parse_int(r.get("deleted")) or 0) for r in non_binary)
    return {
        "commits": len(commits), "touches": len(touches),
        "added": added, "deleted": deleted,
        "text_churn": added + deleted,
        "monthly": monthly,
    }


def _bugs_per_100_landings(pr_samples: List[dict], edges: List[dict],
                           landings: List[dict], denominator: int) -> Dict[str, Any]:
    """严格口径：LABEL 且未排除 BUG_FIX PR ∩ A 级未撤销边 ∩ CONFIRMED 落地。"""
    bug_prs = {int(C.parse_int(r.get("pr"))) for r in pr_samples
               if (r.get("classification") or "") == "BUG_FIX"
               and (r.get("classification_source") or "") == "LABEL"
               and not (r.get("exclusion_reason") or "").strip()
               and C.parse_int(r.get("pr")) is not None}
    edge_prs = {int(C.parse_int(r.get("pr"))) for r in edges
                 if (r.get("grade") or "") == "A"
                 and (r.get("revoked") or "").strip().lower() != "yes"
                 and C.parse_int(r.get("pr")) is not None}
    confirmed = {str(r.get("pr")): r for r in landings
                 if (r.get("scope_status") or "") == "CONFIRMED"}
    shas: set[str] = set()
    for pr in bug_prs & edge_prs:
        landing = confirmed.get(str(pr))
        if landing and (landing.get("landed_commits") or "").strip():
            shas.add(landing["landed_commits"].strip())
    numerator = len(shas)
    value = round(100 * numerator / denominator, 2) if denominator else None
    return {"numerator": numerator, "denominator": denominator, "value": value}


def _compare_statistics(manifest_stats: Dict[str, Any],
                        computed: Dict[str, Any]) -> None:
    """逐项比对清单统计与独立复算；任一不一致抛 STATISTICS_MISMATCH。

    旧包 manifest.statistics 缺某字段时仅比对存在字段（向后兼容）；
    包内缺少复算所需 CSV/区块时按 STATISTICS_MISMATCH 报错。
    """
    mismatches: List[str] = []

    def cmp(path: str, expected: Any, actual: Any) -> None:
        if expected is None:
            return
        if actual != expected:
            mismatches.append(f"{path}: manifest={expected} computed={actual}")

    # ① RQ1 严格标签覆盖率（manifest 扁平存 numerator/denominator/coverage）
    m_rq1 = manifest_stats.get("rq1") or {}
    c_rq1 = (computed.get("rq1") or {}).get("strict_label") or {}
    for field in ("numerator", "denominator", "coverage"):
        cmp(f"rq1.strict_label.{field}", m_rq1.get(field), c_rq1.get(field))

    # ② RQ2 文件有效率
    m_validity = ((manifest_stats.get("rq2") or {}).get("file_validity") or {})
    c_validity = ((computed.get("rq2") or {}).get("file_validity") or {})
    for metric, c_block in c_validity.items():
        m_block = m_validity.get(metric) or {}
        for field in ("n_valid", "n_total", "n_missing", "validity_rate"):
            cmp(f"rq2.file_validity.{metric}.{field}", m_block.get(field),
                c_block.get(field))

    # ③ RQ3 函数配对数（ΔCC；manifest 扁平存 n_pairs）
    m_n_pairs = (manifest_stats.get("rq3") or {}).get("n_pairs")
    c_n_pairs = ((computed.get("rq3") or {}).get("paired") or {}
                 ).get("delta_cc", {}).get("n_pairs")
    cmp("rq3.paired.delta_cc.n_pairs", m_n_pairs, c_n_pairs)

    # ④⑤ 历史月度提交与生产 churn
    m_totals = manifest_stats.get("history_totals") or {}
    c_totals = computed.get("history_totals") or {}
    for field in ("commits", "touches", "added", "deleted", "text_churn"):
        cmp(f"history_totals.{field}", m_totals.get(field), c_totals.get(field))

    # ⑥ 每百次落地 Bug 提交数（manifest 存 value/available/reason/n=denominator）
    m_bug = manifest_stats.get("history_bugs_per_100_landings") or {}
    c_bug = computed.get("history_bugs_per_100_landings") or {}
    cmp("history_bugs_per_100_landings.value", m_bug.get("value"), c_bug.get("value"))
    cmp("history_bugs_per_100_landings.denominator",
        m_bug.get("n", m_bug.get("denominator")), c_bug.get("denominator"))
    cmp("history_bugs_per_100_landings.numerator",
        m_bug.get("numerator"), c_bug.get("numerator"))

    if mismatches:
        raise BundleVerifyError(
            "STATISTICS_MISMATCH", "统计复算不一致：" + "; ".join(mismatches))


def recompute_summary(zip_path) -> Dict[str, Any]:
    """离线复算入口：先完整校验包完整性，再从包内 CSV/JSON 独立复算并比对。

    返回 ``{computed, manifest_statistics, verify}``；不一致抛
    :class:`BundleVerifyError`(STATISTICS_MISMATCH)。不依赖数据库。
    """
    verify = verify_bundle(zip_path)
    manifest = verify["manifest"]
    statistics = manifest.get("statistics") or {}
    entries = _entries(zip_path)
    available = set(manifest.get("available_sections") or [])
    computed: Dict[str, Any] = {}

    if "research" in available:
        issues = _csv_entry(entries, "research/rq1_issues.csv")
        files = _csv_entry(entries, "research/file_metrics.csv")
        pairs = _csv_entry(entries, "research/function_pairs.csv")
        computed["rq1"] = {"strict_label": _strict_label(issues)}
        computed["rq2"] = {"file_validity": _file_validity(files)}
        computed["rq3"] = {"paired": {"delta_cc": {
            "n_pairs": _paired_cc_n_pairs(pairs)}}}

    if "history" in available:
        commits = _csv_entry(entries, "history/commits.csv")
        touches = _csv_entry(entries, "history/touches.csv")
        totals = _history_totals(commits, touches)
        computed["history_totals"] = {k: v for k, v in totals.items() if k != "monthly"}
        # 月度计数与 months.csv 交叉核对
        months = _csv_entry(entries, "history/months.csv")
        for row in months:
            month = row.get("month") or ""
            listed = C.parse_int(row.get("commits"))
            actual = totals["monthly"].get(month, 0)
            if listed is not None and actual != listed:
                raise BundleVerifyError(
                    "STATISTICS_MISMATCH",
                    f"history months.csv 月度提交 {month}: manifest={listed} "
                    f"commits.csv={actual}")
        pr_samples = _csv_entry(entries, "research/pr_samples.csv") \
            if "research" in available else []
        edges = _csv_entry(entries, "trace/edges.csv") \
            if "trace" in available else []
        landings = _csv_entry(entries, "trace/landings.csv") \
            if "trace" in available else []
        computed["history_bugs_per_100_landings"] = _bugs_per_100_landings(
            pr_samples, edges, landings, totals["commits"])

    _compare_statistics(statistics, computed)
    return {"computed": computed, "manifest_statistics": statistics, "verify": verify}
