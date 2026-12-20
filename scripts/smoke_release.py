"""F09.4 独立解包目录自动化验收（R01–R10，L01 可选）。

用法（Windows，装有 pwsh；在源码包内或仓库内均可）：
    python scripts/smoke_release.py --package dist/v3.0.0-rc.2/PyRepoInsight-v3.0.0-rc.2-source.zip
    python scripts/smoke_release.py --package <zip> --evidence <release-checks.json> --work <验收目录>
    python scripts/smoke_release.py --package <zip> --checks R01,R03,R04      # 只跑部分检查
    python scripts/smoke_release.py --package <zip> --live                     # 额外执行 L01 真实联网全链路（需 GITHUB_TOKEN）

流程：把源码 ZIP 解压到含空格与中文的独立目录（不在原工作区内），依次执行
R01 源码包完整性 -> R02 全新安装两次 -> R03 离线启动两次与八入口 -> R04 浏览与比较
-> R05 Web 导出与离线复算 -> R06 启停与异常 -> R07 数据库兼容 -> R08 全量回归
-> R09 发布可复现与问题包拒绝 -> R10 另一干净目录完整使用 -> L01 可选真实联网全链路
（仅显式 --live 且提供 GITHUB_TOKEN 时执行；未授权/无令牌记 NOT_RUN，已执行但失败记 FAIL）。

结果写入 --evidence（默认与 ZIP 同目录的 release-checks.json），并打印摘要；
全部 PASS（L01 允许 NOT_RUN）返回 0，否则返回 1。
证据文件只记录路径、摘要与计数，不包含任何凭据或本机敏感配置。
"""
from __future__ import annotations

import argparse
import http.cookiejar
import json
import locale
import os
import platform
import re
import shutil
import socket
import sqlite3
import subprocess
import sys
import tempfile
import time
import urllib.error
import urllib.parse
import urllib.request
import zipfile
from pathlib import Path

SCRIPTS_DIR = Path(__file__).resolve().parent
if str(SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_DIR))

import release_manifest as RM  # noqa: E402

ALL_CHECKS = ["R01", "R02", "R03", "R04", "R05", "R06", "R07", "R08", "R09", "R10", "L01"]
CHECK_NAMES = {
    "R01": "源码包完整性与解包",
    "R02": "全新安装（setup 两次，0011 迁移，五套夹具）",
    "R03": "离线启动两次与八入口",
    "R04": "浏览五套样例与多仓比较（含不兼容拒绝）",
    "R05": "Web 提交 EXPORT、下载与 verify_bundle --recompute",
    "R06": "启停与异常（端口占用、重复停止、重启保留历史）",
    "R07": "数据库兼容（0010 旧库副本升级 + 空库从零迁移）",
    "R08": "全量回归（pytest + check + makemigrations --check）",
    "R09": "发布可复现与问题包拒绝",
    "R10": "另一干净目录完整使用（setup/start/浏览/比较/导出/停止）",
    "L01": "真实联网 ANALYZE 全链路（Web 提交 → GitHub API/Git → 11 阶段 → 快照可见 → EXPORT → 复算）",
}
CHECK_EXPECT = {
    "R01": "解包目录逐文件大小与 SHA-256 匹配清单；无敏感/运行期文件；SHA256SUMS 一致",
    "R02": "连续两次 setup 退出 0；迁移到 0011；五套夹具各 1 个快照；第二次复用；开发库不变",
    "R03": "无 Token 启动成功；/ 与 /app/ 八入口 200；CSS/JS 本地加载；重复启动不产生额外进程",
    "R04": "alpha/beta/gamma/empty/partial 均可浏览且标注 FIXTURE；alpha+beta 可比两行；gamma 组合 409",
    "R05": "任务 SUCCESS；下载摘要匹配；verify_bundle --recompute 退出 0；篡改 CSV 后非零且原包可用",
    "R06": "端口被占用时拒绝且不误杀；未运行时 stop 返回 0；重复停止安全；重启后历史保留",
    "R07": "旧库副本 0010→0011 后关键表行数不变；空库从零迁移到 0011；开发库 SHA-256 不变",
    "R08": "pytest 零失败且通过数不低于 643；check 0 issues；makemigrations --check 无漂移",
    "R09": "同一文件集重建 ZIP 与原包字节一致；缺失迁移/缺失夹具/注入假密钥的副本被拒绝且不泄露值",
    "R10": "另一干净目录按 README 命令完成安装、启动、浏览、比较、导出与停止",
    "L01": "显式提供 --live（及环境变量 GITHUB_TOKEN）时在隔离库执行真实联网全链路；未授权/无令牌记 NOT_RUN；已执行但失败记 FAIL",
}
BASELINE_PASSED = 643


# ----------------------------------------------------------------------
# 基础工具
# ----------------------------------------------------------------------
class CheckFail(Exception):
    def __init__(self, actual: str, failure: str, evidence: str = ""):
        super().__init__(failure)
        self.actual = actual
        self.failure = failure
        self.evidence = evidence


class CheckNotRun(CheckFail):
    """可选检查因未获授权/缺少前置条件而未执行：仅此类记为 NOT_RUN。

    已实际执行但未通过的检查一律用 CheckFail（记 FAIL，汇总返回非零），
    不得以 NOT_RUN 掩盖真实失败。
    """


def require(cond: bool, actual: str, failure: str, evidence: str = "") -> None:
    if not cond:
        raise CheckFail(actual, failure, evidence)


def decode(data: bytes) -> str:
    if not data:
        return ""
    for enc in ("utf-8", locale.getpreferredencoding(False) or "utf-8", "gbk", "cp437"):
        try:
            return data.decode(enc)
        except (UnicodeDecodeError, LookupError):
            continue
    return data.decode("utf-8", "replace")


def clean_env(extra: dict | None = None) -> dict:
    env = dict(os.environ)
    env.pop("GITHUB_TOKEN", None)
    env.pop("GH_TOKEN", None)
    env["PYTHONIOENCODING"] = "utf-8"
    env["PYTHONUTF8"] = "1"
    if extra:
        env.update(extra)
    return env


class RunResult:
    def __init__(self, rc: int, out: str, err: str):
        self.rc = rc
        self.out = out
        self.err = err

    @property
    def tail(self) -> str:
        text = (self.out or "") + "\n" + (self.err or "")
        return text.strip()[-1200:]


def run(cmd, cwd=None, env=None, timeout=900) -> RunResult:
    proc = subprocess.run(
        [str(c) for c in cmd], cwd=str(cwd) if cwd else None, env=env,
        stdin=subprocess.DEVNULL, capture_output=True, timeout=timeout)
    return RunResult(proc.returncode, decode(proc.stdout), decode(proc.stderr))


def free_port(start: int = 18000) -> int:
    for port in range(start, start + 400):
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
            try:
                sock.bind(("127.0.0.1", port))
                return port
            except OSError:
                continue
    raise RuntimeError("找不到可用端口")


class Response:
    def __init__(self, status: int, body: bytes, headers: dict, url: str):
        self.status = status
        self.body = body
        self.headers = headers
        self.url = url

    @property
    def text(self) -> str:
        return decode(self.body)


class Web:
    def __init__(self, base: str):
        self.base = base.rstrip("/")
        self.jar = http.cookiejar.CookieJar()
        self.opener = urllib.request.build_opener(
            urllib.request.HTTPCookieProcessor(self.jar))

    def _do(self, method: str, path: str, data=None, timeout: int = 30) -> Response:
        url = path if path.startswith("http") else self.base + path
        body = None
        if data is not None:
            body = urllib.parse.urlencode(data).encode("utf-8")
        req = urllib.request.Request(url, data=body, method=method)
        if body is not None:
            req.add_header("Referer", self.base + path)
            req.add_header("Content-Type", "application/x-www-form-urlencoded")
        try:
            with self.opener.open(req, timeout=timeout) as resp:
                return Response(resp.status, resp.read(), dict(resp.headers), resp.geturl())
        except urllib.error.HTTPError as exc:
            return Response(exc.code, exc.read(), dict(exc.headers), exc.geturl())

    def get(self, path: str, timeout: int = 30) -> Response:
        return self._do("GET", path, None, timeout)

    def post(self, path: str, data: dict, timeout: int = 30) -> Response:
        return self._do("POST", path, data, timeout)


def csrf_token(html: str) -> str:
    match = re.search(r'name="csrfmiddlewaretoken" value="([^"]+)"', html)
    if not match:
        raise CheckFail("页面中未找到 csrfmiddlewaretoken", "无法获取 CSRF 令牌")
    return match.group(1)


def utc_now() -> str:
    return time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())


# ----------------------------------------------------------------------
# 验收上下文
# ----------------------------------------------------------------------
class Smoke:
    def __init__(self, package: Path, work: Path, evidence: Path, dev_db: Path | None,
                 checks: list[str], keep: bool, live_token: str = "",
                 live_enabled: bool = False,
                 live_repo: str = "pallets/markupsafe",
                 live_window: tuple[str, str] = ("2024-01-01T00:00:00Z", "2024-04-01T00:00:00Z")):
        self.package = package.resolve()
        self.version = self._detect_version()
        self.work = work.resolve()
        self.evidence = evidence.resolve()
        self.dev_db = dev_db.resolve() if dev_db else None
        self.dev_db_sha_before = RM.sha256_file(self.dev_db) if self.dev_db and self.dev_db.is_file() else ""
        self.checks = checks
        self.keep = keep
        self.live_token = live_token
        self.live_enabled = live_enabled
        self.live_repo = live_repo.strip().lower()
        self.live_window = live_window
        self.pwsh = shutil.which("pwsh") or shutil.which("powershell") or "powershell"
        self.extract: Path | None = None
        self.web: Web | None = None
        self.port = 0
        self.clean_port = 0
        self.snapshots: dict[str, str] = {}
        self.results: list[dict] = []
        self.started_roots: list[Path] = []
        self.env_info = {
            "os": f"{platform.system()} {platform.release()} ({platform.version()})",
            "python": platform.python_version(),
            "powershell": Path(self.pwsh).name,
            "host": platform.node(),
            "work_dir": str(self.work),
            "baseline_pytest_passed": BASELINE_PASSED,
        }

    # -- 基础 ------------------------------------------------------------
    def _detect_version(self) -> str:
        name = self.package.name
        match = re.match(r"^PyRepoInsight-(.+)-source\.zip$", name)
        return match.group(1) if match else RM.DEFAULT_VERSION

    def ps(self, script: str, *args, cwd: Path, env: dict | None = None,
           timeout: int = 600) -> RunResult:
        return run([self.pwsh, "-NoProfile", "-ExecutionPolicy", "Bypass", "-File",
                    str(Path(cwd) / "scripts" / script), *args],
                   cwd=cwd, env=env or clean_env(), timeout=timeout)

    def venv_python(self, root: Path) -> Path:
        cand = root / ".venv" / "Scripts" / "python.exe"
        return cand if cand.is_file() else root / ".venv" / "bin" / "python"

    def demo_check(self, root: Path) -> dict:
        py = self.venv_python(root)
        require(py.is_file(), str(py), "虚拟环境不存在，无法执行演示环境自检")
        res = run([py, "scripts/demo_check.py"], cwd=root,
                  env=clean_env({"DJANGO_SETTINGS_MODULE": "config.demo_settings"}), timeout=120)
        require(res.rc == 0, f"demo_check 退出码 {res.rc}: {res.tail}", "演示环境自检未通过")
        return json.loads(res.out.strip().splitlines()[-1])

    def refresh_snapshots(self, root: Path) -> None:
        check = self.demo_check(root)
        self.snapshots = {s["repository"]: s["snapshot_id"] for s in check["snapshots"]}

    def python_processes(self, root: Path) -> list[tuple[str, str]]:
        code = ("Get-CimInstance Win32_Process -Filter \"Name='python.exe'\" | "
                "Where-Object { $_.CommandLine -and $_.CommandLine.Contains($env:SMOKE_ROOT) } | "
                "ForEach-Object { '{0}|{1}' -f $_.ProcessId, $_.CommandLine }")
        res = run([self.pwsh, "-NoProfile", "-Command", code],
                  env=clean_env({"SMOKE_ROOT": str(Path(root).resolve())}), timeout=90)
        procs = []
        for line in res.out.splitlines():
            if "|" in line:
                pid, cmd = line.split("|", 1)
                procs.append((pid.strip(), cmd.strip()))
        return procs

    def submit_job(self, web: Web, kind: str, request_id: str, **fields) -> tuple[str, Response]:
        page = web.get("/app/jobs/")
        require(page.status == 200, f"GET /app/jobs/ -> {page.status}", "任务页不可访问")
        data = {"csrfmiddlewaretoken": csrf_token(page.text), "kind": kind,
                "request_id": request_id}
        data.update(fields)
        resp = web.post("/app/jobs/", data)
        match = re.search(r"/app/jobs/([0-9a-f\-]{36})/", resp.url)
        return (match.group(1) if match else ""), resp

    def wait_job(self, web: Web, job_id: str, timeout: float = 120.0) -> dict:
        deadline = time.time() + timeout
        last = None
        while time.time() < deadline:
            res = web.get(f"/app/jobs/{job_id}/status/")
            env = json.loads(res.text)
            if env.get("error"):
                raise CheckFail(f"状态接口返回错误: {env['error']}", "任务状态查询失败")
            last = env["data"]
            if last["state"] in ("SUCCESS", "FAILED", "PARTIAL", "INTERRUPTED"):
                return last
            time.sleep(1.0)
        raise CheckFail(f"等待超时: {json.dumps(last, ensure_ascii=False)[:300]}", "任务未在限定时间内结束")

    def stop_all(self, root: Path) -> None:
        if not (root / "scripts" / "stop.ps1").is_file():
            return
        try:
            self.ps("stop.ps1", cwd=root, timeout=90)
        except Exception:  # noqa: BLE001 - 清理阶段不掩盖主错误
            pass

    # -- 证据 ------------------------------------------------------------
    def record(self, cid: str, status: str, actual: str, failure: str = "", evidence: str = "") -> None:
        item = {
            "id": cid,
            "name": CHECK_NAMES.get(cid, cid),
            "status": status,
            "expected": CHECK_EXPECT.get(cid, ""),
            "actual": actual,
            "evidence": evidence,
            "failure_reason": failure,
            "environment": self.env_info["os"],
            "input_version": self.version,
        }
        self.results = [r for r in self.results if r["id"] != cid] + [item]
        self.results.sort(key=lambda r: ALL_CHECKS.index(r["id"]) if r["id"] in ALL_CHECKS else 99)
        self.write_evidence()

    def write_evidence(self) -> None:
        """写入 release-checks.json。

        合并规则：BUILD-* 记录始终保留；对**同一源码包**（zip_sha256 一致）做子集复测（如 --checks L01）时，
        本次未重跑的既有 R01–R10 记录原样保留，只替换本次执行的检查项，避免复测单项冲掉已完成的全量记录。
        全量运行（--checks 为全部项）或换了源码包时，旧 R*/L01 记录不保留。
        """
        record = {}
        if self.evidence.is_file():
            try:
                record = json.loads(self.evidence.read_text(encoding="utf-8"))
            except (OSError, json.JSONDecodeError):
                record = {}
        pkg_sha = RM.sha256_file(self.package)
        same_package = record.get("zip_sha256") == pkg_sha
        build_checks = []
        kept_checks = []
        for c in record.get("checks", []):
            cid = c.get("id", "")
            if cid.startswith("BUILD-"):
                c = dict(c)
                c.setdefault("evidence", str(self.evidence))
                c.setdefault("failure_reason", "")
                c.setdefault("environment", "local build")
                c.setdefault("input_version", self.version)
                build_checks.append(c)
            elif same_package and cid not in self.checks:
                # 同一源码包的子集复测：保留本次未重跑的既有记录
                kept_checks.append(c)
        checks = build_checks + kept_checks + self.results
        checks.sort(key=lambda r: (0 if r["id"].startswith("BUILD-") else 1,
                                   ALL_CHECKS.index(r["id"]) if r["id"] in ALL_CHECKS else 99))
        non_build = [r for r in checks if not r["id"].startswith("BUILD-")]
        summary = {"pass": sum(1 for r in non_build if r["status"] == "PASS"),
                   "fail": sum(1 for r in non_build if r["status"] == "FAIL"),
                   "not_run": sum(1 for r in non_build if r["status"] == "NOT_RUN")}
        record.update({
            "schema": "release-checks-1",
            "version": self.version,
            "package": self.package.name,
            "zip_sha256": record.get("zip_sha256", pkg_sha) if same_package else pkg_sha,
            "zip_bytes": self.package.stat().st_size,
            "environment": self.env_info,
            "run_at_utc": utc_now(),
            "checks": checks,
            "acceptance": {"summary": summary, "ran_checks": self.checks,
                           "work_dir": str(self.work)},
        })
        self.evidence.parent.mkdir(parents=True, exist_ok=True)
        self.evidence.write_text(json.dumps(record, ensure_ascii=False, indent=2) + "\n",
                                 encoding="utf-8")

    # -- R01 ---------------------------------------------------------------
    def r01(self) -> tuple[str, str]:
        pkg = self.package
        require(pkg.is_file(), f"包不存在: {pkg}", "源码包缺失")
        zip_sha = RM.sha256_file(pkg)
        sums = pkg.parent / "SHA256SUMS"
        require(sums.is_file(), "缺少 SHA256SUMS", "包外摘要缺失")
        sums_text = sums.read_text(encoding="utf-8")
        require(zip_sha in sums_text and pkg.name in sums_text,
                f"SHA256SUMS 与包不一致: {sums_text.strip()[:120]}", "包外摘要不匹配")

        with zipfile.ZipFile(pkg) as zf:
            infos = zf.infolist()
            names = [i.filename for i in infos]
            require(len(names) == len(set(names)), f"重复条目 {len(names) - len(set(names))} 个",
                    "ZIP 内存在重复条目")
            prefixes = {n.split("/")[0] for n in names}
            require(len(prefixes) == 1, f"顶层前缀不唯一: {sorted(prefixes)[:3]}", "ZIP 结构异常")
            for n in names:
                require(".." not in n.split("/") and not n.startswith("/") and ":" not in n,
                        f"可疑路径: {n}", "ZIP 含越界路径")
            dest = self.work / f"PyRepoInsight 验收 解包 {self.version}"
            if dest.exists():
                shutil.rmtree(dest)
            dest.mkdir(parents=True)
            for info in infos:
                rel = info.filename.split("/", 1)[1]
                if not rel:
                    continue
                target = dest / rel
                target.parent.mkdir(parents=True, exist_ok=True)
                target.write_bytes(zf.read(info))
        self.extract = dest

        manifest_path = dest / RM.MANIFEST_NAME
        require(manifest_path.is_file(), "解包后缺少 RELEASE-MANIFEST.json", "缺少包内清单")
        manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
        require(manifest.get("schema") == RM.RELEASE_SCHEMA and manifest.get("version") == self.version,
                f"清单 schema/version 不匹配: {manifest.get('schema')} {manifest.get('version')}",
                "包内清单元信息异常")
        listed = {e["path"]: e for e in manifest["files"]}
        actual = {p.relative_to(dest).as_posix() for p in dest.rglob("*") if p.is_file()}
        missing = sorted(set(listed) - actual)
        extra = sorted(actual - set(listed) - {RM.MANIFEST_NAME})
        require(not missing, f"缺失 {len(missing)} 个: {missing[:5]}", "清单列出的文件缺失")
        require(not extra, f"多余 {len(extra)} 个: {extra[:5]}", "解包目录存在清单外文件")
        bad = [rel for rel, e in listed.items()
               if (dest / rel).stat().st_size != e["bytes"] or RM.sha256_file(dest / rel) != e["sha256"]]
        require(not bad, f"大小或摘要不符 {len(bad)} 个: {bad[:5]}", "文件与清单不一致")
        require(RM.sha256_bytes(RM.canonical_json(manifest["files"])) == manifest.get("manifest_digest"),
                "manifest_digest 与文件列表不一致", "清单自摘要不符")
        forbidden = [f for f in actual
                     if f.endswith((".sqlite3", ".sqlite", ".db", ".zip", ".log", ".pyc"))
                     or f.startswith(".venv/") or f.startswith(".git/") or "/__pycache__/" in f
                     or f.endswith(".env") or "/.env" in f]
        require(not forbidden, f"含运行期或敏感文件: {forbidden[:5]}", "包内存在禁止发布文件")
        findings = RM.scan_suspicious(dest, sorted(actual))
        require(not findings, f"疑似敏感命中 {len(findings)} 处: {findings[:3]}", "包内存在疑似敏感内容")
        actual_text = (f"解包至含空格与中文路径；{len(listed)} 个文件逐项匹配（字节数与 SHA-256）；"
                       f"无清单外文件；无敏感/运行期文件；ZIP SHA-256={zip_sha[:16]}…")
        return actual_text, str(dest)

    # -- R02 ---------------------------------------------------------------
    def r02(self) -> tuple[str, str]:
        dest = self.extract
        env = clean_env()
        first = self.ps("setup.ps1", cwd=dest, env=env, timeout=900)
        require(first.rc == 0, f"第一次 setup.ps1 退出码 {first.rc}: {first.tail}", "首次安装失败", str(dest))
        check1 = self.demo_check(dest)
        require(check1.get("ok") and check1.get("latest_migration") == "0011_f08_snapshots_jobs"
                and len(check1.get("snapshots", [])) == 5,
                f"demo_check: {json.dumps(check1, ensure_ascii=False)[:300]}",
                "首次安装后迁移或夹具未就绪")
        second = self.ps("setup.ps1", cwd=dest, env=env, timeout=900)
        require(second.rc == 0, f"第二次 setup.ps1 退出码 {second.rc}: {second.tail}", "重复安装失败")
        reused = second.out.count("已存在（复用）")
        require(reused == 5, f"第二次 setup 输出中“已存在（复用）”出现 {reused} 次（期望 5）",
                "重复安装未按预期复用夹具")
        check2 = self.demo_check(dest)
        require(len(check2.get("snapshots", [])) == 5 and check2.get("ok"),
                f"第二次后快照数 {len(check2.get('snapshots', []))}", "重复安装产生了重复快照")
        dev_note = "未提供开发库，跳过对比"
        if self.dev_db and self.dev_db.is_file():
            require(RM.sha256_file(self.dev_db) == self.dev_db_sha_before,
                    "开发库 qwerty.sqlite3 在安装过程中被修改", "原始数据库被改动")
            dev_note = "开发库 SHA-256 前后一致"
        self.refresh_snapshots(dest)
        actual = (f"两次 setup 均退出 0；迁移 {check2['latest_migration']}；五套夹具各 1 个快照"
                  f"（第二次复用 5 套）；{dev_note}")
        return actual, f"{dest}\\var\\demo"

    # -- R03 ---------------------------------------------------------------
    def r03(self) -> tuple[str, str]:
        dest = self.extract
        env = clean_env({"GITHUB_TOKEN": "smoke-dummy-token-must-not-leak",
                         "GH_TOKEN": "smoke-dummy-token-must-not-leak"})
        self.port = free_port(18000)
        res = self.ps("start.ps1", "-Port", str(self.port), cwd=dest, env=env, timeout=240)
        require(res.rc == 0, f"start.ps1 退出码 {res.rc}: {res.tail}", "首次启动失败", str(dest))
        self.started_roots.append(dest)
        self.web = Web(f"http://127.0.0.1:{self.port}")
        root = self.web.get("/")
        require(root.status == 200, f"GET / -> {root.status}", "旧版首页不可访问")
        app = self.web.get("/app/")
        require(app.status == 200, f"GET /app/ -> {app.status}", "操作台不可访问")
        alpha = self.snapshots["fixture/alpha"]
        entries = {
            "overview": "/app/", "repos": "/app/repos/", "jobs": "/app/jobs/",
            "compare": "/app/compare/",
            "edges": f"/app/snapshots/{alpha}/edges/",
            "changes": f"/app/snapshots/{alpha}/changes/",
            "research": f"/app/snapshots/{alpha}/research/",
            "exports": f"/app/snapshots/{alpha}/exports/",
        }
        statuses = {}
        for key, path in entries.items():
            resp = self.web.get(path)
            statuses[key] = resp.status
            require(resp.status == 200, f"{key} {path} -> {resp.status}", f"入口 {key} 不可访问")
        css = self.web.get("/static/app.css")
        js = self.web.get("/static/app.js")
        require(css.status == 200 and js.status == 200 and len(css.body) > 1000 and len(js.body) > 1000,
                f"css={css.status}/{len(css.body)} js={js.status}/{len(js.body)}", "本地静态资源未加载")
        html = app.text
        require('/static/app.css' in html and '/static/app.js' in html,
                "页面未引用本地 /static 资源", "静态资源引用异常")
        require(not re.search(r'(?:src|href)="https?://', html),
                "页面存在外链资源", "页面引用外部资源（非离线）")

        before = self.python_processes(dest)
        res2 = self.ps("start.ps1", "-Port", str(self.port), cwd=dest, env=env, timeout=120)
        require(res2.rc == 0 and "已在运行" in res2.out,
                f"重复启动退出码 {res2.rc}: {res2.tail}", "重复启动未返回幂等结果")
        after = self.python_processes(dest)
        require(sorted(before) == sorted(after),
                f"进程列表变化: {len(before)} -> {len(after)}", "重复启动产生了额外进程")
        runserver = [p for p in after if "runserver" in p[1]]
        worker = [p for p in after if "pipeline_worker" in p[1]]
        require(1 <= len(runserver) <= 2 and 1 <= len(worker) <= 2,
                f"runserver 进程 {len(runserver)} 个，worker 进程 {len(worker)} 个", "进程数量异常")
        actual = (f"端口 {self.port}：/ 与 /app/ 八入口均 200 {statuses}；CSS/JS 本地加载且无外链；"
                  f"重复启动返回“已在运行”（退出 0），进程数不变（Web {len(runserver)} / worker {len(worker)}）")
        return actual, f"{dest}\\var\\demo\\logs"

    # -- R04 ---------------------------------------------------------------
    def r04(self) -> tuple[str, str]:
        web = self.web
        require(web is not None, "服务未启动", "前置 R03 未通过")
        for repo in ("fixture/alpha", "fixture/beta", "fixture/gamma", "fixture/empty", "fixture/partial"):
            sid = self.snapshots[repo]
            resp = web.get(f"/app/snapshots/{sid}/")
            require(resp.status == 200 and repo.split("/")[1] in resp.text,
                    f"{repo} -> {resp.status}", f"{repo} 无法浏览")
            require("FIXTURE" in resp.text, f"{repo} 页面未见 FIXTURE 标记", f"{repo} 未标注夹具来源")
        alpha, beta, gamma = (self.snapshots["fixture/alpha"], self.snapshots["fixture/beta"],
                              self.snapshots["fixture/gamma"])
        empty, partial = self.snapshots["fixture/empty"], self.snapshots["fixture/partial"]
        ok = web.get(f"/app/compare/?snapshot={alpha}&snapshot={beta}")
        require(ok.status == 200 and "比较结果" in ok.text and "fixture/alpha" in ok.text
                and "fixture/beta" in ok.text, f"alpha+beta -> {ok.status}",
                "同窗口双仓比较未返回结果")
        require(re.search(r"参与快照数</div><div>\s*2\s*</div>", ok.text) is not None,
                "比较结果未显示 2 个参与快照", "比较行数不符")
        bad = web.get(f"/app/compare/?snapshot={alpha}&snapshot={gamma}")
        require(bad.status == 409 and "error-box" in bad.text and "INCOMPATIBLE" in bad.text,
                f"alpha+gamma -> {bad.status}", "不兼容组合未被拒绝（应 409 + 原因）")
        # 研究页：normal 样例可查看但按原样标注“主统计未获批”；empty / partial 缺 research 区块 -> 409 明确提示
        research = web.get(f"/app/snapshots/{alpha}/research/")
        require(research.status == 200 and "主统计未获批" in research.text
                and "RQ2 · 指标有效率" in research.text,
                f"alpha research -> {research.status}（未获批={'主统计未获批' in research.text}）",
                "正常样例研究页未按原样展示主统计未获批与 RQ2 区块")
        empty_page = web.get(f"/app/snapshots/{empty}/research/")
        require(empty_page.status == 409 and "REPORT_UNAVAILABLE" in empty_page.text,
                f"empty research -> {empty_page.status}", "空数据快照研究页未给出明确的不可用提示")
        partial_page = web.get(f"/app/snapshots/{partial}/research/")
        require(partial_page.status == 409 and "REPORT_UNAVAILABLE" in partial_page.text,
                f"partial research -> {partial_page.status}", "不完整快照研究页未给出明确的不可用提示")
        empty_edges = web.get(f"/app/snapshots/{empty}/edges/")
        require(empty_edges.status == 200 and "没有匹配的关联边" in empty_edges.text,
                f"empty edges -> {empty_edges.status}", "空数据快照关联边页未展示空态")
        actual = ("alpha/beta/gamma/empty/partial 五个快照页均 200 且标注 FIXTURE；alpha+beta 比较 200、"
                  "参与快照数 2；alpha 研究页 200 且按原样展示“主统计未获批”与 RQ2 不可用；alpha+gamma 返回 409"
                  "（含 INCOMPATIBLE 原因）；empty/partial 研究页 409（REPORT_UNAVAILABLE），empty 关联边页 200 空态")
        return actual, f"/app/compare/ 与 /app/snapshots/<id>/（端口 {self.port}）"

    # -- R05 ---------------------------------------------------------------
    def r05(self) -> tuple[str, str]:
        web = self.web
        require(web is not None, "服务未启动", "前置 R03 未通过")
        dest = self.extract
        alpha = self.snapshots["fixture/alpha"]
        request_id = f"smoke-r05-{int(time.time())}"
        job_id, resp = self.submit_job(web, "EXPORT", request_id, snapshot_id=alpha)
        require(bool(job_id) and resp.status in (200, 302), f"提交 EXPORT -> {resp.status}",
                "提交导出任务失败")
        job = self.wait_job(web, job_id)
        require(job["state"] == "SUCCESS", f"任务终态 {job['state']}: {job.get('error')}",
                "EXPORT 任务未成功", str(job_id))
        bundle = (job.get("result") or {}).get("bundle") or {}
        require(bundle.get("sha256"), f"任务结果缺少 bundle 摘要: {job.get('result')}",
                "EXPORT 未产生交付包")

        page = web.get(f"/app/snapshots/{alpha}/exports/")
        require(page.status == 200, f"exports 页 -> {page.status}", "导出页不可访问")
        links = re.findall(r'href="(/app/snapshots/[0-9a-f\-]{36}/artifacts/[0-9a-f\-]{36}/)"[^>]*>\s*↓ 下载 ZIP', page.text)
        require(links, "导出页未找到交付包下载链接", "导出页缺少 ZIP 下载链接")
        dl = web.get(links[-1])
        require(dl.status == 200, f"下载 -> {dl.status}", "交付包下载失败")
        got_sha = RM.sha256_bytes(dl.body)
        require(got_sha == bundle["sha256"] == dl.headers.get("X-Sha256"),
                f"下载摘要 {got_sha[:12]} / 头 {str(dl.headers.get('X-Sha256'))[:12]} / 任务 {bundle['sha256'][:12]}",
                "下载摘要与任务结果不一致")
        out_dir = self.work / "r05-export"
        out_dir.mkdir(parents=True, exist_ok=True)
        zip_path = out_dir / f"bundle-{job_id[:8]}.zip"
        zip_path.write_bytes(dl.body)

        py = self.venv_python(dest)
        env = clean_env({"DJANGO_SETTINGS_MODULE": "config.demo_settings"})
        verify = run([py, "manage.py", "verify_bundle", str(zip_path), "--recompute"],
                     cwd=dest, env=env, timeout=300)
        require(verify.rc == 0 and "OK" in verify.out,
                f"verify_bundle 退出码 {verify.rc}: {verify.tail}", "离线复算未通过")

        tampered = out_dir / f"bundle-{job_id[:8]}-tampered.zip"
        with zipfile.ZipFile(zip_path) as src_zip, zipfile.ZipFile(tampered, "w", zipfile.ZIP_DEFLATED) as dst_zip:
            changed = False
            for info in src_zip.infolist():
                data = src_zip.read(info)
                if not changed and info.filename.endswith(".csv"):
                    data = data + b"\nTAMPER,1,2,3\n"
                    changed = True
                dst_zip.writestr(info, data)
        require(changed, "交付包内未找到 CSV 条目", "无法构造篡改副本")
        bad_verify = run([py, "manage.py", "verify_bundle", str(tampered), "--recompute"],
                         cwd=dest, env=env, timeout=300)
        require(bad_verify.rc != 0, "篡改 CSV 的副本仍校验通过", "篡改副本未被拒绝")
        again = run([py, "manage.py", "verify_bundle", str(zip_path), "--recompute"],
                    cwd=dest, env=env, timeout=300)
        require(again.rc == 0, "原包复验失败", "原交付包不可用")
        actual = (f"Web 提交 EXPORT（任务 {job_id}）→ worker 执行 SUCCESS；下载 {len(dl.body)} 字节，"
                  f"摘要 {got_sha[:16]}… 与任务/响应头一致；verify_bundle --recompute 退出 0；"
                  f"追加篡改 CSV 后退出 {bad_verify.rc}（{bad_verify.err.strip().splitlines()[0][:60] if bad_verify.err.strip() else '非零'}），"
                  f"原包复验仍退出 0")
        return actual, str(out_dir)

    # -- R06 ---------------------------------------------------------------
    def r06(self) -> tuple[str, str]:
        dest = self.extract
        env = clean_env()
        # 1) 先停止 R03 启动的服务，确认无残留进程
        self.ps("stop.ps1", cwd=dest, env=env, timeout=120)
        self.web = None
        stopped = self.python_processes(dest)
        require(not stopped, f"停止后仍有进程: {stopped[:2]}", "停止后残留进程")

        # 2) 端口被其他进程占用：拒绝启动、给出占用提示、不误杀占用者、不留半启动进程
        busy_port = free_port(self.port + 1)
        listener = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        listener.bind(("127.0.0.1", busy_port))
        listener.listen(1)
        try:
            res = self.ps("start.ps1", "-Port", str(busy_port), cwd=dest, env=env, timeout=120)
            require(res.rc != 0, f"端口被占用时 start.ps1 退出码 {res.rc}: {res.tail}",
                    "端口冲突未被拒绝")
            require("占用" in (res.out + res.err), f"未见端口占用提示: {res.tail[:200]}", "端口冲突提示缺失")
            half = self.python_processes(dest)
            require(not half, f"启动失败后仍有进程: {half[:2]}", "端口冲突后残留半启动进程")
            probe = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
            try:
                probe.settimeout(2)
                probe.connect(("127.0.0.1", busy_port))
                still_bound = True
            except OSError:
                still_bound = False
            finally:
                probe.close()
            require(still_bound, "占用端口的进程被结束", "误杀了无关进程")
        finally:
            listener.close()

        # 3) 未运行状态下 stop 幂等
        idle_stop = self.ps("stop.ps1", cwd=dest, env=env, timeout=120)
        require(idle_stop.rc == 0, f"未运行时 stop.ps1 退出码 {idle_stop.rc}: {idle_stop.tail}",
                "未运行时停止失败")
        # 4) 重启，任务历史与快照仍在
        res3 = self.ps("start.ps1", "-Port", str(self.port), cwd=dest, env=env, timeout=240)
        require(res3.rc == 0, f"重启 start.ps1 退出码 {res3.rc}: {res3.tail}", "停止后重启失败")
        web = Web(f"http://127.0.0.1:{self.port}")
        require(web.get("/app/").status == 200, "重启后 /app/ 不可访问", "重启后服务不可用")
        jobs_page = web.get("/app/jobs/")
        require(jobs_page.status == 200 and "EXPORT" in jobs_page.text,
                f"重启后任务列表 -> {jobs_page.status}", "重启后历史任务丢失")
        check = self.demo_check(dest)
        require(len(check["snapshots"]) == 5, f"重启后快照数 {len(check['snapshots'])}", "重启后快照丢失")
        # 5) 停止 + 重复停止，确认无残留
        self.ps("stop.ps1", cwd=dest, env=env, timeout=120)
        stop2 = self.ps("stop.ps1", cwd=dest, env=env, timeout=120)
        require(stop2.rc == 0, f"重复 stop.ps1 退出码 {stop2.rc}: {stop2.tail}", "重复停止失败")
        leftover = self.python_processes(dest)
        require(not leftover, f"停止后仍有进程: {leftover[:2]}", "停止后残留进程")
        actual = (f"停止 R03 服务后无残留进程；端口 {busy_port} 被无关进程占用时 start 退出 {res.rc}、"
                  f"提示端口占用、不误杀占用者且不留半启动进程；未运行时 stop 退出 0；"
                  f"重启后 /app/ 与任务历史（EXPORT）、5 个快照仍在；再次停止与重复 stop 均退出 0 且无残留")
        return actual, str(dest / "var" / "demo" / "runtime")

    # -- R07 ---------------------------------------------------------------
    def r07(self) -> tuple[str, str]:
        dest = self.extract
        py = self.venv_python(dest)
        work = self.work / "r07-db"
        work.mkdir(parents=True, exist_ok=True)

        # (a) 空库从零迁移
        empty_db = work / "empty.sqlite3"
        settings_a = work / "r07_empty_settings.py"
        settings_a.write_text(
            "from config.demo_settings import *  # noqa\n"
            f"DATABASES = {{'default': {{'ENGINE': 'django.db.backends.sqlite3', 'NAME': r'{empty_db}'}}}}\n",
            encoding="utf-8")
        env_a = clean_env({"DJANGO_SETTINGS_MODULE": "r07_empty_settings", "PYTHONPATH": f"{work}{os.pathsep}{dest}"})
        mig_a = run([py, "manage.py", "migrate", "--noinput"], cwd=dest, env=env_a, timeout=300)
        require(mig_a.rc == 0, f"空库 migrate 退出码 {mig_a.rc}: {mig_a.tail}", "空库迁移失败")
        with sqlite3.connect(empty_db) as conn:
            applied = [r[0] for r in conn.execute(
                "SELECT name FROM django_migrations WHERE app='analysis' ORDER BY name")]
        require(applied and applied[-1] == "0011_f08_snapshots_jobs" and applied[0] == "0001_initial",
                f"空库迁移记录: {applied[:2]}..{applied[-1:] if applied else []}", "空库迁移不完整")

        # (b) 旧库（0010）副本升级
        detail = "空库 0001→0011 通过"
        if self.dev_db and self.dev_db.is_file():
            old_copy = work / "old_copy.sqlite3"
            shutil.copyfile(self.dev_db, old_copy)
            with sqlite3.connect(old_copy) as conn:
                before_applied = [r[0] for r in conn.execute(
                    "SELECT name FROM django_migrations WHERE app='analysis' ORDER BY name")]
                tables = [r[0] for r in conn.execute(
                    "SELECT name FROM sqlite_master WHERE type='table' AND name LIKE 'analysis_%' ORDER BY name")]
                before_counts = {t: conn.execute(f'SELECT COUNT(*) FROM "{t}"').fetchone()[0] for t in tables}
            if before_applied and before_applied[-1] == "0011_f08_snapshots_jobs":
                detail += f"；开发库副本已在 0011，无法验证 0010 升级（原库迁移记录 {len(before_applied)} 条）"
            else:
                settings_b = work / "r07_old_settings.py"
                settings_b.write_text(
                    "from config.demo_settings import *  # noqa\n"
                    f"DATABASES = {{'default': {{'ENGINE': 'django.db.backends.sqlite3', 'NAME': r'{old_copy}'}}}}\n",
                    encoding="utf-8")
                env_b = clean_env({"DJANGO_SETTINGS_MODULE": "r07_old_settings",
                                   "PYTHONPATH": f"{work}{os.pathsep}{dest}"})
                mig_b = run([py, "manage.py", "migrate", "--noinput"], cwd=dest, env=env_b, timeout=600)
                require(mig_b.rc == 0, f"旧库副本 migrate 退出码 {mig_b.rc}: {mig_b.tail}", "旧库副本升级失败")
                with sqlite3.connect(old_copy) as conn:
                    after_applied = [r[0] for r in conn.execute(
                        "SELECT name FROM django_migrations WHERE app='analysis' ORDER BY name")]
                    after_counts = {t: conn.execute(f'SELECT COUNT(*) FROM "{t}"').fetchone()[0]
                                    for t in tables if t in [r[0] for r in conn.execute(
                                        "SELECT name FROM sqlite_master WHERE type='table'")]}
                require(after_applied[-1] == "0011_f08_snapshots_jobs",
                        f"旧库升级后迁移: {after_applied[-1]}", "旧库未升级到 0011")
                changed = {t: (before_counts[t], after_counts.get(t)) for t in before_counts
                           if before_counts[t] != after_counts.get(t)}
                require(not changed, f"升级后行数变化: {list(changed.items())[:3]}", "旧库数据行数变化")
                total_rows = sum(before_counts.values())
                detail += (f"；0010 旧库副本（{len(before_counts)} 张 analysis_* 表、{total_rows} 行）升级到 0011，"
                           f"原有表行数全部不变")
            require(RM.sha256_file(self.dev_db) == self.dev_db_sha_before,
                    "开发库 qwerty.sqlite3 被修改", "开发库内容发生变化")
            detail += "；开发库 SHA-256 前后一致"
        return detail, str(work)

    # -- R08 ---------------------------------------------------------------
    def r08(self) -> tuple[str, str]:
        dest = self.extract
        py = self.venv_python(dest)
        env = clean_env()
        check = run([py, "manage.py", "check"], cwd=dest, env=env, timeout=180)
        require(check.rc == 0, f"manage.py check 退出码 {check.rc}: {check.tail}", "Django 检查未通过")
        drift = run([py, "manage.py", "makemigrations", "--check", "--dry-run"],
                    cwd=dest, env=env, timeout=180)
        require(drift.rc == 0, f"makemigrations --check 退出码 {drift.rc}: {drift.tail}", "存在未生成的迁移漂移")
        tests = run([py, "-m", "pytest", "-q"], cwd=dest, env=env, timeout=1800)
        summary_line = ""
        for line in reversed((tests.out + "\n" + tests.err).splitlines()):
            if "passed" in line or "failed" in line or "error" in line:
                summary_line = line.strip()
                break
        require(tests.rc == 0, f"pytest 退出码 {tests.rc}: {summary_line or tests.tail}", "全量回归存在失败")
        match = re.search(r"(\d+)\s+passed", summary_line)
        passed = int(match.group(1)) if match else 0
        require(passed >= BASELINE_PASSED,
                f"通过数 {passed} 低于基线 {BASELINE_PASSED}: {summary_line}", "回归通过数低于基线")
        require("failed" not in summary_line and "error" not in summary_line,
                summary_line, "回归存在失败或错误")
        actual = f"manage.py check 0 issues；makemigrations --check 无漂移；pytest：{summary_line}"
        return actual, f"{dest}\\.pytest_cache（pytest 摘要见本记录 actual）"

    # -- R09 ---------------------------------------------------------------
    def r09(self) -> tuple[str, str]:
        dest = self.extract
        py = self.venv_python(dest)
        env = clean_env()
        out1 = self.work / "r09-build-1"
        out2 = self.work / "r09-build-2"
        for out in (out1, out2):
            if out.exists():
                shutil.rmtree(out)
        res1 = run([py, "scripts/build_release.py", "--source", dest, "--version", self.version,
                    "--out", out1], cwd=dest, env=env, timeout=600)
        require(res1.rc == 0, f"从解包目录重建退出码 {res1.rc}: {res1.tail}", "解包目录重建失败")
        res2 = run([py, "scripts/build_release.py", "--source", dest, "--version", self.version,
                    "--out", out2], cwd=dest, env=env, timeout=600)
        require(res2.rc == 0, f"第二次重建退出码 {res2.rc}: {res2.tail}", "重复重建失败")
        zip_name = f"{RM.package_prefix(self.version)}-source.zip"
        sha1 = RM.sha256_file(out1 / zip_name)
        sha2 = RM.sha256_file(out2 / zip_name)
        require(sha1 == sha2, f"两次重建摘要不同: {sha1[:12]} != {sha2[:12]}", "重复打包不可复现")
        original = RM.sha256_file(self.package)
        require(sha1 == original, f"重建摘要 {sha1[:12]} 与原包 {original[:12]} 不同",
                "从解包目录重建结果与原发布包不一致")

        # 问题包：缺迁移 / 缺夹具 / 注入假密钥
        cases = []
        base = self.work / "r09-tamper"
        if base.exists():
            shutil.rmtree(base)
        ignore = shutil.ignore_patterns(".venv", "var", "dist", "__pycache__", ".pytest_cache", ".git")
        fake_secret = "ghp_" + "Qz7" * 10
        for name, mutate, expect_keyword in (
            ("missing-migration", lambda root: (root / "analysis/migrations/0011_f08_snapshots_jobs.py").unlink(), "missing_migration"),
            ("missing-fixture", lambda root: (root / "tests/fixtures/v3/normal/snapshot.json").unlink(), "missing_fixture"),
            ("fake-secret", lambda root: (root / "README.md").write_text(
                (root / "README.md").read_text(encoding="utf-8") + f"\n泄露样例: {fake_secret}\n", encoding="utf-8"),
             "suspicious_token"),
        ):
            copy = base / name
            shutil.copytree(dest, copy, ignore=ignore, dirs_exist_ok=True)
            mutate(copy)
            out = base / f"{name}-out"
            res = run([py, "scripts/build_release.py", "--source", copy, "--version", self.version,
                       "--out", out], cwd=dest, env=env, timeout=600)
            text = res.out + res.err
            require(res.rc != 0, f"{name}: 打包退出码 {res.rc}", f"问题包未被拒绝（{name}）")
            require(expect_keyword in text, f"{name}: 输出未见 {expect_keyword}: {text[-300:]}",
                    f"问题包拒绝原因不明确（{name}）")
            require(not (out / zip_name).exists(), f"{name}: 仍生成了 ZIP", f"问题包仍产出 ZIP（{name}）")
            require(fake_secret not in text, f"{name}: 拒绝信息泄露了测试值", "拒绝信息泄露疑似凭据值")
            cases.append(name)
        actual = (f"解包目录连续两次重建 SHA-256 一致且与原包一致（{sha1[:16]}…）；"
                  f"问题副本 {', '.join(cases)} 均被拒绝且未产出 ZIP，拒绝信息不含测试值")
        return actual, str(out1)

    # -- R10 ---------------------------------------------------------------
    def r10(self) -> tuple[str, str]:
        # 另一干净目录：重新解包 -> 按 README 命令安装/启动/浏览/比较/导出/停止
        pkg = self.package
        clean = self.work / "PyRepoInsight 干净目录 R10"
        if clean.exists():
            shutil.rmtree(clean)
        clean.mkdir(parents=True)
        with zipfile.ZipFile(pkg) as zf:
            for info in zf.infolist():
                rel = info.filename.split("/", 1)[1]
                if not rel:
                    continue
                target = clean / rel
                target.parent.mkdir(parents=True, exist_ok=True)
                target.write_bytes(zf.read(info))
        env = clean_env()
        setup = self.ps("setup.ps1", cwd=clean, env=env, timeout=900)
        require(setup.rc == 0, f"干净目录 setup 退出码 {setup.rc}: {setup.tail}", "干净目录安装失败")
        self.clean_port = free_port(18200)
        start = self.ps("start.ps1", "-Port", str(self.clean_port), cwd=clean, env=env, timeout=240)
        require(start.rc == 0, f"干净目录 start 退出码 {start.rc}: {start.tail}", "干净目录启动失败")
        self.started_roots.append(clean)
        try:
            check = self.demo_check(clean)
            snaps = {s["repository"]: s["snapshot_id"] for s in check["snapshots"]}
            web = Web(f"http://127.0.0.1:{self.clean_port}")
            require(web.get("/app/").status == 200, "/app/ 不可访问", "干净目录操作台不可访问")
            alpha, beta = snaps["fixture/alpha"], snaps["fixture/beta"]
            cmp_resp = web.get(f"/app/compare/?snapshot={alpha}&snapshot={beta}")
            require(cmp_resp.status == 200 and "比较结果" in cmp_resp.text, "比较失败", "干净目录比较失败")
            job_id, _ = self.submit_job(web, "EXPORT", f"smoke-r10-{int(time.time())}", snapshot_id=alpha)
            job = self.wait_job(web, job_id)
            require(job["state"] == "SUCCESS", f"EXPORT 终态 {job['state']}", "干净目录导出失败")
            page = web.get(f"/app/snapshots/{alpha}/exports/")
            links = re.findall(r'href="(/app/snapshots/[0-9a-f\-]{36}/artifacts/[0-9a-f\-]{36}/)"[^>]*>\s*↓ 下载 ZIP', page.text)
            require(links, "未找到下载链接", "干净目录导出页缺少下载链接")
            dl = web.get(links[-1])
            bundle_zip = self.work / "r10-bundle.zip"
            bundle_zip.write_bytes(dl.body)
            py = self.venv_python(clean)
            verify = run([py, "manage.py", "verify_bundle", str(bundle_zip), "--recompute"],
                         cwd=clean, env=clean_env({"DJANGO_SETTINGS_MODULE": "config.demo_settings"}), timeout=300)
            require(verify.rc == 0, f"verify_bundle 退出码 {verify.rc}: {verify.tail}", "干净目录导出复算失败")
        finally:
            stop = self.ps("stop.ps1", cwd=clean, env=env, timeout=120)
        require(stop.rc == 0, f"干净目录 stop 退出码 {stop.rc}", "干净目录停止失败")
        leftover = self.python_processes(clean)
        require(not leftover, f"停止后残留: {leftover[:2]}", "干净目录停止后残留进程")
        actual = (f"另一干净目录（含空格中文）解包后：setup 退出 0；start -Port {self.clean_port} 成功；"
                  f"/app/ 200；alpha+beta 比较 200；Web EXPORT 任务 SUCCESS；下载并 verify_bundle --recompute 退出 0；stop 退出 0 且无残留进程")
        return actual, str(clean)

    # -- L01 ---------------------------------------------------------------
    @staticmethod
    def _kill_tree(pid: int) -> None:
        if os.name == "nt":
            try:
                subprocess.run(["taskkill", "/PID", str(pid), "/T", "/F"],
                               capture_output=True, timeout=30)
            except Exception:  # noqa: BLE001 - 清理阶段不掩盖主错误
                pass
        else:
            try:
                os.kill(pid, 15)
            except OSError:
                pass

    def l01(self) -> tuple[str, str]:
        """真实联网全链路（显式 --live 才执行；使用隔离库与独立目录，不读写演示/开发库）。

        流程：隔离库 migrate → 启动独立配置（config.settings 派生）的 worker 与 Web
        → Web 新建 ANALYZE 任务（真实 GitHub API + 真实 git 仓库）→ 轮询任务至 SUCCESS（11 阶段）
        → 新快照可见（总览/仓库列表/关联边/代码分析/统计）→ Web 提交 EXPORT → 下载交付包
        → verify_bundle --recompute 离线复算。全程不接触开发库 qwerty.sqlite3 与 var/demo。
        """
        token = self.live_token or (os.environ.get("GITHUB_TOKEN") or os.environ.get("GH_TOKEN") or "")
        if not token:
            raise CheckNotRun("NOT_RUN：未提供 --live/--live-token 或 GITHUB_TOKEN，未执行真实联网验收",
                              "可选联网验收未执行（未授权/无令牌）")
        require(self.live_enabled or bool(self.live_token),
                "仅检测到环境变量令牌但未显式开启 --live", "真实联网验收需显式授权（--live）")
        dest = self.extract
        require(dest is not None and dest.is_dir() and self.venv_python(dest).is_file(),
                "解包目录或独立虚拟环境不存在", "前置 R01/R02 未执行（L01 需在已安装的解包目录运行）")
        py = self.venv_python(dest)
        repo = self.live_repo
        w_start, w_end = self.live_window

        work = self.work / "l01-real"
        if work.exists():
            shutil.rmtree(work)
        (work / "settings").mkdir(parents=True)
        (work / "settings" / "l01_settings.py").write_text(
            "from config.settings import *  # noqa\n"
            f"DATABASES = {{'default': {{'ENGINE': 'django.db.backends.sqlite3', "
            f"'NAME': r'{work / 'qwerty.sqlite3'}'}}}}\n"
            f"PYREPO_SNAPSHOT_DIR = r'{work / 'snapshots'}'\n"
            f"PYREPO_RAW_PAYLOAD_DIR = r'{work / 'raw_payloads'}'\n"
            f"PYREPO_WORKSPACE_DIR = r'{work / 'pipeline'}'\n"
            f"STATIC_ROOT = r'{work / 'static'}'\n",
            encoding="utf-8")
        l01_env = clean_env({
            "DJANGO_SETTINGS_MODULE": "l01_settings",
            "PYTHONPATH": f"{work / 'settings'}{os.pathsep}{dest}",
            "GITHUB_TOKEN": token,
        })
        mig = run([py, "manage.py", "migrate", "--noinput"], cwd=dest, env=l01_env, timeout=300)
        require(mig.rc == 0, f"隔离库 migrate 退出码 {mig.rc}: {mig.tail}", "L01 隔离库初始化失败")

        port = free_port(18600)
        logs = work / "logs"
        logs.mkdir(parents=True, exist_ok=True)
        spawner = str(dest / "scripts" / "demo_spawn.py")
        pids: list[int] = []
        try:
            for name, cmd, out_name, err_name in (
                ("worker", ["pipeline_worker", "--interval", "2"], "worker.out.log", "worker.err.log"),
                ("web", ["runserver", f"127.0.0.1:{port}", "--noreload"], "web.out.log", "web.err.log"),
            ):
                res = run([py, spawner, "--cwd", str(dest), "--log", str(logs / out_name),
                           "--err", str(logs / err_name), "--", str(py), "manage.py", *cmd],
                          cwd=dest, env=l01_env, timeout=60)
                require(res.rc == 0, f"启动 {name} 失败: {res.tail}", f"L01 {name} 启动失败")
                pids.append(int(json.loads(res.out.strip().splitlines()[-1])["pid"]))

            web = Web(f"http://127.0.0.1:{port}")
            deadline = time.time() + 60
            ready = False
            while time.time() < deadline:
                try:
                    if web.get("/app/", timeout=5).status == 200:
                        ready = True
                        break
                except Exception:  # noqa: BLE001 - 启动期连接失败属正常
                    pass
                time.sleep(1.0)
            require(ready, f"Web 在 60s 内未就绪，见 {logs}",
                    "L01 Web 启动超时", str(logs))

            # 1) Web 新建 ANALYZE 任务（真实 GitHub API + 真实 git 仓库）
            #    真实网络偶发瞬断（WinError 10060 / 连接超时 / TLS 断连等，表现为 GitHubError: network error）时，
            #    按 10s/30s/60s 退避自动重试 ANALYZE（最多 4 次尝试）；非网络类失败不重试，直接判 FAIL。
            #    每次失败的任务与其错误都保留在隔离库中可查，重试事实写入 actual。
            transient = ("network error", "winerror 10060", "winerror 10054", "timed out",
                         "timeout", "connection", "eof", "remotedisconnected")
            retry_note = ""
            failed_attempts: list[str] = []
            job: dict = {}
            backoff = (10, 30, 60)
            for attempt in (1, 2, 3, 4):
                request_id = f"smoke-l01-{int(time.time())}-a{attempt}"
                job_id, resp = self.submit_job(web, "ANALYZE", request_id, repo=repo,
                                               window_start=w_start, window_end=w_end)
                require(bool(job_id), f"提交 ANALYZE -> HTTP {resp.status}: {resp.text[-300:]}",
                        "L01 提交 ANALYZE 失败", str(logs))
                job = self.wait_job(web, job_id, timeout=1800)
                if job["state"] == "SUCCESS":
                    break
                err_text = json.dumps(job.get("error"), ensure_ascii=False).lower()
                if any(k in err_text for k in transient):
                    failed_attempts.append(f"{job_id[:8]}（{str(job.get('error'))[:90]}）")
                if attempt < 4 and any(k in err_text for k in transient):
                    time.sleep(backoff[attempt - 1])
                    continue
                break
            if failed_attempts:
                retry_note = (f"此前 {len(failed_attempts)} 次 ANALYZE 任务因瞬态网络错误未成功"
                              f"（{'；'.join(failed_attempts)}），退避后自动重试成功；")
            require(job["state"] == "SUCCESS",
                    f"ANALYZE 终态 {job['state']}（stage={job.get('stage')}）: {job.get('error')}",
                    "L01 真实采集未成功", str(logs / "worker.err.log"))
            steps = job.get("steps") or []
            stage_names = [s["stage"] for s in steps if s.get("state") == "SUCCESS"]
            snapshot_id = job.get("snapshot_id")
            require(bool(snapshot_id), f"任务结果缺少 snapshot_id: {job.get('result')}",
                    "L01 未发布快照")

            # 2) 新快照在 Web 可见：总览 / 仓库列表 / 关联边 / 代码分析 / 统计
            detail = web.get(f"/app/snapshots/{snapshot_id}/")
            require(detail.status == 200, f"/app/snapshots/<id>/ -> {detail.status}",
                    "L01 快照总览不可访问")
            repos_page = web.get(f"/app/repos/?repo={urllib.parse.quote(repo)}")
            require(repos_page.status == 200 and repo.split("/")[1] in repos_page.text
                    and snapshot_id in repos_page.text,
                    f"/app/repos/?repo={repo} -> {repos_page.status}",
                    "L01 仓库列表中未出现新快照")
            page_status = {}
            for key, suffix in (("edges", "edges"), ("changes", "changes"),
                                ("research", "research"), ("exports", "exports")):
                page_status[key] = web.get(f"/app/snapshots/{snapshot_id}/{suffix}/").status
            require(all(v == 200 for v in page_status.values()), f"快照子页状态 {page_status}",
                    "L01 新快照子页未全部可访问")

            # 3) Web 提交 EXPORT → worker 生成交付包 → 下载
            export_job_id, resp2 = self.submit_job(
                web, "EXPORT", f"smoke-l01-export-{int(time.time())}", snapshot_id=snapshot_id)
            require(bool(export_job_id) and resp2.status in (200, 302),
                    f"提交 EXPORT -> {resp2.status}", "L01 提交 EXPORT 失败")
            export_job = self.wait_job(web, export_job_id, timeout=300)
            require(export_job["state"] == "SUCCESS",
                    f"EXPORT 终态 {export_job['state']}: {export_job.get('error')}",
                    "L01 EXPORT 任务未成功", str(export_job_id))
            bundle = (export_job.get("result") or {}).get("bundle") or {}
            require(bundle.get("sha256"), f"EXPORT 结果缺少 bundle 摘要: {export_job.get('result')}",
                    "L01 未产生交付包")
            page = web.get(f"/app/snapshots/{snapshot_id}/exports/")
            links = re.findall(
                r'href="(/app/snapshots/[0-9a-f\-]{36}/artifacts/[0-9a-f\-]{36}/)"[^>]*>\s*↓ 下载 ZIP',
                page.text)
            require(links, "导出页未找到交付包下载链接", "L01 导出页缺少 ZIP 下载链接")
            dl = web.get(links[-1])
            require(dl.status == 200, f"下载 -> {dl.status}", "L01 交付包下载失败")
            got_sha = RM.sha256_bytes(dl.body)
            require(got_sha == bundle["sha256"] == dl.headers.get("X-Sha256"),
                    f"下载摘要 {got_sha[:12]} / 头 {str(dl.headers.get('X-Sha256'))[:12]} / 任务 {bundle['sha256'][:12]}",
                    "L01 下载摘要与任务结果不一致")
            out_dir = work / "export"
            out_dir.mkdir(parents=True, exist_ok=True)
            zip_path = out_dir / f"bundle-{export_job_id[:8]}.zip"
            zip_path.write_bytes(dl.body)

            # 4) 离线复算（仅依赖交付包与代码）
            verify = run([py, "manage.py", "verify_bundle", str(zip_path), "--recompute"],
                         cwd=dest, env=l01_env, timeout=300)
            require(verify.rc == 0 and "OK" in verify.out,
                    f"verify_bundle 退出码 {verify.rc}: {verify.tail}", "L01 交付包离线复算失败")
            actual = (f"{retry_note}隔离库（独立于开发库/演示库）+ 独立 worker/Web 进程：Web 提交 ANALYZE repo={repo} "
                      f"窗口 {w_start}..{w_end}（任务 {job_id}）→ 真实 GitHub/git 完成 11 阶段 SUCCESS "
                      f"（{len(stage_names)} 个阶段成功）→ 快照 {snapshot_id} 在总览/仓库列表/四子页均 200 "
                      f"→ Web 提交 EXPORT（任务 {export_job_id}）SUCCESS、下载 {len(dl.body)} 字节且摘要与任务/响应头一致"
                      f" → verify_bundle --recompute 退出 0")
            return actual, str(work)
        finally:
            for pid in reversed(pids):
                self._kill_tree(pid)
            time.sleep(1.0)

    # -- 主流程 ------------------------------------------------------------
    def run_all(self) -> int:
        self.work.mkdir(parents=True, exist_ok=True)
        order = {
            "R01": self.r01, "R02": self.r02, "R03": self.r03, "R04": self.r04,
            "R05": self.r05, "R06": self.r06, "R07": self.r07, "R08": self.r08,
            "R09": self.r09, "R10": self.r10, "L01": self.l01,
        }
        print(f"[smoke] 源码包: {self.package}")
        print(f"[smoke] 验收目录: {self.work}")
        print(f"[smoke] 证据文件: {self.evidence}")
        try:
            for cid in ALL_CHECKS:
                if cid not in self.checks:
                    continue
                started = time.time()
                try:
                    actual, evidence = order[cid]()
                    status, failure = "PASS", ""
                except CheckNotRun as exc:
                    actual, failure, evidence = exc.actual, exc.failure, exc.evidence
                    status = "NOT_RUN"
                except CheckFail as exc:
                    actual, failure, evidence = exc.actual, exc.failure, exc.evidence
                    status = "FAIL"  # 已执行但未通过（含 L01 真实联网失败）一律记 FAIL
                except Exception as exc:  # noqa: BLE001 - 任一检查异常记 FAIL，不中断其余检查
                    actual, failure, evidence = f"{type(exc).__name__}: {exc}", "检查过程抛出未预期异常", ""
                    status = "FAIL"
                self.record(cid, status, actual, failure, evidence)
                elapsed = time.time() - started
                print(f"[{cid}] {status} ({elapsed:.1f}s) {actual[:160]}")
                if status == "FAIL":
                    print(f"        failure: {failure[:300]}")
        finally:
            for root in self.started_roots:
                self.stop_all(root)
        summary = {s: sum(1 for r in self.results if r["status"] == s) for s in ("PASS", "FAIL", "NOT_RUN")}
        print(f"[smoke] 汇总: PASS={summary['PASS']} FAIL={summary['FAIL']} NOT_RUN={summary['NOT_RUN']}")
        return 0 if summary["FAIL"] == 0 else 1


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description="PyRepoInsight F09 独立解包验收（R01–R10）")
    parser.add_argument("--package", required=True, help="源码包 ZIP 路径")
    parser.add_argument("--evidence", default="", help="release-checks.json 输出路径（默认与 ZIP 同目录）")
    parser.add_argument("--work", default="", help="验收工作目录（默认系统临时目录下新建）")
    parser.add_argument("--dev-db", default="", help="原开发库 qwerty.sqlite3 路径（用于校验其未被修改）")
    parser.add_argument("--checks", default=",".join(ALL_CHECKS), help="逗号分隔的检查编号")
    parser.add_argument("--keep", action="store_true", help="保留验收目录（默认同样保留以便复查）")
    parser.add_argument("--live", action="store_true",
                        help="显式允许执行 L01 真实联网验收（需 GITHUB_TOKEN；使用隔离库，不触碰开发/演示库）")
    parser.add_argument("--live-repo", default="pallets/markupsafe",
                        help="L01 采集目标仓库 owner/name（默认 pallets/markupsafe，小体量 Python 仓库）")
    parser.add_argument("--live-window",
                        default="2024-01-01T00:00:00Z,2024-04-01T00:00:00Z",
                        help="L01 采集窗口，逗号分隔的起止 ISO UTC")
    parser.add_argument("--live-token", default="",
                        help="可选：真实联网验收令牌（等价于 --live，不建议在命令行明文传入）")
    args = parser.parse_args(argv)
    live_window = tuple(x.strip() for x in args.live_window.split(","))
    if len(live_window) != 2 or not all(live_window):
        print("[smoke] --live-window 需为 start,end 两个 ISO UTC 时间")
        return 2

    package = Path(args.package).resolve()
    stamp = time.strftime("%Y%m%d-%H%M%S")
    work = Path(args.work).resolve() if args.work else (Path(tempfile.gettempdir()) / f"PyRepoInsight 验收 {stamp}")
    evidence = Path(args.evidence).resolve() if args.evidence else (package.parent / "release-checks.json")
    checks = [c.strip().upper() for c in args.checks.split(",") if c.strip()]
    bad = [c for c in checks if c not in ALL_CHECKS]
    if bad:
        print(f"[smoke] 未知检查编号: {bad}")
        return 2
    smoke = Smoke(package=package, work=work, evidence=evidence,
                  dev_db=Path(args.dev_db) if args.dev_db else None,
                  checks=checks, keep=args.keep, live_token=args.live_token,
                  live_enabled=bool(args.live), live_repo=args.live_repo,
                  live_window=live_window)
    return smoke.run_all()


if __name__ == "__main__":
    raise SystemExit(main())