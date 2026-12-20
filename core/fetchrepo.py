"""F03 本地 Git 对象准备（独立联网命令，与分析路径物理分离）。

F02 只产 API 快照、不产 Git 数据；F03.3 落地验证需要完整本地 Git 对象。
本模块只做仓库获取与锚点解析（联网），`trace` 分析路径完全离线只读。

- 首次 clone；目录已存在时只 fetch 增量（幂等更新）；
- 额外拉取 GitHub PR 引用（refs/pull/*/head → refs/remotes/origin/pr/*），
  F03.3 核验 PR head/merge-base 需要；
- 解析默认分支固定 SHA 作为清单 git 段锚点（anchor_sha）；
- Token 仅从环境变量读取（GITHUB_TOKEN/GH_TOKEN），绝不打印、不落库。
"""
from __future__ import annotations

import base64
import json
import os
import subprocess
from pathlib import Path
from typing import Optional


class FetchRepoError(Exception):
    pass


def _token_env() -> str:
    return os.environ.get("GITHUB_TOKEN") or os.environ.get("GH_TOKEN") or ""


def _no_prompt_env(base: Optional[dict] = None) -> dict:
    """禁用交互式凭据提示（终端提示与 Git Credential Manager 弹窗）。

    无桌面/无人值守环境（worker、CI）下，一旦进入凭据提示流程会一直阻塞到超时；
    鉴权失败应立刻表现为错误，由调用方决定是否匿名回退。
    """
    env = dict(os.environ if base is None else base)
    env["GIT_TERMINAL_PROMPT"] = "0"
    env["GCM_INTERACTIVE"] = "never"
    return env


def _kill_tree(proc: subprocess.Popen) -> None:
    """超时后结束 git 及其子进程（Windows 仅杀父进程会遗留 git-remote-https 等）。"""
    try:
        if os.name == "nt":
            subprocess.run(["taskkill", "/PID", str(proc.pid), "/T", "/F"],
                           capture_output=True, timeout=30)
        else:
            proc.kill()
    except Exception:  # noqa: BLE001 - 清理阶段不掩盖原始超时错误
        try:
            proc.kill()
        except Exception:  # noqa: BLE001
            pass


def _run(args: list, cwd: Optional[str] = None, timeout: float = 600.0,
         env: Optional[dict] = None) -> str:
    try:
        # -c credential.helper= ：本次调用禁用系统凭据助手，保证鉴权失败时立即返回
        proc = subprocess.Popen(
            ["git", "-c", "credential.helper=", *args],
            stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
            text=True, cwd=cwd, env=_no_prompt_env(env))
    except FileNotFoundError:
        raise FetchRepoError("未找到 git 命令，请确认 git 在 PATH 中")
    try:
        stdout, stderr = proc.communicate(timeout=timeout)
    except subprocess.TimeoutExpired:
        _kill_tree(proc)
        try:
            proc.communicate(timeout=10)
        except Exception:  # noqa: BLE001
            pass
        raise FetchRepoError(f"git {' '.join(args[:2])} 超时（>{timeout:.0f}s）")
    if proc.returncode != 0:
        raise FetchRepoError(
            f"git {' '.join(args[:3])} 失败：{(stderr or '').strip()[:500]}")
    return (stdout or "").strip()


def _git_env() -> dict:
    """带认证的环境（Token 经 git http.extraHeader 注入，不落日志）。

    注：GitHub 的 git smart HTTP 端点只接受 Basic 认证（x-access-token:<token>），
    `Authorization: Bearer` 会被拒绝并退回交互式凭据提示；务必同时禁用提示。
    """
    env = _no_prompt_env()
    token = _token_env()
    if token:
        # 仅注入子进程环境；任何输出路径都不包含凭证
        credential = base64.b64encode(f"x-access-token:{token}".encode("utf-8")).decode("ascii")
        env["GIT_CONFIG_COUNT"] = "1"
        env["GIT_CONFIG_KEY_0"] = "http.extraHeader"
        env["GIT_CONFIG_VALUE_0"] = f"Authorization: basic {credential}"
    return env


def resolve_default_branch(remote_url: str) -> str:
    """ls-remote --symref 解析远端默认分支名（如 master/main）。"""
    out = _run(["ls-remote", "--symref", remote_url, "HEAD"], timeout=120.0)
    # 形如：ref: refs/heads/master\tHEAD
    for line in out.splitlines():
        if line.startswith("ref:") and "\tHEAD" in line:
            return line.split("\t")[0].split("/")[-1]
    raise FetchRepoError(f"无法解析默认分支：{out[:200]}")


def _is_auth_blocked(exc: FetchRepoError) -> bool:
    """鉴权相关失败：令牌无 Git 访问权限（仅 API）、鉴权被拒或鉴权尝试卡死。"""
    msg = str(exc).lower()
    return ("invalid credentials" in msg or "authentication failed" in msg
            or "could not read username" in msg or "403" in msg
            or "超时" in msg)


def _clone_remote(remote_url: str, repo_dir: Path, timeout: float,
                  auth_timeout: float) -> None:
    """先带 Token 鉴权克隆（支持私有仓库）；鉴权被拒/卡死时匿名重试
    （公共仓库无需凭证）。仅 GitHub HTTPS 适用，file:// 远端直接走匿名路径。"""
    if not remote_url.startswith("https://github.com/"):
        _run(["clone", remote_url, str(repo_dir)], timeout=timeout)
        return
    try:
        _run(["clone", remote_url, str(repo_dir)], timeout=auth_timeout,
             env=_git_env())
    except FetchRepoError as exc:
        if not _is_auth_blocked(exc):
            raise
        _run(["clone", remote_url, str(repo_dir)], timeout=timeout)


def _fetch_remote(args: list, cwd: str, timeout: float) -> str:
    """带 Token 的 fetch；鉴权被拒/卡死时匿名重试（公共仓库）。"""
    try:
        return _run(args, cwd=cwd, timeout=timeout, env=_git_env())
    except FetchRepoError as exc:
        if not _is_auth_blocked(exc):
            raise
        return _run(args, cwd=cwd, timeout=timeout)


def fetch_repository(owner: str, name: str, dest: str,
                     branch: Optional[str] = None,
                     timeout: float = 1200.0,
                     remote_url: Optional[str] = None) -> dict:
    """clone（或增量 fetch）+ PR 引用拉取，返回清单 git 段数据。

    remote_url 缺省为 GitHub HTTPS；测试可传 file:// 本地远端（离线）。
    GitHub HTTPS 先尝试带 Token 鉴权（私有仓库），鉴权被拒或超时
    自动匿名重试（公共仓库）；Token 仅经 git http.extraHeader 注入子进程，
    任何输出路径均不含凭证。
    返回：{path, remote_url, default_branch, anchor_sha}
    """
    if remote_url is None:
        remote_url = f"https://github.com/{owner}/{name}.git"
    dest_path = Path(dest)
    dest_path.mkdir(parents=True, exist_ok=True)
    repo_dir = dest_path / name

    if (repo_dir / ".git").exists() or (repo_dir / "HEAD").exists():
        _fetch_remote(["fetch", "--prune", "origin"], cwd=str(repo_dir),
                      timeout=timeout)
    else:
        # 鉴权尝试给较短时限：失败即匿名回退，不拖满整体超时
        _clone_remote(remote_url, repo_dir, timeout,
                      auth_timeout=min(timeout, 120.0))

    # 默认分支：优先参数，其次远端 symref
    if not branch:
        branch = resolve_default_branch(remote_url)
    anchor = _run(["rev-parse", f"origin/{branch}^{{commit}}"],
                  cwd=str(repo_dir), timeout=60.0)

    # PR 引用（F03.3 需要 refs/pull/N/head）；失败不致命但显式记录
    pr_refs_warning = ""
    try:
        _run(["fetch", "origin", "+refs/pull/*/head:refs/remotes/origin/pr/*"],
             cwd=str(repo_dir), timeout=timeout)
    except FetchRepoError as exc:
        pr_refs_warning = str(exc)

    return dict(path=str(repo_dir), remote_url=remote_url,
                default_branch=branch, anchor_sha=anchor,
                pr_refs_warning=pr_refs_warning)


def emit_result(result: dict) -> str:
    """输出 JSON（不含任何凭证）。"""
    return json.dumps(result, ensure_ascii=False, indent=2)
