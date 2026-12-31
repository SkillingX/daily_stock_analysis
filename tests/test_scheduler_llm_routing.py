"""Process-specific model routing through real loopback HTTP requests."""

import json
import os
import subprocess
import sys
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any, Iterator

import pytest


_FIXTURE_KEY = "fixture-secret"
_REPORT_MARK = "候选联动的本机验收报告"
_FIXTURE_REPORT = {
    "stock_name": "候选验收样本",
    "sentiment_score": 53,
    "trend_prediction": "震荡",
    "operation_advice": "观望",
    "decision_type": "hold",
    "confidence_level": "中",
    "analysis_summary": f"{_REPORT_MARK}。数据为确定性合成回放。",
    "risk_warning": "合成回放，不用于投资。",
    "dashboard": {
        "core_conclusion": {
            "one_sentence": _REPORT_MARK,
            "time_sensitivity": "本机回放",
        },
        "battle_plan": {"sniper_points": {"stop_loss": "仅作验收演示"}},
        "intelligence": {"risk_alerts": ["数据为合成样本"]},
    },
}


@pytest.fixture
def model_server() -> Iterator[tuple[str, list[str], dict[str, Any]]]:
    paths: list[str] = []
    state: dict[str, Any] = {"fail_scheduler": False, "serve_report": False, "requests": []}

    class Handler(BaseHTTPRequestHandler):
        def do_POST(self) -> None:
            request = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
            paths.append(self.path)
            state["requests"].append({
                "path": self.path,
                "model": request.get("model"),
                "stream": bool(request.get("stream")),
                "reasoning_effort": request.get("reasoning_effort"),
                "allowed_openai_params_on_wire": "allowed_openai_params" in request,
                "expected_key": self.headers.get("Authorization") == f"Bearer {_FIXTURE_KEY}",
            })
            failed = state["fail_scheduler"] and self.path.startswith("/scheduler/")
            if state.get("quota") and self.path.startswith("/scheduler"):
                payload = b'{"error":{"code":"insufficient_quota"}}'
                status, content_type = 429, "application/json"
            elif failed:
                payload = json.dumps({"error": {"message": "controlled rejection", "type": "authentication_error"}}).encode()
                status, content_type = 401, "application/json"
            else:
                def sse_event(delta: dict[str, Any] | None = None, finish: str | None = None, usage: dict[str, Any] | None = None) -> str:
                    chunk: dict[str, Any] = {"id": "fixture", "object": "chat.completion.chunk", "created": 0,
                                             "model": request["model"], "choices": []}
                    if usage is None:
                        chunk["choices"] = [{"index": 0, "delta": delta or {}, "finish_reason": finish}]
                    else:
                        chunk["usage"] = usage
                    return f"data: {json.dumps(chunk)}\n\n"
                if state["serve_report"]:
                    content = json.dumps(_FIXTURE_REPORT, ensure_ascii=False)
                    usage = {"prompt_tokens": 11, "completion_tokens": 7, "total_tokens": 18}
                else:
                    content = '{"status":"ok"}'
                    usage = {"prompt_tokens": 1, "completion_tokens": 1, "total_tokens": 2}
                events = [sse_event({"role": "assistant"})]
                events += [sse_event({"content": content[at:at+8]}) for at in range(0, len(content), 8)]
                events += [sse_event(finish="stop"), sse_event(usage=usage), "data: [DONE]\n\n"]
                payload = "".join(events).encode()
                status, content_type = 200, "text/event-stream"
            self.send_response(status)
            self.send_header("Content-Type", content_type)
            self.send_header("Content-Length", str(len(payload)))
            self.end_headers()
            self.wfile.write(payload)

        def log_message(self, *_args: Any) -> None:
            pass

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    worker = threading.Thread(target=server.serve_forever, daemon=True)
    worker.start()
    try:
        yield f"http://127.0.0.1:{server.server_port}", paths, state
    finally:
        server.shutdown()
        server.server_close()
        worker.join(timeout=1)


def write_config(tmp_path: Path, base: str) -> Path:
    for role in ("api", "scheduler"):
        (tmp_path / f"{role}.yaml").write_text(
            f"model_list:\n  - model_name: openai/{role}-fixture\n"
            f"    litellm_params:\n      model: openai/{role}-fixture\n"
            f"      api_base: {base}/{role}/v1\n      api_key: os.environ/FIXTURE_KEY\n"
        )
    env_file = tmp_path / ".env"
    env_file.write_text(
        f"LITELLM_CONFIG={tmp_path / 'api.yaml'}\n"
        f"SCHEDULER_LITELLM_CONFIG={tmp_path / 'scheduler.yaml'}\n"
        "LITELLM_MODEL=openai/api-fixture\nAGENT_LITELLM_MODEL=openai/api-fixture\n"
        f"LITELLM_FALLBACK_MODELS=openai/api-fixture\nFIXTURE_KEY={_FIXTURE_KEY}\n"
        "STOCK_LIST=600519\n"
    )
    return env_file


def write_kimi_profile(path: Path, base: str, segment: str) -> None:
    """旧 Kimi 专用 YAML 带参数白名单的兼容形态，端点指向本机 fixture。"""
    path.write_text(
        "model_list:\n"
        "  - model_name: openai/kimi-coding-plan\n"
        "    litellm_params:\n"
        "      model: openai/k3.1-pro\n"
        f"      api_base: {base}/{segment}/v1\n"
        "      api_key: os.environ/FIXTURE_KEY\n"
        "      reasoning_effort: low\n"
        "      allowed_openai_params: [reasoning_effort]\n",
        encoding="utf-8",
    )


def extend_env_for_batch(tmp_path: Path, env_file: Path) -> None:
    """真实批次所需的离线/传输/调度环境（既有最小配置保持不变）。"""
    reports = tmp_path / "reports"
    logs = tmp_path / "logs"
    reports.mkdir()
    logs.mkdir()
    with env_file.open("a", encoding="utf-8") as stream:
        stream.write(
            "\n".join([
                "LLM_NATIVE_TRANSPORT=native",
                "WATCHLIST_ANALYSIS_TIME=17:05",
                "ENABLED_MARKETS=cn",
                "STOCK_INDEX_REMOTE_UPDATE_ENABLED=false",
                "ALPHASIFT_ENABLED=false",
                "AGENT_MODE=false",
                "DAILY_MARKET_CONTEXT_ENABLED=false",
                "ENABLE_REALTIME_QUOTE=false",
                "ENABLE_FUNDAMENTAL_PIPELINE=false",
                "SUPPLY_CHAIN_ANALYSIS_ENABLED=false",
                "RESEARCH_FRAMEWORK_ENABLED=false",
                "MARKET_REVIEW_ENABLED=false",
                "ENABLE_FILE_STORAGE=false",
                f"REPORT_DIR={reports}",
                f"LOG_DIR={logs}",
            ])
            + "\n"
        )


def _install_quote_fixture() -> None:
    """合成日线回放 + 限定本地行情源；真实分析管线其余不变（子进程内使用）。"""
    import pandas as pd

    from data_provider.base import DataFetcherManager
    from data_provider.tencent_fetcher import TencentFetcher

    def historical_quotes(
        self: Any, stock_code: str, start_date: str, end_date: str
    ) -> Any:
        dates = pd.bdate_range(start_date, end_date)
        return pd.DataFrame(
            [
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
        )

    TencentFetcher._fetch_raw_data = historical_quotes
    DataFetcherManager._get_fetchers_snapshot = lambda self: [TencentFetcher()]
    DataFetcherManager.get_stock_name = (
        lambda self, code, *args, **kwargs: "候选验收样本"
    )
    DataFetcherManager.get_main_indices = lambda self, region="cn": []
    DataFetcherManager.get_market_stats = lambda self, *, purpose="unspecified": {}


def run_process(
    env_file: Path, script: str, timeout: int = 45
) -> subprocess.CompletedProcess[str]:
    env = {k: v for k, v in os.environ.items() if k in ("PATH", "HOME", "LANG", "TMPDIR")}
    env.update(ENV_FILE=str(env_file), LITELLM_LOCAL_MODEL_COST_MAP="True",
               NO_PROXY="127.0.0.1,localhost", DATABASE_PATH=str(env_file.parent / "db.sqlite"))
    result = subprocess.run(
        [sys.executable, "-c", "import main\nfrom src.config import Config, get_config\n" + script],
        env=env, capture_output=True, text=True, timeout=timeout,
    )
    assert _FIXTURE_KEY not in result.stdout + result.stderr
    return result


def test_processes_route_and_scheduler_reload_keeps_its_model(
    tmp_path: Path, model_server: tuple[str, list[str], dict[str, bool]],
) -> None:
    base, paths, state = model_server
    env_file = write_config(tmp_path, base)
    for role in ("api", "scheduler"):
        script = f'''
from pathlib import Path
import os
from src.agent.llm_adapter import LLMToolAdapter
role = {role!r}
config = main._reload_runtime_config() if role == "scheduler" else get_config()
if role == "scheduler":
    path = Path(os.environ["ENV_FILE"])
    path.write_text(path.read_text().replace("STOCK_LIST=600519", "STOCK_LIST=300260"))
    config = main._reload_runtime_config()
    assert config.stock_list == ["300260"]
    assert config.litellm_fallback_models == []
assert config.litellm_model == f"openai/{{role}}-fixture"
assert config.agent_litellm_model == config.litellm_model
assert get_config() is config
response = LLMToolAdapter().call_text([{{"role":"user", "content":"hello"}}], timeout=10)
assert response.content == '{{"status":"ok"}}', response.content
'''
        result = run_process(env_file, script)
        assert result.returncode == 0, result.stdout + result.stderr
    assert paths == ["/api/v1/chat/completions", "/scheduler/v1/chat/completions"]

    state["fail_scheduler"] = True
    paths.clear()
    result = run_process(env_file, '''
from src.agent.llm_adapter import LLMToolAdapter
main._reload_runtime_config()
response = LLMToolAdapter().call_text([{"role":"user", "content":"hello"}], timeout=10)
assert response.provider == "error"
''')
    assert result.returncode == 0, result.stdout + result.stderr
    assert paths and all(path.startswith("/scheduler/") for path in paths)


@pytest.mark.parametrize("invalid", ["missing", "empty", "missing_key", "two_models", "unknown", "invalid_allowlist"])
def test_invalid_scheduler_config_fails_before_provider_fallback(
    tmp_path: Path, model_server: tuple[str, list[str], dict[str, bool]], invalid: str,
) -> None:
    base, paths, _state = model_server
    env_file = write_config(tmp_path, base)
    profile = tmp_path / "scheduler.yaml"
    if invalid in ("unknown", "invalid_allowlist"):
        key = "unknown_param: true" if invalid == "unknown" else "allowed_openai_params: [unknown_param]"
        profile.write_text(profile.read_text() + "      " + key + "\n")
    elif invalid == "missing":
        profile.unlink()
    elif invalid == "empty":
        profile.write_text("model_list: []\n")
    elif invalid == "missing_key":
        profile.write_text(profile.read_text().replace("os.environ/FIXTURE_KEY", "os.environ/ABSENT_KEY"))
    else:
        profile.write_text(profile.read_text() + profile.read_text().split("model_list:\n")[1])
    result = run_process(env_file, '''
get_config()  # The API configuration remains valid.
try:
    main._reload_runtime_config()
except ValueError as exc:
    assert "SCHEDULER_LITELLM_CONFIG" in str(exc)
else:
    raise AssertionError("Invalid scheduler config must not use the API model")
''')
    assert result.returncode == 0, result.stdout + result.stderr
    assert paths == []


@pytest.mark.parametrize("profile", ["scheduler", "research"])
def test_shared_process_is_rejected_before_http_server_start(
    profile: str, tmp_path: Path, model_server: tuple[str, list[str], dict[str, bool]],
) -> None:
    base, _paths, _state = model_server
    env_file = write_config(tmp_path, base)
    if profile == "research":
        env_file.write_text(env_file.read_text().replace("SCHEDULER_LITELLM_CONFIG=", "DEEP_RESEARCH_LITELLM_CONFIG="))
    result = run_process(env_file, '''
import sys
from unittest.mock import patch
sys.argv = ["main.py", "--serve", "--schedule", "--no-run-immediately"]
with patch("main._setup_bootstrap_logging"), patch("main._setup_runtime_logging"), \
     patch("main.prepare_webui_frontend_assets") as frontend, \
     patch("src.scheduler.run_with_schedule"), patch("main.start_bot_stream_clients"), \
     patch("main.start_api_server") as start:
    assert main.main() == 1
    frontend.assert_not_called()
    start.assert_not_called()
''')
    assert result.returncode == 0, result.stdout + result.stderr


def test_no_scheduler_override_preserves_existing_config(
    tmp_path: Path, model_server: tuple[str, list[str], dict[str, bool]],
) -> None:
    base, _paths, _state = model_server
    env_file = write_config(tmp_path, base)
    env_file.write_text("\n".join(line for line in env_file.read_text().splitlines()
                                  if not line.startswith("SCHEDULER_LITELLM_CONFIG=")))
    result = run_process(env_file, '''
config = main._reload_runtime_config()
assert config.litellm_model == "openai/api-fixture"
assert config.litellm_fallback_models == ["openai/api-fixture"]
''')
    assert result.returncode == 0, result.stdout + result.stderr


def test_probe_cli_uses_dedicated_scheduler_model(
    tmp_path: Path, model_server: tuple[str, list[str], dict[str, bool]],
) -> None:
    base, paths, _state = model_server
    env_file = write_config(tmp_path, base)
    request = tmp_path / "request.json"
    request.write_text(json.dumps({"messages": [{"role": "user", "content": "hello"}]}))
    result = run_process(env_file, f'''
import sys
from scripts.probe_agent_model import main as probe
sys.argv = ["probe_agent_model.py", {str(request)!r}, "--scheduler", "--timeout", "10"]
assert probe() == 0
''')
    assert result.returncode == 0, result.stdout + result.stderr
    assert paths == ["/scheduler/v1/chat/completions"]


@pytest.mark.parametrize("valid", [True, False])
def test_scheduler_startup_loads_profile_before_registering_jobs(
    tmp_path: Path, model_server: tuple[str, list[str], dict[str, bool]], valid: bool,
) -> None:
    base, paths, _state = model_server
    env_file = write_config(tmp_path, base)
    if not valid:
        (tmp_path / "scheduler.yaml").unlink()
    result = run_process(env_file, f'''
import sys
from unittest.mock import patch
sys.argv = ["main.py", "--schedule", "--no-run-immediately"]
with patch("main._setup_bootstrap_logging"), patch("main._setup_runtime_logging"), \
     patch("src.scheduler.run_with_schedule") as run:
    assert main.main() == {0 if valid else 1}
    assert run.called == {valid!r}
    if {valid!r}:
        assert get_config().litellm_model == "openai/scheduler-fixture"
        assert run.call_args.kwargs["run_immediately"] is False
''')
    assert result.returncode == 0, result.stdout + result.stderr
    assert paths == []


def test_serve_only_ignores_scheduler_profile_and_schedule_enabled(
    tmp_path: Path, model_server: tuple[str, list[str], dict[str, bool]],
) -> None:
    base, paths, _state = model_server
    env_file = write_config(tmp_path, base)
    with env_file.open("a") as stream:
        stream.write("SCHEDULE_ENABLED=true\n")
    (tmp_path / "scheduler.yaml").unlink()
    result = run_process(env_file, '''
import sys
from unittest.mock import patch
sys.argv = ["main.py", "--serve-only"]
with patch("main._setup_bootstrap_logging"), patch("main._setup_runtime_logging"), \
     patch("main.prepare_webui_frontend_assets", return_value=True), \
     patch("main.start_api_server") as start, patch("main.start_bot_stream_clients"), \
     patch("main.time.sleep", side_effect=KeyboardInterrupt):
    assert main.main() == 0
    assert start.call_args.kwargs["config"].litellm_model == "openai/api-fixture"
''')
    assert result.returncode == 0, result.stdout + result.stderr
    assert paths == []


_API_MANUAL_BATCH_SCRIPT = '''
import json
import os
import socket
import sqlite3
import threading
import time
from pathlib import Path

import requests
import uvicorn

import tests.test_scheduler_llm_routing as routing

routing._install_quote_fixture()

from api.app import create_app

listener = socket.socket()
listener.bind(("127.0.0.1", 0))
port = listener.getsockname()[1]
server = uvicorn.Server(uvicorn.Config(create_app(), log_level="error"))
thread = threading.Thread(target=server.run, kwargs={"sockets": [listener]}, daemon=True)
thread.start()
while not server.started:
    time.sleep(0.01)
api = f"http://127.0.0.1:{port}/api/v1"
session = requests.Session()
session.trust_env = False

watchlist = session.get(api + "/stocks/watchlist", timeout=10)
assert watchlist.status_code == 200 and "600519" in watchlist.text, watchlist.text

# WebUI 同款活体改写持久化自选，并把专用 YAML 弄成无效形态：API 进程必须不受影响。
env_path = Path(os.environ["ENV_FILE"])
env_path.write_text(env_path.read_text().replace("STOCK_LIST=600519", "STOCK_LIST=600002"))
env_path.with_name("scheduler.yaml").write_text("model_list: []\\n")

trigger = session.post(api + "/schedule/trigger", params={"task": "watchlist"}, timeout=10)
assert trigger.status_code == 202, trigger.text
task_id = trigger.json()["task_id"]


def wait_terminal(id_):
    status = {}
    for _ in range(240):
        status = session.get(api + f"/analysis/status/{id_}", timeout=10).json()
        if status["status"] in ("completed", "failed"):
            return status
        time.sleep(0.25)
    raise AssertionError(f"task {id_} not terminal: {status}")


task = wait_terminal(task_id)
assert task["status"] == "completed", task
# 同一次运行的多行共享 scheduled_at：终态行（id 更大）必须排在最前。
logs = session.get(api + "/schedule/logs", timeout=10).json()["logs"]
assert logs[0]["task_name"] == "watchlist_analysis" and logs[0]["status"] == "success", logs

db = sqlite3.connect(os.environ["DATABASE_PATH"])
usage_rows = db.execute(
    "SELECT stock_code, total_tokens FROM llm_usage WHERE call_type = 'analysis'"
).fetchall()
assert usage_rows == [("600002", 18)], usage_rows
history = session.get(
    api + "/history", params={"stock_code": "600002", "normal_only": "true"}, timeout=10
).json()
assert history.get("items"), json.dumps(history, ensure_ascii=False)[:800]
detail = session.get(api + f"/history/{history['items'][0]['id']}", timeout=10)
assert "候选联动的本机验收报告" in detail.text, detail.text[:400]

# 手动触发后 API 角色全局未被专用配置污染；后续普通 API 分析继续使用 API 模型。
assert get_config().litellm_model == "openai/api-fixture", get_config().litellm_model
follow = session.post(
    api + "/analysis/analyze",
    json={"stock_code": "600002", "async_mode": True, "force_refresh": True,
          "notify": False, "report_type": "simple"},
    timeout=10,
)
assert follow.status_code == 202, follow.text
follow_task = wait_terminal(follow.json()["task_id"])
assert follow_task["status"] == "completed", follow_task
assert "候选联动的本机验收报告" in json.dumps(follow_task, ensure_ascii=False), follow_task
db = sqlite3.connect(os.environ["DATABASE_PATH"])
assert db.execute(
    "SELECT stock_code, total_tokens FROM llm_usage WHERE call_type = 'analysis'"
).fetchall() == [("600002", 18)] * 2

server.should_exit = True
thread.join(timeout=15)
'''


def test_manual_api_trigger_runs_real_batch_on_api_role(
    tmp_path: Path, model_server: tuple[str, list[str], dict[str, Any]],
) -> None:
    """手动触发批次（issue #184）：共用 .env 含无效专用 YAML 时仍走 API 模型，
    队列终态与任务日志一致，活体自选改写在本次触发生效，落库真实报告与用量。"""
    base, paths, state = model_server
    env_file = write_config(tmp_path, base)
    extend_env_for_batch(tmp_path, env_file)
    state["serve_report"] = True
    result = run_process(env_file, _API_MANUAL_BATCH_SCRIPT, timeout=240)
    assert result.returncode == 0, result.stdout + result.stderr
    wire = state["requests"]
    assert [entry["path"] for entry in wire] == ["/api/v1/chat/completions"] * 2, wire
    assert all(
        entry["model"] == "api-fixture"
        and entry["stream"]
        and entry["reasoning_effort"] is None
        and not entry["allowed_openai_params_on_wire"]
        and entry["expected_key"]
        for entry in wire
    ), wire
    assert paths == ["/api/v1/chat/completions"] * 2


_API_MANUAL_BATCH_SAVE_LOSS_SCRIPT = '''
import json
import os
import socket
import sqlite3
import threading
import time

import requests
import uvicorn

import tests.test_scheduler_llm_routing as routing

routing._install_quote_fixture()

from api.app import create_app
from src.storage import DatabaseManager

# 真实失败契约（实际 Uvicorn 独立复现）：history 写入返回 0 时非空 refs 仍会
# 存活；队列与任务日志的 DB 写入不受该补丁影响，必须保持一致终态。
DatabaseManager.save_analysis_history = lambda self, *args, **kwargs: 0

listener = socket.socket()
listener.bind(("127.0.0.1", 0))
port = listener.getsockname()[1]
server = uvicorn.Server(uvicorn.Config(create_app(), log_level="error"))
thread = threading.Thread(target=server.run, kwargs={"sockets": [listener]}, daemon=True)
thread.start()
while not server.started:
    time.sleep(0.01)
api = f"http://127.0.0.1:{port}/api/v1"
session = requests.Session()
session.trust_env = False


def wait_terminal(id_):
    status = {}
    for _ in range(240):
        status = session.get(api + f"/analysis/status/{id_}", timeout=10).json()
        if status["status"] in ("completed", "failed"):
            return status
        time.sleep(0.25)
    raise AssertionError(f"task {id_} not terminal: {status}")


trigger = session.post(api + "/schedule/trigger", params={"task": "watchlist"}, timeout=10)
assert trigger.status_code == 202, trigger.text
task = wait_terminal(trigger.json()["task_id"])
assert task["status"] == "failed", task

# 任务日志与队列终态一致：非空 refs 不得伪装 success。
logs = session.get(api + "/schedule/logs", timeout=10).json()["logs"]
assert logs[0]["task_name"] == "watchlist_analysis" and logs[0]["status"] == "failed", logs

# 模型分发确实发生（失败被隔离在持久化边界），但 history 保持为空。
db = sqlite3.connect(os.environ["DATABASE_PATH"])
assert db.execute(
    "SELECT stock_code, total_tokens FROM llm_usage WHERE call_type = 'analysis'"
).fetchall() == [("600519", 18)]
history = session.get(
    api + "/history", params={"stock_code": "600519", "normal_only": "true"}, timeout=10
).json()
assert not history.get("items"), json.dumps(history, ensure_ascii=False)[:800]

# 失败路径释放任务锁：再次手动触发可被接受并得到同样真实的失败终态。
retry = session.post(api + "/schedule/trigger", params={"task": "watchlist"}, timeout=10)
assert retry.status_code == 202, retry.text
assert wait_terminal(retry.json()["task_id"])["status"] == "failed"

server.should_exit = True
thread.join(timeout=15)
'''


def test_manual_trigger_reports_failure_when_history_save_loses_rows(
    tmp_path: Path, model_server: tuple[str, list[str], dict[str, Any]],
) -> None:
    """history 写入返回 0 的真实批次（issue #184 复现）：返回的非空 refs 在
    持久化校验下不得发布 completed/success；队列与任务日志一致 failed，
    history 为空，模型分发照常发生，任务锁仍随失败路径释放。"""
    base, paths, state = model_server
    env_file = write_config(tmp_path, base)
    extend_env_for_batch(tmp_path, env_file)
    state["serve_report"] = True
    result = run_process(env_file, _API_MANUAL_BATCH_SAVE_LOSS_SCRIPT, timeout=240)
    assert result.returncode == 0, result.stdout + result.stderr
    wire = state["requests"]
    assert [entry["path"] for entry in wire] == ["/api/v1/chat/completions"] * 2, wire
    assert all(
        entry["model"] == "api-fixture" and entry["stream"] and entry["expected_key"]
        for entry in wire
    ), wire
    assert paths == ["/api/v1/chat/completions"] * 2


_SCHEDULER_CALLBACK_BATCH_SCRIPT = '''
import os
import sqlite3
import sys
import threading
from pathlib import Path
from unittest.mock import patch

import src.services.supply_chain_report_service as serenity_module

import tests.test_scheduler_llm_routing as routing

routing._install_quote_fixture()

# 隔离与本测试无关的自动 Serenity 守护：真实 generate_report_async 会向真实
# 公共域发起请求（产品侧原生 Serenity 由 #186 覆盖）。替身在任务执行前安装
# 且保留到子进程退出，派生线程任何时刻都只会看到替身。
serenity_seen = threading.Event()
serenity_calls = []


def _stub_generate_report_async(*, stock_code, stock_name, trace_id):
    serenity_calls.append({"stock_code": stock_code, "trace_id": trace_id})
    serenity_seen.set()
    return {"report_id": None, "status": "stubbed"}


serenity_module.supply_chain_report_service.generate_report_async = (
    _stub_generate_report_async
)

captured = {}


def fake_run_with_schedule(**kwargs):
    captured.update(kwargs)


with patch("main._setup_bootstrap_logging"), patch("main._setup_runtime_logging"), \\
     patch("src.scheduler.run_with_schedule", side_effect=fake_run_with_schedule):
    sys.argv = ["main.py", "--schedule", "--no-run-immediately", "--force-run", "--no-notify"]
    assert main.main() == 0

entries = captured["daily_tasks"]
assert len(entries) == 1 and entries[0]["name"].startswith("watchlist_analysis"), entries
assert entries[0]["run_immediately"] is False

# 任务前重载：改写专用 YAML 端点后，回调内的 reload 必须生效。
yaml_path = Path(os.environ["ENV_FILE"]).with_name("scheduler.yaml")
yaml_path.write_text(yaml_path.read_text().replace("/scheduler/v1", "/scheduler-reloaded/v1"))
save_loss = os.getenv("FIXTURE_SAVE_LOSS") == "true"
if save_loss:
    from src.storage import DatabaseManager
    DatabaseManager.save_analysis_history = lambda self, *args, **kwargs: 0
entries[0]["task"]()

db = sqlite3.connect(os.environ["DATABASE_PATH"])
status = db.execute(
    "SELECT status FROM scheduled_task_log WHERE task_name = 'watchlist_analysis' "
    "ORDER BY id DESC LIMIT 1"
).fetchone()
assert status and status[0] == ("failed" if save_loss else "success"), status
usage = db.execute(
    "SELECT stock_code, total_tokens FROM llm_usage WHERE call_type = 'analysis' ORDER BY id"
).fetchall()
expected = [("600519", 18)]
if os.getenv("SCHEDULER_LLM_QUOTA_FALLBACK_CONFIG"):
    expected.insert(0, ("600519", 0))
assert usage == expected, usage
rows = db.execute(
    "SELECT code, raw_result, query_id FROM analysis_history WHERE code = '600519'"
).fetchall()
if save_loss:
    assert not rows and not serenity_calls
    sys.exit(0)
assert len(rows) == 1 and "候选联动的本机验收报告" in rows[0][1], rows
assert get_config().litellm_model == "openai/kimi-coding-plan"

# 自动 Serenity 派生确实发生且被替身接住：trace_id 精确等于落库 history 的 query_id。
assert serenity_seen.wait(timeout=10), serenity_calls
assert serenity_calls == [
    {"stock_code": "600519", "trace_id": rows[0][2]}
], serenity_calls
'''


@pytest.mark.parametrize(("quota", "save_loss"), [(False, False), (True, False), (False, True)])
def test_scheduler_registered_callback_runs_batch_through_reload(
    quota: bool, save_loss: bool,
    tmp_path: Path, model_server: tuple[str, list[str], dict[str, Any]],
) -> None:
    """真实注册回调（issue #184）：Kimi 套餐形状专用 YAML 在任务前重载后生效，
    reasoning_effort=low 上送而 allowed_openai_params 不上线，落库真实报告与用量；
    自动 Serenity 守护在子进程内被替身隔离，不触达真实公共域。"""
    base, paths, state = model_server
    env_file = write_config(tmp_path, base)
    write_kimi_profile(tmp_path / "scheduler.yaml", base, "scheduler")
    extend_env_for_batch(tmp_path, env_file)
    state["serve_report"] = True
    if quota:
        state["quota"] = True
        with env_file.open("a") as f:
            f.write(f"\nSCHEDULER_LLM_QUOTA_FALLBACK_CONFIG={tmp_path / 'api.yaml'}\n")
    if save_loss:
        with env_file.open("a") as f:
            f.write("\nFIXTURE_SAVE_LOSS=true\n")
    result = run_process(env_file, _SCHEDULER_CALLBACK_BATCH_SCRIPT, timeout=240)
    assert result.returncode == 0, result.stdout + result.stderr
    wire = state["requests"]
    assert len(wire) == (2 if quota else 1), wire
    entry = wire[0]
    assert entry["path"] == "/scheduler-reloaded/v1/chat/completions", wire
    assert entry["model"] == "k3.1-pro" and entry["stream"], wire
    assert entry["reasoning_effort"] == "low", wire
    assert not entry["allowed_openai_params_on_wire"] and entry["expected_key"], wire
    if quota:
        assert wire[1]["model"] == "api-fixture" and wire[1]["reasoning_effort"] is None
        assert paths == ["/scheduler-reloaded/v1/chat/completions", "/api/v1/chat/completions"]
    else:
        assert paths == ["/scheduler-reloaded/v1/chat/completions"]


@pytest.mark.parametrize("filename", ["litellm_config.example.yaml", "litellm_kimi_code.example.yaml"])
def test_documented_model_deployments_pass_offline_preflight(filename: str) -> None:
    from src.config import Config
    from src.llm.analysis_transport import analysis_plan_ready
    from src.llm.native_transport import resolve_native_plan

    path = Path(__file__).resolve().parents[1] / "docs" / "examples" / filename
    entries = Config._parse_litellm_yaml(
        str(path), env={"LITELLM_API_KEY": _FIXTURE_KEY, "LLM_KIMI_API_KEY": _FIXTURE_KEY}
    )
    assert entries
    for entry in entries:
        assert analysis_plan_ready(resolve_native_plan(entry["model_name"], entries))
