# PyRepoInsight

面向 Python 开源项目的仓库演化与缺陷修复分析平台 · 3.0 设计基线 / 离线验证版

**从这里开始**　[3.0 架构基线](docs/v3-baseline.md) · [3.0 功能技术约束](docs/v3-contracts.md)
 migrate
& $p -m pytest -q
if (!(Test-Path data/sample.json)) { & $p demo.py }
& $p manage.py analyze data/demo data/sample.json
& $p manage.py runserver 127.0.0.1:8000
```

打开 [本地面板](http://127.0.0.1:8000/)。解压版首次运行会生成示例。本机工作目录已生成示例和一次任务，重复分析会生成新任务。合成仓库只有三个提交，示
成功分析后用 `python manage.py dataset 1 data/run-1.zip` 导出研究包，将 1 换成实际任务编号。跨仓输入校验和比率计算在 core/research.py，尚未连接完整历史采集。下列旧版文档保留作参考。

从离线 PR 证据和本地完整 Git 仓库出发，定位候选提交的第一父版本，提取变更前的 Python 指标，查看两组候选提交并导出文件明细。当前用于验证方法和分工开发。没有接入 GitHub，也没有完成课程实验。

[方案评审](docs/review.md) · [功能约束与验收](docs/requirements.md) · [架构](docs/architecture.md) · [数据库](docs/database.md) · [接口与使用](docs/api.md) · [测试与报告](docs/test_plan.md)

## Windows 快速启动

需要 Git、Python 3.11+，本地验证版本为 3.13。进入本文件目录后在 PowerShell 执行。

```powershell
python -m venv .venv
$p = ".\.venv\Scripts\python.exe"
& $p -m pip install -r requirements.txt
& $p manage.py例中的 Issue 和 PR 均为虚构，禁止用于实证结论。仅在本机、可信输入下使用，不对外部署。

## 下一次迭代

先选一个仓库的少量已合并 PR，核对关闭事件、实际落地 SHA 与父版本，再扩展时间窗。优先实现 FR-02、FR-03、FR-04 的联网部分。按真实分工提交代码、测试和实验记录，勿提交 data、令牌、数据库或虚拟环境。
