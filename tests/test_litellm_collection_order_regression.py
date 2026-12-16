# -*- coding: utf-8 -*-
"""#145/#151 回归：测试模块先收集不得破坏真实 LiteLLM 子模块导入。

用冷进程复现真实收集缝隙：先导入历史上会安装模块级 LiteLLM 替身的
测试模块（模拟 pytest 先收集 tests/test_analysis_api_contract.py 或
tests/test_task_service.py），再做真实子模块导入。历史上模块级 stub
曾让后者 ImportError；修复后应保持可导入。
"""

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
