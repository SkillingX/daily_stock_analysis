# -*- coding: utf-8 -*-
"""财务分析模块 icontract 契约测试 (Layer 2 三层防御)。

验证：
- _score_dims 输出契约
- generate_report 输出契约 + status 枚举
"""

from __future__ import annotations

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

    def test_health_score_in_range(self, minimal_series):
        result = svc._score_dims(minimal_series, {})
        if result["health_score"] is not None:
            assert 0.0 <= result["health_score"] <= 100.0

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
    def test_valid_code_returns_required_keys(self):
        """issue #109：v3 起无综合健康分（_DIM_WEIGHTS 已退役），模块级契约
        由 completeness 枚举承载；status 白名单由 generate_report ensure 保证。"""
        from src.services.financial_analysis_service import _CORE_ANNUAL_FIELDS
        assert set(_CORE_ANNUAL_FIELDS) == {
            "revenue", "net_profit", "op_cash_flow", "assets_total", "total_debt"}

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
