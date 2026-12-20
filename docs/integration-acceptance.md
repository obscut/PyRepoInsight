# F02.2 / F03.5 / F04 双线并行开发 · 联合验收记录

日期：**2026-12-18**　范围：工作线 A（F02.2 证据补采 + F03.5 决策增强）、
工作线 B（F04 修复前后代码分析）　基线：F03/1.1 验收结果（离线 234 passed 的历史基线）
→ 本轮结束基线 **331 passed, 3 deselected（live）**。

> 本轮全部改动**未提交**（工作区留在 `feat/github-collector`，未 add / commit / push），
> 也未改写 `qwerty.sqlite3`（文件时间戳保持 19:16，早于本轮开工时间）。
> 测试全部运行在 pytest 临时测试库上。

---

## 1　工程验收（已通过）

| 检查项 | 结果 |
|---|---|
| 离线自动化测试 | **331 passed, 3 deselected（live）**，0 failed |
| `manage.py check` | System check identified no issues (0 silenced) |
| `makemigrations --check --dry-run` | No changes detected（模型与迁移一致，0008 已覆盖 F04 四张表与 ClosingEvidence） |
| 依赖环境 | 项目内 `.venv`（Python 3.13.15 / Django 5.2.20 / radon 6.0.1 / pytest 9.2.0），与 requirements.txt 锁定一致 |
| F02 冻结数据 | 未改写 CollectionRun / 快照 / 原始响应；补采只写 ClosingEvidence 新表与 `evidence_graphql` 审计页 |
| F03 冻结结果 | IssuePREdge / Landing / TraceRun 在 F04 全流程后逐字段不变（`test_never_modifies_frozen_f03_rows`） |
| 旧表 qwerty | 零写入（模型未引用；测试库隔离；开发库时间戳未变） |

### 1.1 测试增量

| 文件 | 用例数 | 归属 |
|---|---:|---|
| `tests/test_f02_2_evidence.py` | 15 | 工作线 A（F02.2 补采，本轮由红转绿） |
| `tests/test_f03_5_grades.py` | 12 个函数 / 13 条用例（含参数化） | 工作线 A（F03.5 决策，本轮新增） |
| `tests/test_f04_input.py` | 19 | 工作线 B（本轮新增） |
| `tests/test_f04_git.py` | 14 | 工作线 B（本轮新增） |
| `tests/test_f04_ast.py` | 11 | 工作线 B（本轮新增） |
| `tests/test_f04_match.py` | 11 | 工作线 B（本轮新增） |
| `tests/test_f04_metrics.py` | 8 | 工作线 B（本轮新增） |
| `tests/test_f04_integration.py` | 6 | 工作线 B（本轮新增，F03→F04 贯通） |

---

## 2　本轮实际修复的缺陷（有测试锁定）

开工时 `tests/test_f02_2_evidence.py` 有 13 项失败（其余 236 项通过），
逐项定位后确认是**实现缺陷与设计语义冲突**，不是测试写错：

| # | 位置 | 缺陷 | 修复 |
|---|---|---|---|
| 1 | `core/evidence_collect.py` | `ClosingEvidence.repository` 为 NOT NULL，写入时未赋值 → 全部证据行插入失败 | 写入侧统一取 `self.run.repository` |
| 2 | `core/evidence_collect.py` | `_collect_connection` 把 GraphQL 节点 dict 当编号用 → `issue_number={'number':10}` | 取 `node["number"]`，缺编号跳过 |
| 3 | `core/evidence_collect.py` | `_paginate_graphql` 是生成器，`try` 只包住创建、未包住迭代 → Forbidden/GitHubError 直接穿透、未落负向可用性行 | 逐页迭代整体纳入 try；已采页保留为 AVAILABLE，失败另记 ACCESS_DENIED / FAILED |
| 4 | `tests/test_f02_2_evidence.py` | 限流用例断言 `SUCCESS → WAITING_RATE_LIMIT`，与「补采不得改写冻结运行 state」冲突 | 按冻结语义修正用例：state 保持 SUCCESS，重置时间落 `Checkpoint.rate_limit_reset_at` |
| 5 | `core/change_ast.py` | `cc_visit_ast(tree).blocks` 在 radon 6.x 抛 `AttributeError`（返回的是 list） | `walk(list(cc_visit_ast(tree)))` |
| 6 | `core/change_ast.py` | `FunctionInfo.local_name` 丢掉类链，同文件两个类的同名方法被判歧义、qualified_name 丢类名 | `class_chain + scope_chain + [name]` |
| 7 | `core/change_git.py` | 重命名条目的 numstat 计数以 bytes 原样保存 → `int += bytes` 抛 TypeError | 统一转 int / None（`-` → None） |
| 8 | `core/trace_links.py` | 窗口之后的 ClosingEvidence 仍落 TraceEvidence 并参与判定（A-03 要求排除） | 入口按 `event_at >= window_end` 跳过并写入 `gaps.missing_closing_events` |
| 9 | `core/trace_grades.py` | 「最后有效关闭执行者与边 PR 不一致」分支取自边自身证据、恒为假；多来源关闭冲突不降级 | 跨边汇总该 Issue 全部带时间 CLOSER_PR：最后关闭属他 PR → 记「执行者不一致」；多个 PR 关闭 → 记「关闭来源冲突」，最高 B |

修复 8、9 改变了 F03.5 的等级判定语义，`tests/test_f03_5_grades.py` 与
`docs/F03.5-plan.md` 已同步改写（原「设计 vs 实现差异」两条移入「已实现」）。

---

## 3　接口验收（已通过：合成样本贯通）

`tests/test_f04_integration.py` 以合成 Git 仓库（Squash 落地）贯通
`docs/F03-F04-contract-v1.md` 全链路，6 条用例覆盖：

- 文件类型 MODIFIED / ADDED / DELETED / RENAMED / BINARY / NON_PYTHON 全覆盖；
- 函数级 MODIFIED（ΔCC=2）/ UNCHANGED / ADDED / DELETED / RENAMED（P2）；
- 缺失侧 CC/LOC/SLOC 为 `null`，CSV 中留空串，绝不写 0；
- 同一 PR 关联两个 Issue：1 条 ChangeSet，`issue_numbers=[720, 722]`；
- B 级输入 → `rejections` 一条、零 ChangeSet、命令正常结束（零有效样本）；
- 同输入重跑：复用同一 ChangeAnalysisRun，四份产物**字节一致**；
- F03 冻结行与工作区 HEAD 不变（只读 git）。

## 3.1　真实仓库工程联调（已执行，非正式研究样本）

对开发库中已存在的真实冻结结果 **TraceRun 7（encode/httpx，F03/1.0，离线本地 Git
`var/trace_repos/httpx`）** 执行了一次真实数据端到端分析：

```text
python manage.py analyze_changes --trace-run 7 --output var/f04/run7
→ run 1: state=SUCCESS reused=False records=21 rejections=60 failures=0
```

| 指标 | 真实运行结果 |
|---|---:|
| 合格输入（A 级 + CONFIRMED + SHA 齐备） | 21 个 PR / 21 个 Issue |
| 输入拒绝（B/C 级边，逐条列原因） | 60 条 |
| ChangeSet | 21（0 失败） |
| 参与 AST 的 Python 文件 | 40 |
| 二进制文件 / 非 Python 文件（跳过 AST） | 6 / 15 |
| 读取失败 / AST 失败 | 0 / 0 |
| 函数总数 | 1240 |
| 变更函数（MODIFIED/ADDED/DELETED/RENAMED） | 95（44/31/18/2） |
| 未匹配函数（UNMATCHED） | 108 |
| 新增行 / 删除行 / Churn | 427 / 106 / 533 |

重跑同一输入：`reused=True`，四份产物 SHA-256 与首跑**完全一致**（幂等成立）。
抽样核对（PR #758，`httpx/decoders.py`）：`DeflateDecoder.decode` 由 5 行改为 10 行、
CC 2→3，ΔCC=1、ΔLOC=5，与源码实际改动一致。

**口径说明（重要）**：Run 7 的等级来自已被收紧替代的 **F03/1.0**，这 21 条只用于
验证 F04 在真实仓库历史上「能跑通、可复现、数值可解释」，**不得**当作正式研究样本；
正式主统计仍须使用 F03/1.1/1.2 的 A 级链（当前 Run 8 为 0 条）。
本次运行在开发库写入了 1 条 `ChangeAnalysisRun`（trace_run=7）及其 ChangeSet/FileChange/
FunctionChange 行，属 F04 新建表，未触碰任何 F02/F03 行与旧表 qwerty。

---

## 4　真实集成验收（**研究口径未通过**，如实保留）

| 项 | 状态 | 依据 |
|---|---|---|
| 至少一个真实 A 级样本端到端分析（工程口径） | **通过** | Run 7 的 21 条真实 A 级链完成端到端分析，0 失败、0 AST 错误、重跑字节一致（§3.1） |
| 正式研究样本资格（F03/1.1/1.2 口径） | **未通过** | Run 8（F03/1.1）A/B/C = 0/39/42，`f04_input` 为空；Run 7 的 A 级来自旧规则，不能直接进入主统计 |
| 真实样本数量与覆盖（研究验收） | **未通过** | RQ1 严格关联覆盖率仍为 0/58；无 30 条 F03/1.1+ A 级修复样本 |
| 真实 GraphQL 补采联调 | **未执行** | 本轮未调用 GitHub API（不消耗额度、不触碰真实数据） |

必须说明：工程验收与「真实仓库能跑通」已达成，**不等于**研究验收通过。
按 `F03-next-plan.md` 的判定表，F04 可以在 A 级样本（新规则口径）仍为零的情况下
通过独立工程验收，但研究验收必须保持「未通过」，本记录不为其背书。

---

## 5　已知限制与下一批建议

1. **F03.5**：`closer=Commit` 只走「SHA 与落地 SHA 交集」路径，未覆盖「提交消息正文
   引用 Issue」语义（`docs/F03.5-plan.md` §7.3 已登记）。
2. **F04**：仅实现同名局部限定名匹配（P1/P2）；跨文件结构匹配、配对统计检验未实现；
   MI（P1）、Halstead（P2）不参与导出（`docs/F04-metric-definition.md` §5）。
3. **数据**：A 级样本仍依赖工作线 A 的 A4 批次（Run 7 独立补采 → 扩大固定窗口 →
   其他 PyPI 仓库），且仓库与窗口必须在采集前冻结。
4. **环境**：本轮为跑测试新建了项目内 `.venv`（已入 `.gitignore`），
   此前系统 Python 未安装 Django/radon/pytest-django，导致基线测试无法收集。

---

## 6　交付物索引

| 类别 | 文件 |
|---|---|
| F02.2 设计/验证 | `docs/F02.2-evidence-design.md` |
| F03.5 方案 | `docs/F03.5-plan.md` |
| F03→F04 契约 | `docs/F03-F04-contract-v1.md` |
| F04 设计 / 度量口径 | `docs/F04-plan.md`、`docs/F04-metric-definition.md` |
| 代码（A 线） | `core/evidence_collect.py`、`core/trace_links.py`、`core/trace_grades.py`、`analysis/management/commands/collect_evidence.py` |
| 代码（B 线） | `core/change_input.py`、`change_git.py`、`change_diff.py`、`change_ast.py`、`change_match.py`、`change_metrics.py`、`change_report.py`、`analysis/management/commands/analyze_changes.py` |
| 模型/迁移 | `analysis/models.py`（ClosingEvidence + F04 四张表）、`0007_closingevidence.py`、`0008_changeanalysisrun_changeset_filechange_and_more.py` |
| 测试 | `tests/test_f02_2_evidence.py`、`tests/test_f03_5_grades.py`、`tests/test_f04_*.py`（6 个） |
| 真实联调产物 | `var/f04/run7/`（changesets/files/functions.csv + summary.json，`var/` 已 gitignore，可重跑复现） |