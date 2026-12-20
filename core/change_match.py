"""F04.3 函数匹配（docs/F04-plan.md §3 AST 与复杂度；F04/1.1 修订）。

保守确定性规则（首版不做结构匹配，不引入 ML/模糊匹配）：
- P1：同一文件（path 相同）上局部限定名唯一匹配（两侧各至多一个）；
- P2：git 已识别重命名文件（FileChange.change_type=RENAMED）上局部限定名匹配；
- 局部限定名 = 类链 + 外层函数链 + 自身名（不含模块前缀：文件重命名会改变
  模块名，故模块不进匹配键）；
- 任一侧同名函数多于一个 → 该名全部 UNMATCHED（歧义不推断增删）；
- 配对后比较**含装饰器行**的完整原文 text（F04/1.1：只改装饰器也判 MODIFIED）：
  原文一致 → UNCHANGED（即使文件重命名，match_method=P2；纯文件重命名不再计
  入 changed_functions）；原文变化 → MODIFIED；
- MODIFIED 同时给出 text_changed=True 与 logic_changed（去 docstring 的 AST
  dump 是否变化）：纯注释/格式/文档字符串变化 → logic_changed=False；
- 仅 before 侧存在且唯一 → DELETED；仅 after 侧存在且唯一 → ADDED。
"""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import List, Optional

from core.change_ast import FunctionInfo, logic_signature


@dataclass
class MatchOutcome:
    before: Optional[FunctionInfo] = None
    after: Optional[FunctionInfo] = None
    match_method: str = "UNMATCHED"     # P1 / P2 / UNMATCHED
    change_type: str = "UNMATCHED"      # MODIFIED/ADDED/DELETED/UNCHANGED/UNMATCHED
    text_changed: Optional[bool] = None
    logic_changed: Optional[bool] = None
    unmatched_reason: str = ""


def _by_name(functions: List[FunctionInfo]) -> dict:
    out: dict = {}
    for fn in functions:
        out.setdefault(fn.local_name, []).append(fn)
    return out


def _outcome(change_type: str, before: Optional[FunctionInfo],
             after: Optional[FunctionInfo], match_method: str) -> MatchOutcome:
    return MatchOutcome(before=before, after=after,
                        match_method=match_method, change_type=change_type)


def match_functions(before_fns: List[FunctionInfo],
                    after_fns: List[FunctionInfo],
                    renamed_file: bool = False) -> List[MatchOutcome]:
    """按局部限定名做保守确定性匹配；输出按 (局部限定名, 起止行) 稳定排序。"""
    before_map = _by_name(before_fns)
    after_map = _by_name(after_fns)
    outcomes: List[MatchOutcome] = []
    for name in sorted(set(before_map) | set(after_map)):
        bs = sorted(before_map.get(name, []), key=lambda f: f.lineno)
        as_ = sorted(after_map.get(name, []), key=lambda f: f.lineno)
        if len(bs) > 1 or len(as_) > 1:
            # 歧义：不推断配对，全部 UNMATCHED（各侧行缺失对侧，null 语义）
            for b in bs:
                outcomes.append(MatchOutcome(
                    before=b, after=None, match_method="UNMATCHED",
                    change_type="UNMATCHED",
                    unmatched_reason="AMBIGUOUS_NAME"))
            for a in as_:
                outcomes.append(MatchOutcome(
                    before=None, after=a, match_method="UNMATCHED",
                    change_type="UNMATCHED",
                    unmatched_reason="AMBIGUOUS_NAME"))
            continue
        if bs and as_:
            method = "P2" if renamed_file else "P1"
            b_text = bs[0].text if bs[0].text else bs[0].source
            a_text = as_[0].text if as_[0].text else as_[0].source
            if b_text == a_text:
                outcomes.append(MatchOutcome(
                    before=bs[0], after=as_[0], match_method=method,
                    change_type="UNCHANGED",
                    text_changed=False, logic_changed=False))
            else:
                same_logic = (bs[0].node is not None and as_[0].node is not None
                              and logic_signature(bs[0].node)
                              == logic_signature(as_[0].node))
                outcomes.append(MatchOutcome(
                    before=bs[0], after=as_[0], match_method=method,
                    change_type="MODIFIED", text_changed=True,
                    logic_changed=not same_logic))
        elif bs and not as_:
            outcomes.append(MatchOutcome(before=bs[0], after=None,
                                         match_method="UNMATCHED",
                                         change_type="DELETED"))
        else:
            outcomes.append(MatchOutcome(before=None, after=as_[0],
                                         match_method="UNMATCHED",
                                         change_type="ADDED"))
    outcomes.sort(key=lambda o: (
        (o.before or o.after).local_name,
        (o.before or o.after).lineno))
    return outcomes
