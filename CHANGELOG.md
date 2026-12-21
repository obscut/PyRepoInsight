# 变更记录（CHANGELOG）

本文件记录 PyRepoInsight 自 V3.0 起的版本级变更。F01–F08 的逐次整改细节与验收数值保留在
本机开发阶段文档中（不随仓库分发），此处只做版本摘要。

## [v3.1.0] — 2026-12-21 — V3.1 正式发布（F10–F14 功能冻结、发布验收与开源发布）

定位：基于 RC.3（`cf6215d`）冻结 V3.1 功能并发布正式版本 `v3.1.0`；保留 V3.0.0 正式历史与 RC.1–RC.3 提交历史；不改动 F01–F08 既有统计口径，不新增业务模块。正式源码包重新构建（不重命名 RC.3 包），发布验收 R01–R10 + L01 与双平台 CI 全部通过。

### 发布整理

- **版本统一**：`scripts/release_manifest.py` 的 `DEFAULT_VERSION`、`README.md`、`CHANGELOG.md`、`docs/F09-quickstart.md`、构建/验收/脱敏脚本示例与 `tests/test_f14_integration.py` 断言统一为 `v3.1.0`；RC.3 分支与既有交付包保持冻结不动。
- **README**：改为 V3.1 正式版入口，补充 V3.0.0→V3.1.0 实际增量说明（F10 双仓比较、F11 可选教学实验与动态分析、F12 静态案例与迁移 0012、F13 页面/实验中心、F14 集成与发布质量控制）、测试基线（931 项：926 通过、2 跳过、3 个 live 默认排除）与 Windows 长临时目录提示。
- **CI**：在原有 `core`（Ubuntu）与 `windows-scripts`（Windows）作业之外新增 `lab-experiments` 作业，安装 `requirements-lab.txt` 并运行 F11 属性测试/动态分析/重放/联合回归，保证可选实验依赖在远端持续受测。
- **文档**：`THIRD_PARTY_NOTICES.md` 更新为 V3.1 发布环境，并注明源码包包含可选的 `requirements-lab.txt`。
- **发布产物**：重新构建 `PyRepoInsight-v3.1.0-source.zip`（352 个发布源文件），执行白名单审计、确定性打包与独立解包验收（R01–R10）及 L01 真实联网全链路；生成脱敏验收记录 `release-checks.sanitized.json`，创建附注标签 `v3.0.0` 之后的 `v3.1.0` 与 GitHub Release，上传源码包、`SHA256SUMS` 与脱敏验收记录。

## [v3.1.0-rc.3] — 2026-12-20 — 独立审查整改（FIX-01～FIX-08）

定位：在 `v3.1.0-rc.2`（`87606d7`）基础上，仅完成《V3.1 RC.2 独立审查》要求的 FIX-01～FIX-08：修复三个真实数据复现的 P0（真实 ChangeRun 来源、固定 2020 上半年窗口、多 Issue 关联覆盖），补齐真实闭环与浏览器剩余交互、实验中心独立安装体验、集中度解释，统一版本并产出 `v3.1.0-rc.3`。不扩仓/不扩窗/不新增大型模块或依赖；不改 F03–F05 计算口径；不写课程报告/PPT；不修改原始 `qwerty.sqlite3`；历史产物只读；发布守卫不降级；未 push、未合并 main、未发布远端。

### 修复（FIX-01～FIX-04，P0）

- **FIX-01 真实 ChangeRun 来源（BUG-01）**：`core/change_report.py` 摘要 schema 升至 `F04-summary-3`，新增输出 `change_run`、`window_start`、`window_end`（取自 `trace_run.collection_run`）；`core/trace_report.py` 摘要新增窗口字段；`analysis/management/commands/case_export.py` 新增 `resolve_change_run()`：旧版摘要缺字段时按 `trace_run` + `collection_run` + `repository` + `input_digest` + `state=SUCCESS`（+`rule_version`）唯一匹配 `ChangeAnalysisRun`（`db_unique_match`），0 条或多条 `UNRESOLVED` 并由既有 `RUN_MISSING` 拒绝，不复制目标快照编号；快照校验新增 `CHANGE_RUN_MISMATCH`；`experiment.json.source_resolution.change_run` 留痕。
- **FIX-02 窗口真实来源（BUG-02）**：`core/case_export.py` 移除固定 `2020-01-01..2020-07-01` 回退；新增 `WINDOW_MISSING`、`WINDOW_INVALID`、`WINDOW_CONFLICT` 与窗口结构校验；CLI 新增 `resolve_window()`（F04 摘要 → F03 摘要 → 旧产物由绑定 TraceRun/CollectionRun 唯一解析并校验 `SOURCE_COLLECTION_RUN_MISMATCH`/`SOURCE_REPOSITORY_MISMATCH`）；发布守卫新增 `WINDOW_MISMATCH`；`experiment.json.source_resolution.window` 留痕。
- **FIX-03 多 Issue 关联（BUG-03）**：F12 `load_inputs()` 修复空格/分隔符多 Issue 解析；按 `(repository, issue, pr)` 结合 changesets 选择边，仅保留未撤销 A 级且分类为 `BUG_FIX`/`FEATURE` 的有效边（共享纯函数 `is_research_edge`/`parse_revoked`），同一 PR 多条有效 A 级 Issue 全部保留（按 issue 升序，主 Issue 取最小），B/C 级不覆盖 A 级、撤销 A 级不拿弱证据冒充；输出 `evidence.issue_numbers` 与 `evidence.issue_links`，排序与 CSV 行序无关。新增 F03/F04 同源校验（`TRACE_SOURCE_MISSING`、`SOURCE_REPOSITORY_MISMATCH`、`SOURCE_TRACE_RUN_MISMATCH`、`SOURCE_COLLECTION_RUN_MISMATCH`、`SOURCE_ANCHOR_MISMATCH`、`SOURCE_META_INCOMPLETE`、`WINDOW_CONFLICT`）。
- **FIX-04 真实闭环**：`tests/test_f12_rc3_fixes.py` 18 项覆盖多窗口/缺窗/冲突/不匹配/跨仓/旧摘要解析/多 Issue/行序无关，以及 F04→F12→快照发布→Gateway `list_cases/get_case` 真实闭环；真实冻结 run7 产物导出 15 个 case（window 取自 collection_run，change_run=6 `db_unique_match`，PR 826/963/721 关联回归正确）。

### 增强与解释（FIX-05～FIX-08）

- **FIX-05 浏览器交互验收**：真实 Chrome（headless=new）+ CDP 真实 Tab 按键，9 页面 × 5 分辨率 = 45 组合 + 比较页交互路径；45 组合 `tabOrder == focusables`，615 个焦点停靠点全部 2px 主题绿色焦点环，0 JS 异常；比较页重复/取消/重选/全空/409 与仓库切换旧数据清理 PASS；修复窄屏可滚动 `DIV` 与案例折叠 `summary` 焦点环一致性（`app.css`），新增 2 项回归测试。
- **FIX-06 实验中心独立安装体验**：配置目录为空时回退随包内置教学示例（`analysis/fixtures/experiments/demo-roundtrip/`，标注 FIXTURE），配置目录有正式产物时优先；空态给出放置路径/固定文件名、`python manage.py experiments_setup`（含 `--source`）、`PYREPO_EXPERIMENT_DIR` 指引；新增 `experiments_setup` 管理命令与 8 项测试；页面保持只读、无外链、无新依赖。
- **FIX-07 集中度指标解释**：`scripts/compare_study.py` 新增 Top3 份额与 4 个补充列、Top3 观察、Top10 饱和提示（路径数 ≤10 时 Top10 恒为 1.0，不可跨仓比较）与小样本备注；httpx Top3 0.2018（44/218）、Top10 0.5183（113/218）；requests Top3 0.6923（9/13）、Top10 1.0000（13/13，触达 13<20 仅描述不排名）；既有列/口径/JSON 键不变。
- **FIX-08 版本与发布**：版本统一为 `v3.1.0-rc.3`（README、`DEFAULT_VERSION`、脚本 docstring、快速手册、测试断言）；主目录 `docs/` 增补 RC.3 契约/页面/实验/集中度/验收说明；构建 `dist/v3.1.0-rc.3/` 并完成独立克隆与解包验收。

### 验证与限制

- 集成后全量离线：`pytest tests -q` → **926 passed, 2 skipped, 3 deselected, 1 warning**（543.92s；总 931 项）；`manage.py check` 0 问题；`makemigrations --check --dry-run` 无变化；全量日志 `var/extensions/rc3-fix08/logs/pytest_full.log`；RC.3 验收记录见 `docs/F14-acceptance-rc3.md`（本机开发文档）。
- 限制：L01 默认 NOT_RUN（未加 `--live`）；G11 GitHub Actions 因未授权推送仍 NOT_RUN；requests 严格 Bug 落地密度仍 NOT_RUN（`STRICT_SOURCE_UNAVAILABLE`）；未推送远端、未合并 main、未创建远端发布。
- 工作包证据：`var/extensions/{rc3-fix01,rc3-fix05,rc3-fix06,rc3-fix07,rc3-fix08}/`。
## [v3.1.0-rc.2] — 2026-12-20 — RC.2 稳定化与优秀作业增强（P0 整改 + G1/A2/B2/C2/C3/D2/D3/E2）

定位：在 `v3.0.0` 正式基线（`a1f9b9b`，main）之上合并 `v3.1.0-rc.1`（`6d22a22`）成果，修复联合审查认定的 P0-01/P0-02/P0-03，完成 psf/requests 真实采集比较、属性/动态实验增强、Halstead/MI、真实浏览器五分辨率走查与只读实验中心页面。不改动 F01–F08 统计口径；未推送远端、未合并 main、未创建远端发布。

### 修复（P0）

- **P0-01 F12 锚点校验**：`case_export` 分离并校验 `actual_anchor`（冻结 F04 产物 `git_anchor_sha`）/`expected_anchor`（`--expect-anchor`）/`resolved_anchor`（本地 Git 对象解析验证）；禁止期望值覆盖事实值；取消仓库元数据缺失时默认归属 `encode/httpx`；错误 expected（本地存在或不存在 SHA）、缺锚点、缺仓库名、事实锚点不可解析均拒绝并给出明确原因（`core/case_export.py` 新增 `AnchorValidationError`/`evaluate_anchor()`；`tests/test_f12_anchor.py` 10 例）。
- **P0-02 案例发布跨快照污染**：`--publish-snapshot` 发布前校验 repository / git_anchor_sha / window 与目标快照一致，`collection_run`/`trace_run`/`change_run` 与冻结来源一致可追溯，禁止 FIXTURE 冒充真实数据（仅 origin=REAL 且快照 source=REAL），schema 受支持，快照状态符合既有发布规则，同一快照仅允许一个 `cases` 区块版本（`DUPLICATE_SECTION`）；显式发布失败以 `CommandError` 非零退出并在 `experiment.json.publish` 记原因（`validate_publish_target()`；`tests/test_f12_publish_guard.py` 15 例）。
- **P0-03 V3.0 正式基线重新整合**：新建 `release/v3.1.0-rc.2`（隔离工作树 `var/worktrees/v32`），从 `main`（`a1f9b9b`，tag `v3.0.0`）合并 `release/v3.1.0-rc.1`（`6d22a22`），解决 `CHANGELOG.md`/`README.md`/`scripts/build_release.py`/`scripts/release_manifest.py` 冲突，保留 V3.0.0 正式历史与 rc.1 全部成果；`docs/F09-quickstart.md`、`scripts/smoke_release.py`、`tools/sanitize_release_checks.py` 与 `DEFAULT_VERSION`/README/测试统一为 `v3.1.0-rc.2`；未执行 hard reset / 清理未跟踪文件 / 整目录复制，未改远端 main。

### 新增与增强

- **A2 psf/requests 真实采集与统一窗口比较（G04）**：隔离库真实采集 psf/requests（CollectionRun 10 SUCCESS / research；issues 133、PR 73 全流 COMPLETE；TraceRun 13、ChangeRun 7、ResearchRun 7）；冻结 F06 `history/v1`（37 第一父提交，锚点 `76dfda3dbbe3…`，快照 `cbf14a1b-2ec5-4faf-b16e-49ebf988f62f`）；与 encode/httpx（143 第一父提交，锚点 `e347fb5e93b9…`）在统一窗口 `[2020-01-01T00:00:00Z, 2020-07-01T00:00:00Z)` 并排比较（第一父提交、月度趋势、代码增删量、每提交 churn、生产触达、热点集中度、生产/测试比例）；requests 严格 Bug 落地密度与关键词回退诊断因 F05 无 A 级严格样本记 `STRICT_SOURCE_UNAVAILABLE`（NOT_RUN，不记 0）；口径纠正：`3.50` 为“严格 Bug 落地密度（每百次第一父落地提交）”，`5/19=26.32%` 为“严格 Bug Issue 关联覆盖率”。
- **B2 属性测试、动态实验与重放**：属性补齐名称/形式化陈述/正确性依据/docstring 出处；9 条最小反例一键重放实测（缺陷版 9/9 复现，修正版 9/9 通过，退出码 0/3）；修复前后执行路径对照（`path_comparison`）；2 条 SymPy 官方文档公开回归片段离线复现（零发现，未提交上游；历史 issue 逐条复现 NOT_RUN）；新增 `joint_view.json` 静态×动态联合展示；口径严格区分“自有教学缺陷发现 ✅ / 真实项目功能测试 ✅ / 发现真实新 Bug ❌”。
- **C3 Halstead 与文件级 MI**：复用 Radon 6.0.1 增加函数级 Halstead Volume/Difficulty/Effort 与文件级 Maintainability Index（归一化 0–100）；只增字段，非 Python/AST 失败返回 `null` + `reason`；#758 对比表补两行（V 0.00→2.00、D 0.00→0.50、E 0.00→1.00；文件 MI 49.54→48.89，均 A 级）；明确“复杂度上升可能来自新增正确的异常处理分支，不能仅凭复杂度上升判断质量下降”。
- **D2 真实浏览器走查（G06）**：Chrome 159 无头 + CDP，1920×1080 / 1440×900 / 1366×768 / 768×1024 / 390×844 × 15 页面全部 PASS（页面级横向滚动 0、外链 0、JS 异常 0、叶子截断 0）；整改汇总缺失原因中文化、churn=0 被误判为空、Diff 长行折行、长枚举/SHA 折行、`:focus-visible` 焦点环；截图 before 55 张 / after 75 张（`var/extensions/rc2-d2/screenshots/`）；Tab 逐键实测等如实记 NOT_RUN。
- **D3 实验中心页面**：新增只读 `/app/experiments/`（三区块：属性测试/动态分析/实验记录），仅读取配置目录 JSON/文本，无在线代码执行、无前端框架/外链、无 POST；默认目录 `settings.PYREPO_EXPERIMENT_DIR`；15 项测试通过。

### 验证与限制

- 集成后全量离线：`pytest tests -q` → **897 passed, 2 skipped, 3 deselected, 1 warning**（既有 F08 zip 重复条目 warning）；`manage.py check` 0 问题；`makemigrations --check --dry-run` 无变化；`v3.1.0-rc.2` 打包与 R01–R10 验收见 `docs/F14-acceptance.md`（本机开发文档）。
- 限制：L01 默认 NOT_RUN（未加 `--live`）；G11 GitHub Actions 双平台因未授权推送未触发（NOT_RUN）；requests 严格 Bug 落地密度 NOT_RUN（`STRICT_SOURCE_UNAVAILABLE`）；未推送远端、未合并 main、未创建远端发布。

## [v3.1.0-rc.1] — 2026-12-20 — F10–F14 增量：双仓比较研究、教学实验与动态分析、静态案例、页面优化与工程集成

定位：在 `v3.0.0`（F01–F09）基础上交付 F10–F14 候选版本；不改动 F01–F08 的既有统计口径与资格判定，
不改动根开发库 `qwerty.sqlite3` 与既有运行产物（Run 7 等保持只读）；迁移至 0012，离线基线 842 项用例（837 通过、2 跳过、3 live 排除）。

### 新增

- **F10 双仓比较研究**：`scripts/compare_study.py`（纯离线、可复现）读取 ≥2 仓 F06 历史产物，输出 `experiment.json`、`comparison.csv`、`months.csv`、`hotspots.csv`、`observations.json`；新增月度趋势、每提交文本 churn、生产热点集中度（前 10 生产路径触达 ÷ 全部生产触达）、严格 Bug 覆盖率（与关键词回退分列）；窗口/协议/完整性/重复仓库/非法计数一律拒绝。真实数据：httpx `[2020-01-01, 2020-07-01)` 完成（143 提交、125 路径、生产热点集中度 0.5183、严格 Bug 覆盖率 3.5）；psf/requests 未完成采集，记 `BLOCKED`，不得用夹具替代。
- **F11 教学实验与动态分析（可选）**：`tools/experiments/{runner,properties,trace_summary,upstream_check}.py` 与 `examples/` 自有样例；`requirements-lab.txt` 锁定 `hypothesis==6.177.1`、`coverage==7.18.0`、`sortedcontainers==2.4.0`。默认关闭、仅本地 CLI、不接收上传代码、子进程剔除令牌并阻断网络、只写 `var/extensions/`。B1：3 条性质 × 3 种子，失败最小反例、修正版通过、预期异常、预算耗尽、零发现均可复现；B3：分支覆盖 + 仅允许函数追踪，零分母记 `null`；B2：SymPy 1.14.0 离线 360 次整数运算核对零差异（未提交上游）。
- **F12 静态案例**：`core/case_metrics.py`（最大控制嵌套深度、控制结构节点计数、LOC/SLOC、函数配对 delta）、`core/case_export.py`、`manage.py case_export`；`F12-cases-1` 契约（docs/F12-F13-cases-contract.md，本机开发文档）与 `cases` 可选区块。真实案例（encode/httpx）：#756→#758（`DeflateDecoder.decode` CC 2→3、LOC +5、生产 churn 8）、#720→#721（生产 churn 1）、#777→#1032（非 Python 保留 LOC/SLOC）、#792→#793（P2 反例、生产排除）、#814（旧 LOC 86、块 CC 为空）。
- **F13 页面优化**：总览元信息头与可下钻卡片；新增只读案例页 `/app/snapshots/<uuid>/cases/`、`/cases/<case_id>/`（Issue→PR→提交→文件→函数、桌面双栏/窄屏统一受限 Diff、全部 HTML 转义、状态与缺失原因）；比较页多仓同尺度趋势图（原始数/归一化切换、缺失断线不补零、不排名）。
- **F14 工程集成**：`cases` 区块与迁移 `0012_f12_cases_section`；`gateway.list_cases` / `gateway.get_case`（无区块 409 `SECTION_UNAVAILABLE`、未知 404、非法 400）；`normal` 夹具新增 9 个合成案例（`origin=FIXTURE`、Diff `synthetic`）；发布白名单纳入 `requirements-lab.txt` 与 `tools/experiments/`，迁移覆盖至 0012；新增 `tests/test_f14_cases.py`、`tests/test_f14_integration.py`。

### 变更

- `analysis/services/{contracts,snapshots,gateway,fake_gateway}.py`、`analysis/models.py`：新增可选 `cases` 区块（`cases/v1/cases.json`，kind `cases_summary`）；`available_sections` 仍只含核心四区块，兼容既有断言。
- `scripts/release_manifest.py`：`DEFAULT_VERSION=v3.1.0-rc.1`、`REQUIRED_MIGRATION_MAX=12`、`INCLUDE_PREFIX_DIRS={"tools/experiments": …}`、根文件纳入 `requirements-lab.txt`；不纳入 `tools/sanitize_release_checks.py` 与开发阶段文档。
- `scripts/{build_release,smoke_release,demo_check}.py`、`scripts/setup.ps1`、`.github/workflows/test.yml`：迁移与验收口径更新到 0012；`tests/test_c0_contracts.py` 产物总数 19→20（新增 `cases_summary`）、`tests/test_f09_release.py` 迁移数 11→12。
- `analysis/templates/**`、`analysis/static/app.{css,js}`、`analysis/web/{views,urls,helpers}.py`：总览、比较、关联与案例页面；无第三方前端库、无外链、断网可用。

### 验证与限制

- 离线全量：`pytest -q` → 837 passed, 2 skipped, 3 deselected（1 既有 zipfile 警告）；`manage.py check`、`makemigrations --check --dry-run` 通过；`audit_release.py` PASS；`build_release.py` 生成 `dist/v3.1.0-rc.1/`；`smoke_release.py` R01–R10 见本机验收记录。
- 限制：psf/requests 真实采集未完成（`BLOCKED`）；L01 真实联网训练默认 `NOT_RUN`；浏览器真实走查与 P2 实验页签 `NOT_RUN`（以 Django 测试客户端与静态检查为证据）；未推送远端、未创建远端发布。

## [v3.0.0] — 2026-12-20 — V3.0 正式发布（MIT 许可证、仓库发布整理与正式版本冻结）

定位：基于干净 V3.0 基线（F01–F09）冻结并发布正式版本 `v3.0.0`（含 L01 瞬态网络重试与失败判定修正、
仓库发布整理、MIT 许可证与开发文档精简）；不改变 F01–F08 分析口径；最终源码包、`SHA256SUMS` 与验收结论
（R01–R10 + L01 全部 PASS）以 `dist/v3.0.0/` 与 GitHub Release `v3.0.0` 为准。

### 变更与修复

- `.github/workflows/test.yml`：`windows-scripts` 作业的独立解包验收（R01–R06、R09）改为从
  `dist/ci-win/release-checks.json` 读取构建产出的包名，修复硬编码上一候选 `v3.0.0-rc.1` 包名导致
  Windows 作业找不到源码包的问题。
- `.gitignore`：补充 `*.sqlite3-shm`、根目录 `/release-checks*.json`（含本机路径，不入库）及
  令牌/凭据文件（`*.token`、`token.txt`、`tokens.json`、`credentials.json`、`.netrc`）忽略规则；
  延续排除数据库、`.venv/`、`var/`、`data/`、`dist/`；开发阶段文档 `docs/*.md` 不入库，仅保留
  `F09-quickstart.md`、`F07-demo.md`、`F08-operations.md` 三份使用/运维手册。
- 许可证：新增根目录 `LICENSE`（MIT License，Copyright © 2026 PyRepoInsight contributors）；
  `README.md`、`THIRD_PARTY_NOTICES.md` 同步声明项目许可证为 MIT；发布白名单纳入 `LICENSE`。
- 文档清理：移除仓库内开发阶段文档；修正复核记录中的不当署名与措辞；
  `README.md` 仅保留面向开源用户的手册与截图链接。
- `README.md`：标注当前发布版本 `v3.0.0` 与发布产物入口，更新离线测试计数
  （727 项：722 通过、2 跳过、3 个 live 默认排除）、CI 说明与对外脱敏流程。
- 正式版本号统一：`scripts/release_manifest.py` 的 `DEFAULT_VERSION`、`README.md`、
  `docs/F09-quickstart.md`、构建/验收/脱敏脚本示例统一为 `v3.0.0`；开发分支 `dev/v3.1` 的未完成改动
  与正式发布隔离，正式包从干净 V3.0 基线构建。
- 正式发布（F09.6）：重新构建 `PyRepoInsight-v3.0.0-source.zip` 并执行发布验收（R01–R10 + L01），
  全量离线测试 / Django 检查 / 迁移检查通过；创建附注标签 `v3.0.0` 与 GitHub Release，上传源码包、
  `SHA256SUMS`、`release-checks.sanitized.json` 与 Release Notes。

### 新增

- `tools/sanitize_release_checks.py`：生成 `dist/<version>/release-checks.sanitized.json`
  （项目根路径 → `<project_root>`、临时目录 → `<temp_dir>/`、主机名 → `<host>`），保留
  `zip_sha256`、`zip_bytes`、`manifest_digest` 与全部检查项结论；写出前自检无本机路径残留且源码 ZIP 摘要一致。
  该工具不进入源码发布白名单。

### Git 仓库

- 将 `v3.0.0` 的源码、迁移 0001–0011、模板、静态资源、测试与夹具、脚本、
  使用/运维手册与截图、CI 及 `LICENSE` 纳入 Git 跟踪；核对无数据库、令牌、虚拟环境、`var/`、`data/`、`dist/` 等运行期文件被跟踪。
- 提交并推送至 `https://github.com/obscut/PyRepoInsight`（`main` 分支）。

## [v3.0.0-rc.2] — 2026-12-20 — 真实联网闭环验收（L01）与 git 鉴权修复

定位：在 `v3.0.0-rc.1` 基础上补齐 F09 计划中的 L01（真实联网全链路）实跑验证，并修复实测暴露的 git 鉴权阻塞缺陷。
不新增分析功能，不改动 F01–F08 的统计口径、资格判定与既有命令。

### 新增

- **L01 真实联网全链路验收**（`scripts/smoke_release.py` 新增 `--live` / `--live-token` / `--live-repo` / `--live-window`）：
  在独立目录与隔离库（独立于开发库 `qwerty.sqlite3` 和演示库 `var/demo/`）中，用独立 worker 与 Web 进程执行
  Web 提交 `ANALYZE`（目标 `pallets/markupsafe`，窗口 `2024-01-01T00:00:00Z..2024-04-01T00:00:00Z`）→ 真实 GitHub API + 真实
  git 仓库完成 11 个阶段 → 新快照在总览/仓库列表/关联边/代码分析/统计页可访问 → Web 提交 `EXPORT` → 下载交付包并核对
  SHA-256（任务结果 / 响应头 / 下载字节）→ `verify_bundle --recompute` 离线复算退出 0。
  仅在显式 `--live`（或 `--live-token`）且存在 `GITHUB_TOKEN` 时执行；未授权时 L01 记 `NOT_RUN`，默认离线验收不联网。
- `tests/test_f03_batch1.py`：新增 `test_fetchrepo_git_uses_basic_auth_and_never_prompts`（git 鉴权方式与禁交互断言）。
- `tests/test_f09_scripts.py`：新增 `test_smoke_script_supports_explicit_live_l01`（`--live` 显式授权参数与 L01 链路标记的静态断言）、
  `test_smoke_evidence_subset_rerun_keeps_other_checks_same_package`（同一源码包子集复测保留既有记录 / 全量或换包不保留）、
  `test_demo_spawn_child_has_no_console_window`（demo_spawn 子进程不得分配可见控制台窗口，仅 Windows）。

### 修复

- `core/fetchrepo.py`（L01 真实联网实测复现的阻断缺陷）：
  - git HTTPS 鉴权头由 `Authorization: Bearer <token>` 改为 `Authorization: basic base64(x-access-token:<token>)`：
    GitHub 的 git smart HTTP 端点拒绝 Bearer，会退回交互式凭据提示；同时改为 Basic 后真实令牌克隆可一次成功。
  - 所有 git 子进程（含匿名回退）统一以 `git -c credential.helper=` 调用并设置 `GIT_TERMINAL_PROMPT=0`、`GCM_INTERACTIVE=never`，
    杜绝在 worker / CI 等无人值守环境弹出 Git Credential Manager 或终端提示而无限阻塞；鉴权被拒时立即失败并匿名回退。
  - 超时清理改为结束整个进程树（Windows `taskkill /PID <pid> /T /F`），避免残留 `git-remote-https` 等子进程占住管道与仓库锁。
  - 以上均为内部实现修正，`fetch_repository` 入参/返回结构、令牌只读环境变量且不入日志的约束不变。

- `scripts/smoke_release.py`（L01 状态语义与瞬态网络处理）：
  - 仅“未授权/无令牌”记 `NOT_RUN`（新增 `CheckNotRun`）；显式 `--live` 实际执行后失败的 L01 记 `FAIL`，
    汇总返回非零并附失败证据，不再把真实失败误记为 `NOT_RUN`。
  - 真实网络偶发瞬断（如 `WinError 10060` 连接超时等，任务错误为 `GitHubError: network error`）导致 ANALYZE 终态 `FAILED` 时，
    按 10s/30s/60s 退避自动重试 ANALYZE（最多 4 次尝试，每次新 `request_id`）；非网络类失败不重试；
    每次失败的任务与错误保留在隔离库中可查，重试事实与失败任务摘要写入 L01 的 `actual`。
    网络路径实测：直连 `api.github.com` 阵发超时，但经本机代理时 `git clone` 以 `TLS connect error … unexpected eof` 失败、
    直连 5s 成功，故 L01 直连执行（不设 `HTTP(S)_PROXY`），由内置退避重试跨越抖动窗口。
  - `write_evidence` 合并规则：同一源码包（`zip_sha256` 一致）上做子集复测（如 `--checks R01,R02,L01`）时，只替换本次重测项，
    保留既有 `R01`–`R10` 与 `BUILD-*` 记录并重算汇总；全量运行或源码包已变化时不保留旧记录。
    这样 L01 失败后可用子集复测（约 4–5 分钟），无需重跑约 7–8 分钟的 R08 全量回归。
- `scripts/demo_spawn.py`（验收与演示不断弹黑窗）：
  - 旧实现仅用 `DETACHED_PROCESS | CREATE_NEW_PROCESS_GROUP`，`python.exe` 这类控制台程序会为 worker/Web 各分配一个可见的
    控制台窗口（实测子进程 `GetConsoleWindow()` 非 0 且可见）；窗口一旦被关闭，Web/worker 同时退出，L01 以
    `URLError: [WinError 10061] 目标计算机积极拒绝` 失败。改用 `CREATE_NO_WINDOW | CREATE_NEW_PROCESS_GROUP`
    （`CREATE_NO_WINDOW` 与 `DETACHED_PROCESS` 同用会被忽略）后，实测子进程 `GetConsoleWindow()==0`、无窗口，
    仍不继承调用方标准输出管道句柄；演示模式 `start.ps1` 同样不再弹黑窗。

### 文档

- `docs/F09-acceptance.md`：更新为 `v3.0.0-rc.2` 验收记录，L01 结果由 `NOT_RUN` 更新为 `PASS` 并附实测结论。
- `docs/F09-quickstart.md` §8、`README.md`、`docs/F09-release-plan.md`：据实说明 L01 已在隔离环境实测通过，
  保留“无 `--live` 时记 `NOT_RUN`”的口径与自有令牌复现方式。

## [v3.0.0-rc.1] — 2026-12-20 — 工程发布候选（F09）

定位：工程发布、部署完善、开源规范整理与最终交付。不新增业务分析功能，不改动 F01–F08 已验收口径。

### 新增

- **演示配置** `config/demo_settings.py`：数据库、快照、原始响应、worker 工作区、日志与运行时
  文件全部隔离到 `var/demo/`；`PYREPO_DEMO_MODE = True`；任何指向 `var/demo/` 之外的环境变量
  覆盖都会在加载时被拒绝（`ImproperlyConfigured`）。
- **演示模式守卫** `analysis/services/demo.py`：演示模式只允许浏览本地夹具与 `EXPORT` 任务；
  `jobs.submit` / `jobs.retry` 拒绝 `ANALYZE` 与 `HISTORY`，返回错误码 `DEMO_MODE_RESTRICTED`（HTTP 403）；
  `pipeline_worker` 在演示模式下使用 `DemoGuardAdapter`，队列中即使出现非 `EXPORT` 任务也不会联网执行。
- **一键安装与启停脚本**：
  - `scripts/setup.ps1`：检查环境 → 独立 `.venv` → 安装 `requirements.txt` → `pip check` →
    Django check → 迁移演示库到 0011 → 登记五套离线夹具 → 验证结果；支持重复执行、中文与空格路径。
  - `scripts/start.ps1`：前置检查 → 重复启动幂等 → 端口占用只报告不误杀 → 清除 `GITHUB_TOKEN`/`GH_TOKEN`
    → 启动后台 worker 与 `runserver --noreload` → 健康检查 → 输出地址与停止方式；支持 `-Port`。
  - `scripts/stop.ps1`：按 `var/demo/runtime/*.json` 校验 PID、启动时间与命令行后结束进程树；重复停止安全。
  - 辅助脚本：`scripts/demo_spawn.py`（脱离标准输出句柄继承的后台启动器）、`scripts/demo_check.py`（演示环境自检）。
- **发布白名单与审计**：`scripts/release_manifest.py`（显式目录/后缀白名单、排除规则、必需文件、
  迁移 0001–0011、五套夹具、敏感内容与本机路径扫描）、`scripts/audit_release.py`（JSON 报告，发现疑似内容只记录文件/类别/行号）。
- **确定性打包** `scripts/build_release.py`：固定 ZIP 条目顺序/时间/权限，逐文件 SHA-256 写入包内
  `RELEASE-MANIFEST.json`；输出 `dist/<version>/` 下的源码 ZIP、`SHA256SUMS`、`release-checks.json`；
  审计不通过或重复构建不一致时拒绝出包。
- **独立解包验收** `scripts/smoke_release.py`：在含空格与中文的独立目录依次执行 R01–R10
  （包完整性、安装两次、离线启动、浏览比较、Web 导出与离线复算、启停异常、数据库兼容、全量回归、
  发布可复现、另一干净目录使用），可选 L01 未执行记 `NOT_RUN`，结果写入 `release-checks.json`。
- **文档**：重写 `README.md` 为正式项目首页；新增 `docs/F09-quickstart.md`（快速使用与排障）、
  `THIRD_PARTY_NOTICES.md`（依赖版本、来源、许可证）、本文件；新增 `docs/F09-acceptance.md`（验收记录）。
- **测试**：新增 `tests/test_f09_*.py`（白名单审计、确定性打包、演示配置隔离、演示模式限制、启停脚本静态检查等）。

### 变更

- `analysis/services/jobs.py`：`submit` / `retry` 增加演示模式守卫（独立配置下 `PYREPO_DEMO_MODE` 未设置，行为不变）。
- `analysis/management/commands/pipeline_worker.py`：演示模式下注入 `DemoGuardAdapter`。
- `analysis/services/contracts.py`：错误码表新增 `DEMO_MODE_RESTRICTED: 403`。
- `.github/workflows/test.yml`：补充 Django System Check、空库迁移验证、依赖一致性、发布审计与跨平台 F09 检查，
  并新增 Windows 任务验证 PowerShell 启动脚本。
- `.gitignore`：补充运行时/审计/验收临时产物规则。
- `docs/A4-delivery-index.md`、`docs/F04-F05-joint-acceptance-20261219.md`、`docs/F07-demo.md`：
  将开发机绝对路径替换为 `<项目根>` 占位符（不改变结论与数值）。
- `tests/test_f03_batch1.py`：`test_fetchrepo_auth_rejected_falls_back_to_anonymous` 显式注入测试令牌
  并清除 `GH_TOKEN`，不再依赖本机环境变量（无令牌的干净环境与 CI 可独立通过；不改业务代码）。

### 未改变

- 开发库 `qwerty.sqlite3` 未迁移、未改写；演示数据只在 `var/demo/`。
- F01–F08 的业务语义、统计口径、资格判定与既有管理命令保持不变。
- 未创建 Git 标签，未执行 push / 对外发布（需另行授权）。

## [v3.0.0-baseline] — 2026-12-14 — V3.0 源码与文档基线（F01–F08）

- 合并提交 `chore: 建立 PyRepoInsight V3.0 源码与文档基线` 之后的全部 F02–F08 开发成果：
  GitHub 采集与回放证据（F02）、离线追踪与证据分级（F03）、变更与代码度量（F04）、
  研究数据集与统计（F05）、历史分析（F06）、Web 操作台（F07）、任务编排/恢复/导出与
  `verify_bundle --recompute`（F08）。
- 验收基线（F08.4）：自动化测试 643 通过、3 个 live 用例默认排除、1 个预期警告、
  Django check 0 issues、迁移 0011（在隔离库验证）。