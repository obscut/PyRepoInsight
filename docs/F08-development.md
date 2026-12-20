# F08 · 任务编排、恢复与可复现交付包

[总交接与 C0 契约](F06-F08-handoff.md) · A 线 · P0 · 预计 10–16 人时

## 1. 工作模式与实现顺序

| 工单 | 交付文件建议 | 交接验收 |
|---|---|---|
| F08.1 运行登记 | analysis/models.py、增量 migration、services/snapshots.py、gateway.py、register_snapshot 命令 | 先接通现有 7→12→6，既有目录只读；错误 ID、摘要及混搭目录拒绝 |
| F08.2 本地队列 | services/jobs.py、pipeline_worker 命令、任务查询 | 不启动 worker 时可入队；同时领取仅一个成功，进程重启后可恢复 |
| F08.3 阶段适配 | services/pipeline.py、adapters.py | 全链路走同一业务实现；夹具注入故障后可恢复，未覆盖历史成功运行 |
| F08.4 导出 | core/bundle.py、export_snapshot、verify_bundle 命令 | 断网导出、校验、复算，篡改及危险路径失败 |
| F08.5 联调 | tests/test_f08_*.py、docs/F08-operations.md | 一次真实既有快照回放，一次本地 Git + 模拟 API 端到端，一次中断恢复；证据分开记录 |

三种入口共用 Job。REGISTER 登记已有分析，默认不联网；ANALYZE 执行新分析，只有显式提交时允许访问 GitHub；EXPORT 从已发布快照生成交付包。REGISTER 可由管理命令指定受控目录，Web 不能指定目录。HISTORY 允许为已登记快照追加独立 F06 历史版本，保留旧引用。禁止用强制重跑方式获取演示数据。

### 运行登记与存储

采用单个 Django app，迁移依赖当前 0010 或集成时最新叶节点。新增表不修改旧表语义。建议模型如下。

| 对象 | 最小字段及不变量 |
|---|---|
| PipelineJob | UUID、kind、request_id 唯一、规范参数摘要、repo、UTC 窗口、state、stage、attempt、lease_owner、heartbeat、retry_at、脱敏错误、创建/结束时间、snapshot 引用 |
| PipelineStep | job、stage、attempt 唯一，input_digest、upstream_ids、state、进度、错误码、时间、output_digest。重试保留前次记录 |
| AnalysisSnapshot | UUID、来源、仓库、窗口、锚点、CollectionRun/TraceRun/ChangeAnalysisRun 外键、F05 输入摘要、版本、清单摘要、资格、发布时间。已发布不可变，输入相同复用 |
| Artifact | UUID、snapshot、kind、revision、受控相对路径、bytes、sha256、schema、可见性；同版本同名唯一。F06 版本和 ZIP 引用独立清单，不能修改源快照 |

REGISTER 先校验 change.trace_run_id、trace.collection_run_id、仓库、锚点、F05 summary.input 中三项运行号与 F04 输入摘要，再核对各阶段版本和现有清单。对照 ORM 与原始 CSV 主键集合、计数；缺校验来源时标明“登记时计算摘要”，不宣称上游签名。导入必须使用显式路径映射和只读源，生成受控副本后再发布。旧 F04 运行只允许历史展示。F05 报告可能在相同 ChangeRun 下有不同版本，禁止仅用 change_run_id 判重。

## 2. 执行协议

拟新增命令，参数接口由 A 线维护。

```powershell
python manage.py register_snapshot --collection 7 --trace 12 --change 6 --trace-dir var/trace/run7_f0314 --change-dir var/f04/run7_f041_f0314 --report-dir var/f05/run7_f0511
python manage.py pipeline_worker --once
python manage.py pipeline_worker
python manage.py export_snapshot <snapshot_uuid> --output var/exports/demo.zip
python manage.py verify_bundle var/exports/demo.zip
```

Web 新分析 spec 固定为 kind、repo、window_start、window_end、profile=research、request_id。表单支持标准 GitHub 仓库 URL，规范化为 owner/name。拒绝非 GitHub 主机、端口、用户信息、查询串、路径穿越、无时区和空窗口。仓库目录按 owner/name 隔离。Token 仅从 worker 环境读取；缺少必需权限时给出阶段可用性，不写入参数、日志或下载包。

| 阶段 | 复用的现有入口 | 输出与保护 |
|---|---|---|
| PREPARE | fetchrepo、core.fetchrepo | 固定默认分支 SHA、仓库身份与 Git 对象位置。传递显式锚点，禁止恢复时读取新的 HEAD |
| COLLECT | collect | 指定窗口，创建后立即绑定 collection_id。续采用同 ID 与原参数，尊重原 checkpoint 和状态 |
| EVIDENCE | collect_evidence | 仅符合原准入的运行执行，记录三源可用性；无权限或不完整不能伪装完整 |
| FREEZE | collection_manifest、evidence_manifest | 按现有 Trace 输入契约分别生成和校验回执、证据清单，保存摘要；不能用单一哈希替代 |
| TRACE | trace | 传入上游冻结版本及锚点。已有 SUCCESS 先核对并只读复用，不再次执行只读命令 |
| CHANGES | analyze_changes | 绑定明确 trace_id；检查分析范围、失败与排除列表，保留空样本 |
| REPORT | research_report | 指定 change_id，固定 F05 版本、参数及输出目录，校验 6 份结果；资格原样传递 |
| HISTORY | F06 服务 | 对同一锚点和窗口计算全历史，与 F05 独立记录完整性 |
| PUBLISH | F08 注册服务 | 全部文件校验后发布快照；F06 缺失仅允许标记部分结果，不能做完整双仓比较 |

将现有命令内编排提取成可返回明确运行 ID 和摘要的薄适配服务，保持 CLI 兼容。禁止解析打印文本、查询最新一条 ID、拼接 shell 命令或复制 F02–F05 判定公式。现有命令没有暴露的锚点参数通过服务显式传入，增加锚点漂移测试。

## 3. 状态、幂等与故障恢复

- QUEUED → RUNNING → SUCCESS / PARTIAL / FAILED / WAITING_RATE_LIMIT。限流到期可回 QUEUED。超时失联标记 INTERRUPTED，重试保留旧 attempt 并回 QUEUED。SUCCESS 只读。PARTIAL 可查看缺口和已验证部分，禁止完整包；空样本且阶段完整可以 SUCCESS。
- 首版单本地 worker，使用 SQLite 短事务和条件更新领取，写入租约令牌。长阶段独立心跳，建议 15 秒更新，120 秒过期可配置。网络和 Git 操作不持有写事务。旧 worker 恢复后必须核对租约再写入或发布。不得只依赖 select_for_update。
- 相同 request_id 和参数返回原 Job，不同参数返回冲突；防止同一冻结输入并发执行。每步使用独立暂存目录，成功后核对摘要再原子发布。失败时限制错误文本，保留脱敏审计，不暴露凭据。
- 恢复前核对版本、锚点、上游 ID 及摘要。跳过已验证步骤，从失败步骤恢复。F02 优先用其自身断点，其他步骤仅在原服务支持时断点恢复，否则重建未发布阶段。上游漂移返回 INPUT_DRIFT，要求新任务。文件已发布但数据库未登记时先对账，不得重复建运行。
- Web 请求只入队、读取进度或下载已验证文件。限流不阻塞整个 worker。无网络的 REGISTER、EXPORT、HISTORY 不应初始化 GitHub 客户端。

## 4. 导出契约 bundle-1

只从固定快照构建，包含 README.md、report.md、dictionary.md、manifest.json、trace/ 关联与排除表、changes/ PR/文件/函数表、research/ F05 六项、history/ 已选择的 F06 版本。可选 comparison/ 需列出全部参与快照及协议。快照缺历史时允许明确标记的分析子包，不能宣称含完整历史。保留 DESCRIPTIVE_READY 提示。单文件下载使用同一安全投影。

清单包含源 ID、仓库、窗口、锚点、输入摘要、版本、完整性、研究资格、排除与缺失定义、各文件相对路径/大小/SHA-256，排除清单本身。ZIP 摘要在包外登记。统一 UTF-8、LF、稳定排序、固定 ZIP 时间与权限。相同输入及环境重复构建应字节一致。已有目标拒绝覆盖。对外字段白名单，排除源码、正文、邮箱、凭据、绝对路径、原始响应、内部日志和数据库。文本型 CSV 防电子表格公式注入，负数指标仍为数值。注明重编码或脱敏后的哈希与原始文件哈希区别。

verify_bundle 离线流式校验，拒绝绝对路径、父目录、重复条目、符号链接、清单外文件、超限大小与校验不符；不先解压到工作区。校验只证明内部一致性。提供独立复算脚本，核对 RQ1 5/19、生产文件三项有效率、配对 9 和非零 6/8、F06 月总量。

## 5. 交付测试

- 注册错误仓库、混用 9/12、旧版本回放、缺文件、摘要变化、同 change 不同报告版本。
- 双领取竞争、幂等键冲突、定时限流、worker 失联与旧租约回写、原子发布前后两处中断、上游版本漂移。
- 无关联 SUCCESS、部分数据 PARTIAL、失败不下载、历史可回放、资格不被 Web 参数提升。
- 两次导出一致、重复目标拒绝、篡改包、恶意路径、公式字符串、隐私字段扫描、空值与零值往返。不得在开发库制造故障。
- 交付启动、停止、断点恢复、只读登记、产物验证、清理临时文件的操作说明，附状态转换记录与测试日志。
