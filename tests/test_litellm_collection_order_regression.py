# -*- coding: utf-8 -*-
"""#145 回归：分析测试先收集不得破坏真实 LiteLLM 子模块导入。

用冷进程复现真实收集缝隙：先导入分析契约测试模块（模拟 pytest 先收集
tests/test_analysis_api_contract.py），再做 src.agent.llm_adapter 依赖的
真实子模块导入。基线上模块级 stub 会让后者 ImportError；修复后通过。
本模块不继承任何 xfail 标记，基线上即为普通失败断言。
"""

import os
import subprocess
import sys
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[1]

_SEAM_SCRIPT = """\
import tests.test_analysis_api_contract  # noqa: F401  模拟分析测试先被收集
import litellm
from litellm.litellm_core_utils.streaming_handler import CustomStreamWrapper  # noqa: F401
import src.agent.llm_adapter  # noqa: F401

assert hasattr(litellm, "__path__"), "litellm 应保持为真实 package"
assert CustomStreamWrapper is not None
"""


def test_analysis_collection_keeps_real_litellm_submodules_importable() -> None:
    env = dict(os.environ)
    env.setdefault("ENV_FILE", "/dev/null")
    result = subprocess.run(
        [sys.executable, "-c", _SEAM_SCRIPT],
        cwd=str(REPO_ROOT),
        env=env,
        capture_output=True,
        text=True,
        timeout=300,
    )
    assert result.returncode == 0, (
        "分析测试模块先导入后，真实 LiteLLM 子模块导入失败 "
        f"(returncode={result.returncode}):\n{result.stderr}"
    )
