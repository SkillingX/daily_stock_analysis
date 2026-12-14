# -*- coding: utf-8 -*-
"""
ANSPIRE_API_KEYS 兼容读取回归。

Anspire Search 渠道已停用（issue #47），适配器实现已随 issue #132 删除。该 Key 现在
只供 Anspire 大模型网关使用，旧的逗号分隔多 Key 读取语义保持不变。
"""

import os
import unittest
from unittest.mock import patch

from src.config import Config
from src.search_service import reset_search_service


class TestAnspireConfigLoading(unittest.TestCase):
    """Test ANSPIRE_API_KEYS compatibility loading from environment variables."""

    def setUp(self):
        """保存并清除环境变量，重置 Config 与搜索服务单例。"""
        self._original_anspire_keys = os.environ.get('ANSPIRE_API_KEYS')

        if 'ANSPIRE_API_KEYS' in os.environ:
            del os.environ['ANSPIRE_API_KEYS']

        Config._Config__instance = None
        reset_search_service()

    def tearDown(self):
        """恢复原始环境变量与单例。"""
        if self._original_anspire_keys is not None:
            os.environ['ANSPIRE_API_KEYS'] = self._original_anspire_keys
        elif 'ANSPIRE_API_KEYS' in os.environ:
            del os.environ['ANSPIRE_API_KEYS']

        Config._Config__instance = None
        reset_search_service()

    def test_anspire_keys_loaded_from_env(self):
        """Test that ANSPIRE_API_KEYS is correctly parsed from environment."""
        with patch.dict(os.environ, {'ANSPIRE_API_KEYS': 'key1,key2,key3'}):
            config = Config._load_from_env()

            self.assertEqual(len(config.anspire_api_keys), 3)
            self.assertIn('key1', config.anspire_api_keys)
            self.assertIn('key2', config.anspire_api_keys)
            self.assertIn('key3', config.anspire_api_keys)

    def test_anspire_keys_single_key(self):
        """Test single API Key parsing."""
        with patch.dict(os.environ, {'ANSPIRE_API_KEYS': 'single_key_test'}):
            config = Config._load_from_env()

            self.assertEqual(len(config.anspire_api_keys), 1)
            self.assertEqual(config.anspire_api_keys[0], 'single_key_test')

    def test_anspire_keys_empty_env(self):
        """Test empty environment variable handling."""
        with patch.dict(os.environ, {'ANSPIRE_API_KEYS': ''}):
            config = Config._load_from_env()

            self.assertEqual(len(config.anspire_api_keys), 0)

    def test_anspire_keys_whitespace_handling(self):
        """Test whitespace trimming in API Keys."""
        with patch.dict(os.environ, {'ANSPIRE_API_KEYS': ' key1 , key2 , key3 '}):
            config = Config._load_from_env()

            self.assertEqual(len(config.anspire_api_keys), 3)
            self.assertEqual(config.anspire_api_keys, ['key1', 'key2', 'key3'])


if __name__ == "__main__":
    unittest.main()
