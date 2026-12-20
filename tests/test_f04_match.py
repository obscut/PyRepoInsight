"""F04.3 函数匹配单元测试（core/change_match.py）。

覆盖：
- P1 同文件局部限定名唯一匹配：UNCHANGED / MODIFIED；
- P2 重命名文件匹配：RENAMED；
- 单侧存在：ADDED（仅 after）/ DELETED（仅 before）；
- 歧义：任一侧同名函数多于一个 → 全部 UNMATCHED，不强行配对；
- 局部限定名含类链：两个类同名方法不被判歧义；
- 输出按 (局部限定名, 行号) 稳定排序。

纯匹配模块，不依赖 Django 数据库。
"""
import pytest

from core.change_ast import FunctionInfo, collect_functions
from core.change_match import match_functions


def make_fn(name, lineno, source, class_chain=None, scope_chain=None,
            decorators=None, is_async=False):
    return FunctionInfo(
        name=name, lineno=lineno,
        end_lineno=lineno + source.count("\n"),
        is_async=is_async,
        class_chain=list(class_chain or []),
        scope_chain=list(scope_chain or []),
        decorators=list(decorators or []),
        source=source)


SAME = "def f():\n    return 1\n"
CHANGED = "def f():\n    return 2\n"


def test_p1_unchanged():
    before = [make_fn("f", 1, SAME)]
    after = [make_fn("f", 1, SAME)]
    outcomes = match_functions(before, after)
    assert len(outcomes) == 1
    o = outcomes[0]
    assert o.match_method == "P1"
    assert o.change_type == "UNCHANGED"
    assert o.before is before[0]
    assert o.after is after[0]


def test_p1_modified():
    before = [make_fn("f", 1, SAME)]
    after = [make_fn("f", 1, CHANGED)]
    outcomes = match_functions(before, after)
    assert len(outcomes) == 1
    o = outcomes[0]
    assert o.match_method == "P1"
    assert o.change_type == "MODIFIED"
    assert o.before is before[0]
    assert o.after is after[0]


def test_p2_renamed_file_same_source():
    before = [make_fn("stable", 1, SAME)]
    after = [make_fn("stable", 1, SAME)]
    outcomes = match_functions(before, after, renamed_file=True)
    assert len(outcomes) == 1
    o = outcomes[0]
    assert o.match_method == "P2"
    # F04/1.1 规则变化：纯文件重命名且函数原文未动 → UNCHANGED（不再计 RENAMED /
    # changed_functions），避免把文件改名冒充函数修改。
    assert o.change_type == "UNCHANGED"
    assert o.text_changed is False and o.logic_changed is False
    assert o.before is before[0]
    assert o.after is after[0]


def test_added_function_only_after():
    after = [make_fn("new_fn", 3, SAME)]
    outcomes = match_functions([], after)
    assert len(outcomes) == 1
    o = outcomes[0]
    assert o.change_type == "ADDED"
    assert o.match_method == "UNMATCHED"
    assert o.before is None
    assert o.after is after[0]


def test_deleted_function_only_before():
    before = [make_fn("old_fn", 2, SAME)]
    outcomes = match_functions(before, [])
    assert len(outcomes) == 1
    o = outcomes[0]
    assert o.change_type == "DELETED"
    assert o.match_method == "UNMATCHED"
    assert o.before is before[0]
    assert o.after is None


def test_ambiguous_duplicate_before_all_unmatched():
    before = [make_fn("dup", 1, SAME), make_fn("dup", 5, SAME)]
    after = [make_fn("dup", 1, SAME)]
    outcomes = match_functions(before, after)
    # 不推断配对：两侧全部 UNMATCHED
    assert len(outcomes) == 3
    assert all(o.change_type == "UNMATCHED" for o in outcomes)
    assert all(o.match_method == "UNMATCHED" for o in outcomes)
    before_out = [o for o in outcomes if o.before is not None]
    after_out = [o for o in outcomes if o.after is not None]
    assert len(before_out) == 2
    assert len(after_out) == 1
    assert all(o.after is None for o in before_out)
    assert all(o.before is None for o in after_out)


def test_ambiguous_duplicate_after_all_unmatched():
    before = [make_fn("dup", 1, SAME)]
    after = [make_fn("dup", 2, SAME), make_fn("dup", 6, SAME)]
    outcomes = match_functions(before, after)
    assert len(outcomes) == 3
    assert all(o.change_type == "UNMATCHED" for o in outcomes)
    before_out = [o for o in outcomes if o.before is not None]
    after_out = [o for o in outcomes if o.after is not None]
    assert len(before_out) == 1 and len(after_out) == 2


def test_ambiguous_both_sides_all_unmatched():
    before = [make_fn("dup", 1, SAME), make_fn("dup", 4, SAME)]
    after = [make_fn("dup", 2, SAME), make_fn("dup", 5, SAME)]
    outcomes = match_functions(before, after)
    assert len(outcomes) == 4
    assert all(o.change_type == "UNMATCHED" for o in outcomes)


def test_same_name_in_two_classes_not_ambiguous():
    # 局部限定名含类链：A.m 与 B.m 是两个不同键，各自 P1 匹配
    before = [
        make_fn("m", 1, SAME, class_chain=["A"]),
        make_fn("m", 4, SAME, class_chain=["B"]),
    ]
    after = [
        make_fn("m", 1, SAME, class_chain=["A"]),
        make_fn("m", 4, SAME, class_chain=["B"]),
    ]
    outcomes = match_functions(before, after)
    assert len(outcomes) == 2
    by_name = {o.before.local_name: o for o in outcomes}
    assert by_name["A.m"].change_type == "UNCHANGED"
    assert by_name["B.m"].change_type == "UNCHANGED"
    assert all(o.match_method == "P1" for o in outcomes)


def test_outcomes_sorted_by_name_and_lineno():
    before = [
        make_fn("c", 9, SAME),
        make_fn("a", 3, SAME),
        make_fn("b", 6, SAME),
    ]
    outcomes = match_functions(before, before)
    names = [o.before.local_name for o in outcomes]
    assert names == ["a", "b", "c"]


def test_nested_function_local_name():
    before = [
        make_fn("outer", 1, SAME),
        make_fn("inner", 2, SAME, scope_chain=["outer"]),
    ]
    after = [
        make_fn("outer", 1, SAME),
        make_fn("inner", 2, SAME, scope_chain=["outer"]),
    ]
    outcomes = match_functions(before, after)
    by_name = {o.before.local_name: o for o in outcomes}
    assert by_name["outer"].change_type == "UNCHANGED"
    assert by_name["outer.inner"].change_type == "UNCHANGED"


# ----------------------------------------------------------------------
# F04/1.1 源文本变化 / 可执行逻辑变化分列（审查 P1 回归）
# ----------------------------------------------------------------------
def test_decorator_only_change_is_modified_logic_changed():
    """只改装饰器（@a→@b）：text 与可执行逻辑（AST 含装饰器）都判变化。"""
    before = collect_functions("@a\ndef f():\n    return 1\n").functions
    after = collect_functions("@b\ndef f():\n    return 1\n").functions
    o = match_functions(before, after)[0]
    assert o.change_type == "MODIFIED"
    assert o.text_changed is True
    assert o.logic_changed is True


def test_docstring_only_change_text_changed_logic_unchanged():
    """只改 docstring：文本变化，可执行逻辑不变。"""
    before = collect_functions(
        'def f():\n    """old doc"""\n    return 1\n').functions
    after = collect_functions(
        'def f():\n    """new doc"""\n    return 1\n').functions
    o = match_functions(before, after)[0]
    assert o.change_type == "MODIFIED"
    assert o.text_changed is True
    assert o.logic_changed is False


def test_comment_and_format_only_change_logic_unchanged():
    """只改注释 / 空白格式：文本变化，AST 不含注释与格式 → 逻辑不变。"""
    before = collect_functions("def f( x ):\n    # old note\n    return 1\n").functions
    after = collect_functions("def f(x):\n    # new note\n    return 1\n").functions
    o = match_functions(before, after)[0]
    assert o.change_type == "MODIFIED"
    assert o.text_changed is True
    assert o.logic_changed is False


def test_ambiguous_outcomes_carry_reason():
    """同名重载歧义：全部 UNMATCHED 且带 AMBIGUOUS_NAME 原因。"""
    before = [make_fn("dup", 1, SAME), make_fn("dup", 5, SAME)]
    after = [make_fn("dup", 1, SAME)]
    outcomes = match_functions(before, after)
    assert len(outcomes) == 3
    for o in outcomes:
        assert o.change_type == "UNMATCHED"
        assert o.match_method == "UNMATCHED"
        assert o.unmatched_reason == "AMBIGUOUS_NAME"
