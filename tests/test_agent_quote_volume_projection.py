# -*- coding: utf-8 -*-
"""分析视角行情 payload 的量/额准入投影（issue #169 复审）。

三个分析入口共用同一语义：
- ``src/agent/tools/data_tools.py::_handle_get_realtime_quote``
- Agent 管线 ``initial_context['realtime_quote']`` 键
- Agent 管线 ``initial_context['realtime']`` 键（复用已投影 payload 的副本）

未通过当日 session 准入的 Tencent 报价，其原始 ``volume``/``amount`` 在
分析载荷里不得看起来仍是实时值（主管线当日 bar 准入早已拒绝它们）；
价格、交叉验证与溯源字段原样保留；独立合格的补充量比不受影响。
"""

from datetime import datetime
from unittest.mock import MagicMock, patch
from zoneinfo import ZoneInfo

import pytest

from tests.litellm_stub import remove_litellm_stub

# 先清掉其他测试模块可能安装的 litellm 桩再导入 pipeline（真实 SDK）。
remove_litellm_stub()

from data_provider.realtime_types import (
    RealtimeSource,
    UnifiedRealtimeQuote,
    project_analytical_quote_payload,
)

MARKET_INTRADAY = datetime(2024, 6, 17, 9, 41, tzinfo=ZoneInfo("Asia/Shanghai"))


def _freeze_market_clock(now=MARKET_INTRADAY):
    def _frozen(market, current_time=None):
        return current_time if current_time is not None else now

    return patch("src.core.trading_calendar.get_market_now", side_effect=_frozen)


def _tencent_quote(
    provider_timestamp, *, volume=2_000_000, amount=2.4e7, volume_ratio=7.1
):
    return UnifiedRealtimeQuote(
        code="600176",
        name="中国巨石",
        source=RealtimeSource.TENCENT,
        price=64.82,
        change_pct=2.9,
        volume=volume,
        amount=amount,
        volume_ratio=volume_ratio,
        provider_timestamp=provider_timestamp,
    )


class TestProjectAnalyticalQuotePayload:
    def test_unadmitted_tencent_volume_amount_unavailable_ratio_rejected(self):
        payload = {
            "price": 64.82,
            "volume": 2_000_000,
            "amount": 2.4e7,
            "volume_ratio": 7.1,
        }
        quote = _tencent_quote(None)  # 时间缺失 → 未准入

        with _freeze_market_clock():
            result = project_analytical_quote_payload(payload, quote)

        assert result["volume"] is None
        assert result["amount"] is None
        assert result["volume_ratio"] is None
        # 价格与溯源原样。
        assert result["price"] == 64.82

    def test_admitted_tencent_keeps_volume_amount_and_ratio(self):
        payload = {"volume": 2_000_000, "amount": 2.4e7, "volume_ratio": 7.1}
        quote = _tencent_quote("2024-06-17T01:40:30+00:00")  # 09:40:30+08 盘中

        with _freeze_market_clock():
            result = project_analytical_quote_payload(payload, quote)

        assert result["volume"] == 2_000_000
        assert result["amount"] == 2.4e7
        assert result["volume_ratio"] == 7.1

    def test_non_tencent_quote_untouched(self):
        payload = {"volume": 1_000, "amount": 5_000, "volume_ratio": 1.7}
        quote = _tencent_quote(None, volume_ratio=1.7)
        quote.source = RealtimeSource.AKSHARE_SINA

        result = project_analytical_quote_payload(payload, quote)

        assert result == {"volume": 1_000, "amount": 5_000, "volume_ratio": 1.7}

    def test_non_cn_market_untouched(self):
        payload = {"volume": 1_000, "amount": 5_000, "volume_ratio": 1.7}
        quote = _tencent_quote(None, volume_ratio=1.7)

        result = project_analytical_quote_payload(payload, quote, market="us")

        assert result == {"volume": 1_000, "amount": 5_000, "volume_ratio": 1.7}

    def test_original_quote_not_mutated(self):
        quote = _tencent_quote(None)
        project_analytical_quote_payload({"volume": 2_000_000}, quote)

        assert quote.volume == 2_000_000
        assert quote.amount == 2.4e7


class TestGetRealtimeQuoteToolProjection:
    @pytest.fixture()
    def manager(self):
        from src.agent.tools import data_tools

        manager = MagicMock()
        with patch.object(
            data_tools, "_get_fetcher_manager", return_value=manager
        ):
            yield manager

    def test_unadmitted_tencent_volume_amount_unavailable_in_tool_response(
        self, manager
    ):
        from src.agent.tools.data_tools import _handle_get_realtime_quote

        manager.get_realtime_quote.return_value = _tencent_quote(None)

        with _freeze_market_clock():
            response = _handle_get_realtime_quote("600176")

        assert response["price"] == 64.82
        assert response["volume"] is None
        assert response["amount"] is None
        assert response["volume_ratio"] is None
        # 被拒量比的字段记录不进载荷；锚点 current_price 记录保留。
        assert "volume_ratio" not in (response.get("field_meta") or {})
        assert "current_price" in (response.get("field_meta") or {})

    def test_admitted_tencent_keeps_raw_fields(self, manager):
        from src.agent.tools.data_tools import _handle_get_realtime_quote

        manager.get_realtime_quote.return_value = _tencent_quote(
            "2024-06-17T01:40:30+00:00"
        )

        with _freeze_market_clock():
            response = _handle_get_realtime_quote("600176")

        assert response["volume"] == 2_000_000
        assert response["amount"] == 2.4e7
        assert response["volume_ratio"] == 7.1


class TestAgentPipelinePayloadKeys:
    """``initial_context['realtime_quote']`` 与 ``['realtime']`` 共用一次投影。"""

    def test_both_payload_keys_share_projected_quote(self, offline_egress_guard):
        from src.core.pipeline import StockAnalysisPipeline
        from src.agent.executor import AgentResult
        from src.enums import ReportType
        from data_provider.realtime_types import project_analytical_quote_payload

        with patch("src.core.pipeline.get_config") as mock_config, \
             patch("src.core.pipeline.get_db"), \
             patch("src.core.pipeline.DataFetcherManager"), \
             patch("src.core.pipeline.GeminiAnalyzer"), \
             patch("src.core.pipeline.NotificationService"), \
             patch("src.core.pipeline.SearchService"), \
             patch("src.agent.factory.build_agent_executor") as mock_build_executor:

            mock_cfg = MagicMock()
            mock_cfg.max_workers = 2
            mock_cfg.agent_mode = True
            mock_cfg.agent_max_steps = 10
            mock_cfg.agent_skills = []
            mock_cfg.bocha_api_keys = []
            mock_cfg.tavily_api_keys = []
            mock_cfg.brave_api_keys = []
            mock_cfg.serpapi_keys = []
            mock_cfg.searxng_base_urls = []
            mock_cfg.searxng_public_instances_enabled = False
            mock_cfg.news_max_age_days = 7
            mock_cfg.enable_realtime_quote = True
            mock_cfg.realtime_source_priority = []
            mock_cfg.save_context_snapshot = False
            mock_cfg.report_language = "zh"
            mock_cfg.compass_enabled = False  # 罗盘会真实取数，禁用保证零出站
            mock_config.return_value = mock_cfg

            pipeline = StockAnalysisPipeline(config=mock_cfg)
            # 复用 test_guardrail_report_consistency 的轻量桩：重上下文助手
            # 换确定性桩（零出站），payload 投影与边界处理保持真实。
            pipeline._compute_trend = MagicMock(return_value=None)
            pipeline._ensure_agent_history = MagicMock()
            pipeline._load_agent_analysis_context = MagicMock(return_value={})
            pipeline._build_agent_analysis_artifacts = MagicMock(return_value={})
            pipeline._build_analysis_context_pack_outputs = MagicMock(
                return_value=("", None)
            )
            pipeline._build_context_snapshot = MagicMock(return_value={})
            pipeline.db.save_analysis_history = MagicMock(return_value=101)
            pipeline.search_service.is_available = False
            # 下游长线框架评分会真实取历史数据（不在被测路径）；payload
            # 键的构造与复用发生在该调用之前，保持真实。
            pipeline._integrate_research_framework = MagicMock(return_value=None)
            agent_result = AgentResult(
                success=True,
                content="{}",
                dashboard={
                    "sentiment_score": 50,
                    "trend_prediction": "震荡",
                    "operation_advice": "观望",
                    "decision_type": "hold",
                    "analysis_summary": "摘要",
                },
                provider="stub",
            )
            mock_executor = MagicMock()
            mock_executor.run.return_value = agent_result
            mock_build_executor.return_value = mock_executor

            with _freeze_market_clock(), patch(
                "src.core.pipeline.project_analytical_quote_payload",
                wraps=project_analytical_quote_payload,
            ) as projection_spy:
                pipeline._analyze_with_agent(
                    code="600176",
                    report_type=ReportType.SIMPLE,
                    query_id="q-projection",
                    stock_name="中国巨石",
                    realtime_quote=_tencent_quote(None),
                    fundamental_context=None,
                    trend_result=None,
                )
                # 两个 payload 键共用一次投影：独立二次投影会在收盘边界
                # 给出互相矛盾的结果；零次调用说明生产路径没走投影。
                assert projection_spy.call_count == 1

            context = mock_executor.run.call_args.kwargs["context"]
            quote_payload = context["realtime_quote"]
            realtime_payload = context["realtime"]
            assert quote_payload["volume"] is None
            assert quote_payload["amount"] is None
            assert quote_payload["price"] == 64.82
            # 第二个键复用同一投影结果（副本），量/额/量比语义一致。
            assert realtime_payload["volume"] == quote_payload["volume"]
            assert realtime_payload["amount"] == quote_payload["amount"]
            assert realtime_payload["volume_ratio"] == quote_payload["volume_ratio"]
            assert realtime_payload is not quote_payload
