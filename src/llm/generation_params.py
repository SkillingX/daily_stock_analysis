"""Compatibility imports and local channel rules outside the pinned engine."""

from typing import Any, Dict, List, Optional
from src.llm import upstream_generation_params as upstream
from src.llm.upstream_generation_params import (
    GenerationParamRecovery as GenerationParamRecovery,
    TemperatureDirective as TemperatureDirective,
    _merge_omit_params as _merge_omit_params,
    _model_parts as _model_parts,
    _resolve_litellm_model_list_entries as _resolve_litellm_model_list_entries,
    anthropic_claude_5_plus_version as anthropic_claude_5_plus_version,
    apply_litellm_param_recovery as apply_litellm_param_recovery,
    clear_litellm_generation_param_recovery_cache as clear_litellm_generation_param_recovery_cache,
    get_cached_litellm_generation_param_recovery as get_cached_litellm_generation_param_recovery,
    get_fixed_litellm_temperature as get_fixed_litellm_temperature,
    is_minimax_m4_model as is_minimax_m4_model,
    normalize_litellm_temperature as normalize_litellm_temperature,
    remember_litellm_generation_param_recovery as remember_litellm_generation_param_recovery,
    resolve_litellm_thinking_enabled as resolve_litellm_thinking_enabled,
    resolve_litellm_wire_model as resolve_litellm_wire_model,
)


def resolve_litellm_temperature_directive(
    model: str,
    *,
    model_list: Optional[List[Dict[str, Any]]] = None,
    request_overrides: Optional[Dict[str, Any]] = None,
) -> TemperatureDirective:
    """Resolve the request-scoped temperature directive for a LiteLLM model."""
    wire = resolve_litellm_wire_model(model, model_list)
    if any(part.startswith("kimi-k3.1-pro") for part in _model_parts(wire)):
        return TemperatureDirective(omit_temperature=True, reason="provider_default_temperature")
    return upstream.resolve_litellm_temperature_directive(
        model, model_list=model_list, request_overrides=request_overrides
    )


def apply_litellm_generation_params(
    call_kwargs: Dict[str, Any],
    model: str,
    temperature: Optional[float],
    *,
    default_temperature: float = 0.7,
    model_list: Optional[List[Dict[str, Any]]] = None,
    request_overrides: Optional[Dict[str, Any]] = None,
) -> Dict[str, Any]:
    """Return kwargs with model-compatible generation parameters applied."""
    updated = dict(call_kwargs)
    effective_overrides = request_overrides if request_overrides is not None else updated
    directive = resolve_litellm_temperature_directive(
        model,
        model_list=model_list,
        request_overrides=effective_overrides,
    )
    if directive.omit_temperature:
        updated.pop("temperature", None)
    elif directive.temperature is not None:
        updated["temperature"] = directive.temperature
    else:
        updated["temperature"] = default_temperature if temperature is None else float(temperature)
    cached_recovery = get_cached_litellm_generation_param_recovery(
        model,
        model_list=model_list,
        request_overrides=updated,
    )
    if cached_recovery:
        updated = apply_litellm_param_recovery(updated, cached_recovery)
    return updated


def apply_minimax_reasoning_params(
    call_kwargs: Dict[str, Any],
    wire_models: List[str],
    reasoning_effort: str,
) -> Dict[str, Any]:
    """Apply MiniMax M3.1-Flash thinking controls to its resolved deployments."""
    if not wire_models:
        return call_kwargs

    for wire_model in wire_models:
        parts = _model_parts(wire_model)
        if len(parts) < 2 or parts[0] not in {"openai", "minimax"} or parts[1] != "minimax-m3.1-flash":
            return call_kwargs

    updated = dict(call_kwargs)
    existing_extra_body = updated.get("extra_body")
    if existing_extra_body is not None and not isinstance(existing_extra_body, dict):
        return updated
    extra_body = dict(existing_extra_body or {})
    extra_body.update(
        {
            "thinking": {"type": "adaptive"},
            "reasoning_effort": reasoning_effort,
        }
    )
    updated["extra_body"] = extra_body
    return updated
