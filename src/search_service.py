# -*- coding: utf-8 -*-
"""
===================================
A股自选股智能分析系统 - 搜索服务模块
===================================

职责：
1. 提供统一的新闻搜索接口
2. 支持套餐搜索（MiniMax、智谱）和显式授权的火山 Web 搜索
3. 多 Key 负载均衡和故障转移
4. 搜索结果缓存和格式化
"""

import logging
import asyncio
import json
import re
import threading
import time
from abc import ABC, abstractmethod
import unicodedata
from dataclasses import dataclass, field, replace
from datetime import date, datetime, timedelta, timezone
from email.utils import parsedate_to_datetime
from typing import Callable, Annotated, List, Dict, Any, Literal, Optional, Tuple, cast
from itertools import cycle
from urllib.parse import unquote, urlparse
import requests
from pydantic import BaseModel, ConfigDict, Field, TypeAdapter
from newspaper import Article, Config
from tenacity import (
    retry,
    stop_after_attempt,
    wait_exponential,
    retry_if_exception_type,
    before_sleep_log,
)

from data_provider.us_index_mapping import is_us_index_code
from src.core.research_run import current_research, ResearchStopped
from src.config import (
    NEWS_STRATEGY_WINDOWS,
    normalize_news_strategy_profile,
    resolve_news_window_days,
)
from src.services.run_diagnostics import (
    record_provider_run,
    record_provider_run_started,
)

logger = logging.getLogger(__name__)

# Transient network errors (retryable)
_SEARCH_TRANSIENT_EXCEPTIONS = (
    requests.exceptions.SSLError,
    requests.exceptions.ConnectionError,
    requests.exceptions.Timeout,
    requests.exceptions.ChunkedEncodingError,
)


@retry(
    stop=stop_after_attempt(3),
    wait=wait_exponential(multiplier=1, min=1, max=10),
    retry=retry_if_exception_type(_SEARCH_TRANSIENT_EXCEPTIONS),
    before_sleep=before_sleep_log(logger, logging.WARNING),
)
def _post_with_retry(
    url: str, *, headers: Dict[str, str], json: Dict[str, Any], timeout: int
) -> requests.Response:
    """POST with retry on transient SSL/network errors."""
    return requests.post(url, headers=headers, json=json, timeout=timeout)


def fetch_url_content(url: str, timeout: int = 5) -> str:
    """
    获取 URL 网页正文内容 (使用 newspaper3k)
    """
    try:
        # 配置 newspaper3k
        config = Config()
        config.browser_user_agent = "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/91.0.4472.124 Safari/537.36"
        config.request_timeout = timeout
        config.fetch_images = False  # 不下载图片
        config.memoize_articles = False  # 不缓存

        article = Article(url, config=config, language="zh")  # 默认中文，但也支持其他
        article.download()
        article.parse()

        # 获取正文
        text = article.text.strip()

        # 简单的后处理，去除空行
        lines = [line.strip() for line in text.split("\n") if line.strip()]
        text = "\n".join(lines)

        return text[
            :1500
        ]  # 限制返回长度（比 bs4 稍微多一点，因为 newspaper 解析更干净）
    except Exception as e:
        logger.debug(f"Fetch content failed for {url}: {e}")

    return ""


@dataclass
class SearchResult:
    """搜索结果数据类"""

    title: str
    snippet: str  # 摘要
    url: str
    source: str  # 来源网站
    published_date: Optional[str] = None
    relevance_score: Optional[int] = None
    relevance_category: Optional[str] = None
    relevance_reasons: Optional[List[str]] = None

    def to_text(self) -> str:
        """转换为文本格式"""
        date_str = f" ({self.published_date})" if self.published_date else ""
        relevance_parts: List[str] = []
        if self.relevance_category:
            relevance_parts.append(self.relevance_category)
        if self.relevance_score is not None:
            relevance_parts.append(f"score={self.relevance_score}")
        if self.relevance_reasons:
            relevance_parts.append(f"依据: {'；'.join(self.relevance_reasons[:3])}")
        relevance_str = (
            f"\n关联度: {'; '.join(relevance_parts)}" if relevance_parts else ""
        )
        return f"【{self.source}】{self.title}{date_str}\n{self.snippet}{relevance_str}"


@dataclass
class SearchResponse:
    """搜索响应"""

    query: str
    results: List[SearchResult]
    provider: str  # 使用的搜索引擎
    success: bool = True
    error_message: Optional[str] = None
    search_time: float = 0.0  # 搜索耗时（秒）
    malformed_rows: int = 0
    """供应商 raw 响应中被逐行拒绝的畸形行计数（类型契约，非错误文本解析）。

    追加兼容字段（默认 0）：MiniMax raw 行在切片/域名/日期处理**前**校验
    title/link/snippet/date 实际类型，畸形行本地拒绝并计数、有效行全部保留
    （root 批准的最小共享适配器改动，issue #83）。既有构造/复制/缓存路径
    按默认值携带；调用方（板块准入）聚合计数，不解析 error_message。"""
    # issue #173 复审：稳定错误类别（source_failure_reason 输出域的允许集合，
    # 如 timeout/rate_limited/business_error/invalid_response/http_503）。
    # 持久化与公开投影只读类别，不读 error_message 原始文本。
    error_category: Optional[str] = None
    # issue #173 复审：有界尝试证据（每次供应商尝试一条：
    # provider/success/result_count/error_category），由 fallback 循环挂在
    # 选中响应上；覆盖顺序无关，供状态聚合使用，不重复计新闻。
    attempts: List[Dict[str, Any]] = field(default_factory=list)

    def to_context(self, max_results: int = 5) -> str:
        """将搜索结果转换为可用于 AI 分析的上下文"""
        if not self.success or not self.results:
            return f"搜索 '{self.query}' 未找到相关结果。"

        lines = [f"【{self.query} 搜索结果】（来源：{self.provider}）"]
        for i, result in enumerate(self.results[:max_results], 1):
            lines.append(f"\n{i}. {result.to_text()}")

        return "\n".join(lines)


class BaseSearchProvider(ABC):
    """搜索引擎基类"""

    requires_api_key = True
    authorized: Optional[Callable[[], bool]] = None

    def __init__(self, api_keys: List[str], name: str):
        """
        初始化搜索引擎

        Args:
            api_keys: API Key 列表（支持多个 key 负载均衡）
            name: 搜索引擎名称
        """
        self._api_keys = api_keys
        self._name = name
        self._key_cycle = cycle(api_keys) if api_keys else None
        self._key_usage: Dict[str, int] = {key: 0 for key in api_keys}
        self._key_errors: Dict[str, int] = {key: 0 for key in api_keys}
        self._state_lock = threading.RLock()

    @property
    def name(self) -> str:
        return self._name

    @property
    def is_available(self) -> bool:
        """检查是否有可用的 API Key"""
        return not self.requires_api_key or any(self._api_keys)

    def _get_next_key(self) -> Optional[str]:
        """
        获取下一个可用的 API Key（负载均衡）

        策略：轮询 + 跳过错误过多的 key
        """
        with self._state_lock:
            if not self._key_cycle:
                return None

            # 最多尝试所有 key
            for _ in range(len(self._api_keys)):
                key = next(self._key_cycle)
                # 跳过错误次数过多的 key（超过 3 次）
                if self._key_errors.get(key, 0) < 3:
                    return key

            # 所有 key 都有问题，重置错误计数并返回第一个
            logger.warning(f"[{self._name}] 所有 API Key 都有错误记录，重置错误计数")
            self._key_errors = {key: 0 for key in self._api_keys}
            return self._api_keys[0] if self._api_keys else None

    def _record_success(self, key: str) -> None:
        """记录成功使用"""
        with self._state_lock:
            self._key_usage[key] = self._key_usage.get(key, 0) + 1
            # 成功后减少错误计数
            if key in self._key_errors and self._key_errors[key] > 0:
                self._key_errors[key] -= 1

    def _record_error(self, key: str) -> None:
        """记录错误"""
        with self._state_lock:
            self._key_errors[key] = self._key_errors.get(key, 0) + 1
            error_count = self._key_errors[key]
        logger.warning("[%s] 凭据/服务错误计数: %s", self._name, error_count)

    @abstractmethod
    def _do_search(
        self, query: str, api_key: str, max_results: int, days: int = 7
    ) -> SearchResponse:
        """执行搜索（子类实现）"""
        pass

    def _execute_search(
        self,
        query: str,
        *,
        max_results: int = 5,
        days: int = 7,
        api_key: Optional[str] = None,
        **search_kwargs: Any,
    ) -> SearchResponse:
        """Run the shared search flow with an optional preselected API key."""
        run = current_research.get()
        if run is not None:
            run.check()
        from src.patches.eastmoney_patch import request_deadline
        deadline = request_deadline.get()
        if deadline is not None and time.monotonic() >= deadline:
            return SearchResponse(query=query, results=[], provider=self.name, success=False, error_message="搜索时限耗尽", error_category="timeout")
        if self.authorized and not self.authorized():
            return SearchResponse("", [], self.name, False, "搜索授权已变更", error_category="invalid_configuration")
        api_key = api_key or self._get_next_key()
        if not api_key and self.requires_api_key:
            return SearchResponse(
                query=query,
                results=[],
                provider=self._name,
                success=False,
                error_message=f"{self._name} 未配置 API Key",
                error_category="invalid_configuration",
            )

        api_key = api_key or ""
        start_time = time.time()
        try:
            response = self._do_search(
                query, api_key, max_results, days=days, **search_kwargs
            )
            if self.authorized and not self.authorized():
                return SearchResponse("", [], self.name, False, "搜索授权已变更", error_category="invalid_configuration")
            response.search_time = time.time() - start_time
            if not response.success and run is not None:
                run.check()

            if response.success:
                self._record_success(api_key)
                logger.info(
                    f"[{self._name}] 搜索 '{query}' 成功，返回 {len(response.results)} 条结果，耗时 {response.search_time:.2f}s"
                )
            else:
                self._record_error(api_key)

            return response

        except ResearchStopped:
            raise
        except Exception as e:
            if run is not None:
                run.check()
            self._record_error(api_key)
            elapsed = time.time() - start_time
            logger.error(f"[{self._name}] 搜索 '{query}' 失败: {e}")
            from data_provider.cross_source_validator import source_failure_reason

            return SearchResponse(
                query=query,
                results=[],
                provider=self._name,
                success=False,
                error_message=str(e),
                # issue #173 复审：公开/持久化路径只消费稳定类别；原始异常
                # 文本保留在 error_message 仅供日志排障，不进报告或元数据。
                error_category=source_failure_reason(e),
                search_time=elapsed,
            )

    def search(self, query: str, max_results: int = 5, days: int = 7) -> SearchResponse:
        """
        执行搜索

        Args:
            query: 搜索关键词
            max_results: 最大返回结果数
            days: 搜索最近几天的时间范围（默认7天）

        Returns:
            SearchResponse 对象
        """
        return self._execute_search(query, max_results=max_results, days=days)


def _public_search_url(url: str) -> bool:
    from src.services.sector_research import validate_public_http_url
    from src.utils.sanitize import _is_sensitive_url

    return validate_public_http_url(url)[0] and not _is_sensitive_url(url) and not re.search(
        r"[?&#;](?:token|auth|auth_key|signature|sig|key|ossaccesskeyid|x-amz-[^=]+|x-tos-[^=]+)=",
        unquote(url), re.I,
    )


class _ZhipuSearchItem(BaseModel):
    model_config = ConfigDict(strict=True, frozen=True, validate_assignment=True)
    title: Annotated[str, Field(min_length=1)]
    link: Annotated[str, Field(pattern=r"^https?://[^\s/]+(?:/[^\s]*)?$")]
    content: str
    published_date: str | None = None


class ZhipuSearchProvider(BaseSearchProvider):
    """Replace only the MiniMax search slot with Zhipu's subscription MCP."""
    API_ENDPOINT = "https://open.bigmodel.cn/api/mcp/web_search_prime/mcp"

    def __init__(self, api_keys: list[str]) -> None:
        super().__init__(api_keys, "Zhipu")

    def _do_search(self, query: str, api_key: str, max_results: int, days: int = 7) -> SearchResponse:
        from uuid import uuid4
        from src.services import mcp_client
        from src.patches.eastmoney_patch import request_deadline
        from data_provider.cross_source_validator import SourceReadError, source_failure_reason

        deadline = request_deadline.get()
        timeout = min(15.0, deadline - time.monotonic()) if deadline is not None else 15.0
        recency = "oneDay" if days <= 1 else "oneWeek" if days <= 7 else "oneMonth" if days <= 31 else "oneYear" if days <= 366 else "noLimit"
        # Issue #51: Zhipu search shares the MCP failure-evidence boundary, so
        # its start/end lines join the transport evidence by call_id.
        call_token = mcp_client.current_call_id.set(uuid4().hex[:12])

        async def request() -> object:
            result = await mcp_client.call_mcp_tool(self.API_ENDPOINT, f"Bearer {api_key}", "web_search_prime", {"search_query": query, "search_recency_filter": recency, "content_size": "medium"}, timeout_seconds=timeout, deadline=deadline)
            if getattr(result, "is_error", getattr(result, "isError", False)):
                raise SourceReadError("zhipu", "business_error")
            structured = getattr(result, "structured_content", getattr(result, "structuredContent", None))
            if structured is not None:
                return structured
            texts = [block.text for block in result.content if block.type == "text"]
            if len(texts) != 1:
                raise ValueError("Expected one search result payload")
            # The live MCP reply is a JSON string containing a JSON list.
            payload: object = texts[0]
            for _ in range(2):
                if isinstance(payload, str):
                    payload = json.loads(payload)
            return payload

        try:
            # wait_for(0) cancels before call_mcp_tool, so an expired deadline
            # would leave no start/end. Enter the existing boundary instead.
            coro = request() if timeout <= 0 else asyncio.wait_for(request(), timeout)
            raw = asyncio.run(coro)
            items = TypeAdapter(list[_ZhipuSearchItem]).validate_python(raw, strict=True)
            selected = items[:max_results]
            results = [
                SearchResult(title=item.title, snippet=item.content[:1500], url=item.link,
                             source=urlparse(item.link).netloc, published_date=item.published_date)
                for item in selected if _public_search_url(item.link)
            ]
            malformed = len(selected) - len(results)
            if malformed and not results:
                return SearchResponse(query, [], self.name, False, "zhipu:invalid_response",
                                      malformed_rows=malformed, error_category="invalid_response")
            return SearchResponse(query, results, self.name, malformed_rows=malformed)
        except Exception as exc:
            if run := current_research.get():
                run.check()
            reason = "invalid_response" if isinstance(exc, ValueError) else source_failure_reason(exc)
            # MCP errors can contain supplier text/headers; never expose them.
            # error_category 是持久化/公开投影的唯一错误载体（稳定码）。
            return SearchResponse(query=query, results=[], provider=self.name, success=False, error_message=f"zhipu:{reason}", error_category=reason)
        finally:
            mcp_client.current_call_id.reset(call_token)


class MiniMaxSearchProvider(BaseSearchProvider):
    """
    MiniMax Web Search (Coding Plan API)

    Features:
    - Backed by MiniMax Coding Plan subscription
    - Returns structured organic results with title/link/snippet/date
    - No native time-range parameter; time filtering is done via query
      augmentation and client-side date filtering
    - Circuit-breaker protection: 3 consecutive failures -> 300s cooldown

    API endpoint: POST https://api.minimaxi.com/v1/coding_plan/search
    """

    API_ENDPOINT = "https://api.minimaxi.com/v1/coding_plan/search"

    # Circuit-breaker settings
    _CB_FAILURE_THRESHOLD = 3
    _CB_COOLDOWN_SECONDS = 300  # 5 minutes

    def __init__(self, api_keys: List[str]):
        super().__init__(api_keys, "MiniMax")
        # Circuit breaker state
        self._consecutive_failures = 0
        self._circuit_open_until: float = 0.0

    @property
    def is_available(self) -> bool:
        """Check availability considering circuit breaker state."""
        with self._state_lock:
            if not self._api_keys:
                return False
            if self._consecutive_failures >= self._CB_FAILURE_THRESHOLD:
                if time.time() < self._circuit_open_until:
                    return False
                # Cooldown expired -> half-open, allow one probe
            return True

    def _record_success(self, key: str) -> None:
        with self._state_lock:
            super()._record_success(key)
            # Reset circuit breaker on success
            self._consecutive_failures = 0
            self._circuit_open_until = 0.0

    def _record_error(self, key: str) -> None:
        warning_message = None
        with self._state_lock:
            super()._record_error(key)
            self._consecutive_failures += 1
            if self._consecutive_failures >= self._CB_FAILURE_THRESHOLD:
                self._circuit_open_until = time.time() + self._CB_COOLDOWN_SECONDS
                warning_message = (
                    f"[MiniMax] Circuit breaker OPEN – "
                    f"{self._consecutive_failures} consecutive failures, "
                    f"cooldown {self._CB_COOLDOWN_SECONDS}s"
                )
        if warning_message:
            logger.warning(warning_message)

    # ------------------------------------------------------------------
    # Time-range helpers
    # ------------------------------------------------------------------

    @staticmethod
    def _time_hint(days: int, is_chinese: bool = True) -> str:
        """Build a time-hint string to append to the search query."""
        if is_chinese:
            if days <= 1:
                return "今天"
            elif days <= 3:
                return "最近三天"
            elif days <= 7:
                return "最近一周"
            else:
                return "最近一个月"
        else:
            if days <= 1:
                return "today"
            elif days <= 3:
                return "past 3 days"
            elif days <= 7:
                return "past week"
            else:
                return "past month"

    @staticmethod
    def _is_within_days(date_str: Optional[str], days: int) -> bool:
        """Check whether *date_str* falls within the last *days* days.

        Accepts common formats: ``2025-06-01``, ``2025/06/01``,
        ``Jun 1, 2025``, ISO-8601 with timezone, etc.
        Returns True when date_str is None or unparseable (keep the result).
        """
        if not date_str:
            return True
        try:
            from dateutil import parser as dateutil_parser

            dt = dateutil_parser.parse(date_str, fuzzy=True)
            from datetime import datetime as _dt_cls, timedelta, timezone

            dt_typed: _dt_cls = dt
            now = _dt_cls.now(timezone.utc) if dt_typed.tzinfo else _dt_cls.now()
            return (now - dt_typed) <= timedelta(days=days + 1)  # +1 buffer
        except Exception:
            return True  # Keep result when date is unparseable

    # ------------------------------------------------------------------

    @staticmethod
    def _bounded(value: object, *secrets: str) -> str:
        """Keep a useful refusal word; never a credential, object dump, or whole body."""
        from src.utils.sanitize import sanitize_diagnostic_text
        if value is None:
            text = ""
        elif isinstance(value, (str, int, float, bool)):
            text = str(value)
        else:
            text = type(value).__name__
        for secret in secrets:
            if secret and secret in text:
                text = text.replace(secret, "[REDACTED]")
        return sanitize_diagnostic_text(text, max_length=300)

    @staticmethod
    def _evidence(call_id: str, *secrets: str, **fields: object) -> None:
        """Bounded correlation. A failing handler must not change the search result."""
        try:
            detail = " ".join(f"{key}={MiniMaxSearchProvider._bounded(value, *secrets)}" for key, value in fields.items())
            logger.info("[MiniMax] evidence call_id=%s %s", call_id, detail[:500])
        except Exception:
            return

    @staticmethod
    def _log(level: str, template: str, *args: object) -> None:
        try:
            getattr(logger, level)(template, *args)
        except Exception:
            return

    def _do_search(
        self, query: str, api_key: str, max_results: int, days: int = 7
    ) -> SearchResponse:
        """Execute MiniMax web search."""
        # Issue #51: correlation only. Channel, billing endpoint and native
        # error text stay as they were; the query never enters the log.
        from uuid import uuid4
        call_id = uuid4().hex[:12]
        started = time.monotonic()
        self._evidence(call_id, phase="start")
        try:
            # Detect language hint from query (simple heuristic)
            has_cjk = any("\u4e00" <= ch <= "\u9fff" for ch in query)
            time_hint = self._time_hint(days, is_chinese=has_cjk)
            augmented_query = f"{query} {time_hint}"

            headers = {
                "Authorization": f"Bearer {api_key}",
                "Content-Type": "application/json",
                "MM-API-Source": "Minimax-MCP",
            }
            payload = {"q": augmented_query}

            response = _post_with_retry(
                self.API_ENDPOINT, headers=headers, json=payload, timeout=15
            )

            # HTTP error handling
            if response.status_code != 200:
                error_msg = self._parse_http_error(response, api_key)
                self._evidence(call_id, api_key, phase="end", http_status=response.status_code, duration_ms=int((time.monotonic() - started) * 1000))
                self._log("warning", "[MiniMax] Search failed: %s", error_msg)
                http_status = response.status_code
                category = (
                    "authentication_failed"
                    if http_status in (401, 403)
                    else "rate_limited"
                    if http_status == 429
                    else f"http_{http_status}"
                    if isinstance(http_status, int) and 400 <= http_status <= 599
                    else "source_error"
                )
                return SearchResponse(
                    query=query,
                    results=[],
                    provider=self.name,
                    success=False,
                    error_message=error_msg,
                    error_category=category,
                )

            data = response.json()

            # Check base_resp status
            base_resp = data.get("base_resp", {})
            if base_resp.get("status_code", 0) != 0:
                error_msg = self._bounded(base_resp.get("status_msg", "Unknown API error"), api_key)
                self._evidence(
                    call_id, api_key, phase="end", http_status=200,
                    business_code=base_resp.get("status_code"),
                    duration_ms=int((time.monotonic() - started) * 1000),
                )
                self._log("warning", "[MiniMax] Search failed: %s", error_msg)
                return SearchResponse(
                    query=query,
                    results=[],
                    provider=self.name,
                    success=False,
                    error_message=error_msg,
                    error_category="business_error",
                )

            self._log("info", "[MiniMax] Search done call_id=%s", call_id)
            self._log("debug", "[MiniMax] Raw response keys: %s", list(data.keys()))

            # Parse organic results
            # 行类型契约（issue #83，root 批准的最小共享适配器改动）：
            # 在切片/域名/日期处理**前**校验 raw 行实际类型——畸形行逐行拒绝
            # 并计数（malformed_rows）、有效行全部保留；不做 str(...) 伪合法，
            # 不加逐行宽异常吞噬（切片对 dict 抛 TypeError 曾被外层广捕获
            # 变成整批空失败，rows=[good, bad, good] 的两条有效行全丢）。
            # 契约：title/link 必需（非空 str）；snippet/date 可选（缺失合法，
            # 出现即必须 str）。
            organic_raw = data.get("organic", [])
            results: List[SearchResult] = []
            malformed_rows = 0
            for item in organic_raw:
                if not isinstance(item, dict):
                    malformed_rows += 1
                    continue
                title_val = item.get("title")
                link_val = item.get("link")
                if not isinstance(title_val, str) or not title_val.strip():
                    malformed_rows += 1
                    continue
                if not isinstance(link_val, str) or not _public_search_url(link_val):
                    malformed_rows += 1
                    continue
                snippet_val = item.get("snippet")
                if snippet_val is not None and not isinstance(snippet_val, str):
                    malformed_rows += 1
                    continue
                date_val = item.get("date")
                if date_val is not None and not isinstance(date_val, str):
                    malformed_rows += 1
                    continue

                # Client-side time filtering（类型已验证：str 或 None）
                if not self._is_within_days(date_val, days):
                    continue

                results.append(
                    SearchResult(
                        title=title_val,
                        snippet=(snippet_val or "")[:500],
                        url=link_val,
                        source=self._extract_domain(link_val),
                        published_date=date_val,
                    )
                )

                if len(results) >= max_results:
                    break

            if malformed_rows:
                self._log(
                    "warning",
                    "[MiniMax] %s malformed organic rows rejected by field-type contract",
                    malformed_rows,
                )
            # organic 有行且**全部**畸形 → 显式数据失败（不冒充「无新闻」，
            # malformed_rows 计数仍随响应携带供调用方聚合）；真正空 organic
            # 是合法空结果。
            if organic_raw and not results and malformed_rows >= len(organic_raw):
                self._evidence(
                    call_id, phase="end", status="data_error",
                    result_count=0, malformed_rows=malformed_rows,
                    duration_ms=int((time.monotonic() - started) * 1000),
                )
                return SearchResponse(
                    query=query,
                    results=[],
                    provider=self.name,
                    success=False,
                    error_message=(
                        f"供应商返回 {malformed_rows} 行数据全部字段类型畸形"
                        "（本地逐行拒绝，不冒充无新闻）"
                    ),
                    error_category="invalid_response",
                    malformed_rows=malformed_rows,
                )

            self._log("info", "[MiniMax] Parsed %s results (after time filter)", len(results))
            self._evidence(
                call_id, phase="end", status="ok" if results else "empty",
                result_count=len(results),
                malformed_rows=malformed_rows,
                duration_ms=int((time.monotonic() - started) * 1000),
            )

            return SearchResponse(
                query=query,
                results=results,
                provider=self.name,
                success=True,
                malformed_rows=malformed_rows,
            )

        except requests.exceptions.Timeout:
            error_msg = "Request timeout"
            self._evidence(call_id, phase="end", status="timeout", duration_ms=int((time.monotonic() - started) * 1000))
            self._log("error", "[MiniMax] %s", error_msg)
            return SearchResponse(
                query=query,
                results=[],
                provider=self.name,
                success=False,
                error_message=error_msg,
                error_category="timeout",
            )
        except requests.exceptions.RequestException as e:
            error_msg = self._bounded(f"Network error: {e}", api_key)
            self._evidence(call_id, phase="end", status="request_error", duration_ms=int((time.monotonic() - started) * 1000))
            self._log("error", "[MiniMax] %s", error_msg)
            from data_provider.cross_source_validator import source_failure_reason

            return SearchResponse(
                query=query,
                results=[],
                provider=self.name,
                success=False,
                error_message=error_msg,
                error_category=source_failure_reason(e),
            )
        except Exception as e:
            error_msg = self._bounded(f"Unexpected error: {e}", api_key)
            self._evidence(call_id, phase="end", status="error", duration_ms=int((time.monotonic() - started) * 1000))
            self._log("error", "[MiniMax] %s", error_msg)
            from data_provider.cross_source_validator import source_failure_reason

            return SearchResponse(
                query=query,
                results=[],
                provider=self.name,
                success=False,
                error_message=error_msg,
                error_category=source_failure_reason(e),
            )

    @staticmethod
    def _parse_http_error(response, secret: str = "") -> str:
        """Native HTTP refusal text, redacted and bounded. Never the whole body."""
        try:
            ct = response.headers.get("content-type", "")
            if "json" in ct:
                err = response.json()
                base_resp = err.get("base_resp", {}) if isinstance(err, dict) else {}
                msg = base_resp.get("status_msg") if isinstance(base_resp, dict) else None
                if not msg and isinstance(err, dict):
                    msg = err.get("message")
                if not isinstance(msg, str) or not msg:
                    msg = f"HTTP {getattr(response, 'status_code', '')}"
                return MiniMaxSearchProvider._bounded(msg, secret)
            return MiniMaxSearchProvider._bounded(getattr(response, "text", ""), secret)
        except Exception:
            return MiniMaxSearchProvider._bounded(f"HTTP {getattr(response, 'status_code', '')}", secret)

    @staticmethod
    def _extract_domain(url: str) -> str:
        """Extract domain from URL as source label."""
        try:
            from urllib.parse import urlparse

            parsed = urlparse(url)
            domain = parsed.netloc.replace("www.", "")
            return domain or "未知来源"
        except Exception:
            return "未知来源"


def search_policy_scope(config: Any) -> str:
    """Opaque scope for in-memory services and report cache isolation."""
    from data_provider.ifind_http_daily_adapter import _credential_fingerprint

    return _credential_fingerprint(json.dumps([str(getattr(config, name, None)) for name in (
        "coding_plan_search_provider", "volc_search_api_key", "volc_search_daily_limit",
        "zhipu_fallback_daily_limit", "zhipu_api_key", "minimax_api_keys", "database_path",
        "news_strategy_profile", "news_max_age_days", "news_verify_source_dates",
    )]))


class _VolcItem(BaseModel):
    model_config = ConfigDict(strict=True, frozen=True, validate_assignment=True, str_strip_whitespace=True)
    Title: Annotated[str, Field(min_length=1)]
    Url: str
    Summary: str | None = None
    Snippet: str | None = None
    PublishTime: str | None = None


class VolcSearchProvider(BaseSearchProvider):
    """A single Web slot. Only transient transport failures may spend a standby slot."""

    def __init__(self, config: Any) -> None:
        super().__init__([config.volc_search_api_key.strip()], "Volc")
        self.limit = config.volc_search_daily_limit
        self.standby_limit = config.zhipu_fallback_daily_limit
        key = (config.zhipu_api_key or "").strip()
        self.standby = ZhipuSearchProvider([key]) if key and self.standby_limit > 0 else None

    @staticmethod
    def _reserve(provider: str, limit: int, fingerprint: str) -> tuple[int, str]:
        from sqlalchemy import text
        from src.storage import WebSearchReservation as Slot, get_db

        with get_db().get_session() as session:
            bind = session.get_bind()
            if bind.dialect.name != "sqlite" or bind.url.database in (None, "", ":memory:"):
                return 0, "invalid_configuration"
            # One short writer transaction across Web and Scheduler. Never reclaim an
            # ambiguous debit after a crash. Suppress concurrent identical requests.
            session.execute(text("BEGIN IMMEDIATE"))
            day = datetime.now(timezone(timedelta(hours=8))).date().isoformat()
            slots = session.query(Slot).filter_by(provider=provider, day=day)
            used = slots.count()
            if used >= limit:
                return 0, "quota_exhausted"
            now = time.time()
            if slots.filter_by(fingerprint=fingerprint, outcome="reserved").filter(Slot.started > now - 60).first():
                return 0, "in_flight"
            slot = Slot(day=day, provider=provider, fingerprint=fingerprint, started=now)
            session.add(slot)
            session.flush()
            slot_id = int(slot.id)
            session.commit()
            if used < limit * 0.8 <= used + 1:
                logger.warning("%s 搜索已预占日预算的至少 80%%", provider)
            return slot_id, ""

    def _do_search(self, query: str, api_key: str, max_results: int, days: int = 7) -> SearchResponse:
        import httpx
        from hashlib import sha256
        from src.patches.eastmoney_patch import request_deadline
        from src.storage import WebSearchReservation, get_db

        def fail(reason: str) -> SearchResponse:
            return SearchResponse(query, [], name, False, reason, error_category=reason)

        name = self.name
        if (not query.strip() or len(query) > 160 or re.search(
                r"[\r\n@={}<>]|://|\b(?:bearer|password|token|sk-|api[_ -]?key)|私密|内部|持仓|账户|密码|密钥|机密|未公开|[a-z0-9_-]{32,}", query, re.I)):
            return fail("invalid_request")
        sites = re.findall(r"^site:([a-z0-9.-]+)(?=\s|$)", query, re.I)
        if len(re.findall(r"site\s*:", query, re.I)) != len(sites):
            return fail("invalid_request")
        count = max(1, min(max_results, 10))
        filters: dict[str, Any] = {"NeedUrl": True}
        if sites:
            filters["Sites"] = "|".join(sites)
        body: dict[str, Any] = {"Query": query, "SearchType": "web", "Count": count, "Filter": filters}
        if days <= 31:
            body["TimeRange"] = "OneWeek" if days <= 7 else "OneMonth"

        run = current_research.get()
        stop = time.monotonic() + 15
        outer = request_deadline.get()
        if outer is not None:
            stop = min(stop, outer)
        if run:
            stop = min(stop, run.deadline)

        def allowed() -> bool:
            if run:
                run.check()
            return self.authorized is not None and self.authorized() and time.monotonic() < stop

        received_status: int | None = None

        async def send() -> httpx.Response:
            nonlocal received_status
            async with httpx.AsyncClient(trust_env=False, follow_redirects=False) as client:
                if not allowed():
                    raise TimeoutError
                async with client.stream(
                    "POST", "https://open.feedcoopapi.com/search_api/web_search",
                    headers={"Authorization": f"Bearer {api_key}", "Accept-Encoding": "identity"}, json=body,
                ) as wire:
                    received_status = wire.status_code
                    if received_status not in (200, 429) and received_status < 500:
                        return httpx.Response(received_status)
                    data = bytearray()
                    async for chunk in wire.aiter_bytes():
                        if len(data) + len(chunk) > 1024 * 1024:
                            raise ValueError("oversized search response")
                        data.extend(chunk)
                    return httpx.Response(wire.status_code, content=bytes(data))

        def primary() -> SearchResponse:
            response = asyncio.run(asyncio.wait_for(send(), timeout=min(8.0, stop - time.monotonic())))
            status = response.status_code
            if status in (401, 403):
                return fail("authentication_failed")
            if status == 429 or 500 <= status < 600:
                hint = response.text[:4096].lower()
                if re.search(r"quota|exhaust|balance|额度|余额|欠费|配额|套餐|insufficient", hint):
                    return fail("quota_exhausted")
                if status == 429:
                    return fail("rate_limited" if re.search(r"rate.?limit|throttl|qps|限流|too many requests", hint) else "business_error")
                return fail(f"http_{status}")
            if status != 200:
                return fail("business_error")
            payload = response.json()
            if not isinstance(payload, dict):
                return fail("invalid_response")
            meta = payload.get("ResponseMetadata", {})
            if not isinstance(meta, dict) or meta.get("Error"):
                return fail("business_error")
            result = payload.get("Result")
            if not isinstance(result, dict) or not isinstance(result.get("WebResults"), list):
                return fail("invalid_response")
            rows = result["WebResults"]
            items: list[SearchResult] = []
            malformed = 0
            for row in rows[:count]:
                try:
                    hit = _VolcItem.model_validate(row)
                except ValueError:
                    malformed += 1
                    continue
                if not _public_search_url(hit.Url):
                    malformed += 1
                    continue
                items.append(SearchResult(hit.Title, (hit.Summary or hit.Snippet or "")[:1500],
                                          hit.Url, urlparse(hit.Url).hostname or "", hit.PublishTime))
            if malformed and not items:
                return replace(fail("invalid_response"), malformed_rows=malformed)
            return SearchResponse(query, items, name, malformed_rows=malformed)

        attempts: list[dict[str, Any]] = []
        reply = fail("timeout")
        fingerprint = sha256(json.dumps([query, count, days]).encode()).hexdigest()
        for channel in (self, self.standby):
            if channel is None or not allowed():
                break
            name = channel.name
            try:
                slot_id, reason = self._reserve(name, self.limit if channel is self else self.standby_limit, fingerprint)
            except Exception as exc:
                logger.warning("搜索预占失败：%s", type(exc).__name__)
                slot_id, reason = 0, "invalid_configuration"
            if not slot_id:
                if attempts:
                    break
                return fail(reason)
            token = request_deadline.set(stop)
            try:
                if not allowed():
                    return replace(fail("timeout"), attempts=attempts)
                if channel is self:
                    reply = primary()
                else:
                    reply = channel.search(query, max_results=count, days=days)
            except ResearchStopped:
                raise
            except (httpx.TimeoutException, TimeoutError):
                reply = fail("timeout" if received_status in (None, 200) else "business_error")
            except (ValueError, httpx.HTTPError):
                reply = fail("invalid_response")
            finally:
                request_deadline.reset(token)
            try:
                with get_db().get_session() as session:
                    session.query(WebSearchReservation).filter_by(id=slot_id).update(
                        {"outcome": "success" if reply.success else reply.error_category or "provider_error"})
                    session.commit()
            except Exception as exc:
                logger.warning("搜索结果记账失败，保留预占：%s", type(exc).__name__)
                return fail("source_error")
            attempts.append(dict(provider=name, success=reply.success, result_count=len(reply.results),
                                 error_category=reply.error_category))
            if not allowed():
                return replace(fail("timeout"), attempts=attempts)
            if reply.success or reply.results or not re.fullmatch(r"timeout|rate_limited|http_5\d\d", reply.error_category or ""):
                break
        if not attempts:
            return fail("timeout")
        if sites:
            reply.results = [r for r in reply.results if any(
                (urlparse(r.url).hostname or "").lower().endswith("." + site.lower())
                or urlparse(r.url).hostname == site.lower() for site in sites)]
        today = date.today()
        earliest = today - timedelta(days=min(36500, max(1, days)) - 1)
        reply.results = [
            item for item in reply.results
            if (published := SearchService._normalize_news_publish_date(item.published_date)) is None
            or earliest <= published <= today
        ]
        attempts[-1]["result_count"] = len(reply.results)
        return replace(reply, attempts=attempts)


def _article_allowed(url: str) -> bool:
    """只对已知公开资讯站点的 HTTPS 文章核验，跳转同样受限。"""
    parsed = urlparse(url)
    return (parsed.scheme == "https" and parsed.port in (443, None)
            and parsed.hostname in {"finance.sina.com.cn", "finance.eastmoney.com", "stock.eastmoney.com",
                                    "www.cnstock.com", "www.stcn.com", "www.cls.cn", "news.cnstock.com"}
            and not parsed.query and not parsed.path.lower().endswith(".pdf"))


class SearchService:
    """
    搜索服务

    功能：
    1. 管理多个搜索引擎
    2. 自动故障转移
    3. 结果聚合和格式化
    4. 数据源失败时的增强搜索（股价、走势等）
    5. 港股/美股自动使用英文搜索关键词
    """

    # 增强搜索关键词模板（A股 中文）
    ENHANCED_SEARCH_KEYWORDS = [
        "{name} 股票 今日 股价",
        "{name} {code} 最新 行情 走势",
        "{name} 股票 分析 走势图",
        "{name} K线 技术分析",
        "{name} {code} 涨跌 成交量",
    ]

    # 增强搜索关键词模板（港股/美股 英文）
    ENHANCED_SEARCH_KEYWORDS_EN = [
        "{name} stock price today",
        "{name} {code} latest quote trend",
        "{name} stock analysis chart",
        "{name} technical analysis",
        "{name} {code} performance volume",
    ]
    NEWS_OVERSAMPLE_FACTOR = 2
    NEWS_OVERSAMPLE_MAX = 10
    FUTURE_TOLERANCE_DAYS = 1
    ANALYTICAL_INTEL_LOOKBACK_DAYS = 180
    ANALYTICAL_INTEL_DIMENSIONS = {"market_analysis", "earnings"}
    _CHINESE_TEXT_RE = re.compile(r"[\u3400-\u4dbf\u4e00-\u9fff]")
    _US_STOCK_RE = re.compile(r"^[A-Za-z]{1,5}(\.[A-Za-z])?$")
    _DIRECT_NEWS_CATEGORY = "direct_company_news"
    _SECTOR_NEWS_CATEGORY = "sector_related_news"
    _MACRO_NEWS_CATEGORY = "macro_market_news"
    _NEWS_CATEGORY_PRIORITY = {
        _DIRECT_NEWS_CATEGORY: 0,
        _SECTOR_NEWS_CATEGORY: 1,
        _MACRO_NEWS_CATEGORY: 2,
    }
    _AMBIGUOUS_EN_COMPANY_NAMES = {"apple", "meta", "square", "target", "gap"}
    _AMBIGUOUS_EN_CONFIRMING_EVENT_TERMS = (
        "earnings",
        "revenue",
        "profit",
        "guidance",
        "filing",
        "buyback",
        "dividend",
        "lawsuit",
        "merger",
        "acquisition",
    )
    _COMPANY_EVENT_TERMS = (
        "公告",
        "披露",
        "发布",
        "收购",
        "回购",
        "减持",
        "增持",
        "诉讼",
        "处罚",
        "业绩",
        "财报",
        "营收",
        "净利润",
        "分红",
        "董事会",
        "股东大会",
        "订单",
        "合作",
        "中标",
        "earnings",
        "revenue",
        "profit",
        "guidance",
        "filing",
        "sec",
        "shares",
        "stock",
        "buyback",
        "dividend",
        "lawsuit",
        "merger",
        "acquisition",
        "results",
        "quarterly",
        "annual",
        "announces",
        "launches",
    )
    _SECTOR_NEWS_TERMS = (
        "行业",
        "板块",
        "产业链",
        "龙头",
        "概念股",
        "赛道",
        "sector",
        "industry",
        "peers",
        "competitors",
        "supply chain",
        "market share",
    )
    _MACRO_NEWS_TERMS = (
        "大盘",
        "市场",
        "指数",
        "宏观",
        "央行",
        "利率",
        "通胀",
        "a股",
        "港股",
        "美股",
        "纳指",
        "标普",
        "market",
        "index",
        "fed",
        "inflation",
        "interest rate",
        "nasdaq",
        "s&p 500",
        "dow jones",
    )
    _OFFICIAL_SOURCE_TERMS = (
        "cninfo",
        "sse.com",
        "szse.cn",
        "hkexnews",
        "sec.gov",
        "nasdaq.com",
        "nyse.com",
        "上交所",
        "深交所",
        "港交所",
        "证券交易所",
    )
    _OFFICIAL_SOURCE_HOSTS = (
        "cninfo.com.cn",
        "sse.com",
        "sse.com.cn",
        "szse.cn",
        "hkexnews.hk",
        "sec.gov",
        "nasdaq.com",
        "nyse.com",
    )
    _OFFICIAL_SOURCE_LABELS = (
        "cninfo",
        "hkexnews",
        "巨潮资讯",
        "巨潮资讯网",
        "上交所",
        "深交所",
        "港交所",
        "证券交易所",
        "上海证券交易所",
        "深圳证券交易所",
        "香港交易所",
        "香港联合交易所",
    )
    _LOW_QUALITY_DOWNLOAD_ACTION_TERMS = (
        "下载",
        "安装",
        "下载安装",
        "下载安装到手机",
        "下载链接",
        "免费下载",
        "客户端下载",
        "应用下载",
        "官方app下载",
        "安装包",
        "apk",
        "download",
        "install",
        "installer",
    )
    _LOW_QUALITY_DOWNLOAD_INTENT_TERMS = (
        "安装包",
        "客户端下载",
        "应用下载",
        "下载安装",
        "下载安装到手机",
        "下载链接",
        "免费下载",
        "旧版下载",
        "极速版下载",
        "官方app下载",
    )
    _LOW_QUALITY_APP_CONTEXT_TERMS = (
        "好评",
        "评分",
        "版本",
        "大小",
        "适用年龄",
        "开发者",
        "应用",
        "ratings",
        "reviews",
        "stars",
        "version",
        "developer",
        "package",
    )
    _LOW_QUALITY_APP_METADATA_TERMS = (
        "版本",
        "大小",
        "适用年龄",
        "开发者",
        "应用",
        "应用商店",
        "安卓版",
        "苹果版",
        "官方版",
        "最新版",
        "version",
        "developer",
        "package",
        "mobile app",
    )
    _LOW_QUALITY_APP_PAGE_DETAIL_TERMS = (
        "客户端",
        "安卓版",
        "苹果版",
        "官方版",
        "最新版",
        "应用商店",
        "下载安装到手机",
        "一键下载",
        "旧版下载",
        "极速版下载",
    )
    _LOW_QUALITY_FILE_SIZE_RE = re.compile(
        r"\b\d+(?:\.\d+)?\s*(?:kb|mb|gb)\b", re.IGNORECASE
    )
    _LOW_QUALITY_RATING_RE = re.compile(
        r"(?:\d{1,3}\s*%\s*好评|好评率|用户评分|"
        r"(?:用户)?评分\s*[:：]?\s*(?:10|[0-9])(?:\.\d{1,2})?|"
        r"\b\d(?:\.\d)?\s*(?:stars?|ratings?|reviews?)\b)",
        re.IGNORECASE,
    )
    _LOW_QUALITY_URL_RE = re.compile(
        r"(?:^|[/_.=-])(?:download|downloads|apk|ipa|exe|dmg|installer|"
        r"software|soft|game|games|app|apps|package)(?:$|[/_.?&=-])",
        re.IGNORECASE,
    )
    _BUSINESS_APP_METRIC_RE = re.compile(
        r"(?:(?:下载量|安装量|装机量|应用下载|应用安装|app下载|app安装).{0,12}"
        r"(?:增长|同比|环比|上升|增加|提升|突破|达到|达|超过|超|累计|接近|保持|创新高|下降|下滑|减少|回落|放缓|持平|承压|低迷)|"
        r"(?:增长|同比|环比|上升|增加|提升|突破|达到|达|超过|超|累计|接近|保持|创新高|下降|下滑|减少|回落|放缓|持平|承压|低迷)"
        r".{0,12}(?:下载量|安装量|装机量|应用下载|应用安装|app下载|app安装)|"
        r"\b(?:downloads?|installs?)\b.{0,16}"
        r"\b(?:grew|growth|rose|increase|increased|surged|reached|reach|reaches|"
        r"hit|hits|topped|totaled|totalled|exceeded|exceeds|surpassed|surpasses|"
        r"fell|fall|declined|decline|decreased|dropped|drop|slowed|flat|weakened)\b|"
        r"\b(?:grew|growth|rose|increase|increased|surged|reached|reach|reaches|"
        r"hit|hits|topped|totaled|totalled|exceeded|exceeds|surpassed|surpasses|"
        r"fell|fall|declined|decline|decreased|dropped|drop|slowed|flat|weakened)\b"
        r".{0,16}\b(?:downloads?|installs?)\b)",
        re.IGNORECASE,
    )
    _ADULT_SERVICE_SPAM_STRONG_TERMS = (
        "上门特殊服务",
        "同城约",
        "约炮",
        "援交",
        "楼凤",
        "外围女",
        "外围服务",
        "包夜",
        "大保健",
        "莞式",
        "推油",
        "成人服务",
        "adult service",
        "escort service",
        "sex service",
        "call girl",
    )
    _ADULT_SERVICE_SPAM_AMBIGUOUS_TERMS = (
        "全套服务",
        "色情",
    )
    _ADULT_SERVICE_SPAM_CONTEXT_TERMS = (
        "小姐",
        "上门",
        "预约",
        "同城",
        "按摩",
        "保健",
        "足浴",
        "桑拿",
        "会所",
        "技师",
        "全套",
        "套餐",
        "vip",
    )
    _ADULT_SERVICE_SPAM_CONTACT_RE = re.compile(
        r"(?:^|[^a-z0-9])(?:yue|vx|wx|qq|wechat|weixin|微信号?|微[信讯]|"
        r"电话|手机|联系电话|tel|phone)"
        r"[-_:\s：]*[a-z0-9][a-z0-9_-]{2,}(?:[^a-z0-9]|$)",
        re.IGNORECASE,
    )
    _ADULT_SERVICE_SPAM_CONTACT_CONTEXT_TERMS = (
        "小姐",
        "上门",
        "同城",
        "预约",
        "全套",
        "包夜",
        "大保健",
        "推油",
        "约炮",
        "援交",
        "成人",
        "色情",
    )
    _ADULT_SERVICE_REMEDIATION_TERMS = (
        "治理",
        "整治",
        "下架",
        "处罚",
        "监管",
        "打击",
        "清理",
        "封禁",
        "整改",
        "内容安全",
        "低俗内容",
        "平台风险",
    )
    _ADULT_SERVICE_SOLICITATION_TERMS = (
        "上门",
        "同城",
        "预约",
        "套餐",
        "包夜",
        "大保健",
        "推油",
        "联系",
        "咨询",
        "加微信",
        "加qq",
        "vip",
    )

    def __init__(
        self,
        bocha_keys: Optional[List[str]] = None,
        tavily_keys: Optional[List[str]] = None,
        anspire_keys: Optional[List[str]] = None,
        brave_keys: Optional[List[str]] = None,
        serpapi_keys: Optional[List[str]] = None,
        minimax_keys: Optional[List[str]] = None,
        searxng_base_urls: Optional[List[str]] = None,
        searxng_public_instances_enabled: bool = True,
        news_max_age_days: int = 3,
        news_strategy_profile: str = "short",
        coding_plan_search_provider: Literal["minimax", "zhipu", "volc"] = "minimax",
        zhipu_api_key: Optional[str] = None,
        verify_source_dates: bool = False,
        search_config: Any = None,
    ):
        """
        初始化搜索服务

        Args:
            bocha_keys / tavily_keys / anspire_keys / brave_keys / serpapi_keys:
                已停用渠道的兼容参数，仅保留位置与关键字签名，残留 Key 不参与调用
            minimax_keys: MiniMax API Key 列表
            searxng_base_urls / searxng_public_instances_enabled:
                已停用的 SearXNG 兼容参数，不装配实例，也不自动发现公共实例
            news_max_age_days: 新闻最大时效（天）
            news_strategy_profile: 新闻窗口策略档位（ultra_short/short/medium/long）
            coding_plan_search_provider: minimax（默认）、zhipu 或 volc
            search_config: 部署配置及授权范围，volc 必需
            zhipu_api_key: 选择 zhipu 时必填，复用 LLM_ZHIPU_API_KEY
        """
        self.verify_source_dates = verify_source_dates
        self._providers: List[BaseSearchProvider] = []
        self.news_max_age_days = max(1, news_max_age_days)
        raw_profile = (news_strategy_profile or "short").strip().lower()
        self.news_strategy_profile = normalize_news_strategy_profile(
            news_strategy_profile
        )
        if raw_profile != self.news_strategy_profile:
            logger.warning(
                "NEWS_STRATEGY_PROFILE '%s' 无效，已回退为 'short'",
                news_strategy_profile,
            )
        self.news_window_days = resolve_news_window_days(
            news_max_age_days=self.news_max_age_days,
            news_strategy_profile=self.news_strategy_profile,
        )
        self.news_profile_days = NEWS_STRATEGY_WINDOWS.get(
            self.news_strategy_profile,
            NEWS_STRATEGY_WINDOWS["short"],
        )

        self._scope = search_policy_scope(search_config)
        self._generation = _search_generation
        from src.config import Config as RuntimeConfig
        self._config = search_config
        self._uses_runtime = search_config is not None and RuntimeConfig._instance is search_config
        if coding_plan_search_provider == "volc":
            if search_config is not None and search_config.coding_plan_search_provider == "volc" and search_config.has_search_capability_enabled():
                self._providers.append(VolcSearchProvider(search_config))
        elif coding_plan_search_provider == "zhipu":
            if not zhipu_api_key:
                raise ValueError("CODING_PLAN_SEARCH_PROVIDER=zhipu requires LLM_ZHIPU_API_KEY")
            self._providers.append(ZhipuSearchProvider([zhipu_api_key]))
        elif coding_plan_search_provider != "minimax":
            raise ValueError("CODING_PLAN_SEARCH_PROVIDER must be minimax or zhipu or volc")
        elif minimax_keys:
            self._providers.append(MiniMaxSearchProvider(minimax_keys))
            logger.info(f"已配置 MiniMax 搜索，共 {len(minimax_keys)} 个 API Key")

        for provider in self._providers:
            provider.authorized = self._active

        if not self._providers:
            logger.warning("未配置网页搜索能力，新闻搜索功能将不可用")

        # In-memory search result cache: {cache_key: (timestamp, SearchResponse)}
        self._cache: Dict[str, Tuple[float, "SearchResponse"]] = {}
        self._cache_lock = threading.RLock()
        self._cache_inflight: Dict[str, threading.Event] = {}
        # Default cache TTL in seconds (10 minutes)
        self._cache_ttl: int = 600
        logger.info(
            "新闻时效策略已启用: profile=%s, profile_days=%s, NEWS_MAX_AGE_DAYS=%s, effective_window=%s",
            self.news_strategy_profile,
            self.news_profile_days,
            self.news_max_age_days,
            self.news_window_days,
        )

    @staticmethod
    def _is_foreign_stock(stock_code: str) -> bool:
        """判断是否为港股或美股"""
        code = stock_code.strip()
        # 美股：1-5个大写字母，可能包含点（如 BRK.B）
        if SearchService._US_STOCK_RE.match(code):
            return True
        # 港股：带 hk 前缀或 5位纯数字
        lower = code.lower()
        if lower.startswith("hk"):
            return True
        if code.isdigit() and len(code) == 5:
            return True
        return False

    @classmethod
    def _contains_chinese_text(cls, value: Optional[str]) -> bool:
        """Return True when the input contains CJK characters."""
        return bool(value and cls._CHINESE_TEXT_RE.search(value))

    @classmethod
    def _is_us_stock(cls, stock_code: str) -> bool:
        """判断是否为美股/美股指数代码。"""
        code = (stock_code or "").strip().upper()
        return bool(cls._US_STOCK_RE.match(code) or is_us_index_code(code))

    @classmethod
    def _should_prefer_chinese_news(
        cls,
        stock_code: str,
        stock_name: str,
        focus_keywords: Optional[List[str]] = None,
    ) -> bool:
        """A 股或中文名称/关键词场景下优先中文资讯。

        Only returns True when there is a positive Chinese signal:
        Chinese characters in keywords/stock_name, or a 6-digit A-stock code.
        Avoids false positives for non-foreign but English contexts like
        ``stock_code="market", stock_name="US market"``.
        """
        if any(
            cls._contains_chinese_text(keyword) for keyword in (focus_keywords or [])
        ):
            return True
        if cls._contains_chinese_text(stock_name):
            return True
        # Positive A-stock identification: 6-digit numeric codes (e.g. 600519)
        code = (stock_code or "").strip()
        return code.isdigit() and len(code) == 6

    @classmethod
    def _is_chinese_news_result(cls, item: SearchResult) -> bool:
        """Heuristic check for Chinese-language news items."""
        return cls._contains_chinese_text(
            " ".join(filter(None, [item.title, item.snippet, item.source]))
        )

    @classmethod
    def _prioritize_news_language(
        cls,
        response: SearchResponse,
        *,
        prefer_chinese: bool,
    ) -> Tuple[SearchResponse, int]:
        """Reorder results by preferred language and return preferred-result count."""
        if not prefer_chinese or not response.success or not response.results:
            return response, 0

        chinese_results: List[SearchResult] = []
        other_results: List[SearchResult] = []
        for item in response.results:
            if cls._is_chinese_news_result(item):
                chinese_results.append(item)
            else:
                other_results.append(item)

        return (
            replace(response, results=chinese_results + other_results),
            len(chinese_results),
        )

    @classmethod
    def _is_better_preferred_news_response(
        cls,
        candidate: SearchResponse,
        *,
        candidate_preferred_count: int,
        best_response: Optional[SearchResponse],
        best_preferred_count: int,
    ) -> bool:
        """Prefer responses with more Chinese items, then more total items."""
        if best_response is None:
            return True
        if candidate_preferred_count != best_preferred_count:
            return candidate_preferred_count > best_preferred_count
        return len(candidate.results) > len(best_response.results)

    # A-share ETF code prefixes (Shanghai 51/52/56/58, Shenzhen 15/16/18)
    _A_ETF_PREFIXES = ("51", "52", "56", "58", "15", "16", "18")
    _ETF_NAME_KEYWORDS = (
        "ETF",
        "FUND",
        "TRUST",
        "INDEX",
        "TRACKER",
        "UNIT",
    )  # US/HK ETF name hints

    @staticmethod
    def is_index_or_etf(stock_code: str, stock_name: str) -> bool:
        """
        Judge if symbol is index-tracking ETF or market index.
        For such symbols, analysis focuses on index movement only, not issuer company risks.
        """
        code = (stock_code or "").strip().split(".")[0]
        if not code:
            return False
        # A-share ETF
        if (
            code.isdigit()
            and len(code) == 6
            and code.startswith(SearchService._A_ETF_PREFIXES)
        ):
            return True
        # US index (SPX, DJI, IXIC etc.)
        if is_us_index_code(code):
            return True
        # US/HK ETF: foreign symbol + name contains fund-like keywords
        if SearchService._is_foreign_stock(code):
            name_upper = (stock_name or "").upper()
            return any(kw in name_upper for kw in SearchService._ETF_NAME_KEYWORDS)
        return False

    @property
    def is_available(self) -> bool:
        """检查是否有可用的搜索引擎"""
        return self._active() and any(p.is_available for p in self._providers)

    def _active(self) -> bool:
        from src.config import Config as RuntimeConfig
        if self._config is None:
            return True
        config = RuntimeConfig._instance if self._uses_runtime else self._config
        if config is None or self._generation != _search_generation or search_policy_scope(config) != self._scope:
            return False
        run = current_research.get()
        return not run or not run.report_config or search_policy_scope(run.report_config) == self._scope

    def _cache_key(self, query: str, max_results: int, days: int) -> str:
        """Build a cache key from query parameters."""
        from hashlib import sha256
        return sha256(f"{query}|{max_results}|{days}".encode()).hexdigest()

    def _get_cached_locked(self, key: str) -> Optional["SearchResponse"]:
        if not self._active():
            return None
        entry = self._cache.get(key)
        if entry is None:
            return None
        ts, response = entry
        if time.time() - ts > self._cache_ttl:
            self._cache.pop(key, None)
            return None
        logger.debug(f"Search cache hit: {key[:60]}...")
        return response

    def _get_cached(self, key: str) -> Optional["SearchResponse"]:
        """Return cached SearchResponse if still valid, else None."""
        with self._cache_lock:
            return self._get_cached_locked(key)

    def _get_cached_or_reserve(
        self,
        key: str,
    ) -> Tuple[Optional["SearchResponse"], bool, Optional[threading.Event]]:
        with self._cache_lock:
            cached = self._get_cached_locked(key)
            if cached is not None:
                return cached, False, None

            event = self._cache_inflight.get(key)
            if event is None:
                event = threading.Event()
                self._cache_inflight[key] = event
                return None, True, event
            return None, False, event

    def _release_cache_fill(self, key: str, event: threading.Event) -> None:
        with self._cache_lock:
            current = self._cache_inflight.get(key)
            if current is event:
                self._cache_inflight.pop(key, None)
                event.set()

    def _wait_for_cached(
        self, key: str, event: threading.Event
    ) -> Optional["SearchResponse"]:
        run = current_research.get()
        from src.patches.eastmoney_patch import request_deadline
        limit = time.monotonic() + max(1.0, min(float(self._cache_ttl), 30.0))
        outer = request_deadline.get()
        if outer is not None:
            limit = min(limit, outer)
        while not event.is_set() and time.monotonic() < limit:
            if run is not None:
                run.check()
            event.wait(timeout=min(0.05, max(0.0, limit - time.monotonic())))
        return self._get_cached(key)

    def _put_cache(self, key: str, response: "SearchResponse") -> None:
        """Store a successful SearchResponse in cache."""
        run = current_research.get()
        if run is not None and (run.stop_reason or run.finalized or run.remaining() <= 0):
            return
        if not self._active():
            return
        with self._cache_lock:
            # Hard cap: evict oldest entries when cache exceeds limit
            _MAX_CACHE_SIZE = 500
            if len(self._cache) >= _MAX_CACHE_SIZE:
                now = time.time()
                # First pass: remove expired entries
                expired = [
                    k
                    for k, (ts, _) in self._cache.items()
                    if now - ts > self._cache_ttl
                ]
                for k in expired:
                    self._cache.pop(k, None)
                # Second pass: if still over limit, evict oldest entries (FIFO)
                if len(self._cache) >= _MAX_CACHE_SIZE:
                    excess = len(self._cache) - _MAX_CACHE_SIZE + 1
                    oldest = sorted(
                        self._cache.keys(), key=lambda k: self._cache[k][0]
                    )[:excess]
                    for k in oldest:
                        self._cache.pop(k, None)
            self._cache[key] = (time.time(), response)

    def _effective_news_window_days(self) -> int:
        """Resolve effective news window from strategy profile and global max-age."""
        return resolve_news_window_days(
            news_max_age_days=self.news_max_age_days,
            news_strategy_profile=self.news_strategy_profile,
        )

    @classmethod
    def _provider_request_size(cls, max_results: int) -> int:
        """Apply light overfetch before time filtering to avoid sparse outputs."""
        target = max(1, int(max_results))
        return max(
            target, min(target * cls.NEWS_OVERSAMPLE_FACTOR, cls.NEWS_OVERSAMPLE_MAX)
        )

    @staticmethod
    def _append_unique(values: List[str], value: Optional[str]) -> None:
        cleaned = (value or "").strip()
        if cleaned and cleaned not in values:
            values.append(cleaned)

    @classmethod
    def _stock_code_identity_terms(cls, stock_code: str) -> List[str]:
        """Return code/ticker variants that should count as strong identity hits."""
        raw = (stock_code or "").strip()
        if not raw:
            return []

        terms: List[str] = []
        upper = raw.upper()
        code_for_variants = upper
        if "." in upper:
            base, suffix = upper.rsplit(".", 1)
            if suffix == "HK" and base.isdigit() and 1 <= len(base) <= 5:
                code_for_variants = f"HK{base.zfill(5)}"
            elif (
                suffix in {"SH", "SZ", "SS", "BJ"} and base.isdigit() and len(base) == 6
            ):
                code_for_variants = base
            elif suffix == "US" and re.fullmatch(r"[A-Z]{1,5}", base):
                code_for_variants = base

        is_us_ticker = bool(cls._US_STOCK_RE.match(code_for_variants))
        if not is_us_ticker:
            cls._append_unique(terms, raw)
            cls._append_unique(terms, upper)
            if code_for_variants != upper:
                cls._append_unique(terms, code_for_variants)

        lower = code_for_variants.lower()
        hk_digits = ""
        if lower.startswith("hk"):
            hk_digits = re.sub(r"\D", "", code_for_variants)
        elif code_for_variants.isdigit() and len(code_for_variants) == 5:
            hk_digits = code_for_variants

        if hk_digits:
            padded = hk_digits.zfill(5)
            short = (
                str(int(hk_digits)) if hk_digits.isdigit() else hk_digits.lstrip("0")
            )
            cls._append_unique(terms, padded)
            cls._append_unique(terms, f"HK{padded}")
            cls._append_unique(terms, f"{padded}.HK")
            cls._append_unique(terms, f"{short}.HK")
            cls._append_unique(terms, f"HKEX:{short}")
            return terms

        if code_for_variants.isdigit() and len(code_for_variants) == 6:
            suffix = ".SH" if code_for_variants.startswith(("5", "6", "9")) else ".SZ"
            cls._append_unique(terms, f"{code_for_variants}{suffix}")
            return terms

        if cls._US_STOCK_RE.match(code_for_variants):
            cls._append_unique(terms, f"${code_for_variants}")
            cls._append_unique(terms, f"NASDAQ:{code_for_variants}")
            cls._append_unique(terms, f"NYSE:{code_for_variants}")
            if len(code_for_variants) > 1:
                cls._append_unique(terms, code_for_variants)
            return terms

        return terms

    @classmethod
    def _company_identity_terms(cls, stock_name: str) -> List[str]:
        """Return conservative company-name variants for relevance matching."""
        raw = (stock_name or "").strip()
        if not raw:
            return []

        terms: List[str] = []
        cls._append_unique(terms, raw)

        without_market_suffix = re.sub(r"[-－（(].*$", "", raw).strip()
        cls._append_unique(terms, without_market_suffix)

        if cls._contains_chinese_text(raw):
            cleaned = re.sub(
                r"(股份有限公司|有限责任公司|有限公司|控股集团|控股|集团|股份|公司)$",
                "",
                without_market_suffix,
            ).strip()
            if len(cleaned) >= 4:
                cls._append_unique(terms, cleaned)
        else:
            cleaned = re.sub(
                r"\b(incorporated|inc|corporation|corp|company|co|plc|ltd|limited|holdings?)\.?$",
                "",
                without_market_suffix,
                flags=re.IGNORECASE,
            ).strip()
            if len(cleaned) >= 3:
                cls._append_unique(terms, cleaned)

        return terms

    @classmethod
    def _contains_identity_term(cls, text: str, term: str) -> bool:
        if not text or not term:
            return False

        if cls._contains_chinese_text(term):
            start = 0
            while True:
                index = text.find(term, start)
                if index < 0:
                    return False
                next_char = text[index + len(term) : index + len(term) + 1]
                if next_char not in {"镇", "村", "县"}:
                    return True
                start = index + len(term)

        lower_text = text.lower()
        lower_term = term.lower()
        if lower_term.startswith("$"):
            return lower_term in lower_text

        pattern = r"(?<![A-Za-z0-9])" + re.escape(lower_term) + r"(?![A-Za-z0-9])"
        return bool(re.search(pattern, lower_text))

    @classmethod
    def _contains_stock_code_identity_term(cls, text: str, term: str) -> bool:
        if not text or not term:
            return False

        if (
            cls._US_STOCK_RE.match(term)
            and term.upper() == term
            and not term.startswith("$")
        ):
            ticker_pattern = f"(?:{re.escape(term)}|{re.escape(term.lower())})"
            pattern = (
                r"(?<![A-Za-z0-9$:.])"
                + ticker_pattern
                + r"(?=$|[^A-Za-z0-9.]|\.(?:US|us|O|o|N|n|NYSE|nyse|NASDAQ|nasdaq|AMEX|amex)\b)"
            )
            return bool(re.search(pattern, text))

        return cls._contains_identity_term(text, term)

    @classmethod
    def _contains_any_news_term(cls, text: str, terms: Tuple[str, ...]) -> bool:
        lower = (text or "").lower()
        return any(term.lower() in lower for term in terms)

    @classmethod
    def _contains_any_low_quality_news_term(
        cls, text: str, terms: Tuple[str, ...]
    ) -> bool:
        lower = (text or "").lower()
        if not lower:
            return False

        for term in terms:
            normalized_term = term.lower()
            if not normalized_term:
                continue
            if normalized_term.isascii() and re.search(r"[a-z0-9]", normalized_term):
                pattern = (
                    r"(?<![A-Za-z0-9])"
                    + re.escape(normalized_term)
                    + r"(?![A-Za-z0-9])"
                )
                if re.search(pattern, lower):
                    return True
                continue
            if normalized_term in lower:
                return True
        return False

    @staticmethod
    def _candidate_hostname(value: Any) -> str:
        raw = str(value or "").strip().lower()
        if not raw or re.search(r"\s", raw):
            return ""

        parse_value = (
            raw
            if re.match(r"^[a-z][a-z0-9+.-]*://", raw) or raw.startswith("//")
            else f"//{raw}"
        )
        return (urlparse(parse_value).hostname or "").rstrip(".")

    @staticmethod
    def _source_resembles_hostname(value: Any) -> bool:
        raw = str(value or "").strip().lower()
        if not raw or re.search(r"\s", raw):
            return False
        if re.match(r"^[a-z][a-z0-9+.-]*://", raw) or raw.startswith("//"):
            return True
        return bool(re.search(r"\.[a-z0-9-]{2,}(?::\d+)?/?$", raw))

    @classmethod
    def _is_trusted_official_news_source(cls, item: SearchResult) -> bool:
        """Only trust official exemptions from trusted hosts; fallback to labels only when URL host is absent."""
        url_host = cls._candidate_hostname(item.url)
        source_label = str(item.source or "").strip().lower()
        source_host = (
            cls._candidate_hostname(item.source)
            if cls._source_resembles_hostname(item.source)
            else ""
        )

        if url_host:
            # 有 URL 时以 URL 主机为准，避免 source label/host 伪装的官方放行。
            return any(
                url_host == official_host or url_host.endswith(f".{official_host}")
                for official_host in cls._OFFICIAL_SOURCE_HOSTS
            )

        if source_host:
            return any(
                source_host == official_host
                or source_host.endswith(f".{official_host}")
                for official_host in cls._OFFICIAL_SOURCE_HOSTS
            )

        return source_label in cls._OFFICIAL_SOURCE_LABELS

    @classmethod
    def _has_low_quality_news_page_signal(cls, item: SearchResult) -> bool:
        """Detect app/download/listing pages without relying on a domain blocklist."""
        content_text = " ".join(filter(None, [item.title, item.snippet])).lower()
        parsed_url = urlparse(item.url or "")
        url_surface = unquote(
            " ".join(
                filter(None, [parsed_url.netloc, parsed_url.path, parsed_url.query])
            )
        ).lower()

        has_app_context = cls._contains_any_low_quality_news_term(
            content_text,
            cls._LOW_QUALITY_APP_CONTEXT_TERMS,
        )
        has_app_metadata = cls._contains_any_low_quality_news_term(
            content_text,
            cls._LOW_QUALITY_APP_METADATA_TERMS,
        )
        has_download_action = cls._contains_any_low_quality_news_term(
            content_text,
            cls._LOW_QUALITY_DOWNLOAD_ACTION_TERMS,
        )
        has_download_intent = cls._contains_any_low_quality_news_term(
            content_text,
            cls._LOW_QUALITY_DOWNLOAD_INTENT_TERMS,
        )
        has_app_page_detail = cls._contains_any_low_quality_news_term(
            content_text,
            cls._LOW_QUALITY_APP_PAGE_DETAIL_TERMS,
        )
        has_file_size = bool(cls._LOW_QUALITY_FILE_SIZE_RE.search(content_text))
        has_rating = bool(cls._LOW_QUALITY_RATING_RE.search(content_text))
        has_url_signal = bool(cls._LOW_QUALITY_URL_RE.search(url_surface))
        has_business_app_metric = bool(cls._BUSINESS_APP_METRIC_RE.search(content_text))
        has_app_listing_detail = (
            has_file_size
            or has_rating
            or cls._contains_any_low_quality_news_term(
                content_text,
                (
                    "版本",
                    "适用年龄",
                    "开发者",
                    "应用商店",
                    "安卓版",
                    "苹果版",
                    "官方版",
                    "最新版",
                    "version",
                    "developer",
                    "package",
                ),
            )
        )
        has_strong_app_page_evidence = has_app_listing_detail and (
            has_url_signal
            or has_download_intent
            or (has_download_action and has_app_metadata)
        )
        has_business_app_metric_only = (
            has_business_app_metric and not has_strong_app_page_evidence
        )
        has_app_listing_context = (
            not has_business_app_metric_only
            and has_app_context
            and has_app_metadata
            and (has_download_action or has_download_intent)
            and (has_file_size or has_rating)
        )
        has_content_download_page = not has_business_app_metric_only and (
            (
                has_download_intent
                and (has_app_page_detail or has_file_size or has_rating)
            )
            or (has_download_action and (has_app_metadata or has_file_size))
        )
        has_url_backed_download_page = (
            not has_business_app_metric_only
            and has_url_signal
            and (
                has_file_size
                or has_download_intent
                or (has_download_action and has_app_metadata)
                or (has_app_metadata and has_rating)
            )
        )

        return (
            has_content_download_page
            or has_app_listing_context
            or has_url_backed_download_page
        )

    @classmethod
    def _has_adult_service_spam_news_page_signal(cls, item: SearchResult) -> bool:
        """Detect adult-service spam by content signals instead of domain names."""
        combined_text = " ".join(
            filter(None, [item.title, item.snippet, item.source, item.url])
        ).lower()

        if cls._contains_any_news_term(
            combined_text,
            cls._ADULT_SERVICE_SPAM_STRONG_TERMS,
        ):
            return True
        has_contact_signal = bool(
            cls._ADULT_SERVICE_SPAM_CONTACT_RE.search(combined_text)
        )
        has_remediation_context = cls._contains_any_news_term(
            combined_text,
            cls._ADULT_SERVICE_REMEDIATION_TERMS,
        )
        if has_remediation_context and not has_contact_signal:
            return False

        if "外围" in combined_text and cls._contains_any_news_term(
            combined_text,
            ("上门", "同城", "约炮", "援交", "包夜", "大保健", "推油", "小姐", "技师"),
        ):
            return True

        context_hits = sum(
            1
            for term in cls._ADULT_SERVICE_SPAM_CONTEXT_TERMS
            if term.lower() in combined_text
        )
        has_service_anchor = cls._contains_any_news_term(
            combined_text,
            ("小姐", "按摩", "足浴", "桑拿", "会所", "技师"),
        )
        has_adult_specific_anchor = cls._contains_any_news_term(
            combined_text,
            (
                "小姐",
                "约炮",
                "援交",
                "楼凤",
                "外围",
                "包夜",
                "大保健",
                "莞式",
                "推油",
                "成人",
                "色情",
            ),
        )
        if has_contact_signal:
            return has_adult_specific_anchor and cls._contains_any_news_term(
                combined_text,
                cls._ADULT_SERVICE_SPAM_CONTACT_CONTEXT_TERMS,
            )
        has_solicitation_signal = cls._contains_any_news_term(
            combined_text,
            cls._ADULT_SERVICE_SOLICITATION_TERMS,
        )
        has_ambiguous_adult_phrase = cls._contains_any_news_term(
            combined_text,
            cls._ADULT_SERVICE_SPAM_AMBIGUOUS_TERMS,
        )
        if has_ambiguous_adult_phrase:
            return has_service_anchor and has_solicitation_signal

        return (
            has_adult_specific_anchor
            and has_service_anchor
            and has_solicitation_signal
            and context_hits >= 3
        )

    @classmethod
    def _score_news_relevance(
        cls,
        item: SearchResult,
        *,
        stock_code: str,
        stock_name: str,
    ) -> SearchResult:
        """Attach conservative, explainable relevance metadata to one news item."""
        title = item.title or ""
        snippet = item.snippet or ""
        url = item.url or ""
        source = item.source or ""
        full_text = " ".join([title, snippet, url, source])

        score = 0
        direct_signal = 0
        reasons: List[str] = []
        has_stock_code_signal = False
        has_unambiguous_company_signal = False
        has_ambiguous_company_signal = False

        def add_reason(reason: str) -> None:
            if reason not in reasons and len(reasons) < 5:
                reasons.append(reason)

        for term in cls._stock_code_identity_terms(stock_code):
            if cls._contains_stock_code_identity_term(title, term):
                score += 55
                direct_signal += 55
                has_stock_code_signal = True
                add_reason(f"标题命中股票代码 {term}")
                break
        else:
            for term in cls._stock_code_identity_terms(stock_code):
                if cls._contains_stock_code_identity_term(snippet, term):
                    score += 34
                    direct_signal += 34
                    has_stock_code_signal = True
                    add_reason(f"摘要命中股票代码 {term}")
                    break
            else:
                for term in cls._stock_code_identity_terms(stock_code):
                    if cls._contains_stock_code_identity_term(url, term):
                        score += 18
                        direct_signal += 18
                        has_stock_code_signal = True
                        add_reason(f"链接命中股票代码 {term}")
                        break

        for term in cls._company_identity_terms(stock_name):
            ambiguous_en = (
                not cls._contains_chinese_text(term)
                and term.lower() in cls._AMBIGUOUS_EN_COMPANY_NAMES
            )
            title_score = 26 if ambiguous_en else 45
            snippet_score = 16 if ambiguous_en else 28
            if cls._contains_identity_term(title, term):
                score += title_score
                direct_signal += title_score
                if ambiguous_en:
                    has_ambiguous_company_signal = True
                else:
                    has_unambiguous_company_signal = True
                add_reason(f"标题命中公司名 {term}")
                break
            if cls._contains_identity_term(snippet, term):
                score += snippet_score
                direct_signal += snippet_score
                if ambiguous_en:
                    has_ambiguous_company_signal = True
                else:
                    has_unambiguous_company_signal = True
                add_reason(f"摘要命中公司名 {term}")
                break

        has_company_event = cls._contains_any_news_term(
            full_text, cls._COMPANY_EVENT_TERMS
        )
        if has_company_event and direct_signal > 0:
            score += 12
            ambiguous_name_only = (
                has_ambiguous_company_signal
                and not has_stock_code_signal
                and not has_unambiguous_company_signal
            )
            has_confirming_event = cls._contains_any_news_term(
                full_text,
                cls._AMBIGUOUS_EN_CONFIRMING_EVENT_TERMS,
            )
            if not ambiguous_name_only or has_confirming_event:
                direct_signal += 12
            add_reason("命中公告/财报/交易等公司事件词")

        if cls._is_trusted_official_news_source(item):
            score += 8
            add_reason("来源接近公告或交易所渠道")

        has_sector_signal = cls._contains_any_news_term(
            full_text, cls._SECTOR_NEWS_TERMS
        )
        has_macro_signal = cls._contains_any_news_term(full_text, cls._MACRO_NEWS_TERMS)

        if direct_signal >= 38:
            category = cls._DIRECT_NEWS_CATEGORY
        elif has_macro_signal and not direct_signal:
            category = cls._MACRO_NEWS_CATEGORY
            score = max(0, score - 12)
            add_reason("未命中目标公司身份，归为宏观/市场新闻")
        else:
            category = cls._SECTOR_NEWS_CATEGORY
            if has_sector_signal:
                score += 6
                add_reason("仅命中行业或板块背景")
            else:
                add_reason("未命中股票代码或公司全称，降级为背景新闻")

        score = max(0, min(100, score))
        return SearchResult(
            title=item.title,
            snippet=item.snippet,
            url=item.url,
            source=item.source,
            published_date=item.published_date,
            relevance_score=score,
            relevance_category=category,
            relevance_reasons=reasons,
        )

    @classmethod
    def _rank_news_response(
        cls,
        response: SearchResponse,
        *,
        stock_code: str,
        stock_name: str,
        prefer_chinese: bool,
        max_results: int,
        log_scope: str,
    ) -> SearchResponse:
        """Score and sort news so direct company items are not crowded out."""
        if not response.success or not response.results:
            return response

        scored_results = [
            cls._score_news_relevance(
                item, stock_code=stock_code, stock_name=stock_name
            )
            for item in response.results
        ]

        indexed_results = list(enumerate(scored_results))

        def sort_key(entry: Tuple[int, SearchResult]) -> Tuple[int, int, int, int]:
            index, result = entry
            category = result.relevance_category or cls._SECTOR_NEWS_CATEGORY
            category_rank = cls._NEWS_CATEGORY_PRIORITY.get(category, 9)
            language_rank = (
                0 if prefer_chinese and cls._is_chinese_news_result(result) else 1
            )
            if not prefer_chinese:
                language_rank = 0
            score = result.relevance_score or 0
            return (category_rank, language_rank, -score, index)

        ranked_results = [result for _, result in sorted(indexed_results, key=sort_key)]
        limited_results = ranked_results[:max_results]
        category_counts = {
            cls._DIRECT_NEWS_CATEGORY: 0,
            cls._SECTOR_NEWS_CATEGORY: 0,
            cls._MACRO_NEWS_CATEGORY: 0,
        }
        for result in limited_results:
            if result.relevance_category in category_counts:
                category_counts[result.relevance_category] += 1
        if limited_results:
            top = limited_results[0]
            logger.info(
                "[新闻相关度] %s: direct=%s, sector=%s, macro=%s, top_score=%s, top_category=%s, reasons=%s",
                log_scope,
                category_counts[cls._DIRECT_NEWS_CATEGORY],
                category_counts[cls._SECTOR_NEWS_CATEGORY],
                category_counts[cls._MACRO_NEWS_CATEGORY],
                top.relevance_score,
                top.relevance_category,
                "；".join(top.relevance_reasons or []),
            )

        return replace(response, results=limited_results)

    @classmethod
    def _filter_ranked_news_for_context(
        cls,
        response: SearchResponse,
        *,
        log_scope: str,
    ) -> SearchResponse:
        """Drop obvious non-news pages and zero-relevance fillers from ranked results."""
        if not response.success or not response.results:
            return response

        candidates: List[SearchResult] = []
        dropped_low_quality = 0
        dropped_adult_spam = 0
        dropped_zero_relevance = 0

        for item in response.results:
            is_official_source = cls._is_trusted_official_news_source(item)
            if not is_official_source and cls._has_low_quality_news_page_signal(item):
                dropped_low_quality += 1
                continue
            if not is_official_source and cls._has_adult_service_spam_news_page_signal(
                item
            ):
                dropped_adult_spam += 1
                continue
            candidates.append(item)

        meaningful_candidates = [
            item
            for item in candidates
            if item.relevance_category == cls._DIRECT_NEWS_CATEGORY
            or (item.relevance_score or 0) > 0
        ]
        if meaningful_candidates:
            dropped_zero_relevance = len(candidates) - len(meaningful_candidates)
            filtered_results = meaningful_candidates
        else:
            filtered_results = candidates

        if dropped_low_quality or dropped_adult_spam or dropped_zero_relevance:
            logger.info(
                "[新闻准入] %s: provider=%s, total=%s, kept=%s, "
                "drop_low_quality=%s, drop_adult_spam=%s, drop_zero_relevance=%s",
                log_scope,
                response.provider,
                len(response.results),
                len(filtered_results),
                dropped_low_quality,
                dropped_adult_spam,
                dropped_zero_relevance,
            )

        return replace(response, results=filtered_results)

    @classmethod
    def _news_relevance_stats(
        cls,
        response: SearchResponse,
        *,
        prefer_chinese: bool,
    ) -> Dict[str, int]:
        results = response.results if response and response.results else []
        return {
            "direct_count": sum(
                1
                for item in results
                if item.relevance_category == cls._DIRECT_NEWS_CATEGORY
            ),
            "preferred_direct_count": sum(
                1
                for item in results
                if (
                    prefer_chinese
                    and item.relevance_category == cls._DIRECT_NEWS_CATEGORY
                    and cls._is_chinese_news_result(item)
                )
            ),
            "preferred_count": sum(
                1
                for item in results
                if prefer_chinese and cls._is_chinese_news_result(item)
            ),
            "max_score": max(
                (item.relevance_score or 0 for item in results), default=0
            ),
            "result_count": len(results),
        }

    @classmethod
    def _is_better_ranked_news_response(
        cls,
        candidate: SearchResponse,
        *,
        candidate_stats: Dict[str, int],
        best_response: Optional[SearchResponse],
        best_stats: Optional[Dict[str, int]],
        prefer_chinese: bool,
    ) -> bool:
        if best_response is None or best_stats is None:
            return True
        if candidate_stats["direct_count"] != best_stats["direct_count"]:
            return candidate_stats["direct_count"] > best_stats["direct_count"]
        if (
            prefer_chinese
            and candidate_stats["preferred_direct_count"]
            != best_stats["preferred_direct_count"]
        ):
            return (
                candidate_stats["preferred_direct_count"]
                > best_stats["preferred_direct_count"]
            )
        if (
            prefer_chinese
            and candidate_stats["preferred_count"] != best_stats["preferred_count"]
        ):
            return candidate_stats["preferred_count"] > best_stats["preferred_count"]
        if candidate_stats["max_score"] != best_stats["max_score"]:
            return candidate_stats["max_score"] > best_stats["max_score"]
        return candidate_stats["result_count"] > best_stats["result_count"]

    @staticmethod
    def _parse_relative_news_date(text: str, now: datetime) -> Optional[date]:
        """Parse common Chinese/English relative-time strings."""
        raw = (text or "").strip()
        if not raw:
            return None

        lower = raw.lower()
        if raw in {"今天", "今日", "刚刚"} or lower in {"today", "just now", "now"}:
            return now.date()
        if raw == "昨天" or lower == "yesterday":
            return (now - timedelta(days=1)).date()
        if raw == "前天":
            return (now - timedelta(days=2)).date()

        zh = re.match(r"^\s*(\d+)\s*(分钟|小时|天|周|个月|月|年)\s*前\s*$", raw)
        if zh:
            amount = int(zh.group(1))
            unit = zh.group(2)
            if unit == "分钟":
                return (now - timedelta(minutes=amount)).date()
            if unit == "小时":
                return (now - timedelta(hours=amount)).date()
            if unit == "天":
                return (now - timedelta(days=amount)).date()
            if unit == "周":
                return (now - timedelta(weeks=amount)).date()
            if unit in {"个月", "月"}:
                return (now - timedelta(days=amount * 30)).date()
            if unit == "年":
                return (now - timedelta(days=amount * 365)).date()

        en = re.match(
            r"^\s*(\d+)\s*(minute|minutes|min|mins|hour|hours|day|days|week|weeks|month|months|year|years)\s*ago\s*$",
            lower,
        )
        if en:
            amount = int(en.group(1))
            unit = en.group(2)
            if unit in {"minute", "minutes", "min", "mins"}:
                return (now - timedelta(minutes=amount)).date()
            if unit in {"hour", "hours"}:
                return (now - timedelta(hours=amount)).date()
            if unit in {"day", "days"}:
                return (now - timedelta(days=amount)).date()
            if unit in {"week", "weeks"}:
                return (now - timedelta(weeks=amount)).date()
            if unit in {"month", "months"}:
                return (now - timedelta(days=amount * 30)).date()
            if unit in {"year", "years"}:
                return (now - timedelta(days=amount * 365)).date()

        return None

    @classmethod
    def _normalize_news_publish_date(cls, value: Any) -> Optional[date]:
        """Normalize provider date value into a date object."""
        if value is None:
            return None
        if isinstance(value, datetime):
            if value.tzinfo is not None:
                local_tz = datetime.now().astimezone().tzinfo or timezone.utc
                return value.astimezone(local_tz).date()
            return value.date()
        if isinstance(value, date):
            return value

        text = str(value).strip()
        if not text:
            return None
        now = datetime.now()
        local_tz = now.astimezone().tzinfo or timezone.utc

        try:
            relative_date = cls._parse_relative_news_date(text, now)
        except (OverflowError, ValueError):
            return None
        if relative_date:
            return relative_date

        # Unix timestamp fallback
        if text.isdigit() and len(text) in (10, 13):
            try:
                ts = int(text[:10]) if len(text) == 13 else int(text)
                # Provider timestamps are typically UTC epoch seconds.
                # Normalize to local date to keep window checks aligned with local "today".
                return (
                    datetime.fromtimestamp(ts, tz=timezone.utc)
                    .astimezone(local_tz)
                    .date()
                )
            except (OSError, OverflowError, ValueError):
                pass

        iso_candidate = text.replace("Z", "+00:00")
        try:
            parsed_iso = datetime.fromisoformat(iso_candidate)
            if parsed_iso.tzinfo is not None:
                return parsed_iso.astimezone(local_tz).date()
            return parsed_iso.date()
        except ValueError:
            pass

        normalized = re.sub(r"(\d+)(st|nd|rd|th)", r"\1", text, flags=re.IGNORECASE)

        try:
            parsed_rfc = parsedate_to_datetime(normalized)
            if parsed_rfc:
                if parsed_rfc.tzinfo is not None:
                    return parsed_rfc.astimezone(local_tz).date()
                return parsed_rfc.date()
        except (TypeError, ValueError):
            pass

        zh_match = re.search(
            r"(\d{4})\s*[年/\-.]\s*(\d{1,2})\s*[月/\-.]\s*(\d{1,2})\s*日?", text
        )
        if zh_match:
            try:
                return date(
                    int(zh_match.group(1)),
                    int(zh_match.group(2)),
                    int(zh_match.group(3)),
                )
            except ValueError:
                pass

        for fmt in (
            "%Y-%m-%d %H:%M:%S",
            "%Y-%m-%d %H:%M",
            "%Y-%m-%d",
            "%Y/%m/%d %H:%M:%S",
            "%Y/%m/%d %H:%M",
            "%Y/%m/%d",
            "%Y.%m.%d %H:%M:%S",
            "%Y.%m.%d %H:%M",
            "%Y.%m.%d",
            "%Y%m%d",
            "%b %d, %Y",
            "%B %d, %Y",
            "%d %b %Y",
            "%d %B %Y",
            "%a, %d %b %Y %H:%M:%S %z",
        ):
            try:
                parsed_dt = datetime.strptime(normalized, fmt)
                if parsed_dt.tzinfo is not None:
                    return parsed_dt.astimezone(local_tz).date()
                return parsed_dt.date()
            except ValueError:
                continue

        return None

    def _verify_publication_dates(
        self, response: SearchResponse, probes: list[float],
    ) -> SearchResponse:
        """每次个股或综合搜索共享两篇、三秒上限。只用文章明确声明的发布日期。"""
        if not self.verify_source_dates or not response.success or not response.results:
            return response
        from src.services.sector_analysis_service import BudgetExhausted, ReportBudget, _probe_article_date_evidence
        from src.services.sector_research import qualifies_article_declared_date, validate_public_http_url
        from src.patches.eastmoney_patch import request_deadline

        run = current_research.get()
        checked = []
        for item in response.results:
            if not validate_public_http_url(item.url)[0]:
                continue
            published = self._normalize_news_publish_date(item.published_date)
            if len(probes) < 2 and _article_allowed(item.url) and not published:
                if run:
                    run.check()
                now = time.monotonic()
                stop = (probes[0] if probes else now) + 3.0
                outer = request_deadline.get()
                if outer is not None:
                    stop = min(stop, outer)
                if run:
                    stop = min(stop, run.deadline)
                if stop > now:
                    probes.append(now)
                    budget = ReportBudget(stop - now, cancel_check=run.check if run else None)
                    try:
                        evidence, failure, _ = _probe_article_date_evidence(item.url, budget, allow_url=_article_allowed)
                        if not failure and not budget.fetch_expired():
                            declared, _ = qualifies_article_declared_date(evidence, date.min, datetime.now().date())
                            if declared is not None:
                                item = replace(item, published_date=declared.isoformat())
                    except BudgetExhausted:
                        pass
            checked.append(item)
        return replace(response, results=checked)

    @staticmethod
    def _dedup_title_key(title: Any) -> str:
        text = unicodedata.normalize("NFKC", str(title or "")).strip().casefold()
        text = text.replace("−", "-").replace("﹣", "-").replace("－", "-")
        text = re.sub(r"([+-])\s+(?=\d|\.\d)", r"\1", text)
        text = re.sub(r"(?<!\d)\.(?=\d)", "0.", text)
        if not text:
            return ""
        compact: List[str] = []
        for index, char in enumerate(text):
            if char.isalnum() or "\u4e00" <= char <= "\u9fff" or char in "%↑↓▲▼":
                compact.append(char)
                continue
            if char in "+-" and (
                (index > 0 and text[index - 1].isdigit())
                or (index + 1 < len(text) and text[index + 1].isdigit())
            ):
                compact.append(char)
                continue
            if char == "." and index > 0 and index + 1 < len(text):
                if text[index - 1].isdigit() and text[index + 1].isdigit():
                    compact.append(char)
        return "".join(compact) or text

    def _deduplicate_news_response(
        self,
        response: SearchResponse,
        *,
        max_results: int,
    ) -> SearchResponse:
        """Collapse equivalent titles without letting a weak copy win.

        This is intentionally applied after freshness filtering and, where
        possible, after relevance/admission filtering.  The provider result
        order is not a quality signal: an undated download page can precede a
        dated exchange announcement with the same title.
        """
        if not response.success or not response.results:
            return response

        selected: List[SearchResult] = []
        selected_indexes: Dict[str, Dict[Optional[date], int]] = {}
        for item in response.results:
            key = self._dedup_title_key(item.title)
            if not key:
                selected.append(item)
                continue

            current_date = self._normalize_news_publish_date(item.published_date)
            editions = selected_indexes.setdefault(key, {})
            if current_date is None and editions and None not in editions:
                # An undated copy cannot erase a dated edition.
                continue
            previous_date = current_date if current_date in editions else None
            previous_index = editions.get(previous_date)
            if previous_index is None:
                editions[current_date] = len(selected)
                selected.append(item)
                continue

            previous = selected[previous_index]
            previous_official = self._is_trusted_official_news_source(previous)
            current_official = self._is_trusted_official_news_source(item)
            previous_bad = (
                self._has_low_quality_news_page_signal(previous)
                or self._has_adult_service_spam_news_page_signal(previous)
            )
            current_bad = (
                self._has_low_quality_news_page_signal(item)
                or self._has_adult_service_spam_news_page_signal(item)
            )
            previous_score = previous.relevance_score or 0
            current_score = item.relevance_score or 0
            if current_bad != previous_bad:
                current_wins = not current_bad
            elif previous.relevance_category != item.relevance_category and self._DIRECT_NEWS_CATEGORY in (
                previous.relevance_category, item.relevance_category,
            ):
                current_wins = item.relevance_category == self._DIRECT_NEWS_CATEGORY
            elif previous_date is None and current_date is not None:
                current_wins = not current_bad
            else:
                current_wins = (
                    (not previous_official and current_official)
                    or (
                        previous_score == 0
                        and current_score > 0
                        and not current_bad
                    )
                )
            if current_wins:
                selected[previous_index] = item
                if previous_date != current_date:
                    del editions[previous_date]
                    editions[current_date] = previous_index

        if len(selected) != len(response.results):
            response = replace(response, results=selected)
        return self._limit_search_response(response, max_results=max_results)

    @staticmethod
    def _limit_search_response(response: SearchResponse, *, max_results: int) -> SearchResponse:
        if not response.success or len(response.results) <= max_results:
            return response
        return replace(response, results=response.results[:max_results])

    def _filter_news_response(
        self,
        response: SearchResponse,
        *,
        search_days: int,
        max_results: int,
        log_scope: str,
        keep_unknown: bool = False,
        deduplicate: bool = True,
    ) -> SearchResponse:
        """Hard-filter results by published_date recency and normalize date strings."""
        if not response.success or not response.results:
            return response

        today = datetime.now().date()
        earliest = today - timedelta(days=max(0, int(search_days) - 1))
        latest = today + timedelta(days=self.FUTURE_TOLERANCE_DAYS)

        filtered: List[SearchResult] = []
        dropped_unknown = 0
        dropped_old = 0
        dropped_future = 0

        for item in response.results:
            published = self._normalize_news_publish_date(item.published_date)
            if published is None:
                if keep_unknown:
                    filtered.append(
                        SearchResult(
                            title=item.title,
                            snippet=item.snippet,
                            url=item.url,
                            source=item.source,
                            published_date=item.published_date,
                            relevance_score=item.relevance_score,
                            relevance_category=item.relevance_category,
                            relevance_reasons=item.relevance_reasons,
                        )
                    )
                    continue
                dropped_unknown += 1
                continue
            if published < earliest:
                dropped_old += 1
                continue
            if published > latest:
                dropped_future += 1
                continue

            filtered.append(
                SearchResult(
                    title=item.title,
                    snippet=item.snippet,
                    url=item.url,
                    source=item.source,
                    published_date=published.isoformat(),
                    relevance_score=item.relevance_score,
                    relevance_category=item.relevance_category,
                    relevance_reasons=item.relevance_reasons,
                )
            )

        if dropped_unknown or dropped_old or dropped_future:
            logger.info(
                "[新闻过滤] %s: provider=%s, total=%s, kept=%s, drop_unknown=%s, drop_old=%s, drop_future=%s, window=[%s,%s]",
                log_scope,
                response.provider,
                len(response.results),
                len(filtered),
                dropped_unknown,
                dropped_old,
                dropped_future,
                earliest.isoformat(),
                latest.isoformat(),
            )

        result = replace(response, results=filtered)
        if deduplicate:
            return self._deduplicate_news_response(result, max_results=max_results)
        return result

    def _normalize_and_limit_response(
        self, response: SearchResponse, *, max_results: int, deduplicate: bool = True,
    ) -> SearchResponse:
        if not response.success or not response.results:
            return response
        normalized = []
        for item in response.results:
            parsed = self._normalize_news_publish_date(item.published_date)
            normalized.append(replace(item, published_date=parsed.isoformat() if parsed else item.published_date))
        result = replace(response, results=normalized)
        if deduplicate:
            return self._deduplicate_news_response(result, max_results=max_results)
        return result

    @staticmethod
    def _elapsed_ms(started_at: float) -> int:
        return max(0, int((time.monotonic() - started_at) * 1000))

    @staticmethod
    def _record_news_search_run(
        *,
        provider: str,
        operation: str,
        success: bool,
        latency_ms: Optional[int] = None,
        record_count: Optional[int] = None,
        cache_hit: Optional[bool] = None,
        error_type: Optional[str] = None,
        error_message: Optional[Any] = None,
    ) -> None:
        # issue #173 三次复审：诊断快照与 run-flow 事件是持久化/公开面，
        # 错误只收稳定类别或本地安全短语——供应商原始文本（appid/token）
        # 在这里折叠为类别码，不在各消费面逐个 regex 补救。
        safe_error_message = error_message
        if error_message is not None:
            if isinstance(error_message, BaseException):
                from data_provider.cross_source_validator import (
                    source_failure_reason,
                )

                safe_error_message = source_failure_reason(error_message)
            else:
                from src.services.report_input_status import (
                    normalize_error_category,
                )

                text = str(error_message)
                if text and normalize_error_category(text) == "provider_error":
                    # 非允许集合的自由文本（含本地长句）折叠为通用类别；
                    # 稳定码与本地安全短语原样保留。
                    safe_error_message = (
                        str(error_type) if error_type else "provider_error"
                    )
        record_provider_run(
            data_type="news_search",
            provider=provider,
            operation=operation,
            success=success,
            latency_ms=latency_ms,
            error_type=error_type,
            error_message=safe_error_message,
            cache_hit=cache_hit,
            record_count=record_count,
        )

    def search_stock_news(
        self,
        stock_code: str,
        stock_name: str,
        max_results: int = 5,
        focus_keywords: Optional[List[str]] = None,
    ) -> SearchResponse:
        """
        搜索股票相关新闻

        Args:
            stock_code: 股票代码
            stock_name: 股票名称
            max_results: 最大返回结果数
            focus_keywords: 重点关注的关键词列表

        Returns:
            SearchResponse 对象
        """
        if not self._active():
            return SearchResponse("", [], "None", False, "搜索配置已失效", error_category="invalid_configuration")
        # 策略窗口优先：ultra_short/short/medium/long = 1/3/7/30 天，
        # 并统一受 NEWS_MAX_AGE_DAYS 上限约束。
        search_days = self._effective_news_window_days()
        provider_max_results = self._provider_request_size(max_results)
        prefer_chinese = self._should_prefer_chinese_news(
            stock_code,
            stock_name,
            focus_keywords=focus_keywords,
        )

        # 构建搜索查询（优化搜索效果）
        is_foreign = self._is_foreign_stock(stock_code)
        if focus_keywords:
            # 如果提供了关键词，直接使用关键词作为查询
            query = " ".join(focus_keywords)
        elif prefer_chinese:
            query = f"{stock_name} {stock_code} 股票 最新消息"
        elif is_foreign:
            # 港股/美股使用英文搜索关键词
            query = f"{stock_name} {stock_code} stock latest news"
        else:
            # 默认主查询：股票名称 + 核心关键词
            query = f"{stock_name} {stock_code} 股票 最新消息"

        logger.info(
            (
                "搜索股票新闻: %s(%s), query='%s', 时间范围: 近%s天 "
                "(profile=%s, NEWS_MAX_AGE_DAYS=%s, prefer_chinese=%s), 目标条数=%s, provider请求条数=%s"
            ),
            stock_name,
            stock_code,
            query,
            search_days,
            self.news_strategy_profile,
            self.news_max_age_days,
            prefer_chinese,
            max_results,
            provider_max_results,
        )

        cache_key = self._cache_key(
            (
                f"{query}|target={stock_code}:{stock_name}|"
                f"news_pref={'zh' if prefer_chinese else 'default'}"
            ),
            max_results,
            search_days,
        )
        cached, cache_owner, cache_event = self._get_cached_or_reserve(cache_key)
        if cached is not None:
            logger.info(f"使用缓存搜索结果: {stock_name}({stock_code})")
            self._record_news_search_run(
                provider=cached.provider or "SearchCache",
                operation="search_stock_news_cache",
                success=bool(cached.success),
                latency_ms=0,
                record_count=len(cached.results or []),
                cache_hit=True,
                error_message=cached.error_message,
            )
            return cached

        if not cache_owner and cache_event is not None:
            cached = self._wait_for_cached(cache_key, cache_event)
            if cached is not None:
                logger.info(f"使用并发填充后的缓存搜索结果: {stock_name}({stock_code})")
                self._record_news_search_run(
                    provider=cached.provider or "SearchCache",
                    operation="search_stock_news_cache_wait",
                    success=bool(cached.success),
                    latency_ms=0,
                    record_count=len(cached.results or []),
                    cache_hit=True,
                    error_message=cached.error_message,
                )
                return cached
            cached, cache_owner, cache_event = self._get_cached_or_reserve(cache_key)
            if cached is not None:
                logger.info(f"使用等待后命中的缓存搜索结果: {stock_name}({stock_code})")
                self._record_news_search_run(
                    provider=cached.provider or "SearchCache",
                    operation="search_stock_news_cache_retry",
                    success=bool(cached.success),
                    latency_ms=0,
                    record_count=len(cached.results or []),
                    cache_hit=True,
                    error_message=cached.error_message,
                )
                return cached

        try:
            # 依次尝试各个搜索引擎（若过滤后为空，继续尝试下一引擎）
            rejected_rows = 0
            had_provider_success = False
            best_ranked_response: Optional[SearchResponse] = None
            best_ranked_stats: Optional[Dict[str, int]] = None
            # issue #173 复审：与综合情报同一套有界尝试证据
            news_attempts: List[Dict[str, Any]] = []
            probes: list[float] = []
            for provider in self._providers:
                if run := current_research.get():
                    run.check()
                if not provider.is_available:
                    continue

                search_kwargs: Dict[str, Any] = {}
                started_at = time.monotonic()
                try:
                    record_provider_run_started(
                        data_type="news_search",
                        provider=provider.name,
                        operation="search_stock_news",
                    )
                    response = provider.search(
                        query, provider_max_results, days=search_days, **search_kwargs
                    )
                except ResearchStopped:
                    raise
                except Exception as exc:
                    self._record_news_search_run(
                        provider=provider.name,
                        operation="search_stock_news",
                        success=False,
                        latency_ms=self._elapsed_ms(started_at),
                        error_type=type(exc).__name__,
                        error_message=exc,
                    )
                    raise
                response = self._verify_publication_dates(response, probes)
                filtered_response = self._filter_news_response(
                    response,
                    deduplicate=False,
                    search_days=search_days,
                    max_results=provider_max_results,
                    log_scope=f"{stock_code}:{provider.name}:stock_news",
                )
                had_provider_success = had_provider_success or bool(response.success)
                rejected_rows += response.malformed_rows
                news_attempts.extend(response.attempts[:-1])
                news_attempts.append(
                    {
                        "provider": str(response.provider),
                        "success": bool(response.success),
                        "result_count": len(filtered_response.results or []),
                        "error_category": (
                            None
                            if response.success
                            else str(response.error_category or "provider_error")
                        ),
                    }
                )

                if filtered_response.success and filtered_response.results:
                    language_response, _preferred_count = (
                        self._prioritize_news_language(
                            filtered_response,
                            prefer_chinese=prefer_chinese,
                        )
                    )
                    ranked_response = self._rank_news_response(
                        language_response,
                        stock_code=stock_code,
                        stock_name=stock_name,
                        prefer_chinese=prefer_chinese,
                        max_results=provider_max_results,
                        log_scope=f"{stock_code}:{provider.name}:stock_news",
                    )
                    admitted_response = self._filter_ranked_news_for_context(
                        ranked_response,
                        log_scope=f"{stock_code}:{provider.name}:stock_news",
                    )
                    limited_response = self._deduplicate_news_response(
                        admitted_response,
                        max_results=max_results,
                    )
                    admitted_count = len(limited_response.results or [])
                    if admitted_count and (run := current_research.get()):
                        run.retain("search_stock_news", {"results": [vars(item) for item in limited_response.results]})
                    self._record_news_search_run(
                        provider=response.provider,
                        operation="search_stock_news",
                        success=bool(
                            limited_response.success and limited_response.results
                        ),
                        latency_ms=self._elapsed_ms(started_at),
                        record_count=admitted_count,
                        error_type=None if admitted_count else "NoUsableNews",
                        error_message=None
                        if admitted_count
                        else (response.error_message or "过滤后无有效新闻"),
                    )
                    if not admitted_count:
                        logger.info(
                            "%s 搜索成功但准入过滤后无有效新闻，继续尝试下一引擎",
                            provider.name,
                        )
                        continue

                    stats = self._news_relevance_stats(
                        limited_response,
                        prefer_chinese=prefer_chinese,
                    )
                    if self._is_better_ranked_news_response(
                        limited_response,
                        candidate_stats=stats,
                        best_response=best_ranked_response,
                        best_stats=best_ranked_stats,
                        prefer_chinese=prefer_chinese,
                    ):
                        best_ranked_response = limited_response
                        best_ranked_stats = stats

                    if stats["direct_count"] > 0 and (
                        not prefer_chinese or stats["preferred_direct_count"] > 0
                    ):
                        logger.info(
                            "%s 搜索成功，识别到 %s 条直接个股新闻，优先返回",
                            provider.name,
                            stats["direct_count"],
                        )
                        # issue #173 二次复审：提前返回/写缓存前先挂尝试证据，
                        # 缓存命中回放才与直查同形。
                        limited_response.attempts = news_attempts
                        self._put_cache(cache_key, limited_response)
                        return limited_response

                    if prefer_chinese and stats["direct_count"] > 0:
                        logger.info(
                            "%s 搜索成功，识别到 %s 条直接个股新闻但缺少中文直接命中，继续尝试下一引擎",
                            provider.name,
                            stats["direct_count"],
                        )
                        continue

                    if prefer_chinese and stats["preferred_count"] >= max_results:
                        logger.info(
                            "%s 搜索成功，中文结果已满足目标条数但缺少直接个股命中，继续尝试下一引擎",
                            provider.name,
                        )
                        continue

                    if prefer_chinese and stats["preferred_count"] > 0:
                        logger.info(
                            "%s 搜索成功，识别到 %s/%s 条中文新闻但缺少直接个股命中，继续尝试下一引擎",
                            provider.name,
                            stats["preferred_count"],
                            len(limited_response.results),
                        )
                    else:
                        logger.info(
                            "%s 搜索成功但未识别直接个股新闻，继续尝试下一引擎",
                            provider.name,
                        )
                else:
                    filtered_count = (
                        len(filtered_response.results or [])
                        if filtered_response.success
                        else 0
                    )
                    self._record_news_search_run(
                        provider=response.provider,
                        operation="search_stock_news",
                        success=bool(
                            filtered_response.success and filtered_response.results
                        ),
                        latency_ms=self._elapsed_ms(started_at),
                        record_count=filtered_count,
                        error_type=None if filtered_count else "NoUsableNews",
                        error_message=None
                        if filtered_count
                        else (response.error_message or "过滤后无有效新闻"),
                    )
                    if response.success and not filtered_response.results:
                        logger.info(
                            "%s 搜索成功但过滤后无有效新闻，继续尝试下一引擎",
                            provider.name,
                        )
                    else:
                        logger.warning(
                            "%s 搜索失败: %s，尝试下一个引擎",
                            provider.name,
                            response.error_message,
                        )

            if best_ranked_response is not None:
                best_ranked_response.attempts = news_attempts
                self._put_cache(cache_key, best_ranked_response)
                return best_ranked_response

            if had_provider_success:
                return SearchResponse(
                    query=query,
                    results=[],
                    provider="Filtered",
                    malformed_rows=rejected_rows,
                    success=True,
                    error_message=None,
                    attempts=news_attempts,
                )

            # 所有引擎都失败
            return SearchResponse(
                query=query,
                results=[],
                provider="None",
                success=False,
                error_message="所有搜索引擎都不可用或搜索失败",
                error_category=(news_attempts[-1]["error_category"] if news_attempts else "provider_error"),
                malformed_rows=rejected_rows,
                attempts=news_attempts,
            )
        finally:
            if cache_owner and cache_event is not None:
                self._release_cache_fill(cache_key, cache_event)

    def search_stock_events(
        self, stock_code: str, stock_name: str, event_types: Optional[List[str]] = None
    ) -> SearchResponse:
        """
        搜索股票特定事件（年报预告、减持等）

        专门针对交易决策相关的重要事件进行搜索

        Args:
            stock_code: 股票代码
            stock_name: 股票名称
            event_types: 事件类型列表

        Returns:
            SearchResponse 对象
        """
        if event_types is None:
            if self._is_foreign_stock(stock_code):
                event_types = [
                    "earnings report",
                    "insider selling",
                    "quarterly results",
                ]
            else:
                event_types = ["年报预告", "减持公告", "业绩快报"]

        # 构建针对性查询
        event_query = " OR ".join(event_types)
        query = f"{stock_name} ({event_query})"

        logger.info(f"搜索股票事件: {stock_name}({stock_code}) - {event_types}")

        # 依次尝试各个搜索引擎
        last_failure = None
        for provider in self._providers:
            if run := current_research.get():
                run.check()
            if not provider.is_available:
                continue

            response = provider.search(query, max_results=5)

            if response.success:
                return self._deduplicate_news_response(
                    self._verify_publication_dates(response, []), max_results=5
                )

            last_failure = response

        return last_failure or SearchResponse(
            query=query,
            results=[],
            provider="None",
            success=False,
            error_message="事件搜索失败",
        )

    def search_comprehensive_intel(
        self, stock_code: str, stock_name: str, max_searches: int = 3,
        *, profile: str = "comprehensive",
    ) -> Dict[str, SearchResponse]:
        """
        多维度情报搜索（同时使用多个引擎、多个维度）

        搜索维度：
        1. 最新消息 - 近期新闻动态
        2. 风险排查 - 减持、处罚、利空
        3. 业绩预期 - 年报预告、业绩快报

        Args:
            stock_code: 股票代码
            stock_name: 股票名称
            max_searches: 最大搜索次数

        Returns:
            {维度名称: SearchResponse} 字典
        """
        results = {}
        search_count = 0

        is_foreign = self._is_foreign_stock(stock_code)
        is_index_etf = self.is_index_or_etf(stock_code, stock_name)

        if is_foreign:
            search_dimensions = [
                {
                    "name": "latest_news",
                    "query": f"{stock_name} {stock_code} latest news events",
                    "desc": "最新消息",
                    "strict_freshness": True,
                },
                {
                    "name": "market_analysis",
                    "query": f"{stock_name} analyst rating target price report",
                    "desc": "机构分析",
                    "strict_freshness": False,
                },
                {
                    "name": "risk_check",
                    "query": (
                        f"{stock_name} {stock_code} index performance outlook tracking error"
                        if is_index_etf
                        else f"{stock_name} risk insider selling lawsuit litigation"
                    ),
                    "desc": "风险排查",
                    "strict_freshness": not is_index_etf,
                },
                {
                    "name": "earnings",
                    "query": (
                        f"{stock_name} {stock_code} index performance composition outlook"
                        if is_index_etf
                        else f"{stock_name} earnings revenue profit growth forecast"
                    ),
                    "desc": "业绩预期",
                    "strict_freshness": False,
                },
                {
                    "name": "industry",
                    "query": (
                        f"{stock_name} {stock_code} index sector allocation holdings"
                        if is_index_etf
                        else f"{stock_name} industry competitors market share outlook"
                    ),
                    "desc": "行业分析",
                    "strict_freshness": False,
                },
            ]
        else:
            search_dimensions = [
                {
                    "name": "latest_news",
                    "query": f"{stock_name} {stock_code} 最新 新闻 重大 事件",
                    "desc": "最新消息",
                    "strict_freshness": True,
                },
                {
                    "name": "market_analysis",
                    "query": f"{stock_name} 研报 目标价 评级 深度分析",
                    "desc": "机构分析",
                    "strict_freshness": False,
                },
                {
                    "name": "risk_check",
                    "query": (
                        f"{stock_name} 指数走势 跟踪误差 净值 表现"
                        if is_index_etf
                        else f"{stock_name} 减持 处罚 违规 诉讼 利空 风险"
                    ),
                    "desc": "风险排查",
                    "strict_freshness": not is_index_etf,
                },
                {
                    "name": "announcements",
                    "query": (
                        f"{stock_name} {stock_code} 公告 指数调整 成分变化"
                        if is_index_etf
                        else f"{stock_name} {stock_code} 公司公告 重要公告 上交所 深交所 cninfo"
                    ),
                    "desc": "公司公告",
                    "strict_freshness": True,
                },
                {
                    "name": "earnings",
                    "query": (
                        f"{stock_name} 指数成分 净值 跟踪表现"
                        if is_index_etf
                        else f"{stock_name} 业绩预告 财报 营收 净利润 同比增长"
                    ),
                    "desc": "业绩预期",
                    "strict_freshness": False,
                },
                {
                    "name": "industry",
                    "query": (
                        f"{stock_name} 指数成分股 行业配置 权重"
                        if is_index_etf
                        else f"{stock_name} 所在行业 竞争对手 市场份额 行业前景"
                    ),
                    "desc": "行业分析",
                    "strict_freshness": False,
                },
            ]

        if profile == "business":
            search_dimensions = [
                {"name": name, "query": f"{stock_name} {stock_code} {question}",
                 "desc": question, "strict_freshness": False}
                for name, question in (
                    ("business", "公司官网 主营业务 经营模式 定期报告"),
                    ("products", "主营产品 分部收入 收入结构 最新年报 中报"),
                    ("industry", "行业竞争 对手 市场份额 公司公告"),
                )
            ]
        elif profile != "comprehensive":
            raise ValueError(f"Unsupported search profile: {profile}")

        search_days = self._effective_news_window_days()
        target_per_dimension = 3
        provider_max_results = self._provider_request_size(target_per_dimension)

        logger.info(
            (
                "开始多维度情报搜索: %s(%s), 时间范围: 近%s天 "
                "(profile=%s, NEWS_MAX_AGE_DAYS=%s), 目标条数=%s, provider请求条数=%s"
            ),
            stock_name,
            stock_code,
            search_days,
            self.news_strategy_profile,
            self.news_max_age_days,
            target_per_dimension,
            provider_max_results,
        )

        from src.patches.eastmoney_patch import request_deadline
        deadline = request_deadline.get()
        probes: list[float] = []
        for dim_raw in search_dimensions:
            if run := current_research.get():
                run.check()
            dim = cast(Dict[str, Any], dim_raw)
            if search_count >= max_searches or deadline is not None and time.monotonic() >= deadline:
                break
            available_providers = [p for p in self._providers if p.is_available]
            if not available_providers:
                break

            request_days = (
                self.ANALYTICAL_INTEL_LOOKBACK_DAYS
                if profile == "business" or dim["name"] in self.ANALYTICAL_INTEL_DIMENSIONS
                else search_days
            )

            response = filtered_response = SearchResponse(query=dim["query"], results=[], provider="none", success=False, error_message="搜索时限耗尽", error_category="timeout")
            # issue #173 复审：有界尝试证据——每次供应商尝试一条稳定码记录，
            # 最终挂在选中响应上；聚合语义与覆盖顺序无关。
            dim_attempts: List[Dict[str, Any]] = []
            for provider in available_providers:
                if run := current_research.get():
                    run.check()
                if deadline is not None and time.monotonic() >= deadline:
                    break
                logger.info(
                    "[情报搜索] %s: 使用 %s，请求窗口: 近%s天",
                    dim["desc"],
                    provider.name,
                    request_days,
                )

                response = provider.search(
                    dim["query"],
                    max_results=provider_max_results,
                    days=request_days,
                )
                response = self._verify_publication_dates(response, probes)
                if dim["strict_freshness"]:
                    filtered_response = self._filter_news_response(
                        response,
                        deduplicate=False,
                        search_days=search_days,
                        max_results=provider_max_results,
                        log_scope=f"{stock_code}:{provider.name}:{dim['name']}",
                    )
                elif profile == "business" or dim["name"] in self.ANALYTICAL_INTEL_DIMENSIONS:
                    filtered_response = self._filter_news_response(
                        response,
                        deduplicate=False,
                        search_days=self.ANALYTICAL_INTEL_LOOKBACK_DAYS,
                        max_results=provider_max_results,
                        keep_unknown=True,
                        log_scope=f"{stock_code}:{provider.name}:{dim['name']}",
                    )
                else:
                    filtered_response = self._normalize_and_limit_response(
                        response,
                        deduplicate=False,
                        max_results=provider_max_results,
                    )
                filtered_response = self._rank_news_response(
                    filtered_response,
                    stock_code=stock_code,
                    stock_name=stock_name,
                    prefer_chinese=self._should_prefer_chinese_news(stock_code, stock_name),
                    max_results=provider_max_results,
                    log_scope=f"{stock_code}:{provider.name}:{dim['name']}:rank",
                )
                filtered_response = self._filter_ranked_news_for_context(
                    filtered_response,
                    log_scope=f"{stock_code}:{provider.name}:{dim['name']}:admission",
                )
                filtered_response = self._deduplicate_news_response(
                    filtered_response,
                    max_results=target_per_dimension,
                )
                results[dim["name"]] = filtered_response
                dim_attempts.extend(response.attempts[:-1])
                dim_attempts.append(
                    {
                        "provider": str(response.provider),
                        "success": bool(filtered_response.success),
                        "result_count": len(filtered_response.results or []),
                        "error_category": (
                            None
                            if filtered_response.success
                            else str(filtered_response.error_category or "provider_error")
                        ),
                    }
                )
                if filtered_response.success and filtered_response.results and (run := current_research.get()):
                    run.retain("search_comprehensive_intel", {"results": [vars(item) for item in filtered_response.results]})
                if filtered_response.success and filtered_response.results:
                    break
            # 尝试证据挂到选中响应上（覆盖顺序无关；不复制新闻内容）
            selected = results.get(dim["name"])
            if selected is not None:
                selected.attempts = dim_attempts
            search_count += 1

            if response.success:
                logger.info(
                    "[情报搜索] %s: 原始=%s条, 过滤后=%s条",
                    dim["desc"],
                    len(response.results),
                    len(filtered_response.results),
                )
            else:
                logger.warning(
                    f"[情报搜索] {dim['desc']}: 搜索失败 - {response.error_message}"
                )

            # 短暂延迟避免请求过快
            if deadline is None or time.monotonic() < deadline:
                time.sleep(min(0.5, max(0.0, deadline - time.monotonic())) if deadline is not None else 0.5)

        return results

    def format_intel_report(
        self, intel_results: Dict[str, SearchResponse], stock_name: str
    ) -> str:
        """
        格式化情报搜索结果为报告

        Args:
            intel_results: 多维度搜索结果
            stock_name: 股票名称

        Returns:
            格式化的情报报告文本
        """
        lines = [f"【{stock_name} 情报搜索结果】"]

        # 维度展示顺序与每维度条数上限（issue #175 复审：与
        # report_input_status 的冻结证据投影共享同一选择——只有真实
        # 供给模型的候选才允许声称 adopted）
        from src.services.report_input_status import (
            INTEL_DISPLAY_ORDER,
            INTEL_MAX_RESULTS_PER_DIMENSION,
        )

        display_order = list(INTEL_DISPLAY_ORDER)

        dim_labels = {
            "latest_news": "📰 最新消息",
            "announcements": "📋 公司公告",
            "market_analysis": "📈 机构分析",
            "risk_check": "⚠️ 风险排查",
            "earnings": "📊 业绩预期",
            "industry": "🏭 行业分析",
        }

        for dim_name in display_order:
            if dim_name not in intel_results:
                continue

            resp = intel_results[dim_name]

            # 获取维度描述
            dim_desc = dim_labels.get(dim_name, dim_name)

            lines.append(f"\n{dim_desc} (来源: {resp.provider}):")
            if resp.success and resp.results:
                # 增加显示条数
                for i, r in enumerate(resp.results[:INTEL_MAX_RESULTS_PER_DIMENSION], 1):
                    date_str = f" [{r.published_date}]" if r.published_date else ""
                    lines.append(f"  {i}. {r.title}{date_str}")
                    # 如果摘要太短，可能信息量不足
                    snippet = r.snippet[:150] if len(r.snippet) > 20 else r.snippet
                    lines.append(f"     {snippet}...")
                    if r.relevance_category or r.relevance_reasons:
                        relevance_parts = []
                        if r.relevance_category:
                            relevance_parts.append(r.relevance_category)
                        if r.relevance_score is not None:
                            relevance_parts.append(f"score={r.relevance_score}")
                        if r.relevance_reasons:
                            relevance_parts.append(
                                f"依据: {'；'.join(r.relevance_reasons[:3])}"
                            )
                        lines.append(f"     关联度: {'; '.join(relevance_parts)}")
            elif resp.success:
                # issue #173：检索成功但零命中，与失败区分开
                lines.append("  检索成功但未命中相关结果")
            else:
                # issue #173 复审：失败原因只以稳定类别呈现（允许集合错误码 →
                # 用户短语），供应商原始异常字符串不进报告输入。
                from data_provider.cross_source_validator import source_failure_text
                from src.services.report_input_status import normalize_error_category

                category = normalize_error_category(resp.error_category)
                reason_text = source_failure_text(category)
                lines.append(
                    f"  检索失败（{resp.provider}）：{reason_text or '供应商请求失败'}"
                )

        return "\n".join(lines)

    def batch_search(
        self,
        stocks: List[Dict[str, str]],
        max_results_per_stock: int = 3,
        delay_between: float = 1.0,
    ) -> Dict[str, SearchResponse]:
        """
        Batch search news for multiple stocks.

        Args:
            stocks: List of stocks
            max_results_per_stock: Max results per stock
            delay_between: Delay between searches (seconds)

        Returns:
            Dict of results
        """
        results = {}

        for i, stock in enumerate(stocks):
            if i > 0:
                time.sleep(delay_between)

            code = stock.get("code", "")
            name = stock.get("name", "")

            response = self.search_stock_news(code, name, max_results_per_stock)
            results[code] = response

        return results

    def search_stock_price_fallback(
        self,
        stock_code: str,
        stock_name: str,
        max_attempts: int = 3,
        max_results: int = 5,
    ) -> SearchResponse:
        """
        Enhance search when data sources fail.

        When all data sources (efinance, akshare, tushare, baostock, etc.) fail to get
        stock data, use search engines to find stock trends and price info as supplemental data for AI analysis.

        Strategy:
        1. Search using multiple keyword templates
        2. Try all available search engines for each keyword
        3. Aggregate and deduplicate results

        Args:
            stock_code: Stock Code
            stock_name: Stock Name
            max_attempts: Max search attempts (using different keywords)
            max_results: Max results to return

        Returns:
            SearchResponse object with aggregated results
        """

        if not self.is_available:
            return SearchResponse(
                query=f"{stock_name} 股价走势",
                results=[],
                provider="None",
                success=False,
                error_message="未配置搜索能力",
            )

        logger.info(f"[增强搜索] 数据源失败，启动增强搜索: {stock_name}({stock_code})")

        all_results = []
        seen_urls = set()
        successful_providers = []

        # 使用多个关键词模板搜索
        is_foreign = self._is_foreign_stock(stock_code)
        keywords = (
            self.ENHANCED_SEARCH_KEYWORDS_EN
            if is_foreign
            else self.ENHANCED_SEARCH_KEYWORDS
        )
        for i, keyword_template in enumerate(keywords[:max_attempts]):
            query = keyword_template.format(name=stock_name, code=stock_code)

            logger.info(f"[增强搜索] 第 {i + 1}/{max_attempts} 次搜索: {query}")

            # 依次尝试各个搜索引擎
            for provider in self._providers:
                if run := current_research.get():
                    run.check()
                if not provider.is_available:
                    continue

                try:
                    response = provider.search(query, max_results=3)

                    if response.success and response.results:
                        # 去重并添加结果
                        for result in response.results:
                            if result.url not in seen_urls:
                                seen_urls.add(result.url)
                                all_results.append(result)

                        if run := current_research.get():
                            run.retain("search_stock_price_fallback", {"results": [vars(item) for item in response.results]})
                        if response.provider not in successful_providers:
                            successful_providers.append(response.provider)

                        logger.info(
                            f"[增强搜索] {provider.name} 返回 {len(response.results)} 条结果"
                        )
                        break  # 成功后跳到下一个关键词
                    else:
                        logger.debug(f"[增强搜索] {provider.name} 无结果或失败")

                except ResearchStopped:
                    raise
                except Exception as e:
                    if run := current_research.get():
                        run.check()
                    logger.warning(f"[增强搜索] {provider.name} 搜索异常: {e}")
                    continue

            # 短暂延迟避免请求过快
            if i < max_attempts - 1:
                time.sleep(0.5)

        # 汇总结果
        if all_results:
            # 截取前 max_results 条
            final_results = all_results[:max_results]
            provider_str = (
                ", ".join(successful_providers) if successful_providers else "None"
            )

            logger.info(
                f"[增强搜索] 完成，共获取 {len(final_results)} 条结果（来源: {provider_str}）"
            )

            return SearchResponse(
                query=f"{stock_name}({stock_code}) 股价走势",
                results=final_results,
                provider=provider_str,
                success=True,
            )
        else:
            logger.warning(f"[增强搜索] 所有搜索均未返回结果")
            return SearchResponse(
                query=f"{stock_name}({stock_code}) 股价走势",
                results=[],
                provider="None",
                success=False,
                error_message="增强搜索未找到相关信息",
            )

    def search_stock_with_enhanced_fallback(
        self,
        stock_code: str,
        stock_name: str,
        include_news: bool = True,
        include_price: bool = False,
        max_results: int = 5,
    ) -> Dict[str, SearchResponse]:
        """
        综合搜索接口（支持新闻和股价信息）

        当 include_price=True 时，会同时搜索新闻和股价信息。
        主要用于数据源完全失败时的兜底方案。

        Args:
            stock_code: 股票代码
            stock_name: 股票名称
            include_news: 是否搜索新闻
            include_price: 是否搜索股价/走势信息
            max_results: 每类搜索的最大结果数

        Returns:
            {'news': SearchResponse, 'price': SearchResponse} 字典
        """
        results = {}

        if include_news:
            results["news"] = self.search_stock_news(
                stock_code, stock_name, max_results=max_results
            )

        if include_price:
            results["price"] = self.search_stock_price_fallback(
                stock_code, stock_name, max_attempts=3, max_results=max_results
            )

        return results

    def format_price_search_context(self, response: SearchResponse) -> str:
        """
        将股价搜索结果格式化为 AI 分析上下文

        Args:
            response: 搜索响应对象

        Returns:
            格式化的文本，可直接用于 AI 分析
        """
        if not response.success or not response.results:
            return "【股价走势搜索】未找到相关信息，请以其他渠道数据为准。"

        lines = [
            f"【股价走势搜索结果】（来源: {response.provider}）",
            "⚠️ 注意：以下信息来自网络搜索，仅供参考，可能存在延迟或不准确。",
            "",
        ]

        for i, result in enumerate(response.results, 1):
            date_str = f" [{result.published_date}]" if result.published_date else ""
            lines.append(f"{i}. 【{result.source}】{result.title}{date_str}")
            lines.append(f"   {result.snippet[:200]}...")
            lines.append("")

        return "\n".join(lines)


# === 便捷函数 ===
_search_service: Optional[SearchService] = None
_search_generation = 0
_search_service_lock = threading.Lock()


def get_search_service() -> SearchService:
    """获取搜索服务单例"""
    global _search_service, _search_generation

    from src.config import get_config

    with _search_service_lock:
        config = get_config()
        scope = search_policy_scope(config)
        if _search_service is None or (getattr(_search_service, "_config", None) is not None
                                       and _search_service._scope != scope):
            if _search_service is not None:
                _search_generation += 1
            _search_service = SearchService(
                bocha_keys=config.bocha_api_keys,
                anspire_keys=config.anspire_api_keys,
                brave_keys=config.brave_api_keys,
                serpapi_keys=config.serpapi_keys,
                minimax_keys=config.minimax_api_keys,
                search_config=config,
                verify_source_dates=getattr(config, "news_verify_source_dates", False),
                coding_plan_search_provider=config.coding_plan_search_provider,
                zhipu_api_key=config.zhipu_api_key,
                searxng_base_urls=config.searxng_base_urls,
                searxng_public_instances_enabled=config.searxng_public_instances_enabled,
                news_max_age_days=config.news_max_age_days,
                news_strategy_profile=getattr(
                    config, "news_strategy_profile", "short"
                ),
            )
            _search_service._config = config
            _search_service._scope = scope
        return _search_service


def reset_search_service() -> None:
    """重置搜索服务（用于测试）"""
    global _search_service, _search_generation
    with _search_service_lock:
        _search_generation += 1
        _search_service = None


if __name__ == "__main__":
    # 测试搜索服务
    logging.basicConfig(
        level=logging.DEBUG,
        format="%(asctime)s | %(levelname)-8s | %(name)-20s | %(message)s",
    )

    # 手动测试（需要配置 API Key）
    service = get_search_service()

    if service.is_available:
        print("=== 测试股票新闻搜索 ===")
        response = service.search_stock_news("300389", "艾比森")
        print(f"搜索状态: {'成功' if response.success else '失败'}")
        print(f"搜索引擎: {response.provider}")
        print(f"结果数量: {len(response.results)}")
        print(f"耗时: {response.search_time:.2f}s")
        print("\n" + response.to_context())
    else:
        print("未配置搜索能力，跳过测试")
