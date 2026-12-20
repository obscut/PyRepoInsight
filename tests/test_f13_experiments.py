"""D3 实验中心页面验收（只读、离线、自包含）。

不依赖根数据库、var/ 或外网：实验产物在 tmp_path 内按真实 F11 产物结构生成，
经 settings.PYREPO_EXPERIMENT_DIR 注入。覆盖：
- 三区块（属性测试 / 动态分析 / 实验记录）渲染与字段容错；
- 最小反例 HTML 转义；空态、损坏 JSON、非法路由（404/400）；
- 视图源码无 subprocess / eval / exec 调用；静态资源无外网引用；
- 导航链接存在；不泄露服务器绝对路径。
"""
from __future__ import annotations

import json
import pathlib
import re

import pytest
from django.test import Client

PROJECT_ROOT = pathlib.Path(__file__).resolve().parents[1]

NEEDLES = ("tools.experiments", "tools/experiments", "runner.py",
           "trace_summary", "F11-lab", "hypothesis")


def _write_json(root: pathlib.Path, rel: str, obj) -> None:
    target = root / rel
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(json.dumps(obj, ensure_ascii=False), encoding="utf-8")


@pytest.fixture
def experiment_root(tmp_path, settings):
    root = tmp_path / "experiments"
    settings.PYREPO_EXPERIMENT_DIR = root

    lab = {
        "experiment_id": "F11-lab",
        "title": "F11 B1 自有教学模糊实验",
        "data_source": "自有教学样例；非真实项目执行记录",
        "tool_versions": {"python": "3.13.15", "hypothesis": "6.177.1", "coverage": "7.18.0"},
        "environment": {"platform": "Windows-11",
                        "isolation": {"tokens_stripped": True, "socket_blocked": True}},
        "budget": {"seeds": [1, 2, 3], "max_examples": 300, "time_budget_seconds": 60.0,
                   "early_stop_rule": "达到预算先到为准；发现违反即停止并收缩最小反例"},
        "command": [".venv\\Scripts\\python.exe", "--output",
                    "D:\\project\\PyRepoInsight\\var\\extensions\\F11-lab"],
        "started_at": "2026-12-20T08:17:12+00:00",
        "finished_at": "2026-12-20T08:17:17+00:00",
        "runs": [
            {"property_id": "units_roundtrip", "title": "整数单位换算往返",
             "basis": "字节往返守恒：往返后字节数应等于输入字节数",
             "version": "buggy", "seed": 1, "scenario": "counterexample",
             "status": "FAIL_VIOLATION", "examples": 13, "elapsed_seconds": 0.25,
             "stop_reason": "VIOLATION_FOUND",
             "counterexample": "<img src=x onerror=alert(1)>",
             "expected": 1, "actual": 0, "message": "往返后字节数 == 输入字节数",
             "replay_command": '".venv\\Scripts\\python.exe" "tools\\experiments\\runner.py" --replay units_roundtrip --version buggy --input-json "minimal_inputs\\u1.json"',
             "minimal_input_file": "minimal_inputs\\u1.json"},
            {"property_id": "units_roundtrip", "title": "整数单位换算往返",
             "version": "fixed", "seed": 1, "scenario": "zero_discovery",
             "status": "PASS_ZERO_DISCOVERY", "examples": 300, "elapsed_seconds": 0.17,
             "stop_reason": "COMPLETED_ZERO_DISCOVERY", "counterexample": None,
             "expected": None, "actual": None, "message": "预算内未发现反例",
             "replay_command": "", "minimal_input_file": ""},
        ],
        "summary": {"FAIL_VIOLATION": 1, "PASS_ZERO_DISCOVERY": 1},
        "limits": ["样例为自造教学代码，结论不外推到真实仓库。"],
    }
    _write_json(root, "lab/experiment.json", lab)
    (root / "lab" / "replay_commands.txt").write_text(
        '".venv\\Scripts\\python.exe" "tools\\experiments\\runner.py" --replay units_roundtrip --version buggy --input-json "minimal_inputs\\u1.json"',
        encoding="utf-8")

    coverage = {
        "experiment_id": "F11-dynamic",
        "note": "动态覆盖与静态复杂度分列；分支总数为 0 时分支比例为空。",
        "comparisons": [
            {"property_id": "units_roundtrip", "title": "整数单位换算往返",
             "samples": [0, 1, 1024],
             "functions": [
                 {"function": "to_bytes", "versions": {
                     "buggy": {"qualified_name": "units.buggy.to_bytes", "calls": 4,
                               "executed_lines": [33], "exceptions": [],
                               "branch_executed": 1, "branch_total": 2, "branch_ratio": 0.5},
                     "fixed": {"qualified_name": "units.fixed.to_bytes", "calls": 4,
                               "executed_lines": [30], "exceptions": [],
                               "branch_executed": 1, "branch_total": 2, "branch_ratio": 0.5}}}]},
        ],
    }
    _write_json(root, "dynamic/coverage.json", coverage)
    trace = {"experiment_id": "F11-dynamic-trace",
             "fields": ["calls", "executed_lines", "exceptions"],
             "excluded": ["局部变量", "用户正文", "绝对路径"], "comparisons": []}
    _write_json(root, "dynamic/trace.json", trace)
    _write_json(root, "dynamic/experiment.json", {"experiment_id": "F11-dynamic",
                                                  "status": "PASS"})

    # 损坏 JSON：页面应优雅降级，不 500
    (root / "broken").mkdir()
    (root / "broken" / "experiment.json").write_text("{not valid json", encoding="utf-8")
    # 空目录：无产物
    (root / "empty").mkdir()
    return root


# ----------------------------------------------------------------------
# 三区块渲染
# ----------------------------------------------------------------------
def test_index_renders_three_sections(experiment_root):
    resp = Client().get("/app/experiments/")
    assert resp.status_code == 200
    html = resp.content.decode()

    # 三个区块标题均在
    assert "属性测试" in html and "动态分析" in html and "实验记录" in html

    # 属性测试：性质标题、依据、缺陷版/修正版对照、反例输入、重放命令
    assert "整数单位换算往返" in html
    assert "字节往返守恒" in html
    assert "FAIL_VIOLATION" in html and "PASS_ZERO_DISCOVERY" in html
    assert "最小反例输入" in html and "重放命令" in html

    # 动态分析：函数限定名、调用次数、分支覆盖比例
    assert "to_bytes" in html and "units.buggy.to_bytes" in html
    assert "50.00%" in html
    assert "追踪字段" in html and "排除项" in html

    # 实验记录：版本、种子、限制、隔离声明
    assert "3.13.15" in html and "种子" in html
    assert "样例为自造教学代码" in html and "tokens_stripped" in html


def test_detail_and_section_routes(experiment_root):
    client = Client()
    resp = client.get("/app/experiments/lab/")
    assert resp.status_code == 200
    assert "整数单位换算往返" in resp.content.decode()

    resp = client.get("/app/experiments/lab/properties/")
    assert resp.status_code == 200
    assert "属性测试" in resp.content.decode()

    resp = client.get("/app/experiments/dynamic/dynamic/")
    assert resp.status_code == 200
    assert "to_bytes" in resp.content.decode()


# ----------------------------------------------------------------------
# 转义安全 / 路径脱敏
# ----------------------------------------------------------------------
def test_counterexample_xss_escaped(experiment_root):
    resp = Client().get("/app/experiments/lab/")
    html = resp.content.decode()
    assert "&lt;img" in html
    assert "<img src=x" not in html
    # 注入的事件处理器不得以原始标签形态出现在页面
    assert "onerror=alert(1)>" not in html


def test_no_absolute_path_leak(experiment_root):
    resp = Client().get("/app/experiments/lab/")
    html = resp.content.decode()
    assert "D:\\" not in html
    assert "var/extensions" not in html.replace("\\", "/")
    # 不回显服务器根目录标记
    assert "<实验产物目录>" in html or "（路径已脱敏）" in html


# ----------------------------------------------------------------------
# 空态 / 异常态
# ----------------------------------------------------------------------
def test_missing_products_empty_state(tmp_path, settings):
    settings.PYREPO_EXPERIMENT_DIR = tmp_path / "nope"
    settings.PYREPO_EXPERIMENT_SAMPLE_DIR = tmp_path / "no-sample"
    resp = Client().get("/app/experiments/")
    assert resp.status_code == 200
    html = resp.content.decode()
    assert "暂无实验产物" in html
    assert "Traceback" not in html


def test_corrupt_and_empty_dir_graceful(experiment_root):
    client = Client()
    resp = client.get("/app/experiments/broken/")
    assert resp.status_code == 200
    html = resp.content.decode()
    assert "Traceback" not in html
    assert "暂无" in html

    resp2 = client.get("/app/experiments/empty/")
    assert resp2.status_code == 200
    assert "Traceback" not in resp2.content.decode()


def test_minimal_metadata_tolerant(tmp_path, settings):
    root = tmp_path / "exps"
    settings.PYREPO_EXPERIMENT_DIR = root
    (root / "mini").mkdir(parents=True, exist_ok=True)
    (root / "mini" / "experiment.json").write_text(
        json.dumps({"experiment_id": "mini"}), encoding="utf-8")
    resp = Client().get("/app/experiments/mini/")
    assert resp.status_code == 200
    assert "mini" in resp.content.decode()


# ----------------------------------------------------------------------
# 非法路由 404 / 400
# ----------------------------------------------------------------------
def test_unknown_id_404(experiment_root):
    resp = Client().get("/app/experiments/no-such/")
    assert resp.status_code == 404


def test_invalid_section_400(experiment_root):
    resp = Client().get("/app/experiments/lab/evil/")
    assert resp.status_code == 400


def test_traversal_blocked(experiment_root):
    client = Client()
    resp = client.get("/app/experiments/..%2F..%2Fetc/")
    assert resp.status_code == 404
    resp = client.get("/app/experiments/lab/..%2Fbroken/")
    assert resp.status_code in (400, 404)


# ----------------------------------------------------------------------
# 只读约束：视图源码无执行接口
# ----------------------------------------------------------------------
def test_view_source_has_no_execution():
    banned = ("subprocess", "eval(", "exec(", "os.system", "popen", "os.popen")
    for rel in ("analysis/web/experiment_views.py",):
        text = (PROJECT_ROOT / rel).read_text(encoding="utf-8")
        for token in banned:
            assert token not in text, f"{rel} 包含禁用调用 {token}"


def test_web_layer_has_no_experiment_tool_reference():
    """新代码不得引用实验工具模块/目录/命令名（与 F14 口径一致）。"""
    roots = [PROJECT_ROOT / "analysis" / "web",
             PROJECT_ROOT / "analysis" / "templates",
             PROJECT_ROOT / "analysis" / "static"]
    for root in roots:
        for path in root.rglob("*"):
            if not path.is_file() or path.suffix not in (".py", ".html", ".css", ".js"):
                continue
            text = path.read_text(encoding="utf-8", errors="replace")
            for needle in NEEDLES:
                assert needle not in text, f"{path.name} 引用了 {needle}"


# ----------------------------------------------------------------------
# 离线静态化 / 导航入口
# ----------------------------------------------------------------------
def test_no_external_http_references():
    refs = []
    roots = [PROJECT_ROOT / "analysis" / "templates" / "analysis" / "app" / "experiments",
             PROJECT_ROOT / "analysis" / "static"]
    for root in roots:
        for path in root.rglob("*"):
            if not path.is_file() or path.suffix not in (".html", ".css", ".js"):
                continue
            text = path.read_text(encoding="utf-8", errors="replace")
            for match in re.finditer(r"https?://[^\s\"'<>)]+", text):
                url = match.group(0)
                if "w3.org/2000/svg" in url:
                    continue
                refs.append((path.name, url))
    assert refs == [], f"存在外网引用：{refs}"


def test_nav_link_present(experiment_root):
    resp = Client().get("/app/experiments/")
    html = resp.content.decode()
    assert '/app/experiments/"' in html or 'href="/app/experiments/"' in html


def test_nav_link_on_overview():
    resp = Client().get("/app/")
    assert resp.status_code == 200
    assert 'href="/app/experiments/"' in resp.content.decode()
