# -*- coding: utf-8 -*-
"""Watchlist API regressions for stock-code variant matching.

自选突变经 SystemConfigService.mutate_stock_list 共享入口（与候选晋升
同一写契约）；本回归用真实服务加临时 .env 验证端点层的等价变体匹配。
"""

import tempfile
from pathlib import Path

from api.v1.endpoints.stocks import add_to_watchlist, remove_from_watchlist
from api.v1.schemas.history import WatchlistRequest
from src.core.config_manager import ConfigManager
from src.services.system_config_service import SystemConfigService


class _EnvStore:
    def __init__(self, stock_list: str) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.env_path = Path(self._tmp.name) / ".env"
        self.env_path.write_text(f"STOCK_LIST={stock_list}\n", encoding="utf-8")
        self.service = SystemConfigService(
            manager=ConfigManager(env_path=self.env_path)
        )

    def cleanup(self) -> None:
        self._tmp.cleanup()

    def stock_list(self) -> str:
        return self.env_path.read_text(encoding="utf-8").strip()


def test_watchlist_add_deduplicates_raw_hk_code_against_prefixed_variant() -> None:
    store = _EnvStore("00700")

    response = add_to_watchlist(
        WatchlistRequest(stock_code="HK00700"),
        service=store.service,
    )

    assert response.stock_codes == ["00700"]
    assert store.stock_list() == "STOCK_LIST=00700"
    store.cleanup()


def test_watchlist_remove_deletes_raw_hk_code_from_prefixed_variant_request() -> None:
    store = _EnvStore("00700")

    response = remove_from_watchlist(
        WatchlistRequest(stock_code="HK00700"),
        service=store.service,
    )

    assert response.stock_codes == []
    assert store.stock_list() == "STOCK_LIST="
    store.cleanup()


def test_watchlist_matching_is_case_insensitive_for_us_tickers() -> None:
    store = _EnvStore("aapl")

    add_response = add_to_watchlist(
        WatchlistRequest(stock_code="AAPL"),
        service=store.service,
    )
    remove_response = remove_from_watchlist(
        WatchlistRequest(stock_code="AAPL"),
        service=store.service,
    )

    assert add_response.stock_codes == ["aapl"]
    assert remove_response.stock_codes == []
    assert store.stock_list() == "STOCK_LIST="
    store.cleanup()
