# -*- coding: utf-8 -*-
"""报告输入状态共享契约（issue #173）。

本模块拥有两块每次运行、每只证券固化的最小持久元数据：

1. **新闻检索结果状态**：区分成功有结果（``success_with_results``）、
   成功零命中（``success_empty``）、部分源失败（``partial_failure``）、
   全部失败（``all_failed``）与检索不可用（``unavailable``）。
   普通分析、Agent、报告提示词、历史 API 与在用通知共用同一套状态与文案。
2. **已采用行情字段溯源**：每个实际采用的行情字段各自的来源与观测时间
   （含时间未知 → ``observed_at=None``），来自 ``UnifiedRealtimeQuote.field_meta``。

**与 #175 的共享边界**：本模块产出的 dict 以 ``version=1`` 信封持久化在
``analysis_history.run_metadata``（记录级锚点，按 query_id + code 固化到一次
运行的一只证券）。#175 的后补资讯文章级归属与版本信息复用同一记录锚点，
但不属于本模块；文章归属读回由 #175 的工单负责。

持久化不受 ``SAVE_CONTEXT_SNAPSHOT`` 影响：快照关闭时本元数据仍然落库，
旧记录（无 ``run_metadata`` 列值）读回为 ``None`` 并保持既有展示。
"""

from __future__ import annotations

import hashlib
import json
import re
from datetime import datetime, timezone
from typing import Any, Dict, List, Mapping, Optional

NEWS_STATUS_SUCCESS_WITH_RESULTS = "success_with_results"
NEWS_STATUS_SUCCESS_EMPTY = "success_empty"
NEWS_STATUS_PARTIAL_FAILURE = "partial_failure"
NEWS_STATUS_ALL_FAILED = "all_failed"
NEWS_STATUS_UNAVAILABLE = "unavailable"

NEWS_STATUS_VALUES = (
    NEWS_STATUS_SUCCESS_WITH_RESULTS,
    NEWS_STATUS_SUCCESS_EMPTY,
    NEWS_STATUS_PARTIAL_FAILURE,
    NEWS_STATUS_ALL_FAILED,
    NEWS_STATUS_UNAVAILABLE,
)

RUN_METADATA_VERSION = 1

# issue #175：报告保存时冻结的本次采用资讯证据（run_metadata.adopted_news）。
# 冻结的是标准化证据值本身，不是可被 UPSERT 修改的新闻池行 ID；
# 空列表表示本次已知零采用，缺键（旧记录）表示归属未知。
# 选择与 SearchService.format_intel_report 的提示词投影同源（见下方
# INTEL_* 常量）：只有真实供给模型的候选才允许声称 adopted。
ADOPTED_NEWS_MAX_ITEMS = 50
ADOPTED_NEWS_SNIPPET_LIMIT = 150

# 情报提示词的真实投影规则（#175 复审：与 format_intel_report 共享）：
# 六个展示维度按此顺序、每维度只取前 INTEL_MAX_RESULTS_PER_DIMENSION 条、
# 摘要超过 20 字截到 INTEL_SNIPPET_LIMIT。formatter 与冻结构建器共用。
INTEL_DISPLAY_ORDER = (
    "latest_news",
    "announcements",
    "market_analysis",
    "risk_check",
    "earnings",
    "industry",
)
INTEL_MAX_RESULTS_PER_DIMENSION = 4
INTEL_SNIPPET_LIMIT = 150


def prompt_intel_snippet(snippet: Any) -> str:
    """与 format_intel_report 同规则的有界摘要（>20 字截到 150）。"""
    text = str(snippet or "")
    return text[:INTEL_SNIPPET_LIMIT] if len(text) > 20 else text


# 证据归类：adopted=本次运行保存时冻结的采用证据；
# supplement=同证券窗口内的后补/后续版本；unknown=归属无法证明的旧记录。
NEWS_EVIDENCE_CLASS_ADOPTED = "adopted"
NEWS_EVIDENCE_CLASS_SUPPLEMENT = "supplement"
NEWS_EVIDENCE_CLASS_UNKNOWN = "unknown"

# 记录级证据状态：frozen=报告带 adopted_news 冻结证据；unknown=旧记录无归属信息。
NEWS_EVIDENCE_STATUS_FROZEN = "frozen"
NEWS_EVIDENCE_STATUS_UNKNOWN = "unknown"

# Agent 链路中承载新闻证据的工具名（与 src/agent/tools/search_tools.py 一致）。
AGENT_NEWS_TOOLS = ("search_stock_news", "search_comprehensive_intel")

_SEARCH_ENGINE_UNAVAILABLE_MARKERS = (
    "no search engine available",
    "搜索引擎不可用",
)

# 溯源记录保留的键；observed_at=None 表示供应商时间未知，如实为 null。
_FIELD_RECORD_KEYS = (
    "source",
    "observed_at",
    "fetched_at",
    "selection_reason",
    "is_stale",
)

# 稳定失败类别允许集合（与 data_provider.cross_source_validator.SourceReadError
# 的 reason_code 集合保持同源语义，另含搜索/工具路径的少量补充码）。
# 持久化与公开投影的错误字段只允许取这些码；无法归类的自由文本一律
# 归入 ``provider_error``，供应商原始字符串不落任何公开面。
_KNOWN_ERROR_CATEGORIES = frozenset(
    {
        "invalid_configuration",
        "authentication_failed",
        "quota_exhausted",
        "rate_limited",
        "business_error",
        "invalid_response",
        "period_unknown",
        "timeout",
        "source_error",
        "sdk_unavailable",
        "permission_denied",
        "calendar_unavailable",
        "budget_exhausted",
        "lock_wait_timeout",
        "login_timeout",
        "query_timeout",
        "pre_listing",
        "provider_error",
        "tool_failed",
        "unavailable",
        "empty_result",
    }
)


def normalize_error_category(value: Any) -> Optional[str]:
    """把生产者错误信息归一为允许集合内的稳定类别码。

    非允许集合的自由文本（供应商原始异常等）一律折叠为
    ``provider_error``；http_NNN 形态的传输状态码按原样保留。
    """
    if value is None:
        return None
    text = str(value).strip()
    if not text:
        return None
    if text in _KNOWN_ERROR_CATEGORIES:
        return text
    import re

    if re.fullmatch(r"http_[1-5][0-9]{2}", text):
        return text
    return "provider_error"


def _utc_now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


def _response_attr(response: Any, name: str, default: Any = None) -> Any:
    value = getattr(response, name, None)
    if value is None and isinstance(response, Mapping):
        value = response.get(name)
    return default if value is None else value


# 搜索服务兜底响应使用的伪渠道名（不是真实供应商），不得作为真实渠道呈现。
_PSEUDO_PROVIDER_NAMES = frozenset({"filtered", "none", "searchcache", "unknown"})


def _display_provider(provider: Any, attempts: List[Dict[str, Any]]) -> str:
    """展示用渠道名：伪渠道名回退为尝试证据里的真实供应商。"""
    name = str(provider or "unknown")
    if name.lower() not in _PSEUDO_PROVIDER_NAMES:
        return name
    for attempt in reversed(attempts):
        candidate = str(attempt.get("provider") or "")
        if candidate and candidate.lower() not in _PSEUDO_PROVIDER_NAMES:
            return candidate
    return "unknown"


def _safe_count(value: Any) -> int:
    """容错计数：非法存储值（如 "abc"）按 0 处理，绝不抛错、不记日志。"""
    if isinstance(value, bool) or value is None:
        return 0
    if isinstance(value, int):
        return value if value >= 0 else 0
    try:
        parsed = int(str(value).strip())
    except (TypeError, ValueError):
        return 0
    return parsed if parsed >= 0 else 0


def _aggregate_outcome(
    *,
    service_available: bool,
    dimensions: List[Dict[str, Any]],
) -> Dict[str, Any]:
    """聚合状态：以每次供应商尝试的证据为准，与覆盖顺序无关。

    - 全部执行过的尝试都失败 → ``all_failed``；
    - 存在真失败且存在成功（空或有数据）→ ``partial_failure``；
    - 全部成功且合计命中 > 0 → ``success_with_results``；
    - 全部成功且合计命中 = 0 → ``success_empty``；
    - 未执行任何检索 → ``unavailable``。
    新闻计数只取成功维度的选中结果，不按尝试重复计数。
    """
    attempted = len(dimensions)
    attempts = [
        attempt
        for dim in dimensions
        for attempt in (dim.get("attempts") or [])
        if isinstance(attempt, Mapping)
    ]
    any_success = any(attempt.get("success") for attempt in attempts)
    any_failed = any(not attempt.get("success") for attempt in attempts)
    succeeded = [d for d in dimensions if d.get("success")]
    total_results = sum(_safe_count(d.get("result_count")) for d in succeeded)

    if not service_available or attempted == 0:
        status = NEWS_STATUS_UNAVAILABLE
    elif any_failed and not any_success:
        status = NEWS_STATUS_ALL_FAILED
    elif any_failed:
        status = NEWS_STATUS_PARTIAL_FAILURE
    elif total_results > 0:
        status = NEWS_STATUS_SUCCESS_WITH_RESULTS
    else:
        status = NEWS_STATUS_SUCCESS_EMPTY

    return {
        "status": status,
        "service_available": bool(service_available),
        "attempted_dimensions": attempted,
        "total_results": total_results,
        "dimensions": dimensions,
    }


def _dimension_attempts(response: Any) -> List[Dict[str, Any]]:
    """读取生产者挂载的有界尝试证据；旧形状（无 attempts）合成单条。"""
    raw_attempts = _response_attr(response, "attempts") or []
    attempts: List[Dict[str, Any]] = []
    for attempt in raw_attempts:
        if not isinstance(attempt, Mapping):
            continue
        attempts.append(
            {
                "provider": str(attempt.get("provider") or "unknown"),
                "success": bool(attempt.get("success")),
                "result_count": _safe_count(attempt.get("result_count")),
                "error_category": normalize_error_category(
                    attempt.get("error_category")
                ),
            }
        )
    if attempts:
        return attempts
    success = bool(_response_attr(response, "success", False))
    selected_provider = _display_provider(
        _response_attr(response, "provider", "unknown"), []
    )
    return [
        {
            "provider": selected_provider,
            "success": success,
            "result_count": len(_response_attr(response, "results") or []),
            "error_category": None if success else _selected_error_category(response),
        }
    ]


def _selected_error_category(response: Any) -> Optional[str]:
    """选中响应失败时的稳定类别；旧形状（自由文本 error_message）折叠为
    ``provider_error``，绝不携带原始文本。"""
    category = _response_attr(response, "error_category")
    normalized = normalize_error_category(category)
    if normalized is not None:
        return normalized
    if _response_attr(response, "error_message"):
        return "provider_error"
    return None


def build_news_outcome_from_intel(
    intel_results: Optional[Mapping[str, Any]],
    *,
    service_available: bool,
) -> Dict[str, Any]:
    """普通路径：``search_comprehensive_intel`` 结果 → 新闻检索状态。

    每个维度一条记录（dimension/provider/success/result_count/
    error_category/attempts）。错误只以允许集合内的稳定类别呈现；
    ``attempts`` 是生产者挂载的有界尝试证据，聚合与覆盖顺序无关。
    """
    dimensions: List[Dict[str, Any]] = []
    for dim_name, response in (intel_results or {}).items():
        if response is None:
            continue
        success = bool(_response_attr(response, "success", False))
        results = _response_attr(response, "results") or []
        dim_attempts = _dimension_attempts(response)
        dimensions.append(
            {
                "dimension": str(dim_name),
                "provider": _display_provider(
                    _response_attr(response, "provider", "unknown"), dim_attempts
                ),
                "success": success,
                "result_count": len(results),
                "error_category": None if success else _selected_error_category(response),
                "attempts": dim_attempts,
            }
        )
    return _aggregate_outcome(
        service_available=service_available, dimensions=dimensions
    )


def build_news_outcome_from_agent_log(
    tool_calls_log: Optional[List[Dict[str, Any]]],
) -> Dict[str, Any]:
    """Agent 路径：从 ``tool_calls_log`` 的新闻工具条目归纳同一套状态。

    工具结果 JSON 的形状由 ``src/agent/tools/search_tools.py`` 决定：
    成功与失败维度都携带 ``success/provider/results_count/error_category``
    的结构化证据；``search_stock_news`` 单条结果同构。工具执行失败
    （``entry.success=False``，如超时）按该维度失败计，类别 ``tool_failed``。
    """
    dimensions: List[Dict[str, Any]] = []
    service_available = True
    for entry in tool_calls_log or []:
        if not isinstance(entry, dict):
            continue
        tool = str(entry.get("tool") or "")
        if tool not in AGENT_NEWS_TOOLS:
            continue
        raw_result = entry.get("result")
        payload: Dict[str, Any] = {}
        if isinstance(raw_result, str):
            try:
                parsed = json.loads(raw_result)
                if isinstance(parsed, dict):
                    payload = parsed
            except (TypeError, ValueError, json.JSONDecodeError):
                payload = {}
        elif isinstance(raw_result, dict):
            payload = raw_result

        # 检索服务不可用是固定工具文案（非供应商字符串）
        error_text = str(payload.get("error") or "")
        if error_text and any(
            marker in error_text.lower()
            for marker in _SEARCH_ENGINE_UNAVAILABLE_MARKERS
        ):
            service_available = False
            continue

        if tool == "search_comprehensive_intel" and isinstance(
            payload.get("dimensions"), dict
        ):
            for dim_name, dim_payload in payload["dimensions"].items():
                dim = dim_payload if isinstance(dim_payload, dict) else {}
                success = bool(dim.get("success"))
                # issue #173 二次复审：优先采用生产者转发的有界尝试证据
                # （handler 原样搬运 SearchResponse.attempts），不再只按选中
                # 响应合成单条——失败主源+合法空/命中才与普通报告同为部分失败。
                raw_attempts = dim.get("attempts")
                attempts: List[Dict[str, Any]] = []
                if isinstance(raw_attempts, list):
                    for attempt in raw_attempts:
                        if not isinstance(attempt, dict):
                            continue
                        attempt_success = bool(attempt.get("success"))
                        attempts.append(
                            {
                                "provider": str(attempt.get("provider") or "unknown"),
                                "success": attempt_success,
                                "result_count": _safe_count(
                                    attempt.get("result_count")
                                ),
                                "error_category": (
                                    None
                                    if attempt_success
                                    else normalize_error_category(
                                        attempt.get("error_category")
                                    )
                                    or "provider_error"
                                ),
                            }
                        )
                if not attempts:
                    attempts = [
                        {
                            "provider": str(
                                dim.get("provider")
                                or payload.get("provider")
                                or "unknown"
                            ),
                            "success": success,
                            "result_count": _safe_count(dim.get("results_count")),
                            "error_category": (
                                None
                                if success
                                else normalize_error_category(
                                    dim.get("error_category")
                                )
                                or "provider_error"
                            )
                        }
                    ]
                dimensions.append(
                    {
                        "dimension": str(dim_name),
                        "provider": _display_provider(
                            dim.get("provider"), attempts
                        ),
                        "success": success,
                        "result_count": _safe_count(dim.get("results_count")),
                        "error_category": (
                            None
                            if success
                            else normalize_error_category(dim.get("error_category"))
                            or "provider_error"
                        ),
                        "attempts": attempts,
                    }
                )
            continue

        success = bool(entry.get("success")) and bool(payload.get("success"))
        category = (
            None
            if success
            else (
                normalize_error_category(payload.get("error_category"))
                or ("tool_failed" if not entry.get("success") else "provider_error")
            )
        )
        raw_single_attempts = payload.get("attempts")
        attempts = []
        if isinstance(raw_single_attempts, list):
            for attempt in raw_single_attempts:
                if not isinstance(attempt, dict):
                    continue
                attempt_success = bool(attempt.get("success"))
                attempts.append(
                    {
                        "provider": str(attempt.get("provider") or "unknown"),
                        "success": attempt_success,
                        "result_count": _safe_count(attempt.get("result_count")),
                        "error_category": (
                            None
                            if attempt_success
                            else normalize_error_category(
                                attempt.get("error_category")
                            )
                            or "provider_error"
                        ),
                    }
                )
        if not attempts:
            attempts = [
                {
                    "provider": str(payload.get("provider") or "unknown"),
                    "success": success,
                    "result_count": _safe_count(payload.get("results_count")),
                    "error_category": category,
                }
            ]
        dimensions.append(
            {
                "dimension": "latest_news",
                "provider": _display_provider(payload.get("provider"), attempts),
                "success": success,
                "result_count": _safe_count(payload.get("results_count")),
                "error_category": category,
                "attempts": attempts,
            }
        )
    return _aggregate_outcome(
        service_available=service_available, dimensions=dimensions
    )


def public_news_url(url: Any) -> str:
    """新闻行的公开 URL 规范化（issue #175 最终复审 4）。

    无链接文章的内部去重键（``no-url:...`` 合成键）不是公开链接：指纹
    比较与读取映射统一把它规范化为空公开 URL；内部存储去重键保持不变。
    """
    text = str(url or "").strip()
    if not text or text.startswith("no-url:"):
        return ""
    return text


def _normalized_date_text(published_date: Any) -> str:
    """指纹用的发布时间规范化（issue #175 最终复审：时间精度）。

    date-only 与显式午夜归到同一 ``YYYY-MM-DD``；解析成功且带非午夜
    时间时保留完整时刻（不同发布时间不折叠为同一版本）；解析不了用
    原串，未知为空。
    """
    if not published_date:
        return ""
    if isinstance(published_date, str):
        text = published_date.strip()
        try:
            parsed = datetime.fromisoformat(text)
        except (TypeError, ValueError):
            return text
        if (parsed.hour, parsed.minute, parsed.second, parsed.microsecond) == (
            0,
            0,
            0,
            0,
        ):
            return parsed.date().isoformat()
        return parsed.isoformat()
    iso = getattr(published_date, "isoformat", None)
    if callable(iso):
        try:
            text = str(iso())
        except (TypeError, ValueError):
            return ""
        if hasattr(published_date, "hour"):
            # datetime：午夜归日粒度，非午夜保留时刻
            if (
                published_date.hour,
                published_date.minute,
                published_date.second,
                getattr(published_date, "microsecond", 0),
            ) == (0, 0, 0, 0):
                return text[:10]
            return text
        return text[:10]
    return ""


def news_content_fingerprint(
    *,
    url: Any,
    title: Any,
    snippet: Any,
    source: Any,
    published_date: Any,
) -> str:
    """同一 URL 内容版本的窄稳定标识（issue #175 复审 6）。

    在**完整（未展示截断）**内容上计算：真实模型收到长于 150 字的摘要，
    仅按截断前缀比较会把末尾不同的真更正当成同一版本；真实日期变化同样
    是版本变化。URL 段用公开规范化（``public_news_url``）：无链接文章的
    内部合成键与空公开 URL 是同一公开身份。
    """
    payload = "\x1f".join(
        (
            public_news_url(url),
            str(title or "").strip(),
            str(snippet or "").strip(),
            str(source or "").strip(),
            _normalized_date_text(published_date),
        )
    )
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()[:16]


def _frozen_news_item(
    *,
    title: Any,
    snippet: Any,
    url: Any,
    source: Any,
    published_date: Any,
    dimension: Any,
    provider: Any,
) -> Dict[str, Any]:
    """标准化一条冻结证据（issue #175）：有界、只含证据值，不含池行 ID。

    ``published_date`` 接受 datetime/date/字符串，统一为 ISO 字符串；
    解析不了的值如实置 None，不猜测。``fingerprint`` 在展示截断前的
    完整内容上计算，供读取侧做版本判定。
    """
    cleaned_title = str(title or "").strip()
    cleaned_url = str(url or "").strip()
    full_snippet = str(snippet or "").strip()
    cleaned_source = (str(source).strip() or None) if source else None
    published: Optional[str] = None
    if isinstance(published_date, str):
        text = published_date.strip()
        published = text or None
    elif hasattr(published_date, "isoformat"):
        published = published_date.isoformat()
    return {
        "title": cleaned_title,
        "snippet": full_snippet[:ADOPTED_NEWS_SNIPPET_LIMIT],
        "url": cleaned_url,
        "source": cleaned_source,
        "published_date": published,
        "dimension": (str(dimension).strip() or None) if dimension else None,
        "provider": (str(provider).strip() or None) if provider else None,
        "fingerprint": news_content_fingerprint(
            url=cleaned_url,
            title=cleaned_title,
            snippet=full_snippet,
            source=cleaned_source,
            published_date=published_date,
        ),
    }


def build_adopted_news_from_intel(
    intel_results: Optional[Mapping[str, Any]],
) -> List[Dict[str, Any]]:
    """普通路径：``search_comprehensive_intel`` 的成功维度结果 → 冻结证据。

    选择与 ``format_intel_report`` 的提示词投影同源（#175 复审）：只冻结
    INTEL_DISPLAY_ORDER 维度、每维度前 INTEL_MAX_RESULTS_PER_DIMENSION 条
    ——只有真实供给模型的候选才允许声称 adopted；第 5 条及非展示维度
    不进提示词，也不进冻结证据。摘要按 formatter 同规则截断。
    """
    items: List[Dict[str, Any]] = []
    intel = intel_results or {}
    for dim_name in INTEL_DISPLAY_ORDER:
        response = intel.get(dim_name)
        if response is None or not bool(_response_attr(response, "success", False)):
            continue
        provider = _response_attr(response, "provider", None)
        results = _response_attr(response, "results") or []
        for result in results[:INTEL_MAX_RESULTS_PER_DIMENSION]:
            if not isinstance(result, dict) and getattr(result, "title", None) is None:
                continue
            items.append(
                _frozen_news_item(
                    title=_result_value(result, "title"),
                    snippet=_result_value(result, "snippet"),
                    url=_result_value(result, "url"),
                    source=_result_value(result, "source"),
                    published_date=_result_value(result, "published_date"),
                    dimension=str(dim_name),
                    provider=provider,
                )
            )
            if len(items) >= ADOPTED_NEWS_MAX_ITEMS:
                return items
    return items


def _result_value(result: Any, name: str) -> Any:
    """SearchResult 属性或同形状 dict 键的统一取值。"""
    if isinstance(result, dict):
        return result.get(name)
    return getattr(result, name, None)


def _agent_tool_result_payload(entry: Dict[str, Any]) -> Dict[str, Any]:
    """解析 tool_calls_log 条目的 result JSON（失败/坏载荷返回空 dict）。"""
    raw_result = entry.get("result")
    payload: Any = {}
    if isinstance(raw_result, str):
        try:
            payload = json.loads(raw_result)
        except (TypeError, ValueError, json.JSONDecodeError):
            return {}
    elif isinstance(raw_result, dict):
        payload = raw_result
    return payload if isinstance(payload, dict) else {}


def _canonical_agent_stock_code(value: Any) -> str:
    """工具入参/管线证券的统一归一（复用既有 canonical 链路）。"""
    from data_provider.base import canonical_stock_code, normalize_stock_code

    text = str(value or "").strip()
    if not text:
        return ""
    try:
        return canonical_stock_code(normalize_stock_code(text))
    except (ValueError, TypeError):
        return text


def scope_agent_news_tool_log(
    tool_calls_log: Optional[List[Dict[str, Any]]],
    *,
    stock_code: Optional[str] = None,
) -> List[Dict[str, Any]]:
    """Agent 新闻工具日志的当前证券选样（issue #175 最终复审 1）。

    runner 记录携带 ``arguments``；并发比较研究时按入参股票归一后只保留
    当前证券的新闻工具条目——另一证券的搜索结果既不进本报告的状态聚合
    （``build_news_outcome_from_agent_log``）也不进冻结证据
    （``build_adopted_news_from_agent_log``）：同一份过滤日志贯穿整份
    run_metadata。股票代码变体（sh600519 等）经既有归一链路匹配；
    入参缺失或无法归一的条目不声称。
    """
    if stock_code is None:
        return [entry for entry in tool_calls_log or [] if isinstance(entry, dict)]
    expected_code = _canonical_agent_stock_code(stock_code)
    scoped: List[Dict[str, Any]] = []
    for entry in tool_calls_log or []:
        if not isinstance(entry, dict):
            continue
        if str(entry.get("tool") or "") not in AGENT_NEWS_TOOLS:
            continue
        arguments = entry.get("arguments")
        entry_code = _canonical_agent_stock_code(
            arguments.get("stock_code") if isinstance(arguments, dict) else None
        )
        if entry_code == expected_code:
            scoped.append(entry)
    return scoped


def build_adopted_news_from_agent_log(
    tool_calls_log: Optional[List[Dict[str, Any]]],
) -> List[Dict[str, Any]]:
    """Agent 路径：从（已按当前证券选样的）``tool_calls_log`` 冻结模型
    可见的资讯证据。

    调用方先经 ``scope_agent_news_tool_log`` 过滤——状态聚合与冻结证据
    消费同一份日志。同次回合记录是模型输入的权威证据（issue #174 契约）。
    工具结果里的 ``results`` 即模型可见条目；
    ``search_comprehensive_intel`` 的维度结果按维度名归属。工具执行失败
    或无新闻工具 → 空列表（已知零采用）。
    """
    items: List[Dict[str, Any]] = []
    for entry in tool_calls_log or []:
        if not isinstance(entry, dict):
            continue
        tool = str(entry.get("tool") or "")
        if tool not in AGENT_NEWS_TOOLS:
            continue
        payload = _agent_tool_result_payload(entry)
        if not payload:
            continue
        provider = payload.get("provider")
        if tool == "search_comprehensive_intel" and isinstance(
            payload.get("dimensions"), dict
        ):
            for dim_name, dim_payload in payload["dimensions"].items():
                dim = dim_payload if isinstance(dim_payload, dict) else {}
                for result in dim.get("results") or []:
                    if not isinstance(result, dict):
                        continue
                    items.append(
                        _frozen_news_item(
                            title=result.get("title"),
                            snippet=result.get("snippet"),
                            url=result.get("url"),
                            source=result.get("source"),
                            published_date=result.get("published_date"),
                            dimension=str(dim_name),
                            provider=dim.get("provider") or provider,
                        )
                    )
                    if len(items) >= ADOPTED_NEWS_MAX_ITEMS:
                        return items
            continue
        for result in payload.get("results") or []:
            if not isinstance(result, dict):
                continue
            items.append(
                _frozen_news_item(
                    title=result.get("title"),
                    snippet=result.get("snippet"),
                    url=result.get("url"),
                    source=result.get("source"),
                    published_date=result.get("published_date"),
                    dimension="latest_news",
                    provider=provider,
                )
            )
            if len(items) >= ADOPTED_NEWS_MAX_ITEMS:
                return items
    return items


def normalize_adopted_news(raw: Any) -> Optional[List[Dict[str, Any]]]:
    """读回 ``adopted_news``：缺键/非列表返回 None（旧记录，归属未知）。

    列表内的条目就地归一为安全形状（非法条目丢弃，字段截断与
    ``_frozen_news_item`` 一致），保证详情与资讯读取消费同一份形状。
    ``fingerprint`` 是写入时在完整内容上计算的版本标识——读回**透传**
    原值（重算会基于已截断的 snippet 得到不同指纹）；旧投影缺该键保持
    缺键的兼容语义。
    """
    if raw is None or not isinstance(raw, list):
        return None
    items: List[Dict[str, Any]] = []
    for entry in raw:
        if not isinstance(entry, dict):
            continue
        normalized = _frozen_news_item(
            title=entry.get("title"),
            snippet=entry.get("snippet"),
            url=entry.get("url"),
            source=entry.get("source"),
            published_date=entry.get("published_date"),
            dimension=entry.get("dimension"),
            provider=entry.get("provider"),
        )
        fingerprint = entry.get("fingerprint")
        normalized["fingerprint"] = (
            str(fingerprint).strip() if isinstance(fingerprint, str) and fingerprint.strip() else None
        )
        items.append(normalized)
        if len(items) >= ADOPTED_NEWS_MAX_ITEMS:
            break
    return items


def _quote_field(value: Any, name: str) -> Any:
    if isinstance(value, Mapping):
        return value.get(name)
    return getattr(value, name, None)


def _source_token(value: Any) -> Optional[str]:
    if value is None:
        return None
    raw = getattr(value, "value", value)
    return str(raw)


# 实际采纳进报告上下文的行情事实键（payload 键）；元数据键（name/source/
# fetched_at/provider_timestamp/is_stale/stale_seconds/fallback_from/
# field_meta/volume_ratio_desc 等）不是字段证据，不入 provenance。
_ADOPTED_QUOTE_FIELD_KEYS = frozenset(
    {
        "price",
        "change_pct",
        "change_amount",
        "volume",
        "amount",
        "volume_ratio",
        "turnover_rate",
        "amplitude",
        "open_price",
        "high",
        "low",
        "pre_close",
        "pe_ratio",
        "pb_ratio",
        "total_mv",
        "circ_mv",
        "change_60d",
        "high_52w",
        "low_52w",
    }
)

# payload 键 → field_meta 记录键（锚点记录键与标量名不同）。
_ADOPTED_FIELD_RECORD_KEYS = {
    "price": "current_price",
    "pe_ratio": "pe_ratio",
    "pb_ratio": "pb_ratio",
    "total_mv": "total_mv",
    "circ_mv": "circ_mv",
}


def build_adopted_quote_provenance(
    quote_payload: Any,
    *,
    quote: Any = None,
) -> Optional[Dict[str, Any]]:
    """已采用行情字段溯源：从实际采纳进报告上下文的 payload 构建。

    ``quote_payload`` 是投影后进入分析上下文的 dict（普通路径
    ``enhanced["realtime"]``、Agent 路径 ``agent_quote_dict``）；只有其中
    实际存在的字段才进 provenance——被 #169 拒绝或投影剥离的字段（如未
    准入的量比）自然缺席，不得声称。每字段的来源与观测时间优先取
    ``field_meta`` 的逐字段采纳记录（含补充源 ``quote_supplement``）；无
    逐字段记录的字段如实标注 quote 级主源来源与 quote 级观测时间
    （该字段确实来自主源整响应），未知时间保持 None。``quote`` 是可选的
    原始 UnifiedRealtimeQuote，仅用于读取 ``field_meta`` 记录。
    """
    if quote_payload is None:
        return None
    if not isinstance(quote_payload, Mapping):
        # 兼容：直接传 UnifiedRealtimeQuote 时先转 dict（to_dict 含 field_meta）
        try:
            quote_payload = quote_payload.to_dict()
        except Exception:
            return None
    if not quote_payload:
        return None

    from data_provider.realtime_types import quote_field_records

    records: Dict[str, Any] = {}
    meta_candidate = quote_payload.get("field_meta")
    if isinstance(meta_candidate, Mapping):
        records = dict(meta_candidate)
    elif quote is not None:
        try:
            records = dict(quote_field_records(quote))
        except Exception:
            records = dict(_quote_field(quote, "field_meta") or {})

    source = _source_token(quote_payload.get("source"))
    fallback_from = _source_token(quote_payload.get("fallback_from"))
    provider_timestamp = quote_payload.get("provider_timestamp")
    provider_timestamp = provider_timestamp if isinstance(provider_timestamp, str) else None
    fetched_at = quote_payload.get("fetched_at")
    quote_is_stale = quote_payload.get("is_stale")

    fields: Dict[str, Dict[str, Any]] = {}
    for key in sorted(quote_payload.keys()):
        if key not in _ADOPTED_QUOTE_FIELD_KEYS:
            continue
        value = quote_payload.get(key)
        if value is None or isinstance(value, bool):
            continue
        record_key = _ADOPTED_FIELD_RECORD_KEYS.get(key, key)
        record = records.get(record_key)
        if isinstance(record, Mapping) and record.get("source"):
            fields[str(key)] = {
                record_key: record.get(record_key)
                for record_key in _FIELD_RECORD_KEYS
            }
        else:
            # 无逐字段记录：该字段来自主源整响应，用 quote 级事实如实标注
            fields[str(key)] = {
                "source": source,
                "observed_at": provider_timestamp,
                "fetched_at": fetched_at if isinstance(fetched_at, str) else None,
                "selection_reason": "primary",
                "is_stale": quote_is_stale if isinstance(quote_is_stale, bool) else None,
            }

    return {
        "quote_source": source,
        "fallback_from": fallback_from,
        # quote 级观测时间；供应商未给出时为 None（未知），如实保留。
        "provider_timestamp": provider_timestamp,
        "fields": fields,
    }


def compose_report_run_metadata(
    *,
    news_outcome: Dict[str, Any],
    quote_provenance: Optional[Dict[str, Any]],
    query_id: Optional[str],
    stock_code: Optional[str],
    adopted_news: Optional[List[Dict[str, Any]]] = None,
    announcements: Optional[Dict[str, Any]] = None,
) -> Dict[str, Any]:
    """组合 version=1 的 run_metadata 信封（本模块契约的持久化形状）。

    ``adopted_news``（issue #175）是报告保存时冻结的本次采用资讯证据：
    新报告始终携带该键（零采用为 ``[]``），旧记录缺键读回为归属未知。
    """
    return {
        "version": RUN_METADATA_VERSION,
        "query_id": query_id,
        "stock_code": stock_code,
        "news": dict(news_outcome),
        "adopted_quote_fields": quote_provenance,
        "adopted_news": list(adopted_news or []),
        **({"announcements": announcements} if announcements is not None else {}),
        "generated_at": _utc_now_iso(),
    }


def parse_report_run_metadata(raw: Any) -> Optional[Dict[str, Any]]:
    """读回持久化 run_metadata 的统一容错入口。

    旧记录/坏载荷返回 None；可解析但形状不合规的值就地归一（非法计数按
    0、错误自由文本折叠为 ``provider_error``、非 dict 维度丢弃），保证
    历史详情、运行诊断、通知与重建 Markdown 消费同一份安全形状。
    归一失败不抛错、不记录输入载荷。
    """
    if raw is None:
        return None
    payload: Any = raw
    if isinstance(raw, (str, bytes)):
        try:
            payload = json.loads(raw)
        except (TypeError, ValueError, json.JSONDecodeError):
            return None
    if not isinstance(payload, dict):
        return None
    news = payload.get("news")
    if not isinstance(news, dict):
        return None

    news = dict(news)
    news["status"] = str(news.get("status") or NEWS_STATUS_UNAVAILABLE)
    news["service_available"] = bool(news.get("service_available"))
    news["attempted_dimensions"] = _safe_count(news.get("attempted_dimensions"))
    news["total_results"] = _safe_count(news.get("total_results"))
    raw_dimensions = news.get("dimensions")
    dimensions: List[Dict[str, Any]] = []
    if isinstance(raw_dimensions, list):
        for dim in raw_dimensions:
            if not isinstance(dim, dict):
                continue
            dim = dict(dim)
            dim["result_count"] = _safe_count(dim.get("result_count"))
            legacy_error = dim.pop("error", None)
            category = normalize_error_category(dim.get("error_category"))
            if category is None and legacy_error is not None:
                # 旧形状的自由文本不可靠归类，折叠为通用类别
                category = "provider_error"
            dim["error_category"] = category
            # issue #173 三次复审：attempts 非列表（如被外部写坏的数字）归一
            # 为空列表，嵌套条目只保留批准投影键——详情/诊断/Markdown 三面
            # 用同一归一结果优雅读回，不抛错、不记录无效值。
            raw_attempts = dim.get("attempts")
            clean_attempts: List[Dict[str, Any]] = []
            if isinstance(raw_attempts, list):
                for attempt in raw_attempts:
                    if not isinstance(attempt, dict):
                        continue
                    clean_attempts.append(
                        {
                            "provider": str(attempt.get("provider") or "unknown"),
                            "success": bool(attempt.get("success")),
                            "result_count": _safe_count(attempt.get("result_count")),
                            "error_category": normalize_error_category(
                                attempt.get("error_category")
                            ),
                        }
                    )
            dim["attempts"] = clean_attempts
            dimensions.append(dim)
    news["dimensions"] = dimensions
    normalized_payload: Dict[str, Any] = dict(payload)
    normalized_payload["news"] = news
    provenance = normalized_payload.get("adopted_quote_fields")
    if provenance is not None and not isinstance(provenance, dict):
        normalized_payload["adopted_quote_fields"] = None
    # issue #175：缺键（旧记录）保持缺键语义 → 归属未知；有键则归一安全形状。
    if "adopted_news" in normalized_payload:
        normalized_payload["adopted_news"] = normalize_adopted_news(
            normalized_payload.get("adopted_news")
        )
    return normalized_payload


def news_status_line_for_result(result: Any, report_language: str = "zh") -> str:
    """从 AnalysisResult 的 ``report_run_metadata`` 渲染新闻检索状态行。

    通知渲染与历史 Markdown 重建共用；成功有结果与无元数据返回空串。
    """
    metadata = getattr(result, "report_run_metadata", None)
    news = metadata.get("news") if isinstance(metadata, dict) else None
    if not isinstance(news, dict) or not news.get("status"):
        return ""
    if news.get("status") == NEWS_STATUS_SUCCESS_WITH_RESULTS:
        return ""
    return render_news_status_text(news, report_language=report_language)


# 行情字段展示标签（zh/en）；只列读者有用的字段，不堆砌装饰。
_QUOTE_FIELD_LABELS_ZH = {
    "price": "价格",
    "change_pct": "涨跌幅",
    "change_amount": "涨跌额",
    "volume": "成交量",
    "amount": "成交额",
    "volume_ratio": "量比",
    "turnover_rate": "换手率",
    "amplitude": "振幅",
    "open_price": "开盘价",
    "high": "最高价",
    "low": "最低价",
    "pre_close": "昨收价",
    "pe_ratio": "市盈率",
    "pb_ratio": "市净率",
    "total_mv": "总市值",
    "circ_mv": "流通市值",
    "change_60d": "60日涨跌",
    "high_52w": "52周最高",
    "low_52w": "52周最低",
}

_QUOTE_FIELD_LABELS_EN = {
    "price": "price",
    "change_pct": "change %",
    "change_amount": "change",
    "volume": "volume",
    "amount": "amount",
    "volume_ratio": "volume ratio",
    "turnover_rate": "turnover",
    "amplitude": "amplitude",
    "open_price": "open",
    "high": "high",
    "low": "low",
    "pre_close": "prev close",
    "pe_ratio": "P/E",
    "pb_ratio": "P/B",
    "total_mv": "market cap",
    "circ_mv": "float cap",
    "change_60d": "60d change",
    "high_52w": "52w high",
    "low_52w": "52w low",
}


# 两消费入口共用的最小 ISO 子集：YYYY-MM-DD[T ]HH:MM[:SS[.小数]][Z|±HH:MM]。
# 偏移限 HH≤23、MM≤59（防止 +00:60 被 datetime 归一化成另一时区），拒绝 0000 年；
# date-only / 紧凑形式不进子集，不为历史观测编造 00:00 时分。日历/时刻合法性
# （如 02-30、25:99）由 datetime.fromisoformat 在文法之后校验。
_OBSERVED_ISO_RE = re.compile(
    r"(?!0000)\d{4}-\d{2}-\d{2}[T ]\d{2}:\d{2}(?::\d{2}(?:\.\d+)?)?"
    r"(?:Z|[+-](?:[01]\d|2[0-3]):[0-5]\d)?"
)


def _short_observed_time(observed_at: Any, *, en: bool = False) -> Optional[str]:
    """观测时间的紧凑展示：按存储时钟显示并显式标注时区。

    只接受上述最小 ISO 子集；有偏移值标注 ``UTC`` / ``UTC±HH:MM``（不在消费方
    换算本地时钟、不重算偏移）；缺时区的旧值保留原时钟并如实标注时区未知；
    缺失、形状或日历/时刻非法的值保持未知。
    """
    if not isinstance(observed_at, str) or not observed_at:
        return None
    text = observed_at.strip()
    if not _OBSERVED_ISO_RE.fullmatch(text):
        return None
    try:
        parsed = datetime.fromisoformat(text)
    except ValueError:
        return None
    clock = parsed.strftime("%Y-%m-%d %H:%M")
    if parsed.tzinfo is None:
        return f"{clock}，时区未知" if not en else f"{clock}, timezone unknown"
    zone = parsed.strftime("%z")  # 形如 +0000 / +0800 / -0530
    if zone == "+0000":
        return f"{clock} UTC"
    return f"{clock} UTC{zone[:-2]}:{zone[-2:]}"


def render_adopted_quote_provenance_text(
    provenance: Any,
    *,
    report_language: str = "zh",
) -> str:
    """把已采用行情字段溯源渲染为一行紧凑披露（重建 Markdown 与 Web 共用）。

    同源同时点的字段折叠为一组，不逐字段堆砌；补充采纳的字段单独标注；
    未知观测时间如实标注；观测时间按存储时钟显式标注时区（UTC/UTC±HH:MM，
    缺时区旧值标注时区未知）；主源失败的整源接管在组前缀披露。
    """
    if not isinstance(provenance, Mapping):
        return ""
    fields = provenance.get("fields")
    if not isinstance(fields, Mapping) or not fields:
        return ""

    en = str(report_language).lower() == "en"
    labels = _QUOTE_FIELD_LABELS_EN if en else _QUOTE_FIELD_LABELS_ZH
    groups: Dict[str, List[str]] = {}
    for key in sorted(fields.keys()):
        record = fields.get(key)
        if not isinstance(record, Mapping):
            continue
        label = labels.get(str(key), str(key))
        source = str(record.get("source") or "unknown")
        observed = _short_observed_time(record.get("observed_at"), en=en)
        observed_text = observed if observed else ("unknown time" if en else "观测时间未知")
        supplement = record.get("selection_reason") == "quote_supplement"
        group_key = f"{source}|{observed_text}|{supplement}"
        groups.setdefault(group_key, []).append(
            f"{label} ← {source}（{observed_text}{'，补充' if supplement and not en else ', supplemented' if supplement else ''}）"
            if not en
            else f"{label} ← {source} ({observed_text}{', supplemented' if supplement else ''})"
        )

    quote_source = _source_token(provenance.get("quote_source")) or "unknown"
    fallback_from = _source_token(provenance.get("fallback_from"))
    prefix = ""
    if fallback_from:
        prefix = (
            f"primary {fallback_from} failed, adopted from {quote_source}; "
            if en
            else f"主源 {fallback_from} 失败，已由 {quote_source} 接管；"
        )
    body = (
        "; ".join("; ".join(items) for items in groups.values())
        if en
        else "；".join("；".join(items) for items in groups.values())
    )
    return f"{prefix}{body}"


_STATUS_TEXT_ZH = {
    NEWS_STATUS_SUCCESS_WITH_RESULTS: "新闻检索成功：取得 {total} 条结果",
    NEWS_STATUS_SUCCESS_EMPTY: "新闻检索成功但未命中相关结果，本次分析无新闻证据",
    NEWS_STATUS_PARTIAL_FAILURE: "新闻检索部分维度失败：已取得 {total} 条结果，失败维度 {failed_dims}",
    NEWS_STATUS_ALL_FAILED: "新闻检索失败：所有维度均未成功，本次分析无新闻证据",
    NEWS_STATUS_UNAVAILABLE: "新闻检索不可用：本次分析未执行新闻搜索，无新闻证据",
}

_STATUS_TEXT_EN = {
    NEWS_STATUS_SUCCESS_WITH_RESULTS: "News search succeeded: {total} results retrieved",
    NEWS_STATUS_SUCCESS_EMPTY: "News search succeeded but matched nothing; no news evidence in this analysis",
    NEWS_STATUS_PARTIAL_FAILURE: "News search partially failed: {total} results kept; failed dimensions {failed_dims}",
    NEWS_STATUS_ALL_FAILED: "News search failed: every dimension failed; no news evidence in this analysis",
    NEWS_STATUS_UNAVAILABLE: "News search unavailable: no news was retrieved for this analysis",
}


def _failed_dimension_labels(dimensions: Any) -> List[str]:
    """失败披露从实际失败的尝试派生（复审二次意见）：保留维度名与渠道名。

    部分失败下选中响应可能成功（空/命中），按选中口径列维度会得到空标签；
    这里以每个维度真实失败的尝试为准，渠道名取最后失败的尝试（伪渠道名
    回退为尝试证据中的真实供应商）。
    """
    labels: List[str] = []
    for dim in dimensions or []:
        if not isinstance(dim, Mapping):
            continue
        failed_attempts: List[Dict[str, Any]] = [
            dict(attempt)
            for attempt in (dim.get("attempts") or [])
            if isinstance(attempt, Mapping) and not attempt.get("success")
        ]
        if not failed_attempts and not dim.get("success"):
            # 旧形状（无 attempts）按选中口径兜底
            failed_attempts = [dict(dim)]
        if not failed_attempts:
            continue
        dimension_name = str(dim.get("dimension") or "")
        provider = _display_provider(
            failed_attempts[-1].get("provider"),
            [failed_attempts[-1]],
        )
        labels.append(f"{dimension_name}({provider})" if provider else dimension_name)
    return labels


def render_news_status_text(
    news_outcome: Mapping[str, Any],
    *,
    report_language: str = "zh",
) -> str:
    """把新闻检索状态渲染为一句可读文案（提示词/通知/诊断共用）。"""
    status = str(news_outcome.get("status") or NEWS_STATUS_UNAVAILABLE)
    failed_dims = _failed_dimension_labels(news_outcome.get("dimensions"))
    template_zh = _STATUS_TEXT_ZH.get(status)
    template = (
        template_zh
        if str(report_language).lower() != "en"
        else _STATUS_TEXT_EN.get(status)
    )
    if template is None:
        return ""
    total = _safe_count(news_outcome.get("total_results"))
    return template.format(
        total=total,
        failed_dims="、".join(failed_dims) if template_zh else ", ".join(failed_dims),
    )


__all__ = [
    "NEWS_STATUS_SUCCESS_WITH_RESULTS",
    "NEWS_STATUS_SUCCESS_EMPTY",
    "NEWS_STATUS_PARTIAL_FAILURE",
    "NEWS_STATUS_ALL_FAILED",
    "NEWS_STATUS_UNAVAILABLE",
    "NEWS_STATUS_VALUES",
    "RUN_METADATA_VERSION",
    "ADOPTED_NEWS_MAX_ITEMS",
    "ADOPTED_NEWS_SNIPPET_LIMIT",
    "INTEL_DISPLAY_ORDER",
    "INTEL_MAX_RESULTS_PER_DIMENSION",
    "INTEL_SNIPPET_LIMIT",
    "prompt_intel_snippet",
    "NEWS_EVIDENCE_CLASS_ADOPTED",
    "NEWS_EVIDENCE_CLASS_SUPPLEMENT",
    "NEWS_EVIDENCE_CLASS_UNKNOWN",
    "NEWS_EVIDENCE_STATUS_FROZEN",
    "NEWS_EVIDENCE_STATUS_UNKNOWN",
    "AGENT_NEWS_TOOLS",
    "normalize_error_category",
    "build_news_outcome_from_intel",
    "build_news_outcome_from_agent_log",
    "build_adopted_news_from_intel",
    "build_adopted_news_from_agent_log",
    "normalize_adopted_news",
    "build_adopted_quote_provenance",
    "compose_report_run_metadata",
    "parse_report_run_metadata",
    "news_status_line_for_result",
    "render_news_status_text",
    "render_adopted_quote_provenance_text",
]
