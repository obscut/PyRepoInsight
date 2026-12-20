"""F09.1 / F09.5 测试：发布白名单审计与确定性打包。

不访问数据库；所有产物写到 pytest 临时目录，不触碰工作区 dist/ 与 var/。
"""
from __future__ import annotations

import json
import shutil
import subprocess
import sys
import zipfile
from pathlib import Path

import pytest

PROJECT_ROOT = Path(__file__).resolve().parent.parent
SCRIPTS_DIR = PROJECT_ROOT / "scripts"
if str(SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_DIR))

import build_release  # noqa: E402
import release_manifest as RM  # noqa: E402

IGNORE = shutil.ignore_patterns(
    ".venv", "var", "dist", ".git", "__pycache__", ".pytest_cache",
    ".workbuddy", "data", "*.sqlite3", "*.zip")


def _copy_workspace(dest: Path) -> Path:
    shutil.copytree(PROJECT_ROOT, dest, ignore=IGNORE)
    return dest


# ----------------------------------------------------------------------
# 白名单与审计
# ----------------------------------------------------------------------
def test_audit_current_workspace_passes():
    report = RM.audit(PROJECT_ROOT)
    assert report["ok"] is True, report["blockers"]
    assert report["suspicious"] == []


def test_audit_includes_required_blocks():
    report = RM.audit(PROJECT_ROOT)
    included = set(report["included"])
    migrations = report["stats"]["migrations"]
    assert len(migrations) == 11
    assert migrations[0].startswith("0001_")
    assert migrations[-1].startswith("0011_")
    for rel in ("manage.py", "config/demo_settings.py", "analysis/services/demo.py",
                "analysis/static/app.css", "analysis/static/app.js",
                "tests/fixtures/v3/gamma/snapshot.json",
                "tests/fixtures/v3/normal-peer/trace/edges.csv",
                "docs/screenshots/f07/01-overview.png",
                "docs/F09-quickstart.md", ".github/workflows/test.yml",
                "scripts/setup.ps1", "scripts/start.ps1", "scripts/stop.ps1",
                "scripts/audit_release.py", "scripts/build_release.py",
                "scripts/smoke_release.py", "CHANGELOG.md", "THIRD_PARTY_NOTICES.md"):
        assert rel in included, rel
    assert all(not rel.startswith((".venv/", "var/", "data/", ".git/")) for rel in included)
    assert not any(rel.endswith((".sqlite3", ".zip", ".log")) for rel in included)


def test_audit_reports_excluded_runtime_entries(tmp_path):
    for rel in (".git/HEAD", ".venv/pyvenv.cfg", "var/demo/qwerty.sqlite3",
                "data/sample.json", "dist/old/a.zip", "analysis/services/x.py"):
        target = tmp_path / rel
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text("x\n", encoding="utf-8")
    for rel in ("qwerty.sqlite3", "PyRepoInsight-v3.zip", ".env", "notes.log"):
        (tmp_path / rel).write_text("x\n", encoding="utf-8")
    report = RM.collect(tmp_path)
    reasons = {item["path"]: item["reason"] for item in report["excluded"]}
    assert reasons.get(".git/") == "excluded_dir"
    assert reasons.get(".venv/") == "excluded_dir"
    assert reasons.get("var/") == "runtime_dir"
    assert reasons.get("data/") == "runtime_dir"
    assert reasons.get("dist/") == "excluded_dir"
    assert reasons.get("qwerty.sqlite3") == "excluded_suffix"
    assert reasons.get("PyRepoInsight-v3.zip") == "excluded_suffix"
    assert reasons.get(".env") == "excluded_name"
    assert reasons.get("notes.log") == "excluded_suffix"
    assert report["included"] == ["analysis/services/x.py"]


@pytest.mark.parametrize("rel", [
    ".venv/Scripts/python.exe", "var/demo/qwerty.sqlite3", "var/snapshots/x.json",
    "data/sample.json", "qwerty.sqlite3", ".env", ".env.local", "secrets.json",
    "dist/v3.0.0/a.zip", "analysis/__pycache__/models.cpython-313.pyc",
    "docs/private.key", "PyRepoInsight-v3.zip",
])
def test_whitelist_rejects_forbidden_paths(rel):
    assert RM._is_whitelisted(rel) is False


@pytest.mark.parametrize("rel", [
    "analysis/services/gateway.py", "tests/fixtures/v3/normal/changes/files.csv",
    "docs/screenshots/f07/13-compare.png", ".github/workflows/test.yml",
    "README.md", "scripts/stop.ps1", "docs/F09-quickstart.md",
])
def test_whitelist_accepts_release_paths(rel):
    assert RM._is_whitelisted(rel) is True


def test_case_conflict_is_a_blocker(tmp_path):
    (tmp_path / "analysis").mkdir()
    (tmp_path / "analysis" / "models.py").write_text("# a\n", encoding="utf-8")
    (tmp_path / "analysis" / "Models.py").write_text("# b\n", encoding="utf-8")
    if len(list((tmp_path / "analysis").iterdir())) < 2:
        pytest.skip("当前文件系统不区分大小写，无法同时存在仅大小写不同的两个文件")
    result = RM.collect(tmp_path)
    kinds = [b["kind"] for b in result["blockers"]]
    assert "case_conflict" in kinds


def test_symlink_is_a_blocker(tmp_path):
    target = tmp_path / "outside.txt"
    target.write_text("x", encoding="utf-8")
    root = tmp_path / "root"
    (root / "analysis").mkdir(parents=True)
    link = root / "analysis" / "link.py"
    try:
        link.symlink_to(target)
    except (OSError, NotImplementedError):
        pytest.skip("当前环境不允许创建符号链接")
    assert any(b["kind"] == "symlink" for b in RM.collect(root)["blockers"])


def test_missing_migration_is_blocked(tmp_path):
    root = _copy_workspace(tmp_path / "repo")
    (root / "analysis/migrations/0011_f08_snapshots_jobs.py").unlink()
    report = RM.audit(root)
    assert report["ok"] is False
    assert any(b["kind"] == "missing_migration" and "0011_" in b["path"]
               for b in report["blockers"])


def test_missing_fixture_is_blocked(tmp_path):
    root = _copy_workspace(tmp_path / "repo")
    (root / "tests/fixtures/v3/normal/snapshot.json").unlink()
    report = RM.audit(root)
    assert any(b["kind"] == "missing_fixture" for b in report["blockers"])


def test_suspicious_token_reported_without_value(tmp_path):
    fake = "ghp_" + "Ab3" * 10
    (tmp_path / "README.md").write_text(f"# 标题\n\n令牌: {fake}\n", encoding="utf-8")
    findings = RM.scan_suspicious(tmp_path, ["README.md"])
    assert findings == [{"path": "README.md", "category": "token", "line": 3}]
    assert fake not in json.dumps(findings)


def test_dev_path_reported_without_value(tmp_path):
    (tmp_path / "README.md").write_text("路径：C:\\Users\\someone\\repo\n", encoding="utf-8")
    findings = RM.scan_suspicious(tmp_path, ["README.md"])
    assert findings and findings[0]["category"] == "dev_path"
    assert "someone" not in json.dumps(findings)


def test_known_synthetic_test_samples_are_allowlisted():
    assert RM.KNOWN_SYNTHETIC["tests/test_f03_batch4.py"] == {"token"}
    assert RM.scan_suspicious(PROJECT_ROOT, ["tests/test_f03_batch4.py",
                                             "tests/test_f08_bundle.py"]) == []


def test_audit_cli_exit_zero_on_project():
    res = subprocess.run([sys.executable, str(SCRIPTS_DIR / "audit_release.py")],
                         cwd=PROJECT_ROOT, capture_output=True, text=True, timeout=120)
    assert res.returncode == 0, res.stdout + res.stderr
    assert "PASS" in res.stdout


def test_audit_cli_exit_nonzero_on_tampered_tree(tmp_path):
    root = _copy_workspace(tmp_path / "repo")
    (root / "CHANGELOG.md").unlink()
    res = subprocess.run([sys.executable, str(SCRIPTS_DIR / "audit_release.py"), "--root", str(root)],
                         cwd=PROJECT_ROOT, capture_output=True, text=True, timeout=120)
    assert res.returncode == 1
    assert "missing_required" in res.stdout and "FAIL" in res.stdout


# ----------------------------------------------------------------------
# 确定性打包
# ----------------------------------------------------------------------
def test_build_is_deterministic_and_manifest_matches(tmp_path):
    version = "v9.9.9-test"
    out1 = tmp_path / "out1"
    out2 = tmp_path / "out2"
    record1 = build_release.build(PROJECT_ROOT, version, out1, reproduce=False)
    record2 = build_release.build(PROJECT_ROOT, version, out2, reproduce=False)
    zip_name = f"PyRepoInsight-{version}-source.zip"
    sha1 = RM.sha256_file(out1 / zip_name)
    sha2 = RM.sha256_file(out2 / zip_name)
    assert sha1 == sha2 == record1["zip_sha256"] == record2["zip_sha256"]
    assert (out1 / "SHA256SUMS").read_text(encoding="utf-8") == f"{sha1}  {zip_name}\n"

    with zipfile.ZipFile(out1 / zip_name) as zf:
        infos = zf.infolist()
        names = [i.filename for i in infos]
        prefix = f"PyRepoInsight-{version}/"
        assert all(n.startswith(prefix) for n in names)
        assert names == sorted(names)                       # 固定文件顺序
        assert all(i.date_time == RM.FIXED_ZIP_TIME for i in infos)  # 固定时间
        manifest = json.loads(zf.read(prefix + RM.MANIFEST_NAME))
        listed = {e["path"]: e for e in manifest["files"]}
        assert manifest["file_count"] == len(listed)
        assert manifest["version"] == version
        assert RM.sha256_bytes(RM.canonical_json(manifest["files"])) == manifest["manifest_digest"]
        zip_members = {n[len(prefix):] for n in names}
        assert zip_members == set(listed) | {RM.MANIFEST_NAME}
        for rel, entry in listed.items():
            data = zf.read(prefix + rel)
            assert len(data) == entry["bytes"] and RM.sha256_bytes(data) == entry["sha256"], rel
        assert not any(".venv" in n or n.endswith(".sqlite3") or n.endswith(".zip") for n in names)


def test_rebuild_from_extracted_package_is_identical(tmp_path):
    version = "v9.9.9-test"
    out1 = tmp_path / "out1"
    build_release.build(PROJECT_ROOT, version, out1, reproduce=False)
    zip_path = out1 / f"PyRepoInsight-{version}-source.zip"
    extracted = tmp_path / "解包 目录"
    with zipfile.ZipFile(zip_path) as zf:
        zf.extractall(extracted)
    inner = extracted / f"PyRepoInsight-{version}"
    out2 = tmp_path / "out2"
    build_release.build(inner, version, out2, reproduce=False)
    assert RM.sha256_file(out2 / zip_path.name) == RM.sha256_file(zip_path)


def test_build_reproduce_flag_passes(tmp_path):
    record = build_release.build(PROJECT_ROOT, "v9.9.9-repro", tmp_path / "out", reproduce=True)
    ids = [c["id"] for c in record["checks"]]
    assert "BUILD-AUDIT" in ids and "BUILD-REPRODUCIBLE" in ids
    assert all(c["status"] == "PASS" for c in record["checks"] if c["id"].startswith("BUILD-"))


def test_build_refuses_tampered_tree_and_leaks_nothing(tmp_path):
    root = _copy_workspace(tmp_path / "repo")
    fake = "ghp_" + "Zx9" * 10
    readme = root / "README.md"
    readme.write_text(readme.read_text(encoding="utf-8") + f"\n假令牌：{fake}\n", encoding="utf-8")
    out = tmp_path / "out"
    with pytest.raises(build_release.BuildError) as exc:
        build_release.build(root, "v9.9.9-bad", out, reproduce=False)
    message = str(exc.value)
    assert "suspicious_token" in message
    assert fake not in message
    assert not (out / "PyRepoInsight-v9.9.9-bad-source.zip").exists()


def test_build_refuses_missing_fixture(tmp_path):
    root = _copy_workspace(tmp_path / "repo")
    (root / "tests/fixtures/v3/gamma/snapshot.json").unlink()
    with pytest.raises(build_release.BuildError) as exc:
        build_release.build(root, "v9.9.9-bad", tmp_path / "out", reproduce=False)
    assert "missing_fixture" in str(exc.value)