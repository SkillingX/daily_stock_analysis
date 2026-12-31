# -*- coding: utf-8 -*-
"""issue #109：个股财务专项四年年报 iFinD 标准 API 路由与简化评价回归。

真实入口、供应商替身（重放 JSON 响应）：
- adapter：显式期次 + C='1' 初次披露合并请求契约、口径标注按请求证据、
  部分年度保留、整组无核心金额回退边界、传输失败保留已取得年度；
- service：专项路由（HTTP 启用优先 / 未启用零专项出站走 Choice / 整组
  失败回退并记录）、估值呈现（负 PE 不适用、PB 照常、缺口说明、无评级）、
  统一完整性判定（非核心缺项与上市历史不足不阻断）、同日复用与来源资格
  隔离、强制刷新追加版本、升级前报告原样可读。
全部离线：不读 .env、不发真实供应商请求。
"""
from __future__ import annotations

import json
from datetime import date, datetime, timedelta, timezone

import pytest

from data_provider import ifind_http_daily_adapter as A
from data_provider.cross_source_validator import SourceReadError
from tests.ifind_daily_testutil import SPECIALIST_ANCHOR, http_enabled_config

CODE = "300260"
IDENTITY = "300260.SZ"

CORE = {
    "revenue": 2_518_289_775.59,
    "net_profit": 153_664_035.33,
    "op_cash_flow": -15_578_636.77,
    "assets": 6_402_883_929.66,
    "liabilities": 4_175_415_178.69,
    "gross_margin": 23.4,
    "roe": 4.2,
}


def _real_deadline(seconds: float) -> float:
    """真实边界 deadline（绝对 monotonic + 余量）。"""
    return A.monotonic() + seconds


def _annual_payload(
    period: str,
    values: dict | None = None,
    *,
    disclosed: str | None = None,
    code: str = IDENTITY,
) -> bytes:
    """年报期响应替身。不传披露日时使用次年 4 月 28 日。"""
    year = int(period[:4])
    table: dict = {}
    for field, indicator, _unit, _form, _cal in A._ANNUAL_FIELD_SPECS:
        value = 123.45 if values is None else values.get(field)
        table[indicator] = [value]
    table[A._FINANCE_DISCLOSED_AT_INDICATOR] = [disclosed or f"{year + 1}0428"]
    return json.dumps(
        {"errorcode": 0, "errmsg": "", "tables": [{"thscode": code, "table": table}]}
    ).encode("utf-8")


def _annual_curl(values_by_period: dict[str, dict | bytes] | None = None):
    """按请求期次分发响应的 curl 替身；返回 (calls, handler)。"""
    calls: list[dict] = []

    def handler(url, headers, body, *, label):
        payload = json.loads(body or b"{}")
        period = payload["indipara"][0]["indiparams"][0]
        calls.append({"url": url, "body": payload, "label": label})
        entry = (values_by_period or {}).get(period)
        if isinstance(entry, (bytes, bytearray)):
            return 200, entry
        return 200, _annual_payload(period, entry if entry is not None else dict(CORE))

    return calls, handler


@pytest.fixture()
def annual_env(financial_sample_date, monkeypatch):
    """标准 HTTP 启用（MCP 关闭）+ 认证替身。"""
    http_enabled_config(monkeypatch, enabled=True, mcp_enabled=False)
    monkeypatch.setattr(
        A, "_resolve_access_token",
        lambda refresh, *, force_refresh=False: (
            "tok_refreshed" if force_refresh else "tok_test_access"
        ),
    )


class TestAdapterAnnualSeries:
    def test_request_contract_c1_consolidated_first_disclosure(self, annual_env, monkeypatch):
        """显式期次 + C='1'（初次披露合并）；D+C 指标（含经营现金流）带该枚举。"""
        calls, handler = _annual_curl()
        monkeypatch.setattr(A, "_http_api_curl_post", handler)
        series = A.ifind_http_annual_series(CODE, 4, deadline=_real_deadline(10))
        today = A._date.today()
        expected = [f"{today.year - 1 - i}1231" for i in range(4)]
        assert [call["body"]["indipara"][0]["indiparams"][0] for call in calls] == expected
        for call in calls:
            assert call["body"]["codes"] == IDENTITY
            params = {p["indicator"]: p.get("indiparams") for p in call["body"]["indipara"]}
            for indicator in ("ths_revenue_stock", "ths_np_atoopc_stock", "ths_ncf_from_oa_stock",
                              "ths_total_assets_stock", "ths_total_liab_stock"):
                assert params[indicator][1] == "1", indicator
            for indicator in ("ths_roe_wgt_publish_stock", "ths_gross_selling_rate_stock",
                              A._FINANCE_DISCLOSED_AT_INDICATOR):
                assert len(params[indicator]) == 1, indicator
        assert [row["period"] for row in series["years"]] == [
            f"{p[:4]}-{p[4:6]}-{p[6:]}" for p in expected
        ]
        assert series["status"] == "ok"
        assert series["source"] == "ifind_http"

    def test_d_c_fields_claim_first_disclosure_scope_d_only_stays_unknown(self, annual_env, monkeypatch):
        """C=1 证据口径：D+C 指标 consolidated/unadjusted；d_only 不贴 C=1 标签。"""
        _calls, handler = _annual_curl()
        monkeypatch.setattr(A, "_http_api_curl_post", handler)
        series = A.ifind_http_annual_series(CODE, 1, deadline=_real_deadline(10))
        latest = series["years"][0]
        assert latest["disclosure_date"] == f"{A._date.today().year}-04-28"
        for field in ("revenue", "net_profit", "op_cash_flow", "assets_total", "total_debt"):
            meta = latest["field_meta"][field]
            assert meta["statement_scope"] == "consolidated"
            assert meta["adjustment"] == "unadjusted"
        for field in ("roe", "gross_margin"):
            meta = latest["field_meta"][field]
            assert meta["statement_scope"] is None, "d_only 口径未证明，不得贴 C=1 标签"
            assert meta["adjustment"] is None

    def test_core_amounts_units_and_derived_debt_ratio(self, annual_env, monkeypatch):
        """核心金额按元保留（含负值/零值），资产负债率同口径计算。"""
        values = {**CORE, "net_profit": -2_500_000.0, "op_cash_flow": 0.0}
        _calls, handler = _annual_curl({f"{A._date.today().year - 1}1231": values})
        monkeypatch.setattr(A, "_http_api_curl_post", handler)
        series = A.ifind_http_annual_series(CODE, 1, deadline=_real_deadline(10))
        latest = series["years"][0]
        assert latest["revenue"] == CORE["revenue"]
        assert latest["net_profit"] == -2_500_000.0
        assert latest["op_cash_flow"] == 0.0
        assert latest["assets_total"] == CORE["assets"]
        assert latest["total_debt"] == CORE["liabilities"]
        # Decimal 全精度（与 Choice AnnualReport.as_record 同一精度语义，模板层格式化）
        assert latest["debt_ratio"] == pytest.approx(
            CORE["liabilities"] / CORE["assets"] * 100, abs=0.01)
        assert latest["currency"] == "CNY"

    def test_blank_disclosure_with_amounts_is_unknown_not_definitely_unpublished(self, annual_env, monkeypatch):
        """披露空白但金额有值：未知缺口并继续更早年（不宣称确定未披露）。"""
        hidden = f"{A._date.today().year - 3}1231"
        _calls, handler = _annual_curl({hidden: {}})
        monkeypatch.setattr(A, "_http_api_curl_post", handler)

        def patched(url, headers, body, *, label):
            status, payload = handler(url, headers, body, label=label)
            request_period = json.loads(body)["indipara"][0]["indiparams"][0]
            if request_period == hidden:
                data = json.loads(payload)
                data["tables"][0]["table"][A._FINANCE_DISCLOSED_AT_INDICATOR] = [None]
                return status, json.dumps(data).encode("utf-8")
            return status, payload
        monkeypatch.setattr(A, "_http_api_curl_post", patched)
        series = A.ifind_http_annual_series(CODE, 4, deadline=_real_deadline(10))
        # 披露空白 = unknown（invalid_response）；候选窗扩展后更早年补满 4 份
        assert len(series["years"]) == 4
        assert series["missing"] == [
            {"period": f"{A._date.today().year - 3}-12-31", "reason": "invalid_response"}]
        assert series["status"] == "partial"

    def test_period_echo_contradiction_is_period_level_rejection(self, annual_env, monkeypatch):
        """真实 vendor 形态（根级 inputParams + function 键）回显核对：
        错 FDREPORT、错 FL、错披露组 FDREPORT 均期次级拒绝并继续更早候选。"""
        today = A._date.today()
        wrong_report = f"{today.year - 2}1231"
        wrong_fl = f"{today.year - 3}1231"
        # 披露组矛盾与 FDREPORT 同期（数值组正常、仅披露组回显错也须拒绝）
        wrong_disclosed = wrong_report

        def real_shape(url, headers, body, *, label):
            payload = json.loads(body)
            period = payload["indipara"][0]["indiparams"][0]
            year = int(period[:4])
            table = {}
            for _f, indicator, _u, form, _c in A._ANNUAL_FIELD_SPECS:
                table[indicator] = [123.45]
            table[A._FINANCE_DISCLOSED_AT_INDICATOR] = [f"{year + 1}0428"]
            # 真实形态：响应根 inputParams.params[]，每组 {"function", "id", "params"}；
            # FDREPORT 回显真实供应商报 YYYYMMDD。
            functions = []
            for _f, indicator, _u, form, _c in A._ANNUAL_FIELD_SPECS:
                report_echo = (f"{int(period[:4]) + 1}1231" if period == wrong_report
                               else period)
                params = [{"name": "FDREPORT", "value": report_echo}]
                if form == "dc":
                    params.append({"name": "FL", "value": "3" if period == wrong_fl else "1"})
                functions.append({"function": indicator, "id": f"fid-{len(functions)}",
                                  "params": params})
            disclosed_echo = (f"{int(period[:4]) - 1}1231" if period == wrong_disclosed
                              else period)
            functions.append({"function": A._FINANCE_DISCLOSED_AT_INDICATOR,
                              "id": "fid-dd",
                              "params": [{"name": "FDREPORT", "value": disclosed_echo}]})
            return 200, json.dumps({
                "errorcode": 0, "errmsg": "",
                "inputParams": {"params": functions},
                "tables": [{"thscode": IDENTITY, "table": table}],
            }).encode("utf-8")
        monkeypatch.setattr(A, "_http_api_curl_post", real_shape)
        series = A.ifind_http_annual_series(CODE, 4, deadline=_real_deadline(10))
        assert len(series["years"]) == 4
        reasons = {m["period"]: m["reason"] for m in series["missing"]}
        assert reasons[f"{today.year - 2}-12-31"] == "invalid_response", "错 FDREPORT/披露组拒绝"
        assert reasons[f"{today.year - 3}-12-31"] == "invalid_response", "错 FL 拒绝"
        assert series["status"] == "partial"

    def test_period_echo_contradictory_duplicate_not_last_wins(self, annual_env, monkeypatch):
        """同名参数矛盾重复（[错误, 正确]）：不得被尾部好值覆盖，整期拒绝。"""
        def dup_echo(url, headers, body, *, label):
            payload = json.loads(body)
            period = payload["indipara"][0]["indiparams"][0]
            year = int(period[:4])
            table = {}
            for _f, indicator, _u, _form, _c in A._ANNUAL_FIELD_SPECS:
                table[indicator] = [123.45]
            table[A._FINANCE_DISCLOSED_AT_INDICATOR] = [f"{year + 1}0428"]
            functions = [{"function": A._FINANCE_FIELD_SPECS[0][1], "id": "fid-0",
                          "params": [{"name": "FDREPORT", "value": int(f"{int(period[:4]) + 1}1231")},
                                     {"name": "FDREPORT", "value": period}]}]
            return 200, json.dumps({
                "errorcode": 0, "errmsg": "",
                "inputParams": {"params": functions},
                "tables": [{"thscode": IDENTITY, "table": table}],
            }).encode("utf-8")
        monkeypatch.setattr(A, "_http_api_curl_post", dup_echo)
        with pytest.raises(SourceReadError):
            A.ifind_http_annual_series(CODE, 4, deadline=_real_deadline(10))

    def test_period_echo_absent_passes_shared_shape(self, annual_env, monkeypatch):
        """无 inputParams 回显（共享快照形态）：不核对不拒绝，年报照常采纳。"""
        _calls, handler = _annual_curl()
        monkeypatch.setattr(A, "_http_api_curl_post", handler)
        series = A.ifind_http_annual_series(CODE, 1, deadline=_real_deadline(10))
        assert series["status"] == "ok"
        assert series["missing"] == []

    def test_whole_group_without_core_amount_raises_for_choice_fallback(self, annual_env, monkeypatch):
        """整组无任何含核心金额的年度读数 → 异常（调用方回退 Choice 整组）。"""
        non_core = {"gross_margin": 23.4, "roe": 4.2}
        _calls, handler = _annual_curl({p: dict(non_core) for p in (
            f"{A._date.today().year - 1 - i}1231" for i in range(6))})
        monkeypatch.setattr(A, "_http_api_curl_post", handler)
        with pytest.raises(SourceReadError):
            A.ifind_http_annual_series(CODE, 4, deadline=_real_deadline(10))

    def test_year_with_only_non_core_amounts_is_missing(self, annual_env, monkeypatch):
        """单年仅非核心值（ROE/毛利率）→ 该年不保留，记 missing，其余年份保留。"""
        hidden = f"{A._date.today().year - 2}1231"
        _calls, handler = _annual_curl({hidden: {"roe": 4.2, "gross_margin": 23.4}})
        monkeypatch.setattr(A, "_http_api_curl_post", handler)
        series = A.ifind_http_annual_series(CODE, 4, deadline=_real_deadline(10))
        assert len(series["years"]) == 4
        assert series["missing"] == [{"period": f"{A._date.today().year - 2}-12-31", "reason": "no_core_amount"}]

    def test_transport_failure_keeps_acquired_years(self, annual_env, monkeypatch):
        """中途传输失败：保留已取得年度并停止，status=partial（不伪装成功）。"""
        failed = f"{A._date.today().year - 2}1231"
        calls, handler = _annual_curl()

        def flaky(url, headers, body, *, label):
            request_period = json.loads(body)["indipara"][0]["indiparams"][0]
            if request_period == failed:
                raise A.DataFetchError("ifind http finance http status 500")
            return handler(url, headers, body, label=label)
        monkeypatch.setattr(A, "_http_api_curl_post", flaky)
        series = A.ifind_http_annual_series(CODE, 4, deadline=_real_deadline(10))
        assert len(series["years"]) == 1
        assert series["missing"] == [{"period": f"{A._date.today().year - 2}-12-31", "reason": "failed"}]
        assert series["status"] == "partial"

    def test_first_period_transport_failure_propagates(self, annual_env, monkeypatch):
        """首期即传输失败（无任何已取得事实）→ 失败传播，由调用方回退。"""

        def failing(url, headers, body, *, label):
            raise A.DataFetchError("ifind http finance http status 503")
        monkeypatch.setattr(A, "_http_api_curl_post", failing)
        with pytest.raises(A.DataFetchError):
            A.ifind_http_annual_series(CODE, 4, deadline=_real_deadline(10))

    def test_identity_and_credentials_guard_before_egress(self, annual_env, monkeypatch):
        """资格外证券零出站（permission_denied 不发请求）。"""
        calls, handler = _annual_curl()
        monkeypatch.setattr(A, "_http_api_curl_post", handler)
        with pytest.raises(SourceReadError) as excinfo:
            A.ifind_http_annual_series("BK0475", 4, deadline=_real_deadline(10))
        assert excinfo.value.reason_code == "permission_denied"
        assert calls == []


# ---------------------------------------------------------------------------
# service 层：专项路由、估值呈现、完整性判定、同日复用（真实编排 + 供应商替身）
# ---------------------------------------------------------------------------

def _fund_snapshot(pe: float | None = 19.09, pb: float | None = 6.19) -> dict:
    """估值快照（Choice 证据形态，与 generate_report 注入点一致）。"""
    from data_provider.cross_source_validator import AnchorReading, adopted_field_record
    meta: dict = {}
    for field, key, caliber, value in (
        ("pe_ratio", "pe_ttm", "TTM", pe), ("pb_ratio", "pb", "MRQ", pb),
    ):
        if value is None:
            continue
        meta[field] = adopted_field_record(
            field,
            AnchorReading("choice", value, caliber=caliber, unit="multiple",
                          observed_at="2026-11-27", statement_scope="consolidated",
                          adjustment="unadjusted"),
        )
    return {"pe_ttm": pe, "pb": pb, "field_meta": meta}


def _choice_annual_native(values: dict | None = None):
    """Choice 年报 css 批替身：ReportDate 逐年返回 11 指标 + 披露日。"""
    from data_provider.choice_adapter import ChoiceAdapter
    base = values or {"OPERATEREVENEW": 2.5e9, "OPERATEEXPNEW": 1.9e9,
                      "PARENTNETPROFITNEW": 1.5e8, "GROSSMARGIN": 6.0e8,
                      "ROEWA": 4.2, "GPMARGIN": 23.4,
                      "NETOPERATECASHFLOWNEW": 2.2e8, "SUMASSETNEW": 6.4e9,
                      "SUMLIABNEW": 4.1e9, "SUMPARENTEQUITYNEW": 2.3e9,
                      "BASICEPSNEW": 0.4}

    def native_request(method, args, options, deadline):
        if method == "css" and "OPERATEREVENEW" in args[1]:
            year = int(options.split("ReportDate=")[1][:4])
            fields = args[1].split(",")
            row = {**base, "ACTUALISSUINGDATE": f"{year + 1}/4/28"}
            return {"codes": [args[0]], "indicators": fields,
                    "dates": [options.split("ReportDate=")[1][:10]],
                    "data": {args[0]: [row.get(field) for field in fields]}}
        raise AssertionError(f"unexpected Choice css call: {args[1]}")

    return native_request, ChoiceAdapter


@pytest.fixture()
def specialist_env(financial_sample_date, monkeypatch, tmp_path):
    """Choice profile + 标准 HTTP 启用 + 隔离 DB/报告目录/缓存 + 估值快照注入。"""
    from src.deep_research_dims import dim_cache
    from src.storage import DatabaseManager

    config = http_enabled_config(monkeypatch, enabled=True, mcp_enabled=False)
    config.database_path = str(tmp_path / "financial.db")
    monkeypatch.setattr(
        A, "_resolve_access_token",
        lambda refresh, *, force_refresh=False: (
            "tok_refreshed" if force_refresh else "tok_test_access"
        ),
    )
    monkeypatch.setattr(dim_cache, "_CACHE_DIR", str(tmp_path / "cache"))
    monkeypatch.setenv("ADMIN_AUTH_ENABLED", "false")
    DatabaseManager.reset_instance()
    from src.services import financial_analysis_service as svc
    monkeypatch.setattr(svc, "_REPORT_DIR", tmp_path / "reports")
    monkeypatch.setattr(
        "src.deep_research_dims.context._safe_fundamental",
        lambda code, ctx: _fund_snapshot(),
    )
    yield config
    DatabaseManager.reset_instance()


def _mount_ifind_annual(monkeypatch, *, values_by_period: dict | None = None):
    """标准 API 年报替身：按请求期分发核心金额响应；返回出站调用记录。"""
    calls: list[str] = []

    def handler(url, headers, body, *, label):
        payload = json.loads(body)
        period = payload["indipara"][0]["indiparams"][0]
        calls.append(period)
        year = int(period[:4])
        table = {}
        values = (values_by_period or {}).get(period)
        for field, indicator, _unit, _form, _cal in A._ANNUAL_FIELD_SPECS:
            value = 123.45 if values is None else values.get(field)
            table[indicator] = [value]
        table[A._FINANCE_DISCLOSED_AT_INDICATOR] = [f"{year + 1}0428"]
        return 200, json.dumps(
            {"errorcode": 0, "errmsg": "", "tables": [{"thscode": IDENTITY, "table": table}]}
        ).encode("utf-8")

    monkeypatch.setattr(A, "_http_api_curl_post", handler)
    return calls


def _quarterly_disclosed_for(period: str) -> str:
    """期末后合理披露日（> 报告期、≤ 锚）：1231→次年0428，季报→期末后。"""
    year = int(period[:4])
    defaults = {
        "0331": f"{year}0428", "0630": f"{year}0829",
        "0930": f"{year}1028", "1231": f"{year + 1}0428",
    }
    return min(defaults[period[4:]], SPECIALIST_ANCHOR.strftime("%Y%m%d"))


def _mount_ifind_specialist(monkeypatch, *, annual_by_period: dict | None = None,
                            quarterly_by_period: dict | None = None):
    """按 C 枚举区分年报与季报，并固定适配器时钟到测试锚。"""
    calls: list[str] = []

    def handler(url, headers, body, *, label):
        payload = json.loads(body)
        period = payload["indipara"][0]["indiparams"][0]
        calls.append(period)
        is_annual = payload["indipara"][0]["indiparams"][1] == "1"
        specs = A._ANNUAL_FIELD_SPECS if is_annual else A._QUARTERLY_FIELD_SPECS
        values = (annual_by_period if is_annual else quarterly_by_period) or {}
        table = {}
        entry = values.get(period)
        for field, indicator, _unit, _form, _cal in specs:
            value = 123.45 if entry is None else entry.get(field)
            table[indicator] = [value]
        table[A._FINANCE_DISCLOSED_AT_INDICATOR] = [_quarterly_disclosed_for(period)]
        return 200, json.dumps(
            {"errorcode": 0, "errmsg": "", "tables": [{"thscode": IDENTITY, "table": table}]}
        ).encode("utf-8")

    monkeypatch.setattr(A, "_http_api_curl_post", handler)
    return calls


class TestSpecialistRouting:
    def test_http_enabled_routes_annual_to_standard_api(self, specialist_env, monkeypatch):
        """HTTP 启用且资格内：年报走标准 API，专项记录 ifind 来源；
        季报组同源锁定（issue #110 统一完整性）。"""
        from src.services.financial_analysis_service import generate_report
        calls = _mount_ifind_specialist(monkeypatch)
        out = generate_report("300260", "新莱应材")
        assert calls, "标准 API 年报应出站"
        assert out["status"] == "success"
        analysis = out["analysis"]
        assert analysis["annual_source"] == "ifind"
        assert analysis["completeness"] == "complete"
        assert analysis["analysis_version"] == 5
        assert len(analysis["years"]) == 4
        assert all(row["source"] == "ifind" for row in analysis["years"])
        assert analysis["quarterly"] is not None
        assert analysis["quarterly"]["period"] == "2026-09-30"

    def test_http_switch_off_zero_specialist_api_egress(self, specialist_env, monkeypatch):
        """开关关闭（且 MCP 未启用）：零标准 API 出站，年报走现有 Choice
        整组路径；季报缺口使报告为部分（issue #110 统一完整性）。"""
        from src.services.financial_analysis_service import generate_report
        specialist_env.enable_ifind_http_api = False
        specialist_env.ifind_http_refresh_token = None
        calls = _mount_ifind_annual(monkeypatch)
        native, _adapter = _choice_annual_native()
        monkeypatch.setattr("data_provider.choice_adapter.ChoiceAdapter._native_request",
                            staticmethod(native))
        out = generate_report("300260", "新莱应材")
        assert calls == [], "标准 API 关闭时专项必须零出站"
        assert out["status"] == "partial"
        assert out["analysis"]["annual_source"] == "choice"
        assert all(row["source"] == "choice" for row in out["analysis"]["years"])
        assert "最新季报未取得（标准 API 未参与）" in out["analysis"]["gaps"]

    def test_whole_group_failure_falls_back_to_choice_with_reason(self, specialist_env, monkeypatch):
        """iFinD 年报整组（C=1）不可用：Choice 整组回退，保留脱敏回退原因与
        来源标注（季报组 C=3 独立读取不受年报整组失败影响，issue #110）。"""
        from src.services.financial_analysis_service import generate_report
        quarterly_calls = _mount_ifind_specialist(monkeypatch)
        quarterly_handler = A._http_api_curl_post

        def failing_annual_group_only(url, headers, body, *, label):
            payload = json.loads(body)
            period = payload["indipara"][0]["indiparams"][0]
            # 年报组与季报组按报表类型枚举区分：季报比较期（上年末 C=3）不受
            # 年报整组失败影响。
            fl = payload["indipara"][0]["indiparams"][1] \
                if len(payload["indipara"][0]["indiparams"]) > 1 else None
            if period.endswith("1231") and fl != "3":
                raise A.DataFetchError("ifind http finance http status 503")
            return quarterly_handler(url, headers, body, label=label)
        monkeypatch.setattr(A, "_http_api_curl_post", failing_annual_group_only)
        native, _adapter = _choice_annual_native()
        monkeypatch.setattr("data_provider.choice_adapter.ChoiceAdapter._native_request",
                            staticmethod(native))
        out = generate_report("300260", "新莱应材")
        assert out["status"] == "success"
        analysis = out["analysis"]
        assert analysis["annual_source"] == "choice"
        assert analysis["quarterly"] is not None, "季报组独立于年报整组失败"
        reason = str(analysis["annual_fallback_reason"] or "")
        assert "DataFetchError" in reason, "回退原因保留实际失败语义"
        for secret in ("long-lived-refresh-token", "tok_test_access", "tok_refreshed"):
            assert secret not in reason, f"回退原因不得携带凭据 {secret}"
        assert all(row["source"] == "choice" for row in analysis["years"])
        assert any(p.endswith("0930") for p in quarterly_calls)

    def test_ifind_partial_years_saved_partial(self, specialist_env, monkeypatch):
        """iFinD 部分年度（一年未披露）：partial 可读，保留已取得年份与缺口。"""
        from src.services.financial_analysis_service import generate_report
        today = A._date.today()
        hidden = f"{today.year - 3}1231"

        def handler(url, headers, body, *, label):
            payload = json.loads(body)
            period = payload["indipara"][0]["indiparams"][0]
            year = int(period[:4])
            table = {}
            for _field, indicator, _unit, _form, _cal in A._ANNUAL_FIELD_SPECS:
                table[indicator] = [123.45]
            table[A._FINANCE_DISCLOSED_AT_INDICATOR] = [
                None if period == hidden else f"{year + 1}0428"]
            return 200, json.dumps(
                {"errorcode": 0, "errmsg": "", "tables": [{"thscode": IDENTITY, "table": table}]}
            ).encode("utf-8")
        monkeypatch.setattr(A, "_http_api_curl_post", handler)
        out = generate_report("300260", "新莱应材")
        assert out["status"] == "partial"
        analysis = out["analysis"]
        assert analysis["completeness"] == "partial"
        assert analysis["annual_source"] == "ifind"
        assert len(analysis["years"]) == 4
        assert "年度财报覆盖不完整" in analysis["gaps"]
        assert f"{today.year - 3} 年报未取得（invalid_response）" in analysis["gaps"]


class TestValuationPresentation:
    def test_negative_eligible_pe_not_applicable_pb_shown(self, specialist_env, monkeypatch):
        """合格负 TTM PE → 不适用说明；合格 PB 照常展示；无贵贱评级。"""
        from src.services.financial_analysis_service import generate_report
        monkeypatch.setattr(
            "src.deep_research_dims.context._safe_fundamental",
            lambda code, ctx: _fund_snapshot(pe=-6.48, pb=1.70),
        )
        _mount_ifind_annual(monkeypatch, values_by_period={
            f"{A._date.today().year - 1 - i}1231": {**CORE, "net_profit": -2_500_000.0}
            for i in range(4)})
        out = generate_report("300260", "fixture")
        valuation = out["analysis"]["valuation"]
        assert valuation["pe_ttm"] == -6.48
        assert valuation["pe_disp"] is None
        assert "不适用" in valuation["note"]
        assert "2026-11-27" in valuation["note"], "n/a 日期在详情中"
        assert valuation["pb_disp"] == "1.70"
        assert valuation["pb_observed_at"] == "2026-11-27"
        assert valuation["observed_at"] == "2026-11-27", "负 PE 实际日期保留为结构化证据"
        assert valuation["summary"] == "PE 不适用 ｜ PB 1.70"
        assert valuation["score"] is None
        assert out["analysis"]["health_score"] is None
        for banned in ("低估区", "合理偏低", "高估区", "持有或加仓", "减持或止损"):
            assert banned not in out["markdown"], banned

    def test_single_period_loss_does_not_infer_pe_state(self, specialist_env, monkeypatch):
        """单期亏损不从年报期推断 PE 状态：只保留 TTM 缺口说明（不新增取数链）。"""
        from src.services.financial_analysis_service import generate_report
        monkeypatch.setattr(
            "src.deep_research_dims.context._safe_fundamental",
            lambda code, ctx: _fund_snapshot(pe=None, pb=1.70),
        )
        _mount_ifind_annual(monkeypatch, values_by_period={
            f"{A._date.today().year - 1}1231": {**CORE, "net_profit": -2_500_000.0}})
        out = generate_report("300260", "fixture")
        valuation = out["analysis"]["valuation"]
        assert valuation["pe_ttm"] is None
        assert "PE" in valuation["note"]
        assert "亏损" not in valuation["note"], "不得从单期亏损推断 PE 状态"
        assert valuation["pb_disp"] == "1.70"

    def test_valuation_reading_without_observed_date_is_gap(self, specialist_env, monkeypatch):
        """合格读数缺少有效观测日 → 该字段缺口（日期缺失不得引用）。"""
        from src.services.financial_analysis_service import generate_report
        fund = _fund_snapshot(pe=19.09, pb=6.19)
        for meta in fund["field_meta"].values():
            meta["observed_at"] = None
        monkeypatch.setattr(
            "src.deep_research_dims.context._safe_fundamental",
            lambda code, ctx: fund,
        )
        _mount_ifind_annual(monkeypatch)
        out = generate_report("300260", "fixture")
        valuation = out["analysis"]["valuation"]
        assert valuation["pe_disp"] is None
        assert valuation["pb_disp"] is None
        assert "观测日" in valuation["note"]

    def test_new_reports_drop_health_score_but_keep_section_scores(self, specialist_env, monkeypatch):
        """新报告无综合健康分与估值评级；盈利/成长/安全分项评价保留。"""
        from src.services.financial_analysis_service import generate_report
        _mount_ifind_specialist(monkeypatch)
        out = generate_report("300260", "fixture")
        analysis = out["analysis"]
        assert analysis["health_score"] is None
        dims = analysis["dims"]
        assert dims["profitability"]["score"] is not None
        assert dims["growth"]["score"] is not None
        assert dims["safety"]["score"] is not None
        assert dims["valuation"]["score"] is None
        assert out["status"] == "success"


class TestCompleteness:
    def test_naturally_missing_gross_margin_stays_complete(self, specialist_env, monkeypatch):
        """银行式毛利率自然缺项：如实列缺口，不阻断完整报告。"""
        from src.services.financial_analysis_service import generate_report
        values = {**CORE, "gross_margin": None}
        _mount_ifind_specialist(monkeypatch, annual_by_period={
            f"{SPECIALIST_ANCHOR.year - 1 - i}1231": dict(values) for i in range(4)})
        out = generate_report("300260", "fixture")
        analysis = out["analysis"]
        assert out["status"] == "success"
        assert analysis["completeness"] == "complete"
        assert analysis["gaps"] == ["毛利率缺失或不适用"]
        assert all(row["gross_margin"] is None for row in analysis["years"])
        # 完整同日复用不受非核心缺项阻断
        repeated = generate_report("300260", "fixture")
        assert repeated["status"] == "already_exists"

    def test_short_series_without_listing_evidence_stays_partial(self, specialist_env, monkeypatch):
        """短序列：无明确上市证据时未披露期照实 partial（不自行视为上市前），
        披露证据（not_disclosed）与取数失败分开呈现。"""
        from src.services.financial_analysis_service import generate_report
        today = A._date.today()
        values_by_period = {
            f"{today.year - 1}1231": dict(CORE),
            f"{today.year - 2}1231": dict(CORE),
            f"{today.year - 3}1231": {"__undisclosed__": True},
            f"{today.year - 4}1231": {"__undisclosed__": True},
            f"{today.year - 5}1231": {"__undisclosed__": True},
            f"{today.year - 6}1231": {"__undisclosed__": True},
        }

        def handler(url, headers, body, *, label):
            payload = json.loads(body)
            period = payload["indipara"][0]["indiparams"][0]
            year = int(period[:4])
            values = values_by_period.get(period)
            undisclosed = isinstance(values, dict) and values.get("__undisclosed__")
            table = {}
            for _field, indicator, _unit, _form, _cal in A._ANNUAL_FIELD_SPECS:
                table[indicator] = [None if undisclosed else 123.45]
            table[A._FINANCE_DISCLOSED_AT_INDICATOR] = [
                None if undisclosed else f"{year + 1}0428"]
            return 200, json.dumps(
                {"errorcode": 0, "errmsg": "", "tables": [{"thscode": IDENTITY, "table": table}]}
            ).encode("utf-8")
        monkeypatch.setattr(A, "_http_api_curl_post", handler)
        out = generate_report("300260", "fixture")
        analysis = out["analysis"]
        assert out["status"] == "partial"
        assert analysis["completeness"] == "partial"
        assert "年度财报覆盖不完整" in analysis["gaps"]
        assert f"{today.year - 3} 年报未取得（invalid_response）" in analysis["gaps"]
        # 诚实来源限制：无同证券上市覆盖证据时缺份即 partial（不豁免为完整）
        assert len(analysis["years"]) == 2
        # partial 不复用
        repeated = generate_report("300260", "fixture")
        assert repeated["status"] == "partial"
        assert repeated["report_id"] != out["report_id"]

    def test_mid_series_failure_is_not_treated_as_listing_history(self, specialist_env, monkeypatch):
        """反例：2025/2024 取得后 2023 传输失败——缺失期早于最早已取得期，
        但失败不是上市证据，报告照实 partial。"""
        from src.services.financial_analysis_service import generate_report
        today = A._date.today()
        failed = f"{today.year - 3}1231"

        def handler(url, headers, body, *, label):
            payload = json.loads(body)
            period = payload["indipara"][0]["indiparams"][0]
            year = int(period[:4])
            if period == failed:
                raise A.DataFetchError("ifind http finance http status 500")
            table = {}
            for _field, indicator, _unit, _form, _cal in A._ANNUAL_FIELD_SPECS:
                table[indicator] = [123.45]
            table[A._FINANCE_DISCLOSED_AT_INDICATOR] = [f"{year + 1}0428"]
            return 200, json.dumps(
                {"errorcode": 0, "errmsg": "", "tables": [{"thscode": IDENTITY, "table": table}]}
            ).encode("utf-8")
        monkeypatch.setattr(A, "_http_api_curl_post", handler)
        out = generate_report("300260", "fixture")
        analysis = out["analysis"]
        assert out["status"] == "partial"
        assert analysis["completeness"] == "partial"
        assert len(analysis["years"]) == 2
        assert f"{today.year - 3} 年报未取得（failed）" in analysis["gaps"]

    def test_core_amount_gap_is_partial_and_not_reused(self, specialist_env, monkeypatch):
        """核心金额缺口（如经营现金流缺失）→ partial、不复用、恢复后新报告。"""
        from src.services.financial_analysis_service import generate_report
        today = A._date.today()
        latest_period = f"{today.year - 1}1231"
        values_by_period = {latest_period: {**CORE, "op_cash_flow": None}}
        _mount_ifind_annual(monkeypatch, values_by_period=values_by_period)
        out = generate_report("300260", "fixture")
        analysis = out["analysis"]
        assert out["status"] == "partial"
        assert analysis["completeness"] == "partial"
        assert analysis["years"][0]["op_cash_flow"] is None
        assert "年报核心金额存在缺口" in analysis["gaps"]
        repeated = generate_report("300260", "fixture")
        assert repeated["status"] == "partial"
        assert repeated["report_id"] != out["report_id"]


class TestReuseAndHistory:
    def test_complete_report_reused_same_day(self, specialist_env, monkeypatch):
        calls = _mount_ifind_specialist(monkeypatch)
        from src.services.financial_analysis_service import generate_report
        first = generate_report("300260", "fixture")
        assert first["status"] == "success"
        egress_after_first = len(calls)
        repeated = generate_report("300260", "fixture")
        assert repeated["status"] == "already_exists"
        assert repeated["report_id"] == first["report_id"]
        assert repeated["markdown"] == first["markdown"]
        assert len(calls) == egress_after_first, "复用不得重新出站取数"

    def test_source_eligibility_switch_does_not_reuse_stale_report(self, specialist_env, monkeypatch):
        """来源资格切换：HTTP 关闭后旧 ifind 报告不被误用，走 Choice 重新生成
        （关闭态无季报组，报告为部分，issue #110 统一完整性）。"""
        native, _adapter = _choice_annual_native()
        monkeypatch.setattr("data_provider.choice_adapter.ChoiceAdapter._native_request",
                            staticmethod(native))
        from src.services.financial_analysis_service import generate_report
        _mount_ifind_specialist(monkeypatch)
        first = generate_report("300260", "fixture")
        assert first["status"] == "success"
        assert first["analysis"]["annual_source"] == "ifind"
        specialist_env.enable_ifind_http_api = False
        specialist_env.ifind_http_refresh_token = None
        second = generate_report("300260", "fixture")
        assert second["status"] == "partial"
        assert second["report_id"] != first["report_id"]
        assert second["analysis"]["annual_source"] == "choice"

    def test_force_refresh_appends_new_version(self, specialist_env, monkeypatch):
        from src.services.financial_analysis_service import generate_report
        _mount_ifind_specialist(monkeypatch)
        first = generate_report("300260", "fixture")
        refreshed = generate_report("300260", "fixture", force_refresh=True)
        assert refreshed["status"] == "success"
        assert refreshed["report_id"] != first["report_id"]
        from src.storage import get_db
        rows, total = get_db().list_financial_analysis_reports("300260")
        assert total >= 2

    def test_pre_upgrade_report_readable_as_is(self, specialist_env, monkeypatch, tmp_path):
        """升级前 v2 报告：原样可读（详情/Markdown 不迁移不改写）。"""
        from fastapi.testclient import TestClient
        from api.app import create_app
        from src.storage import get_db
        legacy_md = "# 旧版报告原文（含历史分数）\n\n财务健康分：64.6/100\n"
        legacy_dir = tmp_path / "legacy"
        legacy_dir.mkdir()
        legacy_path = legacy_dir / "fa_20251101090000.md"
        legacy_path.write_text(legacy_md, encoding="utf-8")
        legacy_analysis = {
            "dims": {"profitability": {"score": 70.0, "label": "ROE 良好"},
                     "growth": {"score": 55.0, "label": "剪刀差 -5.0%"},
                     "safety": {"score": 70.0, "label": "适中"},
                     "valuation": {"score": 66.0, "label": "PE 19x 合理偏低"}},
            "health_score": 64.6, "gaps": [], "years": [{"year": 2025, "revenue": 1.0}],
            "analysis_version": 2, "data_contract": "legacy",
            "valuation": {"pe_ttm": 19.09, "pb": 6.19, "summary": "PE(TTM) 19.1x，合理偏低", "score": 66.0},
        }
        assert get_db().save_financial_analysis_report({
            "id": "fa_20251101090000", "stock_code": "300260", "stock_name": "新莱应材",
            "md_path": str(legacy_path), "health_score": 64.6,
            "analysis_json": json.dumps(legacy_analysis, ensure_ascii=False),
        })
        monkeypatch.setenv("ADMIN_AUTH_ENABLED", "false")
        app = create_app(static_dir=tmp_path / "static")
        client = TestClient(app)
        detail = client.get("/api/v1/financial-analysis/reports/fa_20251101090000")
        assert detail.status_code == 200
        data = detail.json()["data"]
        assert data["analysis_json"]["analysis_version"] == 2
        assert data["analysis_json"]["health_score"] == 64.6
        downloaded = client.get("/api/v1/financial-analysis/reports/fa_20251101090000/markdown?download=1")
        assert downloaded.text == legacy_md

    @pytest.mark.parametrize("pending", [False, True])
    def test_api_generate_detail_download_consistent(self, specialist_env, monkeypatch, tmp_path, pending):
        """AC4：生成 → 详情 → Markdown 下载同一份报告（正文/状态/证据一致）。"""
        from fastapi.testclient import TestClient
        from api.app import create_app
        _mount_ifind_specialist(monkeypatch)
        if pending:
            class January(date):
                @classmethod
                def today(cls):
                    return cls(2027, 1, 1)

            monkeypatch.setattr(A, "_date", January)
            original = A._http_api_curl_post

            def with_blank_year(url, headers, body, *, label):
                status, raw = original(url, headers, body, label=label)
                if json.loads(body)["indipara"][0]["indiparams"][0] != "20261231":
                    return status, raw
                data = json.loads(raw)
                row = data["tables"][0]
                row["table"] = {key: [None] for key in row["table"]}
                return status, json.dumps(data).encode()

            monkeypatch.setattr(A, "_http_api_curl_post", with_blank_year)
        monkeypatch.setenv("ADMIN_AUTH_ENABLED", "false")
        app = create_app(static_dir=tmp_path / "static")
        client = TestClient(app)
        generated = client.post("/api/v1/financial-analysis/generate?stock_code=300260&stock_name=fixture")
        assert generated.status_code == 200, generated.text
        report = generated.json()
        assert report["status"] == "success"
        analysis = report["analysis"]
        assert analysis["annual_source"] == "ifind"
        assert analysis["health_score"] is None
        if pending:
            assert "pending_annual_year" not in analysis
            assert "2026 年报披露情况待确认" in report["markdown"]
            assert "2025、2024、2023、2022" in report["markdown"]
            assert "invalid_response" not in report["markdown"]
        else:
            assert "披露情况待确认" not in report["markdown"]
        detail = client.get(f"/api/v1/financial-analysis/reports/{report['report_id']}").json()["data"]
        download = client.get(f"/api/v1/financial-analysis/reports/{report['report_id']}/markdown?download=1")
        assert report["markdown"] == detail["markdown"] == download.text
        assert detail["analysis_json"]["gaps"] == analysis["gaps"]
        assert "pending_annual_year" not in detail["analysis_json"]
        # 完整报告普通生成复用 → already_exists
        repeated = client.post("/api/v1/financial-analysis/generate?stock_code=300260")
        assert repeated.json()["status"] == "already_exists"


class TestCancellation:
    def test_research_stopped_propagates_without_choice_fallback(self, specialist_env, monkeypatch):
        """用户取消（ResearchStopped，TimeoutError 子类）穿透传播，
        不得被整组回退吞成 Choice 年报。"""
        from src.core.research_run import ResearchStopped
        from src.services.financial_analysis_service import generate_report
        native, _adapter = _choice_annual_native()
        choice_calls: list = []

        def counting_native(method, args, options, deadline):
            choice_calls.append(args[1])
            return native(method, args, options, deadline)
        monkeypatch.setattr("data_provider.choice_adapter.ChoiceAdapter._native_request",
                            staticmethod(counting_native))

        def cancelling(url, headers, body, *, label):
            raise ResearchStopped("user cancel")
        monkeypatch.setattr(A, "_http_api_curl_post", cancelling)
        with pytest.raises(ResearchStopped):
            generate_report("300260", "fixture")
        annual_calls = [c for c in choice_calls if "OPERATEREVENEW" in c]
        assert annual_calls == [], "取消不得触发 Choice 年报回退"


class TestAcceptanceEdges:
    """验收收敛反例：候选窗、预算缺口、同资格复用、显式交易所身份。"""

    @pytest.mark.parametrize("month,case", [(1, "pending"), (4, "pending"), (5, "late"),
                                            (1, "amount"), (1, "missing"), (1, "wrong_code")])
    def test_january_pending_latest_year_does_not_drop_older_reports(self, annual_env, monkeypatch, month, case):
        """1~4 月最新财年披露空白：候选窗扩展到 limit+2 不漏取更早年；
        仅常规窗口内的完整空行标识为待确认，异常响应保留缺口。"""
        class FakeDate(date):
            @classmethod
            def today(cls):
                return cls(2027, month, 30)
        monkeypatch.setattr(A, "_date", FakeDate)
        calls, handler = _annual_curl(values_by_period={
            "20261231": {},
        })

        def handler_with_pending(url, headers, body, *, label):
            payload = json.loads(body)
            period = payload["indipara"][0]["indiparams"][0]
            if period == "20261231":
                status, payload_bytes = handler(url, headers, body, label=label)
                data = json.loads(payload_bytes)
                data["tables"][0]["table"][A._FINANCE_DISCLOSED_AT_INDICATOR] = [None]
                table = data["tables"][0]["table"]
                if case == "amount":
                    table["ths_revenue_stock"] = [0]
                elif case == "missing":
                    del table["ths_revenue_stock"]
                elif case == "wrong_code":
                    data["tables"][0]["thscode"] = "000001.SZ"
                return status, json.dumps(data).encode("utf-8")
            return handler(url, headers, body, label=label)
        monkeypatch.setattr(A, "_http_api_curl_post", handler_with_pending)
        series = A.ifind_http_annual_series(CODE, 4, deadline=_real_deadline(10))
        assert [row["year"] for row in series["years"]] == [2025, 2024, 2023, 2022]
        from src.services.financial_analysis_service import _annuals_completeness
        if case == "pending":
            assert series["pending_annual_year"] == 2026
            assert not series["missing"]
            assert series["status"] == "ok"
            assert _annuals_completeness(series)["completeness"] == "complete"
        else:
            assert series["pending_annual_year"] is None
            assert series["missing"] == [{"period": "2026-12-31", "reason": "invalid_response"}]
            assert series["status"] == "partial"
        assert len(calls) == 5, "2026 未知后应继续请求 2022 补足四份"

    def test_budget_exhausted_gap_is_not_saved_complete(self, annual_env, monkeypatch):
        """中途预算截止：剩余期记 budget_exhausted 缺口，短序列不伪装完整。"""
        calls, handler = _annual_curl()
        monkeypatch.setattr(A, "_http_api_curl_post", handler)
        series = A.ifind_http_annual_series(CODE, 4, deadline=A.monotonic() + 0.001)
        today = A._date.today()
        assert len(series["years"]) == 1
        assert series["status"] == "partial"
        # 只列还需要的财年槽位（1 取得 + 3 缺口 = 4），扩展候选年不是必需缺口
        assert [m["reason"] for m in series["missing"]] == ["budget_exhausted"] * 3
        assert series["missing"][0]["period"] == f"{today.year - 2}-12-31"
        from src.services.financial_analysis_service import _annuals_completeness
        assert _annuals_completeness(series)["completeness"] == "partial"

    def test_choice_fallback_complete_reused_under_same_routing(self, specialist_env, monkeypatch):
        """iFinD 有资格但年报整组失败回退 Choice 完整报告：同资格普通生成复用，
        资格切换不复用（复用按最小路由资格而非实际采用源）。"""
        native, _adapter = _choice_annual_native()
        monkeypatch.setattr("data_provider.choice_adapter.ChoiceAdapter._native_request",
                            staticmethod(native))
        calls = _mount_ifind_specialist(monkeypatch)
        quarterly_handler = A._http_api_curl_post

        def failing_annual_group_only(url, headers, body, *, label):
            payload = json.loads(body)
            period = payload["indipara"][0]["indiparams"][0]
            fl = payload["indipara"][0]["indiparams"][1] \
                if len(payload["indipara"][0]["indiparams"]) > 1 else None
            if period.endswith("1231") and fl != "3":
                raise A.DataFetchError("ifind http finance http status 503")
            return quarterly_handler(url, headers, body, label=label)
        monkeypatch.setattr(A, "_http_api_curl_post", failing_annual_group_only)
        from src.services.financial_analysis_service import generate_report
        first = generate_report("300260", "fixture")
        assert first["status"] == "success"
        assert first["analysis"]["annual_routing"] == "ifind"
        assert first["analysis"]["annual_source"] == "choice"
        egress_after_first = len(calls)
        repeated = generate_report("300260", "fixture")
        assert repeated["status"] == "already_exists"
        assert repeated["report_id"] == first["report_id"]
        assert len(calls) == egress_after_first, "同资格复用零新出站"

    def test_explicit_exchange_mismatch_rejected_before_routing(self, monkeypatch):
        """000001.SH 是上证指数：显式交易所与代码段矛盾在路由/缓存前拒绝，
        不得误配为平安银行 000001.SZ 或复用其报告。"""
        from src.services.financial_analysis_service import generate_report
        with pytest.raises(ValueError):
            generate_report("000001.SH")
        with pytest.raises(ValueError):
            generate_report("600519.SZ")


class TestReviewRoundTwo:
    """第二轮复审修正回归：渲染分行、Choice 静默停、复用计数、legacy 缓存隔离。"""

    def test_rendered_list_items_stay_on_separate_lines(self):
        """trim_blocks 下相邻要点不得拼接（趋势行与评价行各自成行）。"""
        from src.services.financial_analysis_service import _render, _score_dims
        series = {"years": [
            {"year": 2025, "period": "2025-12-31", "revenue": 120.0, "net_profit": 10.0,
             "gross_margin": 30.0, "roe": 10.0, "debt_ratio": 40.0, "op_cash_flow": 12.0,
             "assets_total": 300.0, "total_debt": 120.0, "disclosure_date": "2026-04-28",
             "source": "choice", "currency": "CNY", "statement_scope": "consolidated",
             "adjustment": "unadjusted", "code": "600519"},
            {"year": 2024, "period": "2024-12-31", "revenue": 100.0, "net_profit": 15.0,
             "gross_margin": 32.0, "roe": 14.0, "debt_ratio": 38.0, "op_cash_flow": 14.0,
             "assets_total": 280.0, "total_debt": 106.4, "disclosure_date": "2025-04-28",
             "source": "choice", "currency": "CNY", "statement_scope": "consolidated",
             "adjustment": "unadjusted", "code": "600519"},
        ], "status": "ok", "annual_source": "choice", "annual_routing": "choice"}
        from tests.test_financial_analysis_module import valuation_snapshot
        analysis = _score_dims(series, valuation_snapshot(20.0, 3.0))
        markdown = _render("fixture", "600519", "2026-12-02T10:00:00", "fa_test", analysis)
        lines = markdown.splitlines()
        trend_lines = [line for line in lines if line.strip().startswith("- 趋势")]
        assert len(trend_lines) == 1, "趋势只出现一次"
        trend_index = lines.index(trend_lines[0])
        assert lines[trend_index + 1].startswith("3. 评价"), "评价行独立成行，不被拼接"
        pe_index = next(i for i, line in enumerate(lines) if line.startswith("1. **过去 12 个月市盈率（PE TTM）**"))
        assert lines[pe_index + 1].startswith("2. **市净率（PB）**"), "估值 PB 行独立成行"
        assert lines[pe_index].endswith("（观测 2026-10-13）"), "PE 观测日在同一行内"
        # 字段级证据缺失（fixture 无 field_meta.gross_margin）→ 保守不比较
        assert "无相邻可比期，不比较" in markdown

    def test_two_adjacent_years_with_quiet_choice_stop_stay_partial(self, specialist_env, monkeypatch):
        """两份相邻核心齐备年报后 Choice 静默停（无错误条目）≠ 完整：
        缺份且无上市覆盖证据 → partial 且如实呈现来源限制。"""
        from src.services.financial_analysis_service import generate_report
        native, _adapter = _choice_annual_native()
        today = A._date.today()
        stopped_after = f"{today.year - 2}-12-31"

        def partial_stop(method, args, options, deadline):
            reply = native(method, args, options, deadline)
            report_date = options.split("ReportDate=")[1][:10]
            if report_date < stopped_after:
                return None  # 静默停：无错误条目、无剩余期记录
            return reply
        monkeypatch.setattr("data_provider.choice_adapter.ChoiceAdapter._native_request",
                            staticmethod(partial_stop))
        out = generate_report("300260", "fixture")
        analysis = out["analysis"]
        assert out["status"] == "partial"
        assert analysis["completeness"] == "partial"
        assert len(analysis["years"]) == 2
        assert "年度财报覆盖不完整" in analysis["gaps"]
        repeated = generate_report("300260", "fixture")
        assert repeated["status"] == "partial"

    def test_choice_fallback_reuse_counter_counts_real_egress(self, specialist_env, monkeypatch):
        """复用零新出站：计数器挂在实际失败替身内（年报首期失败即回退 Choice，
        季报组正常取得；同资格复用时标准 API 零再次出站）。"""
        native, _adapter = _choice_annual_native()
        monkeypatch.setattr("data_provider.choice_adapter.ChoiceAdapter._native_request",
                            staticmethod(native))
        attempts: list[str] = []
        quarterly_calls = _mount_ifind_specialist(monkeypatch)
        quarterly_handler = A._http_api_curl_post

        def failing_annual_group_only(url, headers, body, *, label):
            payload = json.loads(body)
            period = payload["indipara"][0]["indiparams"][0]
            fl = payload["indipara"][0]["indiparams"][1] \
                if len(payload["indipara"][0]["indiparams"]) > 1 else None
            if period.endswith("1231") and fl != "3":
                attempts.append(period)
                raise A.DataFetchError("ifind http finance http status 503")
            return quarterly_handler(url, headers, body, label=label)
        monkeypatch.setattr(A, "_http_api_curl_post", failing_annual_group_only)
        from src.services.financial_analysis_service import generate_report
        first = generate_report("300260", "fixture")
        assert first["status"] == "success"
        assert attempts, "失败替身应被真实计入"
        assert attempts == [f"{SPECIALIST_ANCHOR.year - 1}1231"], "年报首期硬失败即回退"
        repeated = generate_report("300260", "fixture")
        assert repeated["status"] == "already_exists"
        assert repeated["report_id"] == first["report_id"]
        assert len(attempts) == 1 and len(quarterly_calls) > 1, \
            "同资格复用零新出站（季报组仅首次生成出站）"

    def test_specialist_project_balances_does_not_pollute_shared_legacy_cache(self, monkeypatch, tmp_path):
        """专项 legacy 投影不读写共享缓存：专项先跑后，业绩分析读不到新增
        余额字段（共享输出键集不变）。"""
        from types import SimpleNamespace
        from src.config import Config
        from src.deep_research_dims import dim_cache
        from src.deep_research_dims.context import fetch_fuyao_financial_series
        from data_provider.mx_data_adapter import financial_refresh
        config = Config(data_source_profile="legacy")
        monkeypatch.setattr(Config, "_instance", config)
        monkeypatch.setattr(dim_cache, "_CACHE_DIR", str(tmp_path))
        monkeypatch.setenv("FUYAO_API_KEY", "fixture")

        def get(url, **kwargs):
            rows = ([{"fiscal_year": 2025, "operating_income": 100.0}]
                    if url.endswith("income-statements")
                    else [{"fiscal_year": 2025, "assets_total": 500.0, "total_debt": 200.0}]
                    if url.endswith("balance-sheets") else [])
            return SimpleNamespace(status_code=200, json=lambda: {"code": 0, "data": {"item": rows}})
        import requests
        monkeypatch.setattr(requests, "get", get)
        token = financial_refresh.set(("300260", "refresh"))
        try:
            specialist = fetch_fuyao_financial_series("300260", project_balances=True)
            assert specialist["years"][0]["assets_total"] == 500.0
            shared = fetch_fuyao_financial_series("300260")
            assert "assets_total" not in shared["years"][0], "共享输出键集不变"
            assert "total_debt" not in shared["years"][0]
            cached = dim_cache.load_snapshot("fin_series_legacy_v2_300260", ttl_hours=24.0)
            assert cached is None or all(
                "assets_total" not in row and "total_debt" not in row
                for row in cached.get("years") or []), "共享缓存形态不得含投影键"
        finally:
            financial_refresh.reset(token)


class TestReviewRoundThree:
    """第三轮复审回归：毛利率字段级证据、估值状态与 gaps、剪刀差文案。"""

    @staticmethod
    def _gm_meta(scope="consolidated", adjustment="unadjusted"):
        return {"statement_scope": scope, "adjustment": adjustment,
                "currency": "CNY", "unit": "percentage_point"}

    def _series(self, years):
        return {"years": years, "status": "ok",
                "annual_source": "choice", "annual_routing": "choice"}

    def test_gross_margin_trend_requires_adjacent_and_field_evidence(self):
        from src.services.financial_analysis_service import _score_dims
        base = {"revenue": 120.0, "net_profit": 10.0, "roe": 10.0, "debt_ratio": 40.0,
                "op_cash_flow": 12.0, "assets_total": 300.0, "total_debt": 120.0,
                "disclosure_date": "2026-04-28", "source": "choice", "currency": "CNY",
                "code": "600519", "period": None}
        y2025 = {**base, "year": 2025, "period": "2025-12-31", "gross_margin": 30.0,
                 "field_meta": {"gross_margin": self._gm_meta()}}
        y2024 = {**base, "year": 2024, "period": "2024-12-31", "gross_margin": 32.0,
                 "field_meta": {"gross_margin": self._gm_meta()}}
        y2023 = {**base, "year": 2023, "period": "2023-12-31", "gross_margin": 35.0,
                 "field_meta": {"gross_margin": self._gm_meta()}}
        known = self._series([y2025, y2024])
        assert "较上期下滑" in _score_dims(known, {})["gm_trend_note"], "相邻+字段证据齐 → 比较"
        gap_years = self._series([y2025, y2023])
        assert _score_dims(gap_years, {})["gm_trend_note"] == "无相邻可比期，不比较", "2025/2023 不相邻不比较"
        unknown = self._series([
            {**y2025, "field_meta": {"gross_margin": self._gm_meta()}},
            {**y2024, "field_meta": {"gross_margin": self._gm_meta(adjustment=None)}},
        ])
        assert _score_dims(unknown, {})["gm_trend_note"] == "无相邻可比期，不比较", "字段证据口径未知不比较"
        mismatched = self._series([
            {**y2025, "field_meta": {"gross_margin": self._gm_meta()}},
            {**y2024, "field_meta": {"gross_margin": self._gm_meta(adjustment="restated")}},
        ])
        assert _score_dims(mismatched, {})["gm_trend_note"] == "无相邻可比期，不比较", "字段口径不一致不比较"

    def test_dated_negative_pe_not_in_generic_missing_gaps(self, specialist_env, monkeypatch):
        """有日期的合格负 TTM PE：估值节标不适用含自己日期，不进通用缺失 gaps。"""
        from src.services.financial_analysis_service import generate_report
        monkeypatch.setattr(
            "src.deep_research_dims.context._safe_fundamental",
            lambda code, ctx: _fund_snapshot(pe=-6.48, pb=1.70),
        )
        _mount_ifind_annual(monkeypatch)
        out = generate_report("300260", "fixture")
        valuation = out["analysis"]["valuation"]
        assert valuation["pe_disp"] is None
        assert "不适用" in valuation["note"]
        assert "2026-11-27" in valuation["note"], "n/a 携带自己观测日"
        assert "PE 缺失或不可用于规则" not in out["analysis"]["gaps"], "不适用不是缺失"
        assert valuation["pb_disp"] == "1.70"

    def test_observed_at_placeholder_treated_as_missing(self, specialist_env, monkeypatch):
        """observed_at='--' 等占位按缺失解析：字段显示缺口不引用。"""
        from src.services.financial_analysis_service import generate_report
        fund = _fund_snapshot(pe=19.09, pb=None)
        for meta in fund["field_meta"].values():
            meta["observed_at"] = "--"
        monkeypatch.setattr(
            "src.deep_research_dims.context._safe_fundamental",
            lambda code, ctx: fund,
        )
        _mount_ifind_annual(monkeypatch)
        out = generate_report("300260", "fixture")
        valuation = out["analysis"]["valuation"]
        assert valuation["pe_disp"] is None
        assert valuation["observed_at"] is None
        assert "观测日" in valuation["note"]

    def test_double_digit_growth_both_positive_not_labeled_zengshou(self, specialist_env, monkeypatch):
        """营收 +30%、净利 +15%（双正增长剪刀差 -15）不叫「增收不增利」，
        如实称利润增速低于收入增速。"""
        from src.services.financial_analysis_service import _score_dims
        base = {"revenue": 130.0, "net_profit": 11.5, "roe": 10.0, "debt_ratio": 40.0,
                "op_cash_flow": 12.0, "assets_total": 300.0, "total_debt": 120.0,
                "gross_margin": 30.0, "currency": "CNY", "statement_scope": "consolidated",
                "adjustment": "unadjusted", "code": "600519", "period": "2025-12-31"}
        prev = {**base, "year": 2024, "period": "2024-12-31",
                "revenue": 100.0, "net_profit": 10.0, "assets_total": 280.0, "total_debt": 106.4}
        series = self._series([{**base, "year": 2025}, prev])
        out = _score_dims(series, {})
        assert out["rev_yoy"] == 30.0 and out["np_yoy"] == 15.0
        assert out["scissors"] == -15.0
        markdown = None
        from src.services.financial_analysis_service import _render
        markdown = _render("fixture", "600519", "2026-12-02T10:00:00", "fa_test", out)
        assert "增收不增利" not in markdown
        assert "利润增速低于收入增速" in markdown
        assert "归母净利润同比减营收同比：-15.00 个百分点" in markdown


class TestValuationTruthTable:
    """第四轮复审：PE/PB 行状态真值表（summary 措辞、detail 日期、真实 gap
    成员），全部从生产 report entry（generate_report）断言。"""

    def _generate(self, monkeypatch, fund):
        from src.services.financial_analysis_service import generate_report
        monkeypatch.setattr(
            "src.deep_research_dims.context._safe_fundamental",
            lambda code, ctx: fund,
        )
        _mount_ifind_annual(monkeypatch)
        return generate_report("300260", "fixture")["analysis"]

    def test_positive_pe_and_pb_present(self, specialist_env, monkeypatch):
        analysis = self._generate(monkeypatch, _fund_snapshot(pe=19.09, pb=6.19))
        valuation = analysis["valuation"]
        assert valuation["summary"] == "PE(TTM) 19.09 ｜ PB 6.19"
        assert valuation["pe_disp"] == "19.09" and valuation["pb_disp"] == "6.19"
        assert valuation["observed_at"] == "2026-11-27"
        assert valuation["pb_observed_at"] == "2026-11-27"
        assert "PE 缺失或不可用于规则" not in analysis["gaps"]
        assert "PB 缺失或不可用于规则" not in analysis["gaps"]

    def test_dated_negative_pe_with_pb_is_na_not_gap(self, specialist_env, monkeypatch):
        analysis = self._generate(monkeypatch, _fund_snapshot(pe=-6.48, pb=1.70))
        valuation = analysis["valuation"]
        assert valuation["summary"] == "PE 不适用 ｜ PB 1.70"
        assert valuation["pe_disp"] is None and valuation["pb_disp"] == "1.70"
        assert valuation["observed_at"] == "2026-11-27", "负 PE 日期保留为结构化证据"
        assert "PE 缺失或不可用于规则" not in analysis["gaps"]
        assert "PB 缺失或不可用于规则" not in analysis["gaps"]

    def test_dated_negative_pe_with_absent_pb_summary_pairing(self, specialist_env, monkeypatch):
        """合格有日期负 PE + PB 缺失：summary `PE 不适用 ｜ PB 缺口`。"""
        analysis = self._generate(monkeypatch, _fund_snapshot(pe=-6.48, pb=None))
        valuation = analysis["valuation"]
        assert valuation["summary"] == "PE 不适用 ｜ PB 缺口"
        assert valuation["observed_at"] == "2026-11-27", "负 PE 日期保留为结构化证据"
        assert "PB 缺失或不可用于规则" in analysis["gaps"], "真缺口进 gaps"
        assert "PE 缺失或不可用于规则" not in analysis["gaps"], "不适用不进缺失 gaps"

    def test_missing_pe_with_qualified_pb_is_gap_never_na(self, specialist_env, monkeypatch):
        analysis = self._generate(monkeypatch, _fund_snapshot(pe=None, pb=1.70))
        valuation = analysis["valuation"]
        assert valuation["summary"] == "PE 缺口 ｜ PB 1.70"
        assert "PE 缺失或不可用于规则" in analysis["gaps"]
        assert "不适用" not in valuation["summary"], "纯 PE 缺失绝不说「不适用」"
        assert "PB 缺失或不可用于规则" not in analysis["gaps"]

    def test_both_missing(self, specialist_env, monkeypatch):
        analysis = self._generate(monkeypatch, _fund_snapshot(pe=None, pb=None))
        valuation = analysis["valuation"]
        assert valuation["summary"] == "估值数据缺失"
        assert "PE 缺失或不可用于规则" in analysis["gaps"]
        assert "PB 缺失或不可用于规则" in analysis["gaps"]

    def test_zero_pe_with_date_is_a_value_not_na(self, specialist_env, monkeypatch):
        """零 PE 是合格数值（有日期 → 正常展示，不是不适用）。"""
        analysis = self._generate(monkeypatch, _fund_snapshot(pe=0.0, pb=1.70))
        valuation = analysis["valuation"]
        assert valuation["pe_disp"] == "0.00"
        assert valuation["summary"] == "PE(TTM) 0.00 ｜ PB 1.70"
        assert "PE 缺失或不可用于规则" not in analysis["gaps"]


class TestObservedDateParsing:
    """观测日归一化：canonical 日期与真实时间戳接受；占位/财期标签/未来拒绝。"""

    @staticmethod
    def _observed(observed_at) -> object:
        from data_provider.cross_source_validator import AnchorReading, adopted_field_record
        return {"pe_ttm": 19.09, "pb": None, "field_meta": {
            "pe_ratio": adopted_field_record(
                "pe_ratio",
                AnchorReading("choice", 19.09, caliber="TTM", unit="multiple",
                              observed_at=observed_at, statement_scope="consolidated",
                              adjustment="unadjusted"),
            ),
        }}

    def _observed_of(self, observed_at) -> object:
        from src.services.financial_analysis_service import _score_dims
        series = {"years": [
            {"year": 2025, "period": "2025-12-31", "revenue": 120.0, "net_profit": 10.0,
             "gross_margin": 30.0, "roe": 10.0, "debt_ratio": 40.0, "op_cash_flow": 12.0,
             "assets_total": 300.0, "total_debt": 120.0, "disclosure_date": "2026-04-28",
             "source": "choice", "currency": "CNY", "statement_scope": "consolidated",
             "adjustment": "unadjusted", "code": "600519"},
            {"year": 2024, "period": "2024-12-31", "revenue": 100.0, "net_profit": 15.0,
             "gross_margin": 32.0, "roe": 14.0, "debt_ratio": 38.0, "op_cash_flow": 14.0,
             "assets_total": 280.0, "total_debt": 106.4, "disclosure_date": "2025-04-28",
             "source": "choice", "currency": "CNY", "statement_scope": "consolidated",
             "adjustment": "unadjusted", "code": "600519"},
        ], "status": "ok", "annual_source": "choice", "annual_routing": "choice"}
        result = _score_dims(series, self._observed(observed_at))
        return result["valuation"]["observed_at"]

    def test_iso_date_and_compact_and_real_timestamp_accepted(self):
        assert self._observed_of("2026-10-13") == "2026-10-13"
        assert self._observed_of("20261013") == "2026-10-13"
        # MCP 路径的真实时间戳形态（不得丢弃）。带时间的观测值受生产时效
        # 资格约束（realtime_cache_ttl=600 秒，写死样本跨 TTL 后确定变
        # stale 失败）：样本取 UTC 当前回退 60 秒保持资格内，预期日按样本
        # 自身 UTC 日期动态推导，跨日 CI 稳定。
        observed_utc = datetime.now(timezone.utc) - timedelta(seconds=60)
        sample = observed_utc.strftime("%Y-%m-%dT%H:%M:%S.%f+00:00")
        assert self._observed_of(sample) == observed_utc.date().isoformat()

    def test_placeholder_report_label_and_future_rejected(self):
        assert self._observed_of("--") is None
        assert self._observed_of("") is None
        # 财期标签（annual/YTD 报告期字符串）不是观测日
        assert self._observed_of("2025 年报") is None
        assert self._observed_of("2026-09-30 YTD") is None
        # 未来观测日（固定远期）拒绝
        assert self._observed_of("2099-12-31") is None
        assert self._observed_of("20991231T10:00:00") is None

    def test_other_field_date_not_substituted(self):
        """无观测日 PE 不得代用 PB 或报告期日期。"""
        fund = _fund_snapshot(pe=19.09, pb=6.19)
        fund["field_meta"]["pe_ratio"]["observed_at"] = None
        from src.services.financial_analysis_service import _score_dims
        series = {"years": [
            {"year": 2025, "period": "2025-12-31", "revenue": 120.0, "net_profit": 10.0,
             "gross_margin": 30.0, "roe": 10.0, "debt_ratio": 40.0, "op_cash_flow": 12.0,
             "assets_total": 300.0, "total_debt": 120.0, "disclosure_date": "2026-04-28",
             "source": "choice", "currency": "CNY", "statement_scope": "consolidated",
             "adjustment": "unadjusted", "code": "600519"},
            {"year": 2024, "period": "2024-12-31", "revenue": 100.0, "net_profit": 15.0,
             "gross_margin": 32.0, "roe": 14.0, "debt_ratio": 38.0, "op_cash_flow": 14.0,
             "assets_total": 280.0, "total_debt": 106.4, "disclosure_date": "2025-04-28",
             "source": "choice", "currency": "CNY", "statement_scope": "consolidated",
             "adjustment": "unadjusted", "code": "600519"},
        ], "status": "ok", "annual_source": "choice", "annual_routing": "choice"}
        result = _score_dims(series, fund)
        assert result["valuation"]["observed_at"] is None
        assert result["valuation"]["pb_observed_at"] == "2026-11-27", "PB 日期独立保留"
