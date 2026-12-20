"""F09 演示模式守卫。

演示模式（settings.PYREPO_DEMO_MODE = True，见 config/demo_settings.py）只允许
浏览本地夹具快照与执行本地 EXPORT 任务：

- ``ensure_submittable(kind)``：在 ``jobs.submit`` / ``jobs.retry`` 中调用，
  服务端直接拒绝 ANALYZE（联网采集）与 HISTORY（需要真实 git 仓库）；
- ``DemoGuardAdapter``：演示模式 worker 使用，即使队列里出现非 EXPORT 任务，
  也不会执行任何联网或外部命令动作，而是以 DEMO_MODE_RESTRICTED 失败。

独立运行的真实配置（config.settings）不设置 PYREPO_DEMO_MODE，行为与 F08 完全一致。
"""
from __future__ import annotations

from django.conf import settings

from analysis.services.contracts import GatewayError

# 演示模式允许入队并执行的任务类型（仅本地导出）
DEMO_ALLOWED_KINDS = frozenset({"EXPORT"})


def is_demo_mode() -> bool:
    return bool(getattr(settings, "PYREPO_DEMO_MODE", False))


def ensure_submittable(kind: str) -> None:
    """演示模式下拒绝 ANALYZE / HISTORY 等非本地导出任务（其余校验照常进行）。"""
    if is_demo_mode() and kind not in DEMO_ALLOWED_KINDS:
        raise GatewayError(
            "DEMO_MODE_RESTRICTED",
            f"演示模式不支持 {kind} 任务：仅支持本地夹具浏览与数据导出（EXPORT）。"
            "真实联网采集请使用独立运行配置（config.settings）并具备 GITHUB_TOKEN。",
            field="kind")


class DemoGuardAdapter:
    """演示模式 worker 适配器：仅放行 EXPORT，其余类型直接失败，不触碰网络与外部仓库。"""

    def __init__(self, inner=None):
        self._inner = inner

    def run_stage(self, job, stage: str, ctx):
        from analysis.services.adapters import RealAdapter, StageFailure

        if job.kind not in DEMO_ALLOWED_KINDS:
            raise StageFailure(
                "DEMO_MODE_RESTRICTED",
                f"演示模式不执行 {job.kind} 任务（仅支持 EXPORT）")
        if self._inner is None:
            self._inner = RealAdapter()
        return self._inner.run_stage(job, stage, ctx)