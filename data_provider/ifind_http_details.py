"""iFinD 主营分产品和前十大股东。只采用有证券、财期、披露和口径证据的同批数据。"""
from __future__ import annotations

from datetime import date, datetime
from decimal import Decimal, InvalidOperation
from time import monotonic
from typing import Any, Literal

from data_provider import ifind_http_daily_adapter as http
from data_provider.cross_source_validator import AnchorReading, SourceReadError
from data_provider.ifind_fundamental_adapter import IfindHolder, IfindShareholders, ProductSegment, ProductSegments

_PRODUCTS = {
    "name": "ths_moc_project_name_product_stock",
    "revenue": "ths_moc_project_income_product_stock",
    "cost": "ths_moc_project_cost_product_stock",
    "gross_profit": "ths_moc_project_profit_product_stock",
    "gross_margin": "ths_moc_project_gross_rate_product_stock",
}
_HOLDERS = ("ths_holder_name_stock", "ths_holder_held_num_stock", "ths_holder_held_ratio_stock")
_TOP_TEN = "ths_top10_hlolder_held_ratio_stock"  # 官方拼写，前十大股东持股比例合计。
_CAPITAL = "ths_total_shares_stock"
_REVENUE = "ths_operating_total_revenue_stock"
_COST = "ths_operating_cost_stock"
_DISCLOSED = http._FINANCE_DISCLOSED_AT_INDICATOR


def observation_day() -> date:
    from src.services.history_loader import get_frozen_target_date
    from src.core.trading_calendar import get_market_now

    today = get_market_now("cn").date()
    return min(today, get_frozen_target_date() or today)


def _number(raw: object) -> Decimal | None:
    if isinstance(raw, bool):
        return None
    try:
        value = Decimal(str(raw))
    except InvalidOperation:
        return None
    return value if value.is_finite() and (value.is_zero() or -12 <= value.adjusted() <= 29) else None


def _read(identity: str, day: str, rank: int, refresh: str, deadline: float) -> dict[str, Any]:
    """每个指标只请求一次。重复同名指标时服务端仅保留最后一个排名。"""
    from src.core.research_run import current_research

    http._parent_cancel_gate()
    run = current_research.get()
    if run:
        run.check()
    if monotonic() >= deadline:
        raise SourceReadError("ifind", "timeout")
    params = {_DISCLOSED: {"FDREPORT": day}}
    if rank:
        for indicator in _HOLDERS:
            params[indicator] = {"FD": day, "FO": str(rank)}
        params[_CAPITAL] = {"FD": day}
        params[_TOP_TEN] = {"FDREPORT": day}
    else:
        for field, indicator in _PRODUCTS.items():
            order = "FO" if field in ("gross_profit", "gross_margin") else "F22"
            params[indicator] = {"FDREPORT": day, order: "0"}
            if field in ("revenue", "cost", "gross_profit"):
                params[indicator].update(FL="1", FJ="100")  # 元，金额而非占比
        for indicator in (_REVENUE, _COST):
            params[indicator] = {"FDREPORT": day, "FL": "1"}  # 初披合并
    token = http._resolve_access_token(refresh)
    payload, used = http._post_authorized_generic(
        identity, [{"indicator": k, "indiparams": list(v.values())} for k, v in params.items()],
        label="holders" if rank else "products", access_token=token, refresh_token=refresh, deadline=deadline,
    )
    http._parent_cancel_gate()
    if run:
        run.check()
    if monotonic() >= deadline:
        raise SourceReadError("ifind", "timeout")
    http._require_zero_errorcode(payload, identity, access_token=used, extra_secrets=http._redaction_secrets(refresh, used))
    tables = payload.get("tables")
    meta = payload.get("inputParams")
    echoes = meta.get("params") if isinstance(meta, dict) else None
    if not isinstance(tables, list) or len(tables) != 1 or not isinstance(tables[0], dict) or not isinstance(echoes, list):
        raise SourceReadError("ifind", "invalid_response")
    entry = tables[0]
    table = entry.get("table")
    if not http._same_security_identity(entry.get("thscode"), identity) or not isinstance(table, dict):
        raise SourceReadError("ifind", "invalid_response")
    if rank and any(item.get("unit") not in (None, "股", "shares") for item in (payload, entry)):
        raise SourceReadError("ifind", "invalid_response")
    if not rank and http._money_unit_conflict(payload, entry):
        raise SourceReadError("ifind", "invalid_response")
    values = {}
    for indicator, expected in params.items():
        cells = table.get(indicator)
        if not isinstance(cells, list) or len(cells) != 1 or http._indicator_echo_error(echoes, indicator, expected):
            raise SourceReadError("ifind", "invalid_response")
        values[indicator] = cells[0]
    return values


def _anchor(value: Decimal, period: str, disclosed: str, indicator: str) -> AnchorReading:
    amount = indicator in (_PRODUCTS["revenue"], _PRODUCTS["cost"], _PRODUCTS["gross_profit"])
    return AnchorReading(
        "ifind", float(value), period=period, disclosed_at=disclosed, raw_label=indicator, raw_value=str(value),
        unit="currency_base" if amount else "shares" if indicator == _HOLDERS[1] else "percentage_point",
        currency="CNY" if amount else None, statement_scope="consolidated" if amount else None,
        period_basis="annual" if period.endswith("12-31") else "YTD" if indicator in _PRODUCTS.values() else "unknown",
    )


def _products(data: dict[str, Any], period: str, disclosed: str) -> ProductSegments:
    columns: dict[str, list[str]] = {}
    for field, indicator in _PRODUCTS.items():
        value = data[indicator]
        if field == "name" and value is not None and not isinstance(value, str):
            raise SourceReadError("ifind", "invalid_response")
        if value is not None and not isinstance(value, (str, Decimal)):
            raise SourceReadError("ifind", "invalid_response")
        columns[field] = [item.strip() for item in str(value if value is not None else "").split(";")]
    names = columns["name"]
    if all(c == [""] for c in columns.values()):
        return ProductSegments(no_data_periods=(period,), disclosed_at=disclosed)
    for field in ("cost", "gross_profit", "gross_margin"):
        # 整列空值与非空短列不同。仅前者可以明确每个产品均缺该项。
        if columns[field] in ([""], ["--"]):
            columns[field] = [""] * len(names)
    if (any(len(c) != len(names) for c in columns.values()) or len(set(names)) != len(names)
            or any(n in ("", "-", "--", "None") for n in names)):
        raise SourceReadError("ifind", "invalid_response")
    # 核对同财期初披合并金额。营业总收入可能包含利息，不能用营业收入替代。
    revenue = [_number(x) for x in columns["revenue"]]
    cost = [_number(x) for x in columns["cost"]]
    errors: list[str] = []
    for field, values, ref in (("revenue", revenue, _REVENUE), ("cost", cost, _COST)):
        total = _number(data[ref])
        if total is None or None in values or abs(sum(v for v in values if v is not None) - total) > Decimal("0.01"):
            errors.append(f"{field}_unconfirmed")
    if "revenue_unconfirmed" in errors:
        return ProductSegments(errors=errors, disclosed_at=disclosed)
    items = []
    for i, name in enumerate(names):
        income, expense = revenue[i], cost[i]
        profit = _number(columns["gross_profit"][i])
        margin = _number(columns["gross_margin"][i])
        if income is None:
            continue
        fields = {"revenue": _anchor(income, period, disclosed, _PRODUCTS["revenue"])}
        if "cost_unconfirmed" not in errors and expense is not None:
            if profit is None and columns["gross_profit"][i] in ("", "--"):
                fields["cost"] = _anchor(expense, period, disclosed, _PRODUCTS["cost"])
                errors.append(f"profit_missing:{i+1}")
            elif profit is None or abs(income - expense - profit) > Decimal("0.01"):
                errors.append(f"profit_unconfirmed:{i+1}")
            else:
                fields["cost"] = _anchor(expense, period, disclosed, _PRODUCTS["cost"])
                fields["gross_profit"] = _anchor(profit, period, disclosed, _PRODUCTS["gross_profit"])
                if income and margin is not None and abs(profit * 100 / income - margin) <= Decimal("0.00005"):
                    fields["gross_margin"] = _anchor(margin, period, disclosed, _PRODUCTS["gross_margin"])
                else:
                    errors.append(f"margin_unconfirmed:{i+1}")
        items.append(ProductSegment(name=name, rank=i+1, report_date=period, **fields))
    return ProductSegments(items=items, disclosed_at=disclosed, errors=errors)


def _holders(identity: str, rows: list[dict[str, Any]], period: str, disclosed: str) -> IfindShareholders:
    """只接纳同一截止期的全名单，股数按总股本验证百分比，名单重排不作个人增减。"""
    capital = _number(rows[0][_CAPITAL])
    aggregate = _number(rows[0][_TOP_TEN])
    if not capital or capital < 0 or capital != capital.to_integral_value() or aggregate is None or not 0 <= aggregate <= 100:
        raise SourceReadError("ifind", "invalid_response")
    items: list[IfindHolder] = []
    total = Decimal(0)
    held = Decimal(0)
    last = capital
    for rank, row in enumerate(rows, 1):
        name = row[_HOLDERS[0]]
        shares, ratio = (_number(row[k]) for k in _HOLDERS[1:])
        if (any(row[k] != rows[0][k] for k in (_DISCLOSED, _CAPITAL, _TOP_TEN))
                or not isinstance(name, str) or name.strip() in ("", "-", "--", "None")
                or any(x.name == name.strip() for x in items)
                or shares is None or not 0 < shares <= last or shares != shares.to_integral_value()
                or ratio is None or not 0 <= ratio <= 100 or abs(shares * 100 / capital - ratio) > Decimal("0.005")):
            raise SourceReadError("ifind", "invalid_response")
        total += ratio
        held += shares
        last = shares
        items.append(IfindHolder(name=name.strip(), rank=rank, report_date=period,
                                 shares=_anchor(shares, period, disclosed, _HOLDERS[1]),
                                 ratio=_anchor(ratio, period, disclosed, _HOLDERS[2])))
    if (len(items) != 10 or held > capital or total > 100
            or abs(total - aggregate) > Decimal("0.05")
            or abs(held * 100 / capital - aggregate) > Decimal("0.005")):
        raise SourceReadError("ifind", "invalid_response")
    return IfindShareholders(security=identity, items=items, coverage="complete", disclosed_at=disclosed)


def read_details(code: str, section: Literal["products", "holders"], period: str | None,
                 deadline: float | None) -> ProductSegments | IfindShareholders:
    from src.config import get_config
    from src.core.research_run import ResearchStopped, current_research
    from src.patches.eastmoney_patch import request_deadline

    cfg = get_config()
    identity = http.http_qualified_identity(code)
    if section not in ("products", "holders"):
        raise SourceReadError("ifind", "invalid_configuration")
    if not identity or not cfg.http_details_enabled:
        raise SourceReadError("ifind", "permission_denied")
    run = current_research.get()
    cutoff = monotonic() + cfg.ifind_http_timeout_seconds
    deadline = min(d for d in (deadline, cutoff, request_deadline.get(), run.deadline if run else None) if d is not None)
    as_of = observation_day()
    days = [http._canonical_period(period)] if period is not None else http._quarter_end_candidates(as_of)
    if period is None and section == "products":
        days = [d for d in days if d.endswith("1231")]
    if run:
        from src.core.research_run import supplier_need_key
        from data_provider.mx_data_adapter import financial_refresh
        run.check()
        marker = financial_refresh.get()
        key = supplier_need_key("ifind", cfg.details_cache_suffix, section, f"{identity}:{days[0] if period else 'latest'}",
                                marker[1] if marker else "")
        try:
            return run.single_fetch(key, lambda: _fetch(identity, section, days, as_of, period is not None, deadline),
                                    timeout=max(0.0, deadline-monotonic()))
        except ResearchStopped:
            raise
        except TimeoutError as exc:
            raise SourceReadError("ifind", "timeout") from exc
    return _fetch(identity, section, days, as_of, period is not None, deadline)


def _fetch(identity: str, section: Literal["products", "holders"], days: list[str], as_of: date,
           explicit: bool, deadline: float) -> ProductSegments | IfindShareholders:
    from src.config import get_config
    from src.core.research_run import ResearchStopped
    from src.patches.eastmoney_patch import request_deadline

    refresh = get_config().ifind_http_refresh_token or ""
    scope = request_deadline.set(deadline)
    try:
        for day in days:
            if day[4:] not in ("0331", "0630", "0930", "1231") or day >= as_of.strftime("%Y%m%d"):
                raise SourceReadError("ifind", "period_unknown")
            first = _read(identity, day, int(section == "holders"), refresh, deadline)
            try:
                raw_date = str(first[_DISCLOSED])
                if len(raw_date) != 8 or not raw_date.isascii() or not raw_date.isdigit():
                    raise ValueError("invalid disclosure date")
                disclosed = datetime.strptime(raw_date, "%Y%m%d").date()
            except ValueError:
                if not explicit and first[_DISCLOSED] in (None, ""):
                    continue
                raise SourceReadError("ifind", "period_unknown")
            if disclosed > as_of and not explicit:
                continue
            if not datetime.strptime(day, "%Y%m%d").date() < disclosed <= as_of:
                raise SourceReadError("ifind", "period_unknown")
            actual = http._dash_period(day)
            if section == "products":
                return _products(first, actual, disclosed.isoformat())
            rows = [first]
            for rank in range(2, 11):
                rows.append(_read(identity, day, rank, refresh, deadline))
            return _holders(identity, rows, actual, disclosed.isoformat())
        raise SourceReadError("ifind", "period_unknown")
    except (ResearchStopped, SourceReadError):
        raise
    except (http.DataFetchError, TimeoutError) as exc:
        raise SourceReadError("ifind", http._finance_failure_code(exc)) from exc
    finally:
        request_deadline.reset(scope)
