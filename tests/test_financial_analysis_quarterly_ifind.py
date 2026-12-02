# -*- coding: utf-8 -*-
"""issue #110：个股财务专项最新已披露季报（累计对比）回归（修订轮）。

真实入口、供应商替身（重放 JSON 响应与真实 MCP 传输载荷）：
- adapter：显式非年末期次 + C='3' 合并调整请求契约、FDREPORT/FL 回显核对、
  披露证据即锁定（金额全空也锚定已验证披露日）、单 slot 采集路径（HTTP 优
  先 → 同期 MCP 至多一次）、严格资格门（同期精确相等 / YTD/annual 基数 /
  合并调整口径 / 单位币种 / 无归一化错误 / 披露证据严格晚于报告期）；
- MCP 侧：mock 真实 ``IfindFetcher.query`` 载荷（markdown 表 + indicators_
  params 元数据），不 mock ``financial_snapshot``/``quarterly_snapshot``——
  问句含经营现金流净额与营业成本、真实列名解析、异期/母公司/调整前/缺披
  露候选被拒；
- service：统一完整性判定纳入季报核心证据、由盈转亏、毛利率缺项（银行）、
  较早期回退展示、单期合格数、期次/字段级渠道与披露日证据渲染。

时点锚定：整组候选/披露门固定 2026-12-02（跨季度稳定），供应商与 service
共用同一锚。全部离线：不读 .env、不发真实供应商请求。
"""
from __future__ import annotations

import json
from datetime import date

import pytest

from data_provider import ifind_http_daily_adapter as A
from data_provider import ifind_fundamental_adapter as m
from data_provider.cross_source_validator import AnchorReading

from tests.test_financial_analysis_annual_ifind import (  # noqa: F401  (pytest fixtures)
    CODE,
    CORE,
    IDENTITY,
    specialist_env,
)

# 整组测试锚：候选期、披露采纳门与期次键全部固定（跨季度边界稳定）。
ANCHOR = date(2026, 12, 2)


@pytest.fixture(autouse=True)
def fixed_quarter_anchor(monkeypatch):
    """适配器时间锚定为 ANCHOR：季报/年报候选与披露门共用同一测试时点。"""

    class FakeDate(date):
        @classmethod
        def today(cls):
            return cls(ANCHOR.year, ANCHOR.month, ANCHOR.day)
    monkeypatch.setattr(A, "_date", FakeDate)


def _real_deadline(seconds: float) -> float:
    return A.monotonic() + seconds


def _disclosed_for(period: str) -> str:
    """期末后的合理披露日（> 报告期、≤ ANCHOR 钳制）：重放替身用。"""
    year = int(period[:4])
    defaults = {
        "0331": f"{year}0428", "0630": f"{year}0829",
        "0930": f"{year}1028", "1231": f"{year + 1}0428",
    }
    return min(defaults[period[4:]], ANCHOR.strftime("%Y%m%d"))


def _echo_root(period: str, specs: tuple) -> dict:
    """真实供应商回显根（300260.SZ 实测形态）：inputParams.params[] 按
    function 分组，FDREPORT 回显请求期、dc 组带 FL=C 枚举。"""
    functions = []
    for _field, indicator, _unit, form, _cal in specs:
        params = [{"name": "FDREPORT", "value": period}]
        if form == "dc":
            params.append({"name": "FL", "value": "3"})
        functions.append({"function": indicator, "id": f"fid-{len(functions)}",
                          "params": params})
    functions.append({
        "function": A._FINANCE_DISCLOSED_AT_INDICATOR, "id": "fid-dd",
        "params": [{"name": "FDREPORT", "value": period}],
    })
    return {"inputParams": {"params": functions}}


def _quarterly_payload(period: str, values: dict | None = None, *, code: str = IDENTITY) -> bytes:
    """季报期响应替身：按季报字段规格填表（values None → 全 123.45），
    携带真实回显根（回显核对全程生效）。"""
    table: dict = {}
    for field, indicator, _unit, _form, _cal in A._QUARTERLY_FIELD_SPECS:
        table[indicator] = [123.45 if values is None else values.get(field)]
    table[A._FINANCE_DISCLOSED_AT_INDICATOR] = [_disclosed_for(period)]
    body = {"errorcode": 0, "errmsg": "", **_echo_root(period, A._QUARTERLY_FIELD_SPECS),
            "tables": [{"thscode": code, "table": table}]}
    return json.dumps(body).encode("utf-8")


def _quarterly_curl(values_by_period: dict[str, dict | bytes] | None = None):
    """按请求期次分发季报响应的 curl 替身；返回 (calls, handler)。"""
    calls: list[dict] = []

    def handler(url, headers, body, *, label):
        payload = json.loads(body or b"{}")
        period = payload["indipara"][0]["indiparams"][0]
        calls.append({"url": url, "body": payload, "label": label})
        entry = (values_by_period or {}).get(period)
        if isinstance(entry, (bytes, bytearray)):
            return 200, entry
        return 200, _quarterly_payload(period, entry)

    return calls, handler


def _blank_disclosure(handler, hidden_period: str, value: str | None = None):
    """包一层：把指定期次的披露日格置空（供应商空白 = 未知，非确定未披露）。"""

    def patched(url, headers, body, *, label):
        status, payload_bytes = handler(url, headers, body, label=label)
        request_period = json.loads(body)["indipara"][0]["indiparams"][0]
        if request_period == hidden_period:
            data = json.loads(payload_bytes)
            data["tables"][0]["table"][A._FINANCE_DISCLOSED_AT_INDICATOR] = [value]
            return status, json.dumps(data).encode("utf-8")
        return status, payload_bytes
    return patched


# 新莱应材 2026Q3 / 2025Q3 累计经营现金流与公告逐分一致（#108 验收样本）。
LOCK_PERIOD = "20260930"
PRIOR_YTD_PERIOD = "20250930"
PRIOR_YE_PERIOD = "20251231"

XINLAI_LOCKED = {
    "revenue": 2_518_289_775.59,
    "net_profit": 153_664_035.33,
    "op_cash_flow": -15_578_636.77,
    "assets": 6_402_883_929.66,
    "liabilities": 4_175_415_178.69,
    "operating_cost": 1_928_452_311.08,
}
XINLAI_PRIOR_YTD = {
    "revenue": 2_081_356_943.72,
    "net_profit": 128_372_518.41,
    "op_cash_flow": 164_581_235.03,
    "assets": 5_913_302_551.72,
    "liabilities": 3_812_664_210.44,
    "operating_cost": 1_610_662_144.35,
}
XINLAI_PRIOR_YE = {
    "assets": 5_663_383_720.51,
    "liabilities": 3_559_803_120.51,
}
XINLAI_H1 = {
    "revenue": 1_598_654_321.05,
    "net_profit": 97_221_834.66,
    "op_cash_flow": 84_166_663.85,
    "assets": 6_017_404_118.33,
    "liabilities": 3_856_442_607.92,
    "operating_cost": 1_225_440_118.72,
}


def _xinlai_values_by_period() -> dict[str, dict]:
    return {
        LOCK_PERIOD: dict(XINLAI_LOCKED),
        PRIOR_YTD_PERIOD: dict(XINLAI_PRIOR_YTD),
        PRIOR_YE_PERIOD: dict(XINLAI_PRIOR_YE),
    }


# ---------------------------------------------------------------------------
# MCP 真实传输替身：mock IfindFetcher.query（markdown 表 + 指标元数据），
# 不 mock financial_snapshot/quarterly_snapshot —— 问句内容、真实列名解析、
# 元数据口径与披露列全部走真实实现。
# ---------------------------------------------------------------------------

_MCP_FIELD_LABELS = {
    "revenue": "营业收入",
    "net_profit": "归属于母公司所有者的净利润",
    "op_cash_flow": "经营活动产生的现金流量净额",
    "operating_cost": "营业成本",
    "assets": "资产总计",
    "liabilities": "负债合计",
}


def _mcp_ifind_data(period: str, values: dict, *, disclosed: str | None,
                    code: str = IDENTITY, scope: str = "合并报表(调整)",
                    adjustment: str = "调整后", row_date: str | None = None,
                    unit: str = "元", currency: str = "人民币") -> "m.IfindData":
    """真实响应形态替身：markdown 表 + 逐列元数据（#110 复审要求）。"""
    labels = list(_MCP_FIELD_LABELS.values())
    cols = ["证券代码", "日期", *(f"{label}（单位：{unit}）" for label in labels),
            "定期报告实际披露日期"]
    row = [code, row_date or period]
    for field in _MCP_FIELD_LABELS:
        value = values.get(field)
        row.append("" if value is None else f"{value}")
    row.append(disclosed or "")
    answer = "\n".join("|" + "|".join(cells) + "|" for cells in (cols, ["---"] * len(cols), row))
    meta: dict = {}
    for label in labels:
        meta[label] = {"单位": unit, "币种": currency, "报表类型": scope,
                       "调整口径": adjustment, "报告期": period}
    meta["定期报告实际披露日期"] = {"报告期": period}
    return m.IfindData(answer=answer, indicators_params=meta)


def _mount_mcp_query(monkeypatch, payload_by_period: dict[str, "m.IfindData"]):
    """真实传输替身：按问句中的显式期分发 IfindData；返回问句列表。"""
    questions: list[str] = []

    def fake_query(self, tool, question, *, deadline=None):
        questions.append(question)
        for period, data in payload_by_period.items():
            if f"报告期{period}" in question:
                return data
        return m.IfindData(answer="（无数据）", indicators_params={})

    monkeypatch.setattr(m.IfindFetcher, "query", fake_query)
    return questions


@pytest.fixture()
def quarterly_env(monkeypatch):
    """标准 HTTP 启用（MCP 关闭）+ 认证替身。"""
    from tests.ifind_daily_testutil import http_enabled_config
    http_enabled_config(monkeypatch, enabled=True, mcp_enabled=False)
    monkeypatch.setattr(
        A, "_resolve_access_token",
        lambda refresh, *, force_refresh=False: (
            "tok_refreshed" if force_refresh else "tok_test_access"
        ),
    )


# ---------------------------------------------------------------------------
# adapter：季报锁定、比较期与 MCP 边界
# ---------------------------------------------------------------------------

class TestAdapterQuarterlyCurrent:
    def test_lock_request_contract_c3_nonannual_periods(self, quarterly_env, monkeypatch):
        """显式非年末期次 + C='3'（合并调整）+ 披露日指标单参数；锁定后只取
        上年同期与上年末两个比较期（同一 C=3 口径组），不再探测更早期。"""
        calls, handler = _quarterly_curl()
        monkeypatch.setattr(A, "_http_api_curl_post", handler)
        out = A.ifind_http_quarterly_current(CODE, deadline=_real_deadline(10))
        assert [call["body"]["indipara"][0]["indiparams"][0] for call in calls] == [
            LOCK_PERIOD, PRIOR_YTD_PERIOD, PRIOR_YE_PERIOD,
        ], "锁定即止：仅本期 + 两个比较期出站"
        for call in calls:
            assert call["body"]["codes"] == IDENTITY
            params = {p["indicator"]: p.get("indiparams") for p in call["body"]["indipara"]}
            for indicator in ("ths_revenue_stock", "ths_np_atoopc_stock", "ths_ncf_from_oa_stock",
                              "ths_total_assets_stock", "ths_total_liab_stock",
                              "ths_operating_cost_stock"):
                assert params[indicator] == [call["body"]["indipara"][0]["indiparams"][0], "3"], indicator
            assert len(params[A._FINANCE_DISCLOSED_AT_INDICATOR]) == 1
        assert out["locked"] is not None
        assert out["locked"]["period"] == "2026-09-30"
        assert out["latest_unconfirmed"] is False
        assert out["locked"] is not None and out["prior_ytd"] is not None \
            and out["prior_year_end"] is not None and not out["latest_unconfirmed"]
        assert out["source"] == "ifind_http"
        assert out["read_channel"] == "http"

    def test_shared_snapshot_question_stays_verbatim(self, monkeypatch):
        """共享 financial_snapshot 默认问句不含季报新增字段（逐字不变）；
        季度批次问句含经营现金流净额与营业成本（实际出站目标含所需字段）。"""
        captured: list[str] = []

        def fake_query(self, tool, question, *, deadline=None):
            captured.append(question)
            return m.IfindData(answer="（无数据）", indicators_params={})
        monkeypatch.setattr(m.IfindFetcher, "query", fake_query)
        fetcher = m.IfindFetcher("https://fixture.invalid/mcp", "test-only", 8.0)
        with pytest.raises(Exception):
            fetcher.financial_snapshot("300260.SZ", "20260930", deadline=_real_deadline(10))
        shared = captured[0]
        assert "现金流量净额" not in shared and "营业成本" not in shared, "共享问句逐字不变"
        with pytest.raises(Exception):
            fetcher.quarterly_snapshot("300260.SZ", "20260930", deadline=_real_deadline(10))
        quarterly = captured[1]
        assert "经营活动产生的现金流量净额" in quarterly
        assert "营业成本" in quarterly
        assert "报告期20260930" in quarterly, "显式期出站"

    @pytest.mark.parametrize("disclosed", [None, "未披露（预计20261028）"])
    def test_walks_past_unknown_newest_and_marks_latest_unconfirmed(self, quarterly_env, monkeypatch, disclosed):
        """最新期披露空白（未知，非确定未披露）→ 向前选期锁定较早已披露季报；
        报告组携带最新期无法确认证据；候选不含年末期（无年/季交叉）。"""
        calls, handler = _quarterly_curl({
            PRIOR_YTD_PERIOD: dict(XINLAI_PRIOR_YTD),
            PRIOR_YE_PERIOD: dict(XINLAI_PRIOR_YE),
            "20260630": dict(XINLAI_H1),
        })
        monkeypatch.setattr(A, "_http_api_curl_post", _blank_disclosure(handler, LOCK_PERIOD, disclosed))
        out = A.ifind_http_quarterly_current(CODE, deadline=_real_deadline(10))
        requested = [call["body"]["indipara"][0]["indiparams"][0] for call in calls]
        assert requested[0] == LOCK_PERIOD
        assert all(not p.endswith("1231") for p in requested[:len(requested) - 2]), \
            "锁定前候选期不得含年末期"
        assert out["locked"]["period"] == "2026-06-30"
        assert out["latest_unconfirmed"] is True
        assert out["unconfirmed"] == [{"period": "2026-09-30", "reason": "invalid_response"}]
        assert out["locked"] is not None and (out["missing"] or out["unconfirmed"] or out["latest_unconfirmed"])

    def test_timeout_at_newest_stops_without_earlier_egress(self, quarterly_env, monkeypatch):
        """较新期超时（MCP 不可用）：无披露证据即不越过该期继续选期。"""
        calls, _handler = _quarterly_curl()

        def timing_out(url, headers, body, *, label):
            raise A.DataFetchError("ifind http finance http status 504")
        monkeypatch.setattr(A, "_http_api_curl_post", timing_out)
        out = A.ifind_http_quarterly_current(CODE, deadline=_real_deadline(10))
        assert out["locked"] is None
        assert out["unconfirmed"] == [{"period": "2026-09-30", "reason": "failed"}]
        assert out["locked"] is None

    def test_transport_failure_tries_same_period_mcp_before_stop(self, quarterly_env, monkeypatch):
        """HTTP 传输失败：先尝试同期 MCP（一次），两渠道均无证据才停（不越过
        该期盲目向前；失败转结构化原因不外泄原文）。"""
        from src.config import get_config
        get_config().enable_ifind_mcp = True
        questions = _mount_mcp_query(monkeypatch, {
            LOCK_PERIOD: _mcp_ifind_data(LOCK_PERIOD, XINLAI_LOCKED, disclosed="2026-10-28"),
            PRIOR_YTD_PERIOD: _mcp_ifind_data(PRIOR_YTD_PERIOD, XINLAI_PRIOR_YTD, disclosed="2025-10-28"),
            PRIOR_YE_PERIOD: _mcp_ifind_data(PRIOR_YE_PERIOD, XINLAI_PRIOR_YE, disclosed="2026-04-28"),
        })

        def timing_out(url, headers, body, *, label):
            raise A.DataFetchError("ifind http finance http status 504 secret-token")
        monkeypatch.setattr(A, "_http_api_curl_post", timing_out)
        out = A.ifind_http_quarterly_current(
            CODE, deadline=_real_deadline(10),
            mcp_endpoint="https://fixture.invalid/mcp", mcp_token="test-only",
            mcp_timeout=8.0,
        )
        assert out["locked"] is not None, "同期 MCP 补上 HTTP 失败的锁定"
        assert out["locked"]["period"] == "2026-09-30"
        assert out["locked"]["revenue"] == XINLAI_LOCKED["revenue"]
        assert out["read_channel"] == "mcp", \
            "HTTP 全失败、三个 slot 均由 MCP 承载 → 来源如实标 MCP（不冒认标准 API）"
        assert len(questions) >= 3, "HTTP 失败后各 slot 均向 MCP 发起同期批次"
        # 两渠道合计取得全部 slot 记录且最新期确认（HTTP 传输失败被同期 MCP
        # 补齐，不伪装也不额外降级）。
        assert out["prior_ytd"] is not None and out["prior_year_end"] is not None
        assert not out["latest_unconfirmed"]

    def test_http_subwindow_exhausted_mcp_still_attempts(self, quarterly_env, monkeypatch):
        """HTTP 子窗口耗尽而全窗口未耗尽：仅跳过 HTTP 读取，MCP 按原预算
        尝试（不被 API 子截止剪裁、不被 slot 预算门反向阻断），不记
        budget_exhausted（#110 修订：预算复查）。"""
        from src.config import get_config
        get_config().enable_ifind_mcp = True
        monkeypatch.setattr(A, "_finance_api_deadline", lambda d: A.monotonic() - 1.0)
        http_calls: list[str] = []

        def counting_http(url, headers, body, *, label):
            period = json.loads(body)["indipara"][0]["indiparams"][0]
            http_calls.append(period)
            return 200, _quarterly_payload(period, {})
        monkeypatch.setattr(A, "_http_api_curl_post", counting_http)
        questions: list[str] = []
        deadlines: list[float] = []

        def fake_query(self, tool, question, *, deadline=None):
            questions.append(question)
            deadlines.append(deadline if deadline is not None else float("inf"))
            for period, data in {
                LOCK_PERIOD: _mcp_ifind_data(LOCK_PERIOD, XINLAI_LOCKED, disclosed="2026-10-28"),
                PRIOR_YTD_PERIOD: _mcp_ifind_data(PRIOR_YTD_PERIOD, XINLAI_PRIOR_YTD,
                                                  disclosed="2025-10-28"),
                PRIOR_YE_PERIOD: _mcp_ifind_data(PRIOR_YE_PERIOD, XINLAI_PRIOR_YE,
                                                 disclosed="2026-04-28"),
            }.items():
                if f"报告期{period}" in question:
                    return data
            return m.IfindData(answer="（无数据）", indicators_params={})
        monkeypatch.setattr(m.IfindFetcher, "query", fake_query)
        out = A.ifind_http_quarterly_current(
            CODE, deadline=_real_deadline(10),
            mcp_endpoint="https://fixture.invalid/mcp", mcp_token="test-only",
            mcp_timeout=8.0,
        )
        assert http_calls == [], "HTTP 子窗口耗尽：零 HTTP 出站"
        assert len(questions) == 3, "MCP 按原预算覆盖三个 slot"
        assert all(d > A.monotonic() for d in deadlines), "MCP 收到未剪裁的原预算截止"
        assert out["locked"] is not None and out["locked"]["period"] == "2026-09-30"
        assert not any(m["reason"] == "budget_exhausted" for m in out["missing"])
        assert not any(u["reason"] == "budget_exhausted" for u in out["unconfirmed"])
        assert out["locked"] is not None and out["prior_ytd"] is not None \
            and out["prior_year_end"] is not None and not out["latest_unconfirmed"]

    def test_comparison_failure_keeps_locked_period(self, quarterly_env, monkeypatch):
        """上年同期传输失败：锁定本期保留为单期合格值，比较缺口如实记录。"""
        calls, handler = _quarterly_curl({
            PRIOR_YE_PERIOD: dict(XINLAI_PRIOR_YE),
        })

        def flaky(url, headers, body, *, label):
            period = json.loads(body)["indipara"][0]["indiparams"][0]
            if period == PRIOR_YTD_PERIOD:
                raise A.DataFetchError("ifind http finance http status 500")
            return handler(url, headers, body, label=label)
        monkeypatch.setattr(A, "_http_api_curl_post", flaky)
        out = A.ifind_http_quarterly_current(CODE, deadline=_real_deadline(10))
        assert out["locked"] is not None
        assert out["prior_ytd"] is None
        assert out["missing"] == [{"period": "2025-09-30", "reason": "failed"}]
        assert out["locked"] is not None and (out["missing"] or out["unconfirmed"] or out["latest_unconfirmed"])

    def test_core_amounts_units_debt_ratio_and_computed_gross_margin(self, quarterly_env, monkeypatch):
        """核心金额按元保留（负值/零值原样），资产负债率同口径 Decimal 计算，
        毛利率由同口径营收与营业成本计算并携带口径依据。"""
        values_by_period = _xinlai_values_by_period()
        values_by_period[LOCK_PERIOD] = {**XINLAI_LOCKED, "op_cash_flow": 0.0}
        _calls, handler = _quarterly_curl(values_by_period)
        monkeypatch.setattr(A, "_http_api_curl_post", handler)
        out = A.ifind_http_quarterly_current(CODE, deadline=_real_deadline(10))
        locked = out["locked"]
        assert locked["revenue"] == XINLAI_LOCKED["revenue"]
        assert locked["net_profit"] == XINLAI_LOCKED["net_profit"]
        assert locked["op_cash_flow"] == 0.0
        assert locked["assets_total"] == XINLAI_LOCKED["assets"]
        assert locked["total_debt"] == XINLAI_LOCKED["liabilities"]
        assert locked["debt_ratio"] == pytest.approx(
            XINLAI_LOCKED["liabilities"] / XINLAI_LOCKED["assets"] * 100, abs=0.01)
        expected_gm = (XINLAI_LOCKED["revenue"] - XINLAI_LOCKED["operating_cost"]) \
            / XINLAI_LOCKED["revenue"] * 100
        assert locked["gross_margin"] == pytest.approx(expected_gm, abs=0.01)
        assert locked["gross_margin_basis"]["statement_scope"] == "consolidated"
        assert locked["gross_margin_basis"]["adjustment"] == "restated"
        for field in ("revenue", "net_profit", "op_cash_flow"):
            meta = locked["field_meta"][field]
            assert meta["unit"] == "currency_base"
            assert meta["period_basis"] == "YTD", "季报流量为累计口径"
            assert meta["disclosed_at"] == "2026-10-28"
        assert out["prior_year_end"]["field_meta"]["assets_total"]["period_basis"] == "annual"

    def test_disclosed_empty_http_period_anchors_with_disclosure(self, quarterly_env, monkeypatch):
        """披露合格但金额全空：锚定已验证披露日（披露证据保留、金额缺口如实），
        不按未知跳期（窄专项路径；共享路径语义不变）。"""
        from data_provider.cross_source_validator import SourceReadError

        def handler(url, headers, body, *, label):
            payload = json.loads(body)
            period = payload["indipara"][0]["indiparams"][0]
            response = json.loads(_quarterly_payload(period, {}))
            return 200, json.dumps(response).encode("utf-8")
        monkeypatch.setattr(A, "_http_api_curl_post", handler)
        out = A.ifind_http_quarterly_current(CODE, deadline=_real_deadline(10))
        locked = out["locked"]
        assert locked is not None
        assert locked["period"] == "2026-09-30"
        assert locked["disclosure_date"] == "2026-10-28", "已验证披露日锚定"
        assert locked["revenue"] is None and locked["op_cash_flow"] is None
        # 共享路径（不传窄参数）对同一形态仍按未知拒绝：默认语义不变。
        shared_payload = json.loads(_quarterly_payload(LOCK_PERIOD, {}))
        with pytest.raises(SourceReadError):
            A._parse_finance_table(
                shared_payload, IDENTITY, LOCK_PERIOD,
                access_token="test-only", extra_secrets=(),
                specs=A._QUARTERLY_FIELD_SPECS,
                report_type_enum=A._FINANCE_REPORT_TYPE_ENUM, period_echo=True,
            )
        assert out["locked"] is not None and (out["missing"] or out["unconfirmed"] or out["latest_unconfirmed"])

    def test_comparison_period_unknown_disclosure_is_missing_gap(self, quarterly_env, monkeypatch):
        """上年同期披露空白（未知）：该比较期记缺口，本期保留。"""
        calls, handler = _quarterly_curl({
            PRIOR_YE_PERIOD: dict(XINLAI_PRIOR_YE),
        })
        monkeypatch.setattr(A, "_http_api_curl_post", _blank_disclosure(handler, PRIOR_YTD_PERIOD))
        out = A.ifind_http_quarterly_current(CODE, deadline=_real_deadline(10))
        assert out["locked"] is not None
        assert out["prior_ytd"] is None
        assert out["missing"] == [{"period": "2025-09-30", "reason": "invalid_response"}]

    @pytest.mark.parametrize("wrong_echo", ["1", 1])
    def test_period_echo_contradiction_rejects_and_walks_earlier(self, quarterly_env, monkeypatch, wrong_echo):
        """FDREPORT/FL 回显核对随季报规格生效（真实回显根）：错 FL 整期拒绝
        并向前选期。"""
        calls, handler = _quarterly_curl({
            PRIOR_YTD_PERIOD: dict(XINLAI_PRIOR_YTD),
            PRIOR_YE_PERIOD: dict(XINLAI_PRIOR_YE),
            "20260630": dict(XINLAI_H1),
        })

        def wrong_fl(url, headers, body, *, label):
            status, payload_bytes = handler(url, headers, body, label=label)
            payload = json.loads(body)
            period = payload["indipara"][0]["indiparams"][0]
            if period == LOCK_PERIOD:
                data = json.loads(payload_bytes)
                for group in data["inputParams"]["params"]:
                    for item in group["params"]:
                        if item["name"] == "FL":
                            item["value"] = wrong_echo
                return status, json.dumps(data).encode("utf-8")
            return status, payload_bytes
        monkeypatch.setattr(A, "_http_api_curl_post", wrong_fl)
        out = A.ifind_http_quarterly_current(CODE, deadline=_real_deadline(10))
        assert out["locked"]["period"] == "2026-06-30", "错 FL 期次级拒绝后锁定更早期"
        assert out["latest_unconfirmed"] is True

    def test_disclosure_evidence_locks_even_without_core_amounts(self, quarterly_env, monkeypatch):
        """披露证据即锁定：最新期披露合格但核心金额缺失也锁本期（不向前假装
        更早期为最新），缺口如实保留交补缺通道。"""
        calls, handler = _quarterly_curl({
            LOCK_PERIOD: {"operating_cost": 1_928_452_311.08},
        })
        monkeypatch.setattr(A, "_http_api_curl_post", handler)
        out = A.ifind_http_quarterly_current(CODE, deadline=_real_deadline(10))
        requested = [call["body"]["indipara"][0]["indiparams"][0] for call in calls]
        assert requested == [LOCK_PERIOD, PRIOR_YTD_PERIOD, PRIOR_YE_PERIOD], \
            "锁本期后仅补两个比较期，不向前把较老期当最新"
        locked = out["locked"]
        assert locked is not None
        assert locked["period"] == "2026-09-30"
        assert locked["disclosure_date"] == "2026-10-28", "披露证据保留"
        assert locked["revenue"] is None and locked["net_profit"] is None
        # 本期零核心金额：适配器如实保留记录，完整性降级由 service 统一判定。
        assert out["prior_ytd"] is not None and out["prior_year_end"] is not None


class TestAdapterMcpBoundary:
    """MCP 边界全部经真实 query 载荷回归（不 mock 快照方法本身）。"""

    def _run_http_fill(self, quarterly_env, monkeypatch, *, locked_values: dict,
                       mcp_payloads: dict):
        from src.config import get_config
        get_config().enable_ifind_mcp = True
        values_by_period = {
            LOCK_PERIOD: dict(locked_values),
            PRIOR_YTD_PERIOD: dict(XINLAI_PRIOR_YTD),
            PRIOR_YE_PERIOD: dict(XINLAI_PRIOR_YE),
        }
        _calls, handler = _quarterly_curl(values_by_period)
        monkeypatch.setattr(A, "_http_api_curl_post", handler)
        questions = _mount_mcp_query(monkeypatch, mcp_payloads)
        out = A.ifind_http_quarterly_current(
            CODE, deadline=_real_deadline(10),
            mcp_endpoint="https://fixture.invalid/mcp", mcp_token="test-only",
            mcp_timeout=8.0,
        )
        return out, questions

    def test_fills_missing_field_same_period_with_disclosure_evidence(self, quarterly_env, monkeypatch):
        """缺项由 MCP 同证券/同指标/同报告期/同口径且披露日可证实的候选补回，
        字段证据保留实际渠道（mcp）。"""
        locked = {**XINLAI_LOCKED, "net_profit": None}
        mcp_payloads = {
            LOCK_PERIOD: _mcp_ifind_data(LOCK_PERIOD, {"net_profit": 153_664_035.33},
                                         disclosed="2026-10-28"),
        }
        out, questions = self._run_http_fill(quarterly_env, monkeypatch,
                                             locked_values=locked, mcp_payloads=mcp_payloads)
        assert len(questions) == 1 and "报告期20260930" in questions[0], \
            "只为缺项期发起一次 MCP 批次"
        assert out["locked"]["net_profit"] == 153_664_035.33
        assert out["locked"]["field_meta"]["net_profit"]["channel"] == "mcp"
        assert "locked:net_profit" in out["mcp_filled"]
        assert out["locked"] is not None and out["prior_ytd"] is not None \
            and out["prior_year_end"] is not None and not out["latest_unconfirmed"]

    def test_candidate_without_disclosure_evidence_rejected(self, quarterly_env, monkeypatch):
        """MCP 候选缺披露列：拒绝补缺，缺口如实保留（不由 HTTP/请求期代拟）。"""
        locked = {**XINLAI_LOCKED, "net_profit": None}
        mcp_payloads = {
            LOCK_PERIOD: _mcp_ifind_data(LOCK_PERIOD, {"net_profit": 153_664_035.33},
                                         disclosed=None),
        }
        out, _q = self._run_http_fill(quarterly_env, monkeypatch,
                                      locked_values=locked, mcp_payloads=mcp_payloads)
        assert out["locked"]["net_profit"] is None
        assert out["mcp_filled"] == []

    def test_other_period_candidate_never_fills_newer_period(self, quarterly_env, monkeypatch):
        """Q2 数据（行日期 20260630）不得填入 Q3（精确同期门）：财期身份明确。"""
        locked = {**XINLAI_LOCKED, "net_profit": None}
        mcp_payloads = {
            LOCK_PERIOD: _mcp_ifind_data(LOCK_PERIOD, {"net_profit": 97_221_834.66},
                                         disclosed="2026-08-29", row_date="20260630"),
        }
        out, _q = self._run_http_fill(quarterly_env, monkeypatch,
                                      locked_values=locked, mcp_payloads=mcp_payloads)
        assert out["locked"]["net_profit"] is None
        assert out["mcp_filled"] == []

    def test_parent_scope_candidate_rejected(self, quarterly_env, monkeypatch):
        """母公司报表/调整前候选（真实元数据形态）拒绝补缺：口径与 C=3 组冲突。"""
        locked = {**XINLAI_LOCKED, "net_profit": None}
        mcp_payloads = {
            LOCK_PERIOD: _mcp_ifind_data(LOCK_PERIOD, {"net_profit": 10.0},
                                         disclosed="2026-10-28",
                                         scope="母公司报表", adjustment="调整前"),
        }
        out, _q = self._run_http_fill(quarterly_env, monkeypatch,
                                      locked_values=locked, mcp_payloads=mcp_payloads)
        assert out["locked"]["net_profit"] is None
        assert out["mcp_filled"] == []

    def test_no_mcp_call_when_core_values_healthy(self, quarterly_env, monkeypatch):
        """健康值零验证出站：核心金额齐备时不向 MCP 发起任何调用（含比较期
        角色外字段——上年末收入/成本缺失不触发出站）。"""
        mcp_payloads = {
            LOCK_PERIOD: _mcp_ifind_data(LOCK_PERIOD, {"revenue": 1.0}, disclosed="2026-10-28"),
        }
        out, questions = self._run_http_fill(quarterly_env, monkeypatch,
                                             locked_values=dict(XINLAI_LOCKED),
                                             mcp_payloads=mcp_payloads)
        assert questions == [], "健康值（含上年末仅余额覆盖）不得触发 MCP 出站"
        assert out["mcp_filled"] == []

    def test_agreement_marked_same_source_cross_check(self, quarterly_env, monkeypatch):
        """MCP 应答与标准 API 一致的重合字段（同一资格门通过）：标为同源核对
        （不采纳、不覆盖）。"""
        locked = {**XINLAI_LOCKED, "net_profit": None}
        mcp_payloads = {
            LOCK_PERIOD: _mcp_ifind_data(
                LOCK_PERIOD,
                {"net_profit": 153_664_035.33, "revenue": XINLAI_LOCKED["revenue"]},
                disclosed="2026-10-28"),
        }
        out, _q = self._run_http_fill(quarterly_env, monkeypatch,
                                      locked_values=locked, mcp_payloads=mcp_payloads)
        assert out["locked"]["revenue"] == XINLAI_LOCKED["revenue"], "HTTP 优先，MCP 不覆盖"
        assert out["locked"]["field_meta"]["revenue"]["channel"] == "http"
        assert "locked:revenue" in out["cross_checked"], "资格门通过且一致才标同源核对"

    def test_cross_check_requires_full_eligibility_not_numeric_equality(self, quarterly_env, monkeypatch):
        """健康值不因数字碰巧相等而交叉标记：候选缺披露证据时即使数值一致
        也不标同源核对。"""
        mcp_payloads = {
            LOCK_PERIOD: _mcp_ifind_data(LOCK_PERIOD, {"revenue": XINLAI_LOCKED["revenue"]},
                                         disclosed=None),
        }
        out, questions = self._run_http_fill(quarterly_env, monkeypatch,
                                             locked_values=dict(XINLAI_LOCKED),
                                             mcp_payloads=mcp_payloads)
        assert questions == [], "健康值不触发补缺出站"
        assert out["cross_checked"] == [], "无独立披露证据的重合不标同源核对"

    def test_mcp_fills_empty_comparison_slot(self, quarterly_env, monkeypatch):
        """上年末传输失败后空 slot：合格 MCP 同期候选补回余额（披露日可证实）。"""
        from src.config import get_config
        get_config().enable_ifind_mcp = True
        values_by_period = {
            LOCK_PERIOD: dict(XINLAI_LOCKED),
            PRIOR_YTD_PERIOD: dict(XINLAI_PRIOR_YTD),
        }
        _calls, handler = _quarterly_curl(values_by_period)

        def year_end_fails(url, headers, body, *, label):
            period = json.loads(body)["indipara"][0]["indiparams"][0]
            if period == PRIOR_YE_PERIOD:
                raise A.DataFetchError("ifind http finance http status 500")
            return handler(url, headers, body, label=label)
        monkeypatch.setattr(A, "_http_api_curl_post", year_end_fails)
        questions = _mount_mcp_query(monkeypatch, {
            PRIOR_YE_PERIOD: _mcp_ifind_data(PRIOR_YE_PERIOD, XINLAI_PRIOR_YE,
                                             disclosed="2026-04-28"),
        })
        out = A.ifind_http_quarterly_current(
            CODE, deadline=_real_deadline(10),
            mcp_endpoint="https://fixture.invalid/mcp", mcp_token="test-only",
            mcp_timeout=8.0,
        )
        assert len(questions) == 1 and f"报告期{PRIOR_YE_PERIOD}" in questions[0]
        assert out["prior_year_end"] is not None
        assert out["prior_year_end"]["total_debt"] == XINLAI_PRIOR_YE["liabilities"]
        assert "prior_year_end:liabilities" in out["mcp_filled"]
        assert out["prior_year_end"]["field_meta"]["total_debt"]["channel"] == "mcp"


class TestAdapterMcpOnlyChannel:
    def _mcp_payloads_full(self) -> dict:
        return {
            LOCK_PERIOD: _mcp_ifind_data(LOCK_PERIOD, XINLAI_LOCKED, disclosed="2026-10-28"),
            PRIOR_YTD_PERIOD: _mcp_ifind_data(PRIOR_YTD_PERIOD, XINLAI_PRIOR_YTD,
                                              disclosed="2025-10-28"),
            PRIOR_YE_PERIOD: _mcp_ifind_data(PRIOR_YE_PERIOD, XINLAI_PRIOR_YE,
                                             disclosed="2026-04-28"),
        }

    def _mcp_only(self, monkeypatch):
        from src.config import get_config
        get_config().enable_ifind_mcp = True
        monkeypatch.setattr(A, "ifind_http_daily_enabled", lambda: False)

    def test_locks_disclosed_quarter_from_mcp_when_http_off(self, quarterly_env, monkeypatch):
        """标准 API 不参与：MCP 对具体候选期证实披露并锁定本期（同一采集路径），
        异期/母公司/缺披露候选被资格门拒绝后按未知继续更早候选。"""
        self._mcp_only(monkeypatch)
        # 审查复现形态：问 2026Q3 却返回 20260630 母公司/调整前行 → 全部拒绝。
        wrong_payload = _mcp_ifind_data(
            "20260630",
            {"revenue": 150.0, "net_profit": 10.0, "op_cash_flow": -2.25,
             "operating_cost": 75.0, "assets": 300.0, "liabilities": 180.0},
            disclosed="20260829", scope="母公司报表", adjustment="调整前",
        )
        questions = _mount_mcp_query(monkeypatch, {
            LOCK_PERIOD: wrong_payload,
            "20260630": wrong_payload,
            "20260331": wrong_payload,
            "20250930": wrong_payload,
        })
        out = A.ifind_http_quarterly_current(
            CODE, deadline=_real_deadline(10),
            mcp_endpoint="https://fixture.invalid/mcp", mcp_token="test-only",
            mcp_timeout=8.0,
        )
        assert questions, "MCP-only 真实传输批次出站"
        assert out["locked"]["period"] == "2026-06-30"
        assert out["locked"]["revenue"] is None, "同一财期的母公司值仍须拒绝"
        assert out["locked"]["read_channel"] == "mcp"
        assert out["latest_unconfirmed"]
        assert all(u["reason"] in ("no_eligible_reading", "invalid_response")
                   for u in out["unconfirmed"])

    def test_mcp_only_locks_qualified_period(self, quarterly_env, monkeypatch):
        """MCP-only：各期真实载荷（合并调整 + 披露证据）合格 → 锁定本期并取
        比较期；无重复补缺出站。"""
        self._mcp_only(monkeypatch)
        questions = _mount_mcp_query(monkeypatch, self._mcp_payloads_full())
        out = A.ifind_http_quarterly_current(
            CODE, deadline=_real_deadline(10),
            mcp_endpoint="https://fixture.invalid/mcp", mcp_token="test-only",
            mcp_timeout=8.0,
        )
        assert out["locked"]["period"] == "2026-09-30"
        assert out["latest_unconfirmed"] is False
        assert out["read_channel"] == "mcp"
        assert out["locked"]["revenue"] == XINLAI_LOCKED["revenue"]
        assert out["mcp_filled"] == [], "MCP-only 不重复出站补缺"
        assert out["prior_ytd"]["op_cash_flow"] == XINLAI_PRIOR_YTD["op_cash_flow"]
        assert out["prior_year_end"]["total_debt"] == XINLAI_PRIOR_YE["liabilities"]
        assert out["locked"] is not None and out["prior_ytd"] is not None \
            and out["prior_year_end"] is not None and not out["latest_unconfirmed"]
        assert all(meta["channel"] == "mcp"
                   for meta in out["locked"]["field_meta"].values())

    @pytest.mark.parametrize(("disclosed", "conflicting"), [
        ("2026-10-28", False), ("2026-10-28", True), ("2026年报", False),
    ])
    def test_mcp_disclosure_only_requires_actual_date(self, quarterly_env, monkeypatch, disclosed, conflicting):
        self._mcp_only(monkeypatch)
        payloads = self._mcp_payloads_full()
        payloads[LOCK_PERIOD] = _mcp_ifind_data(LOCK_PERIOD, {}, disclosed=disclosed)
        if conflicting:
            first = _mcp_ifind_data(LOCK_PERIOD, {"revenue": 100.0}, disclosed=disclosed)
            conflict = _mcp_ifind_data(LOCK_PERIOD, {"revenue": 200.0}, disclosed=disclosed)
            payloads[LOCK_PERIOD] = first.model_copy(update={
                "answer": first.answer + "\n" + conflict.answer.splitlines()[-1],
            })
        payloads["20260630"] = _mcp_ifind_data("20260630", XINLAI_H1, disclosed="2026-08-29")
        _mount_mcp_query(monkeypatch, payloads)
        out = A.ifind_http_quarterly_current(
            CODE, deadline=_real_deadline(10),
            mcp_endpoint="https://fixture.invalid/mcp", mcp_token="test-only", mcp_timeout=8.0,
        )
        if disclosed == "2026-10-28":
            assert out["locked"]["period"] == "2026-09-30" and not out["latest_unconfirmed"]
            assert out["locked"]["revenue"] is None
            assert out["locked"]["read_channel"] == "mcp"
        else:
            assert out["locked"]["period"] == "2026-06-30" and out["latest_unconfirmed"]

    @pytest.mark.parametrize("symbol", ["920493", "920493.BJ", "920493 .BJ", "BJ920493"])
    def test_bse_reports_preserve_choice_annual_without_ifind_egress(
        self, specialist_env, monkeypatch, symbol,
    ):
        from src.services import financial_analysis_service as svc

        specialist_env.enable_ifind_mcp = True
        specialist_env.ifind_mcp_endpoint = "https://fixture.invalid/mcp"
        specialist_env.ifind_mcp_token = "test-only"
        annual_codes = []

        def choice_annual(code, limit):
            annual_codes.append(code)
            return {"years": [], "annual_source": "choice", "annual_routing": "choice"}

        def unexpected_egress(*args, **kwargs):
            pytest.fail("证券未通过 iFinD 资格门，不应出站")

        monkeypatch.setattr(svc, "_choice_annual_series", choice_annual)
        monkeypatch.setattr(A, "_http_api_curl_post", unexpected_egress)
        monkeypatch.setattr(m.IfindFetcher, "query", unexpected_egress)
        report = svc.generate_report(symbol, "fixture")
        assert annual_codes == ["920493"]
        assert report["status"] == "partial"
        assert report["analysis"]["quarterly"] is None

    def test_zero_egress_when_both_channels_absent(self, quarterly_env, monkeypatch):
        """两渠道均不可用：零出站结构化缺口（不抛异常）。"""
        questions: list[str] = []

        def fake_query(self, tool, question, *, deadline=None):
            questions.append(question)
            return m.IfindData(answer="（无数据）", indicators_params={})
        monkeypatch.setattr(m.IfindFetcher, "query", fake_query)
        monkeypatch.setattr(A, "ifind_http_daily_enabled", lambda: False)
        out = A.ifind_http_quarterly_current(CODE, deadline=_real_deadline(10))
        assert questions == []
        assert out["locked"] is None
        assert out["locked"] is None
        assert out["errors"] == ["standard_api_not_participating"]


# ---------------------------------------------------------------------------
# service：统一完整性、呈现与复用（真实编排 + 供应商替身）
# ---------------------------------------------------------------------------

class TestSpecialistQuarterlyReport:
    def _mount_xinlai(self, monkeypatch, *, locked_overrides: dict | None = None,
                      prior_ytd_blank: bool = False):
        """按 C 枚举区分年报与季报，包括两者共用的 12 月 31 日。"""
        from tests.test_financial_analysis_annual_ifind import _annual_payload
        calls: list[str] = []

        def handler(url, headers, body, *, label):
            payload = json.loads(body)
            period = payload["indipara"][0]["indiparams"][0]
            calls.append(period)
            if payload["indipara"][0]["indiparams"][1] == "1":
                return 200, _annual_payload(period, dict(CORE))
            values = _xinlai_values_by_period().get(period)
            if period == LOCK_PERIOD and locked_overrides is not None:
                values = {**XINLAI_LOCKED, **locked_overrides}
            response = _quarterly_payload(period, values)
            if prior_ytd_blank and period == PRIOR_YTD_PERIOD:
                data = json.loads(response)
                data["tables"][0]["table"][A._FINANCE_DISCLOSED_AT_INDICATOR] = [None]
                return 200, json.dumps(data).encode("utf-8")
            return 200, response
        monkeypatch.setattr(A, "_http_api_curl_post", handler)
        return calls

    def test_full_report_with_xinlai_cash_flow_pairs(self, specialist_env, monkeypatch, tmp_path):
        """新莱应材验收样本：两期三季报累计经营现金流与公告逐分一致，
        生成/详情/下载正文一致，完整报告同日复用。"""
        from fastapi.testclient import TestClient
        from api.app import create_app
        self._mount_xinlai(monkeypatch)
        monkeypatch.setenv("ADMIN_AUTH_ENABLED", "false")
        app = create_app(static_dir=tmp_path / "static")
        client = TestClient(app)
        generated = client.post("/api/v1/financial-analysis/generate?stock_code=300260&stock_name=fixture")
        assert generated.status_code == 200, generated.text
        report = generated.json()
        assert report["status"] == "success"
        analysis = report["analysis"]
        assert analysis["completeness"] == "complete"
        assert analysis["analysis_version"] == 5
        quarterly = analysis["quarterly"]
        assert quarterly["period"] == "2026-09-30"
        assert quarterly["label"] == "2026年三季报"
        assert quarterly["disclosed_at"] == "2026-10-28"
        rows = {row["item"]: row for row in quarterly["rows"]}
        ocf = rows["经营活动现金流净额（累计）"]
        assert ocf["current"] == "-15,578,636.77 元"
        assert ocf["comparison"] == "164,581,235.03 元"
        assert ocf["change"] == "-109.47%"
        assert rows["总资产（期末 vs 上年末）"]["comparison"] == "5,663,383,720.51 元"
        assert rows["总负债（期末 vs 上年末）"]["comparison"] == "3,559,803,120.51 元"
        assert rows["资产负债率（期末 vs 上年末，同口径）"]["change"] == "+2.36 个百分点"
        fields = {(item["slot"], item["field"]): item for item in quarterly["field_evidence"]}
        assert fields["locked", "operating_cost"]["value"] == XINLAI_LOCKED["operating_cost"]
        assert fields["locked", "operating_cost"]["channel"] == "http"
        detail = client.get(f"/api/v1/financial-analysis/reports/{report['report_id']}").json()["data"]
        download = client.get(f"/api/v1/financial-analysis/reports/{report['report_id']}/markdown?download=1")
        assert report["markdown"] == detail["markdown"] == download.text
        assert "最新可核实季报对比" in report["markdown"]
        assert "-15,578,636.77 元" in report["markdown"]
        repeated = client.post("/api/v1/financial-analysis/generate?stock_code=300260")
        assert repeated.json()["status"] == "already_exists"
        self._mount_xinlai(monkeypatch, locked_overrides={"op_cash_flow": -1.00})
        refreshed = client.post("/api/v1/financial-analysis/generate?stock_code=300260&force_refresh=true").json()
        assert refreshed["status"] == "success"
        assert refreshed["report_id"] != report["report_id"]
        refreshed_download = client.get(f"/api/v1/financial-analysis/reports/{refreshed['report_id']}/markdown?download=1")
        assert "-1.00 元" in refreshed["markdown"] == refreshed_download.text
        assert client.get(f"/api/v1/financial-analysis/reports/{report['report_id']}/markdown?download=1").text == download.text

    def test_long_generation_remains_reserved_until_request_finishes(self, specialist_env, monkeypatch, tmp_path):
        import time
        from concurrent.futures import ThreadPoolExecutor
        from threading import Event

        from fastapi.testclient import TestClient
        from api.app import create_app
        from src.services import financial_analysis_service as service

        calls = self._mount_xinlai(monkeypatch)
        entered, release = Event(), Event()
        original = service._fetch_annual_series
        original_time = time.time

        def pause_first(code):
            if not entered.is_set():
                entered.set()
                assert release.wait(5), "test must release the first request"
            return original(code)

        monkeypatch.setattr(service, "_fetch_annual_series", pause_first)
        client = TestClient(create_app(static_dir=tmp_path / "static"))
        url = f"/api/v1/financial-analysis/generate?stock_code={CODE}"
        with ThreadPoolExecutor(max_workers=1) as pool:
            pending = pool.submit(client.post, url + "&force_refresh=true")
            try:
                assert entered.wait(5)
                monkeypatch.setattr(time, "time", lambda: original_time() + 30)
                assert client.post(url).status_code == 409
                assert client.post(url + "&force_refresh=true").status_code == 409
                assert calls == []
            finally:
                release.set()
            generated = pending.result(timeout=5).json()
        assert generated["status"] == "success"
        assert client.post(url).json()["report_id"] == generated["report_id"]

    @pytest.mark.parametrize(("listed_at", "mcp_disclosed", "expected_years"), [
        ("20251110", False, 1), (None, False, 1), ("20251110", True, 1),
        ("20260601", False, 0),
    ])
    def test_short_history_requires_listing_evidence(
        self, specialist_env, monkeypatch, listed_at, mcp_disclosed, expected_years,
    ):
        from src.services.financial_analysis_service import generate_report
        from tests.test_financial_analysis_annual_ifind import _annual_payload

        def supply(url, headers, body, *, label):
            request = json.loads(body)
            period, report_type = request["indipara"][0]["indiparams"]
            annual = report_type == "1"
            raw = _annual_payload(period, CORE) if annual else _quarterly_payload(period, _xinlai_values_by_period()[period])
            result = json.loads(raw)
            table = result["tables"][0]["table"]
            if any(item["indicator"] == A._FIRST_LISTED_AT_INDICATOR for item in request["indipara"]):
                table[A._FIRST_LISTED_AT_INDICATOR] = [listed_at]
            if (
                (annual and (period != PRIOR_YE_PERIOD or expected_years == 0))
                or period == PRIOR_YTD_PERIOD
                or (period == PRIOR_YE_PERIOD and expected_years == 0)
            ):
                table[A._FINANCE_DISCLOSED_AT_INDICATOR] = [None]
            return 200, json.dumps(result).encode()

        monkeypatch.setattr(A, "_http_api_curl_post", supply)
        if expected_years == 0:
            monkeypatch.setattr(
                "src.services.financial_analysis_service._choice_annual_series",
                lambda code, limit: {"years": [], "annual_source": "choice", "annual_routing": "choice"},
            )
        if mcp_disclosed:
            specialist_env.enable_ifind_mcp = True
            specialist_env.ifind_mcp_endpoint = "https://fixture.invalid/mcp"
            specialist_env.ifind_mcp_token = "test-only"
            _mount_mcp_query(monkeypatch, {
                PRIOR_YTD_PERIOD: _mcp_ifind_data(PRIOR_YTD_PERIOD, {}, disclosed="2025-11-05"),
            })
        first = generate_report(CODE, "fixture")
        assert len(first["analysis"]["years"]) == expected_years
        complete = bool(listed_at) and not mcp_disclosed
        assert first["status"] == ("success" if complete else "partial")
        second = generate_report(CODE, "fixture")
        assert (second["report_id"] == first["report_id"]) == complete
        if complete:
            assert "首次上市日：" in first["markdown"]
            assert "常规披露窗口结束时尚未上市" in first["markdown"]
        if mcp_disclosed:
            assert "no_core_amount" in first["markdown"]

    @pytest.mark.parametrize(("annual_profit", "snapshot_pe"), [(-60.0, None), (-60.0, 12.0), (None, None)])
    def test_pe_loss_can_use_existing_comparable_ttm(self, specialist_env, monkeypatch, annual_profit, snapshot_pe):
        from src.services.financial_analysis_service import generate_report
        from src.deep_research_dims import context
        from tests.test_financial_analysis_annual_ifind import _fund_snapshot, _mount_ifind_specialist

        monkeypatch.setattr(context, "_safe_fundamental", lambda code, ctx: _fund_snapshot(pe=snapshot_pe, pb=1.7))
        calls = _mount_ifind_specialist(monkeypatch, quarterly_by_period={
            LOCK_PERIOD: {**XINLAI_LOCKED, "net_profit": -20.0},
            PRIOR_YTD_PERIOD: {**XINLAI_PRIOR_YTD, "net_profit": 50.0},
            PRIOR_YE_PERIOD: {**XINLAI_PRIOR_YE, "net_profit": annual_profit},
        })
        report = generate_report(CODE, "fixture")
        assert len(calls) == 7, "复用已有的三期，不新增估值出站"
        assert "PB 1.70" in report["analysis"]["valuation"]["summary"]
        if annual_profit is not None:
            assert "滚动十二个月归母净利润为 -130.00 元，市盈率不适用" in report["markdown"]
            assert report["analysis"]["valuation"]["pe_disp"] is None
        else:
            assert "PE（TTM）缺失或不可用于规则" in report["markdown"]

    def test_quarterly_gap_when_standard_api_not_participating(self, specialist_env, monkeypatch):
        """标准 API 与 MCP 均不可用：零专项出站，季报缺口披露，年报照常
        Choice 整组，部分报告不复用。"""
        from tests.test_financial_analysis_annual_ifind import _choice_annual_native
        native, _adapter = _choice_annual_native()
        monkeypatch.setattr("data_provider.choice_adapter.ChoiceAdapter._native_request",
                            staticmethod(native))
        calls: list[str] = []

        def counting(url, headers, body, *, label):
            calls.append(json.loads(body)["indipara"][0]["indiparams"][0])
            raise AssertionError("标准 API 关闭时不得出站")
        monkeypatch.setattr(A, "_http_api_curl_post", counting)
        questions: list[str] = []

        def fake_query(self, tool, question, *, deadline=None):
            questions.append(question)
            return m.IfindData(answer="（无数据）", indicators_params={})
        monkeypatch.setattr(m.IfindFetcher, "query", fake_query)
        from src.services.financial_analysis_service import generate_report
        specialist_env.enable_ifind_http_api = False
        specialist_env.ifind_http_refresh_token = None
        out = generate_report("300260", "fixture")
        assert calls == [] and questions == []
        assert out["status"] == "partial"
        analysis = out["analysis"]
        assert analysis["completeness"] == "partial"
        assert "最新季报未取得（标准 API 未参与）" in analysis["gaps"]
        assert analysis["annual_source"] == "choice"
        assert analysis["quarterly"] is None
        repeated = generate_report("300260", "fixture")
        assert repeated["status"] == "partial"
        assert repeated["report_id"] != out["report_id"]

    def test_mcp_only_quarterly_when_http_off(self, specialist_env, monkeypatch):
        """标准 API 关闭但 MCP 启用（真实 query 载荷）：MCP 单独承载季报锁定
        与比较期，报告完整并按真实渠道渲染。"""
        from tests.test_financial_analysis_annual_ifind import _choice_annual_native
        native, _adapter = _choice_annual_native()
        monkeypatch.setattr("data_provider.choice_adapter.ChoiceAdapter._native_request",
                            staticmethod(native))
        specialist_env.enable_ifind_http_api = False
        specialist_env.ifind_http_refresh_token = None
        specialist_env.enable_ifind_mcp = True
        specialist_env.ifind_mcp_endpoint = "https://fixture.invalid/mcp"
        specialist_env.ifind_mcp_token = "test-only"
        _mount_mcp_query(monkeypatch, {
            LOCK_PERIOD: _mcp_ifind_data(LOCK_PERIOD, XINLAI_LOCKED, disclosed="2026-10-28"),
            PRIOR_YTD_PERIOD: _mcp_ifind_data(PRIOR_YTD_PERIOD, XINLAI_PRIOR_YTD,
                                              disclosed="2025-10-28"),
            PRIOR_YE_PERIOD: _mcp_ifind_data(PRIOR_YE_PERIOD, XINLAI_PRIOR_YE,
                                             disclosed="2026-04-28"),
        })
        from src.services.financial_analysis_service import generate_report
        out = generate_report("300260", "fixture")
        assert out["status"] == "success"
        analysis = out["analysis"]
        assert analysis["completeness"] == "complete"
        quarterly = analysis["quarterly"]
        assert quarterly["period"] == "2026-09-30"
        assert quarterly["read_channel"] == "mcp"
        assert quarterly["mcp_filled"] == [], "MCP-only 不重复出站补缺"
        rows = {row["item"]: row for row in quarterly["rows"]}
        assert rows["营业收入（累计）"]["current"] == "2,518,289,775.59 元"
        # 期次证据：各期次真实渠道与披露日（MCP-only 全部为 MCP 徽标）。
        channels = {s["role"]: s["channel"] for s in quarterly["slots"]}
        assert channels == {"locked": "mcp", "prior_ytd": "mcp", "prior_year_end": "mcp"}
        assert "上年同期 2025-09-30（MCP，披露 2025-10-28）" in out["markdown"]
        assert "本期 2026-09-30（MCP，披露 2026-10-28）" in out["markdown"]
        assert "C=3" not in out["markdown"].split("最新可核实季报对比")[1].split("## 七")[0]

    def test_displays_newest_verified_quarter_and_upgrades_on_refresh(self, specialist_env, monkeypatch, tmp_path):
        from fastapi.testclient import TestClient
        from api.app import create_app
        from tests.test_financial_analysis_annual_ifind import _annual_payload

        q3_available = False

        def handler(url, headers, body, *, label):
            payload = json.loads(body)
            period, report_type = payload["indipara"][0]["indiparams"]
            if report_type == "1":
                return 200, _annual_payload(period, dict(CORE))
            if period == LOCK_PERIOD and not q3_available:
                response = _quarterly_payload(period, dict(XINLAI_LOCKED))
                data = json.loads(response)
                data["tables"][0]["table"][A._FINANCE_DISCLOSED_AT_INDICATOR] = [None]
                return 200, json.dumps(data).encode("utf-8")
            if period == "20260630":
                return 200, _quarterly_payload(period, dict(XINLAI_H1))
            if period == "20250630":
                return 200, _quarterly_payload(period, dict(XINLAI_H1))
            values = _xinlai_values_by_period().get(period) or {}
            return 200, _quarterly_payload(period, values)
        monkeypatch.setattr(A, "_http_api_curl_post", handler)
        client = TestClient(create_app(static_dir=tmp_path / "static"))
        url = "/api/v1/financial-analysis/generate?stock_code=300260&stock_name=fixture"
        out = client.post(url).json()
        assert out["status"] == "success"
        analysis = out["analysis"]
        assert analysis["completeness"] == "complete"
        quarterly = analysis["quarterly"]
        assert quarterly["period"] == "2026-06-30"
        assert quarterly["label"] == "2026年半年报"
        assert quarterly["unconfirmed_note"] is None
        assert not any("2026-09-30" in gap for gap in analysis["gaps"])
        assert "最新可核实季报对比（2026 年半年报，累计）" in out["markdown"]
        assert "部分" not in out["markdown"] and "最新期无法确认" not in out["markdown"]
        assert quarterly["disclosed_at"] == "2026-08-29", "较早季报按实际披露日呈现"
        assert "上年同期 2025-06-30（标准 API，披露 2025-08-29）" in out["markdown"], \
            "比较期显式日期与渠道徽标"
        assert client.post(url).json()["report_id"] == out["report_id"]
        q3_available = True
        refreshed = client.post(url + "&force_refresh=true").json()
        assert refreshed["analysis"]["quarterly"]["period"] == "2026-09-30"
        assert refreshed["report_id"] != out["report_id"]

    def test_bank_missing_gross_margin_stays_complete_and_reused(self, specialist_env, monkeypatch):
        """招商银行样本：营业成本缺值 → 毛利率行独立破折号 + 缺项说明，
        不阻断完整报告与同日复用。"""
        self._mount_xinlai(monkeypatch, locked_overrides={"operating_cost": None})
        from src.services.financial_analysis_service import generate_report
        out = generate_report("300260", "fixture")
        assert out["status"] == "success"
        analysis = out["analysis"]
        assert analysis["completeness"] == "complete"
        quarterly = analysis["quarterly"]
        gm_row = next(row for row in quarterly["rows"] if row["item"].startswith("毛利率"))
        assert gm_row["current"] is None
        assert gm_row["change"] is None
        assert any("毛利率" in note for note in quarterly["notes"])
        assert "—" in out["markdown"], "自然缺项以单独破折号呈现"
        repeated = generate_report("300260", "fixture")
        assert repeated["status"] == "already_exists"

    def test_profit_turns_loss_is_labeled(self, specialist_env, monkeypatch):
        """新希望样本（审查实测：759989438.98 → -2568006634.25）：累计归母净利
        由盈转亏 → 方向明确呈现。"""
        from tests.test_financial_analysis_annual_ifind import _annual_payload

        def handler(url, headers, body, *, label):
            payload = json.loads(body)
            period = payload["indipara"][0]["indiparams"][0]
            if period.endswith("1231"):
                return 200, _annual_payload(period, dict(CORE))
            values = _xinlai_values_by_period().get(period)
            if period == LOCK_PERIOD:
                values = {**XINLAI_LOCKED, "net_profit": -2_568_006_634.25}
            elif period == PRIOR_YTD_PERIOD:
                values = {**XINLAI_PRIOR_YTD, "net_profit": 759_989_438.98}
            return 200, _quarterly_payload(period, values)
        monkeypatch.setattr(A, "_http_api_curl_post", handler)
        from src.services.financial_analysis_service import generate_report
        out = generate_report("300260", "fixture")
        rows = {row["item"]: row for row in out["analysis"]["quarterly"]["rows"]}
        assert rows["归母净利润（累计）"]["change"] == "由盈转亏"
        assert "由盈转亏" in out["markdown"]

    def test_loss_to_profit_is_labeled(self, specialist_env, monkeypatch):
        """由亏转盈同样明确呈现（保留两期金额）。"""
        from tests.test_financial_analysis_annual_ifind import _annual_payload

        def handler(url, headers, body, *, label):
            payload = json.loads(body)
            period = payload["indipara"][0]["indiparams"][0]
            if period.endswith("1231"):
                return 200, _annual_payload(period, dict(CORE))
            if period == LOCK_PERIOD:
                values = {**XINLAI_LOCKED, "net_profit": 98_760_000.0}
            elif period == PRIOR_YTD_PERIOD:
                values = {**XINLAI_PRIOR_YTD, "net_profit": -41_200_000.0}
            else:
                values = dict(XINLAI_PRIOR_YE)
            return 200, _quarterly_payload(period, values)
        monkeypatch.setattr(A, "_http_api_curl_post", handler)
        from src.services.financial_analysis_service import generate_report
        out = generate_report("300260", "fixture")
        rows = {row["item"]: row for row in out["analysis"]["quarterly"]["rows"]}
        assert rows["归母净利润（累计）"]["change"] == "由亏转盈"

    def test_single_period_qualified_value_when_prior_missing(self, specialist_env, monkeypatch):
        """上年同期未取得：保留本期合格数与原因（部分报告），变化列破折号。"""
        self._mount_xinlai(monkeypatch, prior_ytd_blank=True)
        from src.services.financial_analysis_service import generate_report
        out = generate_report("300260", "fixture")
        assert out["status"] == "partial"
        analysis = out["analysis"]
        rows = {row["item"]: row for row in analysis["quarterly"]["rows"]}
        assert rows["营业收入（累计）"]["current"] is not None, "单期合格数保留"
        assert rows["营业收入（累计）"]["comparison"] is None
        assert rows["营业收入（累计）"]["change"] is None
        assert "上年同期（2025-09-30）未取得（invalid_response）" in analysis["gaps"]
        assert "保留本期合格数值" in out["markdown"]

    def test_quarterly_core_gap_partial_and_not_reused(self, specialist_env, monkeypatch):
        """本期季报核心金额缺口（现金流缺失且 MCP 关闭）：partial 不复用。"""
        self._mount_xinlai(monkeypatch, locked_overrides={"op_cash_flow": None})
        from src.services.financial_analysis_service import generate_report
        out = generate_report("300260", "fixture")
        assert out["status"] == "partial"
        analysis = out["analysis"]
        assert "季报核心金额存在缺口" in "".join(analysis["gaps"])
        repeated = generate_report("300260", "fixture")
        assert repeated["report_id"] != out["report_id"]

    def test_quarterly_q3_gap_not_filled_by_q2(self, specialist_env, monkeypatch):
        """Q3 缺值不得以 Q2 字段填补：各期独立解析，无跨期拼装。"""
        self._mount_xinlai(monkeypatch, locked_overrides={"op_cash_flow": None})
        from src.services.financial_analysis_service import generate_report
        out = generate_report("300260", "fixture")
        quarterly = out["analysis"]["quarterly"]
        assert quarterly["period"] == "2026-09-30"
        rows = {row["item"]: row for row in quarterly["rows"]}
        assert rows["经营活动现金流净额（累计）"]["current"] is None, \
            "Q3 缺值保持缺口（MCP 关闭，无同口径补缺来源）"
        assert rows["经营活动现金流净额（累计）"]["comparison"] == "164,581,235.03 元", \
            "上年同期保留自身期次数值，不跨期搬运"

    def test_mcp_gap_fill_integrates_with_report(self, specialist_env, monkeypatch):
        """MCP 同口径补缺进真实报告（真实 query 载荷）：渠道证据与同源核对
        进正文，报告完整。"""
        self._mount_xinlai(monkeypatch, locked_overrides={"net_profit": None})
        mcp_payloads = {
            LOCK_PERIOD: _mcp_ifind_data(
                LOCK_PERIOD,
                {"net_profit": 153_664_035.33, "revenue": XINLAI_LOCKED["revenue"]},
                disclosed="2026-10-28"),
        }
        _mount_mcp_query(monkeypatch, mcp_payloads)
        specialist_env.enable_ifind_mcp = True
        specialist_env.ifind_mcp_endpoint = "https://fixture.invalid/mcp"
        specialist_env.ifind_mcp_token = "test-only"
        from src.services.financial_analysis_service import generate_report
        out = generate_report("300260", "fixture")
        assert out["status"] == "success"
        quarterly = out["analysis"]["quarterly"]
        assert "locked:net_profit" in quarterly["mcp_filled"]
        assert "locked:revenue" in quarterly["cross_checked"]
        assert "MCP 补缺" in out["markdown"]
        assert "同源核对" in out["markdown"]
        # 逐字段证据：MCP 渠道字段保留期间/单位/口径/披露日。
        filled = {f["field"]: f for f in quarterly["field_evidence"] if f["channel"] == "mcp"}
        assert filled["net_profit"]["channel"] == "mcp"
        assert filled["net_profit"]["disclosed_at"] == "2026-10-28"
        assert filled["net_profit"]["statement_scope"] == "consolidated"
        assert filled["net_profit"]["adjustment"] == "restated"

    def test_quarterly_transport_failure_propagates_as_gap(self, specialist_env, monkeypatch):
        """季报传输硬失败：年报保留、季报缺口、报告可保存（不吞异常伪装）。"""
        from tests.test_financial_analysis_annual_ifind import _annual_payload

        def handler(url, headers, body, *, label):
            payload = json.loads(body)
            period = payload["indipara"][0]["indiparams"][0]
            if period.endswith("1231"):
                return 200, _annual_payload(period, dict(CORE))
            raise A.DataFetchError("ifind http finance http status 503")
        monkeypatch.setattr(A, "_http_api_curl_post", handler)
        from src.services.financial_analysis_service import generate_report
        out = generate_report("300260", "fixture")
        assert out["status"] == "partial"
        analysis = out["analysis"]
        assert analysis["annual_source"] == "ifind"
        assert analysis["quarterly"] is None
        assert "最新季报未取得" in "".join(analysis["gaps"])

    def test_research_stopped_propagates_through_quarterly_fetch(self, specialist_env, monkeypatch):
        """用户取消经季报取数穿透传播（不被缺口处理吞掉）。"""
        from src.core.research_run import ResearchStopped
        from tests.test_financial_analysis_annual_ifind import _annual_payload

        def handler(url, headers, body, *, label):
            payload = json.loads(body)
            period = payload["indipara"][0]["indiparams"][0]
            if period.endswith("1231"):
                return 200, _annual_payload(period, dict(CORE))
            raise ResearchStopped("user cancel")
        monkeypatch.setattr(A, "_http_api_curl_post", handler)
        from src.services.financial_analysis_service import generate_report
        with pytest.raises(ResearchStopped):
            generate_report("300260", "fixture")

    def test_v3_report_readable_but_not_reused(self, specialist_env, monkeypatch, tmp_path):
        """升级前 v3 报告原样可读；新版本不误用旧报告同日复用。"""
        from fastapi.testclient import TestClient
        from api.app import create_app
        from src.storage import get_db
        legacy_dir = tmp_path / "legacy"
        legacy_dir.mkdir()
        legacy_path = legacy_dir / "fa_20251201090000.md"
        legacy_md = "# 旧版 v3 报告原文\n\n年报来源：iFinD 标准 API\n"
        legacy_path.write_text(legacy_md, encoding="utf-8")
        legacy_analysis = {
            "dims": {"profitability": {"score": 70.0, "label": "ROE 良好"},
                     "growth": {"score": 55.0, "label": "剪刀差 -5.0%"},
                     "safety": {"score": 70.0, "label": "适中"},
                     "valuation": {"score": None, "label": "PE(TTM) 19.09 ｜ PB 6.19"}},
            "health_score": None, "gaps": [], "years": [],
            "analysis_version": 3, "data_contract": "choice-v1",
            "completeness": "complete", "annual_source": "ifind", "annual_routing": "ifind",
            "valuation": {"pe_ttm": 19.09, "pb": 6.19, "summary": "PE(TTM) 19.1x",
                          "score": None, "observed_at": "2026-11-27",
                          "pb_observed_at": "2026-11-27", "note": None},
        }
        assert get_db().save_financial_analysis_report({
            "id": "fa_20251201090000", "stock_code": "300260", "stock_name": "新莱应材",
            "md_path": str(legacy_path), "health_score": None,
            "analysis_json": json.dumps(legacy_analysis, ensure_ascii=False),
        })
        self._mount_xinlai(monkeypatch)
        monkeypatch.setenv("ADMIN_AUTH_ENABLED", "false")
        app = create_app(static_dir=tmp_path / "static2")
        client = TestClient(app)
        generated = client.post("/api/v1/financial-analysis/generate?stock_code=300260")
        assert generated.status_code == 200
        assert generated.json()["status"] == "success", "v3 不复用，按当前版本重新生成"
        assert generated.json()["report_id"] != "fa_20251201090000"
        detail = client.get("/api/v1/financial-analysis/reports/fa_20251201090000")
        assert detail.status_code == 200
        assert detail.json()["data"]["analysis_json"]["analysis_version"] == 3
        assert client.get(
            "/api/v1/financial-analysis/reports/fa_20251201090000/markdown?download=1").text == legacy_md


# ---------------------------------------------------------------------------
# 二审验收：来源归因、矛盾元数据、披露行实际期匹配、成本证据、Web 表格渲染
# ---------------------------------------------------------------------------

class TestProvenanceAndEvidence:
    def test_rejected_comparison_slot_does_not_publish_fill(self, quarterly_env, monkeypatch):
        from src.config import get_config

        get_config().enable_ifind_mcp = True
        _mount_mcp_query(monkeypatch, {
            PRIOR_YTD_PERIOD: _mcp_ifind_data(PRIOR_YTD_PERIOD, {"operating_cost": 70.0}, disclosed="2025-10-28"),
        })
        _, handler = _quarterly_curl({**_xinlai_values_by_period(), PRIOR_YTD_PERIOD: {}})
        monkeypatch.setattr(A, "_http_api_curl_post", handler)
        result = A.ifind_http_quarterly_current(
            CODE, deadline=_real_deadline(10),
            mcp_endpoint="https://fixture.invalid/mcp", mcp_token="test-only",
        )
        assert result["prior_ytd"] is None and not result["mcp_filled"]
        assert result["missing"] == [{"period": "2025-09-30", "reason": "no_core_amount"}]

    def test_mcp_rejects_single_quarter_metadata_on_cumulative_row(self, monkeypatch):
        data = _mcp_ifind_data(LOCK_PERIOD, {"revenue": 123.0}, row_date=f"{LOCK_PERIOD} YTD",
                               disclosed="2026-10-28")
        data.indicators_params[_MCP_FIELD_LABELS["revenue"]]["报告期"] = f"{LOCK_PERIOD} single_quarter"
        monkeypatch.setattr(m.IfindFetcher, "query", lambda *args, **kwargs: data)
        fetcher = m.IfindFetcher("https://fixture.invalid/mcp", "test-only", 8.0)
        with pytest.raises(m.SourceReadError, match="invalid_response"):
            fetcher.quarterly_snapshot(IDENTITY, LOCK_PERIOD, deadline=_real_deadline(10))
    def test_operating_cost_evidence_uses_actual_reading(self, quarterly_env, monkeypatch):
        """营业成本读数实际用于毛利率 → 字段证据取实际值与供应商列名；
        无读数字段不冒认来源/渠道（#110 二审）。"""
        _calls, handler = _quarterly_curl(_xinlai_values_by_period())
        monkeypatch.setattr(A, "_http_api_curl_post", handler)
        out = A.ifind_http_quarterly_current(CODE, deadline=_real_deadline(10))
        meta = out["locked"]["field_meta"]["operating_cost"]
        assert meta["value"] == XINLAI_LOCKED["operating_cost"], "实际读数值作为证据"
        assert meta["indicator"] == "ths_operating_cost_stock", "HTTP 侧供应商指标即请求指标名"
        assert meta["channel"] == "http" and meta["source"] == "ifind"

    def test_absent_field_carries_no_source(self, quarterly_env, monkeypatch):
        """无读数字段：来源/渠道为空（不冒认），披露日回退 slot 级证据。"""
        values_by_period = _xinlai_values_by_period()
        values_by_period[LOCK_PERIOD] = {
            **XINLAI_LOCKED, "operating_cost": None}
        _calls, handler = _quarterly_curl(values_by_period)
        monkeypatch.setattr(A, "_http_api_curl_post", handler)
        out = A.ifind_http_quarterly_current(CODE, deadline=_real_deadline(10))
        meta = out["locked"]["field_meta"]["operating_cost"]
        assert meta["source"] is None and meta["channel"] is None
        assert meta["value"] is None and meta["raw_indicator"] is None
        assert meta["disclosed_at"] == "2026-10-28", "slot 级披露证据保留"

    def test_contradictory_metadata_rejected_by_specialist_batch(self, quarterly_env, monkeypatch):
        """报表类型=合并报表(调整) + 调整口径=调整前：共享解析会按 scope 覆盖
        标成 restated；专项批次在既有解析点拒绝矛盾候选（真实 query 载荷），
        非矛盾字段照常出证；共享默认（不开专项开关）行为不变。"""
        f = m.IfindFetcher("https://fixture.invalid/mcp", "test-only", 8.0)

        def fake_query(self, tool, question, *, deadline=None):
            # 逐列元数据：仅归母净利列的调整口径与报表类型矛盾。
            data = _mcp_ifind_data(LOCK_PERIOD,
                                   {"net_profit": 153_664_035.33, "revenue": 2_518_289_775.59},
                                   disclosed="2026-10-28",
                                   scope="合并报表(调整)", adjustment="调整后")
            meta = dict(data.indicators_params)
            meta["归属于母公司所有者的净利润"] = {
                **meta["归属于母公司所有者的净利润"], "调整口径": "调整前"}
            return m.IfindData(answer=data.answer, indicators_params=meta)
        monkeypatch.setattr(m.IfindFetcher, "query", fake_query)
        readings = f.quarterly_snapshot("300260.SZ", LOCK_PERIOD, deadline=_real_deadline(10))
        assert readings.get("net_profit") is None, "矛盾元数据候选在解析点被拒"
        assert readings.get("revenue") is not None, "非矛盾字段照常出证"
        # 共享默认（不开专项开关）仍按既有 scope 覆盖语义：行为不变。
        data = fake_query(None, "get_stock_financials", "x", deadline=0)
        shared = m._parse_ifind_response(
            json.dumps({"code": 1, "data": data.model_dump()}, ensure_ascii=False),
            m._QUARTERLY_MCP_FIELD_KEYWORDS["net_profit"], "net_profit", LOCK_PERIOD,
            code="300260.SZ", a_share_contract=True)
        assert shared is not None and shared.adjustment == "restated", "共享默认行为不变"

        # 显式母公司/调整前行事实不能被指标元数据的合并调整默认值覆盖。
        data = _mcp_ifind_data(LOCK_PERIOD, {"net_profit": 153.0}, disclosed="2026-10-28")
        head, separator, row = data.answer.splitlines()
        conflicting = m.IfindData(
            answer="\n".join((head + "报表类型|调整口径|", separator + "---|---|",
                               row + "母公司报表|调整前|")),
            indicators_params=data.indicators_params,
        )
        monkeypatch.setattr(m.IfindFetcher, "query", lambda *a, **kw: conflicting)
        with pytest.raises(m.SourceReadError, match="invalid_response"):
            f.quarterly_snapshot(IDENTITY, LOCK_PERIOD, deadline=_real_deadline(10))


    @pytest.mark.parametrize(
        ("column", "cell", "qualified"),
        [("currency", "USD", False), ("币种", "美元", False),
         ("unit", "万元", False), ("单位", "万元", False),
         ("currency", "CNY", True), ("单位", "人民币元", True)],
    )
    def test_mcp_row_money_metadata_is_reconciled(self, monkeypatch, column, cell, qualified):
        data = _mcp_ifind_data(LOCK_PERIOD, {"revenue": 100.0}, disclosed="2026-10-28")
        head, separator, row = data.answer.splitlines()
        payload = m.IfindData(
            answer="\n".join((head + f"{column}|", separator + "---|", row + f"{cell}|")),
            indicators_params=data.indicators_params,
        )
        monkeypatch.setattr(m.IfindFetcher, "query", lambda *a, **kw: payload)
        fetcher = m.IfindFetcher("https://fixture.invalid/mcp", "test-only", 8.0)
        if qualified:
            reading = fetcher.quarterly_snapshot(IDENTITY, LOCK_PERIOD, deadline=_real_deadline(10))["revenue"]
            assert (reading.value, reading.currency, reading.unit) == (100.0, "CNY", "currency_base")
        else:
            with pytest.raises(m.SourceReadError, match="invalid_response"):
                fetcher.quarterly_snapshot(IDENTITY, LOCK_PERIOD, deadline=_real_deadline(10))

    def test_disclosure_row_strict_period_matching(self, quarterly_env, monkeypatch):
        """披露行按与金额行相同的行级实际期证据匹配（#110 二审）：Q2 日期行
        的披露不借给 Q3；占位不阻断；同目标期互异披露日期不采信；匹配行采纳。"""
        def payload(rows):
            labels = list(_MCP_FIELD_LABELS.values())
            cols = ["证券代码", "日期", "报告期", *(f"{l}（单位：元）" for l in labels),
                    "定期报告实际披露日期"]
            body = [cols, ["---"] * len(cols)]
            for date_v, report_period, values, cell in rows:
                row = [IDENTITY, date_v, report_period]
                row += ["" if values is None else f"{values.get(f, '')}" for f in _MCP_FIELD_LABELS]
                row.append(cell)
                body.append(row)
            answer = "\n".join("|" + "|".join(cells) + "|" for cells in body)
            meta = {l: {"单位": "元", "币种": "人民币", "报表类型": "合并报表(调整)",
                        "调整口径": "调整后", "报告期": LOCK_PERIOD} for l in labels}
            meta["定期报告实际披露日期"] = {"报告期": LOCK_PERIOD}
            return m.IfindData(answer=answer, indicators_params=meta)
        fetcher = m.IfindFetcher("https://fixture.invalid/mcp", "test-only", 8.0)
        # (a) Q2 日期行的披露不借给 Q3（金额行披露为占位）
        def fake_a(self, tool, question, *, deadline=None):
            return payload([(LOCK_PERIOD, LOCK_PERIOD, {"revenue": 100.0}, "—"),
                            ("20260630", "20260630", {"revenue": 90.0}, "2026-10-29")])
        monkeypatch.setattr(m.IfindFetcher, "query", fake_a)
        readings = fetcher.quarterly_snapshot("300260.SZ", LOCK_PERIOD, deadline=_real_deadline(10))
        assert readings["revenue"].disclosed_at is None, "Q2 披露不借给 Q3"
        # (b) 目标期披露行正常采纳
        def fake_b(self, tool, question, *, deadline=None):
            return payload([(LOCK_PERIOD, LOCK_PERIOD, {"revenue": 100.0}, "2026-10-28")])
        monkeypatch.setattr(m.IfindFetcher, "query", fake_b)
        readings = fetcher.quarterly_snapshot("300260.SZ", LOCK_PERIOD, deadline=_real_deadline(10))
        assert readings["revenue"].disclosed_at == "2026-10-28"
        # (c) 同目标期互异披露日期 → 一律不采信
        def fake_c(self, tool, question, *, deadline=None):
            return payload([(LOCK_PERIOD, LOCK_PERIOD, {"revenue": 100.0}, "2026-10-28"),
                            (LOCK_PERIOD, LOCK_PERIOD, {"revenue": 100.0}, "2026-10-29")])
        monkeypatch.setattr(m.IfindFetcher, "query", fake_c)
        readings = fetcher.quarterly_snapshot("300260.SZ", LOCK_PERIOD, deadline=_real_deadline(10))
        assert readings["revenue"].disclosed_at is None, "冲突披露日期不可任选"

        # (d) 两个实际期字段互相矛盾：披露行和金额行分别拒绝。
        def fake_conflicting(self, tool, question, *, deadline=None):
            return payload([
                (LOCK_PERIOD, LOCK_PERIOD, {"revenue": 100.0}, "—"),
                (LOCK_PERIOD, "20260630", {"op_cash_flow": 99.0}, "2026-10-29"),
            ])
        monkeypatch.setattr(m.IfindFetcher, "query", fake_conflicting)
        readings = fetcher.quarterly_snapshot(IDENTITY, LOCK_PERIOD, deadline=_real_deadline(10))
        assert readings["revenue"].disclosed_at is None
        assert "op_cash_flow" not in readings


    def _mount_mcp_only_full(self, monkeypatch):
        """HTTP 子窗口耗尽（全 MCP 承载）的真实载荷替身；返回问题列表。"""
        from src.config import get_config
        get_config().enable_ifind_mcp = True
        monkeypatch.setattr(A, "_finance_api_deadline", lambda d: A.monotonic() - 1.0)

        def http_fail(url, headers, body, *, label):
            raise A.DataFetchError("ifind http finance http status 504")
        monkeypatch.setattr(A, "_http_api_curl_post", http_fail)
        return _mount_mcp_query(monkeypatch, {
            LOCK_PERIOD: _mcp_ifind_data(LOCK_PERIOD, XINLAI_LOCKED, disclosed="2026-10-28"),
            PRIOR_YTD_PERIOD: _mcp_ifind_data(PRIOR_YTD_PERIOD, XINLAI_PRIOR_YTD,
                                              disclosed="2025-10-28"),
            PRIOR_YE_PERIOD: _mcp_ifind_data(PRIOR_YE_PERIOD, XINLAI_PRIOR_YE,
                                             disclosed="2026-04-28"),
        })

    def test_mcp_carried_report_renders_mcp_not_c3(self, specialist_env, monkeypatch, tmp_path):
        """HTTP 资格内但全部 slot 由 MCP 承载（真实 query 载荷）：API/Markdown
        如实标 MCP 渠道，C=3 仅与实际 HTTP 归因关联（#110 二审缺陷 1）。"""
        from fastapi.testclient import TestClient
        from api.app import create_app
        from tests.test_financial_analysis_annual_ifind import _choice_annual_native
        native, _adapter = _choice_annual_native()
        monkeypatch.setattr("data_provider.choice_adapter.ChoiceAdapter._native_request",
                            staticmethod(native))
        specialist_env.enable_ifind_http_api = False
        specialist_env.ifind_http_refresh_token = None
        specialist_env.enable_ifind_mcp = True
        specialist_env.ifind_mcp_endpoint = "https://fixture.invalid/mcp"
        specialist_env.ifind_mcp_token = "test-only"
        self._mount_mcp_only_full(monkeypatch)
        monkeypatch.setenv("ADMIN_AUTH_ENABLED", "false")
        app = create_app(static_dir=tmp_path / "static")
        client = TestClient(app)
        generated = client.post("/api/v1/financial-analysis/generate?stock_code=300260")
        assert generated.status_code == 200, generated.text
        report = generated.json()
        quarterly = report["analysis"]["quarterly"]
        assert quarterly is not None and quarterly["read_channel"] == "mcp"
        channels = {s["role"]: s["channel"] for s in quarterly["slots"]}
        assert set(channels.values()) == {"mcp"}
        markdown = report["markdown"]
        assert "本期 2026-09-30（MCP，披露 2026-10-28）" in markdown
        quarterly_section = markdown.split("## 六、")[1].split("## 七、")[0]
        assert "标准 API，C=3" not in quarterly_section, "C=3 不得挂在 MCP 承载的报告上"
        assert "季报 iFinD MCP" in markdown, "页脚按真实渠道标注"
        assert "上年同期 2025-09-30（MCP，披露 2025-10-28）" in markdown, "期次徽标与披露日"

    @pytest.mark.parametrize("disclosure_only", [False, True])
    def test_mixed_http_mcp_channel_rendered(self, specialist_env, monkeypatch, disclosure_only):
        """本期标准 API 提供金额或仅披露，比较期采用实际的标准 API 或 MCP。"""
        from tests.test_financial_analysis_annual_ifind import _annual_payload

        def handler(url, headers, body, *, label):
            payload = json.loads(body)
            period = payload["indipara"][0]["indiparams"][0]
            if payload["indipara"][0]["indiparams"][1] == "1":
                return 200, _annual_payload(period, dict(CORE))
            if period == PRIOR_YTD_PERIOD or (disclosure_only and period == PRIOR_YE_PERIOD):
                raise A.DataFetchError("ifind http finance http status 500")
            values = {} if disclosure_only and period == LOCK_PERIOD else _xinlai_values_by_period().get(period)
            return 200, _quarterly_payload(period, values)
        monkeypatch.setattr(A, "_http_api_curl_post", handler)
        mcp_payloads = {
            PRIOR_YTD_PERIOD: _mcp_ifind_data(PRIOR_YTD_PERIOD, XINLAI_PRIOR_YTD,
                                              disclosed="2025-10-28"),
        }
        if disclosure_only:
            mcp_payloads[PRIOR_YE_PERIOD] = _mcp_ifind_data(
                PRIOR_YE_PERIOD, XINLAI_PRIOR_YE, disclosed="2026-04-28")
        _mount_mcp_query(monkeypatch, mcp_payloads)
        specialist_env.enable_ifind_mcp = True
        specialist_env.ifind_mcp_endpoint = "https://fixture.invalid/mcp"
        specialist_env.ifind_mcp_token = "test-only"
        from src.services.financial_analysis_service import generate_report
        out = generate_report("300260", "fixture")
        assert out["status"] == ("partial" if disclosure_only else "success")
        quarterly = out["analysis"]["quarterly"]
        assert quarterly["read_channel"] == "http+mcp"
        channels = {s["role"]: s["channel"] for s in quarterly["slots"]}
        assert channels == {
            "locked": "http", "prior_ytd": "mcp",
            "prior_year_end": "mcp" if disclosure_only else "http",
        }
        assert quarterly["slots"][1]["fallback_reason"] == "failed"
        markdown = out["markdown"]
        assert "上年同期 2025-09-30（MCP，披露 2025-10-28）" in markdown
        assert "本期 2026-09-30（标准 API，披露 2026-10-28）" in markdown
        assert "上年同期采用 MCP，标准 API failed" in markdown
        if disclosure_only:
            assert "口径：本期金额未取得" in markdown
        assert "季报 iFinD 标准 API 与 MCP" in markdown

    def test_rendered_table_header_isolated_line(self, specialist_env, monkeypatch):
        """Web 渲染验收（#110 二审）：季报表头独占一行且前有空行——引用块
        与表格不得粘连（trim_blocks 下条件行后必须有显式空行）。"""
        from tests.test_financial_analysis_annual_ifind import _annual_payload

        def handler(url, headers, body, *, label):
            payload = json.loads(body)
            period = payload["indipara"][0]["indiparams"][0]
            if period.endswith("1231"):
                return 200, _annual_payload(period, dict(CORE))
            return 200, _quarterly_payload(period, _xinlai_values_by_period().get(period))
        monkeypatch.setattr(A, "_http_api_curl_post", handler)
        from src.services.financial_analysis_service import generate_report
        out = generate_report("300260", "fixture")
        lines = out["markdown"].split("\n")
        assert "| 指标 | 本期 | 对比期 | 变化 |" in lines, "表头独占一行"
        idx = lines.index("| 指标 | 本期 | 对比期 | 变化 |")
        assert lines[idx - 1] == "", "表头前必须有空行（与引用块隔离）"
        header = out["markdown"].split("## 六、")[1].split("| 指标")[0]
        assert "取数期次：" in header
