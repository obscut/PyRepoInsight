# F09 快速使用手册（安装 · 启动 · 离线体验 · 排障）

适用对象：只拿到源码包 `PyRepoInsight-v3.0.0-rc.2-source.zip` 的使用者。
目标：在**没有开发库、没有 GitHub Token、没有外网**的情况下，独立完成安装、启动、
浏览五套离线样例、双仓比较、提交数据导出并离线复算。

> 首次安装依赖（`pip install`）可能需要联网；安装完成后，浏览、比较、导出、停止均可断网使用。

## 1. 环境要求

| 项 | 要求 | 说明 |
|---|---|---|
| 操作系统 | Windows 10 / 11 | 已在本机验证；Linux/macOS 可运行 Python 部分，`.ps1` 脚本未验证 |
| PowerShell | Windows PowerShell 5.1 或 PowerShell 7（`pwsh`） | 脚本已按两者兼容编写 |
| Python | 3.11+，**优先 3.13** | 已在 Python 3.13.15 / 3.13.16 验证；更低版本未验证 |
| Git | 任意近版 Git（已验证 2.55） | 离线样例与历史功能需要 `git` 命令 |
| 权限 | 普通用户即可 | 不需要管理员权限；不修改系统 Python 与系统环境变量 |
| 路径 | 可含空格、中文 | 建议解压到有写权限的目录，例如 `D:\demo\PyRepoInsight v3` |

## 2. 三步上手

把源码包解压到任意目录（解压后根目录包含 `manage.py`、`scripts\`），在该目录打开 PowerShell：

```powershell
.\scripts\setup.ps1                  # 1) 首次安装（幂等，可重复执行；首次需联网装依赖）
.\scripts\start.ps1 -Port 8000       # 2) 一键启动 Web + 后台 worker
# 浏览器打开 http://127.0.0.1:8000/app/
.\scripts\stop.ps1                   # 3) 停止
```

- 如果系统禁止执行未签名脚本（报“无法加载文件 … 因为在此系统上禁止运行脚本”），改用：

  ```powershell
  powershell -ExecutionPolicy Bypass -File .\scripts\setup.ps1
  powershell -ExecutionPolicy Bypass -File .\scripts\start.ps1 -Port 8000
  powershell -ExecutionPolicy Bypass -File .\scripts\stop.ps1
  ```

  这只对本次进程生效，**不修改**系统执行策略，也不需要管理员权限。
- `start.ps1` 输出访问地址、数据目录、日志目录与 PID；默认端口 8000，可用 `-Port 8080` 指定。
- 重复执行 `start.ps1` 不会产生第二个 Web 或 worker（会提示“已在运行”并以 0 退出）。

## 3. 安装脚本做了什么（`setup.ps1`）

| 阶段 | 动作 | 失败时 |
|---|---|---|
| `env` | 定位项目根，创建 `var\demo\` 各子目录并检测写权限 | 提示更换有写权限的目录 |
| `python` | 依次尝试 `-Python` 参数、`PYREPO_PYTHON`、`python`、`py -3.13`、`python3`，取 3.13+（否则 3.11+ 并警告） | 提示安装 Python 3.13 或用 `-Python` 指定 |
| `git` | `git --version` | 提示安装 Git |
| `venv` | 创建/复用独立 `.venv`（不改系统 Python） | 提示删除损坏的 `.venv` 后重试 |
| `deps` | `pip install -r requirements.txt` + `pip check` | 提示检查网络或镜像源 |
| `django-check` | `manage.py check`（`config.demo_settings`） | 输出 Django 错误 |
| `migrate` | 迁移**演示库** `var\demo\qwerty.sqlite3` 到 0011 | 提示可删除演示库后重试 |
| `fixtures` | 登记 `normal` / `normal-peer` / `empty` / `partial` / `gamma` 五套离线样例 | 提示检查 `tests\fixtures\v3` |
| `verify` | `scripts\demo_check.py` 核对迁移版本与五套夹具 | 提示重新执行 setup |

安装完成后的目录（全部运行数据都与开发库隔离）：

```text
var/demo/
├── qwerty.sqlite3     # 演示数据库（Django 迁移到 0011）
├── snapshots/         # 已登记快照的受控副本
├── raw_payloads/      # 原始响应回放目录（演示模式不会写入）
├── pipeline/          # worker 工作区与交付包临时文件
├── logs/              # web.log / worker.log 及上一轮归档
└── runtime/           # web.json / worker.json（PID、端口、启动时间）
```

## 4. 演示模式能做什么、不能做什么

演示配置 `config.demo_settings` 打开 `PYREPO_DEMO_MODE = True`，服务端会：

| 操作 | 演示模式 | 说明 |
|---|---|---|
| 浏览五个夹具快照（总览、缺陷关联、代码分析、统计分析、导出） | ✅ 可用 | 样例来源一律标注 `FIXTURE`，不伪装成真实采集 |
| 多仓并排比较（如 `fixture/alpha` + `fixture/beta`） | ✅ 可用 | 不兼容组合（如 `gamma`）返回 409 与原因 |
| 提交 `EXPORT` 任务并由 worker 生成交付包 | ✅ 可用 | 纯本地：读快照产物 → 生成 ZIP → 登记产物 |
| 下载交付包并 `verify_bundle --recompute` 离线复算 | ✅ 可用 | 不依赖外网与数据库原始响应 |
| 提交 `ANALYZE`（GitHub 联网采集） | ❌ 拒绝 | 返回 403 `DEMO_MODE_RESTRICTED` |
| 提交 `HISTORY`（需要真实 git 仓库） | ❌ 拒绝 | 同上；演示夹具已自带历史区块 |
| 使用 `GITHUB_TOKEN` / 访问外网 | ❌ 不会 | `start.ps1` 会清除这两个环境变量，页面无任何 CDN/外链资源 |

> `HISTORY` 独立任务与真实 `ANALYZE` 请在独立运行配置（`config.settings`，见下文“高级：真实 GitHub 采集”）中使用。

## 5. 体验路线（离线，约 5 分钟）

1. 打开 <http://127.0.0.1:8000/app/>：默认展示第一个快照（`fixture/alpha`）的总览；
   顶部/侧栏可切换 `alpha / beta / gamma / empty / partial`。页面会显示来源 `FIXTURE`、UTC 窗口、
   资格等级与“主统计未获批”等原始判定。
2. **缺陷关联**（`/app/snapshots/<id>/edges/`）、**代码分析**（`/changes/`，可切换 changesets / files / functions）、
   **统计分析**（`/research/`）：查看边、变更集、文件、函数、RQ1–RQ3 与样本量提示。
3. **仓库对比**（`/app/compare/`）：勾选 `fixture/alpha` 与 `fixture/beta` → “比较所选快照” → 两行并排指标表。
   再勾选 `fixture/gamma` 会得到 409 与不兼容原因（窗口/协议不同）。
4. **任务与导出**（`/app/jobs/`）：类型选 `EXPORT`、快照选 `fixture/alpha` → 提交。
   任务详情页会自动轮询进度，约 2–5 秒后变为 `SUCCESS`（worker 每 2 秒领取一次）。
   在 `ANALYZE` 表单提交任意仓库会得到 403 `DEMO_MODE_RESTRICTED`——这是演示模式的预期行为。
5. 回到 `/app/snapshots/<id>/exports/`，在产物清单中点击 **↓ 下载 ZIP**（`report_bundle_v1.zip`），
   然后离线复算：

   ```powershell
   $env:DJANGO_SETTINGS_MODULE = "config.demo_settings"
   .\.venv\Scripts\python.exe manage.py verify_bundle <下载的 ZIP 绝对路径> --recompute
   ```

   预期输出 `OK：N 个条目 … manifest digest: …` 与复算 JSON；退出码 0。
   若复制 ZIP 并改动其中任一 CSV，再执行会以 `[STATISTICS_MISMATCH]`（或校验错误）退出 1，原包不受影响。
6. **停止**：`.\scripts\stop.ps1`。已登记快照与下载包保留在 `var\demo\`，下次启动仍可查询。

## 6. 不用脚本的手工命令（等价步骤）

```powershell
# 0) 在项目根打开 PowerShell
python -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements.txt

# 1) 演示配置（仅当前窗口生效）
$env:DJANGO_SETTINGS_MODULE = "config.demo_settings"
$p = ".\.venv\Scripts\python.exe"

# 2) 迁移 + 登记五套夹具
& $p manage.py migrate --noinput
foreach ($name in "normal","normal-peer","empty","partial","gamma") { & $p manage.py register_snapshot --fixture $name }
& $p scripts\demo_check.py

# 3) 终端 A：后台 worker（保持运行；Ctrl+C 结束）
& $p manage.py pipeline_worker --interval 2

# 4) 终端 B：Web（--noreload 禁用自动重载；保持运行）
& $p manage.py runserver 127.0.0.1:8000 --noreload
# 浏览器打开 http://127.0.0.1:8000/app/
```

## 7. 故障排查

| 现象 | 原因 | 处理 |
|---|---|---|
| `无法加载文件 … 未对文件进行数字签名` / “禁止运行脚本” | PowerShell 执行策略 | 用 `powershell -ExecutionPolicy Bypass -File .\scripts\<脚本>.ps1`（仅本次生效） |
| `未找到可用的 Python 3.11+` | PATH 中没有 Python 3.11+ | 安装 Python 3.13 并勾选 Add to PATH；或 `.\scripts\setup.ps1 -Python "C:\Python313\python.exe"` |
| `pip 安装依赖失败` | 首次安装需要联网 | 检查网络/代理；或先配置镜像：`.\.venv\Scripts\python.exe -m pip config set global.index-url https://pypi.tuna.tsinghua.edu.cn/simple` |
| `创建虚拟环境失败` | `.venv` 损坏或磁盘空间不足 | 删除 `.venv` 后重新运行 `setup.ps1` |
| `端口 8000 已被其他进程占用` | 其它程序占用端口 | 换端口：`.\scripts\start.ps1 -Port 8080`。脚本不会结束无关进程 |
| `服务已在端口 X 运行…不能重复启动到端口 Y` | 已启动过 | 沿用原端口访问，或先 `.\scripts\stop.ps1` |
| `演示环境未就绪` | 未执行安装或演示库被删 | 重新执行 `.\scripts\setup.ps1` |
| `start.ps1` 超时 | 端口被代理/安全软件拦截或启动失败 | 查看 `var\demo\logs\web.err.log` 末尾；确认 `http://127.0.0.1:<端口>/app/` 未被代理拦截（可设置 `NO_PROXY=127.0.0.1,localhost`） |
| worker 无日志、任务一直 `QUEUED` | worker 未运行或被结束 | 查看 `var\demo\logs\worker.err.log`；执行 `stop.ps1` 后重新 `start.ps1` |
| 完全重置演示环境 | — | 关闭服务后删除 `var\demo\`（保留 `.venv`），重新运行 `setup.ps1`；或同时删除 `.venv` 做全新安装 |

## 8. 高级：真实 GitHub 采集（独立配置，不在演示模式内）

`config.settings` 是独立运行配置：数据库为根目录 `qwerty.sqlite3`（开发库，F09 不自动迁移），
不限制任务类型。新环境若要用真实采集，**不要**直接把开发库用于演示，建议另建隔离库：

```powershell
# 示例：独立库（自行指定路径），真实配置
$env:DJANGO_SETTINGS_MODULE = "config.settings"
$env:GITHUB_TOKEN = "<只读令牌>"     # 只读令牌；不要写入代码、日志或提交到仓库
.\.venv\Scripts\python.exe manage.py migrate
# 采集、任务、worker 与 Web 用法见 README「真实 GitHub 数据采集」与 docs/F08-operations.md
```

注意：

- 真实联网全链路已在发布验收中实测通过（`v3.0.0-rc.2` 的 L01）：在独立于开发库/演示库的隔离库中，由独立 worker 与 Web 进程
  完成 Web 提交 `ANALYZE`（`pallets/markupsafe`，2024-01-01～2024-04-01）→ 11 个阶段 → 快照浏览 → Web 提交 `EXPORT` →
  下载交付包 → `verify_bundle --recompute` 退出 0；记录见 `docs/F09-acceptance.md`。
- F09 的 R01–R10 离线验收仍在无 Token、无外网的演示模式完成；默认运行 `smoke_release.py` 不联网，L01 记 `NOT_RUN`。
  如要自行复跑联网验证：在仓库/解包目录设好只读 `GITHUB_TOKEN` 后追加 `--live`
  （`python scripts/smoke_release.py --package <zip> --live` 会执行全部检查，约 13–14 分钟；只复跑联网项可加
  `--checks R01,R02,L01 --evidence <独立证据文件>`，约 5 分钟；均使用隔离库，不触碰开发库与 `var/demo`）。
- git 鉴权提示：`core/fetchrepo.py` 以 `Authorization: basic`（`x-access-token:<token>`）访问 GitHub，并禁用凭据助手/终端提示；
  若令牌无仓库读取权限，会立即失败并回退匿名克隆（仅公共仓库可用）。
- 网络提示：L01 中的 Python 客户端与 git 都遵循 `HTTPS_PROXY`/`HTTP_PROXY`/`NO_PROXY` 环境变量，但发布验收的实测结论是
  **直连执行**：本机直连 `api.github.com` 呈阵发超时，而经本机代理时 `git clone` 会以 `TLS connect error … unexpected eof` 失败
  （直连 5s 成功），因此跑 L01 时不要给子进程设代理，让 L01 直连；遇到瞬态网络错误（`GitHubError: network error`）致 ANALYZE 失败时，
  L01 会按 10s/30s/60s 退避自动重试（最多 4 次尝试）。若本机必须经代理才能访问 GitHub，请确认该代理能正常完成 git HTTPS 克隆再执行。
- 后台进程不弹窗：`scripts/demo_spawn.py` 在 Windows 下以 `CREATE_NO_WINDOW | CREATE_NEW_PROCESS_GROUP` 启动 worker/Web，
  不会再弹出黑色控制台窗口（验收与演示模式 `start.ps1` 均如此）。

## 9. 文件与卸载

| 路径 | 作用 | 可否删除 |
|---|---|---|
| `.venv/` | 独立虚拟环境（依赖安装在这里） | 可，重新 `setup.ps1` 重建 |
| `var\demo\` | 演示数据、快照副本、日志、运行时状态 | 可，重新 `setup.ps1` 重建 |
| `qwerty.sqlite3` | 原开发库（F09 不触碰） | 源码包中不包含；不要拿它做演示 |
| `dist\<version>\` | 发布产物（ZIP、SHA256SUMS、release-checks.json） | 可，`build_release.py` 可重建 |
| `.pytest_cache/`、`__pycache__/` | 测试与字节码缓存 | 可 |

卸载 = 删除整个解压目录（脚本不写注册表、不写系统环境变量、不在目录外留下文件）。