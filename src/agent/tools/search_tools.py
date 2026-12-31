# -*- coding: utf-8 -*-
"""
Search tools — wraps SearchService methods as agent-callable tools.

Tools:
- search_stock_news: search latest stock news
- search_comprehensive_intel: multi-dimensional intelligence search
"""

from __future__ import annotations

import logging
from typing import Any, Dict, List, Optional

from src.agent.tools.registry import ToolParameter, ToolDefinition

logger = logging.getLogger(__name__)


def _get_db():
    """Lazy import for DatabaseManager."""
    from src.storage import get_db

    return get_db()


def _get_search_service():
    """Return shared SearchService singleton."""
    from src.search_service import get_search_service

    return get_search_service()


def _web_unavailable() -> dict[str, Any]:
    # 只告知能力边界，不把目录标题、序号或临时链接带回模型。
    from src.config import get_config

    result: dict[str, Any] = {
        "error": "No search engine available (no API keys configured)",
        "error_category": "unavailable", "success": False,
    }
    if getattr(get_config(), "ifind_http_announcements", False):
        result["announcement_scope"] = "local_report_only"
    return result


def _canonical_search_code(stock_code: str) -> str:
    from data_provider.base import canonical_stock_code, normalize_stock_code

    return canonical_stock_code(normalize_stock_code(str(stock_code or "").strip()))


def _persist_news_response(
    *,
    stock_code: str,
    stock_name: str,
    dimension: str,
    response,
    source_type: Optional[str] = None,
    reliability_hint: Optional[str] = None,
) -> None:
    """Best-effort news persistence for Agent search tools.

    新报告来源等级只用 ``primary / news / industry / inferred / unverified``。
    ``reliability_hint`` 可传 ``high / medium / low / unverified``。
    已存行保持原值可读，本函数不改写历史行，也不把未知等级替换成 primary。
    老调用方不传 → 写 NULL。
    """
    if (
        not response
        or not getattr(response, "success", False)
        or not getattr(response, "results", None)
    ):
        return

    code = _canonical_search_code(stock_code)
    try:
        saved_count = _get_db().save_news_intel(
            code=code,
            name=stock_name,
            dimension=dimension,
            query=response.query,
            response=response,
            query_context=None,
            source_type=source_type,
            reliability_hint=reliability_hint,
        )
        logger.info(
            "Agent news intel persisted for %s (dimension=%s, source_type=%s, "
            "reliability=%s, new_records=%s)",
            code,
            dimension,
            source_type,
            reliability_hint,
            saved_count,
        )
    except Exception as exc:
        logger.warning(
            "Agent news intel persistence failed for %s (dimension=%s, source_type=%s): %s",
            code,
            dimension,
            source_type,
            exc,
        )


def _handle_search_stock_news(stock_code: str, stock_name: str) -> dict[str, Any]:
    """Search latest news for a stock."""
    service = _get_search_service()

    if not service.is_available:
        return _web_unavailable()

    response = service.search_stock_news(stock_code, stock_name, max_results=5)

    # issue #173 二次复审：有界尝试证据原样转发（无原始文本），缓存命中
    # 与提前返回路径也在生产者侧挂载后到达这里。
    raw_attempts = getattr(response, "attempts", None)
    attempts = [dict(a) for a in (raw_attempts or []) if isinstance(a, dict)]

    if not response.success:
        # issue #173 复审：工具输出只携带稳定错误类别（允许集合码），
        # 不携带供应商原始异常字符串。
        from src.services.report_input_status import normalize_error_category

        return {
            "query": response.query,
            "success": False,
            "error_category": normalize_error_category(response.error_category)
            or "provider_error",
            "error": "search failed",
            "attempts": attempts,
        }

    _persist_news_response(
        stock_code=stock_code,
        stock_name=stock_name,
        dimension="latest_news",
        response=response,
    )

    return {
        "query": response.query,
        "provider": response.provider,
        "success": True,
        "results_count": len(response.results),
        "attempts": attempts,
        "results": [
            {
                "title": r.title,
                "snippet": r.snippet,
                "url": r.url,
                "source": r.source,
                "published_date": r.published_date,
            }
            for r in response.results
        ],
    }


search_stock_news_tool = ToolDefinition(
    name="search_stock_news",
    description="Search for the latest news articles about a specific stock. "
    "Requires both stock_code and stock_name for accurate search. "
    "Returns news titles, snippets, sources, and URLs.",
    parameters=[
        ToolParameter(
            name="stock_code",
            type="string",
            description="Stock code, e.g., '600519'",
        ),
        ToolParameter(
            name="stock_name",
            type="string",
            description="Stock name in Chinese, e.g., '贵州茅台'",
        ),
    ],
    handler=_handle_search_stock_news,
    category="search",
)


# ============================================================
# search_comprehensive_intel
# ============================================================


def _intel_top_status(dimensions: dict[str, dict[str, Any]]) -> str:
    """按已核验维度成败发布综合情报的安全顶层状态（issue #174 复审）。

    全败 → ``failed``（不再伪装成功满足层级覆盖）；一成一败 → ``partial``；
    全成（含合法空维度）→ ``ok``。分类器据此定终态；#173 reducer 仍按
    维度聚合，兼容。
    """
    dimension_success = [bool(d.get("success")) for d in dimensions.values()]
    failed_count = dimension_success.count(False)
    if failed_count == 0:
        return "ok"
    if failed_count == len(dimension_success):
        return "failed"
    return "partial"


def _handle_search_comprehensive_intel(
    stock_code: str, stock_name: str, *, profile: str = "comprehensive"
) -> dict[str, Any]:
    """Multi-dimensional intelligence search."""
    from src.services.report_input_status import normalize_error_category

    service = _get_search_service()

    if not service.is_available:
        return _web_unavailable()

    intel_results = service.search_comprehensive_intel(
        stock_code=stock_code,
        stock_name=stock_name,
        max_searches=3 if profile == "business" else 6,
        profile=profile,
    )

    if not intel_results:
        return {
            "error": "Comprehensive intel search returned no results",
            "error_category": "provider_error",
            "success": False,
        }

    # Format into readable report
    report = service.format_intel_report(intel_results, stock_name) if profile != "business" else None

    # Also return structured data
    # issue #173 复审：成功与失败维度都输出结构化证据
    # （success/provider/results_count/error_category），失败维度不再静默
    # 丢弃；错误只用稳定类别码，不携带供应商原始字符串。
    # issue #175 复审：非 business profile 的结构化条数与 report 文本投影
    # 同源（INTEL_MAX_RESULTS_PER_DIMENSION=4）——文本含前 4 条时 payload
    # 也带前 4 条，冻结证据不会遗漏模型实际看到的第 4 条；
    # business profile 维持每维 3 条的紧凑 wire。
    from src.services.report_input_status import INTEL_MAX_RESULTS_PER_DIMENSION

    per_dim_limit = (
        3 if profile == "business" else INTEL_MAX_RESULTS_PER_DIMENSION
    )
    dimensions = {}
    for dim_name, response in intel_results.items():
        response = response if response else None
        success = bool(getattr(response, "success", False))
        provider = str(getattr(response, "provider", None) or "unknown")
        error_category = (
            None
            if success
            else normalize_error_category(getattr(response, "error_category", None))
            or "provider_error"
        )
        if success:
            _persist_news_response(
                stock_code=stock_code,
                stock_name=stock_name,
                dimension=dim_name,
                response=response,
            )
            dimensions[dim_name] = {
                "query": response.query,
                "provider": provider,
                "success": True,
                "results_count": len(response.results),
                "attempts": [
                    dict(a)
                    for a in (getattr(response, "attempts", None) or [])
                    if isinstance(a, dict)
                ],
                "results": [
                    {
                        "title": r.title,
                        "snippet": r.snippet,
                        "source": r.source,
                        "url": r.url,
                        "published_date": r.published_date,
                    }
                    for r in response.results[:per_dim_limit]
                ],
            }
        else:
            dimensions[dim_name] = {
                "query": getattr(response, "query", ""),
                "provider": provider,
                "success": False,
                "results_count": 0,
                "results": [],
                "error_category": error_category,
                "attempts": [
                    dict(a)
                    for a in (getattr(response, "attempts", None) or [])
                    if isinstance(a, dict)
                ],
            }

    if profile == "business":
        seen: list[dict[str, Any]] = []
        for dimension in dimensions.values():
            records = dimension["results"]
            unique = []
            for record in records:
                if record not in seen:
                    unique.append(record)
                    seen.append(record)
            dimension["results"] = unique
            dimension["results_count"] = len(unique)
            dimension["duplicate_results_omitted"] = len(records) - len(unique)
        return {"status": _intel_top_status(dimensions), "dimensions": dimensions}
    return {"status": _intel_top_status(dimensions), "report": report, "dimensions": dimensions}


search_comprehensive_intel_tool = ToolDefinition(
    name="search_comprehensive_intel",
    description="Multi-dimensional intelligence search: latest news, market analysis, "
    "risk checking, earnings outlook, and industry trends for a stock. "
    "Returns a formatted report and structured results.",
    parameters=[
        ToolParameter(
            name="stock_code",
            type="string",
            description="Stock code, e.g., '600519'",
        ),
        ToolParameter(
            name="stock_name",
            type="string",
            description="Stock name in Chinese, e.g., '贵州茅台'",
        ),
    ],
    handler=_handle_search_comprehensive_intel,
    category="search",
)


ALL_SEARCH_TOOLS = [
    search_stock_news_tool,
    search_comprehensive_intel_tool,
]
