"""F09 发布白名单与清单工具（audit_release / build_release / smoke_release 共用）。

本模块只依赖标准库，不导入 Django 或项目业务代码，可在任意解包目录独立运行。
职责：
1. ``collect(root)``：按白名单枚举待发布文件，返回纳入/排除明细与阻断项；
2. ``scan_suspicious(root, files)``：扫描疑似凭据与本机绝对路径（只记录文件与类别，不输出命中值）；
3. ``file_entry / build_manifest / canonical_json / sha256_file``：清单与摘要工具。

白名单原则：显式目录 + 后缀；排除目录与后缀一律不可纳入。
"""
from __future__ import annotations

import hashlib
import json
import re
from pathlib import Path

RELEASE_SCHEMA = "release-manifest-1"
MANIFEST_NAME = "RELEASE-MANIFEST.json"
DEFAULT_VERSION = "v3.1.1"
FIXED_ZIP_TIME = (2026, 1, 1, 0, 0, 0)  # 可复现打包：固定 ZIP 条目时间

# 发布包内顶层目录名：PyRepoInsight-v3.1.1/
def package_prefix(version: str) -> str:
    return f"PyRepoInsight-{version}"


# ----------------------------------------------------------------------
# 白名单
# ----------------------------------------------------------------------
# 根目录文件（精确匹配）
INCLUDE_ROOT_FILES = (
    "manage.py", "demo.py", "requirements.txt", "requirements-lab.txt",
    "pytest.ini", "README.md",
    "CHANGELOG.md", "LICENSE", "THIRD_PARTY_NOTICES.md", ".gitignore", ".gitattributes",
    ".mailmap",
)

# 目录 -> 允许的后缀（递归）
INCLUDE_DIRS = {
    "analysis": {".py", ".html", ".css", ".js", ".json", ".txt"},
    "config": {".py"},
    "core": {".py"},
    "tests": {".py", ".json", ".csv", ".md", ".txt"},
    "scripts": {".py", ".ps1"},
    "docs": {".md", ".png"},
    ".github": {".yml", ".yaml"},
}

# 路径前缀 -> 允许的后缀（仅纳入白名单子目录；F11 实验工具为可选独立依赖，默认关闭）
# 注意：tools/ 下其余文件（如 sanitize_release_checks.py）不进入源码包。
INCLUDE_PREFIX_DIRS = {
    "tools/experiments": {".py", ".md", ".txt", ".json", ".jsonl", ".csv"},
}

# docs 下随开源仓库公开的 Markdown（其余为开发阶段文档，保留在本机、不进入发布包）
DOCS_PUBLIC = {
    "docs/F07-demo.md", "docs/F08-operations.md", "docs/F09-quickstart.md",
}

# 永不进入发布包的目录名（在任意层级出现即整棵子树排除）
EXCLUDED_DIR_NAMES = {
    ".git", ".venv", "venv", "env", "__pycache__", ".pytest_cache",
    ".mypy_cache", ".ruff_cache", ".idea", ".vscode",
    "node_modules", "dist", "build", ".staging", ".tox",
}
# 工作区根下不属发布输入的大目录（只记录目录本身，不逐文件展开）
EXCLUDED_TOP_DIRS = ("var", "data")

# 永不进入发布包的后缀 / 文件名
EXCLUDED_SUFFIXES = {
    ".sqlite3", ".sqlite", ".db", ".log", ".pem", ".key", ".p12", ".pyc",
    ".pyo", ".pyd", ".zip", ".tmp", ".bak", ".swp", ".coverage",
}
EXCLUDED_NAMES = {".env", "secrets.json", "Thumbs.db", ".DS_Store", "desktop.ini"}

MAX_FILE_BYTES = 8 * 1024 * 1024  # 单文件上限（截图 < 1MB，源码 < 100KB）

# 必需内容（缺失即阻断打包）
REQUIRED_FILES = (
    "manage.py", "demo.py", "requirements.txt", "pytest.ini", "README.md",
    "CHANGELOG.md", "LICENSE", "THIRD_PARTY_NOTICES.md", ".gitignore", ".gitattributes",
    ".mailmap", "config/settings.py", "config/demo_settings.py", "config/urls.py", "config/wsgi.py",
    "analysis/models.py", "analysis/views.py", "analysis/reporting.py",
    "analysis/web/urls.py", "analysis/web/views.py", "analysis/web/helpers.py",
    "analysis/services/gateway.py", "analysis/services/jobs.py",
    "analysis/services/pipeline.py", "analysis/services/adapters.py",
    "analysis/services/snapshots.py", "analysis/services/storage.py",
    "analysis/services/demo.py",
    "analysis/static/app.css", "analysis/static/app.js",
    "analysis/templates/index.html", "analysis/templates/analysis/app/base.html",
    "core/bundle.py", "core/collector.py", "core/github_client.py",
    "core/research_report.py", "core/trace_report.py", "core/change_report.py",
    "tests/conftest.py", "tests/f08_offline.py", "tests/f08_runner.py",
    "tests/test_f08_pipeline.py", "tests/test_f08_e2e.py",
    "tests/fixtures/v3/build_fixtures.py",
    "scripts/setup.ps1", "scripts/start.ps1", "scripts/stop.ps1",
    "scripts/audit_release.py", "scripts/build_release.py", "scripts/smoke_release.py",
    "docs/F07-demo.md", "docs/F08-operations.md", "docs/F09-quickstart.md",
    ".github/workflows/test.yml",
)
# 迁移：0001 起必须连续覆盖到 REQUIRED_MIGRATION_MAX
REQUIRED_MIGRATION_DIR = "analysis/migrations"
REQUIRED_MIGRATION_MAX = 12
# 五套离线夹具：每套必须含 snapshot.json
REQUIRED_FIXTURES = ("normal", "normal-peer", "empty", "partial", "gamma")
# 关键应用模板（其余模板按目录白名单纳入）
REQUIRED_TEMPLATES = (
    "overview.html", "edges.html", "changes.html", "research.html",
    "exports.html", "repos.html", "jobs.html", "job_detail.html",
    "compare.html", "error.html", "partials/snapshot_meta.html",
)

# 已知的合成测试数据（测试代码中的假令牌 / 用于路径清洗用例的假本机路径）
# 仅对这些文件的对应类别放行，其它文件命中一律阻断。
KNOWN_SYNTHETIC = {
    "tests/test_f03_batch4.py": {"token"},
    "tests/test_f08_bundle.py": {"dev_path"},
}

# 疑似敏感内容规则：(类别, 正则)。只记录 文件+类别+行号，不记录命中内容。
SUSPICIOUS_RULES = (
    ("token", re.compile(r"gh[pousr]_[A-Za-z0-9]{20,}|github_pat_[A-Za-z0-9_]{20,}")),
    ("private_key", re.compile(r"-----BEGIN [A-Z ]*PRIVATE KEY-----")),
    ("dev_path", re.compile(
        r"[A-Za-z]:\\Users\\|[A-Za-z]:\\project\\|/Users/[A-Za-z][^/\s]*/|/home/[A-Za-z]")),
    ("secret_assign", re.compile(
        r"(?i)\b(GITHUB_TOKEN|GH_TOKEN|DJANGO_SECRET_KEY)\b\s*[=:]\s*[\"'][^\"']{12,}[\"']")),
)

TEXT_SUFFIXES = {".py", ".ps1", ".md", ".txt", ".json", ".csv", ".html",
                 ".css", ".js", ".yml", ".yaml", ".ini", ".gitignore", ".gitattributes"}


# ----------------------------------------------------------------------
# 基础工具
# ----------------------------------------------------------------------
def sha256_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as stream:
        for chunk in iter(lambda: stream.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def canonical_json(obj) -> bytes:
    return json.dumps(obj, ensure_ascii=False, sort_keys=True,
                      separators=(",", ":")).encode("utf-8")


def file_entry(root: Path, rel: str) -> dict:
    path = root / rel
    return {"path": rel, "bytes": path.stat().st_size, "sha256": sha256_file(path)}


def _has_forbidden_part(rel_parts) -> bool:
    return any(part in EXCLUDED_DIR_NAMES for part in rel_parts)


def _excluded_reason(rel: str) -> str:
    parts = rel.split("/")
    name = parts[-1]
    if name in EXCLUDED_NAMES or name.startswith(".env."):
        return "excluded_name"
    if _has_forbidden_part(parts[:-1]):
        return "excluded_dir"
    suffix = Path(name).suffix.lower()
    if suffix in EXCLUDED_SUFFIXES:
        return "excluded_suffix"
    if parts[0] in EXCLUDED_TOP_DIRS:
        return "runtime_dir"
    return "not_in_whitelist"


def _is_whitelisted(rel: str) -> bool:
    parts = rel.split("/")
    if _has_forbidden_part(parts) or parts[0] in EXCLUDED_TOP_DIRS:
        return False
    name = parts[-1]
    if name in EXCLUDED_NAMES or name.startswith(".env."):
        return False
    suffix = Path(name).suffix.lower()
    if suffix in EXCLUDED_SUFFIXES:
        return False
    if len(parts) == 1:
        return name in INCLUDE_ROOT_FILES
    for prefix, allowed_prefix in INCLUDE_PREFIX_DIRS.items():
        if rel.startswith(prefix + "/"):
            return suffix in allowed_prefix or (
                suffix == "" and name in (".gitignore", ".gitattributes"))
    allowed = INCLUDE_DIRS.get(parts[0])
    if allowed is None:
        return False
    if parts[0] == "docs" and suffix == ".md" and rel not in DOCS_PUBLIC:
        return False
    accepted = allowed | ({".gitignore", ".gitattributes"} if suffix == "" else set())
    return suffix in accepted or (suffix == "" and name in (".gitignore", ".gitattributes"))


def _walk_top(root: Path, top: str):
    base = root / top
    if not base.is_dir():
        return
    for path in sorted(base.rglob("*")):
        if path.is_file() or path.is_symlink():
            yield path


def collect(root: Path) -> dict:
    """按白名单枚举 root 下的发布文件并做结构性检查（不读文件内容）。"""
    root = Path(root).resolve()
    included: list[str] = []
    excluded: list[dict] = []
    blockers: list[dict] = []

    # 1) 顶层：文件与目录
    for child in sorted(root.iterdir(), key=lambda p: p.name):
        name = child.name
        if child.is_symlink():
            blockers.append({"kind": "symlink", "path": name})
            continue
        if child.is_dir():
            if name in EXCLUDED_TOP_DIRS or name in EXCLUDED_DIR_NAMES:
                excluded.append({"path": name + "/", "reason": "excluded_dir" if name not in EXCLUDED_TOP_DIRS else "runtime_dir"})
                continue
            if name in INCLUDE_DIRS or name == ".github" or any(
                    prefix.split("/", 1)[0] == name for prefix in INCLUDE_PREFIX_DIRS):
                for path in _walk_top(root, name):
                    rel = path.relative_to(root).as_posix()
                    parts = rel.split("/")
                    if path.is_symlink():
                        blockers.append({"kind": "symlink", "path": rel})
                        continue
                    if _has_forbidden_part(parts) or _excluded_reason(rel) != "not_in_whitelist":
                        # __pycache__ 等：静默跳过（数量多，不逐条列出）
                        if _has_forbidden_part(parts):
                            continue
                        excluded.append({"path": rel, "reason": _excluded_reason(rel)})
                        continue
                    if not _is_whitelisted(rel):
                        excluded.append({"path": rel, "reason": "not_in_whitelist"})
                        continue
                    included.append(rel)
            else:
                excluded.append({"path": name + "/", "reason": "not_in_whitelist"})
            continue
        # 顶层文件
        if _is_whitelisted(name):
            included.append(name)
        else:
            excluded.append({"path": name, "reason": _excluded_reason(name)})

    included.sort()

    # 2) 大小写冲突（Windows 不区分大小写，跨平台解包会互相覆盖）
    seen: dict[str, str] = {}
    for rel in included:
        key = rel.lower()
        if key in seen:
            blockers.append({"kind": "case_conflict", "path": rel, "other": seen[key]})
        seen[key] = rel

    # 3) 单文件大小
    for rel in included:
        size = (root / rel).stat().st_size
        if size > MAX_FILE_BYTES:
            blockers.append({"kind": "oversize", "path": rel, "bytes": size})

    # 4) 必需文件 / 迁移 / 夹具
    missing = [rel for rel in REQUIRED_FILES if rel not in included]
    for rel in missing:
        blockers.append({"kind": "missing_required", "path": rel})

    migrations = sorted(
        p.name for p in (root / REQUIRED_MIGRATION_DIR).glob("[0-9][0-9][0-9][0-9]_*.py")
        if p.is_file()) if (root / REQUIRED_MIGRATION_DIR).is_dir() else []
    for number in range(1, REQUIRED_MIGRATION_MAX + 1):
        prefix = f"{number:04d}_"
        if not any(name.startswith(prefix) for name in migrations):
            blockers.append({"kind": "missing_migration", "path": f"{REQUIRED_MIGRATION_DIR}/{prefix}"})

    for fixture in REQUIRED_FIXTURES:
        snap = f"tests/fixtures/v3/{fixture}/snapshot.json"
        if snap not in included:
            blockers.append({"kind": "missing_fixture", "path": snap})

    for template in REQUIRED_TEMPLATES:
        rel = f"analysis/templates/analysis/app/{template}"
        if rel not in included:
            blockers.append({"kind": "missing_template", "path": rel})

    return {
        "root": str(root),
        "included": included,
        "excluded": excluded,
        "blockers": blockers,
        "stats": {
            "included_count": len(included),
            "excluded_count": len(excluded),
            "total_bytes": sum((root / rel).stat().st_size for rel in included),
            "migrations": migrations,
        },
    }


def scan_suspicious(root: Path, files) -> list[dict]:
    """扫描纳入文件的疑似凭据 / 本机路径；只返回 {path, category, line}，不返回值。"""
    root = Path(root)
    findings: list[dict] = []
    for rel in files:
        if Path(rel).suffix.lower() not in TEXT_SUFFIXES:
            continue
        allowed = KNOWN_SYNTHETIC.get(rel, set())
        try:
            text = (root / rel).read_text(encoding="utf-8", errors="replace")
        except OSError:
            continue
        for line_no, line in enumerate(text.splitlines(), 1):
            for category, pattern in SUSPICIOUS_RULES:
                if category in allowed:
                    continue
                if pattern.search(line):
                    findings.append({"path": rel, "category": category, "line": line_no})
    return findings


def audit(root: Path) -> dict:
    """完整审计：白名单 + 结构检查 + 敏感内容扫描。"""
    root = Path(root).resolve()
    result = collect(root)
    findings = scan_suspicious(root, result["included"])
    result["suspicious"] = findings
    blockers = list(result["blockers"])
    for item in findings:
        blockers.append({"kind": "suspicious_" + item["category"], "path": item["path"], "line": item["line"]})
    # 白名单里不应出现明显不该发布的目录
    for rel in result["included"]:
        head = rel.split("/")[0]
        if head in (".venv", ".git", "var", "data", "dist") or rel.endswith((".sqlite3", ".zip")):
            blockers.append({"kind": "forbidden_included", "path": rel})
    result["blockers"] = blockers
    result["ok"] = not blockers
    return result


def build_manifest(root: Path, files, *, version: str = DEFAULT_VERSION) -> dict:
    """生成包内 RELEASE-MANIFEST.json 内容（不含自身）。"""
    root = Path(root)
    entries = [file_entry(root, rel) for rel in sorted(files) if rel != MANIFEST_NAME]
    return {
        "schema": RELEASE_SCHEMA,
        "version": version,
        "package": package_prefix(version),
        "file_count": len(entries),
        "total_bytes": sum(e["bytes"] for e in entries),
        "files": entries,
        "manifest_digest": sha256_bytes(canonical_json(entries)),
    }


def main(argv=None) -> int:  # pragma: no cover - 手工调用辅助
    import argparse
    parser = argparse.ArgumentParser(description="F09 发布白名单审计")
    parser.add_argument("--root", default=str(Path(__file__).resolve().parent.parent))
    parser.add_argument("--json", action="store_true")
    args = parser.parse_args(argv)
    report = audit(Path(args.root))
    if args.json:
        print(json.dumps(report, ensure_ascii=False, indent=2))
    else:
        print(f"included={report['stats']['included_count']} blockers={len(report['blockers'])} ok={report['ok']}")
    return 0 if report["ok"] else 1


if __name__ == "__main__":  # pragma: no cover
    raise SystemExit(main())