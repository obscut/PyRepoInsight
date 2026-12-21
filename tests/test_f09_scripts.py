"""F09 脚本与文档一致性测试。

不启动真实 Web/worker 服务（启停全流程由 scripts/smoke_release.py 的 R01–R10 在
独立解包目录验收）；这里校验脚本编码/语法、不修改系统持久配置、关键环节齐全、
后台进程派发器可用，以及 README / 快速手册 / 第三方声明与仓库实际内容一致。
"""
from __future__ import annotations

import json
import re
import shutil
import subprocess
import sys
import time
from pathlib import Path

import pytest

PROJECT_ROOT = Path(__file__).resolve().parent.parent
SCRIPTS = PROJECT_ROOT / "scripts"
PS1_FILES = ("setup.ps1", "start.ps1", "stop.ps1")


def _ps1(name: str) -> str:
    return (SCRIPTS / name).read_bytes().decode("utf-8-sig")


# ----------------------------------------------------------------------
# PowerShell 脚本
# ----------------------------------------------------------------------
@pytest.mark.parametrize("name", PS1_FILES)
def test_ps1_is_utf8_with_bom(name):
    """Windows PowerShell 5.1 读取含中文脚本需要 UTF-8 BOM。"""
    assert (SCRIPTS / name).read_bytes()[:3] == b"\xef\xbb\xbf"


@pytest.mark.parametrize("name", PS1_FILES)
def test_ps1_does_not_change_persistent_state(name):
    text = _ps1(name).lower()
    for banned in ("setenvironmentvariable", "set-executionpolicy", "setx ", "reg add",
                   "new-itemproperty", "runas", "start-process powershell -verb runas"):
        assert banned not in text, (name, banned)


def test_setup_script_covers_install_pipeline():
    text = _ps1("setup.ps1")
    for marker in ("config.demo_settings", "requirements.txt", "pip check",
                   "manage.py check", "migrate", "register_snapshot --fixture",
                   "demo_check.py", "venv", "Python"):
        assert marker in text, marker


def test_start_script_guards_and_clears_tokens():
    text = _ps1("start.ps1")
    for marker in ("-Port", "runserver", "--noreload", "pipeline_worker",
                   "Remove-Item Env:GITHUB_TOKEN", "Remove-Item Env:GH_TOKEN",
                   "已被其他进程占用", "已在运行", "config.demo_settings",
                   "scripts\\demo_spawn.py", "demo_check.py"):
        assert marker in text, marker


def test_stop_script_verifies_process_identity():
    text = _ps1("stop.ps1")
    for marker in ("Win32_Process", "start_ticks", "Stop-Process", "web.json",
                   "worker.json", "pipeline_worker", "runserver"):
        assert marker in text, marker


def test_windows_powershell_presence_optional():
    # 仅用于在其他用例里决定是否做语法解析；CI 的 windows-scripts 作业保证两者都有
    assert shutil.which("pwsh") or shutil.which("powershell") or not sys.platform.startswith("win")


@pytest.mark.parametrize("exe_name", ["pwsh", "powershell"])
def test_ps1_syntax_parses_in_available_powershell(exe_name):
    exe = shutil.which(exe_name)
    if exe is None:
        pytest.skip(f"未安装 {exe_name}")
    for name in PS1_FILES:
        script = SCRIPTS / name
        code = (
            "$t=$null; $e=$null; "
            f"[void][System.Management.Automation.Language.Parser]::ParseFile('{script}', [ref]$t, [ref]$e); "
            "if ($e.Count -gt 0) { $e | ForEach-Object { $_.Message }; exit 1 }"
        )
        res = subprocess.run([exe, "-NoProfile", "-Command", code],
                             capture_output=True, text=True, timeout=90)
        assert res.returncode == 0, f"{exe_name} {name}: {res.stdout}{res.stderr}"


# ----------------------------------------------------------------------
# 后台派发器（不继承父进程标准输出句柄）
# ----------------------------------------------------------------------
def test_demo_spawn_returns_promptly_and_writes_logs(tmp_path):
    log = tmp_path / "child.out.log"
    err = tmp_path / "child.err.log"
    child_code = ("import sys, time; print('hello-out', flush=True); "
                  "print('hello-err', file=sys.stderr, flush=True); time.sleep(4)")
    cmd = [sys.executable, str(SCRIPTS / "demo_spawn.py"), "--cwd", str(tmp_path),
           "--log", str(log), "--err", str(err), "--", sys.executable, "-c", child_code]
    started = time.monotonic()
    res = subprocess.run(cmd, capture_output=True, text=True, timeout=30)
    elapsed = time.monotonic() - started
    assert res.returncode == 0, res.stderr
    assert elapsed < 3.5, f"demo_spawn 阻塞了 {elapsed:.1f}s（应立刻返回）"
    info = json.loads(res.stdout.strip().splitlines()[-1])
    pid = int(info["pid"])
    assert pid > 0

    deadline = time.monotonic() + 10
    while time.monotonic() < deadline:
        if (log.exists() and "hello-out" in log.read_text(encoding="utf-8", errors="replace")
                and err.exists() and "hello-err" in err.read_text(encoding="utf-8", errors="replace")):
            break
        time.sleep(0.2)
    assert "hello-out" in log.read_text(encoding="utf-8", errors="replace")
    assert "hello-err" in err.read_text(encoding="utf-8", errors="replace")


@pytest.mark.skipif(not sys.platform.startswith("win"), reason="仅 Windows 存在控制台窗口分配问题")
def test_demo_spawn_child_has_no_console_window(tmp_path):
    """子进程不得分配可见控制台窗口（否则验收/演示时弹黑窗，被关闭后服务随之退出）。"""
    log = tmp_path / "probe.out.log"
    err = tmp_path / "probe.err.log"
    child_code = ("import ctypes; k=ctypes.windll.kernel32; u=ctypes.windll.user32; "
                  "h=k.GetConsoleWindow(); "
                  "print('HWND=%d VISIBLE=%s' % (h, bool(h) and bool(u.IsWindowVisible(h))))")
    cmd = [sys.executable, str(SCRIPTS / "demo_spawn.py"), "--cwd", str(tmp_path),
           "--log", str(log), "--err", str(err), "--", sys.executable, "-c", child_code]
    res = subprocess.run(cmd, capture_output=True, text=True, timeout=30)
    assert res.returncode == 0, res.stderr
    deadline = time.monotonic() + 10
    while time.monotonic() < deadline and not (log.exists() and log.read_text(encoding="utf-8").strip()):
        time.sleep(0.2)
    assert log.read_text(encoding="utf-8").strip() == "HWND=0 VISIBLE=False"


# ----------------------------------------------------------------------
# 文档与清单一致性
# ----------------------------------------------------------------------
def test_deliverable_docs_exist():
    for rel in ("README.md", "CHANGELOG.md", "LICENSE", "THIRD_PARTY_NOTICES.md",
                "docs/F09-quickstart.md", "docs/F07-demo.md", "docs/F08-operations.md",
                ".github/workflows/test.yml", ".gitignore", ".gitattributes"):
        assert (PROJECT_ROOT / rel).is_file(), rel


def test_readme_relative_links_and_images_resolve():
    text = (PROJECT_ROOT / "README.md").read_text(encoding="utf-8")
    links = re.findall(r"\]\(([^)\s]+)\)", text)
    local = [l for l in links if not l.startswith(("http://", "https://", "#", "mailto:"))]
    assert local, "README 应包含指向 docs/ 等仓库内文档的链接"
    missing = [l for l in local if not (PROJECT_ROOT / l.split("#")[0]).exists()]
    assert missing == [], missing
    images = re.findall(r"!\[[^\]]*\]\(([^)\s]+)\)", text)
    assert len(images) >= 4
    assert all((PROJECT_ROOT / img).exists() for img in images), images


def test_quickstart_commands_match_scripts():
    text = (PROJECT_ROOT / "docs" / "F09-quickstart.md").read_text(encoding="utf-8")
    for marker in (".\\scripts\\setup.ps1", ".\\scripts\\start.ps1", ".\\scripts\\stop.ps1",
                   "-Port 8080", "config.demo_settings", "verify_bundle", "--recompute",
                   "DEMO_MODE_RESTRICTED", "var/demo"):
        assert marker in text, marker


def test_changelog_lists_formal_releases_and_sections():
    text = (PROJECT_ROOT / "CHANGELOG.md").read_text(encoding="utf-8")
    for marker in ("## [v3.1.1]", "## [v3.1.0]", "## [v3.0.0]",
                   "### Added", "### Changed", "### Fixed", "### Testing",
                   "### Known Limitations"):
        assert marker in text, marker
    assert text.index("## [v3.1.1]") < text.index("## [v3.1.0]") < text.index("## [v3.0.0]")
    assert "R01–R10" in text and "L01" in text and "926 passed" in text


def test_third_party_notices_covers_requirements():
    reqs = (PROJECT_ROOT / "requirements.txt").read_text(encoding="utf-8")
    names = [line.split("==")[0].split(">=")[0].strip().lower()
             for line in reqs.splitlines() if line.strip() and not line.startswith("#")]
    notices = (PROJECT_ROOT / "THIRD_PARTY_NOTICES.md").read_text(encoding="utf-8").lower()
    missing = [n for n in names if n and n not in notices]
    assert missing == [], missing


def test_ci_workflow_runs_audit_build_and_smoke():
    text = (PROJECT_ROOT / ".github" / "workflows" / "test.yml").read_text(encoding="utf-8")
    for marker in ("audit_release.py", "build_release.py", "smoke_release.py",
                   "demo_check.py", "config.demo_settings", "makemigrations --check",
                   "pip check"):
        assert marker in text, marker


def test_smoke_script_supports_explicit_live_l01():
    """L01 真实联网验收必须显式 --live 才执行，且覆盖 ANALYZE→快照→EXPORT→复算全链路。"""
    text = (SCRIPTS / "smoke_release.py").read_text(encoding="utf-8")
    for marker in ('"--live"', '"--live-token"', '"--live-repo"', '"--live-window"',
                   '"L01"', "verify_bundle", '"--recompute"', "l01_settings", "pipeline_worker",
                   "CheckNotRun", "瞬态网络错误"):
        assert marker in text, marker


def _load_smoke_module():
    import importlib.util
    spec = importlib.util.spec_from_file_location("smoke_release_mod", SCRIPTS / "smoke_release.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def test_smoke_evidence_subset_rerun_keeps_other_checks_same_package(tmp_path):
    """同一源码包上 --checks L01 复测：只替换 L01，保留既有 R01–R10 与 BUILD-* 记录。"""
    SR = _load_smoke_module()
    pkg = tmp_path / "PyRepoInsight-v9.9.9-source.zip"
    pkg.write_bytes(b"fake-zip-one")
    ev = tmp_path / "release-checks.json"
    sha = SR.RM.sha256_file(pkg)
    ev.write_text(json.dumps({
        "zip_sha256": sha,
        "checks": [
            {"id": "BUILD-AUDIT", "status": "PASS"},
            {"id": "R08", "status": "PASS", "actual": "old R08"},
            {"id": "L01", "status": "FAIL", "actual": "old L01"},
        ],
    }, ensure_ascii=False), encoding="utf-8")

    s = SR.Smoke(package=pkg, work=tmp_path / "w", evidence=ev, dev_db=None,
                 checks=["L01"], keep=True)
    s.record("L01", "PASS", "new L01")
    data = json.loads(ev.read_text(encoding="utf-8"))
    ids = {c["id"]: c for c in data["checks"]}
    assert ids["BUILD-AUDIT"]["status"] == "PASS"
    assert ids["R08"]["actual"] == "old R08"          # 未重跑的记录保留
    assert ids["L01"]["actual"] == "new L01"          # 重测项被替换
    assert [c["id"] for c in data["checks"]] == ["BUILD-AUDIT", "R08", "L01"]
    assert data["acceptance"]["summary"] == {"pass": 2, "fail": 0, "not_run": 0}

    # 全量运行（checks 含全部项）不保留旧 R*/L01 记录
    s2 = SR.Smoke(package=pkg, work=tmp_path / "w", evidence=ev, dev_db=None,
                  checks=list(SR.ALL_CHECKS), keep=True)
    s2.record("R01", "PASS", "new R01")
    data2 = json.loads(ev.read_text(encoding="utf-8"))
    ids2 = {c["id"]: c for c in data2["checks"]}
    assert "R08" not in ids2 and "L01" not in ids2
    assert ids2["R01"]["actual"] == "new R01"

    # 换了源码包（zip_sha256 不一致）：旧记录不保留
    pkg.write_bytes(b"fake-zip-two-different")
    s3 = SR.Smoke(package=pkg, work=tmp_path / "w", evidence=ev, dev_db=None,
                  checks=["L01"], keep=True)
    s3.record("L01", "PASS", "newer L01")
    data3 = json.loads(ev.read_text(encoding="utf-8"))
    ids3 = {c["id"]: c for c in data3["checks"]}
    assert "R01" not in ids3 and ids3["L01"]["actual"] == "newer L01"
    assert data3["zip_sha256"] == SR.RM.sha256_file(pkg)


def test_f09_docs_have_no_local_absolute_paths():
    for rel in ("README.md", "CHANGELOG.md", "THIRD_PARTY_NOTICES.md", "docs/F09-quickstart.md"):
        text = (PROJECT_ROOT / rel).read_text(encoding="utf-8")
        assert not re.search(r"[A-Za-z]:\\Users\\|[A-Za-z]:\\project\\", text), rel