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

import json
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
) -> Dict[str, Any]:
    """组合 version=1 的 run_metadata 信封（本模块契约的持久化形状）。"""
    return {
        "version": RUN_METADATA_VERSION,
        "query_id": query_id,
        "stock_code": stock_code,
        "news": dict(news_outcome),
        "adopted_quote_fields": quote_provenance,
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


def _short_observed_time(observed_at: Any) -> Optional[str]:
    """观测时间的紧凑展示；None（未知）保持未知。"""
    if not isinstance(observed_at, str) or not observed_at:
        return None
    return observed_at[:16].replace("T", " ")


def render_adopted_quote_provenance_text(
    provenance: Any,
    *,
    report_language: str = "zh",
) -> str:
    """把已采用行情字段溯源渲染为一行紧凑披露（重建 Markdown 与 Web 共用）。

    同源同时点的字段折叠为一组，不逐字段堆砌；补充采纳的字段单独标注；
    未知观测时间如实标注；主源失败的整源接管在组前缀披露。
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
        observed = _short_observed_time(record.get("observed_at"))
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
    "AGENT_NEWS_TOOLS",
    "normalize_error_category",
    "build_news_outcome_from_intel",
    "build_news_outcome_from_agent_log",
    "build_adopted_quote_provenance",
    "compose_report_run_metadata",
    "parse_report_run_metadata",
    "news_status_line_for_result",
    "render_news_status_text",
    "render_adopted_quote_provenance_text",
]
