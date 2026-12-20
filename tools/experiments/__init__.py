"""F11 · B 线实验工具包（默认关闭，仅本地 CLI 使用）。

本包不被主程序 / Web 导入：
- 不接收 Web 上传代码；
- 不自动运行采集仓库，只作用于 ``examples/`` 下的自有教学样例；
- 实验依赖（hypothesis / coverage）单独声明在仓库根目录
  ``requirements-lab.txt``，不写入 ``requirements.txt``。
"""
