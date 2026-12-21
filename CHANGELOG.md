# 变更记录（CHANGELOG）

本文件记录 PyRepoInsight 的正式版本变更摘要。

## [v3.1.1] — 2026-12-21

文档维护版本。功能、数据口径与 v3.1.0 完全一致，仅整理公开发布材料与版本一致性。

### Added

- `.mailmap` 纳入版本控制与源码包，归并历史作者标识（不重写 Git 历史，不改变提交对象）。

### Changed

- 公开文档统一为正式版口径：F07/F08 中“真实联网未测”“未提交代码”等过期说明改为 V3.1 已完成的隔离环境联网验收描述。
- 实验脚本说明改为客观技术表述：第三方数学库功能正确性验证；工具仅生成本地验证记录，不自动提交上游议题。
- `CHANGELOG.md` 精简为正式版本变更记录，保留 v3.1.1、v3.1.0 与 v3.0.0 的版本级摘要。
- 版本号统一为 `v3.1.1`（README、快速手册、发布脚本默认值与测试断言）。

### Fixed

- 更新 CHANGELOG 契约测试，检查正式版本顺序、必要章节与当前验收记录，不再依赖已归档的候选版本说明。

### Testing

- 全量离线测试：931 项用例，926 passed、2 skipped、3 个 live 用例默认排除。
- 独立解包基础环境：905 passed、6 skipped、3 deselected；`manage.py check` 0 问题，迁移检查无漂移。
- 正式源码包验收：R01–R10 与 L01 全部 PASS（11 项通过、0 失败、0 未运行）。
- GitHub Actions：`core`、`windows-scripts`、`lab-experiments` 三个作业全部通过。

### Known Limitations

- 本版本不包含业务功能变更，v3.1.0 的功能与统计边界说明继续适用。
- 真实采集依赖 GitHub Token、网络与 API 配额；默认 SQLite 单机部署；F11 需额外安装 `requirements-lab.txt`。

## [v3.1.0] — 2026-12-21

### Added

- **双仓比较研究（F10）**：新增离线脚本 `scripts/compare_study.py`，读取两个及以上仓库的历史版本产物，输出月度趋势、文本 churn、热点集中度与严格 Bug 落地密度；协议、窗口或完整性不一致时直接拒绝。完成 `encode/httpx` 与 `psf/requests` 在 `[2020-01-01, 2020-07-01)` 统一窗口的真实数据对比。
- **可选教学实验与动态分析（F11）**：新增 `tools/experiments/` 与 `requirements-lab.txt`，提供属性测试与反例缩减、确定性重放、分支覆盖与执行路径对照、第三方数学库功能正确性验证、静态×动态联合展示；默认关闭，仅本地 CLI 运行。
- **静态案例与证据链（F12）**：新增 `manage.py case_export` 与快照 `cases` 区块（数据库迁移 `0012_f12_cases_section`），支持 Halstead 度量、文件级可维护性指数、锚点三值分离校验、受限 Diff 与案例详情页。
- **页面与实验中心（F13）**：新增只读案例查询 `/app/snapshots/<uuid>/cases/` 与只读实验中心 `/app/experiments/`；完善响应式布局、比较页同尺度趋势图与桌面/窄屏案例视图。
- **集成与发布质量（F14）**：新增联合集成测试、契约兼容性检查、发布一致性守卫与可复现打包配置。

### Changed

- 项目版本统一为 `v3.1.0`，同步 README、快速手册与发布脚本。
- GitHub Actions 在 `core` 与 `windows-scripts` 之外新增 `lab-experiments` 作业，持续验证可选实验依赖。
- 公开文档统一为正式版口径：默认演示使用离线样例，真实 GitHub 联网采集需自行配置 Token；V3.1.0 已在隔离环境完成真实联网端到端验收。
- 实验脚本说明统一为客观技术表述，工具仅生成本地验证记录，不自动提交上游议题。

### Fixed

- 修复静态案例导出来源无法追溯的问题：旧摘要通过唯一匹配恢复 `change_run`，新摘要直接记录变更运行与采集窗口。
- 移除固定时间窗口回退；窗口缺失、无效或来源冲突时拒绝导出。
- 修复多 Issue 关联被弱关联覆盖的问题：按 PR 聚合候选边并按 Issue 编号稳定选择，结果与 CSV 行序无关。
- 修复跨快照发布、锚点不匹配及导出归档被修改时的校验边界。

### Testing

- 全量离线测试：931 项用例，926 passed、2 skipped、3 个 live 用例默认排除。
- 独立解包基础环境：905 passed、6 skipped、3 deselected；`manage.py check` 0 问题，迁移检查无漂移。
- 正式源码包验收：R01–R10 与 L01 全部 PASS（11 项通过、0 失败、0 未运行）。
- GitHub Actions：`core`、`windows-scripts`、`lab-experiments` 三个作业全部通过。

### Known Limitations

- 真实采集依赖 GitHub Token、网络与 API 配额，受限流和网络状况影响。
- 默认 SQLite 单机部署，面向本地单用户与课程研究场景。
- F11 为可选组件，需要额外安装 `requirements-lab.txt`。
- 仓库统计为描述性结果，不代表因果关系；真实开源项目的新缺陷仍需人工确认。
- Windows 临时目录路径过长时可能影响解包或测试，建议使用较短临时目录。

## [v3.0.0] — 2026-12-20

### Initial Release

- 完成 F01–F09 基础版本：Django 工程与数据模型、GitHub 数据采集与证据回放、Issue–PR–Commit 关联与证据分级、Git Diff 与 AST 函数匹配及复杂度分析、研究数据集与分组统计、Git 历史演化与仓库指标、Web 可视化操作台、任务调度与快照/导出一致性、独立部署与离线发布验收 R01–R10。
- 采用 MIT License 开源，提供确定性源码包、校验文件与脱敏验收记录。