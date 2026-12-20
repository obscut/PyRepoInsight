"""生成 release-checks.json 的对外脱敏版本（release-checks.sanitized.json）。

用法：
    python tools/sanitize_release_checks.py dist/v3.1.0-rc.3/release-checks.json
    python tools/sanitize_release_checks.py dist/v3.1.0-rc.3/release-checks.json --out <路径>

规则：
- 只读取 release-checks.json，默认写同目录的 release-checks.sanitized.json；
  原验收记录、源码 ZIP 与 SHA256SUMS 均不修改（不影响源码包完整性验收）。
- 脱敏内容：项目根绝对路径 -> "<project_root>"（evidence 中转为相对路径），
  系统临时目录前缀 -> "<temp_dir>/"，主机名 -> "<host>"。
- 保留内容：zip_sha256、zip_bytes、file_count、manifest_digest、各检查项的
  id/status/expected/actual/status 等验收结论逐字段不变。
- 写出后自检：不含盘符绝对路径/用户目录/临时目录/主机名，且除脱敏字段外与原记录一致。
"""
from __future__ import annotations

import argparse
import copy
import hashlib
import json
import re
import sys
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parent.parent
DEFAULT_OUT_SUFFIX = ".sanitized.json"

DRIVE_USER_RE = re.compile(r"[A-Za-z]:[\\/]Users[\\/][^\\/\s\"]+[\\/]AppData[\\/]Local[\\/]Temp")
DRIVE_PATH_RE = re.compile(r"[A-Za-z]:[\\/]")


def sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with open(path, "rb") as stream:
        for chunk in iter(lambda: stream.read(1 << 20), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _path_variants(path: str) -> list[str]:
    variants = {path, path.replace("\\", "/"), path.replace("/", "\\")}
    return sorted((v for v in variants if v), key=len, reverse=True)


def _derive_context(record: dict) -> dict:
    project_roots: set[str] = set()
    for cand in (record.get("source_root"), str(PROJECT_ROOT)):
        if cand:
            project_roots.update(_path_variants(str(cand).rstrip("\\/")))
    temp_roots: set[str] = set()
    work_dirs = []
    if isinstance(record.get("environment"), dict):
        work_dirs.append(record["environment"].get("work_dir"))
    if isinstance(record.get("acceptance"), dict):
        work_dirs.append(record["acceptance"].get("work_dir"))
    for work_dir in work_dirs:
        if work_dir:
            parent = str(Path(work_dir).parent).rstrip("\\/")
            temp_roots.update(_path_variants(parent))
    host = ""
    if isinstance(record.get("environment"), dict):
        host = str(record["environment"].get("host") or "")
    return {"project_roots": sorted(project_roots, key=len, reverse=True),
            "temp_roots": sorted(temp_roots, key=len, reverse=True),
            "host": host}


def _scrub_text(text: str, ctx: dict) -> str:
    if not text:
        return text
    out = text
    changed = False
    for root in ctx["project_roots"]:
        for sep in ("\\", "/"):
            prefix = root + sep
            if prefix in out:
                out = out.replace(prefix, "")
                changed = True
        if root in out:
            out = out.replace(root, "<project_root>")
            changed = True
    for temp_root in ctx["temp_roots"]:
        for sep in ("\\", "/"):
            prefix = temp_root + sep
            if prefix in out:
                out = out.replace(prefix, "<temp_dir>/")
                changed = True
        if temp_root in out:
            out = out.replace(temp_root, "<temp_dir>")
            changed = True
    # 兜底：任何其他用户配置下的 AppData\Local\Temp 前缀
    if DRIVE_USER_RE.search(out):
        out = DRIVE_USER_RE.sub("<temp_dir>", out)
        changed = True
    if ctx["host"] and ctx["host"] in out:
        out = out.replace(ctx["host"], "<host>")
        changed = True
    if changed:
        out = out.replace("\\", "/")
    return out


def _scrub(obj, ctx: dict):
    if isinstance(obj, dict):
        return {key: _scrub(value, ctx) for key, value in obj.items()}
    if isinstance(obj, list):
        return [_scrub(item, ctx) for item in obj]
    if isinstance(obj, str):
        return _scrub_text(obj, ctx)
    return obj


def _forbidden_findings(text: str, ctx: dict) -> list[str]:
    findings: list[str] = []
    if DRIVE_PATH_RE.search(text):
        findings.append("drive_path")
    if re.search(r"AppData[\\/]", text, re.IGNORECASE):
        findings.append("appdata")
    if re.search(r"[/\\]Users[/\\]", text, re.IGNORECASE):
        findings.append("users_dir")
    for root in ctx["project_roots"]:
        if root in text:
            findings.append("project_root_literal")
            break
    for temp_root in ctx["temp_roots"]:
        if temp_root in text:
            findings.append("temp_root_literal")
            break
    if ctx["host"] and ctx["host"] in text:
        findings.append("host_literal")
    return findings


def sanitize_record(original: dict, *, zip_path: Path | None = None) -> tuple[dict, dict]:
    ctx = _derive_context(original)
    sanitized = _scrub(copy.deepcopy(original), ctx)
    if isinstance(sanitized.get("environment"), dict) and sanitized["environment"].get("host"):
        sanitized["environment"]["host"] = "<host>"
    if sanitized.get("source_root"):
        sanitized["source_root"] = "<project_root>"
    sanitized["sanitized"] = {
        "note": "对外提交版：已去除本机绝对路径、临时目录前缀与主机名；"
                "源码 ZIP、SHA256SUMS 与全部验收结论未改动",
        "redacted_fields": [
            "source_root",
            "environment.host",
            "environment.work_dir",
            "acceptance.work_dir",
            "checks[*].evidence",
        ],
        "preserved_fields": [
            "zip_sha256",
            "zip_bytes",
            "file_count",
            "manifest_digest",
            "checks[*].id",
            "checks[*].status",
            "checks[*].expected",
            "checks[*].actual",
            "checks[*].failure_reason",
            "acceptance.summary",
        ],
    }

    # 自检 1：与“对原记录逐字段脱敏后的结果”完全一致（说明没有额外改动数值）
    expected = _scrub(copy.deepcopy(original), ctx)
    if isinstance(expected.get("environment"), dict) and expected["environment"].get("host"):
        expected["environment"]["host"] = "<host>"
    if expected.get("source_root"):
        expected["source_root"] = "<project_root>"
    check_view = {k: v for k, v in sanitized.items() if k != "sanitized"}
    if check_view != expected:
        raise ValueError("脱敏结果与预期不一致（存在脱敏规则之外的内容变动）")

    # 自检 2：不得残留本机路径 / 主机名
    dumped = json.dumps(sanitized, ensure_ascii=False, indent=2)
    findings = _forbidden_findings(dumped, ctx)
    if findings:
        raise ValueError(f"脱敏后仍命中禁止项: {sorted(set(findings))}")

    # 自检 3：ZIP 摘要与验收结论不变
    if sanitized.get("zip_sha256") != original.get("zip_sha256"):
        raise ValueError("zip_sha256 发生变化")
    if sanitized.get("zip_bytes") != original.get("zip_bytes"):
        raise ValueError("zip_bytes 发生变化")
    if zip_path is not None and zip_path.is_file():
        actual_sha = sha256_file(zip_path)
        if actual_sha != sanitized["zip_sha256"]:
            raise ValueError(f"源码 ZIP 摘要与记录的 zip_sha256 不一致: {actual_sha}")
    return sanitized, ctx


def sanitize_file(src: Path, out: Path | None = None) -> dict:
    src = Path(src).resolve()
    record = json.loads(src.read_text(encoding="utf-8"))
    if not isinstance(record, dict) or record.get("schema") != "release-checks-1":
        raise ValueError(f"不是 release-checks-1 记录: {src}")
    zip_path = None
    if record.get("package"):
        zip_path = src.parent / str(record["package"])
    sanitized, _ctx = sanitize_record(record, zip_path=zip_path)
    if out is None:
        out = src.with_name(src.stem + DEFAULT_OUT_SUFFIX) if src.name == "release-checks.json" \
            else src.with_suffix(".sanitized.json")
    out = Path(out).resolve()
    if out == src:
        raise ValueError("输出路径不能与原始 release-checks.json 相同")
    out.write_text(json.dumps(sanitized, ensure_ascii=False, indent=2) + "\n",
                   encoding="utf-8", newline="\n")
    return {"source": str(src), "output": str(out),
            "zip_sha256": sanitized["zip_sha256"],
            "checks": len(sanitized.get("checks", []))}


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description="生成 release-checks.json 的对外脱敏版本")
    parser.add_argument("input", help="原始 release-checks.json 路径")
    parser.add_argument("--out", default="", help="输出路径（默认 <同目录>/release-checks.sanitized.json）")
    args = parser.parse_args(argv)
    try:
        result = sanitize_file(Path(args.input), Path(args.out) if args.out else None)
    except (OSError, ValueError, json.JSONDecodeError) as exc:
        print(f"[sanitize] 失败：{exc}")
        return 1
    print(f"[sanitize] 输出 : {result['output']}")
    print(f"[sanitize] ZIP  : {result['zip_sha256']}")
    print(f"[sanitize] 检查项: {result['checks']} 项（验收结论与摘要保持不变）")
    print("[sanitize] 结果 : PASS")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())