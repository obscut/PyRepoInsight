"""F11 · B2 静态 × 动态 × 反例 联合展示测试（joint_view.py）。

依赖未安装时整体 skip。覆盖：
- 静态指标（LOC / 函数 CC）与动态结果（分支覆盖 / 调用路径）按版本并列；
- 路径对照从动态产物透传；缺产物时显式空态，不填 0；
- 不采集局部变量，产物不含绝对路径。
"""
import json
from pathlib import Path

import pytest

try:
    from tools.experiments import joint_view, trace_summary
    from tools.experiments.properties import PROPERTIES, missing_dependencies
except ImportError as exc:
    pytest.skip(
        f"实验模块导入失败：{exc}；请执行 "
        ".venv\\Scripts\\python.exe -m pip install -r requirements-lab.txt",
        allow_module_level=True)

if missing_dependencies():
    pytest.skip(
        "缺少 hypothesis/coverage；安装命令："
        ".venv\\Scripts\\python.exe -m pip install -r requirements-lab.txt",
        allow_module_level=True)


def test_joint_view_links_static_dynamic_and_path(tmp_path: Path):
    dyn = tmp_path / "dyn"
    joint = tmp_path / "joint"
    assert trace_summary.main(["--output", str(dyn)]) == 0
    # 动态产物存在、实验产物缺失：findings 为空态，dynamic 必须有值
    assert joint_view.main([
        "--lab", str(tmp_path / "no-lab"),
        "--dynamic", str(dyn),
        "--output", str(joint),
    ]) == 0

    data = json.loads((joint / "joint_view.json").read_text(encoding="utf-8"))
    assert data["experiment_id"] == "F11-joint-view"
    by_id = {p["property_id"]: p for p in data["properties"]}

    for spec in PROPERTIES:
        p = by_id[spec.property_id]
        assert p["description"] and p["correctness_basis"]
        for version in spec.version_files:
            v = p["versions"][version]
            # 静态指标
            assert v["static"]["loc"] > 0
            assert {f["name"] for f in v["static"]["functions"]} <= set(
                spec.allowed_functions)
            # 动态结果已链接
            assert v["dynamic"], f"{spec.property_id}/{version} 缺少动态结果"
            assert v["empty_state"]["dynamic"] is False
            # 实验产物缺失 → findings 空态
            assert v["findings"] is None
            assert v["empty_state"]["findings"] is True
        # 路径对照透传且确定性
        assert p["path_comparison"]["deterministic"] is True
        assert p["path_comparison"]["buggy_call_path"] is not None


def test_joint_view_missing_dynamic_is_explicit_empty_state(tmp_path: Path):
    joint = tmp_path / "joint"
    assert joint_view.main([
        "--lab", str(tmp_path / "no-lab"),
        "--dynamic", str(tmp_path / "no-dyn"),
        "--output", str(joint),
    ]) == 0
    data = json.loads((joint / "joint_view.json").read_text(encoding="utf-8"))
    for p in data["properties"]:
        for version, v in p["versions"].items():
            assert v["dynamic"] is None
            assert v["empty_state"]["dynamic"] is True
            assert v["empty_state"]["reason"]


def test_joint_view_no_absolute_paths_or_locals(tmp_path: Path):
    dyn = tmp_path / "dyn"
    joint = tmp_path / "joint"
    trace_summary.main(["--output", str(dyn)])
    joint_view.main(["--dynamic", str(dyn), "--output", str(joint)])
    for path in joint.rglob("*"):
        if not path.is_file():
            continue
        text = path.read_text(encoding="utf-8")
        assert "D:\\" not in text and "D:/" not in text
        assert "locals" not in text.lower()
        assert "f_locals" not in text
