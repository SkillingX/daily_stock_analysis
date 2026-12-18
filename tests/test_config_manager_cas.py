# -*- coding: utf-8 -*-
"""ConfigManager 原子写入的乐观版本 CAS 契约。

修复的丢失更新窗口：调用方在 mutation lock 之外读取并比对版本，检查与
写入之间可被其他 writer 插队。CAS 必须在 manager 的锁内完成，才能保证
「旧版本写入要么整体生效，要么明确冲突」。
"""

import tempfile
import unittest
from pathlib import Path

from src.core.config_manager import ConfigConflictError, ConfigManager


def _write_env(path: Path, stock_list: str) -> None:
    path.write_text(f"STOCK_LIST={stock_list}\n", encoding="utf-8")


def _read_stock_list(manager: ConfigManager) -> str:
    return manager.read_config_map().get("STOCK_LIST", "")


class ApplyUpdatesExpectedVersionTestCase(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.env_path = Path(self._tmp.name) / ".env"
        _write_env(self.env_path, "600519,600036")
        self.manager = ConfigManager(env_path=self.env_path)

    def tearDown(self) -> None:
        self._tmp.cleanup()

    def test_stale_expected_version_conflicts_and_keeps_surviving_write(self) -> None:
        """版本过期时 CAS 拒绝写入，幸存的并发编辑不被覆盖。"""
        submitted_version = self.manager.get_config_version()
        # 模拟并发 writer 在检查与写入之间提交了新版本。
        _write_env(self.env_path, "600519,300750")

        with self.assertRaises(ConfigConflictError) as ctx:
            self.manager.apply_updates(
                [("STOCK_LIST", "600519,600036,600001")],
                sensitive_keys=set(),
                mask_token="******",
                expected_version=submitted_version,
            )
        self.assertEqual(_read_stock_list(self.manager), "600519,300750")
        self.assertNotEqual(ctx.exception.current_version, submitted_version)

    def test_matching_expected_version_applies_atomically(self) -> None:
        submitted_version = self.manager.get_config_version()
        _, _, new_version = self.manager.apply_updates(
            [("STOCK_LIST", "600519,600036,600001")],
            sensitive_keys=set(),
            mask_token="******",
            expected_version=submitted_version,
        )
        self.assertEqual(_read_stock_list(self.manager), "600519,600036,600001")
        self.assertNotEqual(new_version, submitted_version)

    def test_missing_expected_version_keeps_legacy_unconditional_behavior(self) -> None:
        """未提供 expected_version 的既有调用保持无条件写入语义。"""
        self.manager.apply_updates(
            [("STOCK_LIST", "600519,600036,600001")],
            sensitive_keys=set(),
            mask_token="******",
        )
        self.assertEqual(_read_stock_list(self.manager), "600519,600036,600001")

    def test_conflict_error_carries_current_version(self) -> None:
        exc = ConfigConflictError(current_version="v-current")
        self.assertEqual(exc.current_version, "v-current")


if __name__ == "__main__":
    unittest.main()
