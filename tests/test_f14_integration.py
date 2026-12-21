"""F14 集成验收：版本、发布白名单、实验默认关闭与依赖缺失、比较拒绝、页面数据同源。

离线、自包含：不依赖 var/、根数据库或外网；全部路径由本文件位置推出。
"""
from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path

import pytest
from django.conf import settings

from analysis.services import contracts as C
from analysis.services import gateway as gateway_mod
from analysis.services import snapshots as snapshot_service
from analysis.services.compare import compare_snapshots
from analysis.services.contracts import GatewayError

PROJECT_ROOT = Path(__file__).resolve().parents[1]


# ----------------------------------------------------------------------
# 实验（F11）默认关闭、缺失依赖不崩溃
# ----------------------------------------------------------------------
def test_experiments_closed_by_default():
    """加载 Django 应用与全部 Web 视图/路由后，不得导入实验工具或其独立依赖。"""
    code = (
        "import os, sys\n"
        "os.environ.setdefault('DJANGO_SETTINGS_MODULE', 'config.settings')\n"
        "import django; django.setup()\n"
        "import analysis.web.urls, analysis.web.views  # noqa: F401\n"
        "bad = [m for m in ('tools.experiments', 'hypothesis', 'coverage') "
        "if m in sys.modules]\n"
        "assert not bad, bad\n"
        "print('closed-by-default OK')\n"
    )
    res = subprocess.run([sys.executable, "-c", code], cwd=str(PROJECT_ROOT),
                         capture_output=True, text=True, timeout=120)
    assert res.returncode == 0, res.stdout + res.stderr
    assert "closed-by-default OK" in res.stdout


def test_web_has_no_experiment_entry():
    """Web 不提供实验运行入口、不引用实验目录/上传执行接口。"""
    needles = ("tools.experiments", "tools/experiments", "runner.py",
               "trace_summary", "F11-lab", "hypothesis")
    roots = [PROJECT_ROOT / "analysis" / "web",
             PROJECT_ROOT / "analysis" / "templates",
             PROJECT_ROOT / "analysis" / "static"]
    for root in roots:
        for path in root.rglob("*"):
            if not path.is_file() or path.suffix not in (".py", ".html", ".css", ".js"):
                continue
            text = path.read_text(encoding="utf-8", errors="replace")
            for needle in needles:
                assert needle not in text, f"{path.name} 引用了 {needle}"


def test_runner_without_lab_dependencies(tmp_path):
    """未安装 hypothesis/coverage（-S 禁用 site-packages）时：清晰报错、退出码 2、不写产物。"""
    out = tmp_path / "lab-out"
    env = dict(os.environ)
    env.update({"PYTHONUTF8": "1", "PYTHONIOENCODING": "utf-8"})
    res = subprocess.run(
        [sys.executable, "-S", "tools/experiments/runner.py",
         "--properties", "units_roundtrip", "--version", "buggy", "--output", str(out)],
        cwd=str(PROJECT_ROOT), capture_output=True, text=True, timeout=120, env=env)
    combined = res.stdout + res.stderr
    assert res.returncode == 2, combined
    assert "缺少实验依赖" in combined
    assert "requirements-lab.txt" in combined
    assert not (out / "experiment.json").exists()


def test_lab_requirements_are_optional():
    """实验依赖独立锁定，不混入主依赖文件。"""
    main_req = (PROJECT_ROOT / "requirements.txt").read_text(encoding="utf-8").lower()
    for name in ("hypothesis", "coverage"):
        assert name not in main_req
    lab = (PROJECT_ROOT / "requirements-lab.txt").read_text(encoding="utf-8").lower()
    assert "hypothesis==" in lab and "coverage==" in lab


# ----------------------------------------------------------------------
# 比较拒绝（gateway 信封 + HTTP 映射）
# ----------------------------------------------------------------------
@pytest.fixture
def registered(settings, db, tmp_path):
    settings.PYREPO_SNAPSHOT_DIR = tmp_path / "snapshots"
    ids = {}
    for case in ("normal", "normal-peer", "empty", "partial", "gamma"):
        snap, _ = snapshot_service.register_from_fixture(case)
        ids[case] = str(snap.id)
    return ids


def test_compare_rejections_via_gateway(registered, monkeypatch):
    for ids, code in ((["normal", "gamma"], "INCOMPATIBLE_WINDOW"),
                      (["normal", "partial"], "HISTORY_INCOMPLETE")):
        with pytest.raises(GatewayError) as exc:
            compare_snapshots([registered[i] for i in ids])
        assert exc.value.code == code

        gateway_mod.set_gateway(gateway_mod.RealGateway())
        try:
            env = gateway_mod.compare_snapshots([registered[i] for i in ids])
        finally:
            gateway_mod.reset_gateway()
        assert env["data"] is None and env["error"]["code"] == code
        assert C.ERROR_HTTP[code] == 409


# ----------------------------------------------------------------------
# 页面数据同源：gateway 返回值与夹具 cases.json 逐字段一致
# ----------------------------------------------------------------------
def test_gateway_cases_equal_fixture_json(registered):
    fixture_path = PROJECT_ROOT / "tests/fixtures/v3/normal/cases/cases.json"
    doc = json.loads(fixture_path.read_text(encoding="utf-8"))
    snap_id = registered["normal"]
    listing = gateway_mod.list_cases(snap_id)["data"]
    assert [i["case_id"] for i in listing["items"]] == [
        c["case_id"] for c in doc["cases"]]
    for case in doc["cases"]:
        got = gateway_mod.get_case(snap_id, case["case_id"])["data"]
        assert got["case"] == case
        assert got["origin"] == "FIXTURE"
        assert got["rule_version"] == "F12-metrics-1"
        assert got["repo"] == doc["repo"]
    detail = gateway_mod.get_case(snap_id, "758")["data"]["case"]
    assert detail["files"][0]["pair"]["after"]["cc"] == 3
    assert detail["files"][0]["pair"]["before"]["cc"] == 2


def test_artifact_count_and_sections_with_cases(registered):
    data = gateway_mod.get_snapshot(registered["normal"])["data"]
    assert data["sections"]["cases"] is True
    assert data["counts"]["cases"] == 9
    assert data["available_sections"] == ["trace", "changes", "research", "history"]
    assert data["warnings"] == []
    other = gateway_mod.get_snapshot(registered["partial"])["data"]
    assert other["sections"]["cases"] is False
    assert other["counts"]["cases"] is None


# ----------------------------------------------------------------------
# 版本、迁移与发布白名单
# ----------------------------------------------------------------------
def test_release_manifest_v31_flags():
    sys.path.insert(0, str(PROJECT_ROOT / "scripts"))
    import release_manifest as RM
    assert RM.DEFAULT_VERSION == "v3.1.1"
    assert RM.REQUIRED_MIGRATION_MAX == 12
    assert RM.package_prefix("v3.1.1") == "PyRepoInsight-v3.1.1"
    assert "requirements-lab.txt" in RM.INCLUDE_ROOT_FILES
    assert ".mailmap" in RM.INCLUDE_ROOT_FILES
    assert "tools/experiments" in RM.INCLUDE_PREFIX_DIRS


def test_release_audit_includes_f10_f14_and_excludes_runtime():
    sys.path.insert(0, str(PROJECT_ROOT / "scripts"))
    import release_manifest as RM
    report = RM.audit(PROJECT_ROOT)
    assert report["ok"] is True, report["blockers"]
    assert report["suspicious"] == []
    included = set(report["included"])
    for rel in ("scripts/compare_study.py", "tests/test_f10_compare_study.py",
                "tools/experiments/runner.py", "tools/experiments/properties.py",
                "tools/experiments/trace_summary.py",
                "tools/experiments/examples/units/buggy.py",
                "requirements-lab.txt", "core/case_metrics.py",
                "core/case_export.py", "analysis/migrations/0012_f12_cases_section.py",
                "analysis/templates/analysis/app/cases.html",
                "analysis/templates/analysis/app/case_detail.html",
                "tests/fixtures/v3/normal/cases/cases.json",
                "tests/fixtures/v3/build_case_fixture.py",
                "tests/test_f11_lab.py", "tests/test_f11_dynamic.py",
                "tests/test_f12_metrics.py", "tests/test_f13_pages.py",
                "tests/test_f14_cases.py", "tests/test_f14_integration.py"):
        assert rel in included, rel
    for rel in ("tools/sanitize_release_checks.py", "qwerty.sqlite3",
                "var/extensions/F12-cases/cases.json", "dist/v3.1.1/SHA256SUMS"):
        assert rel not in included, rel
    # 开发阶段文档不随源码包分发
    assert "docs/F10-F14-enhancement-plan.md" not in included
    assert "docs/F12-F13-cases-contract.md" not in included


def test_latest_migration_is_0012(db):
    from django.db import connection
    from django.db.migrations.loader import MigrationLoader
    loader = MigrationLoader(connection)
    names = sorted(name for app, name in loader.disk_migrations if app == "analysis")
    assert len(names) == 12
    assert names[0] == "0001_initial"
    assert names[-1] == "0012_f12_cases_section"