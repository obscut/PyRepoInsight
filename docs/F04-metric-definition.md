# F04 度量口径定义

状态：**口径对齐现有实现**（`core/change_diff.py`、`core/change_ast.py`、`core/change_match.py`、`core/change_metrics.py`、`core/change_report.py`、`core/file_category.py`、`core/trace_eligibility.py`）。本文件定义 F04 修复前后代码分析的指标公式、单位、实现位置、优先级与缺失值语义；总体设计见 [F04-plan.md](F04-plan.md)。规则版本 `RULE_VERSION = "F04/1.1"`（变更记录见 §11）。

## 1　适用范围与版本冻结

- 适用对象：F03 判定为可信修复链路（`grade=A`、未撤销、`Landing.scope_status=CONFIRMED`）的 PR，在 `before_sha`（首个落地提交的第一父）与 `after_sha`（末个落地提交）两侧计算文件级与函数级度量。
- 工具链版本在运行时由 `freeze_tool_versions()` 冻结并写入 `ChangeAnalysisRun.tool_versions`；口径变更即视为新算法版本（`rule_version`），不得在旧版本下改写数值口径。

| 工具 / 运行时 | 冻结版本 | 说明 |
|---|---|---|
| Python | 3.13.15 | 运行时 `platform.python_version()` 记录入 `tool_versions.python` |
| radon | 6.0.1 | CC 与 SLOC 的计算引擎；`tool_versions.radon` 记录 `radon.__version__` |
| Django | 5.2.20 | 模型与迁移框架 |
| pytest | 9.2.0 | 离线回归测试框架 |

> 口径以本文件与代码为准；任何指标的计数表、边界行归属或缺失值处理调整，必须先更新本节版本记录与 `rule_version`，再落库新数值。

## 2　优先级总览

| 优先级 | 指标 | 状态 |
|---|---|---|
| P0 | LOC、SLOC、CC、Added Lines、Deleted Lines、Churn、Changed Files、Changed Functions；派生配对指标 ΔCC、ΔLOC | 已实现，参与当前落库与导出 |
| P1 | MI（Maintainability Index，可维护性指数） | **未实现，不参与当前导出** |
| P2 | Halstead 复杂度（词汇量、难度、工作量等） | **未实现，不参与当前导出** |

## 3　P0 文件级指标定义

| 指标名 | 含义 | 计算公式 | 单位 | 实现位置 | 优先级 | 缺失值语义 |
|---|---|---|---|---|---|---|
| LOC（`before_loc` / `after_loc`） | 文件物理行数（含空行、注释行、docstring 行） | 文本按 `\n` 拆分；末尾换行不产生额外空行；`len(lines)` | 行 | `core/change_diff.py` `_loc` | P0 | 读取失败 / UTF-8 解码失败 → null；`ADDED` 文件 before 侧为 null，`DELETED` 文件 after 侧为 null；绝不填零 |
| SLOC（`before_sloc` / `after_sloc`） | 源语句行数：空行、注释行、docstring 行不计 | `radon.raw.analyze(text).sloc`（Module.sloc 口径） | 行 | `core/change_diff.py` `_sloc` | P0 | tokenize / 语法异常 → null；`ADDED` 缺 before、`DELETED` 缺 after 侧为 null；绝不填零 |
| Added Lines（`added_lines`） | 差异新增行数（git numstat 口径） | `git diff-tree -r -M --numstat -z` 解析；`-`（二进制）兜底记 0 | 行 | `core/change_git.py` `FileDiffEntry`；`core/change_diff.py` `build_file_change` | P0 | 二进制文件计 0（非 null）；Git 失败时该文件进 `READ_ERROR`，增删行不冒充有效统计 |
| Deleted Lines（`deleted_lines`） | 差异删除行数（git numstat 口径） | 同上 | 行 | 同上 | P0 | 同上 |
| Churn（`ChangeSet.churn`） | 净变更行数 | `added_lines + deleted_lines` | 行 | `core/change_metrics.py` `analyze_changeset` | P0 | 由增删行聚合；无增删时为 0 |
| Changed Files（`ChangeSet.changed_files`） | 参与 AST 分析的文件数 | 排除 `BINARY` / `NON_PYTHON`；`READ_ERROR` / `AST_ERROR` 文件仍计入 | 个 | `core/change_metrics.py` `analyze_changeset` 统计 `files` | P0 | 无有效文件时为 0 |

### 3.1 文件 LOC 口径细则

- 物理行数按源码文本拆分，不以 radon 或编译结果为准；空行、注释、docstring 均计入 LOC。
- 文件末尾存在换行符时，不把换行符之后的空串计为额外空行（`_loc` 中弹出尾部空串）。
- 编码判定：内容含 NUL 字节视为二进制；UTF-8 严格解码失败记 `READ_ERROR`，不做宽松替换后继续统计。

### 3.2 Changed Files 与跳过文件的关系

| `analysis_status` | 是否计入 Changed Files | 产出 LOC/SLOC/函数 |
|---|---|---|
| `OK` | 是 | 是 |
| `READ_ERROR` | 是 | 否（双侧 LOC/SLOC 为 null，不产出函数行） |
| `AST_ERROR` | 是 | 否（不产出函数行，不计零复杂度） |
| `SKIPPED_BINARY` | 否 | 否 |
| `SKIPPED_NON_PYTHON` | 否 | 否（保留 diff 增删统计） |

## 4　P0 函数级指标定义

| 指标名 | 含义 | 计算公式 | 单位 | 实现位置 | 优先级 | 缺失值语义 |
|---|---|---|---|---|---|---|
| 函数 LOC（`before_loc` / `after_loc`） | 函数体物理行数（含 def 行、不含装饰器行） | `end_lineno - lineno + 1` | 行 | `core/change_metrics.py` `_function_loc` | P0 | 缺失侧（新增/删除函数）为 null；绝不填零 |
| 函数 SLOC（`before_sloc` / `after_sloc`） | 函数源语句行数（dedent 后 radon.raw 口径） | `textwrap.dedent(fn.source)` 后 `radon.raw.analyze(…).sloc` | 行 | `core/change_metrics.py` `_function_sloc` | P0 | 解析异常 → null；缺失侧为 null；绝不填零 |
| CC（`before_cc` / `after_cc`） | 圈复杂度（cyclomatic complexity） | radon `ComplexityVisitor`；`cc_visit_ast` 全文件口径，按 `(函数名, 起始行)` 映射；映射未命中兜底 `ComplexityVisitor.from_ast(node)` | 圈 | `core/change_ast.py` `cc_map` / `function_cc`；`core/change_metrics.py` `_function_cc` | P0 | 兜底失败 → null；缺失侧为 null；AST 失败不产出函数行，绝不计零复杂度 |
| Changed Functions（`ChangeSet.changed_functions`） | 发生变更的函数数 | `MODIFIED + ADDED + DELETED + RENAMED` | 个 | `core/change_metrics.py` `analyze_changeset` | P0 | 无变更函数时为 0 |
| ΔCC（`delta_cc`，派生） | 配对函数前后复杂度差 | `after_cc - before_cc`（仅配对类型且两侧非空） | 圈 | `core/change_report.py` `_delta` / `_function_row` | P0 | 任一侧缺失 → null；不参与配对统计（见 §7） |
| ΔLOC（`delta_loc`，派生） | 配对函数前后行数差 | `after_loc - before_loc`（仅配对类型且两侧非空） | 行 | 同上 | P0 | 同上 |

### 4.1 函数收集范围

- 标准库 `ast` 收集：顶层函数、类方法、异步函数（`AsyncFunctionDef`）、嵌套函数；记录装饰器、起止行、类限定链、作用域链与函数原文（def 行至函数体末行，含缩进，不含装饰器行）。
- 匹配键为局部限定名（类链 + 外层函数链 + 自身名），**不含模块前缀**：文件重命名会改变模块名，模块名不进匹配键；落库 `qualified_name` 才组装模块前缀。
- 同一 `(函数名, 起始行)` 在 radon blocks 与 Class.methods 中重复出现时去重，不重复计 CC。

### 4.2 函数变更类型计数归属

| 函数 change_type | 计入 Changed Functions | 计入 Matched Functions | 说明 |
|---|---|---|---|
| `MODIFIED` | 是 | 是 | 双侧匹配，原文变化 |
| `ADDED` | 是 | 否 | 仅 after 侧存在且唯一 |
| `DELETED` | 是 | 否 | 仅 before 侧存在且唯一 |
| `RENAMED` | 是 | 是 | P2 匹配且原文一致 |
| `UNCHANGED` | 否 | 是 | P1 匹配且原文一致 |
| `UNMATCHED` | 否 | 否 | 歧义不推断配对，或单侧无法唯一匹配 |

## 5　未实现 / 延期指标（明确标注，不参与当前导出）

### 5.1 P1：MI（Maintainability Index，可维护性指数）

- **状态：未实现，不参与当前导出。** 数据库中不设 MI 字段，CSV/JSON 导出不出现 MI 列；后续批次若实现，须冻结其计算公式（radon `mi_visit` 口径或既有工程约定）、权重与截断规则，并升级 `rule_version`。
- 当前不得以 CC、SLOC 或二者比值估算 MI 后填入导出。

### 5.2 P2：Halstead 复杂度

- **状态：未实现，不参与当前导出。** 包括 Halstead 词汇量（`n1+n2`）、程序词汇量（`N1+N2`）、容量、难度、工作量、程序 bug 估计等指标；当前不做词法算子/操作数统计。
- 后续实现须先定义算子/操作数识别表、重复项归并规则与单位，再落库新数值；在此之前禁止在导出或汇总中引用 Halstead 数值。

## 6　缺失值 null 语义总则

1. **null 不等于 0**：缺失侧（新增/删除函数、读取失败、解析失败）的 CC/LOC/SLOC 一律为 null；禁止把 null 填成 0 后参与差值、聚合或配对统计。
2. **CSV 表示**：导出时 `None` 写为空串（`change_report._blank`）；空串仅表示缺失，不代表数值 0；汇总计数中的 0 是真实聚合结果，不得与空串混淆。
3. **单侧缺失归属**：
   - `ADDED` 函数：before 侧起止行、CC、LOC、SLOC 全部为 null；
   - `DELETED` 函数：after 侧起止行、CC、LOC、SLOC 全部为 null；
   - 歧义 `UNMATCHED` 行：对侧字段为 null，不补全。
4. **文件侧缺失**：`ADDED` 文件无 before 侧、`DELETED` 文件无 after 侧；`READ_ERROR` 文件双侧 LOC/SLOC 不写有效值（null）。
5. **跳过文件不产出度量**：`BINARY` / `NON_PYTHON` 文件不写 LOC/SLOC/函数行；其 `added_lines` / `deleted_lines` 为 numstat 统计（二进制兜底 0），不属于缺失值。
6. **失败不计零**：Git 读取失败、AST 解析失败不产出函数行，不计零复杂度；失败原因写入 `failure_reason`，文件状态记 `READ_ERROR` / `AST_ERROR`。

## 7　配对差值与配对统计禁用规则

### 7.1 配对资格

- 配对类型仅为 `MODIFIED` / `RENAMED` / `UNCHANGED`（`change_report.PAIRED_TYPES`）；`ADDED` / `DELETED` / `UNMATCHED` 不属于配对样本。
- ΔCC、ΔLOC 仅在双侧度量均非空时计算：

```
ΔCC  = after_cc  - before_cc   （before_cc、after_cc 均非空）
ΔLOC = after_loc - before_loc  （before_loc、after_loc 均非空）
```

- 任一侧为 null 时，差值返回 `None`（导出空串），不得按 `0 - x` 或 `x - 0` 计算。

### 7.2 禁用规则

- **禁止把缺失侧当零**：新增/删除/未匹配函数的 null 侧，不得填 0 参与 ΔCC/ΔLOC、均值、中位数、分位数或配对检验。
- **配对统计样本受限**：配对均值、配对中位数、配对 t 检验、Wilcoxon 符号秩检验、相关性等统计量，只能使用双侧度量均非空的配对行；单侧样本只能计入未配对的描述性统计，不得混入配对结果。
- **禁止跨类型合并分母**：`CHANGED`（MODIFIED/ADDED/DELETED/RENAMED）与 `MATCHED`（MODIFIED/RENAMED/UNCHANGED）口径不同，汇总与导出须分列，不得用后者分母计算前者比例。
- **歧义不推断**：任一侧同名函数多于一个时，该名全部 `UNMATCHED`；不得按行号接近度、函数体相似度补配后参与差值统计。

## 8　特殊文件与失败处理

| 场景 | 判定条件 | 处理 | 状态标记 |
|---|---|---|---|
| 二进制文件 | numstat 增删为 `-`；内容含 NUL 字节；UTF-8 解码失败 | 记录跳过，不产出 LOC/SLOC/函数；增删行兜底 0 | `SKIPPED_BINARY` |
| 非 Python 文件 | 后缀非 `.py` / `.pyi` | 保留 diff 增删统计，跳过 AST 与函数匹配 | `SKIPPED_NON_PYTHON` |
| 读取失败 | git 对象缺失、目录不存在、编码异常 | 不写双侧 LOC/SLOC；记录失败原因；不产出函数行 | `READ_ERROR` |
| AST 解析失败 | 语法错误、版本不兼容、`MemoryError` / `RecursionError` 等 | 不产出函数行，不计零复杂度；记录异常类型与信息 | `AST_ERROR` |
| Git 差异失败 | `diff-tree` 失败（对象缺失或历史不可达） | 该 PR 记 `error_reason`，不继续逐文件分析 | `ChangeSet.error_reason` |

补充约定：

- 文本输出统一 `utf-8`、`errors=replace`；文件内容以二进制安全读取后再由调用方判定编码。
- 重命名条目路径顺序以树成员关系核实（旧路径存在于 before 树、新路径存在于 after 树），不依赖 git 版本在 `-z` 输出中的顺序。
- 装饰器行不计入函数起止行；函数原文切片从 def 行开始。

## 9　幂等与可追溯性

### 9.1 幂等

- 运行以 `(trace_run, rule_version, input_digest)` 为唯一键：`SUCCESS` 结果只读复用，重复执行不重建，导出字节与首跑一致；残留 `RUNNING` / `FAILED` 运行先清空本运行全部产物再重建。
- 输入指纹 `input_digest` 由合格记录（PR、Issue、SHA、落地提交、合并策略、核验方法）规范化 JSON 计算 SHA-256；输入或边界 SHA 变化即产生新指纹，不复用旧结果。
- 重建只清理本运行产物，不触碰 F02/F03 表与 `qwerty` 旧表。

### 9.2 可追溯性

每个落库数值必须可回溯到：

1. **边界 SHA**：`ChangeSet.base_sha`（首个落地提交的第一父）、`ChangeSet.head_sha`（末个落地提交）、`ChangeSet.landed_commits`；
2. **工具版本**：`ChangeAnalysisRun.tool_versions`（python / radon）；
3. **规则与输入**：`rule_version`、`input_digest`；
4. **上游来源**：`trace_run`、`collection_run`、`repository`、F03 规则版本 `f03_rule_version`、Git 锚点 SHA `git_anchor_sha`。

`summary.json`（schema `F04-summary-1`）记录上述追溯字段，以及 counts（按文件状态、函数变更类型分列）、failures（PR 级失败）、skipped（逐文件跳过原因）、rejections（准入拒绝原因）。导出不含令牌、不含源码正文，只输出路径、名字与度量。

### 9.3 口径变更流程

- 任一指标公式、计数表、边界行归属或缺失值处理调整：先更新本文件与版本冻结记录，升级 `rule_version`，再落库新数值；旧版本数值保留审计，不被新版本口径覆盖。
- P1 MI、P2 Halstead 在实现并冻结口径前，保持“未实现，不参与当前导出”状态，不得在汇总、图表或对外结论中引用。

## 10　文件分层与生产范围（file-category-1）

### 10.1 类别与判定规则

文件按仓库内路径归入互斥七类（规则版本 `file-category-1`，实现 `core/file_category.py`）：

| 类别 | 含义 | 典型路径 |
|---|---|---|
| `PRODUCTION` | 运行时生产源码（`.py` / `.pyi`，未落入下列专项目录/后缀） | `httpx/_client.py`、`src/core/queue.py` |
| `TEST` | 测试目录或测试命名文件 | `tests/client/test_auth.py`、`test_redirects.py`、`conftest.py` |
| `DOCUMENTATION` | 文档目录、文档后缀或常见文档名 | `docs/advanced.md`、`README.md`、`CHANGELOG.rst` |
| `CONFIGURATION` | 已知配置文件与配置后缀 | `setup.cfg`、`pyproject.toml`、`.github/workflows/ci.yml`、`Dockerfile`、`Makefile` |
| `GENERATED` | 生成代码（迁移、protobuf 绑定等） | `analysis/migrations/0010_initial.py`、`*_pb2.py` |
| `VENDORED` | 第三方 vendored 目录副本 | `third_party/...`、`vendor/bundled/...` |
| `OTHER` | 其余无法归入上述类别的文件 | 无后缀/二进制等 |

判定只依赖仓库内路径（新路径优先；删除条目用旧路径），不依赖网络、Git 历史或仓库外部配置；规则变更必须升级 `file-category-1` 版本号。

### 10.2 分层计数与事实保留

- `ChangeSet` 同时保存：`total_files` / `total_churn`、`production_files` / `production_churn`、`test_files` / `test_churn`、`other_files` / `other_churn`；`FileChange.file_category` 保存逐文件类别。
- **F04 保留全部事实数据，不在 F04 层替研究层做筛选**：测试、文档、配置、生成、vendored 文件全部计入对应桶，不因“非生产”而剔除文件或清零增删行。
- 生产范围（RQ2 等研究口径使用）= `PRODUCTION` 类别；是否满足特定 RQ 样本条件属于研究资格层判定，F04 不降级 A 级关联，只如实记录文件类别与函数变化。
- 非 Python 变更不得冒充零变更：即使跳过 AST，diff 增删行仍逐文件保留（复核 PR #851：仅删 `setup.cfg` 3 行 → `total_files=1`、`total_churn=3`、`production_files=0`、`production_churn=0`，而不是 `changed_files=0 / churn=0`）。

### 10.3 旧侧快照：最大块 CC 与最大函数 CC

逐旧文件保留两组旧版本复杂度（仅在旧侧存在且 AST 可解析时非空，缺失为 `null`，绝不填零）：

- `before_max_block_cc`：**最大块 CC**，radon `cc_visit_ast` 顶层块（顶层函数 / 类块）的最大复杂度；一个类本身作为一个块计入，类内方法不在此列。
- `before_max_function_cc`：**最大函数 CC**，含方法与嵌套函数，来自全文件 `cc_map`；类内方法、闭包均纳入。

两者口径不同：`before_max_block_cc` 回答“旧文件最复杂的块（函数或类）有多复杂”，`before_max_function_cc` 回答“旧文件最复杂的函数（含方法/嵌套）有多复杂”。

### 10.4 RQ2 旧版本快照有效率

- 范围：`PRODUCTION` 文件；`valid = before_max_function_cc 非空`；`validity_rate = valid / 生产文件数`（生产文件数为 0 时为 `null`）。
- 缺失原因分类（`before_snapshot.reasons`，按优先级判定）：

| 原因 | 含义 |
|---|---|
| `ADDED` | 新增文件，无旧侧 |
| `DELETED` | 删除文件（旧侧存在） |
| `READ_ERROR` | 旧侧读取失败（对象缺失/编码异常） |
| `AST_ERROR` | 旧侧 AST 解析失败 |
| `NO_BLOCKS` | 旧侧可解析但无块（无顶层函数/类） |
| `NO_FUNCTIONS` | 旧侧可解析但无函数 |
| `OK` | 旧侧快照有效 |

## 11　F04/1.1 变更记录（相对 F04/1.0）

规则版本由 `F04/1.0` 升至 `F04/1.1`；F03 侧规则快照标注 `F03/1.4`（准入判定改走共享模块 `F03-eligibility-1`，证据资格口径沿用 F03/1.3，未改变等级证据规则）。

1. **共享准入（A1）**：F03 报告/排除清单、`f04_input`、F04 `build_input` 同源于 `core/trace_eligibility.py`。合格边须同时满足：`grade=A`、未撤销、分类明确（仅 `BUG_FIX` / `FEATURE`，`MIXED` / `OTHER` / `UNCLASSIFIED` 排除）、`Landing.scope_status=CONFIRMED`、同一 Issue 多条合格 A 级 PR 全部排除；同一 PR 关联多个 Issue 保留完整映射，按 PR 只计一次变更。
2. **文件分层（A2）**：引入 `file-category-1` 七类规则；`ChangeSet` 补 total / production / test / other 的文件数与 churn；`FileChange` 保存类别；非 Python 变更保留 diff 事实，不冒充零变更。
3. **函数变更判定（A3）**：
   - 只改装饰器（`@a→@b`）：`MODIFIED`，`text_changed=true`，去 docstring 的 AST（含装饰器）对比 `logic_changed=true`；
   - 只改 docstring / 注释 / 格式：`MODIFIED`，`text_changed=true`，`logic_changed=false`；
   - 纯文件重命名且函数原文未动：`UNCHANGED`（`match_method=P2`），不计入 changed_functions；
   - 同文件同名重载 / 歧义：全部 `UNMATCHED`（`AMBIGUOUS_NAME`）；
   - 源文本变化与可执行逻辑变化分列 `text_changed` / `logic_changed`。
4. **度量补齐（A4）**：逐旧文件保留 `old_path`、`before_max_block_cc`、`before_max_function_cc`；`files.csv` 导出上述字段；RQ2 旧侧快照有效率与缺失原因分类单列；`UNMATCHED` 函数在 summary 中单列清单（`pr` / `path` / `qualified_name` / `unmatched_reason`），不只藏在汇总数字里。
5. **兼容与回放**：旧 `F04/1.0` 运行结果只读保留，不被新口径覆盖；旧规则版本冻结结果可回放，准入判定只认边事实，不因 `rule_version` 字段放行或拒绝。
