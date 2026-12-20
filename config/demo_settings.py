"""F09 演示模式配置（config.demo_settings）。

与 config.settings 的差异只有三点：

1. **数据隔离**：数据库、快照、原始响应、worker 工作区、静态收集目录与运行时文件
   全部位于 ``var/demo/``，不读写开发库 ``qwerty.sqlite3`` 与 ``var/`` 下的其它目录；
2. **演示模式开关** ``PYREPO_DEMO_MODE = True``：服务端只接受本地夹具浏览与 EXPORT
   任务（见 ``analysis.services.demo``），不执行联网 ANALYZE 或需要真实仓库的 HISTORY；
3. **拒绝危险覆盖**：任何把上述目录指向 ``var/demo/`` 之外的环境变量（例如指向开发库
   或开发目录）都会在加载配置时抛出 ImproperlyConfigured，而不是静默覆盖。

启用方式：``DJANGO_SETTINGS_MODULE=config.demo_settings``（scripts/setup.ps1 /
start.ps1 / stop.ps1 会自动设置）。

目录布局（均在项目根下）::

    var/demo/
    ├── qwerty.sqlite3     # 演示数据库
    ├── snapshots/         # 受控快照与产物
    ├── raw_payloads/      # 原始响应回放目录（演示模式不会写入）
    ├── pipeline/          # worker 工作区与交付包临时文件
    ├── logs/              # Web / worker 日志
    └── runtime/           # 进程 PID 与状态文件
"""
from __future__ import annotations

import os
from pathlib import Path

from django.core.exceptions import ImproperlyConfigured

from config.settings import *  # noqa: F401,F403
from config.settings import BASE_DIR

# 演示模式开关：jobs.submit / retry 与 pipeline_worker 读取
PYREPO_DEMO_MODE = True

DEMO_DATA_DIR = (Path(BASE_DIR) / "var" / "demo").resolve()


def _demo_path(env_name: str, default: Path) -> Path:
    """解析演示路径：只允许落在 var/demo/ 之内，否则拒绝加载。"""
    raw = (os.getenv(env_name) or "").strip()
    target = (Path(raw).resolve() if raw else Path(default).resolve())
    if target != DEMO_DATA_DIR and DEMO_DATA_DIR not in target.parents:
        raise ImproperlyConfigured(
            f"[DEMO_SETTINGS] {env_name} 只能指向 var/demo/ 之内（收到：{target}）；"
            "演示模式不得复用开发数据目录或开发数据库")
    return target


DEMO_DB_PATH = _demo_path("PYREPO_DEMO_DB", DEMO_DATA_DIR / "qwerty.sqlite3")
DATABASES = {
    "default": {
        "ENGINE": "django.db.backends.sqlite3",
        "NAME": DEMO_DB_PATH,
    }
}

PYREPO_RAW_PAYLOAD_DIR = _demo_path("PYREPO_RAW_PAYLOAD_DIR",
                                    DEMO_DATA_DIR / "raw_payloads")
PYREPO_SNAPSHOT_DIR = _demo_path("PYREPO_SNAPSHOT_DIR",
                                 DEMO_DATA_DIR / "snapshots")
PYREPO_WORKSPACE_DIR = _demo_path("PYREPO_WORKSPACE_DIR",
                                  DEMO_DATA_DIR / "pipeline")
PYREPO_STATIC_ROOT = _demo_path("PYREPO_STATIC_ROOT", DEMO_DATA_DIR / "static")
# config.settings 的 STATIC_ROOT 读取的是环境变量；这里必须显式改写为演示目录，
# 否则 collectstatic 会写入开发目录 var/static。
STATIC_ROOT = PYREPO_STATIC_ROOT

# 日志与运行时（PID 文件）目录，由 scripts/start.ps1 / stop.ps1 使用
PYREPO_DEMO_LOG_DIR = _demo_path("PYREPO_DEMO_LOG_DIR", DEMO_DATA_DIR / "logs")
PYREPO_DEMO_RUNTIME_DIR = _demo_path("PYREPO_DEMO_RUNTIME_DIR",
                                     DEMO_DATA_DIR / "runtime")

# 夹具目录保持只读指向仓库内 tests/fixtures/v3（继承自 config.settings）
# PYREPO_FIXTURE_DIR = BASE_DIR / "tests" / "fixtures" / "v3"