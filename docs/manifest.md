# F02.1 Batch 5 交付清单

> 范围：B5-01 ~ B5-12（对齐《F02.1 Batch 4 最终代码审查报告》P0/P1 全部整改项）。
## 2026-12-16 收尾复核

[冻结设计 V1.2.1](F02-Design-V1.2.1.md) · [F03 工作计划](F03-plan.md)

本轮修订后离线 126 passed、3 deselected。Django check 及迁移漂移检查通过。0004_scope_event_identity 已应用，事件按目标和来源联合去重。旧快照无法追溯补回丢失的归属，正式实验使用新采集。新增 collection_manifest 导出与复核、Profile 分流、直采 HEAD 集合验证、缺总数拒绝、未知成员拒绝、GraphQL 身份冲突保护。命令拒绝对 SUCCESS 重采。PARTIAL 允许同配置恢复，恢复后须重新导出和核验清单。

独立匿名复测 githubtraining/hellogitworld 的 basic 续采通过（48.99 秒）。真实第一页提交后注入 RateLimited，再从数据库加载任务，检查下一页游标、终态和持久化数量。该测试不模拟进程崩溃或数据源漂移。另两项凭证联调未在本轮重跑。下文 §1–6 为 Batch 5 历史记录，原始数字未获得同 run 的可回放清单，不能当作本次验收统计。

**发布边界**　允许进入 F03.1 的只读适配和诊断开发。超过 250 条或集合不一致时，Compare 额外成员缺少独立全量验证，当前保留 UNVERIFIED，不提供自动 COMPLETE_RECOVERED。T86–90 仍需专项验证。没有经过清单校验、身份核实和人工抽检的数据不进入论文主实验。

> 约束遵守：未 commit / 未 push；Token 仅从环境变量读取，代码与测试均不打印、不落库任何凭证；旧表 qwerty / AnalysisRun 未改动；live 用例默认被 pytest 跳过（-m live 显式运行）。

## 1. 批次项与状态

| 项 | 内容 | 状态 |
|---|---|---|
| B5-01 | REST API 版本冻结 2026-03-10（唯一来源 `REST_API_VERSION`），GraphQL 不发送版本头；`/rate_limit` resources.core 解析；429/403 无 reset 时 core.reset 兜底 | 完成 |
| B5-02 | PR 声明提交数（GraphQL `commits.totalCount` → `declared_commit_count`）；250 条上限截断检测：声明 320 实际 250 → TRUNCATED；声明未知 → UNVERIFIED | 完成 |
| B5-03 | Compare 晋升门槛：分页截断 / 声明缺失 / 集合≠声明 / 集合≠API 自报 / HEAD 锚点 / BASE 锚点任一不满足 → UNVERIFIED，绝不标 COMPLETE | 完成 |
| B5-04 | 历史比较范围保护：HEAD_ANCESTOR_OF_BASE / IDENTICAL / UNKNOWN 视为无效范围（`historical_anchor_verified=False`），禁止晋升 | 完成 |
| B5-05 | Profile 语义：sample→population_complete=false；basic→evidence_complete=null；research→population+evidence 必需流全部已执行且无缺口；GraphQL merge SHA 为可选补采；WAITING_RATE_LIMIT 非终止态（不写负向 coverage） | 完成 |
| B5-06 | 每页业务数据 + CollectionPage + Checkpoint 单事务原子提交；断点恢复后从 DB 重建集合结算（不依赖本次内存） | 完成 |
| B5-07 | 403 分类：Remaining=0→主限额；Retry-After/响应体明示→二次限流；仅 X-RateLimit-Reset 不足为凭；headers 键统一小写 | 完成 |
| B5-08 | 时间线事件归属（target_kind/target_number）、时间语义（created_at→submitted_at→UNKNOWN，未知时间 NULL 不冒充）、410 Gone 独立识别并清续采点、无 id 事件确定性去重键 | 完成 |
| B5-09 | 原始响应按 SHA-256 落盘（`file:<hash>.bin`，原子写入、碰撞检测、回放校验）；Issue/PR 快照补齐 node_id/title/body/labels/created_at | 完成 |
| B5-10 | collect 命令：Profile/时区/反向窗口校验；--run-id 恢复校验仓库身份/Profile/窗口/API 版本/配置摘要/协议哈希 | 完成 |
| B5-11 | Mock 限流测试注入 `_sleep`，消除真实等待 | 完成 |
| B5-12 | 真实 API 回归（见 §4） | 见 §4 |

## 2. 修改与新增文件

- `core/github_client.py`：`REST_API_VERSION`、403 分类、410 Gone、`rate_limit()`/`_core_reset_fallback()`、`_UNSET` 兼容、`_sleep` 注入、next_url 大小写不敏感、瞬时网络故障（SSL EOF/连接重置/超时）与 5xx 指数退避重试（4xx 确定性失败立即抛出）
- `core/collector.py`：编排顺序改为 GraphQL 先行（声明数先于 PR Commits/Compare 结算）；逐页原子事务；B5-02~B5-06 结算与 Profile 语义；`PROTOCOL_VERSION="PyRepoInsight/F02.1/V1.2.1"`；`record_page` 幂等改为按逻辑页（run/stream/target_key/page_index）判重——重跑时网络重试次数变化（attempt 不同）不新增审计行，瞬时网络故障（status=0）与 5xx 重试不落限流审计页
- `core/raw_payloads.py`（新增）：原始响应落盘/回放/校验
- `analysis/models.py` + `analysis/migrations/0003_batch5_data_integrity.py`：增量迁移（qwerty 旧表未动）
- `analysis/management/commands/collect.py`：B5-10 校验与恢复语义
- `config/settings.py`：`PYREPO_RAW_PAYLOAD_DIR`（默认 `var/raw_payloads`，已入 .gitignore）
- `tests/conftest.py`（新增）：raw payload 目录重定向到 tmp_path
- `tests/test_f02_batch3.py` / `tests/test_f02_batch4.py`：按新语义更新
- `tests/test_f02_batch5.py`（新增）：B5-01~B5-10 的 28 项离线 Mock 用例
- `tests/test_f02_live.py`：B5 语义更新（声明数/历史锚点断言）

## 3. Mock 回归结果

- 全量：**118 passed, 3 deselected（live）**（含原 78 项语义更新后全绿；新增 4 项瞬时故障重试用例 + 2 项 record_page 幂等用例）
- `manage.py check`：0 issues
- `makemigrations --check`：No changes detected（模型与迁移一致）
- 迁移 0003 已应用到开发库 qwerty.sqlite3（纯增量字段）

## 4. 真实 API 联调记录（B5-12）

- API 版本头：GitHub 接受 `X-GitHub-Api-Version: 2026-03-10`（匿名 /rate_limit 实测 200，core {limit:60,...} 解析正确）
- 匿名模式（无 Token）：六流中 REST 流正常（2017 窗口下 pulls=9）；GraphQL 匿名触发二次限流 → 断言 WAITING_RATE_LIMIT、checkpoint 保留、同 run 重入续采语义成立（pages=5 checkpoints=3 不变）
- Token 有效性：device flow 令牌实测 `GET /user` 200，凭证仅存于 Windows 用户环境变量

### 4.1 网络故障族与重试硬化（本轮修复主线）

本机网络对 api.github.com 间歇性断连，且断连异常以多种裸形态穿透客户端——原 `_request_with_retry` 仅重试 429/403 限流，任何网络层异常直接判 FAILED。已完整修复并 Mock 覆盖：
- `SSL: UNEXPECTED_EOF_WHILE_READING`（握手阶段，URLError 包装）→ 原已捕获但未重试；
- `RemoteDisconnected` / `ConnectionResetError`（读取阶段，裸 OSError）→ 新增 OSError 捕获；
- `IncompleteRead`（大响应体截断，裸 HTTPException，非 OSError 子类）→ 新增 http.client.HTTPException 捕获；
- 统一转网络类 GitHubError，与 5xx 一起走指数退避重试（1s/2s，max_retries 上限），4xx 确定性失败仍立即抛出；`ApiResponse.rate_limited` 收紧为仅限流计入，网络重试不污染审计字段。
- `record_page` 幂等缺陷（six_streams 第 2 遍幂等断言 pages 668→672 失败暴露）：原按 (…, page_index, attempt) 判重，重跑时网络重试次数变化产生新行；且网络重试明细（status=0）被误落 rate_limited 审计页。已改为按逻辑页判重 + 非 403/429 重试不落页，新增 2 项 Mock 覆盖。

### 4.2 三项 live 用例最终结果（全部 PASS）

| 用例 | 范围 | 结果 | 关键证据 |
|---|---|---|---|
| checkpoint_resume | 全量仓库（无窗口） | PASS 28:04 | 人为写入 page=2 cursor 后，续采页面 URL 全部含 page=2 |
| compare_consistency | 全量仓库（无窗口） | PASS 27:46 | 原报 175 个合并 PR 与 161 条 PR 快照数字存在冲突。测试只遍历已标完整的 Compare 证据，未证明全部合并 PR 均完整。数量暂不采信，待按同一 run 清单复核 |
| six_streams | pass1 全量仓库；幂等复验 2017 窗口 | PASS（窗口复跑 4:23） | pass1 全量六流 SUCCESS（issues=13、prs=161、commits=265 且 0 截断、events=499）；幂等断言 counts before==after 全等（pages=41、checkpoints=29） |

## 5. 六流覆盖（Mock 全流程断言）

| 流 | 正常路径 | 异常路径 |
|---|---|---|
| repository | snapshot 写入 + 审计页 | GitHubError → FAILED + 负向 coverage |
| issues | 排除 PR、窗口过滤、分页、COMPLETE | 断页 PARTIAL+续采点；限流 WAITING+断点保留 |
| pull_requests | base/head/标签/创建时间、head.repo=null 容错 | 同上 |
| issue_timeline / pr_timeline | 事件归属+时间语义+去重 | 410 Gone → PARTIAL+原因记录+清续采点 |
| pr_commits | 声明数对比、250 截断检测、断点续采 | TRUNCATED/UNVERIFIED 绝不标 COMPLETE |
| compare | 双锚点+历史范围+成员验证 | 任一门槛不满足 → UNVERIFIED |

## 6. 遗留问题

1. 冻结设计已在本轮整理入库，见文首。
2. 匿名模式（无 Token）下 GraphQL 不可用 → 声明数不可得 → pr_commits 证据 UNVERIFIED、compare 流 PARTIAL、run 终态 PARTIAL（设计预期，非缺陷）。
3. PR Commits API 250 条上限的截断检测依赖 GraphQL totalCount；GraphQL 失败时降级为 UNVERIFIED 而非误标 COMPLETE。
4. 性能（后续批次建议）：无窗口全量 hellogitworld（161 PR）单遍约 500 请求，受本机网络抖动放大至 25-28 分钟/遍；建议常规回归默认启用 PYREPO_LIVE_WINDOW_* 窗口（本批六流幂等复验已按此完成），并把客户端 timeout 改为可配置（30→8-10s）。
