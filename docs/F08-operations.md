# F08 运维手册 · 统一任务编排、恢复与可复现交付包

> 范围：本地任务队列、11 阶段 ANALYZE 编排、暂存快照与转正、断点/跨进程恢复、
> CollectionRun 绑定隔离、anchor 全流程贯穿、bundle-1 离线交付包与独立复算校验。
>
> 实现文件：`analysis/services/jobs.py`、`analysis/services/adapters.py`、
> `analysis/services/pipeline.py`、`core/bundle.py`、
> `analysis/management/commands/{pipeline_worker,export_snapshot,verify_bundle}.py`、
> `tests/test_f08_*.py`；C0 最小改动见第 10 节。
> 共享契约见 [C0-contract.md](C0-contract.md)，联合验收见 [F06-F08-handoff.md](F06-F08-handoff.md)。

## 1. 任务类型

| kind | 说明 | 是否联网 | 提交入口 |
|---|---|---|---|
| ANALYZE | 新分析全链路（采集→证据→冻结→追踪→变更→报告→暂存快照→历史→复核→发布） | 仅显式提交时访问 GitHub | Web/gateway.submit |
| REGISTER | 登记既有 F03/F04/F05 运行或夹具快照，默认不联网 | 否 | 管理命令 / `jobs.submit_register`（Web 不可提交） |
| EXPORT | 从已发布快照构建 bundle-1 交付包并追加为 Artifact | 否 | Web/gateway.submit |
| HISTORY | 为已发布快照追加独立 F06 历史版本，保留旧引用 | 否 | Web/gateway.submit |

Web 路径提交 REGISTER 会被 `jobs.submit` 拒绝（`INVALID_PARAM`，field=kind）。
EXPORT/HISTORY 任务的 `snapshot_id` 必须指向**已发布**快照；暂存快照按 NOT_FOUND 拒绝。

## 2. 任务状态机

```
QUEUED ──claim──▶ RUNNING ──成功──▶ SUCCESS（只读）
  ▲                │  ├─普通失败──▶ FAILED（可重试）
  │                │  ├─部分完成──▶ PARTIAL（可重试，可查看缺口）
  │                │  └─限流──────▶ WAITING_RATE_LIMIT ──retry_at 到期──▶ 重新入队
  └──────────── retry（FAILED/INTERRUPTED/PARTIAL）
RUNNING 心跳过期 ──▶ INTERRUPTED（可重试，保留旧 attempt 步骤记录）
```

| 状态 | 含义 | 可否重试 |
|---|---|---|
| QUEUED | 已入队，待领取 | — |
| RUNNING | 已被某 worker 持租约执行 | 否（终态前不可重试） |
| SUCCESS | 完成，快照/产物已发布；只读 | 否 |
| PARTIAL | 部分阶段完成、存在缺口；可查看已验证部分，禁止完整包 | 是 |
| FAILED | 阶段失败；错误文本脱敏 | 是 |
| WAITING_RATE_LIMIT | 触发限流，按 `retry_at` 延后；不阻塞其他任务 | 到期自动重入 |
| INTERRUPTED | 进程重启/崩溃、租约过期失联；旧步骤记录保留 | 是 |

### 重试规则

- 仅 `FAILED / INTERRUPTED / PARTIAL` 可重试；其余状态 `CONFLICT`。
- 重试 `attempt += 1`，回 `QUEUED`，清空错误与 `retry_at`；**前次 attempt 的
  PipelineStep 记录原样保留**，新 attempt 从最后一个成功阶段恢复。
- 同一 `request_id` 绑定同一任务；重试请求的 `request_id` 不得被其他任务占用。
- 相同 `request_id` + 相同规范化 spec → 返回原 Job（`reused=True`）；
  相同 `request_id` + 不同 spec → `CONFLICT`。

## 3. ANALYZE 阶段计划（11 阶段）

`jobs.ANALYZE_STAGES`，`progress_total = 11`；pipeline 按序编排，适配器逐阶段执行。

| 顺序 | stage | 复用入口 / 适配器 | 产物与保护 |
|---|---|---|---|
| 1 | PREPARE | `core.fetchrepo.fetch_repository` | 固定默认分支 SHA、仓库身份与 Git 对象位置；锚点写入执行上下文，恢复时不读新 HEAD |
| 2 | COLLECT | `core.collector.collect_repository` | 窗口内 Issue/PR 基础数据；绑定 CollectionRun 身份并持久化（见第 5 节），续采用同一运行与原参数，尊重 checkpoint |
| 3 | EVIDENCE | `core.evidence_collect.ClosingEvidenceCollector` | GraphQL 直接关闭证据；记录三源可用性，不完整不伪装完整 |
| 4 | FREEZE | `core.collection_manifest` / `core.evidence_manifest` | 回执与证据清单分别生成、校验、存摘要；冻结 `anchor_sha` 写入上下文 |
| 5 | TRACE | `core.trace_*`（TraceContext 准入→build→landings→grades→export） | TraceContext 显式接收冻结 anchor；上游冻结版本与锚点传入；已有 SUCCESS 保持只读：产物完好直接复用，产物损坏/目录丢失仅从冻结 DB 只读重导出（F08.3 FIX-15） |
| 6 | CHANGES | `core.change_input` / `core.change_metrics` / `core.change_report` | 绑定明确 trace_run；anchor 经 `trace_run.git_anchor` 贯穿；保留失败与排除列表、空样本 |
| 7 | REPORT | `core.research_report.report` | 固定 F05 版本、参数与输出目录；资格原样传递，不提升 |
| 8 | STAGE_SNAPSHOT | `analysis.services.snapshots` 登记服务（内部） | 把 trace/changes/research 受控产物复制登记为**暂存快照**（见第 4 节），得 `snapshot_id` 供 HISTORY/VALIDATE/PUBLISH |
| 9 | HISTORY | `analysis.services.history.generate_history`（延迟 import，可 monkeypatch） | 基于快照生成 F06 历史；调用前核实锚点对象存在（见第 7 节） |
| 10 | VALIDATE | `analysis.services.adapters.run_validate` | 产物齐全已登记、anchor 跨区块一致、清单摘要与磁盘一致、资格原样传递；失败见错误码表 |
| 11 | PUBLISH | `analysis.services.snapshots` 存储层 | 只追加 `snapshot_published` 回执 Artifact，暂存转正式；快照行不可变 |

### HISTORY 快照来源

- **ANALYZE 链路**：HISTORY 快照 ID 取 `ctx.upstream_ids["STAGE_SNAPSHOT"]["snapshot_id"]`；
  缺失报 `HISTORY_INPUT_MISSING`。
- **独立 HISTORY 任务**（`kind="HISTORY"`）：无 STAGE_SNAPSHOT 步骤，快照取 `job.snapshot_id`
  （提交时 `_validate_snapshot_exists` 已挡暂存/不存在）；执行时复核快照存在且非暂存，
  暂存/不存在按 `NOT_FOUND` 拒绝。不从 `job.spec` 读取其他运行参数；无 git_path 上下文时
  沿用 `git_path=""`，由 `generate_history` 内部使用快照登记的 git_path。

### 步骤复用与上下文校验

- `PipelineStep` 为 SUCCESS 且 `input_digest`（任务规范参数 + 上游 ID 摘要）一致、
  且复用前产物完好性校验通过时跳过重算，沿用上游产物；输入漂移或产物缺失/摘要不符
  则不复用旧步骤，从该阶段起重跑（详见第 6.1 节）。
- 适配器只从**执行上下文**（ctx.upstream_ids / ctx.extra）取 run_id 与产物目录，
  绝不从 `job.spec` 读；`job.spec` 仅保留提交时的规范参数。

## 4. 暂存快照与转正语义（FIX-01）

### 4.1 登记（STAGE_SNAPSHOT）

- 上下文必须携带 `trace_dir / change_dir / report_dir`；缺失抛
  `SNAPSHOT_INPUT_MISSING`。
- 复用 snapshots 服务的产物计划与发布流程，把三个区块的受控副本登记为暂存快照；
  资格 JSON 写入 `provisional: true` 与 `job_id`；**不新增迁移、不新增模型字段**，
  复用既有 `qualification` JSON。
- 清单摘要只覆盖 trace/changes/research 受控产物；history 区块在 HISTORY 阶段
  登记之后追加，VALIDATE 清单摘要比对时排除 history 区块（history 产物逐条校验 sha256）。

### 4.2 转正（PUBLISH）

- `AnalysisSnapshot` 行不可变（`save()` 非 adding 抛 `ImmutableRecordError`，
  `delete()` 恒抛），转正**不回写快照行**。
- PUBLISH 阶段向快照追加一条 `kind="snapshot_published"`、`section="report"` 的
  回执 Artifact（`snapshot-published.json`，schema `snapshot-receipt-1`），
  回执含 snapshot_id、job_id、published_at、区块列表、anchor、资格副本。
- 网关侧"已发布 = 资格非 provisional，或带发布回执"。

### 4.3 可见性与谓词过滤（C0 共享层，见第 10 节）

- 暂存快照对列表/详情/行/报告/比较/EXPORT/HISTORY 均不可见；检索按 NOT_FOUND。
- 谓词在 **Python 侧逐条判断**：`qualification.get("provisional") is True` 且
  无 `snapshot_published` 回执 → 暂存。**不依赖 ORM JSON 键缺失语义**：
  SQLite + Django 5.2 下 `qualification` JSON 缺 `provisional` 键时取值为 NULL，
  旧行/夹具快照缺键时一律视为正式。
- `list_snapshots` 先取出全部匹配快照再 Python 过滤，`total` 与过滤后列表长度一致，
  分页切片与 total 对齐；`get_snapshot / get_rows / get_report / compare_snapshots`
  走同一谓词。

## 5. CollectionRun 绑定隔离（FIX-03 / FIX-09）

- 首次 COLLECT 经共享工厂 `analysis/services/collection_runs.create_collection_run`
  创建 CollectionRun：Repository 身份规整为小写 slug、Profile/窗口校验，初始化
  `api_version=REST_API_VERSION`、`protocol_hash=_protocol_hash()`、
  `config_summary=_config_summary(...)`；collect 命令与 RealAdapter 共用同一工厂，
  避免协议/配置摘要漂移。
- 恢复校验复用共享 `validate_resume_run`（仓库/Profile/窗口/API 版本/配置摘要/
  协议版本/可恢复状态）；命令侧包成 CommandError，适配器侧包成
  `COLLECT_BINDING_MISMATCH`。
- 绑定身份写入步骤上下文/`upstream_ids`：仓库 slug、`window_start`、`window_end`、
  `profile`、`protocol_hash`、`config_summary`、`collection_run_id`。
- **绑定即时持久化**：CollectionRun 创建后立即经 `_flush_context_to_step` 把绑定
  落库到当前 RUNNING 步骤行；进程崩溃 / `RATE_LIMITED` / `FAILED` 后恢复可从步骤
  记录读回同一 `collection_run_id`，重试只走绑定恢复路径，不新建第二条运行。
- **禁止**按 `repository + state__in` 推断"最近一次未完成运行"来恢复；重试/恢复
  只读取本任务绑定的 CollectionRun。
- 恢复前逐项校验绑定身份与任务完全一致：仓库、窗口、Profile、`protocol_hash`、
  `config_summary`（若绑定记录非空）；任一不一致抛 `COLLECT_BINDING_MISMATCH`。
  语义明确：`SUCCESS` 但 `protocol_hash` 为空视为数据不完整，按不可恢复拒绝。
- 可恢复复用的采集运行状态：`PENDING / RUNNING / WAITING_RATE_LIMIT / PAUSED /
  PARTIAL / SUCCESS`；`FAILED / CANCELLED` 为终止态，绑定到此运行不可恢复。

## 6. 上下文持久化与跨进程恢复（FIX-04）

### 6.1 持久化载体

- 既有模型字段承载：`PipelineStep.upstream_ids`（JSON，default dict）为唯一上下文
  持久化载体；`output_digest` 存本阶段输出摘要。
- 持久化内容为 `{extra, upstream_ids, outputs, digests, snapshot_id}`；步骤成功时
  **先** `set_output` 再持久化，落库上下文含本阶段 outputs 与快照引用；恢复时按
  `snapshot_id`（或 `upstream_ids["STAGE_SNAPSHOT"]["snapshot_id"]`）补载快照行。
- 复用前真实校验（`_verify_stage_inputs`）：阶段成功时把标准产物清单
  （`ctx.extra["artifacts"][stage]`：root + 每个文件的相对路径/字节数/SHA-256，
  以及运行身份/规则版本/锚点）随上下文落库；恢复复用前逐项核对——
  - 目录存在；清单内每个文件存在、字节数与 SHA-256 一致；实际文件集合与清单完全
    一致（多/少文件都判损坏）；改内容（保留文件）同样被摘要检出；
  - FREEZE：回执文件存在且 sha256 与记录相符；回执缺失但绑定运行已终态、用共享只读
    序列化重导出的回执 sha256 与清单一致时，写回回执并视为完好（只读重导出恢复）；
    重导出不符则判损坏；
  - STAGE_SNAPSHOT / VALIDATE / PUBLISH：快照行存在且全部 Artifact 的 sha256 校验通过；
  - HISTORY：历史产物已登记；EXPORT：bundle 文件存在且 sha256 与输出摘要相符。
  目录/产物从未建立视为桩内联步骤，不阻断；任一校验异常按不完好处理，从该阶段起重跑，
  不带着空/坏上下文继续。清单只存于 `extra`，不进入输入摘要，避免恢复后摘要漂移。
- 输入摘要排除本阶段自身写入的 upstream 记录（属于产物，不计入输入），避免恢复后
  摘要与首次执行（阶段执行前计算）不一致而误判重跑。
- 已 SUCCESS 的任务重复执行：bundle 已登记则跳过追加，不重复登记 Artifact；
  `_finish_success` 从恢复后的上下文/持久化记录补齐 `job.snapshot` 与 bundle 结果。

### 6.2 跨进程测试结构

- 真实跨进程由 `tests/f08_runner.py`（独立 OS 进程入口）+ `tests/f08_offline.py`
  （离线适配器）实现：runner 覆盖临时 SQLite 文件路径并 `migrate`，三模式
  `seed / worker / inspect`；worker 内先 `recover_interrupted()`，
  失联/失败/部分任务经 `retry` 恢复，再 `execute_job`。
- 故障钩子环境变量 `PYREPO_FAIL_AFTER_STAGE=<stage>`：指定阶段成功后
  `os._exit(137)`；**生产默认关闭**（不设置该变量即无此行为）。
- 测试内租约默认 120 秒；测试环境可设 `PYREPO_JOB_LEASE_SECONDS=1` 让过期租约
  即时回收，避免恢复步骤被未过期租约挡住。

### 6.3 未预期异常落 FAILED 终态（FIX-12）

- 除 `StageFailure` 外，阶段执行期间的任意异常（RuntimeError/TypeError/DB 错误等）
  由 `execute_job` 兜底捕获：当前步骤置 FAILED、`error_code="UNEXPECTED_ERROR"`；
  任务置 FAILED、`stage` 记录当前阶段、`finished=now`、清空 `lease_owner` 与
  `retry_at`；错误文本脱敏为 `类型名: 消息`（≤300 字符，不含 traceback/绝对路径/Token）。
- 循环外/收尾阶段的意外异常由外层 try 兜底，同样落 FAILED；异常不抛给 worker，
  worker 继续处理下一个任务。

### 6.4 心跳续租与租约保护（FIX-13 / F08.3 BUG-02）

- 阶段执行期间由后台 `_LeaseKeeper` 线程按 `PYREPO_JOB_HEARTBEAT_SECONDS` 周期
  条件续租：仅当 `state="RUNNING" AND lease_owner=<自己>` 时刷新心跳；影响 0 行
  视为租约丢失。线程内独立关闭旧连接，异常不影响主线程。
- **以实际租约持有关系判断写入权限（F08.3 FIX-16）**：每次领取用
  `new_lease_token()` 生成独立令牌存入既有 `lease_owner` 字段（不新增字段/迁移）；
  `execute_job` 先通过 `_acquire_execution_lease` 原子取得/确认租约，再按
  `owner` 校验各阶段。旧实现 `claimed = job.state in ("QUEUED","WAITING_RATE_LIMIT")`
  在 `claim_next()` 领取后 DB 已是 RUNNING 会误判为 False、跳过租约检查，已移除。
- 阶段开始前/结束后、步骤完成（`_complete_step`）、阶段失败/限流
  （`_handle_stage_failure`）、未预期异常（`_handle_unexpected_failure`）、最终
  SUCCESS（`_finish_success`）全部先条件续租再写库；任务状态写入一律使用
  `filter(pk=..., state="RUNNING", lease_owner=<自己>).update(...)` 并检查受影响
  行数，影响 0 行即停止。
- 租约丢失后旧 Worker 立即停止：不写步骤/终态（SUCCESS、PARTIAL、FAILED 均不写）、
  不覆盖新 Worker 的 `RUNNING` 与 `lease_owner`；`RealAdapter` 在阶段入口、HISTORY
  调用前、`_register_provisional` 创建快照及发布 section 前、`run_publish` 原子
  事务内均调用 `_ensure_lease`，租约失效抛 `LEASE_LOST`，因此不会发布快照/PUBLISH、
  不会登记 bundle/Artifact；EXPORT 的 bundle 登记与最终 SUCCESS 写入位于同一受保护
  事务。
- `recover_interrupted` 只回收心跳早于租约阈值的 RUNNING 任务（条件 UPDATE，影响
  1 行才把 RUNNING 步骤标 INTERRUPTED，避免覆盖刚续租任务）；心跳新鲜的不被误杀；
  `claim_next` 仍不可领取 RUNNING 任务。

### 6.5 TRACE 产物损坏/目录丢失只读重导出（F08.3 BUG-01 / FIX-15）

保留 F03 既有 `TraceRun` SUCCESS 只读保护（`TraceContext.begin` 对已有 SUCCESS 抛
`[TRACE_RUN_READONLY]`，不取消）。恢复校验（FIX-10）发现 TRACE 产物摘要不一致或
目录丢失时，pipeline 不复用该步骤并路由到 `RealAdapter.run_trace`；真实业务路径
（未注入离线 trace 协作者）检测到既有 SUCCESS `TraceRun` 后走
`_reexport_trace_readonly`：

| 恢复场景 | 行为 |
|---|---|
| TraceRun SUCCESS 且 CSV/产物完整 | 直接复用，不重算、不重导出 |
| TraceRun SUCCESS 但 CSV/产物内容损坏 | 从已冻结 DB 结果经 `core.trace_report.export_from_db()` 只读重导出到新目录；不新建 TraceRun、不重跑采集/关联/落地/分级 |
| TraceRun SUCCESS 但整个 TRACE 目录丢失 | 新建目录并重新导出；文件集合与原产物清单完全一致 |
| TraceRun 未成功 | 按既有业务规则（`TraceContext` 正常链路）恢复 |
| 冻结输入发生漂移 | 拒绝恢复（`TRACE_INPUT`），要求新建任务 |

- 重导出前校验：`TraceRun.state=="SUCCESS"`、采集运行一致、规则版本/模式、
  冻结锚点、上游回执摘要与 `manifest_sha256`、证据清单摘要；清单文件存在时逐字节
  校验摘要，缺失时从 DB 只读重建并核对摘要；随后 `FrozenCollection.validate()`
  复核回执与当前 DB 一致及审计页可回放，漂移即拒绝。
- 重导出后扫描新目录，与原产物清单逐文件比对 `(bytes, sha256)`；不一致删除新目录
  并拒绝恢复；成功产物集合与摘要来源与原始一次性导出一致。

### 6.6 HISTORY 最终发布租约保护（F08.4 BUG-03）

- `analysis.services.history.generate_history(..., lease_guard=None)` 将历史分析
  计算与最终发布分离：先完成 Git 历史遍历、指标计算与 CSV/JSON 生成到 staging；
  仅在最终发布事务内调用可选 `lease_guard` 回调（独立 CLI 与既有调用默认 None，
  不受影响）。
- pipeline 执行 HISTORY 时由 `RunContext.lease_guard` 传入租约回调：
  `transaction.atomic()` 内先条件续租；返回 False 则抛 `GatewayError("LEASE_LOST")`，
  staging 在 finally 中清理，**不调用 `storage.publish_section`、不登记任何
  `history_*` Artifact、不写发布状态**；adapter 转为 `StageFailure("LEASE_LOST")`，
  pipeline 立即停止，不覆盖新 Worker 的 `RUNNING`/`lease_owner`。
- 租约仍属于自己时，`next_revision` 与 `publish_section`（5 条历史 Artifact）在
  同一事务内完成；其他阶段 Artifact 登记仍由 FIX-16 的 `_register_provisional` /
  `run_publish` 租约守卫覆盖。

## 7. anchor 全流程贯穿（FIX-05）

- FREEZE：冻结 `anchor_sha` 写入 `ctx.extra["anchor_sha"]`，贯穿后续所有阶段。
- TRACE：构造 `TraceContext` 时显式传 `git_anchor`；不从新 HEAD 反推。
- CHANGES：anchor 经 `trace_run.git_anchor` 传递。
- HISTORY：调用 `generate_history` 之前，先用
  `git -C <git_path> cat-file -t <anchor_sha>` 核实锚点对象**真实存在**；
  `rev-parse --verify` 只校验语法、不校验对象是否存在，不能替代此步。
  锚点对象不存在或核实失败 → `ANCHOR_MISMATCH`。
- STAGE_SNAPSHOT：快照 `git_anchor_sha` 取自冻结上下文（trace 摘要兜底）。
- VALIDATE：比对快照 anchor 与 trace/changes/research/history 各区块摘要中的
  anchor；任一不一致 → `ANCHOR_MISMATCH`。
- PUBLISH：回执 Artifact 携带快照 anchor。
- 边界行为：锚点与 HEAD 不一致仅在锚点对象缺失时报 `ANCHOR_MISMATCH`；
  FREEZE 之后推进 HEAD 不改变已冻结锚点（有离线测试覆盖）。

## 8. Worker 运行

### 8.1 启动命令

```powershell
# 常驻轮询（空闲间隔 = 心跳秒数）
python manage.py pipeline_worker

# 处理完当前可领取任务后退出（批处理/调试）
python manage.py pipeline_worker --once

# 指定空闲轮询间隔（秒）与本次最多处理任务数
python manage.py pipeline_worker --interval 5 --max-jobs 10

# 指定租约令牌前缀（实际每次领取生成独立令牌 <前缀>#<随机12位>；默认 主机名:PID）
python manage.py pipeline_worker --lease-owner worker-a
```

### 8.2 租约、心跳与恢复

| 配置 | 环境变量 | 默认 | 说明 |
|---|---|---|---|
| 心跳间隔 | `PYREPO_JOB_HEARTBEAT_SECONDS` | 15 | 阶段推进时刷新 `heartbeat` |
| 租约过期 | `PYREPO_JOB_LEASE_SECONDS` | 120 | `heartbeat` 早于该期限视为失联 |

- 领取采用条件更新（`state=QUEUED/WAITING_RATE_LIMIT` 且 `retry_at` 到期），
  写入租约令牌；不依赖 `select_for_update` 单点保证。
- 启动时先 `recover_interrupted()`：心跳过期的 RUNNING 任务标记 INTERRUPTED，
  其 RUNNING 步骤标记 INTERRUPTED。
- 网络与 Git 操作不持有写事务；旧 worker 恢复后必须核对租约再写入或发布。
- 单进程本地队列 + SQLite；**未引入 Redis/Celery**。Web 请求只入队、读进度或下载
  已验证文件，不阻塞。

### 8.3 中断恢复操作步骤

1. 重启 worker：启动即自动回收过期租约，失联任务转 INTERRUPTED。
2. 在任务详情页确认失败阶段与脱敏错误；必要时经 `retry(job_id, request_id)` 重入。
3. 重试后从最后一个成功阶段恢复；已验证步骤按 `input_digest` 与上下文摘要复用，
   不无条件重算。
4. 上游漂移（版本/锚点/上游 ID/摘要不一致）返回 `INPUT_DRIFT`，需新建任务。

## 9. 导出与离线校验

### 9.1 导出交付包

```powershell
# 默认输出 var/exports/<snapshot_uuid>.zip
python manage.py export_snapshot <snapshot_uuid>

# 指定输出路径
python manage.py export_snapshot <snapshot_uuid> --output var/exports/demo.zip
```

- 只从**已发布快照**构建；原 `var/trace`、`var/f04`、`var/f05` 目录不被修改。
- 产物以只追加 Artifact 登记：`section="bundle"`、`kind="report_bundle"`、
  `revision` 递增，不回写旧包。
- 目标文件已存在时拒绝覆盖（`TARGET_EXISTS`）。
- 资格沿用 F05 原始判定；导出与 API 不提升 `main_statistics_allowed`。

### 9.2 离线校验与独立复算

```powershell
# 流式校验：路径安全 / 清单覆盖 / 大小 / SHA-256（不解压到工作区）
python manage.py verify_bundle var/exports/demo.zip

# 校验通过后独立复算包内统计并与 manifest 比对（不依赖数据库）
python manage.py verify_bundle var/exports/demo.zip --recompute
```

退出码：校验通过 `0`；任一失败 `1`，stderr 打印 `[CODE] 消息`。
`recompute_summary` 先完整 `verify_bundle`（保留全部 SHA-256/路径/泄漏校验），
再从包内 CSV/JSON 独立复算并比对 `manifest.statistics`；任一不一致抛
`BundleVerifyError("STATISTICS_MISMATCH", 字段 + 两值)`，命令退出 1 并打印
`[STATISTICS_MISMATCH]`。

### 9.3 独立复算的六项口径（FIX-06）

复算直接读取包内 CSV/JSON，不重写判定公式；列名与 F03/F04/F05/F06 夹具对齐。

1. **RQ1 严格标签覆盖**（`research/rq1_issues.csv`）：`sample_set=="STRICT_LABEL"`；
   `denominator`=严格样本行数；`numerator`=`has_a_edge=="yes"` 计数；
   `coverage=round(numerator/denominator, 4)`（denominator=0 → None）。
2. **RQ2 文件有效率**（`research/file_metrics.csv`）：四个指标
   `before_max_block_cc / before_max_function_cc / before_loc / before_sloc`；
   `n_total`=行数；`n_valid`=非空行数；`n_missing=n_total-n_valid`；
   `validity_rate=round(n_valid/n_total, 4)`（n_total=0 → None）。
3. **RQ3 配对数**（`research/function_pairs.csv`）：`paired_cc=="yes"` 且
   `delta_cc` 非空 → `n_pairs`。
4. **月度提交**（`history/commits.csv`）：按月计数 + 合计；与
   `history/months.csv` 的 `commits` 列、`history.json` totals.commits 交叉核对，
   月度不符按 `STATISTICS_MISMATCH` 报错。
5. **生产 churn**（`history/touches.csv`）：非 binary 行 `added+deleted` 求和
   对照 `history_totals.text_churn`；`commits / touches / added / deleted`
   同步比对。
6. **每百次落地 Bug 提交数**（严格口径）：
   - `research/pr_samples.csv`：`classification=="BUG_FIX"` 且
     `classification_source=="LABEL"` 且 `exclusion_reason` 为空 → 候选 PR 集；
   - ∩ `trace/edges.csv`：`grade=="A"` 且 `revoked!="yes"`；
   - ∩ `trace/landings.csv`：`scope_status=="CONFIRMED"`，取 `landed_commits`
     在窗口内去重；
   - 分母 = history 落地提交数（commits 合计）；`value=round(100*numerator/denominator, 2)`。

兼容性规则：旧包 `manifest.statistics` 缺某字段时仅比对存在字段；包内缺少复算
所需 CSV/区块（无法复算对应统计）同样按 `STATISTICS_MISMATCH` 报错。

### 9.4 Run7 副本复算记录

在 `var/tmp/qwerty_f06_copy.sqlite3` 副本 DB 与离线快照目录上独立复算
（快照 `b4b2002b-d166-4f80-8855-0db803133bd5`，encode/httpx，
anchor `e347fb5e93b91f7cf63a575f595f33db8d90fe20`）：

- 严格 Bug：`numerator=5 / denominator=143 / value=3.50`（PR [721, 758, 763, 780, 995]），
  与 F06 FIX-02 严格主指标一致。
- totals：143 commits / 488 touches / 6213 added / 6022 deleted / 12235 churn，
  与 history.json 一致；RQ1 8/32=0.25，RQ3 n_pairs=9。
- 旧 manifest 的 Bug 指标 `value=7.0`（10/143，关键词回退混合口径）触发
  `STATISTICS_MISMATCH`，属旧快照未刷新的预期行为；F06 诊断块
  `metrics.bugs_per_100_landings_keyword_fallback_diagnostic`
  （`value=6.99, numerator=10, denominator=143`）仅展示，不参与严格口径比对。

### 9.5 bundle-1 包结构

```
README.md            交付说明、来源、离线复算与隐私声明
report.md            人读报告：资格、RQ1/RQ2/RQ3、计数、排除与缺失
dictionary.md        字段与指标字典
manifest.json        清单（见 9.6）
trace/               关联边 / 落地 / 排除表（F03 登记产物副本）
changes/             PR / 文件 / 函数表（F04 登记产物副本）
research/            F05 六项数据集与摘要
history/             F06 历史版本（缺失时显式标注，不宣称完整历史）
comparison/          跨仓比较产物（若快照登记过）
```

确定性规则：UTF-8、LF、条目按路径排序、固定 ZIP 时间戳（1980-01-01）与 0644
权限；相同输入重复构建字节一致。

### 9.6 manifest.json 字段

| 字段 | 内容 |
|---|---|
| `schema` | 固定 `bundle-1` |
| `source` | 快照 ID、仓库、UTC 窗口、Git 锚点、来源、上游运行 ID、规则版本、资格 |
| `available_sections` / `missing_sections` | 已有 / 缺失区块 |
| `exclusions` | 样本排除清单（单位、键、原因） |
| `statistics` | 离线复算最小数据：RQ1 严格标签覆盖、RQ2 文件有效率、RQ3 配对数、记录计数、F06 总量、严格 Bug 指标 |
| `files[]` | 每文件 `path / section / kind / bytes / sha256`（清单本身排除在 files 外） |
| `digest` | `files` 清单的规范摘要（复算核对用） |

### 9.7 安全规则

- ZIP 内路径拒绝绝对路径、盘符、`..` 父目录段、反斜杠；拒绝重复条目、符号链接；
  单文件超过 100 MB 拒绝。
- 包内禁止 Token、原始 API 响应、数据库内容、绝对路径、不必要个人信息；
  构建与校验两端做 Token / 绝对路径扫描。
- CSV 单元格以 `= + - @` 开头时前缀单引号，防电子表格公式注入；负数指标仍为数值。
- 校验只证明包内一致性；不替代上游签名。

## 10. C0 共享层最小改动清单

本轮对 C0 共享层的改动仅限网关可见性语义；`readers.py`、`rows.py` 未改。

### 10.1 `analysis/services/gateway.py`

- 新增模块级 `_is_provisional(snap)`：回执感知谓词。
  `qualification.get("provisional") is not True` → 正式；
  `provisional=True` 且无 `snapshot_published` 回执 Artifact → 暂存。
- `list_snapshots`：ORM 查询后在 Python 侧逐条过滤（移除按
  `qualification__provisional=True` 的 `exclude`）；`total` = 过滤后列表长度，
  分页切片与 total 一致；旧行/夹具快照缺 `provisional` 键视为正式。
- `_get_snapshot`：暂存快照抛 `NOT_FOUND`；`get_snapshot / get_rows / get_report`
  经此入口；`compare_snapshots` 逐 ID 做暂存检查，命中抛 `NOT_FOUND`。

### 10.2 `analysis/services/fake_gateway.py`

- 新增 `_provisional: set[str]` 与 `mark_provisional(snapshot_id)`；
  `_record` 命中暂存按缺失返回；`list` 过滤暂存；`compare` 拒绝暂存，
  与 RealGateway 同语义。

### 10.3 约束

- 未改 `analysis/models.py`、迁移（最新 0011）、`config/*`、`core/history_*`、
  `analysis/services/history.py`、`analysis/services/compare.py`、
  `analysis/web/**`、templates、static；未新增业务模块与模型字段。

## 11. 错误码

| code | 场景 | HTTP 映射 |
|---|---|---|
| `INVALID_PARAM` | 参数非法（仓库/窗口/profile/kind/目录等） | 400 |
| `INVALID_UUID` | 任务/快照/产物 ID 不是合法 UUID | 400 |
| `NOT_FOUND` | 任务/快照/产物不存在，或快照暂存中不可用 | 404 |
| `CONFLICT` | 幂等键冲突、终态/不可重试状态重试 | 409 |
| `RATE_LIMITED` | 触发 GitHub 限流（任务转 WAITING_RATE_LIMIT） | 429 |
| `INPUT_DRIFT` | 上游版本/锚点/摘要漂移，要求新任务 | 409 |
| `COLLECT_BINDING_MISMATCH` | 恢复时绑定的采集运行身份（仓库/窗口/Profile/协议哈希/配置）不一致，或采集运行已终止 | 409 |
| `ANCHOR_MISMATCH` | 锚点对象不存在/不可核实，或阶段间、区块间锚点不一致 | 409 |
| `VALIDATE_FAILED` | 转正复核不通过：产物缺失/损坏、区块缺失、清单摘要与磁盘不一致、资格异常 | 500 |
| `HISTORY_MISSING` | 快照缺少 F06 历史产物 | 409 |
| `SNAPSHOT_INPUT_MISSING` | STAGE_SNAPSHOT 缺少上游产物目录或无可登记产物计划 | 500 |
| `HISTORY_INPUT_MISSING` | HISTORY 缺少快照 ID（ANALYZE 缺 STAGE_SNAPSHOT 上游；独立任务缺 job.snapshot_id） | 500 |
| `PUBLISH_FAILED` | 缺少暂存快照 ID，或暂存快照不存在 | 500 |
| `EXPORT_INPUT_MISSING` | EXPORT 缺少快照 ID | 500 |
| `EVIDENCE_INPUT_MISSING` | EVIDENCE 缺少上游采集运行 ID | 500 |
| `STAGE_UNKNOWN` | 适配器收到未知阶段名 | 500 |
| `PREPARE_FAILED` / `COLLECT_FAILED` / `TRACE_INPUT` / `CHANGE_INPUT` / `REPORT_INPUT` | 阶段失败（脱敏）；F08.3 中 TRACE 只读重导出检测到冻结输入漂移或重导出产物清单不一致时也以 `TRACE_INPUT` 拒绝恢复 | 500 |
| `LEASE_LOST` | 租约被回收/其他 Worker 接管，旧 Worker 立即停止，不写步骤/终态、不发布快照、不登记 bundle/Artifact（FIX-16）；F08.4 起 HISTORY 最终发布事务内复核租约，失租则放弃登记 `history_*` 产物（内部错误码） | —（不外露） |
| `UNEXPECTED_ERROR` | 阶段执行期间未预期异常（非 StageFailure）由 `execute_job` 兜底落 FAILED（FIX-12，任务 `error_code`） | 500 |
| `TARGET_EXISTS` | 导出目标已存在，拒绝覆盖 | 409 |
| `MANIFEST_MISSING` / `MANIFEST_INVALID` / `MANIFEST_SCHEMA` | 包清单缺失/非法/版本不符 | 1（校验） |
| `ABSOLUTE_PATH` / `PATH_TRAVERSAL` / `DUPLICATE_ENTRY` / `SYMLINK_ENTRY` | 包条目路径/结构非法 | 1 |
| `UNLISTED_FILE` / `SIZE_MISMATCH` / `DIGEST_MISMATCH` / `FILE_TOO_LARGE` | 清单覆盖/大小/摘要/超限不符 | 1 |
| `LEAKED_SECRET` / `LEAKED_ABS_PATH` | 包内命中 Token 形态或绝对路径 | 1 |
| `BAD_ZIP` | ZIP 结构损坏/无法解压 | 1 |
| `STATISTICS_MISMATCH` | 包内独立复算与 manifest 统计不一致（含缺必要产物无法复算） | 1（校验） |

## 12. 离线测试与演示

### 12.1 环境重定向

测试与子进程必须把下列目录重定向到临时目录，结束后不遗留仓库根 UUID 目录：

| 环境变量 | 用途 |
|---|---|
| `PYREPO_SNAPSHOT_DIR` | 快照受控产物目录 |
| `PYREPO_WORKSPACE_DIR` | 流水线工作区（阶段产物目录） |
| `PYREPO_RAW_PAYLOAD_DIR` | 原始 API 响应存储（conftest autouse 重定向到 tmp_path） |
| `PYREPO_JOB_HEARTBEAT_SECONDS` / `PYREPO_JOB_LEASE_SECONDS` | 心跳/租约秒数（测试可调小） |
| `PYREPO_FAIL_AFTER_STAGE` | 跨进程测试故障钩子；生产不设置 |

### 12.2 离线适配器边界注入（FIX-07）

- `RealAdapter` 构造函数可注入边界协作者，默认即现有真实 core 实现，无参
  `RealAdapter()` 行为不变。注入槽位：`fetch_repo / collect_repo / evidence_client /
  evidence_collector_factory / receipt_builder / trace_context_factory / trace_actions /
  change_actions / report_runner / history_fn`。各 `run_*` 方法保留全部控制逻辑
  （创建/绑定/恢复校验、ctx.extra/upstream_ids 写入、anchor 读取与传递、guard 检查、
  digest 计算、暂存/复核/发布），只把真正的外部动作委托给注入协作者。
- `tests/f08_offline.py`：提供离线协作者集合，经 `build_offline_adapter()` 返回
  `_OfflineRealAdapter(RealAdapter)`。本地临时 git 仓库幂等初始化；夹具区块复制并
  盖章冻结 anchor；桩化采集/证据、离线 TRACE/CHANGES/REPORT 产物生成；HISTORY 由
  `offline_generate_history` 写入夹具历史区块（锚点盖章），替代 F06 在线遍历，
  真实 F06 接口签名保持不变。
- `tests/f08_runner.py` 同步使用 `build_offline_adapter()`；独立 OS 进程入口，
  seed/worker/inspect 三模式；覆盖临时 DB 并 migrate；worker 内回收失联租约、
  重试恢复、执行任务；inspect 输出各 run id 与运行表计数，供跨进程断言。
- e2e 使用注入离线协作者的 RealAdapter 跑完 11 阶段；断言真实代码路径被走到：
  TRACE 上下文收到冻结 SHA（不重解析 HEAD）、COLLECT 协作者收到绑定运行、重试/恢复
  未新建第二条 CollectionRun/TraceRun、`adapter.calls` 覆盖全部 11 阶段。
- 离线替身复用 F01–F05 既有 core 判定口径与夹具，不重写公式；TraceRun/
  ChangeAnalysisRun 自然键唯一约束下 get_or_create 复用而非 create。

### 12.2.1 FIX-11 真实业务离线集成（`tests/test_f08_integration_real.py`）

与 12.2 的"离线协作者"不同，FIX-11 用例**不注入任何业务协作者**，只替换两处外部边界：

- `github_client`：替代 GitHub HTTP（REST/GraphQL），返回固定的离线 JSON 响应
  （仓库/Issue/PR/时间线/PR Commits/Compare/GraphQL merge SHA 与三路关闭证据）；
- `fetch_repo`：替代克隆远端 Git，指向临时目录中真实构造的本地仓库
  （含双父普通合并提交 `base → feat → merge`，提交时间落在窗口内）。

用例开头显式断言 `RealAdapter` 的 `_collect_repo / _evidence_* / _receipt_builder /
_trace_context_factory / _trace_actions / _change_actions / _report_runner /
_history_fn` 全部为默认（None / 空），随后经 `pipeline.execute_job` 跑完 11 阶段并断言：

1. F02 真实采集器 + F02.2 真实 `ClosingEvidenceCollector`：`CollectionRun=SUCCESS`、
   四项 coverage 全 true、merge SHA/声明提交数/Compare 完整、3 条可用 GraphQL 关闭证据、
   审计页原始响应 `raw_payloads.verify` 全部可回放；
2. 共享 CollectionRun 工厂/回执序列化（FIX-08/FIX-09）：`protocol_hash =
   _protocol_hash()`，`run_freeze` 写盘字节即摘要输入字节；
3. F03 真实关联：`TraceRun=SUCCESS`、`IssuePREdge` 为 A 级 `BUG_FIX`、
   `Landing` 为 `MERGE`/`CONFIRMED` 且 `landed_commits=[merge_sha]`；
4. F04 真实 AST/Radon：`ChangeSet` 命中 PR #1 / Issue #1，`src/calc.py` 为
   `PRODUCTION/MODIFIED/OK`，生产函数变更计数 ≥1；
5. F05 真实研究报告：`pr_samples.csv` 仅 1 行且 `BUG_FIX / LABEL / 无排除`；
6. F06 真实历史（`analysis.services.history.generate_history`，不走离线替身）：
   窗口内第一父提交 2 条，严格 Bug 指标 `strict_bug_prs=[1]`、`1/2=50.0`、`available=true`；
7. 暂存→转正：`PUBLISH` 后非暂存、网关列表可见、`meta.repo` 与 `meta.git_anchor_sha`
   吻合、四区块齐全；
8. 独立 `EXPORT` 任务用无参 `RealAdapter()` 构建 bundle，`verify_bundle --recompute`
   退出 0，独立复算 `history_totals.commits=2`、`bugs=1/2=50.0`，与 manifest 一致。

> FIX-11 实测暴露并顺带修复一处真实缺陷：真实 F02 回执快照包含 `window/started_at`
> 等 `datetime`，`run_freeze` 将其原样放入 `StageResult.outputs` 导致步骤上下文写入
> JSONField 时报 `TypeError: Object of type datetime is not JSON serializable`；现对
> `receipt_public` 按回执序列化同一 `default=str` 口径做 JSON 归一化后再持久化。

### 12.2.2 F08.3 异常恢复专项（FIX-15 / FIX-16，`tests/test_f08_recovery.py`）

- **FIX-15（BUG-01，TRACE 产物损坏/目录丢失恢复）**：真实业务离线集成环境（仅替换
  GitHub HTTP 与远端 Git 边界）先跑到 TRACE SUCCESS 并在 CHANGES 阶段中断，随后：
  TEST-01 修改 `edges.csv` 内容、TEST-02 删除整个 TRACE 目录、漂移用例改写冻结
  `IssueSnapshot.title` 后分别 `jobs.retry` 重试。前两者断言恢复成功、仅 1 条
  `TraceRun`、无第二条记录、新目录文件清单与原始清单逐文件 `(bytes, sha256)` 完全
  一致、CSV 内容恢复为原始字节、最终快照已发布且网关可见；漂移用例断言任务
  `FAILED / TRACE_INPUT`，错误含“漂移/拒绝恢复”，`TraceRun` 保持唯一且 SUCCESS，
  不产生快照。
- **FIX-16（BUG-02，租约接管后旧 Worker 禁止写入）**：真实 `claim_next` 领取 →
  `execute_job` 全路径测试：TEST-03 在 TRACE 阶段执行后把租约经
  `recover_interrupted → jobs.retry → claim_next("worker-b#lease")` 转移给 B，A 返回
  后 DB 保持 B 的 `RUNNING`/`lease_owner`，不写 SUCCESS、不推进后续阶段；补充 A
  抛 `StageFailure` 也不写 FAILED（步骤保持 `INTERRUPTED`）。TEST-04 在 PUBLISH 前
  转移租约，断言不产生 `snapshot_published` 回执、快照仍 provisional、网关不可见；
  另补 EXPORT 后租约失效不登记 bundle Artifact、不落 SUCCESS。

### 12.2.3 F08.4 历史发布租约保护（BUG-03，`tests/test_f08_recovery.py`）

`test_history_mid_takeover_blocks_artifact_publish` 在真实业务离线集成环境中：
Worker A `claim_next` 领取后执行 ANALYZE 到 HISTORY；通过 monkeypatch 真实
`history_git.list_first_parent` 在历史分析执行中触发租约过期回收 → `jobs.retry`
→ Worker B `claim_next` 接管；A 继续完成计算并生成 staging 后，在最终发布事务内
租约校验失败，断言不新增任何 `history_*` Artifact、不写发布状态、任务保持 B 的
`RUNNING`/`lease_owner`、staging 目录已清理；随后 B 接管重试正常完成，登记
`history_summary / history_commits / history_touches / history_months /
history_hotspots` 5 条 Artifact，任务 SUCCESS 且快照转正可见（同时覆盖正常单
Worker HISTORY 登记成功的对照路径）。

### 12.3 测试文件与覆盖

| 文件 | 覆盖 |
|---|---|
| `test_f08_jobs.py` | 任务提交/幂等/复用/限流/状态与错误分类、EXPORT/HISTORY 拒暂存 |
| `test_f08_pipeline.py` | 编排、步骤复用、产物追加、上下文持久化读回、EXPORT 重复执行不重复登记 bundle、独立 HISTORY 任务 RealAdapter 路径、ANALYZE 缺 STAGE_SNAPSHOT 拒绝 |
| `test_f08_bindings.py` | 绑定窗口隔离、重试复用、profile/protocol_hash/config_summary 篡改拒绝、限流绑定即时落库与复用、上下文持久化、anchor 核实接受/拒绝、推进 HEAD 保持冻结 |
| `test_f08_bundle.py` | 构建/确定性/篡改/恶意包/注入/隐私/六项复算匹配与 STATISTICS_MISMATCH |
| `test_f08_commands.py` | pipeline_worker/export/verify_bundle 命令 |
| `test_f08_e2e.py` | 离线全链路发布可见、暂存隐藏、窗口隔离、推进 HEAD 锚点不变、子进程中断-恢复、全复用不重复 bundle、篡改 trace 摘要触发重跑 |
| `test_f08_fixes.py` | 共享回执序列化、CollectionRun 工厂/恢复校验、产物清单逐项校验（改内容/删文件/多文件）、未预期异常落 FAILED、心跳续租与租约丢失检测 |
| `test_f08_integration_real.py` | FIX-11：仅替换 GitHub HTTP 与远端 Git 边界的真实业务 11 阶段全链路（真实 F02/F03/F04/F05/F06 + 暂存发布 + 独立 EXPORT + `verify_bundle --recompute`） |
| `test_f08_recovery.py` | F08.3/F08.4：TEST-01 真实产物改内容只读重导出、TEST-02 TRACE 目录丢失重建、冻结输入漂移拒绝；TEST-03 租约抢占后旧 Worker 不写 SUCCESS/FAILED、TEST-04 PUBLISH 前失租约不发布、EXPORT 失租约不登记 bundle；HISTORY 分析中租约被接管不登记 history_* 产物（8 例） |

### 12.4 回归命令与结果（本轮）

```powershell
.\.venv\Scripts\python.exe -m pytest `
  tests/test_f08_jobs.py tests/test_f08_pipeline.py `
  tests/test_f08_bindings.py tests/test_f08_bundle.py `
  tests/test_f08_commands.py tests/test_f08_e2e.py `
  tests/test_f08_fixes.py tests/test_f08_integration_real.py `
  tests/test_f08_recovery.py -q
.\.venv\Scripts\python.exe -m pytest tests/test_c0_contracts.py -q
.\.venv\Scripts\python.exe -m pytest tests/test_f02_*.py tests/test_f03_*.py `
  tests/test_f04_*.py tests/test_f05_*.py tests/test_f06_*.py tests/test_f07_*.py -q
.\.venv\Scripts\python.exe manage.py check
.\.venv\Scripts\python.exe manage.py makemigrations --check --dry-run
.\.venv\Scripts\python.exe -m pytest -q
```

| 测试文件 / 套件 | 通过数 | 耗时 / 备注 |
|---|---:|---|
| `test_f08_jobs.py` | 24 | — |
| `test_f08_pipeline.py` | 15 | — |
| `test_f08_bindings.py` | 12 | — |
| `test_f08_bundle.py` | 24 | 1 个重复条目拒绝用例触发预期 UserWarning |
| `test_f08_commands.py` | 3 | — |
| `test_f08_e2e.py` | 7 | — |
| `test_f08_fixes.py` | 7 | — |
| `test_f08_integration_real.py` | 1 | FIX-11 真实业务离线集成；独立运行 11.65s |
| `test_f08_recovery.py` | 8 | F08.3/F08.4 BUG-01/02/03 + 漂移拒绝；独立运行 21.73s（含 integration_real 共 9 例） |
| **F08 合计** | **101** | 与 C0 合并门禁 73.76s |
| `test_c0_contracts.py` | 29 | 与 F08 合并门禁 73.76s |
| **F08+C0 门禁** | **130 passed, 1 warning** | 73.76s（复跑确认，忽略上次离线不完整日志） |
| F02–F07 回归 | 480 passed（F02–F03 255 passed, 3 deselected，89.27s；F04–F07 225 passed，103.55s） | 分两批前台执行，合计 192.82s |
| **全量回归** | **643 passed, 3 deselected, 1 warning** | 305.37s（含新增 F08.4 历史租约用例，共 8 例 recovery） |

`manage.py check`：System check identified no issues（0 silenced）。
`makemigrations --check --dry-run`：No changes detected。
1 个 warning 为 `test_f08_bundle.py::test_reject_duplicate_entry` 故意构造重复 ZIP 条目触发的 `zipfile` UserWarning，属预期。

## 13. 验收对应

| 交接项 | 覆盖 |
|---|---|
| J01 快照登记对账 | REGISTER 对接 `snapshots` 服务；既有目录只读，错误 ID/摘要/混搭目录拒绝（见 C0/F08.1 测试） |
| J02 采集证据可复现 | COLLECT/EVIDENCE/FREEZE 阶段适配既有核心函数；限流分类 `RATE_LIMITED` |
| J03 追踪-变更-报告链路 | TRACE/CHANGES/REPORT 阶段复用 `core.trace_*` / `core.change_*` / `core.research_report` |
| J04 历史版本可回放 | HISTORY 延迟调用 F06 真实 `generate_history`；已由 Run7 副本独立 HISTORY 任务（143 commits、严格 Bug 5/143=3.50）与 FIX-11 真实业务集成（2 commits、1/2=50.0）验证；EXPORT 用快照产物 + history 区块真实跑通 |
| J05 比较一致性 | comparison 区块按登记产物副本入包，列参与快照与协议 |
| J06 交付包可离线复算 | `verify_bundle` 流式校验；`--recompute` / `recompute_summary` 六项独立复算与 STATISTICS_MISMATCH |
| J07 任务轮询与接口 | jobs 字段与 FakeGateway 对齐；gateway 信封 `{"schema":"gateway-1","data":...}` 包裹 |

## 14. 未决事项与限制

- **真实联网全链路未测**：在线 ANALYZE（PREPARE→REPORT）的真实 GitHub Token 联网回放
  仍需在具备 Token 的环境补测。离线侧分两层验证：
  (a) FIX-11 `tests/test_f08_integration_real.py` **仅替换 GitHub HTTP 与远端 Git 两个外部边界**，
  真实 F02 采集器 + F02.2 ClosingEvidenceCollector + 共享回执 + 真实 F03/F04/F05/F06 core 业务
  贯穿 11 阶段，并完成暂存转正、独立 EXPORT 与 `verify_bundle --recompute`；
  (b) F07 离线演示与 e2e 仍使用离线协作者（夹具产物 + `offline_generate_history`）。
  两层测试内的 git 仓库都是本地临时仓库，不代表远端仓库状态；真实 GitHub 限流/重试的
  网络分支未在本次实跑（其分类逻辑由单测覆盖）。
- **Run7 复算口径**：3.50（5/143）是在 `var/tmp` 副本 DB 与离线快照目录上复算
  验证；原始运行 DB（`qwerty.sqlite3`、`var/trace*`、`var/f04`、`var/f05`）在
  当前环境只读，未在原始库上复算。
- **F06 接口约定**：`generate_history(snapshot_id, *, git_path="", write=True) ->
  dict`，返回含 `revision / reused / protocol_digest / history`；当前不接受
  anchor 入参。F08 在调用前用 `cat-file -t` 核实锚点对象，history 服务内部
  `check_repo` 再复核；若后续 F06 增加 anchor 形参，F08 可直接透传。
- 若后续需要在 PipelineJob/PipelineStep 增加字段（如阶段耗时、重试原因分类），
  需在共享层补迁移；本实现未修改 `analysis/models.py`。
- 「文件已发布但数据库未登记」的对账流程依赖登记服务的对账入口，当前未在 worker
  内自动执行；如需启动时对账，建议在共享层补只读核对命令。
- 既有快照目录（默认 `var/snapshots` 及 `var/tmp` 下历史验收副本）属既有数据，
  不得删除；F08 测试把 `PYREPO_SNAPSHOT_DIR` / `PYREPO_WORKSPACE_DIR` 重定向到
  `tmp_path`，运行前后不得在配置的快照根目录新增 UUID 目录。
- **F08.3 恢复边界**：TRACE 损坏恢复只从已冻结 DB 记录 + 本地 git 仓库只读重导出，
  不修复被篡改的旧目录（旧目录原样保留，新目录接管上下文）；若冻结输入漂移（如
  DB 已冻结快照表被改写），系统拒绝恢复并要求新建任务，不自动“修复”数据库。
- **F08.3 租约边界**：租约令牌沿用 `lease_owner` 字段存储，每次领取生成
  `<前缀>#<12位随机>`；单机 SQLite 下的条件 UPDATE 依赖数据库串行写，未覆盖多主机
  分布式锁/时钟漂移场景；租约被接管后旧 Worker 在下一个检查点（阶段结束、写库前、
  发布/登记前）立即停止，若外部协作者正在执行不可中断的长操作，其副作用可能延后
  到返回后才被拒绝，但不会写入任何 DB 状态或登记产物。
- **F08.4 HISTORY 租约边界**：历史分析期间租约丢失时，旧 Worker 可能已把 staging
  临时文件写到本地，但在最终发布事务内校验失败后立即清理且不登记任何 Artifact；
  若旧 Worker 在租约丢失前已完成发布，则 B 重试复用相同输入摘要的既有历史版本，
  不重复登记。单机 SQLite 事务串行写语义，不覆盖多主机分布式锁。
