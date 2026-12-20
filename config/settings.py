import os
import secrets
from pathlib import Path

BASE_DIR = Path(__file__).resolve().parent.parent
SECRET_KEY = os.getenv("DJANGO_SECRET_KEY") or secrets.token_hex(32)
DEBUG = False
ALLOWED_HOSTS = ["localhost", "127.0.0.1", "[::1]"]
INSTALLED_APPS = ["django.contrib.staticfiles", "analysis"]
ROOT_URLCONF = "config.urls"
MIDDLEWARE = ["django.middleware.security.SecurityMiddleware",
              "django.middleware.common.CommonMiddleware",
              "django.middleware.csrf.CsrfViewMiddleware",
              "django.middleware.clickjacking.XFrameOptionsMiddleware"]
DATABASES = {"default": {"ENGINE": "django.db.backends.sqlite3",
                         "NAME": BASE_DIR / "qwerty.sqlite3"}}
TEMPLATES = [{"BACKEND": "django.template.backends.django.DjangoTemplates",
              "APP_DIRS": True,
              "OPTIONS": {"context_processors": [
                  "django.template.context_processors.request"]}}]
DEFAULT_AUTO_FIELD = "django.db.models.BigAutoField"
TIME_ZONE = "UTC"
USE_TZ = True

# B5-09: 原始 API 响应可回放存储目录（CollectionPage.raw_payload_location 指向此处）
PYREPO_RAW_PAYLOAD_DIR = Path(
    os.getenv("PYREPO_RAW_PAYLOAD_DIR", BASE_DIR / "var" / "raw_payloads"))

# F06-F08: 受控快照存储根目录（登记副本、历史版本、比较与交付包产物）
PYREPO_SNAPSHOT_DIR = Path(
    os.getenv("PYREPO_SNAPSHOT_DIR", BASE_DIR / "var" / "snapshots"))
# C0: 脱敏自包含演示夹具（tests/fixtures/v3），FakeGateway 与 fixture 登记共用
PYREPO_FIXTURE_DIR = BASE_DIR / "tests" / "fixtures" / "v3"
# F08 工作进程调用 F02 采集时使用的仓库工作目录根（按 owner/name 隔离）
PYREPO_WORKSPACE_DIR = Path(
    os.getenv("PYREPO_WORKSPACE_DIR", BASE_DIR / "var" / "pipeline"))
# D3 只读实验产物目录：Web 视图仅读取该目录下固定名称的 JSON/文本产物，
# 不执行代码、不发起子进程、不写入；可由环境变量覆盖，便于测试与部署。
PYREPO_EXPERIMENT_DIR = Path(
    os.getenv("PYREPO_EXPERIMENT_DIR", BASE_DIR / "var" / "extensions" / "experiments"))
# FIX-06 随源码包携带的内置教学示例产物目录；配置目录为空时页面回退展示示例，
# 便于独立解包环境开箱了解产物结构；可由环境变量覆盖。
PYREPO_EXPERIMENT_SAMPLE_DIR = Path(
    os.getenv("PYREPO_EXPERIMENT_SAMPLE_DIR",
              BASE_DIR / "analysis" / "fixtures" / "experiments"))
# 任务租约：心跳间隔与过期时间（秒），可由环境变量覆盖
PYREPO_JOB_HEARTBEAT_SECONDS = int(os.getenv("PYREPO_JOB_HEARTBEAT_SECONDS", "15"))
PYREPO_JOB_LEASE_SECONDS = int(os.getenv("PYREPO_JOB_LEASE_SECONDS", "120"))

# 静态资源（F07）：全部本地分发，不引用 CDN / 外网资源。
# analysis/static 由 AppDirectoriesFinder 按应用目录自动发现，避免与 STATICFILES_DIRS 重复收集。
STATIC_URL = "/static/"
STATICFILES_DIRS = []
STATIC_ROOT = Path(os.getenv("PYREPO_STATIC_ROOT", BASE_DIR / "var" / "static"))
