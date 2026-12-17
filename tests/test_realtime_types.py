# -*- coding: utf-8 -*-
"""Concurrency regression tests for realtime circuit-breaker state."""

import threading
import time
import unittest

from datetime import datetime
from zoneinfo import ZoneInfo

from data_provider.realtime_types import (
    CircuitBreaker,
    RealtimeSource,
    UnifiedRealtimeQuote,
    tencent_provider_volume_ratio,
)


class UnifiedRealtimeQuoteMetadataTestCase(unittest.TestCase):
    def test_metadata_defaults_are_filtered_from_to_dict(self):
        quote = UnifiedRealtimeQuote(code="600519", source=RealtimeSource.AKSHARE_EM)

        data = quote.to_dict()

        self.assertEqual(data["code"], "600519")
        self.assertEqual(data["source"], "akshare_em")
        self.assertNotIn("fetched_at", data)
        self.assertNotIn("provider_timestamp", data)
        self.assertNotIn("is_stale", data)
        self.assertNotIn("stale_seconds", data)
        self.assertNotIn("fallback_from", data)

    def test_metadata_is_included_when_present(self):
        quote = UnifiedRealtimeQuote(
            code="600519",
            source=RealtimeSource.TENCENT,
            price=1688.0,
            fetched_at="2026-05-31T10:00:05+00:00",
            provider_timestamp="2026-05-31T10:00:00+00:00",
            is_stale=False,
            stale_seconds=5,
            fallback_from="efinance",
        )

        data = quote.to_dict()

        self.assertEqual(data["fetched_at"], "2026-05-31T10:00:05+00:00")
        self.assertEqual(data["provider_timestamp"], "2026-05-31T10:00:00+00:00")
        self.assertIs(data["is_stale"], False)
        self.assertEqual(data["stale_seconds"], 5)
        self.assertEqual(data["fallback_from"], "efinance")


class CircuitBreakerConcurrencyTestCase(unittest.TestCase):
    def test_half_open_allows_only_one_concurrent_probe(self):
        breaker = CircuitBreaker(
            failure_threshold=1,
            cooldown_seconds=0.01,
            half_open_max_calls=1,
        )
        breaker.record_failure("akshare_em", "boom")
        time.sleep(0.02)

        barrier = threading.Barrier(2)
        allowed = []
        errors = []

        def worker():
            try:
                barrier.wait(timeout=1)
                allowed.append(breaker.is_available("akshare_em"))
            except Exception as exc:  # pragma: no cover - thread collection
                errors.append(exc)

        threads = [threading.Thread(target=worker) for _ in range(2)]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join(timeout=2)

        self.assertEqual(errors, [])
        self.assertCountEqual(allowed, [True, False])
        self.assertEqual(breaker.get_status()["akshare_em"], CircuitBreaker.HALF_OPEN)

    def test_concurrent_record_updates_keep_state_consistent(self):
        breaker = CircuitBreaker(
            failure_threshold=3,
            cooldown_seconds=60.0,
            half_open_max_calls=1,
        )
        barrier = threading.Barrier(4)
        errors = []

        def record_success():
            try:
                barrier.wait(timeout=1)
                for _ in range(100):
                    breaker.record_success("tushare")
            except Exception as exc:  # pragma: no cover - thread collection
                errors.append(exc)

        def record_failure():
            try:
                barrier.wait(timeout=1)
                for _ in range(100):
                    breaker.record_failure("tushare", "network")
            except Exception as exc:  # pragma: no cover - thread collection
                errors.append(exc)

        threads = [
            threading.Thread(target=record_success),
            threading.Thread(target=record_success),
            threading.Thread(target=record_failure),
            threading.Thread(target=record_failure),
        ]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join(timeout=2)

        self.assertEqual(errors, [])
        state = breaker._states["tushare"]
        self.assertIn(state["state"], {CircuitBreaker.CLOSED, CircuitBreaker.OPEN, CircuitBreaker.HALF_OPEN})
        self.assertGreaterEqual(state["failures"], 0)
        self.assertGreaterEqual(state["half_open_calls"], 0)

    def test_half_open_not_stuck_after_inconclusive_probe(self):
        """Regression: a probe that returns None (no record_success/record_failure)
        must not permanently block the source in HALF_OPEN."""
        breaker = CircuitBreaker(
            failure_threshold=1,
            cooldown_seconds=0.01,
            half_open_max_calls=1,
        )
        # Trip the breaker
        breaker.record_failure("src", "boom")
        time.sleep(0.02)

        # Probe goes through (OPEN -> HALF_OPEN -> slot consumed)
        self.assertTrue(breaker.is_available("src"))
        self.assertEqual(breaker.get_status()["src"], CircuitBreaker.HALF_OPEN)

        # Simulate ambiguous None result via record_inconclusive
        breaker.record_inconclusive("src")
        self.assertEqual(breaker.get_status()["src"], CircuitBreaker.OPEN)

        # After cooldown, source becomes available again
        time.sleep(0.02)
        self.assertTrue(breaker.is_available("src"))

    def test_half_open_self_heals_without_callback(self):
        """If neither record_success/record_failure/record_inconclusive is called,
        the HALF_OPEN state self-heals after another cooldown period."""
        breaker = CircuitBreaker(
            failure_threshold=1,
            cooldown_seconds=0.01,
            half_open_max_calls=1,
        )
        breaker.record_failure("src", "boom")
        time.sleep(0.02)

        # First probe consumes the slot
        self.assertTrue(breaker.is_available("src"))
        # Slot exhausted, blocked
        self.assertFalse(breaker.is_available("src"))

        # After cooldown, self-healing allows another probe
        time.sleep(0.02)
        self.assertTrue(breaker.is_available("src"))

    def test_record_inconclusive_noop_in_closed(self):
        """record_inconclusive must be a no-op when the breaker is CLOSED."""
        breaker = CircuitBreaker(failure_threshold=3, cooldown_seconds=60.0)
        breaker.record_success("src")
        breaker.record_inconclusive("src")
        self.assertEqual(breaker.get_status()["src"], CircuitBreaker.CLOSED)


if __name__ == "__main__":
    unittest.main()


class TestTencentProviderVolumeRatioProjection:
    """供应商量比投影：session 准入与 field_meta 逐字段记录（issue #169）。"""

    def _quote(self, source=RealtimeSource.TENCENT, provider_timestamp=None, volume_ratio=0.63, field_meta=None):
        return UnifiedRealtimeQuote(
            code="600408",
            source=source,
            price=3.8,
            volume=44_661_300,
            volume_ratio=volume_ratio,
            provider_timestamp=provider_timestamp,
            field_meta=field_meta or {},
        )

    def test_non_tencent_anchor_passes_ratio_through(self):
        quote = self._quote(
            source=RealtimeSource.EFINANCE, provider_timestamp=None
        )
        assert tencent_provider_volume_ratio(quote) == 0.63

    def test_tencent_anchor_requires_session_admission(self):
        clock = datetime(2026, 12, 17, 16, 0, tzinfo=ZoneInfo("Asia/Shanghai"))
        admitted = self._quote(provider_timestamp="2026-12-17T15:00:00+08:00")
        assert tencent_provider_volume_ratio(admitted, market_now=clock) == 0.63
        for stamp in (None, "2026-12-16T15:00:00+08:00", "2026-12-17T00:30:00+08:00"):
            assert tencent_provider_volume_ratio(
                self._quote(provider_timestamp=stamp), market_now=clock
            ) is None, stamp

    def test_field_meta_sina_supplement_to_tencent_anchor_is_preserved(self):
        # 新浪补充量比挂在 Tencent 锚上：出处由记录承载，不因锚 quote 时间误伤。
        quote = self._quote(
            provider_timestamp=None,
            field_meta={
                "volume_ratio": {
                    "field": "volume_ratio",
                    "value": 0.63,
                    "source": "akshare_sina",
                    "observed_at": "2026-12-17T09:40:00+08:00",
                    "selection_reason": "quote_supplement",
                }
            },
        )
        assert tencent_provider_volume_ratio(quote) == 0.63

    def test_field_meta_tencent_supplement_validated_by_own_timestamp(self):
        # Tencent 补充量比挂非 Tencent 价格锚上：记录优先，按记录自己的
        # observed_at 验证；合格保留、过期/无时间拒绝，绝不借锚时间。
        clock = datetime(2026, 12, 17, 16, 0, tzinfo=ZoneInfo("Asia/Shanghai"))

        def _efinance_anchor(record):
            return self._quote(
                source=RealtimeSource.EFINANCE,
                provider_timestamp=None,
                field_meta={"volume_ratio": record},
            )

        valid_record = {
            "field": "volume_ratio",
            "value": 0.63,
            "source": "tencent",
            "observed_at": "2026-12-17T15:00:00+08:00",
            "selection_reason": "quote_supplement",
        }
        assert (
            tencent_provider_volume_ratio(_efinance_anchor(valid_record), market_now=clock)
            == 0.63
        )

        stale_record = {**valid_record, "observed_at": "2026-12-16T15:00:00+08:00"}
        assert (
            tencent_provider_volume_ratio(_efinance_anchor(stale_record), market_now=clock)
            is None
        )

        undated_record = {**valid_record, "observed_at": None}
        assert (
            tencent_provider_volume_ratio(_efinance_anchor(undated_record), market_now=clock)
            is None
        )
