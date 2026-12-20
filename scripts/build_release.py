"""F09.5 确定性源码打包。

用法：
    python scripts/build_release.py                                  # 打包当前工作区 -> dist/<version>/
    python scripts/build_release.py --version v3.1.0-rc.1
    python scripts/build_release.py --source <解包目录> --out <目录>  # 从已解包源码重建
    python scripts/build_release.py --no-reproduce                   # 跳过重复构建一致性检查

产物（dist/<version>/）：
    PyRepoInsight-<version>-source.zip   源码包（根目录 PyRepoInsight-<version>/）
    SHA256SUMS                           包外 ZIP 摘要（sha256sum 格式）
    release-checks.json                  构建与验收记录（机器可读；验收脚本会合并 R01–R10）

可复现性：文件顺序按相对路径排序；ZIP 条目时间固定为 2026-01-01 00:00:00；
权限固定 0644/Unix 创建系统；包内 RELEASE-MANIFEST.json 列出除自身外的逐文件
字节数与 SHA-256 及 manifest_digest。相同文件集 + 相同版本 → 字节级一致的 ZIP。

打包前先执行白名单审计：缺失必需文件、迁移断档、夹具缺失或疑似敏感内容都会拒绝打包
（退出码 1，只输出文件与类别，不输出命中值）。
"""
from __future__ import annotations

import argparse
import json
import shutil
import sys
import tempfile
import time
import zipfile
from pathlib import Path

SCRIPTS_DIR = Path(__file__).resolve().parent
PROJECT_ROOT = SCRIPTS_DIR.parent
if str(SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_DIR))

import release_manifest as RM  # noqa: E402

CHECKS_SCHEMA = "release-checks-1"


class BuildError(Exception):
    pass


def utc_now() -> str:
    return time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())


def _zip_info(arcname: str) -> zipfile.ZipInfo:
    info = zipfile.ZipInfo(arcname, date_time=RM.FIXED_ZIP_TIME)
    info.compress_type = zipfile.ZIP_DEFLATED
    info.create_system = 3                      # Unix
    info.external_attr = (0o100644 & 0xFFFF) << 16  # 普通文件 rw-r--r--
    return info


def _manifest_bytes(manifest: dict) -> bytes:
    return (json.dumps(manifest, ensure_ascii=False, indent=2, sort_keys=True) + "\n").encode("utf-8")


def write_package(source: Path, version: str, zip_path: Path) -> dict:
    """把 source 下按白名单收集的文件写成确定性 ZIP；返回 manifest 与摘要信息。"""
    source = Path(source).resolve()
    report = RM.audit(source)
    if not report["ok"]:
        raise BuildError("源码审计未通过，拒绝打包：\n" + format_blockers(report))

    files = list(report["included"])
    manifest = RM.build_manifest(source, files, version=version)
    payload = _manifest_bytes(manifest)

    entries = [(rel, (source / rel).read_bytes()) for rel in files]
    entries.append((RM.MANIFEST_NAME, payload))
    entries.sort(key=lambda item: item[0])

    prefix = RM.package_prefix(version)
    zip_path.parent.mkdir(parents=True, exist_ok=True)
    if zip_path.exists():
        zip_path.unlink()
    with zipfile.ZipFile(zip_path, "w", zipfile.ZIP_DEFLATED, compresslevel=9) as zf:
        for rel, data in entries:
            zf.writestr(_zip_info(f"{prefix}/{rel}"), data, compresslevel=9)
    return manifest


def format_blockers(report: dict) -> str:
    lines = []
    for item in report["blockers"]:
        extra = "".join(f" {k}={v}" for k, v in item.items() if k not in ("kind", "path"))
        lines.append(f"  - [{item['kind']}] {item['path']}{extra}")
    return "\n".join(lines)


def build(source: Path, version: str, out_dir: Path, *, reproduce: bool = True) -> dict:
    source = Path(source).resolve()
    out_dir = Path(out_dir).resolve()
    out_dir.mkdir(parents=True, exist_ok=True)
    prefix = RM.package_prefix(version)
    zip_name = f"{prefix}-source.zip"
    zip_path = out_dir / zip_name

    manifest = write_package(source, version, zip_path)
    zip_sha = RM.sha256_file(zip_path)
    zip_bytes = zip_path.stat().st_size

    checks = [{
        "id": "BUILD-AUDIT",
        "name": "发布白名单源码审计",
        "status": "PASS",
        "expected": "必需文件/迁移 0001–0012/五套夹具齐全，无疑似凭据与本机绝对路径",
        "actual": f"纳入 {manifest['file_count']} 个文件；阻断项 0",
    }]

    if reproduce:
        with tempfile.TemporaryDirectory(prefix="pyrepo_reproduce_") as tmp:
            again = Path(tmp) / zip_name
            write_package(source, version, again)
            again_sha = RM.sha256_file(again)
        if again_sha != zip_sha:
            raise BuildError(
                f"重复构建结果不一致：{zip_sha} != {again_sha}（需检查文件是否在构建期间变化）")
        checks.append({
            "id": "BUILD-REPRODUCIBLE",
            "name": "重复构建一致性",
            "status": "PASS",
            "expected": "同一文件集连续两次构建 ZIP 字节一致",
            "actual": f"两次 SHA-256 均为 {zip_sha}",
        })

    # 包外摘要（sha256sum 格式）与构建记录
    sums_path = out_dir / "SHA256SUMS"
    sums_path.write_text(f"{zip_sha}  {zip_name}\n", encoding="utf-8", newline="\n")

    record_path = out_dir / "release-checks.json"
    record = {}
    if record_path.is_file():
        try:
            record = json.loads(record_path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            record = {}
    if record.get("zip_sha256") and record.get("zip_sha256") != zip_sha:
        record = {}  # 旧的验收记录属于另一个包，重新开始
    record.update({
        "schema": CHECKS_SCHEMA,
        "version": version,
        "package": zip_name,
        "package_prefix": prefix,
        "zip_sha256": zip_sha,
        "zip_bytes": zip_bytes,
        "file_count": manifest["file_count"],
        "total_source_bytes": manifest["total_bytes"],
        "manifest_digest": manifest["manifest_digest"],
        "migrations": [m[:4] for m in RM.collect(source)["stats"]["migrations"]],
        "built_at_utc": utc_now(),
        "source_root": str(source),
    })
    existing_checks = [c for c in record.get("checks", []) if c.get("id", "").startswith(("R0", "R10", "L01"))]
    record["checks"] = checks + existing_checks
    record_path.write_text(json.dumps(record, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    return record


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description="PyRepoInsight F09 确定性源码打包")
    parser.add_argument("--source", default=str(PROJECT_ROOT), help="待打包目录（默认项目根）")
    parser.add_argument("--version", default=RM.DEFAULT_VERSION, help=f"版本号（默认 {RM.DEFAULT_VERSION}）")
    parser.add_argument("--out", default="", help="输出目录（默认 <源码根>/dist/<version>）")
    parser.add_argument("--no-reproduce", action="store_true", help="跳过重复构建一致性检查")
    args = parser.parse_args(argv)

    version = args.version.strip()
    if not version or any(ch in version for ch in '\\/:*?"<>| '):
        print(f"[build] 版本号非法：{version!r}")
        return 2
    source = Path(args.source).resolve()
    out_dir = Path(args.out).resolve() if args.out else (source / "dist" / version)
    try:
        record = build(source, version, out_dir, reproduce=not args.no_reproduce)
    except BuildError as exc:
        print(f"[build] 失败：{exc}")
        return 1
    print(f"[build] 输出目录 : {out_dir}")
    print(f"[build] 源码包   : {record['package']}  ({record['zip_bytes']} bytes)")
    print(f"[build] SHA-256  : {record['zip_sha256']}")
    print(f"[build] 文件数   : {record['file_count']}  manifest_digest={record['manifest_digest']}")
    print(f"[build] 结果     : PASS")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())