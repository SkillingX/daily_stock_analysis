# -*- coding: utf-8 -*-
"""Watchlist API regressions for stock-code variant matching.

自选突变经 SystemConfigService.mutate_stock_list 共享入口（与候选晋升
同一写契约）；本回归用真实服务加临时 .env 验证端点层的等价变体匹配，
以及 effective 值解析（saved-first + 运行时环境回退）与 GET 的语义一致。
"""

import os
import tempfile
from pathlib import Path
from unittest.mock import patch

from api.v1.endpoints.stocks import (
    _read_watchlist_codes,
    add_to_watchlist,
    remove_from_watchlist,
)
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

    def watchlist(self) -> list:
        return list(_read_watchlist_codes(self.service))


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


class _RuntimeEnvStore:
    """私有空白 .env（无 STOCK_LIST 键）+ 进程环境注入列表的部署形态
    （Docker env_file / --env-file 只进进程环境，不产生 .env 文件）。"""

    def __init__(self, env_file_content: str, runtime_stock_list: str) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.env_path = Path(self._tmp.name) / ".env"
        self.env_path.write_text(env_file_content, encoding="utf-8")
        self._env_patch = patch.dict(os.environ, {"STOCK_LIST": runtime_stock_list})
        self._env_patch.start()
        self.manager = ConfigManager(env_path=self.env_path)
        self.service = SystemConfigService(manager=self.manager)

    def cleanup(self) -> None:
        self._env_patch.stop()
        self._tmp.cleanup()

    def stock_list(self) -> str:
        return self.manager.read_config_map().get("STOCK_LIST", "")

    def watchlist(self) -> list:
        return list(_read_watchlist_codes(self.service))


def test_remove_acting_on_runtime_injected_list_no_longer_silently_noops() -> None:
    """协调者隔离 FastAPI 反例：GET 经运行时回退看到注入列表，remove 必须作用
    在同一列表上并物化落盘——修复前 remove 基于空 .env 报 200 但列表不变。"""
    store = _RuntimeEnvStore("OTHER_KEY=x\n", "600519,000001")
    try:
        assert store.watchlist() == ["600519", "000001"]

        response = remove_from_watchlist(
            WatchlistRequest(stock_code="000001"),
            service=store.service,
        )

        assert response.stock_codes == ["600519"]
        assert store.watchlist() == ["600519"]
        assert store.stock_list() == "600519"
    finally:
        store.cleanup()


def test_add_merges_into_runtime_injected_list_instead_of_replacing_it() -> None:
    """修复前 add 把存储列表整体替换为只含新码，运行时注入的存量丢失。"""
    store = _RuntimeEnvStore("OTHER_KEY=x\n", "600519,000001")
    try:
        response = add_to_watchlist(
            WatchlistRequest(stock_code="600000"),
            service=store.service,
        )

        assert response.stock_codes == ["600519", "000001", "600000"]
        assert store.stock_list() == "600519,000001,600000"
    finally:
        store.cleanup()


def test_runtime_injected_code_reports_duplicate_on_add() -> None:
    store = _RuntimeEnvStore("OTHER_KEY=x\n", "600519,000001")
    try:
        response = add_to_watchlist(
            WatchlistRequest(stock_code="000001"),
            service=store.service,
        )

        assert response.stock_codes == ["600519", "000001"]
        # 无变化不触发写入：文件保持原样（仅 OTHER_KEY），未物化列表。
        assert store.stock_list() == ""
        assert store.env_path.read_text(encoding="utf-8") == "OTHER_KEY=x\n"
    finally:
        store.cleanup()


def test_explicit_saved_empty_list_overrides_runtime_injection() -> None:
    """显式保存的空列表覆盖运行时注入：add 从空列表出发，不继承环境存量。"""
    store = _RuntimeEnvStore("STOCK_LIST=\n", "600519,000001")
    try:
        assert store.watchlist() == []

        response = add_to_watchlist(
            WatchlistRequest(stock_code="600000"),
            service=store.service,
        )

        assert response.stock_codes == ["600000"]
        assert store.stock_list() == "600000"
    finally:
        store.cleanup()
