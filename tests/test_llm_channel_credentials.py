# -*- coding: utf-8 -*-
"""Channel credential interpretation shared by runtime, setup wizard and validation.

Covers issue #142: the same synthetic channel credentials must yield the same
availability decision in the public setup status route, the settings validation
route and runtime config loading. Requests go through the real mounted router
with real ``Config``/env loading from a temporary ``.env``. All credentials are
synthetic fixtures.
"""

import io
import json
import os
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
from typing import Any, Dict
from unittest.mock import patch

from fastapi import FastAPI
from fastapi.testclient import TestClient

from api.v1.endpoints import system_config
from src.config import Config

BLANK = " , , "
SINGLE = "fixture-secret-single"
FIRST = "fixture-secret-first"
SECOND = "fixture-secret-second"
COMMA_SINGLE = "fixture-secret-with,comma"
SHARED = "fixture-secret-shared"
SECRETS = (FIRST, SECOND, SINGLE, COMMA_SINGLE, SHARED)
REMOTE = "https://model.example.invalid/v1"
GOOD = "openai/good-fixture"
BAD = "openai/bad-fixture"
PREFIX = "/api/v1/system/config"


def channel_env(name: str, **fields: str) -> dict[str, str]:
    defaults = {"PROTOCOL": "openai", "BASE_URL": REMOTE, "MODELS": f"{name}-fixture"}
    return {
        f"LLM_{name.upper()}_{key}": value
        for key, value in (defaults | fields).items()
    }


def redact(text: str) -> str:
    for secret in SECRETS:
        text = text.replace(secret, "<redacted>")
    return text


class ChannelCredentialInterpretationTestCase(unittest.TestCase):
    """Drive setup status, validation and runtime loading with one env fixture."""

    def setUp(self) -> None:
        self.temp_dir = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp_dir.cleanup)
        self.scratch = Path(self.temp_dir.name)
        self.env_path = self.scratch / ".env"
        self.env_path.write_text("STOCK_LIST=600519\n", encoding="utf-8")
        self._cwd = os.getcwd()
        os.chdir(self.scratch)
        self.addCleanup(os.chdir, self._cwd)

    def _probe(self, values: dict[str, str]) -> Dict[str, Any]:
        """Return setup checks, validation issues and runtime channels for one fixture."""
        values = {"STOCK_LIST": "600519", **values}
        self.env_path.write_text(
            "".join(f"{key}={json.dumps(value)}\n" for key, value in values.items()),
            encoding="utf-8",
        )
        base_env = {
            "ENV_FILE": str(self.env_path),
            "LITELLM_MODE": "PRODUCTION",
            "LITELLM_LOCAL_MODEL_COST_MAP": "true",
            "DATABASE_PATH": str(self.scratch / "fixture.sqlite"),
        }
        captured = io.StringIO()
        with patch.dict(os.environ, {**base_env, **values}, clear=True), redirect_stdout(
            captured
        ), redirect_stderr(captured):
            Config.reset_instance()
            app = FastAPI()
            app.include_router(system_config.router, prefix="/api/v1/system")
            with TestClient(app) as client:
                status = client.get(f"{PREFIX}/setup/status")
                validate = client.post(
                    f"{PREFIX}/validate",
                    json={
                        "items": [
                            {"key": key, "value": value}
                            for key, value in values.items()
                        ]
                    },
                )
                self.assertEqual(
                    (status.status_code, validate.status_code), (200, 200),
                    redact(captured.getvalue()),
                )
                combined_text = status.text + validate.text
                self.assertFalse(
                    any(secret in combined_text for secret in SECRETS),
                    redact(captured.getvalue()),
                )
                checks = {item["key"]: item for item in status.json()["checks"]}
                result = validate.json()
            config = Config.get_instance()
            runtime = {entry["name"]: entry["api_keys"] for entry in config.llm_channels}
            primary = config.litellm_model
            Config.reset_instance()
        return {
            "checks": checks,
            "issues": sorted(
                (issue["key"], issue["code"], issue["severity"])
                for issue in result["issues"]
            ),
            "valid": result["valid"],
            "runtime": runtime,
            "primary": primary,
            "config": config,
        }

    def test_only_remote_channel_with_blank_list_is_unavailable_everywhere(self) -> None:
        result = self._probe(
            {"LLM_CHANNELS": "bad", **channel_env("bad", API_KEYS=BLANK)}
        )
        self.assertEqual(
            (result["checks"]["llm_primary"]["status"], result["checks"]["llm_agent"]["status"]),
            ("needs_action", "needs_action"),
        )
        self.assertEqual(
            result["issues"], [("LLM_BAD_API_KEY", "missing_api_key", "error")]
        )
        self.assertFalse(result["valid"])
        self.assertEqual(result["runtime"], {})
        self.assertEqual(result["primary"], "")

    def test_valid_single_key_enables_channel_everywhere(self) -> None:
        result = self._probe(
            {
                "LLM_CHANNELS": "bad",
                **channel_env("bad", API_KEYS=BLANK, API_KEY=SINGLE),
            }
        )
        self.assertEqual(
            (result["checks"]["llm_primary"]["status"], result["checks"]["llm_agent"]["status"]),
            ("configured", "inherited"),
        )
        self.assertEqual(result["issues"], [])
        self.assertTrue(result["valid"])
        self.assertEqual(result["runtime"], {"bad": [SINGLE]})
        self.assertEqual(result["primary"], BAD)

    def test_valid_list_entries_win_over_single_key(self) -> None:
        result = self._probe(
            {
                "LLM_CHANNELS": "bad",
                **channel_env(
                    "bad",
                    API_KEYS=f", {FIRST}, , {SECOND},",
                    API_KEY=SINGLE,
                ),
            }
        )
        self.assertEqual(result["runtime"], {"bad": [FIRST, SECOND]})
        self.assertEqual(result["issues"], [])

    def test_comma_only_single_key_is_treated_as_empty(self) -> None:
        result = self._probe(
            {
                "LLM_CHANNELS": "bad",
                **channel_env("bad", API_KEYS="", API_KEY=BLANK),
            }
        )
        self.assertEqual(result["runtime"], {})
        self.assertEqual(
            (result["checks"]["llm_primary"]["status"], result["checks"]["llm_agent"]["status"]),
            ("needs_action", "needs_action"),
        )

    def test_interleaved_whitespace_single_key_is_treated_as_empty(self) -> None:
        result = self._probe(
            {
                "LLM_CHANNELS": "bad",
                **channel_env("bad", API_KEYS="", API_KEY=", ,\t,"),
            }
        )
        self.assertEqual(result["runtime"], {})
        self.assertEqual(
            (result["checks"]["llm_primary"]["status"], result["checks"]["llm_agent"]["status"]),
            ("needs_action", "needs_action"),
        )
        self.assertEqual(
            result["issues"], [("LLM_BAD_API_KEY", "missing_api_key", "error")]
        )

    def test_single_key_containing_comma_stays_one_credential(self) -> None:
        result = self._probe(
            {"LLM_CHANNELS": "bad", **channel_env("bad", API_KEY=COMMA_SINGLE)}
        )
        self.assertEqual(result["runtime"], {"bad": [COMMA_SINGLE]})
        self.assertEqual(result["issues"], [])

    def _mixed(self, extra: dict[str, str] | None = None) -> dict[str, str]:
        values = {
            "LLM_CHANNELS": "good,bad",
            **channel_env("good", API_KEY=SINGLE),
            **channel_env("bad", API_KEYS=BLANK),
        }
        values.update(extra or {})
        return values

    def test_selecting_unusable_channel_reports_role_diagnostics(self) -> None:
        expectations = {
            "LITELLM_MODEL": ("needs_action", "needs_action"),
            "AGENT_LITELLM_MODEL": ("configured", "needs_action"),
            "LITELLM_FALLBACK_MODELS": ("configured", "inherited"),
            "VISION_MODEL": ("configured", "inherited"),
        }
        severities = {
            "LITELLM_MODEL": "error",
            "AGENT_LITELLM_MODEL": "error",
            "LITELLM_FALLBACK_MODELS": "error",
            "VISION_MODEL": "warning",
        }
        for role in expectations:
            with self.subTest(role=role):
                result = self._probe(self._mixed({role: BAD}))
                self.assertEqual(
                    (
                        result["checks"]["llm_primary"]["status"],
                        result["checks"]["llm_agent"]["status"],
                    ),
                    expectations[role],
                )
                self.assertEqual(
                    result["issues"],
                    sorted(
                        [
                            ("LLM_BAD_API_KEY", "missing_api_key", "error"),
                            (role, "unknown_model", severities[role]),
                        ]
                    ),
                )
                self.assertEqual(result["runtime"], {"good": [SINGLE]})

    def test_restoring_single_key_clears_role_diagnostics(self) -> None:
        for role in (
            "LITELLM_MODEL",
            "AGENT_LITELLM_MODEL",
            "LITELLM_FALLBACK_MODELS",
            "VISION_MODEL",
        ):
            with self.subTest(role=role):
                result = self._probe(
                    self._mixed({role: BAD, "LLM_BAD_API_KEY": SECOND})
                )
                self.assertEqual(result["issues"], [])
                self.assertTrue(result["valid"])
                self.assertEqual(result["runtime"], {"good": [SINGLE], "bad": [SECOND]})

    def test_blank_anspire_channel_keys_fall_back_to_shared_keys(self) -> None:
        result = self._probe(
            {
                "LLM_CHANNELS": "anspire",
                "ANSPIRE_LLM_MODEL": "anspire-fixture",
                "ANSPIRE_LLM_BASE_URL": REMOTE,
                "ANSPIRE_API_KEYS": f",{SHARED},",
                "LLM_ANSPIRE_API_KEYS": BLANK,
                "LLM_ANSPIRE_API_KEY": BLANK,
            }
        )
        self.assertEqual(result["runtime"], {"anspire": [SHARED]})
        self.assertEqual(result["issues"], [])
        self.assertEqual(
            (result["checks"]["llm_primary"]["status"], result["checks"]["llm_agent"]["status"]),
            ("configured", "inherited"),
        )

    def _qualified_channel(self, extra: dict[str, str] | None = None) -> dict[str, str]:
        values = {
            "LLM_CHANNELS": "custom",
            "LLM_CUSTOM_MODELS": "groq/direct-fixture",
        }
        values.update(extra or {})
        return values

    def test_qualified_channel_without_key_is_unavailable_everywhere(self) -> None:
        result = self._probe(self._qualified_channel({"LLM_CUSTOM_API_KEYS": BLANK}))
        self.assertEqual(
            (result["checks"]["llm_primary"]["status"], result["checks"]["llm_agent"]["status"]),
            ("needs_action", "needs_action"),
        )
        self.assertEqual(
            result["issues"],
            [("LLM_CUSTOM_API_KEY", "missing_api_key", "error")],
        )
        self.assertEqual(result["runtime"], {})
        self.assertEqual(result["primary"], "")

    def test_qualified_channel_with_single_key_is_recognized_everywhere(self) -> None:
        result = self._probe(self._qualified_channel({"LLM_CUSTOM_API_KEY": SINGLE}))
        self.assertEqual(
            (result["checks"]["llm_primary"]["status"], result["checks"]["llm_agent"]["status"]),
            ("configured", "inherited"),
        )
        self.assertIn("groq/direct-fixture", result["checks"]["llm_primary"]["message"])
        self.assertEqual(result["issues"], [])
        self.assertTrue(result["valid"])
        self.assertEqual(result["runtime"], {"custom": [SINGLE]})
        self.assertEqual(result["primary"], "groq/direct-fixture")

    def test_qualified_channel_supports_explicit_primary_and_agent(self) -> None:
        result = self._probe(
            self._qualified_channel(
                {
                    "LLM_CUSTOM_API_KEY": SINGLE,
                    "LITELLM_MODEL": "groq/direct-fixture",
                    "AGENT_LITELLM_MODEL": "groq/direct-fixture",
                }
            )
        )
        self.assertEqual(
            (result["checks"]["llm_primary"]["status"], result["checks"]["llm_agent"]["status"]),
            ("configured", "configured"),
        )
        self.assertEqual(result["issues"], [])

    def test_bare_model_without_resolved_protocol_stays_incomplete(self) -> None:
        result = self._probe(
            self._qualified_channel(
                {"LLM_CUSTOM_API_KEY": SINGLE, "LLM_CUSTOM_MODELS": "bare-fixture"}
            )
        )
        self.assertEqual(
            (result["checks"]["llm_primary"]["status"], result["checks"]["llm_agent"]["status"]),
            ("needs_action", "needs_action"),
        )
        self.assertEqual(
            result["issues"],
            [("LLM_CUSTOM_MODELS", "missing_protocol", "error")],
        )
        # Runtime still loads the bare-route contents unchanged.
        self.assertEqual(result["runtime"], {"custom": [SINGLE]})
        self.assertEqual(result["primary"], "bare-fixture")

    def test_yaml_alias_wins_over_qualified_env_channel(self) -> None:
        api_model = "openai/api-fixture"
        yaml_path = self.scratch / "api.yaml"
        yaml_path.write_text(
            json.dumps(
                {
                    "model_list": [
                        {
                            "model_name": api_model,
                            "litellm_params": {
                                "model": api_model,
                                "api_base": REMOTE,
                                "api_key": "os.environ/FIXTURE_YAML_KEY",
                            },
                        }
                    ]
                }
            ),
            encoding="utf-8",
        )
        result = self._probe(
            self._qualified_channel(
                {
                    "LLM_CUSTOM_API_KEY": SINGLE,
                    "LITELLM_CONFIG": str(yaml_path),
                    "FIXTURE_YAML_KEY": SHARED,
                    "LITELLM_MODEL": api_model,
                }
            )
        )
        self.assertEqual(
            (result["checks"]["llm_primary"]["status"], result["checks"]["llm_agent"]["status"]),
            ("configured", "inherited"),
        )
        self.assertIn(api_model, result["checks"]["llm_primary"]["message"])
        self.assertEqual(result["primary"], api_model)
        self.assertEqual(result["runtime"], {})


if __name__ == "__main__":
    unittest.main()
