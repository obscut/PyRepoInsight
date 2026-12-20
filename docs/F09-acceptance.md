# F09 工程发布与最终交付——验收记录（v3.0.0-rc.2）

> 日期：2026-12-20
> 范围：F09.1 源码审计与发布白名单、F09.2 演示配置与一键安装/启动/停止、F09.3 README/开源规范/CI、
> F09.4 独立解包自动化验收（R01–R10）、F09.5 确定性封包与版本冻结（rc.1 → rc.2），
> 以及 L01 真实联网全链路实测（Web 提交 ANALYZE → 真实 GitHub API / git → 11 阶段 → 快照可见 → Web 提交 EXPORT → 下载 → 离线复算）。
> 约束：未改 F01–F08 已验收业务语义与统计口径；未迁移/未改写开发库 `qwerty.sqlite3`；未 commit / push / 打标签；
> L01 仅以只读令牌在隔离库中执行，凭据不写入任何证据文件。

## 1. 交付物

| 交付物 | 位置 | 说明 |
|---|---|---|
| 源码包 | `dist/v3.0.0-rc.2/PyRepoInsight-v3.0.0-rc.2-source.zip` | 根目录 `PyRepoInsight-v3.0.0-rc.2/`，330 个纳入文件（含新增的 `docs/F10-F14-enhancement-plan.md`，另含包内 `RELEASE-MANIFEST.json`）；`dist/` 写入 `.gitignore`，不入库 |
| 包外摘要 | `dist/v3.0.0-rc.2/SHA256SUMS` | `sha256sum` 格式，对应 ZIP 整包（摘要以该文件与 `release-checks.json` 的 `zip_sha256` 为准） |
| 验收证据 | `dist/v3.0.0-rc.2/release-checks.json` | 机器可读：`zip_sha256`、`BUILD-*` 与 `R01`–`R10`/`L01` 逐项 `status/actual/evidence/failure_reason` |
| 安装/启动/停止 | `scripts/setup.ps1`、`scripts/start.ps1`、`scripts/stop.ps1`（辅助 `demo_spawn.py`、`demo_check.py`） | UTF-8 BOM，兼容 Windows PowerShell 5.1 与 PowerShell 7 |
| 审计与打包 | `scripts/release_manifest.py`、`audit_release.py`、`build_release.py`、`smoke_release.py` | 白名单 + 敏感扫描 + 确定性 ZIP + 验收流水线（含 `--live` 的 L01 真实联网验收） |
| 演示配置 | `config/demo_settings.py`、`analysis/services/demo.py` | `var/demo/` 隔离；服务端仅放行 EXPORT（`DEMO_MODE_RESTRICTED` → HTTP 403） |
| 文档 | `README.md`、`docs/F09-quickstart.md`、`CHANGELOG.md`、`THIRD_PARTY_NOTICES.md` | 正式首页 + 5 分钟上手手册 + 版本记录 + 第三方依赖与许可 |
| CI | `.github/workflows/test.yml` | `core`（Linux：审计/构建/迁移/夹具/全量 pytest）与 `windows-scripts`（PS 5.1 解析 + 打包 + smoke 子集） |
| F09 自动化测试 | `tests/test_f09_release.py`、`tests/test_f09_demo.py`、`tests/test_f09_scripts.py` | 审计/打包/演示守卫/脚本与文档一致性（不启动真实服务） |

> `v3.0.0-rc.1`（同日、同一工作区快照，R01–R10 PASS、L01 `NOT_RUN`）已被 `rc.2` 取代；`rc.2` 相对 `rc.1` 的变更：
> 新增 `smoke_release.py` 的 L01 实现与 `--live/--live-token/--live-repo/--live-window` 参数；修复 L01 实测暴露的
> `core/fetchrepo.py` git 鉴权阻塞缺陷；新增 1 项单元测试并更新本文档、README、quickstart、CHANGELOG、发布计划状态行。

## 2. 验收环境

| 项 | 值 |
|---|---|
| 系统 | Windows 11（本机开发环境，10.0.26300） |
| Python | 3.13（`.venv` 独立虚拟环境，`python -m venv` 创建） |
| Shell | PowerShell 7（`pwsh`）执行验收脚本；`start/setup/stop.ps1` 同时通过 Windows PowerShell 5.1 语法解析 |
| Git | 2.55；L01 中由 `core/fetchrepo.py` 调用（走系统 `git`，禁用凭据助手与终端提示） |
| 数据库 | 演示库 `var/demo/qwerty.sqlite3`（0011 `0011_f08_snapshots_jobs`）；L01 隔离库 `<验收目录>/l01-real/qwerty.sqlite3`；开发库 `qwerty.sqlite3` 只读对比校验 |
| 联网（仅 L01） | GitHub REST API + `https://github.com/pallets/markupsafe.git`；设备环境变量提供只读令牌（仅注入 L01 子进程环境，不落盘、不进日志与证据） |
| L01 输入 | 仓库 `pallets/markupsafe`（默认分支 `main`，锚点 `4e111271b1494995708a9e878a10829b5e10c7ba`）；窗口 `2024-01-01T00:00:00Z..2024-04-01T00:00:00Z`；ANALYZE 固定 `profile=research` |

## 3. 验收方法（可复现）

在仓库根（或任意解包目录，仅需 Python 3.11+ 与 PowerShell；不依赖 `.venv`）：

```powershell
# 1) 审计工作区
python scripts/audit_release.py

# 2) 生成源码包（默认 dist/v3.0.0-rc.2/；含重复构建一致性检查）
python scripts/build_release.py

# 3) 独立解包验收：默认离线 R01–R10（约 12 分钟；R08 含全量 pytest）
python scripts/smoke_release.py `
  --package dist/v3.0.0-rc.2/PyRepoInsight-v3.0.0-rc.2-source.zip `
  --dev-db qwerty.sqlite3

# 4) 追加 L01 真实联网全链路（需环境变量 GITHUB_TOKEN 或 GH_TOKEN；显式授权）
$env:GITHUB_TOKEN = "<只读令牌>"
python scripts/smoke_release.py `
  --package dist/v3.0.0-rc.2/PyRepoInsight-v3.0.0-rc.2-source.zip `
  --dev-db qwerty.sqlite3 --live
```

说明：

- `smoke_release.py` 把源码包解压到系统临时目录下**含空格与中文**的独立路径（不在工作区内），
  后续 R02–R10 全部在该解包目录或其派生的干净目录执行，不复用开发工作区的 `.venv`、数据库与 `var/`；
- 每完成一项检查立即写入 `release-checks.json`；任一项 `FAIL` 不中断其余检查，最终汇总退出码 0/1；
- R03–R06 使用随机空闲端口（18000 起）与 `start.ps1 -Port`，所有子进程在结束时由 `stop.ps1` 清理；
- L01 使用独立端口（18600 起）与独立目录 `<验收目录>/l01-real/`，自行生成派生配置 `l01_settings.py`
  （`from config.settings import *` 后仅覆盖数据库/快照/原始响应/工作区/静态目录到该隔离目录），
  由 `scripts/demo_spawn.py` 启动独立的 `pipeline_worker` 与 `runserver --noreload`，结束即按 PID 进程树结束并核对无残留；
- L01 的授权规则：只有检测到令牌但未显式加 `--live` 时报错退出（不悄悄联网）；无令牌/未加 `--live` 时记 `NOT_RUN`；
  证据文件只记录路径、摘要、计数与判定文字，不含凭据与命中值；
- 复测与证据合并：同一源码包（`zip_sha256` 一致）上以 `--checks <子集>` 复测（如仅重测 L01）时，`write_evidence` 只替换本次执行的检查项，
  保留既有 `R01`–`R10` 与 `BUILD-*` 记录并重算汇总；全量运行（`--checks` 为全部项）或源码包已变化时不保留旧记录。
  子集复测须使用与全量运行相同的 `--work` 目录（复用已解包源码与 `.venv`）；若连同 R01 一起跑，R01 会重新解包并清空解包目录，
  需再经 R02 重建 `.venv`，故子集复测取 `--checks R01,R02,L01` 约 4–5 分钟。

## 4. 验收结果（R01–R10 + L01）

> 状态以 `dist/v3.0.0-rc.2/release-checks.json` 为准；下表为对该包一次完整执行的摘要。

| 编号 | 验收项 | 通过条件 | 结果 |
|---|---|---|---|
| R01 | 源码包完整性与解包 | 逐文件大小与 SHA-256 匹配清单；无运行期/敏感文件；SHA256SUMS 一致 | **PASS**：解包至含空格与中文路径；330 个文件逐项匹配（字节数 + SHA-256）；无清单外文件；无敏感/运行期文件；ZIP SHA-256 与 `SHA256SUMS` 一致 |
| R02 | 全新安装 | 两次 `setup.ps1` 退出 0；空库迁移到 0011；五套夹具各 1 个快照；第二次全部复用；开发库 SHA 不变 | **PASS**：两次 `setup.ps1` 均退出 0；迁移 `0011_f08_snapshots_jobs`；五套夹具各 1 个快照（第二次 5 套全部“已存在（复用）”）；开发库 SHA-256 前后一致 |
| R03 | 离线启动 | 携带假 Token 启动后 `/`、`/app/` 八入口 200；CSS/JS 本地加载、无外链；重复启动返回“已在运行”且进程数不变 | **PASS**：注入假 `GITHUB_TOKEN`/`GH_TOKEN` 后启动成功（脚本已清除令牌）；`/` 与八入口（总览/仓库/任务/对比/关联边/代码分析/统计/导出）均 200；`/static/app.css`、`/static/app.js` 本地加载且页面无外链；重复 `start.ps1` 返回“已在运行”（退出 0），Web/worker 进程数不变 |
| R04 | 浏览与多仓比较 | alpha/beta/gamma/empty/partial 均可浏览并标注 `FIXTURE`；alpha+beta 比较 200 且参与快照数 2；alpha+gamma 返回 409（`INCOMPATIBLE`） | **PASS**：五个快照页均 200 且标注 `FIXTURE`；alpha+beta 比较 200、参与快照数 2；alpha 研究页 200 并按原样展示“主统计未获批”与 RQ2 区块；alpha+gamma 返回 409（`INCOMPATIBLE`）；empty/partial 研究页 409（`REPORT_UNAVAILABLE`）；empty 关联边页 200 空态 |
| R05 | Web 导出与复算 | 提交 EXPORT → worker SUCCESS；下载摘要与任务结果/响应头一致；`verify_bundle --recompute` 退出 0；篡改 CSV 副本被拒且原包仍可用 | **PASS**：Web 提交 EXPORT → worker 执行 SUCCESS；下载 ZIP 的 SHA-256 与任务 `result.bundle.sha256`、响应头 `X-Sha256` 一致；`verify_bundle --recompute` 退出 0；向包内 CSV 追加一行后篡改副本校验非零退出，原包复验仍退出 0 |
| R06 | 启停与异常 | 端口占用时拒绝且不误杀占用进程；未运行/重复 `stop.ps1` 退出 0；停止后无残留进程；重启后任务历史与 5 个快照仍在 | **PASS**：停止后无残留进程；端口被无关 Python 监听占用时 `start.ps1` 退出 1、提示端口占用、占用者仍存活且不留半启动进程；未运行时 `stop.ps1` 退出 0；重启后 `/app/`、任务历史（EXPORT）与 5 个快照仍在；再次停止与重复停止均退出 0 且无残留 |
| R07 | 数据库兼容 | 空库从零迁移到 0011；开发库副本（0010）升级到 0011 且原有表行数不变；开发库本体 SHA-256 不变 | **PASS**：空库 `0001 → 0011` 通过；开发库旧副本（0010，26 张 `analysis_*` 表、24595 行）在副本上升级到 0011，原有表行数全部不变；开发库本体 SHA-256 前后一致 |
| R08 | 全量回归 | `manage.py check` 0 issues；`makemigrations --check` 无漂移；pytest 零失败且通过数 ≥ 643 | **PASS**：`manage.py check` 0 issues；`makemigrations --check --dry-run` 无漂移；pytest `722 passed, 2 skipped, 3 deselected, 1 warning`（其中 3 个为默认排除的 live 用例，1 个为预期 `zipfile` 警告，2 个 skipped 为文件系统相关用例） |
| R09 | 发布可复现 | 从解包目录重建两次 SHA-256 一致且等于原包；缺迁移/缺夹具/注入假令牌三种副本均被拒绝、不产出 ZIP、拒绝信息不泄露测试值 | **PASS**：从解包目录连续两次重建 ZIP 的 SHA-256 一致且与原发布包相同；`missing-migration`、`missing-fixture`、`fake-secret` 三种问题副本均被拒绝、未产出 ZIP、拒绝信息不含假令牌值 |
| R10 | 独立使用 | 另一干净目录（含空格中文）解包 → setup → start → `/app/` → alpha+beta 比较 → EXPORT → `verify_bundle` → stop，无残留进程 | **PASS**：另一干净目录（含空格与中文路径）解包后 `setup.ps1`、`start.ps1 -Port` 成功；`/app/` 200；alpha+beta 比较 200；Web EXPORT 任务 SUCCESS；下载并 `verify_bundle --recompute` 退出 0；`stop.ps1` 退出 0 且无残留进程 |
| L01 | 真实联网 ANALYZE 全链路 | 显式 `--live` 且有令牌时，在隔离库中由 Web 发起真实采集，核验 11 阶段、快照可浏览、Web 导出、下载摘要一致与离线复算 | **PASS**：隔离库 + 独立 worker/Web 进程（端口 18600+）；Web 提交 ANALYZE（`pallets/markupsafe`，窗口 `2024-01-01T00:00:00Z..2024-04-01T00:00:00Z`）→ 真实 GitHub API/git 完成 11 个阶段全部 SUCCESS（PREPARE→COLLECT→EVIDENCE→FREEZE→TRACE→CHANGES→REPORT→STAGE_SNAPSHOT→HISTORY→VALIDATE→PUBLISH，11 个阶段合计约 2 分钟）→ 新快照总览、`/app/repos/?repo=pallets/markupsafe`（含仓库名与新快照 id）、关联边/代码分析/统计/导出四子页均 200 → Web 提交 EXPORT SUCCESS → 导出页下载 ZIP，SHA-256 与任务 `result.bundle.sha256`、响应头 `X-Sha256` 三者一致 → `verify_bundle --recompute` 退出 0；任务与快照 id、交付包字节数见 `release-checks.json` 的 L01 条目；结束后无残留进程，开发库 SHA-256 不变。状态口径：仅“未授权/无令牌”记 `NOT_RUN`；显式 `--live` 实际执行后未通过的 L01 记 `FAIL`（汇总返回非零） |

L01 首次试跑记录（问题复现，作为修复依据保留）：

- 现象：在 rc.1 包（旧 `core/fetchrepo.py`）上首次执行 L01 时，任务停在 `PREPARE` 阶段 RUNNING；进程表可见
  `git clone https://github.com/pallets/markupsafe.git`、`git-remote-https` 与 `git credential-manager get` / `git-credential-manager get` 常驻不退出。
- 根因（已实测确认）：旧实现对 git HTTPS 注入 `Authorization: Bearer <token>`；GitHub 的 git smart HTTP 端点不接受 Bearer
  （同环境下 Bearer 头 `git ls-remote` 退出 128 “could not read Username”，Basic 头退出 0），于是 git 退回调用系统凭据助手
  （Git Credential Manager）尝试交互式取凭据；无人值守的 worker 中该步无限阻塞，且 `subprocess.run(timeout=...)` 仅结束
  `git.exe` 本身、遗留子进程占住输出管道，超时后仍无法返回，匿名回退路径也就走不到。
- 修复：见 §6 第 7 条。修复后以真实令牌执行 `fetch_repository("pallets","markupsafe",…)` 20.0 s 完成克隆 + PR 引用拉取，
  返回锚点 `4e111271…`、无 `pr_refs_warning`；以无效令牌执行则在 12.9 s 内快速失败并匿名回退成功，均无残留 git/凭据进程。
- 验收过程中的一次瞬态网络失败（暴露了 L01 状态判定缺陷，已修复）：rc.2 打包后的某次全量复跑中，L01 的 ANALYZE 在 COLLECT 阶段
  因 `GitHubError: network error on https://api.github.com/repositories/734244/issues?...: [WinError 10060]`（TCP 连接超时）终态
  FAILED；旧实现把“已执行的 L01 失败”也记成 `NOT_RUN` 且汇总退出码为 0。修复后：仅未授权/无令牌记 `NOT_RUN`，已执行失败记 `FAIL`
  并返回非零；并在 L01 内对瞬态网络错误（`GitHubError: network error`，如 `WinError 10060` 连接超时）按 10s/30s/60s 退避
  自动重试 ANALYZE（最多 4 次尝试，见 §6 第 8 条）。
- 网络路径实测（据此确定 L01 直连执行、不设代理）：本机直连 `api.github.com` 呈阵发波动（抽样 6 次：4 次约 1s 成功、2 次 6s 超时；
  此前多次抽样 3/6、3/4、4/6、5/5 不等），成功约 1s、失败为 `WinError 10060` 超时。给子进程设 `HTTPS_PROXY` 走本机代理时，
  `git clone https://github.com/pallets/markupsafe.git` 实测 21s 后以 `TLS connect error: error:0A000126:SSL routines::unexpected eof while reading`
  （退出 128）失败，而同样命令直连 5s 成功（退出 0）——故 L01 子进程不设 `HTTP(S)_PROXY`，直连 + L01 内置的 4 次退避重试跨越网络抖动窗口。
- 另一次 L01 失败（`URLError: [WinError 10061] 目标计算机积极拒绝`，约 12–13s 即失败；隔离库中 ANALYZE 刚进入 PREPARE，
  Web 日志停在任务页/状态轮询 200 之后）暴露了“弹黑窗”缺陷：`scripts/demo_spawn.py` 旧实现仅用
  `DETACHED_PROCESS | CREATE_NEW_PROCESS_GROUP`，`python.exe` 这类控制台程序会为 worker 与 Web 各分配一个可见的控制台窗口
  （实测子进程 `GetConsoleWindow()` 非 0 且 `IsWindowVisible()` 为真），窗口被关闭后 Web/worker 随之退出，轮询即连接被拒。
  修复：因 `CREATE_NO_WINDOW` 与 `DETACHED_PROCESS` 同用时被系统忽略，改用 `CREATE_NO_WINDOW | CREATE_NEW_PROCESS_GROUP`
  （实测子进程 `GetConsoleWindow()==0`、无窗口，且仍不继承调用方标准输出管道句柄）；新增测试
  `tests/test_f09_scripts.py::test_demo_spawn_child_has_no_console_window`。同一修复也消除了演示模式 `start.ps1` 弹黑窗的问题。

## 5. 回归与静态检查（工作区）

| 项目 | 命令 | 结果 |
|---|---|---|
| 源码审计 | `python scripts/audit_release.py` | PASS：纳入 330 个文件、5,102,161 字节；迁移 0001–0011 连续；无阻断项、无疑似敏感命中 |
| 全量回归 | `.\.venv\Scripts\python.exe -m pytest -q` | **722 passed, 2 skipped, 3 deselected, 1 warning**（基线 643 + F09 新增 77 项 + 本轮新增 4 项：`test_f03_batch1.py` 的 git 鉴权断言、`test_f09_scripts.py` 的 L01 参数静态断言、同包复测证据合并用例与 demo_spawn 子进程无控制台窗口用例；3 个 live 默认排除；1 个预期 `zipfile` 警告） |
| Django 检查 | `.\.venv\Scripts\python.exe manage.py check` | System check identified no issues (0 silenced) |
| 迁移一致性 | `.\.venv\Scripts\python.exe manage.py makemigrations --check --dry-run` | No changes detected |
| 开发库保护 | `qwerty.sqlite3` SHA-256 | 全流程前后一致（`182FBFDE…D1E9FA`，R02/R07 的 `--dev-db` 校验，L01 不触碰开发库） |
| 残留进程 | 验收与 L01 结束后检查 | 无 `pipeline_worker`/`runserver`/`git`/`git-credential-manager` 残留 |

## 6. 实现说明与偏差记录

1. **演示配置的静态目录**：`config/demo_settings.py` 改写 `STATIC_ROOT` 为 `var/demo/static`
   （继承自 `config.settings` 的 `STATIC_ROOT` 读取的是环境变量，若不显式改写会落到开发目录 `var/static`）。
2. **演示模式限制**：`jobs.submit/retry` 在入队前调用 `demo.ensure_submittable`，ANALYZE/HISTORY 直接返回
   `DEMO_MODE_RESTRICTED`（HTTP 403）；worker 侧 `DemoGuardAdapter` 对非 EXPORT 任务不做任何联网/外部命令动作。
   真实配置 `config.settings` 不设置 `PYREPO_DEMO_MODE`，行为与 F08 一致。
3. **后台进程派发**：`start.ps1` 通过 `scripts/demo_spawn.py`（Windows 下 `CREATE_NO_WINDOW | CREATE_NEW_PROCESS_GROUP`，
   子进程不分配可见控制台窗口、不继承调用方标准输出句柄；不使用 `DETACHED_PROCESS`，见 §4 弹黑窗缺陷记录），
   日志重定向到 `var/demo/logs/`）启动 Web 与 worker，避免子进程继承调用方标准输出句柄导致上层管道挂起；
   `stop.ps1` 按 `var/demo/runtime/*.json` 记录的 PID + 进程启动时间校验身份后再结束进程树，不误杀无关进程。
   L01 复用同一派发器启动隔离实例（日志在 `<验收目录>/l01-real/logs/`），结束时按记录的 PID 结束进程树。
4. **无需管理员权限**：脚本不写系统环境变量、不调用 `Set-ExecutionPolicy`、不要求提权；
   `smoke_release.py` 以 `-ExecutionPolicy Bypass -File` 调用脚本，不改动持久执行策略。
5. **已知合成测试数据**：`tests/test_f03_batch4.py` 的假令牌与 `tests/test_f08_bundle.py` 的假本机路径字符串
   在 `scripts/release_manifest.py` 的 `KNOWN_SYNTHETIC` 中按“文件 + 类别”白名单放行，其余文件命中一律阻断。
6. **版本标签**：`v3.0.0-rc.1`/`v3.0.0-rc.2` 仅为版本号与包名，未创建 Git 标签；`v3.0.0` 正式交付视后续冻结安排。
   `rc.1` 的交付目录保留在 `dist/v3.0.0-rc.1/` 作为历史记录，不放行；以 `rc.2` 为准。
7. **git 鉴权与超时修复（`core/fetchrepo.py`，仅内部实现）**：
   - `_git_env()` 使用 `Authorization: basic base64("x-access-token:<token>")` 注入 `http.extraHeader`（仍只进子进程环境、不入日志），
     并设置 `GIT_TERMINAL_PROMPT=0`、`GCM_INTERACTIVE=never`；
   - `_run()` 以 `git -c credential.helper= …` 调用并统一经 `_no_prompt_env()` 传环境（匿名回退路径同样不弹凭据提示），
     鉴权被拒时立即返回错误，由 `_is_auth_blocked()` 判定后匿名重试（公共仓库）；
   - 超时改由 `Popen` + `communicate(timeout)` 控制，超时后走 `_kill_tree()`（Windows `taskkill /PID <pid> /T /F`）结束整棵进程树再抛出超时错误；
   - `fetch_repository` 的入参、返回字段（`path/remote_url/default_branch/anchor_sha/pr_refs_warning`）与“令牌只读环境变量”的约束不变；
     `tests/test_f03_batch1.py` 既有 5 项 fetchrepo 用例全部保持通过，并新增 `test_fetchrepo_git_uses_basic_auth_and_never_prompts`。
8. **L01 隔离与授权**：
   - 隔离：`<验收目录>/l01-real/` 下独立 SQLite、快照目录、原始响应目录、worker 工作区、静态目录与日志；`l01_settings.py` 仅以
     `from config.settings import *` 派生并覆盖上述路径；不读写 `qwerty.sqlite3` 与 `var/demo/`；
   - 授权：仅 `--live`（或 `--live-token`）且环境变量存在令牌时执行；检测到令牌但未显式授权则报错提示，不默认联网；
     默认全量 smoke（不带 `--live`）仍把 L01 记为 `NOT_RUN`，与发布计划“可选联网测试”的口径一致；
   - 判定：以任务 `state=SUCCESS` 且 `snapshot_id` 非空、快照总览/仓库列表（含新快照 id）/四子页均 200、EXPORT 成功且下载摘要三处一致、
     `verify_bundle --recompute` 退出 0 且输出 `OK` 作为通过条件，任一不满足即 FAIL 并附证据路径；
   - 状态语义：新增 `CheckNotRun`，只有“无令牌/未加 `--live`”才记 `NOT_RUN`；显式 `--live` 实际执行后的失败一律记 `FAIL`（不再归入 `NOT_RUN`）；
   - 瞬态网络重试：ANALYZE 终态 `FAILED` 且错误文本命中 `network error` / `WinError 10060` / `timed out` / `timeout` / `connection`
     等瞬态网络特征时，按 10s/30s/60s 退避自动重试 ANALYZE 任务（最多 4 次尝试，每次新 `request_id`；重试事实与失败任务
     id/错误摘要写入 L01 的 `actual`）；非网络类失败不重试；每次失败的任务与错误保留在隔离库中可查；
   - 复测证据合并：同一源码包（`zip_sha256` 一致）上以 `--checks R01,R02,L01` 子集复测时，只替换本次项并保留既有 R03–R10/BUILD-*；
     L01 失败后的复测可在原 `--work` 目录直接执行，不必重跑约 7–8 分钟的 R08 全量回归（`tests/test_f09_scripts.py` 有专门用例覆盖）；
   - 网络路径：L01 子进程继承调用方环境，Python 客户端（`urllib`）与 git 都会遵循 `HTTPS_PROXY`/`HTTP_PROXY`/`NO_PROXY`；
     本机实测直连 `api.github.com` 阵发超时（`WinError 10060`，成功约 1s、失败 6–21s），而经本机代理 `git clone` 必以
     `TLS connect error … unexpected eof` 失败、直连 5s 成功，故 L01 以直连执行（不设代理环境变量），由 L01 内置的 4 次退避重试
     跨越网络抖动窗口。此为运行环境网络配置，不写入源码与证据。