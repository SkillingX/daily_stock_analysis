# -*- coding: utf-8 -*-
"""Issue #58 部署工具依赖预检回归：真实导入链判定，失败必须显式报告。

原生工具与 iFinD MCP 必须在干净环境中可用。"""

from __future__ import annotations

import importlib
import os
from pathlib import Path
from unittest.mock import patch

import pytest

from scripts.check_tool_deps import CHECKS, preflight


def test_current_verified_combination_passes_preflight():
    """本仓库已验证组合下全部导入链可用（真实 import，无桩）。"""
    report = preflight()
    assert report["status"] == "ok", report
    assert all(check["status"] == "ok" for check in report["checks"])  # type: ignore[union-attr]
    versions = report["versions"]
    assert versions["httpx"] and versions["mcp"]  # type: ignore[index]


def test_checks_cover_the_real_tools_import_chain():
    """预检覆盖 原生工具路径与当前 MCP transport。"""
    names = {name for name, _, _ in CHECKS}
    assert "native_tools" in names
    assert "builtin_screening" in names
    assert "mcp_streamable_http_transport" in names
    # 每条 (module, attribute) 都真实可导入 —— 防止预检列表与生产导入漂移。
    for _, module, attribute in CHECKS:
        assert getattr(importlib.import_module(module), attribute) is not None


def test_failed_import_is_reported_not_swallowed(monkeypatch: pytest.MonkeyPatch):
    """导入失败（如旧 mcp 缺 CacheableResult）→ 预检明确 failed，不静默放行。"""
    def broken_import(module: str):
        if module.startswith("mcp"):
            raise ImportError("cannot import name 'CacheableResult' from 'mcp.types'")
        return importlib.import_module(module)

    monkeypatch.setattr("scripts.check_tool_deps.import_module", broken_import)
    report = preflight()
    assert report["status"] == "failed"
    failures = [check for check in report["checks"] if check["status"] == "failed"]  # type: ignore[union-attr]
    assert failures and "CacheableResult" in str(failures[0]["error"])


def test_fatal_group_member_is_never_absorbed_by_preflight(monkeypatch: pytest.MonkeyPatch):
    """取消成员不能让预检吸收同组的 SystemExit：致命组保持传播（与运行时同契约）。"""
    import asyncio

    def fatal_import(module: str):
        raise BaseExceptionGroup("import stopped", [asyncio.CancelledError(), SystemExit(9)])

    monkeypatch.setattr("scripts.check_tool_deps.import_module", fatal_import)
    with pytest.raises(BaseExceptionGroup) as excinfo:
        preflight()
    assert excinfo.value.subgroup(SystemExit) is not None


@pytest.mark.parametrize("package", ["litellm", "alphasift"])
def test_old_environment_cannot_be_activated(monkeypatch: pytest.MonkeyPatch, package: str) -> None:
    monkeypatch.setattr("scripts.check_tool_deps.find_spec", lambda name: object() if name == package else None)
    report = preflight()
    assert report["status"] == "failed"
    assert any(row["check"] == package and row["status"] == "failed" for row in report["checks"])


@patch.dict(os.environ, {"ENV_FILE": os.devnull}, clear=True)
def test_preflight_checks_effective_vision_and_never_overrides_broken_yaml(tmp_path, monkeypatch):
    from scripts.check_tool_deps import main
    from src.config import Config
    from src.llm.native_transport import resolve_opted_in_native_plan

    yaml = tmp_path / "routes.yaml"
    yaml.write_text("model_list:\n  - model_name: primary\n    litellm_params:\n"
                    "      model: openai/chat\n      api_base: https://primary.example/v1\n")
    monkeypatch.setattr(Config, "_instance", None)
    monkeypatch.setattr("sys.argv", ["check_tool_deps", "--routes"])
    monkeypatch.setenv("LITELLM_CONFIG", str(yaml))
    monkeypatch.setenv("LITELLM_MODEL", "primary")
    monkeypatch.setenv("VISION_MODEL", "openai/vision")
    monkeypatch.setenv("OPENAI_VISION_MODEL", "retired/model")
    monkeypatch.setenv("OPENAI_API_BASE", "https://vision.example/v1")
    monkeypatch.setenv("OPENAI_API_KEY", "fixture-only")
    assert main() == 0
    from src.llm.analysis_transport import resolve_analysis_deployments

    primary = resolve_opted_in_native_plan("primary", Config.get_instance())
    assert not resolve_analysis_deployments(primary)[0].api_key
    plan = resolve_opted_in_native_plan("openai/vision", Config.get_instance())
    assert plan.deployments[0].api_base == "https://vision.example/v1"
    yaml.write_text(yaml.read_text() + "  - model_name: openai/vision\n    litellm_params:\n"
                    "      model: openai/vision\n      api_base: https://another.example/v1\n"
                    "      api_key: os.environ/UNSET_VISION_CREDENTIAL\n")
    monkeypatch.setattr(Config, "_instance", None)
    assert main() == 1


@patch.dict(os.environ, {"ENV_FILE": os.devnull}, clear=True)
def test_aihubmix_key_never_inherits_legacy_api_base(monkeypatch):
    from src.config import Config

    monkeypatch.setenv("AIHUBMIX_KEY", "fixture-only")
    monkeypatch.setenv("OPENAI_API_BASE", "https://other.example/v1")
    config = Config._load_from_env()
    assert config.openai_base_url == "https://aihubmix.com/v1"


@patch.dict(os.environ, {"ENV_FILE": os.devnull}, clear=True)
@pytest.mark.parametrize("selection", ["AGENT_LITELLM_MODEL", "VISION_MODEL"])
def test_routes_validate_every_selected_deployment(
    tmp_path, monkeypatch: pytest.MonkeyPatch, selection: str,
) -> None:
    from scripts.check_tool_deps import main
    from src.config import Config

    routes = tmp_path / "routes.yaml"
    routes.write_text(
        "model_list:\n"
        "  - model_name: primary\n    litellm_params: {model: openai/chat, api_base: https://primary.example/v1}\n"
        "  - model_name: extra\n    litellm_params: {model: openai/test, api_base: https://extra.example/v1}\n"
        "  - model_name: extra\n    litellm_params:\n"
        "      model: openai/test\n      api_base: https://second.example/v1\n"
        "      allowed_openai_params: [unknown_control]\n"
    )
    monkeypatch.setattr(Config, "_instance", None)
    monkeypatch.setattr("sys.argv", ["check_tool_deps", "--routes"])
    monkeypatch.setenv("LITELLM_CONFIG", str(routes))
    monkeypatch.setenv("LITELLM_MODEL", "primary")
    monkeypatch.setenv(selection, "extra")
    assert main() == 1


def test_workflow_baseline_rejects_incomplete_agent_route() -> None:
    from scripts.model_workflow_baseline import real_provider_preflight
    from src.config import Config

    config = Config(agent_litellm_model="research", llm_model_list=[
        {"model_name": "research", "litellm_params": {"model": "openai/chat", "api_base": "https://test.example/v1"}},
        {"model_name": "research", "litellm_params": {"model": "openai/broken"}},
    ])
    assert not real_provider_preflight(config)[0]


@patch.dict(os.environ, {"ENV_FILE": os.devnull}, clear=True)
@pytest.mark.parametrize("setting", ["VISION_MODEL", "OPENAI_VISION_MODEL"])
def test_vision_preflight_cannot_borrow_quota_reserve(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, setting: str,
) -> None:
    from scripts.check_tool_deps import main
    from src.config import Config
    from src.services.image_stock_extractor import _call_litellm_vision

    for alias, variable in (("primary", "LITELLM_CONFIG"), ("reserve", "LLM_QUOTA_FALLBACK_CONFIG")):
        path = tmp_path / f"{alias}.yaml"
        path.write_text(
            f"model_list:\n  - model_name: {alias}\n    litellm_params:\n"
            f"      model: openai/chat\n      api_base: https://{alias}.example/v1\n      api_key: fixture-key\n"
        )
        monkeypatch.setenv(variable, str(path))
    monkeypatch.setattr(Config, "_instance", None)
    monkeypatch.setattr("sys.argv", ["check_tool_deps", "--routes"])
    monkeypatch.setenv("LITELLM_MODEL", "primary")
    monkeypatch.setenv(setting, "reserve")
    with pytest.raises(ValueError, match="No supported native vision deployment"):
        _call_litellm_vision("fixture", "image/png")
    assert main() == 1
