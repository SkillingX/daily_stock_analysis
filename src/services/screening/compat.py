# -*- coding: utf-8 -*-
"""旧 AlphaSift 入口的兼容引擎解析（#182）。

同一解析在 status / strategies / screen 同步与入队各入口共享一次判定：
- ``SCREENING_BUILTIN_ENABLED=true``：显式内置路径（#180 语义不变）；
- ``ALPHASIFT_ENABLED=true`` 且外部适配层可用：外部路径（已安装用户回退不变）；
- ``ALPHASIFT_ENABLED=true`` 且外部包**可确认缺失**（expected missing）：
  内置兼容路径——持旧配置且未装外部包的用户继续可用原有策略入口；
- 其余：保持旧行为（外部路径按既有 403/424 语义失败）。

判定区分「预期缺失」与其他运行时异常：只有 ``alphasift`` /
``alphasift.dsa_adapter`` 的 ModuleNotFoundError 视为包缺失并进入兼容
路径；无关的 ImportError/RuntimeError 保持外部路径的异常诊断，不被吞成
兼容可用。
"""

from __future__ import annotations

import logging
from typing import Any, Dict, Optional, Tuple

from src.config import Config

logger = logging.getLogger(__name__)

ENGINE_EXTERNAL = "external"
ENGINE_BUILTIN = "builtin"

# 引擎来源披露（status.engine_source / 判定可观察性）。
SOURCE_SCREENING_FLAG = "screening_builtin_enabled"
SOURCE_EXTERNAL_ADAPTER = "external_adapter"
SOURCE_BUILTIN_COMPAT = "alphasift_builtin_compat"
SOURCE_DISABLED_DEFAULT = "disabled_default"


def resolve_screening_engine(
    config: Config,
    *,
    external_probe: Optional[Tuple[bool, bool]] = None,
) -> Dict[str, Any]:
    """省略 engine 字段的请求实际生效的引擎与来源（各入口共享一次判定）。

    ``external_probe`` 允许入口传入一次已有的外部探测结论
    ``(available, expected_missing)``：status / hotspots 等入口探测外部
    一次后把结论共享给本判定与可用性门，返回的 external/builtin 与生效
    标志不可能互相矛盾；None 时本函数自行探测一次。
    """
    if bool(getattr(config, "screening_builtin_enabled", False)):
        return {"engine": ENGINE_BUILTIN, "source": SOURCE_SCREENING_FLAG}
    if bool(getattr(config, "alphasift_enabled", False)):
        if external_probe is None:
            external_probe = _probe_external()
        external_available, compat_active = external_probe
        if external_available:
            return {"engine": ENGINE_EXTERNAL, "source": SOURCE_EXTERNAL_ADAPTER}
        if compat_active:
            return {"engine": ENGINE_BUILTIN, "source": SOURCE_BUILTIN_COMPAT}
        # 外部适配层存在但状态异常：不伪装成兼容可用，按外部路径失败。
        return {"engine": ENGINE_EXTERNAL, "source": SOURCE_EXTERNAL_ADAPTER}
    return {"engine": ENGINE_EXTERNAL, "source": SOURCE_DISABLED_DEFAULT}


def _probe_external() -> tuple[bool, bool]:
    """探测外部适配层；返回 (available, 是否可确认的预期缺失)。"""
    from src.services.alphasift_service import (
        _get_alphasift_status_snapshot,
        _is_missing_alphasift_module,
    )

    _, available, diagnostics = _get_alphasift_status_snapshot()
    if available:
        return True, False
    return False, bool(_is_missing_alphasift_module(diagnostics))


def builtin_gate_active(config: Config) -> bool:
    """内置读回/运行入口的启用判定：显式开关或兼容路径生效。"""
    resolved = resolve_screening_engine(config)
    return str(resolved.get("engine")) == ENGINE_BUILTIN


def compat_install_allowed(config: Config) -> bool:
    """修复安装入口的兼容判定：任何生效内置引擎都不触发安装器调用。

    显式 SCREENING_BUILTIN_ENABLED 与旧配置回退到内置，同一鉴权门后返回
    兼容安装状态，不得把外部包（及其 LiteLLM 依赖）装回。
    """
    return builtin_gate_active(config)


def compat_status_payload(
    config: Config,
    external_payload: Dict[str, Any],
    *,
    resolved: Optional[Dict[str, Any]] = None,
) -> Dict[str, Any]:
    """在既有 status 载荷上补兼容语义（additive，不改旧字段名）。

    ``resolved`` 由入口传入单次共享判定结果，避免对同一请求重复探测外部。
    """
    resolved = resolved or resolve_screening_engine(config)
    payload = dict(external_payload)
    payload["engine"] = resolved["engine"]
    payload["engine_source"] = resolved["source"]
    if resolved["source"] == SOURCE_BUILTIN_COMPAT:
        payload["available"] = True
        payload.setdefault(
            "compatibility_note",
            "外部 AlphaSift 包未安装：旧配置已切换到内置兼容引擎（原可用策略与热点入口保持可用）",
        )
    return payload
