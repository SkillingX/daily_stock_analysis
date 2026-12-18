# -*- coding: utf-8 -*-
"""热点摘要路由回归（#182）。

runtime profile（``LLM_NATIVE_TRANSPORT=native`` + 可接管部署）决定
native 路由；模型失败直落本地摘要（不再叠加 LiteLLM 二次尝试）并以
``summary_source`` 与 source_errors 如实披露回退。
"""

from __future__ import annotations

import json
import unittest
from typing import Any
from unittest.mock import patch

from src.config import Config
from src.llm.native_transport import NativeHTTPError
from src.services import alphasift_service


def _native_config(**overrides: Any) -> Config:
    return Config(
        litellm_model="openai/local-probe",
        llm_native_transport="native",
        llm_model_list=[
            {
                "model_name": "openai/local-probe",
                "litellm_params": {
                    "model": "openai/local-probe",
                    "api_base": "http://127.0.0.1:9/v1",
                    "api_key": "k",
                },
            }
        ],
        minimax_reasoning_effort="low",
        **overrides,
    )


_SNIPPET = "材料替代带动钼深加工订单增长"


class HotspotSummaryRoutingTestCase(unittest.TestCase):
    def test_native_profile_routes_shared_native_shim(self) -> None:
        config = _native_config()
        captured: dict[str, Any] = {}

        def fake_native(plan, call_kwargs, *, config, logger=None):
            captured["messages"] = call_kwargs["messages"]
            return "材料替代推动钼产业，深加工订单增长得到本机模型核验。"

        with patch(
            "src.services.alphasift_service.resolve_opted_in_native_plan",
            return_value=object(),
        ) as resolve_mock, patch(
            "src.services.alphasift_service.native_completion_text",
            side_effect=fake_native,
        ):
            text, source = alphasift_service._summarize_hotspot_news_event(
                topic="钼", title="", snippet=_SNIPPET, config=config
            )
        self.assertEqual(source, "model")
        self.assertIn("本机模型核验", text)
        resolve_mock.assert_called_once()
        messages_text = str(captured["messages"])
        # substantially same prompt：fixture 网关以题材催化摘要短语触发。
        self.assertIn("热点题材催化摘要", messages_text)
        self.assertIn("材料替代", messages_text)

    def test_native_failure_falls_back_to_local_without_litellm_retry(self) -> None:
        config = _native_config()
        with patch(
            "src.services.alphasift_service.resolve_opted_in_native_plan",
            return_value=object(),
        ), patch(
            "src.services.alphasift_service.native_completion_text",
            side_effect=NativeHTTPError("provider rejected", status_code=503),
        ), patch(
            "src.services.alphasift_service._alphasift_litellm_headers"
        ) as headers_mock, patch("litellm.completion") as litellm_mock:
            text, source = alphasift_service._summarize_hotspot_news_event(
                topic="钼", title="", snippet=_SNIPPET, config=config
            )
        # 失败直落本地摘要（local），不叠加 LiteLLM 二次尝试。
        self.assertEqual(source, "local")
        self.assertTrue(text)
        headers_mock.assert_not_called()
        litellm_mock.assert_not_called()

    def test_non_native_profile_keeps_litellm_route(self) -> None:
        config = Config(litellm_model="openai/local-probe", llm_native_transport="")

        class _FakeResponse(dict):
            def __init__(self) -> None:
                super().__init__(
                    choices=[{"message": {"content": "本地外的模型摘要。"}}]
                )

        with patch(
            "src.services.alphasift_service.resolve_opted_in_native_plan",
            return_value=None,
        ), patch(
            "src.services.alphasift_service._alphasift_litellm_headers"
        ), patch(
            "litellm.completion", return_value=_FakeResponse()
        ) as litellm_mock:
            text, source = alphasift_service._summarize_hotspot_news_event(
                topic="钼", title="", snippet=_SNIPPET, config=config
            )
        self.assertEqual(source, "model")
        self.assertIn("模型摘要", text)
        litellm_mock.assert_called_once()


class HotspotDetailLoopbackTestCase(unittest.TestCase):
    """物理 loopback：native 摘要成功→503 拒绝→本地回退如实披露。

    fixture 显式 ``SCREENING_BUILTIN_ENABLED=true``：无论外部 AlphaSift
    是否安装在当前 Python 环境，都确定走 compat 内置 provider（DSA 板块
    输入 + 本地搜索），外部 helper 不参与。全部东财/THS 成分与信息源按
    provider 方法密封；``requests.Session.request`` 整体熔断兜底（native
    走 httpx 实际打到本机 loopback 网关）。attempt 审计经
    ``database_path`` 绑定临时 DB，不触碰共享 cwd 存储。
    """

    def setUp(self) -> None:
        import threading
        from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
        import tempfile
        from pathlib import Path

        self._tmpdir = tempfile.TemporaryDirectory()
        tmp_path = Path(self._tmpdir.name)
        # 缓存命名空间与 attempt 审计 DB 均绑定临时目录（不写共享 cwd 存储）。
        self._data_dir_patcher = patch.dict(
            "os.environ",
            {
                "ALPHASIFT_DATA_DIR": str(tmp_path / "alpha-cache"),
                "DATABASE_PATH": str(tmp_path / "loopback-db" / "stock_analysis.db"),
            },
        )
        self._data_dir_patcher.start()

        state = {"reject": False, "posts": 0}
        self._state = state
        summary_text = "材料替代推动钼产业，深加工订单增长得到本机模型核验。"

        class Handler(BaseHTTPRequestHandler):
            def do_POST(self):
                state["posts"] += 1
                length = int(self.headers.get("Content-Length", 0))
                self.rfile.read(length)
                if state["reject"]:
                    self.send_response(503)
                    self.end_headers()
                    self.wfile.write(b'{"error":{"message":"rejected"}}')
                    return
                body = json.dumps(
                    {
                        "choices": [
                            {"message": {"content": summary_text}, "finish_reason": "stop"}
                        ]
                    }
                ).encode("utf-8")
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            def log_message(self, *_args):
                pass

        self._server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        threading.Thread(target=self._server.serve_forever, daemon=True).start()
        gateway = f"http://127.0.0.1:{self._server.server_port}/v1"
        self._config = Config(
            alphasift_enabled=True,
            # 显式内置路径：compat 内置 provider 不依赖外部包安装状态。
            screening_builtin_enabled=True,
            database_path=str(tmp_path / "loopback-db" / "stock_analysis.db"),
            litellm_model="openai/local-probe",
            llm_native_transport="native",
            llm_model_list=[
                {
                    "model_name": "openai/local-probe",
                    "litellm_params": {
                        "model": "openai/local-probe",
                        "api_base": gateway,
                        "api_key": "loopback-key",
                    },
                }
            ],
            minimax_api_keys=["fixture-news-key"],
            minimax_reasoning_effort="low",
        )

    def tearDown(self) -> None:
        self._data_dir_patcher.stop()
        self._server.shutdown()
        self._server.server_close()
        self._tmpdir.cleanup()

    def _patch_sources(self):
        import pandas as pd
        from src.search_service import SearchResponse, SearchResult

        def board_rows(self, *args, **kwargs):
            return pd.DataFrame(
                [
                    {
                        "板块名称": "钼",
                        "涨跌幅": 7.4,
                        "板块异动总次数": 252,
                        "板块异动最频繁个股及所属类型-股票名称": "钼产业样本",
                        "板块异动最频繁个股及所属类型-股票代码": "600002",
                    }
                ]
            )

        def no_rows(*_args, **_kwargs):
            return pd.DataFrame()

        def no_info(*_args, **_kwargs):
            return {}

        def search_news(self, code, name, **_kwargs):
            if name != "钼":
                return SearchResponse(name, [], "fixture")
            return SearchResponse(
                name,
                [
                    SearchResult(
                        "材料替代带动钼深加工订单",
                        "材料替代推动小金属，钼产业深加工订单增长。",
                        "https://fixture.invalid/hotspot",
                        "热点验收消息",
                        "2026-12-18",
                    )
                ],
                "fixture",
            )

        def sealed_outbound(*_args, **_kwargs):
            raise AssertionError("hermetic fixture：不得出现 requests 出站请求")

        return (
            patch.object(
                alphasift_service.DsaEastMoneyHotspotProvider,
                "_fetch_board_changes_raw",
                board_rows,
            ),
            patch.object(
                alphasift_service.DsaEastMoneyHotspotProvider,
                "_fetch_eastmoney_constituents",
                no_rows,
            ),
            patch.object(
                alphasift_service.DsaEastMoneyHotspotProvider,
                "_fetch_ths_constituents",
                no_rows,
            ),
            patch.object(
                alphasift_service.DsaEastMoneyHotspotProvider,
                "_fetch_ths_info",
                no_info,
            ),
            patch.object(
                alphasift_service.DsaEastMoneyHotspotProvider,
                "_fallback_constituents",
                no_rows,
            ),
            patch.object(
                alphasift_service.DsaEastMoneyHotspotProvider,
                "_related_hotspot_constituents",
                no_rows,
            ),
            patch(
                "src.search_service.SearchService.search_stock_news",
                search_news,
            ),
            # 兜底密封：任何绕过 provider 方法 patch 的 requests 出站都失败。
            patch("requests.Session.request", side_effect=sealed_outbound),
        )

    def test_native_success_then_rejection_discloses_fallback(self) -> None:
        import contextlib
        import litellm

        patches = self._patch_sources()
        service = alphasift_service.AlphaSiftService(self._config)
        guard = patch.object(
            litellm,
            "completion",
            side_effect=AssertionError("native 路由不得触达 LiteLLM"),
        )
        # 外部 helper 保险丝：compat 内置路径不得导入 alphasift.hotspot。
        external_helper_guard = patch.object(
            alphasift_service,
            "_import_alphasift_hotspot",
            side_effect=AssertionError("compat 内置路径不得导入外部 AlphaSift helper"),
        )
        with contextlib.ExitStack() as stack:
            for entry in (*patches, guard, external_helper_guard):
                stack.enter_context(entry)
            detail = service.hotspot_detail(topic="钼", provider="akshare", refresh=True)
        events = [
            event
            for event in detail.get("route") or []
            if isinstance(event, dict) and event.get("title") == "消息催化"
        ]
        self.assertEqual(len(events), 1)
        self.assertEqual(events[0]["summary_source"], "model")
        self.assertIn("本机模型核验", events[0]["description"])
        # 新闻 provider 的 source/URL 不被摘要来源披露覆盖。
        self.assertEqual(events[0]["source"], "热点验收消息")
        self.assertFalse(
            any("hotspot_summary_fallback" in e for e in detail.get("source_errors") or [])
        )

        # provider 拒绝（503）：直落本地摘要并如实披露，不经 LiteLLM 二次尝试。
        self._state["reject"] = True
        with contextlib.ExitStack() as stack:
            for entry in (*patches, guard, external_helper_guard):
                stack.enter_context(entry)
            rejected = service.hotspot_detail(topic="钼", provider="akshare", refresh=True)
        local_events = [
            event
            for event in rejected.get("route") or []
            if isinstance(event, dict) and event.get("title") == "消息催化"
        ]
        self.assertEqual(local_events[0]["summary_source"], "local")
        self.assertNotIn("本机模型核验", local_events[0]["description"])
        self.assertTrue(local_events[0]["description"])
        self.assertTrue(
            any("hotspot_summary_fallback" in e for e in rejected.get("source_errors") or [])
        )
        # 物理模型恰好收到两次预期调用（成功一次 + 拒绝一次）。
        self.assertEqual(self._state["posts"], 2)


if __name__ == "__main__":
    unittest.main()
