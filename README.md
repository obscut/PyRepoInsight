# PyRepoInsight

Python 开源项目演化与缺陷修复分析系统 · Django + SQLite · V3.1 正式版（`v3.1.0`）

PyRepoInsight 面向 Python 开源仓库，采集 GitHub 上的 Issue / PR / 提交 / 代码差异与本地 Git 历史，
形成**可追溯、可冻结、可导出、可独立复算**的分析快照：从缺陷关联（Issue ↔ PR ↔ 落地提交）、
代码变更与复杂度度量，到文件/函数/PR 级研究样本与分组统计，再到历史版本与多仓对比。

> 当前离线样例为**脱敏合成夹具（FIXTURE）**，不代表真实仓库统计结论；真实采集需要自备 GitHub Token 并联网。
>
> 当前发布版本：**`v3.1.0`**（上一正式版 `v3.0.0`）。源码包、`SHA256SUMS` 与对外脱敏验收记录（`release-checks.sanitized.json`）位于 `dist/v3.1.0/`（亦见 GitHub Release `v3.1.0`）。
>
> V3.1.0 相比 V3.0.0（F01–F09）的实际增量：新增 F10 双仓历史比较研究脚本（`scripts/compare_study.py`，月度趋势、churn、热点集中度与严格 Bug 落地密度）；F11 可选教学实验与动态分析（属性测试/反例缩减/执行重放、分支覆盖与路径对照，独立依赖 `requirements-lab.txt`，默认关闭）；F12 静态案例导出与快照 `cases` 区块（迁移 0012，含 Halstead、文件级 MI、锚点三值分离校验、发布一致性守卫、真实 `change_run` 与窗口来源）；F13 响应式页面、只读案例查询 `/app/snapshots/<uuid>/cases/` 与只读实验中心 `/app/experiments/`；F14 联合集成、契约兼容与发布质量控制。F01–F08 既有统计口径与资格规则保持不变。
> 真实数据对比：encode/httpx 与 psf/requests 在统一窗口 `[2020-01-01, 2020-07-01)` 完成并排比较；rc.2/rc.3 的独立审查整改（FIX-01～FIX-08）已全部合入正式版。
## 项目功能

| 模块 | 能力 |
|---|---|
| 采集与证据（F02） | GitHub 列表 / PR / 提交 / Compare 采集、原始响应回放、证据补采、采集清单与回执 |
| 缺陷追踪（F03） | Issue ↔ PR ↔ 落地提交三条链路、证据分级（A/B/C…）、排除规则与诊断视图 |
| 代码变更（F04） | AST 变更匹配（函数新增/修改/未变）、文件分层、复杂度/维护性指数（radon） |
| 研究数据集（F05） | PR / 文件 / 函数三种单位样本、RQ1–RQ3 指标、分组统计与资格等级（`main_statistics_allowed` 不放宽） |
| 历史分析（F06） | 第一父链历史版本、每百次落地严格标签 Bug 提交数、热点文件、多仓并排比较 |
| Web 操作台（F07/F13） | `/app/` 八个入口：总览、缺陷关联、代码分析、统计分析、数据导出、仓库管理、任务、仓库对比；V3.1 增补总览元信息头、比较页同尺度趋势图（原始/归一化切换、缺失断线不补零）、只读案例查询 `/app/snapshots/<uuid>/cases/`（详情含桌面双栏/窄屏统一受限 Diff、Halstead 与文件级 MI 两行，全部转义）、只读实验中心 `/app/experiments/`（属性测试/动态分析/实验记录，读取 `PYREPO_EXPERIMENT_DIR`，不在线执行代码） |
| 任务编排（F08） | 本地 SQLite 任务队列（`pipeline_worker`，租约/心跳/恢复）、11 阶段 `ANALYZE`、`EXPORT` / `HISTORY`、交付包 `verify_bundle --recompute` |
| 工程发布（F09/F14） | 演示配置隔离、一键安装/启动/停止、发布白名单审计、确定性打包、独立解包验收 R01–R10 |
| 双仓比较研究（F10） | 离线脚本 `scripts/compare_study.py`：读取 ≥2 仓 F06 历史产物，输出月度趋势、每提交文本 churn、生产热点集中度（Top10 触达 ÷ 全部生产触达；路径 ≤10 时 Top10 饱和为 1.0，不可跨仓直接比较）与补充 Top3 份额、严格 Bug 落地密度（每百次第一父落地提交，与关键词回退分列；与“严格 Bug Issue 关联覆盖率”区分）；窗口/协议/完整性不一致直接拒绝；RC.2 完成 encode/httpx 与 psf/requests 统一窗口真实对比 |
| 教学实验与动态分析（F11，可选） | 默认关闭、仅本地 CLI、独立依赖 `requirements-lab.txt`：`tools/experiments/runner.py`（3 条自有性质 × 3 种子 × 300 例/60 秒预算，最小反例与重放；RC.2 补属性依据与一键重放复核 `replay.py`）、`trace_summary.py`（分支覆盖 + 限定函数追踪 + 修复前后执行路径对照，零分母记 null）、`upstream_check.py`（离线纯数学校验 + 公开回归片段复现）、`joint_view.py`（静态×动态联合展示）；教学预设缺陷不计为真实 Bug |
| 静态案例（F12） | `manage.py case_export`：从本地只读 Git 对象与 F04/F03 产物导出 `F12-cases-1` 案例（最大嵌套深度、控制结构变化、Halstead Volume/Difficulty/Effort、文件级 Maintainability Index、函数配对歧义不任选、缺失标 null 不补零、受限 Diff ≤400 行）；锚点三值分离校验（actual/expected/resolved）且缺仓库名不默认归属；发布快照前校验仓库/锚点/窗口/运行来源/origin/schema/状态，可发布为快照 `cases` 可选区块（迁移 0012） |

五个离线样例：`normal`（正常流程）、`normal-peer`（双仓比较）、`empty`（空数据）、`partial`（不完整数据）、`gamma`（历史版本与不兼容场景）。

## 系统截图

| 数据总览 | 统计分析 |
|---|---|
| ![总览](docs/screenshots/f07/01-overview.png) | ![统计分析](docs/screenshots/f07/06-research.png) |
| **缺陷关联** | **代码分析** |
| ![缺陷关联](docs/screenshots/f07/02-edges.png) | ![代码分析](docs/screenshots/f07/04-changes-files.png) |
| **任务列表** | **数据导出** |
| ![任务](docs/screenshots/f07/09-jobs-list.png) | ![导出](docs/screenshots/f07/07-exports.png) |

更多截图（比较 / 错误态 / 移动端共 25 张）见 [docs/screenshots/f07](docs/screenshots/f07) 与 [F07 演示手册](docs/F07-demo.md)。

## 技术栈

- **语言 / 运行时**：Python 3.13（最低 3.11；3.13 为当前验证基线）
- **Web**：Django 5.2（ORM、模板、管理命令、`runserver` 本机单用户）
- **存储**：SQLite（单文件；演示库 `var/demo/qwerty.sqlite3`，开发库 `qwerty.sqlite3`）
- **分析**：Git 命令行（历史/锚点）、`radon`（圈复杂度与维护性指数）、标准库 `ast` / `zipfile` / `hashlib`
- **测试**：pytest 9 + pytest-django（902 项用例：离线 897 通过、2 跳过、3 个 live 默认排除；`-m live` 显式联网）
- **前端**：Django 模板 + 本地 `app.css` / `app.js`（无第三方前端库、无 CDN、断网可用）
- **脚本**：PowerShell（安装/启停）+ Python（审计/打包/验收）
- 精度版本与许可证见 [requirements.txt](requirements.txt) 与 [THIRD_PARTY_NOTICES.md](THIRD_PARTY_NOTICES.md)

## 系统架构

```text
GitHub API ──► core/collector.py ──► 原始响应回放（raw_payloads）
                     │
                     ▼
   core/trace_*  ──► 缺陷关联（trace 区块）──┐
   core/change_* ──► 代码变更（changes 区块）─┼──► analysis/services/snapshots.py ──► 受控快照（var/*/snapshots）
   core/research_* ─► 研究统计（research 区块）┤        │
   core/history_* ─► 历史版本（history 区块）──┘        ▼
                                          analysis/services/gateway.py（统一信封 gateway-1）
                                                   │                 │
                                          analysis/web/（/app/ 八入口）   jobs/pipeline（11 阶段任务队列）
                                                   │                 │
                                                   └──── core/bundle.py（交付包 ZIP + verify_bundle --recompute）
```

- `analysis/services/gateway.py` 是 Web 与任务层的唯一数据入口（统一 `{"schema","data","warnings","error"}` 信封）；
- 快照产物只追加、不可覆盖，逐文件登记字节数与 SHA-256（`analysis/services/storage.py`）；
- 任务队列为本地 SQLite 表 + `pipeline_worker` 进程（租约令牌 + 心跳，不引入 Redis/Celery）；
- 详细文档：[F08 运维手册](docs/F08-operations.md) · [F07 演示与操作手册](docs/F07-demo.md)。

## 环境要求

- Windows 10/11 + PowerShell 5.1 或 PowerShell 7（Linux/macOS 可运行 Python 部分，`.ps1` 未验证）
- Python 3.11+（**推荐 3.13**）、Git
- 普通用户权限即可；不需要管理员权限，不修改系统 Python 与系统环境变量

## 快速安装

在解压后的项目根目录（包含 `manage.py`）打开 PowerShell：

```powershell
.\scripts\setup.ps1
```

脚本依次完成：环境检查 → 创建独立 `.venv` → 安装 `requirements.txt` → `pip check` →
Django check → 迁移演示库到 0012 → 登记五套离线样例 → 验证。可重复执行（第二次会复用已有环境与样例）。

> 若提示“禁止运行脚本”，改用 `powershell -ExecutionPolicy Bypass -File .\scripts\setup.ps1`（仅本次生效）。
> 首次安装依赖需要联网；安装完成后可断网使用。

## 软件启动

```powershell
.\scripts\start.ps1 -Port 8000      # 启动 Web + 后台 worker；默认端口 8000
# 打开 http://127.0.0.1:8000/app/   （旧版离线首页：http://127.0.0.1:8000/）
.\scripts\stop.ps1                  # 停止
```

- `start.ps1` 使用演示配置 `config.demo_settings`：数据全部在 `var/demo/`，**不读写**开发库 `qwerty.sqlite3`；
- 会清除 `GITHUB_TOKEN` / `GH_TOKEN`，禁用自动重载（`--noreload`），等待 `/app/` 可用后才返回；
- 重复启动幂等（不会产生第二个 Web 或 worker）；端口被占用时只报告、不结束无关进程；
- 演示模式只允许**浏览夹具 + `EXPORT` 导出**：提交 `ANALYZE` / `HISTORY` 会返回 403 `DEMO_MODE_RESTRICTED`；
- 日志在 `var/demo/logs/`，进程状态在 `var/demo/runtime/`。

详细步骤、体验路线与故障排查见 **[docs/F09-quickstart.md](docs/F09-quickstart.md)**。

## 离线使用

无需 Token、无需外网即可完成：

1. 浏览五套夹具（`fixture/alpha`、`fixture/beta`、`fixture/gamma`、`fixture/empty`、`fixture/partial`）的总览、缺陷关联、代码分析、统计分析、导出页；
   `fixture/alpha` 的快照额外带 `cases` 区块，可进入 `/app/snapshots/<uuid>/cases/` 查看 9 个合成案例（758/721/1032/814/792 与 901–904 状态样例），其余夹具无该区块时页面显示原因；
2. 多仓并排比较（`alpha + beta` 可比；`gamma` 等不兼容组合返回 409 与原因）；
3. 在 `/app/jobs/` 提交 `EXPORT` → 后台 worker 生成交付包 → `/exports/` 下载 `report_bundle_v1.zip`；
4. 离线复算交付包：

   ```powershell
   $env:DJANGO_SETTINGS_MODULE = "config.demo_settings"
   .\.venv\Scripts\python.exe manage.py verify_bundle <下载的 ZIP 绝对路径> --recompute
   ```

不用脚本的等价手工命令（`migrate` → `register_snapshot --fixture …` → `pipeline_worker` → `runserver`）见
[docs/F09-quickstart.md §6](docs/F09-quickstart.md#6-不用脚本的手工命令等价步骤)。

## 可选：教学实验、动态分析与离线研究脚本（F10–F12）

这些能力**默认关闭、纯离线、仅本地 CLI**，不被 Web/应用导入，不接收上传代码，不自动运行采集仓库；结果写入 `var/extensions/<id>/`，不覆盖 `var/` 既有运行与快照。

```powershell
$p = ".\.venv\Scripts\python.exe"

# F11：先装实验独立依赖（hypothesis / coverage，不写入 requirements.txt）
& $p -m pip install -r requirements-lab.txt
& $p -m tools.experiments.runner          # B1 自有教学实验 → var/extensions/F11-lab/
& $p -m tools.experiments.trace_summary   # B3 动态对照（分支覆盖 + 限定函数追踪）→ var/extensions/F11-dynamic/
& $p -m tools.experiments.upstream_check  # B2 离线纯数学校验（可选）→ var/extensions/F11-upstream/
# 未安装实验依赖时：CLI 退出码 2 并提示安装命令；pytest 对应用例自动跳过

# F10：双仓历史比较（输入为 F06 历史产物；窗口/协议/完整性不一致会拒绝）
& $p scripts\compare_study.py --repo owner-a/repo-a=var/snapshots/<id-a>/history/v1 --repo owner-b/repo-b=var/snapshots/<id-b>/history/v1 --output var/extensions/F10-study/ --experiment-id F10-study

# F12：静态案例导出（只读本地 Git 对象；输出 F12-cases-1 JSON；可选 --publish-snapshot <uuid> 发布为快照 cases 区块）
& $p manage.py case_export --repo-dir var/trace_repos/httpx --changes-dir var/f04/run7_f041_f0314 --trace-dir var/trace/run7_f0314 --cases 758,721,1032,793,814 --output var/extensions/F12-cases/
```

### 实验中心数据加载（独立解包环境）

实验中心 `/app/experiments/` 为只读视图，默认读取 `var/extensions/experiments/`；随包携带一套内置教学示例，未放入正式产物时页面先展示示例并给出加载说明。

```powershell
$p = ".\.venv\Scripts\python.exe"
# 把内置示例复制到实验产物目录（独立解包环境开箱即可看到示例结构）
& $p manage.py experiments_setup
# 从外部目录导入已有离线实验产物（每个子目录为一个实验）
& $p manage.py experiments_setup --source <外部目录>
# 或用环境变量指定产物目录，重启服务后生效
# $env:PYREPO_EXPERIMENT_DIR = "D:\path\to\experiments"
```

每个实验子目录至少含 `experiment.json`；可选 `coverage.json`、`trace.json`、`replay_commands.txt`。命令仅复制或指向离线产物，不在页面执行实验代码。

- 实验与案例结果均不作为真实仓库结论：夹具统一标记 `FIXTURE`，合成 Diff 标记 `synthetic`；
- 详情与限制见开发阶段文档（本机 `docs/F10-study.md`、`docs/F11-experiments.md`、`docs/F12-cases.md`、`docs/F13-pages.md`、`docs/F14-acceptance.md`，不随源码包分发）。

## 真实 GitHub 数据采集

真实采集使用独立配置 `config.settings`（数据库为根目录 `qwerty.sqlite3`，不限制任务类型），**不要与演示模式混用**；
需要只读 GitHub Token（环境变量 `GITHUB_TOKEN` 或 `GH_TOKEN`），只在拥有联网授权与配额时执行。

- Web 方式：`config.settings` 下启动 `runserver` 与 `pipeline_worker`，在 `/app/jobs/` 提交 `ANALYZE`（11 阶段：`PREPARE→COLLECT→EVIDENCE→FREEZE→TRACE→CHANGES→REPORT→STAGE_SNAPSHOT→HISTORY→VALIDATE→PUBLISH`）；
- 命令行方式（F02 采集示例）：

  ```powershell
  $p = ".\.venv\Scripts\python.exe"
  $env:GITHUB_TOKEN = "<只读令牌>"
  & $p manage.py collect githubtraining/hellogitworld --profile basic --window-start 2017-01-01T00:00:00Z --window-end 2018-01-01T00:00:00Z
  & $p manage.py collection_manifest 12 var/run-12.json --verify
  ```

  窗口筛选在本地执行，列表仍需翻页；只读访问，禁止把凭证写入代码、命令历史或日志。
- **真实联网全链路已在隔离环境实测通过**（`v3.1.0` 的 L01）：
  在独立库与独立 worker/Web 进程中，从 Web 提交 `ANALYZE`（`pallets/markupsafe`，2024-01-01～2024-04-01 窗口）→ 真实 GitHub API
  与 git 仓库完成 11 个阶段 → 快照在 Web 可见 → Web 提交 `EXPORT` → 下载交付包 → `verify_bundle --recompute` 退出 0。
  默认 `smoke_release.py` 不联网，L01 仍记 `NOT_RUN`；需用自有只读令牌并显式加 `--live` 才会重新执行。
- 完整命令（含高级示例与管理命令）见 [F08 运维手册](docs/F08-operations.md) 与 [F07 演示与操作手册](docs/F07-demo.md)。

## 自动化测试

```powershell
$env:DJANGO_SETTINGS_MODULE = "config.settings"
.\.venv\Scripts\python.exe -m pytest -q                      # 默认离线：全量回归
.\.venv\Scripts\python.exe manage.py check                   # Django 系统检查
.\.venv\Scripts\python.exe manage.py makemigrations --check --dry-run
.\.venv\Scripts\python.exe scripts\audit_release.py          # 发布白名单源码审计
.\.venv\Scripts\python.exe scripts\build_release.py          # 确定性打包 -> dist/<version>/
.\.venv\Scripts\python.exe scripts\smoke_release.py --package dist\<version>\PyRepoInsight-<version>-source.zip --dev-db qwerty.sqlite3
# 可选：追加 --live（需环境变量 GITHUB_TOKEN）在隔离库执行 L01 真实联网全链路
```

- 当前基线（v3.1.0）：**931 项用例：离线 926 通过、2 跳过、3 个 live 用例默认排除（`-m live` 显式运行）、1 个既有警告**；
- 测试默认离线：不访问 GitHub，不依赖 `qwerty.sqlite3`；`pytest.ini` 已配置 `-m "not live"`；F11 的 13 项实验测试在缺少 `requirements-lab.txt` 依赖时自动跳过；
- CI（`.github/workflows/test.yml`）：Ubuntu 上跑跨平台检查、发布审计/打包与全量 pytest；`lab-experiments` 作业额外安装 `requirements-lab.txt` 并运行 F11 实验/动态/重放/联合回归；Windows 上验证 PowerShell 5.1 脚本语法、确定性打包与独立解包验收（R01–R06、R09，包名取自构建记录，不硬编码版本号）；
- Windows 长路径提示：若系统临时目录过长导致测试创建目录失败（如 `WinError 206`），可将 `TMP`/`TEMP` 指向较短路径（例如 `C:\Temp`）后重新运行测试。

## 工程目录

```text
PyRepoInsight/
├── analysis/              # Django 应用：模型与迁移（0001–0012）、services、web 视图、模板、静态资源、管理命令（含 case_export）
├── config/                # settings.py（独立配置）、demo_settings.py（演示配置，var/demo 隔离）、urls.py
├── core/                  # 采集、证据、追踪、变更、研究数据集、历史、交付包、静态案例（case_metrics / case_export）等分析核心
├── tests/                 # pytest 用例（F02–F14）+ tests/fixtures/v3 五套离线夹具（normal 含 cases 区块）
├── scripts/               # setup/start/stop.ps1、compare_study.py、audit_release.py、build_release.py、smoke_release.py 等
├── tools/                 # experiments/（F11 教学实验与动态分析，独立可选依赖，随包分发）；sanitize_release_checks.py（不进入源码包）
├── docs/                  # 使用/运维手册与页面截图（screenshots/f07）
├── .github/workflows/     # CI
├── manage.py / demo.py    # Django 入口 / 旧版离线合成演示数据生成
├── requirements.txt / requirements-lab.txt（实验独立依赖）/ pytest.ini
├── README.md / CHANGELOG.md / LICENSE / THIRD_PARTY_NOTICES.md
└── dist/<version>/        # 构建产物（不入库）：源码 ZIP、SHA256SUMS、release-checks.json 与 release-checks.sanitized.json
```

## 数据安全与使用限制

- **不上传**数据库、运行数据（`var/`、`data/`）、`GITHUB_TOKEN`、`.env` 与私钥；`.gitignore` 与发布白名单双重排除；
- 原始 `release-checks.json` 含本机绝对路径、临时目录与主机名，仅作本机验收记录；对外提交前运行
  `python tools/sanitize_release_checks.py dist/<version>/release-checks.json` 生成 `release-checks.sanitized.json`，
  **不改动源码 ZIP 与 `SHA256SUMS`**，`zip_sha256`、文件清单摘要与全部验收结论逐项保留；
- 发布包由 `scripts/audit_release.py` 白名单生成：只纳入源码、迁移、模板、静态资源、测试、夹具、文档与截图；
  发现疑似凭据或开发机绝对路径即拒绝打包（只报告文件/类别/行号，不打印命中值）；
- 演示样例始终标记 `FIXTURE`，禁止把夹具数值当作真实仓库结论；
- 教学实验与动态分析（F11）默认关闭：不被应用/Web 导入、不接收上传代码、子进程剔除令牌、仅写 `var/extensions/`；未安装实验依赖时 CLI 退出码 2、测试自动跳过；
- 案例导出（F12）只读本地 Git 对象（无 checkout、禁外部 diff/textconv、仓库身份与锚点校验），失败或缺对象一律标 `null`/原因码，不补零；受限 Diff 片段公开前请核对仓库许可；
- 只支持本机单用户使用，Web 只监听 `127.0.0.1`；不适合公开部署；
- 研究资格 `main_statistics_allowed` 按 F05 规则原样展示与导出，不因演示或发布而放宽。

## 开源依赖与许可证

- 项目自身源代码采用 **[MIT License](LICENSE)** 发布（Copyright © 2026 PyRepoInsight contributors）；
- 第三方依赖、版本、来源与许可证见 **[THIRD_PARTY_NOTICES.md](THIRD_PARTY_NOTICES.md)**。

## 开发及贡献说明

- 版本记录见 [CHANGELOG.md](CHANGELOG.md)；快速上手见 [F09 快速手册](docs/F09-quickstart.md)；
- 修改分析口径（F01–F08）必须同步夹具、页面、导出与测试；发布前执行 `audit_release.py` → `build_release.py` → `smoke_release.py`（R01–R10）。