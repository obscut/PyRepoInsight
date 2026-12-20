"""生成 F12 案例区块夹具（`F12-cases-1`，docs/F12-F13-cases-contract.md §6）。

产物：tests/fixtures/v3/normal/cases/cases.json（fixture/alpha 快照的 `cases` 区块）。
全部为自包含合成示例（origin=FIXTURE，diff.origin=synthetic），不代表任何真实仓库结论；
真实案例由 `manage.py case_export` 从本地只读 Git 对象生成（var/extensions/F12-cases/）。

用法（在项目根目录）：
    .venv/Scripts/python.exe tests/fixtures/v3/build_case_fixture.py
"""
from __future__ import annotations

import json
from pathlib import Path

ROOT = Path(__file__).resolve().parents[3]
OUT = ROOT / "tests" / "fixtures" / "v3" / "normal" / "cases" / "cases.json"

REPO = "fixture/alpha"
ANCHOR = "1111111111111111111111111111111111111111"
WINDOW = {"start": "2020-01-01T00:00:00Z", "end": "2020-04-01T00:00:00Z"}
SYNTH_NOTE = "自包含合成夹具（FIXTURE），非真实仓库运行；Diff 为合成样例（synthetic）。"


def sha(tag: str, number: int) -> str:
    """40 位十六进制合成 SHA：tag 重复 + 6 位十进制编号（仅十六进制字符）。"""
    head = (tag * 40)[:34]
    return head + f"{number:06x}"


def control(if_=0, for_=0, while_=0, try_=0, with_=0, match_=0, returns=0, early=0):
    return {"if": if_, "for": for_, "while": while_, "try": try_, "with": with_,
            "match": match_, "returns": returns, "early_returns": early}


def _halstead(source):
    """函数级 Halstead（radon h_visit 口径）；不可估返回 null + reason，不补 0。"""
    if not source or not source.strip():
        return {"volume": None, "difficulty": None, "effort": None,
                "reason": "EMPTY_SOURCE"}
    try:
        from radon.metrics import h_visit
        rep = h_visit(source).total
        return {"volume": round(rep.volume, 2),
                "difficulty": round(rep.difficulty, 2),
                "effort": round(rep.effort, 2), "reason": ""}
    except Exception as exc:
        return {"volume": None, "difficulty": None, "effort": None,
                "reason": f"HALSTEAD_UNAVAILABLE: {type(exc).__name__}"}


def _mi(source):
    """文件级 MI（radon mi_visit，归一化 0–100）+ mi_rank；不可估返回 null。"""
    if not source or not source.strip():
        return {"mi": None, "mi_rank": None, "reason": "EMPTY_SOURCE"}
    try:
        from radon.metrics import mi_rank, mi_visit
        score = mi_visit(source, True)
        return {"mi": round(score, 2), "mi_rank": mi_rank(score), "reason": ""}
    except Exception as exc:
        return {"mi": None, "mi_rank": None,
                "reason": f"MI_UNAVAILABLE: {type(exc).__name__}"}


NON_PYTHON_MI = {"mi": None, "mi_rank": None, "reason": "NOT_PYTHON"}

# 夹具为合成示例：用代表性源码片段经 radon 演示 Halstead/MI 口径；
# 真实案例数值以 core/case_metrics 对只读 Git 对象的实测为准。
FUNC_SOURCE = (
    "def decode(self, data):\n"
    "    if not data:\n"
    "        return b''\n"
    "    return self._decompress(data)\n"
)


def path_source(path: str) -> str:
    """文件级 MI 的代表性片段（夹具不保存真实文件源码，统一用演示片段）。"""
    return FUNC_SOURCE


def side(sha_value, path, loc, sloc, max_nesting, max_block_cc, max_function_cc,
         ctrl, status="OK", exists=True, mi=None):
    if mi is None:
        mi = NON_PYTHON_MI if status == "SKIPPED_NON_PYTHON" else _mi(path_source(path))
    if not exists:
        return {"sha": sha_value, "exists": False, "path": path, "loc": None,
                "sloc": None, "max_nesting": None, "max_block_cc": None,
                "max_function_cc": None, "control": None, "mi": mi,
                "analysis_status": status}
    return {"sha": sha_value, "exists": True, "path": path, "loc": loc,
            "sloc": sloc, "max_nesting": max_nesting,
            "max_block_cc": max_block_cc, "max_function_cc": max_function_cc,
            "control": ctrl, "mi": mi, "analysis_status": status}


def func(before_loc, before_sloc, cc, max_nesting, ctrl,
         start, end, loc=None, sloc=None, halstead=None):
    return {"loc": loc if loc is not None else (None if before_loc is None else before_loc),
            "sloc": sloc if sloc is not None else (None if before_sloc is None else before_sloc),
            "cc": cc, "max_nesting": max_nesting, "control": ctrl,
            "halstead": halstead or _halstead(FUNC_SOURCE),
            "start_line": start, "end_line": end}


def pair_matched(qualified_name, before, after, delta, method="P1"):
    keys = ("loc", "sloc", "cc", "max_nesting", "control", "halstead")
    return {"status": "matched", "match_method": method,
            "qualified_name": qualified_name,
            "start_line_before": before["start_line"],
            "end_line_before": before["end_line"],
            "start_line_after": after["start_line"],
            "end_line_after": after["end_line"],
            "before": {k: before[k] for k in keys},
            "after": {k: after[k] for k in keys},
            "delta": delta, "reason": ""}


def pair_absent(status, reason, qualified_name=None, before=None, after=None):
    keys = ("loc", "sloc", "cc", "max_nesting", "control", "halstead")
    return {"status": status, "match_method": "P1" if status in ("added", "deleted") else None,
            "qualified_name": qualified_name,
            "start_line_before": before["start_line"] if before else None,
            "end_line_before": before["end_line"] if before else None,
            "start_line_after": after["start_line"] if after else None,
            "end_line_after": after["end_line"] if after else None,
            "before": ({k: before[k] for k in keys} if before else None),
            "after": ({k: after[k] for k in keys} if after else None),
            "delta": None, "reason": reason}


def delta(loc=None, sloc=None, max_nesting=None, decision=None, loop=None,
          exception=None, with_=None, early_return=None, source_lines=None):
    return {"loc": loc, "sloc": sloc, "max_nesting": max_nesting,
            "decision": decision, "loop": loop, "exception": exception,
            "with": with_, "early_return": early_return,
            "source_lines": source_lines}


def pair_delta(loc=None, sloc=None, cc=None, max_nesting=None, decision=None,
               loop=None, exception=None, with_=None, early_return=None,
               source_lines=None):
    return {"loc": loc, "sloc": sloc, "cc": cc, "max_nesting": max_nesting,
            "decision": decision, "loop": loop, "exception": exception,
            "with": with_, "early_return": early_return,
            "source_lines": source_lines}


def line(tag, old_no, new_no, text):
    return {"tag": tag, "old_no": old_no, "new_no": new_no, "text": text}


def diff(hunks, available=True, reason="", truncated=False):
    return {"available": available, "origin": "synthetic", "format": "unified",
            "truncated": truncated, "max_lines": 400, "hunks": hunks,
            "reason": reason}


def evidence(note, closed=None, merged=None, method="SQUASH", etype="A"):
    return {"issue_url": "", "pr_url": "", "closed_at_utc": closed,
            "merged_at_utc": merged, "merge_method": method,
            "evidence_type": etype, "landing_method": "SQUASH_MERGE", "note": note}


def case(case_id, label, title, issue_number, pr_number, ev, base, head, files):
    missing = sorted({m for f in files for m in (f.get("missing") or [])})
    prod = [f for f in files if f.get("category") == "PRODUCTION"]
    churns = [f["churn"] for f in prod if isinstance(f.get("churn"), dict)
              and isinstance(f["churn"].get("added"), int)
              and isinstance(f["churn"].get("deleted"), int)]
    prod_churn = (sum(c["added"] + c["deleted"] for c in churns)
                  if len(churns) == len(prod) and prod else (0 if not prod else None))
    functions_changed = sum(
        1 for f in files if (f.get("pair") or {}).get("status") in ("matched", "added", "deleted"))
    summary = {"files_total": len(files), "production_files": len(prod),
               "production_churn": prod_churn,
               "functions_changed": functions_changed,
               "missing_count": len(missing), "missing": missing}
    return {"case_id": str(case_id), "label": label, "title": title,
            "issue_number": issue_number, "pr_number": pr_number,
            "evidence": ev, "shas": {"base": base, "head": head},
            "files": files, "summary": summary}


# ----------------------------------------------------------------------
# 各案例
# ----------------------------------------------------------------------
def case_758():
    base, head = sha("a", 1), sha("b", 758)
    ctrl_before = control(if_=5, for_=1, while_=0, try_=1, with_=2, returns=4, early=2)
    ctrl_after = control(if_=5, for_=1, while_=1, try_=1, with_=2, returns=4, early=2)
    fb, fa = sha("e", 801), sha("f", 802)
    f_side_b = side(fb, "tests/test_core.py", 60, 48, 2, 3, 3,
                    control(if_=3, returns=3, early=0))
    f_side_a = side(fa, "tests/test_core.py", 64, 52, 2, 3, 3,
                    control(if_=3, returns=3, early=0))
    tb = func(24, 18, 3, 2, control(if_=3, returns=3, early=0), 12, 35)
    ta = func(28, 22, 3, 2, control(if_=3, returns=3, early=0), 12, 39)
    f_pair = pair_matched(
        "tests.test_core.test_decode", tb, ta,
        pair_delta(loc=4, sloc=4, cc=0, max_nesting=0, decision=0, loop=0,
                   exception=0, with_=0, early_return=0, source_lines=6))

    code_before = side(
        base, "alpha/core.py", 120, 90, 4, 6, 6,
        control(if_=8, for_=2, while_=0, try_=2, with_=2, returns=6, early=3))
    code_after = side(
        head, "alpha/core.py", 125, 95, 5, 7, 7,
        control(if_=8, for_=2, while_=1, try_=2, with_=2, returns=6, early=3))
    db = func(16, 12, 2, 1,
              control(if_=1, while_=0, try_=1, returns=2, early=1), 80, 95)
    da = func(21, 17, 3, 2,
              control(if_=1, while_=1, try_=1, returns=2, early=1), 80, 101)
    decode_pair = pair_matched(
        "alpha.core.DeflateDecoder.decode", db, da,
        pair_delta(loc=5, sloc=5, cc=1, max_nesting=1, decision=0, loop=1,
                   exception=0, with_=0, early_return=0, source_lines=5))

    deflate_diff = diff([{
        "old_start": 92, "old_lines": 4, "new_start": 92, "new_lines": 9,
        "lines": [
            line(" ", 92, 92, "        if not data:"),
            line(" ", 93, 93, "            return b\"\""),
            line("-", 94, None, "        return self._decompress(data)"),
            line("+", None, 94, "        result = b\"\""),
            line("+", None, 95, "        while data:"),
            line("+", None, 96, "            chunk, data = self._next_chunk(data)"),
            line("+", None, 97, "            if not chunk:"),
            line("+", None, 98, "                break"),
            line("+", None, 99, "            result += chunk"),
            line("+", None, 100, "        return result"),
        ],
    }])
    files = [
        {"old_path": "alpha/core.py", "new_path": "alpha/core.py",
         "status": "M", "category": "PRODUCTION",
         "churn": {"added": 8, "deleted": 0},
         "before": code_before, "after": code_after,
         "delta": delta(loc=5, sloc=5, max_nesting=1, decision=0, loop=1,
                        exception=0, with_=0, early_return=0, source_lines=5),
         "pair": decode_pair, "diff": deflate_diff, "missing": []},
        {"old_path": "tests/test_core.py", "new_path": "tests/test_core.py",
         "status": "M", "category": "TEST",
         "churn": {"added": 4, "deleted": 0},
         "before": f_side_b, "after": f_side_a,
         "delta": delta(loc=4, sloc=4, max_nesting=0, decision=0, loop=0,
                        exception=0, with_=0, early_return=0, source_lines=4),
         "pair": f_pair, "diff": None, "missing": []},
    ]
    return case(758, "main",
                "PR #758 · DeflateDecoder.decode 新增 while 循环（CC 2→3，LOC +5）",
                756, 758,
                evidence("夹具合成：严格标签 Bug；PR 生产 churn 8", "2020-02-11T09:30:00Z",
                         "2020-02-12T08:00:00Z"),
                base, head, files)


def case_721():
    base, head = sha("a", 2), sha("b", 721)
    util_b = side(base, "alpha/util.py", 80, 60, 3, 4, 4,
                  control(if_=4, for_=1, returns=4, early=1))
    util_a = side(head, "alpha/util.py", 80, 60, 3, 4, 4,
                  control(if_=4, for_=1, returns=4, early=1))
    ub = func(10, 8, 2, 1, control(if_=1, returns=1, early=0), 40, 50)
    ua = func(10, 8, 2, 1, control(if_=1, returns=1, early=0), 40, 50)
    u_pair = pair_matched("alpha.util.clamp", ub, ua,
                          pair_delta(loc=0, sloc=0, cc=0, max_nesting=0, decision=0,
                                     loop=0, exception=0, with_=0, early_return=0,
                                     source_lines=0))
    t_b = side(sha("c", 721), "tests/test_util.py", 40, 32, 2, 2, 2,
               control(if_=2, returns=2, early=0))
    t_a = side(sha("d", 721), "tests/test_util.py", 62, 50, 2, 2, 2,
               control(if_=3, returns=3, early=0))
    tb = func(14, 10, 2, 1, control(if_=2, returns=2, early=0), 20, 34)
    ta = func(36, 28, 3, 2, control(if_=3, returns=3, early=0), 20, 56)
    t_pair = pair_matched("tests.test_util.test_clamp_bounds", tb, ta,
                          pair_delta(loc=22, sloc=18, cc=1, max_nesting=1, decision=1,
                                     loop=0, exception=0, with_=0, early_return=0,
                                     source_lines=22))
    files = [
        {"old_path": "alpha/util.py", "new_path": "alpha/util.py",
         "status": "M", "category": "PRODUCTION",
         "churn": {"added": 1, "deleted": 0},
         "before": util_b, "after": util_a,
         "delta": delta(loc=0, sloc=0, max_nesting=0, decision=0, loop=0,
                        exception=0, with_=0, early_return=0, source_lines=1),
         "pair": u_pair,
         "diff": diff([{"old_start": 44, "old_lines": 3, "new_start": 44, "new_lines": 4,
                        "lines": [
                            line(" ", 44, 44, "    if value < low:"),
                            line("-", 45, None, "        return low"),
                            line("+", None, 45, "        return low  # 小改动：仅补注释"),
                            line(" ", 46, 46, "    return value")]}]),
         "missing": []},
        {"old_path": "tests/test_util.py", "new_path": "tests/test_util.py",
         "status": "M", "category": "TEST",
         "churn": {"added": 22, "deleted": 2},
         "before": t_b, "after": t_a,
         "delta": delta(loc=22, sloc=18, max_nesting=1, decision=1, loop=0,
                        exception=0, with_=0, early_return=0, source_lines=22),
         "pair": t_pair, "diff": None, "missing": []},
    ]
    return case(721, "small",
                "PR #721 · 小改动对照：生产 churn 1，生产与测试分开列示",
                720, 721,
                evidence("夹具合成：小改动对照；测试侧 churn 不计入生产汇总",
                         "2020-01-28T10:00:00Z", "2020-01-29T02:15:00Z"),
                base, head, files)


def case_1032():
    base, head = sha("a", 3), sha("b", 1032)
    b = side(base, "alpha/templates/prompt.txt", 40, 36, None, None, None, None,
             status="SKIPPED_NON_PYTHON")
    a = side(head, "alpha/templates/prompt.txt", 50, 46, None, None, None, None,
             status="SKIPPED_NON_PYTHON")
    files = [{
        "old_path": "alpha/templates/prompt.txt", "new_path": "alpha/templates/prompt.txt",
        "status": "M", "category": "PRODUCTION",
        "churn": {"added": 12, "deleted": 2},
        "before": b, "after": a,
        "delta": delta(), "pair": None,
        "diff": diff([{"old_start": 12, "old_lines": 2, "new_start": 12, "new_lines": 3,
                       "lines": [
                           line(" ", 12, 12, "请根据输入生成摘要："),
                           line("-", 13, None, "输出一句话。"),
                           line("+", None, 13, "输出三句话，并保留来源行号。"),
                           line("+", None, 14, "如信息不足，明确写“未知”。")]}]),
        "missing": ["NOT_PYTHON"],
    }]
    return case(1032, "feature",
                "PR #1032 · Feature 对照：非 Python 文件保留 LOC/SLOC，块 CC 不适用",
                777, 1032,
                evidence("夹具合成：Feature 类（非缺陷修复）；非 Python 文件只统计 LOC/SLOC",
                         "2020-03-10T06:00:00Z", "2020-03-11T06:00:00Z", etype="B"),
                base, head, files)


def case_814():
    base, head = sha("a", 4), sha("b", 814)
    b = side(base, "alpha/report.py", 86, 60, 3, None, None,
             control(if_=6, for_=2, returns=5, early=2))
    a = side(head, "alpha/report.py", 86, 60, 3, 5, 4,
             control(if_=6, for_=2, returns=5, early=2))
    fb = func(20, 15, None, 2, control(if_=3, for_=1, returns=2, early=1), 30, 49)
    fa = func(20, 15, 4, 2, control(if_=3, for_=1, returns=2, early=1), 30, 49)
    p = pair_matched("alpha.report.summarize", fb, fa,
                     pair_delta(loc=0, sloc=0, cc=None, max_nesting=0, decision=0,
                                loop=0, exception=0, with_=0, early_return=0,
                                source_lines=0))
    files = [{
        "old_path": "alpha/report.py", "new_path": "alpha/report.py",
        "status": "M", "category": "PRODUCTION",
        "churn": {"added": 0, "deleted": 0},
        "before": b, "after": a,
        "delta": delta(loc=0, sloc=0, max_nesting=0, decision=0, loop=0,
                       exception=0, with_=0, early_return=0, source_lines=0),
        "pair": p, "diff": None, "missing": ["BLOCK_CC_UNAVAILABLE"],
    }]
    return case(814, "fixture",
                "PR #814 · 旧 LOC 86、块 CC 不可估：页面显示“—（不可估）”而非 0",
                813, 814,
                evidence("夹具合成：旧侧 radon 块 CC 缺失但 LOC 可得，不得补 0",
                         "2020-03-02T03:00:00Z", "2020-03-02T05:30:00Z"),
                base, head, files)


def case_792():
    base, head = sha("a", 5), sha("b", 793)
    t_b = side(base, "tests/test_util.py", 52, 42, 2, 3, 3,
               control(if_=2, returns=2, early=0))
    t_a = side(head, "tests/test_util.py", 52, 42, 2, 3, 3,
               control(if_=2, returns=2, early=0))
    tb = func(12, 10, 1, 1, control(returns=1, early=0), 30, 41)
    ta = func(12, 10, 1, 1, control(returns=1, early=0), 30, 41)
    tp = pair_matched("tests.test_util.test_clamp_message", tb, ta,
                      pair_delta(loc=0, sloc=0, cc=0, max_nesting=0, decision=0,
                                 loop=0, exception=0, with_=0, early_return=0,
                                 source_lines=0))
    files = [
        {"old_path": "tests/test_util.py", "new_path": "tests/test_util.py",
         "status": "M", "category": "TEST",
         "churn": {"added": 1, "deleted": 1},
         "before": t_b, "after": t_a,
         "delta": delta(loc=0, sloc=0, max_nesting=0, decision=0, loop=0,
                        exception=0, with_=0, early_return=0, source_lines=0),
         "pair": tp,
         "diff": diff([{"old_start": 36, "old_lines": 2, "new_start": 36, "new_lines": 2,
                        "lines": [
                            line("-", 36, None, "        \"clamp valus out of range\""),
                            line("+", None, 36, "        \"clamp value out of range\"")]}]),
         "missing": []},
        {"old_path": "alpha/util.py", "new_path": "alpha/util.py",
         "status": "MISSING_SOURCE", "category": "PRODUCTION",
         "churn": {"added": None, "deleted": None},
         "before": None, "after": None, "delta": None, "pair": None,
         "diff": diff([], available=False, reason="NO_OBJECT"),
         "missing": ["SOURCE_EXCLUDED_PRODUCTION"]},
    ]
    return case(792, "p2-counter",
                "PR #793 · P2 反例：测试说明拼写变化、关键词回退、生产分析排除",
                792, 793,
                evidence("夹具合成：仅测试说明拼写修正；含 revert/bug 关键词但严格标签排除，"
                         "生产文件不进入静态分析", "2020-02-20T01:00:00Z",
                         "2020-02-20T02:00:00Z", etype="C"),
                base, head, files)


def case_901():
    base, head = sha("a", 6), sha("b", 901)
    b = side(base, "alpha/legacy.py", 30, 24, 2, 3, 3,
             control(if_=2, returns=2, early=1))
    fb = func(18, 14, 3, 2, control(if_=2, returns=2, early=1), 8, 25)
    files = [{
        "old_path": "alpha/legacy.py", "new_path": None,
        "status": "D", "category": "PRODUCTION",
        "churn": {"added": 0, "deleted": 30},
        "before": b, "after": None, "delta": None,
        "pair": pair_absent("deleted", "NO_COUNTERPART", "alpha.legacy.old_helper", before=fb),
        "diff": diff([{"old_start": 1, "old_lines": 3, "new_start": 0, "new_lines": 0,
                       "lines": [
                           line("-", 1, None, "def old_helper(value):"),
                           line("-", 2, None, "    if value is None:"),
                           line("-", 3, None, "        return 0")]}]),
        "missing": [],
    }]
    return case(901, "fixture",
                "删除文件：after 为空、delta 为空，不把新侧补成 0",
                900, 901,
                evidence("夹具合成：文件被删除，新侧不存在", "2020-03-15T00:00:00Z",
                         "2020-03-15T01:00:00Z"),
                base, head, files)


def case_902():
    base, head = sha("a", 7), sha("b", 902)
    b = side(base, "alpha/old_name.py", 40, 30, 2, 3, 3,
             control(if_=2, returns=2, early=0))
    a = side(head, "alpha/new_name.py", 40, 30, 2, 3, 3,
             control(if_=2, returns=2, early=0))
    fb = func(20, 16, 3, 2, control(if_=2, returns=2, early=0), 5, 24)
    fa = func(20, 16, 3, 2, control(if_=2, returns=2, early=0), 5, 24)
    p = pair_matched("alpha.old_name.process", fb, fa,
                     pair_delta(loc=0, sloc=0, cc=0, max_nesting=0, decision=0,
                                loop=0, exception=0, with_=0, early_return=0,
                                source_lines=0))
    files = [{
        "old_path": "alpha/old_name.py", "new_path": "alpha/new_name.py",
        "status": "R", "category": "PRODUCTION",
        "churn": {"added": 0, "deleted": 0},
        "before": b, "after": a, "delta": None,
        "pair": p, "diff": diff([], reason="PURE_RENAME"), "missing": [],
    }]
    return case(902, "fixture",
                "纯改名：逻辑签名不变、churn 0、文件级 delta 为空",
                0, 902,
                evidence("夹具合成：old_name.py → new_name.py，无内容变更", None,
                         "2020-03-16T00:00:00Z", method="SQUASH"),
                base, head, files)


def case_903():
    base, head = sha("a", 8), sha("b", 903)
    b = side(base, "alpha/core.py", 130, 100, 4, 6, 6,
             control(if_=6, for_=2, returns=6, early=2))
    a = side(head, "alpha/core.py", 134, 104, 4, 6, 6,
             control(if_=6, for_=2, returns=6, early=2))
    files = [{
        "old_path": "alpha/core.py", "new_path": "alpha/core.py",
        "status": "AMBIGUOUS", "category": "PRODUCTION",
        "churn": {"added": 6, "deleted": 6},
        "before": b, "after": a, "delta": None,
        "pair": {"status": "ambiguous", "match_method": None, "qualified_name": None,
                 "start_line_before": None, "end_line_before": None,
                 "start_line_after": None, "end_line_after": None,
                 "before": None, "after": None, "delta": None,
                 "reason": "AMBIGUOUS_NAME"},
        "diff": diff([{"old_start": 60, "old_lines": 2, "new_start": 60, "new_lines": 2,
                       "lines": [
                           line(" ", 60, 60, "    def run(self):"),
                           line("+", None, 61, "        # 同名函数出现多个候选"),
                           line(" ", 61, 62, "        return self._step()")]}]),
        "missing": ["FUNCTION_AMBIGUOUS"],
    }]
    return case(903, "fixture",
                "配对歧义：同名函数多个候选，拒绝配对且不任选一侧",
                0, 903,
                evidence("夹具合成：函数级配对歧义，按规则不配对", None,
                         "2020-03-17T00:00:00Z"),
                base, head, files)


def case_904():
    base, head = sha("a", 9), sha("b", 904)
    files = [{
        "old_path": "alpha/render.py", "new_path": "alpha/render.py",
        "status": "MISSING_SOURCE", "category": "PRODUCTION",
        "churn": {"added": None, "deleted": None},
        "before": None, "after": None, "delta": None, "pair": None,
        "diff": diff([], available=False, reason="NO_OBJECT"),
        "missing": ["NEW_OBJECT_MISSING", "OLD_OBJECT_MISSING"],
    }]
    return case(904, "fixture",
                "无源码：本地 Git 对象缺失，仅展示元数据与缺失原因",
                0, 904,
                evidence("夹具合成：新旧对象不可读，仅保留元数据", None,
                         "2020-03-18T00:00:00Z"),
                base, head, files)


def build() -> dict:
    cases = [case_758(), case_721(), case_1032(), case_814(), case_792(),
             case_901(), case_902(), case_903(), case_904()]
    return {
        "schema": "F12-cases-1",
        "rule_version": "F12-metrics-1",
        "repo": REPO,
        "origin": "FIXTURE",
        "anchor_sha": ANCHOR,
        "window": WINDOW,
        "generated_from": {"snapshot_id": None, "collection_run": 1,
                           "trace_run": 1, "change_run": 1},
        "notes": [SYNTH_NOTE, "字段与枚举定义见 docs/F12-F13-cases-contract.md。"],
        "cases": cases,
    }


def main() -> int:
    doc = build()
    OUT.parent.mkdir(parents=True, exist_ok=True)
    OUT.write_text(json.dumps(doc, ensure_ascii=False, indent=2, sort_keys=True) + "\n",
                   encoding="utf-8", newline="\n")
    print(f"written {OUT} cases={len(doc['cases'])}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())