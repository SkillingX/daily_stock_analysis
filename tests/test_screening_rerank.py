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
from datetime import datetime, timedelta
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
from src.services.screening.contract import (
    BuiltinScreeningRunPayload,
    BuiltinScreeningRunResultPayload,
)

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
            "```json\n"
            + json.dumps({"order": ["000001", "600000", "600036"], "summary": "围栏排序"})
            + "\n```"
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

    def test_duplicate_json_keys_rejected(self) -> None:
        # 真实网关反例：两个 order 键——json.loads 默认后键覆盖前键，第
        # 二个合法排列会被采纳。重复键是歧义响应：任一对象键位（order/
        # summary/嵌套对象）重复即整体拒绝，不回显键名。
        for content in (
            '{"order": ["999999", "600000", "000001"], '
            '"order": ["600036", "600000", "000001"], "summary": "依据"}',
            '{"order": ["600036", "600000", "000001"], '
            '"summary": "第一依据", "summary": "第二依据"}',
            '{"order": ["600036", "600000", "000001"], "summary": "依据", '
            '"meta": {"note": "一", "note": "二"}}',
        ):
            with self.subTest(content=content):
                with self.assertRaises(screening_rerank.RerankRejected) as ctx:
                    self._parse(content)
                self.assertIn("重复键", ctx.exception.reason)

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

    def test_missing_or_blank_summary_rejected(self) -> None:
        # 排序依据是采纳条件：缺失（键缺省）与空白（strip 后为空）都拒绝。
        for summary in (None, "", "   \n\t "):
            payload = {"order": ["600036", "600000", "000001"]}
            if summary is not None:
                payload["summary"] = summary
            with self.subTest(summary=summary):
                with self.assertRaises(screening_rerank.RerankRejected) as ctx:
                    self._parse(json.dumps(payload))
                self.assertIn("排序依据", ctx.exception.reason)

    def test_oversized_summary_bounded_not_rejected(self) -> None:
        parsed = self._parse(
            json.dumps(
                {"order": ["600036", "000001", "600000"], "summary": "长" * 500}
            )
        )
        self.assertLessEqual(len(parsed.summary), screening_rerank.MAX_SUMMARY_CHARS)

    def test_oversized_payload_rejected_before_parse(self) -> None:
        # 超长载荷在进入解码器前拒绝（畸形值回退，不撑爆解析）。
        bloated = '{"order": ["600000", "000001", "600036"], "pad": "' + "x" * 200_000 + '"}'
        with self.assertRaises(screening_rerank.RerankRejected) as ctx:
            self._parse(bloated)
        self.assertIn("解析上界", ctx.exception.reason)

    def test_overly_nested_json_rejected_not_raised(self) -> None:
        # 病态深嵌套在解码器触发 RecursionError：同样按畸形响应回退，
        # 不得冒泡成整轮筛选失败。
        nested = '{"order": %s, "summary": "x"}' % (
            '[' * 20_000 + ']' * 20_000
        )
        with self.assertRaises(screening_rerank.RerankRejected):
            self._parse(nested)

    def test_wire_escaped_lone_surrogate_summary_rejected(self) -> None:
        # wire 转义的孤立代理对是合法 JSON escape，但采纳后会在 API 序列
        # 化与 SQLite 存储处编码失败：连同排列一并拒绝回退，不做清洗采纳。
        with self.assertRaises(screening_rerank.RerankRejected) as ctx:
            self._parse(
                '{"order": ["600036", "000001", "600000"], "summary": "前\\ud800后"}'
            )
        self.assertIn("不可序列化", ctx.exception.reason)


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

    def test_applied_keeps_rule_order_and_records_adopted_metadata(self) -> None:
        result = self._apply(
            json.dumps({"order": ["600036", "600000", "000001"], "summary": "依据"}),
            [_ok_attempt()],
        )
        # 采纳不改持久化形状：候选保持规则序与 false 旗标，采用序进
        # rerank.order 元数据（旧 strict reader 可读；回退读到真实规则序）。
        self.assertEqual(
            ["600000", "000001", "600036"],
            [item["code"] for item in result["candidates"]],
        )
        self.assertFalse(result["llm_ranked"])
        self.assertEqual("factor", result["ranking_mode"])
        self.assertEqual("applied", result["rerank"]["status"])
        self.assertEqual(
            ["600036", "600000", "000001"], result["rerank"]["order"]
        )
        self.assertEqual("openai/test-model", result["rerank"]["model"])
        self.assertEqual(3, result["rerank"]["requested_count"])
        self.assertEqual("依据", result["rerank"]["summary"])
        # 漏斗与规则指标不动；采纳不是降级，degradation 不追加。
        self.assertEqual(
            [{"stage": "returned", "count_in": 3, "count_out": 3}], result["funnel"]
        )
        self.assertEqual([], result["degradation"])

    def test_projection_restores_adopted_order_with_true_flags(self) -> None:
        result = self._apply(
            json.dumps({"order": ["600036", "600000", "000001"], "summary": "依据"}),
            [_ok_attempt()],
        )
        projected = screening_rerank.project_adopted_result(result)
        self.assertEqual(
            ["600036", "600000", "000001"],
            [item["code"] for item in projected["candidates"]],
        )
        self.assertEqual([1, 2, 3], [item["rank"] for item in projected["candidates"]])
        # 候选级与顶层旗标一致置真；分数保持规则分（不发明分数）。
        self.assertTrue(all(item["llm_ranked"] for item in projected["candidates"]))
        self.assertTrue(projected["llm_ranked"])
        self.assertEqual("model", projected["ranking_mode"])
        self.assertEqual(60.0, projected["candidates"][0]["screen_score"])
        self.assertEqual(60.0, projected["candidates"][0]["final_score"])
        # 原结果对象不被投影改写（单一投影产出新形状）。
        self.assertEqual(
            ["600000", "000001", "600036"],
            [item["code"] for item in result["candidates"]],
        )

    def test_non_stop_finish_reasons_reject_complete_json(self) -> None:
        # 协调者真实 Uvicorn 反例矩阵：finish_reason 缺失/null/tool_calls/
        # 未知值（含 wire 转义的孤立代理）都不是显式成功——完整精确排列
        # 也不采纳，回退同轮规则序；公共原因只含已知终结枚举（allowlist）
        # 或「缺失/未知」归一标签，供应商原始文本绝不进入 reason（否则
        # 畸形 Unicode 会在持久化/序列化处打挂严格契约）。
        for finish in (None, "tool_calls", "function_call", "", "\ud800bad"):
            with self.subTest(finish=finish):
                attempt = _ok_attempt()
                attempt.finish_reason = finish or None
                result = self._apply(
                    json.dumps(
                        {"order": ["600036", "600000", "000001"], "summary": "依据"}
                    ),
                    [attempt],
                )
                self.assertEqual("fallback_truncated", result["rerank"]["status"])
                self.assertFalse(result["llm_ranked"])
                self.assertEqual("factor", result["ranking_mode"])
                self.assertEqual(
                    ["600000", "000001", "600036"],
                    [item["code"] for item in result["candidates"]],
                )
                self.assertIn("成功完成", result["rerank"]["reason"])
                self.assertNotIn("600036", result["rerank"]["reason"])
                # 公共原因可无损 UTF-8 序列化且不回显供应商原始值。
                result["rerank"]["reason"].encode("utf-8")
                self.assertNotIn("\ud800", result["rerank"]["reason"])
                if finish not in (None, "", "tool_calls", "function_call"):
                    self.assertNotIn(finish, result["rerank"]["reason"])
                    self.assertIn("未知", result["rerank"]["reason"])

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
        # 机器编码的回退条目不进 generic degradation（typed rerank.reason
        # 是唯一权威用户解释）；baseline 披露保持原样。
        self.assertEqual([], result["degradation"])

    def test_ambiguous_duplicate_keys_return_rule_order(self) -> None:
        # 真实网关反例（重复键歧义）：order/summary 任一键位重复都整体拒
        # 绝，回退同轮规则序——歧义键位之间取规则序的结局一致，不做「后
        # 键覆盖」的猜测采纳。
        for content in (
            '{"order": ["999999", "600000", "000001"], '
            '"order": ["600036", "600000", "000001"], "summary": "依据"}',
            '{"order": ["600036", "600000", "000001"], '
            '"summary": "一", "summary": "二"}',
        ):
            with self.subTest(content=content):
                result = self._apply(content, [_ok_attempt()])
                self.assertEqual(
                    ["600000", "000001", "600036"],
                    [item["code"] for item in result["candidates"]],
                )
                self.assertEqual("fallback_invalid_response", result["rerank"]["status"])
                self.assertFalse(result["llm_ranked"])
                self.assertEqual("factor", result["ranking_mode"])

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
            json.dumps({"order": ["600036", "000001", "600000"], "summary": "依据"}),
            [failed, winner],
        )
        self.assertEqual("applied", result["rerank"]["status"])
        evidence = result["rerank"]["attempts"]
        self.assertEqual(2, len(evidence))
        self.assertEqual("provider_error", evidence[0]["status"])
        self.assertEqual(101, evidence[0]["usage_record_id"])
        self.assertTrue(evidence[0]["usage_known"])
        self.assertEqual("openai/backup-model", evidence[1]["wire_model"])
        self.assertEqual(102, evidence[1]["usage_record_id"])
        self.assertEqual("openai/backup-model", result["rerank"]["model"])

    def test_total_only_usage_evidence_is_known(self) -> None:
        # 协调者反例：供应商只报 total_tokens（如 11）时，llm_usage 行有
        # known 归一化总量（SQLite normalized_total=11，行 completeness=
        # partial），rerank.attempts 的 usage_known 与 canonical attempt
        # 汇总同源（任一核心字段已知即 True）。
        total_only = _ok_attempt()
        total_only.usage_presence = "provided"
        total_only.usage_provided = {"total_tokens": 11}
        total_only.usage_record_id = 201
        result = self._apply(
            json.dumps({"order": ["600036", "600000", "000001"], "summary": "依据"}),
            [total_only],
        )
        self.assertEqual("applied", result["rerank"]["status"])
        evidence = result["rerank"]["attempts"]
        self.assertEqual(1, len(evidence))
        self.assertTrue(evidence[0]["usage_known"])
        self.assertEqual(201, evidence[0]["usage_record_id"])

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

    def _stored_raw_result(self, run_id: str) -> Dict[str, Any]:
        """绕过公共投影直读存储 result（持久化形状断言用）。"""
        from src.repositories.screening_repo import ScreeningRunRepository

        raw = ScreeningRunRepository(db_manager=self.db).get(run_id)
        assert raw is not None
        stored = raw.get("result")
        assert isinstance(stored, dict)
        return stored

    def test_default_off_never_sends_and_payload_stays_rule_shaped(self) -> None:
        result = self._screen()
        self.assertEqual(0, result.pop("_rerank_send_calls"))
        self.assertFalse(result["llm_ranked"])
        self.assertEqual("factor", result["ranking_mode"])
        # 默认运行无重排块（契约缺省 None，旧客户端读到的既有键不变）。
        self.assertIsNone(result["rerank"])

    def test_enabled_run_persists_rule_shape_and_projects_adopted_live(self) -> None:
        result = self._screen(
            enable_model_rerank=True,
            content=json.dumps({"order": ["000001", "600036", "600000"], "summary": "测试排序"}),
            attempt=_ok_attempt(),
        )
        self.assertEqual(1, result.pop("_rerank_send_calls"))
        # live 公共结果 = 投影形状：采用序 + 顶层/候选级旗标一致置真。
        self.assertTrue(result["llm_ranked"])
        self.assertEqual("model", result["ranking_mode"])
        self.assertEqual(
            ["000001", "600036", "600000"],
            [item["code"] for item in result["candidates"]],
        )
        self.assertTrue(all(item["llm_ranked"] for item in result["candidates"]))
        self.assertTrue(result["persisted"])
        # 投影形状仍通过严格契约（含重排块与 order 元数据）。
        validated = BuiltinScreeningRunResultPayload(
            **{key: value for key, value in result.items() if key != "_rerank_send_calls"}
        )
        assert validated.rerank is not None
        self.assertEqual("applied", validated.rerank.status)
        self.assertEqual(["000001", "600036", "600000"], list(validated.rerank.order))

        stored = screening_service.BuiltinScreeningService(
            self.config, db_manager=self.db
        ).get_run(result["run_id"])
        assert stored is not None
        # get_run 读回同一投影：采用序 + 真实旗标（零模型调用）。
        self.assertEqual(
            ["000001", "600036", "600000"],
            [item["code"] for item in stored["result"]["candidates"]],
        )
        self.assertTrue(stored["result"]["llm_ranked"])
        self.assertEqual("model", stored["result"]["ranking_mode"])
        # 持久化形状（绕过投影直读存储 JSON）= 规则序 + additive 元数据。
        raw = self._stored_raw_result(result["run_id"])
        self.assertEqual(
            ["600000", "000001", "600036"],
            [item["code"] for item in raw["candidates"]],
        )
        self.assertFalse(raw["llm_ranked"])
        self.assertEqual("factor", raw["ranking_mode"])
        self.assertTrue(all(not item["llm_ranked"] for item in raw["candidates"]))
        self.assertEqual(["000001", "600036", "600000"], raw["rerank"]["order"])
        self.assertNotIn("model_rerank_requested", stored["params"])

    def test_rerank_failure_persists_rule_order_with_status(self) -> None:
        result = self._screen(
            enable_model_rerank=True,
            content=json.dumps({"order": ["000001", "000001"]}),
            attempt=_ok_attempt(),
        )
        result.pop("_rerank_send_calls")
        # 模型给了重复码：拒绝，保留规则序；typed rerank 块披露准确原因，
        # 不再追加机器编码的 generic degradation 条目。
        self.assertFalse(result["llm_ranked"])
        self.assertEqual("fallback_invalid_response", result["rerank"]["status"])
        self.assertNotIn(
            "model_rerank_", " ".join(result.get("degradation") or [])
        )
        stored = screening_service.BuiltinScreeningService(
            self.config, db_manager=self.db
        ).get_run(result["run_id"])
        assert stored is not None
        self.assertFalse(stored["result"]["llm_ranked"])

    def test_history_readback_and_list_project_adopted_without_model(self) -> None:
        result = self._screen(
            enable_model_rerank=True,
            content=json.dumps({"order": ["600036", "000001", "600000"], "summary": "读回排序"}),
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
            listed = svc.list_runs()
        assert stored is not None
        self.assertEqual(
            ["600036", "000001", "600000"],
            [item["code"] for item in stored["result"]["candidates"]],
        )
        by_id = {run["run_id"]: run for run in listed}
        self.assertEqual(
            ["600036", "000001", "600000"],
            [item["code"] for item in by_id[run_id]["result"]["candidates"]],
        )
        self.assertTrue(by_id[run_id]["result"]["llm_ranked"])

    def test_mixed_history_reads_legacy_strict_rows_and_current_rows(self) -> None:
        # 混合库回归：旧行（当前 dev strict reader 形状：Literal[False]/
        # Literal["factor"]、无 rerank 键）与新的 applied 行共存时，
        # get/list/复算全部可读且零额外模型调用；applied 行的**存储形状**
        # 仍通过旧 strict 形状验证（回滚后旧代码读到真实规则序）。
        legacy = self._screen()  # 规则运行：存储形状与 dev 旧行同形
        legacy.pop("_rerank_send_calls")
        adopted = self._screen(
            enable_model_rerank=True,
            content=json.dumps({"order": ["600036", "000001", "600000"], "summary": "混合排序"}),
            attempt=_ok_attempt(),
        )
        adopted.pop("_rerank_send_calls")

        from typing import Literal as _Literal

        from pydantic import ConfigDict as _ConfigDict
        from pydantic import create_model as _create_model
        from pydantic import field_validator as _field_validator

        from src.services.screening.contract import BuiltinScreeningCandidate as _Candidate

        class _LegacyReaderCandidate(_Candidate):
            """当前 dev strict reader 的关键差异形状：候选级 Literal[False]。"""

            model_config = _ConfigDict(strict=True, frozen=True, extra="ignore")
            llm_ranked: _Literal[False]

        # create_model 构造（字符串下标在注解位置会被 pyflakes 当作前向
        # 引用误报 F821）；ranking_mode 用校验器表达旧 reader 的
        # Literal["factor"] 语义：非 "factor" 值验证失败。rerank 等未知键
        # 按旧 reader 的 extra=ignore 语义跳过。
        def _ranking_mode_is_factor(value: str) -> str:
            if value != "factor":
                raise ValueError("旧 strict reader 只接受 ranking_mode=factor")
            return value

        _LegacyReaderResult = _create_model(
            "_LegacyReaderResult",
            __config__=_ConfigDict(strict=True, frozen=True, extra="ignore"),
            llm_ranked=(_Literal[False], ...),
            ranking_mode=(str, ...),
            candidates=(List[_LegacyReaderCandidate], ...),
            __validators__={
                "ranking_mode_is_factor": _field_validator("ranking_mode")(
                    _ranking_mode_is_factor
                )
            },
        )

        svc = screening_service.BuiltinScreeningService(self.config, db_manager=self.db)
        with patch.object(
            screening_rerank,
            "_send_rerank_content",
            side_effect=AssertionError("混合读回不得触发模型"),
        ):
            listed = svc.list_runs()
            by_id = {run["run_id"]: run for run in listed}
            stored_legacy = svc.get_run(legacy["run_id"])
            stored_adopted = svc.get_run(adopted["run_id"])
            replay = svc.recompute_run(adopted["run_id"])

        # 两行都经当前公共投影可读：旧行规则序、新行采用序。
        assert stored_legacy is not None and stored_adopted is not None
        self.assertFalse(stored_legacy["result"]["llm_ranked"])
        self.assertEqual(
            ["600000", "000001", "600036"],
            [item["code"] for item in stored_legacy["result"]["candidates"]],
        )
        self.assertTrue(stored_adopted["result"]["llm_ranked"])
        self.assertEqual(
            ["600036", "000001", "600000"],
            [item["code"] for item in stored_adopted["result"]["candidates"]],
        )
        self.assertIn(legacy["run_id"], by_id)
        self.assertIn(adopted["run_id"], by_id)
        assert replay is not None
        self.assertEqual(
            ["600036", "000001", "600000"],
            [item["code"] for item in replay["candidates"]],
        )

        # 存储形状（非投影）通过当前 dev strict reader 差异形状验证：
        # 旧二进制读新库的两行都落在真实规则序 + false 旗标上。
        for run_id in (legacy["run_id"], adopted["run_id"]):
            raw = self._stored_raw_result(run_id)
            reader = _LegacyReaderResult(**raw)
            self.assertFalse(reader.llm_ranked)
            self.assertEqual("factor", reader.ranking_mode)
            self.assertEqual(
                ["600000", "000001", "600036"],
                [item.code for item in reader.candidates],
            )

    def test_corrupted_stored_metadata_surfaces_rule_rows_across_reads(self) -> None:
        # 独立复审真实反例语义族（参数化）：存储 applied 块的 supplemental
        # 字段被替换成对象、status 变成域外值（42）、status 缺失、outer 块
        # 整体换成非 dict（[]）——修复前 summary 对象让公共 get/list 在严
        # 格序列化处 HTTP 500，outer/status 损坏则让复算绕过投影静默回规
        # 则序。修复后 present 块一律按现行严格状态块 schema 集中校验：详
        # 情/列表/复算一律规则行 + 如实披露；DB/audit 证据不动，不做旧数
        # 据迁移。
        result = self._screen(
            enable_model_rerank=True,
            content=json.dumps(
                {"order": ["600036", "000001", "600000"], "summary": "将被损坏"}
            ),
            attempt=_ok_attempt(),
        )
        result.pop("_rerank_send_calls")
        run_id = result["run_id"]
        applied_block = dict(self._stored_raw_result(run_id)["rerank"])
        rule_order = ["600000", "000001", "600036"]
        shapes: List[Tuple[str, Any]] = [
            ("summary_replaced_with_object", {**applied_block, "summary": {"text": "对象摘要"}}),
            ("status_out_of_domain", {**applied_block, "status": 42}),
            ("missing_status", {k: v for k, v in applied_block.items() if k != "status"}),
            ("outer_block_not_an_object", []),
        ]

        from sqlalchemy import select as _select

        from src.storage import ScreeningRun as _ScreeningRun

        for shape, corrupted_block in shapes:
            with self.subTest(shape=shape):
                # scratch 库内直接改写存储行（绕过任何服务投影，模拟损坏）。
                with self.db.session_scope() as session:
                    row = session.get(_ScreeningRun, run_id)
                    assert row is not None
                    stored_json = json.loads(row.result_json)
                    stored_json["rerank"] = corrupted_block
                    row.result_json = json.dumps(stored_json, ensure_ascii=False)

                svc = screening_service.BuiltinScreeningService(
                    self.config, db_manager=self.db
                )
                with patch.object(
                    screening_rerank,
                    "_send_rerank_content",
                    side_effect=AssertionError("读回/复算不得触发模型"),
                ):
                    stored = svc.get_run(run_id)
                    listed = svc.list_runs()
                    replay = svc.recompute_run(run_id)
                assert stored is not None and replay is not None
                projected = stored["result"]
                # 详情：规则行 + false 旗标 + 状态块清除 + 分叉披露。
                self.assertIsNone(projected["rerank"])
                self.assertFalse(projected["llm_ranked"])
                self.assertEqual("factor", projected["ranking_mode"])
                self.assertEqual(
                    rule_order, [item["code"] for item in projected["candidates"]]
                )
                self.assertTrue(
                    any("metadata_diverged" in note for note in projected["degradation"])
                )
                # 公共读回形状（get 与 list 同源）经现行严格载荷契约：API
                # 序列化不再打挂。
                BuiltinScreeningRunPayload(**stored)
                by_id = {run["run_id"]: run for run in listed}
                self.assertIsNone(by_id[run_id]["result"]["rerank"])
                self.assertFalse(by_id[run_id]["result"]["llm_ranked"])
                # 复算：原始存储元数据经同一共享投影——复算规则序 + 损坏
                # 原因如实披露（outer/status 损坏不再静默回规则序）。
                self.assertEqual(
                    rule_order, [item["code"] for item in replay["candidates"]]
                )
                self.assertFalse(replay.get("llm_ranked"))
                self.assertTrue(
                    any("replay_diverged" in note for note in replay["degradation"])
                )
                # DB/audit 证据不动：存储行仍是损坏原样（未回写迁移）。
                with self.db.session_scope() as session:
                    again = session.scalars(
                        _select(_ScreeningRun).where(_ScreeningRun.run_id == run_id)
                    ).one()
                    self.assertEqual(
                        corrupted_block, json.loads(again.result_json)["rerank"]
                    )

    def test_corrupted_stored_order_surfaces_plain_rules_with_disclosure(self) -> None:
        # 存储元数据损坏（重复码顶替缺失码、长度不变）：投影清除 applied
        # 状态块、保持规则序 + 旗标 false + 诚实披露，不留 applied 配
        # factor 旗标的沉默矛盾；存储侧 audit 证据不变。
        result = self._screen(
            enable_model_rerank=True,
            content=json.dumps({"order": ["600036", "600000", "000001"], "summary": "损坏矩阵"}),
            attempt=_ok_attempt(),
        )
        result.pop("_rerank_send_calls")
        run_id = result["run_id"]

        raw = self._stored_raw_result(run_id)
        raw["rerank"]["order"] = ["600036", "600036", "600000"]
        projected = screening_rerank.project_adopted_result(raw)
        self.assertIsNone(projected["rerank"])
        self.assertFalse(projected["llm_ranked"])
        self.assertEqual("factor", projected["ranking_mode"])
        self.assertEqual(
            ["600000", "000001", "600036"],
            [item["code"] for item in projected["candidates"]],
        )
        self.assertTrue(
            any("metadata_diverged" in note for note in projected["degradation"])
        )

        # order 缺失同样清除状态块；存储内 order 元数据保持不动。
        raw = self._stored_raw_result(run_id)
        self.assertTrue(raw["rerank"]["order"])  # 存储未被动过
        raw["rerank"].pop("order")
        projected_missing = screening_rerank.project_adopted_result(raw)
        self.assertIsNone(projected_missing["rerank"])
        self.assertFalse(projected_missing["llm_ranked"])
        self.assertTrue(
            any("metadata_diverged" in note for note in projected_missing["degradation"])
        )

        # 非字符串条目（数字码）不逐条强转：强转能让相等性检查通过、却把
        # 非字符串留在 rerank.order 里撞 strict 历史序列化——按损坏走
        # plain-rules 投影。
        raw = self._stored_raw_result(run_id)
        raw["rerank"]["order"] = [600036, "600000", "000001"]
        projected_numeric = screening_rerank.project_adopted_result(raw)
        self.assertIsNone(projected_numeric["rerank"])
        self.assertFalse(projected_numeric["llm_ranked"])
        self.assertTrue(
            any("metadata_diverged" in note for note in projected_numeric["degradation"])
        )

        # 复算遇损坏元数据：保持复算规则序 + replay_diverged 披露（零模型）。
        replay = {
            "candidates": [dict(item) for item in raw["candidates"]],
            "degradation": [],
        }
        restored = screening_rerank.restore_rerank_order_for_replay(replay, raw)
        self.assertFalse(restored.get("llm_ranked"))
        self.assertEqual(
            ["600000", "000001", "600036"],
            [item["code"] for item in restored["candidates"]],
        )
        self.assertTrue(
            any("replay_diverged" in note for note in restored["degradation"])
        )

    def test_recompute_restores_stored_adopted_order_without_model(self) -> None:
        # 重启复算：确定性规则重放后按存储采用序恢复（文档承诺「相同的候
        # 选、排名」），全程零模型调用。模型响应必须携带 summary（采纳条
        # 件）：否则运行回退、live 结果与复算同为规则序，断言会退化成
        # fallback 自比较——这里同时断言采用序 ≠ 规则序防回归。
        result = self._screen(
            enable_model_rerank=True,
            content=json.dumps(
                {"order": ["000001", "600036", "600000"], "summary": "重启复算排序"}
            ),
            attempt=_ok_attempt(),
        )
        result.pop("_rerank_send_calls")
        run_id = result["run_id"]
        adopted = [item["code"] for item in result["candidates"]]
        # 采纳确实发生且与规则序不同（600000/000001/600036）。
        self.assertEqual("applied", result["rerank"]["status"])
        self.assertEqual(["000001", "600036", "600000"], adopted)
        self.assertNotEqual(["600000", "000001", "600036"], adopted)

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
        self.assertEqual(["000001", "600036", "600000"], [item["code"] for item in replay["candidates"]])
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
        # 用量行时间戳来自真实写入墙钟：查询窗口相对当前时间（±1 天），
        # 不锚定会被日历抛下的固定月份。
        now = datetime.now()
        return [
            row
            for row in self.db.get_llm_usage_records(
                from_dt=now - timedelta(days=1), to_dt=now + timedelta(days=1), limit=50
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
                                {"order": ["600036", "600000", "000001"], "summary": "备用排序"}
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

    def test_quota_rejection_keeps_rules_without_reserve_or_history_replay(self) -> None:
        self.config.quota_fallback_deployment = {
            "model_name": "reserve",
            "litellm_params": {
                "model": "openai/alternate",
                "api_base": f"http://127.0.0.1:{self.server.server_port}/reserve",
                "api_key": "reserve-fixture",
            },
        }
        self.respond = lambda path: (b'{"error":{"message":"quota"}}', 429)  # type: ignore[method-assign]
        result = self._screen(enable_model_rerank=True)
        self.assertFalse(result["llm_ranked"])
        self.assertFalse(result["rerank"]["attempts"][0]["usage_known"])
        svc = screening_service.BuiltinScreeningService(self.config, db_manager=self.db)
        stored = svc.get_run(result["run_id"])
        assert stored is not None
        self.assertEqual(stored["result"]["candidates"], result["candidates"])
        self.assertEqual([r["path"] for r in self.requests], ["/v1/chat/completions"])
        self.assertEqual([row["completeness"] for row in self._rerank_rows()], ["unknown"])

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
        self.assertEqual("known", rows[0]["completeness"])

    def test_native_loopback_missing_stop_terminal_falls_back(self) -> None:
        # 协调者真实 Uvicorn 反例：完整 reversed JSON 但响应没有终结帧
        # （finish_reason 缺失）——不构成显式成功，回退同轮规则序并保持
        # 审计行（normalized 全 NULL 的 unknown 行）。
        self.response_body = json.dumps(
            {
                "choices": [
                    {
                        "message": {
                            "content": json.dumps(
                                {"order": ["600036", "600000", "000001"], "summary": "依据"}
                            )
                        }
                    }
                ],
                "usage": {"prompt_tokens": 10, "completion_tokens": 8, "total_tokens": 18},
            }
        ).encode()
        result = self._screen(enable_model_rerank=True)
        self.assertFalse(result["llm_ranked"])
        self.assertEqual("fallback_truncated", result["rerank"]["status"])
        self.assertIn("成功完成", result["rerank"]["reason"])
        evidence = result["rerank"]["attempts"]
        self.assertEqual(1, len(evidence))
        self.assertTrue(evidence[0]["usage_known"])
        self.assertEqual(1, len(self.requests))
        rows = self._rerank_rows()
        self.assertEqual(1, len(rows))
        self.assertEqual(18, rows[0]["total_tokens"])

    def test_native_loopback_tool_calls_terminal_falls_back(self) -> None:
        # finish_reason=tool_calls：非显式成功终结，同样 fail-closed。
        self.response_body = json.dumps(
            {
                "choices": [
                    {
                        "message": {
                            "content": json.dumps(
                                {"order": ["600036", "600000", "000001"], "summary": "依据"}
                            )
                        },
                        "finish_reason": "tool_calls",
                    }
                ]
            }
        ).encode()
        result = self._screen(enable_model_rerank=True)
        self.assertFalse(result["llm_ranked"])
        self.assertEqual("fallback_truncated", result["rerank"]["status"])

    def test_native_loopback_malformed_terminal_text_never_reaches_reason(self) -> None:
        # 复审残留反例（真实回环 HTTP）：wire 转义的孤立代理终结文本是合
        # 法 JSON escape，但插值进公共原因会在持久化/序列化处打挂严格契
        # 约、丢掉已出站已记账的回退结果——HTTP/服务返回并持久化规则序，
        # 原因不含供应商原始字段值，实际用量行保留。
        self.response_body = (
            '{"choices": [{"message": {"content": '
            '"{\\"order\\": [\\"600036\\", \\"600000\\", \\"000001\\"], '
            '\\"summary\\": \\"依据\\"}"}, '
            '"finish_reason": "\\ud800bad"}], '
            '"usage": {"prompt_tokens": 12, "completion_tokens": 9, "total_tokens": 21}}'
        ).encode()
        result = self._screen(enable_model_rerank=True)
        # HTTP/服务边界返回回退结果：规则序 + false 旗标 + 回退状态块。
        self.assertEqual("fallback_truncated", result["rerank"]["status"])
        self.assertFalse(result["llm_ranked"])
        self.assertEqual(
            ["600000", "000001", "600036"],
            [item["code"] for item in result["candidates"]],
        )
        self.assertTrue(result["persisted"])
        # 公共原因可无损 UTF-8 序列化，且不携带供应商原始终结文本。
        reason = result["rerank"]["reason"]
        reason.encode("utf-8")
        self.assertNotIn("\ud800", reason)
        self.assertNotIn("bad", reason)
        self.assertIn("未知", reason)
        # 结果可经严格结果契约与 JSON 边界（API/存储同形）无损往返。
        payload = BuiltinScreeningRunResultPayload(**{
            key: value for key, value in result.items() if key != "_rerank_send_calls"
        }).model_dump()
        json.dumps(payload, ensure_ascii=False).encode("utf-8")
        # 已出站物理请求的实际用量保留（回环 1 次 + 审计行 21 tokens）。
        self.assertEqual(1, len(self.requests))
        rows = self._rerank_rows()
        self.assertEqual(1, len(rows))
        self.assertEqual(21, rows[0]["total_tokens"])
        # 持久化行经既有读回（零模型调用）可读，存储事实与响应一致。
        stored = screening_service.BuiltinScreeningService(
            self.config, db_manager=self.db
        ).get_run(result["run_id"])
        assert stored is not None
        self.assertFalse(stored["result"]["llm_ranked"])
        self.assertEqual("fallback_truncated", stored["result"]["rerank"]["status"])
        stored["result"]["rerank"]["reason"].encode("utf-8")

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
                                {"order": ["600036", "600000", "000001"], "summary": "依据"}
                            )
                        },
                        "finish_reason": "stop",
                    }
                ],
                "usage": {"prompt_tokens": 0, "completion_tokens": 0, "total_tokens": 0},
            }
        ).encode()
        result = self._screen(enable_model_rerank=True)
        # 供应商显式零用量不阻止采用合法排序（显式零是 known）。
        self.assertTrue(result["llm_ranked"])
        self.assertTrue(result["rerank"]["attempts"][0]["usage_known"])
        rows = self._rerank_rows()
        self.assertEqual(1, len(rows))
        self.assertEqual(0, rows[0]["prompt_tokens"])
        self.assertEqual(0, rows[0]["completion_tokens"])
        self.assertEqual("known", rows[0]["completeness"])

    def test_native_loopback_missing_usage_stays_unknown(self) -> None:
        # 供应商缺报用量：出站仍有一条 screen_rerank 行（归一化数值 NULL），
        # 不得把未知记成确认零；读回 API 以 unknown completeness 披露。
        self.response_body = json.dumps(
            {
                "choices": [
                    {
                        "message": {
                            "content": json.dumps(
                                {"order": ["600000", "000001", "600036"], "summary": "依据"}
                            )
                        },
                        "finish_reason": "stop",
                    }
                ]
            }
        ).encode()
        result = self._screen(enable_model_rerank=True)
        self.assertFalse(result["rerank"]["attempts"][0]["usage_known"])
        rows = self._rerank_rows()
        self.assertEqual(1, len(rows))
        self.assertEqual("unknown", rows[0]["completeness"])
        self.assertEqual(
            ["prompt_tokens", "completion_tokens", "total_tokens"],
            rows[0]["unknown_fields"],
        )

    def test_native_loopback_total_only_usage_known_total_unknown_evidence(self) -> None:
        # 协调者反例：供应商只报 total_tokens=11（无 prompt/completion）时，
        # 审计行如实记账 known 总量（SQLite normalized_total=11；读回 API
        # 用 legacy total_tokens 与 completeness/unknown_fields 披露分项缺
        # 报），rerank.attempts 的 usage_known 与 canonical 汇总同源为 True。
        self.response_body = json.dumps(
            {
                "choices": [
                    {
                        "message": {
                            "content": json.dumps(
                                {"order": ["600036", "600000", "000001"], "summary": "依据"}
                            )
                        },
                        "finish_reason": "stop",
                    }
                ],
                "usage": {"total_tokens": 11},
            }
        ).encode()
        result = self._screen(enable_model_rerank=True)
        self.assertEqual("applied", result["rerank"]["status"])
        evidence = result["rerank"]["attempts"]
        self.assertEqual(1, len(evidence))
        self.assertTrue(evidence[0]["usage_known"])
        self.assertIsInstance(evidence[0]["usage_record_id"], int)
        rows = self._rerank_rows()
        self.assertEqual(1, len(rows))
        self.assertEqual(11, rows[0]["total_tokens"])
        self.assertEqual("partial", rows[0]["completeness"])
        self.assertEqual(
            ["prompt_tokens", "completion_tokens"], rows[0]["unknown_fields"]
        )

    def test_native_loopback_out_of_range_usage_is_unknown_with_audit_row(self) -> None:
        # 协调者独立真实网关反例：usage.total_tokens=2**63 超过 SQLite 有
        # 符号 64 位上限。修复前：归一化把它当「已知用量」，审计行写入时
        # OverflowError 静默丢行（usage_known=true、record id null、观测
        # POST 无行）。修复后：超界计数与派生总量归一 invalid/unknown，但
        # 该次实际 POST 仍保留一条原始载荷审计行，与显式已知零可区分。
        self.response_body = json.dumps(
            {
                "choices": [
                    {
                        "message": {
                            "content": json.dumps(
                                {"order": ["600036", "600000", "000001"], "summary": "依据"}
                            )
                        },
                        "finish_reason": "stop",
                    }
                ],
                "usage": {"prompt_tokens": 12, "completion_tokens": 9, "total_tokens": 2**63},
            }
        ).encode()
        result = self._screen(enable_model_rerank=True)
        # 排列合法性与用量口径独立：合法排列仍采纳。
        self.assertEqual("applied", result["rerank"]["status"])
        evidence = result["rerank"]["attempts"]
        self.assertEqual(1, len(evidence))
        self.assertFalse(evidence[0]["usage_known"])
        self.assertIsInstance(evidence[0]["usage_record_id"], int)
        self.assertEqual(1, len(self.requests))
        rows = self._rerank_rows()
        self.assertEqual(1, len(rows))
        self.assertEqual("unknown", rows[0]["completeness"])
        self.assertEqual(
            ["prompt_tokens", "completion_tokens", "total_tokens"],
            rows[0]["unknown_fields"],
        )
        # 原始供应商载荷随唯一审计行保留（审计可查，非编造零）。
        from sqlalchemy import select as _select

        from src.storage import LLMUsage

        with self.db.session_scope() as session:
            audit_row = session.scalars(
                _select(LLMUsage).where(LLMUsage.call_type == ENTRY_SCREEN_RERANK)
            ).one()
            self.assertIsNotNone(audit_row.provider_usage_json)
            self.assertIn("9223372036854775808", audit_row.provider_usage_json)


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
