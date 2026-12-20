"""受控快照存储（C0）：快照目录、原子发布与完整性校验。

布局（PYREPO_SNAPSHOT_DIR/<snapshot_id>/）：

    trace/v1/{summary.json,edges.csv,exclusions.csv,landings.csv}
    changes/v1/{summary.json,changesets.csv,files.csv,functions.csv}
    research/v1/{summary.json,pr_samples.csv,file_metrics.csv,...}
    history/v1/{history.json,commits.csv,touches.csv,months.csv,hotspots.csv}
    history/v2/...            # 追加历史版本（不回写旧目录）
    comparison/v1/...         # 比较产物（挂在首个参与快照下）
    bundle/v1/...             # 交付包 ZIP（只追加）

规则：
- Artifact.path 一律为相对快照目录的 POSIX 相对路径，禁止绝对路径与 `..`；
- 同一 (snapshot, kind, revision) 唯一，已存在即冲突（不覆盖、不回写）；
- 发布 = 复制到目标目录 → 计算字节数与 SHA-256 → 事务内写 Artifact；
- verify_artifact 重新计算 SHA-256，失败抛 ArtifactIntegrityError。
"""
from __future__ import annotations

import os
import shutil
import uuid
from pathlib import Path
from typing import Dict, Iterable, List, Optional

from django.conf import settings
from django.db import transaction
from django.db.models import Max

from analysis.models import AnalysisSnapshot, Artifact
from analysis.services import contracts as C


class StorageError(Exception):
    """存储层错误基类。"""

    def __init__(self, code: str, message: str, *, field: Optional[str] = None):
        super().__init__(message)
        self.code = code
        self.message = message
        self.field = field


class ArtifactConflictError(StorageError):
    """同名/同版本产物已存在（不可覆盖）。"""

    def __init__(self, message: str):
        super().__init__("CONFLICT", message)


class ArtifactIntegrityError(StorageError):
    """产物缺失或内容与登记摘要不一致。"""

    def __init__(self, message: str):
        super().__init__("ARTIFACT_CORRUPT", message)


def snapshot_root() -> Path:
    return Path(settings.PYREPO_SNAPSHOT_DIR)


def snapshot_dir(snapshot_id) -> Path:
    root = snapshot_root().resolve()
    target = (root / str(snapshot_id)).resolve()
    if root != target and root not in target.parents:
        raise StorageError("INVALID_PARAM", "快照目录越界")
    return target


def safe_relative_path(rel: str) -> Path:
    """校验并返回受控相对路径（禁止绝对路径、盘符、`..`、反斜杠）。"""
    if not isinstance(rel, str) or not rel or rel.startswith("/") or rel.startswith("\\"):
        raise StorageError("INVALID_PARAM", "产物路径必须为受控相对路径", field="path")
    if "\\" in rel or ":" in rel:
        raise StorageError("INVALID_PARAM", "产物路径不得含反斜杠或盘符", field="path")
    parts = [p for p in rel.split("/") if p != ""]
    if not parts or any(p in (".", "..") for p in parts):
        raise StorageError("INVALID_PARAM", "产物路径含非法段", field="path")
    return Path(*parts)


def new_staging_dir(snapshot_id) -> Path:
    """独立暂存目录（位于快照根目录之外的 .staging 下，成功后清理）。"""
    base = snapshot_root() / ".staging"
    base.mkdir(parents=True, exist_ok=True)
    path = base / f"{snapshot_id}-{uuid.uuid4().hex}"
    path.mkdir(parents=True, exist_ok=False)
    return path


def discard_staging(path) -> None:
    try:
        shutil.rmtree(Path(path), ignore_errors=True)
    except OSError:
        pass


def cleanup_empty_staging_root() -> None:
    base = snapshot_root() / ".staging"
    try:
        if base.exists() and not any(base.iterdir()):
            base.rmdir()
    except OSError:
        pass


def next_revision(snapshot_id, section: str) -> int:
    """返回 section 的下一个可用版本号（从 1 开始）。"""
    current = Artifact.objects.filter(
        snapshot_id=snapshot_id, section=section).aggregate(m=Max("revision"))["m"]
    return (current or 0) + 1


def _validate_spec(spec: dict) -> dict:
    name = spec.get("name", "")
    if (not isinstance(name, str) or not name or "/" in name or "\\" in name
            or name in (".", "..") or ".." in name):
        raise StorageError("INVALID_PARAM", f"产物文件名非法：{name!r}", field="name")
    kind = spec.get("kind", "")
    if not isinstance(kind, str) or not kind or len(kind) > 48:
        raise StorageError("INVALID_PARAM", f"产物 kind 非法：{kind!r}", field="kind")
    section = spec.get("section")
    if section is not None and section not in Artifact.SECTIONS:
        raise StorageError("INVALID_PARAM", f"未知产物区块：{section}", field="section")
    return dict(
        name=name, kind=kind,
        schema=spec.get("schema") or "",
        content_type=spec.get("content_type") or "application/octet-stream",
        visibility=spec.get("visibility") or "PUBLIC",
    )


def publish_section(snapshot_id, section: str, revision: int, staging_dir,
                    specs: Iterable[dict]) -> List[Artifact]:
    """把 staging_dir 中的文件原子发布为某 section 的某一版本产物。

    specs: [{"name": "summary.json", "kind": "trace_summary",
             "schema": "F03-summary-1", "content_type": "application/json"}, ...]
    - 源文件必须位于 staging_dir 顶层（禁止子目录/越界）；
    - 目标目录 <snapshot>/<section>/v<revision>/ 已存在或相关 Artifact 已登记 → 冲突；
    - 任一步失败清理本次新复制文件，不留下半发布状态。
    """
    if section not in Artifact.SECTIONS:
        raise StorageError("INVALID_PARAM", f"未知产物区块：{section}", field="section")
    if not isinstance(revision, int) or revision < 1:
        raise StorageError("INVALID_PARAM", "revision 必须为正整数", field="revision")
    try:
        snapshot = AnalysisSnapshot.objects.get(pk=snapshot_id)
    except (AnalysisSnapshot.DoesNotExist, ValueError, TypeError):
        raise StorageError("NOT_FOUND", "快照不存在", field="snapshot_id")

    staging = Path(staging_dir)
    checked = [_validate_spec(s) for s in specs]
    if not checked:
        raise StorageError("INVALID_PARAM", "没有待发布产物")
    if len({s["kind"] for s in checked}) != len(checked):
        raise StorageError("INVALID_PARAM", "同一版本内产物 kind 重复", field="kind")
    if len({s["name"] for s in checked}) != len(checked):
        raise StorageError("INVALID_PARAM", "同一版本内产物文件名重复", field="name")
    for item in checked:
        src = staging / item["name"]
        if not src.is_file():
            raise StorageError("NOT_FOUND", f"暂存文件缺失：{item['name']}", field=item["name"])

    rel_dir = f"{section}/v{revision}"
    target_dir = snapshot_dir(snapshot.id) / section / f"v{revision}"

    kinds = [s["kind"] for s in checked]
    existing = Artifact.objects.filter(
        snapshot_id=snapshot.id, revision=revision, kind__in=kinds)
    if existing.exists():
        raise ArtifactConflictError(
            f"{section}/v{revision} 已存在同版本产物（不可覆盖）")
    if target_dir.exists() and any(target_dir.iterdir()):
        raise ArtifactConflictError(f"{section}/v{revision} 目录已有文件（不可覆盖）")

    target_dir.mkdir(parents=True, exist_ok=True)
    created: List[Artifact] = []
    copied: List[Path] = []
    try:
        rows = []
        for item in checked:
            src = staging / item["name"]
            dst = target_dir / item["name"]
            shutil.copyfile(src, dst)
            copied.append(dst)
            size = dst.stat().st_size
            sha = C.sha256_file(dst)
            rows.append(dict(
                id=uuid.uuid4(), snapshot=snapshot, section=section,
                kind=item["kind"], revision=revision,
                path=f"{rel_dir}/{item['name']}", filename=item["name"],
                bytes=size, sha256=sha, schema=item["schema"],
                content_type=item["content_type"], visibility=item["visibility"],
            ))
        with transaction.atomic():
            for row in rows:
                created.append(Artifact.objects.create(**row))
    except Exception:
        for path in copied:
            try:
                path.unlink()
            except OSError:
                pass
        try:
            if target_dir.exists() and not any(target_dir.iterdir()):
                target_dir.rmdir()
        except OSError:
            pass
        raise
    return created


def artifact_path(artifact: Artifact) -> Path:
    base = snapshot_dir(artifact.snapshot_id)
    rel = safe_relative_path(artifact.path)
    full = (base / rel).resolve()
    if base != full and base not in full.parents:
        raise ArtifactIntegrityError("产物路径越出快照目录")
    return full


def verify_artifact(artifact: Artifact) -> Path:
    """核对受控副本存在且字节数、SHA-256 与登记一致；返回绝对路径。"""
    path = artifact_path(artifact)
    if not path.is_file():
        raise ArtifactIntegrityError(f"产物文件缺失：{artifact.filename}")
    if path.stat().st_size != artifact.bytes:
        raise ArtifactIntegrityError(f"产物字节数不一致：{artifact.filename}")
    if C.sha256_file(path) != artifact.sha256:
        raise ArtifactIntegrityError(f"产物摘要不一致：{artifact.filename}")
    return path


def latest_artifact(snapshot_id, kind: str,
                    revision: Optional[int] = None) -> Optional[Artifact]:
    qs = Artifact.objects.filter(snapshot_id=snapshot_id, kind=kind)
    if revision is not None:
        return qs.filter(revision=revision).first()
    return qs.order_by("-revision").first()


def section_revision(snapshot_id, section: str) -> int:
    """该 section 当前最大版本号；无产物返回 0。"""
    value = Artifact.objects.filter(
        snapshot_id=snapshot_id, section=section).aggregate(m=Max("revision"))["m"]
    return int(value or 0)


def section_files(snapshot_id, section: str,
                  revision: Optional[int] = None) -> Dict[str, Artifact]:
    """返回某 section 某版本（默认最新）的 {filename: Artifact}。"""
    qs = Artifact.objects.filter(snapshot_id=snapshot_id, section=section)
    if not qs.exists():
        return {}
    if revision is None:
        revision = qs.order_by("-revision").values_list("revision", flat=True).first()
    return {a.filename: a for a in qs.filter(revision=revision).order_by("filename")}


def snapshot_manifest(snapshot: AnalysisSnapshot) -> dict:
    """当前快照全部产物的规范清单（用于 manifest 摘要与 verify）。"""
    items = []
    for a in snapshot.artifacts.order_by("section", "revision", "kind", "filename"):
        items.append(dict(section=a.section, kind=a.kind, revision=a.revision,
                          path=a.path, filename=a.filename, bytes=a.bytes,
                          sha256=a.sha256, schema=a.schema))
    return dict(schema="snapshot-manifest-1", snapshot_id=str(snapshot.id),
                repo=snapshot.repository,
                window_start=C.iso_utc(snapshot.window_start),
                window_end=C.iso_utc(snapshot.window_end),
                artifacts=items)


def compute_manifest_digest(items: Iterable[dict]) -> str:
    """登记产物清单摘要（排序后规范化 JSON 的 SHA-256）。"""
    rows = sorted(
        (dict(path=i["path"], bytes=i["bytes"], sha256=i["sha256"], kind=i["kind"])
         for i in items),
        key=lambda r: r["path"])
    return C.digest_obj(rows)