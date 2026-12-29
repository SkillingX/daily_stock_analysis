# 原生模型传输与升级

普通分析、大盘复盘、渠道测试、Agent 工具及纯文本调用共用上游 HTTPX 发送和解码。产业链提取、研究评分直调、图片识股、热点摘要和候选重排也使用同一引擎。问股上下文压缩按 UTF-8 字节数除以 3 向上取整，离线估算，不作为计费用量。普通工具无需 MCP，iFinD 的 MCP 客户端仍单独检查。

## 普通分析的上游边界

[来源清单](model-engine-source.json)固定 [ZhuLinsen 主分支快照](https://github.com/ZhuLinsen/daily_stock_analysis/tree/f697714e94d5c9715a06282d2960ef4da29dd4ae)。用独立远端 `zhulinsen/main` 跟踪原作者，保留已有 `origin` 和 `upstream`。不合并整条主分支。清单按本地路径记录源路径和 Git blob。上游 errors 和 generation_params 在本地加 `upstream_` 前缀，原模块保留旧导入、Kimi 温度及 MiniMax 推理规则。

- `src/llm/analysis_transport.py` 从本地已授权部署组逐项调用上游解析器，核对协议、地址、模型和凭据。显式配置的无密钥 YAML 网关不借用环境密钥，引用缺失的密钥则拒绝该组。预检命令为 `python scripts/check_tool_deps.py --routes`，不会向模型发送请求。
- 上游构造请求、发送 HTTP、解码 JSON 和 SSE。本地调用固定版本的 `_prepare_protocol_request` 复用部署参数规则，升级时检查此内部接口。每次只传入一个候选、独立客户端和零次池内重试。本地控制取消、共享预算、备用授权和逐请求审计。流式默认请求 `include_usage`，按最后一次实报记账，保留部分字段和明确零值。
- 参数明确被拒且更正会改变实际请求体时，当前部署可再试一次。流式需完整消费、正常 stop 并通过调用方校验才学习。按端点、凭据、附加头、请求模式及部署参数隔离进程内缓存。已交付正文或工具片段后不重放。
- 新增云认证依赖只装入 CI 类型检查环境，未启用新供应商。回滚时恢复迁移前的代码及对应依赖，沿用原配置和历史库，无需数据迁移。

### Agent 工具历史与流式回答

问股、深研、产业链、政策排雷和价值评分通过 `LLMToolAdapter` 使用同一个 `dispatch_analysis`。上下文压缩、Bot 意图解析、深研评分、叙述、经理撰写和最终结论也经由该适配器发送。问股断线会停止后续调用。关闭深研页面仍可回看报告，主动取消才会停止研究并保留已取得的有效资料。

- 选择性移植[上游工具历史配对](https://github.com/ZhuLinsen/daily_stock_analysis/blob/f697714e94d5c9715a06282d2960ef4da29dd4ae/src/agent/llm_adapter.py#L1176-L1309)。本地 `src/agent/llm_adapter.py` 在每次选择部署后按 ID 配对相邻的调用与结果。同轮换模型可转交成对的通用内容，过滤孤立结果和仅适用于旧模型的历史。
- 只有模型与部署身份均匹配时才将推理内容和工具扩展交给上游协议过滤。旧历史缺少账号来源时保留可配对的通用内容。普通 Chat 端点不发送内部 `provider_specific_fields` 或裸签名。部署标识只用于历史匹配，不发送给模型。
- SSE 解码后、标准化前检查每个工具分片的非负整数序号。交错调用按序号合并，ID 必须唯一，参数须组成 JSON 对象。工具或正文出现后断流不重放。Agent 需要供应商结束原因，单独的 `[DONE]` 不足以执行工具，长度截断时运行器拒绝执行。

回环验证用 `python -m pytest tests/test_agent_native_transport.py tests/test_agent_stream_lifecycle.py tests/test_deep_research_lifecycle.py tests/test_report_usage_attribution.py`。

### 同步与类型差异

17 个文件中 13 个与来源字节一致。以下 4 个在清单中另记 `local_blob`，没有关闭类型检查。可用 `git diff <blob> <local_blob>` 查看已入库的对象差异；工作区尚未提交时，用 `git show <commit>:<source> | diff -u - <本地路径>`。

| 文件 | 本地最小差异 |
| --- | --- |
| anthropic_transport.py | 工具块列表中的赋值表达式使用独立变量，避免沿用前一个非空字典的类型 |
| native_resolve.py | 推断函数返回类型包含原有的 None，调用方继续过滤空结果 |
| openai_transport.py | 两处先读取 extra_body 再判断 Mapping，让检查器识别同一个值 |
| vertex_auth.py | 文件路径先初始化为空，验证存在后使用 |

后续同步先核对上游提交与源对象，优先移除上游已解决的差异，再更新清单。离线运行 `python -m pytest tests/test_analysis_engine_source.py tests/test_llm_native_transport.py` 核对本地对象和回环行为，同时运行 Pyright、mypy。回环验证不代表真实供应商已开通或线上已切换。

## 配置与迁移

- YAML 的 `LITELLM_CONFIG`、`model_list`、`litellm_params`、渠道和旧密钥配置继续有效。模型别名可自定，实际模型需为 `openai/<模型名>`，同时提供 OpenAI Chat Completions 兼容的绝对 HTTP(S) 地址 `api_base`。未指定主模型时，取生效列表的首个别名。旧 OpenAI 地址优先级为 `OPENAI_BASE_URL`、AIHubMix 专用默认地址、`OPENAI_API_BASE`。切换时保留套餐专用地址、密钥和附加头。
- 一个别名下的部署须全部兼容。其他原生协议和缺失地址的部署不自动猜测端点。先向服务商确认兼容地址和协议，再使用设置页测试。未提供兼容接口时请保留上版环境。Gemini 暂不支持。
- `LLM_NATIVE_TRANSPORT` 旧值不再切换实现。渠道测试兼容旧客户端的 `transport=litellm`，实际路由返回 `native`，无法接管的草稿返回 `unsupported_transport`，不会发送请求。
- 渠道测试只探测本次指定的目标，不使用普通备用或限额备用。已保存渠道的名称、模型、地址和非空密钥匹配时，复用对应部署的附加头和参数。若同一别名下其他部署缺少引用的密钥，已匹配的探测也会在发送前失败。新地址或新密钥不会继承原账号的附加头。基础探测使用非流式请求，按需检查 JSON、工具、流式和视觉能力。工具探测只检查返回的调用名，不执行工具。流式探测声明用量，收到首段有效内容即可关闭，不等待用量尾帧，也不通过早关流学习参数。
- 同一别名混用模型时，每个部署按实际模型处理温度。Moonshot 的 `kimi-k3.1-pro` 省略温度，Kimi Code 的 `k3.1-pro` 不受此规则影响。仅全组匹配 MiniMax M3.1-Flash 时附加对应的推理参数。
- 独立 Scheduler 的 `SCHEDULER_LITELLM_CONFIG` 启动及任务前重载，主配置仍为单部署，不继承 API 常规备用列表。Kimi YAML 的 `allowed_openai_params` 仅供旧配置兼容，实际请求携带 `reasoning_effort`。API 手动触发沿用 API 配置。参见 [Scheduler 路由](scheduler-model-routing.md)。

## 专项与直接调用

| 入口 | 发送与结果处理 |
| --- | --- |
| 产业链基础提取、研究评分 | `SupplyChainDataService` 基础提取和 `ResearchScoringService` 的基本面、年报提取经 `native_completion_text` 发送非流式请求。前两者用于报告，年报方法保留独立调用。按剩余预算允许一次限额备用。 |
| 产业链工具、板块综合、评分 Agent | 六个产业链深度工具和板块综合复用 `LLMToolAdapter.call_text`。板块没有合格事实时跳过，模型故障保留事实并披露缺口，程序错误上抛。评分服务的产业链与价值 Agent 分别消费结构化意见，单项失败不覆盖已有结果。未新增评分任务。 |
| 图片识股、热点摘要、候选重排 | 三者均通过非流式文本入口发送，不使用专用限额备用。图片保留 MIME 和原始字节，热点失败返回本地摘要，重排失败保留规则顺序。读取历史不重跑模型。 |

非流式请求遇到 HTTP 200 错误响应时，优先从顶层 `usage` 读取用量，缺失时读取 `choices[0].usage`。失败和备用请求分别记账。

上述直接调用和结果消费由 #208 覆盖，Agent 的文本与工具发送由 #207 覆盖。休眠的主观评分服务仅保留既有入口。深研关联专项遵循[固定版本约定](adr/0004-deep-research-specialty-report-versions.md)，版本缺失不跳到新报告。可用 `python -m pytest tests/test_report_native_direct_calls.py tests/test_specialty_model_consumers.py tests/test_screening_rerank.py tests/test_issue124_specialty_e2e.py tests/test_issue125_specialty_e2e.py` 验证。

## 限额备用模型

仅在允许备用渠道收到相同输入、使用其额度时启用。两个角色各自读取一个可选路径，互不继承。留空即关闭。相对路径以项目根目录为准。修改后重启对应服务，调度任务还会在执行前重载。

| 入口 | 环境变量 |
| --- | --- |
| Web、API 手动触发、普通 CLI | `LLM_QUOTA_FALLBACK_CONFIG` |
| 独立定时任务 | `SCHEDULER_LLM_QUOTA_FALLBACK_CONFIG` |

示例文件如下。将地址和实际模型替换为已验证的兼容渠道，密钥仅在私有环境设置。每个文件只允许一个部署，别名须与主模型、Agent 和常规备用不同。建议选用独立额度。运行 `python scripts/check_tool_deps.py --routes` 检查配置。

```yaml
model_list:
  - model_name: report-reserve
    litellm_params:
      model: openai/your-model
      api_base: https://gateway.example.com/v1
      api_key: os.environ/REPORT_RESERVE_API_KEY
```

- 普通报告、大盘、问股与投研 Agent、产业链提取和研究评分在同别名部署用尽且最后一次遇到 HTTP 429 或明确额度错误（如 `error.code=insufficient_quota`）时切换。支持 JSON 和 SSE 的结构化错误。每次逻辑调用最多插入一次备用别名，共享原超时预算，每次出站独立记账。下一次请求仍从主模型开始。
- 常规备用 `LITELLM_FALLBACK_MODELS` 仍按原规则处理其他失败。限额专用渠道不会因认证失败、超时、普通空回复或正文提及限额而启用。已交付正文或工具调用后遇到限额，中止该轮，避免重复输出和操作。
- 图片识股、渠道连通测试、选股重排和热点摘要不自动使用此专用渠道。两个渠道都不可用时沿用各入口原有失败或降级提示。

## 部署与回滚

1. 保留旧版本代码、构建产物、配置及独立 Python 环境。保持数据库和报告目录不变。新装或升级在仓库根目录运行 `bash scripts/deploy.sh`，通过 `ENV_FILE` 指定配置。需要 Python、npm 和 curl。使用 `WEBUI_HOST` 和 `API_PORT` 选择监听地址和端口。
2. 每次安装到新的 `.deploy-envs/release.*`。依赖检查、`python scripts/check_tool_deps.py --routes` 和 Web 构建在停止旧进程之前完成。预检不请求供应商，不能替代真实报告和渠道测试。请在独立环境安装，勿在旧环境原地卸载包。
3. 健康检查成功后，`.deploy-envs/current` 指向运行环境，`.deploy-envs/previous` 保留上一套解释器。单独管理的调度进程须另行切换并重启。Docker 重新构建镜像，启动时保留原数据卷。
4. 预检失败时旧服务继续运行。切换后需要回滚时停止本次服务，恢复旧代码、Web 构建和配置，使用上版解释器运行 `main.py --serve-only` 并传入原地址和端口。首次切换前的解释器通常为 `venv/bin/python`。Docker 回退到旧镜像。保留升级后写入的 SQLite、报告与自选，不要覆盖为旧快照。确认后再清理闲置环境。

## 传输与记账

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
  界注入两个阶段窗口：header 等待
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
  子串比对，不改全局日志
  行为）。
- **普通入口记账**：普通个股
  分析入口（`GeminiAnalyzer.analyze`）的每个物理出站经既有 attempt/usage
  机制各写一行审计事实：供应商已报用量的尝试写已知行（含失败但已报
  用量的尝试），供应商未报用量的出站在终态补一行未知事实（numeric
  兼容列保持既有 0 表示，normalized 列 NULL 且
  `cache_observation=no_usage`，与显式已知零可区分）；行带 stock_code
  与消息指纹，winner 不重复写第二行；预出站终结（排队超时/取消）与
  在途取消不插行。大盘复盘的 `generate_text`（非流式文本生成，走同一
  非流式 JSON 响应体读边界，不是流式）以 `market_review`
  入口套用同一逐物理请求规则：已报用量各写已知行，未报用量的被拒出站
  同样补未知行，winner 不重复写第二行。
