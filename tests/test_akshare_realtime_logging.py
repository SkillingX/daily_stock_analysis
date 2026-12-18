import logging
import sys
from types import SimpleNamespace

import pandas as pd
import pytest
import requests

from data_provider.akshare_fetcher import (
    AkshareFetcher,
    SINA_REALTIME_ENDPOINT,
    TENCENT_REALTIME_ENDPOINT,
)


class _DummyCircuitBreaker:
    def __init__(self):
        self.failures = []
        self.successes = []

    def is_available(self, source: str) -> bool:
        return True

    def record_success(self, source: str) -> None:
        self.successes.append(source)

    def record_failure(self, source: str, error=None) -> None:
        self.failures.append((source, error))


class _DummyResponse:
    def __init__(self, status_code: int, text: str):
        self.status_code = status_code
        self.text = text
        self.encoding = None


def _make_sina_payload() -> str:
    fields = [
        "大秦铁路", "5.100", "5.000", "5.190", "5.200", "5.050", "5.180", "5.190",
        "123456", "789012"
    ]
    fields.extend(["0"] * 20)
    fields.extend(["2026-03-08", "15:00:00"])
    return f'var hq_str_sh601006="{",".join(fields)}";'


def _make_tencent_payload(
    *,
    price: str = "5.19",
    volume: str = "1234",
    amount_triplet: str = "",
    amount_wan: str = "640.45",
    turnover_rate: str = "0.69",
    circ_mv_yi: str = "0.93",
    total_mv_yi: str = "1.20",
    high: str = "5.20",
    low: str = "5.05",
) -> str:
    fields = ["0"] * 50
    fields[1] = "大秦铁路"
    fields[2] = "601006"
    fields[3] = price
    fields[4] = "5.00"
    fields[5] = "5.10"
    fields[6] = volume
    fields[31] = "0.19"
    fields[32] = "3.80"
    fields[33] = high
    fields[34] = low
    if amount_triplet:
        fields[35] = amount_triplet
    fields[37] = amount_wan
    fields[38] = turnover_rate
    fields[39] = "12.3"
    fields[43] = "2.00"
    fields[44] = circ_mv_yi
    fields[45] = total_mv_yi
    fields[46] = "1.20"
    fields[49] = "0.63"
    return f'v_sh601006="{"~".join(fields)}";'


@pytest.fixture
def akshare_fetcher(monkeypatch):
    fetcher = AkshareFetcher()
    monkeypatch.setattr(fetcher, "_enforce_rate_limit", lambda: None)
    return fetcher


def test_sina_realtime_success_logs_endpoint(caplog, monkeypatch, akshare_fetcher):
    breaker = _DummyCircuitBreaker()
    monkeypatch.setattr("data_provider.akshare_fetcher.get_realtime_circuit_breaker", lambda: breaker)
    monkeypatch.setattr(
        "data_provider.akshare_fetcher.requests.get",
        lambda *args, **kwargs: _DummyResponse(200, _make_sina_payload()),
    )

    with caplog.at_level(logging.INFO):
        quote = akshare_fetcher._get_stock_realtime_quote_sina("601006")

    assert quote is not None
    assert quote.name == "大秦铁路"
    assert quote.price == 5.19
    assert breaker.successes == ["akshare_sina"]
    assert f"endpoint={SINA_REALTIME_ENDPOINT}" in caplog.text
    assert "[实时行情-新浪] 601006 大秦铁路:" in caplog.text


def test_sina_realtime_remote_disconnect_logs_category(caplog, monkeypatch, akshare_fetcher):
    breaker = _DummyCircuitBreaker()
    monkeypatch.setattr("data_provider.akshare_fetcher.get_realtime_circuit_breaker", lambda: breaker)

    def _raise_disconnect(*args, **kwargs):
        raise requests.exceptions.ConnectionError("Remote end closed connection without response")

    monkeypatch.setattr("data_provider.akshare_fetcher.requests.get", _raise_disconnect)

    with caplog.at_level(logging.INFO):
        quote = akshare_fetcher._get_stock_realtime_quote_sina("601006")

    assert quote is None
    assert breaker.failures
    source_key, message = breaker.failures[0]
    assert source_key == "akshare_sina"
    assert "category=remote_disconnect" in message
    assert f"endpoint={SINA_REALTIME_ENDPOINT}" in caplog.text
    assert "新浪 实时行情接口失败:" in caplog.text


def test_tencent_realtime_http_status_logs_endpoint(caplog, monkeypatch, akshare_fetcher):
    breaker = _DummyCircuitBreaker()
    monkeypatch.setattr("data_provider.akshare_fetcher.get_realtime_circuit_breaker", lambda: breaker)
    monkeypatch.setattr(
        "data_provider.akshare_fetcher.requests.get",
        lambda *args, **kwargs: _DummyResponse(503, "service unavailable"),
    )

    with caplog.at_level(logging.INFO):
        quote = akshare_fetcher._get_stock_realtime_quote_tencent("601006")

    assert quote is None
    assert breaker.failures
    source_key, message = breaker.failures[0]
    assert source_key == "akshare_tencent"
    assert "category=http_status" in message
    assert "detail=HTTP 503" in message
    assert f"endpoint={TENCENT_REALTIME_ENDPOINT}" in caplog.text


def test_tencent_realtime_success_logs_endpoint(caplog, monkeypatch, akshare_fetcher):
    breaker = _DummyCircuitBreaker()
    monkeypatch.setattr("data_provider.akshare_fetcher.get_realtime_circuit_breaker", lambda: breaker)
    monkeypatch.setattr(
        "data_provider.akshare_fetcher.requests.get",
        lambda *args, **kwargs: _DummyResponse(200, _make_tencent_payload()),
    )

    with caplog.at_level(logging.INFO):
        quote = akshare_fetcher._get_stock_realtime_quote_tencent("601006")

    assert quote is not None
    assert quote.name == "大秦铁路"
    assert quote.price == 5.19
    assert quote.volume == 123400
    assert quote.amount == 6404500
    assert breaker.successes == ["akshare_tencent"]
    assert f"endpoint={TENCENT_REALTIME_ENDPOINT}" in caplog.text
    assert "[实时行情-腾讯] 601006 大秦铁路:" in caplog.text


def test_tencent_realtime_volume_keeps_share_unit_when_turnover_matches(monkeypatch, akshare_fetcher):
    breaker = _DummyCircuitBreaker()
    monkeypatch.setattr("data_provider.akshare_fetcher.get_realtime_circuit_breaker", lambda: breaker)
    monkeypatch.setattr(
        "data_provider.akshare_fetcher.requests.get",
        lambda *args, **kwargs: _DummyResponse(
            200,
            _make_tencent_payload(
                price="122.70",
                volume="10931723",
                amount_triplet="122.70/10931723/1327404280",
                amount_wan="168369.8131",
                turnover_rate="14.98",
                circ_mv_yi="89.53",
                total_mv_yi="147.24",
            ),
        ),
    )

    quote = akshare_fetcher._get_stock_realtime_quote_tencent("688691")

    assert quote is not None
    assert quote.volume == 10931723
    assert quote.amount == 1327404280


def test_tencent_realtime_volume_returns_none_when_evidence_unavailable(
    monkeypatch, akshare_fetcher
):
    """成交额与换手率证据都不可用时不再兜底 100x，而是显式返回 None（issue #169）。"""
    breaker = _DummyCircuitBreaker()
    monkeypatch.setattr("data_provider.akshare_fetcher.get_realtime_circuit_breaker", lambda: breaker)
    monkeypatch.setattr(
        "data_provider.akshare_fetcher.requests.get",
        lambda *args, **kwargs: _DummyResponse(
            200,
            _make_tencent_payload(
                volume="1234",
                turnover_rate="",
                circ_mv_yi="",
            ),
        ),
    )

    quote = akshare_fetcher._get_stock_realtime_quote_tencent("601006")

    assert quote is not None
    assert quote.volume is None


def test_tencent_realtime_volume_resolves_by_amount_over_price_range(
    monkeypatch, akshare_fetcher
):
    """验收样本口径：成交额÷候选股数唯一落入当日 low-high 区间（±1%）即定单位。"""
    breaker = _DummyCircuitBreaker()
    monkeypatch.setattr("data_provider.akshare_fetcher.get_realtime_circuit_breaker", lambda: breaker)

    cases = (
        # 603501 主板午休样本：raw 是手，×100 才是股。
        (
            _make_tencent_payload(
                price="83.16",
                volume="194926",
                amount_triplet="83.16/194926/1599122757",
                amount_wan="",
                turnover_rate="",
                circ_mv_yi="",
                high="83.98",
                low="79.19",
            ),
            19_492_600,
        ),
        # 688111 科创板午休样本：raw 已是股。
        (
            _make_tencent_payload(
                price="208.64",
                volume="1781799",
                amount_triplet="208.64/1781799/372875987",
                amount_wan="",
                turnover_rate="",
                circ_mv_yi="",
                high="210.99",
                low="208.18",
            ),
            1_781_799,
        ),
    )
    for payload, expected in cases:

        def _respond(_url, _payload=payload, *args, **kwargs):
            return _DummyResponse(200, _payload)

        monkeypatch.setattr(
            "data_provider.akshare_fetcher.requests.get",
            _respond,
        )
        quote = akshare_fetcher._get_stock_realtime_quote_tencent("600408")
        assert quote is not None
        assert quote.volume == expected


def test_tencent_realtime_volume_returns_zero_for_explicit_zero(
    monkeypatch, akshare_fetcher
):
    breaker = _DummyCircuitBreaker()
    monkeypatch.setattr("data_provider.akshare_fetcher.get_realtime_circuit_breaker", lambda: breaker)
    monkeypatch.setattr(
        "data_provider.akshare_fetcher.requests.get",
        lambda *args, **kwargs: _DummyResponse(200, _make_tencent_payload(volume="0")),
    )
    quote = akshare_fetcher._get_stock_realtime_quote_tencent("601006")
    assert quote is not None
    assert quote.volume == 0


def test_tencent_realtime_volume_returns_none_when_amount_evidence_contradicts(
    monkeypatch, akshare_fetcher
):
    """两个候选都落入价格区间（区间过宽）且无换手率佐证 → 矛盾即 None。"""
    breaker = _DummyCircuitBreaker()
    monkeypatch.setattr("data_provider.akshare_fetcher.get_realtime_circuit_breaker", lambda: breaker)
    monkeypatch.setattr(
        "data_provider.akshare_fetcher.requests.get",
        lambda *args, **kwargs: _DummyResponse(
            200,
            _make_tencent_payload(
                price="100.00",
                volume="100000",
                amount_triplet="100.00/100000/10000000",
                amount_wan="",
                turnover_rate="",
                circ_mv_yi="",
                high="300.00",
                low="0.50",
            ),
        ),
    )
    quote = akshare_fetcher._get_stock_realtime_quote_tencent("601006")
    assert quote is not None
    assert quote.volume is None


def test_hot_stocks_uses_eastmoney_hot_ranking_when_available(monkeypatch, akshare_fetcher):
    fake_akshare = SimpleNamespace()
    monkeypatch.setitem(sys.modules, "akshare", fake_akshare)
    monkeypatch.setattr(
        akshare_fetcher,
        "_get_eastmoney_hot_stocks",
        lambda _ak, n: [
            {
                "rank": 1,
                "code": "SZ000066",
                "name": "中国长城",
                "price": 21.8,
                "change_pct": 9.99,
                "source": "东方财富人气榜",
            }
        ],
    )

    result = akshare_fetcher.get_hot_stocks(5)

    assert result[0]["source"] == "东方财富人气榜"
    assert result[0]["name"] == "中国长城"



def test_limit_up_pool_zero_pads_first_seal_times_before_sorting(monkeypatch, akshare_fetcher):
    df = pd.DataFrame(
        [
            {
                "代码": "000002",
                "名称": "午后股",
                "涨跌幅": 10.0,
                "最新价": 12.3,
                "成交额": 1,
                "换手率": 2,
                "封板资金": 3,
                "首次封板时间": 141354,
                "最后封板时间": 141500,
                "炸板次数": 0,
                "涨停统计": "1/1",
                "连板数": 1,
                "所属行业": "地产",
            },
            {
                "代码": "000001",
                "名称": "竞价股",
                "涨跌幅": 10.0,
                "最新价": 10.0,
                "成交额": 1,
                "换手率": 2,
                "封板资金": 3,
                "首次封板时间": 92500,
                "最后封板时间": 93000,
                "炸板次数": 0,
                "涨停统计": "1/1",
                "连板数": 1,
                "所属行业": "计算机",
            },
            {
                "代码": "000003",
                "名称": "早盘股",
                "涨跌幅": 10.0,
                "最新价": 11.0,
                "成交额": 1,
                "换手率": 2,
                "封板资金": 3,
                "首次封板时间": 101500,
                "最后封板时间": 102000,
                "炸板次数": 0,
                "涨停统计": "1/1",
                "连板数": 1,
                "所属行业": "电子",
            },
        ]
    )
    fake_akshare = SimpleNamespace(stock_zt_pool_em=lambda date: df)
    monkeypatch.setitem(sys.modules, "akshare", fake_akshare)

    result = akshare_fetcher.get_limit_up_pool(date="20260511", n=3)

    assert [row["code"] for row in result] == ["000001", "000003", "000002"]
    assert result[0]["first_limit_time"] == "092500"
    assert result[0]["last_limit_time"] == "093000"


def test_hot_stocks_falls_back_to_hot_up_when_popularity_empty(monkeypatch, akshare_fetcher):
    call_order = []

    def _eastmoney(_ak, _n):
        call_order.append("eastmoney_hot")
        return None

    def _up(_ak, _n):
        call_order.append("eastmoney_hot_up")
        return [
            {
                "rank": 1,
                "code": "600004",
                "name": "华夏银行",
                "price": 7.21,
                "change_pct": 1.2,
                "source": "东方财富飙升榜",
            }
        ]

    monkeypatch.setattr(akshare_fetcher, "_get_eastmoney_hot_stocks", _eastmoney)
    monkeypatch.setattr(akshare_fetcher, "_get_eastmoney_hot_up_stocks", _up)

    result = akshare_fetcher.get_hot_stocks(5)

    # 雪球关注榜兜底已随 issue #46 退役；人气榜为空时只回退飙升榜
    assert call_order == ["eastmoney_hot", "eastmoney_hot_up"]
    assert result[0]["source"] == "东方财富飙升榜"
