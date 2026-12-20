# F05 研究数据集与统计分析计划（docs/F05-plan.md）

- 版本：规则 `F05/1.1`；输入契约 `F05-input-2`；摘要契约 `F05-summary-2`；统计方法 `F05-stats-2`
- 日期：2026-12-19（F05.1 方法整改，对照 `docs/F04-F05-review-20261219.md` P0 / REV-01~08）
- 范围：一阶段完成 B1–B4 代码、单元测试与文档；不 commit、不 push、不联网；不连接
  qwerty.sqlite3（仅 pytest 测试库与合成数据夹具）。B5 待 A 线 F04/1.1 新运行生成后另行执行。

> **整改细则（契约字段、资格体系、RQ 单位 / 指标 / 排除规则、推断修订、回归覆盖）见
> [`F05.1-method-revision.md`](F05.1-method-revision.md)**；本文件只保留定位边界、RQ 定义、
> 门禁与验收清单。

## 1. 定位与边界

F05 位于 F03（缺陷关联）与 F04（代码变化分析）之上，把 F04 冻结的 `ChangeAnalysisRun`（SUCCESS）
只读地转换为**可复核的研究数据集与统计摘要**，供论文数据表导出与答辩复核。

| 模块 | 位置 | 职责 | 是否依赖 ORM |
|---|---|---|---|
| 输入冻结与准入 | `core/research_input.py` | 只读加载 F04 SUCCESS 运行，重建 RQ1 三集合事实，输出 `ResearchInput`（F05-input-2） | 仅 `load()` / `coverage_from_trace()` |
| 样本构建与去重 | `core/research_dataset.py` | PR 准入、分组、RQ1/RQ2/RQ3 样本、排除清单、计数 | 否（纯数据） |
| RQ 指标计算 | `core/research_metrics.py` | 注册表 `METRICS` 内按单位取值，缺失保持 `None` | 否 |
| 资格评估 | `core/research_qualification.py` | 四级资格、版本 / 盲审检查、推断门禁 | 否 |
| 描述与推断统计 | `core/research_statistics.py` | 分位数、Mann–Whitney U、Wilcoxon、自助法 / PR 聚类自助、门禁 | 否 |
| 质量评估 | `core/research_quality.py` | 缺失率、样本损失、偏差 flags | 否 |
| 报告与导出 | `core/research_report.py` | `research_ready`（按 RQ 独立）、摘要 JSON、五张 CSV | 仅 `report()` 惰性 import |
| 管理命令 | `analysis/management/commands/research_report.py` | `research_report CHANGE_RUN_ID [--output DIR] [--mode research\|diagnostic]` | 是 |

核心约束：

1. **只读**：F05 不写 `qwerty.sqlite3`，不新增迁移，不联网。
2. **不补零、不填补**：缺失值一律 `None`，导出为 CSV 空串（`"" ≠ 0`）。
3. **不挑指标**：报告只允许输出 `METRICS` 注册表中的指标，防止选择性报告。
4. **样本不足禁止推断**：未过门禁的检验只给描述与原因，`p_value=None`、`effect_size=None`。
5. **三概念分离**：关联可信度（F03 准入）/ 业务分类（标签 / 关键词回退）/ 研究资格（数据集层 + 资格层）
   互不替代；禁止用降低关联等级解决样本筛选。

## 2. RQ 定义与 `research_ready`（按 RQ 独立）

| RQ | 问题 | 统计单位 | 数据来源 | `research_ready` 条件 | 不就绪原因 |
|---|---|---|---|---|---|
| RQ1 | F03 缺陷关联覆盖率：严格标签口径与关键词敏感性分别输出 | Issue | F03 边表 + 采集窗口 | `coverage.coverage_reported` 为真（RESEARCH + population_complete + 分母>0） | `NO_COVERAGE_INPUT` / `DENOMINATOR_INCOMPLETE` |
| RQ2 | Bug Fix / Feature 的变更前复杂度基线（`before_max_cc`、`before_max_block_cc`、`before_loc`、`before_sloc`） | PR / FILE（仅生产） | F04 度量 | 至少 1 个生产 PR 有变更前基线 | `NO_VALID_BASELINE` |
| RQ3 | Bug Fix 与 Feature 的生产范围改动规模差异及修复前后复杂度配对变化（ΔCC / ΔLOC） | PR（独立单位）/ FUNCTION（分层描述、PR 聚类） | F04 度量 | BUG_FIX、FEATURE 两组 PR 样本数均 ≥ 1 | `MISSING_GROUP:<groups>` |

### 2.1 RQ1 三集合（B1）

| 集合 | 口径 | 用途 |
|---|---|---|
| `STRICT_LABEL` | 采集快照标签命中 `BUG_LABELS` / `FEATURE_LABELS`；不含关键词回退 | 主分析样本 |
| `KEYWORD_FALLBACK` | 无标签命中，仅关键词回退判定；独立分母 / 分子 | 敏感性分析，不进主分组 |
| `MANUAL_REVIEW` | 混合信号、否定表述、无信号 | 人工复核清单 |

时间语义：标签是采集快照留存标签，不重建历史窗口标签状态。严格 Bug 子集复算 5/19=26.32%。

### 2.2 RQ2 生产筛选与缺失原因（B3）

- 正式分母仅 `file_category == PRODUCTION`；测试 / 文档 / 配置 / 生成 / 第三方 / 其他单列排除；
- 必须导出 `old_path`、`file_category`、`before_max_block_cc`；
- 缺失原因分别单列：`ADDED_NO_BEFORE`、`DELETED_FILE`、`AST_ERROR`、`READ_ERROR`、
  `NO_BLOCK_CC`、`NO_FUNCTION_CC`；
- PR 排除原因：`TEST_ONLY`、`CONFIG_ONLY`、`DOC_ONLY`、`NO_PRODUCTION_CHANGE`；
  生产 PR 基线缺失不整条排除，相关指标记缺失、null 不填 0（`NO_VALID_BASELINE` 仅作缺失标记）。

### 2.3 RQ3 PR 单位与纯范围排除（B3）

- 生产范围指标：`production_churn`、`production_files`、`production_changed_functions`、
  `before_max_cc`（仅生产函数）；
- 纯测试 / 纯配置 / 纯文档 PR 按资格排除并列出原因，**不得变成 0 值混入**；有生产变更但
  基线缺失的 PR 不被整条排除，基线指标记缺失、null 不填 0；
- 分类准入原因：`CLASSIFICATION_NOT_GROUPED`、`KEYWORD_FALLBACK_SENSITIVITY`、
  `MANUAL_REVIEW_CLASSIFICATION`、`CHANGESET_ERROR`。

## 3. 研究资格四级体系（B2）

| 等级 | 含义 | 必要条件 |
|---|---|---|
| `ENGINEERING_VALID` | 工程校验通过，可只读回放 | 运行 SUCCESS、schema 可识别、规则版本字段齐全、准入规则版本一致 |
| `DESCRIPTIVE_READY` | 可产出描述统计（不得进主统计） | 工程通过 + 规则版本当前 + 盲审未被否决 + 数据集非空 |
| `INFERENCE_READY` | 可做推断检验 | 描述通过 + 盲审 `APPROVED` + 样本量门禁达标 |
| `PRIMARY_ANALYSIS_APPROVED` | 可进论文主统计 | 推断通过 + 盲审样本完整 + `mode=RESEARCH` + 非旧版本回放 |

- 当前版本集合：F03 `F03/1.4`、F04 `F04/1.1`、file-category `file-category-1`；旧版本仅回放；
- 盲审：`PENDING` 封顶描述级；`REJECTED` 封顶工程级；`APPROVED` 方可进推断层；主统计另需
  `audit_sample_count ≥ 1` 且 `audit_correct_count` 已登记；
- `main_statistics_allowed = (tier == PRIMARY_ANALYSIS_APPROVED) and mode == RESEARCH`；
  诊断模式永不进主统计。Run 7 当前 `PENDING`，联调报告应为描述级且 `main_statistics_allowed=false`。

## 4. 推断门禁与统计方法（B4 / `F05-stats-2`）

- **PR 是主要独立统计单位**；函数级结果仅分层描述或按 PR 聚类，不得把同 PR 多函数当独立重复；
  合并 Bug+Feature 的函数级检验仅作探索性结果，附聚类事实（函数记录数、PR 数、单 PR 最大占比）。
- **配对解耦（REV-07）**：`paired_cc` 与 `paired_loc` 分别判定；ΔLOC 配对资格只依赖 LOC 双侧可用，
  不受 CC 完整性绑定。
- **门禁一致（REV-06）**：`inference_ready` 与 `paired_gate` 使用同一非零配对数判定
  （`PRIMARY_MIN_N_PER_GROUP = 5`）；不达标仅报描述，不给 p。
- **组间比较**：Mann–Whitney U（正态近似、并列校正、连续性校正）、rank-biserial r、中位数差自助 CI；
  样本充分时做 PR 级 cluster bootstrap，样本不足标不可估（`INSUFFICIENT_SAMPLE` / `EMPTY_GROUP`）。
- **效应量措辞（REV-05）**：`r=±1.0` 仅表示非零差值全部同向，不代表所有函数复杂度均上升；
  零差值已剔除。
- **粒度计数（REV-08）**：`record_counts` 按单位分别计数并标注独立单位；函数 / 文件 / Issue 记录数
  是粒度计数，不是独立样本。
- 方法：type-7 分位数；MW U 平均秩 + 并列校正；Wilcoxon 符号秩零剔除 + 并列校正；自助法固定
  `resamples=2000, seed=20260101, alpha=0.05`（可复算）。

## 5. 产物（schema `F05-summary-2`）

| 文件 | 内容 |
|---|---|
| `summary.json` | 资格等级、版本 / 盲审检查、RQ1/RQ2/RQ3 结果块、门禁、质量评估、粒度计数 |
| `pr_samples.csv` | PR 单位样本表（生产范围指标 + 分类来源 + 排除原因） |
| `file_metrics.csv` | 文件单位度量（仅生产文件；`old_path`/`file_category`/`before_max_block_cc`） |
| `function_pairs.csv` | 函数配对表（ΔCC / ΔLOC，`paired_cc`/`paired_loc` 分别标注） |
| `rq1_issues.csv` | RQ1 三集合 Issue 事实表（分类、来源、集合、A 级边、复核原因） |
| `group_summary.csv` | 分组描述统计（RQ / 单位 / 指标 / 组） |

导出确定性：稳定排序、不含运行时间戳；缺失写空串（`"" ≠ 0`）；同一输入重复导出字节一致。

## 6. 验收清单（对照审查报告）

- [x] B1：三集合分离；标签 / 关键词 / 混合 / 未分类来源；三概念分离；快照标签时间语义；
  关键词回退不进主分组、单列敏感性并保留事实。
- [x] B2：四级资格与机器可读原因；规则版本 + 盲审综合检查；旧版本仅回放；诊断不进主统计；
  `main_statistics_allowed` 仅 `PRIMARY_ANALYSIS_APPROVED` 且 RESEARCH。
- [x] B3：RQ1 双口径；RQ2 生产筛选、`old_path`/`file_category`/`before_max_block_cc`、
  缺失原因单列；RQ3 纯测试 / 配置 / 文档 PR 排除且非零混入；F05-input-2 契约；沿用共享规则。
- [x] B4：PR 主单位与分层；配对分层；`paired_cc`/`paired_loc` 解耦；门禁一致；PR 聚类自助；
  探索性合并标注；粒度计数；效应量措辞纠正；导出确定性。
- [ ] B5（待通知）：对新 F04/1.1 运行出 `var/f05/run7_f051/`；生成 `docs/F05.1-run7-report.md`；
  验证旧 / 新 run `main_statistics_allowed` 均 false；验证重复导出字节一致。

## 7. 测试（`tests/test_f05_research.py`，35 例）

严格 / 关键词拆分、分类来源解析、三概念分离；四级资格各分支；诊断模式；RQ2 生产筛选与字段导出、
六类缺失原因；RQ3 纯范围 PR 排除；ΔLOC/CC 解耦；门禁一致；PR 主单位与分层；聚类自助确定性 /
不可估；粒度计数；摘要结构；导出字节确定性；空数据集；契约序列化 roundtrip；DB 准入错误码与
命令端到端。统计引擎回归：type-7 分位数、MW 已知值 / 退化 / 小样本、Wilcoxon 已知值 / 零剔除、
自助法确定性、门禁阈值。
