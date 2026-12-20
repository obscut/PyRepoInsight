# F03 → F04 输入契约 V1.1（冻结接口）

状态：**V1.1（2026-12-19）**，对应实现 `core/trace_report.py::_f04_input`（产出侧）与
`core/change_input.py::build_input`（消费侧），准入判定统一走
`core/trace_eligibility.py`（`F03-eligibility-1`）。改动本契约必须同时升版本号，
并按 §6 回归。V1.0 → V1.1 变更见 §8。

本契约是工作线 A（F02.2 + F03.5 证据增强）与工作线 B（F04 修复前后代码分析）之间
**唯一**的耦合点。两条线只通过本契约交换数据：A 负责产出一份可审计的输入清单并
给出 before/after 落地边界，B 只读该清单并在本地 Git 上重算差异，**不得**自行把
B 级关联升为 A 级，也不得回写任何 F02/F03 表。

---

## 1　数据流

```text
F02 采集（CollectionRun / 快照 / 原始响应）
        │
        ▼
F03 追踪（TraceRun，rule_version=F03/1.2）
        │  edges.csv / landings.csv / exclusions.csv / summary.json
        ▼
summary.json.f04_input[]（逐条 F04 输入记录，见 §2）
        │
        ▼
F04 analyze_changes（--trace-run ID）
        │  build_input 重校验（见 §3）→ input_digest（见 §4）
        ▼
ChangeAnalysisRun → ChangeSet → FileChange → FunctionChange
        │
        ▼
changesets.csv / files.csv / functions.csv / summary.json（F04-summary-1）
```

F03 的 `summary.json` 是**唯一**的 F04 正式输入载体；`edges.csv` 仅供人工复核，
不参与 F04 准入判定。

---

## 2　记录结构（schema_version 1.0）

F03 在 `summary.json.f04_input[]` 中逐条输出（字段名以实现为准）：

```json
{
  "issues": [720],
  "issue": 720,
  "pr": 721,
  "repository": "encode/httpx",
  "classification": "BUG_FIX",
  "base_sha": "9f2f0d0…（F03 认定的事实边界）",
  "head_sha": "1c9a7f4…（F03 认定的事实边界）",
  "before_sha": "3b1c0aa…（落地提交首个的第一父，F04 实际差异基线）",
  "after_sha": "1c9a7f4…（末个落地提交，F04 实际差异目标）",
  "verification_method": "merge_commit_sha",
  "landed_commits": ["1c9a7f4…"],
  "evidence": [
    {"type": "CLOSER_PR", "source_stream": "evidence_graphql",
     "source_key": "gql:12", "locator_hash": "…"}
  ]
}
```

| 字段 | 含义 | 产出一侧（A） | 消费一侧（B） |
|---|---|---|---|
| `issues` / `issue` | 该 PR 关联的全部 Issue（多 Issue 只计一次变更，保留全部映射） | 产出、去重保序 | 校验、原样落 `ChangeSet.issue_numbers` |
| `pr` | PR 编号 | 产出 | 作为 `ChangeSet` 主键之一 |
| `repository` | `owner/name` | 产出（来自冻结 `Repository.slug`） | 校验与 TraceRun 一致 |
| `classification` | `BUG_FIX` / `FEATURE` | 产出（`MIXED`/`UNCLASSIFIED` 不进 F04） | 只读 |
| `base_sha` / `head_sha` | F03 认定的事实边界（Landing 字段） | 产出 | 只读留存 |
| `before_sha` | **实际差异基线** = 落地提交首个的第一父 | 产出（`commit_parents`） | 读取，并在本地 Git 复核存在性 |
| `after_sha` | **实际差异目标** = 末个落地提交 | 产出 | 读取，并在本地 Git 复核存在性 |
| `verification_method` | 落地核验方式（merge_commit_sha / squash / rebase…） | 产出 | 只读留存 |
| `landed_commits` | 净变更落地提交列表（有序） | 产出 | 只读留存并落 `ChangeSet.landed_commits` |
| `evidence` | 每条边的证据摘要（类型/流/来源键/定位哈希） | 产出 | 只读、不进 F04 度量 |

**注意**：F03 产出的 `before_sha`/`after_sha` 是**唯一**允许 F04 使用的差异边界；
F04 禁止用当前 HEAD、工作区代码或未验证的 PR base/head 替代。

---

## 3　消费侧准入校验（B 侧重算，不信任清单）

准入判定由共享模块 `core/trace_eligibility.py`（`F03-eligibility-1`）统一执行：
F03 报告 `exclusions.csv`、`f04_input` 与 F04 `build_input` 使用**同一合格边集合**，
禁止各模块维护语义不同的筛选规则。通过者进入 `InputRecord`，
未通过者写入 `summary.json.rejections[]`（`{"pr", "issue", "reason"}`），
且**不中断整批**。整批级别的失败抛 `ChangeInputError` 并终止命令：

| 级别 | 条件 | 结果 |
|---|---|---|
| 整批 | `TraceRun.state != SUCCESS` | `CommandError`：`F04 只接受冻结成功的 F03 结果` |
| 整批 | `TraceRun.mode != RESEARCH` | `CommandError`：仅 RESEARCH 正式路径进主统计 |
| 整批 | `git_anchor` 缺失 / 目录不存在 / 锚点 SHA 无法 `rev-parse` | `CommandError` |
| 逐条 | `grade != A` | 记 `rejections`（`等级 x 非 A`） |
| 逐条 | `revoked=True` | 记 `rejections`（链路已撤销） |
| 逐条 | 分类不明确：`classification ∉ {BUG_FIX, FEATURE}`（`MIXED` / `OTHER` / `UNCLASSIFIED`） | 记 `rejections`（分类非 BUG_FIX/FEATURE，需分类明确） |
| 逐条 | 无 `scope_status=CONFIRMED` 的 Landing（含 `ROLLBACK`） | 记 `rejections` |
| 逐条 | 同一 Issue 存在多条合格 A 级 PR | 该 Issue 全部合格边记 `rejections`（PR 不唯一，需人工复核） |
| 逐条 | `base_sha` / `head_sha` / `landed_commits` 任一为空 | 记 `rejections` |
| 逐条 | 首个落地提交的第一父无法确认 / 本地 Git 缺 `before`/`after` 对象 | 记 `rejections` |

通过者按 PR 归并：**同一 PR 关联多个 Issue 只产生一条 `InputRecord`**，
`issue_numbers` 去重升序；同一 PR 只计一次 `ChangeSet`。多 Issue 映射完整保留，
不在 F04 层做研究资格筛选。

空输入（`records=[]`）**不是错误**：命令正常结束，`ChangeAnalysisRun.state=SUCCESS`，
`summary.counts.changesets == 0`，并在 `rejections` 中给出每条排除原因。

---

## 4　输入指纹与幂等

`input_digest = SHA-256(canonical_json([...]))`，规范化内容为每条记录
`{pr, issues(sorted), base_sha, head_sha, landed_commits, merge_strategy,
verification_method}`，按 `pr` 升序，`sort_keys=True`、`ensure_ascii=False`、
分隔符无空格。

- `ChangeAnalysisRun` 唯一键：`(trace_run, rule_version, input_digest)`；
- 命中且 `state=SUCCESS` → **复用**，不重建任何产物，导出字节与首跑一致；
- 命中但 `state ∈ {PENDING, RUNNING, FAILED}` → 先删除本运行产物再重建（幂等清理）；
- 同一 TraceRun 输入变化（例如工作线 A 补采后新建 TraceRun）自然产生新 fingerprint；
- `tool_versions`（python / radon）随运行冻结；口径变更即视为新算法版本。

---

## 5　输出契约（F04-summary-2）

F04 回执固定四项产物：`changesets.csv`、`files.csv`、`functions.csv`、
`summary.json`（`schema="F04-summary-2"`）。`summary.json` 必含：

- 可追溯：`trace_run`、`collection_run`、`repository`、`rule_version`（F04/1.1）、
  `f03_rule_version`、`tool_versions`、`input_digest`、`git_anchor_sha`；
- `counts`：changesets / changesets_failed / issues_mapped / files / binary_files /
  non_python_files / read_error_files / ast_error_files / added_lines /
  deleted_lines / churn / functions / changed_functions / added_functions /
  deleted_functions / modified_functions / renamed_functions /
  unchanged_functions / unmatched_functions / matched_functions；
  分层计数：`total_files` / `total_churn`、`production_files` / `production_churn` /
  `production_changed_functions`、`test_files` / `test_churn` /
  `test_changed_functions`、`other_files` / `other_churn`；`file_categories`
  （PRODUCTION / TEST / DOCUMENTATION / CONFIGURATION 等逐类文件数）；
- `before_snapshot`：RQ2 旧侧快照有效率（范围 PRODUCTION），含 `files` / `valid` /
  `validity_rate` / `reasons`（ADDED / DELETED / READ_ERROR / AST_ERROR /
  NO_BLOCKS / NO_FUNCTIONS / OK）与 `files_detail`（逐文件 `path` / `old_path` /
  `reason` / `before_max_block_cc` / `before_max_function_cc`）；
- `unmatched_function_rows[]`：REV-03，UNMATCHED 函数逐条清单
  （`pr` / `path` / `qualified_name` / `unmatched_reason`），不只藏在汇总数字里；
- `failures[]`：PR 级失败（`{"pr","reason"}`，含未预期异常类型与消息）；
- `skipped[]`：文件级跳过与失败（`{"pr","path","status","reason"}`，
  status ∈ SKIPPED_BINARY / SKIPPED_NON_PYTHON / READ_ERROR / AST_ERROR）；
- `rejections[]`：输入准入未通过的逐条原因。

`files.csv` 列含 `pr` / `path` / `old_path` / `change_type` / `file_category` /
`before_sha` / `after_sha` / `added_lines` / `deleted_lines` / 双侧 LOC/SLOC /
`before_max_block_cc` / `before_max_function_cc` / `analysis_status` /
`failure_reason`。

产物只含路径、函数名与度量，不含源码正文、不含令牌；不含运行时间戳，
保证同输入同算法版本重复导出**字节一致**。

---

## 6　责任边界与变更流程

| 内容 | 工作线 A | 工作线 B |
|---|---|---|
| Issue 缺陷分类 | 负责 | 只读 |
| Issue-PR 关联与等级 | 负责（F03/1.4，准入走 F03-eligibility-1） | 只读，**禁止**改判 |
| Git 落地验证（Landing） | 负责 | 校验 `before/after` 在本地可达 |
| `before_sha` / `after_sha` | 产出 | 读取 |
| 回滚识别 | 负责（ROLLBACK 不进 F04） | 服从结果 |
| 文件差异 / AST / 复杂度 | 不处理 | 负责 |
| 研究统计与结论 | 后续 Research Service | 后续 Research Service |

升版规则：

1. 任何字段增删、语义变化或准入条件变化 → `schema_version` 升位（1.1、2.0），
   并在 `docs/manifest.md` 登记；
2. 升版必须同时更新 `core/trace_report.py`（产出）、`core/change_input.py`
   （消费）、`tests/test_f04_input.py` 与本文档；
3. 升版不得改变既有 `F03/1.x` 与 `F04/1.0` 的历史结果（历史 Run 只读）。

---

## 7　已知限制（V1.0 如实记录）

- 截至 F03/1.1 验收，真实仓库 encode/httpx 的 A 级关联为 0，`f04_input` 为空；
  因此 F04 的**真实集成验收**（至少一个真实 A 级样本端到端）尚未通过，
  当前仅完成合成样本贯通（`tests/test_f04_integration.py`）。
- F03/1.2 引入 GraphQL 直接关闭证据后，真实 A 级样本数量需在工作线 A 的 A4 批次
  重新采集验收后才能给出；本契约不为凑覆盖率放宽任何判定条件。
- 本契约的 `base_sha`/`head_sha` 与 `before_sha`/`after_sha` 是两组不同语义的字段：
  前者是 F03 的事实边界，后者是 F04 实际计算差异的边界（Squash/Rebase 场景下
  二者可以不同）。两者都保留，便于审计对齐。

---

## 8　V1.0 → V1.1 变更记录（2026-12-19）

1. **准入同源**：F03 报告排除清单、`f04_input`、F04 `build_input` 统一收敛到
   `core/trace_eligibility.py`（`F03-eligibility-1`）；删除 `trace_report` 本地
   复制的筛选规则。准入条件在 V1.0（等级 A / 未撤销 / Landing CONFIRMED）基础上
   显式补充：分类明确（仅 `BUG_FIX` / `FEATURE`）、同一 Issue 多条合格 A 级 PR 全排除；
   同一 PR 多 Issue 保留映射、按 PR 去重。
2. **输出升版 F04-summary-2**：补 total / production / test / other 分层文件数与
   churn；`before_snapshot`（旧侧快照有效率与缺失原因）；`unmatched_function_rows`
   （REV-03 未匹配清单）；`files.csv` 补 `old_path` / `file_category` /
   `before_max_block_cc` / `before_max_function_cc`。
3. **规则版本快照**：F04 `rule_version=F04/1.1`；F03 侧规则快照标注 `F03/1.4`
   （准入共享模块 `F03-eligibility-1`；证据资格口径沿用 F03/1.3，未改变等级证据规则）。
4. **历史兼容**：既有 `F03/1.x` 与 `F04/1.0` 历史结果只读保留，不被新口径覆盖；
   旧规则版本冻结结果可回放，准入只认边事实。