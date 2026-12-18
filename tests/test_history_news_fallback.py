# -*- coding: utf-8 -*-
"""Tests for history fallback published_date hard filtering (Issue #697).

issue #175 复审后，抓取/发布日期窗口条件都在存储查询（
``get_news_intel_in_window``）的 SQL 选择前生效；本文件固化 service 传给
存储边界的窗口参数契约（报告锚点 ±6h 抓取、锚点日历发布窗、不按 now 截断）。
"""

import unittest
from datetime import datetime, time, timedelta
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

from src.services.history_service import HistoryService


class HistoryNewsFallbackTestCase(unittest.TestCase):
    def test_fallback_passes_report_anchored_window_to_storage(self) -> None:
        now = datetime.now()
        analysis = SimpleNamespace(code="600519", created_at=now)

        mock_db = MagicMock()
        mock_db.get_analysis_history.return_value = [analysis]
        window_rows = [SimpleNamespace(title="fresh", fetched_at=now, published_date=now)]
        mock_db.get_news_intel_in_window.return_value = window_rows

        svc = HistoryService(db_manager=mock_db)
        fake_cfg = SimpleNamespace(news_max_age_days=3, news_strategy_profile="short")
        with patch("src.services.history_service.get_config", return_value=fake_cfg):
            result = svc._fallback_news_by_analysis_context("q-1", limit=20)

        self.assertEqual([item.title for item in result], ["fresh"])
        mock_db.get_news_intel_in_window.assert_called_once()
        call_args = mock_db.get_news_intel_in_window.call_args
        self.assertEqual(call_args.args[0], "600519")
        kwargs = call_args.kwargs
        # 抓取窗口锚定报告 ±6h（SQL 内过滤，窗外行不占 limit 名额）
        self.assertEqual(kwargs["fetched_start"], now - timedelta(hours=6))
        self.assertEqual(kwargs["fetched_end"], now + timedelta(hours=6))
        # 发布窗口锚定报告日历（anchor-2 至 anchor+1，含；上界排他）
        self.assertEqual(kwargs["published_start"], datetime.combine(now - timedelta(days=2), time.min))
        self.assertEqual(kwargs["published_end"], datetime.combine(now + timedelta(days=2), time.min))
        self.assertEqual(kwargs["limit"], 100)

    def test_fallback_window_anchor_is_analysis_date_not_now(self) -> None:
        """报告距 now 很久时窗口仍锚定报告日历，不被 now 截断。"""
        analysis_time = datetime.now() - timedelta(days=40)
        analysis = SimpleNamespace(code="600519", created_at=analysis_time)

        mock_db = MagicMock()
        mock_db.get_analysis_history.return_value = [analysis]
        mock_db.get_news_intel_in_window.return_value = [
            SimpleNamespace(title="valid", fetched_at=analysis_time, published_date=analysis_time)
        ]

        svc = HistoryService(db_manager=mock_db)
        fake_cfg = SimpleNamespace(news_max_age_days=3, news_strategy_profile="short")
        with patch("src.services.history_service.get_config", return_value=fake_cfg):
            result = svc._fallback_news_by_analysis_context("q-1", limit=20)

        self.assertEqual([item.title for item in result], ["valid"])
        kwargs = mock_db.get_news_intel_in_window.call_args.kwargs
        self.assertEqual(kwargs["fetched_start"], analysis_time - timedelta(hours=6))
        self.assertEqual(kwargs["fetched_end"], analysis_time + timedelta(hours=6))
        self.assertEqual(
            kwargs["published_start"],
            datetime.combine(analysis_time - timedelta(days=2), time.min),
        )
        self.assertEqual(
            kwargs["published_end"],
            datetime.combine(analysis_time + timedelta(days=2), time.min),
        )


if __name__ == "__main__":
    unittest.main()
