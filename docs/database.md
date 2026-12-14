# 数据库与事务

SQLite 文件 qwerty.sqlite3，由 analysis/migrations/0001_initial.py 创建。模型字段以 analysis/models.py 为准。

| 模型 | 主关系和约束 | 审计信息 |
|---|---|---|
| Repository | 小写 slug 唯一 | 由输入声明，未自动校验 remote |
| AnalysisRun | 实际表 qwerty，外键 repository，保护已引用仓库 | created、source_hash、version、state、error |
| FixCommit | run + sha 唯一，包含 Feature 对照和未分类候选 | parent、merge、month、kind |
| IssueFixLink | 当前与候选提交一对一 | issue、pr、grade、原始 evidence、matched |
| FileSnapshotMetric | commit + path 唯一 | old_path、change、status、metrics |

输入格式预检失败不创建任务。PENDING → RUNNING → SUCCESS 或 FAILED，抢占运行位失败由 PENDING 直接转 FAILED。数据库条件唯一索引限制并发。每个提交的证据和文件写入同一个事务，失败任务可能保留此前已写入的样本，仅供排查，页面不汇总、CSV 不导出。强制终止可能遗留 RUNNING，确认进程退出后再通过 Django shell 按主键将该任务改为 FAILED。

正式采集前应迁移为 Repository 下按编号唯一的 Issue、PullRequest 和按 SHA 唯一的 Commit。按 run 保存标签与事件快照，另设 Issue–PR、PR–Commit 证据边，按来源事件 ID 去重，避免一对一限制丢失真实关联。FileChange 保存旧新路径、增删行、对象 ID。指标缓存键包含仓库、blob、算法和工具版本。历史运行保持原结果，不能用刷新后的标签覆盖。
