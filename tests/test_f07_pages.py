"""F07 页面验收：八入口渲染、空/缺失/错误态、FakeGateway 与 RealGateway 双跑。

不依赖开发库、var/ 或外网：RealGateway 在测试库登记 tests/fixtures/v3，
快照根目录重定向到 tmp_path。
"""
from __future__ import annotations

import pytest
from django.test import Client

from analysis.services import gateway
from analysis.services.fake_gateway import FakeGateway


@pytest.fixture
def fake_gw():
    gateway.set_gateway(FakeGateway())
    yield
    gateway.reset_gateway()


def _sid(repo: str) -> str:
    env = gateway.list_snapshots(repo=repo)
    assert env["error"] is None
    return env["data"]["items"][0]["snapshot_id"]


# ----------------------------------------------------------------------
# FakeGateway：八入口
# ----------------------------------------------------------------------
def test_overview_lists_snapshots(fake_gw):
    resp = Client().get("/app/")
    assert resp.status_code == 200
    html = resp.content.decode()
    assert "fixture/alpha" in html and "fixture/beta" in html


def test_overview_snapshot_detail(fake_gw):
    sid = _sid("fixture/alpha")
    resp = Client().get(f"/app/snapshots/{sid}/")
    assert resp.status_code == 200
    html = resp.content.decode()
    assert "fixture/alpha" in html
    assert "月度提交趋势" in html and "热点文件排行" in html


def test_repos_page(fake_gw):
    resp = Client().get("/app/repos/")
    assert resp.status_code == 200
    assert "fixture/gamma" in resp.content.decode()


@pytest.mark.parametrize("section", ["changesets", "files", "functions"])
def test_changes_sections(fake_gw, section):
    sid = _sid("fixture/alpha")
    resp = Client().get(f"/app/snapshots/{sid}/changes/?section={section}")
    assert resp.status_code == 200
    assert section in resp.content.decode()


def test_edges_page(fake_gw):
    sid = _sid("fixture/alpha")
    resp = Client().get(f"/app/snapshots/{sid}/edges/")
    assert resp.status_code == 200
    html = resp.content.decode()
    assert "缺陷关联" in html and "落地信息" in html


def test_research_page(fake_gw):
    sid = _sid("fixture/alpha")
    resp = Client().get(f"/app/snapshots/{sid}/research/")
    assert resp.status_code == 200
    html = resp.content.decode()
    assert "RQ1" in html and "RQ2" in html and "RQ3" in html
    # 未获批主统计必须明确标注，不得出现“已批准主统计”
    assert "主统计未获批" in html


def test_exports_page(fake_gw):
    sid = _sid("fixture/alpha")
    resp = Client().get(f"/app/snapshots/{sid}/exports/")
    assert resp.status_code == 200
    assert "summary.json" in resp.content.decode()


def test_compare_page_form(fake_gw):
    resp = Client().get("/app/compare/")
    assert resp.status_code == 200
    assert "仓库并排对比" in resp.content.decode()


# ----------------------------------------------------------------------
# 空 / 缺失 / 错误态
# ----------------------------------------------------------------------
def test_research_unavailable_for_partial(fake_gw):
    sid = _sid("fixture/partial")
    resp = Client().get(f"/app/snapshots/{sid}/research/")
    assert resp.status_code == 409
    assert "REPORT_UNAVAILABLE" in resp.content.decode()


def test_empty_snapshot_rows_render_empty_state(fake_gw):
    sid = _sid("fixture/empty")
    resp = Client().get(f"/app/snapshots/{sid}/edges/")
    assert resp.status_code == 200
    assert "没有匹配的关联边" in resp.content.decode()


def test_not_found_snapshot(fake_gw):
    resp = Client().get("/app/snapshots/00000000-0000-0000-0000-000000000000/")
    assert resp.status_code == 404


def test_invalid_uuid_returns_404(fake_gw):
    resp = Client().get("/app/snapshots/not-a-uuid/")
    assert resp.status_code == 404


def test_section_unavailable_status(fake_gw):
    sid = _sid("fixture/empty")
    resp = Client().get(f"/app/snapshots/{sid}/changes/?section=files")
    assert resp.status_code == 409
    assert "SECTION_UNAVAILABLE" in resp.content.decode()


# ----------------------------------------------------------------------
# RealGateway：登记夹具后的只读页面
# ----------------------------------------------------------------------
@pytest.fixture
def snapshot_root(tmp_path, settings):
    root = tmp_path / "snapshots"
    settings.PYREPO_SNAPSHOT_DIR = root
    return root


@pytest.fixture
def real_gw(snapshot_root, db):
    from analysis.services import snapshots as snapshot_service
    for case in ("normal", "normal-peer", "empty", "partial", "gamma"):
        snapshot_service.register_from_fixture(case)
    gateway.set_gateway(gateway.RealGateway())
    yield
    gateway.reset_gateway()


def _real_sid(repo: str) -> str:
    env = gateway.list_snapshots(repo=repo)
    assert env["error"] is None
    return env["data"]["items"][0]["snapshot_id"]


def test_real_overview_and_rows(real_gw):
    sid = _real_sid("fixture/alpha")
    client = Client()
    for url in (f"/app/snapshots/{sid}/", f"/app/snapshots/{sid}/edges/",
                f"/app/snapshots/{sid}/changes/?section=files",
                f"/app/snapshots/{sid}/changes/?section=functions",
                f"/app/snapshots/{sid}/research/",
                f"/app/snapshots/{sid}/exports/"):
        resp = client.get(url)
        assert resp.status_code == 200, url


def test_real_compare_tolerates_stub(real_gw):
    """C0 阶段 RealGateway.compare 可能仍是桩（NOT_IMPLEMENTED）；
    页面必须正确渲染错误态，而不是 500。"""
    alpha = _real_sid("fixture/alpha")
    beta = _real_sid("fixture/beta")
    resp = Client().get(f"/app/compare/?snapshot={alpha}&snapshot={beta}")
    assert resp.status_code in (200, 501)
    if resp.status_code == 501:
        assert "NOT_IMPLEMENTED" in resp.content.decode()
