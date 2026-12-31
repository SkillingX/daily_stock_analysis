import unittest
from datetime import datetime, timedelta
from unittest.mock import MagicMock, patch

from src.search_service import SearchResponse, SearchResult, SearchService
def _result(
    title: str,
    published_date: str | None,
    *,
    snippet: str = "snippet",
    url: str | None = None,
    source: str = "example.com",
) -> SearchResult:
    return SearchResult(
        title=title,
        snippet=snippet,
        url=url or f"https://example.com/{title}",
        source=source,
        published_date=published_date,
    )


def _response(results) -> SearchResponse:
    return SearchResponse(
        query="test",
        results=results,
        provider="Mock",
        success=True,
    )


class SearchDedupTestCase(unittest.TestCase):
    """Tests for strategy window and strict published_date filtering."""

    def _create_service_with_mock_provider(
        self,
        *,
        news_max_age_days: int = 3,
        news_strategy_profile: str = "short",
        response: SearchResponse | None = None,
    ):
        service = SearchService(
            minimax_keys=["dummy_key"],
            searxng_public_instances_enabled=False,
            news_max_age_days=news_max_age_days,
            news_strategy_profile=news_strategy_profile,
        )
        mock_search = MagicMock(
            return_value=response
            or _response([_result("default", datetime.now().date().isoformat())])
        )
        service._providers[0].search = mock_search
        return service, mock_search

    def test_title_dedup_and_normalized_limit(self) -> None:
        """Collapse duplicate titles before limiting results."""
        today = datetime.now().date()
        two_days_ago = (today - timedelta(days=2)).isoformat()
        service, _ = self._create_service_with_mock_provider(
            news_max_age_days=7,
            news_strategy_profile="medium",
        )
        filtered = service._filter_news_response(
            _response([
                _result("贵州茅台 分红预案!", today.isoformat()),
                _result("贵州茅台分红预案", today.isoformat()),
                _result("贵州茅台 产能扩建", two_days_ago),
            ]),
            search_days=7,
            max_results=5,
            log_scope="dedup_test",
        )
        self.assertEqual(
            [item.title for item in filtered.results],
            ["贵州茅台 分红预案!", "贵州茅台 产能扩建"],
        )

        normalized = service._normalize_and_limit_response(
            _response([
                _result("Same Title", today.isoformat()),
                _result("same-title!", today.isoformat()),
                _result("Second Story", None),
            ]),
            max_results=2,
        )
        self.assertEqual(
            [item.title for item in normalized.results],
            ["Same Title", "Second Story"],
        )

    def test_title_dedup_keeps_direction_and_later_official_copy(self) -> None:
        """Dedup must not merge signed figures or hide a later official page."""
        service, _ = self._create_service_with_mock_provider()
        self.assertNotEqual(
            service._dedup_title_key("贵州茅台 Q3净利同比+5%"),
            service._dedup_title_key("贵州茅台 Q3净利同比-5%"),
        )

        today = datetime.now().date().isoformat()
        response = service._filter_news_response(
            _response([
                _result(
                    "贵州茅台关于回购股份的公告",
                    today,
                    snippet="官方版 安卓版 立即下载 52MB",
                    url="https://example.com/download/app",
                ),
                _result(
                    "贵州茅台关于回购股份的公告！",
                    today,
                    snippet="上交所正式公告",
                    url="https://www.sse.com.cn/disclosure/announcement",
                ),
            ]),
            search_days=7,
            max_results=1,
            log_scope="official_copy_after_duplicate",
        )
        self.assertEqual(
            response.results[0].url,
            "https://www.sse.com.cn/disclosure/announcement",
        )

    def test_title_dedup_preserves_unicode_direction_and_dated_evidence(self) -> None:
        service, _ = self._create_service_with_mock_provider()
        self.assertNotEqual(
            service._dedup_title_key("贵州茅台净利同比5%"),
            service._dedup_title_key("贵州茅台净利同比−5%"),
        )

        today = datetime.now().date()
        response = service._deduplicate_news_response(
            _response([
                _result("白酒行业周报", (today - timedelta(days=7)).isoformat()),
                _result("白酒行业周报！", today.isoformat()),
                _result(
                    "白酒行业周报",
                    None,
                    source="上交所",
                    url="https://www.sse.com.cn/disclosure/announcement",
                ),
            ]),
            max_results=5,
        )
        self.assertEqual(
            [item.published_date for item in response.results],
            [(today - timedelta(days=7)).isoformat(), today.isoformat()],
        )

    def test_industry_admits_relevant_copies_before_title_dedup(self) -> None:
        today = datetime.now().date().isoformat()
        news = _response([
            _result("白酒销量观察", None, snippet="贵州茅台销量继续增长", url="https://example.com/sales"),
            _result("白酒销量观察", today, snippet="今天天气晴朗", url="https://example.com/weather"),
            _result("贵州茅台产品销售公告", today),
        ])
        service, mock_search = self._create_service_with_mock_provider(response=news)
        with patch("src.search_service.time.sleep"):
            industry = service.search_comprehensive_intel("600519", "贵州茅台", max_searches=6, profile="business")["industry"]

        self.assertIn("https://example.com/sales", [item.url for item in industry.results])
        self.assertNotIn("https://example.com/weather", [item.url for item in industry.results])
        self.assertEqual(mock_search.call_args.kwargs["days"], service.ANALYTICAL_INTEL_LOOKBACK_DAYS)

    def test_stock_news_admits_related_copy_before_merging_same_day_titles(self) -> None:
        today = datetime.now().date().isoformat()
        service, _ = self._create_service_with_mock_provider(response=_response([
            _result("销量观察", today, snippet="今天天气晴朗", url="https://example.com/weather"),
            _result("销量观察", today, snippet="贵州茅台 600519 销量增长", url="https://example.com/sales"),
        ]))

        response = service.search_stock_news("600519", "贵州茅台")

        self.assertEqual([item.url for item in response.results], ["https://example.com/sales"])


def test_dedup_preserves_diagnostics_empty_titles_and_values():
    service = SearchService()
    response = _response([_result(x, "2026-12-02") for x in ("", "", "增长 0.5%", "增长5%", "增长 5%！")])
    response.attempts = [{"provider": "test", "result_count": 5, "success": True}]
    response.error_category = "partial"
    response.malformed_rows = 3
    result = service._deduplicate_news_response(response, max_results=7)
    assert len(result.results) == 4 and result.attempts == response.attempts
    assert result.error_category == "partial" and result.malformed_rows == 3


def test_bounded_article_dates(monkeypatch):
    import requests
    from src.services import sector_analysis_service as sector

    service = SearchService(verify_source_dates=True)
    urls = ["https://www.stcn.com/article/2026-01-01/123.html", "https://www.cls.cn/detail/123",
            "https://finance.sina.com.cn/news/test"]
    calls = []

    def get(url, **kwargs):
        assert kwargs["allow_redirects"] is False
        calls.append(url)
        r = requests.Response()
        r.url = url
        r.status_code = 200
        r._content = b'<html><head><meta property="article:published_time" content="2026-12-02T09:00:00+08:00"></head></html>'
        r._content_consumed = True
        return r

    monkeypatch.setattr(sector.requests, "get", get)
    response = _response([_result("标题", None, url=url) for url in urls])
    probes = []
    result = service._verify_publication_dates(response, probes)
    assert result.results[0].published_date is None  # URL 日期冲突
    assert result.results[1].published_date == "2026-12-02"
    assert result.results[2].published_date is None
    service._verify_publication_dates(response, probes)
    assert calls == urls[:2]

    for status in (403, 302):
        def blocked(url, **kwargs):
            r = get(url, **kwargs)
            r.status_code = status
            r.headers["Location"] = "http://127.0.0.1/"
            return r

        monkeypatch.setattr(sector.requests, "get", blocked)
        calls.clear()
        result = service._verify_publication_dates(response, [])
        assert calls == urls[:2] and not any(x.published_date for x in result.results)


def test_incomplete_article_date_cannot_inherit_fetch_day():
    from src.services.sector_research import extract_article_date_evidence
    for partial in ("12:11", "2026-08"):
        html = f'<html><head><meta property="article:published_time" content="{partial}"></head></html>'
        evidence = extract_article_date_evidence(html, "https://www.cls.cn/detail/123")
        assert evidence.raw_basis is None


def test_extreme_age_and_arrows():
    assert SearchService._normalize_news_publish_date("999999999999 days ago") is None
    assert SearchService._dedup_title_key("净利↑5%") != SearchService._dedup_title_key("净利↓5%")
