# LLM Configuration Guide

> Model calls now use the built-in OpenAI-compatible transport. Use an explicit API base. Legacy SDK and provider notes below apply to older releases. See [upgrade checks and rollback](DEPLOY_EN.md#model-engine-upgrades-and-rollback).

For separate API and Scheduler processes, `SCHEDULER_LITELLM_CONFIG` selects a dedicated single-deployment YAML for scheduled model calls, while the API retains its regular model configuration. The Scheduler ignores the regular API fallback list and rejects invalid dedicated configuration. Set `LLM_QUOTA_FALLBACK_CONFIG` for API/CLI or `SCHEDULER_LLM_QUOTA_FALLBACK_CONFIG` for scheduled reports to opt in to a separate single-deployment YAML with a distinct alias. HTTP 429 or explicit quota errors before content or tool delivery allow one switch within the original time budget. Both options default to off. See [process model routing](./scheduler-model-routing.md) (Chinese) for configuration, restart, manual-trigger behavior, verification, and rollback.

The [shared Luna example](examples/litellm_luna.example.yaml) uses `LLM_GPT_BASE_URL` and `LLM_GPT_API_KEY`. Point `LITELLM_CONFIG` at this file, set `LITELLM_MODEL=openai/gpt-6-luna` and `AGENT_LITELLM_MODEL=luna-agent`, and leave `SCHEDULER_LITELLM_CONFIG` unset. The scheduler inherits Chat medium for ordinary requests and Chat none for tools. These efforts are example settings. Only the `luna-agent` example sets a default per-request output limit of `max_completion_tokens: 8192`. Smaller explicit limits on text tools still apply. Update existing deployments separately and check whether the provider honors the limit.

Optional `DEEP_RESEARCH_LITELLM_CONFIG` enables one [Responses deployment](examples/litellm_deep_research.example.yaml) for newly accepted dual-track reports. Set the referenced base URL and key and run `python scripts/check_tool_deps.py --routes --json` offline before reloading. The default effort is `medium`. Each exploration has private tool history. Narrative, supplemental scoring and final writing share the deployment when enabled by their evidence requirements. Generated caches are isolated from the previous route. Invalid configurations fail before cache reads. An explicit `AGENT_MODE=false` still disables generation. Ordinary analysis, standalone specialties, legacy reports and scheduled accounts keep their own routes. Unset the path and reload to return to the original configuration. Saved reports retain their original usage.

To switch, set `reasoning_effort: high` in the same YAML, run the offline check again and reload the API configuration. Set `medium` or omit the field to roll back. Accepted reports keep their original deployment. Check `model_usage.attempt_records[].effort_echo` for `matched`, `missing` or `mismatch`. A missing echo leaves the requested effort unconfirmed. Conflicting echoes invalidate the turn, including its tool calls. Reading a saved report by ID requires no model request.

The dedicated deployment alias `error` is reserved. After rollback to Chat, accepted reports keep their original account and deployment. New reports cannot reuse generated caches without a deployment identity. Saved reports remain readable by ID.

## Quick start

Set the gateway URL, key and model from the same OpenAI-compatible service. Replace the example URL and model below. The server appends /chat/completions. A key alone does not select a public endpoint.

```dotenv
OPENAI_BASE_URL=https://gateway.example.com/v1
OPENAI_API_KEY=
LITELLM_MODEL=openai/your-model
```

The native client reads legacy configuration names. A valid YAML model list takes precedence over channels. If no primary alias is set, the first deployment supplies it. Run `python scripts/check_tool_deps.py --routes` before upgrading. Only openai/ deployments with explicit compatible URLs are supported. Other provider-specific examples below describe older versions.

## Method 2: Channels Mode Config (Advanced/Multi-model)

**Goal:** I have Keys from multiple different platforms and want to use them together. If my primary model fails or the network drops, I want it to automatically switch to fallback models.

**Configure via Web UI directly:** After starting the application, you can do this visually under **System Settings -> AI Model -> AI Model Access** in the Web UI.

> **New editor behavior**: For DeepSeek, DashScope, and other OpenAI-compatible providers that expose `/v1/models`, the settings page can now fetch models directly from `{base_url}/models` and let you select multiple entries visually. The underlying storage format is still the existing comma-separated `LLM_{CHANNEL}_MODELS=model1,model2` value. If a provider does not support `/models`, authentication fails, or the endpoint is temporarily unavailable, you can still type the model list manually and save normally.

### First-run Setup Status

The backend exposes a read-only status endpoint at `GET /api/v1/system/config/setup/status`. It reports whether the minimum first-run pieces are present: primary LLM, Agent model inheritance/configuration, stock list, optional notification channel, and local storage. The endpoint only reads the saved `.env` plus the current process environment; it does not reload runtime config, write `.env`, test a real model, or create a database file. Frontend onboarding and later smoke-run flows can build on this endpoint incrementally.

### Web channel editor: compatibility, migration, and rollback rules

- The preset provider / Base URL / sample models are **form defaults only**. What gets persisted is still exactly what you submit in `LLM_{CHANNEL}_PROTOCOL`, `LLM_{CHANNEL}_BASE_URL`, `LLM_{CHANNEL}_MODELS`, and `LLM_{CHANNEL}_API_KEY(S)`; the editor does not silently rewrite them to a different provider name or URL.
- "Discover models" only calls `{base_url}/models` for `OpenAI Compatible` / `DeepSeek` channels, and the default "Test connection" action sends one minimal chat completion request against the first model in the list and shows the backend-normalized `resolved_model` in the result. If the response includes `details.reason=model_access_denied` (for example, the observed Issue #1208 SiliconFlow / OpenAI Compatible sample returned `Model disabled` through LiteLLM), treat it as a best-effort model availability diagnostic based on provider wording: first confirm that the tested model is enabled for the current account/key, then adjust the model order or remove unavailable models before retrying. Provider messages not covered by this conservative rule, or provider messages with different semantics, continue to use the fallback diagnostic path. Optional runtime capability checks must be explicitly selected by the user and send additional JSON / tools / stream / vision smoke requests; the result only represents a best-effort check for the current account, model, and endpoint at that moment. The returned `stage / error_code / details / latency_ms / capability_results` fields are for structured diagnostics only, are **never persisted** back into `.env`, and do not block saving.
- If the response includes `details.reason=provider_blocked`, the provider or relay gateway explicitly blocked this request. This is distinct from local network / TLS failures and `model_access_denied`; first check account risk controls, region or request-source restrictions, model entitlement, relay gateway policy, and content-safety policy.
- Runtime capability checks send real LLM requests and may incur token / image-input cost, RPM/TPM rate limiting, insufficient balance errors, or timeouts. A failed check may come from account permissions, model entitlement, endpoint region, balance, provider compatibility layers, or request parameter handling; it does not prove that the provider globally lacks that capability.
- External references: LiteLLM Python SDK / OpenAI I/O format / streaming / exception mapping: <https://docs.litellm.ai/>; LiteLLM OpenAI-compatible routing: <https://docs.litellm.ai/docs/providers/openai_compatible>; OpenAI Chat Completions: <https://platform.openai.com/docs/api-reference/chat/create>; JSON mode: <https://platform.openai.com/docs/guides/structured-outputs?api-mode=chat>; tool calling: <https://platform.openai.com/docs/guides/function-calling?api-mode=chat>; streaming: <https://platform.openai.com/docs/guides/streaming-responses?api-mode=chat>; vision input: <https://platform.openai.com/docs/guides/images-vision?api-mode=chat>.
- Saving channels only updates the keys submitted in that save operation; there is no whole-config silent migration when you switch channel settings. The one deliberate cleanup is runtime model references: if `LITELLM_MODEL`, `AGENT_LITELLM_MODEL`, `VISION_MODEL`, or `LITELLM_FALLBACK_MODELS` point to models that no longer exist in the currently enabled channels, the editor clears/removes those stale references before saving so runtime calls do not keep targeting invalid models. Even when enabled channels expose no selectable models, stale managed-provider values without a matching legacy key are cleaned. `cohere/*`, `google/*`, and `xai/*` are kept as explicit direct-env compatibility examples for legacy retention behavior only, and are not a runtime availability guarantee.
- Backend consistency basis: runtime validation in `SystemConfigService._validate_llm_runtime_selection` (`src/services/system_config_service.py`) relies on `_uses_direct_env_provider` (`src/config.py`). Only `gemini`, `vertex_ai`, `anthropic`, `openai`, and `deepseek` are treated as managed key-backed providers; `cohere`, `google`, and `xai` are not in that allowlist, so they remain valid direct provider runtime entries.
- Rollback stays minimal: restore the previous channel model list and re-select the runtime models, or restore the previous `LLM_*`, `LITELLM_MODEL`, `AGENT_LITELLM_MODEL`, `VISION_MODEL`, `LLM_TEMPERATURE`, and `LLM_USAGE_HMAC_*` values from your desktop export / manual `.env` backup. No extra migration script is required.


### Rollback & compatibility evidence

- Scope and cleanup behavior for saved configuration: only runtime references (`LITELLM_MODEL`, `AGENT_LITELLM_MODEL`, `VISION_MODEL`, `LITELLM_FALLBACK_MODELS`) are sanitized during save; non-channel direct providers such as `cohere/*`, `google/*`, and `xai/*` are preserved.
- Rollback path: export desktop config, then restore the backup through `POST /api/v1/system/config/import`; or manually restore historical `.env` entries (`LITELLM_*`, `AGENT_LITELLM_MODEL`, `VISION_MODEL`, `LLM_TEMPERATURE`, `LLM_USAGE_HMAC_*`) and restart.
- Rollback evidence: `tests/test_system_config_service.py::test_import_desktop_env_restores_runtime_models_after_cleanup` covers restore from exported desktop backup after runtime cleanup.
- Direct-provider evidence: `tests/test_system_config_service.py::SystemConfigServiceTestCase::test_validate_accepts_minimax_model_as_direct_env_provider`, `test_validate_accepts_cohere_model_as_direct_env_provider`, `test_validate_accepts_google_model_as_direct_env_provider`, and `test_validate_accepts_xai_model_as_direct_env_provider` cover the preserved direct-provider behavior.
- Frontend regression commands: `cd apps/dsa-web && npm run lint && npm run build && npm run test -- src/components/settings/__tests__/LLMChannelEditor.test.tsx`.
- Recommended rollback sequence (including UI reload): export desktop backup, restore via `POST /api/v1/system/config/import`, then call `GET /api/v1/system/config` to refresh the settings page and verify `LITELLM_MODEL` / `AGENT_LITELLM_MODEL` / `VISION_MODEL` / `LLM_TEMPERATURE` before continuing.

### Official references for provider presets / Base URLs / model naming

- OpenAI-compatible routing in LiteLLM: <https://docs.litellm.ai/docs/providers/openai_compatible>
- OpenAI official API docs: <https://platform.openai.com/docs/api-reference/chat>
- DeepSeek official API docs: <https://api-docs.deepseek.com/>
- Anspire Open: <https://open.anspire.cn/?share_code=QFBC0FYC>
- DashScope OpenAI-compatible mode: <https://help.aliyun.com/zh/model-studio/compatibility-of-openai-with-dashscope>
- Moonshot / Kimi official compatibility docs: <https://platform.moonshot.ai/docs/guide/compatibility>
- Anthropic official Messages API: <https://docs.anthropic.com/en/api/messages>
- Gemini official OpenAI compatibility docs: <https://ai.google.dev/gemini-api/docs/openai>
- Cohere official: <https://docs.cohere.com/>
- Cohere API reference: <https://docs.cohere.com/reference/>
- Cohere LiteLLM provider page: <https://docs.litellm.ai/docs/providers/cohere>
- Google Gemini API and model list: <https://ai.google.dev/gemini-api/docs/openai>, <https://ai.google.dev/gemini-api/docs/models>
- Google LiteLLM provider page: <https://docs.litellm.ai/docs/providers/gemini>
- xAI official: <https://docs.x.ai/docs>
- xAI LiteLLM provider page: <https://docs.litellm.ai/docs/providers/xai>
- Ollama API docs: <https://github.com/ollama/ollama/blob/main/docs/api.md>

If you prefer modifying files, configuring this in the `.env` file is also very smooth. It allows you to manage multiple platforms simultaneously. The rules are:

1. **Declare your channels first**: `LLM_CHANNELS=channel_name_1,channel_name_2`
2. **Provide configurations for each channel** (Note the uppercase): `LLM_{CHANNEL_NAME}_XXX`

Channel credentials are interpreted identically by runtime loading, the setup wizard, and settings validation: `LLM_{CHANNEL_NAME}_API_KEYS` holds a comma-separated key list (blank entries are ignored); `LLM_{CHANNEL_NAME}_API_KEY` is a single key that counts as one credential whenever it contains real characters (commas inside the value are never split); values consisting only of commas and whitespace are treated as unconfigured. A valid key list takes precedence over the single key, and channels without usable credentials never enter the selectable model list — except keyless local endpoints (such as Ollama, or OpenAI-compatible services on localhost), which count as available without any key. Selecting a `provider/model` direct-prefixed model that an enabled channel declares while missing its credentials still produces the role-level diagnostics; they only clear once the channel key is restored or a LiteLLM-supported credential is configured for the direct provider. Coding-plan search key lists do not count as direct credentials. Anspire channels can inherit usable shared keys, and a shared value containing only separators and whitespace is treated as unconfigured. When a usable LiteLLM YAML is present, the wizard and validation derive available models from the YAML alone and env channels take no part.

### MiniMax Model Naming in Channel Mode

- Select the `openai` protocol and enter the compatible base URL for the account. For example, enter `MiniMax-M3.1-Flash` as the channel model ID and select `openai/MiniMax-M3.1-Flash` as the primary model.
- `MINIMAX_REASONING_EFFORT` defaults to `low` and accepts `low`, `medium`, `high`, `xhigh` or `max`. The client adds this setting and `thinking: {type: adaptive}` only when every deployment for the alias is MiniMax M3.1-Flash. This setting has no effect on MiniMax M4.

### Ask-Stock Agent / LiteLLM compatibility notes

- The default deployment list comes from a nonempty parsed YAML list, then channels, then legacy credentials. Dedicated Agent and vision aliases may use separately configured compatible endpoints.
- In YAML mode, the Agent selects deployments in `model_list` by `model_name`. In channel mode, it first reads `AGENT_LITELLM_MODEL`; when that is empty it inherits `LITELLM_MODEL`, then continues through `LITELLM_FALLBACK_MODELS`.
- Legacy Gemini and Anthropic settings remain readable. Only OpenAI-compatible deployments with explicit endpoints can send requests.
- This fix only improves two things: preserving the backend's real failure reason and returning a more specific diagnostic when no usable Agent LLM is configured. It does **not** silently delete, clear, migrate, or rewrite your existing `GEMINI_*`, `OPENAI_*`, `ANTHROPIC_*`, or `LITELLM_*` settings.
- If the current environment has no valid Agent model path at all, the ask-stock page still returns a failure and now surfaces the backend's real configuration diagnosis. As soon as you restore any valid model source, the flow recovers without running any migration step.
- The recommended forward path is still to configure `LITELLM_MODEL` / `AGENT_LITELLM_MODEL` explicitly or move to `LLM_CHANNELS`; legacy provider keys remain a compatibility fallback for older `.env` files, local macOS development, and existing deployments.

For the single-agent ask-stock path, the backend also keeps a provider-aware trace track for DeepSeek V4 thinking + tool-call roundtrip. A trace is persisted only when the same run has both `tool_calls` and `reasoning_content`; the last 3 minimal protocol slices per `session_id + provider + model` are spliced back into the next request before the anchored visible assistant reply. Provider trace is either preserved exactly or dropped as a whole; it is never summarized, never returned by Web session-history APIs, and adds no `.env` setting. Model/provider mismatch, summarized anchors, or insufficient budget drop the whole trace. Claude extended thinking is limited in this PR to adapter/storage-level opaque `thinking` / `redacted_thinking` / `signature` block plumbing with offline fixtures; production end-to-end Claude and multi-agent trace injection remain follow-ups. Protocol references: DeepSeek thinking mode (<https://api-docs.deepseek.com/guides/thinking_mode>) and Anthropic Claude extended thinking (<https://platform.claude.com/docs/en/docs/build-with-claude/extended-thinking>).

### Strict Temperature Model Compatibility Notes

- Moonshot officially documents Kimi as an OpenAI-compatible API, with `https://api.moonshot.ai/v1` as the base URL: for the current public API model, see <https://platform.kimi.ai/docs/guide/kimi-k3-1-pro-quickstart>
- LiteLLM officially requires the `openai/` prefix for OpenAI-compatible model routing: <https://docs.litellm.ai/docs/providers/openai_compatible>
- The current model `kimi-k3.1-pro` (including the `kimi-k3.1-pro-highspeed` variant) always runs with thinking enabled; the official docs fix `temperature=1.0`, `top_p=0.95`, `n=1`, and zero penalties, and ask callers to **omit these fixed sampling params**. This project therefore omits `temperature` at request time for the `kimi-k3.1-pro` family — even a non-default configured `LLM_TEMPERATURE` such as 0.3 or 1.0 is not sent — while your saved value in `.env` or the Web settings is never rewritten: <https://platform.kimi.ai/docs/guide/kimi-k3-1-pro-quickstart>
- The legacy-model `kimi-k2.6` fixed-temperature compatibility stays unchanged. Moonshot's compatibility docs distinguish two fixed values: **thinking mode must use `1.0`, while non-thinking mode must use `0.6`**; other values are rejected by the API: <https://platform.moonshot.ai/docs/guide/compatibility#parameters-differences-in-request-body>
- MiniMax M3.1-Flash / M3 currently fix `temperature` at 1 on the provider side; other values have no effect: <https://platform.minimax.io/docs/api-reference/text-openai-api>. The repository does not rewrite your saved `LLM_TEMPERATURE`. Valid ranges and sampling constraints differ per provider and model — consult each official doc; `LLM_TEMPERATURE` is only a unified preference and does not imply that all models share the same sampling constraints or output quality. Models with fixed or omitted sampling parameters are always called according to their own interface constraints.
- The OpenAI Chat Completions API treats `temperature` as optional. For GPT-5 / o-series style models that only accept the provider default temperature, this project omits `temperature` at request time instead of rewriting your saved `LLM_TEMPERATURE`: <https://platform.openai.com/docs/api-reference/chat/create>
- The legacy model `kimi-k2.6` is therefore still normalized right before dispatch based on the **actual request mode** (including `kimi-k2.6-*` variants): default / thinking requests use `temperature=1.0`; if your LiteLLM YAML route alias explicitly sets `litellm_params.extra_body.thinking.type: disabled` (or an equivalent non-thinking override), it automatically switches to `temperature=0.6`. Your saved `LLM_TEMPERATURE` value in `.env` or the Web settings is not rewritten.
- If a compatible platform returns an explicit parameter error for a not-yet-profiled model, such as unsupported `temperature`, default-only `1.0`, or unsupported `top_p`, the runtime repairs the **current request** and retries once. The strategy is cached only in the current process after the retry succeeds; it is never written back to `.env`, and a service restart re-evaluates the configured rules normally.
- Once text or tool fragments have been delivered, the same request cannot be replayed with corrected parameters, a non-streaming call or another deployment. Before delivery, recovery depends on the error and remaining budget.
- `SystemConfigService` only updates keys that you actually submit when saving from the Web settings page or importing a desktop `.env`; switching to a strict-temperature model does not silently clear, migrate, or rewrite an existing `LLM_TEMPERATURE`. Temporary request-time parameter strategies are not persisted back into the config file.
- Non-strict primary models, non-strict fallbacks, and any request after switching back to a regular model still use your configured temperature. Existing configs do not need migration; changing the model restores the original behavior automatically.
- Repository-side compatibility coverage lives in `tests/test_llm_channel_config.py`, `tests/test_market_analyzer_generate_text.py`, `tests/test_agent_pipeline.py`, and `tests/test_system_config_service.py`.
- Minimal rollback: revert only the LLM generation-parameter adaptation change set; no separate `LLM_TEMPERATURE` migration is required.

> Active channels do not automatically inherit legacy keys. Check dedicated Agent and vision settings separately.
> **Docker note**: If `LITELLM_MODEL`, `LLM_CHANNELS`, `LLM_DEEPSEEK_MODELS`, or related variables are explicitly passed through `docker compose environment:` or `docker run -e`, they will override the `.env` written by the Web settings page after a container restart. Update the deployment environment at the same time.

**Config reload boundary**: process environment variables take precedence over the `.env` file contents. A running API / Scheduler process caches configuration, model adapters, and the native client; restart the corresponding process after changing configuration for it to take effect. In-process scheduled tasks reload configuration before each execution, but long-lived clients and SDK sessions are not rebuilt with it. Docker deployments bake code into the image: updating code requires building or pulling a new image and recreating the container — merely restarting the old image ships neither the new code nor reloaded compose environment variables.

### Compatibility evidence and rollback audit notes (for this recovery change)

- This recovery path is runtime-only and intentionally local: exception classification + one in-request repair retry + in-process cache. It does not rewrite `.env`, migrate saved config keys, or alter legacy values; it only omits/adjusts request parameters (`temperature`, `top_p`, `presence_penalty`, `frequency_penalty`, `seed`) for the current call. Rolling back requires no migration; restore previous settings and model/provider selection.
- Regression evidence for this path is in `tests/test_llm_param_recovery.py`, `tests/test_system_config_service.py`, `tests/test_llm_channel_config.py`, `tests/test_system_config_api.py`, `tests/test_market_analyzer_generate_text.py`, `tests/test_agent_pipeline.py`; desktop backup import restore is directly covered by `test_import_desktop_env_restores_runtime_models_after_cleanup`.

---

## Method 3: Advanced YAML Config (Expert Setup)

Set `LITELLM_CONFIG=./litellm_config.yaml` and provide `LITELLM_API_KEY` in the environment. Copy the [template](examples/litellm_config.example.yaml) and replace the placeholder URL and model. Use an explicit Chat Completions base URL without the final `/chat/completions` path. Keep the `openai/` prefix on the wire model.

Set `LITELLM_MODEL=primary` or omit it to select the first alias. Every deployment under an alias must be supported. Authorize ordinary fallback aliases in `LITELLM_FALLBACK_MODELS`. The client ignores `router_settings`, including pool retries and load balancing. If ordinary YAML yields no entries, the loader tries channels and then legacy settings. An invalid dedicated Scheduler file fails explicitly. Run `python scripts/check_tool_deps.py --routes` offline and verify provider access separately.

```yaml
model_list:
  - model_name: primary
    litellm_params:
      model: openai/your-model
      api_base: https://gateway.example.com/v1
      api_key: os.environ/LITELLM_API_KEY
```

### LLM usage HMAC telemetry

P0a usage telemetry creates HMAC-SHA256 fingerprints for the actual messages sent to the model. This only writes local `llm_usage` telemetry. It does not change prompts, provider parameters, cache hints, model output, or fallback order.

Native Chat responses use top-level `usage` first and check choice usage if absent. Streams preserve observed usage and distinguish missing counts from explicit zero. Legacy response objects may also expose `usage_metadata` or `_hidden_params["usage"]`.

Cache accounting uses allowlisted fields from compatible responses. Unit tests cover normalization. Field support does not imply support for a provider’s native protocol.

| Provider / source | Fields read | Evidence and boundary |
| --- | --- | --- |
| OpenAI | `usage.prompt_tokens_details.cached_tokens` | The official Prompt Caching docs state that requests below 1024 tokens still expose `cached_tokens=0`: <https://developers.openai.com/api/docs/guides/prompt-caching> |
| Anthropic | `cache_creation_input_tokens` / `cache_read_input_tokens` / `input_tokens` | The official Prompt Caching docs define `total_input_tokens = cache_read_input_tokens + cache_creation_input_tokens + input_tokens`: <https://platform.claude.com/docs/en/build-with-claude/prompt-caching> |
| DeepSeek | `prompt_cache_hit_tokens` / `prompt_cache_miss_tokens` | DeepSeek Chat Completion docs state that `prompt_tokens = prompt_cache_hit_tokens + prompt_cache_miss_tokens`: <https://api-docs.deepseek.com/api/create-chat-completion> |
| GLM / OpenAI-compatible | Recognized token and cache counts | Only modeled fields are persisted. |
| Legacy objects | `_hidden_params["usage"]` | Optional telemetry, independent of request success. |

```env
LLM_USAGE_HMAC_SECRET=
LLM_USAGE_HMAC_KEY_VERSION=local-v1
```

- When `LLM_USAGE_HMAC_SECRET` is empty, the backend creates `.llm_usage_hmac_secret` in the data directory for local deployment-scoped comparisons.
- Set the same high-entropy random secret only when multiple deployments intentionally need comparable HMACs; generate one with `openssl rand -hex 32`.
- `.llm_usage_hmac_secret` is a local secret artifact and is ignored by filename in `.gitignore`.
- When rotating the secret, update `LLM_USAGE_HMAC_KEY_VERSION` so old and new fingerprints are not compared as if they used the same key.
- Do not reuse the login session secret and do not commit or expose the real secret in version control, issues, logs, or screenshots.

### GitHub Actions Notes

The bundled `00-daily-analysis.yml` explicitly passes the common LLM runtime fields to the job environment:

- Runtime selection: `LLM_CHANNELS`, `LITELLM_MODEL`, `LITELLM_FALLBACK_MODELS`, `AGENT_LITELLM_MODEL`, `VISION_MODEL`, `VISION_PROVIDER_PRIORITY`, `LLM_TEMPERATURE`, `LLM_USAGE_HMAC_SECRET`, `LLM_USAGE_HMAC_KEY_VERSION`
- Multiple keys: `GEMINI_API_KEYS`, `ANTHROPIC_API_KEYS`, `OPENAI_API_KEYS`, `DEEPSEEK_API_KEYS` (the current workflow imports these from repository Secrets only, not from same-named Variables)
- Common channel names: `primary`, `secondary`, `aihubmix`, `deepseek`, `dashscope`, `zhipu`, `moonshot`, `minimax`, `volcengine`, `siliconflow`, `openrouter`, `gemini`, `anthropic`, `openai`, `ollama`

For example, if you set `LLM_CHANNELS=primary,deepseek` in GitHub Actions, also configure the corresponding `LLM_PRIMARY_*` and `LLM_DEEPSEEK_*` entries. The `LLM_<NAME>_API_KEY` / `LLM_<NAME>_API_KEYS` fields are also imported from repository Secrets only right now, so storing them in Variables will not work at runtime. If you use a custom channel name such as `my_proxy`, GitHub Actions must explicitly add matching `LLM_MY_PROXY_*` mappings in the workflow `env:` block. Local `.env` and Docker runs do not have this limitation.

---

## Advanced Feature: Vision Model Config

Standalone image extraction appears under `vision` in usage reports. Each outbound attempt, including retries, has its own record. Missing usage leaves normalized counts unset. Local validation failures do not create a row.

Image extraction uses `VISION_MODEL`, then `OPENAI_VISION_MODEL`, then the primary model. A dedicated override is optional when the primary model supports image input.

```env
# Specify your dedicated vision model name
VISION_MODEL=openai/gpt-5.5
# Make sure to provide its corresponding provider API KEY (e.g., OPENAI_API_KEY):
# OPENAI_API_KEY=xxx
```

Use an authorized vision alias with an explicit compatible endpoint. The legacy provider priority list does not enable additional protocols.

---

## Troubleshooting

Run `python scripts/check_tool_deps.py --routes` in the project environment to check dependencies and configured API and Scheduler routes offline. Then test the target channel in Settings. This may incur charges. Verify balance and entitlement with the provider.

### Common Pitfalls

| Weird Error You Got? | Likely Culprit | How to Fix It? |
|----------------------|----------------|----------------|
| Missing primary model | Missing alias or unsupported deployment | Check the active source, alias, endpoint and key reference. |
| Only one key is used | Primary deployment succeeds or no fallback is authorized | Check the deployment group and explicit fallback aliases. Keep existing credentials intact. |
| HTTP 400 or 401 | Invalid parameters, endpoint or credentials | Check model access, protocol and the key reference. |
| **Kimi K2.6 returns `invalid temperature` (it may say only `1.0` or `0.6` is allowed)** | The model requires different fixed temperatures for thinking vs non-thinking mode, while older config or call paths may still pass `0.7`. | After this fix, default / thinking `kimi-k2.6` requests automatically use `temperature=1.0`; if you explicitly disable thinking in a LiteLLM YAML route, the request automatically uses `0.6` instead. Prefer `openai/kimi-k2.6` with your Moonshot or relay OpenAI-compatible Base URL and API key. Non-Kimi fallbacks still keep your configured `LLM_TEMPERATURE`. |
| **GPT-5 / o-series returns that `temperature` is unsupported or only the default is allowed** | These models only accept the provider default sampling parameters, while older call paths may still send `0.7`. | The request layer now omits `temperature` so the provider default is used. Your `.env` / Web `LLM_TEMPERATURE` is not rewritten, and regular models keep using it after you switch back. |
| Connection or timeout error | Endpoint or network problem | Check the base URL, proxy and first-chunk timeout. Verify whether delivery began. |

### GLM-5.3 reasoning and tool-history replay

GLM-5.3 has native 1M context; use `glm-5.3` without a `[1m]` suffix. Its standard API accepts `low/high/max`: the middle setting is `high`, not `medium`; thinking cannot be disabled. See the [official model guide](https://docs.bigmodel.cn/cn/guide/models/text/glm-5.3). Maximum effort is not inherently broken: the report must also budget search and final generation time.

Use the [GLM YAML example](examples/litellm_glm.example.yaml). Set `LITELLM_CONFIG=docs/examples/litellm_glm.example.yaml` and `LITELLM_MODEL=openai/glm-5.3` in the root `.env`; leave `AGENT_LITELLM_MODEL` empty to inherit. Keep `LLM_ZHIPU_API_KEY` in the ignored local `.env` or process environment, never in YAML. Process environment wins; YAML model routing takes precedence over channels. Restart the backend to clear its cached Agent adapter. Editing Web channels does not override YAML model parameters.

Run `python scripts/probe_agent_model.py <request.json> --timeout 120` to replay private OpenAI-format messages/tools through the configured adapter. The probe preserves paired tool calls and results by ID. It omits historical `reasoning_content` because standard imported messages lack verified account provenance. Configured `reasoning_effort` still follows the target deployment. The probe executes no tools, writes no business database, and prints only timing, finish reason, lengths and JSON-object status. This consumes provider quota. Top-level model parameters in the input do not override runtime configuration. Keep raw requests private. Exit 0 requires a stop response containing a JSON object; this does not validate factual accuracy or a complete report. Timeout, truncation, tool-only responses and invalid JSON exit nonzero.

### LLM streaming guardrails and deep-research model response lifecycle

- `LLM_STREAM_FIRST_CHUNK_TIMEOUT` (default 10s), `LLM_STREAM_IDLE_CHUNK_TIMEOUT` (default 30s), and `LLM_STREAM_RESPONSE_TIMEOUT` (default 90s, minimum 10s) are shared between deep research and the Analyzer; authoritative ranges and validation live in `src/config.py`.
- The Analyzer checks the trimmed streamed text against `LLM_STREAM_MIN_RESPONSE_CHARS` (default 200, range 10–20000). Exactly the minimum passes the length check. After text or tool delivery, a short response or interruption fails without replay. Before delivery, recovery depends on the error and remaining budget.
- The deep-research common Agent path now receives provider responses as a stream: requests are still sent as ordinary JSON while the upstream response is read incrementally, and only the fully aggregated result enters the existing parsing, rules, saving, and page rendering. The API/SSE and report payload contracts are unchanged, and per-token display in the page is not required. On the deep-research side `LLM_STREAM_RESPONSE_TIMEOUT` is a whole-response wall clock (first chunk, reasoning, body, and finish) that starts only once truly outbound; new chunks never reset it. Queue waiting consumes the report's remaining budget and does not count against this cap. That path has no minimum-response-length filter and no silent non-stream retry on streaming failure; the provider usage tail chunk is consumed with the stream, and usage stays unknown when the provider does not return it. See the [deep research document](./deep-research.md).
