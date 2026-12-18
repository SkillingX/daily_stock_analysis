# -*- coding: utf-8 -*-
"""Issue #173：报告输入状态共享契约（新闻检索结果状态 + 已采用行情字段溯源）。

覆盖四类溯源回放（工单验收第 3 条）：
- 主源全失败（整源 fallback，全部字段来自次源）；
- 主次源分别填不同字段（补充合并，逐字段来源不同）；
- 主次源观测时点不同（observed_at 各自保留）；
- 未知时间（observed_at=None 如实保留为 null）。
"""

import json
import os
import sys
import unittest
from datetime import datetime, timedelta, timezone
from typing import Any, Dict, Optional

sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), "..")))

from src.search_service import SearchResponse, SearchResult
from src.services.report_input_status import (
    NEWS_STATUS_SUCCESS_WITH_RESULTS,
    NEWS_STATUS_SUCCESS_EMPTY,
    NEWS_STATUS_PARTIAL_FAILURE,
    NEWS_STATUS_ALL_FAILED,
    NEWS_STATUS_UNAVAILABLE,
    build_news_outcome_from_intel,
    build_news_outcome_from_agent_log,
    build_adopted_quote_provenance,
    compose_report_run_metadata,
    parse_report_run_metadata,
    render_adopted_quote_provenance_text,
    render_news_status_text,
)


def _resp(
    *,
    success: bool,
    count: int = 0,
    provider: str = "bocha",
    error: Optional[str] = None,
    error_category: Optional[str] = None,
) -> SearchResponse:
    results = [
        SearchResult(title=f"t{i}", snippet="s", url=f"u{i}", source="测试源")
        for i in range(count)
    ]
    return SearchResponse(
        query="q",
        results=results,
        provider=provider,
        success=success,
        error_message=error,
        error_category=error_category,
    )


def _iso(seconds_ago: int) -> str:
    """相对当前 UTC 时间的 ISO 时间戳，避免 TTL 新鲜度判定受墙钟漂移影响。"""
    moment = datetime.now(timezone.utc) - timedelta(seconds=seconds_ago)
    return moment.isoformat()


def _quote(**overrides: Any) -> Any:
    """构造带 field_meta 记录的 UnifiedRealtimeQuote 形状。"""
    from data_provider.realtime_types import RealtimeSource, UnifiedRealtimeQuote

    fields: Dict[str, Any] = dict(
        code="600519",
        name="贵州茅台",
        source=RealtimeSource.EFINANCE,
        price=10.0,
        provider_timestamp=None,
        fetched_at=_iso(0),
        field_meta={},
    )
    observed = _iso(5)
    fields["provider_timestamp"] = observed
    fields["field_meta"] = {
        "current_price": {
            "field": "current_price",
            "value": 10.0,
            "source": "efinance",
            "observed_at": observed,
            "selection_reason": "primary",
            "is_stale": False,
        }
    }
    fields.update(overrides)
    return UnifiedRealtimeQuote(**fields)


class NewsOutcomeFromIntelTestCase(unittest.TestCase):
    """普通路径：search_comprehensive_intel 结果 → 新闻检索状态。"""

    def test_success_with_results(self) -> None:
        intel = {
            "latest_news": _resp(success=True, count=3),
            "risk_check": _resp(success=True, count=0),
        }
        outcome = build_news_outcome_from_intel(intel, service_available=True)
        self.assertEqual(outcome["status"], NEWS_STATUS_SUCCESS_WITH_RESULTS)
        self.assertEqual(outcome["total_results"], 3)
        self.assertEqual(outcome["attempted_dimensions"], 2)
        self.assertTrue(outcome["service_available"])

    def test_success_empty(self) -> None:
        intel = {
            "latest_news": _resp(success=True, count=0),
            "risk_check": _resp(success=True, count=0),
        }
        outcome = build_news_outcome_from_intel(intel, service_available=True)
        self.assertEqual(outcome["status"], NEWS_STATUS_SUCCESS_EMPTY)
        self.assertEqual(outcome["total_results"], 0)

    def test_partial_failure(self) -> None:
        intel = {
            "latest_news": _resp(success=True, count=2),
            "risk_check": _resp(success=False, error="搜索失败"),
        }
        outcome = build_news_outcome_from_intel(intel, service_available=True)
        self.assertEqual(outcome["status"], NEWS_STATUS_PARTIAL_FAILURE)
        failed = [d for d in outcome["dimensions"] if not d["success"]]
        self.assertEqual(len(failed), 1)
        self.assertEqual(failed[0]["dimension"], "risk_check")
        # 自由文本不进产出：无稳定类别码的自由文本折叠为 provider_error
        self.assertEqual(failed[0]["error_category"], "provider_error")
        self.assertNotIn("搜索失败", json.dumps(outcome, ensure_ascii=False))

    def test_all_failed(self) -> None:
        intel = {
            "latest_news": _resp(success=False, error="超时"),
            "risk_check": _resp(success=False, error="限流"),
        }
        outcome = build_news_outcome_from_intel(intel, service_available=True)
        self.assertEqual(outcome["status"], NEWS_STATUS_ALL_FAILED)
        self.assertEqual(outcome["total_results"], 0)

    def test_unavailable_when_service_down(self) -> None:
        outcome = build_news_outcome_from_intel(None, service_available=False)
        self.assertEqual(outcome["status"], NEWS_STATUS_UNAVAILABLE)
        self.assertFalse(outcome["service_available"])
        self.assertEqual(outcome["attempted_dimensions"], 0)

    def test_unavailable_when_no_dimension_attempted(self) -> None:
        outcome = build_news_outcome_from_intel({}, service_available=True)
        self.assertEqual(outcome["status"], NEWS_STATUS_UNAVAILABLE)

    def test_dimensions_carry_provider_and_count(self) -> None:
        intel = {
            "latest_news": _resp(success=True, count=1, provider="bocha"),
        }
        outcome = build_news_outcome_from_intel(intel, service_available=True)
        dim = outcome["dimensions"][0]
        self.assertEqual(dim["dimension"], "latest_news")
        self.assertEqual(dim["provider"], "bocha")
        self.assertEqual(dim["result_count"], 1)

    def test_provider_error_token_is_redacted_before_persistence(self) -> None:
        """供应商异常里的敏感 token 不进持久化/公开 run_metadata（issue #173 复审）。"""
        intel = {
            "latest_news": _resp(
                success=False,
                error="Bocha API request failed with api key sk-secret-token-123 "
                "from /Users/dev/bocha/client.py",
                error_category="timeout",
            ),
        }
        outcome = build_news_outcome_from_intel(intel, service_available=True)
        serialized = json.dumps(outcome, ensure_ascii=False)
        # 允许集合内的稳定类别保留，原始字符串（含 token/路径）不落产出
        self.assertEqual(outcome["dimensions"][0]["error_category"], "timeout")
        self.assertNotIn("sk-secret-token-123", serialized)
        self.assertNotIn("/Users/dev", serialized)
        # 诊断状态仍然可读（状态与失败维度披露）
        self.assertEqual(outcome["status"], NEWS_STATUS_ALL_FAILED)


class NewsOutcomeFromAgentLogTestCase(unittest.TestCase):
    """Agent 路径：tool_calls_log 新闻工具条目 → 同一套状态语义。"""

    def test_success_from_search_stock_news_entry(self) -> None:
        log = [
            {
                "step": 1,
                "tool": "get_realtime_quote",
                "success": True,
                "result": json.dumps({"price": 10}),
            },
            {
                "step": 2,
                "tool": "search_stock_news",
                "success": True,
                "result": json.dumps(
                    {"success": True, "provider": "bocha", "results_count": 4}
                ),
            },
        ]
        outcome = build_news_outcome_from_agent_log(log)
        self.assertEqual(outcome["status"], NEWS_STATUS_SUCCESS_WITH_RESULTS)
        self.assertEqual(outcome["total_results"], 4)

    def test_partial_failure_across_entries(self) -> None:
        log = [
            {
                "step": 1,
                "tool": "search_stock_news",
                "success": True,
                "result": json.dumps({"success": True, "results_count": 2}),
            },
            {
                "step": 2,
                "tool": "search_stock_news",
                "success": True,
                "result": json.dumps({"success": False, "error": "供应商超时"}),
            },
        ]
        outcome = build_news_outcome_from_agent_log(log)
        self.assertEqual(outcome["status"], NEWS_STATUS_PARTIAL_FAILURE)

    def test_all_failed_entries(self) -> None:
        log = [
            {
                "step": 1,
                "tool": "search_stock_news",
                "success": True,
                "result": json.dumps({"success": False, "error": "失败"}),
            },
        ]
        outcome = build_news_outcome_from_agent_log(log)
        self.assertEqual(outcome["status"], NEWS_STATUS_ALL_FAILED)

    def test_no_news_tool_call_is_unavailable(self) -> None:
        log = [
            {
                "step": 1,
                "tool": "get_realtime_quote",
                "success": True,
                "result": json.dumps({"price": 10}),
            },
        ]
        outcome = build_news_outcome_from_agent_log(log)
        self.assertEqual(outcome["status"], NEWS_STATUS_UNAVAILABLE)

    def test_search_engine_unavailable_error_is_unavailable(self) -> None:
        log = [
            {
                "step": 1,
                "tool": "search_stock_news",
                "success": True,
                "result": json.dumps(
                    {"error": "No search engine available (no API keys configured)"}
                ),
            },
        ]
        outcome = build_news_outcome_from_agent_log(log)
        self.assertEqual(outcome["status"], NEWS_STATUS_UNAVAILABLE)

    def test_timeout_entry_counts_as_failed(self) -> None:
        log = [
            {
                "step": 1,
                "tool": "search_stock_news",
                "success": False,
                "timeout": True,
                "result": json.dumps({"error": "Tool execution timed out"}),
            },
        ]
        outcome = build_news_outcome_from_agent_log(log)
        self.assertEqual(outcome["status"], NEWS_STATUS_ALL_FAILED)

    def test_agent_tool_error_token_is_redacted(self) -> None:
        log = [
            {
                "step": 1,
                "tool": "search_stock_news",
                "success": True,
                "result": json.dumps(
                    {"success": False, "error": "Tavily failed: Bearer eyJsecret-jwt-token"}
                ),
            },
        ]
        outcome = build_news_outcome_from_agent_log(log)
        dim = outcome["dimensions"][0]
        # 自由文本不进产出：只允许稳定类别码
        self.assertNotIn("eyJsecret-jwt-token", json.dumps(outcome))
        self.assertEqual(dim["error_category"], "provider_error")


class AdoptedQuoteProvenanceTestCase(unittest.TestCase):
    """已采用行情字段溯源：四类验收回放（采纳 payload 口径，复审条 3/5）。"""

    @staticmethod
    def _payload_from_quote(quote: Any) -> Dict[str, Any]:
        """模拟 _enhance_context / project_analytical_quote_payload 的采纳形状。"""
        payload = quote.to_dict()
        payload.pop("field_meta", None)
        return payload

    def test_primary_source_fields_keep_own_provenance(self) -> None:
        quote = _quote()
        provenance = build_adopted_quote_provenance(
            self._payload_from_quote(quote), quote=quote
        )
        self.assertEqual(provenance["quote_source"], "efinance")
        self.assertIsNone(provenance["fallback_from"])
        price = provenance["fields"]["price"]
        self.assertEqual(price["source"], "efinance")
        self.assertEqual(price["observed_at"], quote.provider_timestamp)
        self.assertEqual(price["selection_reason"], "primary")

    def test_primary_all_failed_secondary_fills_everything(self) -> None:
        from data_provider.realtime_types import RealtimeSource

        quote = _quote(
            source=RealtimeSource.TENCENT,
            fallback_from="efinance",
            field_meta={
                "current_price": {
                    "field": "current_price",
                    "value": 10.0,
                    "source": "tencent",
                    "observed_at": _iso(5),
                    "selection_reason": "primary",
                    "is_stale": False,
                }
            },
        )
        provenance = build_adopted_quote_provenance(
            self._payload_from_quote(quote), quote=quote
        )
        self.assertEqual(provenance["quote_source"], "tencent")
        self.assertEqual(provenance["fallback_from"], "efinance")
        self.assertEqual(provenance["fields"]["price"]["source"], "tencent")

    def test_primary_and_secondary_fill_different_fields(self) -> None:
        from data_provider.base import DataFetcherManager
        from data_provider.realtime_types import RealtimeSource, UnifiedRealtimeQuote

        primary = UnifiedRealtimeQuote(
            code="600519",
            source=RealtimeSource.EFINANCE,
            price=10.0,
            provider_timestamp=_iso(5),
            fetched_at=_iso(0),
        )
        secondary = UnifiedRealtimeQuote(
            code="600519",
            source=RealtimeSource.AKSHARE_EM,
            price=None,
            volume_ratio=1.5,
            provider_timestamp=_iso(65),
            fetched_at=_iso(0),
        )
        merged = DataFetcherManager._merge_quote_fields(primary, secondary)
        self.assertIn("volume_ratio", merged)

        provenance = build_adopted_quote_provenance(
            self._payload_from_quote(primary), quote=primary
        )
        price = provenance["fields"]["price"]
        ratio = provenance["fields"]["volume_ratio"]
        self.assertEqual(price["source"], "efinance")
        self.assertEqual(price["selection_reason"], "primary")
        self.assertEqual(ratio["source"], "akshare_em")
        self.assertEqual(ratio["selection_reason"], "quote_supplement")

    def test_different_observation_times_are_kept_per_field(self) -> None:
        from data_provider.base import DataFetcherManager
        from data_provider.realtime_types import RealtimeSource, UnifiedRealtimeQuote

        primary_observed = _iso(5)
        secondary_observed = _iso(65)
        primary = UnifiedRealtimeQuote(
            code="600519",
            source=RealtimeSource.EFINANCE,
            price=10.0,
            provider_timestamp=primary_observed,
            fetched_at=_iso(0),
        )
        secondary = UnifiedRealtimeQuote(
            code="600519",
            source=RealtimeSource.AKSHARE_EM,
            volume_ratio=1.5,
            provider_timestamp=secondary_observed,
            fetched_at=_iso(0),
        )
        DataFetcherManager._merge_quote_fields(primary, secondary)
        provenance = build_adopted_quote_provenance(
            self._payload_from_quote(primary), quote=primary
        )
        self.assertEqual(
            provenance["fields"]["price"]["observed_at"],
            primary_observed,
        )
        self.assertEqual(
            provenance["fields"]["volume_ratio"]["observed_at"],
            secondary_observed,
        )
        self.assertNotEqual(
            provenance["fields"]["price"]["observed_at"],
            provenance["fields"]["volume_ratio"]["observed_at"],
        )

    def test_unknown_observation_time_is_preserved_as_none(self) -> None:
        from data_provider.realtime_types import RealtimeSource, UnifiedRealtimeQuote

        quote = UnifiedRealtimeQuote(
            code="600519",
            source=RealtimeSource.TENCENT,
            price=10.0,
            provider_timestamp=None,
            fetched_at=_iso(0),
            field_meta={
                "current_price": {
                    "field": "current_price",
                    "value": 10.0,
                    "source": "tencent",
                    "observed_at": None,
                    "selection_reason": "primary",
                    "is_stale": None,
                }
            },
        )
        provenance = build_adopted_quote_provenance(
            self._payload_from_quote(quote), quote=quote
        )
        price = provenance["fields"]["price"]
        self.assertIsNone(price["observed_at"])
        self.assertIsNone(provenance["provider_timestamp"])

    def test_missing_quote_yields_none(self) -> None:
        self.assertIsNone(build_adopted_quote_provenance(None))
        self.assertIsNone(build_adopted_quote_provenance({}))

    def test_adopted_change_pct_and_change_60d_are_included(self) -> None:
        """复审条 5：实际采纳的 change_pct / change_60d 必须在 provenance。"""
        quote = _quote(change_pct=1.2, change_60d=5.5)
        provenance = build_adopted_quote_provenance(
            self._payload_from_quote(quote), quote=quote
        )
        change = provenance["fields"]["change_pct"]
        change_60d = provenance["fields"]["change_60d"]
        self.assertEqual(change["source"], "efinance")
        self.assertEqual(change["observed_at"], quote.provider_timestamp)
        self.assertEqual(change_60d["source"], "efinance")

    def test_rejected_volume_ratio_is_never_claimed(self) -> None:
        """#169 拒绝语义：payload 里不存在的量比不得出现在 provenance。"""
        quote = _quote()  # 只有 price，量比从未采纳
        self.assertNotIn("volume_ratio", quote.to_dict())
        provenance = build_adopted_quote_provenance(
            self._payload_from_quote(quote), quote=quote
        )
        self.assertNotIn("volume_ratio", provenance["fields"])

    def test_metadata_keys_are_not_field_evidence(self) -> None:
        """name/source/fetched_at 等元数据键不是字段证据，不入 fields。"""
        quote = _quote()
        payload = self._payload_from_quote(quote)
        provenance = build_adopted_quote_provenance(payload, quote=quote)
        for metadata_key in ("name", "source", "fetched_at", "provider_timestamp"):
            self.assertNotIn(metadata_key, provenance["fields"])

    def test_quote_dict_payload_is_supported(self) -> None:
        payload = _quote().to_dict()
        provenance = build_adopted_quote_provenance(payload)
        self.assertEqual(provenance["quote_source"], "efinance")
        self.assertIn("price", provenance["fields"])


class AdoptedQuoteProvenanceTextTestCase(unittest.TestCase):
    """行情采纳紧凑披露的观测时间时区标注（issue #173 三次复审）。

    重建 Markdown 与 Web 消费同一元数据：观测时间按存储时钟显示并显式标注
    时区（UTC / UTC±HH:MM，不在消费方换算本地时钟），缺时区旧值如实标注
    时区未知，缺失或畸形值保持观测时间未知。
    """

    @staticmethod
    def _provenance(observed_at: Any) -> Dict[str, Any]:
        return {
            "quote_source": "tencent",
            "fallback_from": None,
            "provider_timestamp": observed_at,
            "fields": {
                "price": {
                    "source": "tencent",
                    "observed_at": observed_at,
                    "fetched_at": None,
                    "selection_reason": "primary",
                    "is_stale": None,
                },
            },
        }

    def test_utc_observation_keeps_stored_clock_labeled_utc(self) -> None:
        """存储 +00:00 的时刻显示 UTC 标注，不被误读为本地时钟。"""
        text = render_adopted_quote_provenance_text(
            self._provenance("2026-12-18T03:34:56+00:00")
        )
        self.assertIn("2026-12-18 03:34 UTC", text)
        self.assertNotIn("11:34", text)

    def test_nonzero_offset_shows_explicit_utc_offset(self) -> None:
        text = render_adopted_quote_provenance_text(
            self._provenance("2026-12-18T11:34:56+08:00")
        )
        self.assertIn("2026-12-18 11:34 UTC+08:00", text)
        en_text = render_adopted_quote_provenance_text(
            self._provenance("2026-12-18T11:34:56+08:00"), report_language="en"
        )
        self.assertIn("2026-12-18 11:34 UTC+08:00", en_text)

    def test_valid_negative_offset_shows_explicit_utc_offset(self) -> None:
        text = render_adopted_quote_provenance_text(
            self._provenance("2026-12-18T03:34:56-05:30")
        )
        self.assertIn("2026-12-18 03:34 UTC-05:30", text)

    def test_shape_valid_invalid_calendar_time_or_offset_stays_unknown(self) -> None:
        """形状合法但日历/时刻/偏移非法的值一致拒绝为未知，不归一化偏移。

        02-30 无此日、25:99 时刻越界、偏移 +00:60 不得被 datetime 归一为 +01:00。
        """
        for bad in (
            "2026-02-30T03:34:56+00:00",
            "2026-12-18T25:99:99+99:99",
            "2026-12-18T03:34:56+00:60",
        ):
            text = render_adopted_quote_provenance_text(self._provenance(bad))
            self.assertIn("观测时间未知", text, bad)
            self.assertNotIn("UTC", text, bad)

    def test_naive_legacy_value_keeps_clock_marked_timezone_unknown(self) -> None:
        """缺时区旧值保留原时钟并显式标注时区未知。"""
        text = render_adopted_quote_provenance_text(
            self._provenance("2026-12-18T11:34:56")
        )
        self.assertIn("2026-12-18 11:34，时区未知", text)
        en_text = render_adopted_quote_provenance_text(
            self._provenance("2026-12-18T11:34:56"), report_language="en"
        )
        self.assertIn("2026-12-18 11:34, timezone unknown", en_text)

    def test_absent_observation_stays_unknown(self) -> None:
        text = render_adopted_quote_provenance_text(self._provenance(None))
        self.assertIn("观测时间未知", text)
        self.assertNotIn("UTC", text)
        en_text = render_adopted_quote_provenance_text(
            self._provenance(None), report_language="en"
        )
        self.assertIn("unknown time", en_text)

    def test_malformed_observation_stays_unknown(self) -> None:
        text = render_adopted_quote_provenance_text(
            self._provenance("not-a-timestamp")
        )
        self.assertIn("观测时间未知", text)
        en_text = render_adopted_quote_provenance_text(
            self._provenance(""), report_language="en"
        )
        self.assertIn("unknown time", en_text)

    def test_date_only_value_stays_unknown(self) -> None:
        """date-only 不补造 00:00 观测时分（与 Web 全串校验同语义）。"""
        text = render_adopted_quote_provenance_text(self._provenance("2026-12-18"))
        self.assertIn("观测时间未知", text)
        self.assertNotIn("00:00", text)


class RunMetadataEnvelopeTestCase(unittest.TestCase):
    """run_metadata version 1 信封：组合与读回解析。"""

    def test_compose_includes_news_and_provenance(self) -> None:
        outcome = build_news_outcome_from_intel(
            {"latest_news": _resp(success=True, count=2)}, service_available=True
        )
        provenance = build_adopted_quote_provenance(_quote())
        metadata = compose_report_run_metadata(
            news_outcome=outcome,
            quote_provenance=provenance,
            query_id="q-1",
            stock_code="600519",
        )
        self.assertEqual(metadata["version"], 1)
        self.assertEqual(metadata["query_id"], "q-1")
        self.assertEqual(metadata["stock_code"], "600519")
        self.assertEqual(metadata["news"]["status"], NEWS_STATUS_SUCCESS_WITH_RESULTS)
        self.assertIn("price", metadata["adopted_quote_fields"]["fields"])
        self.assertTrue(metadata["generated_at"])

    def test_parse_roundtrip_and_legacy_none(self) -> None:
        outcome = build_news_outcome_from_intel(None, service_available=False)
        metadata = compose_report_run_metadata(
            news_outcome=outcome,
            quote_provenance=None,
            query_id="q-2",
            stock_code="600519",
        )
        parsed = parse_report_run_metadata(json.dumps(metadata))
        self.assertEqual(parsed["news"]["status"], NEWS_STATUS_UNAVAILABLE)
        self.assertIsNone(parsed["adopted_quote_fields"])
        self.assertIsNone(parse_report_run_metadata(None))
        self.assertIsNone(parse_report_run_metadata("not-json"))

    def test_compose_without_provenance_omits_block(self) -> None:
        outcome = build_news_outcome_from_intel(None, service_available=False)
        metadata = compose_report_run_metadata(
            news_outcome=outcome,
            quote_provenance=None,
            query_id="q-3",
            stock_code="600519",
        )
        self.assertIsNone(metadata["adopted_quote_fields"])


class NewsStatusTextTestCase(unittest.TestCase):
    """共享状态文案：失败、零命中、不可用语义可区分（中文/英文）。"""

    def test_success_with_results_is_positive(self) -> None:
        outcome = build_news_outcome_from_intel(
            {"latest_news": _resp(success=True, count=3)}, service_available=True
        )
        text = render_news_status_text(outcome)
        self.assertIn("3", text)
        self.assertNotIn("失败", text)

    def test_success_empty_is_distinguishable_from_failure(self) -> None:
        outcome = build_news_outcome_from_intel(
            {"latest_news": _resp(success=True, count=0)}, service_available=True
        )
        text = render_news_status_text(outcome)
        self.assertNotIn("失败", text)
        self.assertIn("未命中", text)

    def test_all_failed_mentions_failure(self) -> None:
        outcome = build_news_outcome_from_intel(
            {
                "latest_news": _resp(success=False, error="超时"),
                "risk_check": _resp(success=False, error="限流"),
            },
            service_available=True,
        )
        text = render_news_status_text(outcome)
        self.assertIn("失败", text)

    def test_partial_failure_lists_failed_dimensions(self) -> None:
        outcome = build_news_outcome_from_intel(
            {
                "latest_news": _resp(success=True, count=2),
                "risk_check": _resp(success=False, error="限流"),
            },
            service_available=True,
        )
        text = render_news_status_text(outcome)
        self.assertIn("risk_check", text)
        self.assertIn("失败", text)

    def test_unavailable_mentions_not_retrieved(self) -> None:
        outcome = build_news_outcome_from_intel(None, service_available=False)
        text = render_news_status_text(outcome)
        self.assertTrue(text)

    def test_english_language(self) -> None:
        outcome = build_news_outcome_from_intel(
            {"latest_news": _resp(success=False, error="timeout")}, service_available=True
        )
        text = render_news_status_text(outcome, report_language="en")
        self.assertTrue(text)
        self.assertNotIn("失败", text)


if __name__ == "__main__":
    unittest.main()
