from __future__ import annotations

from typing import Any

import pytest

from src import analyzer as analyzer_module
from src.analyzer import GeminiAnalyzer
from src.config import Config


def test_legacy_openai_model_default_uses_minimax_m31_flash() -> None:
    assert Config().openai_model == "MiniMax-M3.1-Flash"


@pytest.mark.parametrize(
    ("model", "expected_effort"),
    [
        ("openai/MiniMax-M3.1-Flash", "low"),
        ("openai/glm-5.3", None),
    ],
)
def test_analyzer_dispatch_applies_reasoning_only_to_minimax_m31(
    model: str,
    expected_effort: str | None,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    captured: dict[str, Any] = {}

    def fake_dispatch(plan: Any, kwargs: dict[str, Any]) -> dict[str, Any]:
        captured.update(kwargs)
        return kwargs

    monkeypatch.setattr(analyzer_module, "dispatch_native_plan", fake_dispatch)
    config = Config(
        litellm_model=model,
        minimax_reasoning_effort="low",
        openai_api_keys=["fixture-key"], openai_base_url="https://fixture.example/v1",
    )
    analyzer = GeminiAnalyzer(config=config)
    analyzer._dispatch_litellm_completion(
        model,
        {"model": model, "messages": []},
        config=config,
    )

    if expected_effort is None:
        assert "extra_body" not in captured
    else:
        assert captured["extra_body"] == {
            "thinking": {"type": "adaptive"},
            "reasoning_effort": expected_effort,
        }
