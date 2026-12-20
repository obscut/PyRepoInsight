"""F04.3 标准库 AST 收集与复杂度计算（docs/F04-plan.md §3 AST 与复杂度）。

- 标准库 ast 收集：顶层函数、类方法、异步函数、嵌套函数、装饰器、起止行、
  限定名（模块.类.方法）、所属类限定链与作用域链；
- 语法错误 / 版本不兼容单独记录（analysis_status=AST_ERROR 与 failure_reason），
  绝不把 AST 解析失败计为零复杂度（失败即不产出函数行）；
- CC 采用 radon ComplexityVisitor（cc_visit_ast 全文件口径，按 (name, lineno)
  映射到函数），版本与计数表冻结见 docs/F04-metric-definition.md。
"""
from __future__ import annotations

import ast
import copy
from dataclasses import dataclass, field
from typing import Dict, List, Optional, Tuple


@dataclass
class FunctionInfo:
    """一个函数（含嵌套）的静态信息。"""
    name: str
    lineno: int
    end_lineno: int
    is_async: bool
    class_chain: List[str] = field(default_factory=list)   # 外层类（嵌套类依次）
    scope_chain: List[str] = field(default_factory=list)   # 类链 + 外层函数名
    decorators: List[str] = field(default_factory=list)
    source: str = ""           # def 行至函数体末行的原文（含缩进，无装饰器行；SLOC 用）
    text: str = ""             # F04.1：含装饰器行的完整原文（文本比较用）
    decorator_start: int = 0   # F04.1：首个装饰器行（无装饰器 = lineno）
    node: Optional[ast.AST] = None

    @property
    def local_name(self) -> str:
        """局部限定名（不含模块前缀）：类链.外层函数.自身名。

        P1/P2 匹配均比较该名：文件重命名会改变模块名，故模块不进匹配键；
        类链必须进匹配键，否则同文件两个类中的同名方法会被判为歧义。
        """
        return ".".join(self.class_chain + self.scope_chain + [self.name])

    @property
    def class_name(self) -> str:
        return ".".join(self.class_chain)


@dataclass
class ModuleInfo:
    functions: List[FunctionInfo] = field(default_factory=list)
    error: str = ""            # 非空 → AST 解析失败（语法错误/版本不兼容）
    tree: Optional[ast.AST] = None


class _Collector(ast.NodeVisitor):
    def __init__(self, lines: List[str]):
        self.lines = lines
        self.functions: List[FunctionInfo] = []
        self._class_stack: List[str] = []
        self._func_stack: List[str] = []

    def visit_ClassDef(self, node):
        self._class_stack.append(node.name)
        self.generic_visit(node)
        self._class_stack.pop()

    def _visit_function(self, node, is_async: bool):
        decorators = [ast.unparse(d) for d in node.decorator_list]
        source = "\n".join(self.lines[node.lineno - 1: node.end_lineno])
        decorator_start = min(
            [d.lineno for d in node.decorator_list] + [node.lineno])
        text = "\n".join(self.lines[decorator_start - 1: node.end_lineno])
        self.functions.append(FunctionInfo(
            name=node.name, lineno=node.lineno, end_lineno=node.end_lineno,
            is_async=is_async,
            class_chain=list(self._class_stack),
            scope_chain=list(self._func_stack),
            decorators=decorators, source=source, text=text,
            decorator_start=decorator_start, node=node))
        self._func_stack.append(node.name)
        self.generic_visit(node)
        self._func_stack.pop()

    def visit_FunctionDef(self, node):
        self._visit_function(node, is_async=False)

    def visit_AsyncFunctionDef(self, node):
        self._visit_function(node, is_async=True)


def collect_functions(source: str) -> ModuleInfo:
    """解析源码并收集全部函数（含嵌套/方法/异步）。

    解析失败返回 error 与空函数列表（绝不把失败计为零复杂度）。
    限定名（模块前缀）由落库侧组装（module_name_from_path），不进匹配键。
    """
    try:
        tree = ast.parse(source)
    except (SyntaxError, ValueError, MemoryError, RecursionError) as exc:
        return ModuleInfo(error=f"{type(exc).__name__}: {exc}")
    collector = _Collector(source.split("\n"))
    collector.visit(tree)
    return ModuleInfo(functions=collector.functions, tree=tree)


def cc_map(tree: ast.AST) -> Dict[Tuple[str, int], int]:
    """radon 全文件复杂度表：{(函数名, 起始行): CC}。

    遍历 cc_visit_ast 的 blocks：顶层函数 + 类方法 + 嵌套函数（closures），
    同一 (name, lineno) 去重（方法同时出现在 blocks 与 Class.methods）。
    """
    from radon.complexity import cc_visit_ast
    from radon.visitors import Class, Function

    result: Dict[Tuple[str, int], int] = {}

    def walk(items):
        for item in items:
            if isinstance(item, Function):
                result[(item.name, item.lineno)] = item.complexity
                walk(item.closures)
            elif isinstance(item, Class):
                walk(item.methods)
                walk(item.inner_classes)

    # radon 6.x 的 cc_visit_ast 直接返回 block 列表（不是 Visitor 对象）
    walk(list(cc_visit_ast(tree)))
    return result


def function_cc(node: ast.AST) -> Optional[int]:
    """兜底：单函数节点的 radon 复杂度（与全文件口径一致）。"""
    try:
        from radon.visitors import ComplexityVisitor
        functions = ComplexityVisitor.from_ast(node).functions
        return int(functions[0].complexity) if functions else None
    except Exception:
        return None


def module_name_from_path(path: str) -> str:
    """文件路径 → 模块名（"/"→"."，去掉 .py/.pyi 后缀）。"""
    name = path
    for suffix in (".pyi", ".py"):
        if name.lower().endswith(suffix):
            name = name[: -len(suffix)]
            break
    return name.replace("/", ".").replace("\\", ".")


def _strip_docstrings(tree: ast.AST) -> ast.AST:
    """深拷贝并移除模块/类/函数体的文档字符串（仅首条字符串表达式）。"""
    cloned = copy.deepcopy(tree)
    holders = (ast.Module, ast.ClassDef, ast.FunctionDef, ast.AsyncFunctionDef)
    for node in ast.walk(cloned):
        if isinstance(node, holders) and node.body:
            first = node.body[0]
            if (isinstance(first, ast.Expr)
                    and isinstance(first.value, ast.Constant)
                    and isinstance(first.value.value, str)):
                node.body = node.body[1:]
    return cloned


def logic_signature(node: ast.AST) -> str:
    """可执行逻辑签名：去 docstring 后的 AST dump（忽略注释/格式/文档字符串）。

    包含装饰器、签名默认值/注解与函数体；注释本就不在 AST 中。
    """
    return ast.dump(_strip_docstrings(node), annotate_fields=True,
                    include_attributes=False)


def max_block_cc(tree: ast.AST) -> Optional[int]:
    """旧文件最大块 CC：radon cc_visit_ast 顶层块（函数/类）的最大复杂度。"""
    try:
        from radon.complexity import cc_visit_ast
        blocks = list(cc_visit_ast(tree))
        if not blocks:
            return None
        return int(max(b.complexity for b in blocks))
    except Exception:
        return None


def max_function_cc(tree: ast.AST) -> Optional[int]:
    """旧文件最大函数 CC（含方法/嵌套函数，来自 cc_map）。"""
    try:
        values = list(cc_map(tree).values())
        return int(max(values)) if values else None
    except Exception:
        return None
