# F03 开发计划 · Issue、PR 与落地提交追踪

状态：**四批工程已交付，验收以 [F03/1.1 复核](#review-11) 为准，旧版样本统计已撤回**；F03 不联网，不改 F02，不执行目标仓库代码，不计算 AST、复杂度或统计检验。离线 core/traceability.py 及旧 IssueFixLink 继续服务演示，不能直接升级为正式标签。

## 0　模块定位与职责边界

```mermaid
flowchart TD
    A["F02 冻结采集快照"] --> B["输入完整性校验"]
    B --> C["Issue 分类与事件整理"]
    B --> D["PR 引用解析"]
    B --> E["Commit 成员证据"]
    C --> F["Issue-PR 多对多关联"]
    D --> F
    F --> G["PR 落地范围验证"]
    E --> G
    G --> H["证据等级判定"]
    H --> I["Bug Fix / Feature 分类"]
    I --> J["可信修复链路"]
    I --> K["未验证及排除记录"]
    J --> L["F04 历史版本静态分析"]
```

| 功能 | F02 | F03 | F04 |
|---|---|---|---|
| GitHub API 请求 | ✅ | | |
| 原始事件存储 | ✅ | | |
| PR 提交成员采集 | ✅ | | |
| Issue 分类 | | ✅ | |
| 关闭关键词识别 | | ✅ | |
| Issue–PR 关联 | | ✅ | |
| 落地提交验证 | | ✅ | |
| A/B/C 证据分级 | | ✅ | |
| Bug Fix / Feature 判定 | | ✅ | |
| 修复前文件恢复 | | | ✅ |
| AST、Radon 分析 | | | ✅ |

本地 Git 对象由独立联网命令 `manage.py fetchrepo` 准备（clone/增量 fetch + refs/pull/*/head + 默认分支固定 SHA）；`trace` 分析路径完全离线只读该目录。

## 1　输入与准入

- 输入为 collection_run_id、本地清单及其 SHA-256、规则版本、仓库身份、可选完整本地 Git 对象及默认分支固定 SHA。首次读取和完成前均复核清单，发生漂移则终止，不能自动切换到最新运行。
- 正式路径要求 research、SUCCESS、四项覆盖为 true、仓库数字 ID 与窗口可核实，页面原文可回放。逐对象再核对来源、事件目标、原始 SHA 与状态。仅有快照没有 Git 时，允许构造候选边，落地验证记 UNKNOWN。
- PARTIAL、basic、sample 只允许显式诊断，结果不得进入主统计。Git 全历史分母和 research_ready 留给后续研究服务。校验失败、跨协议或目标归属未知的旧事件不得借用同号对象。
- 缺少窗口外 PR、跨仓记录或关闭事件时，输出补采清单，包含目标仓库、编号、证据类型和缺口原因。由 F02 新建运行，禁止在分析中补请求。

## 2　数据契约与领域规则

以下模型已通过 analysis 0005 和 0006 迁移。

| 实体 | 关键字段与唯一性 |
|---|---|
| TraceRun | collection_run（PROTECT）、manifest_sha256、rule_version、git_anchor、mode、state、开始结束时间。成功结果只读 |
| TraceEvidence | run、来源流、目标种类与编号、来源 ID 或页摘要、JSON 定位、事件时间、匹配片段位置、证据类型。按来源与定位去重 |
| IssuePREdge | run × issue_snapshot × pr_snapshot 唯一。关联多条 TraceEvidence，保留 grade、reason、冲突和撤销信息 |
| PRCommitEdge | run × pr_snapshot × sha × role 唯一。role 区分 PR_MEMBER 与 LANDED，不以成员 SHA 代替落地 SHA |
| Landing | run × PR × base_sha × head_sha。记录合并策略、核验方法、范围状态。未确认时禁止输出 F04 基线 |

先解析来源边，再聚合同一对象对，最后独立判断类别和落地范围。Issue/PR 编号必须与仓库身份一起解析。REST node_id 与 GraphQL id 对照，数字 id 单独保存。同一 Issue 可关联多个 PR，反向亦然。多来源不重复计样本。

| 判定 | 最低证据 | 使用范围 |
|---|---|---|
| A | 明确关闭事件能定位对应 PR 或落地提交，PR 已合并，实际落地范围已核实，时间及身份无冲突 | 按 Bug 或 Feature 分类后进入主样本 |
| B | 可解析的明确关闭引用并有对应 PR 或提交记录，缺完整关闭或落地证据 | 单独报告和敏感性分析 |
| C | 普通提及、弱关键词或仅 cross-referenced | 探索，不推断修复 |
| UNKNOWN / CONFLICT | 缺证、冲突、撤销、重新打开未解决、时序不可确定等 | 单列原因，不晋升 |

标签优先于关键词。Bug 与 Feature 混合、同一 PR 涉及相反类别、仅有当前标签而缺截止时证据均单列。截点前最后有效关闭与重开事件须可排序。正文忽略代码块、引用、否定句，保留显式跨仓语义。普通提及不能证明修复。

普通合并核对目标分支可达性、父关系和来源，取合并前第一父与合并提交。Squash 核对压缩落地提交及父版本。Rebase 需证明连续落地范围，不能仅凭相似提交标题。Compare 候选、GraphQL OID、当前默认分支 HEAD 均不能单独证明落地范围。一个 PR 对 F04 只输出一次已核实的净变更范围。

## 3　分批交付

| 批次 | 工程范围 | 退出条件 |
|---|---|---|
| F03.1 | 清单验证、只读输入适配、运行与多对多模型、迁移和测试夹具 | 可对固定输入重复运行，库表和原始响应不变，跨仓同号和清单漂移被拦截 |
| F03.2 | 引用解析、事件归一、证据边和分类规则 | 正反例逐条匹配，重复证据不重复计数，保留每个判断依据 |
| F03.3 | 本地 Git 落地验证、等级决策、F04 输入 | 普通合并、Squash、Rebase、回滚及缺失历史均有测试，无法验证时不输出落地范围 |
| F03.4 | 管理命令、JSON/CSV、审计与人工核对 | 同一输入顺序扰动后结果稳定，人工复查一条 Bug 和一条 Feature，再做分层抽检 |

管理命令为 python manage.py trace --collection ID --manifest PATH --git PATH --mode research。输出 edges.csv、landings.csv、exclusions.csv 和 summary.json。每条结论可回溯到事件或原文位置；输出不含令牌和完整正文。F04 仅接收有仓库、唯一 PR、已验证基线与目标 SHA、类别及出处的记录。

## 4　首批验收清单

- T01–03 检查同仓正常导入、清单篡改、目标归属缺失。
- T04–06 检查 PARTIAL 诊断隔离、旧协议拒绝、运行中途数据漂移。
- T07–09 检查多对多、跨仓同号、重复证据幂等。
- T10–12 检查冻结运行复现、无网络执行、F02 表与 qwerty 零写入。
- 后续回归包含普通引用与关闭引用区别、注释和代码块、重新打开、时区边界、标签冲突、Fork 删除、超过 250 的残缺成员、BASE 已包含 HEAD 及合并策略差异。

RQ1 分母是窗口内符合条件的唯一 Bug Issue。分子是至少一条 A 级链的唯一 Bug Issue。没有完整分母时不报覆盖率。人工复核记录来源、理由、复核者、正确数与抽查数，不把抽检精度当召回率。

## 5　F03.1 交付记录（2026-12-17）

**范围**：清单验证、只读输入适配、运行与多对多模型、迁移、测试夹具、fetchrepo 命令。

- `analysis/models.py` + `analysis/migrations/0005_*`：TraceRun（collection_run PROTECT，输入三元组唯一）、TraceEvidence（按来源流/来源键/定位哈希去重）、IssuePREdge（run×issue×pr 唯一，多证据 M2M，grade/冲突/撤销）、PRCommitEdge（run×pr×sha×role 唯一，PR_MEMBER/LANDED 分离）、Landing（run×pr×base×head 唯一，CONFIRMED 才可输出 F04 基线）。旧表 qwerty 与 F02 表零改动。
- `core/trace_input.py`：清单 = `collection_manifest` 导出的 F02 完整性回执（schema `F02-receipt-1`）。`load_manifest`（SHA-256 首尾复核、schema 校验）、`FrozenCollection.validate`（回执与库表一致：状态/Profile/协议/API 版本/窗口/coverage/数字 ID、页面逐页回放、目标归属）、`fingerprint`+`check_drift`（回执逐表摘要重算，中途漂移终止）、`Gaps` 补采清单（窗口外 PR/目标缺失事件/缺关闭事件）、`TraceContext`（同输入复用 TraceRun，SUCCESS 只读，git 锚点离线核实）。
- `core/fetchrepo.py` + `analysis/management/commands/fetchrepo.py`：独立联网命令（clone/增量 fetch、refs/pull/*/head、默认分支锚点 SHA、Token 仅环境变量且绝不输出）。
- `tests/test_f03_batch1.py`：22 项离线用例覆盖 T01-T12 + 准入分支 + fetchrepo（file:// 本地远端）。

**验收**：全量 Mock **148 passed, 3 deselected（live）**；`manage.py check` 0 issues；`makemigrations --check` 无漂移；迁移 0005 已应用开发库。

**已知取舍**：
- TraceEvidence 的 locator 哈希由调用方负责计算（F03.2 解析器统一生成，杜绝手工不一致）；
- Landing.landed_commits 暂用 JSON 列表；若 F03.3 落地验证需要逐提交状态（回滚/缺失），再拆子表；
- 补采清单目前只覆盖三种缺口类型，跨仓记录缺口在 F03.2 引用解析落地时补充。

## 5.1　F03.2 交付记录（2026-12-17）

**范围**：引用解析、事件归一、证据边构建、分类规则、补采清单扩展。

- `core/trace_refs.py`：正文引用扫描。三种形态（完整 URL / `owner/repo#n` 跨仓简写 / 本仓 `#n`）、commit URL、关闭关键词（fixes/closed/resolves 等，允许冒号、大小写不敏感、只作用于紧邻引用）；忽略围栏/缩进代码块与 `>` 引用块；否定语境（同一句内、引用之前）标记 negated 不产生证据；`C#123`、`SHA#1` 等边界不误配；跨仓简写保留显式仓库语义。
- `core/trace_events.py`：GitHubEvent → 语义事件（CLOSED/REOPENED/CROSS_REFERENCED/MERGED/REFERENCED/LABELED/UNLABELED，其余忽略）。排序键 (event_time, source_id) 保证顺序扰动后结果稳定；timestamp_source=UNKNOWN 的事件绝不进入精确排序，`last_effective_closing` 对不可排序组强制 review_needed（截点前最后有效关闭与重开须可排序）。
- `core/trace_links.py`：证据边构建。关闭事件 commit_id 与 PR observed_merge_sha 精确匹配 → CLOSING_EVENT；同仓交叉引用 → CROSS_REFERENCE（Issue↔PR 双向聚合）；正文引用 → BODY_REFERENCE（裸 `#n` 对照快照消歧，Issue 与 PR 共用编号序列）；重开后未再关闭 → 边 revoked；PullRequestCommit → PRCommitEdge(PR_MEMBER) 且 `membership_truncated()` 暴露 250 截断；LABEL 证据行保留分类判断依据；全部 get_or_create，同一 TraceRun 重跑不产生新行、不重复计数。
- `core/trace_classify.py`：标签优先于关键词；Bug+Feature 混合或同一 PR 涉及相反类别 → MIXED 单列复核；否定/预期行为表述（not a bug、by design）不推翻标签但置复核；无标签时标题+正文关键词回退，OTHER 标记问题/文档类。链路分类写入 IssuePREdge.classification/classification_reason（迁移 0006）。
- `core/trace_input.py`：补采清单新增四类——跨仓引用、引用对象缺失、交叉引用归属未知、已删 Fork（head_ref 形如 owner:branch 但 head 仓库信息缺失）。F03.1 的 T01 断言按新键语义更新。
- `tests/test_f03_batch2.py`：35 项离线用例，覆盖 §4 后续回归项：普通引用与关闭引用区别、代码块/引用块/否定句、重新打开（撤销与再关闭）、时区边界（同刻不同偏移）、标签冲突、Fork 删除、超过 250 的残缺成员，以及幂等重跑、零写入与补采清单。

**验收**：全量 Mock **183 passed, 3 deselected（live）**（原 148 项 + 35 项新增，batch1 T01 断言按语义更新）；`manage.py check` 0 issues；`makemigrations --check` 无漂移；迁移 0006 已应用开发库。

**已知取舍**：
- 关闭关键词只作用于紧邻引用（"Fixes #12 and #13" 中 #13 记为普通引用，不冒充关闭引用，从严不从严）；
- 交叉引用在 Issue 与 PR 两条时间线各记一条证据行（来源流不同），但边只计一次；
- COMMIT_MESSAGE 证据留待 F03.3：F02 未存储提交消息，需本地 Git 读取（引用解析器可直接复用）；
- Issue 级分类为纯函数，不落库；链路级分类随 IssuePREdge 落库。RQ1 分母所需的窗口内唯一 Bug Issue 计数在 F03.4 汇总时用该纯函数重算；
- 已删 Fork 检测依赖 head_ref 的 fork 分支命名规则（owner:branch），同仓分支名不可能含 ":"，无歧义。

## 5.2　F03.3 + F03.4 交付记录（2026-12-18）

**范围**：本地 Git 落地验证、Landing 与 LANDED 边、证据等级决策、导出模块、trace 管理命令、真实样本复核。

- `core/trace_git.py`：只读核验（rev-parse/cat-file/rev-list/log/diff-tree，绝不写仓库）。MERGE=合并提交双父+第一父链含基线+第二父==PR HEAD；SQUASH=单父+基线可达+消息含 "(#N)"；REBASE=第一父链末 len(members) 连续段逐提交补丁等价（`--no-commit-id` 输出、归一化 index 行，链上无关 main 提交不影响判定）+每提交单父（拒嵌套合并），落地 SHA 为重写后的提交而非成员 SHA；回滚=merge..HEAD 第一父历史中 Revert 消息/正文含落地 SHA → ROLLBACK、净范围为净空；未合并 → REJECTED；缺对象/缺 Git 目录/父关系不符/补丁不匹配 → UNVERIFIED 且不输出落地范围；B5-04 BASE_ANCESTOR_OF_HEAD → REJECTED；已删 Fork（head 仓库信息缺失）→ UNVERIFIED 需人工复核。
- `core/trace_landings.py`：逐 PR 核验 → Landing(run×pr×base×head) 幂等更新；仅 CONFIRMED 写入 PRCommitEdge(role=LANDED, source=LOCAL_GIT)，与 PR_MEMBER 成员边分离；git 目录从 TraceRun.git_anchor 的 "PATH@SHA" 拆分。
- `core/trace_grades.py`：A=关闭事件定位+PR 已合并+落地 CONFIRMED+分类明确（BUG_FIX/FEATURE）+未撤销+无时间冲突；B=明确关闭引用但缺合并/落地/分类任一环节（缺什么写什么）；C=普通引用/cross-referenced，不推断修复；CONFLICT=撤销或关闭事件早于合并时间（conflict_reason 单列）；UNKNOWN=无证据占位。判定依据以 "；等级 X：…" 追加进 edge.reason，重跑幂等（先剥除旧后缀）。
- `core/trace_report.py`：edges.csv（issue/pr/grade/classification/revoked/证据类型与计数/reason/conflict_reason）、landings.csv（pr/base/head/策略/核验方法/状态/landed_commits/error_reason）、exclusions.csv（category=excluded/revoked/mixed/multi_pr/gap:* 单列原因）、summary.json（schema "F03-summary-1"、counts、gaps、rq1、f04_input、audit 占位）。稳定排序、不含易变时间戳、不含令牌与完整正文 → 同一输入重复导出字节一致。F04 仅接收 A 级+分类明确+Landing CONFIRMED+该 Issue 的 A 级 PR 唯一的记录（多 PR 进 exclusions）。
- `core/trace_input.py`：新增 `TraceContext.abort()`——begin 失败或已有终态时不动 TraceRun，仅 begin 完成后改写 RUNNING 终态。
- `analysis/management/commands/trace.py`：`--collection/--manifest/--expected-sha256/--git/--mode/--output`；流程 begin→build→build_landings→apply_grades→export→finish(True)；TraceInputError→abort+CommandError，未预期异常→abort 后重抛；SUCCESS 只读重跑拒绝。
- `tests/test_f03_batch3.py`（27 项）：真实 file:// 构造仓库覆盖普通合并/Squash/Rebase（含 main 推进后的真实重写）/回滚/缺失历史/未合并/无 Git 目录/BASE 已包含 HEAD/第二父不符/成员数不符/已删 Fork；Landing 落库与 LANDED 边、幂等重跑、零写入 F02；等级 A/B/C/UNKNOWN/CONFLICT（撤销、关闭早于合并）与理由幂等。另含 B5-04 语义回归对（`HEAD_ANCESTOR_OF_BASE` 拒绝 / `BASE_ANCESTOR_OF_HEAD` 正常推进）——真实数据暴露的关系倒置缺陷修复后固化。
- `tests/test_f03_batch4.py`（17 项）：导出字节级确定性、输出不含令牌与正文、CSV 内容、exclusions 四类、summary schema/f04_input 字段、RQ1 分母分子口径与不报覆盖率分支、事件插入顺序扰动后 csv 与 summary 一致、trace 命令端到端/篡改拒绝/abort 置 FAILED/零写入/只读重跑。

**验收**：全量 Mock **229 passed, 3 deselected（live）**（183 + 27 + 17，另有 batch1 补充 2 项）；`manage.py check` 0 issues；`makemigrations --check` 无漂移；无新迁移。

**真实数据暴露的缺陷（本批修复，均有回归用例）**：
- B5-04 关系倒置：trace_git 曾对 `BASE_ANCESTOR_OF_HEAD`（merge_base==base，head 领先的正常 PR 形态）判 REJECTED，样本仓库 25 个已合并 PR 被误拒。以 F02 口径（test_f02_batch5.py 注释）为权威修正为 `HEAD_ANCESTOR_OF_BASE`（merge_base==head，BASE 已包含 HEAD → 历史比较范围无效）才拒绝；
- Windows 编码：`subprocess.run(text=True)` 按系统 GBK 解码 git 的 UTF-8 输出，reader 线程抛 UnicodeDecodeError 静默截断输出；改为 `encoding="utf-8", errors="replace"`；
- 回滚 SHA 误报：find_revert 首版优化用 `--format=%H%x00%B%x00` + split("\x00\x00")，实测 git log 记录间只有单个 NUL，从不分裂 → 整段当一条、把 HEAD 误当回滚 SHA；改为 RS（0x1e）分隔成对解析，正确返回真实回滚提交。

**已知取舍**：
- 真实样本复核（§5.3）：见下方小节，样本与复核意见随采集窗口记录。

## 5.3　旧规则样本记录（已被 §6 替代）

> 下文是原报告，保留作审计对照。所称 5/5 为 AI 自查，缺少独立人工标注，不能引用为准确率。

**样本**：encode/httpx，窗口 2020-01-01 ~ 2020-07-01（Run 7，research/SUCCESS），Issue 153、PR 183；本地 Git `var/trace_repos/httpx` 锚定 main@`e347fb5e93b91f7cf63a575f595f33db8d90fe20`（1910 条 PR refs）；输出 `var/trace/out7/`（receipt_7.json，SHA-256 `a0071e85…`）。

**总体**：edges 81（A 21 / B 18 / C 42 / CONFLICT 0 / UNKNOWN 0）；Landings 183（CONFIRMED 134 / REJECTED 48 / ROLLBACK 1）；f04_input 21；exclusions 147；gaps 81（窗口外 PR 7、跨仓引用 31、引用对象缺失 43）。RQ1：分母 68、分子 13、覆盖率 19.1%（分母完整故报告；样本特性，不推断总体）。

**人工复核（复核者：AI 助手；正确 5/5，抽检精度不作为召回率）**：
- Bug（A 级）：issue #720 → PR #721。PR 正文 "Fixes #720"；SQUASH CONFIRMED，landed `bd57b650…`；本地 Git 单父提交 `0ed0314…` 第一父可达 base `bc6163c…`；merged_at == issue closed_at（2020-01-06T11:13:06Z）。判定正确。
- Feature（A 级）：issue #768 → PR #963。PR 正文 "Closes #768"；SQUASH CONFIRMED，landed `d2816c9c…`；本地 Git parent == base `ba073c8a…`；merged_at == closed_at（2020-05-21T11:22:18Z）。判定正确。
- 分层抽检 A：#724 → #737（closes #724、SQUASH CONFIRMED、四要素齐备，A 正确；分类经关键词回退——见下观察）。
- 分层抽检 B：#771 → #774（closes #771、已合并且落地 CONFIRMED，但标签 user-experience → UNCLASSIFIED，缺分类 → B 正确，缺什么写什么）。
- 分层抽检 C：#715 → #722（正文普通引用、closing=False、PR 未合并 → C 正确，不推断修复）。
- ROLLBACK：#866（landed `939f3ce7…` 被 `631ba9763…` Revert，消息 `Revert "Add content-length header for empty bytestream (#866)" (#898)`、正文 "This reverts commit 939f3ce7…" → ROLLBACK、净范围空。修复 find_revert 前曾误报回滚 SHA 为 HEAD，修复后正确）。

**退出条件核实**：
- 顺序扰动稳定：Mock batch4 事件插入顺序扰动后 csv/summary 字节一致；真实样本两次独立运行（find_revert 修复前后各一次）edges/landings/等级计数与 f04_input 完全一致；
- 人工复查一条 Bug + 一条 Feature 后再分层抽检：完成（上表）。

**样本观察（F04 或后续批次参考，不修 F03）**：
- 关键词回退误报风险：#724/#737「Version 0.11.0」为 release/changelog 类 Issue，标签 docs 不命中，正文含 "errors" 触发 bug 关键词回退 → BUG_FIX。可考虑对标题命中 OTHER_TITLE_MARKERS 的 Issue 禁用 bug 关键词回退；
- revert-of-revert：Revert PR 的历史中还有更早的 revert（300bfc94…），按计划字面「落地后出现 Revert」判 ROLLBACK，链式恢复语义留待 F04；
- rich 仓库样本不适格（edges 仅 3 条全 C：正文零 "Fixes #N"、closed 事件 commit_id 全 null、referenced 事件 commit 仅 1/29 在成员提交内）——判定正确但无法做 Bug/Feature 复核，故换 httpx。


<a id="review-11"></a>
## 6　F03/1.1 独立复核（2026-12-18）

**工程验收通过，Run 7 暂无正式 F04 输入。** 本节覆盖 §5 中旧版本的结论。原始输出保留在 var/trace/out7，新版在 var/trace/run7-accepted，均为本机数据。采集 7，追踪 8，原始清单 SHA-256 为 a0071e85c0cc9737a093e3cfd8b4b587aefc6308f73fc6679e770592f3272abc，Git 锚点 e347fb5e93b91f7cf63a575f595f33db8d90fe20。

| 口径 | 旧版 | F03/1.1 |
|---|---:|---:|
| A / B / C | 21 / 18 / 42 | 0 / 39 / 42 |
| RQ1 可确认链路的唯一 Bug Issue / 规则识别的 Bug Issue | 13 / 68 | 0 / 58 |
| F04 主样本 PR | 21 | 0 |
| 落地确认 / 拒绝 / 回滚 | 134 / 48 / 1 | 134 / 48 / 1 |

原始 159 条 Issue 关闭事件中，124 条在 2020-07-01 UTC 之前，均缺少 commit_id。严格规则要求有带时间的有效关闭事件能直接定位 PR。旧版 21 条 A 均无此证据。修订后的 0/58 是当前证据与识别规则下的可验证比例，不能用作缺陷修复率。标签取自采集快照，关键词回退含推断成分，分母不能视为人工确认的 Bug 总数。16 条有落地且分类明确的 B 级候选仅供抽检，不自动进入 F04。

- #720→#721、#768→#963 的正文有明确关闭引用，本地存在相应提交，但无关闭事件直接定位 PR，均为 B。#724 是发布记录，禁止仅凭正文 errors 归为 Bug。#866 核对到回滚 631ba9763526。
- 准入与完成前重算回执，输出经复核后发布。汇总包含清单与 Git 锚点。对同一 PR 的多 Issue 只导出一条净范围；相反类别进入 MIXED。F04 应读取 before_sha（首个落地提交的第一父）及 after_sha（最后落地提交），保留 base_sha/head_sha 描述原始 PR。诊断模式不输出正式输入。
- 234 项离线测试通过，3 项 live 未执行。Git for Windows 本地克隆在沙箱中受限，复测用短路径并在沙箱外运行。数据库副本及开发库两次复算的三个 CSV 摘要分别一致，运行前后 F02 清单核验通过。Django check、迁移一致性均通过。
- 局限包括当前 Squash 仍依赖单父关系及 PR 编号，回滚仅识别明确的标准回滚消息，未恢复回滚再回滚后的净状态。正式研究需补采能定位关闭者的证据或换用具备此证据的窗口，并独立复核 Bug 与 Feature 各一条。禁止为了取得样本放松 A 级门槛。
