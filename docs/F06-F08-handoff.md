# PyRepoInsight · F06–F08 开发交接计划 V1.0

状态为待实施。下文新命令、模型、路由均为拟定接口。按本轮工程目标，人工盲审、统计显著性、扩窗扩仓均不作为交付条件。保持 F05 原始资格判定，任何页面、任务和导出均无权开启主统计。

## 1. 交付边界

沿用 Django 单体、SQLite、Python 标准库、Git、Radon。只支持本机单用户。保留 qwerty 旧表、原 CLI 和离线演示。新表走增量迁移。既有 [V3 功能编号](v3-contracts.md) 属于早期设计，工单统一使用以下映射。

| 新工单 | 继承的旧范围 | 交付终点 |
|---|---|---|
| [F06 历史与比较](F06-development.md) | 原 F05 月度历史、F06 比较 | 冻结 SHA 后离线生成历史、热点、可比性报告 |
| [F07 Web](F07-development.md) | 原 F07 摘要、F08 页面、F09 图表 | 8 个用户入口，浏览真实运行、追查证据、操作任务和下载 |
| [F08 编排与导出](F08-development.md) | 原 F08 研究包，加任务执行 | 单机工作进程、恢复、运行登记、可校验 ZIP |
| 暂缓 | 原 F09 独立 PNG、F10 扩展推断、F11 动态测试 | 不影响上述三项验收 |

## 2. 首个交接点 C0（两线共同，约 3–4 人时）

1. 集成负责人记录当前分支、HEAD、未提交文件清单和项目依赖。工作区存在未跟踪实现，不能仅以旧 HEAD 分发。交接可用同一工作区的分文件协作，或使用完整源码快照，排除凭据、数据库、仓库对象和原始采集响应。禁止覆盖原运行目录。
2. A 线负责 `analysis/services/contracts.py` 和 `tests/fixtures/v3/`。先交三组脱敏、可提交的小型数据（正常、空、部分失败），含同窗双仓和不兼容比较，提供 FakeGateway。B 线仅依赖下述方法和固定结构。测试不能依赖开发库、var 或外网。
3. C0 通过条件为两线在空数据库上能独立跑同一组契约测试。先对 FakeGateway，最终对真实适配器重复执行。字段删改、单位变化须升级 schema 并更新夹具、页面和导出。

### 共享接口 v1

由 A 线实现 `analysis/services/gateway.py`。方法返回可 JSON 序列化字典，Web 只读调用，写操作通过 F08 的 submit/retry。运行列表的主键是 snapshot_id，任务进度使用 job_id，两者均为服务端生成的 UUID。历史 run ID 保持整数。

| 方法 | 关键参数与响应 data |
|---|---|
| list_snapshots(repo, page, size) | items、total、page、size。默认 25，最高 100；按创建时间降序及 ID 排序 |
| get_snapshot(snapshot_id) | meta、coverage、counts、qualification、available_sections、artifacts；缺失 F06 时仍能读 F03–F05 |
| get_rows(snapshot_id, section, filters, page, size) | section 白名单 edges、landings、changesets、files、functions、issues、months、hotspots；返回分页和筛选后的总数。排序带稳定次键 |
| get_report(snapshot_id) | 原 F05 的 rq1、rq2、rq3、quality、qualification、exclusions 与说明；保留原始 null |
| compare_snapshots(ids) | 同窗协议校验后返回仓库行和指标可用性。比较失败返回可定位到仓库的原因 |
| submit(spec, request_id) / retry(job_id, request_id) | 返回 job_id、state、reused；同键不同参数拒绝 |
| get_job(job_id) / list_jobs(page,size) | state、stage、attempt、进度、下次重试时间、脱敏错误、关联 ID 和快照引用 |
| list_artifacts(snapshot_id) / open_artifact(snapshot_id, artifact_id) | 文件名、类型、大小、摘要；下载返回已验证只读文件流，禁止前端传文件路径 |

响应统一为 `{schema:"gateway-1", data, warnings:[], error:null}`。失败 data=null，error 含 code、message、field。HTTP 映射为参数 400、CSRF 403、对象不存在 404、冲突或资格不足 409、已入队 202、内部异常 500。领域层不耦合 HTTP。

meta 必含仓库 slug、窗口 UTC [start,end)、git_anchor_sha、collection_run、trace_run、change_run、input_digest、版本字典、来源 REAL/FIXTURE/LEGACY、snapshot_id。按具体模块保存采集回执、证据清单、F05 输入和 F06 历史摘要，不能相互代用。比例存 0–1，展示百分比保留两位。零值显示 0，未知显示“—”及原因。资格沿用 F05，任务成功与研究资格独立。

## 3. 分工、依赖与工期

| 里程碑 | A 线（数据与后端） | B 线（展示与交互） | 退出条件 |
|---|---|---|---|
| M0 | C0、运行登记结构 | 复核契约、页面草图 | 三组夹具可用 |
| M1 | F08.1 登记既有产物，F06.1–2 | F07.1–3 页面及只读浏览 | 离线打开 Run 6，从 PR 找到文件和函数 |
| M2 | F06.3–4、F08.2–3 | F07.4–5 图表、比较和任务状态 | 同窗双仓可比，错误输入被拒绝，中断后可恢复 |
| M3 | F08.4–5 导出与验证 | F07.6 下载与浏览器验收 | 页面数据与包内数据一致，断网演示通过 |
| M4 | 联合回归、核算 | 截图、操作手册、答辩演示 | 交接包齐全且无 P0 缺陷 |

A 线独占 core 新分析模块、analysis/services、models、migrations 和 management/commands。B 线独占 Web 路由、视图、模板、静态文件及 config/settings.py。A 提供配置需求，B 统一落地。各线独立测试文件，集成负责人合并 README 和交付索引。建议按 C0、F06、F07、F08、联合验证分别计 3–4、8–12、12–18、10–16、4–6 人时，共 37–56 人时。按两人每日各 6 小时且 A 线承担关键依赖，预留 5–7 个工作日，不含真实外网等待。

## 4. 联合验收脚本

| ID | 操作 | 可核对结果 |
|---|---|---|
| J01 | 干净检出、安装依赖、迁移空库、加载自包含演示集 | 无 Token、无本机 var 仍可浏览，样例醒目标注，旧页面及旧 CSV 可用 |
| J02 | 在具备真实产物的环境登记 httpx，依次打开关联、代码、统计、下载 | 7 → 12 → 6 三个 ID 精确绑定，数据见下表；刷新不发起采集 |
| J03 | 从 PR #758 下钻，再查看 #814 和 #851 | 测试函数只在事实层，#814 有 LOC 无块 CC，#851 配置变更可见 |
| J04 | 同窗双仓夹具比较，再替换任一协议或窗口 | 正常返回两行；不兼容有具体原因，禁止展示旧结果 |
| J05 | 模拟限流、中断、重复点击、重启 worker、恢复 | 单一有效运行，无重复计数，失败阶段可定位；已完成快照仍可读 |
| J06 | 导出、断网解包、独立复算、修改一字节再验证 | 原包通过，修改后失败，页面与 CSV/JSON 同值；无凭据和机器路径 |
| J07 | 无合格关联、分母为零、缺失文件、旧版本回放 | 清晰区分空、未知、失败、历史版本；不得显示主统计获批 |

### Run 7 固定对照值

使用 [联合报告](F04-F05-joint-acceptance-20261219.md) 与 [F05 修订报告](F05.1-run7-report.md)。现有相对目录依次为 `var/trace/run7_f0314`、`var/f04/run7_f041_f0314`、`var/f05/run7_f0511`。本地结果不是可随代码自动分发的夹具。

- F03/1.4，81 边 = A 15 + B 24 + C 42。66 条不合格边产生 136 条原因。
- F04/1.1，15 PR，40 条文件变更 / 608 行。生产 22/261、测试 11/220、其他 7/127。
- F05/1.2，F05-summary-3，F05-stats-3。严格 Bug 5/19，Feature 3/13。8 主样本 PR，10 生产文件，块 CC 有效 8，LOC、SLOC 各 10。325 条生产函数记录，9 对来自 7 PR，非零 ΔCC 6、ΔLOC 8。DESCRIPTIVE_READY，main_statistics_allowed=false。
- F06 历史数须用独立 Git 命令核实，不能以 15 个 ChangeSet 或 183 条 Landing 代替全仓提交数。

### 交付完成定义

全量离线 `python -m pytest -q`、`python manage.py check`、`python manage.py makemigrations --check --dry-run`、空库迁移、旧库副本迁移通过。基线日志为 439 passed、3 live deselected，记录新增、变更、跳过原因。网络验证单列，模拟不得记成真实双仓或真实在线全流程。每项交付源码、测试、命令、输入与输出版本、证据路径、复算结果、已知限制。提交记录由实际开发者维护。未通过的 J 项逐条列出，禁止仅用测试总数代替联合验收。
