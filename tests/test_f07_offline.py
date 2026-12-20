"""F07 离线与静态资源验收：

- 页面 HTML 不引用任何 http/https 外网资源（CDN、外链脚本、外链样式）；
- 模板引用的本地静态文件在磁盘上真实存在；
- 视图 / 模板源码中不硬编码 Run 7 基线数字（展示值全部来自 gateway 返回）；
- 页面不泄露服务器绝对路径或 var/ 目录。
"""
from __future__ import annotations

import pathlib
import re

import pytest
from django.test import Client
from django.conf import settings

from analysis.services import gateway
from analysis.services.fake_gateway import FakeGateway

PROJECT_ROOT = pathlib.Path(__file__).resolve().parent.parent
STATIC_DIR = PROJECT_ROOT / "analysis" / "static"

# Run 7 固定对照值（F06-F08-handoff.md §Run 7），不得出现在 F07 源码中
BASELINE_NUMBERS = {
    "81", "15", "66", "136", "40", "608", "22", "261", "11", "220",
    "7", "127", "5", "19", "13", "325", "9", "183",
}


@pytest.fixture
def fake_gw():
    gateway.set_gateway(FakeGateway())
    yield
    gateway.reset_gateway()


def _routes() -> list[str]:
    alpha = gateway.list_snapshots(repo="fixture/alpha")["data"]["items"][0]["snapshot_id"]
    return [
        "/app/",
        "/app/repos/",
        "/app/jobs/",
        "/app/compare/",
        f"/app/snapshots/{alpha}/",
        f"/app/snapshots/{alpha}/edges/",
        f"/app/snapshots/{alpha}/changes/?section=changesets",
        f"/app/snapshots/{alpha}/changes/?section=files",
        f"/app/snapshots/{alpha}/changes/?section=functions",
        f"/app/snapshots/{alpha}/research/",
        f"/app/snapshots/{alpha}/exports/",
    ]


def test_no_external_http_resources(fake_gw):
    client = Client()
    external = re.compile(r'(?:src|href)\s*=\s*["\']https?://[^"\']+', re.I)
    for url in _routes():
        html = client.get(url).content.decode()
        matches = external.findall(html)
        assert not matches, f"{url} 存在外网资源引用：{matches}"


def test_static_files_exist_on_disk(fake_gw):
    client = Client()
    referenced: set[str] = set()
    static_ref = re.compile(r'(?:src|href)\s*=\s*["\'](/static/[^"\']+)["\']', re.I)
    for url in _routes():
        html = client.get(url).content.decode()
        referenced.update(static_ref.findall(html))

    assert referenced, "页面未引用任何本地静态资源"
    for ref in referenced:
        rel = ref.removeprefix("/static/").split("?", 1)[0]
        assert (STATIC_DIR / rel).is_file(), f"静态文件缺失：{ref}"


def test_no_server_path_leak(fake_gw):
    client = Client()
    for url in _routes():
        html = client.get(url).content.decode()
        assert "var/snapshots" not in html
        assert "D:\\" not in html
        assert "/home/" not in html


def test_source_has_no_baseline_numbers():
    source_files = list((PROJECT_ROOT / "analysis" / "web").rglob("*.py"))
    source_files += list((PROJECT_ROOT / "analysis" / "templates" / "analysis" / "app").rglob("*.html"))
    token = re.compile(r"\b\d+\b")
    for path in source_files:
        cleaned = "\n".join(line.split("#", 1)[0] for line in
                            path.read_text(encoding="utf-8").splitlines())
        for tok in token.findall(cleaned):
            assert tok not in BASELINE_NUMBERS, f"{path.name} 含硬编码基线数字 {tok}"


def test_settings_static_config_local():
    assert settings.STATIC_URL == "/static/"
    assert STATIC_DIR.is_dir()
    assert any(STATIC_DIR.iterdir())
