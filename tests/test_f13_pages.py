"""F13 页面验收（D 线 · 页面优化）。

离线、自包含：RealGateway 在测试库登记 tests/fixtures/v3，快照根目录重定向到
tmp_path；不依赖根 DB、var/ 或外网。覆盖：
- 案例列表 / 详情 200、#758 / #814 / 状态枚举 / 409 / 404 / 400 / XSS 转义；
- 总览元信息、切换快照无残留；比较趋势图、原始/归一化切换控件、409 错误态；
- 静态资源本地化、Diff 响应式标记与媒体查询存在。
"""
from __future__ import annotations

import pathlib
import re

import pytest
from django.test import Client

from analysis.services import contracts as C
from analysis.services import gateway
from analysis.services import snapshots as snapshot_service


@pytest.fixture
def snapshot_root(tmp_path, settings):
    root = tmp_path / "snapshots"
    settings.PYREPO_SNAPSHOT_DIR = root
    return root


@pytest.fixture
def real_gw(snapshot_root, db):
    for case in ("normal", "normal-peer", "empty", "partial", "gamma"):
        snapshot_service.register_from_fixture(case)
    gateway.set_gateway(gateway.RealGateway())
    yield
    gateway.reset_gateway()


def _sid(repo: str) -> str:
    env = gateway.list_snapshots(repo=repo)
    assert env["error"] is None
    return env["data"]["items"][0]["snapshot_id"]


# ----------------------------------------------------------------------
# 案例列表 / 详情
# ----------------------------------------------------------------------
def test_cases_list_200_and_fixture_badge(real_gw):
    sid = _sid("fixture/alpha")
    resp = Client().get(f"/app/snapshots/{sid}/cases/")
    assert resp.status_code == 200
    html = resp.content.decode()
    for cid in ("758", "721", "1032", "814", "792", "901", "902", "903", "904"):
        assert cid in html
    assert "FIXTURE" in html
    assert "F12-metrics-1" in html


def test_case_758_decode_cc_and_loc(real_gw):
    sid = _sid("fixture/alpha")
    resp = Client().get(f"/app/snapshots/{sid}/cases/758/")
    assert resp.status_code == 200
    html = resp.content.decode()
    # 包含匹配：夹具为全限定名，真实导出以 `.DeflateDecoder.decode` 结尾
    assert "DeflateDecoder.decode" in html
    # 配对前后 CC 2→3、ΔLOC +5（来自案例区块，页面不重算）
    assert "ΔCC 1" in html
    assert "ΔLOC 5" in html
    # 合成样例醒目标识
    assert "合成样例" in html


def test_case_814_missing_cc_not_zero(real_gw):
    sid = _sid("fixture/alpha")
    resp = Client().get(f"/app/snapshots/{sid}/cases/814/")
    assert resp.status_code == 200
    html = resp.content.decode()
    assert "alpha.report.summarize" in html
    # 旧侧 LOC 86 仍展示；块 CC 为空显示“—（不可估）”，不得补 0
    assert "86" in html
    assert "不可估" in html


def test_case_1032_non_python_loc_kept(real_gw):
    sid = _sid("fixture/alpha")
    resp = Client().get(f"/app/snapshots/{sid}/cases/1032/")
    assert resp.status_code == 200
    html = resp.content.decode()
    # 非 Python 文件保留 LOC/SLOC；块 CC 与嵌套不可估，显示“—（不可估）”，不得补 0
    assert "40" in html and "50" in html
    assert "36" in html and "46" in html
    assert "不可估" in html
    assert "NOT_PYTHON" in html


def test_case_pairs_list_rendered(real_gw):
    inner = gateway.get_gateway()
    case = {
        "case_id": "p1", "label": "fixture", "title": "多函数文件",
        "issue_number": None, "pr_number": None,
        "shas": {"base": None, "head": None}, "evidence": {},
        "files": [{
            "status": "M", "category": "PRODUCTION",
            "old_path": "pkg/mod.py", "new_path": "pkg/mod.py",
            "churn": {"added": 3, "deleted": 1},
            "before": {"loc": 12, "sloc": 10, "max_block_cc": 3, "max_nesting": 1},
            "after": {"loc": 15, "sloc": 13, "max_block_cc": 4, "max_nesting": 2},
            "delta": None, "pair": None, "missing": [], "diff": None,
            "pairs": [
                {"status": "matched", "qualified_name": "pkg.mod.func_a",
                 "before": {"cc": 2, "loc": 6, "sloc": 5, "max_nesting": 1},
                 "after": {"cc": 3, "loc": 8, "sloc": 7, "max_nesting": 2},
                 "reason": ""},
                {"status": "matched", "qualified_name": "pkg.mod.func_b",
                 "before": {"cc": 1, "loc": 4, "sloc": 3, "max_nesting": 0},
                 "after": {"cc": 1, "loc": 5, "sloc": 4, "max_nesting": 0},
                 "reason": ""},
            ],
        }],
        "summary": {"files_total": 1, "production_files": 1, "production_churn": None,
                    "functions_changed": 2, "missing_count": 0, "missing": []},
    }
    gateway.set_gateway(_StubGateway(inner, case))
    sid = _sid("fixture/alpha")
    resp = Client().get(f"/app/snapshots/{sid}/cases/p1/")
    assert resp.status_code == 200
    html = resp.content.decode()
    assert "全部配对（2）" in html
    assert "pkg.mod.func_a" in html
    assert "pkg.mod.func_b" in html


@pytest.mark.parametrize("cid,label,reason", [
    ("901", "删除", "NO_COUNTERPART"),
    ("902", "纯改名", "PURE_RENAME"),
    ("903", "配对歧义", "AMBIGUOUS_NAME"),
    ("904", "无源码", "NO_OBJECT"),
])
def test_case_state_labels(real_gw, cid, label, reason):
    sid = _sid("fixture/alpha")
    resp = Client().get(f"/app/snapshots/{sid}/cases/{cid}/")
    assert resp.status_code == 200
    html = resp.content.decode()
    assert label in html
    assert reason in html


def test_case_792_excluded_production(real_gw):
    sid = _sid("fixture/alpha")
    resp = Client().get(f"/app/snapshots/{sid}/cases/792/")
    assert resp.status_code == 200
    html = resp.content.decode()
    assert "SOURCE_EXCLUDED_PRODUCTION" in html


@pytest.mark.parametrize("repo", ["fixture/empty", "fixture/partial", "fixture/gamma"])
def test_cases_409_without_block(real_gw, repo):
    sid = _sid(repo)
    resp = Client().get(f"/app/snapshots/{sid}/cases/")
    assert resp.status_code == 409
    html = resp.content.decode()
    assert "SECTION_UNAVAILABLE" in html
    # 错误页可读，不泄露堆栈
    assert "Traceback" not in html


def test_case_detail_404(real_gw):
    sid = _sid("fixture/alpha")
    resp = Client().get(f"/app/snapshots/{sid}/cases/9999/")
    assert resp.status_code == 404
    assert "NOT_FOUND" in resp.content.decode()


@pytest.mark.parametrize("bad_id", ["..", "a" * 33])
def test_case_detail_400_invalid(real_gw, bad_id):
    sid = _sid("fixture/alpha")
    resp = Client().get(f"/app/snapshots/{sid}/cases/{bad_id}/")
    assert resp.status_code == 400
    assert "INVALID_PARAM" in resp.content.decode()


class _StubGateway:
    """包装 RealGateway，仅替换案例两个接口，注入含 XSS 的案例文本。"""

    def __init__(self, inner, case):
        self._inner = inner
        self._case = case

    def __getattr__(self, name):
        return getattr(self._inner, name)

    def list_cases(self, sid):
        return {"snapshot_id": sid, "repo": "stub", "origin": "FIXTURE",
                "rule_version": "t", "items": [], "total": 0}

    def get_case(self, sid, cid):
        return {"snapshot_id": sid, "repo": "stub", "origin": "FIXTURE",
                "rule_version": "t", "case": self._case}


def test_case_xss_escaped(real_gw):
    inner = gateway.get_gateway()
    payload = "<img src=x onerror=alert(1)>"
    case = {
        "case_id": "x1", "label": "fixture", "title": payload,
        "issue_number": None, "pr_number": None,
        "shas": {"base": None, "head": None}, "evidence": {},
        "files": [],
        "summary": {"files_total": 0, "production_files": 0, "production_churn": None,
                    "functions_changed": 0, "missing_count": 0, "missing": []},
    }
    gateway.set_gateway(_StubGateway(inner, case))
    sid = _sid("fixture/alpha")
    resp = Client().get(f"/app/snapshots/{sid}/cases/x1/")
    html = resp.content.decode()
    assert "&lt;img" in html
    assert "<img src=x" not in html


# ----------------------------------------------------------------------
# 总览元信息 / 快照切换
# ----------------------------------------------------------------------
def test_overview_meta_and_cases_link(real_gw):
    sid = _sid("fixture/alpha")
    resp = Client().get(f"/app/snapshots/{sid}/")
    assert resp.status_code == 200
    html = resp.content.decode()
    assert "fixture/alpha" in html
    assert "FIXTURE" in html
    assert "可用范围" in html
    assert f"/app/snapshots/{sid}/cases/" in html


def test_switch_snapshot_no_stale_data(real_gw):
    alpha = _sid("fixture/alpha")
    beta = _sid("fixture/beta")
    client = Client()
    r1 = client.get(f"/app/snapshots/{alpha}/")
    assert "fixture/alpha" in r1.content.decode()
    r2 = client.get(f"/app/snapshots/{beta}/")
    html2 = r2.content.decode()
    # 当前快照面板展示 beta；侧栏快照列表属于导航，不计为残留
    assert "fixture/beta" in html2
    assert "2020-01-01T00:00:00Z" in html2


# ----------------------------------------------------------------------
# 比较页：趋势图 / 尺度切换 / 错误态
# ----------------------------------------------------------------------
def test_compare_trend_and_scale_controls(real_gw):
    alpha = _sid("fixture/alpha")
    beta = _sid("fixture/beta")
    resp = Client().get(f"/app/compare/?snapshot={alpha}&snapshot={beta}")
    assert resp.status_code == 200
    html = resp.content.decode()
    assert "chart-compare-trend" in html
    assert 'data-scale="raw"' in html
    assert 'data-scale="normalized"' in html
    assert "data-row-scale" in html
    assert "data-compare-months" in html


def test_compare_incompatible_shows_reason(real_gw):
    alpha = _sid("fixture/alpha")
    gamma = _sid("fixture/gamma")
    resp = Client().get(f"/app/compare/?snapshot={alpha}&snapshot={gamma}")
    assert resp.status_code == 409
    html = resp.content.decode()
    assert "INCOMPATIBLE_WINDOW" in html or "HISTORY_MISSING" in html
    # 比较失败时不残留旧指标表
    assert "指标并排表" not in html


def test_compare_duplicate_snapshot_rejected(real_gw):
    """重复勾选同一快照：网关拒绝，结果区/指标表/趋势图/对照表均不残留。"""
    alpha = _sid("fixture/alpha")
    beta = _sid("fixture/beta")
    resp = Client().get(
        f"/app/compare/?snapshot={alpha}&snapshot={alpha}&snapshot={beta}"
    )
    assert resp.status_code == 400
    html = resp.content.decode()
    assert "INVALID_PARAM" in html
    assert "参与比较的快照不得重复" in html
    assert "指标并排表" not in html
    assert "快照对照" not in html
    # 趋势图挂载节点与月度序列脚本仅在结果区渲染；内联脚本里的 getElementById 引用不代表节点存在
    assert '<div id="chart-compare-trend">' not in html
    assert '<script id="data-compare-months"' not in html


def test_compare_single_and_empty_show_hint(real_gw):
    """单选 / 空选：进入空态提示块，不渲染陈旧结果表与趋势图。"""
    alpha = _sid("fixture/alpha")
    client = Client()

    single = client.get(f"/app/compare/?snapshot={alpha}")
    assert single.status_code == 200
    single_html = single.content.decode()
    assert "尚未选择快照" in single_html
    assert "指标并排表" not in single_html
    assert '<div id="chart-compare-trend">' not in single_html
    assert '<script id="data-compare-months"' not in single_html

    empty = client.get("/app/compare/")
    assert empty.status_code == 200
    empty_html = empty.content.decode()
    assert "尚未选择快照" in empty_html
    assert "指标并排表" not in empty_html
    assert '<div id="chart-compare-trend">' not in empty_html
    assert '<script id="data-compare-months"' not in empty_html


# ----------------------------------------------------------------------
# 离线静态化 / Diff 响应式
# ----------------------------------------------------------------------
def test_diff_responsive_markup_present(real_gw):
    sid = _sid("fixture/alpha")
    resp = Client().get(f"/app/snapshots/{sid}/cases/758/")
    html = resp.content.decode()
    assert "diff-panes" in html
    assert "diff-unified" in html


def test_css_has_desktop_breakpoint():
    css = (pathlib.Path("analysis/static/app.css")).read_text(encoding="utf-8")
    assert "1024px" in css


def test_no_external_http_references():
    root = pathlib.Path("analysis")
    refs = []
    for p in list((root / "static").rglob("*")) + list((root / "templates").rglob("*.html")):
        if p.is_file():
            text = p.read_text(encoding="utf-8")
            for m in re.finditer(r"https?://[^\s\"'<>)]+", text):
                url = m.group(0)
                # SVG 命名空间标识（w3.org/2000/svg）不是可抓取的外链资源
                if "w3.org/2000/svg" in url:
                    continue
                refs.append((p.name, url))
    assert refs == [], f"存在外网引用：{refs}"
