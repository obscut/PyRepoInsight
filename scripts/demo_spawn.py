"""F09 演示后台进程启动器（由 scripts/start.ps1 调用，不直接面向用户）。

背景：PowerShell 的 Start-Process 会让子进程继承调用方的标准输出管道句柄，
当 start.ps1 的输出被上层管道 / 测试 subprocess 捕获时，调用方会一直等到
Web / worker 退出才收到返回。本启动器用 ``subprocess.Popen(close_fds=True)``
+ ``CREATE_NO_WINDOW | CREATE_NEW_PROCESS_GROUP``（仅 Windows）启动子进程，只把日志文件句柄交给它，启动器本身随即退出。

注意：Windows 下不能只带 ``DETACHED_PROCESS``——那样 ``python.exe`` 这类控制台程序
会为子进程各自分配一个可见的控制台窗口（验收/演示时不断弹出黑窗，窗口被关闭后
Web / worker 随之退出）；且 ``CREATE_NO_WINDOW`` 与 ``DETACHED_PROCESS`` 同用时会被忽略。
实测 ``CREATE_NO_WINDOW | CREATE_NEW_PROCESS_GROUP`` 下子进程 ``GetConsoleWindow()==0``、
无窗口，也不继承调用方的标准输出管道句柄。

用法：
    python scripts/demo_spawn.py --cwd <项目根> --log <out.log> --err <err.log> -- <命令及参数...>

输出：一行 JSON {"pid": <子进程 PID>}；启动失败时向 stderr 输出原因并返回非零。
"""
from __future__ import annotations

import argparse
import json
import os
import subprocess
import sys
from pathlib import Path


def spawn(cmd: list[str], cwd: str, log_path: str, err_path: str) -> int:
    out = Path(log_path)
    err = Path(err_path)
    out.parent.mkdir(parents=True, exist_ok=True)
    err.parent.mkdir(parents=True, exist_ok=True)
    creationflags = 0
    if os.name == "nt":
        creationflags = (subprocess.CREATE_NO_WINDOW
                         | subprocess.CREATE_NEW_PROCESS_GROUP)
    with open(out, "wb") as fout, open(err, "wb") as ferr:
        proc = subprocess.Popen(
            cmd, cwd=cwd, stdin=subprocess.DEVNULL, stdout=fout, stderr=ferr,
            close_fds=True, creationflags=creationflags)
    return proc.pid


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description="F09 演示后台进程启动器")
    parser.add_argument("--cwd", required=True)
    parser.add_argument("--log", required=True)
    parser.add_argument("--err", required=True)
    parser.add_argument("cmd", nargs=argparse.REMAINDER)
    args = parser.parse_args(argv)
    cmd = list(args.cmd)
    if cmd and cmd[0] == "--":
        cmd = cmd[1:]
    if not cmd:
        print("缺少待启动的命令", file=sys.stderr)
        return 2
    try:
        pid = spawn(cmd, args.cwd, args.log, args.err)
    except OSError as exc:
        print(f"启动失败：{exc}", file=sys.stderr)
        return 1
    print(json.dumps({"pid": pid}))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())