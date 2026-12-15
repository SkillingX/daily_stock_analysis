# -*- coding: utf-8 -*-
"""Channel credential interpretation shared by runtime, setup wizard and validation.

Covers issue #142: the same synthetic channel credentials must yield the same
availability decision in the public setup status, the settings validation route
and runtime config loading. All credentials are synthetic fixtures.
"""

import os
import tempfile
import unittest
from pathlib import Path
from typing import Any, Dict
from unittest.mock import patch

from api.v1.endpoints.system_config import get_setup_status, validate_system_config
from api.v1.schemas.system_config import (
    SetupStatusResponse,
    SystemConfigUpdateItem,
    ValidateSystemConfigRequest,
    ValidateSystemConfigResponse,
)
from src.config import Config
from src.core.config_manager import ConfigManager
from src.services.system_config_service import SystemConfigService

BLANK = " , , "
SINGLE = "fixture-secret-single"
FIRST = "fixture-secret-first"
SECOND = "fixture-secret-second"
COMMA_SINGLE = "fixture-secret-with,comma"
SHARED = "fixture-secret-shared"
REMOTE = "https://model.example.invalid/v1"
GOOD = "openai/good-fixture"
BAD = "openai/bad-fixture"


def channel_env(name: str, **fields: str) -> dict[str, str]:
    defaults = {"PROTOCOL": "openai", "BASE_URL": REMOTE, "MODELS": f"{name}-fixture"}
    return {
        f"LLM_{name.upper()}_{key}": value
        for key, value in (defaults | fields).items()
    }


class ChannelCredentialInterpretationTestCase(unittest.TestCase):
    """Drive setup status, validation and runtime loading with one env fixture."""

    def setUp(self) -> None:
        self.temp_dir = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp_dir.cleanup)
        self.env_path = Path(self.temp_dir.name) / ".env"
        self.env_path.write_text("STOCK_LIST=600519\n", encoding="utf-8")

    def _probe(self, values: dict[str, str]) -> Dict[str, Any]:
        """Return setup checks, validation issues and runtime channels for one fixture."""
        self.env_path.write_text(
            "".join(f"{key}={value}\n" for key, value in values.items()),
            encoding="utf-8",
        )
        with patch.dict(
            os.environ,
            {"ENV_FILE": str(self.env_path), **values},
            clear=True,
        ), patch("src.config.setup_env"), patch.object(
            Config, "_parse_litellm_yaml", return_value=[]
        ):
            Config.reset_instance()
            service = SystemConfigService(manager=ConfigManager(env_path=self.env_path))
            # Exercise the public setup-status and validation route handlers with
            # the real request/response schemas and this service instance.
            status: SetupStatusResponse = get_setup_status(service=service)
            checks = {check.key: check for check in status.checks}
            validation: ValidateSystemConfigResponse = validate_system_config(
                request=ValidateSystemConfigRequest(
                    items=[
                        SystemConfigUpdateItem(key=key, value=value)
                        for key, value in values.items()
                    ]
                ),
                service=service,
            )
            config = Config.get_instance()
            runtime = {
                entry["name"]: entry["api_keys"] for entry in config.llm_channels
            }
            Config.reset_instance()
        return {
            "checks": checks,
            "issues": sorted(
                (issue.key, issue.code, issue.severity)
                for issue in validation.issues
            ),
            "valid": validation.valid,
            "runtime": runtime,
            "primary": config.litellm_model,
        }

    def test_only_remote_channel_with_blank_list_is_unavailable_everywhere(self) -> None:
        result = self._probe(
            {"LLM_CHANNELS": "bad", **channel_env("bad", API_KEYS=BLANK)}
        )
        self.assertEqual(
            (result["checks"]["llm_primary"].status, result["checks"]["llm_agent"].status),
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
            (result["checks"]["llm_primary"].status, result["checks"]["llm_agent"].status),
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
            (result["checks"]["llm_primary"].status, result["checks"]["llm_agent"].status),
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
            (result["checks"]["llm_primary"].status, result["checks"]["llm_agent"].status),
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
                        result["checks"]["llm_primary"].status,
                        result["checks"]["llm_agent"].status,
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
            (result["checks"]["llm_primary"].status, result["checks"]["llm_agent"].status),
            ("configured", "inherited"),
        )


if __name__ == "__main__":
    unittest.main()
