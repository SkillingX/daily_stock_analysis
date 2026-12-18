# -*- coding: utf-8 -*-
"""旧 AlphaSift 八策略注册表（pinned 定义）。

策略语义 pinned 自上游 ZhuLinsen/daily_stock_analysis in-tree 快照
（22b11ea4cb38df184fceb374ee510eb18da0d208）
``src/services/screening/strategies/*.yaml``，该快照派生自 AlphaSift
revision 9f522747caafd3c0b1ddb7e14d5cf44c8580b6cf（Apache-2.0），本模块
按同许可移植并保留归属。YAML 资产位于打包资产 ``strategies/screening/``，
与根目录自然语言技能 ``strategies/*.yaml`` 不冲突。

与上游的偏差（有意保留）：shrink_pullback 上游 v1.1 在未升版时追加了
volatility/drawdown/ATR 三个硬过滤否决；本仓库保持旧 AlphaSift 安装版
（14e74fc0819267f7c04c3117a0dd0fe3f9b19404）的有效上一版规则（见该 YAML
头部说明）。dual_low 的运行时常量以 ``builtin_engine`` 为准并有测试
防漂移。
"""

from __future__ import annotations

import logging
from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path
from typing import Any, Dict, Optional, Tuple

import yaml

logger = logging.getLogger(__name__)

# 打包资产根：src/services/screening/ → 仓库根（四层 parent，与
# src/agent/skills 同深度约定）；PyInstaller onedir 下数据目录落在
# _internal/strategies，__file__ 相对推导同样成立。
STRATEGIES_DIR = (
    Path(__file__).resolve().parent.parent.parent.parent / "strategies" / "screening"
)


@dataclass(frozen=True)
class ScreeningStrategyDefinition:
    """一个 pinned 策略的运行语义（YAML screening 段的强类型视图）。"""

    strategy_id: str
    display_name: str
    description: str
    category: str
    version: str
    tags: Tuple[str, ...]
    market_scope: Tuple[str, ...]
    hard_filters: Dict[str, Any]
    factor_weights: Dict[str, float]
    scoring_profile: Dict[str, float]
    risk_profile: Dict[str, float]
    portfolio_profile: Dict[str, Any]
    enabled: bool


def _parse_definition(path: Path) -> Optional[ScreeningStrategyDefinition]:
    try:
        raw = yaml.safe_load(path.read_text(encoding="utf-8"))
    except OSError as exc:
        logger.warning("读取策略定义失败 %s: %s", path, exc)
        return None
    if not isinstance(raw, dict):
        logger.warning("策略定义结构非法 %s", path)
        return None
    screening = raw.get("screening")
    if not isinstance(screening, dict):
        logger.warning("策略 %s 缺少 screening 段", path)
        return None
    strategy_id = str(raw.get("name") or path.stem)
    version = str(raw.get("version") or "")
    return ScreeningStrategyDefinition(
        strategy_id=strategy_id,
        display_name=str(raw.get("display_name") or strategy_id),
        description=str(raw.get("description") or ""),
        category=str(raw.get("category") or ""),
        version=version,
        tags=tuple(str(item) for item in (raw.get("tags") or []) if str(item).strip()),
        market_scope=tuple(
            str(item) for item in (screening.get("market_scope") or ["cn"])
        ),
        hard_filters={
            str(key): value
            for key, value in (screening.get("hard_filters") or {}).items()
            if value is not None
        },
        factor_weights={
            str(key): float(value)
            for key, value in (screening.get("factor_weights") or {}).items()
        },
        scoring_profile={
            str(key): float(value)
            for key, value in (screening.get("scoring_profile") or {}).items()
        },
        risk_profile={
            str(key): float(value)
            for key, value in (screening.get("risk_profile") or {}).items()
        },
        portfolio_profile=(
            dict(screening.get("portfolio_profile") or {})
            if isinstance(screening.get("portfolio_profile"), dict)
            else {}
        ),
        enabled=bool(screening.get("enabled", True)),
    )


@lru_cache(maxsize=1)
def _load_all() -> Tuple[ScreeningStrategyDefinition, ...]:
    definitions: list[ScreeningStrategyDefinition] = []
    if not STRATEGIES_DIR.is_dir():
        raise FileNotFoundError(
            f"内置选股策略资产缺失：{STRATEGIES_DIR} 不存在；请确认部署产物完整"
        )
    for path in sorted(STRATEGIES_DIR.glob("*.yaml")):
        definition = _parse_definition(path)
        if definition is not None:
            definitions.append(definition)
    if not definitions:
        raise FileNotFoundError(
            f"内置选股策略资产为空：{STRATEGIES_DIR} 下没有任何可用策略定义"
        )
    return tuple(definitions)


def load_screening_strategies() -> Dict[str, ScreeningStrategyDefinition]:
    """按 strategy_id 索引的全部启用策略（每次调用返回同一份冻结定义）。"""
    return {
        definition.strategy_id: definition
        for definition in _load_all()
        if definition.enabled
    }


def get_strategy_definition(strategy_id: str) -> ScreeningStrategyDefinition:
    """按 id 取 pinned 策略定义；未知 id 抛 KeyError（调用方转为 422）。"""
    definition = load_screening_strategies().get(str(strategy_id or "").strip())
    if definition is None:
        raise KeyError(f"未知内置选股策略: {strategy_id}")
    return definition


STRATEGY_IDS: Tuple[str, ...] = tuple(
    definition.strategy_id for definition in _load_all()
)
