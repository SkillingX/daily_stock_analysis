#!/usr/bin/env python3
"""Verify the native model, screening and iFinD MCP imports before switching releases."""
from __future__ import annotations

import argparse
import json
from importlib import import_module, metadata
import sys

from pathlib import Path
from importlib.util import find_spec

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

CHECKS: tuple[tuple[str, str, str], ...] = (
    ("native_tools", "src.agent.llm_adapter", "LLMToolAdapter"),
    ("builtin_screening", "src.services.screening.service", "BuiltinScreeningService"),
    ("mcp_client_session", "mcp", "ClientSession"),
    ("mcp_streamable_http_transport", "mcp.client.streamable_http", "streamable_http_client"),
    ("mcp_http_client_factory", "mcp.shared._httpx_utils", "create_mcp_http_client"),
)

_VERSION_DISTS: tuple[str, ...] = ("httpx", "mcp", "openai")


def preflight() -> dict[str, object]:
    """Run every import check; return a JSON-serialisable report."""
    checks: list[dict[str, object]] = []
    ok = True
    for retired in ("litellm", "alphasift"):
        if find_spec(retired) is not None:
            ok = False
            checks.append({"check": retired, "status": "failed", "error": "use a clean environment"})
    for name, module, attribute in CHECKS:
        try:
            imported = import_module(module)
            getattr(imported, attribute)
        except (Exception, BaseExceptionGroup) as exc:
            # A failed import is the finding itself — but a group carrying a
            # system-exit member is never an ordinary incompatibility: keep
            # the same fatal-signal contract as the runtime cancellation
            # handling (issue #58) and let it propagate. (Standalone script:
            # the fatal-member check is inlined, not imported from src/.)
            if isinstance(exc, BaseExceptionGroup) and exc.subgroup((KeyboardInterrupt, SystemExit)) is not None:
                raise
            ok = False
            checks.append({"check": name, "status": "failed", "error": f"{type(exc).__name__}: {exc}"})
        else:
            checks.append({"check": name, "status": "ok"})
    versions: dict[str, str | None] = {}
    for dist in _VERSION_DISTS:
        try:
            versions[dist] = metadata.version(dist)
        except Exception:  # noqa: BLE001 - reporting only, never a gate
            versions[dist] = None
    return {"status": "ok" if ok else "failed", "checks": checks, "versions": versions}


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--json", action="store_true", help="print one JSON report line")
    parser.add_argument("--routes", action="store_true", help="check configured API and scheduler routes")
    args = parser.parse_args()
    report = preflight()
    if args.routes:
        from src.config import Config, model_attempt_config
        from src.llm.analysis_transport import resolve_analysis_deployments
        from src.llm.native_transport import NativeTransportError, resolve_opted_in_native_plan

        for role, load in (("API", Config.get_instance), ("Scheduler", Config.reload_for_scheduler)):
            config = load()
            if config.litellm_config_path and config.llm_models_source != "litellm_config":
                print(f"{role}: configured model YAML did not load", file=sys.stderr)
                return 1
            models = [config.litellm_model, *config.litellm_fallback_models]
            if config.quota_fallback_deployment:
                models.append(config.quota_fallback_deployment["model_name"])
            extra = [config.agent_litellm_model, config.vision_model or config.openai_vision_model] if role == "API" else []
            for model in models + extra:
                if not model:
                    continue
                plan = resolve_opted_in_native_plan(model, model_attempt_config(config, model))
                if plan is not None and model in models:
                    try:
                        resolve_analysis_deployments(plan)
                    except (NativeTransportError, ValueError):
                        plan = None
                if plan is None:
                    print(f"{role}: unsupported deployment for {model}. Configure openai/<model> with api_base.", file=sys.stderr)
                    return 1
    if args.json:
        print(json.dumps(report, ensure_ascii=False))
    else:
        for check in report["checks"]:  # type: ignore[union-attr]
            status = check["status"]
            suffix = "" if status == "ok" else f" — {check['error']}"
            print(f"  [{status}] {check['check']}{suffix}")
        print(f"  versions: {report['versions']}")
        print(f"  preflight: {report['status']}")
    return 0 if report["status"] == "ok" else 1


if __name__ == "__main__":
    sys.exit(main())
