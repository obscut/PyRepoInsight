"""F04.3 AST 收集与复杂度单元测试（core/change_ast.py）。

覆盖：
- 顶层函数、类方法、嵌套类方法、异步函数、嵌套函数；
- 装饰器提取、起止行、限定名（类链 + 外层函数链 + 自身名）、所属类链；
- 源码切片（def 行至函数体末行，不含装饰器行）；
- cc_map 与 radon 全文件口径一致（顶层/方法/嵌套 closures，按 (名, 行号) 去重）；
- 语法错误记录 error 且不产出函数行（绝不把解析失败计为零复杂度）；
- 路径 → 模块名转换。

纯 AST 模块，不依赖 Django 数据库。
"""
import ast

import pytest

from core.change_ast import (
    cc_map,
    collect_functions,
    function_cc,
    module_name_from_path,
)

SOURCE = '''\
"""module docstring."""
import asyncio


class Outer:
    def method(self, x):
        if x:
            return 1
        return 0

    class Inner:
        async def amethod(self):
            await asyncio.sleep(0)


def top_level(a, b=0):
    def nested():
        return 1
    return nested


@cache
@decorator(1)
def decorated():
    pass
'''


def _by_name(info):
    return {f.local_name: f for f in info.functions}


def test_collects_top_level_class_method_async_nested():
    info = collect_functions(SOURCE)
    assert info.error == ""
    names = set(_by_name(info))
    assert names == {
        "Outer.method",
        "Outer.Inner.amethod",
        "top_level",
        "top_level.nested",
        "decorated",
    }
    assert len(info.functions) == 5


def test_method_metadata_and_lines():
    info = collect_functions(SOURCE)
    fn = _by_name(info)["Outer.method"]
    assert fn.lineno == 6
    assert fn.end_lineno == 9
    assert fn.is_async is False
    assert fn.class_chain == ["Outer"]
    assert fn.scope_chain == []
    assert fn.class_name == "Outer"
    assert fn.decorators == []
    # 源码切片从 def 行开始，含函数体（保留缩进），不含装饰器行
    assert "def method(self, x):" in fn.source
    assert "if x:" in fn.source


def test_nested_class_async_method():
    info = collect_functions(SOURCE)
    fn = _by_name(info)["Outer.Inner.amethod"]
    assert fn.lineno == 12
    assert fn.end_lineno == 13
    assert fn.is_async is True
    assert fn.class_chain == ["Outer", "Inner"]
    assert fn.scope_chain == []
    assert fn.class_name == "Outer.Inner"
    assert "await asyncio.sleep(0)" in fn.source


def test_nested_function_scope_chain():
    info = collect_functions(SOURCE)
    outer = _by_name(info)["top_level"]
    nested = _by_name(info)["top_level.nested"]
    assert outer.lineno == 16 and outer.end_lineno == 19
    assert nested.lineno == 17 and nested.end_lineno == 18
    assert nested.class_chain == []
    assert nested.scope_chain == ["top_level"]
    assert nested.is_async is False
    assert "def nested():" in nested.source
    assert "return 1" in nested.source


def test_decorators_extracted():
    info = collect_functions(SOURCE)
    fn = _by_name(info)["decorated"]
    assert fn.lineno == 24
    assert fn.end_lineno == 25
    assert fn.decorators == ["cache", "decorator(1)"]
    # 切片不含装饰器行
    assert "@cache" not in fn.source
    assert fn.source == "def decorated():\n    pass"


def test_module_name_from_path():
    assert module_name_from_path("src/foo.py") == "src.foo"
    assert module_name_from_path("src/bar.pyi") == "src.bar"
    assert module_name_from_path("a\\b.py") == "a.b"
    assert module_name_from_path("noext") == "noext"
    assert module_name_from_path("pkg/__init__.py") == "pkg.__init__"


def test_cc_map_matches_radon_blocks():
    info = collect_functions(SOURCE)
    ccs = cc_map(info.tree)

    # 与 radon 全文件 blocks 直接对照（顶层 + 类方法 + 嵌套 closures）
    from radon.complexity import cc_visit_ast
    from radon.visitors import Class, Function

    def walk(items):
        for item in items:
            if isinstance(item, Function):
                assert ccs[(item.name, item.lineno)] == item.complexity
                walk(item.closures)
            elif isinstance(item, Class):
                walk(item.methods)
                walk(item.inner_classes)

    walk(list(cc_visit_ast(info.tree)))

    # method: 1 基线 + 1 个 if = 2；其余无分支 = 1
    assert ccs[("method", 6)] == 2
    assert ccs[("amethod", 12)] == 1
    assert ccs[("top_level", 16)] == 1
    assert ccs[("nested", 17)] == 1
    assert ccs[("decorated", 24)] == 1


def test_function_cc_fallback():
    info = collect_functions(SOURCE)
    top = next(f for f in info.functions if f.name == "top_level")
    assert function_cc(top.node) == 1
    method = next(f for f in info.functions if f.name == "method")
    assert function_cc(method.node) == 2


def test_syntax_error_records_error_no_functions():
    broken = "def broken(:\n    pass\n"
    info = collect_functions(broken)
    assert info.error != ""
    assert info.error.startswith("SyntaxError")
    assert info.functions == []
    assert info.tree is None


def test_syntax_error_not_zero_complexity():
    # 解析失败不得产出 CC 表条目（失败即不计复杂度）
    info = collect_functions("def broken(:\n")
    assert info.error != ""
    assert cc_map(ast.parse("")) == {}


def test_empty_source_collects_nothing():
    info = collect_functions("")
    assert info.error == ""
    assert info.functions == []
