# 原生 HTTPX/SSE 模型传输（过渡期，issue #183）

本文描述 `LLM_NATIVE_TRANSPORT=native` 的原生模型传输边界：范围、配置语义、
应用级回执与已验证的边界条件。上游参考：ZhuLinsen PR 2682/2683/2778 的行为
语义（本仓库按既有机制选择性移植，不引入上游整体框架）。

## 范围与边界

- **接管的渠道形态**：`wire` 前缀为 `openai/` 且显式配置 `api_base` 的部署
  （OpenAI 兼容 Chat Completions：YAML / Channels / 网关中转、自定义端点、
  `extra_headers` 附加头）。这是当前仓库实际生效并验证过的配置形态
  （含 GLM、Kimi Code、MiniMax 等 OpenAI 兼容接入与 `reasoning_effort`）。
- **不接管（保持 LiteLLM 路径，日志明确标注原因）**：`gemini/`、
  `anthropic/`、`vertex_ai/`、`deepseek/` 等原生 provider 前缀，以及缺少
  显式 `api_base` 的 openai 兼容部署（不为它们发明默认端点）。同一别名下
  任一部署不可接管时，整个别名保持 LiteLLM，避免半套路径。
- **本批入口**：普通个股分析报告（`GeminiAnalyzer._call_litellm` 的流式与
  非流式）与渠道测试诊断（`POST /api/v1/config/llm/test-channel`，
  含 json/tools/stream/vision 能力探测）。其余工单入口（Scheduler、Agent
  工具回合、深研等）未转换，由后续工单复用同一边界扩展。
- **LiteLLM 依赖保留**：本批不移除依赖；默认（未配置或 `litellm`）行为与
  回滚方式完全不变。

## 配置

| 配置 | 值 | 语义 |
| --- | --- | --- |
| `LLM_NATIVE_TRANSPORT` | 留空 / `litellm`（默认） | 全部走既有 LiteLLM 路径 |
| | `native` | 已验证形态走原生边界，其余保持 LiteLLM 并标注 |

其他未知值按无效处理（警告并保持 LiteLLM）。部署级字段沿用现有语义：
`api_base`、`api_key`（支持 `os.environ/` 引用）、`extra_headers`、
`extra_body`（顶层合并进请求体）、`reasoning_effort`（受
`allowed_openai_params` 门控：未声明 `allowed_openai_params` 时发送，
声明且包含才发送）、温度整形沿用 `generation_params` 既有规则。

渠道测试 API 的 `transport` 字段省略时跟随生效配置（与普通分析同一路径
选择）；显式传 `litellm` / `native` 可在保存前对比预检两种路径。原生边界
不覆盖的渠道草稿返回 `unsupported_transport` 明确错误（零出站），不静默
回退。

## 交付边界语义（供后续工单复用）

- **请求/用量回执**：每个物理 HTTP 请求恰好一条逐请求审计事实（复用
  `src.llm.concurrency` 的 admission 与 `src.llm.attempt` 账本）；供应商
  显式零用量（usage 键存在且全零）与缺报（无 usage 键）严格区分，缺报
  永不补零。
- **共享单调预算**：一次逻辑调用（跨别名、跨部署、含参数恢复重试与
  流式读取）共享一个单调截止时间。背景泵线程搬运字节，消费侧在每次取块
  时执行绝对预算——持续滴合法元数据帧、未完成 SSE 行的字节滴流、近截止
  帧后的间隔都同样受限。
- **排队取消零出站**：名额等待超时/取消发生在请求出站前，审计行
  `outbound=false`，零物理请求。
- **流式**：`stream_options.include_usage` 请求用量尾帧；流自然终结
  采纳提供方 usage 与 finish_reason；早关（消费方停止消费）按截断处理并
  归还并发名额；干净 EOF 但未见终结帧且已交付内容 → 结构化
  `NativePartialDeliveryError`（携带 `delivered_chars`），边界自身从不
  重试已交付调用——重试决策属于调用方适配层（#185 复用该信号）。
- **重试语义**：预流显式传输失败直接进入部署/模型回退（按剩余预算），
  不对同一模型再发一次仅切换流模式的请求；纯元数据帧后断流允许按剩余
  预算回退非流式（预算耗尽则零出站快速失败）；已交付文本后的非流式
  回退产出全新完整文本（分析器缓冲语义，部分文本从未暴露给调用方）。
- **凭据安全**：`api_key` 仅进入 `Authorization` 头；错误与日志不回显
  凭据，URL 日志只含 scheme/host/path（query/userinfo 不落日志）；错误
  响应体的用量子对象按既有错误体回执规则采纳，其余内容不入库。

## 已知边界（本批显式限制）

- 协议仅 OpenAI 兼容 Chat Completions；Anthropic Messages / Gemini REST /
  OpenAI Responses 等适配器留给后续工单按需扩展。
- `allowed_openai_params` 只对 `reasoning_effort` 实施门控；Kimi Code
  套餐的 Scheduler 专用路由在 #184 验收。
- 参数恢复（温度等被拒后的单次重试）沿用 `generation_params` 既有机制，
  每次恢复重试是独立的物理请求与审计行。
- 工具回合重放保护（已交付工具不得再次执行）属 #174/#185 的工具适配层，
  本批路径无工具执行，边界已提供结构化部分交付信号。

## 回滚

删除 `LLM_NATIVE_TRANSPORT`（或改回 `litellm`）并重启进程即回到既有
LiteLLM 路径；无配置迁移、无数据格式变化。渠道测试的显式 `transport`
覆盖不影响保存的配置。
