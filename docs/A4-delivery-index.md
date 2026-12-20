# A4 阶段交付总览（本对话成果统一索引）

- 汇总日期：2026-12-19
- 项目：`<项目根>`（Django + SQLite，离线分析）
- 覆盖范围：A4.1 四项 P0 修复 → A2.3/A2.4 真实补采 → A4.2/A4.3 证据冻结与三源完整性 → F05 研究数据集设计与实现 → A4.5 Run 7 正式 F03→F04→F05 联调。
- 一句话结论：**Run 7（`encode/httpx` 2020H1）已打通 F02 补采 → F03/1.3（15 条 A 级边）→ F04/1.0（15 ChangeSet）→ F05/1.0（15 PR / 1121 样本）的离线证据链；全量测试 388 passed，check 无问题，无迁移漂移。正式研究结论仍待人工抽检与 A4.4 扩窗/扩仓。**

---

## 1　代码与测试变更

| 文件 | 变更 | 说明 |
|---|---|---|
| `core/trace_grades.py` | 修改 | P0-01：带时间且有效 CLOSER_PR / 匹配落地提交 CLOSER_COMMIT 最高 A；无时间引用、Closing Keywords 最高 B |
| `core/trace_input.py` | 修改 | P0-02：Trace Input Digest 纳入 `Evidence Manifest SHA256`、F03 Rule Version、Git Anchor SHA；保留 F02 回执 |
| `core/evidence_collect.py` | 修改 | P0-03：GraphQL 关联对象提取 `repository.nameWithOwner`，跨仓证据独立记录、禁止借用本仓同号对象；P0-04：补齐关闭事件 `event_node_id` |
| `core/research_input.py` | 新增 → 修正 | F05 输入准入（`F05/1.0`，`F05-input-1`）；A4.5 联调修正：PR 分类只聚 F03 **A 级未撤销边** |
| `core/research_dataset.py` | 新增 | PR / Issue / File / Function 四单位、BUG_FIX / FEATURE 分组、同 PR 多 Issue 去重、多 PR 的 Issue 全排除、排除原因码 |
| `core/research_metrics.py` | 新增 | 指标注册表（churn、changed_files、changed_functions、before_max_cc、before_loc、before_sloc、delta_cc、delta_loc），缺失保持 None |
| `core/research_statistics.py` | 新增 | `F05-stats-1`：type-7 分位数、Mann–Whitney U（并列/连续性校正）、rank-biserial r、Wilcoxon 符号秩、bootstrap 中位差；`PRIMARY_MIN_N_PER_GROUP=5` 门禁 |
| `core/research_quality.py` | 新增 | 缺失率阈值 0.20 及 9 类质量标记 |
| `core/research_report.py` | 新增 | `F05-summary-1`；`research_ready` 按 RQ 独立；导出 5 个确定性文件 |
| `analysis/management/commands/research_report.py` | 新增 | `research_report CHANGE_RUN_ID [--output DIR] [--mode research\|diagnostic]` |
| `tests/test_f05_research.py` | 新增 | 31 项（含 `test_load_classification_ignores_non_a_edges` 回归） |
| `tests/`（F02.2/F03/F04 专项） | 修改/新增 | A4.1 P0 修复对应回归（专项 28 passed 记录见 `docs/A4.1-fix-notes.md`） |

---

## 2　文档

| 文档 | 内容 |
|---|---|
| `docs/A4.1-fix-notes.md` | A4.1 四项 P0 修复说明与证据等级上限规则 |
| `docs/F05-plan.md` | F05 设计：输入契约、四单位、分组、指标、统计方法、质量标记、限制；已同步 A4.5 分类修正 |
| `docs/A4.3-run7-evidence-report.md` | A2.3/A2.4 真实补采（433 GraphQL 目标、ClosingEvidence 443 行）与 A4.2/A4.3 三源完整性报告 |
| `docs/A4.5-run7-integration-report.md` | A4.5 F03→F04→F05 联调报告：F04 结果、F05 缺陷与修复、RQ1/RQ2/RQ3 实测数值、校验与限制 |
| `docs/A4-delivery-index.md` | 本文件，统一交付索引 |
| `README.md` | 增补 `evidence_manifest`、F05 `research_report` 命令与 A4.3 / A4.5 文档链接 |

---

## 3　数据与验证产物

### 3.1 A4 预验证（历史诊断，保留为对照）

- `var/a4-pilot/replay.py`、`var/a4-pilot/trace/`、`var/a4-pilot/f04/`：8 组 GraphQL 历史响应内存回放的诊断结果（A 0→5；**预选样本，不得用于覆盖率或论文主统计**）。

### 3.2 真实补采与 F03/1.3 冻结（A2.3/A2.4 + A4.2/A4.3）

| 文件 | 说明 |
|---|---|
| `var/trace/a43/evidence_7.json` | 补采证据清单，SHA256 `c0787e9d220a43362115a17620e30d6303f7c1e5a25ae73a6f8354fd48ba5c6a` |
| `var/trace/a43/receipt_7.json` | F02 回执副本，SHA256 `294be8a649e87d848a9f09bd8acd4ab143c342f51c59ae42068130e1cd6a1af7`（旧 `var/trace/receipt_7.json` 与 `var/trace/run7-accepted/` 未覆盖） |
| `var/trace/a43/trace/summary.json` 等 | TraceRun 9（F03/1.3，SUCCESS，RESEARCH）：edges 81，A 15 / B 24 / C 42；landings 183 / CONFIRMED 134；f04_input 15；RQ1 numerator 10 / denominator 58 |
| `var/trace/a43/evidence_completeness.py`、`completeness.json` | 三源完整性只读诊断脚本与结果（schema `A4.3-evidence-completeness-1`；三源 completeness 均 1.0；跨仓 4 条 httpx Issue 被 `encode/httpcore` PR 关闭） |
| `var/trace/a43/collect_evidence.log` | 补采输出记录（`run 7: prs=135 issues=149 evidence=146`） |

### 3.3 A4.5 联调（ChangeAnalysisRun 2 + F05 报告）

| 文件 | 说明 |
|---|---|
| `var/a45/f04/summary.json`、`changesets.csv`、`files.csv`、`functions.csv` | ChangeAnalysisRun 2（SUCCESS）：15 ChangeSet、33 文件、churn 481、1051 函数、81 变更函数、0 失败、66 拒绝 |
| `var/a45/f05/summary.json` | F05 报告（schema `F05-summary-1`，input_digest `809bf435…`）：15 PR（10/5）、15 Issue、40 File、1051 Function，1121 样本，0 排除；RQ1/RQ2/RQ3 均 ready；RQ3_PR / RQ3_PAIRED 可估 |
| `var/a45/f05/pr_samples.csv`、`file_metrics.csv`、`function_pairs.csv`、`group_summary.csv` | F05 导出表（CSV 缺失为空串，布尔为 yes/no） |

### 3.4 数据库状态与备份

| 项 | 值 |
|---|---|
| 开发库 | `qwerty.sqlite3`，已应用 `analysis.0009_a41_evidence_identity` |
| 补采前备份 | `var/backup/qwerty-before-a42-20261218-212503.sqlite3` |
| 运行记录 | CollectionRun 7（`encode/httpx`，135 merged PR / 149 closed issues）；TraceRun 7（F03/1.0）、8（F03/1.1）、**9（F03/1.3，本次）**；ChangeAnalysisRun 1（TraceRun 7）、**2（TraceRun 9，本次）** |
| Git | 未新增提交（保持基线 `dfb93fe`；用户未要求提交） |

---

## 4　复现命令

```powershell
$p = ".\.venv\Scripts\python.exe"
# 证据清单与三源完整性
& $p manage.py evidence_manifest 7 var\trace\a43\evidence_7.json --verify
& $p manage.py trace --collection 7 --manifest var\trace\a43\receipt_7.json --git var\trace_repos\httpx --mode research --output var\trace\a43\trace
# F04 代码变化分析
& $p manage.py analyze_changes --trace-run 9 --git var\trace_repos\httpx --output var\a45\f04
# F05 研究数据集与统计
& $p manage.py research_report 2 --output var\a45\f05
```

---

## 5　验证状态

| 检查 | 结果 |
|---|---|
| `manage.py check` | `System check identified no issues (0 silenced).` |
| `manage.py makemigrations --check --dry-run` | `No changes detected` |
| 全量离线 `pytest -q` | **388 passed, 3 deselected**（179.38s，2026-12-19 重跑） |
| F05 专项 | 31 passed |
| 证据清单 / 回执 `--verify` | 均一致 |
| 补采幂等实测 | 对 PR #721、Issue #720 重采后行数 443、最大主键 443、审计页 433、摘要不变 |
| 历史运行保护 | TraceRun 7/8、ChangeAnalysisRun 1 未改动；旧回执与 `run7-accepted` 未覆盖 |

---

## 6　未完成项（需要后续决策）

1. **F03 人工独立抽检**：TraceRun 9 `audit.sample_count=0`，RQ1 17.24% 仍为暂定；建议先复核 #720→#721（Bug）、#768→#963（Feature）、#777→#1032（多事件）。
2. **A4.4 扩窗/扩仓口径**：待确定时间窗口与仓库范围；建议保留原始窗口为对照组。
3. **F05 统计增强**：Holm 多重比较校正、Spearman 相关未实现（`docs/F05-plan.md §6`）。
4. **论文主统计**：当前仅单仓库、小样本联调结果，不可直接作为正式结论。