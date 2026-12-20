# F06–F08 交付索引与联合验收记录（含 F06.1 / F07.1 / F08.1 / F08.2 / F08.3 / F08.4 稳定化整改）

> 日期：2026-12-20（第五轮：F08.4 BUG-03 最小修复验收；F08.1 见 §3–§11，F08.2 见 §12，F08.3 见 §13，F08.4 见 §14）。
> 范围：C0 共享契约 + F06 / F07 / F08 的实现、测试、联合验收与 P0/P1 整改。
> 未 commit、未 push；开发库 `qwerty.sqlite3`、`var/trace*`、`var/f04`、`var/f05`、
> `var/trace_repos` 原目录未被写入（所有实测在 `var/tmp` 副本库/副本快照目录）。

## 1. 交付文档导航

| 文档 | 内容 |
|---|---|
| [C0-contract.md](C0-contract.md) | 共享契约 gateway-1、快照存储与不可变规则、暂存快照可见性谓词、夹具 tests/fixtures/v3、可写路径清单 |
| [F06-implementation.md](F06-implementation.md) | 仓库历史与多仓比较：命令、产物、错误码、**严格标签 Bug 指标（5/143 = 3.50）** 与关键词回退诊断口径 |
| [F07-demo.md](F07-demo.md) | Web 操作台操作手册、八页入口、离线演示（EXPORT/ANALYZE）、25 张真实浏览器截图索引、限制 |
| [F08-operations.md](F08-operations.md) | 11 阶段 ANALYZE 编排、暂存/转正语义、CollectionRun 绑定、跨进程恢复、anchor 贯穿、bundle-1 独立复算、离线测试与限制 |
| [F06-F08-handoff.md](F06-F08-handoff.md) | 原始规划（基线、J01–J07、工期） |
| [F06-development.md](F06-development.md) / [F07-development.md](F07-development.md) / [F08-development.md](F08-development.md) | 开发要求 |

## 2. 代码交付清单

| 层 | 文件（相对项目根） |
|---|---|
| C0 契约 | `analysis/services/{contracts,storage,readers,snapshots,rows,gateway,fake_gateway}.py`、`analysis/models.py`（4 模型 + `ImmutableRecordError`）、`analysis/migrations/0011_f08_snapshots_jobs.py`、`analysis/management/commands/register_snapshot.py`、`tests/fixtures/v3/**`、`tests/test_c0_contracts.py` |
| F06 | `core/{history_git,history_metrics,history_compare}.py`、`analysis/services/{history,compare}.py`、`analysis/management/commands/{history,compare_snapshots}.py`、`tests/test_f06_{git,history,compare,integration}.py` |
| F07 | `analysis/web/{helpers,views,urls}.py`、`analysis/templates/analysis/app/**`、`analysis/static/{app.css,app.js}`、`config/{settings,urls}.py`、`tests/test_f07_{pages,interactions,offline}.py`、`docs/screenshots/f07/*.png`（25 张）、`docs/F07-demo.md` |
| F08 | `analysis/services/{jobs,adapters,pipeline,collection_runs}.py`、`core/{bundle,trace_report}.py`、`analysis/management/commands/{pipeline_worker,export_snapshot,verify_bundle}.py`、`tests/test_f08_{jobs,pipeline,bindings,bundle,commands,e2e,fixes,integration_real,recovery}.py`、`tests/f08_offline.py`、`tests/f08_runner.py`、`docs/F08-operations.md` |

> 第二轮（F06.1/F07.1/F08.1）改动文件见 §3 与 §10；第三轮 F08.2 收尾整改（FIX-08~14）见 §12；第四轮 F08.3 局部修订（FIX-15/FIX-16）见 §13；第五轮 F08.4 BUG-03 最小修复见 §14；均未新增业务模块、未新增迁移/模型字段、未改前端。

## 3. 稳定化整改对照（FIX-01~07 / UI-01~07）

| 编号 | 审查问题 | 整改（代码/机制） | 测试与实测证据 |
|---|---|---|---|
| FIX-01（P0） | ANALYZE 阶段顺序错误：`run_history` 缺快照 ID（`HISTORY_INPUT_MISSING`）；PUBLISH 从 `job.spec` 读运行参数 | `jobs.ANALYZE_STAGES` 改为 11 阶段：`PREPARE→COLLECT→EVIDENCE→FREEZE→TRACE→CHANGES→REPORT→STAGE_SNAPSHOT→HISTORY→VALIDATE→PUBLISH`；STAGE_SNAPSHOT 在 REPORT 后登记**暂存快照**（`qualification.provisional=true` + `job_id`，不新增字段/迁移），HISTORY 写历史后 VALIDATE 复核产物摘要/锚点/资格，PUBLISH 追加 `snapshot_published` 回执转正；各阶段一律从执行上下文（ctx 持久化 run_id/目录/anchor）取数，`job.spec` 只保留 repo/window/profile | `tests/test_f08_e2e.py`（暂存期间网关列表/详情/rows/report/compare 均不可见，PUBLISH 后可见）；`test_f08_jobs.py`（EXPORT/HISTORY 拒暂存）；副本实测：EXPORT SUCCESS、HISTORY 重试 SUCCESS、ANALYZE 经离线 worker 11 阶段 SUCCESS；网关谓词改为 Python 侧回执感知（修复 SQLite JSON 缺键误排除夹具的回归） |
| FIX-02（P0） | F06 Bug 指标未筛严格标签来源，错为 `7.0`（10/143） | `analysis/services/history.py` 新增 `_strict_bug_prs`：从 F05 `research/pr_samples.csv` 取 `classification=="BUG_FIX"` 且 `classification_source=="LABEL"` 且 `exclusion_reason` 为空 的严格 PR，与 F03/F04 准入（grade=A 未撤销）+ landings CONFIRMED + 窗口内 SHA 交集、SHA 去重；缺 `classification_source` 列 → `STRICT_SOURCE_UNAVAILABLE`（不静默回退关键词）；新增诊断块 `bugs_per_100_landings_keyword_fallback_diagnostic`（仅展示） | **主指标 3.50 = 5/143**，PR `[721,758,763,780,995]`；诊断 6.99 = 10/143（含关键词回退 `793/826/851/883/1002`）；`test_f06_history.py` 新增 6 类回归；夹具 50.0 断言不变；`var/tmp/f06_run7_report.json` 独立 git 复算一致 |
| FIX-03（P0） | COLLECT 按 `repository+state` 取“最近未完成运行”，跨窗口错复用 | `adapters.run_collect` 首次显式创建 `CollectionRun` 并**立即**把绑定（repo/window/profile/protocol_hash/config_summary）经持久化钩子落库到 RUNNING 步骤；重试/恢复只恢复本任务绑定的运行并逐项校验，不一致或 SUCCESS 但 protocol_hash 为空 → `COLLECT_BINDING_MISMATCH`；删除任何“最近一次未完成运行”推断 | `tests/test_f08_bindings.py`：窗口隔离（两任务各自建 run 不交叉）、重试复用同一 run（仓库下仅 1 行）、窗口/Profile/protocol_hash/config_summary 篡改拒绝、SUCCESS 空 protocol 拒绝、RATE_LIMITED 后绑定即时落库并恢复复用；e2e 窗口隔离 + 跨进程恢复后仅 1 条 CollectionRun |
| FIX-04（P0） | 步骤复用只按 `input_digest` 跳过，新进程未恢复上下文/产物 | 步骤成功时先把 `set_output` 后落库完整上下文 `{extra, upstream_ids, outputs, digests, snapshot_id}` 到 `PipelineStep.upstream_ids`（含当前阶段 outputs 与快照引用）；恢复时读回并实跑产物校验（FREEZE 回执 sha256、TRACE/CHANGES/REPORT `summary.json` 存在与摘要、快照全部 Artifact sha256、EXPORT bundle 文件 sha256）；缺失/损坏 → 从该阶段起重跑；`_input_digest` 排除本阶段自身 upstream；bundle 防重复登记 | `tests/test_f08_bindings.py` 上下文持久化/恢复；`test_f08_e2e.py`：真实子进程（独立 OS 进程 `tests/f08_runner.py`）在 TRACE 后 `os._exit(137)` → 进程 B 恢复 SUCCESS、inspect 验证 run id 一致且无第二条 CollectionRun/TraceRun；篡改 trace summary 后重跑 TRACE；全 SUCCESS 再执行保持 snapshot_id 且不重复登记；`test_f08_pipeline.py` 新增 3 例（含独立 HISTORY/EXPORT RealAdapter 默认路径） |
| FIX-05（P1） | anchor 未贯穿 F03/F04/F06/快照 | FREEZE 冻结 `anchor_sha` 入上下文；TRACE 构造 `TraceContext` 显式传 `git_anchor`（不重解析 HEAD）；CHANGES 经 trace_run 锚点；HISTORY 调用前 `git cat-file -t` 核实锚点对象存在（不存在 → `ANCHOR_MISMATCH`）；STAGE_SNAPSHOT 写 `git_anchor_sha`；VALIDATE 比对 trace/changes/research/history 与快照锚点一致；PUBLISH 回执带 anchor | `test_f08_bindings.py`：`TraceContext` 收到冻结 anchor、锚点存在/缺失校验；`test_f08_e2e.py`：FREEZE 后推进 HEAD 仍用冻结 SHA、快照与摘要 anchor 全一致 |
| FIX-06（P1） | `recompute_summary` 只是 verify+读 manifest | 先完整 `verify_bundle`（SHA-256/路径/泄漏校验保留），再从包内 CSV 独立复算 6 项：RQ1 严格标签覆盖（rq1_issues.csv）、RQ2 生产文件有效率（file_metrics.csv）、RQ3 生产函数配对数量（function_pairs.csv）、月度提交总数（commits.csv × months.csv 交叉核对）、生产 Churn（touches.csv 非 binary）、每百次落地严格 Bug 提交数（pr_samples ∩ edges ∩ landings / commits）；任一不一致抛 `STATISTICS_MISMATCH`（命令退出 1） | `test_f08_bundle.py`（24 例：匹配、篡改 statistics 重签 digest → `STATISTICS_MISMATCH`、篡改 CSV 仍 `DIGEST_MISMATCH`、缺 CSV 报错）；副本实测 Run7 导出包 `verify_bundle --recompute` 退出 0，复算 `rq1 8/32=0.25`、`rq2 0.8/1.0/0.8/1.0`、`rq3 n_pairs=9`、`history 143/488/6213/6022/12235`、`bugs 5/143=3.5` |
| FIX-07（P0） | 缺 RealAdapter 离线端到端 | `RealAdapter` 改为可注入边界协作者（fetch/collect/evidence/receipt/trace_context/change/report/history 等，默认即真实 core 实现，无参 `RealAdapter()` 行为不变，各 `run_*` 保留全部控制逻辑与 guard）；`tests/f08_offline.py` 只在网络/GitHub/夹具边界注入；`tests/test_f08_e2e.py` 用注入式 RealAdapter 跑完 11 阶段，断言真实代码路径被走到（trace 生成器收到冻结 anchor、collect 协作者收到的 run 与快照一致、11 阶段全走） | `test_f08_e2e.py` 7 例（完整发布可见、暂存隐藏、窗口隔离、推进 HEAD 锚点不变、子进程中断-恢复、复用不重复、篡改重跑）；`tests/f08_runner.py` 同源 worker |
| UI-01~07 | 仅有 HTTP 200 冒烟，无真实浏览器走查 | 真实浏览器（内置浏览器 1440/768/390 视口）八页走查：修复 favicon 404（内联 SVG）、长 digest 叠压（`word-break: break-all`）、阶段英文码（11 阶段中文映射，未知回退原名）、静态缓存（`?v=2`）；对比页恢复数据后勾选框/选择正常；ANALYZE 表单真实提交 → QUEUED(0/11) → 离线 worker → SUCCESS(11/11) 全流程 | 25 张截图 `docs/screenshots/f07/`（01–24，含 10b-analyze-success、23-job-polling、24-analyze-snapshot、15–18 空/错态、19–22 响应式）；操作手册 `docs/F07-demo.md`；`tests/test_f07_*.py` **37 passed, 0 xfail**（含 RealGateway 冒烟，比较不兼容实测 HTTP 409 且页面中文可读） |

## 4. 自动化测试与静态检查

| 项目 | 命令 | 结果 |
|---|---|---|
| 全量回归 | `.\.venv\Scripts\python.exe -m pytest -q` | **627 passed, 3 deselected, 1 warning**（361.72s）；基线 439 + C0 29 + F06 37 + F07 37 + F08 85 |
| F08 分项 | `pytest tests/test_f08_{jobs,pipeline,bindings,bundle,commands,e2e}.py tests/test_c0_contracts.py -q` | 114 passed（jobs 24 / pipeline 15 / bindings 12 / bundle 24 / commands 3 / e2e 7 / C0 29） |
| F06 分项 | `pytest tests/test_f06_*.py -q` | 37 passed |
| F07 分项 | `pytest tests/test_f07_pages.py tests/test_f07_interactions.py tests/test_f07_offline.py -q` | 37 passed（0 xfail） |
| Django 检查 | `manage.py check` | 0 issues |
| 迁移一致性 | `manage.py makemigrations --check --dry-run` | No changes detected |
| 快照目录保护 | 全量测试前后 | 仓库根 UUID 目录 0→0；`var/snapshots` 6→6（测试全部重定向 `tmp_path`） |

> 1 个 warning 为 `test_f08_bundle.py::test_reject_duplicate_entry` 故意构造重复 ZIP 条目触发的 `zipfile` UserWarning，属预期。

## 5. 副本环境与迁移验证

| 项 | 操作 | 结果 |
|---|---|---|
| 旧库副本升级 | `qwerty.sqlite3`（迁移停在 0010）复制为 `var/tmp/qwerty_accept.sqlite3` → `manage.py migrate --settings=acceptance_settings` | `Applying analysis.0011_f08_snapshots_jobs... OK`；`showmigrations` 0011 打勾 |
| 空库全新安装 | `var/tmp/empty_settings.py`（新建 `qwerty_empty.sqlite3`）→ `migrate` → `check` → `register_snapshot --fixture normal` | 0001–0011 全部应用成功；check 0 issues；夹具登记成功（4 区块、reused=false） |
| 原始目录只读 | `qwerty.sqlite3` 未执行 migrate（仍停在 0010）；`var/trace*`、`var/f04`、`var/f05` 未写入 | 保持一致 |

副本环境（Organizer 验收）：`var/tmp/acceptance_settings.py`（DB `var/tmp/qwerty_accept.sqlite3`、快照根 `var/tmp/accept_snapshots`、工作区 `var/tmp/accept_pipeline`）；快照登记结果（fresh 重建）：`fixture/alpha=6c0b91a4-…`、`fixture/beta=779837df-…`、`fixture/gamma=64428802-…`、`fixture/partial=9330d083-…`、`fixture/empty=efa3fbb9-…`、`encode/httpx=4b83f90a-8958-4779-b4a4-1fe729c7fab5`。

## 6. 联合验收 J01–J07（副本环境重跑）

脚本：`var/tmp/j_acc.py`、`var/tmp/j_jobs.py`；结果 `var/tmp/joint_acceptance.json`：**42/42 PASS**。

| 项 | 实测结果 | 判定 |
|---|---|---|
| J01 | 旧 `/` 200、旧 `/runs/1/files.csv` 200；5 夹具登记；`/app/`、`/app/repos/`、`/app/jobs/` 与 6 个快照页全部 200 | 通过 |
| J02 | Run7 绑定 `CollectionRun 7 / TraceRun 12 / ChangeAnalysisRun 6`、`F03/1.4`、`F04/1.1`、`F05/1.2`；计数/等级（81 边、A15/B24/C42、183 落地、15/40、1051 函数、8 样本、261 churn、22 生产文件）全吻合；刷新 `CollectionRun` 7→7；产物下载字节一致 | 通过 |
| J03 | PR #758/#814/#851 下钻事实保持（同基线） | 通过 |
| J04 | `fixture/alpha` vs `fixture/beta` 2 行（严格 Bug 均 50.0）；`alpha` vs `gamma` → `INCOMPATIBLE_WINDOW`（HTTP **409**，页面 409 可读）；`httpx` vs `alpha` → `MIXED_SOURCE` | 通过 |
| J05 | 同 `request_id` 重复提交 `reused=true`；异 spec → `CONFLICT`；Web 提交 REGISTER → `INVALID_PARAM`；`pipeline_worker --once` 执行 EXPORT ×2 与 HISTORY → SUCCESS；HISTORY 首次回归曾 `HISTORY_INPUT_MISSING`，修复 `run_history` 分流后重试 attempt 2 → SUCCESS，旧失败步骤记录保留 | 通过 |
| J06 | Run7 导出 `var/tmp/accept_exports/run7.zip`：**89,022 B、23 条目、sha256 `5c990c8a354b85b312028a3ca95b38ac4b325f93696b511cd44985de014d1c5f`**、manifest digest `e538c4276e8b4ba2f7fd8d7d7becf9639a1b039b34a2a67d25d9c1a17f4df8a5`；`verify_bundle --recompute` 退出 0 且六项复算全部匹配（见 §3 FIX-06） | 通过 |
| J07 | empty（0 边/0 提交、3 月补零、`REPORT_UNAVAILABLE`、Bug 指标 null/F05_UNAVAILABLE 不拒绝比较）；partial 缺 F05 + 历史不完整提示；gamma `ENGINEERING_VALID`/`legacy_replay=true`；全部快照 `main_statistics_allowed=false` | 通过 |

## 7. Run 7 固定对照值复核（基线不变）

| 指标 | 基线 | 实测（副本快照） |
|---|---:|---:|
| 关联边 / A / B / C | 81 / 15 / 24 / 42 | 81 / 15 / 24 / 42 |
| 落地记录 | 183 | 183 |
| ChangeSet / 文件变化记录 | 15 / 40 | 15 / 40 |
| 生产 / 测试 / 其他 文件 | 22 / 11 / 7 | 22 / 11 / 7 |
| Churn 总 / 生产 / 测试 / 其他 | 608 / 261 / 220 / 127 | 608 / 261 / 220 / 127 |
| PR 样本 / 主样本 PR | 8 / 8 | 8 / 8 |
| 生产函数记录 / RQ3 配对数 | 325 / 9 | 325 / 9 |
| 严格标签覆盖 BUG_FIX / FEATURE | 5/19 = 26.32% / 3/13 | 5/19 = 0.2632 / 3/13 = 0.2308 |
| 块 CC / LOC / SLOC 有效率 | 80% / 100% / 100% | 0.8 / 1.0 / 1.0 |
| 资格 | `DESCRIPTIVE_READY`，`main_statistics_allowed=false` | 一致 |
| F06 历史（httpx，第一父链） | — | 143 commits / 6 月（48,10,21,11,46,7）/ 125 路径 / 488 touches / added 6,213 / deleted 6,022 / text_churn 12,235 / binary 6；`commits_completed=true`、`diffs_completed=true`；anchor `e347fb5e93b91f7cf63a575f595f33db8d90fe20` |
| **F06 每百次落地严格 Bug 提交数** | **3.50（5/143）** | **3.50，numerator 5，denominator 143，PR `[721,758,763,780,995]`**（`var/tmp/f06_run7_report.json` 独立 git 复算一致） |
| 关键词回退诊断（仅展示，不计主指标） | 6.99（10/143） | 6.99，numerator 10，含 `793/826/851/883/1002` |

> 旧值 7.0（10/143）根因：上一版只筛 `classification==BUG_FIX & grade=A & 未撤销`，未筛 F05 标签来源，把关键词回退 PR 计入分子。已在 `docs/F06-implementation.md` 更正并留说明。

## 8. 真实浏览器验收（UI-01~07）

- 环境：`var/tmp/ui_settings.py`（DB `var/tmp/qwerty_ui.sqlite3`、快照根 `var/tmp/ui_snapshots`、工作区 `var/tmp/ui_pipeline`），`runserver 127.0.0.1:8017 --noreload`（验收后已停止）。
- 截图：`docs/screenshots/f07/` 共 25 张（01-overview … 24-analyze-snapshot，均 ≤400 KB），逐项索引见 [F07-demo.md](F07-demo.md)。
- UI-01 八页走查：总览/详情/关联/代码/统计/导出/仓库/任务/对比全部真实浏览器打开，中文正常、SVG 坐标轴与数据点有内容、宽表横向滚动不撑破、按钮筛选生效；浏览器控制台无 JS 异常、无 404 资源。
- UI-02 首页层级：KPI 卡 / 资格 / 数据状态 / 快捷入口分层；与详情页一致。
- UI-03 交互：等级筛选（A 级 3 行）、文件/函数表切换、分页、对比页快照选择与指标对照生效。
- UI-04 任务创建与轮询：真实表单 POST（CSRF 正常）；EXPORT 提交→QUEUED→轮询→worker→SUCCESS；ANALYZE 提交→QUEUED(0/11)→离线 worker→SUCCESS(11/11)（阶段中文标签、进度、关联快照链接可点，新快照进入总览/仓库/对比）；FAILED 展示中文错误 + 重试按钮。
- UI-05 空/失败/异常：empty/partial/404 快照/404 任务均友好中文，无 500、无 Python 堆栈/原始 JSON 外露。
- UI-06 响应式：1440 / 768 / 390 三档实测 `scrollWidth ≤ innerWidth`，无页面级横向溢出。
- UI-07 手册与截图：`docs/F07-demo.md` 含环境准备、启动、页面用途、EXPORT/ANALYZE 离线演示步骤、截图引用与限制。

## 9. 已知限制与未决项（如实列出）

1. **真实联网 ANALYZE 未实测**：FIX-07 离线端到端用 `RealAdapter` 注入边界协作者（本地临时 git 仓库 + 夹具产物 + 桩化 GitHub 采集/证据动作 + 离线 history 函数），验证的是真实适配器的阶段控制逻辑、暂存/复核/发布 guard、跨进程恢复、窗口隔离与锚点贯穿；真实 GitHub 采集/证据补采/限流恢复仍需在具备 `GITHUB_TOKEN` 的环境补验（在线阶段未回放）。
2. **离线 HISTORY 生成**：e2e 与 Web 离线演示中 HISTORY 由注入的 `offline_generate_history` 写入夹具历史区块并盖章锚点，替代 F06 在线遍历；真实 F06 口径以本副本 Run7 实跑（`manage.py history` + git 复算）为准。
3. **迁移尚未应用到开发库**：`analysis.0011_f08_snapshots_jobs` 在副本库（0010→0011 升级）与空库全新安装均验证通过，但未在 `qwerty.sqlite3` 上执行；演示前需先 `python manage.py migrate`。
4. **比较指标范围**：比较行目前为历史口径指标（commits/merges/paths/touches/text_churn/binary_touches/bugs_per_100_landings），F05 RQ 分组指标未并入比较行。
5. **REAL/LEGACY 来源**：共享层仅校验“同一来源集合”，无正式/回放兼容矩阵（gamma 夹具为 FIXTURE + `legacy_replay`，可与正常夹具同窗比较）。
6. **worker `--once`**：一次调用处理 1 个可领取任务；批处理需重复调用或常驻模式。
7. **不自动对账**：worker 启动时不自动扫描“文件已发布但 DB 未登记”的目录；对账依赖登记服务只读入口。
8. **HISTORY 调用接口**：`generate_history(snapshot_id, *, git_path="", write=True)` 不接受 anchor 形参；F08 在调用前用 `git cat-file -t` 核实冻结锚点对象存在，F06 内部 `check_repo` 再复核，未来如增锚点形参可透传。
9. **临时环境文件**：`var/tmp/{acceptance_settings,empty_settings,c0_settings}*.py`、`var/tmp/qwerty_accept.sqlite3`、`var/tmp/qwerty_empty.sqlite3`、`var/tmp/accept_snapshots/`、`var/tmp/accept_pipeline/`、`var/tmp/accept_exports/run7.zip`、`var/tmp/ui_*`、`var/tmp/f06_*` 为验收/演示临时产物，不属运行时数据；既有 `var/snapshots` 6 个目录与仓库根未新增 UUID 目录。
10. **1 个预期 warning**：`test_reject_duplicate_entry` 构造重复 ZIP 条目触发 `zipfile` UserWarning。

## 10. 本轮整改改动文件汇总

| 模块 | 改动文件（相对项目根） |
|---|---|
| F06.1 | `analysis/services/history.py`、`core/history_metrics.py`、`core/history_compare.py`、`tests/test_f06_history.py`、`docs/F06-implementation.md`、`var/tmp/f06_recompute.py`、`var/tmp/f06_run7_report.json`、`var/tmp/f06_settings2.py` |
| F07.1 | `analysis/static/app.css`、`analysis/static/app.js`、`analysis/templates/analysis/app/{base,jobs,job_detail}.html`、`tests/test_f07_pages.py`、`tests/test_f07_interactions.py`、`tests/test_f07_offline.py`、`docs/F07-demo.md`、`docs/screenshots/f07/*.png`（25 张） |
| F08.1 | `analysis/services/{adapters,pipeline,jobs}.py`、`core/bundle.py`、`analysis/services/{gateway,fake_gateway}.py`（共享层最小改动）、`analysis/management/commands/verify_bundle.py`、`tests/test_f08_{jobs,pipeline,bindings,bundle,commands,e2e}.py`、`tests/f08_offline.py`、`tests/f08_runner.py`、`docs/F08-operations.md` |
| Organizer | `docs/F06-F08-acceptance.md`、`docs/C0-contract.md`（暂存可见性谓词）、`README.md`、`var/tmp/{acceptance_settings,empty_settings}.py`、`var/tmp/j_acc.py` 验收记录 |

## 11. 上线/演示前检查清单（离线可用）

```powershell
$p = ".\.venv\Scripts\python.exe"
& $p manage.py migrate                                   # 应用 0011（先在副本库演练）
& $p manage.py check
& $p manage.py register_snapshot --fixture normal        # 夹具：normal / normal-peer / gamma / partial / empty
& $p manage.py register_snapshot --collection 7 --trace 12 --change 6 `
    --trace-dir var/trace/run7_f0314 --change-dir var/f04/run7_f041_f0314 --report-dir var/f05/run7_f0511
& $p manage.py history --snapshot <snapshot_id> --git var/trace_repos/httpx   # 严格 Bug 指标 5/143 = 3.50
& $p manage.py export_snapshot <snapshot_id> --output var/exports/run7.zip
& $p manage.py verify_bundle var/exports/run7.zip --recompute                 # 独立复算六项，不匹配退出 1
& $p manage.py pipeline_worker                           # 另开终端常驻 worker（Web 提交的 EXPORT/HISTORY）
& $p manage.py runserver 127.0.0.1:8000                  # 打开 http://127.0.0.1:8000/app/
```

离线 ANALYZE 演示（注入离线边界协作者，不联网）：在 `/app/jobs/` 提交 `repo=fixture/alpha`、窗口
`2020-01-01T00:00:00Z..2020-04-01T00:00:00Z` 的 ANALYZE 任务后，用
`tests/f08_runner.py worker`（`PYREPO_TEST_DB` 指向同一演示库、`PYREPO_JOB_ID` 为任务 UUID，
其余目录变量指向演示快照/工作区）执行；刷新任务详情可见 11 阶段全部 SUCCESS 且新快照入总览。
完整步骤与截图见 [F07-demo.md](F07-demo.md)。

## 12. F08.2 收尾整改验收（FIX-08~14，2026-12-20）

> 第三轮仅针对 F08 复审的三项 P0（FIX-08/09/10）与三项 P1（FIX-11/12/13）及 FIX-14 验收；
> 冻结 F01–F07 功能，不改前端，不新增迁移/模型字段/业务包；仍不 commit/push。

### 12.1 整改对照

| 编号 | 审查问题 | 整改（代码/机制） | 验证 |
|---|---|---|---|
| FIX-08（P0） | 真实 datetime 回执序列化 TypeError | `collection_manifest.py` 提供共享 `serialize_receipt / receipt_bytes / receipt_digest`；`adapters._collection_receipt` 改用共享序列化（`default=str` 口径一致）；`run_freeze` 写盘字节即摘要字节，异常 → `StageFailure("FREEZE_FAILED")`；同时将 `receipt_public` 做同样 JSON 归一化后写入步骤上下文（FIX-11 实测暴露真实回执快照含 `window/started_at` 导致 JSONField TypeError，已修） | `test_f08_fixes.py`（回执序列化/字节一致）；`test_f08_integration_real.py` 真实 F02 回执走完 FREEZE→PUBLISH |
| FIX-09（P0） | 共享 CollectionRun 工厂（协议/配置初始化，过 F03 准入） | 新建 `analysis/services/collection_runs.py`：`CollectionBindingError`、`validate_profile`、`create_collection_run(repo_slug,*,profile,window_start,window_end)`、`validate_resume_run`、`_expected_config`；写入 `api_version=REST_API_VERSION`、`protocol_hash=_protocol_hash()`、`config_summary=_config_summary(...)`；`adapters.run_collect` 与 `collect` 命令同源；`_check_collect_binding` 逐项校验协议/配置；恢复只复用本任务绑定 | `test_f08_fixes.py`（工厂协议/配置、恢复校验）；`test_f08_bindings.py`；`test_f08_integration_real.py`（F03 准入四项 coverage 全 true） |
| FIX-10（P0） | 阶段产物清单与恢复逐项校验 | `pipeline.py` 扫描/记录阶段产物清单并在恢复前 `_verify_stage_inputs` 逐项校验：FREEZE receipt 存在/摘要、TRACE/CHANGES/REPORT 全目录文件清单、STAGE_SNAPSHOT/VALIDATE/PUBLISH 快照 Artifact 校验、HISTORY history_summary、EXPORT bundle 文件；改内容/删单文件/删整目录均判损坏并从该阶段重跑；FREEZE 回执缺失时尝试只读重新导出恢复 | `test_f08_fixes.py`（清单篡改/缺失/多余）；`test_f08_e2e.py` 恢复/篡改重跑；`test_f08_pipeline.py` |
| FIX-11（P1） | 真实业务离线集成（仅替换外部网络边界） | 新建 `tests/test_f08_integration_real.py`：仅替换 `github_client`（离线 REST/GraphQL 响应）与 `fetch_repo`（本地临时 git 仓库+冻结锚点）；测试开头显式断言 `RealAdapter` 业务协作者全部为默认（None/空）；真实 F02 七类采集器 + 真实 ClosingEvidenceCollector + 共享回执（FIX-08/09）+ 真实 F03 TraceContext/links/landings/grades/export + 真实 F04 AST/Radon + 真实 F05 report + 暂存登记 + 真实 F06 generate_history + VALIDATE + PUBLISH，再以无参 `RealAdapter()` 执行独立 EXPORT 任务并 `verify_bundle --recompute` | **1 passed（11.65s）**：11 阶段全 SUCCESS；CollectionRun SUCCESS、四项 coverage 全 true、3 条 GraphQL 证据、≥10 审计页可回放；TraceRun SUCCESS、A 级 `BUG_FIX`、`MERGE/CONFIRMED`、`landed_commits=[merge_sha]`；`src/calc.py` 为 `PRODUCTION/MODIFIED/OK`；`research_pr_samples` 1 行且 `BUG_FIX/LABEL/无排除`；历史 2 commits、严格 Bug `1/2=50.0`；PUBLISH 后网关可见（非暂存）四区块齐全；bundle `verify_bundle --recompute` 退出 0、独立复算 `commits=2`、`bugs=1/2=50.0` 一致 |
| FIX-12（P1） | 未预期异常落 FAILED | `pipeline.execute_job` 捕获非 `StageFailure` 未预期异常，统一脱敏为任务 `error_code=UNEXPECTED_ERROR`，步骤与任务终态 FAILED，不遗留 RUNNING/占用租约（`_sanitize_error` / `_handle_unexpected_failure`） | `test_f08_fixes.py`（未预期异常落 FAILED） |
| FIX-13（P1） | 长阶段持续心跳与租约保护 | `pipeline.py` 新增 `_LeaseKeeper` 守护线程周期刷新 heartbeat 并条件更新 `lease_owner`；worker 透传 owner；`_refresh_lease` / `_lease_held` 在阶段关键点检测租约丢失 → `LEASE_LOST` 终态；claimed 租约归属校验 | `test_f08_fixes.py`（心跳续租、租约丢失检测） |
| FIX-14 | 验收 | 见 §12.2–§12.3 | 全部通过 |

### 12.2 测试与静态检查（本轮最新）

| 项目 | 命令 | 结果 |
|---|---|---|
| 全量回归 | `.\.venv\Scripts\python.exe -m pytest -q` | **635 passed, 3 deselected, 1 warning**（352.69s） |
| F08+C0 门禁 | `pytest tests/test_f08_*.py tests/test_c0_contracts.py -q` | **122 passed, 1 warning**（55.35s）：F08 93（jobs 24 / pipeline 15 / bindings 12 / bundle 24 / commands 3 / e2e 7 / fixes 7 / integration_real 1）+ C0 29 |
| FIX-11 单项 | `pytest tests/test_f08_integration_real.py -q` | **1 passed**（11.65s） |
| F02–F07 回归 | `pytest tests/test_f02_*.py tests/test_f03_*.py tests/test_f04_*.py tests/test_f05_*.py tests/test_f06_*.py tests/test_f07_*.py -q` | **480 passed**（303.09s） |
| Django 检查 | `manage.py check` | System check identified no issues（0 silenced） |
| 迁移一致性 | `manage.py makemigrations --check --dry-run` | No changes detected |

> 1 个 warning 为 `test_f08_bundle.py::test_reject_duplicate_entry` 故意构造重复 ZIP 条目触发的 `zipfile` UserWarning，属预期。

### 12.3 副本环境与 FIX-14 验收（fresh 重建，2026-12-20）

| 项 | 操作 | 结果 |
|---|---|---|
| 空库全新安装 | 删除并重建 `var/tmp/qwerty_empty.sqlite3`、`empty_*`；`migrate --settings=empty_settings` → `check` → `showmigrations analysis` → `register_snapshot --fixture normal` | 0001–0011 全部 `OK`；check 0 issues；0011 `[X]`；夹具登记成功（`trace,changes,research,history`，`reused=false`） |
| 旧库副本升级 0011 | 复制 `qwerty.sqlite3` → `var/tmp/qwerty_accept.sqlite3`；`migrate --settings=acceptance_settings` | `Applying analysis.0011_f08_snapshots_jobs... OK`；0011 `[X]`；源 `qwerty.sqlite3` sha256 前后一致（`182FBFDE…1E9FA`），未应用 0011 |
| 夹具登记（副本） | `register_snapshot --fixture normal/normal-peer/gamma/partial/empty --settings=acceptance_settings` | `fixture/alpha`、`fixture/beta`、`fixture/gamma`、`fixture/partial`、`fixture/empty` 全部 fresh 登记 |
| Run7 登记 | `register_snapshot --collection 7 --trace 12 --change 6 --trace-dir var/trace/run7_f0314 --change-dir var/f04/run7_f041_f0314 --report-dir var/f05/run7_f0511 --settings=acceptance_settings` | `snapshot=2c349743-71d5-4874-9b3f-8bd1390e5c2d`；repo `encode/httpx`；`REAL`；anchor `e347fb5e93b91f7cf63a575f595f33db8d90fe20`；sections `trace,changes,research`；manifest `b02c8dba0ed8…1e15` |
| Run7 独立 HISTORY | `gateway.submit({"kind":"HISTORY","snapshot_id":sid}, "accept-f082-history-1")` → `pipeline_worker --once` | job `731192d6-…` SUCCESS（attempt 1）；sections 含 `history`；严格 Bug **3.50 = 5/143**，`strict_bug_prs=[721,758,763,780,995]`，`available=true` |
| Run7 导出与复算 | `export_snapshot <sid> --output var/tmp/accept_exports/run7_f082.zip` → `verify_bundle … --recompute` | **89,020 B / 23 条目 / sha256 `7cc11ec9400c53b022594eb13c1d42a21f3959328e497e0dfc3b911d013d42aa`**；manifest digest `e538c4276e8b4ba2f7fd8d7d7becf9639a1b039b34a2a67d25d9c1a17f4df8a5`；`verify_bundle --recompute` 退出 0，独立复算 `history_bugs_per_100_landings` = `{numerator:5, denominator:143, value:3.5}` |
| runserver 冒烟 | `runserver 127.0.0.1:8033 --noreload --settings=acceptance_settings`；请求 `/`、`/app/`、`/app/repos/`、`/app/jobs/`、`/app/compare/`、`/app/snapshots/<Run7>/`、`…/edges/`、`…/exports/` | **8/8 HTTP 200**，响应无 Traceback/Exception/Internal Server Error；验收后已停止进程，8033 端口无残留监听 |
| 原始目录只读 | 验收前后统计 | `qwerty.sqlite3` sha256 不变；`var/trace` 41 文件/1,635,446 B、`var/f04` 17/814,667、`var/f05` 48/1,173,059、`var/trace_repos` 694/23,377,052、`var/snapshots` 98/200,597 的文件数/字节数/最新 mtime 全部不变；仓库根 UUID 目录 0→0 |

### 12.4 F08.2 改动文件汇总

| 模块 | 文件（相对项目根） |
|---|---|
| F08.2 代码 | `analysis/services/collection_runs.py`（新建）、`analysis/services/adapters.py`、`analysis/services/pipeline.py`、`core/collector.py`（`collect_repository(..., client=None)` 可选注入缝）、`analysis/management/commands/{collect,collection_manifest}.py` |
| F08.2 测试 | `tests/test_f08_fixes.py`（新建 7 例）、`tests/test_f08_integration_real.py`（新建 1 例，FIX-11）、`tests/test_f08_bindings.py`、`tests/test_f08_e2e.py`、`tests/f08_offline.py` |
| 文档 | `docs/F08-operations.md`（FIX-11 小节、错误码、测试计数、限制）、`docs/F06-F08-acceptance.md`（§12）、`README.md` |
| 验收临时产物（`var/tmp`，非运行时数据） | `qwerty_empty.sqlite3`、`empty_*`、`qwerty_accept.sqlite3`、`accept_snapshots/`、`accept_pipeline/`、`accept_exports/run7_f082.zip`、`accept_f082_flow.py`、`full_pytest_f082.log`、`f07_regress_f082.log`、`runserver_f082_{out,err}.log` |

### 12.5 仍存在的限制（如实列出）

1. **真实 GitHub 联网全链路仍未实测**：FIX-11 的离线集成仅替换 GitHub HTTP（REST/GraphQL 固定响应）与远端 Git（本地临时仓库）两个外部边界，未在带 `GITHUB_TOKEN` 的真实网络环境回放；真实限流/重试/网络异常恢复分支目前仅由单测覆盖。
2. **两层离线验证并存**：F07 离线演示与 `test_f08_e2e.py` 仍使用离线协作者与 `offline_generate_history`；真实 F02–F06 业务口径由 `test_f08_integration_real.py` 与 Run7 副本独立 HISTORY 任务验证。两层测试的 git 仓库均为本地临时仓库，不代表远端仓库状态。
3. **迁移未应用到开发库**：`analysis.0011_f08_snapshots_jobs` 仅在副本库（0010→0011 升级）与空库全新安装验证通过；`qwerty.sqlite3` 仍停在 0010，演示前需先执行 `python manage.py migrate`。
4. **Run7 数值来自副本登记**：3.50（5/143）在 `var/tmp` 副本库 + 副本快照目录上通过独立 HISTORY 任务复算；原始 `qwerty.sqlite3` 与 `var/trace*`、`var/f04`、`var/f05`、`var/trace_repos` 保持只读未改写。
5. **未新增模型字段/迁移、未改前端、未改 F01–F07 功能**；FIX-12 的 `UNEXPECTED_ERROR` 为任务级错误码（未新增 `StageFailure` 枚举）。
6. **1 个预期 warning**：`test_reject_duplicate_entry` 构造重复 ZIP 条目触发 `zipfile` UserWarning。

## 13. F08.3 局部修订验收（FIX-15 / FIX-16，2026-12-20）

> 第四轮仅修两个已复现缺陷（BUG-01 TRACE 恢复、BUG-02 租约接管写入），严格限范围：
> 不改 F01–F07 业务语义、不改前端、不新增模型/迁移/数据库/业务包、不 commit/push；
> 原始 `qwerty.sqlite3` 与 `var/trace*`、`var/f04`、`var/f05`、`var/trace_repos` 未改写。

### 13.1 整改对照

| 编号 | 审查问题 | 整改（代码/机制） | 验证 |
|---|---|---|---|
| FIX-15（BUG-01，高） | 真实业务 TRACE SUCCESS 后修改 edges.csv / 丢失 TRACE 目录，CHANGES 中断重试报 `[TRACE_RUN_READONLY]` 无法恢复 | 禁止取消 TraceRun 只读保护；`core/trace_report.py` 新增 `export_from_db()` 从冻结 DB 只读重导出；`adapters._reexport_trace_readonly` 校验 TraceRun/采集运行/规则版本/锚点/回执与证据摘要，`FrozenCollection.validate()` 查漂移，新目录重导出后按原产物清单逐文件 `(bytes, sha256)` 核对；真实业务 `run_trace` 对既有 SUCCESS TraceRun 路由到只读重导出（离线注入路径保持原行为） | `test_f08_recovery.py`：TEST-01 改 `edges.csv` 恢复成功、仅 1 条 TraceRun、产物清单一致；TEST-02 删整目录自动重建；漂移用例改冻结 IssueSnapshot 后 `FAILED / TRACE_INPUT` 拒绝恢复、无快照 |
| FIX-16（BUG-02，高） | Worker A `claim_next()` 领取后 DB 已 RUNNING，旧 `claimed` 判断为 False 跳过租约检查；A 继续运行覆盖 Worker B 状态为 SUCCESS、`lease_owner=""` | `pipeline.py` 新增 `new_lease_token()`（每次领取生成独立令牌，沿用 `lease_owner` 字段）、`_acquire_execution_lease()` 原子确认/接管；`execute_job` 以实际租约持有关系判断写入权限；`_complete_step`/`_handle_stage_failure`/`_handle_unexpected_failure`/`_finish_success` 全部在条件续租后用 `filter(pk, state="RUNNING", lease_owner=owner).update(...)` 原子写并检查受影响行数；`recover_interrupted` 条件更新；`run_worker` 每次领取新令牌；`adapters._ensure_lease` 守阶段入口、HISTORY、暂存登记/各 section 发布、`run_publish` 原子事务；EXPORT bundle 登记与最终 SUCCESS 同事务；`tests/f08_runner.py` 崩溃恢复确定性回收遗留 RUNNING | `test_f08_recovery.py`：TEST-03 真实 claim_next→执行中转移租约给 B，A 不写 SUCCESS 且补充 A 抛 StageFailure 不写 FAILED，DB 保持 B 的 RUNNING/lease_owner；TEST-04 PUBLISH 前失租约不产生 `snapshot_published`、快照仍 provisional、网关不可见；补充 EXPORT 失租约不登记 bundle Artifact |

### 13.2 测试与静态检查（本轮最新）

| 项目 | 命令 | 结果 |
|---|---|---|
| 全量回归 | `.\.venv\Scripts\python.exe -m pytest -q` | **642 passed, 3 deselected, 1 warning**（330.30s） |
| F08+C0 门禁 | `pytest tests/test_f08_*.py tests/test_c0_contracts.py -q` | **129 passed, 1 warning**（65.91s）：F08 100（jobs 24 / pipeline 15 / bindings 12 / bundle 24 / commands 3 / e2e 7 / fixes 7 / integration_real 1 / recovery 7）+ C0 29 |
| F08.3 专项 | `pytest tests/test_f08_recovery.py -q` | **7 passed**（17.51s） |
| F02–F07 回归 | `pytest tests/test_f02_*.py tests/test_f03_*.py -q`；`pytest tests/test_f04_*.py tests/test_f05_*.py tests/test_f06_*.py tests/test_f07_*.py -q` | **480 passed**（F02–F03：255 passed, 3 deselected，89.27s；F04–F07：225 passed，103.55s；合计 192.82s） |
| Django 检查 | `manage.py check` | System check identified no issues（0 silenced） |
| 迁移一致性 | `manage.py makemigrations --check --dry-run` | No changes detected |

> 1 个 warning 为 `test_f08_bundle.py::test_reject_duplicate_entry` 故意构造重复 ZIP 条目触发的 `zipfile` UserWarning，属预期。
> 说明：全量回归按“桌面环境短暂离线后恢复”要求重新执行；F02–F07 分两批前台执行，避免后台任务受环境波动影响。

### 13.3 F08.3 改动文件汇总

| 模块 | 文件（相对项目根） |
|---|---|
| F08.3 代码 | `core/trace_report.py`（新增 `export_from_db`）、`analysis/services/adapters.py`（只读重导出恢复 + `_ensure_lease` 守卫）、`analysis/services/pipeline.py`（独立租约令牌、原子领取/续租、全链路条件状态写入） |
| F08.3 测试 | `tests/test_f08_recovery.py`（新建 7 例）、`tests/f08_runner.py`（崩溃恢复确定性回收 RUNNING） |
| 文档 | `docs/F08-operations.md`（6.4/6.5、12.2.2、错误码、测试计数、限制）、`docs/F06-F08-acceptance.md`（§13）、`README.md`（F08.3 说明） |
| 验收日志（`var/tmp`，非运行时数据） | `f08c0_f083.log`、`f02f03_f083.log`、`f04f07_f083.log`、`full_pytest_f083.log` |

### 13.4 仍存在的限制（如实列出）

1. **真实联网全链路仍未实测**：F08.3 的真实业务集成测试仍仅替换 GitHub HTTP 与远端 Git 两个外部边界，未在带 `GITHUB_TOKEN` 的真实网络环境回放；真实限流/重试/网络异常恢复分支仅由单测覆盖。
2. **TRACE 重导出不修复旧目录**：损坏或丢失的旧 TRACE 目录不会被原地修复，恢复产物写入全新目录并由上下文接管；若冻结输入漂移（DB 冻结快照表被改写等），系统拒绝恢复并要求新建任务，不自动修复数据库。
3. **单机 SQLite 租约语义**：租约令牌复用 `lease_owner` 字段（无新增字段/迁移），条件 UPDATE 依赖单机 SQLite 串行写；不覆盖多主机分布式锁/时钟漂移场景。旧 Worker 在下一检查点（阶段结束、写库前、发布/登记前）停止；若外部协作者正在执行不可中断长操作，其本地临时副作用可能到返回后才被拒绝，但不会写入 DB 状态或登记产物。
4. **迁移未应用到开发库**：`analysis.0011_f08_snapshots_jobs` 仍未应用到 `qwerty.sqlite3`（原始库保持只读，仍停 0010）；演示前需先执行 `python manage.py migrate`。
5. **未改前端/未改 F01–F07/未新增模型迁移**；未 commit/push。
6. **1 个预期 warning**：`test_reject_duplicate_entry` 触发 `zipfile` UserWarning。

## 14. F08.4 BUG-03 最小修复验收（2026-12-20）

> 第五轮仅修 P1 边界缺陷 BUG-03：HISTORY 执行中租约失效后旧 Worker 仍登记历史
> 产物。不改前端/F01–F07 业务语义，不新增模型/迁移/数据库/业务包，不 commit/push；
> 原始 `qwerty.sqlite3` 与 `var/trace*`、`var/f04`、`var/f05`、`var/trace_repos` 未改写。

### 14.1 BUG-03 整改对照

| 项目 | 内容 |
|---|---|
| 缺陷 | Worker A 进入 HISTORY，`_ensure_lease(ctx)` 通过后执行真实 Git 历史分析；期间租约被 Worker B 接管，A 继续生成并在最终 `storage.publish_section` 登记 5 条 `history_*` Artifact |
| 修复 | `history.generate_history` 新增可选 `lease_guard` 回调（默认 None，保持既有调用与独立 CLI `manage.py history` 兼容）；历史遍历/计算与 staging 文件生成先完成，最终发布改为 `transaction.atomic()` 内先校验 `lease_guard()`：False 则抛 `GatewayError("LEASE_LOST")`，不调用 `publish_section`、不登记 Artifact、不写发布状态，`finally` 清理 staging；True 时在同一事务内计算 `next_revision` 并发布 5 条历史 Artifact |
| 接入 | `adapters.run_history` 保留调用前 `_ensure_lease(ctx)`，真实历史服务路径传入 `lease_guard`；捕获 `GatewayError("LEASE_LOST")` 转 `StageFailure("LEASE_LOST")`，pipeline 立即停止且不写步骤/终态、不覆盖 B 的 `RUNNING`/`lease_owner`；离线注入 `_history_fn` 路径保持旧签名 |
| 其他阶段 | F04/F05 产物登记在 `STAGE_SNAPSHOT` 的 `_register_provisional` 租约守卫内；PUBLISH/EXPORT bundle 由 FIX-16 的 `run_publish` 原子守卫与 `_finish_success` 受保护事务覆盖，保持不变 |

### 14.2 新增回归测试

`tests/test_f08_recovery.py::test_history_mid_takeover_blocks_artifact_publish`：
真实业务离线集成环境，Worker A `claim_next` 领取后执行 ANALYZE 到 HISTORY；
monkeypatch 真实 `history_git.list_first_parent`，在历史分析执行中触发租约过期回收
→ `jobs.retry` → Worker B `claim_next` 接管；断言 A 完成后任务保持 B 的
`RUNNING`/`lease_owner`、未写终态、无任何 `history_*` Artifact、快照仍 provisional、
无残留 staging；随后 B 接管重试成功，登记 5 条 `history_*` Artifact，任务 SUCCESS
且快照转正可见（兼作正常单 Worker HISTORY 登记成功的对照）。

### 14.3 测试与静态检查（本轮最新）

| 项目 | 命令 | 结果 |
|---|---|---|
| F08.3/F08.4 定向 | `pytest tests/test_f08_recovery.py tests/test_f08_integration_real.py -q` | **9 passed**（21.73s） |
| F08+C0 门禁 | `pytest tests/test_f08_*.py tests/test_c0_contracts.py -q` | **130 passed, 1 warning**（73.76s，复跑确认）：F08 101（含 recovery 8）+ C0 29 |
| 全量回归 | `.\.venv\Scripts\python.exe -m pytest -q` | **643 passed, 3 deselected, 1 warning**（305.37s） |
| Django 检查 | `manage.py check` | System check identified no issues（0 silenced） |
| 迁移一致性 | `manage.py makemigrations --check --dry-run` | No changes detected |

> 1 个 warning 为 `test_f08_bundle.py::test_reject_duplicate_entry` 故意构造重复 ZIP 条目触发的 `zipfile` UserWarning，属预期。

### 14.4 F08.4 改动文件汇总

| 模块 | 文件（相对项目根） |
|---|---|
| F08.4 代码 | `analysis/services/history.py`（`lease_guard` + 最终发布原子事务/失租清理）、`analysis/services/adapters.py`（真实 HISTORY 传 `lease_guard` 并转换 `LEASE_LOST`） |
| F08.4 测试 | `tests/test_f08_recovery.py`（新增 `test_history_mid_takeover_blocks_artifact_publish`） |
| 文档 | `docs/F08-operations.md`（6.6、12.2.3、错误码、测试计数）、`docs/F06-F08-acceptance.md`（§14）、`README.md`（F08.4 说明） |
| 验收日志（`var/tmp`，非运行时数据） | `f08c0_f084_recheck.log`、`full_pytest_f084.log` |

### 14.5 仍存在的限制（如实列出）

1. **真实联网全链路仍未实测**：真实业务集成仍仅替换 GitHub HTTP 与远端 Git 两个外部边界；BUG-03 测试通过 monkeypatch `history_git.list_first_parent` 在真实历史分析中注入租约转移，不改变真实历史计算/发布实现。
2. **单机 SQLite 租约语义**：HISTORY 最终发布依赖单机 SQLite 事务串行写；旧 Worker 若在租约丢失前已完成发布，则 B 重试会复用既有相同输入摘要的历史版本（不重复登记），符合幂等语义；若租约丢失发生在最终发布事务前/内，旧 Worker 放弃登记并清理 staging。
3. **HISTORY 长操作的本地副作用**：A 在租约丢失后仍可能在本地 staging 中写完临时文件后才在最终发布事务失败并被清理；不会产生任何 Artifact 行或发布状态。
4. **迁移未应用到开发库**：`analysis.0011_f08_snapshots_jobs` 仍未应用到 `qwerty.sqlite3`（原始库只读，停 0010）。
5. **未改前端/未改 F01–F07 业务语义/未新增模型迁移**；未 commit/push；1 个预期 `zipfile` UserWarning。