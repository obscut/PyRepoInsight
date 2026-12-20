# F04.1 / F05.1 联合验收报告（Run 7 / encode/httpx，2026-12-19）

**F05.1.1 复核修订记录（2026-12-19）**　复核方提出的 REV-09、REV-10 已修复并复验；正式主统计仍关闭。

- **REV-10（RQ2 行数有效性）**　已解除 LOC/SLOC 与块 CC 基线资格的绑定，各度量独立判有效。主样本 10 个生产文件的旧文件名数均有效：#814 `httpx/__init__.py` 旧 LOC/SLOC 86/85，#1032 `httpx/_types.py` 75/60。修订后：块 CC 8/10 = 80.00%，LOC 10/10 = 100.00%，SLOC 10/10 = 100.00%。
- **REV-09（RQ3 函数配对混入测试）**　FUNCTION 单位已限定为 PRODUCTION 文件函数（排除 125 个测试函数），配对表与门禁只计生产函数。修订后：配对函数 11→9（Bug 8→6，Feature 3→3）；ΔCC 非零 7→6（Bug 3 / Feature 3）；ΔLOC 非零 10→8（Bug 5 / Feature 3）；单 PR 最大占比 27.27%→22.22%（2/9，PR 758）。
- 修订产物为 `var/f05/run7_f0511/`（`F05/1.2` / `F05-summary-3` / `F05-stats-3`）；上一版 `var/f05/run7_f051/` 保留未覆盖。全量测试 439 passed，`DESCRIPTIVE_READY`、`main_statistics_allowed=false` 不变。


> 对象：审查报告 [`F04-F05-review-20261219.md`](F04-F05-review-20261219.md) 所列工作线 A（F04.1 代码度量整改 A1–A5）与工作线 B（F05.1 研究方法整改 B1–B5）。
> 结论只基于本次实际运行输出与库表记录；所有数字可由文末命令复现。

**最终判定：**

| 验收维度 | 结果 |
|---|---|
| F04.1 代码度量整改（A1–A5） | ✅ 验收通过 |
| F05.1 研究方法整改（B1–B5） | ✅ 验收通过；F05.1.1（REV-09 / REV-10）复验通过 |
| 联合验收清单（10 项） | ✅ **10 / 10 满足**（第 5、8 项随 F05.1.1 修订复验通过；第 3 项“全量复核 15 条 A 级关联”已完成事实复核，**独立人工盲审仍未完成**，见 §8） |
| 版本化 Run 7 联调报告 | ✅ 已重新生成（F03/1.4 → F04/1.1 → F05/1.2；`var/f05/run7_f0511/`） |
| 正式研究主统计（PRIMARY_ANALYSIS_APPROVED） | ⛔ **仍不放行**（`DESCRIPTIVE_READY`，`main_statistics_allowed=false`；盲审 `PENDING`，Feature 组 n=3 < 5） |
| 扩窗扩仓（A4.4） | ⏸ **继续暂缓**，完成 §8 清单后再评估 |

---

## 1　版本化运行链（当前版本）

| 层 | 运行 | 规则 / 契约版本 | 状态 | 产物 |
|---|---|---|---|---|
| F02 | CollectionRun 7（encode/httpx，Git anchor `e347fb5e…0fe20`） | 回执 `var/trace/a43/receipt_7.json`；证据清单摘要 `c0787e9d…5c6a` | 冻结只读 | `var/trace/a43/` |
| F03 | **TraceRun 12**（主链）；TraceRun 9（F03/1.3，只读保留） | **F03/1.4**（准入 `F03-eligibility-1`） | SUCCESS | `var/trace/run7_f0314/` |
| F04 | **ChangeAnalysisRun 6**（主链）；Run 5（trace 9 + F04/1.1，审计对照）；Run 2（F04/1.0，旧版只读） | **F04/1.1**，`F04-summary-2`，分层 `file-category-1` | SUCCESS（records=15，rejections=136，failures=0） | `var/f04/run7_f041_f0314/`；`var/f04/run7_f041/` |
| F05 | Run 6 的联调报告；回放 Run 5 / Run 2 | **F05/1.2**，`F05-input-2` / `F05-summary-3` / `F05-stats-3` | 报告已生成 | `var/f05/run7_f0511/`（主）；`var/f05/run7_f051/`（F05/1.1 历史，未覆盖）；`docs/F05.1-run7-report.md` |

一致性复核（本次独立执行）：

| 复核项 | 结果 |
|---|---|
| F03/1.4 TraceRun 12 vs TraceRun 9 | 81 条边（A 15 / B 24 / C 42）、183 条 landing（confirmed 134）逐条一致；同 Issue 多 A 排除 0 组；`f04_input` = 15 |
| F04 Run 6 vs Run 5 | `changesets.csv` / `files.csv` / `functions.csv` 的 SHA-256 逐字节一致（输入指纹同为 `de3e4bc8…8fe5f`） |
| F05 重复导出 | Run 6 两次导出到 `run7_f0511` 与 `run7_f0511_repeat`（F05/1.2 口径），6 个产物 SHA-256 全部一致（哈希见 `docs/F05.1-run7-report.md` §9）；旧 `run7_f051` 等为 F05/1.1 历史产物，保留未覆盖 |
| 历史结果保留 | ChangeAnalysisRun 1/2 原样保留；`var/a45/`、`var/f04/run7/`、`var/f04/run7_rerun/` 最新修改时间仍为 12-18 21:45；本轮只新建目录；迁移前已备份 `var/backup/qwerty-before-0010-*.sqlite3` |

---

## 2　联合验收清单（逐条对账审查报告原文）

| # | 审查要求 | 结果 | 证据 |
|---:|---|---|---|
| 1 | 原有测试保持通过，规则变化对应测试须说明 | ✅ | 全量 `pytest -q`：**439 passed，3 deselected，0 failed**（F05.1.1 修订后；基线 386 passed / 2 failed）。两处硬编码 `F03/1.3` 断言随 `F03/1.4` 更新并在 `docs/A4.1-fix-notes.md` §8、`docs/F03.5-plan.md` 说明；F05 旧契约断言随版本升版更新并在 `docs/F05.1-method-revision.md` §7 列出。`manage.py check` 0 issues；`makemigrations --check --dry-run` 无漂移 |
| 2 | 新增上述所有缺陷的回归用例 | ✅ | 见 §6 缺陷→用例映射：`test_f04_eligibility.py`(13)、`test_f04_file_category.py`(26)、`test_f04_match.py`(15)、`test_f04_metrics.py`(10)、`test_f05_research.py`(**37**，含 REV-09 / REV-10 回归)，其余邻接用例保持通过 |
| 3 | 全量复核当前 15 条 A 级关联 | ✅（事实复核） | §4 逐条表：15 条均为 A 级 + 未撤销 + 分类明确 + Landing CONFIRMED；8 条 LABEL 来源进主样本，7 条 KEYWORD_FALLBACK 进敏感性/复核；#793/#851/#883 的改动范围已核实。**独立人工盲审未做**：TraceRun 12 `audit_status=PENDING`，因此主统计不放行 |
| 4 | F03、F04、F05 准入结果可逐条对账 | ✅ | §3：F03 合格 15 / 排除 66 条边（136 条原因） = F04 changesets 15 / rejections 136 = F05 15 条 PR 事实 → 8 主样本 + 7 KEYWORD_FALLBACK 排除 |
| 5 | 生产与测试代码独立统计 | ✅（F05.1.1 复验） | F04：PRODUCTION 22 文件 / 261 churn，TEST 11 / 220，OTHER 7 / 127（DOC 6 + CONFIG 1），合计 40 / 608；RQ2 正式分母仅 PRODUCTION（10 文件），TEST 6 + DOC 3 按 `NON_PRODUCTION_TEST/DOC` 排除；RQ3 PR 层使用生产指标；**F05.1.1 起函数配对 / 门禁 / `function_pairs.csv` 也仅含 PRODUCTION 函数（125 个测试函数排除，FUNCTION 450→325，配对 11→9）** |
| 6 | 非 Python 变更不得冒充零变更 | ✅ | #851 仅删 `setup.cfg` 3 行：`total_files=1`、`total_churn=3`、`production_files=0`、`production_churn=0`，文件类别 CONFIGURATION；`files.csv` 保留全部 40 条事实（Python 33 + 非 Python 7） |
| 7 | 旧版本运行不可自动进入主统计 | ✅ | Run 2（F03/1.3+F04/1.0）与 Run 5（F03/1.3+F04/1.1）均为 `ENGINEERING_VALID`、`legacy_replay=true`、`main_statistics_allowed=false`；新 Run 6 为 `DESCRIPTIVE_READY`、`main_statistics_allowed=false`（不再仅凭 `mode=="RESEARCH"` 放行） |
| 8 | 各 RQ 独立报告有效样本及排除原因 | ✅（F05.1.1 复验） | RQ1 三集合（§5.1）；RQ2 10 文件：块 CC 8/10=80%、LOC 10/10=100%、SLOC 10/10=100%（各度量独立判有效，`rq2.file_validity`），排除 9 条非生产；RQ3 PR 8（Bug 5 / Feature 3）/ 排除 7 条 `KEYWORD_FALLBACK_SENSITIVITY`；FUNCTION 325（排除 125 个非生产函数）；`summary.json` 的 `rq1/rq2/rq3.ready` 与 `dataset.exclusions` 机器可读 |
| 9 | 保留当前运行，不覆盖历史结果 | ✅ | 见 §1 一致性复核；新增运行全部为新主键、新目录；F05 旧产物 `run7_f051` 等未覆盖 |
| 10 | 重新生成版本化的 Run 7 联调报告 | ✅ | `docs/F05.1-run7-report.md`（输入 `F05-input-2`、输出 `F05-summary-3`、`F05/1.2`、`var/f05/run7_f0511/`）；`docs/F04.1-run7-audit.md` 记录 F04/1.0→1.1 新旧差异与新链路补记 |

---

## 3　F03 → F04 → F05 准入逐条对账

| 环节 | 数量 | 明细 |
|---|---:|---|
| F03 TraceRun 12 全部边 | 81 | A 15 / B 24 / C 42 |
| F03 准入排除（共享 `F03-eligibility-1`） | 136 | `grade` 66（非 A）+ `classification` 47（MIXED/OTHER/UNCLASSIFIED）+ `landing_status` 22（缺 Landing 或非 CONFIRMED）+ `mixed` 1；同 Issue 多 A 组 0 |
| F03 exclusions.csv 总行 | 266 | 上述 66 条边的 136 条排除原因 + 130 条缺口记录（gap: 69+37+17+7） |
| F04 合格 changeset | 15 | 一 Issue 一 A 级 PR；同 PR 多 Issue 情况本批为 0（#963 仅 #768 合格，965/966 为 C/UNCLASSIFIED） |
| F04 rejections | 136 | 与 F03 排除逐类相等（66/47/22/1） |
| F05 PR 事实条目 | 15 | = F04 changesets 15 |
| F05 主样本 PR | **8** | BUG_FIX 5（#721/#758/#763/#780/#995）+ FEATURE 3（#803/#814/#1032），全部 LABEL 来源且 `production_files>0` |
| F05 PR 级排除 | **7** | 全部 `KEYWORD_FALLBACK_SENSITIVITY`：#793/#826/#851/#861/#883/#963/#1002 |
| F05 文件级排除 | 9 | `NON_PRODUCTION_TEST` 6、`NON_PRODUCTION_DOC` 3（仅主样本 PR 的文件；关键词回退 PR 的文件随 PR 整体排除） |

---

## 4　15 条 A 级关联全量复核表

“分层（文件/churn）”= F04/1.1 `files.csv` 事实层（生产 / 测试 / 其他）；`before_max_cc` = 生产函数变更前最大 CC（旧侧口径见审计文档 §3）。

| Issue | PR | 业务分类（来源） | 生产 | 测试 | 其他 | 生产 before_max_cc | RQ1 集合 | F05 去向 | 复核要点 |
|---:|---:|---|---:|---:|---:|---:|---|---|---|
| 720 | 721 | BUG_FIX（LABEL） | 1/1 | 1/25 | 0/0 | 5 | STRICT | RQ3 主样本 BUG | 旧全文件 CC 9 含测试，仅生产为 5 |
| 756 | 758 | BUG_FIX（LABEL） | 1/8 | 1/21 | 0/0 | 13 | STRICT | 主样本 BUG | F05.1.1 生产函数配对 2/9（22.22%，单 PR 最大占比），不再含 `tests/test_decoders.py` |
| 762 | 763 | BUG_FIX（LABEL） | 1/2 | 0/0 | 0/0 | 4 | STRICT | 主样本 BUG | — |
| 779 | 780 | BUG_FIX（LABEL） | 1/15 | 1/24 | 1/7（DOC） | 13 | STRICT | 主样本 BUG | — |
| 792 | 793 | BUG_FIX（KEYWORD） | 0/0 | 1/2 | 0/0 | —（无生产文件） | FALLBACK | 排除 `KEYWORD_FALLBACK_SENSITIVITY` | 只改测试函数说明拼写；A 级关联未被降级，仅不进主分组 |
| 802 | 803 | FEATURE（LABEL） | 2/5 | 1/37 | 1/35（DOC） | 11 | STRICT | 主样本 FEATURE | 旧全文件 CC 16 → 生产 11 |
| 813 | 814 | FEATURE（LABEL） | 1/2 | 0/0 | 0/0 | null（`NO_BLOCK_CC`） | STRICT | 主样本 FEATURE（`before_max_cc` 缺失 1） | 仅 `httpx/__init__.py` 导出变更；PR 不被整条排除、不填 0 |
| 824 | 826 | BUG_FIX（KEYWORD） | 1/4 | 0/0 | 0/0 | 11 | FALLBACK | 排除（关键词敏感性） | — |
| 850 | 851 | BUG_FIX（KEYWORD） | 0/0 | 0/0 | 1/3（CONFIG） | —（无生产文件） | FALLBACK | 排除（关键词敏感性） | 仅删 `setup.cfg` 配置；`total_files=1,total_churn=3`，非零变更 |
| 862 | 861 | FEATURE（KEYWORD） | 1/4 | 1/12 | 0/0 | 9 | FALLBACK | 排除（关键词敏感性） | — |
| 879 | 883 | BUG_FIX（KEYWORD） | 1/2 | 0/0 | 1/7（DOC） | 11 | FALLBACK | 排除（关键词敏感性） | `docs/api.md` 7 行 + `httpx/_client.py` 类说明 1+1；属文档/说明修订，需人工确认业务分类 |
| 768 | 963 | FEATURE（KEYWORD） | 8/204 | 2/16 | 2/65（DOC） | 12 | FALLBACK | 排除（关键词敏感性） | Issue 当前标签 `discussion`，分类来自关键词回退；旧全文件 CC 16 → 生产 12；旧函数级配对中占 16/33（48.48%）现已不在主样本 |
| 987 | 995 | BUG_FIX（LABEL） | 1/5 | 1/16 | 0/0 | 10 | STRICT | 主样本 BUG | 旧全文件 CC 12 → 生产 10 |
| 822 | 1002 | BUG_FIX（KEYWORD） | 1/4 | 1/20 | 0/0 | 11 | FALLBACK | 排除（关键词敏感性） | 旧全文件 CC 26 → 生产 11 |
| 777 | 1032 | FEATURE（LABEL） | 2/5 | 1/47 | 1/10（DOC） | 9 | STRICT | 主样本 FEATURE | `httpx/_types.py` 无块 CC 基线（`NO_BLOCK_CC`），同 PR 另一生产文件有效 |

小结：**关联可信度** 15/15 成立；**业务分类** 8 条标签来源可进主分组、7 条关键词来源进敏感性/人工复核；**研究资格** RQ3 主样本 8 个 PR（5 Bug / 3 Feature），其余 7 个仅因分类来源被排除，而非降级关联等级。与审查报告点名的 4 个重点 PR 结论一致：#793 仅测试、#851 仅配置（非零 churn）、#883 文档+类说明、#768→#963 分类来自关键词回退需人工确认。

---

## 5　F05.1.1 关键结果摘要（Run 6，全部来自 `var/f05/run7_f0511/summary.json`；`F05-summary-3`）

### 5.1 RQ1（Issue 单位，三集合分离；标签为采集快照口径）

| 集合 | 分母 | 分子 | 覆盖率 | Bug 子集 | Feature 子集 |
|---|---:|---:|---:|---|---|
| `STRICT_LABEL`（主分析） | 32 | 8 | 25.00% | 19 → 5 = **26.32%** | 13 → 3 = 23.08% |
| `KEYWORD_FALLBACK`（敏感性） | 44 | 7 | 15.91% | 39 → 5 = 12.82% | 5 → 2 = 40.00% |
| `MANUAL_REVIEW`（人工复核） | 77 | — | — | 63 UNCLASSIFIED / 11 OTHER / 3 MIXED | — |

F03 的 keyword_fallback 包含标签命中者。F03 的 manual_review_count=14 计入 11 OTHER 与 3 MIXED。F05 的 77 条另含 63 UNCLASSIFIED。两者都是候选计数，与 15 条 A 级链的独立盲审分开。

对照：审查报告指出的旧口径 10/58 = 17.24% 已拆分为“严格标签 5/19 = 26.32%（Bug 主口径）”与“关键词回退 5/39 = 12.82%（敏感性）”。

### 5.2 RQ2（生产文件/PR，变更前基线）

- 主样本生产文件 **10**。各度量独立判有效：变更前最大块 CC **8/10 = 80.00%**（缺失 2 为 `NO_BLOCK_CC`：`httpx/__init__.py`(#814)、`httpx/_types.py`(#1032)）；变更前 LOC **10/10 = 100.00%**、变更前 SLOC **10/10 = 100.00%**（#814 为 86/85，#1032 为 75/60，行数有效而块 CC 为 null）。其余缺失原因（ADDED_NO_BEFORE / DELETED_FILE / AST_ERROR / READ_ERROR / NO_BEFORE_LOC / NO_BEFORE_SLOC）为 0。
- 口径对账：F04 事实层（全部 15 条 A 级关联）生产文件 22 / 块 CC 有效 18 / **81.82%**（块 CC 口径）；F05 主样本剔除 7 个关键词回退 PR 的 12 个生产文件后为 10 文件、块 CC 8/10、LOC 10/10、SLOC 10/10。两者范围不同（已写入报告 §4.2）。
- `summary.json` 的 `rq2.file_validity` 逐度量给出 `n_total/n_valid/n_missing/validity_rate`，`rq2.missing_reasons={OK:8, NO_BLOCK_CC:2}`、`rq2.loc_missing_reasons={OK:10}`。
- 每文件导出 `old_path`、`file_category`、`before_max_block_cc`、`before_max_function_cc`、`baseline_reason`、`loc_reason`、`cc_ok`、`loc_ok`。

### 5.3 RQ3（PR 独立单位）

| 指标（中位数，Bug 5 / Feature 3） | BUG_FIX | FEATURE | 组间比较 |
|---|---:|---:|---|
| `production_churn` | 5.0（均值 6.20） | 5.0（均值 4.00） | `estimable=false`（`INSUFFICIENT_SAMPLE`，Feature n=3<5） |
| `production_files` | 1.0 | 2.0 | 同上 |
| `production_changed_functions` | 1.0（均值 1.40） | 1.0（均值 1.00） | 同上 |
| `before_max_cc`（仅生产函数） | 10.0（n=5/5，均值 9.00） | 10.0（n=2/3，均值 10.00） | 同上；#814 基线缺失保持 null |

配对（仅 PRODUCTION 函数，按组分层；`function_pairs.csv` 9 对 / 7 PR）：
- **ΔCC**：BUG_FIX 6 对 / 非零 3，FEATURE 3 对 / 非零 3；两组均 `INSUFFICIENT_SAMPLE`，不报组内 p 值。
- **ΔLOC**：BUG_FIX 6 对 / 非零 5（唯一达到 ≥5 非零的门禁，组内探索性 p=0.056759、秩效应 r=1.0），FEATURE 3 对 / 非零 3（不足 5，不报 p 值）。
- 合并 Bug+Feature 的函数级检验（9 对 / 7 PR，单 PR 最大占比 2/9=22.22%，PR #758）仅保留为探索性结果并显式标注；效应量 `r=1.0` 措辞为“非零差值秩方向一致，不代表所有函数复杂度上升”。
- 排除范围：FUNCTION 单位 325（Bug 188 / Feature 137），另有 125 个非生产（测试）函数被排除、不计入配对与门禁；旧 F05/1.1 的 11 对混合口径（含 #758 `tests/test_decoders.py`、#780 `tests/test_config.py`）仅作历史对照保留在 `var/f05/run7_f051/`。

### 5.4 资格与门禁

| 层级 | 结果 | 未通过项 |
|---|---|---|
| ENGINEERING_VALID | ✅ | — |
| DESCRIPTIVE_READY | ✅ | — |
| INFERENCE_READY | ❌ | `AUDIT_APPROVED`（TraceRun 12 盲审 PENDING）、`RQ3_PR_GATE`（Bug 5 / Feature 3，需每组 ≥5） |
| PRIMARY_ANALYSIS_APPROVED | ❌ | `INFERENCE_READY`、`AUDIT_COMPLETE` |

门禁：`RQ3_PAIRED_CC` 非零 6（Bug 3 / Feature 3，`scope=PRODUCTION_FUNCTIONS`）✅、`RQ3_PAIRED_LOC` 非零 8（Bug 5 / Feature 3）✅、`RQ3_PR` n_bug=5 / n_feature=3 ❌。`main_statistics_allowed=false`。

---

## 6　P0 / REV 缺陷闭环对照

| 编号 | 审查问题 | 整改落点 | 验证证据 |
|---|---|---|---|
| P0-01 | RQ1 10/58 混用关键词回退 | F03 `_rq1` 严格口径 + F05 `coverage_from_trace` 三集合 | `test_rq1_strict_label_vs_keyword_fallback_split`；F03 严格 5/19=26.32%，关键词 5/39=12.82% |
| P0-02 | 测试/生产代码混合 | `core/file_category.py`（`file-category-1`）+ F04 分层落库/导出 + F05 仅用生产口径 | `test_f04_file_category.py`(26)、`test_pure_config_deletion_not_zero_change`；生产 22/261、测试 11/220、其他 7/127 |
| P0-03 | 15 条 A 级样本含不适合正式研究条目 | 关联可信度/业务分类/研究资格三概念分离；7 条关键词回退进敏感性；#814 不再被过度排除 | §4 表；`test_keyword_fallback_pr_excluded_from_main_group`、`test_three_concepts_separated_grade_classification_eligibility` |
| P0-04 | F03 与 F04 准入不一致 | `core/trace_eligibility.py`（`F03-eligibility-1`）唯一准入源，F03 排除表 / f04_input / F04 build_input / F05 同源 | `test_f04_eligibility.py`(13，含同 Issue 双 A、同 PR 多 Issue、旧规则回放、同源一致性)；对账 15 / 136 |
| P0-05 | 旧版本研究结果可进主统计 | `core/research_qualification.py` 四级资格 + 版本/盲审检查；`main_statistics_allowed` 不再只看 mode | `test_qualification_legacy_rule_version_replay_only`、`test_main_statistics_allowed_diagnostic_and_mode`；Run 2/5 main=false、Run 6 main=false |
| REV-01 | 装饰器变化被判 UNCHANGED | `change_ast.py` 源文本含装饰器；`change_match.py` text/logic 分列 | `test_decorator_only_change_is_modified_logic_changed`；`@a→@b` 判 MODIFIED（text+logic） |
| REV-02 | 纯重命名计入 changed_functions | 重命名且文本不变 → UNCHANGED(P2)，不计入变更函数 | `test_p2_renamed_file_same_source`；Run 6 `changed_functions=79`（ADDED 31 / DELETED 17 / MODIFIED 31） |
| REV-03 | 84 条 UNMATCHED 需单列 | F04 summary `unmatched_function_rows` 逐条列出（PR/path/qualified_name/原因） | `test_unmatched_functions_listed_in_summary`；84 条全为 `AMBIGUOUS_NAME` |
| REV-04 | RQ2 缺逐文件旧版本最大块 CC | `FileChange.before_max_block_cc` / `before_max_function_cc` 落库并导出 | `test_before_snapshot_fields_on_existing_files`；`files.csv` 10 条生产文件基线可查 |
| REV-05 | F05 文件导出缺 old_path | `FileRow.old_path` + `file_metrics.csv` 导出 | `test_rq2_production_only_denominator_and_fields` |
| REV-06 | 推断资格按全部配对 vs 非零数不一致 | `paired_gate` 与 `inference_ready` 统一按非零配对数 | `test_gate_consistency_inference_ready_and_paired_gate`（F05.1.1 口径：CC 非零 6、LOC 非零 8） |
| REV-07 | LOC 配对资格被 CC 完整性绑定 | `paired_cc` / `paired_loc` 分开，ΔLOC 仅依赖 LOC 双侧可用 | `test_paired_cc_and_loc_decoupled` |
| REV-08 | 不同粒度记录数被误读为独立样本 | `record_counts` 按单位单列并标注独立单位 = PR | `test_record_counts_by_unit_with_independent_unit_label`；ISSUE 153 / PR 8 / FILE 10 / FUNCTION 325（总 496，独立单位仅 8；排除非生产函数 125） |
| REV-09 | RQ3 函数配对仍混入测试代码（#758 `tests/test_decoders.py`、#780 `tests/test_config.py`） | `core/research_dataset.py` 仅纳入 PRODUCTION 文件函数并记 `excluded_non_production_functions`；`core/research_metrics.py` 函数行防御过滤；`core/research_qualification.py` 配对非零仅计 PRODUCTION，门禁 `scope=PRODUCTION_FUNCTIONS` | `test_rev09_function_pairs_exclude_test_functions`；配对 11→9（Bug 6 / Feature 3）、ΔCC 非零 7→6、ΔLOC 非零 10→8、单 PR 最大占比 27.27%→22.22%；PR 级指标不变 |
| REV-10 | RQ2 把 LOC 有效性错绑到块 CC（#814、#1032 行数被置空） | `core/research_metrics.py` 各度量独立判有效（`cc_ok`/`loc_ok`/`loc_reason`），`core/research_dataset.py` 新增 `file_loc_reason`；`core/research_report.py` 输出 `rq2.file_validity` | `test_rev10_loc_validity_independent_of_block_cc`；块 CC 8/10=80%、LOC 10/10=100%、SLOC 10/10=100% |

---

## 7　测试与静态检查（本次联合验收实跑，F05.1.1 修订后）

| 检查 | 结果 |
|---|---|
| `pytest -q`（全量） | **439 passed，3 deselected（live），0 failed**（162 s；日志 `var/tmp/pytest_f0511.log`） |
| `manage.py check` | 0 issues |
| `manage.py makemigrations --check --dry-run` | No changes detected |
| 新增专项回归 | `test_f04_eligibility.py` 13、`test_f04_file_category.py` 26、`test_f04_match.py` 15（+4）、`test_f04_metrics.py` 10、`test_f05_research.py` **37**（含 REV-09 / REV-10 两例） |

---

## 8　尚未闭合项与放行条件（诚实列出）

1. **15 条 A 级关联独立人工盲审未完成**：TraceRun 12 `audit_status=PENDING`，`audit_reviewer/audit_sample_count/audit_correct_count` 为空；本报告 §4 为整改方事实复核，不能替代独立复核者盲审。需独立复核者完成“关联 / 分类 / 生产改动”三列盲审并在 TraceRun 登记后，资格才可能升至 `INFERENCE_READY` / `PRIMARY_ANALYSIS_APPROVED`。
2. **Feature 组样本不足**：Feature 仅 3 个主样本 PR（#803/#814/#1032），`RQ3_PR_GATE` 未过；批内不给出组间 p 值，也不做 PR 级 cluster bootstrap 的确证性推断。
3. **关键词回退 7 条**（#793/#826/#851/#861/#883/#963/#1002）：仅保留在敏感性与人工复核集合；若需纳入主分析，必须由人工确认分类并出具依据，不可用降低/提升关联等级替代。
4. **规则边界**：`GENERATED`/`VENDORED` 在 httpx 样本无命中；歧义同名函数全部 UNMATCHED（84 条）留空 ΔCC/ΔLOC；旧 F04/1.0 运行未回填分层字段（只读对照）。
5. **扩窗扩仓（A4.4）**：在 1–3 完成前继续暂缓。

---

## 9　产物索引（相对 `<项目根>`）

| 路径 | 内容 |
|---|---|
| `<项目根>\docs\F04-F05-joint-acceptance-20261219.md` | 本报告 |
| `<项目根>\docs\F04.1-run7-audit.md` | F04/1.0→1.1 新旧差异审计 + F03/1.4 链路补记 |
| `<项目根>\docs\F05.1-run7-report.md` | 版本化 Run 7 联调报告（Run 6，F05.1.1） |
| `<项目根>\docs\F05.1-method-revision.md` | F05.1 / F05.1.1 方法口径、资格体系、RQ 单位/排除规则 |
| `<项目根>\docs\F04-metric-definition.md`（§10/§11）、`docs\F03-F04-contract-v1.md`（V1.1） | 文件分层规则、F04/1.1 变更记录、共享准入契约 |
| `<项目根>\var\trace\run7_f0314\` | F03/1.4 TraceRun 12 产物 |
| `<项目根>\var\f04\run7_f041_f0314\` | F04/1.1 Run 6 产物（主链） |
| `<项目根>\var\f04\run7_f041\` | F04/1.1 Run 5 产物（trace 9 审计对照） |
| `<项目根>\var\f05\run7_f0511\`、`run7_f0511_repeat\` | F05.1.1（`F05/1.2` / `F05-summary-3`）Run 6 报告产物与确定性副本（主） |
| `<项目根>\var\f05\run7_f051\`、`run7_f051_repeat\` | F05/1.1 历史产物（保留未覆盖，仅作对照） |
| `<项目根>\var\f05\replay_run5_f0511\`、`replay_run2_f0511\` | 旧版本回放验证（F05/1.2 引擎；均 `ENGINEERING_VALID`、`legacy_replay=true`、`main=false`） |
| `<项目根>\var\f05\replay_run5\`、`replay_run2\` | F05/1.1 回放历史产物（保留未覆盖） |
| `<项目根>\var\backup\qwerty-before-0010-*.sqlite3` | 应用迁移 0010 前的数据库备份 |

复现命令：

```powershell
.\.venv\Scripts\python.exe manage.py trace --collection 7 --manifest var\trace\a43\receipt_7.json --git var\trace_repos\httpx --mode research --output var\trace\run7_f0314
.\.venv\Scripts\python.exe manage.py analyze_changes --trace-run 12 --output var\f04\run7_f041_f0314
.\.venv\Scripts\python.exe manage.py research_report 6 --output var\f05\run7_f0511
.\.venv\Scripts\python.exe manage.py research_report 6 --output var\f05\run7_f0511_repeat
.\.venv\Scripts\python.exe manage.py research_report 5 --output var\f05\replay_run5_f0511
.\.venv\Scripts\python.exe manage.py research_report 2 --output var\f05\replay_run2_f0511
.\.venv\Scripts\python.exe -m pytest -q
```

本轮未修改业务代码以外的系统状态；未 commit、未 push；历史 Run 7 结果（ChangeAnalysisRun 2 及 `var/a45/`、`var/f04/run7/`、`var/f04/run7_rerun/`、`var/f05/run7_f051/`）未覆盖。