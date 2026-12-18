# -*- coding: utf-8 -*-
"""候选晋升真实链路集成：真实 uvicorn/HTTP + 已配置 loopback 模型 + 合成
行情回放。

覆盖协调者要求的浏览器可达行为：
- 未认证晋升 401 且零副作用；
- analysis 动作经真实任务队列执行到报告完成并入历史，同操作重试
  （完成后/重启后）不创建第二份报告；
- in-flight 挂起期间重试判 duplicate；
- promote 路由与 settings PUT 的真实交错竞态（Event 注入，转发原参
  数，无 service mock、无 sleep）。

数据/模型副作用全部来自受控 fixture；不做生产、桌面或付费模型调用。
"""

from __future__ import annotations

import json
import os
import socket
import tempfile
import threading
import time
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any, Callable, Dict, List
from unittest.mock import patch


import pandas as pd
import requests
import uvicorn

_MODEL_REPORT: Dict[str, Any] = {
    "stock_name": "候选验收样本",
    "sentiment_score": 53,
    "trend_prediction": "震荡",
    "operation_advice": "观望",
    "decision_type": "hold",
    "confidence_level": "中",
    "analysis_summary": "候选联动的本机验收报告。数据为确定性合成回放。",
    "risk_warning": "合成回放，不用于投资。",
}

_RUN_ID = "flowrun000001"
_INFLIGHT_RUN_ID = "flowrun000002"
_RESTART_RUN_ID = "flowrun000003"
_CANDIDATE = "600000"
_SESSION_DATE = "2026-12-18"


def _install_provider_fixture() -> Callable[[], None]:
    """合成日线回放 + 限定本地行情源（真实分析管线其余不变）。

    返回还原函数：恢复被覆盖的类方法原实现，避免同进程后续测试继承
    fixture 行情（经 addClassCleanup 注册）。
    """
    from data_provider.tencent_fetcher import TencentFetcher
    from data_provider.base import DataFetcherManager

    def historical_quotes(
        self: Any, stock_code: str, start_date: str, end_date: str
    ) -> pd.DataFrame:
        dates = pd.bdate_range(start_date, end_date)
        series = [
            {
                "date": day.date().isoformat(),
                "open": 10 + index * 0.015,
                "close": 10 + index * 0.015 + 0.05,
                "high": 10 + index * 0.015 + 0.12,
                "low": 10 + index * 0.015 - 0.08,
                "volume": 75_000_000 + index * 800,
                "amount": 780_000_000 + index * 7000,
            }
            for index, day in enumerate(dates)
        ]
        return pd.DataFrame(series)

    def only_local_quote_fixture(self: Any) -> List[Any]:
        return [TencentFetcher()]

    def fixture_stock_name(self: Any, code: str, *args: Any, **kwargs: Any) -> str:
        return f"候选验收样本 {code}"

    def fixture_indexes(self: Any, region: str = "cn") -> List[Any]:
        return []

    def fixture_market_breadth(self: Any, *, purpose: str = "unspecified") -> Dict[str, Any]:
        return {}

    originals: List[Any] = []

    def patch(target: Any, name: str, replacement: Any) -> None:
        originals.append((target, name, getattr(target, name)))
        setattr(target, name, replacement)

    patch(TencentFetcher, "_fetch_raw_data", historical_quotes)
    patch(DataFetcherManager, "_get_fetchers_snapshot", only_local_quote_fixture)
    patch(DataFetcherManager, "get_stock_name", fixture_stock_name)
    patch(DataFetcherManager, "get_main_indices", fixture_indexes)
    patch(DataFetcherManager, "get_market_stats", fixture_market_breadth)

    def restore() -> None:
        for target, name, original in originals:
            setattr(target, name, original)

    return restore


class _ModelFixtureHandler(BaseHTTPRequestHandler):
    """本机 OpenAI 兼容端点：固定报告响应，hold Event 可挂起流式回答。"""

    hold_analysis: threading.Event = threading.Event()
    calls: List[str] = []

    def do_POST(self) -> None:  # noqa: N802
        length = int(self.headers.get("Content-Length", "0"))
        request = json.loads(self.rfile.read(length) or b"{}")
        type(self).calls.append(self.path)
        if self.path != "/v1/chat/completions":
            self.send_error(404)
            return
        content = json.dumps(_MODEL_REPORT, ensure_ascii=False)
        messages = request.get("messages") or []
        rendered = json.dumps(messages, ensure_ascii=False)
        if "acceptance endpoint validation" not in rendered:
            # 分析生成请求：挂起点用于 in-flight 幂等验证。
            if type(self).hold_analysis.is_set():
                deadline = time.monotonic() + 60
                while type(self).hold_analysis.is_set() and time.monotonic() < deadline:
                    time.sleep(0.05)
        payload = {
            "id": "fixture",
            "object": "chat.completion",
            "created": 1,
            "model": request.get("model", "local-probe"),
            "choices": [
                {
                    "index": 0,
                    "finish_reason": "stop",
                    "message": {"role": "assistant", "content": content},
                }
            ],
            "usage": {"prompt_tokens": 1, "completion_tokens": 1, "total_tokens": 2},
        }
        body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, *_args: Any) -> None:
        pass


class _RaceGate:
    """把一次真实调用挂起在指定边界：转发原参数，只加同步点。"""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self.armed = threading.Event()
        self.entered = threading.Event()
        self.release = threading.Event()

    def trip_once(self, predicate: Any) -> bool:
        with self._lock:
            triggered = self.armed.is_set() and not self.entered.is_set() and predicate()
            if triggered:
                self.entered.set()
        return triggered

    def wait_entered(self, timeout: float = 10.0) -> None:
        if not self.entered.wait(timeout):
            raise AssertionError("被注入的调用未到达同步边界")

    def __enter__(self) -> "_RaceGate":
        return self

    def __exit__(self, *_exc: Any) -> None:
        self.release.set()


class PromotionFlowTestCase(unittest.TestCase):
    """真实 HTTP 服务上的晋升全链路（共享 server，按名序独立状态）。"""

    tmp: tempfile.TemporaryDirectory
    env_file: Path
    port: int
    base: str
    auth: requests.Session

    @classmethod
    def setUpClass(cls) -> None:
        cls.tmp = tempfile.TemporaryDirectory()
        cls.addClassCleanup(cls.tmp.cleanup)
        cls.env_file = Path(cls.tmp.name) / ".env"
        cls.db_path = Path(cls.tmp.name) / "dsa.sqlite"
        # 进程级状态（env / DB 单例 / 全局方法 patch / auth 缓存 / Config
        # 单例）先快照再经 addClassCleanup 还原：setup 中途失败同样清理。
        # flow 期间 setup_env 会把 .env 全部内容注入 os.environ（不止本套件
        # 显式设置的键），DatabaseManager 单例会被指向临时 DB——还原必须
        # 覆盖整体环境与单例本身，只恢复显式编辑过的键会泄漏 dotenv 注入
        # 值并让后续测试撞到已删除的临时库。
        cls._env_snapshot = dict(os.environ)
        from src.services.task_queue import AnalysisTaskQueue
        from src.storage import DatabaseManager

        cls._saved_db_instance = DatabaseManager._instance
        cls._saved_queue_instance = AnalysisTaskQueue._instance
        # 进入即隔离：单例先置 None 再做任何 seed/API 调用。DatabaseManager
        # 的 __new__ 会返回已初始化实例并忽略新 db_url——不隔离时 seed 行会
        # 写进原 DB、cleanup 还会 dispose 原 engine；队列同理，重启模拟的
        # _tasks.clear() 不得清到全局队列。
        DatabaseManager._instance = None
        AnalysisTaskQueue._instance = None
        # 恢复注册在 detach 边界：后续任何 setup 失败（如模型 loopback
        # 绑定 OSError）也必须还原原 DB/队列单例，不得让单例丢失。LIFO
        # 顺序不变——后注册的服务停止、fixture 还原仍先于本清理执行。
        cls.addClassCleanup(cls._restore_singletons_and_verify)
        cls.addClassCleanup(cls._restore_env_and_verify)

        model_server = ThreadingHTTPServer(("127.0.0.1", 0), _ModelFixtureHandler)
        cls.model_server = model_server
        # 构造成功即注册 socket 关闭：线程启动失败也能关闭已绑定端口；
        # LIFO 保证 cleanup 先 shutdown 停止 serve_forever 再 server_close。
        cls.addClassCleanup(model_server.server_close)
        cls.model_thread = threading.Thread(target=model_server.serve_forever, daemon=True)
        cls.model_thread.start()
        cls.addClassCleanup(model_server.shutdown)
        model_port = model_server.server_address[1]  # type: ignore[attr-defined]

        model_yaml = Path(cls.tmp.name) / "model.yaml"
        model_yaml.write_text(
            "model_list:\n"
            "  - model_name: openai/local-probe\n"
            "    litellm_params:\n"
            "      model: openai/local-probe\n"
            f"      api_base: http://127.0.0.1:{model_port}/v1\n"
            "      api_key: local-smoke-fixture-key\n",
            encoding="utf-8",
        )
        # 可选外联能力全部显式关闭（现有开关，保持离线确定性）：真实任务、
        # 持久化与适配器执行不受影响；残余出站由 loopback socket guard 兜底。
        cls.env_file.write_text(
            "SCREENING_BUILTIN_ENABLED=true\n"
            "ADMIN_AUTH_ENABLED=true\n"
            "ENABLED_MARKETS=cn\n"
            "ALPHASIFT_ENABLED=false\n"
            "STOCK_LIST=600519\n"
            "STOCK_INDEX_REMOTE_UPDATE_ENABLED=false\n"
            "AGENT_MODE=false\n"
            "DAILY_MARKET_CONTEXT_ENABLED=false\n"
            "ENABLE_REALTIME_QUOTE=false\n"
            "ENABLE_FUNDAMENTAL_PIPELINE=false\n"
            "SUPPLY_CHAIN_ANALYSIS_ENABLED=false\n"
            "RESEARCH_FRAMEWORK_ENABLED=false\n"
            "MARKET_REVIEW_ENABLED=false\n"
            "ENABLE_FILE_STORAGE=false\n"
            f"LITELLM_CONFIG={model_yaml}\n"
            "LITELLM_MODEL=openai/local-probe\n"
            "AGENT_LITELLM_MODEL=openai/local-probe\n",
            encoding="utf-8",
        )
        os.environ["ENV_FILE"] = str(cls.env_file)
        os.environ["DATABASE_PATH"] = str(cls.db_path)
        os.environ["LITELLM_CONFIG"] = str(model_yaml)
        os.environ["LITELLM_MODEL"] = "openai/local-probe"
        os.environ["AGENT_LITELLM_MODEL"] = "openai/local-probe"
        os.environ["LITELLM_LOCAL_MODEL_COST_MAP"] = "True"
        os.environ["NO_PROXY"] = "127.0.0.1,localhost"

        import src.auth as auth_mod

        auth_saved = (
            auth_mod._auth_enabled,
            auth_mod._session_secret,
            auth_mod._password_hash_salt,
            auth_mod._password_hash_stored,
        )
        auth_mod._auth_enabled = None
        auth_mod._session_secret = None
        auth_mod._password_hash_salt = None
        auth_mod._password_hash_stored = None
        auth_mod._load_credential_from_file()
        cls.addClassCleanup(cls._restore_auth, auth_mod, auth_saved)

        cls.addClassCleanup(_install_provider_fixture())
        cls.addClassCleanup(cls._install_race_patch())
        cls.addClassCleanup(cls._install_loopback_socket_guard())
        # 清理为 LIFO：服务先停、Config 单例重置，然后关闭 fixture 引擎与
        # 线程池并恢复原 DB/队列单例（注册在上方 detach 边界），最后才删除
        # 临时目录（含临时 DB 文件）。
        from src.config import Config

        Config.reset_instance()
        cls.addClassCleanup(Config.reset_instance)
        cls._seed_run()
        cls._start_server()

        # 真实登录：首次设置管理员密码，取得会话 cookie。
        cls.auth = requests.Session()
        login = cls.auth.post(
            f"{cls.base}/api/v1/auth/login",
            json={"password": "flow-fixture-pass", "passwordConfirm": "flow-fixture-pass"},
            timeout=10,
        )
        assert login.status_code == 200, login.text

    @classmethod
    def _restore_env_and_verify(cls) -> None:
        """整体还原 os.environ 并证明与 flow 前快照一致。

        setup_env 注入的 dotenv 内容、litellm 运行时注入（如
        TIKTOKEN_CACHE_DIR）等 flow 期间的一切环境变化在此整体清除；
        清除后允许的残留只有 pytest 运行期 bookkeeping 键（PYTEST_ 前缀）。
        断言消息只含键名，不回显任何环境值（凭据护栏）。
        """
        os.environ.clear()
        os.environ.update(cls._env_snapshot)
        restored = dict(os.environ)
        extra = [
            key
            for key in restored
            if key not in cls._env_snapshot and not key.startswith("PYTEST_")
        ]
        assert not extra, f"flow 后环境仍有非快照键: {extra}"
        changed = [
            key
            for key in cls._env_snapshot
            if restored.get(key) != cls._env_snapshot[key]
        ]
        assert not changed, f"flow 后既有环境变量未还原: {changed}"

    @classmethod
    def _restore_singletons_and_verify(cls) -> None:
        """先关闭 fixture 专属单例资源，再恢复原 DB/队列单例并证明一致。

        服务已停、fixture 引擎与线程池已关闭后临时 DB 才被删除
        （tmp.cleanup 最后执行）：同进程后续测试拿回原实例，或在其自身
        DATABASE_PATH 上重建。
        """
        from src.services.task_queue import AnalysisTaskQueue
        from src.storage import DatabaseManager

        fixture_db = DatabaseManager._instance
        if fixture_db is not None and fixture_db._engine is not None:
            fixture_db._engine.dispose()
        fixture_queue = AnalysisTaskQueue._instance
        if fixture_queue is not None:
            fixture_queue.shutdown()
        DatabaseManager._instance = cls._saved_db_instance
        AnalysisTaskQueue._instance = cls._saved_queue_instance
        assert DatabaseManager._instance is cls._saved_db_instance, (
            "flow 后 DatabaseManager 单例未恢复"
        )
        assert AnalysisTaskQueue._instance is cls._saved_queue_instance, (
            "flow 后 AnalysisTaskQueue 单例未恢复"
        )

    @classmethod
    def _install_loopback_socket_guard(cls) -> Any:
        """兜底阻断剩余出站连接：fixture 全链路（uvicorn、模型端点、
        requests）都在 127.0.0.1；可选开关之外的隐性出网在此显式失败。"""
        import socket as socket_mod

        original_connect = socket_mod.socket.connect

        def loopback_only_connect(self: Any, address: Any) -> Any:
            if isinstance(address, tuple) and address and isinstance(address[0], str):
                if address[0] not in ("127.0.0.1", "localhost", "::1"):
                    raise AssertionError(f"flow fixture 阻断出站连接: {address!r}")
            return original_connect(self, address)

        socket_mod.socket.connect = loopback_only_connect  # type: ignore[method-assign]

        def restore() -> None:
            socket_mod.socket.connect = original_connect  # type: ignore[method-assign]

        return restore

    @staticmethod
    def _restore_auth(
        auth_mod: Any,
        auth_saved: Any,
    ) -> None:
        (
            auth_mod._auth_enabled,
            auth_mod._session_secret,
            auth_mod._password_hash_salt,
            auth_mod._password_hash_stored,
        ) = auth_saved

    @classmethod
    def tearDownClass(cls) -> None:
        # 进程级还原全部由 addClassCleanup 执行（setup 失败同样生效）；
        # 这里只做需要立即释放的服务器资源之外的兜底。
        cls._stop_server()

    # --- server 生命周期 ---

    @classmethod
    def _start_server(cls) -> None:
        from api.app import create_app

        listener = socket.socket()
        listener.bind(("127.0.0.1", 0))
        cls.port = listener.getsockname()[1]  # type: ignore[attr-defined]
        config = uvicorn.Config(create_app(), log_level="error")
        cls.server = uvicorn.Server(config)
        cls.server_thread = threading.Thread(
            target=cls.server.run, kwargs={"sockets": [listener]}, daemon=True
        )
        cls.server_thread.start()
        # 停止清理在启动后立即注册（先于就绪等待）：就绪等待超时抛出时
        # uvicorn 也必须被停掉，不得泄漏服务线程。
        cls.addClassCleanup(cls._stop_server)
        cls.base = f"http://127.0.0.1:{cls.port}"
        # 就绪等待复用仓库既有 uvicorn startup 信号模式（同
        # tests/test_report_usage_attribution.py）：lifespan startup 完成
        # 即完全可服务，不做 HTTP 轮询——hosted CI 实锤的单次 1s 读超时
        # 无从在就绪阶段逃逸 setup。
        deadline = time.monotonic() + 30
        while not cls.server.started:
            if time.monotonic() >= deadline:
                raise AssertionError("uvicorn 服务未在超时内就绪")
            time.sleep(0.01)

    @classmethod
    def _stop_server(cls) -> None:
        server = getattr(cls, "server", None)
        if server is None:
            return
        server.should_exit = True
        cls.server_thread.join(timeout=15)
        cls.server = None  # type: ignore[assignment]

    @classmethod
    def _install_race_patch(cls) -> Any:
        """覆盖 ConfigManager.read_snapshot 加竞态同步点，返回还原函数。"""
        cls.read_gate = _RaceGate()
        from src.core.config_manager import ConfigManager

        original_read_snapshot = ConfigManager.read_snapshot
        gate = cls.read_gate

        def staged_read_snapshot(manager: Any, *args: Any, **kwargs: Any):
            values = original_read_snapshot(manager, *args, **kwargs)
            stock_list = values[0].get("STOCK_LIST", "")
            triggered = gate.trip_once(lambda: stock_list == "600519")
            if triggered:
                gate.release.wait(20)
            return values

        ConfigManager.read_snapshot = staged_read_snapshot  # type: ignore[method-assign]

        def restore() -> None:
            ConfigManager.read_snapshot = original_read_snapshot  # type: ignore[method-assign]

        return restore

    @classmethod
    def _seed_run(cls) -> None:
        from src.storage import DatabaseManager, ScreeningRun
        from src.repositories.screening_repo import ScreeningRunRepository
        from src.services.screening import builtin_engine

        # 权威日历动态取当前有效会话日：晋升资格判定用生产时钟，套件
        # 在任何交易日/时段运行都成立（run 始终属于当前有效会话）。
        current_session = builtin_engine.effective_session_date()
        db = DatabaseManager(db_url=f"sqlite:///{cls.db_path}")
        result = {
            "persisted": True,
            "session_date": current_session,
            "candidates": [{"rank": 1, "code": _CANDIDATE, "name": "候选验收样本"}],
        }
        repo = ScreeningRunRepository(db_manager=db)
        for run_id in (_RUN_ID, _INFLIGHT_RUN_ID, _RESTART_RUN_ID):
            repo.save(
                ScreeningRun(
                    run_id=run_id,
                    engine="builtin",
                    market="cn",
                    strategy="dual_low",
                    strategy_version="1.2",
                    status="completed",
                    snapshot_source="eastmoney_clist",
                    snapshot_as_of="2026-12-18T10:31:00+08:00",
                    snapshot_observed_at="2026-12-18T10:30:00+08:00",
                    snapshot_phase="intraday",
                    session_date=current_session,
                    snapshot_count=100,
                    eligible_count=90,
                    after_filter_count=1,
                    candidate_count=1,
                    params_json="{}",
                    result_json=json.dumps(result, ensure_ascii=False),
                )
            )

    # --- 客户端辅助 ---

    def _promote(self, body: Dict[str, Any], *, auth: bool = True, run_id: str = _RUN_ID):
        client = self.auth if auth else requests.Session()
        return client.post(
            f"{self.base}/api/v1/alphasift/screen/runs/{run_id}/promote",
            json=body,
            timeout=30,
        )

    def _watchlist(self) -> List[str]:
        response = self.auth.get(f"{self.base}/api/v1/stocks/watchlist", timeout=10)
        response.raise_for_status()
        return list(response.json()["stock_codes"])

    def _put_settings(self, codes: str, version: str):
        return self.auth.put(
            f"{self.base}/api/v1/system/config",
            json={
                "config_version": version,
                "items": [{"key": "STOCK_LIST", "value": codes}],
            },
            timeout=30,
        )

    def _get_version(self) -> str:
        response = self.auth.get(f"{self.base}/api/v1/system/config", timeout=10)
        response.raise_for_status()
        return str(response.json()["config_version"])

    def _reset_stock_list(self) -> None:
        self._put_settings("600519", self._get_version()).raise_for_status()

    def _wait_task(self, task_id: str, timeout: float = 90.0) -> Dict[str, Any]:
        task: Dict[str, Any] = {}
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            response = self.auth.get(
                f"{self.base}/api/v1/analysis/status/{task_id}", timeout=10
            )
            response.raise_for_status()
            task = response.json()
            if task["status"] in ("completed", "failed"):
                return task
            time.sleep(0.3)
        raise AssertionError(f"任务 {task_id} 未在超时内完成: {task}")

    # --- 用例（unittest 按名序执行） ---

    def test_01_unauthenticated_promote_gets_401_without_side_effects(self) -> None:
        watchlist_before = self._watchlist()
        response = self._promote(
            {"action": "analysis", "codes": [_CANDIDATE]}, auth=False
        )
        self.assertEqual(401, response.status_code)
        self.assertEqual(watchlist_before, self._watchlist())
        from src.repositories.screening_repo import ScreeningPromotionRepository
        from src.storage import DatabaseManager

        repo = ScreeningPromotionRepository(db_manager=DatabaseManager.get_instance())
        self.assertEqual([], repo.list_for_run(run_id=_RUN_ID, action="analysis"))

    def test_02_watchlist_promotion_roundtrip(self) -> None:
        self._reset_stock_list()
        response = self._promote({"action": "watchlist", "codes": [_CANDIDATE]})
        self.assertEqual(200, response.status_code, response.text)
        self.assertEqual("added", response.json()["items"][0]["status"])
        self.assertIn(_CANDIDATE, self._watchlist())
        repeat = self._promote({"action": "watchlist", "codes": [_CANDIDATE]})
        self.assertEqual("duplicate", repeat.json()["items"][0]["status"])
        self._reset_stock_list()

    def test_03_analysis_creates_report_and_repeat_is_stable(self) -> None:
        self._reset_stock_list()
        response = self._promote({"action": "analysis", "codes": [_CANDIDATE]})
        self.assertEqual(200, response.status_code, response.text)
        item = response.json()["items"][0]
        self.assertEqual("submitted", item["status"])
        task_id = item["task_id"]
        task = self._wait_task(task_id)
        self.assertEqual("completed", task["status"], task)
        self.assertIn("候选联动的本机验收报告", json.dumps(task, ensure_ascii=False))

        history = self.auth.get(
            f"{self.base}/api/v1/history",
            params={"stock_code": _CANDIDATE, "normal_only": "true"},
            timeout=10,
        )
        history.raise_for_status()
        self.assertIn(task_id, json.dumps(history.json(), ensure_ascii=False))

        repeat = self._promote({"action": "analysis", "codes": [_CANDIDATE]})
        self.assertEqual(200, repeat.status_code, repeat.text)
        repeat_item = repeat.json()["items"][0]
        self.assertEqual("already_promoted", repeat_item["status"])
        self.assertEqual(task_id, repeat_item["existing_task_id"])

    def test_04_inflight_hold_reports_duplicate_then_already(self) -> None:
        self._reset_stock_list()
        _ModelFixtureHandler.hold_analysis.set()
        try:
            held = self._promote(
                {"action": "analysis", "codes": [_CANDIDATE]}, run_id=_INFLIGHT_RUN_ID
            )
            self.assertEqual(200, held.status_code, held.text)
            held_task = held.json()["items"][0]["task_id"]
            deadline = time.monotonic() + 30
            while time.monotonic() < deadline:
                status = self.auth.get(
                    f"{self.base}/api/v1/analysis/status/{held_task}", timeout=10
                ).json()["status"]
                if status == "processing":
                    break
                time.sleep(0.2)
            while_held = self._promote(
                {"action": "analysis", "codes": [_CANDIDATE]}, run_id=_INFLIGHT_RUN_ID
            )
            self.assertEqual("duplicate", while_held.json()["items"][0]["status"])
            self.assertEqual(
                held_task, while_held.json()["items"][0]["existing_task_id"]
            )
            _ModelFixtureHandler.hold_analysis.clear()
            task = self._wait_task(held_task)
            self.assertEqual("completed", task["status"], task)
        finally:
            _ModelFixtureHandler.hold_analysis.clear()
        after = self._promote(
            {"action": "analysis", "codes": [_CANDIDATE]}, run_id=_INFLIGHT_RUN_ID
        )
        self.assertEqual(
            "already_promoted", after.json()["items"][0]["status"]
        )

    def test_05_settings_race_with_promotion_route(self) -> None:
        """promote 路由与 settings PUT 真实交错：两个编辑都保留。"""
        self._reset_stock_list()
        version = self._get_version()
        with self.read_gate as gate:
            gate.armed.set()
            promote_thread = threading.Thread(
                target=self._promote,
                args=({"action": "watchlist", "codes": [_CANDIDATE]},),
            )
            promote_thread.start()
            gate.wait_entered()
            wrote = self._put_settings("600519,600036", version)
            self.assertEqual(200, wrote.status_code, wrote.text)
            gate.release.set()
            promote_thread.join(timeout=30)
        self.assertFalse(promote_thread.is_alive())
        codes = self._watchlist()
        self.assertIn("600036", codes)  # settings 编辑幸存
        self.assertIn(_CANDIDATE, codes)  # 晋升编辑幸存

    def test_06_restart_semantics_keeps_idempotent_receipt(self) -> None:
        """重启语义（独立成立）：真实报告完成后清空队列内存，同操作重试
        指向同一报告，不创建第二份。"""
        from src.services.task_queue import get_task_queue
        from src.storage import DatabaseManager

        self._reset_stock_list()
        response = self._promote(
            {"action": "analysis", "codes": [_CANDIDATE]}, run_id=_RESTART_RUN_ID
        )
        self.assertEqual(200, response.status_code, response.text)
        item = response.json()["items"][0]
        task_id = item["task_id"] or item["existing_task_id"]
        task = self._wait_task(task_id)
        self.assertEqual("completed", task["status"], task)
        db = DatabaseManager.get_instance()
        self.assertTrue(db.get_analysis_history(query_id=task_id, limit=1))

        # 服务重启后的内存状态等价：任务队列内存清空，账本与历史持久化
        # 在同一 DB 中不受影响。
        queue = get_task_queue()
        with queue._data_lock:
            queue._tasks.clear()
            queue._analyzing_stocks.clear()
            queue._futures.clear()

        repeat = self._promote(
            {"action": "analysis", "codes": [_CANDIDATE]}, run_id=_RESTART_RUN_ID
        )
        self.assertEqual(200, repeat.status_code, repeat.text)
        repeat_item = repeat.json()["items"][0]
        self.assertEqual("already_promoted", repeat_item["status"])
        self.assertEqual(task_id, repeat_item["existing_task_id"])
        self.assertEqual(0, len(queue._analyzing_stocks))


class PromotionFlowSetupFailureIsolationTest(unittest.TestCase):
    """setUpClass 中途失败不得丢失进程级状态（回归：单例 detach 与清理注册
    之间曾存在窗口——注入的模型 loopback 绑定 OSError 会让 doClassCleanups
    丢失原 DB/队列单例）。哨兵单例使断言与套件上下文无关。"""

    def test_setup_failure_restores_singletons_and_env(self) -> None:
        from src.services.task_queue import AnalysisTaskQueue
        from src.storage import DatabaseManager

        class _SentinelDB:
            _engine = None

        class _SentinelQueue:
            def shutdown(self) -> None:
                pass

        saved_db = DatabaseManager._instance
        saved_queue = AnalysisTaskQueue._instance
        sentinel_db = _SentinelDB()
        sentinel_queue = _SentinelQueue()
        env_snapshot = dict(os.environ)
        DatabaseManager._instance = sentinel_db
        AnalysisTaskQueue._instance = sentinel_queue

        def injected_bind_failure(*_args: Any, **_kwargs: Any) -> Any:
            raise OSError("injected model loopback bind failure")

        try:
            with patch(
                "tests.test_screening_promotion_flow.ThreadingHTTPServer",
                injected_bind_failure,
            ):
                with self.assertRaises(OSError):
                    PromotionFlowTestCase.setUpClass()
                # unittest 在 setUpClass 失败后正是执行 doClassCleanups。
                PromotionFlowTestCase.doClassCleanups()

            self.assertIs(sentinel_db, DatabaseManager._instance)
            self.assertIs(sentinel_queue, AnalysisTaskQueue._instance)
            # 仍做整体环境比对，但失败输出只含键名，不回显任何环境值
            # （凭据护栏，与 _restore_env_and_verify 同一约定）。
            current_env = dict(os.environ)
            extra_env_keys = sorted(
                key for key in current_env if key not in env_snapshot
            )
            changed_env_keys = sorted(
                key for key in env_snapshot if env_snapshot[key] != current_env.get(key)
            )
            self.assertFalse(
                extra_env_keys, f"环境残留非快照键: {extra_env_keys}"
            )
            self.assertFalse(
                changed_env_keys, f"既有环境变量未还原: {changed_env_keys}"
            )
        finally:
            DatabaseManager._instance = saved_db
            AnalysisTaskQueue._instance = saved_queue


if __name__ == "__main__":
    unittest.main()
