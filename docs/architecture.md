# 架构设计

采用 Django 模块化单体。一个管理命令承担本地任务编排，Web 只读数据库，分析函数不依赖 ORM。当前只安装运行和测试所需依赖。用 Git CLI 获取原始旧 blob 和差异，暂缓 GitPython、PyDriller，避免两套采集逻辑产生不同提交集合。后续若引入，先在同一批 SHA 上核对结果。

```mermaid
flowchart LR
  J[离线证据 JSON] --> M[analyze 管理命令]
  M --> T[core.traceability 关联分级]
  M --> G[core.git_reader Git 对象读取]
  G --> S[core.versioned_static AST 和 Radon]
  T --> M
  S --> M
  M --> D[(Django ORM / SQLite)]
  D --> W[analysis.views]
  W --> H[任务与证据页]
  W --> C[CSV]
```

- 当前将蓝图中的 repositories、tasks、reports、dashboard 合并到 analysis 应用，仅对真实存在的边界拆模块。新增 GitHub 适配器时输出规范化证据，分析器不得发 HTTP 请求。新增报告时把聚合逻辑从视图移入共享服务。
- 管理命令顺序执行，不在 HTTP 请求内克隆或分析。Git 读取设有单次 45 秒超时。只支持可信、完整、本地 SHA-1 仓库及 UTF-8 文件路径。建议用独立空目录保存数据。对不可信外部仓库，后续需隔离进程并限制内存和运行时间。
- 快照取第一父提交相对目标提交差异中的旧对象，重命名相似度阈值 50%。旧路径以 .py 结尾才作为 Python 分析对象。新增 Python 文件记 added，删除文件仍读旧值。非普通文件、超过 1,000,000 字节、解析失败分别记 not_regular、oversize、parse_error。
- 函数含异步函数，分支统计 If/Match，嵌套按循环、分支、Try/TryStar、With/AsyncWith 的 AST 嵌套深度计算。LOC 为物理行数，volume 为 Halstead 总体体积，MI 使用 Radon 多行注释选项。max_cc 为 Radon 返回块的最大复杂度，无块为空，不能将其解释为全文件复杂度之和。
