# -*- coding: utf-8 -*-
"""内置选股模型重排（#187）：合法排列校验、fail-closed 回退、统一原生渠
道用量与持久化采用序。

验收边界（issue #187 / 规格「模型重排」）：
- 重排只作用于硬过滤与风险约束后的同轮候选（当前 pinned 策略无已启用
  硬风险否决谓词，RISK_VETO_HIGH=False 仅为参数披露；全部硬过滤与软风
  险/组合叠加在规则轮先于 prompt 完成）；
- 模型给出的排序必须是该候选集的精确排列——未知码、重复码、漏报、畸
  形或截断（含合法 JSON 但 finish_reason=length/content_filter）一律拒
  绝并保留同轮规则顺序；
- 超时、名额耗尽与供应商失败回退到原规则序并披露准确原因，不做第二次
  规则运行；
- 仅经原生传输（LLM_NATIVE_TRANSPORT=native 的已验证形态）发送；路由
  不可用时同轮规则结果 + 原因，不新增 LiteLLM 回退路径；
- 请求沿统一并发名额与逐笔审计（entry=screen_rerank），供应商显式零用
  量与缺报用量保持区分；
- 实际采用的排序持久化；历史读回恢复存储顺序且不再触发模型请求；重启
  复算在确定性规则重放后按存储采用序恢复，全程零模型调用。
"""

from __future__ import annotations

import json
import functools
import tempfile
import threading
import unittest
from datetime import datetime
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple
from unittest.mock import patch
from zoneinfo import ZoneInfo

import pandas as pd

from src.llm.attempt import (
    ENTRY_SCREEN_RERANK,
    STATUS_TRUNCATED,
    ModelAttempt,
)
from src.storage import DatabaseManager
from src.services.screening import rerank as screening_rerank
from src.services.screening import service as screening_service
from src.services.screening.contract import BuiltinScreeningRunResultPayload

_FROZEN_SESSION = {
    "fetched_at": datetime(2026, 12, 18, 10, 31, 0, tzinfo=ZoneInfo("Asia/Shanghai"))
}


def _raw_fixture_rows() -> List[Dict[str, Any]]:
    """东财 clist 原始形状行（与既有服务测试同源的最小合法集）。"""
    rows: List[Dict[str, Any]] = []
    for index, code in enumerate(("600000", "000001", "600036")):
        rows.append(
            {
                "f12": code,
                "f13": 1 if code.startswith("6") else 0,
                "f14": f"样本股份{index}",
                "f2": 9.0 + index,
                "f3": 0.6,
                "f6": 300_000_000.0 + index * 100_000_000.0,
                "f8": 0.9,
                "f10": 1.1,
                "f20": 28_000_000_000.0,
                "f21": 26_000_000_000.0,
                "f23": 0.5 + index * 0.1,
                "f100": "银行",
                "f115": 6.0,
                "f124": 1797561000,
            }
        )
    return rows


def _ok_attempt() -> ModelAttempt:
    attempt = ModelAttempt(entry=ENTRY_SCREEN_RERANK, target_model="test-model")
    attempt.status = "ok"
    attempt.finish_reason = "stop"
    attempt.wire_model = "openai/test-model"
    return attempt


def _truncated_attempt(finish_reason: str) -> ModelAttempt:
    attempt = _ok_attempt()
    attempt.status = STATUS_TRUNCATED
    attempt.finish_reason = finish_reason
    return attempt


class ParseModelRankingTest(unittest.TestCase):
    """紧凑响应解析与精确排列校验（fail-closed 矩阵）。"""

    def setUp(self) -> None:
        self.codes: Tuple[str, ...] = ("600000", "000001", "600036")

    def _parse(self, content: str) -> screening_rerank.ParsedRanking:
        return screening_rerank.parse_model_ranking(content, valid_codes=self.codes)

    def test_valid_full_permutation_accepted(self) -> None:
        parsed = self._parse(
            json.dumps({"order": ["600036", "600000", "000001"], "summary": "动量优先"})
        )
        self.assertEqual(("600036", "600000", "000001"), parsed.order)
        self.assertEqual("动量优先", parsed.summary)

    def test_fenced_json_accepted(self) -> None:
        parsed = self._parse(
            "```json\n" + json.dumps({"order": ["000001", "600000", "600036"]}) + "\n```"
        )
        self.assertEqual(("000001", "600000", "600036"), parsed.order)

    def test_duplicate_rejected_even_at_full_count(self) -> None:
        # 表面满覆盖：数量恰好等于候选数，但重复码顶替了另一只候选。
        with self.assertRaises(screening_rerank.RerankRejected) as ctx:
            self._parse(json.dumps({"order": ["600000", "600000", "000001"]}))
        self.assertIn("重复", ctx.exception.reason)

    def test_unknown_code_rejected_even_at_full_count(self) -> None:
        # 表面满覆盖：数量恰好等于候选数，但含候选集之外的未知码。
        with self.assertRaises(screening_rerank.RerankRejected) as ctx:
            self._parse(json.dumps({"order": ["600000", "000001", "999999"]}))
        self.assertIn("未知", ctx.exception.reason)

    def test_missing_candidate_rejected(self) -> None:
        with self.assertRaises(screening_rerank.RerankRejected) as ctx:
            self._parse(json.dumps({"order": ["600000", "000001"]}))
        self.assertIn("漏报", ctx.exception.reason)

    def test_malformed_json_rejected(self) -> None:
        with self.assertRaises(screening_rerank.RerankRejected):
            self._parse('{"order": ["600000", "000001"')

    def test_malformed_shape_rejected(self) -> None:
        for bad in (
            '{"candidates": []}',
            '{"order": "600000"}',
            '{"order": [1, 2, 3]}',
            "[]",
        ):
            with self.subTest(bad=bad):
                with self.assertRaises(screening_rerank.RerankRejected):
                    self._parse(bad)

    def test_non_string_summary_rejected(self) -> None:
        with self.assertRaises(screening_rerank.RerankRejected):
            self._parse(json.dumps({"order": ["600000", "000001", "600036"], "summary": 7}))

    def test_oversized_summary_bounded_not_rejected(self) -> None:
        parsed = self._parse(
            json.dumps(
                {"order": ["600036", "000001", "600000"], "summary": "长" * 500}
            )
        )
        self.assertLessEqual(len(parsed.summary), screening_rerank.MAX_SUMMARY_CHARS)


class ApplyModelRerankTest(unittest.TestCase):
    """应用层回退矩阵：任何失败保留同轮规则序并披露准确原因。"""

    def setUp(self) -> None:
        from src.config import Config

        self.config = Config(screening_builtin_enabled=True, litellm_model="test-model")
        self.rule_result: Dict[str, Any] = {
            "engine": "builtin",
            "llm_ranked": False,
            "ranking_mode": "factor",
            "degradation": [],
            "candidates": [
                {
                    "rank": 1,
                    "code": "600000",
                    "screen_score": 80.0,
                    "final_score": 80.0,
                    "llm_ranked": False,
                },
                {
                    "rank": 2,
                    "code": "000001",
                    "screen_score": 70.0,
                    "final_score": 70.0,
                    "llm_ranked": False,
                },
                {
                    "rank": 3,
                    "code": "600036",
                    "screen_score": 60.0,
                    "final_score": 60.0,
                    "llm_ranked": False,
                },
            ],
            "candidate_count": 3,
            "funnel": [{"stage": "returned", "count_in": 3, "count_out": 3}],
        }

    def _apply(
        self,
        content: Optional[str],
        attempts: Optional[List[ModelAttempt]] = None,
    ) -> Dict[str, Any]:
        injected = list(attempts or [])

        def fake_send(_plan: object, _messages: object, **_kwargs: object) -> str:
            # 经真实 collector 路径注入（模拟 admission 创建 attempt 的事实）。
            current = screening_rerank.attempt_collector.get()
            if current is not None:
                current.extend(injected)
            return content or ""

        with patch.object(
            screening_rerank,
            "_resolve_rerank_plan",
            return_value=object(),
        ), patch.object(
            screening_rerank,
            "_send_rerank_content",
            side_effect=fake_send,
        ) as send:
            result = screening_rerank.apply_model_rerank(
                self.rule_result, config=self.config
            )
        send.assert_called_once()
        return result

    def test_applied_order_renumbered_scores_preserved(self) -> None:
        result = self._apply(
            json.dumps({"order": ["600036", "600000", "000001"], "summary": "依据"}),
            [_ok_attempt()],
        )
        self.assertEqual(
            ["600036", "600000", "000001"],
            [item["code"] for item in result["candidates"]],
        )
        self.assertEqual([1, 2, 3], [item["rank"] for item in result["candidates"]])
        # 排序改变，分数与既有字段不被改写（不发明分数）。
        self.assertEqual(60.0, result["candidates"][0]["screen_score"])
        self.assertEqual(60.0, result["candidates"][0]["final_score"])
        self.assertTrue(result["llm_ranked"])
        self.assertEqual("model", result["ranking_mode"])
        self.assertEqual("applied", result["rerank"]["status"])
        self.assertEqual("openai/test-model", result["rerank"]["model"])
        self.assertEqual(3, result["rerank"]["requested_count"])
        self.assertEqual("依据", result["rerank"]["summary"])
        # 漏斗与规则指标不动。
        self.assertEqual(
            [{"stage": "returned", "count_in": 3, "count_out": 3}], result["funnel"]
        )

    def test_duplicate_falls_back_with_reason(self) -> None:
        result = self._apply(
            json.dumps({"order": ["600000", "600000", "000001"]}), [_ok_attempt()]
        )
        self.assertEqual(
            ["600000", "000001", "600036"],
            [item["code"] for item in result["candidates"]],
        )
        self.assertFalse(result["llm_ranked"])
        self.assertEqual("factor", result["ranking_mode"])
        self.assertEqual("fallback_invalid_response", result["rerank"]["status"])
        self.assertIn("重复", result["rerank"]["reason"])
        self.assertTrue(result["degradation"])

    def test_truncated_finish_reason_rejected_with_valid_json(self) -> None:
        # 协调者反例：合法完整 JSON 但供应商标记 finish_reason=length。
        content = json.dumps({"order": ["600036", "600000", "000001"]})
        result = self._apply(content, [_truncated_attempt("length")])
        self.assertEqual(
            ["600000", "000001", "600036"],
            [item["code"] for item in result["candidates"]],
        )
        self.assertFalse(result["llm_ranked"])
        self.assertEqual("fallback_truncated", result["rerank"]["status"])

    def test_content_filter_rejected_with_valid_json(self) -> None:
        content = json.dumps({"order": ["600036", "600000", "000001"]})
        result = self._apply(content, [_truncated_attempt("content_filter")])
        self.assertFalse(result["llm_ranked"])
        self.assertEqual("fallback_truncated", result["rerank"]["status"])

    def test_backup_deployment_success_reports_both_attempt_evidences(self) -> None:
        # 协调者反例：首个部署 503（供应商报 known 5 tokens）后备用部署成
        # 功（known 18）。同一逻辑运行的两条物理尝试与其审计行 id 都进
        # rerank.attempts；不重复记账。
        failed = _ok_attempt()
        failed.status = "provider_error"
        failed.outbound = True
        failed.wire_model = "openai/primary-model"
        failed.usage_presence = "provided"
        failed.usage_provided = {"prompt_tokens": 3, "completion_tokens": 2, "total_tokens": 5}
        failed.usage_record_id = 101
        winner = _ok_attempt()
        winner.wire_model = "openai/backup-model"
        winner.usage_presence = "provided"
        winner.usage_provided = {"prompt_tokens": 10, "completion_tokens": 8, "total_tokens": 18}
        winner.usage_record_id = 102
        result = self._apply(
            json.dumps({"order": ["600036", "000001", "600000"]}),
            [failed, winner],
        )
        self.assertTrue(result["llm_ranked"])
        evidence = result["rerank"]["attempts"]
        self.assertEqual(2, len(evidence))
        self.assertEqual("provider_error", evidence[0]["status"])
        self.assertEqual(101, evidence[0]["usage_record_id"])
        self.assertTrue(evidence[0]["usage_known"])
        self.assertEqual("openai/backup-model", evidence[1]["wire_model"])
        self.assertEqual(102, evidence[1]["usage_record_id"])
        self.assertEqual("openai/backup-model", result["rerank"]["model"])

    def test_queue_timeout_keeps_zero_outbound_attempt_evidence(self) -> None:
        # 排队超时：无出站、无用量行，但证据如实反映未出站的尝试
        # （attempt 在 admission 创建、超时在其后抛出——与真实时序一致）。
        queued = _ok_attempt()
        queued.status = "queue_timeout"
        queued.outbound = False
        queued.usage_presence = "unset"
        queued.usage_record_id = None

        def fake_send(_plan: object, _messages: object, **_kwargs: object) -> str:
            current = screening_rerank.attempt_collector.get()
            if current is not None:
                current.append(queued)
            raise TimeoutError("budget exhausted")

        with patch.object(
            screening_rerank, "_resolve_rerank_plan", return_value=object()
        ), patch.object(
            screening_rerank,
            "_send_rerank_content",
            side_effect=fake_send,
        ):
            result = screening_rerank.apply_model_rerank(
                self.rule_result, config=self.config
            )
        self.assertEqual("fallback_timeout", result["rerank"]["status"])
        evidence = result["rerank"]["attempts"]
        self.assertEqual(1, len(evidence))
        self.assertFalse(evidence[0]["outbound"])
        self.assertEqual("queue_timeout", evidence[0]["status"])
        self.assertIsNone(evidence[0]["usage_record_id"])
        self.assertIsNone(evidence[0]["usage_known"])

    def test_timeout_exception_falls_back(self) -> None:
        with patch.object(
            screening_rerank, "_resolve_rerank_plan", return_value=object()
        ), patch.object(
            screening_rerank,
            "_send_rerank_content",
            side_effect=TimeoutError("budget exhausted"),
        ):
            result = screening_rerank.apply_model_rerank(
                self.rule_result, config=self.config
            )
        self.assertEqual(
            ["600000", "000001", "600036"],
            [item["code"] for item in result["candidates"]],
        )
        self.assertEqual("fallback_timeout", result["rerank"]["status"])
        self.assertFalse(result["llm_ranked"])

    def test_provider_error_falls_back(self) -> None:
        with patch.object(
            screening_rerank, "_resolve_rerank_plan", return_value=object()
        ), patch.object(
            screening_rerank,
            "_send_rerank_content",
            side_effect=RuntimeError("connection refused"),
        ):
            result = screening_rerank.apply_model_rerank(
                self.rule_result, config=self.config
            )
        self.assertEqual("fallback_provider_error", result["rerank"]["status"])
        self.assertEqual(
            ["600000", "000001", "600036"],
            [item["code"] for item in result["candidates"]],
        )

    def test_no_native_route_reports_unavailable_and_never_sends(self) -> None:
        # 原生路由不可用（未启用 native / 形态不接管）：同轮规则结果 + 原因，
        # 无任何第二传输路径。
        self.config.llm_native_transport = ""
        with patch.object(
            screening_rerank, "_send_rerank_content"
        ) as send:
            result = screening_rerank.apply_model_rerank(
                self.rule_result, config=self.config
            )
        send.assert_not_called()
        self.assertEqual("unavailable", result["rerank"]["status"])
        self.assertIn("native", result["rerank"]["reason"])
        self.assertFalse(result["llm_ranked"])

    def test_empty_pool_reports_no_candidates_and_never_sends(self) -> None:
        self.rule_result["candidates"] = []
        with patch.object(
            screening_rerank, "_send_rerank_content"
        ) as send:
            result = screening_rerank.apply_model_rerank(
                self.rule_result, config=self.config
            )
        send.assert_not_called()
        self.assertEqual("no_candidates", result["rerank"]["status"])

    def test_fallback_keeps_original_candidate_objects(self) -> None:
        # 回退不得重跑规则或改写既有候选对象。
        original = [dict(item) for item in self.rule_result["candidates"]]
        result = self._apply(json.dumps({"order": ["600036"]}), [_ok_attempt()])
        self.assertEqual(original, result["candidates"])


class ScreeningServiceRerankTest(unittest.TestCase):
    """服务层：启用请求走统一发送；默认关零发送；采用序持久化与读回。"""

    def setUp(self) -> None:
        DatabaseManager.reset_instance()
        self._tmpdir = tempfile.TemporaryDirectory()
        self.db_url = f"sqlite:///{Path(self._tmpdir.name) / 'rerank.db'}"
        self.db = DatabaseManager(db_url=self.db_url)
        from src.config import Config

        self.config = Config(screening_builtin_enabled=True, litellm_model="test-model")

    def tearDown(self) -> None:
        DatabaseManager.reset_instance()
        self._tmpdir.cleanup()

    def _screen(
        self,
        *,
        enable_model_rerank: bool = False,
        content: Optional[str] = None,
        attempt: Optional[ModelAttempt] = None,
    ) -> Dict[str, Any]:
        svc = screening_service.BuiltinScreeningService(self.config, db_manager=self.db)
        injected: List[ModelAttempt] = [attempt] if attempt is not None else []

        def fake_send(_plan: object, _messages: object, **_kwargs: object) -> str:
            current = screening_rerank.attempt_collector.get()
            if current is not None:
                current.extend(injected)
            return content or ""

        with patch.object(
            screening_service, "resolve_snapshot_session", return_value=dict(_FROZEN_SESSION)
        ), patch.object(
            screening_service, "_fetch_snapshot_frame", return_value=pd.DataFrame(_raw_fixture_rows())
        ), patch.object(
            screening_rerank, "_resolve_rerank_plan", return_value=object()
        ), patch.object(
            screening_rerank,
            "_send_rerank_content",
            side_effect=fake_send,
        ) as send:
            result = svc.screen(max_results=5, enable_model_rerank=enable_model_rerank)
        result["_rerank_send_calls"] = send.call_count
        return result

    def test_default_off_never_sends_and_payload_stays_rule_shaped(self) -> None:
        result = self._screen()
        self.assertEqual(0, result.pop("_rerank_send_calls"))
        self.assertFalse(result["llm_ranked"])
        self.assertEqual("factor", result["ranking_mode"])
        # 默认运行无重排块（契约缺省 None，旧客户端读到的既有键不变）。
        self.assertIsNone(result["rerank"])

    def test_enabled_run_uses_model_and_persists_adopted_order(self) -> None:
        result = self._screen(
            enable_model_rerank=True,
            content=json.dumps({"order": ["000001", "600036", "600000"], "summary": "测试排序"}),
            attempt=_ok_attempt(),
        )
        self.assertEqual(1, result.pop("_rerank_send_calls"))
        self.assertTrue(result["llm_ranked"])
        self.assertEqual("model", result["ranking_mode"])
        self.assertEqual(
            ["000001", "600036", "600000"],
            [item["code"] for item in result["candidates"]],
        )
        self.assertTrue(result["persisted"])
        # 契约验证通过（含重排块）。
        validated = BuiltinScreeningRunResultPayload(
            **{key: value for key, value in result.items() if key != "_rerank_send_calls"}
        )
        assert validated.rerank is not None
        self.assertEqual("applied", validated.rerank.status)

        stored = screening_service.BuiltinScreeningService(
            self.config, db_manager=self.db
        ).get_run(result["run_id"])
        assert stored is not None
        self.assertEqual(
            ["000001", "600036", "600000"],
            [item["code"] for item in stored["result"]["candidates"]],
        )
        self.assertTrue(stored["result"]["llm_ranked"])
        self.assertEqual("model", stored["result"]["ranking_mode"])

    def test_rerank_failure_persists_rule_order_with_status(self) -> None:
        result = self._screen(
            enable_model_rerank=True,
            content=json.dumps({"order": ["000001", "000001"]}),
            attempt=_ok_attempt(),
        )
        result.pop("_rerank_send_calls")
        # 模型给了重复码：拒绝，保留规则序并披露。
        self.assertFalse(result["llm_ranked"])
        self.assertTrue(result["degradation"])
        self.assertEqual("fallback_invalid_response", result["rerank"]["status"])
        stored = screening_service.BuiltinScreeningService(
            self.config, db_manager=self.db
        ).get_run(result["run_id"])
        assert stored is not None
        self.assertFalse(stored["result"]["llm_ranked"])

    def test_history_readback_triggers_no_model_call(self) -> None:
        result = self._screen(
            enable_model_rerank=True,
            content=json.dumps({"order": ["600036", "000001", "600000"]}),
            attempt=_ok_attempt(),
        )
        result.pop("_rerank_send_calls")
        run_id = result["run_id"]
        svc = screening_service.BuiltinScreeningService(self.config, db_manager=self.db)
        with patch.object(
            screening_rerank,
            "_send_rerank_content",
            side_effect=AssertionError("读回不得触发模型"),
        ):
            stored = svc.get_run(run_id)
        assert stored is not None
        self.assertEqual(
            ["600036", "000001", "600000"],
            [item["code"] for item in stored["result"]["candidates"]],
        )

    def test_recompute_restores_stored_adopted_order_without_model(self) -> None:
        # 重启复算：确定性规则重放后按存储采用序恢复（文档承诺「相同的候
        # 选、排名」），全程零模型调用。
        result = self._screen(
            enable_model_rerank=True,
            content=json.dumps({"order": ["000001", "600000", "600036"]}),
            attempt=_ok_attempt(),
        )
        result.pop("_rerank_send_calls")
        run_id = result["run_id"]
        adopted = [item["code"] for item in result["candidates"]]

        DatabaseManager.reset_instance()
        restarted_db = DatabaseManager(db_url=self.db_url)
        svc = screening_service.BuiltinScreeningService(self.config, db_manager=restarted_db)
        with patch.object(
            screening_rerank,
            "_send_rerank_content",
            side_effect=AssertionError("复算不得触发模型"),
        ):
            replay = svc.recompute_run(run_id)
        assert replay is not None
        self.assertEqual(adopted, [item["code"] for item in replay["candidates"]])
        self.assertEqual([1, 2, 3], [item["rank"] for item in replay["candidates"]])


class LoopbackNativeRerankTest(unittest.TestCase):
    """本机回环真实 HTTP（原生传输路径）：物理请求、截断拒收与用量记账。"""

    def setUp(self) -> None:
        DatabaseManager.reset_instance()
        self._tmpdir = tempfile.TemporaryDirectory()
        self.db = DatabaseManager(db_url=f"sqlite:///{Path(self._tmpdir.name) / 'loop.db'}")
        from src.config import Config

        self.requests: List[Dict[str, Any]] = []
        self.response_body = b"{}"
        self.server = ThreadingHTTPServer(
            ("127.0.0.1", 0), functools.partial(_LoopbackHandler, self)
        )
        thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        thread.start()

        self.config = Config(
            screening_builtin_enabled=True,
            litellm_model="openai/loopback-model",
            llm_native_transport="native",
        )
        self.config.llm_api_key = "sk-loopback"
        self.config.openai_base_url = f"http://127.0.0.1:{self.server.server_port}/v1"
        # 原生部署计划按 YAML model_list 形态解析（与生产配置同构）。
        self.config.llm_model_list = [
            {
                "model_name": "openai/loopback-model",
                "litellm_params": {
                    "model": "openai/loopback-model",
                    "api_base": f"http://127.0.0.1:{self.server.server_port}/v1",
                    "api_key": "sk-loopback",
                },
            }
        ]

    def tearDown(self) -> None:
        self.server.shutdown()
        self.server.server_close()
        DatabaseManager.reset_instance()
        self._tmpdir.cleanup()

    def _screen(self, *, enable_model_rerank: bool) -> Dict[str, Any]:
        svc = screening_service.BuiltinScreeningService(self.config, db_manager=self.db)
        with patch.object(
            screening_service, "resolve_snapshot_session", return_value=dict(_FROZEN_SESSION)
        ), patch.object(
            screening_service, "_fetch_snapshot_frame", return_value=pd.DataFrame(_raw_fixture_rows())
        ):
            return svc.screen(max_results=5, enable_model_rerank=enable_model_rerank)

    def respond(self, path: str) -> Tuple[bytes, int]:
        """回环响应回调；failover 测试按 path 覆写。"""
        return self.response_body, 200

    def _rerank_rows(self) -> List[Dict[str, Any]]:
        return [
            row
            for row in self.db.get_llm_usage_records(
                from_dt=datetime(2026, 12, 1), to_dt=datetime(2027, 1, 1), limit=50
            )
            if row.get("call_type") == ENTRY_SCREEN_RERANK
        ]

    def _configure_two_deployments(self) -> None:
        """同别名两个原生部署：主 /v1 与备用 /backup（同一回环服务器）。"""
        base = f"http://127.0.0.1:{self.server.server_port}"
        self.config.llm_model_list = [
            {
                "model_name": "openai/loopback-model",
                "litellm_params": {
                    "model": "openai/loopback-model",
                    "api_base": f"{base}/v1",
                    "api_key": "sk-loopback",
                },
            },
            {
                "model_name": "openai/loopback-model",
                "litellm_params": {
                    "model": "openai/loopback-model",
                    "api_base": f"{base}/backup",
                    "api_key": "sk-loopback",
                },
            },
        ]

    def test_native_failover_collects_both_attempts_and_rows(self) -> None:
        # 常驻 failover 回归（协调者独立验收反例）：首个部署 503（供应商
        # 错误体报 known 用量）后同别名备用部署成功。同一逻辑运行的两条
        # 物理尝试与两条 llm_usage 行都进 rerank.attempts，各带行 id。
        self._configure_two_deployments()
        success_body = json.dumps(
            {
                "choices": [
                    {
                        "message": {
                            "content": json.dumps(
                                {"order": ["600036", "600000", "000001"]}
                            )
                        },
                        "finish_reason": "stop",
                    }
                ],
                "usage": {"prompt_tokens": 10, "completion_tokens": 8, "total_tokens": 18},
            }
        ).encode()
        error_body = json.dumps(
            {
                "error": {"message": "upstream unavailable", "code": 503},
                "usage": {"prompt_tokens": 3, "completion_tokens": 2, "total_tokens": 5},
            }
        ).encode()

        def respond(path: str) -> Tuple[bytes, int]:
            if "/backup/" in path:
                return success_body, 200
            return error_body, 503

        self.respond = respond  # type: ignore[method-assign]
        result = self._screen(enable_model_rerank=True)
        self.assertTrue(result["llm_ranked"])
        self.assertEqual(
            ["600036", "600000", "000001"],
            [item["code"] for item in result["candidates"]],
        )
        evidence = result["rerank"]["attempts"]
        self.assertEqual(2, len(evidence))
        self.assertEqual("provider_error", evidence[0]["status"])
        self.assertTrue(evidence[0]["outbound"])
        self.assertTrue(evidence[0]["usage_known"])
        self.assertIsInstance(evidence[0]["usage_record_id"], int)
        self.assertEqual("ok", evidence[1]["status"])
        # wire 模型是剥掉 provider 前缀的实际线上模型名。
        self.assertEqual("loopback-model", result["rerank"]["model"])
        self.assertEqual(2, len(self.requests))
        rows = self._rerank_rows()
        self.assertEqual(2, len(rows))
        # 读回行序不承诺稳定：按用量值核对两条物理尝试各自记账。
        self.assertEqual({5, 18}, {row["total_tokens"] for row in rows})

    def test_native_disabled_falls_back_without_any_send(self) -> None:
        # 未启用原生传输：同轮规则结果 + unavailable 原因，回环零请求。
        self.config.llm_native_transport = ""
        result = self._screen(enable_model_rerank=True)
        self.assertFalse(result["llm_ranked"])
        self.assertEqual("unavailable", result["rerank"]["status"])
        self.assertEqual([], self.requests)

    def test_native_loopback_applies_real_model_order_and_records_usage(self) -> None:
        self.response_body = json.dumps(
            {
                "choices": [
                    {
                        "message": {
                            "content": json.dumps(
                                {"order": ["600036", "600000", "000001"], "summary": "回环排序"}
                            )
                        },
                        "finish_reason": "stop",
                    }
                ],
                "usage": {"prompt_tokens": 120, "completion_tokens": 30, "total_tokens": 150},
            }
        ).encode()
        result = self._screen(enable_model_rerank=True)
        self.assertTrue(result["llm_ranked"])
        self.assertEqual(
            ["600036", "600000", "000001"],
            [item["code"] for item in result["candidates"]],
        )
        # 恰好一次物理请求，请求体恰好含合法候选集；一条 screen_rerank 审
        # 计行如实记账。
        self.assertEqual(1, len(self.requests))
        sent_codes = sorted(self.requests[0]["candidate_codes"])
        self.assertEqual(["000001", "600000", "600036"], sent_codes)
        rows = self._rerank_rows()
        self.assertEqual(1, len(rows))
        self.assertEqual(120, rows[0]["prompt_tokens"])
        self.assertEqual(30, rows[0]["completion_tokens"])

    def test_native_loopback_truncated_valid_json_falls_back(self) -> None:
        # 语法合法、看似完整，但供应商标记 length：拒绝并回退同轮规则序。
        self.response_body = json.dumps(
            {
                "choices": [
                    {
                        "message": {
                            "content": json.dumps(
                                {"order": ["000001", "600000", "600036"]}
                            )
                        },
                        "finish_reason": "length",
                    }
                ],
                "usage": {"prompt_tokens": 100, "completion_tokens": 20, "total_tokens": 120},
            }
        ).encode()
        result = self._screen(enable_model_rerank=True)
        self.assertFalse(result["llm_ranked"])
        self.assertEqual("factor", result["ranking_mode"])
        self.assertEqual("fallback_truncated", result["rerank"]["status"])

    def test_native_loopback_explicit_zero_usage_is_known_zero(self) -> None:
        self.response_body = json.dumps(
            {
                "choices": [
                    {
                        "message": {
                            "content": json.dumps(
                                {"order": ["600036", "600000", "000001"]}
                            )
                        },
                        "finish_reason": "stop",
                    }
                ],
                "usage": {"prompt_tokens": 0, "completion_tokens": 0, "total_tokens": 0},
            }
        ).encode()
        result = self._screen(enable_model_rerank=True)
        # 供应商显式零用量不阻止采用合法排序。
        self.assertTrue(result["llm_ranked"])
        rows = self._rerank_rows()
        self.assertEqual(1, len(rows))
        self.assertEqual(0, rows[0]["prompt_tokens"])
        self.assertEqual(0, rows[0]["completion_tokens"])

    def test_native_loopback_missing_usage_stays_unknown(self) -> None:
        # 供应商缺报用量：出站仍有一条 screen_rerank 行（归一化数值 NULL），
        # 不得把未知记成确认零。
        self.response_body = json.dumps(
            {
                "choices": [
                    {
                        "message": {
                            "content": json.dumps(
                                {"order": ["600000", "000001", "600036"]}
                            )
                        },
                        "finish_reason": "stop",
                    }
                ]
            }
        ).encode()
        self._screen(enable_model_rerank=True)
        rows = self._rerank_rows()
        self.assertEqual(1, len(rows))
        self.assertIsNone(rows[0].get("normalized_prompt_tokens"))
        self.assertIsNone(rows[0].get("normalized_completion_tokens"))


class _LoopbackHandler(BaseHTTPRequestHandler):
    def __init__(self, owner: "LoopbackNativeRerankTest", *args: Any, **kwargs: Any) -> None:
        self.owner = owner
        super().__init__(*args, **kwargs)

    def do_POST(self) -> None:  # noqa: N802
        length = int(self.headers.get("Content-Length") or 0)
        body = self.rfile.read(length)
        try:
            payload = json.loads(body.decode())
        except (ValueError, UnicodeDecodeError):
            payload = {}
        messages = payload.get("messages")
        user_content: Any = None
        if isinstance(messages, list) and messages:
            last = messages[-1]
            if isinstance(last, dict):
                user_content = last.get("content")
        candidate_codes: List[str] = []
        if isinstance(user_content, str):
            try:
                inner = json.loads(user_content)
            except ValueError:
                inner = {}
            if isinstance(inner, dict):
                candidate_codes = [
                    str(item.get("code"))
                    for item in inner.get("candidates") or []
                    if isinstance(item, dict)
                ]
        self.owner.requests.append({"path": self.path, "candidate_codes": candidate_codes})
        response, status = self.owner.respond(self.path)
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(response)))
        self.end_headers()
        self.wfile.write(response)

    def log_message(self, *args: Any) -> None:
        pass


if __name__ == "__main__":
    unittest.main()
