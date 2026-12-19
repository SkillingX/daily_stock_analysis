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
ENV_OVERRIDE = "fixture-secret-override"
SECRETS = (FIRST, SECOND, SINGLE, COMMA_SINGLE, SHARED, ENV_OVERRIDE)
REMOTE = "https://model.example.invalid/v1"
MALFORMED_URL = "http://[::1"
GOOD = "openai/good-fixture"
BAD = "openai/bad-fixture"
UGLY = "minimax/ugly-fixture"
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

    def _probe(
        self,
        values: dict[str, str],
        process: dict[str, str] | None = None,
        validate_items: list[dict[str, str]] | None = None,
    ) -> Dict[str, Any]:
        """Return setup checks, validation issues and runtime channels for one fixture.

        The fixture values live only in the temporary ``.env`` file; the
        process environment carries just the explicit base variables plus any
        deliberately conflicting ``process`` overrides. The validation request
        submits a neutral allowed update by default, so validated state comes
        from the file/process boundary rather than an echo of the fixture.
        """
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
        submitted = validate_items or [{"key": "STOCK_LIST", "value": "600519"}]
        captured = io.StringIO()
        with patch.dict(
            os.environ, {**base_env, **(process or {})}, clear=True
        ), redirect_stdout(captured), redirect_stderr(captured):
            Config.reset_instance()
            try:
                app = FastAPI()
                app.include_router(system_config.router, prefix="/api/v1/system")
                with TestClient(app) as client:
                    status = client.get(f"{PREFIX}/setup/status")
                    validate = client.post(
                        f"{PREFIX}/validate",
                        json={"items": submitted},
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
                runtime = {
                    entry["name"]: entry["api_keys"] for entry in config.llm_channels
                }
                primary = config.litellm_model
            finally:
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

    def test_setup_requires_a_real_endpoint_for_legacy_openai(self) -> None:
        for base_key in ("", "OPENAI_API_BASE", "OPENAI_BASE_URL"):
            with self.subTest(base_key=base_key):
                values = {"OPENAI_API_KEY": SINGLE}
                if base_key:
                    values[base_key] = REMOTE
                checks = self._probe(values)["checks"]
                self.assertEqual(checks["llm_primary"]["status"], "configured" if base_key else "needs_action")
                self.assertEqual(checks["llm_agent"]["status"], "inherited" if base_key else "needs_action")

    def test_setup_yaml_inference_matches_runtime(self) -> None:
        result = self._probe({"LITELLM_CONFIG": self._write_yaml([GOOD]), "FIXTURE_YAML_KEY": SINGLE})
        self.assertEqual(result["primary"], GOOD)
        self.assertEqual(result["checks"]["llm_primary"]["status"], "configured")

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

    def test_qualified_channel_is_preserved_but_requires_transport_migration(self) -> None:
        result = self._probe(self._qualified_channel({"LLM_CUSTOM_API_KEY": SINGLE}))
        self.assertEqual(
            (result["checks"]["llm_primary"]["status"], result["checks"]["llm_agent"]["status"]),
            ("needs_action", "needs_action"),
        )
        self.assertIn("groq/direct-fixture", result["checks"]["llm_primary"]["message"])
        self.assertEqual(result["issues"], [])
        self.assertTrue(result["valid"])
        self.assertEqual(result["runtime"], {"custom": [SINGLE]})
        self.assertEqual(result["primary"], "groq/direct-fixture")

    def test_qualified_channel_cannot_run_unsupported_primary_and_agent(self) -> None:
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
            ("needs_action", "needs_action"),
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

    def _write_yaml(self, models: list[str]) -> str:
        yaml_path = self.scratch / "api.yaml"
        yaml_path.write_text(
            json.dumps(
                {
                    "model_list": [
                        {
                            "model_name": model,
                            "litellm_params": {
                                "model": model,
                                "api_base": REMOTE,
                                "api_key": "os.environ/FIXTURE_YAML_KEY",
                            },
                        }
                        for model in models
                    ]
                }
            ),
            encoding="utf-8",
        )
        return str(yaml_path)

    def test_yaml_priority_skips_broken_env_channel_without_crashing(self) -> None:
        yaml_path = self._write_yaml(["openai/api-fixture"])
        result = self._probe(
            {
                "LITELLM_CONFIG": yaml_path,
                "FIXTURE_YAML_KEY": SHARED,
                "LLM_CHANNELS": "bad",
                "LLM_BAD_PROTOCOL": "openai",
                "LLM_BAD_BASE_URL": MALFORMED_URL,
            }
        )
        self.assertEqual(
            result["checks"]["llm_primary"]["status"],
            "configured",
        )
        self.assertIn("openai/api-fixture", result["checks"]["llm_primary"]["message"])
        self.assertEqual(result["issues"], [])
        self.assertEqual(result["runtime"], {})
        self.assertEqual(result["config"].llm_models_source, "litellm_config")

    def test_yaml_priority_skips_eager_legacy_check_on_invalid_openai_base_url(
        self,
    ) -> None:
        yaml_path = self._write_yaml(["openai/api-fixture"])
        result = self._probe(
            {
                "LITELLM_CONFIG": yaml_path,
                "FIXTURE_YAML_KEY": SHARED,
                "LITELLM_MODEL": "openai/api-fixture",
                "OPENAI_BASE_URL": MALFORMED_URL,
            }
        )
        self.assertEqual(
            (result["checks"]["llm_primary"]["status"], result["checks"]["llm_agent"]["status"]),
            ("configured", "inherited"),
        )
        self.assertEqual(result["issues"], [])
        self.assertEqual(result["config"].llm_models_source, "litellm_config")

    def test_malformed_channel_without_models_is_discarded_without_crashing(
        self,
    ) -> None:
        # Without YAML the runtime still trips over the malformed URL (an
        # existing behavior on both sides of this change); the wizard must
        # discard the empty model list before any URL/keyless check, as it
        # did before the channel-credential unification.
        values = {
            "STOCK_LIST": "600519",
            "LLM_CHANNELS": "bad",
            "LLM_BAD_PROTOCOL": "openai",
            "LLM_BAD_BASE_URL": MALFORMED_URL,
        }
        self.env_path.write_text(
            "".join(f"{key}={json.dumps(value)}\n" for key, value in values.items()),
            encoding="utf-8",
        )
        captured = io.StringIO()
        with patch.dict(
            os.environ,
            {
                "ENV_FILE": str(self.env_path),
                "LITELLM_MODE": "PRODUCTION",
                "LITELLM_LOCAL_MODEL_COST_MAP": "true",
                "DATABASE_PATH": str(self.scratch / "fixture.sqlite"),
            },
            clear=True,
        ), redirect_stdout(captured), redirect_stderr(captured):
            Config.reset_instance()
            try:
                app = FastAPI()
                app.include_router(system_config.router, prefix="/api/v1/system")
                with TestClient(app) as client:
                    status = client.get(f"{PREFIX}/setup/status")
                    self.assertEqual(
                        status.status_code, 200, redact(captured.getvalue())
                    )
                    checks = {
                        item["key"]: item for item in status.json()["checks"]
                    }
            finally:
                Config.reset_instance()
        self.assertEqual(
            (checks["llm_primary"]["status"], checks["llm_agent"]["status"]),
            ("needs_action", "needs_action"),
        )

    def _mixed_uncredentialed(self, extra: dict[str, str] | None = None) -> dict[str, str]:
        values = {
            "LLM_CHANNELS": "good,ugly",
            **channel_env("good", API_KEY=SINGLE),
            "LLM_UGLY_MODELS": "minimax/ugly-fixture",
            "LLM_UGLY_API_KEYS": BLANK,
        }
        values.update(extra or {})
        return values

    def test_uncredentialed_direct_prefix_channel_model_reports_role_diagnostics(
        self,
    ) -> None:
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
                result = self._probe(self._mixed_uncredentialed({role: UGLY}))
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
                            ("LLM_UGLY_API_KEY", "missing_api_key", "error"),
                            (role, "unknown_model", severities[role]),
                        ]
                    ),
                )
                # Runtime routing is unchanged: the channel stays skipped.
                self.assertEqual(result["runtime"], {"good": [SINGLE]})

    def test_restoring_uncredentialed_channel_key_clears_direct_prefix_diagnostics(self) -> None:
        result = self._probe(
            self._mixed_uncredentialed(
                {"LITELLM_MODEL": UGLY, "LLM_UGLY_API_KEY": SECOND}
            )
        )
        self.assertEqual(
            (result["checks"]["llm_primary"]["status"], result["checks"]["llm_agent"]["status"]),
            ("needs_action", "needs_action"),
        )
        self.assertEqual(result["issues"], [])
        self.assertEqual(result["runtime"], {"good": [SINGLE], "ugly": [SECOND]})

    def test_process_provider_key_backs_declared_direct_prefix_model(self) -> None:
        result = self._probe(
            self._mixed_uncredentialed({"LITELLM_MODEL": UGLY}),
            process={"MINIMAX_API_KEY": FIRST},
        )
        self.assertEqual(
            (result["checks"]["llm_primary"]["status"], result["checks"]["llm_agent"]["status"]),
            ("needs_action", "needs_action"),
        )
        self.assertEqual(
            result["issues"],
            [("LLM_UGLY_API_KEY", "missing_api_key", "error")],
        )
        # The provider key backs the selection; the channel itself stays skipped.
        self.assertEqual(result["runtime"], {"good": [SINGLE]})

    def test_search_only_plural_key_does_not_back_minimax_model(self) -> None:
        result = self._probe(
            self._mixed_uncredentialed({"LITELLM_MODEL": UGLY}),
            process={"MINIMAX_API_KEYS": f"{FIRST},{SECOND}"},
        )
        self.assertEqual(
            result["checks"]["llm_primary"]["status"],
            "needs_action",
        )
        self.assertEqual(
            result["issues"],
            sorted(
                [
                    ("LLM_UGLY_API_KEY", "missing_api_key", "error"),
                    ("LITELLM_MODEL", "unknown_model", "error"),
                ]
            ),
        )

    def test_standalone_direct_model_requires_transport_migration(self) -> None:
        result = self._probe(
            {
                "LLM_CHANNELS": "good",
                **channel_env("good", API_KEY=SINGLE),
                "LITELLM_MODEL": "minimax/standalone-fixture",
            }
        )
        self.assertEqual(
            (result["checks"]["llm_primary"]["status"], result["checks"]["llm_agent"]["status"]),
            ("needs_action", "needs_action"),
        )
        self.assertEqual(result["issues"], [])
        self.assertEqual(result["primary"], "minimax/standalone-fixture")

    def test_disabled_channel_declaration_keeps_direct_model_standalone(self) -> None:
        result = self._probe(
            self._mixed_uncredentialed(
                {"LITELLM_MODEL": UGLY, "LLM_UGLY_ENABLED": "false"}
            )
        )
        self.assertEqual(
            (result["checks"]["llm_primary"]["status"], result["checks"]["llm_agent"]["status"]),
            ("needs_action", "needs_action"),
        )
        self.assertEqual(result["issues"], [])
        self.assertEqual(result["runtime"], {"good": [SINGLE]})

    def test_process_env_overrides_file_value_for_runtime_and_wizard(self) -> None:
        result = self._probe(
            {"LLM_CHANNELS": "good", **channel_env("good", API_KEY=SINGLE)},
            process={"LLM_GOOD_API_KEY": ENV_OVERRIDE},
        )
        self.assertEqual(result["runtime"], {"good": [ENV_OVERRIDE]})
        self.assertEqual(result["issues"], [])
        self.assertEqual(result["primary"], GOOD)

    def test_validation_request_overlay_applies_only_to_validation(self) -> None:
        result = self._probe(
            self._mixed(),
            validate_items=[{"key": "LITELLM_MODEL", "value": BAD}],
        )
        self.assertEqual(
            result["issues"],
            sorted(
                [
                    ("LLM_BAD_API_KEY", "missing_api_key", "error"),
                    ("LITELLM_MODEL", "unknown_model", "error"),
                ]
            ),
        )
        # The overlay lives at the request boundary: runtime keeps the
        # file-only selection (channel inference, no explicit primary).
        self.assertEqual(result["primary"], GOOD)

    def test_comma_only_provider_key_does_not_back_declared_direct_model(self) -> None:
        result = self._probe(
            self._mixed_uncredentialed(
                {"LITELLM_MODEL": UGLY, "MINIMAX_API_KEY": ", ,"}
            )
        )
        self.assertEqual(
            result["checks"]["llm_primary"]["status"],
            "needs_action",
        )
        self.assertEqual(
            result["issues"],
            sorted(
                [
                    ("LLM_UGLY_API_KEY", "missing_api_key", "error"),
                    ("LITELLM_MODEL", "unknown_model", "error"),
                ]
            ),
        )

    def test_cleared_provider_key_proposal_takes_precedence_over_process(
        self,
    ) -> None:
        result = self._probe(
            self._mixed_uncredentialed({"LITELLM_MODEL": UGLY, "MINIMAX_API_KEY": ""}),
            process={"MINIMAX_API_KEY": SECOND},
            validate_items=[
                {"key": "STOCK_LIST", "value": "600519"},
                {"key": "MINIMAX_API_KEY", "value": ""},
            ],
        )
        # The wizard re-derives from file+process, where the process key wins.
        self.assertEqual(
            (result["checks"]["llm_primary"]["status"], result["checks"]["llm_agent"]["status"]),
            ("needs_action", "needs_action"),
        )
        # The explicitly cleared proposal stays authoritative for validation.
        self.assertEqual(
            result["issues"],
            sorted(
                [
                    ("LLM_UGLY_API_KEY", "missing_api_key", "error"),
                    ("LITELLM_MODEL", "unknown_model", "error"),
                ]
            ),
        )

    def test_blank_anspire_shared_keys_do_not_back_legacy_inference(self) -> None:
        anspire_blank = {
            "LLM_CHANNELS": "anspire",
            "ANSPIRE_LLM_MODEL": "anspire-fixture",
            "ANSPIRE_LLM_BASE_URL": REMOTE,
            "ANSPIRE_API_KEYS": BLANK,
            "LLM_ANSPIRE_API_KEYS": BLANK,
            "LLM_ANSPIRE_API_KEY": BLANK,
        }
        model = "openai/anspire-fixture"
        for explicit in (False, True):
            with self.subTest(explicit=explicit):
                values = dict(anspire_blank)
                diagnostics = [("LLM_ANSPIRE_API_KEY", "missing_api_key", "error")]
                if explicit:
                    for role in ("LITELLM_MODEL", "AGENT_LITELLM_MODEL"):
                        values[role] = model
                        diagnostics.append((role, "missing_runtime_source", "error"))
                result = self._probe(values)
                self.assertEqual(result["checks"]["llm_primary"]["status"], "needs_action")
                self.assertEqual(result["checks"]["llm_agent"]["status"], "needs_action")
                self.assertEqual(result["issues"], sorted(diagnostics))
                self.assertEqual(result["runtime"], {})
                self.assertEqual(result["config"].llm_model_list, [])

    def test_litellm_verified_provider_alias_keys_back_declared_direct_model(
        self,
    ) -> None:
        aliases = (
            ("together_ai/alias-fixture", "TOGETHERAI_API_KEY"),
            ("together_ai/alias-fixture", "TOGETHER_API_KEY"),
            ("together_ai/alias-fixture", "TOGETHER_AI_TOKEN"),
            ("fireworks_ai/alias-fixture", "FIREWORKS_API_KEY"),
            ("fireworks_ai/alias-fixture", "FIREWORKSAI_API_KEY"),
            ("fireworks_ai/alias-fixture", "FIREWORKS_AI_TOKEN"),
            ("friendliai/alias-fixture", "FRIENDLI_TOKEN"),
            ("azure/alias-fixture", "AZURE_OPENAI_API_KEY"),
            ("azure/alias-fixture", "AZURE_AD_TOKEN"),
            ("azure_ai/alias-fixture", "AZURE_AD_TOKEN"),
            ("replicate/alias-fixture", "REPLICATE_API_TOKEN"),
            ("huggingface/alias-fixture", "HF_TOKEN"),
            ("text-completion-openai/alias-fixture", "OPENAI_API_KEY"),
            ("bedrock/alias-fixture", "AWS_BEARER_TOKEN_BEDROCK"),
            ("cohere/alias-fixture", "CO_API_KEY"),
        )
        for model, alias in aliases:
            with self.subTest(alias=alias):
                result = self._probe(
                    self._mixed_uncredentialed(
                        {"LLM_UGLY_MODELS": model, "LITELLM_MODEL": model}
                    ),
                    process={alias: SECOND},
                )
                self.assertEqual(
                    (
                        result["checks"]["llm_primary"]["status"],
                        result["checks"]["llm_agent"]["status"],
                    ),
                    ("needs_action", "needs_action"),
                )
                self.assertEqual(
                    result["issues"],
                    [("LLM_UGLY_API_KEY", "missing_api_key", "error")],
                )
                self.assertEqual(result["runtime"], {"good": [SINGLE]})

    def test_aws_direct_static_credentials_require_both_keys(self) -> None:
        for provider in ("bedrock", "sagemaker"):
            for secret in ("", SECOND):
                with self.subTest(provider=provider, has_secret=bool(secret)):
                    model = f"{provider}/static-aws-fixture"
                    result = self._probe(
                        self._mixed_uncredentialed(
                            {"LLM_UGLY_MODELS": model, "LITELLM_MODEL": model}
                        ),
                        process={"AWS_ACCESS_KEY_ID": FIRST, "AWS_SECRET_ACCESS_KEY": secret},
                    )
                    diagnostics = [("LLM_UGLY_API_KEY", "missing_api_key", "error")]
                    if not secret:
                        diagnostics.append(("LITELLM_MODEL", "unknown_model", "error"))
                    self.assertEqual(result["issues"], sorted(diagnostics))
                    self.assertEqual(
                        result["checks"]["llm_primary"]["status"],
                        "needs_action",
                    )
                    self.assertEqual(result["primary"], model)

    def test_invented_conventional_keys_do_not_back_renamed_providers(self) -> None:
        for model, invented in (
            ("bedrock/alias-fixture", "BEDROCK_API_KEY"),
            ("sagemaker/alias-fixture", "SAGEMAKER_API_KEY"),
            ("text-completion-openai/alias-fixture", "TEXT_COMPLETION_OPENAI_API_KEY"),
        ):
            with self.subTest(invented=invented):
                result = self._probe(
                    self._mixed_uncredentialed(
                        {"LLM_UGLY_MODELS": model, "LITELLM_MODEL": model}
                    ),
                    process={invented: SECOND},
                )
                self.assertEqual(
                    result["checks"]["llm_primary"]["status"],
                    "needs_action",
                )
                self.assertEqual(
                    result["issues"],
                    sorted(
                        [
                            ("LLM_UGLY_API_KEY", "missing_api_key", "error"),
                            ("LITELLM_MODEL", "unknown_model", "error"),
                        ]
                    ),
                )

    def test_process_token_alias_overrides_saved_empty_and_blank_wins_in_validation(
        self,
    ) -> None:
        model = "together_ai/alias-fixture"
        alias = "TOGETHER_AI_TOKEN"
        values = self._mixed_uncredentialed(
            {"LLM_UGLY_MODELS": model, "LITELLM_MODEL": model, alias: ""}
        )
        for proposal in (None, [{"key": alias, "value": ""}]):
            with self.subTest(proposed=proposal is not None):
                result = self._probe(values, process={alias: SECOND}, validate_items=proposal)
                self.assertEqual(result["checks"]["llm_primary"]["status"], "needs_action")
                self.assertEqual(
                    result["issues"],
                    sorted(
                        [
                            ("LLM_UGLY_API_KEY", "missing_api_key", "error"),
                            ("LITELLM_MODEL", "unknown_model", "error"),
                        ]
                    ),
                )


if __name__ == "__main__":
    unittest.main()
