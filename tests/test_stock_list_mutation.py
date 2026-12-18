# -*- coding: utf-8 -*-
"""STOCK_LIST 幂等合并突变的共享入口契约。

watchlist add/remove 与选股晋升共用同一突变入口：列表与 config_version
绑定同一次快照读（基准列表取与设置 GET 相同的 effective 解析：
saved-first + 运行时环境回退），写入经 manager 锁内 CAS；版本冲突时以
最新快照重读合并重试——与 settings 编辑并发时，两个被接受的编辑都保留。
"""

import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from src.core.config_manager import ConfigConflictError, ConfigManager
from src.services.system_config_service import SystemConfigService, watchlist_match_key


class MutateStockListTestCase(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.env_path = Path(self._tmp.name) / ".env"
        self.env_path.write_text("STOCK_LIST=600519,600036\n", encoding="utf-8")
        self.manager = ConfigManager(env_path=self.env_path)
        self.service = SystemConfigService(manager=self.manager)

    def tearDown(self) -> None:
        self._tmp.cleanup()

    def _stock_list(self) -> str:
        return self.manager.read_config_map().get("STOCK_LIST", "")

    def _rewrite_env_file(self, content: str) -> None:
        self.env_path.write_text(content, encoding="utf-8")

    def test_add_appends_original_form_and_reports_duplicates(self) -> None:
        """新码按原始输入形态追加；等价变体命中既有码计 duplicate。"""
        result = self.service.mutate_stock_list(add=["600001", "HK00700", "SH600519"])
        self.assertEqual(["600519", "600036", "600001", "HK00700"], result.final_codes)
        self.assertEqual(("600001", "HK00700"), result.added)
        self.assertEqual(("SH600519",), result.duplicates)
        self.assertEqual(
            "600519,600036,600001,HK00700", self._stock_list()
        )

    def test_add_alias_match_is_case_insensitive_for_us_tickers(self) -> None:
        result = self.service.mutate_stock_list(add=["AAPL"])
        self.assertEqual(["600519", "600036", "AAPL"], result.final_codes)
        result2 = self.service.mutate_stock_list(add=["aapl"])
        self.assertEqual([], list(result2.added))
        self.assertEqual(("aapl",), result2.duplicates)
        self.assertEqual(3, len(result2.final_codes))

    def test_remove_deletes_alias_matched_code_and_reports_not_present(self) -> None:
        result = self.service.mutate_stock_list(remove=["SH600519", "999999"])
        self.assertEqual(["600036"], result.final_codes)
        self.assertEqual(("SH600519",), result.removed)
        self.assertEqual(("999999",), result.not_present)

    def test_add_and_remove_combined(self) -> None:
        result = self.service.mutate_stock_list(add=["600001"], remove=["600036"])
        self.assertEqual(["600519", "600001"], result.final_codes)

    def test_runtime_injected_list_is_the_mutation_baseline(self) -> None:
        """STOCK_LIST 未持久化时以运行时注入列表为基准（与 GET 一致）：
        add 合并而非把存储列表整体替换成只含新码。"""
        self._rewrite_env_file("OTHER_KEY=x\n")
        with patch.dict(os.environ, {"STOCK_LIST": "600519,000001"}):
            result = self.service.mutate_stock_list(add=["600000"])
        self.assertEqual(["600519", "000001", "600000"], result.final_codes)
        self.assertEqual(("600000",), result.added)
        # effective 列表随写入物化到 .env，后续读取不再依赖进程环境。
        self.assertEqual("600519,000001,600000", self._stock_list())

    def test_remove_acts_on_runtime_injected_list(self) -> None:
        """remove 基于同一 effective 列表：删除注入码并落盘剩余列表。"""
        self._rewrite_env_file("OTHER_KEY=x\n")
        with patch.dict(os.environ, {"STOCK_LIST": "600519,000001"}):
            result = self.service.mutate_stock_list(remove=["000001"])
        self.assertEqual(["600519"], result.final_codes)
        self.assertEqual(("000001",), result.removed)
        self.assertEqual("600519", self._stock_list())

    def test_explicit_saved_empty_list_overrides_runtime_injection(self) -> None:
        """显式保存的空列表覆盖运行时注入：add 从空列表出发。"""
        self._rewrite_env_file("STOCK_LIST=\n")
        with patch.dict(os.environ, {"STOCK_LIST": "600519,000001"}):
            result = self.service.mutate_stock_list(add=["600000"])
        self.assertEqual(["600000"], result.final_codes)
        self.assertEqual("600000", self._stock_list())

    def test_conflict_retries_merge_with_latest_snapshot(self) -> None:
        """写入被并发 settings 编辑抢先时，重读最新快照合并追加。"""
        original_update = SystemConfigService.update
        first_attempt = {"done": False}

        def racing_update(service, *args, **kwargs):
            # 仅在首次突变调用上模拟并发 settings 编辑抢先落盘。
            if not first_attempt["done"]:
                first_attempt["done"] = True
                items = kwargs.get("items", [])
                if any(i.get("key") == "STOCK_LIST" for i in items):
                    rival = ConfigManager(env_path=self.env_path)
                    version = rival.get_config_version()
                    rival.apply_updates(
                        [("STOCK_LIST", "600519,300750")],
                        sensitive_keys=set(),
                        mask_token="******",
                        expected_version=version,
                    )
            return original_update(service, *args, **kwargs)

        SystemConfigService.update = racing_update
        try:
            result = self.service.mutate_stock_list(add=["600001"])
        finally:
            SystemConfigService.update = original_update

        self.assertEqual(["600519", "300750", "600001"], result.final_codes)
        self.assertEqual(("600001",), result.added)
        self.assertEqual("600519,300750,600001", self._stock_list())

    def test_conflict_exhausts_attempts_and_raises(self) -> None:
        """持续冲突时按重试上限失败，明确抛冲突而不是静默丢编辑。"""
        original_update = SystemConfigService.update
        rival_writes = {"count": 0}

        def always_conflicting_update(service, *args, **kwargs):
            items = kwargs.get("items", [])
            if any(i.get("key") == "STOCK_LIST" for i in items):
                rival = ConfigManager(env_path=self.env_path)
                rival.apply_updates(
                    [("OTHER_KEY", str(rival_writes["count"]))],
                    sensitive_keys=set(),
                    mask_token="******",
                    expected_version=rival.get_config_version(),
                )
                rival_writes["count"] += 1
            return original_update(service, *args, **kwargs)

        SystemConfigService.update = always_conflicting_update
        try:
            with self.assertRaises(ConfigConflictError):
                self.service.mutate_stock_list(add=["600001"], max_attempts=3)
        finally:
            SystemConfigService.update = original_update
        self.assertGreaterEqual(rival_writes["count"], 3)

    def test_watchlist_match_key_forms(self) -> None:
        self.assertEqual("600519", watchlist_match_key("600519"))
        self.assertEqual("600519", watchlist_match_key("SH600519"))
        self.assertEqual("600519", watchlist_match_key("600519.SH"))
        self.assertEqual("HK00700", watchlist_match_key("HK00700"))
        self.assertEqual("HK00700", watchlist_match_key("00700"))
        self.assertEqual("AAPL", watchlist_match_key("aapl"))


if __name__ == "__main__":
    unittest.main()
