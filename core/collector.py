"""F02.1 采集器：Repository / Issue / Pull Request 三类真实数据采集。

分层：
- 本模块负责「调 GitHub API → 写 Django 模型」，正确维护 CollectionRun 状态、
  CollectionPage 审计、Checkpoint 断点、CollectionStreamCoverage 流覆盖。
- 不涉及 F03（证据分级）/ F04（落地与静态指标）。

关键纪律（对齐 V1.2.1 冻结设计）：
- 未完成采集绝不标记完整；异常不写 SUCCESS。
- Issue 采集必须排除 GitHub Issues API 返回的 PR（is_pull_request）。
- 时间窗口过滤：Issue 按 created_at，PR 按 merged_at（未合并按 created_at）。
- 去重靠唯一约束 + get_or_create，重复采集不产生重复数据。
"""
from __future__ import annotations

import hashlib
import json
from datetime import datetime, timezone
from typing import Optional

from django.db import transaction
from django.db.models import Max
from django.utils import timezone as dj_timezone

from analysis.models import (
    CollectionRun,
    Repository,
    RepositorySnapshot,
    IssueSnapshot,
    PullRequestSnapshot,
    PullRequestCommit,
    PRCommitCollectionEvidence,
    CollectionPage,
    CollectionCoverage,
    Checkpoint,
    CollectionStreamCoverage,
    GitHubEvent,
)
from .github_client import (
    GitHubClient, GitHubError, RateLimited, Forbidden, NotFound, Gone,
    REST_API_VERSION,
)
from . import raw_payloads

# 六流枚举（与 CollectionStreamCoverage.STREAMS 对齐）
STREAM_ISSUES = "issues"
STREAM_PRS = "pull_requests"
STREAM_PR_COMMITS = "pr_commits"
STREAM_ISSUE_TIMELINE = "issue_timeline"
STREAM_PR_TIMELINE = "pr_timeline"
STREAM_COMPARE = "compare"

# 研究协议版本（B5-10 配置摘要与 run-id 恢复校验依据）
PROTOCOL_VERSION = "PyRepoInsight/F02.1/V1.2.1"


def _protocol_hash() -> str:
    return hashlib.sha256((PROTOCOL_VERSION + "/target-scoped-v1").encode()).hexdigest()


def _config_summary(slug: str, profile: str, window_start: Optional[datetime],
                    window_end: Optional[datetime], api_version: str) -> str:
    """采集配置摘要：仓库身份/Profile/UTC 窗口/API 版本/协议版本。"""
    start = window_start.isoformat() if window_start else ""
    end = window_end.isoformat() if window_end else ""
    canonical = "|".join(
        [slug, profile, start, end, api_version, PROTOCOL_VERSION])
    return hashlib.sha256(canonical.encode()).hexdigest()


def _utc(dt: datetime) -> datetime:
    """统一为 UTC aware datetime。"""
    if dt.tzinfo is None:
        return dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(timezone.utc)


def _parse_iso(s: str) -> Optional[datetime]:
    if not s:
        return None
    try:
        return _utc(datetime.fromisoformat(s.replace("Z", "+00:00")))
    except (ValueError, TypeError):
        return None


def _within_window(dt: Optional[datetime], run: CollectionRun) -> bool:
    """时间窗口过滤；窗口为空则不过滤。"""
    if dt is None:
        return False
    if run.window_start and dt < run.window_start:
        return False
    if run.window_end and dt >= run.window_end:
        return False
    return True


class Collector:
    """采集基类：提供 CollectionPage 审计写入与 Checkpoint 更新。"""

    def __init__(self, client: GitHubClient, run: CollectionRun):
        self.client = client
        self.run = run

    # ------------------------------------------------------------------
    # 断点与审计
    # ------------------------------------------------------------------

    def get_checkpoint_cursor(self, stream: str, target_key: str) -> str:
        cp = Checkpoint.objects.filter(
            run=self.run, stream=stream, target_key=target_key).first()
        return cp.cursor if cp else ""

    def get_page_start(self, stream: str, target_key: str) -> int:
        """续采时审计页码从已记录的最大页码 + 1 继续，避免与旧页撞唯一键。"""
        if not self.get_checkpoint_cursor(stream, target_key):
            return 1
        last = CollectionPage.objects.filter(
            run=self.run, stream=stream, target_key=target_key).aggregate(
            m=Max("page_index"))["m"] or 0
        return last + 1

    def paginate(self, path: str, params: Optional[dict] = None,
                 max_pages: int = 500, stream: str = "", target_key: str = ""):
        """分页入口：存在断点 cursor 时从该 URL 续采，否则从头开始。

        仅在 cursor 非空时传 start_cursor，兼容只接受固定签名的测试替身。
        """
        cursor = self.get_checkpoint_cursor(stream, target_key) if stream else ""
        if cursor:
            return self.client.paginate(path, params, max_pages=max_pages,
                                        start_cursor=cursor)
        return self.client.paginate(path, params, max_pages=max_pages)

    def upsert_checkpoint(self, stream: str, target_key: str, cursor: str = "",
                          rate_limit_reset_at=None):
        defaults = {"cursor": cursor}
        if rate_limit_reset_at is not None:
            defaults["rate_limit_reset_at"] = rate_limit_reset_at
        Checkpoint.objects.update_or_create(
            run=self.run, stream=stream, target_key=target_key,
            defaults=defaults)

    def handle_rate_limit(self, stream: str, target_key: str, exc: RateLimited):
        """记录限流重置时间并把 run 置为 WAITING_RATE_LIMIT（不覆盖终态）。

        只更新 rate_limit_reset_at，不动 cursor——断点续采点必须保留。
        """
        reset_at = None
        if exc.reset_at is not None:
            reset_at = datetime.fromtimestamp(exc.reset_at, tz=timezone.utc)
        Checkpoint.objects.update_or_create(
            run=self.run, stream=stream, target_key=target_key,
            defaults={"rate_limit_reset_at": reset_at})
        self.run.refresh_from_db()
        if self.run.state not in ("SUCCESS", "FAILED", "CANCELLED"):
            self.run.state = "WAITING_RATE_LIMIT"
            self.run.save(update_fields=["state"])

    @staticmethod
    def _retry_reset_at(resp) -> Optional[datetime]:
        for r in getattr(resp, "retries", []) or []:
            if r.get("reset_at") is not None:
                return datetime.fromtimestamp(r["reset_at"], tz=timezone.utc)
        return None

    def record_page(self, stream: str, target_key: str, page_index: int,
                    resp, attempt: Optional[int] = None, cursor: str = "") -> CollectionPage:
        # 幂等：同一 run/stream/target_key/page_index（逻辑页）只记录一次，
        # 成功页与重试审计行整体归属该逻辑页。重跑时网络重试次数可能变化
        # （attempt 不同），不得新增行，直接复用既有记录。
        if attempt is None:
            attempt = getattr(resp, "attempts", 1)
        existing = CollectionPage.objects.filter(
            run=self.run, stream=stream, target_key=target_key,
            page_index=page_index).first()
        if existing is not None:
            return existing
        # B5-09: 原始响应真正落盘（file: 可回放），摘要即文件名；失败抛异常不静默丢证据
        location = raw_payloads.save(resp.body, resp.body_hash)
        page, _ = CollectionPage.objects.get_or_create(
            run=self.run, stream=stream, target_key=target_key,
            attempt=attempt, page_index=page_index,
            defaults=dict(
                cursor=cursor,
                request_url=resp.url, next_url=resp.next_url or "",
                http_status=resp.status, response_headers=dict(resp.headers),
                raw_payload_location=location,
                raw_payload_hash=resp.body_hash,
                rate_limited=False, fetched_at=dj_timezone.now()))
        # 重试审计：每次限流（429 或 403 主/二次限流）独立成页（attempt 与成功页不同，互不冲突）；
        # 瞬时网络故障（status=0）与 5xx 是传输层重试，非限流审计，不落页。
        for r in getattr(resp, "retries", []) or []:
            if r.get("status") not in (403, 429):
                continue
            CollectionPage.objects.get_or_create(
                run=self.run, stream=stream, target_key=target_key,
                attempt=r.get("attempt", attempt), page_index=page_index,
                defaults=dict(
                    cursor="",
                    request_url=r.get("url", resp.url), next_url="",
                    http_status=r.get("status", 429),
                    response_headers={},
                    raw_payload_location=f"blob:{r.get('body_hash', '')}",
                    raw_payload_hash=r.get("body_hash", ""),
                    rate_limited=True, fetched_at=dj_timezone.now()))
        return page

    def set_stream(self, stream: str, status: str, expected: Optional[int] = None,
                   collected: Optional[int] = None, missing: Optional[int] = None,
                   error: str = ""):
        CollectionStreamCoverage.objects.update_or_create(
            run=self.run, stream=stream,
            defaults=dict(coverage_status=status, expected_count=expected,
                          collected_count=collected, missing_count=missing,
                          error_reason=error))


class RepositoryCollector(Collector):
    def collect(self, owner: str, name: str) -> RepositorySnapshot:
        resp = self.client.get(f"/repos/{owner}/{name}")
        self.record_page("repository", f"{owner}/{name}", 1, resp)
        data = resp.json()
        now = dj_timezone.now()
        if data.get("id") is not None:
            repo = self.run.repository
            if repo.github_id is not None and repo.github_id != data["id"]:
                raise ValueError("仓库数字 ID 与已有记录冲突")
            if repo.github_id is None:
                repo.github_id = data["id"]
                repo.save(update_fields=["github_id"])
        snap, _ = RepositorySnapshot.objects.get_or_create(
            run=self.run, repository=self.run.repository,
            defaults=dict(
                owner=data.get("owner", {}).get("login", owner),
                name=data.get("name", name),
                default_branch=data.get("default_branch", ""),
                is_fork=bool(data.get("fork")),
                parent_owner=(data.get("parent") or {}).get("owner", {}).get("login", ""),
                parent_name=(data.get("parent") or {}).get("name", ""),
                parent_github_id=(data.get("parent") or {}).get("id"),
                collected_at=now,
                source_updated_at=_parse_iso(data.get("updated_at")),
                payload_hash=resp.body_hash,
            ))
        return snap


class IssueCollector(Collector):
    MAX_PAGES = 500

    def collect(self, owner: str, name: str) -> int:
        """分页采集 Issue，排除 PR。返回采集的 Issue 数。

        支持断点续采：从 Checkpoint.cursor（上一页的 next_url）继续。
        分页触及上限（断页）时标 PARTIAL，绝不标 COMPLETE。
        """
        collected = 0
        target_key = f"{owner}/{name}#issues"
        page_index = self.get_page_start(STREAM_ISSUES, target_key) - 1
        truncated = False
        try:
            for resp in self.paginate(
                    f"/repos/{owner}/{name}/issues",
                    params={"state": "all", "per_page": 100},
                    max_pages=self.MAX_PAGES,
                    stream=STREAM_ISSUES, target_key=target_key):
                page_index += 1
                # B5-06: 本页业务数据 + CollectionPage + Checkpoint 单事务原子提交
                with transaction.atomic():
                    self.record_page(STREAM_ISSUES, target_key, page_index, resp)
                    for item in resp.json():
                        # 关键：排除 GitHub Issues API 返回的 PR
                        if "pull_request" in item:
                            continue
                        number = item["number"]
                        created = _parse_iso(item.get("created_at"))
                        if not _within_window(created, self.run):
                            continue
                        _, created_flag = IssueSnapshot.objects.get_or_create(
                            run=self.run, repository=self.run.repository, number=number,
                            defaults=dict(
                                is_pull_request=False,
                                node_id=item.get("node_id", ""),
                                title=item.get("title", ""),
                                body=item.get("body") or "",
                                created_at=created,
                                closed_at=_parse_iso(item.get("closed_at")),
                                labels=[l.get("name") for l in item.get("labels", [])],
                                collected_at=dj_timezone.now(),
                                source_updated_at=_parse_iso(item.get("updated_at")),
                                payload_hash=hashlib.sha256(
                                    str(item).encode()).hexdigest(),
                            ))
                        if created_flag:
                            collected += 1
                    if page_index >= self.MAX_PAGES and resp.next_url:
                        # 断页：保留续采点，流标 PARTIAL
                        truncated = True
                        self.upsert_checkpoint(STREAM_ISSUES, target_key,
                                               cursor=resp.next_url or "")
                        break
                    # 每页落盘续采点：cursor 为下一页 URL，最后一页为空串表示完成
                    self.upsert_checkpoint(
                        STREAM_ISSUES, target_key, cursor=resp.next_url or "",
                        rate_limit_reset_at=self._retry_reset_at(resp))
            stored = IssueSnapshot.objects.filter(run=self.run).count()
            if truncated:
                self.set_stream(STREAM_ISSUES, "PARTIAL", collected=stored,
                                error=f"分页截断：超过 {self.MAX_PAGES} 页")
            else:
                self.set_stream(STREAM_ISSUES, "COMPLETE", collected=stored)
        except RateLimited as exc:
            self.handle_rate_limit(STREAM_ISSUES, target_key, exc)
            self.set_stream(STREAM_ISSUES, "FAILED", collected=collected, error=str(exc))
            raise
        except GitHubError as exc:
            self.set_stream(STREAM_ISSUES, "FAILED", collected=collected, error=str(exc))
            raise
        return collected


class PullRequestCollector(Collector):
    MAX_PAGES = 500

    def collect(self, owner: str, name: str) -> int:
        """分页采集 PR 元数据、合并状态、BASE/HEAD。返回采集的 PR 数。

        支持断点续采：从 Checkpoint.cursor（上一页的 next_url）继续。
        分页触及上限（断页）时标 PARTIAL，绝不标 COMPLETE。
        """
        collected = 0
        target_key = f"{owner}/{name}#prs"
        page_index = self.get_page_start(STREAM_PRS, target_key) - 1
        truncated = False
        try:
            for resp in self.paginate(
                    f"/repos/{owner}/{name}/pulls",
                    params={"state": "all", "per_page": 100},
                    max_pages=self.MAX_PAGES,
                    stream=STREAM_PRS, target_key=target_key):
                page_index += 1
                # B5-06: 本页业务数据 + CollectionPage + Checkpoint 单事务原子提交
                with transaction.atomic():
                    self.record_page(STREAM_PRS, target_key, page_index, resp)
                    for item in resp.json():
                        number = item["number"]
                        merged = _parse_iso(item.get("merged_at"))
                        created = _parse_iso(item.get("created_at"))
                        anchor = merged or created
                        if not _within_window(anchor, self.run):
                            continue
                        base = item.get("base") or {}
                        head = item.get("head") or {}
                        base_repo = base.get("repo") or {}
                        head_repo = head.get("repo") or {}
                        # 历史 PR 的 fork 仓库可能已删除，head.repo 为 null
                        _, created_flag = PullRequestSnapshot.objects.get_or_create(
                            run=self.run, repository=self.run.repository, number=number,
                            defaults=dict(
                                state=item.get("state", ""),
                                node_id=item.get("node_id", ""),
                                title=item.get("title", ""),
                                body=item.get("body") or "",
                                labels=[l.get("name") for l in item.get("labels", [])],
                                created_at=created,
                                merged_at=merged,
                                observed_base_sha=base.get("sha", ""),
                                observed_head_sha=head.get("sha", ""),
                                base_ref=base.get("ref", ""),
                                head_ref=head.get("ref", ""),
                                is_fork=bool(head_repo.get("fork")),
                                base_repository_id=base_repo.get("id"),
                                head_repository_id=head_repo.get("id"),
                                fork_repo_owner=(head_repo.get("owner") or {}).get("login", ""),
                                fork_repo_name=head_repo.get("name", ""),
                                collected_at=dj_timezone.now(),
                                source_updated_at=_parse_iso(item.get("updated_at")),
                                payload_hash=hashlib.sha256(str(item).encode()).hexdigest(),
                            ))
                        if created_flag:
                            collected += 1
                    if page_index >= self.MAX_PAGES and resp.next_url:
                        truncated = True
                        self.upsert_checkpoint(STREAM_PRS, target_key,
                                               cursor=resp.next_url or "")
                        break
                    self.upsert_checkpoint(
                        STREAM_PRS, target_key, cursor=resp.next_url or "",
                        rate_limit_reset_at=self._retry_reset_at(resp))
            stored = PullRequestSnapshot.objects.filter(run=self.run).count()
            if truncated:
                self.set_stream(STREAM_PRS, "PARTIAL", collected=stored,
                                error=f"分页截断：超过 {self.MAX_PAGES} 页")
            else:
                self.set_stream(STREAM_PRS, "COMPLETE", collected=stored)
        except RateLimited as exc:
            self.handle_rate_limit(STREAM_PRS, target_key, exc)
            self.set_stream(STREAM_PRS, "FAILED", collected=collected, error=str(exc))
            raise
        except GitHubError as exc:
            self.set_stream(STREAM_PRS, "FAILED", collected=collected, error=str(exc))
            raise
        return collected


def _commit_set_hash(shas) -> str:
    """提交集合摘要：排序去重后 SHA-256。"""
    return hashlib.sha256(",".join(sorted(set(shas))).encode()).hexdigest()


class PRCommitCollector(Collector):
    """PR Commits API 采集：/pulls/{number}/commits → PullRequestCommit(PR_COMMITS_API) + 证据。"""

    MAX_PAGES = 500

    def collect(self, owner: str, name: str) -> dict:
        prs = list(self.run.pr_snapshots.order_by("number"))
        ok = failed = truncated = 0
        total_commits = 0
        for pr in prs:
            try:
                result = self.collect_one(owner, name, pr)
                total_commits += result["commits"]
                if result["truncated"]:
                    truncated += 1
                elif not result["verified"]:
                    failed += 1
                else:
                    ok += 1
            except RateLimited as exc:
                self.set_stream(STREAM_PR_COMMITS, "FAILED",
                                expected=len(prs), collected=ok,
                                missing=len(prs) - ok - truncated, error=str(exc))
                raise
            except GitHubError:
                failed += 1
        if prs:
            status = "COMPLETE" if (failed == 0 and truncated == 0) else "PARTIAL"
        else:
            status = "EMPTY"
        self.set_stream(STREAM_PR_COMMITS, status,
                        expected=len(prs), collected=ok,
                        missing=failed + truncated)
        return dict(targets=len(prs), ok=ok, failed=failed,
                    truncated=truncated, commits=total_commits)

    def collect_one(self, owner: str, name: str, pr) -> dict:
        target_key = f"{owner}/{name}#pr{pr.number}#commits"
        page_index = self.get_page_start(STREAM_PR_COMMITS, target_key) - 1
        page_truncated = False
        try:
            for resp in self.paginate(
                    f"/repos/{owner}/{name}/pulls/{pr.number}/commits",
                    params={"per_page": 100}, max_pages=self.MAX_PAGES,
                    stream=STREAM_PR_COMMITS, target_key=target_key):
                page_index += 1
                # B5-06: 本页业务数据 + CollectionPage + Checkpoint 单事务原子提交
                with transaction.atomic():
                    self.record_page(STREAM_PR_COMMITS, target_key, page_index, resp)
                    for item in resp.json():
                        sha = item.get("sha", "")
                        if not sha:
                            continue
                        PullRequestCommit.objects.get_or_create(
                            run=self.run, pr=pr, sha=sha, source="PR_COMMITS_API",
                            defaults=dict(
                                role="member", observed_at=dj_timezone.now(),
                                payload_hash=hashlib.sha256(
                                    str(item).encode()).hexdigest()))
                    if page_index >= self.MAX_PAGES and resp.next_url:
                        page_truncated = True
                        self.upsert_checkpoint(STREAM_PR_COMMITS, target_key,
                                               cursor=resp.next_url or "")
                        break
                    self.upsert_checkpoint(
                        STREAM_PR_COMMITS, target_key, cursor=resp.next_url or "",
                        rate_limit_reset_at=self._retry_reset_at(resp))
        except RateLimited as exc:
            self.handle_rate_limit(STREAM_PR_COMMITS, target_key, exc)
            raise

        # B5-06: 断点恢复后从持久化数据重建完整集合，结算不依赖本次内存
        db_shas = sorted(set(
            PullRequestCommit.objects.filter(
                pr=pr, source="PR_COMMITS_API").values_list("sha", flat=True)))
        declared = pr.declared_commit_count  # B5-02: GraphQL 声明提交数
        anchor_verified = None
        if pr.observed_head_sha and db_shas:
            # SHA 的字典序与提交顺序无关。
            anchor_verified = pr.observed_head_sha in db_shas

        # B5-02 冻结判定：声明数与实际数严格对比，禁止不完整数据标 COMPLETE。
        # PR Commits API 存在 250 条上限：声明 320 实际 250 → TRUNCATED。
        if page_truncated:
            coverage = "TRUNCATED"
            error = f"分页截断：超过 {self.MAX_PAGES} 页"
        elif declared is None:
            # 无法获得声明数量且无法验证完整性（含恰好 250 条的上限疑虑）
            coverage = "UNVERIFIED"
            error = "缺少 PR 声明提交数量（GraphQL totalCount），无法验证完整性"
        elif len(db_shas) == declared and anchor_verified is not True:
            coverage = "UNVERIFIED"
            error = "无法核对 PR HEAD"
        elif len(db_shas) == declared:
            coverage = "COMPLETE_DIRECT"
            error = ""
        elif len(db_shas) < declared:
            coverage = "TRUNCATED"
            error = f"声明 {declared} 条，实际仅 {len(db_shas)} 条"
        else:
            coverage = "UNVERIFIED"
            error = f"实际 {len(db_shas)} 条超过声明 {declared} 条，数据异常"

        PRCommitCollectionEvidence.objects.update_or_create(
            pr=pr, collection_method="PR_COMMITS_API",
            requested_base_sha="", requested_head_sha="",
            defaults=dict(
                run=self.run,
                request_status="SUCCESS",
                expected_commit_count=declared,
                direct_commit_count=len(db_shas),
                collected_unique_count=len(db_shas),
                page_count=page_index,
                commit_set_hash=_commit_set_hash(db_shas),
                coverage_status=coverage,
                anchor_verified=anchor_verified,
                membership_verified=coverage == "COMPLETE_DIRECT",
                error_reason=error,
                observed_at=dj_timezone.now(),
            ))
        if not page_truncated:
            self.upsert_checkpoint(STREAM_PR_COMMITS, target_key, cursor="")
        truncated = page_truncated or coverage == "TRUNCATED"
        return dict(commits=len(db_shas), truncated=truncated, verified=coverage == "COMPLETE_DIRECT")


class TimelineCollector(Collector):
    """Issue / PR 时间线采集基类：/issues/{number}/timeline → GitHubEvent。"""

    STREAM = ""
    MAX_PAGES = 100

    def _targets(self, run) -> list:
        raise NotImplementedError

    def _kind(self) -> str:
        raise NotImplementedError

    def collect(self, owner: str, name: str) -> dict:
        targets = list(self._targets(self.run).order_by("number"))
        ok = failed = 0
        total_events = 0
        gone_keys: list = []
        for target in targets:
            try:
                events, truncated = self.collect_one(owner, name, target.number)
                total_events += events
                if truncated:
                    failed += 1
                else:
                    ok += 1
            except RateLimited as exc:
                self.set_stream(self.STREAM, "FAILED",
                                expected=len(targets), collected=ok,
                                missing=len(targets) - ok, error=str(exc))
                raise
            except Gone:
                # B5-08: 410 独立识别，记录具体证据缺口原因；资源永久消失，清空续采点
                failed += 1
                gone_keys.append(f"{owner}/{name}#{self._kind()}{target.number}")
                self.upsert_checkpoint(
                    self.STREAM,
                    f"{owner}/{name}#{self._kind()}{target.number}#timeline",
                    cursor="")
            except GitHubError:
                failed += 1
        if targets:
            status = "COMPLETE" if failed == 0 else "PARTIAL"
        else:
            status = "EMPTY"
        error = ("; ".join(f"410 Gone: {k}" for k in gone_keys)
                 if gone_keys else "")
        self.set_stream(self.STREAM, status,
                        expected=len(targets), collected=ok, missing=failed,
                        error=error)
        return dict(targets=len(targets), ok=ok, failed=failed, events=total_events)

    @staticmethod
    def _dedup_key(item: dict) -> str:
        """无稳定 id 事件的确定性去重键（target 由写入方提供时参与调用方哈希）。"""
        return hashlib.sha256(json.dumps(item, sort_keys=True, separators=(",", ":")).encode()).hexdigest()[:56]

    def collect_one(self, owner: str, name: str, number: int):
        target_key = f"{owner}/{name}#{self._kind()}{number}#timeline"
        collected = 0
        page_index = self.get_page_start(self.STREAM, target_key) - 1
        truncated = False
        try:
            for resp in self.paginate(
                    f"/repos/{owner}/{name}/issues/{number}/timeline",
                    params={"per_page": 100}, max_pages=self.MAX_PAGES,
                    stream=self.STREAM, target_key=target_key):
                page_index += 1
                # B5-06: 本页业务数据 + CollectionPage + Checkpoint 单事务原子提交
                with transaction.atomic():
                    self.record_page(self.STREAM, target_key, page_index, resp)
                    for item in resp.json():
                        raw_id = item.get("id")
                        if raw_id is None:
                            # B5-08: 无稳定 id 用确定性去重键并记录缺失情况
                            source_id = f"gen:{self._dedup_key(item)}"
                            generated = True
                        else:
                            source_id = str(raw_id)
                            generated = False
                        # B5-08 时间语义：created_at → submitted_at → UNKNOWN。
                        # 未知时间允许 NULL，绝不把采集时间当历史事件时间；
                        # collected_at 始终保存真实采集时间，timestamp_source 标明来源。
                        if item.get("created_at"):
                            raw_ts, ts_source = item["created_at"], "CREATED_AT"
                        elif item.get("submitted_at"):
                            raw_ts, ts_source = item["submitted_at"], "SUBMITTED_AT"
                        else:
                            raw_ts, ts_source = None, "UNKNOWN"
                        _, created_flag = GitHubEvent.objects.get_or_create(
                            run=self.run, source_id=source_id, target_kind=self._kind(), target_number=number,
                            defaults=dict(
                                type=item.get("event", ""),
                                payload=item,
                                target_kind=self._kind(),
                                target_number=number,
                                created_at=_parse_iso(raw_ts),
                                collected_at=dj_timezone.now(),
                                timestamp_source=ts_source,
                                source_id_generated=generated,
                                payload_hash=hashlib.sha256(str(item).encode()).hexdigest(),
                            ))
                        if created_flag:
                            collected += 1
                    if page_index >= self.MAX_PAGES and resp.next_url:
                        truncated = True
                        self.upsert_checkpoint(self.STREAM, target_key,
                                               cursor=resp.next_url or "")
                        break
                    self.upsert_checkpoint(
                        self.STREAM, target_key, cursor=resp.next_url or "",
                        rate_limit_reset_at=self._retry_reset_at(resp))
        except RateLimited as exc:
            self.handle_rate_limit(self.STREAM, target_key, exc)
            raise
        return collected, truncated


class IssueTimelineCollector(TimelineCollector):
    STREAM = STREAM_ISSUE_TIMELINE

    def _targets(self, run):
        return run.issue_snapshots

    def _kind(self) -> str:
        return "issue"


class PRTimelineCollector(TimelineCollector):
    STREAM = STREAM_PR_TIMELINE

    def _targets(self, run):
        return run.pr_snapshots

    def _kind(self) -> str:
        return "pr"


class CompareCollector(Collector):
    """Compare API 采集与提交集合验证：/compare/{base}...{head}。"""

    MAX_PAGES = 500

    def collect(self, owner: str, name: str) -> dict:
        prs = list(self.run.pr_snapshots.order_by("number"))
        ok = failed = 0
        for pr in prs:
            try:
                if not pr.observed_base_sha or not pr.observed_head_sha:
                    self._write_evidence(pr, dict(request_status="FAILED",
                        coverage_status="UNVERIFIED", error_reason="缺少 BASE 或 HEAD"))
                    failed += 1
                elif self.collect_one(owner, name, pr):
                    ok += 1
                else:
                    failed += 1
            except RateLimited as exc:
                self.set_stream(STREAM_COMPARE, "FAILED",
                                expected=len(prs), collected=ok,
                                missing=len(prs) - ok, error=str(exc))
                raise
        if prs:
            status = "COMPLETE" if failed == 0 else "PARTIAL"
        else:
            status = "NOT_APPLICABLE"
        self.set_stream(STREAM_COMPARE, status,
                        expected=len(prs), collected=ok, missing=failed)
        return dict(targets=len(prs), ok=ok, failed=failed)

    @staticmethod
    def _relation(merge_base: str, base: str, head: str) -> str:
        if not merge_base:
            return "UNKNOWN"
        if merge_base == base and merge_base == head:
            return "IDENTICAL"
        if merge_base == base:
            return "BASE_ANCESTOR_OF_HEAD"
        if merge_base == head:
            return "HEAD_ANCESTOR_OF_BASE"
        return "DIVERGED"

    def _write_evidence(self, pr, defaults: dict):
        base, head = pr.observed_base_sha, pr.observed_head_sha
        PRCommitCollectionEvidence.objects.update_or_create(
            pr=pr, collection_method="COMPARE_API",
            requested_base_sha=base, requested_head_sha=head,
            defaults=dict(run=self.run, observed_at=dj_timezone.now(), **defaults))

    def collect_one(self, owner: str, name: str, pr) -> bool:
        """返回该 PR 的提交集合是否被完整核实。

        B5-03/B5-04 冻结晋升门槛（全部满足才允许 COMPLETE_*）：
        - PR 声明数量（GraphQL totalCount）已知；
        - Compare 完整分页且集合数量与声明数、API 自报 total_commits 一致；
        - HEAD/BASE 锚点有效；
        - 历史比较范围有效（HEAD_ANCESTOR_OF_BASE / IDENTICAL / UNKNOWN 视为无效，
          此时不得晋升，直接接口已验证的完整成员记录保留）；
        - 完整成员集合验证，直采子集无法独立证明额外成员。
        缺少任一验证依据保持 UNVERIFIED。
        """
        target_key = f"{owner}/{name}#pr{pr.number}#compare"
        base, head = pr.observed_base_sha, pr.observed_head_sha
        page_index = self.get_page_start(STREAM_COMPARE, target_key) - 1
        page_truncated = False
        top: dict = {}
        try:
            for resp in self.paginate(
                    f"/repos/{owner}/{name}/compare/{base}...{head}",
                    params={"per_page": 100}, max_pages=self.MAX_PAGES,
                    stream=STREAM_COMPARE, target_key=target_key):
                page_index += 1
                # B5-06: 本页业务数据 + CollectionPage + Checkpoint 单事务原子提交
                with transaction.atomic():
                    self.record_page(STREAM_COMPARE, target_key, page_index, resp)
                    data = resp.json()
                    if not top:
                        top = data
                    for commit in data.get("commits", []):
                        sha = commit.get("sha", "")
                        if not sha:
                            continue
                        PullRequestCommit.objects.get_or_create(
                            run=self.run, pr=pr, sha=sha, source="COMPARE_API",
                            defaults=dict(
                                role="member", observed_at=dj_timezone.now(),
                                payload_hash=hashlib.sha256(
                                    str(commit).encode()).hexdigest()))
                    if page_index >= self.MAX_PAGES and resp.next_url:
                        page_truncated = True
                        self.upsert_checkpoint(STREAM_COMPARE, target_key,
                                               cursor=resp.next_url or "")
                        break
                    self.upsert_checkpoint(
                        STREAM_COMPARE, target_key, cursor=resp.next_url or "",
                        rate_limit_reset_at=self._retry_reset_at(resp))
        except RateLimited as exc:
            self.handle_rate_limit(STREAM_COMPARE, target_key, exc)
            raise
        except GitHubError as exc:
            self._write_evidence(pr, dict(
                request_status="FAILED",
                coverage_status="UNAVAILABLE" if isinstance(exc, NotFound) else "FAILED",
                error_reason=str(exc)))
            self.upsert_checkpoint(STREAM_COMPARE, target_key, cursor="")
            return False

        total = top.get("total_commits")
        api_status = (top.get("status") or "").upper() or "NOT_AVAILABLE"
        base_commit = top.get("base_commit") or {}
        merge_base = top.get("merge_base_commit") or {}

        direct_shas = set(
            PullRequestCommit.objects.filter(
                pr=pr, source="PR_COMMITS_API").values_list("sha", flat=True))
        # B5-06: 断点恢复后从持久化数据重建完整集合，结算不依赖本次内存
        compare_set = set(
            PullRequestCommit.objects.filter(
                pr=pr, source="COMPARE_API").values_list("sha", flat=True))
        missing = sorted(direct_shas - compare_set)
        recovered = sorted(compare_set - direct_shas)

        # HEAD 锚点：请求的 head 必须出现在返回集合
        anchor_verified = None
        if head:
            anchor_verified = head in compare_set
        # BASE 锚点：Compare 响应的 base_commit 必须等于请求的 base
        base_anchor_verified = None
        if base:
            base_anchor_verified = bool(
                base_commit.get("sha")) and base_commit.get("sha") == base
        # B5-04 历史比较范围有效性
        relation = self._relation(merge_base.get("sha", ""), base, head)
        historical_anchor_verified = relation in (
            "BASE_ANCESTOR_OF_HEAD", "DIVERGED")

        declared = pr.declared_commit_count
        failures: list = []
        if page_truncated:
            failures.append(f"分页截断：超过 {self.MAX_PAGES} 页")
        if declared is None:
            failures.append("缺少 PR 声明提交数量（GraphQL totalCount）")
        if type(total) is not int:
            failures.append("缺少有效的 Compare total_commits")
        elif len(compare_set) != total:
            failures.append(f"集合 {len(compare_set)} 与 API 自报 {total} 不一致")
        if declared is not None and len(compare_set) != declared:
            failures.append(f"集合 {len(compare_set)} 与声明 {declared} 不一致")
        if anchor_verified is not True:
            failures.append("HEAD 锚点无效（head 不在返回集合）")
        if base_anchor_verified is not True:
            failures.append("BASE 锚点无效（base_commit 与请求 base 不符）")
        if not historical_anchor_verified:
            failures.append(
                f"历史比较范围无效（{relation}：BASE 已包含 HEAD 或无法判定）")

        if page_truncated:
            coverage = "TRUNCATED"
        elif failures:
            coverage = "UNVERIFIED"
        elif not missing and not recovered:
            coverage = "COMPLETE_DIRECT"
        else:
            failures.append("直采与 Compare 集合不同，缺少完整的独立成员证明")
            coverage = "UNVERIFIED"

        membership_verified = coverage == "COMPLETE_DIRECT"
        if recovered:
            # 祖先关系本身不足以证明补采范围就是历史 PR 范围。
            historical_anchor_verified = False
        self._write_evidence(pr, dict(
            request_status="SUCCESS",
            response_base_commit_sha=base_commit.get("sha", ""),
            merge_base_commit_sha=merge_base.get("sha", ""),
            base_head_relation=relation,
            comparison_status=api_status,
            ahead_by=top.get("ahead_by"),
            behind_by=top.get("behind_by"),
            total_commits=total,
            # B5-03: expected 用 PR 声明数量，不用 Compare 自报 total
            expected_commit_count=declared,
            direct_commit_count=len(direct_shas),
            collected_unique_count=len(compare_set),
            recovered_unique_count=len(recovered),
            missing_count=len(missing),
            page_count=page_index,
            commit_set_hash=_commit_set_hash(sorted(compare_set)),
            coverage_status=coverage,
            anchor_verified=anchor_verified,
            membership_verified=membership_verified,
            historical_anchor_verified=historical_anchor_verified,
            error_reason="; ".join(failures)))
        if not page_truncated:
            self.upsert_checkpoint(STREAM_COMPARE, target_key, cursor="")
        return coverage in ("COMPLETE_DIRECT", "COMPLETE_RECOVERED")


MERGE_COMMIT_QUERY = """
query($owner: String!, $name: String!, $number: Int!) {
  repository(owner: $owner, name: $name) {
    pullRequest(number: $number) {
      id number headRefOid
      mergeCommit { oid }
      commits { totalCount }
    }
  }
}
"""


class MergeCommitShaCollector(Collector):
    """GraphQL 补充采集：mergeCommit.oid + commits.totalCount（PR 声明提交数）。

    - mergeCommit.oid → PullRequestSnapshot.merge_sha_*（可选补采，失败不判整体失败）；
    - commits.totalCount → PullRequestSnapshot.declared_commit_count
      （B5-02 完整性判定的声明数量，REST PR 详情无此字段，只能走 GraphQL）。
    """

    STREAM = STREAM_PRS  # 审计页归入 pull_requests 流（模型 STREAMS 无独立流）

    def collect(self, owner: str, name: str) -> dict:
        prs = list(self.run.pr_snapshots.order_by("number"))
        targets = [pr for pr in prs
                   if pr.declared_commit_count is None
                   or (pr.merged_at and not pr.observed_merge_sha)]
        available = declared = 0
        for pr in targets:
            try:
                result = self.collect_one(owner, name, pr)
                if result["merge_sha"]:
                    available += 1
                if result["declared"]:
                    declared += 1
            except RateLimited:
                raise
        return dict(targets=len(targets), available=available, declared=declared)

    def collect_one(self, owner: str, name: str, pr) -> dict:
        target_key = f"{owner}/{name}#pr{pr.number}#merge_sha"
        needs_sha = bool(pr.merged_at and not pr.observed_merge_sha)
        needs_declared = pr.declared_commit_count is None
        try:
            resp = self.client.graphql(
                MERGE_COMMIT_QUERY,
                variables={"owner": owner, "name": name, "number": pr.number})
        except RateLimited as exc:
            self.handle_rate_limit(self.STREAM, target_key, exc)
            raise
        except Forbidden:
            if needs_sha:
                self._update_merge_sha(pr, "ACCESS_DENIED")
            return dict(merge_sha=False, declared=False)
        except GitHubError:
            if needs_sha:
                self._update_merge_sha(pr, "FAILED")
            return dict(merge_sha=False, declared=False)
        self.record_page(self.STREAM, target_key, 1, resp)
        data = resp.json()

        if data.get("errors"):
            if needs_sha:
                self._update_merge_sha(pr, "FAILED", resp.body_hash)
            return dict(merge_sha=False, declared=False)
        node = ((data.get("data") or {}).get("repository") or {}).get("pullRequest")

        if node and ((pr.node_id and node.get("id") != pr.node_id)
                     or node.get("number", pr.number) != pr.number
                     or node.get("headRefOid", pr.observed_head_sha) != pr.observed_head_sha):
            self._update_merge_sha(pr, "CONFLICT", resp.body_hash)
            return dict(merge_sha=False, declared=False)
        declared_ok = False
        if needs_declared:
            total_count = (node or {}).get("commits", {}).get("totalCount") \
                if node else None
            if type(total_count) is int and total_count >= 0:
                pr.declared_commit_count = int(total_count)
                pr.save(update_fields=["declared_commit_count"])
                declared_ok = True

        if not needs_sha:
            return dict(merge_sha=True, declared=declared_ok)
        if node is None:
            self._update_merge_sha(pr, "UNAVAILABLE", resp.body_hash)
            return dict(merge_sha=False, declared=declared_ok)
        oid = (node.get("mergeCommit") or {}).get("oid", "")
        if not oid:
            self._update_merge_sha(pr, "UNAVAILABLE", resp.body_hash)
            return dict(merge_sha=False, declared=declared_ok)
        self._update_merge_sha(pr, "AVAILABLE", resp.body_hash, oid)
        return dict(merge_sha=True, declared=declared_ok)

    @staticmethod
    def _update_merge_sha(pr, status: str, payload_hash: str = "", oid: str = "") -> bool:
        fields = {
            "merge_sha_status": status,
            "merge_sha_observed_at": dj_timezone.now(),
        }
        if payload_hash:
            fields["merge_sha_payload_hash"] = payload_hash
        if oid:
            fields["observed_merge_sha"] = oid
            fields["merge_sha_source"] = PullRequestSnapshot.MERGE_SHA_SOURCE
        for key, value in fields.items():
            setattr(pr, key, value)
        pr.save(update_fields=list(fields))
        return status == "AVAILABLE"


# B5-05: Profile 与完整性字段语义（对齐审查报告冻结口径）
_POPULATION_STREAMS = ["issues", "pull_requests"]
_EVIDENCE_STREAMS = ["pr_commits", "compare", "issue_timeline", "pr_timeline"]
_PROFILES = {"sample", "basic", "research"}
# 已执行且无缺口/无目标的状态：不得仅因没有 FAILED 记录而判为完整
_STREAM_OK = {"COMPLETE", "EMPTY", "NOT_APPLICABLE"}


def _streams_ok(run: CollectionRun, streams: list) -> bool:
    """必需流的每一流都必须已执行（有 coverage 行）且状态为 COMPLETE/EMPTY/NOT_APPLICABLE。"""
    rows = {c.stream: c.coverage_status
            for c in CollectionStreamCoverage.objects.filter(
                run=run, stream__in=streams)}
    for stream in streams:
        if stream not in rows or rows[stream] not in _STREAM_OK:
            return False
    return True


def _population_complete(run: CollectionRun, profile: str) -> Optional[bool]:
    if profile == "sample":
        # sample 只取指定样本，population 不是目标
        return False
    return _streams_ok(run, _POPULATION_STREAMS)


def _evidence_complete(run: CollectionRun, profile: str) -> Optional[bool]:
    if profile in ("sample", "basic"):
        # 未要求证据
        return None
    return _streams_ok(run, _EVIDENCE_STREAMS)


def _finalize_run(run: CollectionRun) -> bool:
    """按 Profile 语义与各流覆盖率写 run 终态。

    - sample：population_complete=false（样本非全量），不要求证据；
    - basic：不要求证据（evidence_complete=null）；
    - research：population 与 evidence 全部必需流已执行且无缺口才算完整；
    - GraphQL merge SHA 是可选补采，失败不自动判定整体失败；
    - 未完成采集绝不标 SUCCESS。
    """
    profile = run.profile or "research"
    population = _population_complete(run, profile)
    evidence = _evidence_complete(run, profile)
    scope = _streams_ok(run, _POPULATION_STREAMS)
    if profile == "research":
        scope = scope and evidence is True

    CollectionCoverage.objects.update_or_create(
        run=run,
        defaults=dict(
            execution_success=True,
            scope_complete=scope,
            population_complete=population,
            evidence_complete=evidence))
    run.state = "SUCCESS" if scope else "PARTIAL"
    run.error = ""
    run.finished_at = dj_timezone.now()
    run.save(update_fields=["state", "error", "finished_at"])
    return bool(scope)


def _write_failed_coverage(run: CollectionRun) -> None:
    """FAILED 终态：负向 coverage；已验证的分项（流级）保留，汇总级按 profile 计算。"""
    profile = run.profile or "research"
    CollectionCoverage.objects.update_or_create(
        run=run,
        defaults=dict(
            execution_success=False,
            scope_complete=False,
            population_complete=_population_complete(run, profile),
            evidence_complete=_evidence_complete(run, profile)))


def collect_repository(run: CollectionRun, owner: str, name: str,
                       token: Optional[str] = None,
                       client: Optional[GitHubClient] = None) -> dict:
    """统一采集入口：Repository → Issues → PRs → GraphQL merge SHA / 声明提交数
    → Issue Timeline → PR Timeline → PR Commits → Compare。

    GraphQL 声明提交数（B5-02）必须先行：PR Commits / Compare 的完整性结算
    依赖 declared_commit_count，顺序颠倒会导致证据永远 UNVERIFIED。
    各阶段独立落库（不包外层事务），分页进度与 Checkpoint 即时持久化，
    中断后可用同一 run 重入续采。返回 dict 摘要；异常写终态后向上抛。

    ``client`` 为可选注入的 HTTP 边界客户端（离线测试桩化）；缺省按 token 构造
    真实 :class:`GitHubClient`，既有调用行为不变。
    """
    client = client or GitHubClient(token=token)
    run.state = "RUNNING"
    run.started_at = run.started_at or dj_timezone.now()
    run.finished_at = None
    run.error = ""
    # B5-01: 实际使用的 REST API 版本写入审计记录
    run.api_version = REST_API_VERSION
    run.save(update_fields=["state", "started_at", "api_version", "finished_at", "error"])
    try:
        RepositoryCollector(client, run).collect(owner, name)
        issues = IssueCollector(client, run).collect(owner, name)
        prs = PullRequestCollector(client, run).collect(owner, name)
        if run.profile in ("basic", "sample"):
            _finalize_run(run)
            return dict(repository=1, issues=issues, prs=prs, issue_timeline=None,
                        pr_timeline=None, pr_commits=None, compare=None, merge_sha=None)
        merge_sha = MergeCommitShaCollector(client, run).collect(owner, name)
        issue_timeline = IssueTimelineCollector(client, run).collect(owner, name)
        pr_timeline = PRTimelineCollector(client, run).collect(owner, name)
        pr_commits = PRCommitCollector(client, run).collect(owner, name)
        compare = CompareCollector(client, run).collect(owner, name)
        _finalize_run(run)
        return dict(
            repository=1, issues=issues, prs=prs,
            issue_timeline=issue_timeline, pr_timeline=pr_timeline,
            pr_commits=pr_commits, compare=compare, merge_sha=merge_sha)
    except RateLimited as exc:
        # B5-05: WAITING_RATE_LIMIT 非终止状态——未结束指标保持 null，
        # 已写入的流级 coverage 保留，续采后由 _finalize_run 统一结算。
        run.state = "WAITING_RATE_LIMIT"
        run.error = str(exc)
        run.finished_at = None
        run.save(update_fields=["state", "error", "finished_at"])
        raise
    except GitHubError as exc:
        run.state = "FAILED"
        run.error = str(exc)
        run.finished_at = dj_timezone.now()
        run.save(update_fields=["state", "error", "finished_at"])
        _write_failed_coverage(run)
        raise
    except Exception as exc:
        # 数据形态异常等非预期错误：同样写终态，避免 run 悬挂在 RUNNING
        run.state = "FAILED"
        run.error = f"{type(exc).__name__}: {exc}"
        run.finished_at = dj_timezone.now()
        run.save(update_fields=["state", "error", "finished_at"])
        _write_failed_coverage(run)
        raise
