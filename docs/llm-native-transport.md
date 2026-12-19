# 原生 HTTPX/SSE 模型传输（过渡期，issue #183–#186）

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
  非流式）、渠道测试诊断（`POST /api/v1/config/llm/test-channel`，
  含 json/tools/stream/vision 能力探测），#185 迁移的 Agent 工具回合
  （`LLMToolAdapter` 的 `call_with_tools`/`call_text` 共享 completion 路径）
  与图像识股（`/api/v1/stocks/extract-from-image`），以及 #186 迁移的
  报告直调点：产业链数据 C 链路（`SupplyChainDataService._fetch_from_llm`，
  普通报告与异步 Serenity 共用）与研究评分两处提取
  （`ResearchScoringService.extract_supply_chain_from_llm` 与
  `.extract_supply_chain_from_annual_report`，内嵌五段式/深研框架共用）。
  以上入口共用同一 opt-in 解析入口（`resolve_opted_in_native_plan`，
  一次性保持标签）；深研执行器、六维评分与大盘复盘分别经 #185 的共享
  completion 路径与 #183 的分析入口随批生效。
  `LLMSubjectiveScoringService` 保持其取消安全的既有 LiteLLM 路径
  （deferred，另票再议）：六维评分的生产 Agent 路径（`LLMToolAdapter`）
  不受影响、保持原生。AlphaSift 热点摘要属 #182 另票交付；
  `litellm.token_counter` 属 #188 拆除项。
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
- **Agent 阶段窗口（#185）**：Agent 调用（含工具回合与纯文本）经共享边
  界注入与 legacy `_streamed_completion` 同源的两个阶段窗口：header 等待
  与首个 SSE 帧共享 `LLM_STREAM_FIRST_CHUNK_TIMEOUT` 一个窗口（从该次物理
  出站的单调时钟起算，慢头部无法用只到 header 的响应重置窗口），其后每次
  读间隔受 `LLM_STREAM_IDLE_CHUNK_TIMEOUT` 约束，overall 共享预算仍由调用
  方预算派生——到期按实际受限窗口归属 `first_response`/`idle_chunk`/
  `response_total`（attempt 账本 `timeout_phase` 保留）。
- **共享 owning 泵与 header 绝对截止**：所有原生物理请求（Agent 窗口路
  径与普通分析/渠道测试路径共用同一 owning send+body 泵）的物理 `send`
  都在泵线程内执行，header 等待的截止由消费侧的**绝对单调截止**强制执
  行：httpx read 是不活动超时，逐字节滴灌的半截 header 会不断重置它，
  只有绝对截止能终结请求——Agent 按上述配置窗口，普通路径按共享调用总
  预算（header 等待与响应体读取同受总体预算，超时统一归属
  `response_total`）。header 等待的停止核对策略随流式与否显式声明：流
  式请求在轮询切片核对停止事实（send 在途零出站及时终局）；非流式不核
  对——已 admitted 的调用跨 header/body 边界一致地跑完并按取消事实记
  账。传输层
  read 上限在 header 期取首帧窗口、header 后放宽到两窗之上（httpcore 经
  `network_stream` 扩展按次读取 `request.extensions['timeout']['read']`，
  httpx 0.27.0/httpcore 1.0.2 与 0.29.0/httpcore 1.0.9 环回实证），消费
  者窗口恒先到期，传输上限只在消费侧停摆时兜底；未来版本若不再按引用读
  取该扩展，退化方向是更紧的 body 读上限，不是无界流。
- **早关与超时收尾**：泵线程 `stop()` 幂等（终结出口与既有 close 收尾
  先后到达只 join 一次）；仅当泵线程仍阻塞时中止传输——body 期经 httpx
  公开扩展 `network_stream` 取原始 socket 先 `shutdown(SHUT_RDWR)` 再关
  fd（`close()` 只关 fd 不会打断另一线程已阻塞的 `recv`，macOS/BSD 实测
  停到读超时）；send 在途（header 未到）时优先 shutdown 经 trace 扩展
  捕获的已完成连接流，连接未完成则先关 client/连接池再 join——收敛顺序
  保证先物理关闭再释放名额/进入回退，晚到的 send 线程不与后续模型竞争
  （有界 join 是最后防线）。自然耗尽路径不触碰低层 socket。
  `http11.send_request_headers.complete` 里程碑（httpx 官方 trace 契约，
  回调只记录事实、不落任何日志——请求可能携带凭据）是 header 等待期截止
  /停止时的出站记账依据：请求字节已完整写出才算出站，连接未完成或未写出
  不计。`connection.connect_tcp.complete`/`connection.start_tls.complete`
  的已完成连接流按官方契约取自 `info["return_value"]`；owning 泵停止后
  迟到完成的连接立即 shutdown、不留悬挂传输，`send_request_headers.started`
  事件同时作为写前栅栏——停止态不再写出任何请求字节（解析器阻塞下断开
  停止、放行后连接迟到完成的序列零物理出站）。
- **排队取消零出站**：名额等待超时/取消发生在请求出站前，审计行
  `outbound=false`，零物理请求。请求级停止探针同样在准入边界核对——已关
  闭的请求不在共享名额上空等（同步与异步准入共用同一有界轮询核对），
  获准后、任何一次物理派发（含部署/模型回退与参数恢复重试）前最后核对
  一次，零新出站；请求级停止在出站已建立但尚未交付有意义文本/工具 delta
  时审计落 `cancelled_in_flight`（出站前保持 `stopped_pre_outbound`；
  已有意义交付后保持部分交付截断终态、零重放）；run 级停止保持取消
  优先——经既有 `classify_call_error` 单点归类，send 失败路径
  （`_fail_attempt`）与流消费（`_LimitedStream`）两处一致，结构化
  `timeout_phase` 随超时错误保留；名额仅在传输关闭/所有权结束后归还。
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
  调用——重试决策属于调用方适配层（#185 复用该信号）。流已终结
  （[DONE] 或 finish 帧已见）但终态不可重放时，Agent 适配层把同一异常
  结构用于两类事实：`cause=done_without_finish`（[DONE] 到达但无供应商
  finish 帧）与 `cause=invalid_payload`（终结后聚合/校验失败，如分片拼
  出的最终工具参数非法 JSON）——已交付回合以失败终局、零回退，元数据
  only（零交付）仍按剩余预算回退。
- **重试语义（#194 起含同别名部署推进）**：预流显式传输失败直接进入
  部署/模型回退（按剩余预算），不对同一模型再发一次仅切换流模式的
  请求；body 读取阶段（流式 SSE 与非流式 JSON 共用同一共享读边界）的
  httpx 传输失败——对端在声明 Content-Length 前关闭的半截响应、协议层
  截断等——统一归一为既有可回退 native 错误，不把原始 httpx 异常漏过
  部署循环（header 等待期的 send/连接归因仍由
  `wait_for_headers` → `_raise_for_send_failure` 专用路径持有：connect
  族不记出站、超时按 header 阶段归属）。纯元数据流（零交付）干净结束
  或流内零交付可回退失败（含上述截断归一）在部署循环
  内先推进**同别名下一部署**（共享预算、逐部署独立消费，失败部署的
  元数据帧不进入下一部署的消费结果），同别名部署机会用尽后普通分析
  保持既有预算内同模型非流式安全回退（预算耗尽则零出站快速失败）、
  Agent 保持既有终结证据失败终局；已交付有意义内容（文本或工具 delta）
  后的中断抛结构化部分交付终局（见上），部署/别名/非流式都不再重发
  同一请求。普通分析的原生流在派发线程内联聚合（逐块文本/用量归一与
  legacy 消费者同源、阶段窗口取同一 Config 快照），不经 legacy 队列泵
  二次计时。流式用量选择：供应商已报用量（含显式零值）不被估算覆盖；
  既有估算器只在真缺席时运行。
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
  在途取消不插行。大盘复盘的 `generate_text`（非流式文本生成，走同一
  非流式 JSON 响应体读边界，不是流式）在原生 opt-in 下以 `market_review`
  入口套用同一逐物理请求规则：已报用量各写已知行，未报用量的被拒出站
  同样补未知行，winner 不重复写第二行。默认/legacy 模式保持既有单
  winner 持久化，回滚行为不变。

## Agent 工具回合与图像识股（issue #185 复用语义）

- **聚合与解析契约**：Agent 流聚合复用进程内既有的
  `litellm.stream_chunk_builder`（工具片段按 index 合并、reasoning_content
  原样拼接不 strip、最终工具 JSON 校验与 legacy 路径同源），供应商块按
  wire 原样收集；LLMResponse 的用量只取观测块（顶层 usage 尾帧，最后值
  生效），绝不用 builder 估算。**该进程内 builder 是原生 Agent/Vision
  路径保留的一个 LiteLLM 进程内依赖，列为 #188 最终移除工单的拆除项**
  （传输本身为原生：`tests/test_agent_native_transport.py` 在原生模式对
  legacy litellm 请求方法打桩断言零调用）。
- **部分交付即终局**：已交付文本或工具 delta 后中断（abrupt EOF、预算
  超时、传输错误），或流终结但终态不可重放（[DONE] 无供应商 finish、
  终结后聚合载荷非法），边界/适配层以结构化
  `NativePartialDeliveryError` 失败终局整个调用——不跨部署/跨模型回退
  （已交付回合不可重放），分片参数不会被解析执行；元数据 only（零交付）
  仍走既有有界回退。
- **有界回退**：纯元数据帧后断流（零交付）按剩余共享预算走既有模型
  回退（`call_completion` 的跨别名次序）；预算耗尽零出站快速失败。
- **取消与断连**：流在途时 owning run 取消保持既有 `ResearchStopped`
  回退语义；请求级停止探针（`bind_stream_stop_check`，问股 SSE 端点绑定，
  默认未绑定的请求行为不变）经派发边界 scoped 绑定对原生与 LiteLLM
  路径同等生效：原生流由共享泵的有界取块轮询核对——物理连接及时关闭、
  名额归还、零回退出站；LiteLLM 路径的准入排队轮询读同一探针——排队
  等待期间断开的请求同样零出站及时终局。探针同时覆盖流在途之前与之后：
  获准后任何物理派发前最后核对；模型回退循环的每个别名派发前也核对——
  请求已关闭时，即使下一配置是 LiteLLM 协议的备用别名（原生不可接管的
  渠道）也不得再出站。已关闭的请求零新出站、零重试、零回退（请求级停止
  在出站已建立但尚未交付有意义文本/工具 delta 时审计落
  `cancelled_in_flight`，出站前保持 `stopped_pre_outbound`；已有有意义
  交付后保持部分交付截断终态、零重放；run 级停止保持取消优先）。
  二者共用 `_LimitedStream` 既有收尾（终态
  落账、名额归还），无第二条监视线程。非流式响应体读取不在途中中断
  （#183 语义：已出站的完整响应返回后按取消事实记账）。
- **审计调用形状**：逐请求审计沿用共享写入口；无 stock attribution 的
  调用（Agent/深研等）保持既有调用形状（`persist_llm_usage` 不带
  `stock_code` 关键字），普通报告 attempt 仍显式带 stock_code。
- **图像识股凭据**：Vision 专用 YAML/Channels 部署的 `api_base`/
  `api_key`/`extra_headers` 由部署自带——原生接管先于 legacy 凭据解析，
  不要求 legacy env key、不套用 legacy aihubmix 头；配置校验的 Vision
  缺钥告警对原生接管的生效别名豁免（部署声明 key 或显式 authorization
  头即视为有凭据）。EXTRACT_PROMPT 未改动。
- **供应商表示保留**：MiniMax（如 M3.1-Flash）等在工具回合单独 delta 上
  发送 `reasoning_content` 的形态，聚合后经 LLMResponse 原样进入回放
  消息（assistant 消息携带 reasoning_content 与同 id 工具调用），回放
  表示与 legacy 路径一致，不扩模型支持面、不改提示词。

## 报告直调点与 Scheduler 热身执行器（issue #186 复用语义）

- **共享非流式 shim**：既有 `limited_completion(litellm.completion)` 直调
  点（产业链 C 链路、研究评分提取）在原生 opt-in 下经
  `native_completion_text`（`src.llm.native_transport`）出站：admission、
  逐请求审计、共享单调预算与 #183 完全一致；生成参数被网关拒绝时按共享
  恢复机制重试一次。返回空字符串表示响应无文本（与既有
  `content or ""` 语义一致），结构失败原样抛出、由调用方既有异常分支
  兜底，不新增第二套生成路径。
- **调用预算**：调用方未给显式正 `timeout` 时，shim 套用配置的
  `LLM_STREAM_RESPONSE_TIMEOUT` 每调用硬上限并经共享预算传导到参数恢复
  重试与备用部署——无界物理请求不得占住并发名额（legacy LiteLLM 路径
  自带默认请求超时）；显式正预算原样保留。超时保持未知用量语义。
- **共享生成准备**：shim 接收调用方解析别名/计划所用的同一份 Config
  快照（贯穿预算、effort 与恢复缓存键）；按计划部署的 wire 模型（自带
  provider 限定——别名直传会漏掉匹配）共享既有 MiniMax thinking/effort
  整形，生成参数（温度指令 + 已学习的参数恢复缓存）由
  `apply_litellm_generation_params` 统一套用，重复提取经缓存读取跳过
  已知被拒参数（缓存键与成功写入同源，按 `config.llm_model_list` 记忆）。
- **生效别名**：直调点的原生分支取生效配置角色别名
  （`config.litellm_model`，渠道 profile 可不经 `LITELLM_MODEL` env 推断，
  Scheduler 以 YAML 部署别名为准），未配置时落回各调用文档化默认模型。
  legacy（非 opt-in）分支保持既有请求形状与 env 默认模型行为不变
  （annual 提取保持 pre-#186 无整形原样）。
- **用量归属（仅 opt-in）**：原生 opt-in 下，直调在无归属 scope 时经
  `attempt_scope_if_unbound` 以普通报告入口（`analysis`）逐物理请求写
  审计行——供应商已报用量写已知行，出站未报用量的终态补未知行，行带
  stock 归属与消息指纹；已有业务 scope（深研评分、Agent 回合）保持原
  归属不被改写。legacy 默认不绑 scope，保持既有无逐笔审计行为不变
  （无文档化契约要求改变它）。
- **Scheduler 热身执行器重载**：`supply_chain_report_service` 与
  `deep_research_service`（executor 与双轨 adapter）的缓存与其构建时的
  确切 Config 对象一起按对象同一性判定，检查与返回在同一把锁内完成
  （`get_config` 锁内读一次），工厂显式传入捕获的 config 快照。独立
  Scheduler 重载 `SCHEDULER_LITELLM_CONFIG`（或 Web 设置保存
  `reset_instance`）替换单例后，热身执行器重建——同端点的参数/凭据/
  开关变化同样生效，异步 Serenity 不再沿用旧端点出站；同一 Config
  快照内保持温暖。policy minesweeper 无本票入口依赖，保持原缓存行为。
- **范围外**：AlphaSift 热点摘要（#182）、`litellm.token_counter` 上下文
  预算（#188 拆除项）、大盘复盘与普通报告主链路（#183 已覆盖）。深研
  与专项的模型调用经 #185 共享 completion 路径随批原生，无独立直调点。

## 已知边界（本批显式限制）



- 协议仅 OpenAI 兼容 Chat Completions；Anthropic Messages / Gemini REST /
  OpenAI Responses 等适配器留给后续工单按需扩展。
- `allowed_openai_params` 只对 `reasoning_effort` 实施门控；Kimi Code
  套餐的 Scheduler 专用路由在 #184 验收。
- 参数恢复（温度等被拒后的单次重试）沿用 `generation_params` 既有机制，
  每次恢复重试是独立的物理请求与审计行。
- 工具回合重放保护（已交付工具不得再次执行）由 #185 的工具适配层按
  结构化部分交付信号终局实现（`delivered_tool_calls` + `failoverable=False`
  阻止跨部署自动回退把已交付工具当可重放）。

## 回滚

删除 `LLM_NATIVE_TRANSPORT`（或改回 `litellm`）并重启进程即回到既有
LiteLLM 路径；无配置迁移、无数据格式变化。渠道测试的显式 `transport`
覆盖不影响保存的配置。
