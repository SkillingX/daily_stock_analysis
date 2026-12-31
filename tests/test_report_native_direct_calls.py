# -*- coding: utf-8 -*-
"""报告、图片、热点直调回环，核对实际请求、预算、降级与逐请求用量。"""

import asyncio
import json
import os
import sqlite3
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from types import SimpleNamespace
from typing import Any, Iterator

import pytest

from src.config import Config


@pytest.fixture
def gateway() -> Iterator[dict[str, Any]]:
    """回环供应商：JSON 非流式响应；``hold`` 秒数用于停滞头控制。

    停滞后响应写回可能遇到客户端已按策略上限断开——BrokenPipe 属预期。
    """
    state: dict[str, Any] = {
        "requests": [],
        "content": "",
        "hold": 0.0,
        "closed_by_client": 0,
    }
    lock = threading.Lock()

    class Gateway(BaseHTTPRequestHandler):
        protocol_version = "HTTP/1.1"

        def log_message(self, *_args: Any) -> None:
            pass

        def do_POST(self) -> None:  # noqa: N802 - http.server 协议
            raw = self.rfile.read(int(self.headers.get("Content-Length", 0)))
            request = json.loads(raw or b"{}")
            with lock:
                state["requests"].append(
                    {
                        "path": self.path,
                        "authorization": self.headers.get("Authorization"),
                        "body": request,
                    }
                )
                hold = float(state["hold"])
                content = str(state["content"])
            try:
                if state.get("limit_primary") and request["model"] == "local-probe":
                    self.send_response(429)
                    self.send_header("Content-Length", "0")
                    self.end_headers()
                    return
                if hold:
                    # 停滞头控制：先写响应头再周期滴空白注释行（永不给出终
                    # 结载荷），客户端按策略上限收口断开后，下一次写以
                    # BrokenPipe 让对端观察到真实 EOF。
                    self.send_response(200)
                    self.send_header("Content-Type", "text/event-stream")
                    self.send_header("Connection", "close")
                    self.end_headers()
                    deadline = time.monotonic() + hold
                    while time.monotonic() < deadline:
                        time.sleep(0.15)
                        self.wfile.write(b": keep-alive\n\n")
                        self.wfile.flush()
                    return
                usage = {} if state.get("omit_usage") else {
                    "usage": {"prompt_tokens": 5, "completion_tokens": 7, "total_tokens": 12}
                }
                if state.get("zero_usage"):
                    usage = {"usage": {"prompt_tokens": 0, "completion_tokens": 0, "total_tokens": 0}}
                payload = json.dumps(
                    {
                        "id": "gateway-fixture",
                        "object": "chat.completion",
                        "created": 0,
                        "model": request.get("model", "local-probe"),
                        "choices": [
                            {
                                "index": 0,
                                "message": {"role": "assistant", "content": content},
                                "finish_reason": "stop",
                            }
                        ],
                        **usage,
                    }
                ).encode()
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(payload)))
                self.end_headers()
                self.wfile.write(payload)
            except (BrokenPipeError, ConnectionResetError):
                with lock:
                    state["closed_by_client"] += 1

    server = ThreadingHTTPServer(("127.0.0.1", 0), Gateway)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        state["base"] = f"http://127.0.0.1:{server.server_port}/v1"
        yield state
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=2)


@pytest.fixture
def config_guard():
    """保存并恢复进程级 Config/存储/名额单例，测试间互不渗漏。"""
    import src.llm.concurrency as concurrency_module
    from src.storage import DatabaseManager

    previous = Config._instance
    previous_slots = concurrency_module._slots
    DatabaseManager.reset_instance()
    yield
    Config._instance = previous
    DatabaseManager.reset_instance()
    with concurrency_module._init_lock:
        concurrency_module._slots = previous_slots


def _install_config(
    tmp_path: Path,
    base: str,
    *,
    native: bool,
    extra_env: dict[str, str] | None = None,
    alias: str = "openai/local-probe",
    wire_model: str | None = None,
) -> Config:
    """按回环网关装载真实 Config 单例（单部署 YAML，可指定别名）。"""
    config_yaml = tmp_path / "models.yaml"
    config_yaml.write_text(
        "model_list:\n"
        f"  - model_name: {alias}\n"
        "    litellm_params:\n"
        f"      model: {wire_model or alias}\n"
        f"      api_base: {base}\n"
        "      api_key: fixture-direct-key\n",
        encoding="utf-8",
    )
    env = {
        "LITELLM_CONFIG": str(config_yaml),
        "LITELLM_MODEL": alias,
        "DATABASE_PATH": str(tmp_path / "db.sqlite"),
        "NO_PROXY": "127.0.0.1,localhost",
        "no_proxy": "127.0.0.1,localhost",
    }
    if native:
        env["LLM_NATIVE_TRANSPORT"] = "native"
    if extra_env:
        env.update(extra_env)
    saved = {key: os.environ.get(key) for key in env}
    os.environ.update(env)
    try:
        Config._instance = None
        config = Config._load_from_env()
    finally:
        for key, value in saved.items():
            if value is None:
                os.environ.pop(key, None)
            else:
                os.environ[key] = value
    Config._instance = config
    return config


_SUPPLY_CHAIN_CONTENT = json.dumps(
    {
        "company_position": "验收样本产业链上游龙头",
        "upstream": ["验收上游铜件工厂"],
        "downstream": [],
        "chokepoints": [],
        "us_china_chain": {},
        "industry_drivers": ["验收订单延续"],
    },
    ensure_ascii=False,
)


# ---------------------------------------------------------------------------
# 产业链 C 链路（SupplyChainDataService._fetch_from_llm）。
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("limited", [False, True])
def test_supply_chain_fetch_native_reaches_gateway(
    limited: bool,
    tmp_path: Path, gateway: dict[str, Any], config_guard: None
) -> None:
    gateway["content"] = _SUPPLY_CHAIN_CONTENT
    gateway["limit_primary"] = limited
    backup = tmp_path / "reserve.yaml"
    backup.write_text(
        "model_list:\n  - model_name: reserve\n    litellm_params:\n"
        f"      model: openai/alternate\n      api_base: {gateway['base']}\n      api_key: alternate-key\n"
    )
    config = _install_config(tmp_path, gateway["base"], native=True,
                             extra_env={"LLM_QUOTA_FALLBACK_CONFIG": str(backup)})
    assert getattr(config, "llm_native_transport", "") == "native"

    from src.services.supply_chain_data_service import SupplyChainDataService

    result = SupplyChainDataService()._fetch_from_llm(
        "600002", "本机验收样本", "基本面文本" * 10
    )

    assert result["company_position"] == "验收样本产业链上游龙头"
    assert result["upstream"] == ["验收上游铜件工厂"]
    request = gateway["requests"][0]
    assert request["path"] == "/v1/chat/completions"
    # 生效配置角色别名 openai/local-probe 的部署：wire model 剥前缀、
    # 凭据来自部署配置而非 legacy env。
    assert request["body"]["model"] == "local-probe"
    assert request["authorization"] == "Bearer fixture-direct-key"
    assert len(gateway["requests"]) == (2 if limited else 1)
    if limited:
        reserve = gateway["requests"][1]
        assert reserve["body"]["model"] == "alternate"
        assert reserve["authorization"] == "Bearer alternate-key"
        assert reserve["body"]["messages"] == request["body"]["messages"]


def test_supply_chain_fetch_native_partial_fields_normalized(
    tmp_path: Path, gateway: dict[str, Any], config_guard: None
) -> None:
    gateway["content"] = json.dumps(
        {"company_position": "验收部分证据定位", "upstream": ["验收部分上游"]},
        ensure_ascii=False,
    )
    _install_config(tmp_path, gateway["base"], native=True)

    from src.services.supply_chain_data_service import SupplyChainDataService

    result = SupplyChainDataService()._fetch_from_llm(
        "600002", "本机验收样本", "基本面文本" * 10
    )

    # 部分字段保留原值；缺失字段按既有归一化补占位而非伪造证据。
    assert result["company_position"] == "验收部分证据定位"
    assert result["upstream"] == ["验收部分上游"]
    assert len(gateway["requests"]) == 1


def test_supply_chain_fetch_native_stalled_head_bounded_and_permit_released(
    tmp_path: Path, gateway: dict[str, Any], config_guard: None
) -> None:
    gateway["content"] = _SUPPLY_CHAIN_CONTENT
    config = _install_config(
        tmp_path,
        gateway["base"],
        native=True,
        # 单并发名额：名额泄漏会让后续直调排队直到自身预算耗尽（不再出站），
        # 第二次成功到达即为名额归还的强证据（默认池 3 名额会掩盖单名额泄漏）。
        extra_env={"DEEP_RESEARCH_LLM_CONCURRENCY": "1"},
    )
    # 无调用预算的原生直调受 llm_stream_response_timeout 硬上限约束；
    # 收紧到秒级验证停滞头按策略关闭且并发名额归还。
    config.llm_stream_response_timeout = 1.0
    gateway["hold"] = 30.0

    import src.llm.concurrency as concurrency_module
    from src.services.supply_chain_data_service import SupplyChainDataService

    # 名额信号量按首次使用时的配置缓存：重建以使单名额配置生效。
    with concurrency_module._init_lock:
        concurrency_module._slots = None

    service = SupplyChainDataService()
    started = time.monotonic()
    stalled = service._fetch_from_llm("600002", "本机验收样本", "基本面文本" * 10)
    stalled_elapsed = time.monotonic() - started
    assert stalled == {}  # 超时按既有异常分支返回空，不伪造结果
    assert stalled_elapsed < 5.0, stalled_elapsed
    # 对端证据：客户端按策略上限物理断开后，服务端下一次滴写观察到 EOF
    # （滴写间隔 0.15s，给对端留出最多一个滴写周期的察觉窗口）。
    for _ in range(20):
        if gateway["closed_by_client"] >= 1:
            break
        time.sleep(0.1)
    assert gateway["closed_by_client"] >= 1

    # 名额已归还：同一服务的后续直调照常到达网关。
    gateway["hold"] = 0.0
    recovered = service._fetch_from_llm("600002", "本机验收样本", "基本面文本" * 10)
    assert recovered["company_position"] == "验收样本产业链上游龙头"
    assert len(gateway["requests"]) == 2


def test_native_direct_shaping_wire_models_and_cached_retry(
    tmp_path: Path, config_guard: None
) -> None:
    """逻辑别名 ≠ wire 模型时的共享准备与已学习的参数恢复缓存（issue #186）。

    别名 report-primary 解析到 openai/MiniMax-M3.1-Flash：线上必须带
    thinking adaptive 与配置的 reasoning_effort（直传别名会丢）；首次
    温度被拒经既有恢复重试成功并记忆后，重复提取单请求直达（不再重发
    已知被拒参数），严格网关下同样成立。永久线路回归。
    """
    from src.llm.generation_params import clear_litellm_generation_param_recovery_cache

    clear_litellm_generation_param_recovery_cache()
    requests: list[dict[str, Any]] = []
    strict = {"enabled": False}
    lock = threading.Lock()

    class Gateway(BaseHTTPRequestHandler):
        protocol_version = "HTTP/1.1"

        def log_message(self, *_args: Any) -> None:
            pass

        def do_POST(self) -> None:  # noqa: N802 - http.server 协议
            body = json.loads(self.rfile.read(int(self.headers.get("Content-Length", 0))))
            with lock:
                requests.append(body)
                is_strict = strict["enabled"]
            content = json.dumps({"company_position": "验收 wire 定位"})
            if "temperature" in body or (
                is_strict
                and not (
                    body.get("thinking") == {"type": "adaptive"}
                    and body.get("reasoning_effort") == "low"
                )
            ):
                status = 400
                payload = json.dumps(
                    {"error": {"message": "Unsupported parameter: temperature",
                               "param": "temperature"}}
                ).encode()
            else:
                status = 200
                payload = json.dumps(
                    {
                        "id": "wire-fixture",
                        "object": "chat.completion",
                        "created": 0,
                        "model": body["model"],
                        "choices": [
                            {
                                "index": 0,
                                "message": {"role": "assistant", "content": content},
                                "finish_reason": "stop",
                            }
                        ],
                        "usage": {
                            "prompt_tokens": 3,
                            "completion_tokens": 7,
                            "total_tokens": 10,
                        },
                    }
                ).encode()
            self.send_response(status)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(payload)))
            self.end_headers()
            self.wfile.write(payload)

    server = ThreadingHTTPServer(("127.0.0.1", 0), Gateway)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        config = _install_config(
            tmp_path,
            f"http://127.0.0.1:{server.server_port}/v1",
            native=True,
            alias="report-primary",
            wire_model="openai/MiniMax-M3.1-Flash",
            extra_env={"MINIMAX_REASONING_EFFORT": "low"},
        )
        assert config.litellm_model == "report-primary"
        assert config.minimax_reasoning_effort == "low"

        from src.services.supply_chain_data_service import SupplyChainDataService

        service = SupplyChainDataService()
        # 首次：温度被拒 → 既有恢复重试成功并记忆。
        assert service._fetch_from_llm(
            "600002", "本机验收样本", "基本面文本" * 10
        )["company_position"] == "验收 wire 定位"
        assert len(requests) == 2
        assert requests[0].get("temperature") == 0.3
        assert "temperature" not in requests[1]
        # wire 模型是部署的限定名，不是逻辑别名。
        assert requests[0]["model"] == "MiniMax-M3.1-Flash"
        assert requests[0]["thinking"] == {"type": "adaptive"}
        assert requests[0]["reasoning_effort"] == "low"

        # 已学习恢复读取：重复提取单请求直达，不再重发被拒参数。
        assert service._fetch_from_llm(
            "600003", "本机验收样本", "基本面文本" * 10
        )["company_position"] == "验收 wire 定位"
        assert len(requests) == 3
        assert "temperature" not in requests[2]

        # 严格网关（同时要求 thinking/effort，无温度）下同样单请求成立。
        strict["enabled"] = True
        assert service._fetch_from_llm(
            "600004", "本机验收样本", "基本面文本" * 10
        )["company_position"] == "验收 wire 定位"
        assert len(requests) == 4
        assert requests[3]["thinking"] == {"type": "adaptive"}
        assert requests[3]["reasoning_effort"] == "low"
        assert "temperature" not in requests[3]
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=2)
        clear_litellm_generation_param_recovery_cache()


def test_supply_chain_fetch_legacy_env_uses_native(
    tmp_path: Path, gateway: dict[str, Any], config_guard: None
) -> None:
    # 旧配置（OPENAI_API_BASE/KEY）经原生路径 真实出站。
    gateway["content"] = _SUPPLY_CHAIN_CONTENT
    env = {
        "LITELLM_MODEL": "openai/MiniMax-M3.1-Flash",
        "OPENAI_API_BASE": gateway["base"],
        "OPENAI_API_KEY": "fixture-legacy-key",
        "DATABASE_PATH": str(tmp_path / "db.sqlite"),
        "NO_PROXY": "127.0.0.1,localhost",
        "no_proxy": "127.0.0.1,localhost",
    }
    saved = {key: os.environ.get(key) for key in env}
    os.environ.update(env)
    try:
        Config._instance = None
        Config._instance = Config._load_from_env()
        from src.services.supply_chain_data_service import SupplyChainDataService

        result = SupplyChainDataService()._fetch_from_llm(
            "600002", "本机验收样本", "基本面文本" * 10
        )
    finally:
        for key, value in saved.items():
            if value is None:
                os.environ.pop(key, None)
            else:
                os.environ[key] = value
    Config._instance = None

    assert result["company_position"] == "验收样本产业链上游龙头"
    assert len(gateway["requests"]) == 1
    request = gateway["requests"][0]
    assert request["body"]["model"] == "MiniMax-M3.1-Flash"


# ---------------------------------------------------------------------------
# ResearchScoringService 两处提取。
# ---------------------------------------------------------------------------


def test_research_scoring_extract_native_reaches_gateway(
    tmp_path: Path, gateway: dict[str, Any], config_guard: None
) -> None:
    gateway["content"] = json.dumps(
        {"chain_position": "验收评分链定位", "industry_drivers": ["验收评分驱动"]},
        ensure_ascii=False,
    )
    _install_config(tmp_path, gateway["base"], native=True)

    from src.services.research_scoring_service import ResearchScoringService

    result = ResearchScoringService().extract_supply_chain_from_llm(
        "600002", "本机验收样本", "基本面文本" * 10
    )

    assert result["chain_position"] == "验收评分链定位"
    request = gateway["requests"][0]
    assert request["path"] == "/v1/chat/completions"
    assert request["body"]["model"] == "local-probe"


def test_direct_calls_write_report_stock_usage_audit_rows(
    tmp_path: Path, gateway: dict[str, Any], config_guard: None
) -> None:
    """直调在无归属 scope 时以普通报告入口逐物理请求写用量审计行。

    既有缺口回归：无 attempt_scope 的直调曾经真实出站并耗用供应商用量，
    但 ``_write_attempt_audit_locked`` 因 entry 为空整行跳过——普通报告
    只有主报告一行账。现在基础提取与富集各自带 report+stock 归属。
    """
    gateway["content"] = json.dumps(
        {"chain_position": "验收审计链定位"}, ensure_ascii=False
    )
    config = _install_config(tmp_path, gateway["base"], native=True)

    from src.services.research_scoring_service import ResearchScoringService
    from src.services.supply_chain_data_service import SupplyChainDataService

    SupplyChainDataService()._fetch_from_llm(
        "600002", "本机验收样本", "基本面文本" * 10
    )
    ResearchScoringService().extract_supply_chain_from_llm(
        "600002", "本机验收样本", "基本面文本" * 10
    )

    assert len(gateway["requests"]) == 2
    with sqlite3.connect(config.database_path) as connection:
        rows = connection.execute(
            "SELECT call_type, stock_code, total_tokens FROM llm_usage "
            "WHERE call_type = 'analysis' AND stock_code = '600002' "
            "ORDER BY id"
        ).fetchall()
    # 每个物理请求恰好一行已知用量（供应商报了 12 tokens）。
    assert rows == [("analysis", "600002", 12), ("analysis", "600002", 12)], rows


def test_research_scoring_extract_annual_report_native_uses_effective_alias(
    tmp_path: Path, gateway: dict[str, Any], config_guard: None
) -> None:
    gateway["content"] = json.dumps(
        {"chain_position": "验收年报链定位"}, ensure_ascii=False
    )
    _install_config(tmp_path, gateway["base"], native=True)

    from src.services.research_scoring_service import ResearchScoringService

    result = ResearchScoringService().extract_supply_chain_from_annual_report(
        "600002", "本机验收样本", "年报文本" * 30
    )

    assert result["chain_position"] == "验收年报链定位"
    # 原生分支取生效配置角色别名，而非该调用硬编码的文档化模型。
    assert gateway["requests"][0]["body"]["model"] == "local-probe"


def test_research_scoring_extract_channel_alias_without_env_model(
    tmp_path: Path, gateway: dict[str, Any], config_guard: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    """渠道 profile 可不经 LITELLM_MODEL env 推断别名：原生分支用生效别名。"""
    gateway["content"] = json.dumps(
        {"chain_position": "验收渠道别名链定位"}, ensure_ascii=False
    )
    _install_config(tmp_path, gateway["base"], native=True)
    # 模拟 LITELLM_MODEL env 缺席：legacy 默认模型与配置别名不同。
    monkeypatch.delenv("LITELLM_MODEL", raising=False)
    monkeypatch.setattr(
        "src.services.research_scoring_service.get_config",
        lambda: SimpleNamespace(
            litellm_model="openai/local-probe",
            llm_model_list=Config.get_instance().llm_model_list,
            minimax_reasoning_effort=Config.get_instance().minimax_reasoning_effort,
            llm_stream_response_timeout=Config.get_instance().llm_stream_response_timeout,
            llm_native_transport="native",
        ),
    )

    from src.services.research_scoring_service import ResearchScoringService

    result = ResearchScoringService().extract_supply_chain_from_llm(
        "600002", "本机验收样本", "基本面文本" * 10
    )

    assert result["chain_position"] == "验收渠道别名链定位"
    assert gateway["requests"][0]["body"]["model"] == "local-probe"


# ---------------------------------------------------------------------------
# 独立 Scheduler 热身 Serenity 执行器的路由重载（issue #186 验收项）。
# ---------------------------------------------------------------------------


def test_supply_chain_executor_rebuilt_on_model_route_reload(
    tmp_path: Path, gateway: dict[str, Any], config_guard: None
) -> None:
    """调度进程 YAML 重载后，热身执行器的后续请求必须使用新路由。

    既有 bug 回归：``_get_executor`` 曾永久缓存首次构建的执行器——
    Scheduler 重载 ``SCHEDULER_LITELLM_CONFIG`` 切换套餐端点后，同一进程
    的异步 Serenity 仍向旧端点出站。现在按构建时的 Config 对象同一性
    重建缓存实例（含同端点的参数/凭据/开关变化）。
    """
    first_config = _install_config(tmp_path, gateway["base"], native=True)

    from src.services import supply_chain_report_service as service

    first = service._get_executor()
    # 同一 Config 快照内保持温暖。
    assert service._get_executor() is first
    assert first.llm_adapter._config is first_config

    # 同端点新配置快照（内容相同的新对象）：仍须重建——凭据/开关等
    # 非指纹字段的变化同样要生效，按对象同一性判定。
    same_endpoint_config = _install_config(tmp_path, gateway["base"], native=True)
    assert same_endpoint_config is not first_config
    second = service._get_executor()
    assert second is not first
    assert second.llm_adapter._config is same_endpoint_config

    # 模拟调度进程重载到新路由：替换单例为新端点/别名的配置。
    relocated_config = _install_config(
        tmp_path, gateway["base"], native=True, alias="openai/relocated-probe"
    )
    third = service._get_executor()
    assert third is not second
    # 重建后的执行器携带新路由配置（端点与别名都来自重载后的部署）。
    assert third.llm_adapter._config is relocated_config
    assert relocated_config.litellm_model == "openai/relocated-probe"
    # 新快照下继续温暖，直到下一次真实重载。
    assert service._get_executor() is third


def test_specialty_executor_caches_follow_config_identity(
    tmp_path: Path, gateway: dict[str, Any], config_guard: None
) -> None:
    """深研执行器与双轨 adapter 缓存与供应链同一语义：Config 换即重建。"""
    first_config = _install_config(tmp_path, gateway["base"], native=True)

    from src.services import deep_research_service

    dr_first = deep_research_service._get_executor()
    dr_adapter_first = deep_research_service._get_dual_track_adapter()
    # 同一 Config 快照内保持温暖。
    assert deep_research_service._get_executor() is dr_first
    assert deep_research_service._get_dual_track_adapter() is dr_adapter_first

    # 模拟配置重载：替换单例为新 Config 对象，执行器与 adapter 均重建，
    # 且实际持有捕获的那份快照（工厂显式收 config，不二次 get_config）。
    reloaded = _install_config(
        tmp_path, gateway["base"], native=True, alias="openai/relocated-probe"
    )
    dr_second = deep_research_service._get_executor()
    dr_adapter_second = deep_research_service._get_dual_track_adapter()
    assert dr_second is not dr_first
    assert dr_adapter_second is not dr_adapter_first
    assert dr_second.llm_adapter._config is reloaded
    assert dr_adapter_second._config is reloaded


def test_research_scoring_uses_deployment_generation_policy(
    tmp_path: Path, gateway: dict[str, Any], config_guard: None
) -> None:
    from src.services.research_scoring_service import ResearchScoringService

    gateway["content"] = '{"chain_position":"上游"}'
    _install_config(tmp_path, gateway["base"], native=True, alias="research", wire_model="openai/gpt-6.3")
    result = ResearchScoringService().extract_supply_chain_from_llm("600002", "样本", "基本面文本" * 10)
    assert result == {"chain_position": "上游"}
    (request,) = gateway["requests"]
    assert request["body"]["model"] == "gpt-6.3"
    assert request["body"]["max_completion_tokens"] == 500
    assert "temperature" not in request["body"]


@pytest.mark.parametrize("total", [12, 0])
def test_vision_preserves_image_and_uses_deployment_policy(
    total: int, tmp_path: Path, gateway: dict[str, Any], config_guard: None
) -> None:
    from src.core.research_run import ResearchRun
    from src.services.image_stock_extractor import extract_stock_codes_from_image

    gateway["content"] = '["600519"]'
    gateway["zero_usage"] = total == 0
    config = _install_config(tmp_path, gateway["base"], native=True, alias="vision", wire_model="openai/gpt-6.3")
    run = ResearchRun(30)
    with run.bind(), pytest.raises(ValueError):
        extract_stock_codes_from_image(b"invalid", "image/jpeg")
    assert not run.attempts and not gateway["requests"]
    with run.bind():
        items, raw = extract_stock_codes_from_image(b"\xff\xd8\xff" + bytes(18), "image/jpeg")
    (attempt,) = run.attempts
    with sqlite3.connect(config.database_path) as db:
        rows = db.execute(
            "SELECT id, call_type, model, stock_code, normalized_total_tokens FROM llm_usage"
        ).fetchall()
    assert attempt.usage_record_id is not None
    assert rows == [(attempt.usage_record_id, "vision", "vision", None, total)]
    assert items == [("600519", None, "medium")]
    assert raw == gateway["content"]
    (request,) = gateway["requests"]
    assert request["authorization"] == "Bearer fixture-direct-key"
    body = request["body"]
    assert body["model"] == "gpt-6.3"
    assert body["max_completion_tokens"] == 1024
    assert "stream" not in body and "stream_options" not in body
    assert body["messages"][0]["content"][1]["image_url"]["url"] == "data:image/jpeg;base64,/9j/" + "A" * 24


def test_vision_preserves_enclosing_usage_scope(
    tmp_path: Path, gateway: dict[str, Any], config_guard: None
) -> None:
    from src.llm.attempt import ENTRY_AGENT, attempt_scope
    from src.services.image_stock_extractor import extract_stock_codes_from_image

    config = _install_config(tmp_path, gateway["base"], native=True)
    gateway["content"] = '["600519"]'
    with attempt_scope(ENTRY_AGENT, "fixture", stock_code="600519"):
        extract_stock_codes_from_image(b"\xff\xd8\xff" + bytes(18), "image/jpeg")
    with sqlite3.connect(config.database_path) as db:
        assert db.execute("SELECT call_type, stock_code, total_tokens FROM llm_usage").fetchall() == [
            ("agent", "600519", 12)
        ]


def test_hotspot_uses_wire_model_instead_of_alias_for_reasoning(
    tmp_path: Path, gateway: dict[str, Any], config_guard: None
) -> None:
    from src.services.alphasift_service import _summarize_hotspot_news_event

    gateway["content"] = "材料订单增长。"
    config = _install_config(
        tmp_path, gateway["base"], native=True, alias="openai/MiniMax-M3.1-Flash", wire_model="openai/local-probe"
    )
    result = _summarize_hotspot_news_event(topic="材料", title="订单", snippet="材料订单增长", config=config)
    assert result == (gateway["content"], "model")
    (request,) = gateway["requests"]
    assert request["body"]["model"] == "local-probe"
    assert "thinking" not in request["body"]
    assert "reasoning_effort" not in request["body"]


@pytest.mark.parametrize("entry", ["annual_report", "llm", "subjective", "vision", "hotspot"])
def test_direct_quota_scope_and_missing_usage(
    entry: str, tmp_path: Path, gateway: dict[str, Any], config_guard: None
) -> None:
    from src.core.research_run import ResearchRun
    from src.services.alphasift_service import _summarize_hotspot_news_event
    from src.services.image_stock_extractor import extract_stock_codes_from_image
    from src.services.llm_subjective_service import LLMSubjectiveScoringService
    from src.services.research_scoring_service import ResearchScoringService

    gateway.update(limit_primary=True, omit_usage=True, content='{"sentiment":"positive","chain_position":"上游"}')
    config = _install_config(tmp_path, gateway["base"], native=True)
    config.quota_fallback_deployment = {
        "model_name": "reserve",
        "litellm_params": {"model": "openai/alternate", "api_base": gateway["base"], "api_key": "alt-key"},
    }
    run = ResearchRun(30)
    with run.bind():
        if entry == "vision":
            with pytest.raises(ValueError, match="Vision API 调用失败"):
                extract_stock_codes_from_image(b"\xff\xd8\xff" + bytes(18), "image/jpeg")
        elif entry == "hotspot":
            text, source = _summarize_hotspot_news_event(topic="材料", title="订单", snippet="材料订单增长", config=config)
            assert source == "local" and text
        elif entry == "subjective":
            sentiment = asyncio.run(LLMSubjectiveScoringService().infer_sentiment(news_summary="订单增长"))
            assert sentiment["sentiment"] == "positive"
        else:
            service = ResearchScoringService()
            extract = (service.extract_supply_chain_from_annual_report if entry == "annual_report"
                       else service.extract_supply_chain_from_llm)
            assert extract("600519", "样本", "基本面文本" * 30)["chain_position"] == "上游"

    models = [request["body"]["model"] for request in gateway["requests"]]
    assert len(run.attempts) == len(models)
    assert run.attempts[0].status == "rejected"
    if entry == "vision":
        with sqlite3.connect(config.database_path) as db:
            rows = db.execute(
                "SELECT id, call_type, normalized_total_tokens FROM llm_usage ORDER BY id"
            ).fetchall()
        assert len(rows) == 3
        assert rows == [(a.usage_record_id, "vision", None) for a in run.attempts]
    if entry in ("vision", "hotspot"):
        assert models == ["local-probe"] * (3 if entry == "vision" else 1)
    else:
        assert models == ["local-probe", "alternate"]
        assert gateway["requests"][1]["authorization"] == "Bearer alt-key"
        assert run.attempts[1].status == "ok" and run.attempts[1].usage_presence == "absent"
