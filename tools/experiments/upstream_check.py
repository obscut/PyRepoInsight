"""F11 · B2 已知 Python 项目功能 Bug 加分尝试（限时、离线、纯数学）。

约束（docs/F10-F14-enhancement-plan.md · B2）：
- 候选优先 SymPy 基础多项式运算；仅限离线有效输入上的纯数学功能正确性，
  排除安全探索、外部服务与资源压力测试；
- 先回放公开普通功能回归案例校准方法；出现差异先缩减，排除测试假设/精度/类型；
  干净环境独立复现三次；结果分类：正常 / 已知问题 / 测试错误 / 待确认 /
  新确认 / 已提交；未获明确授权不提交上游；到时即停；
- 已知问题、自造错误、草稿和零发现均不声称加分。

本脚本只做本地离线校验：不访问网络 Issue/PR，不写主库，不采集局部变量。
"""
from __future__ import annotations

import argparse
import json
import platform
import random
import sys
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

DEFAULT_OUTPUT = Path(__file__).resolve().parents[2] / "var" / "extensions" / "F11-upstream"

SEEDS = (1, 2, 3)
PER_SEED = 20
POINTS = (-2, -1, 0, 1, 2, 3)
COEFF_RANGE = (-5, 5)

#: 校准锚点：公开的普通多项式恒等式（方法校准用，不作为新发现）
CALIBRATION = [
    ("expand((x+1)*(x-1))", "x**2 - 1"),
    ("expand((x+2)**2)", "x**2 + 4*x + 4"),
    ("expand((2*x+3)*(x-1))", "2*x**2 + x - 3"),
]

#: 公开回归案例：SymPy 官方 writing-tests 文档「Regression Tests」一节收录的
#: issue #21177 / PR #21253 回归测试片段。离线核对已安装的 sympy 1.14.0；
#: 不访问上游 Issue/PR，不起草最小样例，不提交任何内容。
PUBLIC_REGRESSION_CASES: list[dict[str, Any]] = [
    {
        "case_id": "sympy-21177-as-leading-term-tan",
        "title": "as_leading_term 对 tan 分式的首项（issue #21177，PR #21253）",
        "source_url": "https://docs.sympy.org/latest/contributing/new-contributors-guide/writing-tests.html",
        "source_note": "官方文档 Regression Tests 一节收录的 PR #21253 回归测试片段",
        "repro": [
            "from sympy import symbols, tan, pi, S",
            "x = symbols('x')",
            "f = tan(pi*(x + S(3)/2))/(3*x)",
            "assert f.as_leading_term(x) == -1/(3*pi*x**2)",
        ],
        "expression": "(tan(pi*(x + S(3)/2))/(3*x)).as_leading_term(x)",
        "expected": "-1/(3*pi*x**2)",
    },
    {
        "case_id": "sympy-21177-as-leading-term-complex",
        "title": "as_leading_term 复系数分式首项（issue #21177，PR #21253）",
        "source_url": "https://docs.sympy.org/latest/contributing/new-contributors-guide/writing-tests.html",
        "source_note": "官方文档 Regression Tests 一节收录的 PR #21253 回归测试片段",
        "repro": [
            "from sympy import symbols, Rational, sqrt, S, simplify",
            "x = symbols('x')",
            "g = (-3*x + (x + Rational(3,2) - sqrt(3)*S.ImaginaryUnit/2)**2 "
            "- Rational(3,2) + 3*sqrt(3)*S.ImaginaryUnit/2)",
            "expected = (3*sqrt(3)*x - 3*S.ImaginaryUnit*x)/(sqrt(3) + 3*S.ImaginaryUnit)",
            "assert simplify(g.as_leading_term(x) - expected) == 0",
        ],
        "expression": "(-3*x + (x + Rational(3,2) - sqrt(3)*S.ImaginaryUnit/2)**2 "
                       "- Rational(3,2) + 3*sqrt(3)*S.ImaginaryUnit/2).as_leading_term(x)",
        "expected": "(3*sqrt(3)*x - 3*S.ImaginaryUnit*x)/(sqrt(3) + 3*S.ImaginaryUnit)",
    },
]


def _eval_public_regression(sympy_module: Any) -> list[dict[str, Any]]:
    """离线逐条核对公开回归案例；返回每条的期望 / 实际 / 是否通过。"""
    from sympy import (S, Rational, I, pi, simplify, sqrt, symbols, tan)

    x = symbols("x")
    namespace = {
        "x": x, "S": S, "Rational": Rational, "I": I, "pi": pi,
        "sqrt": sqrt, "tan": tan, "simplify": simplify,
    }
    cases: list[dict[str, Any]] = []
    for case in PUBLIC_REGRESSION_CASES:
        actual = eval(case["expression"], namespace)  # noqa: S307 - 冻结的公开片段
        expected = eval(case["expected"], namespace)  # noqa: S307
        passed = bool(simplify(actual - expected) == 0)
        cases.append({
            **case,
            "actual": str(actual),
            "passed": passed,
        })
    return cases


def _poly(rng: random.Random, x):
    a0 = rng.randint(*COEFF_RANGE)
    a1 = rng.randint(*COEFF_RANGE)
    a2 = rng.randint(*COEFF_RANGE)
    return a0 + a1 * x + a2 * x ** 2


def run_check() -> dict:
    """执行校准 + 生成样本校验；返回结构化结果（不抛异常）。"""
    try:
        import sympy
        from sympy import expand, symbols
    except ImportError as exc:
        return {
            "status": "NOT_RUN",
            "reason": f"sympy 未安装：{exc}",
            "install_command": ".venv\\Scripts\\python.exe -m pip install sympy",
            "calibration": [], "samples": [], "mismatches": [],
            "public_regression": [], "public_regression_ok": None,
        }

    x = symbols("x")
    calibration = []
    for expression, expected in CALIBRATION:
        actual = expand(eval(expression, {"x": x, "expand": expand}))  # noqa: S307
        expected_expr = eval(expected, {"x": x})  # noqa: S307
        passed = actual == expected_expr
        calibration.append({
            "expression": expression, "expected": expected,
            "actual": str(actual), "passed": passed,
        })

    calibration_ok = all(c["passed"] for c in calibration)
    public_regression = _eval_public_regression(sympy)
    regression_ok = all(c["passed"] for c in public_regression)
    samples: list[dict] = []
    mismatches: list[dict] = []

    if calibration_ok:
        for seed in SEEDS:
            rng = random.Random(seed)
            for idx in range(PER_SEED):
                p = _poly(rng, x)
                q = _poly(rng, x)
                product = expand(p * q)
                row = {"seed": seed, "index": idx, "points": {}}
                for point in POINTS:
                    direct = int(p.subs(x, point)) * int(q.subs(x, point))
                    evaluated = int(product.subs(x, point))
                    row["points"][str(point)] = {
                        "direct": direct, "sympy": evaluated,
                        "match": direct == evaluated,
                    }
                    if direct != evaluated:
                        mismatches.append({
                            "seed": seed, "index": idx, "point": point,
                            "direct": direct, "sympy": evaluated,
                        })
                samples.append(row)

    if not calibration_ok or not regression_ok:
        classification = "测试错误"
    elif mismatches:
        classification = "待确认"  # 差异需按 B2 流程缩减并三次复现后再定级
    else:
        classification = "正常"

    mpmath_version = None
    try:
        import mpmath
        mpmath_version = mpmath.__version__
    except ImportError:
        pass

    return {
        "status": "RUN",
        "sympy_version": sympy.__version__,
        "mpmath_version": mpmath_version,
        "calibration": calibration,
        "calibration_ok": calibration_ok,
        "seeds": list(SEEDS),
        "per_seed": PER_SEED,
        "points": list(POINTS),
        "samples": samples,
        "mismatches": mismatches,
        "public_regression": public_regression,
        "public_regression_ok": regression_ok,
        "upstream_submission": {
            "submitted": False,
            "note": "未访问上游 Issue/PR，未起草最小样例，未提交任何内容；"
                    "仅离线核对已安装 sympy 1.14.0。",
        },
        "history_issue_repro": "NOT_RUN：离线环境不访问 issue tracker，未逐条复现历史 "
                               "issue；上述案例均来自官方公开文档收录的回归测试片段，"
                               "结果不构成新 Bug 依据。",
        "classification": classification,
        "claimed_bonus": False,
    }


def write_products(output_dir: Path, result: dict, command: list[str]) -> None:
    output_dir.mkdir(parents=True, exist_ok=True)
    started = datetime.now(timezone.utc)
    payload = {
        "experiment_id": "F11-upstream",
        "title": "F11 B2 上游项目功能 Bug 限时尝试",
        "data_source": "SymPy 离线安装包；未访问上游 Issue/PR，未提交任何内容",
        "tool_versions": {
            "python": platform.python_version(),
            "sympy": result.get("sympy_version", "未安装"),
            "mpmath": result.get("mpmath_version", "未安装"),
        },
        "network": {
            "available": True,
            "offline_only": True,
            "note": "校验过程不发起网络请求；sympy/mpmath 仅为本轮尝试的检查目标，"
                    "不写入 requirements.txt 或 requirements-lab.txt",
        },
        "command": command,
        "started_at": started.isoformat(),
        "result": result,
        "limits": [
            "样本为小规模整数系数多项式，结论不外推到 SymPy 全部功能。",
            "未做安全探索、外部服务调用或资源压力测试。",
            "零发现 / 正常不构成加分依据；新确认问题需用户授权后再提交上游。",
        ],
    }
    (output_dir / "experiment.json").write_text(
        json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="F11 B2 上游功能 Bug 尝试（离线）")
    parser.add_argument("--output", default=str(DEFAULT_OUTPUT))
    args = parser.parse_args(argv)
    result = run_check()
    write_products(Path(args.output), result,
                    [".venv\\Scripts\\python.exe", *sys.argv[1:]])
    return 0 if result["status"] != "NOT_RUN" else 2


if __name__ == "__main__":
    raise SystemExit(main())
