"""Legacy one-shot recovery for callers still using the original transport."""

from time import monotonic
from typing import Any, Callable, Dict, List, Optional
from src.llm.upstream_errors import classify_litellm_generation_param_error as classify_litellm_generation_param_error
from src.llm.generation_params import apply_litellm_param_recovery, remember_litellm_generation_param_recovery


def call_litellm_with_param_recovery(
    call: Callable[[Dict[str, Any]], Any],
    *,
    model: str,
    call_kwargs: Dict[str, Any],
    model_list: Optional[List[Dict[str, Any]]] = None,
    cache_recovery: bool = True,
    logger: Optional[Any] = None,
    log_label: str = "[LiteLLM]",
) -> Any:
    """Call LiteLLM once, then retry once for explicit generation-parameter errors."""
    started_at = monotonic()
    effective_kwargs = dict(call_kwargs)
    try:
        return call(effective_kwargs)
    except Exception as exc:
        from src.llm.native_transport import NativeRateLimitError

        if (
            isinstance(exc, NativeRateLimitError)
            or getattr(exc, "partial_delivery", False)
            or getattr(exc, "recovery_handled", False)
        ):
            raise
        recovery = classify_litellm_generation_param_error(exc)
        if recovery is None:
            raise
        retry_kwargs = apply_litellm_param_recovery(effective_kwargs, recovery)
        if retry_kwargs == effective_kwargs:
            raise
        if logger is not None:
            logger.warning(
                "%s %s generation parameter rejected (%s), retrying once with request-scoped recovery",
                log_label,
                model,
                recovery.reason,
            )
        timeout = effective_kwargs.get("timeout")
        if isinstance(timeout, (int, float)):
            remaining = timeout - (monotonic() - started_at)
            if remaining <= 0:
                raise TimeoutError("LLM deadline exhausted before parameter recovery") from exc
            retry_kwargs["timeout"] = remaining
        response = call(retry_kwargs)
        if cache_recovery:
            remember_litellm_generation_param_recovery(
                model,
                recovery,
                model_list=model_list,
                request_overrides=retry_kwargs,
            )
        return response
