# -*- coding: utf-8 -*-
"""退役搜索渠道回归（issue #132）。

套餐搜索入口只装配 MiniMax 或智谱 Coding Plan。Bocha、Brave、SerpAPI、
Anspire Search、SearXNG 适配器与 html_scrape 公开网页搜索回退实现已删除。
本文件从正常 ``SearchService`` 入口离线覆盖默认套餐的旧位置参数、仅配置遗留
Key，以及 MiniMax 套餐失败、空结果与遗留参数并存的场景；智谱侧的失败、空结果
与公告场景放在 ``tests/test_zhipu_search.py``，复用该文件现有的 ``zhipu_wire``。

用例挂载现有 ``offline_egress_guard``：只替换套餐自身的传输终端，其余任何
非 loopback 出站（含 searx.space 公网自动发现与网页搜索回退）都会让测试失败。
"""
from __future__ import annotations

import importlib
from datetime import date, timedelta
from unittest.mock import patch

import pytest

from src import search_service
from src.agent.tools import policy_minesweeper_tools as pmt
from src.config import Config
from src.search_service import (
    MiniMaxSearchProvider,
    SearchService,
    fetch_url_content,
)

RETIRED_ADAPTERS = (
    "SerpAPISearchProvider",
    "BochaSearchProvider",
    "AnspireSearchProvider",
    "BraveSearchProvider",
    "SearXNGSearchProvider",
)

# 旧关键字参数与旧环境变量读取保持兼容：残留值不构成搜索能力。
LEGACY_KEYS = dict(
    tavily_keys=["leftover"],
    anspire_keys=["leftover"],
    bocha_keys=["leftover"],
    brave_keys=["leftover"],
    serpapi_keys=["leftover"],
    searxng_public_instances_enabled=True,
)


class _WireResponse:
    """MiniMax HTTP 终端的离线响应。"""

    def __init__(self, status_code: int = 200, payload: dict[str, object] | None = None, text: str = ""):
        self.status_code = status_code
        self._payload: dict[str, object] | None = payload
        self.text = text
        self.headers = {
            "content-type": "application/json" if payload is not None else "text/plain"
        }

    def json(self) -> dict[str, object] | None:
        return self._payload


def _organic_row(title: str, url: str, days_ago: int = 0) -> dict[str, str]:
    return {
        "title": title,
        "link": url,
        "snippet": f"{title} 摘要",
        "date": (date.today() - timedelta(days=days_ago)).isoformat(),
    }


def _minimax_ok(*organic: dict[str, str]) -> _WireResponse:
    return _WireResponse(payload={"base_resp": {"status_code": 0}, "organic": list(organic)})


def _install_minimax_wire(
    monkeypatch, *responses: _WireResponse
) -> list[tuple[str, dict[str, str], dict[str, object]]]:
    """只替换 MiniMax HTTP 终端；解析、排序、时效过滤与缓存走真实代码。"""
    calls: list[tuple[str, dict[str, str], dict[str, object]]] = []

    def post(url, *, headers, json, timeout):
        calls.append((url, headers, json))
        return responses[min(len(calls) - 1, len(responses) - 1)]

    monkeypatch.setattr(search_service, "_post_with_retry", post)
    return calls


def test_retired_adapters_and_html_fallback_module_are_removed():
    for name in RETIRED_ADAPTERS:
        assert not hasattr(search_service, name), name
    with pytest.raises(ModuleNotFoundError):
        importlib.import_module("src.services.html_scrape_news")


@pytest.mark.usefixtures("offline_egress_guard")
def test_default_minimax_serves_search_through_legacy_positional_args(monkeypatch):
    calls = _install_minimax_wire(
        monkeypatch,
        _minimax_ok(_organic_row("贵州茅台公告", "http://www.cninfo.com.cn/ann/x.html")),
    )
    # 旧位置参数顺序不变：前五位留给已停用渠道的 Key，第六位仍是 MiniMax。
    service = SearchService(None, None, None, None, None, ["fixture-minimax-key"])

    response = service.search_stock_events("600519", "贵州茅台")

    assert [provider.name for provider in service._providers] == ["MiniMax"]
    assert response.success and response.provider == "MiniMax"
    assert response.results[0].url == "http://www.cninfo.com.cn/ann/x.html"
    assert response.results[0].source == "cninfo.com.cn"
    assert [call[0] for call in calls] == [MiniMaxSearchProvider.API_ENDPOINT]
    assert calls[0][1]["Authorization"] == "Bearer fixture-minimax-key"


@pytest.mark.usefixtures("offline_egress_guard")
def test_only_legacy_keys_leave_search_unavailable_without_outbound(monkeypatch):
    calls = _install_minimax_wire(monkeypatch)
    service = SearchService(**LEGACY_KEYS)

    assert service._providers == []
    assert not service.is_available
    news = service.search_stock_news("600519", "贵州茅台")
    events = service.search_stock_events("600519", "贵州茅台")
    price = service.search_stock_price_fallback("600519", "贵州茅台")

    assert not news.success and news.results == []
    assert not events.success and events.results == []
    assert not price.success and price.results == []
    assert service.search_comprehensive_intel("600519", "贵州茅台") == {}
    assert calls == []


@pytest.mark.usefixtures("offline_egress_guard")
def test_singleton_with_only_legacy_env_keys_stays_unavailable(monkeypatch):
    calls = _install_minimax_wire(monkeypatch)
    config = Config(
        tavily_api_keys=["leftover"],
        anspire_api_keys=["leftover"],
        bocha_api_keys=["leftover"],
        brave_api_keys=["leftover"],
        serpapi_keys=["leftover"],
        searxng_base_urls=["https://searx.fixture.invalid"],
    )
    monkeypatch.setattr("src.config.get_config", lambda: config)
    search_service.reset_search_service()
    try:
        service = search_service.get_search_service()

        assert not config.has_search_capability_enabled()
        assert not service.is_available
        assert not service.search_stock_news("600519", "贵州茅台").success
        assert calls == []
    finally:
        search_service.reset_search_service()


@pytest.mark.usefixtures("offline_egress_guard")
def test_minimax_failure_with_legacy_keys_does_not_fall_back(monkeypatch):
    calls = _install_minimax_wire(
        monkeypatch, _WireResponse(status_code=500, text="upstream unavailable")
    )
    service = SearchService(
        minimax_keys=["fixture-minimax-key"],
        searxng_base_urls=["https://searx.fixture.invalid"],
        **LEGACY_KEYS,
    )

    news = service.search_stock_news("600519", "贵州茅台")
    events = service.search_stock_events("600519", "贵州茅台")

    assert not news.success and news.results == []
    assert not events.success and events.results == []
    # 两次入口各只到达 MiniMax 端点一次：公网实例发现、自建实例与网页搜索回退零出站。
    assert [call[0] for call in calls] == [MiniMaxSearchProvider.API_ENDPOINT] * 2


@pytest.mark.usefixtures("offline_egress_guard")
@pytest.mark.parametrize(
    "organic",
    [
        pytest.param([], id="empty-organic"),
        pytest.param(
            [_organic_row("旧新闻", "https://old.example.com/a.html", days_ago=4000)],
            id="expired-rows-only",
        ),
    ],
)
def test_minimax_empty_results_with_legacy_keys_do_not_fall_back(monkeypatch, organic):
    calls = _install_minimax_wire(monkeypatch, _minimax_ok(*organic))
    service = SearchService(minimax_keys=["fixture-minimax-key"], **LEGACY_KEYS)

    response = service.search_stock_news("600519", "贵州茅台")

    assert response.success and response.results == []
    assert [call[0] for call in calls] == [MiniMaxSearchProvider.API_ENDPOINT]


@pytest.mark.usefixtures("offline_egress_guard")
def test_policy_announcement_tool_returns_plan_source_urls(monkeypatch):
    calls = _install_minimax_wire(
        monkeypatch,
        _minimax_ok(
            _organic_row("贵州茅台重大合同公告", "http://www.cninfo.com.cn/ann/x.html"),
            _organic_row("腾讯证券报道", "http://finance.qq.com/a.html"),
        ),
    )
    service = SearchService(minimax_keys=["fixture-minimax-key"], **LEGACY_KEYS)
    monkeypatch.setattr(pmt, "_get_announcement_search_service", lambda: service)

    result = pmt._handle_search_company_announcements("600519", "贵州茅台")

    assert "error" not in result
    assert result["provider"] == "MiniMax"
    assert [item["url"] for item in result["announcements"]] == [
        "http://www.cninfo.com.cn/ann/x.html",
        "http://finance.qq.com/a.html",
    ]
    assert [item["source"] for item in result["announcements"]] == [
        "cninfo.com.cn",
        "finance.qq.com",
    ]
    assert [item["is_official"] for item in result["announcements"]] == [True, False]
    assert [call[0] for call in calls] == [MiniMaxSearchProvider.API_ENDPOINT]


@pytest.mark.usefixtures("offline_egress_guard")
def test_policy_announcement_tool_marks_pending_when_no_plan_is_configured(monkeypatch):
    service = SearchService(**LEGACY_KEYS)
    monkeypatch.setattr(pmt, "_get_announcement_search_service", lambda: service)

    result = pmt._handle_search_company_announcements("600519", "贵州茅台")

    assert "待核验" in result["error"]
    assert "SERPAPI" not in result["error"]
    assert "MiniMax" in result["error"] and "智谱" in result["error"]
    assert "announcements" not in result


def test_policy_announcement_tool_description_points_at_retained_plan_search():
    tool = next(
        t for t in pmt.ALL_POLICY_MINESWEEPER_TOOLS if t.name == "search_company_announcements"
    )
    assert "SERPAPI" not in tool.description
    assert "MiniMax" in tool.description and "智谱" in tool.description


class _FakeArticle:
    def __init__(self, text: str) -> None:
        self.text = text
        self.downloaded = False
        self.parsed = False

    def download(self) -> None:
        self.downloaded = True

    def parse(self) -> None:
        self.parsed = True


def test_fetch_url_content_reads_article_text_with_requested_timeout():
    article = _FakeArticle("  第一段  \n\n   \n第二段  \n")
    with (
        patch.object(search_service, "Article", return_value=article) as article_cls,
        patch.object(search_service, "Config") as config_cls,
    ):
        text = fetch_url_content("https://example.com/a.html", timeout=3)

    assert text == "第一段\n第二段"
    assert article.downloaded and article.parsed
    assert article_cls.call_args.args == ("https://example.com/a.html",)
    assert article_cls.call_args.kwargs["language"] == "zh"
    assert config_cls.return_value.request_timeout == 3


def test_fetch_url_content_bounds_length_and_fails_open():
    with (
        patch.object(search_service, "Article", return_value=_FakeArticle("字" * 2000)),
        patch.object(search_service, "Config"),
    ):
        assert len(fetch_url_content("https://example.com/long.html")) == 1500
    with (
        patch.object(search_service, "Article", side_effect=OSError("site down")),
        patch.object(search_service, "Config"),
    ):
        assert fetch_url_content("https://example.com/down.html") == ""
