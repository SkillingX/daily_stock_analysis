# -*- coding: utf-8 -*-
"""在冷进程中先导入指定测试模块，再验证真实 LiteLLM 子模块仍可导入。"""

import os
import subprocess
import sys
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parents[1]

_CHILD_SCRIPT = """\
import importlib
import sys

importlib.import_module(sys.argv[1])
import litellm
from litellm.litellm_core_utils.streaming_handler import CustomStreamWrapper  # noqa: F401
import src.agent.llm_adapter  # noqa: F401

assert hasattr(litellm, "__path__"), "litellm 应保持为真实 package"
assert CustomStreamWrapper is not None
"""


@pytest.mark.parametrize(
    "collected_module",
    [
        pytest.param("tests.test_analysis_api_contract", id="analysis-#145"),
        pytest.param("tests.test_task_service", id="task-service-#151"),
        pytest.param(
            "tests.test_compass_pipeline", id="compass-pipeline-#154"
        ),
        pytest.param(
            "tests.test_pipeline_market_phase_context",
            id="market-phase-context-#154",
        ),
        pytest.param(
            "tests.test_pipeline_prefetch_dry_run", id="prefetch-dry-run-#157"
        ),
        pytest.param(
            "tests.test_pipeline_notification_image_routing",
            id="notification-image-routing-#157",
        ),
        pytest.param(
            "tests.test_pipeline_single_stock_notify",
            id="single-stock-notify-#157",
        ),
        pytest.param(
            "tests.test_pipeline_single_notify_thread_safety",
            id="single-notify-thread-safety-#157",
        ),
        pytest.param(
            "tests.test_agent_orchestrator_sniper_fallback",
            id="agent-sniper-fallback-#157",
        ),
        pytest.param("tests.test_market_review", id="market-review-#157"),
        pytest.param(
            "tests.test_realtime_quote_fallback_logging",
            id="realtime-quote-fallback-#157",
        ),
        pytest.param("tests.test_run_flow", id="run-flow-#157"),
        pytest.param("tests.test_agent_registry", id="agent-registry-#163"),
        pytest.param("tests.test_agent_sse_cleanup", id="agent-sse-cleanup-#163"),
        pytest.param("tests.test_main_schedule_mode", id="main-schedule-mode-#163"),
        pytest.param(
            "tests.test_market_review_runtime", id="market-review-runtime-#163"
        ),
        pytest.param(
            "tests.test_akshare_history_timeout", id="akshare-history-timeout-#163"
        ),
        pytest.param(
            "tests.test_hk_stock_name_fallback", id="hk-stock-name-fallback-#163"
        ),
        pytest.param(
            "tests.test_tushare_fetcher_followups",
            id="tushare-fetcher-followups-#163",
        ),
        pytest.param(
            "tests.test_tushare_fetcher_get_stock_list",
            id="tushare-fetcher-get-stock-list-#163",
        ),
        pytest.param(
            "tests.test_tushare_fetcher_http_client",
            id="tushare-fetcher-http-client-#163",
        ),
    ],
)
def test_collection_keeps_real_litellm_submodules_importable(
    collected_module: str,
) -> None:
    env = dict(os.environ)
    env.setdefault("ENV_FILE", "/dev/null")
    result = subprocess.run(
        [sys.executable, "-c", _CHILD_SCRIPT, collected_module],
        cwd=str(REPO_ROOT),
        env=env,
        capture_output=True,
        text=True,
        timeout=300,
    )
    assert result.returncode == 0, (
        f"{collected_module} 先导入后，真实 LiteLLM 子模块导入失败 "
        f"(returncode={result.returncode}):\n{result.stderr}"
    )
