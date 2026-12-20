"""F11 · B1 自有教学实验：冻结的性质定义（定义域 + 精确期望）。

每条性质在此冻结：
- 定义域（输入取值范围、长度、类型）；
- 精确期望（可判定的等式 / 守恒条件，不是模糊断言）；
- 缺陷版 / 修正版样例文件路径（相对 ``examples/``）；
- 允许被动态追踪的函数名；
- 文档化非法输入（必须抛 ``ValueError``）。

性质清单：
- P1 ``units_roundtrip``：整数单位换算往返；
- P2 ``bucket_conservation``：月份分桶计数守恒；
- P3 ``group_order_independent``：分组结果对输入顺序不敏感。
"""
from __future__ import annotations

import importlib.util
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable

#: 实验独立依赖（不写入 requirements.txt）；版本见 requirements-lab.txt
REQUIRED_DEPENDENCIES = ("hypothesis", "coverage")

EXAMPLES_DIR = Path(__file__).resolve().parent / "examples"


def missing_dependencies() -> list[str]:
    """返回当前环境缺失的实验依赖名列表（空列表表示齐备）。"""
    missing: list[str] = []
    for dep in REQUIRED_DEPENDENCIES:
        try:
            importlib.import_module(dep)
        except ImportError:
            missing.append(dep)
    return missing


@dataclass(frozen=True)
class CheckResult:
    """单例输入的性质判定结果。

    status 取值：
    - ``OK``：性质成立；
    - ``VIOLATION``：性质被违反（最小反例由此记录）；
    - ``EXPECTED_EXCEPTION``：文档化非法输入抛出了文档化异常；
    - ``UNEXPECTED_EXCEPTION``：出现未预期异常。
    """

    status: str
    expected: Any
    actual: Any
    message: str
    input_value: Any = None


@dataclass(frozen=True)
class PropertySpec:
    property_id: str
    title: str
    domain: str
    expectation: str
    version_files: dict[str, str]
    allowed_functions: tuple[str, ...]
    make_strategy: Callable[[], Any]
    check: Callable[[Any, Any], CheckResult]
    invalid_inputs: tuple[Any, ...]
    note: str = ""
    #: 自然语言形式化性质陈述（可读描述，不只给函数名）
    description: str = ""
    #: 「正确性属性」依据：对应哪条不变量 / 规格 / 数学性质，引用样例 docstring
    correctness_basis: str = ""
    #: 规格出处（样例 docstring 相对路径，供实验中心溯源）
    docstring_ref: str = ""

    def module_path(self, version: str) -> Path:
        return EXAMPLES_DIR / self.version_files[version]

    def load_module(self, version: str):
        """按文件路径加载样例模块（不依赖 tools 为安装包）。"""
        path = self.module_path(version)
        spec = importlib.util.spec_from_file_location(
            f"f11_{self.property_id}_{version}", path)
        if spec is None or spec.loader is None:
            raise ImportError(f"无法加载样例模块：{path}")
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        return module


# ----------------------------------------------------------------------
# 性质判定函数
# ----------------------------------------------------------------------
def _check_units(module: Any, n: int) -> CheckResult:
    try:
        kib, rem = module.to_kib(n)
        back = module.to_bytes(kib, rem)
    except ValueError as exc:
        return CheckResult(
            "EXPECTED_EXCEPTION", "非负整数字节数",
            f"ValueError: {exc}", "文档化非法输入", n)
    except Exception as exc:  # noqa: BLE001 - 实验记录未预期异常类型
        return CheckResult(
            "UNEXPECTED_EXCEPTION", "非负整数字节数",
            f"{type(exc).__name__}: {exc}", "未预期异常", n)
    ok = back == n
    return CheckResult(
        "OK" if ok else "VIOLATION", n, back,
        "往返后字节数 == 输入字节数", n)


def _check_buckets(module: Any, months: list[int]) -> CheckResult:
    try:
        counts = module.count_by_quarter(months)
    except ValueError as exc:
        return CheckResult(
            "EXPECTED_EXCEPTION", "月份 ∈ 1..12",
            f"ValueError: {exc}", "文档化非法输入", months)
    except Exception as exc:  # noqa: BLE001
        return CheckResult(
            "UNEXPECTED_EXCEPTION", "月份 ∈ 1..12",
            f"{type(exc).__name__}: {exc}", "未预期异常", months)
    total = sum(counts.values())
    ok = total == len(months) and all(0 <= b <= 3 for b in counts)
    return CheckResult(
        "OK" if ok else "VIOLATION", len(months), total,
        "计数守恒：桶内总数 == 输入长度，且桶编号 ∈ 0..3", months)


def _check_groups(module: Any, items: list[tuple[int, int]]) -> CheckResult:
    try:
        actual = module.group_by_key(items)
    except ValueError as exc:
        return CheckResult(
            "EXPECTED_EXCEPTION", "键 ∈ 1..3",
            f"ValueError: {exc}", "文档化非法输入", items)
    except Exception as exc:  # noqa: BLE001
        return CheckResult(
            "UNEXPECTED_EXCEPTION", "键 ∈ 1..3",
            f"{type(exc).__name__}: {exc}", "未预期异常", items)
    # 独立求和基准（与输入顺序无关）；同键应累加，后写覆盖即违反
    reference = {1: 0, 2: 0, 3: 0}
    for key, value in items:
        reference[key] += value
    ok = actual == reference
    return CheckResult(
        "OK" if ok else "VIOLATION", reference, actual,
        "分组结果 == 顺序无关的求和基准", items)


# ----------------------------------------------------------------------
# Hypothesis 策略（惰性导入，避免在未安装依赖时崩溃）
# ----------------------------------------------------------------------
def _units_strategy() -> Any:
    from hypothesis import strategies as st
    return st.integers(min_value=0, max_value=1_000_000)


def _buckets_strategy() -> Any:
    from hypothesis import strategies as st
    return st.lists(st.integers(min_value=1, max_value=12),
                    min_size=0, max_size=20)


def _groups_strategy() -> Any:
    from hypothesis import strategies as st
    return st.lists(
        st.tuples(st.integers(1, 3), st.integers(-100, 100)),
        min_size=0, max_size=20)


PROPERTIES: tuple[PropertySpec, ...] = (
    PropertySpec(
        property_id="units_roundtrip",
        title="整数单位换算往返（字节 ↔ KiB）",
        domain="n 为整数，0 <= n <= 1_000_000 字节；不接受布尔值、负数或非整数。",
        expectation="to_bytes(*to_kib(n)) == n：往返后字节数与输入严格相等。",
        version_files={"buggy": "units/buggy.py", "fixed": "units/fixed.py"},
        allowed_functions=("to_kib", "to_bytes"),
        make_strategy=_units_strategy,
        check=_check_units,
        invalid_inputs=(-1,),
        note="缺陷版 to_kib 丢弃余数；修正版保留商与余数，往返恒等。",
        description="对任意合法非负整数 n，先经 to_kib 分解为 (KiB, 余数)，"
                    "再经 to_bytes 还原，所得字节数必须与输入 n 严格相等（往返恒等映射）。",
        correctness_basis="对应单位换算的代数不变量：带余除法 n = q·1024 + r（0 ≤ r < 1024）"
                          "是复合映射 to_bytes∘to_kib 等于恒等映射的前提；余数被丢弃则映射不"
                          "可逆。样例 docstring 冻结规格 `to_bytes(*to_kib(n)) == n`"
                          "（examples/units/buggy.py 与 fixed.py 首部注释）。该性质刻画函数对"
                          "规格的正确性，而非输入边界校验。",
        docstring_ref="tools/experiments/examples/units/{buggy,fixed}.py docstring"
                      "（定义域与精确期望）"),
    PropertySpec(
        property_id="bucket_conservation",
        title="月份分桶计数守恒",
        domain="months 为整数列表，长度 0..20；每个月份 m ∈ {1, ..., 12}。",
        expectation="sum(count_by_quarter(months).values()) == len(months)，"
                    "且每个月份恰好落入桶编号 0..3 之一（不丢月份）。",
        version_files={"buggy": "buckets/buggy.py", "fixed": "buckets/fixed.py"},
        allowed_functions=("bucket_month", "count_by_quarter"),
        make_strategy=_buckets_strategy,
        check=_check_buckets,
        invalid_inputs=((1, 13),),
        note="缺陷版桶编号误用 m // 3，月份 12 越界被静默丢弃；修正版用 (m-1)//3。",
        description="对任意合法月份列表，分桶计数之和必须等于输入长度，且每个月份恰好"
                    "落入 4 个季度桶（编号 0..3）之一：不丢月份，也不产生越界桶。",
        correctness_basis="对应计数守恒不变量：桶映射 m → bucket 应是 {1..12} 到 {0..3} 的"
                          "完备划分；「计数总和 == 列表长度」是无元素被丢弃的直接判据，桶编号"
                          "越界（如桶 4）即违反划分规格。规格见样例 docstring 冻结的两条精确"
                          "期望（examples/buckets/buggy.py 与 fixed.py 首部注释）。",
        docstring_ref="tools/experiments/examples/buckets/{buggy,fixed}.py docstring"
                      "（定义域与精确期望）"),
    PropertySpec(
        property_id="group_order_independent",
        title="分组结果对输入顺序不敏感",
        domain="items 为二元组列表，长度 0..20；键 k ∈ {1, 2, 3}，值 v ∈ [-100, 100]。",
        expectation="group_by_key(items) 与独立求和基准一致：同键累加，"
                    "聚合结果与输入排列顺序无关。",
        version_files={"buggy": "groups/buggy.py", "fixed": "groups/fixed.py"},
        allowed_functions=("group_by_key",),
        make_strategy=_groups_strategy,
        check=_check_groups,
        invalid_inputs=(((4, 1),),),
        note="缺陷版同键后写覆盖；修正版同键求和。",
        description="分组聚合结果必须与输入排列顺序无关：同键条目按值累加，结果等于"
                    "独立基准按键逐项求和的值。",
        correctness_basis="对应可交换 / 可结合聚合不变量：整数加法满足交换律与结合律，"
                          "故按键求和的聚合结果不应依赖遍历顺序；「后写覆盖」破坏该不变量，"
                          "使结果随排列改变。规格见样例 docstring `group_by_key(items) 与"
                          "独立求和基准一致`（examples/groups/buggy.py 与 fixed.py 首部注释）。",
        docstring_ref="tools/experiments/examples/groups/{buggy,fixed}.py docstring"
                      "（定义域与精确期望）"),
)


def get_property(property_id: str) -> PropertySpec:
    for spec in PROPERTIES:
        if spec.property_id == property_id:
            return spec
    raise KeyError(f"未知性质：{property_id}")
