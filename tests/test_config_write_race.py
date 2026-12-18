# -*- coding: utf-8 -*-
"""settings 与 watchlist 突变共享写契约的并发回归。

在真实 uvicorn/HTTP 上复现协调者的丢失更新反例并锁定修复后的契约：
- watchlist 侧的列表读取与版本读取必须来自同一次快照读，并在写冲突
  时以幂等合并重试收敛——两个被接受的编辑都保留。
- settings PUT 在外层预检查通过后、写入被并发抢先后，锁内 CAS 返回
  409，成功写幸存。

并发注入只包一层转发原参数的 Event 同步（真实读写全部发生），不 mock
服务/队列，不依赖任意 sleep。
"""

from __future__ import annotations

import os
import socket
import tempfile
import threading
import time
import unittest
from unittest.mock import patch
from pathlib import Path
from typing import Any, Callable, Optional

import requests
import uvicorn

from src.core.config_manager import ConfigManager

_INITIAL_LIST = "600519,600036"
_SETTINGS_LIST_EDIT = "600519,300750"
_CANDIDATE_ADD = "600001"


class _RaceGate:
    """把一次真实调用挂起在指定边界：转发原参数，只加同步点。"""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self.armed = threading.Event()
        self.entered = threading.Event()
        self.release = threading.Event()

    def trip_once(self, predicate: Callable[[], bool]) -> bool:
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


class ConfigWriteRaceTestCase(unittest.TestCase):
    """真实 HTTP 上的 settings/watchlist 双向竞态。"""

    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.env_file = Path(self._tmp.name) / ".env"
        self.db_path = Path(self._tmp.name) / "dsa.sqlite"
        self._saved_env = {
            key: os.environ.get(key) for key in ("ENV_FILE", "DATABASE_PATH")
        }
        os.environ["ENV_FILE"] = str(self.env_file)
        os.environ["DATABASE_PATH"] = str(self.db_path)

        from src.config import Config

        Config.reset_instance()
        self.read_gate = _RaceGate()
        self.cas_gate = _RaceGate()
        self.map_gate = _RaceGate()
        self._patch_gates()

        from api.app import create_app

        listener = socket.socket()
        listener.bind(("127.0.0.1", 0))
        self.port = listener.getsockname()[1]
        config = uvicorn.Config(create_app(), log_level="error")
        server = uvicorn.Server(config)
        self._thread = threading.Thread(
            target=server.run, kwargs={"sockets": [listener]}, daemon=True
        )
        self._thread.start()
        self._server = server
        self._wait_ready()
        self.base = f"http://127.0.0.1:{self.port}/api/v1"

    def tearDown(self) -> None:
        self._server.should_exit = True
        self._thread.join(timeout=15)
        for target, name, original in self._originals:
            setattr(target, name, original)
        from src.config import Config

        Config.reset_instance()
        for key, value in self._saved_env.items():
            if value is None:
                os.environ.pop(key, None)
            else:
                os.environ[key] = value
        self._tmp.cleanup()

    # --- 注入（wrapper 只同步时序，读写全部走真实实现） ---

    def _patch_gates(self) -> None:
        original_apply = ConfigManager.apply_updates
        original_read_map = ConfigManager.read_config_map
        original_read_snapshot = ConfigManager.read_snapshot
        read_gate, cas_gate, map_gate = self.read_gate, self.cas_gate, self.map_gate

        def staged_read_snapshot(manager: ConfigManager, *args: Any, **kwargs: Any):
            values = original_read_snapshot(manager, *args, **kwargs)
            stock_list = values[0].get("STOCK_LIST", "")
            triggered = read_gate.trip_once(lambda: stock_list == _INITIAL_LIST)
            if triggered:
                # 窗口 B：一致快照已完成（锁已释放）、突变写入尚未发生，
                # settings 编辑在此插入后，突变必须以合并重试收敛。
                read_gate.release.wait(10)
            return values

        def staged_apply(manager: ConfigManager, updates, *args: Any, **kwargs: Any):
            triggered = cas_gate.trip_once(
                lambda: any(
                    str(key).upper() == "STOCK_LIST"
                    and str(value) == _SETTINGS_LIST_EDIT
                    for key, value in updates
                )
            )
            if triggered:
                cas_gate.release.wait(10)
            return original_apply(manager, updates, *args, **kwargs)

        def staged_read_map(manager: ConfigManager, *args: Any, **kwargs: Any):
            values = original_read_map(manager, *args, **kwargs)
            triggered = map_gate.trip_once(
                lambda: values.get("STOCK_LIST", "") == _INITIAL_LIST
            )
            if triggered:
                # 窗口 A：挂在一致读锁内的内容读取之后、版本读取之前。
                # 修复前该间隙可被 settings 写入插入；修复后锁串行化。
                map_gate.release.wait(10)
            return values

        self._originals = (
            (ConfigManager, "apply_updates", original_apply),
            (ConfigManager, "read_config_map", original_read_map),
            (ConfigManager, "read_snapshot", original_read_snapshot),
        )
        setattr(ConfigManager, "apply_updates", staged_apply)
        setattr(ConfigManager, "read_config_map", staged_read_map)
        setattr(ConfigManager, "read_snapshot", staged_read_snapshot)

    def _wait_ready(self, timeout: float = 20.0) -> None:
        # 就绪语义与 tests/test_screening_promotion_flow.py 一致：uvicorn
        # startup 信号驱动，不做 HTTP 轮询——hosted CI 实锤的单次 1s 读
        # 超时无从在就绪阶段逃逸 setup。
        deadline = time.monotonic() + timeout
        while not self._server.started:
            if time.monotonic() >= deadline:
                raise AssertionError("uvicorn 服务未在超时内就绪")
            time.sleep(0.01)

    # --- 客户端 ---

    def _put_settings(self, codes: str, version: str) -> requests.Response:
        return requests.put(
            f"{self.base}/system/config",
            json={
                "config_version": version,
                "items": [{"key": "STOCK_LIST", "value": codes}],
            },
            timeout=15,
        )

    def _get_version(self) -> str:
        response = requests.get(f"{self.base}/system/config", timeout=10)
        response.raise_for_status()
        return str(response.json()["config_version"])

    def _get_watchlist(self) -> list[str]:
        response = requests.get(f"{self.base}/stocks/watchlist", timeout=10)
        response.raise_for_status()
        return list(response.json()["stock_codes"])

    def _add_watchlist(self, code: str) -> requests.Response:
        return requests.post(
            f"{self.base}/stocks/watchlist/add", json={"stock_code": code}, timeout=15
        )

    def _run_in_thread(
        self, target: Callable[[], requests.Response]
    ) -> tuple[threading.Thread, list[Optional[requests.Response]]]:
        holder: list[Optional[requests.Response]] = [None]

        def runner() -> None:
            holder[0] = target()

        thread = threading.Thread(target=runner)
        thread.start()
        return thread, holder

    # --- 用例 ---

    def test_watchlist_add_merges_with_concurrent_settings_edit(self) -> None:
        """协调者反例修复版：add 挂在快照读之后，settings 先落盘；add
        以幂等合并重试收敛，两个被接受的编辑都保留。"""
        self._put_settings(_INITIAL_LIST, self._get_version()).raise_for_status()

        with self.read_gate as gate:
            gate.armed.set()
            adder, add_result = self._run_in_thread(
                lambda: self._add_watchlist(_CANDIDATE_ADD)
            )
            gate.wait_entered()
            wrote = self._put_settings(_SETTINGS_LIST_EDIT, self._get_version())
            self.assertEqual(200, wrote.status_code, wrote.text)
            gate.release.set()
            adder.join(timeout=15)
        self.assertFalse(adder.is_alive())
        assert add_result[0] is not None
        self.assertEqual(200, add_result[0].status_code, add_result[0].text)
        self.assertEqual(
            ["600519", "300750", "600001"],
            self._get_watchlist(),
        )

    def test_settings_put_conflicts_after_candidate_add_wins_the_race(self) -> None:
        """settings 通过外层预检查后挂在锁内 CAS 边界，候选 add 先写成
        功；settings 恢复后必须 409，成功写幸存不被覆盖。"""
        self._put_settings(_INITIAL_LIST, self._get_version()).raise_for_status()
        stale_version = self._get_version()

        with self.cas_gate as gate:
            gate.armed.set()
            putter, put_result = self._run_in_thread(
                lambda: self._put_settings(_SETTINGS_LIST_EDIT, stale_version)
            )
            gate.wait_entered()
            added = self._add_watchlist(_CANDIDATE_ADD)
            self.assertEqual(200, added.status_code, added.text)
            gate.release.set()
            putter.join(timeout=15)
        self.assertFalse(putter.is_alive())
        assert put_result[0] is not None
        self.assertEqual(409, put_result[0].status_code, put_result[0].text)
        self.assertEqual(["600519", "600036", "600001"], self._get_watchlist())

    def test_watchlist_snapshot_cannot_pair_stale_list_with_new_version(self) -> None:
        """一致快照窗口：add 挂在真实内容读取之后、版本读取之前（一致读
        的锁内），settings 写入同时发起。

        修复后读写被 manager 锁串行化：settings 无法在 add 的内容与版本
        之间插入，等锁期间变为 stale writer 收 409；修复前无锁间隙允许
        settings 完成写入，add 以「旧列表 + 新版本」通过检查覆盖新编辑。
        """
        self._put_settings(_INITIAL_LIST, self._get_version()).raise_for_status()
        stale_version = self._get_version()

        with self.map_gate as gate:
            gate.armed.set()
            adder, add_result = self._run_in_thread(
                lambda: self._add_watchlist(_CANDIDATE_ADD)
            )
            gate.wait_entered()
            putter, put_result = self._run_in_thread(
                lambda: self._put_settings(_SETTINGS_LIST_EDIT, stale_version)
            )
            gate.release.set()
            adder.join(timeout=15)
            putter.join(timeout=15)
        self.assertFalse(adder.is_alive())
        self.assertFalse(putter.is_alive())
        assert add_result[0] is not None
        assert put_result[0] is not None
        self.assertEqual(200, add_result[0].status_code, add_result[0].text)
        self.assertEqual(
            409, put_result[0].status_code, f"settings 应为 stale writer: {put_result[0].text}"
        )
        self.assertEqual(["600519", "600036", "600001"], self._get_watchlist())

    def test_wait_ready_survives_read_timeout_environment(self) -> None:
        """hosted CI 实锤回归：旧就绪等待以 HTTP 轮询探测 /api/health，
        单次 1s 读超时（requests.ReadTimeout）不是 ConnectionError，直接
        从 setup 逃逸炸掉整组用例（shard 2 六个 setup ERROR）。

        修复后就绪等待由 uvicorn startup 信号驱动、不发任何 HTTP：即使
        环境中 requests.get 一被调用就抛读超时，就绪也必须成功。"""
        def read_timeout_get(*args: Any, **kwargs: Any) -> Any:
            raise requests.ReadTimeout("read timed out (timeout=1)")

        with patch("requests.get", side_effect=read_timeout_get):
            self._wait_ready()


if __name__ == "__main__":
    unittest.main()
