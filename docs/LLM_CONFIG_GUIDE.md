# LLM (大模型) 配置指南

> 模型调用已切换为内置 OpenAI 兼容传输，需显式指定地址。下文涉及旧 SDK 及其专属协议的说明仅供旧版本参考。见 [迁移说明](llm-native-transport.md)。

独立部署的 API 与 Scheduler 需要分别使用模型时，见 [按进程配置模型](./scheduler-model-routing.md)。Scheduler 可使用 `SCHEDULER_LITELLM_CONFIG` 指定单模型 YAML，API 保留普通配置。

[Luna 共用账号示例](examples/litellm_luna.example.yaml)使用 `LLM_GPT_BASE_URL` 和 `LLM_GPT_API_KEY`。将 `LITELLM_CONFIG` 指向该文件，设置 `LITELLM_MODEL=openai/gpt-6-luna`、`AGENT_LITELLM_MODEL=luna-agent`，不设 `SCHEDULER_LITELLM_CONFIG`，调度继承普通 Chat medium 和工具 Chat none。工具档位为示例选择。示例中仅 `luna-agent` 使用 `max_completion_tokens: 8192` 作为默认单次输出上限。文本工具显式指定的较小上限仍然有效。旧配置需要手动同步这一项，渠道是否执行需对照出站请求和实报用量。

Web 与定时报告可分别通过 `LLM_QUOTA_FALLBACK_CONFIG` 和 `SCHEDULER_LLM_QUOTA_FALLBACK_CONFIG` 指定独立的[限额备用模型](llm-native-transport.md#限额备用模型)，默认关闭。

可选的 `DEEP_RESEARCH_LITELLM_CONFIG` 为[双轨深研](llm-native-transport.md#双轨深研-responses)指定独立的 Responses 部署。未配置时保持原路由，配置后默认使用 `medium`，不改变问股、独立专项或调度账号。

在同一份 YAML 中设置 `reasoning_effort: high` 并预检、重载即可切档。切回 `medium` 或删除档位字段可恢复默认。已受理任务保持原档位。核验渠道回显和缓存归属见[生成、回读与升级](llm-native-transport.md#生成回读与升级)。

专用部署的 `model_name` 请避开内部保留名 `error`。移除专用配置后，普通 Chat 也会按受理时的部署和账号生成报告。旧的无部署标识缓存需要重新生成，按 ID 查看已保存报告不受影响。

## 快速配置

使用同一 OpenAI 兼容服务提供的地址、密钥和模型。将下例中的地址和模型替换为实际值。系统会拼接 /chat/completions，仅填写密钥不会自动选择官方端点。

```dotenv
OPENAI_BASE_URL=https://gateway.example.com/v1
OPENAI_API_KEY=
LITELLM_MODEL=openai/your-model
```

内置客户端保留旧配置名称。YAML 优先于渠道，未指定主模型时选择列表首个别名。升级前运行 `python scripts/check_tool_deps.py --routes`。仅使用有明确地址的 openai/ 兼容部署。下方其他协议专属示例仅供旧版迁移参考。

## 方式二：渠道(Channels)模式配置（适合进阶/多模型）

**目标：** 我有多个不同平台的 Key 想要混着用，如果主模型卡了/网络挂了，我希望它能自动切换到备用模型。

**网页端可以直接配：** 你可以启动程序后，在 **Web UI 的“系统设置 -> AI 模型 -> AI 模型接入”** 中非常直观地进行可视化配置！

> **新版编辑体验补充**：对于 DeepSeek、阿里百炼（DashScope）以及其他兼容 OpenAI `/v1/models` 的渠道，设置页现在支持直接点击“获取模型”，从 `{base_url}/models` 拉取可用模型并多选；底层仍会保存为原来的 `LLM_{CHANNEL}_MODELS=model1,model2` 逗号格式。若渠道不支持该接口、鉴权失败或暂时不可达，仍可继续手动填写模型列表，不影响保存。

### 首次启动配置状态

后端提供只读状态接口 `GET /api/v1/system/config/setup/status`，用于判断首次启动闭环中最基础的几类配置是否已经就绪：LLM 主渠道、Agent 渠道、自选股、通知渠道和本地存储。这个接口只读取已保存的 `.env` 与当前进程环境变量，不会重载运行时配置、写入 `.env`、测试真实模型或创建数据库文件；前端向导和后续 smoke run 可以基于该接口逐步接入。

### Web 渠道编辑器的兼容性 / 迁移 / 回退规则

- 预设里的 provider / Base URL / 示例模型只用于**初始化表单**；真正落盘时仍是你当前输入的 `LLM_{CHANNEL}_PROTOCOL`、`LLM_{CHANNEL}_BASE_URL`、`LLM_{CHANNEL}_MODELS`、`LLM_{CHANNEL}_API_KEY(S)`，不会在后台偷偷改成别的 provider 名或 URL。
- 设置页的“获取模型”只对 `OpenAI Compatible` / `DeepSeek` 渠道调用 `{base_url}/models`；“测试连接”默认只对模型列表首项发起一次最小聊天请求，并在结果中展示后端规范化后的 `resolved_model`。若返回 `details.reason=model_access_denied`（例如 Issue #1208 中已观测到的 SiliconFlow / OpenAI Compatible 经 LiteLLM 返回 `Model disabled`），请把它视为基于 provider 文案的 best-effort 模型可用性诊断，优先确认该模型是否已在当前账号/key 下开通，必要时调整模型顺序或移除不可用模型后重试；未覆盖或语义不同的 provider 文案会继续走兜底诊断。可选的“运行时能力检测”必须由用户显式选择后触发，会额外发起 JSON / tools / stream / vision smoke 请求，结果仅代表当前账号、模型和 endpoint 的一次 best-effort 检测。上述检测返回的 `stage / error_code / details / latency_ms / capability_results` 仅用于结构化诊断提示，**不会写回** `.env`，也不会阻止保存。
- 若返回 `details.reason=provider_blocked`，表示服务商或中转网关明确拦截了本次请求；它区别于本地网络 / TLS 异常和 `model_access_denied`，应优先检查账号风控、地域或请求来源限制、模型权限、代理商网关策略和内容安全策略。
- 运行时能力检测会产生真实 LLM 请求，可能带来 token / 图像输入费用、RPM/TPM 限流、余额不足或超时。检测失败可能来自账号权限、模型未开通、endpoint 区域、余额、服务商兼容层或请求参数适配，不等于该 provider 全局不支持对应能力。
- 相关外部来源：LiteLLM Python SDK / OpenAI I/O format / streaming / exception mapping：<https://docs.litellm.ai/>；LiteLLM OpenAI-compatible 路由：<https://docs.litellm.ai/docs/providers/openai_compatible>；OpenAI Chat Completions：<https://platform.openai.com/docs/api-reference/chat/create>；JSON mode：<https://platform.openai.com/docs/guides/structured-outputs?api-mode=chat>；tool calling：<https://platform.openai.com/docs/guides/function-calling?api-mode=chat>；streaming：<https://platform.openai.com/docs/guides/streaming-responses?api-mode=chat>；vision input：<https://platform.openai.com/docs/guides/images-vision?api-mode=chat>。
- 保存渠道时，只会更新这次提交的 key；不会因为切换渠道模式而静默迁移整个旧配置。唯一会被**同步清理**的是运行时模型引用：如果 `LITELLM_MODEL`、`AGENT_LITELLM_MODEL`、`VISION_MODEL` 或 `LITELLM_FALLBACK_MODELS` 指向了当前已启用渠道里已经不存在的模型，设置页会在保存前把这些失效引用清空/移除，避免运行时继续指向无效模型；即使当前启用渠道没有任何可选模型，也会清理缺少 legacy Key 支撑的托管 provider 旧值。`cohere/*`、`google/*`、`xai/*` 这类直连模型仅用于说明历史 `direct-env` 兼容保留语义，不等于可用性承诺，是否可用请按各厂商官方模型/API 文档再做实际验证。
- 后端一致性依据：配置校验链路在 `SystemConfigService._validate_llm_runtime_selection`（`src/services/system_config_service.py`）中通过 `_uses_direct_env_provider`（`src/config.py`）判断运行时来源；当前仅 `gemini`、`vertex_ai`、`anthropic`、`openai`、`deepseek` 属于托管 key provider，`cohere`、`google`、`xai` 不在该白名单中，因此会保留为直连模型。
- 回退方式也保持最小：把对应渠道模型列表改回去后重新选择主模型 / fallback，或直接用桌面端导出备份 / 手动 `.env` 还原之前的 `LLM_*`、`LITELLM_MODEL`、`AGENT_LITELLM_MODEL`、`VISION_MODEL`、`LLM_TEMPERATURE`、`LLM_USAGE_HMAC_*` 即可，不需要额外跑迁移脚本。Web 端如需恢复配置，也可在启用管理员鉴权（`ADMIN_AUTH_ENABLED=true`）后通过 `POST /api/v1/system/config/import` 回滚。


### 回退与兼容性证据

- 依赖约束与静默清理范围：保存仅清理失效的 runtime 模型引用（`LITELLM_MODEL`、`AGENT_LITELLM_MODEL`、`VISION_MODEL`、`LITELLM_FALLBACK_MODELS`），`cohere/*`、`google/*`、`xai/*` 等非渠道直连模型会被保留。
- 回退方式：可直接用桌面端导出备份后通过 `POST /api/v1/system/config/import` 恢复；也可手动把 `.env` 中历史 `LITELLM_* / AGENT_LITELLM_MODEL / VISION_MODEL / LLM_TEMPERATURE / LLM_USAGE_HMAC_*` 回填后重启生效。Web 端执行导入前请先开启管理员鉴权（`ADMIN_AUTH_ENABLED=true`）。
- 回退回归证据：`tests/test_system_config_service.py::test_import_desktop_env_restores_runtime_models_after_cleanup` 覆盖“清理后用桌面导出备份恢复 runtime 引用”。
- 直连 provider 回归证据：`tests/test_system_config_service.py::SystemConfigServiceTestCase::test_validate_accepts_minimax_model_as_direct_env_provider`、`test_validate_accepts_cohere_model_as_direct_env_provider`、`test_validate_accepts_google_model_as_direct_env_provider`、`test_validate_accepts_xai_model_as_direct_env_provider` 覆盖直连 provider 保留语义。
- 前端回归命令：`cd apps/dsa-web && npm run lint && npm run build && npm run test -- src/components/settings/__tests__/LLMChannelEditor.test.tsx`。
- 建议回退操作链路（含设置页刷新）：先导出桌面备份，`POST /api/v1/system/config/import` 导入后，再通过 `GET /api/v1/system/config` 刷新页面配置，再确认 `LITELLM_MODEL / AGENT_LITELLM_MODEL / VISION_MODEL / LLM_TEMPERATURE / LLM_USAGE_HMAC_*` 与模型列表一致后再继续使用。

### 常用官方文档来源（用于核对预设 provider / Base URL / 模型命名）

- OpenAI Compatible 规范（LiteLLM）：<https://docs.litellm.ai/docs/providers/openai_compatible>
- OpenAI 官方：<https://platform.openai.com/docs/api-reference/chat>
- DeepSeek 官方：<https://api-docs.deepseek.com/>
- Anspire Open：<https://open.anspire.cn/?share_code=QFBC0FYC>
- 阿里百炼 DashScope 兼容模式：<https://help.aliyun.com/zh/model-studio/compatibility-of-openai-with-dashscope>
- Moonshot / Kimi 官方：<https://platform.moonshot.ai/docs/guide/compatibility>
- Anthropic 官方：<https://docs.anthropic.com/en/api/messages>
- Gemini 官方：<https://ai.google.dev/gemini-api/docs/openai>
- Cohere 官方：<https://docs.cohere.com/>
- Cohere API 参考：<https://docs.cohere.com/reference/>
- Cohere LiteLLM Provider：<https://docs.litellm.ai/docs/providers/cohere>
- Google Gemini API 与模型：<https://ai.google.dev/gemini-api/docs/openai>、<https://ai.google.dev/gemini-api/docs/models>
- Google LiteLLM Provider：<https://docs.litellm.ai/docs/providers/gemini>
- xAI 官方：<https://docs.x.ai/docs>
- xAI LiteLLM Provider：<https://docs.litellm.ai/docs/providers/xai>
- Ollama 官方：<https://github.com/ollama/ollama/blob/main/docs/api.md>

如果不方便用网页版，在 `.env` 文件中配置也非常丝滑，它能让你同时管理多个第三方平台。规则如下：

1. **先声明你有几个渠道**：`LLM_CHANNELS=渠道名称1,渠道名称2`
2. **给每个渠道分别填写配置**（注意全大写）：`LLM_{渠道名}_XXX`

渠道密钥的判定规则在运行时加载、设置向导和设置校验中完全一致：`LLM_{渠道名}_API_KEYS` 按逗号分隔多个 Key（空项自动忽略）；`LLM_{渠道名}_API_KEY` 是单 Key，只要含有实际字符就整体视为一个凭据（值里带逗号也不会拆分）；只含逗号或空白的值一律视为未配置。有效的多 Key 列表优先于单 Key，没有可用密钥的渠道不会进入可选模型列表；本地免密端点（如 Ollama，或指向 localhost 等本地地址的 OpenAI 兼容服务）例外，无需密钥也视为可用。选中某启用渠道声明但缺密钥渠道的 `provider/model` 直连前缀模型时，向导与校验仍会给出对应级别诊断；只有补齐渠道密钥，或已配置供应商在 LiteLLM 中支持的直连凭据才解除。套餐搜索的密钥列表不计作直连凭据。Anspire 渠道可继承有效的共享密钥，只有分隔符和空白的共享值视为未配置。存在可用 LiteLLM YAML 时，向导与校验的可用模型完全以 YAML 为准，环境渠道不再参与判定。

### MiniMax 渠道模型填写说明

- 选择 `openai` 协议，填写对应账户的兼容基础地址和模型 ID，例如 `MiniMax-M3.1-Flash`。使用 `openai/MiniMax-M3.1-Flash` 作为主模型。
- `MINIMAX_REASONING_EFFORT` 默认 `low`，可选 `low`、`medium`、`high`、`xhigh`、`max`。仅当该别名的部署全部为 MiniMax M3.1-Flash 时，系统才附加 `thinking: {type: adaptive}` 和对应档位。该设置对 MiniMax M4 不生效。

### 问股 Agent / LiteLLM 配置兼容说明

- 普通模型列表依次使用有效非空的 YAML、渠道或旧凭据生成的部署。专用 Agent 和视觉别名可使用单独的兼容地址及密钥。
- YAML 模式下，Agent 直接从 `model_list` 按 `model_name` 解析部署；渠道模式下，优先读取 `AGENT_LITELLM_MODEL`，留空时继承 `LITELLM_MODEL`，再按 `LITELLM_FALLBACK_MODELS` 继续 fallback。
- 旧 Gemini、Anthropic 配置字段仍可读取。当前只发送到有明确地址的 OpenAI 兼容部署，旧密钥本身不能启用其他协议。
- 该兼容逻辑只增强“失败时保留后端真实错误原因”和“未配置 LLM 时给出更具体诊断”，**不会**静默删除、清空、迁移或改写你现有的 `GEMINI_*` / `OPENAI_*` / `ANTHROPIC_*` / `LITELLM_*` 配置。
- 如果当前环境没有任何有效 Agent 模型链路，问股页面会继续按失败语义返回，并直接展示后端真实配置诊断；补齐任一有效模型来源后即可恢复，无需额外执行配置迁移脚本。
- 推荐的新配置方式仍然是显式设置 `LITELLM_MODEL` / `AGENT_LITELLM_MODEL` 或使用 `LLM_CHANNELS`；legacy provider keys 目前保留为兼容回退路径，方便旧 `.env`、本地 macOS 开发环境和历史部署平滑继续运行。

### 问股可见对话上下文压缩

默认情况下，问股仍按历史行为只注入最近 20 条可见对话。需要长会话省 token 时，可开启：

```env
AGENT_CONTEXT_COMPRESSION_ENABLED=true
AGENT_CONTEXT_COMPRESSION_PROFILE=balanced
# 留空则跟随 profile preset
AGENT_CONTEXT_COMPRESSION_TRIGGER_TOKENS=
AGENT_CONTEXT_PROTECTED_TURNS=
```

压缩只处理 `session_id` 下用户可见的 `user` / `assistant` 文本历史，不处理 provider trace、thinking blocks、tool calls 或 tool results，也不会改变同轮工具调用透传。三档 preset 分别是 `cost`（6000 tokens / 保护 2 轮）、`balanced`（12000 / 4）和 `long_context_raw_first`（24000 / 6）；trigger / protected 留空时跟随当前 profile，显式填写时覆盖 profile。

问股 single-agent 路径会额外维护一条 provider-aware trace 分轨，用于 DeepSeek V4 thinking + tool-call 的跨轮协议回放：只有同一轮同时出现 `tool_calls` 与 `reasoning_content` 时才会按当前 `session_id + provider + model` 保存最近 3 条最小协议材料，并在下一轮按原始时序插回对应可见 assistant 回复之前。该 trace 只能原样保留或整段丢弃，不参与摘要、不写入 Web 会话消息、不新增 `.env` 配置；model/provider 不匹配、锚点已被 summary 覆盖或预算不足时会整段跳过。Claude extended thinking 本轮只覆盖 adapter/storage 级 opaque `thinking` / `redacted_thinking` / `signature` blocks plumbing 与离线 fixture，不声明生产端到端支持；multi-agent trace 注入仍是 follow-up。外部协议依据包括 DeepSeek thinking mode 文档（<https://api-docs.deepseek.com/guides/thinking_mode>）和 Anthropic Claude extended thinking 文档（<https://platform.claude.com/docs/en/docs/build-with-claude/extended-thinking>）。

### 严格 temperature 模型兼容说明

- Moonshot 官方说明 Kimi API 兼容 OpenAI 接口，Base URL 使用 `https://api.moonshot.ai/v1`：当前公开 API 模型见 <https://platform.kimi.ai/docs/guide/kimi-k3-1-pro-quickstart>
- LiteLLM 官方要求 OpenAI Compatible 渠道模型名使用 `openai/` 前缀：<https://docs.litellm.ai/docs/providers/openai_compatible>
- 当前模型 `kimi-k3.1-pro`（含 `kimi-k3.1-pro-highspeed` 高速变体）始终开启 thinking，官方固定 `temperature=1.0`、`top_p=0.95`、`n=1`、惩罚参数为 0，并要求请求中**省略这些固定采样参数**；因此本项目对 `kimi-k3.1-pro` 家族在请求层省略 `temperature`（即使你配置了非默认的 `LLM_TEMPERATURE`，如 0.3 或 1.0，也不会被发送），你在 `.env` 或 Web 设置里保存的值不会被改写：<https://platform.kimi.ai/docs/guide/kimi-k3-1-pro-quickstart>
- 旧模型 `kimi-k2.6` 的固定温度兼容保持不变。Moonshot 官方兼容性文档区分两种固定值：**thinking 模式固定 `1.0`，non-thinking 模式固定 `0.6`**；传其它值会被接口拒绝：<https://platform.moonshot.ai/docs/guide/compatibility#parameters-differences-in-request-body>
- MiniMax M3.1-Flash / M3 官方当前把 `temperature` 固定为 1，传入其他值不会生效：<https://platform.minimax.io/docs/api-reference/text-openai-api>；仓库不改写你保存的 `LLM_TEMPERATURE`。各模型的有效取值范围与采样约束以各自官方文档为准，`LLM_TEMPERATURE` 只是统一偏好，不代表所有模型使用相同采样约束或输出质量；固定/省略采样参数的模型始终按各自接口约束调用。
- OpenAI Chat Completions 规范中 `temperature` 是可选参数；对 GPT-5 / o 系列等只接受默认温度的模型，本项目会在请求层省略 `temperature`，让服务端使用默认值，而不是改写你的 `LLM_TEMPERATURE`：<https://platform.openai.com/docs/api-reference/chat/create>
- 因此旧模型 `kimi-k2.6` 会在请求发出前按**实际请求模式**归一化（含 `kimi-k2.6-*` 变体）：默认 / thinking 路径使用 `temperature=1.0`；如果你的 LiteLLM YAML 路由别名里显式写了 `litellm_params.extra_body.thinking.type: disabled`（或等价 non-thinking 配置），则自动切到 `temperature=0.6`。你在 `.env` 或 Web 设置里保存的 `LLM_TEMPERATURE` 不会被改写。
- 如果兼容平台对未收录的新模型返回明确的参数错误（例如 `temperature` 不支持、只能使用默认 `1.0`、`top_p` 不支持），运行时会对**当前请求**做一次参数修正并重试；只有重试成功后才把该策略缓存在当前进程内。该缓存不会写回 `.env`，服务重启后会重新按配置与适配规则判断。
- 流式响应一旦交付正文或工具片段，同一请求不会通过调整参数、改用非流式或切换部署再次发送。只有尚未交付时才按错误类型和剩余预算决定是否恢复。
- `SystemConfigService` 在 Web 设置保存 / 桌面端 `.env` 导入时只更新你提交的 key，不会因为切到严格 temperature 模型静默清空、迁移或重写已有 `LLM_TEMPERATURE`；渠道测试请求里的临时参数策略也不会回写到配置文件。
- 非严格主模型、非严格 fallback 以及切回普通模型后的请求，仍继续使用你配置的温度；也就是说旧配置无需迁移，切换模型即可自动恢复原行为。
- 本仓库兼容性回归覆盖见：`tests/test_llm_channel_config.py`、`tests/test_market_analyzer_generate_text.py`、`tests/test_agent_pipeline.py`、`tests/test_system_config_service.py`。
- 最小回滚方式：直接回退本次 LLM 参数适配相关改动，无需单独迁移已有 `LLM_TEMPERATURE` 配置。

### 兼容性与回退复核清单（按 PR 审核口径）

- 回归验证入口：
  - 渠道模型发现与连接：`tests/test_llm_channel_config.py`
  - 运行时源清理与恢复（含桌面导出备份链路）：`tests/test_system_config_service.py`
  - 接口校验与问题面向字段：`tests/test_system_config_api.py`
  - 设置页交互与保存后提示：`apps/dsa-web/src/components/settings/__tests__/LLMChannelEditor.test.tsx`
- 旧配置回退路径：`桌面端导出备份 -> /api/v1/system/config/import`，或手动恢复 `LLM_* / LITELLM_* / AGENT_LITELLM_MODEL / VISION_MODEL / LLM_TEMPERATURE / LLM_USAGE_HMAC_*`；Web 导入备份前同样要求 `ADMIN_AUTH_ENABLED=true`，否则会返回 403。

> 渠道列表生效后，旧密钥不会自动补入渠道部署。注意检查独立配置的 Agent 和视觉入口。
> **Docker 注意**：如果你在 `docker compose environment:` 或 `docker run -e` 中显式传入 `LITELLM_MODEL`、`LLM_CHANNELS`、`LLM_DEEPSEEK_MODELS` 等变量，容器重启后这些环境变量会覆盖 Web 设置页写入的 `.env`，需要同步修改部署配置。

**配置生效边界**：进程环境变量优先于 `.env` 文件内容。运行中的 API / Scheduler 进程会缓存配置、模型适配器与原生客户端，修改配置后需要重启对应进程才能生效；进程内调度任务虽会在执行前重载配置，但常驻客户端与 SDK 会话不会随之重建。Docker 部署的代码烘焙在镜像里：更新代码需要构建或拉取新镜像并重建容器，仅重启旧镜像既不会发布新代码，也不会重新加载 compose 环境变量。

### 兼容依据与回退审计说明（本次 PR 适配说明）

- 本次兼容恢复只使用“本地运行时错误归类 + 单请求修正重试 + 进程内缓存”策略，不写入 `.env`、不做配置迁移，仅在执行路径上动态规避不支持参数（`temperature`、`top_p`、`presence_penalty`、`frequency_penalty`、`seed`）。若要回退，不需要额外迁移命令，恢复旧值即可。
- 回归与证据：`tests/test_llm_param_recovery.py`、`tests/test_system_config_service.py`、`tests/test_llm_channel_config.py`、`tests/test_system_config_api.py`、`tests/test_market_analyzer_generate_text.py`、`tests/test_agent_pipeline.py`；桌面导入与运行时清理回退另有 `test_import_desktop_env_restores_runtime_models_after_cleanup` 直接覆盖。

---

### LLM usage HMAC 遥测

P0a usage telemetry 会为实际发送的 message 生成 HMAC-SHA256 指纹，用于后续判断相同 prompt/message 前缀是否稳定。该能力只写入本地 `llm_usage` 记录，不改变 prompt、provider 参数、cache hint、模型输出或 fallback 顺序。

原生 Chat 响应优先采用顶层 `usage`，缺失时检查 choice。流式请求记录实际收到的用量，缺报与实报零分开处理。旧响应对象的 `usage_metadata` 和 `_hidden_params["usage"]` 只用于兼容读取。

缓存统计仅归一化白名单内的响应字段，字段映射由单元测试覆盖。兼容这些字段不代表支持对应供应商的原生协议。

| Provider / 来源 | 读取字段 | 依据与边界 |
| --- | --- | --- |
| OpenAI | `usage.prompt_tokens_details.cached_tokens` | 官方 Prompt Caching 文档说明 1024 tokens 以下也会返回 `cached_tokens=0`：<https://developers.openai.com/api/docs/guides/prompt-caching> |
| Anthropic | `cache_creation_input_tokens` / `cache_read_input_tokens` / `input_tokens` | 官方 Prompt Caching 文档定义 `total_input_tokens = cache_read_input_tokens + cache_creation_input_tokens + input_tokens`：<https://platform.claude.com/docs/en/build-with-claude/prompt-caching> |
| DeepSeek | `prompt_cache_hit_tokens` / `prompt_cache_miss_tokens` | DeepSeek Chat Completion 文档说明 `prompt_tokens = prompt_cache_hit_tokens + prompt_cache_miss_tokens`：<https://api-docs.deepseek.com/api/create-chat-completion> |
| GLM / OpenAI 兼容服务 | 可识别的 Token 及缓存计数 | 只保存已建模字段。 |
| 旧响应对象 | `_hidden_params["usage"]` | 补充计量信息，缺失不代表请求失败。 |

```env
LLM_USAGE_HMAC_SECRET=
LLM_USAGE_HMAC_KEY_VERSION=local-v1
```

- `LLM_USAGE_HMAC_SECRET` 留空时，系统会在数据目录生成 `.llm_usage_hmac_secret`，适合单部署本地比较。
- 只有需要跨部署比较 HMAC 时，才显式配置同一个高熵随机密钥；建议使用 `openssl rand -hex 32` 生成。
- `.llm_usage_hmac_secret` 是本地 secret artifact，已在 `.gitignore` 中按文件名忽略。
- 轮换密钥时同步更新 `LLM_USAGE_HMAC_KEY_VERSION`，避免不同密钥生成的 HMAC 被误比较。
- 不要复用登录 session secret，也不要把真实密钥提交到版本控制或暴露在 issue、日志、截图中。

---

## 方式三：YAML 高级配置（适合老手自定义）

在环境中设置 `LITELLM_CONFIG=./litellm_config.yaml` 和 `LITELLM_API_KEY`。复制[模板](examples/litellm_config.example.yaml)，替换地址和模型。填写 Chat Completions 兼容服务的基础地址，省略末尾的 `/chat/completions`。实际模型保留 `openai/` 前缀。

设置 `LITELLM_MODEL=primary` 或省略该项使用首个别名。同一别名下的部署必须全部兼容。用 `LITELLM_FALLBACK_MODELS` 明确授权普通备用别名。客户端忽略 `router_settings`，包括池内重试和负载均衡。运行 `python scripts/check_tool_deps.py --routes` 离线检查路由，供应商权限需另行验证。

```yaml
model_list:
  - model_name: primary
    litellm_params:
      model: openai/your-model
      api_base: https://gateway.example.com/v1
      api_key: os.environ/LITELLM_API_KEY
```

### GitHub Actions配置说明

1. `Settings` → `Secrets and variables` → `Actions`。非敏感配置（如模型名、开关、Base URL）可以放在 `Secret` 或 `Variables`；凡是 `*_API_KEY` / `*_API_KEYS` 以及 `LLM_<NAME>_API_KEY` / `LLM_<NAME>_API_KEYS` 这类密钥字段，请统一放在 `Secret` 标签页的 `New repository secret`

2. 按下表配置，只有全部必填配置正确配置，YAML 高级配置模式才可以生效，YAML配置文件的写法，可以参考自带的 `docs/examples/litellm_config.example.yaml`

| Secret 名称 | 说明 | 必填 |
|------------|------|:----:|
| `LITELLM_CONFIG` | YAML 文件路径，例如 `./litellm_config.yaml` | 必填 |
| `LITELLM_MODEL` | 主模型别名，默认选择首个别名 | 可选 |
| `LITELLM_CONFIG_YAML` | 工作流将内容写入指定路径，仓库已提供文件时可省略 | 可选 |
| `LITELLM_API_KEY` | 本页模板引用的密钥。替换引用时需确保工作流透传对应 Secret | 使用本页模板时必填 |

渠道模式无需上传 YAML 文件。仓库自带 `00-daily-analysis.yml` 已显式透传以下常用字段：

- 运行时选择：`LLM_CHANNELS`、`LITELLM_MODEL`、`LITELLM_FALLBACK_MODELS`、`AGENT_LITELLM_MODEL`、`VISION_MODEL`、`VISION_PROVIDER_PRIORITY`、`LLM_TEMPERATURE`、`LLM_USAGE_HMAC_SECRET`、`LLM_USAGE_HMAC_KEY_VERSION`
- 多 Key：`GEMINI_API_KEYS`、`ANTHROPIC_API_KEYS`、`OPENAI_API_KEYS`、`DEEPSEEK_API_KEYS`（当前 workflow 仅从 repository secrets 导入，不会读取同名 Variables）
- 常用渠道名：`primary`、`secondary`、`aihubmix`、`deepseek`、`dashscope`、`zhipu`、`moonshot`、`minimax`、`volcengine`、`siliconflow`、`openrouter`、`gemini`、`anthropic`、`openai`、`ollama`

例如在 GitHub Actions 中配置 `LLM_CHANNELS=primary,deepseek` 时，需同步配置 `LLM_PRIMARY_*` / `LLM_DEEPSEEK_*`。其中 `LLM_<NAME>_API_KEY` / `LLM_<NAME>_API_KEYS` 当前也仅从 repository secrets 导入；如果你把这些值放在 Variables，运行时不会生效。若使用自定义渠道名（如 `my_proxy`），GitHub Actions 还必须在 workflow `env:` 中显式新增对应的 `LLM_MY_PROXY_*` 映射；本地 `.env` 和 Docker 不受这个限制。


普通 YAML 未解析出部署时，系统继续读取渠道或旧凭据。专用调度 YAML 无效时直接报错。部署前请执行路由检查，防止意外选用其他配置。

---

## 扩展功能：看图模型 (Vision) 配置

独立识图计入用量页的图片识股（`vision`）。每次实际出站分别记账，包括重试。供应商缺报时归一计数为空，本地校验失败不记账。

图片识股优先使用 `VISION_MODEL`，其次使用 `OPENAI_VISION_MODEL`，两者都未指定时继承主模型。只要主模型支持图片输入，就无需另配视觉模型。

```env
# 指定你看图专用的模型名
VISION_MODEL=openai/gpt-5.5
# 别忘了填写它对应提供商的 API KEY，如果是 OpenAI 兼容渠道就提供 OPENAI_API_KEY：
# OPENAI_API_KEY=xxx
```

请使用已授权且具备视觉能力的别名，提供明确的兼容地址。旧供应商优先级列表不会启用其他协议。

---

## 检测与排错 (Troubleshooting)

先在项目环境执行 `python scripts/check_tool_deps.py --routes`，离线检查依赖和已配置的 API、调度路由。再在设置页选择目标渠道测试，真实请求可能计费。余额和套餐权益请到供应商后台确认。

### 常见踩坑答疑台

| 遇到了什么诡异报错？ | 罪魁祸首可能是啥？ | 该怎么收拾它？ |
|----------------------|----------------------|------------------|
| 主模型未配置 | 主别名缺失或部署不可用 | 核对生效配置来源、别名、地址和密钥引用。 |
| 多个密钥仅使用一个 | 主部署可用或未授权备用 | 检查同名部署与显式备用列表。不要通过删除密钥来改变路由。 |
| HTTP 400 或 401 | 参数、地址或认证不匹配 | 对照目标账号的模型权限和请求协议，检查密钥引用。 |
| **Kimi K2.6 报 `invalid temperature`（可能提示只允许 `1.0` 或 `0.6`）** | 该模型按 thinking / non-thinking 模式要求不同固定 temperature；旧配置或调用入口可能还在传 `0.7`。 | 升级后系统会对 `kimi-k2.6` 默认 / thinking 请求自动使用 `temperature=1.0`；如果你在 LiteLLM YAML 路由里显式关闭 thinking，则自动改用 `0.6`。模型名建议写成 `openai/kimi-k2.6` 并配合 Moonshot / 聚合平台的 OpenAI 兼容 Base URL 与 API Key。非 Kimi fallback 仍会继续使用你配置的 `LLM_TEMPERATURE`。 |
| **GPT-5 / o 系列报 `temperature` 不支持或只允许默认值** | 这类模型只接受服务端默认采样参数，但旧调用入口会显式传 `0.7`。 | 升级后请求层会省略 `temperature`，让服务端使用默认值；`.env` / Web 设置中的 `LLM_TEMPERATURE` 不会被改写，切回普通模型后仍按原值发送。 |
| 超时或连接失败 | 地址或网络不可达 | 检查基础地址、代理和首块窗口，确认是否已交付内容。 |

### GLM-5.3 中档推理与工具后续请求验证

GLM-5.3 原生支持 1M 上下文，模型 ID 使用 `glm-5.3`，无需 `[1m]` 后缀。标准 API 的推理档位为 `low/high/max`，中档对应 `high`；不要传 `medium` 或关闭 thinking。参考[官方模型说明](https://docs.bigmodel.cn/cn/guide/models/text/glm-5.3)。最高档本身并非故障：基本面报告还必须为搜索和最终生成合理分配时间。

复用 [GLM YAML 示例](examples/litellm_glm.example.yaml)：在根 `.env` 设置 `LITELLM_CONFIG=docs/examples/litellm_glm.example.yaml`、`LITELLM_MODEL=openai/glm-5.3`，将 `AGENT_LITELLM_MODEL` 留空以继承；密钥继续放在被忽略的 `.env` 的 `LLM_ZHIPU_API_KEY` 或进程环境中。已有进程环境优先；YAML 的模型列表优先于渠道配置。不要把真实密钥复制到 YAML。重启现有后端以清除缓存的 Agent adapter；Web 渠道编辑不会覆盖该 YAML 的模型级参数。

用 `python scripts/probe_agent_model.py <request.json> --timeout 120` 可将私有的 OpenAI 格式 `messages/tools` 请求重放到当前配置模型。导入的标准工具历史保留配对的调用和结果 ID。由于无法核实来源账号，探针会过滤历史中的 `reasoning_content`。配置的 `reasoning_effort` 仍按目标部署生效。脚本不执行工具，不写业务数据库，只输出耗时、结束原因、长度及 JSON 对象解析状态。本次请求会消耗模型额度。请求中的 model 等顶层字段不覆盖运行配置。不上传带凭据或私人内容的原始请求。退出 0 表示 stop 且正文为 JSON 对象，不代表内容事实正确或整份报告完成；超时、截断、仅工具调用或非法 JSON 均退出非零。

### LLM 流式护栏与深研模型响应生命周期

- `LLM_STREAM_FIRST_CHUNK_TIMEOUT`（默认 10 秒）、`LLM_STREAM_IDLE_CHUNK_TIMEOUT`（默认 30 秒）与 `LLM_STREAM_RESPONSE_TIMEOUT`（默认 90 秒，最小 10 秒）共用于深研与 Analyzer；取值范围与校验以 `src/config.py` 为准。
- 普通分析按 `LLM_STREAM_MIN_RESPONSE_CHARS` 检查去除首尾空白后的流式正文长度（默认 200，范围 10–20000）。等于阈值即通过长度检查。已交付正文或工具片段后，短响应或断流按部分交付失败处理，不重放。尚未交付时，能否恢复取决于错误类型和剩余预算。
- 深研公共 Agent 路径改为流式接收供应商响应：请求仍以普通 JSON 发送，上游响应流式增量读取，完整聚合后才进入原有解析、规则、保存与页面展示；API/SSE 与报告载荷契约不变，不要求页面逐 token 展示。`LLM_STREAM_RESPONSE_TIMEOUT` 在深研侧是整段响应（首块、思考、正文与结束）的总墙钟，从真正出站后开始计算，收到新块不重置；排队等待消耗报告剩余预算，不占用该上限。该路径没有最小响应长度过滤，也不做流式失败转非流式的静默重试；供应商用量尾块随流消费，未返回用量时保持未知。详见[深度投研文档](./deep-research.md)。
