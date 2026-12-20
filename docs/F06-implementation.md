# F06 仓库历史与多仓比较 — 实现说明

> 对应批次：F06.1–F06.4；共享契约：`docs/C0-contract.md`、`docs/F06-development.md`、
> `docs/F06-F08-handoff.md`。本模块只读取本地 Git 对象目录，不 checkout / reset /
> fetch / 运行仓库代码；历史产物只追加新版本，旧目录不回写。

## 1. 新增 / 修改文件

| 路径 | 职责 |
| --- | --- |
| `core/history_git.py` | Git 只读：仓库身份 / 锚点 / 浅克隆校验，第一父链遍历，逐提交差异（改名 50%、删除、二进制） |
| `core/history_metrics.py` | 历史聚合：月度补零、触达、热点、文件类型、总计与完整性口径 |
| `core/history_compare.py` | 比较协议适配：窗口 / 协议 / 来源 / 仓库一致性谓词，指标顺序与展示元数据 |
| `analysis/services/history.py` | 替换桩：`generate_history(snapshot_id, *, git_path="", write=True)`、`latest_history_summary(snapshot_id)` |
| `analysis/services/compare.py` | 替换桩：`compare_snapshots(ids, *, persist=False)`，C0 §4 比较 data 与拒绝码 |
| `analysis/management/commands/history.py` | `history` 管理命令 |
| `analysis/management/commands/compare_snapshots.py` | `compare_snapshots` 管理命令 |
| `tests/test_f06_git.py` | Git 读取单元测试（真实临时仓库） |
| `tests/test_f06_history.py` | 历史服务测试（复用幂等、HEAD 后移不变、缺失 / 浅克隆、补零） |
| `tests/test_f06_compare.py` | 比较服务测试（全部拒绝码、单指标不可用不拒绝） |
| `tests/test_f06_integration.py` | 命令端到端与 comparison 产物登记 |

未改动共享层：`analysis/services/{contracts,storage,readers,snapshots,rows,gateway,fake_gateway}.py`、
`analysis/models.py`、`config/*`、`docs/F06-F08-handoff.md`。

## 2. 命令用法

### 2.1 生成历史 `history`

```bash
# 基于快照登记的 git_path 生成 / 复算（相同输入复用既有版本，不新建 revision）
python manage.py history --snapshot <uuid>

# 显式指定本地 Git 对象目录
python manage.py history --snapshot <uuid> --git var/trace_repos/httpx

# 仅计算不落盘（调试）
python manage.py history --snapshot <uuid> --no-write
```

| 参数 | 说明 |
| --- | --- |
| `--snapshot` | 快照 UUID（必填） |
| `--git` | 本地 Git 对象目录；缺省取快照登记的 `git_path` |
| `--no-write` | 只计算，不发布历史产物 |

输出包含：`revision`、`reused`、`protocol_digest`、窗口、`commits / merges / touches / text_churn`、
完整性（`commits_completed / diffs_completed / missing`）。

### 2.2 多仓比较 `compare_snapshots`

```bash
# 表格输出到终端
python manage.py compare_snapshots --snapshots <uuid1> <uuid2>

# JSON / CSV 落盘到目录
python manage.py compare_snapshots --snapshots <uuid1> <uuid2> \
    --format json --output var/tmp/compare_out
python manage.py compare_snapshots --snapshots <uuid1> <uuid2> \
    --format csv --output var/tmp/compare_out --persist
```

| 参数 | 说明 |
| --- | --- |
| `--snapshots` | ≥2 个快照 UUID（去重后比较） |
| `--format` | `table`（默认）/ `json` / `csv` |
| `--output` | 输出目录；缺省输出到终端 |
| `--persist` | 把比较结果登记为首个参与快照的 `comparison` 区块产物 |

## 3. 产物与 Schema

### 3.1 `history` 区块（每版本一份，挂快照 `history/v1/`）

| 文件 | kind | schema | 说明 |
| --- | --- | --- | --- |
| `history.json` | `history_summary` | `F06-history-1` | 历史摘要 + 完整性 + 指标 |
| `commits.csv` | `history_commits` | `csv` | 窗口第一父提交清单 |
| `touches.csv` | `history_touches` | `csv` | 文件触达明细 |
| `months.csv` | `history_months` | `csv` | 月度聚合（自然月补零） |
| `hotspots.csv` | `history_hotspots` | `csv` | 热点文件排行 |

**`history.json` 顶层字段**（与 C0 §5 及 `tests/fixtures/v3/*/history/history.json` 同构）：

`schema, repo, anchor, window{start,end}, history_rule, protocol, protocol_digest,
input_digest, completeness{commits_completed, diffs_completed, missing_objects,
affected_metrics, reasons}, gaps[], totals{...}, metrics{bugs_per_100_landings,
bugs_per_100_landings_keyword_fallback_diagnostic},
git_version, source{collection_run, trace_run, change_run}`。

- `bugs_per_100_landings`：主指标，严格标签口径（定义见 §4）。
- `bugs_per_100_landings_keyword_fallback_diagnostic`：关键词回退敏感性诊断块，
  承载 edges 合格 BUG_FIX 全集（严格 + 回退）的落地交集，仅信息展示，不计入主指标；
  现有读取方（bundle / 比较行）只读主指标字段，新增诊断字段不破坏既有 schema。

**CSV 列：**

- `commits.csv`：`sha, first_parent, committed_at_utc, month, is_merge, strict_bug`
- `touches.csv`：`sha, path, old_path, status, category, binary, added, deleted`
- `months.csv`：`month, partial_month, commits, paths, touches, added, deleted, binary_count, coverage`
- `hotspots.csv`：`path, category, commit_count, text_churn, binary_count, last_commit_at`

### 3.2 `comparison` 区块（`--persist` 时登记到首个快照）

| 文件 | kind | schema | 说明 |
| --- | --- | --- | --- |
| `comparison.json` | `comparison_summary` | `F06-comparison-1` | 比较 data：protocol / protocol_digest / snapshots / metric_order / rows / warnings |
| `comparison.csv` | `comparison_rows` | `csv` | 每快照一行，指标列 `<metric>.value / <metric>.available / <metric>.reason` |

比较行指标顺序：`commits, merges, paths, touches, text_churn, binary_touches,
bugs_per_100_landings`。跨仓只并排列示，不合并函数、不计算 p 值。

## 4. 计算口径

| 口径 | 规则 |
| --- | --- |
| 提交链 | `git rev-list --first-parent --parents --timestamp <anchor>`；合并提交只计一次，侧支提交不重复计入 |
| 时间窗 | committer 时间换算 UTC，半开区间 `[start, end)`；起点计入、终点排除；不在遇到窗外单个提交时提前终止 |
| 月度补零 | 窗口相交的每个 UTC 自然月一行；无提交月份补零，不做跨月插值；首尾月 `partial_month` 标注是否被窗口截断 |
| 去重 | 提交按唯一 SHA；月路径按去重路径；触达按 `(SHA, path)` 去重 |
| 文本 churn | `added + deleted`；二进制文件不计文本行数（`added/deleted` 为空），单列 `binary_touches / binary_files_not_counted` |
| 改名 | `diff-tree -M50%`；纯改名计触达、churn=0；改名+改动按实际增删计 |
| 删除 | 状态 `D`，`old_path` 记录被删路径 |
| 空提交 | 只增提交数，不产生触达行 |
| 热点排序 | 路径去重提交数降序 → 文本 churn 降序（空值最后）→ 路径升序；热点只表示修改频率，不推断缺陷风险 |
| 完整性 | 区分「提交遍历完成」与「文件差异完整」；缺对象记入 `missing_objects`，受影响指标置 `null / available=false` 并写入 `affected_metrics / reasons`，不得冒充零提交 |
| Bug 主指标 | 每百次落地的已核验 Bug 提交数 = 100 ×（F05 严格标签主样本中的 BUG_FIX 合格 PR：`classification_source=LABEL`、`exclusion_reason` 为空，且 edges `grade=A`、未撤销；对应 landing `scope_status=CONFIRMED`、落地 SHA 在半开窗口内；按 SHA 去重）/ 窗口第一父提交去重数；值保留 2 位小数 |
| Bug 诊断块 | `bugs_per_100_landings_keyword_fallback_diagnostic` 分子 = edges 合格 BUG_FIX 全集（严格标签 + 关键词回退）落地 SHA 去重数；仅作敏感性对照展示，不计入主指标，不参与比较行取数 |

**Bug 指标不可用原因码：**

| reason | 触发条件 |
| --- | --- |
| `F05_UNAVAILABLE` | 快照无 `research_summary` 产物 |
| `STRICT_SOURCE_UNAVAILABLE` | 有 research 区块但严格样本不可读：`pr_samples.csv` 缺 `classification_source` 列，或 `pr_samples` 与 `rq1_issues` 均无严格样本来源；主指标不可用，不回退关键词口径 |
| `HISTORY_INCOMPLETE` | 历史差异不完整 |
| `ZERO_DENOMINATOR` | 窗口第一父提交数为 0 |
| `OK` | 指标可计算 |

## 5. 错误码

服务层抛 `analysis.services.contracts.GatewayError`，`field` 按接口标注。

| code | 场景 | 层级 |
| --- | --- | --- |
| `NOT_FOUND` | 快照 / 产物不存在 | 服务 / 网关 |
| `INVALID_PARAM` | 参与比较快照不足 2 个、快照重复、UUID 非法 | 比较服务 |
| `HISTORY_MISSING` | Git 路径缺失 / 不存在、锚点 SHA 不可解析 | 历史服务 |
| `HISTORY_INCOMPLETE` | 浅克隆（含 `.git/shallow`）、逐提交差异缺对象 | 历史服务 |
| `INCOMPATIBLE_WINDOW` | 参与比较快照 UTC 窗口（精确到秒）不一致 | 比较服务 |
| `INCOMPATIBLE_PROTOCOL` | 历史协议 / 版本 / 规则摘要不一致 | 比较服务 |
| `DUPLICATE_REPOSITORY` | 仓库名重复（忽略大小写） | 比较服务 |
| `MIXED_SOURCE` | 正式来源（REAL/LEGACY）与示例夹具（FIXTURE）混用 | 比较服务 |
| `HISTORY_MISSING`（比较侧） | 参与比较快照缺少 F06 历史结果 | 比较服务 |
| `HISTORY_INCOMPLETE`（比较侧） | 参与比较快照历史不完整，不能并排比较 | 比较服务 |

单指标不可用（缺 F05、分母为零、窗口内无提交）**不拒绝整次比较**：行内该指标
`value=null, available=false, reason=<原因码>`，其余指标照常输出。

## 6. 测试覆盖与结果

### 6.1 覆盖项

- Git 单元：普通提交、合并提交、侧支提交不入第一父链、改名、删除、二进制、
  半开窗口端点归属、空提交、无提交月份补零、浅克隆、锚点缺失、路径缺失、根提交差异。
- 历史服务：完整聚合、相同输入复用不新建 revision、锚点后 HEAD 后移结果不变、
  Git 路径缺失 → `HISTORY_MISSING`、浅克隆 → `HISTORY_INCOMPLETE`、产物规格与列名、
  零提交窗口补零。
- 比较服务：normal × normal-peer（2 行，commits 4 vs 2，Bug 50.0）、
  normal × gamma → `INCOMPATIBLE_WINDOW`、normal × partial → `HISTORY_INCOMPLETE`、
  normal × empty（空仓 Bug 指标 `available=false / F05_UNAVAILABLE`，不拒绝）、
  单快照 / 重复快照 → `INVALID_PARAM`、REAL × FIXTURE → `MIXED_SOURCE`、
  同仓重复 → `DUPLICATE_REPOSITORY`、未知快照 → `NOT_FOUND`。
- 集成：`history` 命令发布 + 二次复用；`compare_snapshots` JSON / CSV / 表格输出；
  `--persist` 登记 `comparison_summary / comparison_rows`。

### 6.2 执行命令与结果

```powershell
.\.venv\Scripts\python.exe -m pytest -q tests/test_f06_git.py `
  tests/test_f06_history.py tests/test_f06_compare.py `
  tests/test_f06_integration.py tests/test_c0_contracts.py
```

- 结果：**F06 37 passed**（git / history / compare / integration 合计），耗时约 72 秒。
- `manage.py check`：无问题（0 silenced）。
- `manage.py makemigrations --check --dry-run`：No changes detected（未新增模型，无需迁移）。
- C0 契约测试 `tests/test_c0_contracts.py`：FakeGateway 用例通过；RealGateway 用例在
  当前 SQLite 测试库下因 ORM `exclude(qualification__provisional=True)` 对缺省 JSON 键
  的过滤行为不可见（见 §8 观察 4），与 F06 严格标签改动无关，属共享层待核事项。

测试仅依赖测试库与 `tmp_path`；`settings.PYREPO_SNAPSHOT_DIR` 重定向到临时目录，
不访问 `qwerty.sqlite3`、`var/snapshots`、`var/trace*`、`var/f04`、`var/f05` 或外网。

## 7. Run 7 真实复核（httpx）

### 7.1 环境与输入

- 副本库：`var/tmp/qwerty_f06copy2.sqlite3`（由 `var/tmp/qwerty_c0_copy.sqlite3` 复制，
  未改动开发库 `qwerty.sqlite3`）；快照目录：`var/tmp/f06_snapshots2`；
  设置：`var/tmp/f06_settings2.py`（`PYTHONPATH` 含 `var/tmp`）。
- 复用副本内已登记快照：`b4b2002b-d166-4f80-8855-0db803133bd5`（source=REAL，
  repository=`encode/httpx`）。
- Git 只读目录：`var/trace_repos/httpx`；锚点 `e347fb5e93b91f7cf63a575f595f33db8d90fe20`；
  窗口 `2020-01-01T00:00:00Z .. 2020-07-01T00:00:00Z`；非浅克隆，锚点对象可读。
- 命令：

```powershell
.\.venv\Scripts\python.exe manage.py history --snapshot b4b2002b-d166-4f80-8855-0db803133bd5 `
  --git var/trace_repos/httpx --settings=var.tmp.f06_settings
```

### 7.2 关键数字（F06 产物 vs 独立 git 复算）

独立复算脚本：`var/tmp/f06_recompute.py`；对账结果：`var/tmp/f06_run7_report.json`。

| 指标 | F06 产物 | 独立复算 | 一致 |
| --- | ---: | ---: | --- |
| commits（窗口第一父去重） | 143 | 143 | 是 |
| merges | 0 | 0 | 是 |
| paths（去重触达路径） | 125 | 125 | 是 |
| touches（SHA,path） | 488 | 488 | 是 |
| added（文本行） | 6213 | 6213 | 是 |
| deleted（文本行） | 6022 | 6022 | 是 |
| text_churn | 12235 | 12235 | 是 |
| binary_touches | 6 | 6 | 是 |

**月度提交分布（history / independent）：**

| 月份 | 2020-01 | 2020-02 | 2020-03 | 2020-04 | 2020-05 | 2020-06 |
| --- | ---: | ---: | ---: | ---: | ---: | ---: |
| commits | 48 / 48 | 10 / 10 | 21 / 21 | 11 / 11 | 46 / 46 | 7 / 7 |

**热点 Top（独立复算，按 commit_count → churn → path）：**
`httpx/_client.py`（18 次 / churn 407）、`CHANGELOG.md`（14 / 208）、
`httpx/client.py`（13 / 1717）、`docs/advanced.md`（13 / 591）、
`tests/client/test_redirects.py`（13 / 478）、`httpx/_content_streams.py`（13 / 288）、
`README.md`（13 / 103）、`httpx/__init__.py`（12 / 63）、`httpx/__version__.py`（12 / 24）、
`httpx/_models.py`（11 / 93）。与 `hotspots.csv` 路径、次数一致。

**Bug 落地指标（FIX-02 严格标签口径）：**

- 主指标 `bugs_per_100_landings`：严格 LABEL BUG_FIX PR 5 个
  （721, 758, 763, 780, 995），已核验落地 SHA 与窗口第一父交集去重 **5**；分母 **143**；
  `value = 3.5`（`available=true, reason=OK`）。
  严格落地 SHA：`bd57b650…`、`780d1843…`、`be824041…`、`b2342039…`、`7c8158a8…`。
- 诊断块 `bugs_per_100_landings_keyword_fallback_diagnostic`：edges 合格 BUG_FIX 全集
  10 个（721, 758, 763, 780, 793, 826, 851, 883, 995, 1002），落地交集去重 **10**；
  分母 **143**；`value = 6.99`，仅敏感性对照，不计入主指标。
- **旧口径根因（已修正）**：上一版 `_bug_metric` 只从 edges 筛 `classification=BUG_FIX`、
  `grade=A`、未撤销，未筛 F05 严格标签来源，把关键词回退 PR（793, 826, 851, 883,
  1002）也计入分子，得出错误的 `7.0（10/143）`。修正后主指标只取 pr_samples 中
  `classification_source=LABEL`、`exclusion_reason` 为空的严格样本；关键词回退 PR 只进
  诊断块。F06 产物与独立复算的分子 / 分母 / 值一致。

### 7.3 完整性结论

- `commits_completed=true`，`diffs_completed=true`，`missing_objects=[]`，
  `affected_metrics=[]`，`reasons=[]`：窗口内提交遍历与文件差异**均完整**，
  不存在缺对象 / 浅克隆导致的指标置空；本次未伪造完整性。
- 独立复算方法：`git rev-list --first-parent --parents --timestamp <anchor>` 过滤半开窗口；
  逐提交 `git diff-tree --no-commit-id -r -M50% -z --numstat <parent> <sha>` 统计触达与
  文本增删；Bug 交集来自快照 `trace/v1/edges.csv` + `landings.csv`（`CONFIRMED`）。

## 8. 未决事项 / 共享层观察

1. 比较服务当前只并排展示历史口径指标；F05 RQ 侧分组指标（`group_summary` 等）
   未并入比较行，后续 F07/F08 可在 `core/history_compare.METRIC_ORDER` 扩展，不改契约。
2. `REAL` 与 `LEGACY` 目前按「来源集合唯一」放行；若后续需要区分正式回放与原始采集，
   应在契约层补充来源兼容性矩阵，本模块未私改共享规则。
3. 比较产物 `comparison.json` schema 标记为 `F06-comparison-1`，尚未进入
   `contracts.ARTIFACT_SPECS` 固定清单；如需交付包校验，后续在共享层登记。
4. 共享层观察（非 F06 改动引入）：`gateway.list_snapshots` 用
   `exclude(qualification__provisional=True)` 过滤暂存快照；在 SQLite + Django 5.2
   下，`qualification` 缺省 `provisional` 键时 JSON 键取值为 NULL，该 `exclude` 会把
   缺键行一并排除，导致 RealGateway 登记夹具不可见。修复需在共享层（gateway /
   snapshots 写入显式 `provisional=False`，或改 Python 侧谓词过滤）处理，不在 F06
   独占范围内改动。
