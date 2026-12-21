# 第三方组件与许可证声明（THIRD_PARTY_NOTICES）

本文件列出 PyRepoInsight V3.1 实际使用（直接依赖、随包分发或构建/测试使用）的第三方组件、
版本、来源与许可证。版本取自 2026-12-21 发布环境的安装元数据
（`importlib.metadata`）与 `requirements.txt`。

> **关于项目自身的许可证**：PyRepoInsight 自身源代码采用 **MIT License** 发布，全文见仓库根目录
> `LICENSE`。第三方组件仍分别遵循下表各自的许可证。

## 1. Python 依赖（requirements.txt，随 .venv 安装，不分发源码）

| 组件 | 锁定版本 | 来源 | 许可证 | 用途 |
|---|---|---|---|---|
| Django | 5.2.20 | https://www.djangoproject.com/ | BSD-3-Clause | Web 框架、ORM、管理命令 |
| asgiref | 3.13.0 | https://github.com/django/asgiref/ | BSD-3-Clause | Django 异步层依赖（间接） |
| sqlparse | 0.6.1 | https://github.com/andialbrecht/sqlparse | BSD-3-Clause | Django SQL 解析依赖（间接） |
| tzdata | 2026.6 | https://github.com/python/tzdata | Apache-2.0 | Windows 时区数据库（Django 依赖） |
| radon | 6.0.1 | https://radon.readthedocs.io/ | MIT | Python 代码复杂度分析（圈复杂度 / 维护性指数） |
| mando | 0.7.1 | https://mando.readthedocs.org/ | MIT | radon 命令行依赖（间接） |
| colorama | 0.4.6 | https://github.com/tartley/colorama | BSD-3-Clause | radon 在 Windows 的终端颜色依赖（间接） |
| six | 1.17.0 | https://github.com/benjaminp/six | MIT | 兼容层依赖（间接） |
| pytest | 9.2.0 | https://pytest.org/ | MIT | 自动化测试框架（开发/测试依赖） |
| pytest-django | 4.14.0 | https://pytest-django.readthedocs.io/ | BSD-3-Clause | Django 集成测试 |
| iniconfig | 2.3.1 | https://github.com/pytest-dev/iniconfig | MIT | pytest 依赖（间接） |
| pluggy | 1.7.0 | https://github.com/pytest-dev/pluggy | MIT | pytest 依赖（间接） |
| packaging | 26.4 | https://github.com/pypa/packaging | Apache-2.0 OR BSD-2-Clause | 版本解析（pytest 依赖，间接） |
| Pygments | 2.21.0 | https://pygments.org/ | BSD-2-Clause | 终端语法高亮（pytest 依赖，间接） |

安装器 `pip`（26.2.1，MIT）随虚拟环境提供，不属于本项目的直接依赖。

## 1.1 可选实验依赖（requirements-lab.txt，F11；默认不安装，不随源码包分发二进制）

仅用于 `tools/experiments/` 的本地离线教学实验与动态分析（B1/B3）；主程序与默认 `pytest` 套件不依赖它们。

| 组件 | 锁定版本 | 来源 | 许可证 | 用途 |
|---|---|---|---|---|
| hypothesis | 6.177.1 | https://github.com/HypothesisWorks/hypothesis | MPL-2.0 | 性质化（模糊）测试样例生成（B1） |
| coverage | 7.18.0 | https://github.com/nedbat/coveragepy | Apache-2.0 | 分支覆盖采集（B3） |
| sortedcontainers | 2.4.0 | https://github.com/grantjenks/python-sortedcontainers | Apache-2.0 | hypothesis 依赖（间接） |

B2 的 `tools/experiments/upstream_check.py` 可用 SymPy（1.14.0，BSD-3-Clause；依赖 mpmath 1.3.0，BSD-3-Clause）
在隔离环境做离线纯数学校验；SymPy/mpmath 不列入任何依赖文件，默认不安装。

## 2. 外部工具（不随源码包分发，需要用户自行安装）

| 工具 | 核对版本 | 来源 | 许可证 | 用途 |
|---|---|---|---|---|
| Python | 3.13.x（已验证 3.13.15 / 3.13.16） | https://www.python.org/ | PSF-2.0 | 运行环境 |
| Git | 2.55.0（已验证 windows.3） | https://git-scm.com/ | GPL-2.0-only | 版本管理；F04/F06 本地仓库历史与锚点读取 |
| SQLite | Python 标准库内置 | https://sqlite.org/ | Public Domain | 数据持久化（单文件数据库） |
| PowerShell | Windows PowerShell 5.1 / PowerShell 7.x | https://github.com/PowerShell/PowerShell | MIT | 运行 scripts/*.ps1 安装与启停脚本 |
| GitHub Actions | actions/checkout@v4、actions/setup-python@v5 | https://github.com/actions | MIT（Action 源码） | CI（.github/workflows/test.yml） |

## 3. 自研部分与第三方边界

- **自研**：`analysis/`（Django 应用、数据模型与迁移、服务层、Web 操作台）、
  `core/` 下全部分析模块（采集、证据、追踪、变更、研究数据集、历史、交付包）、
  `scripts/`（安装、启停、审计、打包、验收）、`tests/`、`docs/`，以及前端
  `analysis/static/app.css`、`app.js`（无第三方前端库、无 CDN）。
- **调用第三方的位置**：
  - `core/change_ast.py` 等复杂度指标调用 `radon`；
  - `core/change_git.py`、`core/history_git.py`、`core/trace_git.py` 通过 `subprocess`
    调用系统 `git`；
  - Web 与 ORM 使用 `Django`；
  - 测试使用 `pytest` + `pytest-django`；
  - 可选实验工具（`tools/experiments/`）调用 `hypothesis` 与 `coverage`（`coverage.py`），未安装时自动降级/跳过；
  - 案例导出（`core/case_export.py`）通过 `subprocess` 只读调用系统 `git`（`rev-parse`/`show`/`diff`，禁外部 diff/textconv）。
- 本项目**未修改**上述第三方组件的源码，仅通过其公开接口调用。

## 4. 再分发注意事项

- 源码包（`PyRepoInsight-<version>-source.zip`）**不包含** `.venv` 或第三方源码，只包含
  `requirements.txt` 与可选的 `requirements-lab.txt`，由用户自行安装；因此无需在包内附带第三方许可证全文，但再分发
  安装产物或镜像时应保留各组件自身的许可证与版权声明。
- `requirements.txt` 中的版本号建议保持不变以保证可复现；升级依赖须重新执行
  `scripts/setup.ps1` 与 R08 全量回归。
- 本文件为事实性依赖清单，不构成法律意见；项目自身许可证全文以根目录 `LICENSE`（MIT）为准，
  再分发时请同时保留 `LICENSE` 与各第三方组件的许可证与版权声明。