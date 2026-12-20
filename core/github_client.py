"""统一 GitHub REST API 客户端。

无第三方依赖，基于标准库 urllib。支持：
- Token 环境变量认证（GITHUB_TOKEN / GH_TOKEN）
- REST 分页（Link header 的 rel="next"）
- 限流检测（429 / 403 主限额与二次限流区分、resources.core 配额解析）
- 瞬时网络故障与 5xx 指数退避重试（4xx 确定性失败立即抛出）
- 响应体 SHA-256 摘要
- 权限不足（403/404/410）与网络异常的统一异常类型

响应对象为 dataclass ApiResponse，含原始字节、摘要、headers、Link 分页信息。
"""
from __future__ import annotations

import hashlib
import http.client
import json
import os
import time
import urllib.error
import urllib.parse
import urllib.request
from dataclasses import dataclass, field
from typing import Optional

# 冻结的 REST API 版本（唯一配置来源，采集审计必须记录实际使用版本）。
# GraphQL 请求不发送 REST 版本头，版本语义独立处理。
REST_API_VERSION = "2026-03-10"

_UNSET = object()

# 瞬时服务端故障可安全重试；其余 4xx 为确定性失败，立即抛出。
_RETRYABLE_5XX = {500, 502, 503, 504}


class GitHubError(Exception):
    """GitHub API 错误基类，携带 HTTP 状态码与响应摘要。"""

    def __init__(self, message: str, status: Optional[int] = None,
                 body_hash: Optional[str] = None):
        super().__init__(message)
        self.status = status
        self.body_hash = body_hash


class RateLimited(GitHubError):
    """429 限流。携带响应 headers 与解析出的限流重置时间（Unix 秒）。"""

    def __init__(self, message: str, status: Optional[int] = None,
                 body_hash: Optional[str] = None, headers: Optional[dict] = None,
                 reset_at: Optional[float] = None):
        super().__init__(message, status, body_hash)
        self.headers = headers or {}
        self.reset_at = reset_at


class Forbidden(GitHubError):
    """403 权限不足。携带响应 headers 以便区分二次限流。"""

    def __init__(self, message: str, status: Optional[int] = None,
                 body_hash: Optional[str] = None, headers: Optional[dict] = None):
        super().__init__(message, status, body_hash)
        self.headers = headers or {}


class NotFound(GitHubError):
    """404 资源不存在。"""


class Gone(GitHubError):
    """410 资源已删除（时间线等历史端点可能返回，需独立记录证据缺口原因）。"""


@dataclass
class ApiResponse:
    status: int
    body: bytes
    headers: dict
    url: str
    # 本次成功响应实际消耗的请求次数（首次即成功为 1）
    attempts: int = 1
    # 重试明细：每次限流或瞬时故障一条
    # {attempt, status, wait_seconds, reset_at, body_hash, url}（网络故障 status=0）
    retries: list = field(default_factory=list)
    body_hash: str = field(init=False)

    def __post_init__(self):
        self.body_hash = hashlib.sha256(self.body).hexdigest()

    @property
    def rate_limited(self) -> bool:
        # 仅限流（429 或 403 二次限流）计入；瞬时网络故障重试不改变限流语义
        return any(r.get("status") in (403, 429) for r in self.retries)

    def json(self):
        return json.loads(self.body.decode("utf-8"))

    @property
    def next_url(self) -> Optional[str]:
        link = next((v for k, v in self.headers.items()
                     if k.lower() == "link"), "")
        for part in link.split(","):
            if 'rel="next"' in part:
                # 形如 <url>; rel="next"
                start = part.find("<")
                end = part.find(">")
                if start != -1 and end != -1:
                    return part[start + 1:end]
        return None


def _read_headers(msg) -> dict:
    """把 HTTPMessage 的 headers 转成普通 dict，键统一小写（HTTP 头大小写不敏感）。"""
    return {k.lower(): v for k, v in msg.items()}


class GitHubClient:
    """统一 GitHub API 客户端。"""

    def __init__(self, token: Optional[str] = None, base_url: str = "https://api.github.com",
                 timeout: float = 30.0, user_agent: str = "PyRepoInsight/3.0",
                 max_retries: int = 3, backoff_base: float = 1.0,
                 max_wait_seconds: float = 300.0):
        self.token = token if token is not None else (
            os.getenv("GITHUB_TOKEN") or os.getenv("GH_TOKEN") or "")
        self.base_url = base_url.rstrip("/")
        self.timeout = timeout
        self.user_agent = user_agent
        self.max_retries = max_retries
        self.backoff_base = backoff_base
        self.max_wait_seconds = max_wait_seconds
        self._sleep = time.sleep  # 便于测试注入

    def _parse_reset_epoch(self, headers: dict) -> Optional[float]:
        """解析限流重置的绝对时间（Unix 秒）。

        优先级：Retry-After（相对秒数，二次限流）→ X-RateLimit-Reset（绝对 Unix 秒）。
        """
        raw = headers.get("retry-after")
        if raw:
            try:
                return time.time() + float(raw)
            except (TypeError, ValueError):
                pass
        raw = headers.get("x-ratelimit-reset")
        if raw:
            try:
                reset = float(raw)
                if reset > 10**9:
                    return reset
            except (TypeError, ValueError):
                pass
        return None

    def _request(self, method: str, path: str, params: Optional[dict] = None,
                 json_body: Optional[dict] = None,
                 api_version: Optional[str] = REST_API_VERSION) -> ApiResponse:
        """发起单次请求，返回 ApiResponse；异常转 GitHubError 子类。

        api_version=None 时不发送 X-GitHub-Api-Version 头（GraphQL 独立版本语义）。
        """
        url = self.base_url + path
        if params:
            url += "?" + urllib.parse.urlencode(params)
        data = None
        if json_body is not None:
            data = json.dumps(json_body).encode("utf-8")
        req = urllib.request.Request(url, method=method, data=data)
        req.add_header("Accept", "application/vnd.github+json")
        req.add_header("User-Agent", self.user_agent)
        if api_version:
            req.add_header("X-GitHub-Api-Version", api_version)
        if json_body is not None:
            req.add_header("Content-Type", "application/json")
        if self.token:
            req.add_header("Authorization", f"Bearer {self.token}")
        try:
            with urllib.request.urlopen(req, timeout=self.timeout) as resp:
                body = resp.read()
                return ApiResponse(status=resp.status, body=body,
                                   headers=_read_headers(resp.headers), url=url)
        except urllib.error.HTTPError as exc:
            body = exc.read()
            h = hashlib.sha256(body).hexdigest()
            status = exc.code
            if status == 429:
                headers = _read_headers(exc.headers)
                raise RateLimited(f"rate limited on {url}", status=status,
                                  body_hash=h, headers=headers,
                                  reset_at=self._parse_reset_epoch(headers)) from exc
            if status == 403:
                headers = _read_headers(exc.headers)
                remaining = headers.get("x-ratelimit-remaining")
                retry_after = headers.get("retry-after")
                text = body.decode("utf-8", "replace").lower()
                secondary_hint = ("secondary rate limit" in text
                                  or "abuse detection" in text)
                # 分类优先级（403 可能是权限不足，也可能是限流）：
                # 1) 主限额耗尽（Remaining=0，X-RateLimit-Reset 单独存在不足以证明限流）
                # 2) 二次限流（Retry-After 或响应体明示）
                # 3) 其余为普通权限错误 Forbidden
                if remaining == "0":
                    raise RateLimited(f"primary rate limited on {url}", status=status,
                                      body_hash=h, headers=headers,
                                      reset_at=self._parse_reset_epoch(headers)) from exc
                if retry_after or secondary_hint:
                    raise RateLimited(f"secondary rate limited on {url}", status=status,
                                      body_hash=h, headers=headers,
                                      reset_at=self._parse_reset_epoch(headers)) from exc
                raise Forbidden(f"forbidden on {url}", status=status, body_hash=h,
                                headers=headers) from exc
            if status == 404:
                raise NotFound(f"not found on {url}", status=status, body_hash=h) from exc
            if status == 410:
                raise Gone(f"gone on {url}", status=status, body_hash=h) from exc
            raise GitHubError(f"HTTP {status} on {url}", status=status, body_hash=h) from exc
        except urllib.error.URLError as exc:
            raise GitHubError(f"network error on {url}: {exc.reason}") from exc
        except (OSError, http.client.HTTPException) as exc:
            # urlopen 只包装请求阶段的 OSError；读取阶段连接被远端断开会以
            # 裸异常抛出：RemoteDisconnected/ConnectionResetError（OSError）、
            # IncompleteRead/BadStatusLine（HTTPException，响应体截断）。
            # 统一转网络错误，交给重试层指数退避重试。
            raise GitHubError(f"network error on {url}: {exc}") from exc

    def rate_limit(self) -> dict:
        """GET /rate_limit 并解析 resources.core（limit/remaining/reset），不计入配额。"""
        resp = self._request_with_retry("GET", "/rate_limit")
        return (resp.json().get("resources") or {}).get("core", {})

    def _core_reset_fallback(self) -> Optional[float]:
        """主限额耗尽且响应头无 reset 时，向 /rate_limit 查询 core.reset 兜底。

        直接单次请求（不走重试），避免 429 场景下无限递归。
        """
        try:
            resp = self._request("GET", "/rate_limit")
            core = (resp.json().get("resources") or {}).get("core", {})
            reset = core.get("reset")
            return float(reset) if reset else None
        except Exception:
            return None

    def _request_with_retry(self, method: str, path: str, params: Optional[dict] = None,
                            json_body: Optional[dict] = None,
                            api_version=_UNSET) -> ApiResponse:
        """带重试的请求：429 退避 + 瞬时故障指数退避，确定性失败直接抛。

        - 429/403 限流：优先按响应头限流重置时间精确等待
          （Retry-After / X-RateLimit-Reset）；无头信息时向 /rate_limit 的
          resources.core.reset 兜底；仍无信息时按 backoff_base * 2^(n-1) 退避；
        - 瞬时网络故障（SSL EOF、连接重置、超时，无 HTTP 状态码）与 5xx
          服务端错误：按 backoff_base * 2^(n-1) 短退避后重试；
        - 其余 4xx（403 权限、404、410 等）为确定性失败，立即抛出；
        - 成功响应携带 attempts 与 retries 明细，供采集器写入审计。
        """
        retries: list = []
        last_exc: Optional[GitHubError] = None
        url = self.base_url + path
        for attempt in range(1, self.max_retries + 1):
            try:
                if api_version is _UNSET:
                    resp = self._request(method, path, params, json_body)
                else:
                    resp = self._request(method, path, params, json_body,
                                         api_version=api_version)
                resp.attempts = attempt
                resp.retries = retries
                return resp
            except RateLimited as exc:
                last_exc = exc
                if exc.reset_at is None:
                    fallback = self._core_reset_fallback()
                    if fallback is not None:
                        exc.reset_at = fallback
                wait = (max(0.0, exc.reset_at - time.time())
                        if exc.reset_at is not None
                        else self.backoff_base * (2 ** (attempt - 1)))
                retries.append({
                    "attempt": attempt, "status": exc.status or 429,
                    "wait_seconds": wait, "reset_at": exc.reset_at,
                    "body_hash": exc.body_hash or "", "url": url,
                })
                # 等待超过上限（如主限额耗尽、reset 在数十分钟后）不再重试，
                # 快速失败交由采集器置 WAITING_RATE_LIMIT 并保留断点。
                if attempt >= self.max_retries or wait > self.max_wait_seconds:
                    break
                self._sleep(wait)
            except GitHubError as exc:
                # RateLimited 之外：仅瞬时网络故障（无 HTTP 状态码）与 5xx
                # 可重试，其余确定性失败（403/404/410/其他 4xx）立即抛出。
                if exc.status is not None and exc.status not in _RETRYABLE_5XX:
                    raise
                last_exc = exc
                wait = min(self.backoff_base * (2 ** (attempt - 1)),
                           self.max_wait_seconds)
                retries.append({
                    "attempt": attempt, "status": exc.status or 0,
                    "wait_seconds": wait, "reset_at": None,
                    "body_hash": exc.body_hash or "", "url": url,
                })
                if attempt >= self.max_retries:
                    break
                self._sleep(wait)
        raise last_exc

    def get(self, path: str, params: Optional[dict] = None) -> ApiResponse:
        return self._request_with_retry("GET", path, params)

    def post(self, path: str, json_body: Optional[dict] = None,
             params: Optional[dict] = None, api_version=_UNSET) -> ApiResponse:
        return self._request_with_retry("POST", path, params, json_body,
                                        api_version=api_version)

    def graphql(self, query: str, variables: Optional[dict] = None) -> ApiResponse:
        """发送 GraphQL 查询到 /graphql 端点（不发送 REST 版本头），返回 ApiResponse。"""
        body = {"query": query}
        if variables:
            body["variables"] = variables
        return self.post("/graphql", json_body=body, api_version=None)

    def paginate(self, path: str, params: Optional[dict] = None, max_pages: int = 500,
                 start_cursor: str = ""):
        """分页生成器，逐个 yield ApiResponse，跟随 Link rel=next。

        start_cursor 为断点续采的完整 URL；提供时跳过此前页面，直接从该 URL 开始。
        """
        page = 1
        current_params = dict(params or {})
        current_url_path = path
        use_next_url = False
        if start_cursor:
            current_url_path = start_cursor
            use_next_url = True
        while page <= max_pages:
            if use_next_url:
                # next_url 是完整 URL，需拆出 path + query
                parsed = urllib.parse.urlparse(current_url_path)
                current_url_path = parsed.path
                current_params = dict(urllib.parse.parse_qsl(parsed.query))
            resp = self.get(current_url_path, current_params or None)
            yield resp
            nxt = resp.next_url
            if not nxt:
                return
            current_url_path = nxt
            use_next_url = True
            page += 1
