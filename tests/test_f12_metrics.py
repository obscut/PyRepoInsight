"""F12 静态度量单元测试（core/case_metrics.py，rule_version=F12-metrics-1）。

覆盖契约 §4.2 嵌套深度与控制结构定义：
- 平铺 / 多层分支 / elif 链 / async for·with / try 内含 if / match case / 嵌套 def；
- if（含 elif、三元 IfExp）、for、while、try、with、match、returns、early_returns 计数；
- 注释/格式不改变计数；非 Python 保留 loc/sloc。
纯 AST 度量，不依赖 Django / 网络 / var 产物。
"""
from __future__ import annotations

from core import case_metrics


def _analyze(source: str, path: str = "mod.py") -> case_metrics.FileMetrics:
    return case_metrics.analyze_source(source, path)


def _fn(metrics: case_metrics.FileMetrics, name: str) -> dict:
    for fn in metrics.functions:
        if fn["qualified_name"].endswith(name):
            return fn
    raise AssertionError(f"未找到函数 {name}")


# --------------------------------------------------------------------------- #
# 嵌套深度
# --------------------------------------------------------------------------- #

def test_flat_function_nesting_zero():
    fm = _analyze("def f():\n    return 1\n")
    fn = _fn(fm, "f")
    assert fn["max_nesting"] == 0
    assert fm.max_nesting == 0


def test_multi_level_if_nesting():
    src = (
        "def f(x):\n"
        "    if x:\n"
        "        if x > 1:\n"
        "            return 1\n"
        "    return 2\n"
    )
    fm = _analyze(src)
    assert _fn(fm, "f")["max_nesting"] == 2


def test_elif_chain_stays_same_level():
    src = (
        "def f(x):\n"
        "    if x == 1:\n"
        "        return 1\n"
        "    elif x == 2:\n"
        "        return 2\n"
        "    elif x == 3:\n"
        "        return 3\n"
        "    return 4\n"
    )
    fm = _analyze(src)
    fn = _fn(fm, "f")
    assert fn["max_nesting"] == 1  # elif 与外层 if 同层，不额外加层
    assert fn["control"]["if"] == 3


def test_async_for_and_with_nesting():
    src = (
        "async def f():\n"
        "    async with lock:\n"
        "        async for item in items:\n"
        "            yield item\n"
    )
    fm = _analyze(src)
    fn = _fn(fm, "f")
    assert fn["max_nesting"] == 2
    assert fn["control"]["with"] == 1
    assert fn["control"]["for"] == 1


def test_try_containing_if():
    src = (
        "def f(x):\n"
        "    try:\n"
        "        if x:\n"
        "            return 1\n"
        "    except ValueError:\n"
        "        raise\n"
    )
    fm = _analyze(src)
    fn = _fn(fm, "f")
    assert fn["max_nesting"] == 2
    assert fn["control"]["try"] == 1
    assert fn["control"]["if"] == 1


def test_match_case():
    src = (
        "def f(x):\n"
        "    match x:\n"
        "        case 1:\n"
        "            return 'a'\n"
        "        case 2:\n"
        "            return 'b'\n"
        "        case _:\n"
        "            return 'c'\n"
    )
    fm = _analyze(src)
    fn = _fn(fm, "f")
    assert fn["max_nesting"] == 1
    assert fn["control"]["match"] == 1


def test_nested_function_resets_depth():
    src = (
        "def outer():\n"
        "    if outer_flag:\n"
        "        def inner():\n"
        "            if inner_flag:\n"
        "                return 1\n"
        "            return 2\n"
        "        return inner()\n"
    )
    fm = _analyze(src)
    outer = _fn(fm, "outer")
    inner = _fn(fm, "inner")
    assert outer["max_nesting"] == 1  # 外层 if 一层；嵌套 def 内部从 0 重计
    assert inner["max_nesting"] == 1


# --------------------------------------------------------------------------- #
# 控制节点计数
# --------------------------------------------------------------------------- #

def test_control_counts_all_kinds():
    src = (
        "def f(x):\n"
        "    if x:\n"
        "        for i in range(3):\n"
        "            while i:\n"
        "                break\n"
        "    try:\n"
        "        with open('a') as fh:\n"
        "            return fh.read()\n"
        "    except OSError:\n"
        "        return ''\n"
    )
    fm = _analyze(src)
    ctl = _fn(fm, "f")["control"]
    assert ctl["if"] == 1
    assert ctl["for"] == 1
    assert ctl["while"] == 1
    assert ctl["try"] == 1
    assert ctl["with"] == 1
    assert ctl["match"] == 0
    assert ctl["returns"] == 2
    assert ctl["early_returns"] == 2  # 两处 return 均非函数体末尾语句


def test_if_exp_counts_as_if():
    src = "def f(x):\n    return 1 if x else 2\n"
    fm = _analyze(src)
    ctl = _fn(fm, "f")["control"]
    assert ctl["if"] == 1
    assert ctl["returns"] == 1
    assert ctl["early_returns"] == 0  # 函数体末尾 return 不计 early


def test_early_return_nested_in_if_counts():
    src = (
        "def f(x):\n"
        "    if x:\n"
        "        return 1\n"
        "    return 2\n"
    )
    fm = _analyze(src)
    ctl = _fn(fm, "f")["control"]
    assert ctl["returns"] == 2
    assert ctl["early_returns"] == 1  # if 内 return 为 early；末尾 return 不计


def test_bare_return_without_value():
    src = (
        "def f(x):\n"
        "    if not x:\n"
        "        return\n"
    )
    fm = _analyze(src)
    ctl = _fn(fm, "f")["control"]
    assert ctl["returns"] == 1
    assert ctl["early_returns"] == 1


def test_comment_and_docstring_do_not_add_control():
    src = (
        "def f(x):\n"
        "    \"\"\"docstring\n"
        "    if docstring were counted: 1\n"
        "    \"\"\"\n"
        "    # comment: if True: pass\n"
        "    return x\n"
    )
    fm = _analyze(src)
    ctl = _fn(fm, "f")["control"]
    assert ctl["if"] == 0
    assert ctl["returns"] == 1


# --------------------------------------------------------------------------- #
# 文件侧度量
# --------------------------------------------------------------------------- #

def test_non_python_keeps_loc_sloc_only():
    fm = case_metrics.analyze_source(
        "# hello\n# world\n\ndef x():\n    pass\n", "docs/advanced.md")
    assert fm.loc == 5
    assert fm.sloc is not None
    assert fm.control is None
    assert fm.max_nesting is None
    assert fm.analysis_status == case_metrics.STATUS_SKIPPED_NON_PYTHON


def test_loc_sloc_counts():
    src = "def f():\n    # comment\n\n    return 1\n"
    fm = _analyze(src)
    assert fm.loc == 4
    assert fm.sloc == 2  # 空行 / 注释行不计


def test_ast_error_reported_not_zero():
    fm = _analyze("def f(:\n")
    assert fm.analysis_status == case_metrics.STATUS_AST_ERROR
    assert fm.loc is None
    assert fm.control is None
    assert fm.max_block_cc is None
