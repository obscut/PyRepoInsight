# F04 设计 · 修复前后代码分析

状态：**设计对齐现有实现**（`core/change_input.py`、`core/change_git.py`、`core/change_diff.py`、`core/change_ast.py`、`core/change_match.py`、`core/change_metrics.py`、`core/change_report.py`、`core/file_category.py`、`core/trace_eligibility.py`；`analysis/models.py`；迁移 `0008` / `0010`）。F04 只读消费 F03 冻结结果，全程离线，只读本地 Git，禁止回写 F02/F03 表与旧表 `qwerty`。规则版本 `RULE_VERSION = "F04/1.1"`（口径见 `F04-metric-definition.md` §10/§11）。

## 1　目标与职责边界

F04 对 F03 判定为可信修复链路的 PR，界定修复前后的净变更范围，在文件级与函数级计算 P0 度量（LOC / SLOC / CC / Added Lines / Deleted Lines / Churn / Changed Files / Changed Functions），落库并导出可复核、可追溯的度量结果。

| 职责 | 归属 | 说明 |
|---|---|---|
| 采集 GitHub 事件与快照 | F02 | F04 不发起任何网络请求 |
| Issue–PR 关联、落地验证、A/B/C 分级 | F03 | F04 只接收 `grade=A`、未撤销、`Landing.scope_status=CONFIRMED` 的记录 |
| 修复前后文件恢复、Git 差异 | F04 | 本地 Git 只读（`rev-parse` / `cat-file` / `diff-tree`），不 checkout / reset / write |
| AST 解析、复杂度、函数匹配、度量落库与导出 | F04 | 标准库 `ast` + radon 6.0.1；口径见 [F04-metric-definition.md](F04-metric-definition.md) |
| 研究统计检验、跨样本聚合 | 后续阶段 | 不在 F04 范围内 |

边界原则：

- **离线**：不联网、只读 F02/F03 表；本地 Git 对象由 F03 阶段的 `fetchrepo` 准备。
- **只读**：Git 侧不产生工作区改动；数据库侧不触碰 F02/F03 表与 `qwerty` 旧表。
- **保守确定性**：函数匹配只做同名局部限定名匹配（P1/P2），不做结构匹配、模糊匹配或 ML 推断；歧义一律 `UNMATCHED`，不推断增删。
- **失败不计零**：读取失败、AST 解析失败不产出度量行，不以零复杂度 / 零行数顶替；缺失侧保留 null 语义。

## 2　模块与数据流

### 2.1 数据流

```mermaid
flowchart TD
    A["F03 冻结输入<br/>TraceRun(SUCCESS/RESEARCH) · IssuePREdge(A/未撤销) · Landing(CONFIRMED)"] --> B["输入校验与准入<br/>change_input.build_input"]
    B --> C["输入指纹<br/>input_digest(SHA-256)"]
    C --> D["打开/复用运行<br/>open_change_run"]
    D --> E["Git 快照与文件差异<br/>change_git.diff_tree → change_diff.build_file_change"]
    E --> F["AST 收集与复杂度<br/>change_ast.collect_functions / cc_map"]
    F --> G["函数匹配<br/>change_match.match_functions"]
    G --> H["度量计算与落库<br/>change_metrics.analyze_changeset"]
    H --> I["导出与审计<br/>change_report.export（changesets/files/functions.csv + summary.json）"]
```

阶段与实现位置对应：

| 阶段 | 模块 | 主要产物 |
|---|---|---|
| 输入适配 | `core/change_input.py` | `InputRecord` / `InputResult`；准入拒绝原因；输入指纹；运行复用 |
| Git 快照 | `core/change_git.py` | `FileDiffEntry` 列表（状态、新旧路径、增删行、二进制标记） |
| 文件差异组装 | `core/change_diff.py` | `FileChange`（双侧 LOC/SLOC、分析状态、失败原因） |
| AST 与复杂度 | `core/change_ast.py` | `FunctionInfo` 列表；`{(函数名, 起始行): CC}` 表 |
| 函数匹配 | `core/change_match.py` | `MatchOutcome`（双侧函数、匹配方式、变更类型） |
| 度量落库 | `core/change_metrics.py` | `ChangeSet` / `FileChange` / `FunctionChange`；PR 级统计 |
| 导出审计 | `core/change_report.py` | 三张 CSV 与 `summary.json`（schema `F04-summary-2`） |
| 命令入口 | `analysis/management/commands/analyze_changes.py` | `analyze_changes --trace-run ID [--git PATH] [--output DIR]` |

### 2.2 输入准入规则

`build_input(trace_run, git_path="")` 逐条校验，失败记入 `InputResult.rejections`（`{pr, issue, reason}`），不中断整批；空输入正常结束并报告零有效样本（`records=[]` 不是错误）。

整次运行不可用（抛 `ChangeInputError`，携带机器可读原因码）的条件：

- `TraceRun.state != "SUCCESS"`：原因码 `TRACE_RUN_NOT_SUCCESS`；
- `TraceRun.mode != "RESEARCH"`：原因码 `TRACE_RUN_NOT_RESEARCH`；
- `git_anchor` 缺失 / Git 目录不存在 / 锚点 SHA 无法 `rev-parse`：原因码 `GIT_ANCHOR_MISSING` / `GIT_ANCHOR_DIR_MISSING` / `GIT_ANCHOR_SHA_INVALID`；`--git` 可覆盖锚点中的 PATH，SHA 仍须可核实。

逐条记录准入条件（任一不满足即拒绝并记录原因；F04/1.1 起统一由
`core/trace_eligibility.py` 的 `evaluate()` 判定，F03 报告排除清单与 F04 输入同源）：

1. 链路等级 `IssuePREdge.grade == "A"`；
2. 链路未撤销（`revoked == False`）；
3. 分类明确：`classification ∈ {BUG_FIX, FEATURE}`（`MIXED` / `OTHER` /
   `UNCLASSIFIED` 排除）；
4. 存在 `Landing.scope_status == "CONFIRMED"`（`ROLLBACK` 净变更范围为空，同样排除）；
5. 同一 Issue 存在多条合格 A 级 PR → 该 Issue 全部合格边排除（PR 不唯一）；
6. `Landing.base_sha` / `head_sha` 齐全，`landed_commits` 非空；
7. 首个落地提交的第一父可由 `rev-list --parents` 取得；
8. 基线 SHA 与落地 SHA 在本地 Git 均可核实（`git_exists`）。

边界 SHA 口径：

- `before_sha` = 落地提交首个的第一父（变更前基线）；
- `after_sha` = 末个落地提交；
- 同一 PR 关联的多个 Issue 只计一次变更，`issue_numbers` 去重保序（排序后落库）；`merge_strategy`、`verification_method` 随记录保留。

### 2.3 运行复用与幂等

- `open_change_run(trace_run, digest)` 以 `(trace_run, rule_version, input_digest)` 为唯一键：
  - 已有 `SUCCESS` 运行 → 只读复用（`reused=True`），不重建，导出字节与首跑一致；
  - 残留 `RUNNING` / `FAILED` 运行 → 先清空本运行全部产物（`changesets` 级联删除），刷新工具版本与起止时间后重建；
  - 工具链版本由 `freeze_tool_versions()` 冻结（`python` / `radon`），口径变更即视为新算法版本。
- `finish_change_run(run, success, error)` 收尾：`SUCCESS` / `FAILED`，记录错误与完成时间。
- 单 PR 未预期异常不中断整批：记入命令层 `failures`（`{pr, reason}`），最终运行状态由是否存在失败决定。

## 3　目录结构

F04 涉及的源码与文档（其余目录与既有文件不在本次改动范围）：

```
PyRepoInsight/
├── core/
│   ├── change_input.py        # F04.1 输入准入、指纹、运行复用
│   ├── change_git.py          # F04.2 本地 Git 只读访问与 diff-tree 解析
│   ├── change_diff.py         # F04.2 文件差异组装、分类、双侧 LOC/SLOC
│   ├── change_ast.py           # F04.3 AST 收集、radon CC 表、模块名推导
│   ├── change_match.py         # F04.3 保守确定性函数匹配（P1/P2）
│   ├── change_metrics.py       # F04.3 函数级度量计算与三张表落库
│   └── change_report.py       # F04.4 CSV/JSON 导出与 summary 汇总
├── analysis/
│   ├── models.py               # ChangeAnalysisRun / ChangeSet / FileChange / FunctionChange
│   ├── migrations/
│   │   └── 0008_changeanalysisrun_changeset_filechange_and_more.py
│   └── management/commands/
│       └── analyze_changes.py  # F04 命令入口
├── docs/
│   ├── F04-plan.md             # 本文件
│   └── F04-metric-definition.md# 度量口径定义
└── tests/                      # F04 回归用例按批次补充
```

## 4　数据模型与关系

### 4.1 实体关系

```mermaid
erDiagram
    TraceRun ||--o{ ChangeAnalysisRun : "PROTECT"
    ChangeAnalysisRun ||--o{ ChangeSet : "CASCADE"
    ChangeSet ||--o{ FileChange : "CASCADE"
    FileChange ||--o{ FunctionChange : "CASCADE"
```

- `TraceRun` → `ChangeAnalysisRun`：外键 `on_delete=PROTECT`；一个 F03 运行可对应多个 F04 运行（按规则版本与输入指纹区分）。
- `ChangeAnalysisRun` → `ChangeSet`：`CASCADE`；一个运行含若干 PR 的净变更范围。
- `ChangeSet` → `FileChange`：`CASCADE`；文件级变更与双侧度量。
- `FileChange` → `FunctionChange`：`CASCADE`；函数级匹配结果与双侧度量。

### 4.2 表字段清单

**ChangeAnalysisRun（一次修复前后代码分析任务）**

| 字段 | 类型 | 约束 / 取值 | 说明 |
|---|---|---|---|
| id | BigAutoField | PK | 自增主键 |
| trace_run | FK → TraceRun | `on_delete=PROTECT` | 来源 F03 运行 |
| rule_version | CharField(32) | — | 规则版本，固定 `F04/1.1` |
| tool_versions | JSONField | 默认 `{}` | 冻结工具链版本（python / radon） |
| input_digest | CharField(64) | — | 合格输入规范化 JSON 的 SHA-256 |
| state | CharField(16) | `PENDING` / `RUNNING` / `SUCCESS` / `FAILED` | 运行状态；CheckConstraint 校验 |
| error | TextField | 可空 | 失败原因 |
| started_at / finished_at | DateTimeField | null/blank | 起止时间 |

约束：`UniqueConstraint(trace_run, rule_version, input_digest)`（`uniq_change_analysis_run_input`）；`CheckConstraint(state ∈ …)`（`change_analysis_run_valid_state`）。

**ChangeSet（一个 PR 的修复前后净变更范围）**

| 字段 | 类型 | 约束 / 取值 | 说明 |
|---|---|---|---|
| id | BigAutoField | PK | 自增主键 |
| run | FK → ChangeAnalysisRun | `CASCADE` | 所属分析运行 |
| pr_number | PositiveIntegerField | — | PR 编号 |
| base_sha | CharField(40) | — | 实际差异边界：首个落地提交的第一父 |
| head_sha | CharField(40) | — | 末个落地提交 |
| landed_commits | JSONField | 默认 `[]` | 落地提交列表（F03 Landing 只读拷贝） |
| issue_numbers | JSONField | 默认 `[]` | 关联全部 Issue 编号（多 Issue 只计一次变更） |
| merge_strategy | CharField(16) | `MERGE` / `SQUASH` / `REBASE` / `UNKNOWN` | 合并策略；CheckConstraint 校验 |
| changed_files | PositiveIntegerField | 默认 0 | 参与 AST 分析的文件数（见度量定义） |
| added_lines | PositiveIntegerField | 默认 0 | 差异新增行数（numstat 口径） |
| deleted_lines | PositiveIntegerField | 默认 0 | 差异删除行数 |
| churn | PositiveIntegerField | 默认 0 | `added_lines + deleted_lines` |
| changed_functions | PositiveIntegerField | 默认 0 | 仅计 `MODIFIED/ADDED/DELETED/RENAMED` |
| added_functions | PositiveIntegerField | 默认 0 | 新增函数数 |
| deleted_functions | PositiveIntegerField | 默认 0 | 删除函数数 |
| matched_functions | PositiveIntegerField | 默认 0 | `MODIFIED/RENAMED/UNCHANGED` 配对函数数 |
| error_reason | TextField | 可空 | 本 PR 差异失败原因 |

约束：`UniqueConstraint(run, pr_number)`（`uniq_changeset_pr`）；`CheckConstraint(merge_strategy ∈ …)`（`changeset_valid_strategy`）。

**FileChange（单文件变更）**

| 字段 | 类型 | 约束 / 取值 | 说明 |
|---|---|---|---|
| id | BigAutoField | PK | 自增主键 |
| changeset | FK → ChangeSet | `CASCADE` | 所属变更集 |
| path | TextField | — | 新路径（非重命名即唯一路径） |
| old_path | TextField | 可空 | 重命名时保留旧路径；其余为空 |
| change_type | CharField(16) | `MODIFIED` / `ADDED` / `DELETED` / `RENAMED` / `BINARY` / `NON_PYTHON` | 文件变更类型；CheckConstraint 校验 |
| before_sha | CharField(40) | 可空 | ADDED 侧为空 |
| after_sha | CharField(40) | 可空 | DELETED 侧为空 |
| added_lines / deleted_lines | PositiveIntegerField | 默认 0 | numstat 增删行；二进制计 0 |
| before_loc / after_loc | PositiveIntegerField | null/blank | 双侧 LOC；缺失侧 null |
| before_sloc / after_sloc | PositiveIntegerField | null/blank | 双侧 SLOC；缺失侧 null |
| analysis_status | CharField(24) | `OK` / `SKIPPED_BINARY` / `SKIPPED_NON_PYTHON` / `READ_ERROR` / `AST_ERROR` | 分析状态；CheckConstraint 校验 |
| failure_reason | TextField | 可空 | 跳过 / 失败原因 |

约束：`UniqueConstraint(changeset, path, old_path)`（`uniq_file_change`）；`CheckConstraint(change_type ∈ …)`（`file_change_valid_type`）；`CheckConstraint(analysis_status ∈ …)`（`file_change_valid_analysis_status`）。

**FunctionChange（函数级变更）**

| 字段 | 类型 | 约束 / 取值 | 说明 |
|---|---|---|---|
| id | BigAutoField | PK | 自增主键 |
| file | FK → FileChange | `CASCADE` | 所属文件 |
| qualified_name | TextField | — | 限定名：模块.类.方法（嵌套以点连接）；匹配比较不含模块前缀 |
| class_name | CharField(255) | 可空 | 所属类限定链；模块级函数为空 |
| decorators | JSONField | 默认 `[]` | 装饰器列表（`ast.unparse` 结果） |
| start_line_before / end_line_before | PositiveIntegerField | null/blank | before 侧起止行（含 def 行、不含装饰器行） |
| start_line_after / end_line_after | PositiveIntegerField | null/blank | after 侧起止行；缺失侧 null |
| is_async | BooleanField | 默认 `False` | 以后侧为准；新增/删除函数取唯一一侧 |
| change_type | CharField(16) | `MODIFIED` / `ADDED` / `DELETED` / `RENAMED` / `UNCHANGED` / `UNMATCHED` | 函数变更类型；CheckConstraint 校验 |
| match_method | CharField(16) | `P1` / `P2` / `UNMATCHED` | 匹配方式；CheckConstraint 校验 |
| before_cc / after_cc | PositiveIntegerField | null/blank | 双侧圈复杂度；缺失侧 null |
| before_loc / after_loc | PositiveIntegerField | null/blank | 双侧函数 LOC；缺失侧 null |
| before_sloc / after_sloc | PositiveIntegerField | null/blank | 双侧函数 SLOC；缺失侧 null |

约束：`UniqueConstraint(file, qualified_name, change_type, start_line_before, start_line_after)`（`uniq_function_change`）；`CheckConstraint(change_type ∈ …)`（`function_change_valid_type`）；`CheckConstraint(match_method ∈ …)`（`function_change_valid_match_method`）。

### 4.3 文件分类与匹配规则

**文件分类（`change_diff.classify_change_type`，优先级 BINARY → NON_PYTHON → 状态映射）**：

| Git 状态 | 映射 change_type | 说明 |
|---|---|---|
| A（新增） | `ADDED` | 仅分析 after 侧；before 侧 LOC/SLOC 为 null |
| D（删除） | `DELETED` | 仅分析 before 侧；after 侧 LOC/SLOC 为 null |
| R（重命名） | `RENAMED` | 保留新旧路径，双侧分析，P2 匹配 |
| M（修改） | `MODIFIED` | 双侧分析 |
| T（类型变更） | `MODIFIED` | 按修改处理 |
| C（复制） | `ADDED` | 按新增处理 |
| numstat 为 `-` / 含 NUL / UTF-8 解码失败 | `BINARY` | 记录跳过，不产出 LOC/SLOC/函数 |
| 非 `.py` / `.pyi` 后缀 | `NON_PYTHON` | 保留 diff 增删统计，跳过 AST |

**函数匹配（`change_match.match_functions`）**：

- **P1**：同一文件（`path` 相同）上局部限定名唯一匹配（两侧各至多一个）；
- **P2**：git 已识别重命名文件（`change_type=RENAMED`）上局部限定名匹配；
- 局部限定名 = 类链 + 外层函数链 + 自身名，**不含模块前缀**（文件重命名会改变模块名，模块不进匹配键）；
- 任一侧同名函数多于一个 → 该名全部 `UNMATCHED`（歧义不推断增删）；
- 配对后原文（def 行至函数体末行，含缩进）完全一致 → `UNCHANGED`（P1）/ `RENAMED`（P2）；原文变化 → `MODIFIED`；仅 before 侧存在且唯一 → `DELETED`；仅 after 侧存在且唯一 → `ADDED`；
- 输出按 `(局部限定名, 起始行)` 稳定排序。

## 5　交付批次 B1–B5

| 批次 | 工程范围 | 退出条件 |
|---|---|---|
| B1 | 输入准入与运行复用；四张 F04 表与迁移 0008；工具版本冻结；输入指纹 | 可对固定输入重复运行；同输入同规则复用 `SUCCESS` 只读；残留运行清空重建；准入拒绝逐条可追溯；库表与 F02/F03 表零写入 |
| B2 | 本地 Git 只读快照；`diff-tree -M` 名称状态与 numstat 解析；文件分类（BINARY/NON_PYTHON/RENAMED/MODIFIED/ADDED/DELETED）；双侧内容读取与 LOC/SLOC | 重命名路径以树成员关系核实；二进制与非 Python 跳过 AST；读取失败记 `READ_ERROR` 与原因；缺失侧不填零 |
| B3 | AST 收集（顶层函数/类方法/异步/嵌套/装饰器/起止行/限定链）；radon CC 表与兜底；函数匹配 P1/P2；函数级度量落库 | 语法错误/版本不兼容记 `AST_ERROR`，不产出函数行、不计零复杂度；歧义全部 `UNMATCHED`；新增/删除函数缺失侧 null；`changed_functions` 只计四类 |
| B4 | 导出与审计：`changesets.csv` / `files.csv` / `functions.csv` / `summary.json`（schema `F04-summary-2`）；`analyze_changes` 命令；临时目录 staging、summary 最后发布 | 同一输入重复导出字节一致；不含令牌与源码正文；跳过原因逐文件导出；单 PR 失败记入 `failures` 不中断整批；可追溯字段齐全 |
| B5 | 离线回归用例、真实样本复核、口径与文档核对 | 全量 Mock 通过；`manage.py check` 0 issues；`makemigrations --check` 无漂移；抽样复核 Bug 与 Feature 各一条；未实现能力在文档中标注清楚 |

## 6　验收标准清单

> 验收结论（2026-12-18）：**全部通过**。离线全量 331 passed / 3 deselected（live），
> `manage.py check` 0 issues，`makemigrations --check` 无漂移；真实仓库 Run 7 端到端
> 21 个 PR、0 失败、重跑字节一致（见 [integration-acceptance.md](integration-acceptance.md) §3.1）。
> 正式研究样本资格仍待 F03/1.1+ A 级样本，本清单不代表研究验收通过。

**输入与准入**

- [x] 仅 `TraceRun.state=SUCCESS` 且 `mode=RESEARCH` 的 F03 结果可进入 F04；其他状态抛 `ChangeInputError` 并带原因码。
- [x] 仅 `grade=A`、未撤销、`Landing.scope_status=CONFIRMED` 的链路作为有效样本；`ROLLBACK` 净范围为空者排除。
- [x] 逐条拒绝记录原因（`{pr, issue, reason}`）；空输入正常结束，报告零有效样本，不报错。
- [x] `before_sha` = 首个落地提交的第一父，`after_sha` = 末个落地提交；双侧 SHA 在本地 Git 均可核实。
- [x] 同一 PR 多 Issue 只计一次变更，`issue_numbers` 去重保序。

**Git 与文件差异**

- [x] Git 访问全程只读（`rev-parse` / `cat-file` / `diff-tree`），无 checkout / reset / 写操作；全程离线不联网。
- [x] 重命名两侧路径以树成员关系核实（旧路径存在于 before 树、新路径存在于 after 树），不依赖 git 版本在 `-z` 下的输出顺序。
- [x] 文件六类分类正确：`BINARY` / `NON_PYTHON` / `RENAMED` / `MODIFIED` / `ADDED` / `DELETED`；`T` 按 `MODIFIED`、`C` 按 `ADDED` 处理。
- [x] 二进制文件（numstat `-`、含 NUL、UTF-8 解码失败）记 `SKIPPED_BINARY`；非 `.py`/`.pyi` 记 `SKIPPED_NON_PYTHON`；二者保留 diff 增删统计但不产出 LOC/SLOC/函数。

**AST、匹配与度量**

- [x] AST 收集覆盖顶层函数、类方法、异步函数、嵌套函数、装饰器、起止行与限定链；匹配键不含模块前缀。
- [x] CC 采用 radon `ComplexityVisitor` / `cc_visit_ast` 全文件口径，按 `(函数名, 起始行)` 映射；兜底 `ComplexityVisitor.from_ast`。
- [x] 匹配方式仅 `P1` / `P2` / `UNMATCHED`；任一侧同名多于一个时全部 `UNMATCHED`，不推断增删。
- [x] 读取失败记 `READ_ERROR`；AST 解析失败（语法错误/版本不兼容）记 `AST_ERROR`，不产出函数行、不计零复杂度。
- [x] 新增/删除/未匹配函数的缺失侧 CC/LOC/SLOC 为 null，绝不填零；缺失侧不参与配对差值与配对统计。
- [x] `changed_functions` 只计 `MODIFIED/ADDED/DELETED/RENAMED`；`UNCHANGED/UNMATCHED` 不计入；`churn = added_lines + deleted_lines`。

**落库、导出与幂等**

- [x] 四张表（`ChangeAnalysisRun` / `ChangeSet` / `FileChange` / `FunctionChange`）与迁移 0008 字段、唯一约束、CheckConstraint 一致。
- [x] 同一 `(trace_run, rule_version, input_digest)` 复用运行；`SUCCESS` 只读不重建；残留 `RUNNING/FAILED` 先清空产物再重建。
- [x] 导出产物：`changesets.csv`、`files.csv`、`functions.csv`、`summary.json`（schema `F04-summary-2`）；稳定排序、不含易变时间戳，同一输入重复导出字节一致。
- [x] 导出不含令牌、不含源码正文，只输出路径、名字与度量；跳过原因逐文件导出。
- [x] 每个数值可回溯到对应 SHA（`base_sha` / `head_sha` / `landed_commits`）与冻结工具版本；summary 记录 `trace_run`、`collection_run`、`repository`、`rule_version`、`f03_rule_version`、`tool_versions`、`input_digest`、`git_anchor_sha`、`state`。
- [x] F02/F03 表与 `qwerty` 旧表零写入；单 PR 异常记入 `failures`，不中断整批。

## 7　边界约束（不做什么）

- **不引入新框架**：沿用 Django 5.2.20 + 标准库 + radon 6.0.1，不新增 Web 框架、ORM 或分析框架。
- **不拆分 Django 应用**：F04 模型继续落在既有 `analysis` 应用内，不新建独立 app。
- **不新增数据库系统**：沿用项目既有数据库，不引入新的存储引擎或外部数据仓库。
- **不做结构/模糊/ML 匹配**：首版仅同名局部限定名匹配；跨文件重构、签名变更等场景留待后续批次。
- **不输出源码与凭据**：导出仅含路径、限定名、装饰器与度量；不输出令牌、请求头或源码正文。
- **不回写上游表**：F04 只读 F02/F03 冻结结果，分析结论不写回 `TraceRun`、`IssuePREdge`、`Landing` 等上游表。
