# -*- coding: utf-8 -*-
"""个股财务分析模块单测：评分逻辑 + service 编排 + 存储。"""

from __future__ import annotations

FAKE_ANALYSIS = {
    "dims": {
        "profitability": {"score": 70.0, "label": "ROE 良好 / 毛利率 中高"},
        "growth": {"score": 55.0, "label": "归母净利润同比减营收同比：-3.20 个百分点"},
        "safety": {"score": 70.0, "label": "资产负债率 适中"},
        "valuation": {"score": None, "label": "PE(TTM) 19.09 ｜ PB 6.19"},
    },
    "health_score": None, "gaps": [],
    "completeness": "complete", "annual_source": "choice",
    "verification_errors": [], "analysis_version": 5, "data_contract": "legacy",
    "quarterly": None,
    "years": [{"year": 2025, "revenue": 1.5e10, "net_profit": 8.6e10,
               "gross_margin": 89.56, "roe": 16.8, "debt_ratio": 25.0,
               "op_cash_flow": 9.2e10, "eps": 68.5}],
    "rev_yoy": 1.3, "np_yoy": -1.9, "scissors": -3.2,
    "rev_yoy_fmt": "+1.30", "np_yoy_fmt": "-1.90", "scissors_fmt": "-3.20",
    "valuation": {"pe_ttm": 19.09, "pb": 6.19, "summary": "PE(TTM) 19.09 ｜ PB 6.19",
                  "score": None, "observed_at": "2026-11-27", "note": None},
}


def valuation_snapshot(pe: float, pb: float) -> dict:
    from data_provider.cross_source_validator import AnchorReading, adopted_field_record
    return {"pe_ttm": pe, "pb": pb, "field_meta": {
        field: adopted_field_record(field, AnchorReading(
            "choice", value, caliber=caliber, unit="multiple", observed_at="2026-10-13",
            statement_scope="consolidated", adjustment="unadjusted",
        )) for field, value, caliber in (("pe_ratio", pe, "TTM"), ("pb_ratio", pb, "MRQ"))
    }}


class TestScoreDims:
    def test_scissors_penalty(self):
        from src.services.financial_analysis_service import _score_dims

        series = {"years": [
            {"year": 2025, "revenue": 120.0, "net_profit": 10.0, "gross_margin": 30.0,
             "roe": 10.0, "debt_ratio": 40.0, "op_cash_flow": 12.0,
             "assets_total": 300.0, "total_debt": 120.0, "period": "2025-12-31"},
            {"year": 2024, "revenue": 100.0, "net_profit": 15.0, "gross_margin": 32.0,
             "roe": 14.0, "debt_ratio": 38.0, "op_cash_flow": 14.0,
             "assets_total": 280.0, "total_debt": 106.0, "period": "2024-12-31"},
        ], "status": "ok", "valuation": {"pe_ttm": 20.0, "pb_mrq": 3.0}}
        out = _score_dims(series, valuation_snapshot(20.0, 3.0))
        assert out["scissors"] == round((10.0 - 15.0) / 15.0 * 100 - 20.0, 2)
        assert out["scissors"] < -10
        # v4 起（issue #110）：单元用例无季报证据 → 统一完整性如实列季报缺口；
        # 年报侧（本用例关注点）无新增缺口。
        assert out["gaps"] == ["最新季报未取得（标准 API 未参与）"]

    def test_loss_maker_pb_switch(self):
        from src.services.financial_analysis_service import _score_dims

        series = {"years": [{"year": 2025, "revenue": 100.0, "net_profit": -5.0,
                             "gross_margin": 10.0, "roe": -5.0, "debt_ratio": 60.0}],
                  "valuation": {"pe_ttm": -8.0, "pb_mrq": 2.0}}
        out = _score_dims(series, valuation_snapshot(-8.0, 2.0))
        assert "PB" in out["valuation"]["summary"]


class TestService:
    def test_generate_with_fake(self, monkeypatch, tmp_path):
        import re

        import src.services.financial_analysis_service as svc
        from src.storage import get_db

        monkeypatch.setattr(svc, "_REPORT_DIR", tmp_path)
        monkeypatch.setattr(svc, "_score_dims", lambda series, fund, quarterly=None: FAKE_ANALYSIS)
        monkeypatch.setattr(svc, "_fetch_annual_series", lambda code: {"years": []})
        monkeypatch.setattr(svc, "_fetch_quarterly_current", lambda code, **kwargs: None)
        import src.deep_research_dims.context as ctx_mod

        from types import SimpleNamespace
        monkeypatch.setattr(ctx_mod, "build_shared_context", lambda c, n: SimpleNamespace(fundamental={}))
        from src.config import get_config
        from src.services.financial_analysis_service import _annual_source_expectation
        FAKE_ANALYSIS["data_contract"] = get_config().financial_cache_contract
        FAKE_ANALYSIS["annual_source"] = _annual_source_expectation("600519")
        FAKE_ANALYSIS["annual_routing"] = _annual_source_expectation("600519")
        out = svc.generate_report("SS600519", "贵州茅台")
        # 真实分配器（issue #125）：随机后缀 ID 满足既有端点 pattern 与 max_length。
        report_id = out["report_id"]
        assert report_id and re.fullmatch(r"fa_\d{14}(_\d+)?", report_id) and len(report_id) <= 32
        assert (tmp_path / f"{report_id}.md").read_text(encoding="utf-8") == out["markdown"]
        md = out["markdown"]
        for kw in ["盈利质量", "个百分点", "资产负债率", "PB", "PE(TTM) 19.09", "- **盈利质量**"]:
            assert kw in md, kw
        assert "财务健康分" not in md
        assert "持有或加仓" not in md
        assert "<font" not in md
        # 完整同日复用
        repeated = svc.generate_report("600519", "贵州茅台")
        assert repeated["status"] == "already_exists"
        assert get_db().get_financial_analysis_report(report_id) is not None
        get_db().delete_financial_analysis_report(report_id)

    def test_non_a_share(self):
        import pytest

        import src.services.financial_analysis_service as svc
        with pytest.raises(ValueError):
            svc.generate_report("TSLA")


class TestStorage:
    def test_roundtrip(self):
        from src.storage import get_db

        db = get_db()
        assert db.save_financial_analysis_report(
            {"id": "fa_rt", "stock_code": "000001", "stock_name": "平安银行",
             "md_path": "/tmp/none.md", "health_score": 64.5, "analysis_json": "{}"}
        )
        assert db.get_financial_analysis_report("fa_rt")["health_score"] == 64.5
        rows, total = db.list_financial_analysis_reports(stock_code="000001")
        assert any(r["id"] == "fa_rt" for r in rows)
        assert db.delete_financial_analysis_report("fa_rt") is not None
        assert db.get_financial_analysis_report("fa_rt") is None
