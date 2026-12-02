# -*- coding: utf-8 -*-
"""财务分析模块 icontract 契约测试 (Layer 2 三层防御)。

验证：
- _score_dims 输出契约
- generate_report 输出契约 + status 枚举
"""

from __future__ import annotations

from decimal import Decimal

import pytest
from icontract import ViolationError

from src.services import financial_analysis_service as svc


# _score_dims 契约

class TestScoreDimsContracts:
    @pytest.fixture
    def minimal_series(self):
        """最小可用 series：单期数据。"""
        return {
            "years": [{"year": 2024, "code": "600519",
                       "revenue": 100.0, "net_profit": 10.0, "roe": 15.0,
                       "gross_margin": 50.0, "debt_ratio": 30.0,
                       "act_cash_flow_net": 12.0}],
            "valuation": {"pe_ttm": 25.0, "pb_mrq": 5.0},
        }

    def test_valid_input_returns_required_keys(self, minimal_series):
        result = svc._score_dims(minimal_series, {})
        required = {"dims", "health_score", "gaps", "years", "valuation"}
        assert required.issubset(result.keys())

    def test_composite_health_score_not_emitted(self, minimal_series):
        assert svc._score_dims(minimal_series, {})["health_score"] is None

    def test_empty_input_still_returns_contract(self):
        result = svc._score_dims({"years": []}, {})
        assert "dims" in result
        assert result["health_score"] is None  # 无可用维度

    def test_non_dict_series_rejected(self):
        with pytest.raises(ViolationError):
            svc._score_dims("not a dict", {})  # type: ignore[arg-type]

    def test_non_dict_fund_rejected(self, minimal_series):
        with pytest.raises(ViolationError):
            svc._score_dims(minimal_series, "not a dict")  # type: ignore[arg-type]


# generate_report 契约

class TestGenerateReportContracts:
    def test_empty_code_rejected(self):
        with pytest.raises(ViolationError):
            svc.generate_report("", None)

    def test_non_string_code_rejected(self):
        with pytest.raises(ViolationError):
            svc.generate_report(123, None)  # type: ignore[arg-type]


# completeness 契约（issue #109：报告状态与同日复用同一判定）

class TestCompletenessContract:
    @staticmethod
    def _year(year: int) -> dict:
        return {"year": year, "period": f"{year}-12-31", "revenue": 100.0, "net_profit": 10.0,
                "op_cash_flow": 12.0, "assets_total": 300.0, "total_debt": 120.0,
                "currency": "CNY", "statement_scope": "consolidated", "adjustment": "unadjusted"}

    def test_annuals_completeness_enumeration(self):
        from src.services.financial_analysis_service import _annuals_completeness
        four = {"years": [self._year(y) for y in (2025, 2024, 2023, 2022)], "status": "ok"}
        assert _annuals_completeness(four)["completeness"] == "complete"
        four["status"] = "partial"
        four["missing"] = [{"period": "2021-12-31", "reason": "failed"}]
        assert _annuals_completeness(four)["completeness"] == "partial"
        assert _annuals_completeness({"years": []})["completeness"] == "partial"

    def test_two_adjacent_years_without_evidence_are_not_complete(self):
        """两份相邻核心齐备年报后静默停（无错误条目）≠ 完整：缺份且无同
        证券上市覆盖证据 → partial（复审：显式覆盖要求四份已披露）。"""
        from src.services.financial_analysis_service import _annuals_completeness
        quiet_stop = {"years": [self._year(2025), self._year(2024)], "status": "partial"}
        assert _annuals_completeness(quiet_stop)["completeness"] == "partial"


    def test_report_completeness_needs_annual_and_quarterly_core_evidence(self):
        envelope = {"years": [self._year(y) for y in (2025, 2024, 2023, 2022)], "status": "ok"}
        amounts = self._year(2025)
        quarterly = {
            "locked": {**amounts, "period": "2026-09-30", "read_channel": "http"},
            "prior_ytd": {**amounts, "period": "2025-09-30", "read_channel": "http"},
            "prior_year_end": {**amounts, "read_channel": "http"},
        }
        assert svc._score_dims(envelope, {}, quarterly)["completeness"] == "complete"
        incomplete_quarterly = {**quarterly, "prior_ytd": {**quarterly["prior_ytd"], "op_cash_flow": None}}
        assert svc._score_dims(envelope, {}, incomplete_quarterly)["completeness"] == "partial"
        assert svc._score_dims({"years": []}, {}, quarterly)["completeness"] == "partial"

    def test_decimal_financial_calculations(self):
        from data_provider.ifind_http_daily_adapter import _ratio_percent
        assert _ratio_percent(Decimal("0.3"), Decimal("0.8")) == Decimal("37.5")
        with pytest.raises(ViolationError):
            _ratio_percent(Decimal("1"), Decimal("0"))
        assert svc._percentage_change(-0.1, 0.2) == Decimal("-150.00")
        assert svc._percentage_change(1.0, 0.0) is None


# 季报视图契约（issue #110：公开响应持久字段的最小严格 Pydantic 模型，Layer 3）

class TestQuarterlyViewContract:
    @staticmethod
    def _quarterly() -> dict:
        return {
            "period": "2026-09-30",
            "label": "2026年三季报",
            "disclosed_at": "2026-10-28",
            "period_basis": "YTD",
            "statement_scope": "consolidated",
            "adjustment": "restated",
            "unconfirmed_note": None,
            "rows": [
                {"item": "营业收入（累计）", "current": "2,518,289,775.59 元",
                 "comparison": "2,081,356,943.72 元", "change": "+21.00%"},
                {"item": "毛利率（同口径：营收−营业成本）",
                 "current": None, "comparison": None, "change": None},
            ],
            "notes": ["毛利率缺项：营业成本缺值或不适用（不补零不推算）。"],
            "mcp_filled": ["locked:net_profit"],
            "cross_checked": ["locked:revenue"],
        }

    @staticmethod
    def _analysis_payload(quarterly) -> dict:
        return {
            "data_contract": "choice-v1",
            "financial_snapshot": {},
            "verification_errors": [],
            "analysis_version": 4,
            "dims": {
                "profitability": {"score": 60.0, "label": "盈利质量"},
                "growth": {"score": None, "label": "增速数据不足"},
                "safety": {"score": 50.0, "label": "财务安全"},
                "valuation": {"score": None, "label": "PE 缺口"},
            },
            "health_score": None,
            "completeness": "partial",
            "annual_source": "ifind",
            "annual_routing": "ifind",
            "annual_fallback_reason": None,
            "quarterly": quarterly,
            "gaps": ["最新季报未取得（标准 API 未参与）"],
            "years": [],
            "rev_yoy": None, "np_yoy": None, "scissors": None,
            "cash_quality": None, "gm_trend_note": None,
            "ocf": None, "np": None,
            "rev_yoy_fmt": None, "np_yoy_fmt": None, "scissors_fmt": None,
            "valuation": {"pe_ttm": None, "pe_disp": None, "pb": None,
                          "pb_disp": None, "summary": "估值数据缺失",
                          "score": None, "observed_at": None,
                          "pb_observed_at": None, "note": None},
        }

    def test_quarterly_view_validates_with_channel_evidence(self):
        from src.schemas.financial_analysis import FinancialQuarterly
        view = FinancialQuarterly.model_validate(self._quarterly())
        assert view.period == "2026-09-30"
        assert view.rows[0].current == "2,518,289,775.59 元"
        assert view.rows[1].current is None, "缺项行为 None（模板渲染破折号）"
        assert view.cross_checked == ["locked:revenue"]

    def test_quarterly_view_rejects_bad_period_shape_and_extra_keys(self):
        from pydantic import ValidationError
        from src.schemas.financial_analysis import FinancialQuarterly
        with pytest.raises(ValidationError):
            FinancialQuarterly.model_validate({**self._quarterly(), "period": "2026Q3"})
        with pytest.raises(ValidationError):
            FinancialQuarterly.model_validate({**self._quarterly(), "surprise": 1})

    def test_v4_analysis_with_quarterly_validates(self):
        from src.schemas.financial_analysis import FinancialAnalysis
        model = FinancialAnalysis.model_validate(self._analysis_payload(self._quarterly()))
        assert model.quarterly is not None
        assert model.quarterly.mcp_filled == ["locked:net_profit"]

    def test_v3_style_analysis_without_quarterly_still_validates(self):
        """旧报告（无 quarterly 键）经 v4 模型校验保持可读（历史兼容）。"""
        from src.schemas.financial_analysis import FinancialAnalysis
        payload = self._analysis_payload(None)
        payload.pop("quarterly")
        payload["analysis_version"] = 3
        payload["data_contract"] = "choice-v1"
        model = FinancialAnalysis.model_validate(payload)
        assert model.quarterly is None
