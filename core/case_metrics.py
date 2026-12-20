"""F12 静态案例度量（docs/F12-F13-cases-contract.md；rule_version=F12-metrics-1）。

纯函数模块，不依赖 Django / ORM / 网络：

- 最大控制嵌套深度：函数体基线 0；if/for/while/try/with/match 及异步形式逐层
  加一；elif 与外层 if 同层；else/finally/except 主体不另加层；嵌套函数/类
  内部从 0 重新计数并单独记录；
- 控制结构节点计数：if（含 elif、三元 IfExp）、for/async for、while、try
  （含 try*）、with/async with、match、returns、early_returns（非函数体末尾
  的 return）；注释/格式不在 AST 中，不改变计数；
- 文件级 side 度量：loc/sloc/max_nesting/max_block_cc/max_function_cc/control/
  analysis_status；非 Python 保留 loc/sloc，其余为 null；AST 失败/AST_ERROR；
  缺对象 MISSING_SOURCE；
- 函数配对：复用 core.change_match 的保守确定性规则（P1 逻辑签名/文本，P2
  重命名文件启发式）；同名多候选或移动导致歧义 → ambiguous + reason，不任选。
- 函数级 Halstead（Volume / Difficulty / Effort，radon h_visit 口径）与文件级
  Maintainability Index（radon mi_visit，归一化 0–100）；非 Python / AST 失败 /
  不可估算时返回 null 并带 reason，不补 0。
"""
from __future__ import annotations

import ast
import textwrap
from dataclasses import dataclass, field
from typing import Dict, List, Optional

from core.change_ast import (
    FunctionInfo,
    cc_map,
    collect_functions,
    function_cc,
    max_block_cc,
    max_function_cc,
)
from core.change_match import MatchOutcome, match_functions

RULE_VERSION = "F12-metrics-1"

CONTROL_KEYS = ("if", "for", "while", "try", "with", "match",
                "returns", "early_returns")

STATUS_OK = "OK"
STATUS_AST_ERROR = "AST_ERROR"
STATUS_MISSING_SOURCE = "MISSING_SOURCE"
STATUS_SKIPPED_NON_PYTHON = "SKIPPED_NON_PYTHON"
STATUS_BINARY = "SKIPPED_BINARY"

# 不可估原因（Halstead / MI 子字段 reason；与文件 analysis_status 区分）
REASON_NOT_PYTHON = "NOT_PYTHON"
REASON_AST_ERROR = "AST_ERROR"
REASON_MISSING_SOURCE = "MISSING_SOURCE"
REASON_EMPTY_SOURCE = "EMPTY_SOURCE"
REASON_HALSTEAD_UNAVAILABLE = "HALSTEAD_UNAVAILABLE"
REASON_MI_UNAVAILABLE = "MI_UNAVAILABLE"

PYTHON_SUFFIXES = (".py", ".pyi")


def zero_control() -> Dict[str, int]:
    return {k: 0 for k in CONTROL_KEYS}


# --------------------------------------------------------------------------- #
# 文本行度量
# --------------------------------------------------------------------------- #

def loc_of(text: str) -> int:
    """物理行数：按 \\n 拆分，末尾换行不产生额外空行（与 F04 口径一致）。"""
    lines = text.split("\n")
    if lines and lines[-1] == "":
        lines.pop()
    return len(lines)


def sloc_of(text: str) -> Optional[int]:
    """radon.raw 口径 SLOC；tokenize 失败返回 None。"""
    try:
        from radon.raw import analyze
        return analyze(text).sloc
    except Exception:
        return None


# --------------------------------------------------------------------------- #
# Halstead（函数级）与 Maintainability Index（文件级）
# 口径（radon 6.0.1）：
#   Halstead: volume = N * log2(h)；difficulty = h1/2 * N2/h2；effort = D * V；
#   MI: mi_compute 计算未归一化 nn_mi 后 *100/171 并截断到 [0,100]，此处取
#   归一化 0–100 分值；mi_rank 字母由 radon.metrics.mi_rank 给出。
# 纯函数、离线、确定性：输入源码文本，不依赖磁盘绝对路径；不可估返回 null+reason。
# --------------------------------------------------------------------------- #

def _round2(value: float) -> float:
    return round(float(value), 2)


def halstead_of(source: str) -> Dict[str, Optional[float]]:
    """函数级 Halstead：volume / difficulty / effort。

    返回 ``{"volume", "difficulty", "effort", "reason"}``；任一不可估时三项为
    ``None`` 且 ``reason`` 非空（绝不补 0）。
    """
    if source is None or not source.strip():
        return {"volume": None, "difficulty": None, "effort": None,
                "reason": REASON_EMPTY_SOURCE}
    # 方法/嵌套函数源码保留了原始缩进，先按公共前缀去缩进再解析（与 SLOC 口径一致）。
    source = textwrap.dedent(source)
    try:
        from radon.metrics import h_visit
        report = h_visit(source).total
        return {
            "volume": _round2(report.volume),
            "difficulty": _round2(report.difficulty),
            "effort": _round2(report.effort),
            "reason": "",
        }
    except Exception as exc:  # 语法错误 / 访客异常等：标记不可估
        return {"volume": None, "difficulty": None, "effort": None,
                "reason": f"{REASON_HALSTEAD_UNAVAILABLE}: {type(exc).__name__}"}


def maintainability_of(source: str) -> Dict[str, Optional[object]]:
    """文件级 MI（归一化 0–100）+ radon mi_rank 字母。

    返回 ``{"mi", "mi_rank", "reason"}``；不可估时 ``mi``/``mi_rank`` 为 ``None``。
    """
    if source is None or not source.strip():
        return {"mi": None, "mi_rank": None, "reason": REASON_EMPTY_SOURCE}
    try:
        from radon.metrics import mi_rank, mi_visit
        score = mi_visit(source, True)
        return {"mi": _round2(score), "mi_rank": mi_rank(score), "reason": ""}
    except Exception as exc:
        return {"mi": None, "mi_rank": None,
                "reason": f"{REASON_MI_UNAVAILABLE}: {type(exc).__name__}"}


# --------------------------------------------------------------------------- #
# 嵌套深度与控制计数
# --------------------------------------------------------------------------- #

_COMPOUND = (ast.For, ast.AsyncFor, ast.While, ast.Try, ast.TryStar,
             ast.With, ast.AsyncWith, ast.Match)


def _walk_if(node: ast.If, depth: int) -> int:
    """if/elif/else 链视为同一层；各分支主体在 depth+1。"""
    best = depth + 1
    for stmt in node.body:
        best = max(best, _depth(stmt, depth + 1))
    orelse = node.orelse
    if orelse and isinstance(orelse[0], ast.If):
        best = max(best, _walk_if(orelse[0], depth))
    else:
        for stmt in orelse:
            best = max(best, _depth(stmt, depth + 1))
    return best


def _depth(node: ast.AST, depth: int) -> int:
    """递归计算最大控制嵌套深度；嵌套 def/class 从 0 重新计数（跳过）。"""
    if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef,
                         ast.ClassDef)):
        return depth  # 嵌套 def/class：主体在独立调用中从 0 重计
    if isinstance(node, ast.If):
        return _walk_if(node, depth)
    if isinstance(node, _COMPOUND):
        best = depth + 1
        for child in ast.iter_child_nodes(node):
            if isinstance(child, (ast.FunctionDef, ast.AsyncFunctionDef,
                                  ast.ClassDef)):
                continue
            best = max(best, _depth(child, depth + 1))
        return best
    best = depth
    for child in ast.iter_child_nodes(node):
        if isinstance(child, (ast.FunctionDef, ast.AsyncFunctionDef,
                              ast.ClassDef)):
            continue
        best = max(best, _depth(child, depth))
    return best


class _ControlCounter(ast.NodeVisitor):
    """函数体内控制节点计数；returns 总数单独统计。"""

    def __init__(self) -> None:
        self.control = zero_control()

    def visit_If(self, node: ast.If) -> None:
        self.control["if"] += 1
        self.generic_visit(node)

    def visit_IfExp(self, node: ast.IfExp) -> None:
        self.control["if"] += 1
        self.generic_visit(node)

    def visit_For(self, node: ast.For) -> None:
        self.control["for"] += 1
        self.generic_visit(node)

    def visit_AsyncFor(self, node: ast.AsyncFor) -> None:
        self.control["for"] += 1
        self.generic_visit(node)

    def visit_While(self, node: ast.While) -> None:
        self.control["while"] += 1
        self.generic_visit(node)

    def visit_Try(self, node: ast.Try) -> None:
        self.control["try"] += 1
        self.generic_visit(node)

    def visit_TryStar(self, node: ast.TryStar) -> None:
        self.control["try"] += 1
        self.generic_visit(node)

    def visit_With(self, node: ast.With) -> None:
        self.control["with"] += 1
        self.generic_visit(node)

    def visit_AsyncWith(self, node: ast.AsyncWith) -> None:
        self.control["with"] += 1
        self.generic_visit(node)

    def visit_Match(self, node: ast.Match) -> None:
        self.control["match"] += 1
        self.generic_visit(node)

    def visit_Return(self, node: ast.Return) -> None:
        self.control["returns"] += 1
        self.generic_visit(node)


def _function_is_tail_return(fn: FunctionInfo) -> bool:
    """函数体最后一个直接语句是否为 return（该 return 不计 early_returns）。"""
    body = fn.node.body
    return bool(body and isinstance(body[-1], ast.Return))


def _collect_returns(node: ast.AST) -> List[ast.Return]:
    """收集函数体内的 return（不进入嵌套 def/class）。"""
    out: List[ast.Return] = []
    stack: List[ast.AST] = [node]
    while stack:
        cur = stack.pop()
        for child in ast.iter_child_nodes(cur):
            if isinstance(child, (ast.FunctionDef, ast.AsyncFunctionDef,
                                  ast.ClassDef)):
                continue
            if isinstance(child, ast.Return):
                out.append(child)
            else:
                stack.append(child)
    return out


def _early_returns(fn: FunctionInfo) -> int:
    """非函数体末尾的 return 数量。

    - 函数体最后一个语句为 return：该 return 不计；
    - 嵌套在 if/else/循环/try/with/match 中的 return 均为 early；
    - 无 return → 0。
    """
    returns = _collect_returns(fn.node)
    if not returns:
        return 0
    tail = _function_is_tail_return(fn)
    tail_return = returns[-1] if tail else None
    return sum(1 for r in returns if r is not tail_return)


def _function_sloc(fn: FunctionInfo) -> Optional[int]:
    try:
        from radon.raw import analyze
        return analyze(textwrap.dedent(fn.source)).sloc
    except Exception:
        return None


def _function_body_depth(fn_node: ast.AST, depth: int) -> int:
    best = depth
    for stmt in fn_node.body:
        best = max(best, _depth(stmt, depth))
    return best


def _function_metrics(fn: FunctionInfo, ccs: Dict[tuple, int]) -> dict:
    loc = fn.end_lineno - fn.lineno + 1
    sloc = _function_sloc(fn)
    cc = ccs.get((fn.name, fn.lineno))
    if cc is None:
        cc = function_cc(fn.node)
    counter = _ControlCounter()
    counter.visit(fn.node)
    control = counter.control
    control["early_returns"] = _early_returns(fn)
    nesting = _function_body_depth(fn.node, 0)
    return {
        "loc": loc,
        "sloc": sloc,
        "cc": int(cc) if cc is not None else None,
        "max_nesting": nesting,
        "control": control,
        "halstead": halstead_of(fn.source),
    }


# --------------------------------------------------------------------------- #
# 文件侧度量
# --------------------------------------------------------------------------- #

@dataclass
class FileMetrics:
    loc: Optional[int] = None
    sloc: Optional[int] = None
    max_nesting: Optional[int] = None
    max_block_cc: Optional[int] = None
    max_function_cc: Optional[int] = None
    control: Optional[Dict[str, int]] = None
    functions: List[dict] = field(default_factory=list)
    mi: Optional[Dict[str, Optional[object]]] = None
    analysis_status: str = STATUS_OK
    error: str = ""
    is_python: bool = True


def analyze_source(text: str, path: str = "") -> FileMetrics:
    """解析并计算一侧文件度量。文本必须已解码为 str。"""
    is_python = path.lower().endswith(PYTHON_SUFFIXES)
    if not is_python:
        # 非 Python：保留 loc/sloc，其余 null（契约 §6 验收样例 1032）。
        fm = FileMetrics(
            loc=loc_of(text), sloc=sloc_of(text),
            mi={"mi": None, "mi_rank": None, "reason": REASON_NOT_PYTHON},
            analysis_status=STATUS_SKIPPED_NON_PYTHON, is_python=False)
        return fm

    info = collect_functions(text)
    if info.error or info.tree is None:
        return FileMetrics(
            mi={"mi": None, "mi_rank": None, "reason": REASON_AST_ERROR},
            analysis_status=STATUS_AST_ERROR,
            error=info.error or "AST 解析失败", is_python=True)

    ccs = cc_map(info.tree)
    functions: List[dict] = []
    control_total = zero_control()
    nestings: List[int] = []
    for fn in info.functions:
        m = _function_metrics(fn, ccs)
        m["qualified_name"] = ".".join(
            p for p in (fn.class_name, ".".join(fn.scope_chain), fn.name) if p)
        m["lineno"] = fn.lineno
        m["end_lineno"] = fn.end_lineno
        functions.append(m)
        for k in CONTROL_KEYS:
            control_total[k] += m["control"][k]
        nestings.append(m["max_nesting"])

    fm = FileMetrics(
        loc=loc_of(text), sloc=sloc_of(text),
        max_nesting=max(nestings) if nestings else 0,
        max_block_cc=max_block_cc(info.tree),
        max_function_cc=max_function_cc(info.tree),
        control=control_total, functions=functions,
        mi=maintainability_of(text),
        analysis_status=STATUS_OK, is_python=True)
    return fm


def analyze_blob(data: Optional[bytes], path: str) -> FileMetrics:
    """读取一侧 blob（二进制安全）；None/解码失败按缺失/二进制处理。"""
    if data is None:
        return FileMetrics(analysis_status=STATUS_MISSING_SOURCE,
                           error="Git 对象缺失", is_python=False)
    if b"\x00" in data:
        return FileMetrics(analysis_status=STATUS_BINARY,
                           error="内容含 NUL 字节，按二进制处理",
                           is_python=False)
    try:
        text = data.decode("utf-8")
    except UnicodeDecodeError as exc:
        return FileMetrics(analysis_status=STATUS_BINARY,
                           error=f"UTF-8 解码失败：{exc}", is_python=False)
    return analyze_source(text, path)


# --------------------------------------------------------------------------- #
# 配对与 delta
# --------------------------------------------------------------------------- #

def _side_pair_metric(m: dict, key: str) -> Optional[int]:
    if m is None:
        return None
    return m[key]


def pair_delta(before: Optional[dict], after: Optional[dict]) -> Optional[dict]:
    """配对函数/文件的 delta；任一侧缺失返回 None（不补零）。"""
    if before is None or after is None:
        return None
    out: Dict[str, Optional[int]] = {}
    for key in ("loc", "sloc", "cc", "max_nesting"):
        if key not in before:
            continue
        b, a = before[key], after[key]
        out[key] = (a - b) if b is not None and a is not None else None
    control_pairs = (("decision", "if"), ("loop", "for"),
                     ("exception", "try"), ("with", "with"),
                     ("early_return", "early_returns"))
    bctl, actl = before["control"] or {}, after["control"] or {}
    for dkey, ckey in control_pairs:
        b = bctl.get(ckey)
        a = actl.get(ckey)
        out[dkey] = (a - b) if b is not None and a is not None else None
    out["source_lines"] = out["loc"]

    # 函数级 Halstead 子 delta（volume/difficulty/effort）；任一侧缺失为 None。
    b_h, a_h = before.get("halstead") or {}, after.get("halstead") or {}
    out["halstead"] = {
        k: (a_h[k] - b_h[k]) if b_h.get(k) is not None and a_h.get(k) is not None
        else None
        for k in ("volume", "difficulty", "effort")
    }
    # 文件级 MI 子 delta（归一化 0–100 分值）；任一侧缺失为 None。
    b_m, a_m = before.get("mi") or {}, after.get("mi") or {}
    out["maintainability"] = {
        "mi": (a_m["mi"] - b_m["mi"])
        if b_m.get("mi") is not None and a_m.get("mi") is not None else None,
    }
    return out


def _pair_status(outcome: MatchOutcome) -> str:
    if outcome.change_type in ("MODIFIED", "UNCHANGED", "RENAMED"):
        return "matched"
    if outcome.change_type == "ADDED":
        return "added"
    if outcome.change_type == "DELETED":
        return "deleted"
    if outcome.unmatched_reason == "AMBIGUOUS_NAME":
        return "ambiguous"
    return "unmatched"


def pair_functions(before_fns: List[FunctionInfo],
                    after_fns: List[FunctionInfo],
                    renamed_file: bool = False,
                    before_ccs: Optional[Dict[tuple, int]] = None,
                    after_ccs: Optional[Dict[tuple, int]] = None) -> List[dict]:
    """配对两侧函数，输出契约 pair 结构（§4.3）。

    歧义不任选：同名多候选全部 ambiguous + reason=AMBIGUOUS_NAME。
    """
    before_ccs = before_ccs or {}
    after_ccs = after_ccs or {}
    outcomes = match_functions(before_fns, after_fns,
                               renamed_file=renamed_file)
    pairs: List[dict] = []
    for outcome in outcomes:
        b, a = outcome.before, outcome.after
        bm = _function_metrics(b, before_ccs) if b else None
        am = _function_metrics(a, after_ccs) if a else None
        ref = a or b
        status = _pair_status(outcome)
        reason = outcome.unmatched_reason or ""
        if status in ("added", "deleted"):
            reason = "NO_COUNTERPART"
        elif status == "unmatched" and not reason:
            reason = "NO_COUNTERPART"
        pair = {
            "status": status,
            "match_method": outcome.match_method if status == "matched" else None,
            "qualified_name": ".".join(
                p for p in (ref.class_name, ".".join(ref.scope_chain), ref.name)
                if p),
            "start_line_before": b.lineno if b else None,
            "end_line_before": b.end_lineno if b else None,
            "start_line_after": a.lineno if a else None,
            "end_line_after": a.end_lineno if a else None,
            "before": bm,
            "after": am,
            "delta": pair_delta(bm, am),
            "reason": reason,
        }
        pairs.append(pair)
    pairs.sort(key=lambda p: (p["qualified_name"],
                              p["start_line_after"] or p["start_line_before"] or 0))
    return pairs
