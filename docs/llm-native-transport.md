# 原生模型传输与升级

普通分析、大盘复盘、渠道测试、Agent 工具及纯文本调用共用上游 HTTPX 发送和解码。产业链提取、研究评分直调、图片识股、热点摘要和候选重排也使用同一引擎。问股上下文压缩按 UTF-8 字节数除以 3 向上取整，离线估算，不作为计费用量。普通工具无需 MCP，iFinD 的 MCP 客户端仍单独检查。

## 共享模型入口

[来源清单](model-engine-source.json)固定 [ZhuLinsen 主分支快照](https://github.com/ZhuLinsen/daily_stock_analysis/tree/f697714e94d5c9715a06282d2960ef4da29dd4ae)。用独立远端 `zhulinsen/main` 跟踪原作者，保留已有 `origin` 和 `upstream`。不合并整条主分支。清单按本地路径记录源路径和 Git blob。上游 errors 和 generation_params 在本地加 `upstream_` 前缀，本地 generation_params 保留 Kimi 温度及 MiniMax 推理规则。原错误恢复包装器已删除。

- `src/llm/analysis_transport.py` 从本地已授权部署组逐项调用上游解析器，核对协议、地址、模型和凭据。显式配置的无密钥 YAML 网关不借用环境密钥，引用缺失的密钥则拒绝该组。预检命令为 `python scripts/check_tool_deps.py --routes`，不会向模型发送请求。
- 上游构造请求、发送 HTTP、解码 JSON 和 SSE。本地调用固定版本的 `_prepare_protocol_request` 复用部署参数规则，升级时检查此内部接口。每次只传入一个候选、独立客户端和零次池内重试。本地控制取消、共享预算、备用授权和逐请求审计。流式默认请求 `include_usage`，按最后一次实报记账，保留部分字段和明确零值。
- 参数明确被拒且更正会改变实际请求体时，当前部署可再试一次。流式需完整消费、正常 stop 并通过调用方校验才学习。按端点、凭据、附加头、请求模式及部署参数隔离进程内缓存。已交付正文或工具片段后不重放。
- Agent 将原始温度交给每个实际部署处理。同一别名的首选部署省略或固定温度时，备用仍按自己的模型规则处理原值。
- 工具分片可省略类型或使用 `function`。参数必须是 JSON 对象，非有限数值（含指数溢出）或非法工具类型会使整轮工具调用失败。Agent 收到非法类型、空白、错误或取消结束原因时，即使已有正文也判为失败，已交付后不重放。工具只接受 `stop`、`tool_calls` 或旧版 `function_call` 成功终态。流式响应一旦报告 `length` 或 `content_filter`，后续成功帧不能清除截断状态，仍接收用量修正。
- 新增云认证依赖只装入 CI 类型检查环境，未启用新供应商。回滚时恢复迁移前的代码及对应依赖，沿用原配置和历史库，无需数据迁移。

业务推理请求经 `dispatch_analysis` 进入同一引擎。双轨专用 Responses 直接复用其单次准入和发送层，跳过 Chat 的纠参及备用逻辑。入口清单按业务验收分组。

| 入口 | 调用与授权 | 交叉核对 |
| --- | --- | --- |
| 设置向导、渠道测试、个股与大盘、调度 | 设置探测只发到指定部署。`GeminiAnalyzer` 使用当前角色，手动任务走 API，定时任务按调度配置 | `tests/test_llm_native_transport.py`、`tests/test_llm_channel_credentials.py`、`tests/test_scheduler_llm_routing.py` |
| 问股、Bot、深研、专项、工具及上下文压缩 | `LLMToolAdapter` 按回合选择授权部署，区分断线和主动取消 | `tests/test_agent_native_transport.py`、`tests/test_agent_model_probe.py`、`tests/test_deep_research_lifecycle.py` |
| 产业链与评分直调、识图、热点和重排 | `native_completion_text` 按入口决定是否允许限额备用，详见下文 | `tests/test_report_native_direct_calls.py`、`tests/test_specialty_model_consumers.py`、`tests/test_screening_rerank.py` |
| 用量、缓存、历史、导出 | 查阅已有记录不触发生成。核对尝试 ID、审计行及固定版本 | `tests/test_report_usage_attribution.py`、`tests/test_usage_api.py`、`tests/test_issue124_specialty_e2e.py`、`tests/test_issue125_specialty_e2e.py` |

MiniMax 搜索仍由搜索服务调用。行情、通知、任务时间不受引擎更新影响。

### Agent 工具历史与流式回答

- 独立 Agent 获得并发名额后，单次响应按剩余调用预算和 `LLM_STREAM_RESPONSE_TIMEOUT` 取较小值。有研究任务时还受报告截止时间约束。首响应和空闲窗口仍独立生效。
- Agent 已出站但未取得用量的请求保留审计行，包括出站后取消。归一化 Token 为空，旧数值列兼容值为 0。排队超时或发送前终止不计出站，也不改写父请求或上一轮的状态。Agent 仅在当前响应缺少结束原因、聚合或解析失败时标记 `parse_error`。调度产业链按主股票归属，以 `action=model_attempt` 关联报告编号、尝试、审计行、阶段和耗时。

问股、深研、产业链、政策排雷和价值评分通过 `LLMToolAdapter` 使用同一个 `dispatch_analysis`。上下文压缩、Bot 意图解析、深研评分、叙述、经理撰写和最终结论也经由该适配器发送。问股断线会停止后续调用。关闭深研页面仍可回看报告，主动取消才会停止研究并保留已取得的有效资料。

- 选择性移植[上游工具历史配对](https://github.com/ZhuLinsen/daily_stock_analysis/blob/f697714e94d5c9715a06282d2960ef4da29dd4ae/src/agent/llm_adapter.py#L1176-L1309)。本地 `src/agent/llm_adapter.py` 在每次选择部署后按 ID 配对相邻的调用与结果。同轮换模型可转交成对的通用内容，过滤孤立结果和仅适用于旧模型的历史。
- 只有模型与部署身份均匹配时才将推理内容和工具扩展交给上游协议过滤。旧历史缺少账号来源时保留可配对的通用内容。普通 Chat 端点不发送内部 `provider_specific_fields` 或裸签名。部署标识只用于历史匹配，不发送给模型。
- SSE 解码后、标准化前检查每个工具分片的非负整数序号。交错调用按序号合并，ID 必须唯一，参数须组成 JSON 对象。工具或正文出现后断流不重放。Agent 需要供应商结束原因，单独的 `[DONE]` 不足以执行工具，长度截断时运行器拒绝执行。

回环验证用 `python -m pytest tests/test_agent_native_transport.py tests/test_agent_stream_lifecycle.py tests/test_deep_research_lifecycle.py tests/test_report_usage_attribution.py`。

### 同步与本地差异

17 个文件中 12 个与来源字节一致。以下 5 个在清单中另记 `local_blob`，没有关闭类型检查。可用 `git diff <blob> <local_blob>` 查看已入库的对象差异；工作区尚未提交时，用 `git show <commit>:<source> | diff -u - <本地路径>`。

| 文件 | 本地最小差异 |
| --- | --- |
| anthropic_transport.py | 工具块列表中的赋值表达式使用独立变量，避免沿用前一个非空字典的类型 |
| native_engine.py | 唯一行为差异。流式请求收到 HTTP 200 普通 JSON 时，声明或探测到的 JSON 沿用非流式 32 MiB 上限，从已解码对象提取白名单用量随协议错误交给现有审计入口。流式与非流式 HTTP 错误仅在声明 JSON 时使用相同上限 |
| native_resolve.py | 推断函数返回类型包含原有的 None，调用方继续过滤空结果 |
| openai_transport.py | 两处先读取 extra_body 再判断 Mapping，让检查器识别同一个值 |
| vertex_auth.py | 文件路径先初始化为空，验证存在后使用 |

HTTP 400 及以上响应声明 `application/json`、`text/json` 或 `+json` 时最多读取 32 MiB，超限拒绝解析，不从截断前缀计费。HTML 和其他类型仍限 64 KiB。超过 64 KiB 的 JSON 原文只解析一次，提取白名单用量和简短错误字段后重新编码，交给上游分类器统一脱敏，避免将整个原文写入异常。仍按实际 HTTP 状态和明确的额度代码决定是否切换，401 不启用额度备用，429 不因错误文字触发参数纠正。

普通 JSON 不作为流式交付。首笔失败请求优先记顶层 `usage`，缺少对象时读取 `choices[0].usage`。普通分析在剩余预算内回退时单独记账。例如首笔上报 7、回退上报 5，两个尝试分别关联 7 和 5 的审计行。无法转换为整数的明细不影响其他有效计数。显式 0 保留，缺报或无有效计数时归一化总量为 NULL。

非流式请求即使收到 HTTP 200，也可能因响应字段格式错误而解析失败。此时仍按本次尝试记录解析前已取得的白名单用量，保留失败状态，不因记账增加请求。例如大盘复盘收到 `choices[0].index=null` 且供应商实报 7 Token 时，生成失败，用量记录为 7。

上游能传递等价证据后，移除 `native_engine.py` 本地差异及其清单中的 `local_blob` 和 `scope`，更新来源测试中的差异列表，复跑 `test_analysis_json_instead_of_stream_falls_back_once_without_delivery` 和 `test_analysis_long_http_error_usage`。如需提前撤销，整体回退本次用量修复提交，无需改库，首笔用量将重新缺失。

后续同步先核对上游提交与源对象，优先移除上游已解决的差异，再更新清单。离线运行 `python -m pytest tests/test_analysis_engine_source.py tests/test_llm_native_transport.py` 核对本地对象和回环行为，同时运行 Pyright、mypy。回环验证不代表真实供应商已开通或线上已切换。

升级在独立干净工作树进行，先运行 `python -m pytest tests/test_analysis_engine_source.py`，确认本地与上一版清单一致，再固定候选提交。下列命令需要本地已有两版 Git 对象及 jq，先设 `NEW` 为待审提交的完整 SHA。

```bash
M=docs/model-engine-source.json
OLD=$(jq -r .commit "$M")
git diff -M --name-status "$OLD" "$NEW" -- src/llm src/core/stock_execution_context.py src/agent/llm_adapter.py 'requirements*' pyproject.toml
git diff "$OLD" "$NEW" -- src/llm src/core/stock_execution_context.py src/agent/llm_adapter.py 'requirements*' pyproject.toml
```

检查新增导入、依赖声明、接口及增删改名，未解释的差异先停止。仅在临时目录按 `files` 映射从 `git show "$NEW:$source"` 取源文件，逐项核对 `git rev-parse "$NEW:$source"`，重审四处类型调整和一处用量审计差异，再与工作树比较。禁止整目录覆盖。`selective` 只手工复核移植片段，`local` 由本项目维护。同步更新清单的提交、源对象、本地差异及片段出处，重跑清单中的测试、类型检查和业务验收。同版重跑应无差异。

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
| 图片识股、热点摘要、候选重排 | 三者均通过非流式文本入口发送，不使用专用限额备用。图片保留 MIME 和原始字节，独立识图在用量页归为图片识股（`vision`），每次实际出站单独记账。供应商未报用量时归一计数为空，已有调用上下文保留原归属。热点失败返回本地摘要，重排失败保留规则顺序。读取历史不重跑模型。 |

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

- 上游负责 HTTP、JSON 和 SSE 解码。本地从同一事件提取原始用量，检查工具片段后消费标准块。请求头写完的 HTTPX trace 标记出站。排队、获准、建立连接不计为出站。响应头未到时取消，已经写出的请求仍记入尝试。
- 同次调用共享单调截止时间。配置阶段窗口时，等响应头和首块共用 `LLM_STREAM_FIRST_CHUNK_TIMEOUT`，随后用 `LLM_STREAM_IDLE_CHUNK_TIMEOUT`。消费方按绝对截止退出，必要时中断连接，迟到的连接在写入请求头之前再次检查停止信号。
- 取消已连接的请求时，先中断底层连接，等待读取线程退出（最多 0.5 秒），再清理响应和连接池。并发关闭同一流时也遵守这个顺序。跨线程关闭正在等待下一帧的流时，消费方在轮询时发现关闭并终止，即使没有截止时间也不会无限等待。早关不触发部署回退或参数学习。
- 流结束、早关或报错时采纳最后一次已观测的供应商用量。顶层 `usage` 优先，缺失时查 `choices[0].usage`。缺报、部分实报、明确零值及推算总数分开核对。个股与大盘按既有规则补未知行，其他入口沿用各自的缺报规则。见[逐次归因](model-attribution-usage.md)。
- 只有元数据时可以按授权和剩余预算回退。交付文本或工具片段后中断、工具载荷无效、截断等情况不得重放。问股需要供应商结束原因，单独的 `[DONE]` 不代表可以执行工具。

## 离线预检与工作流基线

在独立环境执行。路由检查使用待验证的私有配置，核对 API、Scheduler、Agent 和识图实际选用的别名及组内全部部署。识图预检不会借用同名的限额备用。旧变量名继续有效。回环命令使用空环境文件、冻结资料、模拟账号及独立临时数据库。

```bash
python scripts/check_tool_deps.py --routes
ENV_FILE=/dev/null python scripts/model_workflow_baseline.py --provider fixture --runs 1 --label new --expect-commit "$(git rev-parse HEAD)"
```

核对输出的源码身份和工作区差异。逐样本对照 `model_transport.loopback_requests`、`ledger_outbound`、`ledger_transport_observed` 与 `effective_request_controls.wire_observed_loopback`。后者是实际收包，`config.effective_controls` 只推导部署策略应用前的参数。缺关键事实的样本允许部分完成，必须复核降级原因。旧版需在其独立源码树重跑，`--label old` 只改变标签。预检和回环都无法验证真实供应商的结束帧、用量、工具或报告质量。

回滚同时恢复上版引擎、业务代码、来源清单、依赖、配置和 Web 产物。保留候选写入后的库、报告及缓存，复核用量页面、历史报告、专项固定版本、导出和计划时间，并确认缓存命中没有新增模型请求。

## 双轨深研 Responses

可选变量 `DEEP_RESEARCH_LITELLM_CONFIG` 指向[单部署 YAML](examples/litellm_deep_research.example.yaml)，相对路径从仓库根目录解析。显式设置后，`DEEP_RESEARCH_ENGINE=dual_track` 的新任务使用这一部署。不会改动普通主模型、备用列表或继承其他账号。清空变量并重载即可关闭。

1. 在隔离环境中设置示例引用的 `LLM_GPT_BASE_URL` 和 `LLM_GPT_API_KEY`。地址使用渠道 API 根路径（如 `https://example.org/v1`）或完整的 `/responses` 端点，不含查询、片段、用户信息或 Chat 路径。模型名首个 `openai/` 是协议前缀，其余部分原样发送。示例实际发送 `openai/gpt-6-luna`，请按渠道调整。
2. 仅允许示例字段及可选的 `store: false`。`reasoning_effort` 省略时为 `medium`，也可指定 `high`。加载配置时读取文件，修改后重新加载或重启验证进程。不要加采样参数、工具、请求覆盖或参数过滤。禁止重复键。配置错误时专用入口拒绝发送，也会阻断使用 `--routes` 的部署预检。
3. 运行 `python scripts/check_tool_deps.py --routes --json`，检查所有已配置路由和 `research_responses` 档位。离线预检不验证权限、额度或网络。
4. 只有在允许计费且已设置独立 `DATABASE_PATH` 时才执行下面的真实请求。沿用流式超时与并发限制，单次发送，不做参数纠正、重试或切换。深研按实际收到的用量写入 `llm_usage`，包括失败时已收到的实报。按字段保留最近实报，同一事件顶层优先于 `response.usage`，空对象不清除已知值。缺报不补零入库。HTTP 200 后仍可能出现流内失败，限流证据不能定位具体故障层。

```python
from src.config import Config
from src.llm.analysis_transport import generate_research_text

print(generate_research_text(Config.get_instance(), "Reply only OK", max_output_tokens=1024))
```

### 生成、回读与升级

切档只改同一份 YAML 的 `reasoning_effort`，按上文预检并重载 API 配置。切回 `medium` 或删除该字段可恢复默认。预检失败时先恢复旧文件再重载。若必须重启进程，先等在途任务完成。进程内重载保留已受理任务的原档位。更换部署别名也会隔离模型生成缓存，升级前缺少该身份的维度需重新生成。

`model_usage.route.reasoning_effort` 表示请求档位。专用请求的 `attempt_records[].effort_echo` 取自 Responses 事件的 `response.reasoning.effort`。`matched` 表示回显相符，`missing` 表示未回显、实际档位未经确认，`mismatch` 表示出现冲突。冲突时丢弃本轮正文与工具调用，保留已收到的用量。旧记录无此字段时不能据此确认档位。日缓存命中时上述字段属于原报告。

升级前检查运行环境中是否已设置本变量。此前只用于隔离验证的文件现在会影响正式双轨生成。希望保留原路径时先移除该变量。启用时 API 与 Scheduler 必须[分进程启动](scheduler-model-routing.md)，避免调度重载替换 API 配置。完成离线预检后重载 API 进程，按需使用独立测试库，切勿把测试凭据提交到仓库。`AGENT_MODE=false` 的显式关停仍然生效。仅配置专用部署不会启用问股等其他 Agent。

专用部署别名 `error` 为内部失败标记，预检会拒绝。撤销绑定后，普通双轨 Chat 同样固定受理时的模型、凭据与备用顺序，并按授权路由区分日缓存和模型生成维度。升级后旧 Chat 生成缓存不再命中，首次生成可能新增模型用量。纯数据缓存、独立专项和按 ID 读取已存报告不受影响。

Responses 优先核对流式正文与明确给出的终帧正文，只在终帧提供的正文也可使用。拒答、正文冲突或推理项身份冲突会阻止本轮结果和工具调用被采纳。仅在当前对话中保留推理项，允许同一位置同一身份的密文更新。错误 JSON 和 SSE 都按字段合并已报告的用量，顶层值优先，缺报不会补零。

- 通过 `POST /api/v1/deep-research/generate/stream` 受理时固定本次配置，先检查部署再读取缓存。完整、快速及自选模式按原范围执行。探索、无工具解读、补充评分、终读与经理三波在满足各自条件时共用本次部署。每个探索维度独立管理对话。当前技术、资金用无工具单轮解读。数据透视直接使用规则叙述，历史已有叙述时也不额外请求。补充评分只填缺项，证据不全时终读和经理终稿沿用模板。专用调用默认最多 8192 个输出 Token（包括推理），保留请求时限、总预算和收尾预留。模型截断或失败不能作为完整解读。
- 角色、协议、模型、地址、账号和档位隔离日缓存与模型生成维度。原始数据快照仍可复用。`force_refresh=true` 沿用强刷规则。同股运行中或重复运行 ID 仍返回 409。旧引擎、独立专项、普通分析、问股、搜索、图片、调度不继承专用配置。完整报告关联的基本面、财务和板块专项按原授权与固定版本规则独立处理。
- 在 Web 历史或 `GET /api/v1/deep-research/reports/{report_id}` 回读，核对 Markdown 与 `/dims`。专用报告的 `model_usage.route` 给出协议、模型和档位，`attempt_records` 可按 `usage_record_id` 对账，缺报不会伪造记录。命中日缓存时 `cache_hit=true`，用量归属原始 `origin_run_id`，本次没有新增模型出站。取消、部分报告或历史缺少来源时，不从当前环境推断历史档位。移除配置并重载不会改写已存报告。

### 受控验证探索工具

独立验收可在隔离任务内创建 `ResponsesExploration(config, max_output_tokens=...)` 并显式传给深研 `_run_explore`。每个任务单独创建，结束即释放，禁止放入共享适配器缓存。工具仍由探索维度的注册表筛选，最终收尾和禁止取数的追问不提供工具。不要在 YAML 中定义工具。

复用现有 Agent 循环、历史转换、上游流解码及无状态请求构造。执行之前整批检查工具名、参数、调用编号及重复操作。按编号配对执行结果，按供应商输出位置恢复加密推理项。密文只在同一任务、消息列表和授权部署内回传，不进入公开消息、报告或用量记录。中途失败、截断和限流不自动重放。

离线运行 `python -m pytest tests/test_research_response_tools.py tests/test_research_responses.py`。真实验证另需计费授权和隔离数据库。按 [#214 冻结样本](https://github.com/SkillingX/daily_stock_analysis/issues/214) 分别核对两档的四次请求、两次工具执行、续轮回传顺序与逐笔实报。只记录加密项数量和内存比对结果。
