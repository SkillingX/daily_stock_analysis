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
选择）；显式传 `litellm` / `native` 可在保存前对比预检两种路径。显式
`transport=native` 而草稿形态不被原生接管时返回 `unsupported_transport`
明确错误（零出站），不静默回退；省略（隐式跟随全局 `native`）而草稿不被
接管时实际保持 LiteLLM 执行，成功结果 `details.transport` 标注实际路由
（`litellm`）并附 `compatibility_reason` 说明保持原因——探测路径与运行时
行为一致。基础探测与能力探测共用一次解析出的同一路由（预绑定分发）。

## 交付边界语义（供后续工单复用）

- **请求/用量回执**：每个物理 HTTP 请求恰好一条逐请求审计事实（复用
  `src.llm.concurrency` 的 admission 与 `src.llm.attempt` 账本）；供应商
  显式零用量（usage 键存在且全零）与缺报（无 usage 键）严格区分，缺报
  永不补零。usage 尾帧顶层优先、choice 级兜底（当前 Kimi 形态）；已观测
  的用量（含显式零值）在流终结（自然完成/早关/错误）统一采纳一次，早关
  与后续失败都不丢失。
- **共享单调预算**：一次逻辑调用（跨别名、跨部署、含参数恢复重试与
  流式读取）共享一个单调截止时间。背景泵线程搬运字节，消费侧在每次取块
  时执行绝对预算——持续滴合法元数据帧、未完成 SSE 行的字节滴流、近截止
  帧后的间隔都同样受限。
- **排队取消零出站**：名额等待超时/取消发生在请求出站前，审计行
  `outbound=false`，零物理请求。
- **终结裁定收敛一处**：流迭代器只做观测（usage/finish_reason/交付
  事实），终结状态由 `_LimitedStream` 单点裁定，优先级为 owning-run
  取消 > 供应商截断（`finish_reason` 为 `length`/`content_filter`）>
  未见终结帧的流（未完成响应，即使零交付也不是 ok）> 正常完成。
- **结构化部分交付**：已交付有意义内容（文本字符或工具 delta）后遭遇
  abrupt EOF / 预算超时 / 传输错误，抛 `NativePartialDeliveryError`
  （`delivered_chars`、`delivered_tool_calls`、`cause`=
  `eof_without_terminal`/`timeout`/`transport_error`、超时附
  `timeout_phase`），独立于 attempt 捕获（无审计 attempt 的直通消费同样
  上报）。异常 `failoverable=False`：已有意义交付后不存在跨部署安全
  重试的默认语义，工具 delta 绝不可被下游重放；边界自身从不重试已交付
  调用——重试决策属于调用方适配层（#185 复用该信号）。
- **重试语义**：预流显式传输失败直接进入部署/模型回退（按剩余预算），
  不对同一模型再发一次仅切换流模式的请求；纯元数据帧后断流允许按剩余
  预算回退非流式（预算耗尽则零出站快速失败）；已交付文本后的非流式
  回退产出全新完整文本（分析器缓冲语义，部分文本从未暴露给调用方）。
  流式用量选择：供应商已报用量（含显式零值）不被估算覆盖；既有估算器
  只在真缺席时运行。
- **请求构造与凭据安全**：`api_base` 携带网关 query（如 `?key=...`）时
  请求 URL 在 path 上拼接 `/chat/completions`、query 原样保留；已显式
  含 completion 路径的 base（含尾部斜杠形态）先归一尾部斜杠再判定，
  不重复追加后缀；`Authorization` 与 `extra_headers` 大小写不敏感合并，
  同名配置头覆盖规范头，每端点恰好一个有效值；`api_key` 仅进入
  `Authorization` 头；错误与日志不回显凭据，部署 dataclass 的凭据字段
  （`api_base` 的 query/userinfo、`api_key`/`extra_headers`/
  `entry_params`）不进 repr；httpx 记录中的 URL 参数仅在原生 send
  作用域内无条件去 query/userinfo（request-local 作用域，不依赖原文
  子串比对，filter 排在 litellm 全局脱敏 filter 之前，不改全局日志
  行为）。
- **普通入口记账（opt-in）**：`LLM_NATIVE_TRANSPORT=native` 时普通个股
  分析入口（`GeminiAnalyzer.analyze`）的每个物理出站经既有 attempt/usage
  机制各写一行审计事实：供应商已报用量的尝试写已知行（含失败但已报
  用量的尝试），供应商未报用量的出站在终态补一行未知事实（numeric
  兼容列保持既有 0 表示，normalized 列 NULL 且
  `cache_observation=no_usage`，与显式已知零可区分）；行带 stock_code
  与消息指纹，winner 不重复写第二行；预出站终结（排队超时/取消）与
  在途取消不插行。默认/legacy 模式保持既有单 winner 持久化，回滚行为
  不变。

## 已知边界（本批显式限制）

- 协议仅 OpenAI 兼容 Chat Completions；Anthropic Messages / Gemini REST /
  OpenAI Responses 等适配器留给后续工单按需扩展。
- `allowed_openai_params` 只对 `reasoning_effort` 实施门控；Kimi Code
  套餐的 Scheduler 专用路由在 #184 验收。
- 参数恢复（温度等被拒后的单次重试）沿用 `generation_params` 既有机制，
  每次恢复重试是独立的物理请求与审计行。
- 工具回合重放保护（已交付工具不得再次执行）属 #174/#185 的工具适配层，
  本批路径无工具执行，边界已提供结构化部分交付信号
  （`delivered_tool_calls`），且该信号的 `failoverable=False` 阻止跨部署
  自动回退把已交付工具当可重放。

## 回滚

删除 `LLM_NATIVE_TRANSPORT`（或改回 `litellm`）并重启进程即回到既有
LiteLLM 路径；无配置迁移、无数据格式变化。渠道测试的显式 `transport`
覆盖不影响保存的配置。
