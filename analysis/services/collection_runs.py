"""F08 共享 CollectionRun 工厂与恢复校验（FIX-09）。

collect 命令与 RealAdapter 共用同一套身份/Profile/窗口/协议/配置摘要初始化与
恢复校验，避免两侧各写一套导致协议哈希、配置摘要漂移。

- :func:`create_collection_run`：统一完成 Repository 身份规整、Profile/窗口校验、
  api_version / protocol_hash / config_summary 初始化；
- :func:`validate_resume_run`：承担 collect 命令 `_resume_run` 的既有全部校验，
  抛 :class:`CollectionBindingError`；命令侧包成 CommandError，适配器侧包成
  StageFailure("COLLECT_BINDING_MISMATCH" / "COLLECT_FAILED")。

本模块不发起网络请求；不重写 F02 判定公式。
"""
from __future__ import annotations

from datetime import datetime
from typing import Optional

from analysis.models import CollectionRun, Repository
from core import collector
from core.github_client import REST_API_VERSION


class CollectionBindingError(Exception):
    """采集运行绑定/恢复校验失败：携带机器可读 code 与可读 message。"""

    def __init__(self, code: str, message: str):
        super().__init__(message)
        self.code = code
        self.message = message


def validate_profile(profile: str) -> str:
    profile = profile or "research"
    if profile not in collector._PROFILES:
        raise CollectionBindingError(
            "INVALID_PARAM",
            f"未定义的 Profile：{profile}（可选 {sorted(collector._PROFILES)}）")
    return profile


def _expected_config(slug: str, profile: str, window_start: Optional[datetime],
                     window_end: Optional[datetime]) -> str:
    return collector._config_summary(
        slug, profile, window_start, window_end, REST_API_VERSION)


def create_collection_run(repo_slug: str, *, profile: str,
                          window_start: Optional[datetime],
                          window_end: Optional[datetime]) -> CollectionRun:
    """新建 CollectionRun：身份规整 + Profile/窗口校验 + 协议/配置摘要初始化。"""
    from analysis.services import contracts as C

    slug = C.normalize_repo_slug(repo_slug)
    profile = validate_profile(profile)
    if window_start and window_end and window_start >= window_end:
        raise CollectionBindingError(
            "INVALID_PARAM", "反向时间窗口：window-start 必须早于 window-end")
    repository, _ = Repository.objects.get_or_create(slug=slug)
    return CollectionRun.objects.create(
        repository=repository, state="PENDING", profile=profile,
        window_start=window_start, window_end=window_end,
        api_version=REST_API_VERSION,
        protocol_hash=collector._protocol_hash(),
        config_summary=_expected_config(slug, profile, window_start, window_end))


def validate_resume_run(run: CollectionRun, *, slug: str, profile: str,
                        window_start: Optional[datetime],
                        window_end: Optional[datetime],
                        start_given: bool, end_given: bool) -> CollectionRun:
    """校验既有运行与本次任务身份一致；不一致抛 CollectionBindingError。

    校验顺序与原 collect 命令 `_resume_run` 一致：仓库 → Profile → 窗口 →
    API 版本 → 配置摘要 → 协议版本 → 可恢复状态。
    """
    profile = profile or "research"
    if run.repository.slug != slug:
        raise CollectionBindingError(
            "COLLECT_BINDING_MISMATCH",
            f"run {run.pk} 仓库身份不一致：{run.repository.slug} != {slug}")
    stored_profile = run.profile or "research"
    if profile != stored_profile:
        raise CollectionBindingError(
            "COLLECT_BINDING_MISMATCH",
            f"run {run.pk} Profile 不一致：{stored_profile} != {profile}")
    if start_given and run.window_start != window_start:
        raise CollectionBindingError(
            "COLLECT_BINDING_MISMATCH",
            f"run {run.pk} window_start 不一致：{run.window_start} != {window_start}")
    if end_given and run.window_end != window_end:
        raise CollectionBindingError(
            "COLLECT_BINDING_MISMATCH",
            f"run {run.pk} window_end 不一致：{run.window_end} != {window_end}")
    if not run.api_version:
        raise CollectionBindingError(
            "COLLECT_BINDING_MISMATCH",
            f"run {run.pk} 缺少 API 版本记录，无法校验一致性")
    if run.api_version != REST_API_VERSION:
        raise CollectionBindingError(
            "COLLECT_BINDING_MISMATCH",
            f"run {run.pk} API 版本不一致：{run.api_version} != {REST_API_VERSION}")
    if not run.config_summary:
        raise CollectionBindingError(
            "COLLECT_BINDING_MISMATCH",
            f"run {run.pk} 缺少配置摘要，无法校验一致性")
    expected = _expected_config(slug, stored_profile, run.window_start, run.window_end)
    if run.config_summary != expected:
        raise CollectionBindingError(
            "COLLECT_BINDING_MISMATCH",
            f"run {run.pk} 配置摘要不一致（仓库/Profile/窗口/API 版本任一不同）")
    if run.protocol_hash != collector._protocol_hash():
        raise CollectionBindingError(
            "COLLECT_BINDING_MISMATCH", "run {0} 研究协议版本不一致".format(run.pk))
    if run.state not in {"PENDING", "PAUSED", "WAITING_RATE_LIMIT", "PARTIAL"}:
        raise CollectionBindingError(
            "COLLECT_BINDING_MISMATCH",
            "仅允许恢复待执行、暂停、等待限流或部分完成的任务，重新采集请创建新运行")
    return run
