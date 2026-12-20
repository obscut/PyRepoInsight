# F07 · Web 操作台与可视化 — 演示与操作手册

> 模块边界：视图只通过 `analysis.services.gateway` 的模块级函数取数；不直读 ORM、不扫描 `var/`、不调用 `core/*`、模板内不重算统计。静态资源全部本地分发，断网可演示。本手册对应 C0 契约（`C0-contract.md`）与 F07 开发要求（`F07-development.md`）。

## 1. 环境与启动

- 项目根：项目所在目录（下文用 `<项目根>` 表示）
- 解释器：`.\.venv\Scripts\python.exe`（Django 5.2.x，无新增第三方前端依赖，无 npm 构建步骤）
- 操作系统：Windows + PowerShell

### 1.1 F07.1 临时验收环境（推荐，不污染主库）

临时配置 `var/tmp/ui_settings.py` 继承主设置，覆盖：数据库 `var/tmp/qwerty_ui.sqlite3`、快照根 `var/tmp/ui_snapshots`、工作区 `var/tmp/ui_pipeline`、原始载荷 `var/tmp/ui_raw`、静态收集目录 `var/tmp/ui_static`、`ALLOWED_HOSTS`（localhost / 127.0.0.1 / testserver）、`DEBUG=False`。

```powershell
$env:PYTHONPATH="<项目根>;<项目根>\var\tmp"

# 建库与迁移
.\.venv\Scripts\python.exe manage.py migrate --settings=ui_settings

# 登记脱敏夹具（不联网）：normal / normal-peer / empty / partial / gamma
.\.venv\Scripts\python.exe manage.py register_snapshot --fixture normal --settings=ui_settings
.\.venv\Scripts\python.exe manage.py register_snapshot --fixture normal-peer --settings=ui_settings
.\.venv\Scripts\python.exe manage.py register_snapshot --fixture empty --settings=ui_settings
.\.venv\Scripts\python.exe manage.py register_snapshot --fixture partial --settings=ui_settings
.\.venv\Scripts\python.exe manage.py register_snapshot --fixture gamma --settings=ui_settings

# 静态收集（DEBUG=False 下由 STATIC_ROOT 提供）
.\.venv\Scripts\python.exe manage.py collectstatic --noinput --settings=ui_settings

# 启动本机服务（--noreload，改模板后需重启监听 8017 的进程）
.\.venv\Scripts\python.exe manage.py runserver 127.0.0.1:8017 --settings=ui_settings --noreload
```

- 新操作台入口：`http://127.0.0.1:8017/app/`
- 旧站兼容路由保持不变：`/`（AnalysisRun 旧首页）与 `/runs/<int:pk>/files.csv`
- 临时环境脚本、临时库与快照目录均位于 `var/tmp/`，不复用 `acceptance_settings.py` 与 `accept_*`；未改动 `qwerty.sqlite3` 与原始 `var/` 运行目录。

### 1.2 主库直连（可选）

```powershell
.\.venv\Scripts\python.exe manage.py migrate
.\.venv\Scripts\python.exe manage.py register_snapshot --fixture normal
.\.venv\Scripts\python.exe manage.py runserver 127.0.0.1:8000
```

> 同一输入重复登记复用既有快照（`reused=True`），不重复复制。真实 Run 7 等历史结果可按 `register_snapshot` 命令说明用 `--collection/--trace/--change/--trace-dir/--change-dir/--report-dir` 登记；本模块不读取 `qwerty.sqlite3` 旧任务表。

## 2. 八入口路由表与数据来源

命名空间 `app`；表中 S 表示 `/app/snapshots/<uuid:snapshot_id>`。所有页面数据均来自 gateway-1 信封；错误信封按 `contracts.ERROR_HTTP / error_status` 映射状态码（400/403/404/409/501/500），页面渲染明确错误态，不抛 500。

| # | 入口（URL name） | 路径 | gateway 调用 | 页面内容与交互 |
|---|---|---|---|---|
| 1 | 数据总览（`overview` / `snapshot-detail`） | `/app/`、`S/` | `list_snapshots`、`get_snapshot`、`get_rows(months)`、`get_rows(hotspots)`、`get_rows(changesets)` | KPI 卡片（提交/Issue/PR/可信关联/热点等，来自快照 counts 与 history）、月度提交趋势（SVG 柱）、关联等级分布、热点文件排行、代码变化分布；下拉切换快照；历史未生成时展示对应说明，其余图表可用 |
| 2 | 仓库管理（`repos`） | `/app/repos/` | `list_snapshots(repo, page, size)` | 快照列表、按 repo 筛选、时间窗口、版本与资格（tier / `main_statistics_allowed`）、可用区块与缺失提示、历史版本（`history_version`）；分页保留筛选 |
| 3 | 采集任务（`jobs` / `job-detail` / `job-status` / `job-retry`） | `/app/jobs/`、`/app/jobs/<uuid>/`、`/app/jobs/<uuid>/status/`、`/app/jobs/<uuid>/retry/` | `list_jobs`、`submit`、`get_job`、`retry` | 任务列表；新建任务表单（ANALYZE / EXPORT / HISTORY，CSRF token，`request_id` 幂等）；任务详情、阶段、尝试次数、进度、错误信息、步骤记录；失败/可重试状态入队；`status/` 为只读 JSON 轮询端点（GET，不做变更）；重复提交保护提示 |
| 4 | 缺陷关联（`edges`） | `S/edges/` | `get_rows(edges, filters, sort, page)` | 等级（grade）、已撤销（revoked）、Issue/PR 精确筛选与全文检索；服务端排序、分页；Issue→PR→Commit 落地信息下钻（`edge.landing`）；排除原因（`exclusion_reasons`）与 landings/exclusions 分区展示 |
| 5 | 代码分析（`changes`） | `S/changes/?section=changesets\|files\|functions` | `get_rows(changesets|files|functions, filters, sort, page)` | Changeset 汇总；文件表（`file_category` / `change_type` 过滤）；函数表（PR/路径/变更类型过滤，before/after/delta CC 与 LOC、配对信息、匹配方法）；体现修复前后复杂度变化；未匹配侧留空 |
| 6 | 统计分析（`research`） | `S/research/` | `get_report` | RQ1 严格标签 / 人工复核 / 关键词回退；RQ2 各指标有效样本与有效率；RQ3 配对与 PR 分组；排除原因；`DESCRIPTIVE_READY` 与资格提示。**不显示、不暗示可做主统计**；`p_value` 为 null 时显示“—”及原因（如样本不足 / 仅探索性） |
| 7 | 仓库对比（`compare`） | `/app/compare/?snapshot=…&snapshot=…` | `compare_snapshots(ids)` | 勾选 ≥2 个快照；协议摘要（protocol / digest）、并排指标表；单指标不可用显示原因而非 0；整次拒绝（窗口/协议/重复仓库/历史不完整等）展示 gateway 返回的 `code/message` 与原因；未选满 2 个时给出提示 |
| 8 | 数据导出（`exports` / `artifact-download`） | `S/exports/`、`S/artifacts/<uuid>/` | `list_artifacts`、`open_artifact` | 产物清单（区块、类型、版本、字节数、SHA-256、Content-Type、创建时间）；下载经 `open_artifact` 校验归属与摘要后按返回的 `filename/content_type/bytes` 输出，附 `Content-Disposition` 与 `X-Sha256`；不拼接文件系统路径；跨快照访问拒绝（404）；损坏产物拒绝（`ARTIFACT_CORRUPT`）；ZIP 包有专门标记 |

### 公共导航与页头

- 侧栏：总览、仓库、任务、关联、代码、统计、对比、导出；当前快照关联页在未选快照时置灰提示。
- 页头固定：仓库、UTC 窗口、来源、锚点、运行号、规则版本、资格徽章与 warnings。
- 布局：响应式，桌面 / 平板 / 手机三档宽度无页面级横向溢出，长表由 `.table-wrap` 独立横向滚动，不撑破布局。
- 空态 / 错误态：统一组件；缺失值展示“—”，零值正常显示；比例字段 0–1，展示百分比保留两位。

## 3. 快照与历史运行切换

- 总览页下拉切换快照；仓库管理页每行进入对应快照详情。
- 详情页 URL 固定 `snapshot_id`，刷新、浏览器回退、收藏/分享均保留仓库、筛选、排序与分页。
- 历史版本信息（`history_version`、协议摘要）来自快照信封；F06 历史口径为全仓第一父链独立统计，与 F03 关联边 / F04 ChangeSet 数量不是同一口径，页面已分区标注。

## 4. 离线演示流程

### 4.1 通用走查

1. 断开外网（或浏览器开发者工具离线模式）。
2. 按 1.1 启动临时服务并登记五个夹具。
3. 打开 `/app/` 依次走查：总览 → 仓库管理 → 新建任务 → 任务详情/轮询 → 缺陷关联 → 代码分析 → 统计分析 → 仓库对比 → 数据导出。
4. 预期：图表（本地手写 SVG，见 `analysis/static/app.js`）与数据仍可读；页面不发起任何 CDN/外网请求；无第三方库加载。
5. 测试登记快照时，快照根目录重定向到 `tmp_path`，不依赖 `qwerty.sqlite3` 或 `var/`；测试不访问外网。

### 4.2 EXPORT 产物闭环（浏览器提交 → 本地 worker → 下载校验）

1. 在 `/app/jobs/` 选择任务类型 EXPORT，选择关联快照（如 fixture/alpha），提交表单（CSRF token 自动携带；`request_id` 缺失时服务端生成）。
2. 页面跳转任务详情，状态 `QUEUED`、阶段“排队中”；前端按 3 秒间隔轮询 `status/` 只读端点，终态停止。
3. 执行本地工作进程领取任务：

```powershell
.\.venv\Scripts\python.exe manage.py pipeline_worker --once --settings=ui_settings
```

4. 刷新任务详情：任务转 `SUCCESS`（进度 1/1，100%），步骤记录展示各阶段中文标签；进入该快照 `/exports/` 下载产物包，清单带 SHA-256 前 12 位与 Content-Type。
5. 失败任务演示：错误码（如 `EXPORT_BUILD_FAILED`）与中文原因可见，提供重试按钮；不暴露 Python 堆栈 / 原始 JSON。

### 4.3 ANALYZE 离线闭环（浏览器提交 → f08_runner 离线协作者 → 新快照入列表）

> 说明：`tests/f08_runner.py` 是 F08 提供的跨进程测试入口，向 RealAdapter 注入**离线边界协作者**（本地临时 git 仓库、夹具区块盖章产物、桩化采集/证据、离线历史生成）；RealAdapter 的绑定/恢复校验、ctx 写入、guard、digest、暂存/复核/发布控制逻辑全部保留真实代码路径。**真实联网采集需要 `GITHUB_TOKEN` 与真实 git 仓库，本离线路径未做联网验证。**

1. 在 `/app/jobs/` 选择 ANALYZE，填写仓库 `fixture/alpha`、窗口 `2020-01-01T00:00:00Z` → `2020-04-01T00:00:00Z`，提交；页面跳转任务详情，`QUEUED`、进度 `0 / 11`。
2. 记录任务 UUID 与表单 `request_id`（隐藏字段；缺失则服务端生成），用 runner worker 执行：

```powershell
$env:PYREPO_TEST_DB="<项目根>\var\tmp\qwerty_ui.sqlite3"
$env:PYREPO_SNAPSHOT_DIR="<项目根>\var\tmp\ui_snapshots"
$env:PYREPO_WORKSPACE_DIR="<项目根>\var\tmp\ui_pipeline"
$env:PYREPO_RAW_PAYLOAD_DIR="<项目根>\var\tmp\ui_raw"
$env:PYREPO_JOB_ID="<任务 uuid>"
$env:PYREPO_TEST_REQUEST="<提交时的 request_id>"
$env:PYREPO_REPO="fixture/alpha"
$env:PYREPO_WINDOW_START="2020-01-01T00:00:00Z"
$env:PYREPO_WINDOW_END="2020-04-01T00:00:00Z"
.\.venv\Scripts\python.exe tests\f08_runner.py worker
```

3. runner 输出 `RESULT={"state": "SUCCESS", "stage": "DONE", "snapshot_id": …}`；刷新浏览器任务详情：状态 `SUCCESS`、进度 `11 / 11（100%）`，步骤记录 11 个阶段（准备 / 采集 / 证据提取 / 冻结结果 / 追踪关联 / 变更分析 / 研究报告 / 暂存快照 / 历史生成 / 一致性校验 / 发布回执）均中文显示。
4. 关联快照链接可点；新快照出现在总览下拉与 `/app/repos/` 列表，详情页 KPI、趋势图、等级分布、热点文件、变化分布正常渲染。
5. 可用 `tests/f08_runner.py inspect` 复核任务状态、步骤与产物区块。

## 5. CSRF 与写操作说明

- 所有 POST 表单（任务提交、失败重试）在 Django 模板内携带 `{% csrf_token %}`；CSRF 中间件已开启。
- 任务提交：`request_id` 由表单隐藏字段带入，缺失则服务端生成 `uuid4`；同 `request_id` 同参数幂等复用，异参数返回 `CONFLICT`。
- 重试：仅失败/中断/部分完成状态可入队；非法或不可重试状态返回对应错误码。
- 状态端点 `/app/jobs/<uuid>/status/` 仅允许 GET，返回信封 JSON，不做任何变更。
- 前端提交防抖；轮询默认 3 秒间隔，终态（SUCCESS/FAILED/PARTIAL/INTERRUPTED）停止，网络故障提示重连。
- 变更操作禁用 GET；表单不提交 shell 参数、Git 本地路径、任意远端、凭据或资格状态。

## 6. 浏览器验收证据（UI-01 ~ UI-07）

截图目录：`docs/screenshots/f07/`（相对项目根）。验收浏览器为内置浏览器内核（本机无 Playwright，已确认 `import playwright` 失败）；视口三档：759 桌面基线、768 平板、390 手机。

### 6.1 页面走查（UI-01 / UI-03）

| 截图 | 入口 | 观察结论 |
|---|---|---|
| `01-overview.png` | `/app/` 总览 | KPI 卡片分层清晰；月度趋势、等级分布、代码变化分布 SVG 均有数据点与坐标轴；中文无乱码。 |
| `02-edges.png` | 关联边 | 等级 / 撤销 / Issue / PR 筛选区与 landings / exclusions 分区；宽表可横向滚动，未撑破布局。 |
| `03-edges-filter.png` | 关联边（grade=A） | 服务端筛选生效；URL 保留筛选参数。 |
| `04-changes-files.png` | 代码分析 · 文件表 | 文件类别 / 变更类型过滤；before/after/delta CC、LOC 配对信息完整。 |
| `05-changes-functions.png` | 代码分析 · 函数表 | 配对函数与匹配方法；未匹配侧留空显示“—”。 |
| `06-research.png` | 统计分析 | RQ1/RQ2/RQ3、排除原因、就绪门槛完整；`p_value` 为 null 显示“—（INSUFFICIENT_SAMPLE）”，不暗示主统计。 |
| `07-exports.png` | 数据导出 | 产物清单带 SHA-256 前 12 位、字节数、Content-Type；下载归属校验。 |
| `08-repos.png` | 仓库管理 | 6 个快照（5 夹具 + ANALYZE 产出），窗口、资格徽章、区块缺失提示；分页保留筛选。 |
| `13-compare.png` | 仓库对比（兼容） | alpha + beta 勾选框正常，并排指标表与快照对照；协议摘要长 digest 折行不叠压。 |
| `14-compare-incompatible.png` | 仓库对比（不兼容） | alpha + gamma 返回 **409**，展示 `INCOMPATIBLE_WINDOW` code 与中文原因。 |

### 6.2 任务创建与状态反馈（UI-04）

| 截图 | 观察结论 |
|---|---|
| `10-job-create-polling.png` | EXPORT 表单提交后页面轮询，状态/阶段实时更新。 |
| `11-job-success.png` | EXPORT 经本地 worker 转 `SUCCESS`（1/1，100%）；进度条与阶段列表渲染正确。 |
| `12-job-failed.png` | FAILED 任务展示可读中文错误（`EXPORT_BUILD_FAILED`）与可重试按钮；不暴露堆栈 / 原始 JSON。 |
| `23-job-polling.png` | ANALYZE 浏览器表单提交成功（CSRF 正常）；任务入队 `QUEUED`、阶段“排队中”、进度 `0 / 11`。 |
| `10b-analyze-success.png` | ANALYZE 经 f08_runner 离线 worker 转 `SUCCESS`，进度 `11 / 11（100%）`，11 阶段中文标签；关联快照链接可点。 |
| `24-analyze-snapshot.png` | ANALYZE 产出的新 REAL 快照总览：KPI、趋势、等级分布、热点文件、变化分布完整。 |
| `09-jobs-list.png` | 任务列表 3 条：ANALYZE SUCCESS 11/11、EXPORT SUCCESS 1/1、EXPORT FAILED；阶段中文映射生效。 |

### 6.3 空数据 / 失败 / 异常展示（UI-05）

| 截图 | 场景 | 观察结论 |
|---|---|---|
| `15-empty-edges.png` | empty 夹具（edges=0） | 中文空态提示，无空表 / 无 500。 |
| `16-report-unavailable.png` | partial 夹具缺 research | 409 友好错误态，说明缺失区块与原因。 |
| `17-error-404-snapshot.png` | 不存在快照 UUID | 404 中文错误页，不抛堆栈。 |
| `18-error-404-job.png` | 不存在任务 UUID | 404 中文错误页；status 端点同口径 404。 |

### 6.4 响应式窄屏（UI-06）

| 截图 | 宽度 | 观察结论 |
|---|---|---|
| `19-tablet-768.png` | 768 平板 | 导航横向排列；卡片与表格可用，`scrollWidth ≤ innerWidth`，无页面级横向溢出。 |
| `20-mobile-390-overview.png` | 390 手机 | 总览 KPI 纵向排列；无横向撑破。 |
| `21-mobile-390-edges.png` | 390 手机 | 筛选区与长表可横向滚动；可用。 |
| `22-mobile-390-jobs.png` | 390 手机 | 任务列表与新建表单可用；无溢出。 |

### 6.5 本轮修复的缺陷清单

1. **favicon 404**：浏览器自动请求 `/favicon.ico` 本地缺失。已在 `base.html` 头部改为内联 SVG data-URI（离线安全，无外链）。
2. **对比摘要长 digest 叠压**：meta-grid 内协议摘要与协议版本挤在同一窄格。已在 `app.css` 给 `.meta-grid code, .content code` 加 `word-break: break-all`；复验 digest 折行三行、无叠压、无横向溢出。
3. **任务阶段只显示英文码**：列表 / 详情 / 步骤记录的阶段字段为原始码。已在 `app.js` 加 `STAGE_LABELS` 中文映射（覆盖 F08 11 阶段 `PREPARE…PUBLISH`），未知阶段回退显示原名不报错；阶段单元格统一经 `stageLabel()` 渲染，11 阶段不破版。
4. **静态资源缓存导致修复不生效**：内置浏览器清缓存能力不可用。已在 CSS/JS 链接加 `?v=2` 版本号防缓存；离线存在性核对先剥离查询串再查磁盘。

## 7. 测试与验收对照

### 7.1 命令

```powershell
# F07 全量（Windows PowerShell 下显式列出文件，避免通配符不展开）
.\.venv\Scripts\python.exe -m pytest -q tests/test_f07_pages.py tests/test_f07_interactions.py tests/test_f07_offline.py

# 配置与迁移校验
.\.venv\Scripts\python.exe manage.py check
.\.venv\Scripts\python.exe manage.py makemigrations --check --dry-run

# 静态收集（临时 STATIC_ROOT，见 ui_settings）
.\.venv\Scripts\python.exe manage.py collectstatic --noinput --settings=ui_settings
```

### 7.2 本次结果

- **F07：37 passed，0 xfail**，耗时约 7s。
- **C0 契约：29 passed**。
- `manage.py check`：0 issues。
- `makemigrations --check --dry-run`：No changes detected。
- `collectstatic --noinput`：2 个本地静态文件（`app.css`、`app.js`），无重复收集告警。
- HTTP 走查（临时服务 8017）：八入口 + 五夹具 + ANALYZE 新快照的详情/edges/changes/research/exports + 任务详情/404，全部 200 或受控 409/404，无 500、无 Python 堆栈 / 原始 JSON 外露。
- 浏览器控制台：无 JS 异常；资源请求无 404/4xx（对比不兼容页的 409 为受控错误态，已在错误页展示）。

### 7.3 覆盖范围

- **FakeGateway 注入**：八入口渲染、空/缺失/404/409 态；任务提交（缺 token 403、带 token 通过、幂等、异参冲突、窗口非法 400）；重试 happy path / 404 / 状态拒绝 409；比较兼容 200 / 不兼容 409 / 单选提示；下载归属校验 / 跨快照拒绝 / 非法 UUID。
- **RealGateway 登记夹具**：只读总览、edges、files、functions、统计、产物下载；对比页对桩实现 `NOT_IMPLEMENTED`（501）容错。
- **离线断言**：页面不含 `http(s)` 外链；引用的静态文件在磁盘存在；无 `var/` 绝对路径泄露；源码与模板无 Run 7 基线硬编码数字；静态配置本地。

## 8. 已知限制与联调注意点

1. **真实联网采集未测**：ANALYZE 闭环走 `tests/f08_runner.py` 注入的离线边界协作者；真实运行需 `GITHUB_TOKEN`、真实 git 仓库与在线采集/证据/历史遍历，本环境未做联网验证。
2. **任务进度与重试语义**：真实队列心跳、租约、阶段恢复由 F08 `pipeline_worker` 提供；前端仅做轮询与状态展示，不内置执行逻辑。
3. **HISTORY 离线生成**：离线历史由协作者盖章夹具历史区块替代 F06 在线遍历；真实仓库历史口径以在线跑批为准。
4. **前端依赖**：未引入第三方图表库；如后续需 vendored ECharts，须放入 `analysis/static/` 并记录版本、来源与许可，禁止 CDN。
5. **未提交代码**：本模块未执行 commit / push；未改动 `qwerty.sqlite3` 与 `var/` 既有数据。
