# -*- coding: utf-8 -*-
"""
Tool Registry for the Agent framework.

Provides:
- ToolParameter / ToolDefinition dataclasses
- ToolRegistry: central tool registry with multi-provider schema generation
- @tool decorator for easy tool registration
"""

import inspect
import logging
import time
from dataclasses import dataclass
from typing import Any, Callable, Dict, List, Optional, cast

logger = logging.getLogger(__name__)


# ============================================================
# Tool result terminal semantics (issue #174)
#
# 单一共享判定：tool_done 终态、研究证据留存、下游覆盖校验都以同一份
# 生产者契约为准。只认顶层失败/部分成功状态，不解读嵌套质量或覆盖标签；
# 空列表或有效空数据沿用成功契约。
# ============================================================

_TOOL_FAILURE_STATUSES = frozenset({"failed", "not_supported", "error"})


def classify_tool_result(result: Any) -> str:
    """Classify one tool result into its terminal status per producer contract.

    Returns ``"success"`` | ``"partial"`` | ``"failed"``.

    - 顶层 ``error`` 为真值或 ``success is False`` → 结构化失败。
    - 顶层 ``status`` 为 ``failed`` / ``not_supported`` / ``error`` → 失败
      （如 ``get_portfolio_snapshot``、``get_capital_flow`` 的顶层失败状态）。
    - 顶层 ``status == "partial"`` → 显式部分成功（生产者声明部分窗口/分区
      已验证可用，如 ``get_capital_flow``）。
    - 顶层 ``status == "ok"`` 且声明的可选组合块失败 → 部分成功（生产者
      承诺主数据加可选块，如 ``get_portfolio_snapshot`` 的 ``risk``）。
    - 其余（含空列表、``None``）→ 成功。
    """
    if not isinstance(result, dict):
        return "success"
    if result.get("error"):
        return "failed"
    if result.get("success") is False:
        return "failed"
    status = result.get("status")
    if status in _TOOL_FAILURE_STATUSES:
        return "failed"
    if status == "partial":
        return "partial"
    if status == "ok":
        for value in result.values():
            if isinstance(value, dict) and value.get("status") == "failed":
                return "partial"
    return "success"


def is_structured_tool_failure(result: Any) -> bool:
    """Return True when a tool result carries a producer-contract failure."""
    return classify_tool_result(result) == "failed"


# ============================================================
# Data classes
# ============================================================


class ToolNotFoundError(KeyError):
    """注册表精确名未命中。

    消息由本地注册表组装（请求名 + 可用名清单），不含供应商/用户数据，
    作为工具协议的结构化答复原样进入模型侧结果（issue #174 复审）。
    """


@dataclass
class ToolParameter:
    """Schema for a single tool parameter."""

    name: str
    type: str  # "string" | "number" | "integer" | "boolean" | "array" | "object"
    description: str
    required: bool = True
    enum: Optional[List[str]] = None
    default: Any = None


@dataclass
class ToolDefinition:
    """Complete definition of an agent-callable tool."""

    name: str
    description: str
    parameters: List[ToolParameter]
    handler: Callable[..., Any]
    category: str = "data"  # data | analysis | search | action

    # ----- Multi-provider schema converters -----

    def _params_json_schema(self) -> dict[str, Any]:
        """Convert parameters to JSON Schema (shared by OpenAI/Anthropic)."""
        properties: Dict[str, Any] = {}
        required: List[str] = []
        for p in self.parameters:
            prop: Dict[str, Any] = {"type": p.type, "description": p.description}
            if p.enum:
                prop["enum"] = p.enum
            properties[p.name] = prop
            if p.required:
                required.append(p.name)
        schema: Dict[str, Any] = {
            "type": "object",
            "properties": properties,
        }
        if required:
            schema["required"] = required
        return schema

    def to_openai_tool(self) -> dict[str, Any]:
        """Convert to OpenAI ``tools`` list element format."""
        return {
            "type": "function",
            "function": {
                "name": self.name,
                "description": self.description,
                "parameters": self._params_json_schema(),
            },
        }


# ============================================================
# Tool Registry
# ============================================================


class ToolRegistry:
    """Central registry for all agent-callable tools.

    Usage::

        registry = ToolRegistry()
        registry.register(tool_def)
        registry.execute("get_realtime_quote", stock_code="600519")
    """

    def __init__(self) -> None:
        self._tools: Dict[str, ToolDefinition] = {}

    # ----- Registration -----

    def register(self, tool_def: ToolDefinition) -> None:
        """Register a tool definition."""
        if tool_def.name in self._tools:
            logger.warning(f"Tool '{tool_def.name}' already registered, overwriting")
        self._tools[tool_def.name] = tool_def
        logger.debug(f"Registered tool: {tool_def.name} (category={tool_def.category})")

    def unregister(self, name: str) -> None:
        """Remove a registered tool."""
        self._tools.pop(name, None)

    # ----- Query -----

    def get(self, name: str) -> Optional[ToolDefinition]:
        """Return a tool definition by name."""
        return self._tools.get(name)

    def resolve(self, name: str) -> Optional[ToolDefinition]:
        """Return a tool definition by exact registered name."""
        return self._tools.get(name)

    def list_tools(self, category: Optional[str] = None) -> List[ToolDefinition]:
        """List all tools, optionally filtered by category."""
        tools = list(self._tools.values())
        if category:
            tools = [t for t in tools if t.category == category]
        return tools

    def list_names(self) -> List[str]:
        """Return all registered tool names."""
        return list(self._tools.keys())

    def __len__(self) -> int:
        return len(self._tools)

    def __contains__(self, name: str) -> bool:
        return name in self._tools

    # ----- Schema generation -----

    def to_openai_tools(self) -> List[dict[str, Any]]:
        """Generate OpenAI-format tools list (used by litellm for all providers)."""
        return [t.to_openai_tool() for t in self._tools.values()]

    # ----- Execution -----

    def execute(self, name: str, **kwargs: Any) -> Any:
        """Execute a registered tool by name.

        Returns the result as a JSON-serializable value.
        Raises ``KeyError`` if tool not found.
        Raises the handler's exception on execution failure.

        Tool names must match the registry exactly.
        """
        tool_def = self.resolve(name)
        if tool_def is None:
            raise ToolNotFoundError(
                f"Tool '{name}' not found in registry. Available: {self.list_names()}"
            )

        from src.core.research_run import current_research
        run = current_research.get()
        if run is not None:
            run.check()
        result = tool_def.handler(**kwargs)
        if run is not None:
            run.retain(name, result)
        return result


# ============================================================
# @tool decorator
# ============================================================

# Global default registry (singleton pattern)
_default_registry: Optional[ToolRegistry] = None


def get_default_registry() -> ToolRegistry:
    """Get or create the global default ToolRegistry."""
    global _default_registry
    if _default_registry is None:
        _default_registry = ToolRegistry()
    return _default_registry


def tool(
    name: str,
    description: str,
    category: str = "data",
    parameters: Optional[List[ToolParameter]] = None,
    registry: Optional[ToolRegistry] = None,
) -> Callable[[Callable[..., Any]], Callable[..., Any]]:
    """Decorator to register a function as an agent tool.

    Parameters can be specified explicitly or inferred from type hints.

    Example::

        @tool(name="get_realtime_quote", category="data",
              description="Get real-time stock quote")
        def get_realtime_quote(stock_code: str) -> dict:
            ...
    """

    def decorator(func: Callable[..., Any]) -> Callable[..., Any]:
        # Infer parameters from type hints if not provided
        params = parameters
        if params is None:
            params = _infer_parameters(func)

        tool_def = ToolDefinition(
            name=name,
            description=description,
            parameters=params,
            handler=func,
            category=category,
        )

        target_registry = registry or get_default_registry()
        target_registry.register(tool_def)

        # Attach metadata to function for introspection
        cast(Any, func)._tool_definition = tool_def
        return func

    return decorator


def _infer_parameters(func: Callable[..., Any]) -> List[ToolParameter]:
    """Infer ToolParameter list from function signature and type hints."""
    sig = inspect.signature(func)
    hints = getattr(func, "__annotations__", {})
    params: List[ToolParameter] = []

    type_map = {
        str: "string",
        int: "integer",
        float: "number",
        bool: "boolean",
        list: "array",
        dict: "object",
    }

    for param_name, param in sig.parameters.items():
        if param_name in ("self", "cls"):
            continue
        # Skip return annotation
        hint = hints.get(param_name, str)
        # Handle Optional and other typing constructs
        origin = getattr(hint, "__origin__", None)
        if origin is not None:
            # Optional[X] -> X, List[X] -> array, etc.
            args = getattr(hint, "__args__", ())
            if origin is list or (
                hasattr(origin, "__name__") and origin.__name__ == "List"
            ):
                param_type = "array"
            elif origin is dict:
                param_type = "object"
            else:
                # Union/Optional - use first non-None arg
                for a in args:
                    if a is not type(None):
                        param_type = type_map.get(a, "string")
                        break
                else:
                    param_type = "string"
        else:
            param_type = type_map.get(hint, "string")

        has_default = param.default is not inspect.Parameter.empty
        tp = ToolParameter(
            name=param_name,
            type=param_type,
            description=f"Parameter: {param_name}",
            required=not has_default,
            default=param.default if has_default else None,
        )
        params.append(tp)

    return params
