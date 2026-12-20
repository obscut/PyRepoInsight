# F02 Design V1.2.1 · GitHub 采集冻结契约

2026-12-16 整理入库。本文件合并 V1.0、V1.1、V1.2 和 V1.2.1 的有效条款，供后续开发和验收引用。它是设计摘要，实际验证范围见 [交付记录](manifest.md)。F02-T01 至 T90 为原设计的验收规格，不能用 pytest 项数替代覆盖映射。

## 边界与运行方式

F02 记录公开仓库可观察事实及缺口。Django 命令 collect 编排 core/collector.py，core/github_client.py 负责网络，core/raw_payloads.py 管理内容摘要和响应回放。运行根为 CollectionRun，四项完整性保存在一对一 CollectionCoverage。离线 AnalysisRun 及其 qwerty 表保留。F02 不调用 classify，不生成修复结论。F03 只读冻结输入，F04 使用已核实的落地范围。

| Profile | 实际请求 | 完成条件 |
|---|---|---|
| basic | 仓库、Issue 和 PR 列表 | 两个列表完整，证据未请求 |
| sample | 目前与 basic 共用窗口筛选，显式标为样本 | 列表完成即可，population_complete 永远 false。未提供按编号抽样参数 |
| research | 列表、GraphQL 补证、两类时间线、PR 提交、Compare | 所有必需流有结算且无缺口。合并 OID 可选，声明数缺失则成员未验证 |

建议使用固定 UTC 半开区间 [2024-12-01, 2026-12-01)。Issue 按创建时间，已合并 PR 按合并时间，未合并 PR 按创建时间。PR 列表含两类对象，研究合并队列另筛 merged_at。窗口外来源为补证时单列。当前标签、标题、正文、分支引用及状态均为观察快照。created_at、submitted_at 都不可用时事件时间为空。历史状态由下游重建，证据不足记 UNKNOWN。Issue 以 pull_request 键是否存在排除 PR。事件按 run、目标种类、目标编号和来源 ID 去重，无 ID 使用确定性摘要。

## 传输与证据

- REST 版本 2026-03-10。公开仓库只读，按需授予 Metadata、Issues、Pull requests、Contents 读取。Token 仅从环境变量注入，不写入产物。按 Link next 翻页，常规每页 100 条。优先 Retry-After，按资源配额头和 resources.core 诊断，不读旧 rate。区分权限不足、主限流、次级限流及网络或 5xx 瞬时错误。长等待保存断点。Timeline 对象级 410 记缺口，不能等价为空数组。若发现版本失效，停止并排查。
- REST 不依赖 merge_commit_sha。GraphQL 在同一 PR 上观察 mergeCommit.oid 与 commits.totalCount，身份或 HEAD 冲突不采信。OID 不能直接当作修复范围、实际合并策略或历史 BASE。当前声明数依赖 GraphQL。遇到查询错误保守降级。
- PR Commits 直接获取至多 250 条，声明数、唯一成员数、分页及 HEAD 都要核实。Compare 请求采用目标仓库 /repos/{owner}/{repo}/compare/{base_sha}...{head_sha} 并显式分页。Fork 必须同一网络且对象可解析。校验响应 BASE、HEAD、总数、祖先关系和无序 SHA 集合。
- HEAD 已被 BASE 包含、相同、范围未知时，缺可靠历史锚点的补采为 UNVERIFIED。保留直接来源记录。Compare 额外成员必须有独立全量证明才可 COMPLETE_RECOVERED。当前没有该独立来源，额外成员保留为候选，不能自动晋升。Compare 的 historical_anchor_verified 仅反映本次比较范围与直采集合校验，无法证明合并前目标分支位置。
- 各页业务数据、审计记录、下一页游标同事务写入。响应文件按 SHA-256 存储。重复成功页保留首次审计，跨页 GitHub 响应没有全局事务快照。正式重采建新 run。恢复需匹配仓库、配置、协议摘要、版本和窗口。目标归属去重修订前的旧运行不可混采，旧库迁移不能还原过去漏采的事件。

## 完整性与交接

| 字段 | 判断 |
|---|---|
| execution_success | 流程正常结算，允许 PARTIAL |
| scope_complete | 所选 Profile 必需范围全部通过 |
| population_complete | 指定观察窗口内列表完整枚举，不能替代 Git 历史分母 |
| evidence_complete | 指定原始证据流覆盖完整，不表示修复已证实 |

true 为已通过，false 为已知不满足，null 为未评估或未请求。等待限流时允许缺少汇总记录。成功或部分完成后使用 collection_manifest 导出本地 JSON 清单。--verify 重新读取原始响应并比较本地行摘要，清单包含本地 ID 和时间，仅适合校验同一数据库快照。清单不能替代原始响应备份，也不提供第三方签名。旧版 blob 占位记录缺原文时校验失败，应新建运行。research_ready 由后续研究服务按 RQ 保存。

## 验收索引

T01–30 覆盖采集、分页、续采、时间与职责边界。T31–46 覆盖三值、截断、410 与认证。T47–68 覆盖 Profile、Fork 和限流版本。T69–85 覆盖 GraphQL 与历史锚点。T86–90 需要独立真实环境场景，包括超大 Fork、已合并比较和删除来源。常规 live 三项不能替代五种场景。
