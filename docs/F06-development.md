# F06 · 仓库历史、热点与多仓比较

[总交接与 C0 契约](F06-F08-handoff.md) · A 线 · P0 · 预计 8–12 人时

## 1. 输入与边界

消费登记快照的 repo、默认分支冻结 SHA、UTC 半开窗口、受控 Git 对象目录及 F03/F05 显式关联。历史计算只读本地 Git，禁止 checkout、reset、fetch 或运行仓库代码。分支名仅用于说明。锚点移动、缺对象或浅克隆应提示补齐历史，不得自行取 HEAD。历史可独立生成，缺上游研究结果时只禁用关联指标。

## 2. 工单与验收

| 工单 | 拟建文件 | 具体工作 | 完成条件 |
|---|---|---|---|
| F06.1 | core/history_git.py、tests/test_f06_git.py | 校验仓库身份、锚点、对象可读性、非浅库。流式读取第一父链，记录 SHA、父 SHA、提交时间 | 合并只计一次，侧支提交不重复；UTC 起点计入、终点排除。异常返回原因 |
| F06.2 | core/history_metrics.py、tests/test_f06_history.py | 生成月度、路径和文件类别统计，按规则稳定排序 | 无提交补零，缺历史不补零，热点可追溯到具体 SHA |
| F06.3 | core/history_compare.py、tests/test_f06_compare.py | 适配 core/research.py 的 Cohort 与 compare，另做时分秒、协议和逐指标校验 | 同窗双仓通过，重复、缺失和不兼容均有错误码 |
| F06.4 | analysis/management/commands/history.py、compare_snapshots.py、tests/test_f06_integration.py | 输出不可变产物并接入 gateway，补运行说明和独立核算脚本 | 重跑结果相同，F07/F08 读取同一份结果 |

### 计算规则 history-1

1. 使用 `git rev-list --first-parent --parents --timestamp <anchor>` 或等价命令。按 committer 时间换算 UTC，在应用层精确过滤，不能遇到早于窗口的单个提交就提前结束。根提交与空树比较；普通和合并提交均与第一父比较。使用参数数组，关闭外部 diff、textconv 和交互式拉取。
2. 按 Git 的 NUL 分隔输出解析状态与 numstat，固定 rename 阈值 50%。路径含空格、中文、制表符可用。重命名保留 old_path，热点按变更当时的新路径，删除用旧路径；首版不跨历史追踪别名。复用 F04 文件分类器和版本，分类按目标路径，删除按旧路径。新增与删除均计变更，无内容改名计触达、churn=0。
3. 月份按 UTC 自然月列出与窗口相交的所有月份，标识 partial_month。月提交数按唯一 SHA，月文件数按去重路径，月触达数按 (SHA,path) 去重。文本 churn=新增+删除，二进制单列，行数 null。含二进制时展示“可计量文本行数”和未计数文件数。空提交只增提交数。
4. 热点按路径汇总不同 SHA 数，次序按触达数降序、文本 churn 降序（空值最后）、路径升序。默认 Top 10，导出全部。热点只表示修改频率，不推断缺陷风险。
5. 每百次落地中已核验 Bug 提交数为 100 × 严格标签 Bug 合格 PR 已验证落地 SHA 与窗口第一父集合的交集去重数 / 窗口第一父去重 SHA 数。输入需能从 F05 严格 Bug、共享合格边和 F03 Landing 逐一对应。一个 SHA 多 Issue 只计一次。范围不明、证据不可用或分母为零时为 null 并说明。不得把 RQ1 的 Issue 覆盖率、PR 数混入。此指标不受生产文件过滤，展示时明确范围。
6. 历史完整性独立记录。区分提交遍历完成和文件差异完整，保存缺失对象、受影响指标、原因。缺失影响的指标不可比较。按月汇总提交数必须等于去重总数，文本新增、删除分别与明细核平。

### 比较协议 compare-1

至少两个不同规范仓库，各选一个不同快照。精确比较 UTC 时间戳和窗口、历史范围、时间字段、重命名阈值、分类规则、算法版本与分组定义。规范 JSON 排序后取 SHA-256 作为协议摘要，不包含各仓不同的仓库名、运行 ID、锚点、采集时间、内容哈希；这些作为来源另存。旧 Cohort 仅支持 date，不得截断日内差异后放行。若需扩展，新增适配接口并保留旧测试。

同名仓库、重复运行、未知来源、窗口或协议不一致、历史失败、非法计数和正式/示例混用应拒绝。仓库名忽略大小写。缺 F05 不影响完整历史的单独比较；研究指标要求所有参与仓同版本、同来源范围且能计算，失败指标统一置空附原因。跨仓只并排列示，不合并函数或 p 值。允许描述性比较，页面明确样本量与限制。

## 3. 产物与拟新增命令

`python manage.py history --snapshot <uuid>` 生成独立历史版本，`python manage.py compare_snapshots --snapshots <uuid1> <uuid2>` 生成比较版本。命令返回新引用，不回写已冻结的旧目录。F08 工作进程调用同一服务，也允许在发布前对暂存快照生成历史。历史摘要引用原快照内容摘要，比较固定各历史版本。

| 产物 | 必备字段 |
|---|---|
| history.json | schema、repo、anchor、window、protocol_digest、输入摘要、完整性、缺口、总计、Git 版本 |
| commits.csv | sha、first_parent、committed_at_utc、month、is_merge、strict_bug 状态 |
| touches.csv | sha、path、old_path、status、category、binary、added、deleted |
| months.csv | month、partial_month、commits、paths、touches、added、deleted、binary_count、coverage |
| hotspots.csv | path、category、commit_count、text_churn、binary_count、last_commit_at |
| comparison.json / comparison.csv | 输入版本列表、协议、每仓指标、分母、有效 n、不可用原因 |

## 4. 必测夹具

- 窗口 [2020-01-01, 2020-04-01) UTC。1 月根提交新增 a.py 两行，3 月修改同一路径加一删一，4 月 1 日再提交。预期月提交 [1,0,1]，窗口 churn=4，a.py 触达 2 次。加一个多标签重复引用，分子仍按 SHA 去重。
- 单独构造合并、变基、提交时间逆序、纯改名、删除、空提交、二进制、浅库、缺对象、锚点后新增提交。改变本地 HEAD 后对旧锚点复算，原结果应保持一致。
- 两个临时 Git 仓库同窗比较，分别注入同仓大小写、结束时间偏差一秒、规则版本变化、分母为零、分子大于分母。明确拒绝与单指标不可用的区别。
- 对 httpx 使用独立 git log 第一父输出按 UTC 再过滤，对照 SHA 集合和月汇总，并抽取一次 merge 和一次 rename 核对 numstat；窗口无对应事件时用夹具补测并标识。真实第二仓未授权采集时只报告双仓夹具验收。
