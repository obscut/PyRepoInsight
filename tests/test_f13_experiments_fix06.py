"""FIX-06 实验中心独立安装体验验收。

离线、自包含：不依赖根库 var/、根数据库或外网。覆盖：
- 配置目录为空时回退展示随包内置示例，并标注为 FIXTURE 示例；
- 空态给出放置路径、一条可执行命令与环境变量指引；
- tmp 独立目录按说明放入产物后可见，且配置目录优先于示例；
- 缺失 / 损坏产物优雅降级，不 500；
- 管理命令复制内置示例、从外部目录导入，命令源码无执行接口。
"""
from __future__ import annotations

import json
import pathlib

import pytest
from django.core.management import call_command
from django.test import Client

PROJECT_ROOT = pathlib.Path(__file__).resolve().parents[1]
SAMPLE_DIR = PROJECT_ROOT / "analysis" / "fixtures" / "experiments"

#: 与 F14 口径一致的 Web 层禁用引用
NEEDLES = ("tools.experiments", "tools/experiments", "runner.py",
           "trace_summary", "F11-lab", "hypothesis")
BANNED_CALLS = ("subprocess", "eval(", "exec(", "os.system", "popen", "os.popen")


def _write_json(root: pathlib.Path, rel: str, obj: dict) -> None:
    target = root / rel
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(json.dumps(obj, ensure_ascii=False), encoding="utf-8")


# ----------------------------------------------------------------------
# 内置示例回退
# ----------------------------------------------------------------------
def test_index_falls_back_to_bundled_sample(tmp_path, settings):
    """配置目录缺失时，页面回退展示随包示例并标注为教学示例。"""
    settings.PYREPO_EXPERIMENT_DIR = tmp_path / "missing"
    client = Client()
    resp = client.get("/app/experiments/")
    assert resp.status_code == 200
    html = resp.content.decode()
    assert "教学示例：整数单位换算往返" in html
    assert "内置示例" in html
    # 示例模式下仍保留命令指引，便于教师切换到正式产物
    assert "experiments_setup" in html
    # 示例详情与单区块路由同样可解析（回退目录解析）
    detail = client.get("/app/experiments/demo-roundtrip/")
    assert detail.status_code == 200
    section = client.get("/app/experiments/demo-roundtrip/records/")
    assert section.status_code == 200


# ----------------------------------------------------------------------
# 空态指引
# ----------------------------------------------------------------------
def test_empty_state_guidance(tmp_path, settings):
    """配置目录与示例目录均缺失时，空态给出路径、命令、环境变量。"""
    settings.PYREPO_EXPERIMENT_DIR = tmp_path / "no-products"
    settings.PYREPO_EXPERIMENT_SAMPLE_DIR = tmp_path / "no-sample"
    resp = Client().get("/app/experiments/")
    assert resp.status_code == 200
    html = resp.content.decode()
    assert "暂无实验产物" in html
    # 放置路径与固定文件名
    assert "var/extensions/experiments" in html
    assert "experiment.json" in html
    assert "coverage.json" in html and "trace.json" in html
    # 一条可执行命令 + 环境变量约定
    assert "experiments_setup" in html
    assert "PYREPO_EXPERIMENT_DIR" in html
    assert "Traceback" not in html


# ----------------------------------------------------------------------
# tmp 独立目录按说明加载后可见
# ----------------------------------------------------------------------
def test_loaded_products_visible_in_tmp_dir(tmp_path, settings):
    """独立目录内放入产物后页面可见；配置目录有产物时不回退示例。"""
    settings.PYREPO_EXPERIMENT_DIR = tmp_path / "products"
    _write_json(tmp_path / "products", "demo/experiment.json", {
        "experiment_id": "demo", "title": "独立目录示例实验",
        "runs": [{"property_id": "p1", "title": "性质一", "version": "buggy",
                  "status": "FAIL_VIOLATION", "examples": 5, "seed": 1}],
        "limits": ["独立目录产物，不依赖根库 var。"],
    })
    resp = Client().get("/app/experiments/")
    assert resp.status_code == 200
    html = resp.content.decode()
    assert "独立目录示例实验" in html
    assert "教学示例：整数单位换算往返" not in html

    detail = Client().get("/app/experiments/demo/")
    assert detail.status_code == 200
    assert "性质一" in detail.content.decode()


# ----------------------------------------------------------------------
# 缺失 / 损坏产物降级
# ----------------------------------------------------------------------
def test_missing_and_corrupt_products_degrade(tmp_path, settings):
    """缺 experiment.json、JSON 损坏均不 500，各区块走空态容错。"""
    settings.PYREPO_EXPERIMENT_DIR = tmp_path / "products"
    settings.PYREPO_EXPERIMENT_SAMPLE_DIR = tmp_path / "no-sample"
    (tmp_path / "products" / "only-text").mkdir(parents=True)
    (tmp_path / "products" / "only-text" / "replay_commands.txt").write_text(
        "演示行", encoding="utf-8")
    (tmp_path / "products" / "broken").mkdir()
    (tmp_path / "products" / "broken" / "experiment.json").write_text(
        "{bad", encoding="utf-8")

    client = Client()
    resp = client.get("/app/experiments/")
    assert resp.status_code == 200
    assert "Traceback" not in resp.content.decode()
    for sid in ("only-text", "broken"):
        detail = client.get(f"/app/experiments/{sid}/")
        assert detail.status_code == 200
        assert "Traceback" not in detail.content.decode()


# ----------------------------------------------------------------------
# 管理命令：复制内置示例 / 外部导入
# ----------------------------------------------------------------------
def test_command_setup_copies_sample(tmp_path, settings):
    """命令把内置示例复制到配置目录；重复运行跳过，--force 覆盖。"""
    dest = tmp_path / "products"
    settings.PYREPO_EXPERIMENT_DIR = dest
    call_command("experiments_setup")
    assert (dest / "demo-roundtrip" / "experiment.json").exists()

    # 重复运行：已存在子目录跳过，不报错
    call_command("experiments_setup")
    assert (dest / "demo-roundtrip" / "experiment.json").exists()

    # --force 覆盖
    call_command("experiments_setup", force=True)
    assert (dest / "demo-roundtrip" / "experiment.json").exists()


def test_command_setup_imports_source(tmp_path, settings):
    """--source 从外部目录导入离线产物。"""
    source = tmp_path / "external"
    _write_json(source, "ext-a/experiment.json",
                {"experiment_id": "ext-a", "title": "外部产物"})
    dest = tmp_path / "products"
    settings.PYREPO_EXPERIMENT_DIR = dest
    call_command("experiments_setup", source=str(source))
    assert (dest / "ext-a" / "experiment.json").exists()


def test_command_setup_missing_source_raises(tmp_path, settings):
    """来源目录缺失时给出明确错误，不静默成功。"""
    settings.PYREPO_EXPERIMENT_DIR = tmp_path / "products"
    settings.PYREPO_EXPERIMENT_SAMPLE_DIR = tmp_path / "no-sample"
    with pytest.raises(Exception):
        call_command("experiments_setup")


# ----------------------------------------------------------------------
# 只读与离线约束
# ----------------------------------------------------------------------
def test_command_and_sample_no_execution():
    """命令源码无执行接口；示例产物不含 Web 层禁用引用。"""
    cmd_path = (PROJECT_ROOT / "analysis" / "management" / "commands"
                / "experiments_setup.py")
    text = cmd_path.read_text(encoding="utf-8")
    for token in BANNED_CALLS:
        assert token not in text, f"命令源码包含禁用调用 {token}"

    for path in SAMPLE_DIR.rglob("*"):
        if not path.is_file():
            continue
        sample_text = path.read_text(encoding="utf-8", errors="replace")
        for needle in NEEDLES:
            assert needle not in sample_text, f"{path.name} 含禁用引用 {needle}"
