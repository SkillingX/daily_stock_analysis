# Changelog

All notable changes to this project will be documented in this file.

The format is based on [Keep a Changelog](https://keepachangelog.com/en/1.0.0/),
and this project adheres to [Semantic Versioning](https://semver.org/).

> For user-friendly release highlights, see the [GitHub Releases](https://github.com/ZhuLinsen/daily_stock_analysis/releases) page.

## [Unreleased]

- [修复] 工具子请求排队超时不再将父请求误标为解析失败，嵌套工具区分外层预算与响应超时，收尾异常保留已累计用量和工具记录。
- [修复] Luna 工具示例默认限制单次输出 8192 Token，独立 Agent 遵守单次响应时限，出站缺报用量保留未知审计行。
- [改进] 产业链六类只读工具在单次推理内合并同批同参调用，跨轮复用校验成功的数据，记录任务归属及匿名参数指纹，单股调度预留正文生成时间。

- [修复] 政策排雷、深度投研在共享目录中独占分配报告编号，防止同股同分钟并发覆盖，深研日缓存排除已删除、错股或正文不一致的报告。
- [修复] 产业链深挖按章节复用同股工具结果，保留产能预测小数及已有有效预测，剔除未结束的财报期，单项校验失败不再丢弃其他有效章节；财务补取按指标与报告期匹配，避免把净利润增速当作现金流增速。
- [测试] 固定历史年报样本的时效基准，避免跨年改变测试预期。
- [修复] 产业链专项在生成前独占报告编号，隔离并发会话、文件及 Baostock 季度取数，补充分析与回填校验股票和任务，历史详情隐藏错配附件。
- [修复] 行业板块排行的东财和新浪请求共用 30 秒预算，超时回收 AkShare 子进程并继续降级，避免拖住深研和调度。
- [修复] 财务专项在年初单独提示上年度年报披露待确认，列出实际采用的年度，异常响应和缺失的历史年报仍提示缺口。
- [修复] 补记行业专项、深研联动、渠道测试和 Agent 直调请求的模型用量，避免会话摘要重复入账，并在用量页区分行业专项与渠道测试。
- [新功能] 可选火山 Web 搜索，API 与调度共享日预算，瞬时失败可独立授权智谱套餐后备，默认关闭。
- [改进] 新闻按相关性筛选后去重，保留不同日期和涨跌数值；可选核验缺失的来源日期。
- [新功能] 普通分析和深研可显式启用 iFinD HTTP 公告目录，区分发布时间与公告日，保留版本与历史回读，默认不下载正文。

- [修复] iFinD 深研资金查询遇到可恢复异常时在原预算内最多补取一次。缺最新收盘日时保留历史金额、降级评分，收紧缓存日期校验并更新 2027 年交易日历依赖。

- [修复] 普通报告与调度的供应链补充提取共享最多 30 秒，超时后保留主分析并按已有资料降级。并发等待不再回读上一轮过期资料。
- [修复] 拒绝交易所与个股身份冲突的资金查询，按当前配置更新 iFinD 日线与核验账号，并检查十大股东股数单位、总股本和合计持股。

- [修复] 自选股调度与问股沿用 iFinD HTTP 优先配置，双开时核验 MCP 资金原表和缩放预览，避免单位冲突导致当日窗口缺失。

- [改进] iFinD 财务主源支持完整标准 HTTP 配置独立启动，关闭 MCP 后旧凭据不再触发资金查询或诊断探测。

- [改进] 新增默认关闭的 `IFIND_HTTP_DETAILS_FIRST`，可通过 iFinD 标准 HTTP 查询主营分产品和十大股东，核对披露日、合并金额、股数和占比，未核实的字段保留缺口。

- [改进] 新增默认关闭的 `IFIND_HTTP_PROFILE_FIRST`，按已完成交易日核验 iFinD PE TTM、PB MRQ 和市值，复用申万一级目录、公司资料及概念查询，关闭 MCP 时阻止交叉验证使用遗留凭据。

- [改进] 新增默认关闭的 `IFIND_HTTP_FINANCIAL_FIRST`，手动个股及专项可优先用 iFinD HTTP 读取财务快照和历史主力资金，仅 HTTP 时未定稿的资金窗口不参与当日评分。
- [改进] 新增默认关闭的 `IFIND_HTTP_DAILY_FIRST`，手动普通个股分析和个股深研可优先用 iFinD 标准 HTTP 日线，保留同源扩窗和原有降级顺序。

- [修复] 普通个股与 Agent 趋势分析按交易所本地日期对齐历史日线和盘中报价，避免混合日期类型导致均线计算中断。
- [文档] 补充 Luna 共用账号和独立深研配置示例，区分智谱套餐搜索与按次计费接口。
- [修复] 双轨深研拒绝采用拒答和冲突终稿，校验工具续轮推理项，补记嵌套错误用量，并隔离回滚 Chat 后的在途任务与生成缓存。
- [改进] 双轨深研支持重载切换 medium 与 high，逐请求记录档位回显，拒绝采用冲突回显的正文和工具调用。
- [修复] 深研经理终稿可识别完整 JSON 对象末尾多出的单个右花括号，保留有效正文和原请求用量。
- [新功能] 双轨深研可用 DEEP_RESEARCH_LITELLM_CONFIG 指定独立 Responses 部署，默认 medium。探索工具、文本与终稿共用任务快照，按部署隔离生成缓存，历史报告保留逐笔用量。

- [修复] 图片识股按每次实际模型请求记录用量，重试分别计量，未出站不记账。用量页新增图片识股分类。

- [修复] 普通分析按 LLM_STREAM_MIN_RESPONSE_CHARS 检查流式正文长度，默认 200 字符。已交付的短响应不重放。同步更新中英文模型指南、YAML 模板和超时说明。

- [修复] 非流式模型响应解析失败时仍记录供应商实报用量，保留失败状态，避免大盘复盘将已知用量记为未知（#205、#206）。
- [修复] 其他线程关闭原生模型流时，正在等下一帧的调用方会及时退出，避免无截止时间时一直等待（#210）。
- [修复] 原生模型请求取消时先唤醒读取线程并等待退出，再关闭响应和连接池，避免 macOS 上连接已断开但线程仍滞留到读取超时（#210）。
- [修复] 流式与非流式模型请求收到超过 64 KiB、至多 32 MiB 的 JSON 错误响应时，保留供应商实报用量，按实际请求分别记账（#210）。
- [修复] Agent 同别名切换部署时保留原始温度，拒绝非有限工具参数、非法工具类型和错误结束帧。普通分析和 Agent 的流式截断状态不再被后续成功帧覆盖（#210）。
- [修复] 流式模型请求收到 HTTP 200 普通 JSON 时，首笔失败请求的实报用量与非流式回退用量分别记账（#210）。
- [改进] 模型推理统一通过固定版本的上游引擎发送和解码，移除旧发送与重复纠错，保留旧配置和账号边界，补齐 Agent 路由预检与冻结基线，识图预检不借用同名限额备用。见[升级与回滚](llm-native-transport.md)。
- [修复] 问股与投研 Agent 切换模型或账号时保留配对工具结果、隔离私有字段，非法工具分片不执行、不重放（#207）。
- [修复] 设置探测与普通分析共用模型发送入口，按部署处理温度和凭据，校验调度配置与限额备用，手动大盘任务向队列返回已保存报告，定时自选与大盘任务历史保存失败时不再误报成功（#206）。
- [改进] 普通个股分析和共用文本生成入口沿用固定版本的上游模型请求与解码，保留逐请求审计、账号隔离和备用授权，参数纠正仅在当前部署生效（#205）。
- [改进] 产业链提取、研究评分直调、图片识股、热点摘要与候选重排共用上游模型引擎，按实际部署处理生成参数，保留各入口的限额备用权限和失败处理，并修复非流式 HTTP 200 错误响应漏记实报用量的问题（#208）。
- [改进] 深度投研首屏补充判断依据与后续观察，维度子报告及基本面、财务和板块专项使用更直接的研究表述，并明确增速差的方向与单位（#201）。
- [修复] 调度派生的 Serenity 产业链报告不再被模型拒绝工具参数：`analyze_capacity_outlook` 的 `benchmark_utilization` 参数类型从非法的 `float` 改为标准 `number`，工具其余契约不变。
- [修复] 调度状态/日志 API 不再对同一轮任务同时显示 running 与终态：已被终态覆盖的 running 开始行在排序与分页前排除，终态与历史记录原样保留，见 `docs/scheduled-watchlist-user-guide.md` §4.4。
- [改进] 调度后台 Serenity 报告生成可按个股 query ID 追踪全部终态：成功、部分落盘、未落盘与异常输出同一条结构化终态日志并保留脱敏失败原因，回填成败如实记录。
- [修复] 供应链报告元数据落库失败时不再产生无效历史回填：Markdown 已写出但落库失败时后台按 unarchived 报告且不返回可用 report ID，调度侧现有回填判定自然跳过；正常落库路径与手动 SSE 协议不变。
- [修复] 产业链维度 us_china_chain 显式不适用不再毒化整维（600519 真实验收，三轮 fullmatch 收敛）：提示词允许低相关行业省略中美双链对象，模型却把「省略」理解成在该字段返回字符串说明，Pydantic `Optional[USChinaChain]` 校验失败导致整维 degraded、合法产业链内容（定位/图谱/瓶颈/上下游）全部丢弃。现解析层以 **fullmatch 只认简短独立声明**：声明词锚定开头（「并不是不适用」等双重否定不构成声明）、全部片段拒绝换行（模型原文换行不得改变报告 Markdown 结构）、尾部补充有界；转折后缀（「不适用，但美国客户贡献三成」）与实质关系词（制裁/关税/出口管制等）黑名单排除，含任何实质判断的字符串仍走契约失败，不放宽全局契约。披露改用**固定文案**（「中美双链分析未适用：该行业与中美双链关联度低，未提供结构化关系。」），不嵌入模型原文；经 `SupplyChainDim.narrative` 既有字段随维度载荷进渲染/API 正常入口，含双模板报告 Markdown 渲染回归（披露为单行正文、模型原文零出现）。提示词同步明确「该字段只能是对象或 null，禁止写字符串说明」。回归 `python -m pytest tests/test_parse_supply_chain.py -q`。
- [修复] 板块维度行业缺口可诊断与低优先级未核验提示（600519 真实验收，二轮收敛；严格正式行业政策不变）：真实验收证实该报告行业批次确实命中 `industry_metadata_missing`（供应商返回行业名称但未回显级别/截止日期；独立探针同问句回显齐全，供应商行为不稳定）。正式行业资格保持严格——名称不作行业提示、不覆盖具备口径的 Choice `HISSW2021`、不进正式事实、不标 ok、不影响评分（与 `research_omit` 省去判定同口径）；证券匹配合法的该类名称仅落入独立 `research.industry_name_unverified` 键，由 sector 维度在叙述尾部列作低优先级未核验提示（受限状态不变，无证据不提升）。行业缺失原因可诊断：`ifind:industry:*`、`choice:industry:*`（复用 scenarios_dim 提取共享的既有 reason_code 人话映射）与 `ifind:current_info:*` 批次失败（含预算耗尽未发出的 `budget_exhausted` 诊断，此前批次未发出零诊断不可归因）以人话透出 sector 缺口与降级原因，披露只含受控码映射、未知码按未分类处理不透传供应商字符串；无诊断时保持原「所属行业未取得」不造原因。另行业列单元格显式 None 按缺失处理（`_ifind_tables` 行值恒为 str，该防御为纵深防御，生产链路无 None 输入）。**本修复不宣称已解决 600519 的行业缺失**——下次真实批次供应商回显齐全时正式行业自然恢复；提示与诊断只在异常批次时出现。回归 `python -m pytest tests/test_sector_industry_diagnostic.py tests/test_ifind_primary_migration.py -q`；语义见 `docs/ifind-mcp-integration.md` 行业段。
- [新功能] Web 与定时报告可分别指定限额备用模型。主渠道在输出前返回 429 或明确额度错误时，用剩余时间切换一次，逐次记录用量。默认保持渠道隔离，见 [模型配置](llm-native-transport.md#限额备用模型)。
- [改进] 模型请求统一使用内置 HTTPX/SSE，移除 LiteLLM 与外部 AlphaSift 依赖。保留旧配置、选股和历史入口，直接部署改用独立环境预检后切换。支持范围及回滚见 [迁移说明](llm-native-transport.md)。
- [新功能] 内置选股可降级原生模型重排（issue #187，逐请求显式 opt-in `enable_model_rerank`，StrictBool 全引擎严格，默认关、不发模型请求）：规则轮最终候选（已过全部硬过滤/软风险叠加/组合约束/截断，当前策略无已启用硬风险否决谓词）经统一原生生成入口（`LLM_NATIVE_TRANSPORT=native` 已验证形态，entry=`screen_rerank` 逐笔用量审计，路由不可用不出站且无 LiteLLM 回退路径）发起**一次逻辑重排尝试**——传输 failover 与参数恢复可产生多于一次物理请求，每个物理请求各有一条审计行；紧凑响应按现行严格口径校验后才可采纳：owning attempt 只认观察到的 `finish_reason=stop`（截断/缺失/`tool_calls`/未知终结一律 fail-closed），order 必须是候选集精确排列且 summary 是有用的非空排序依据（缺失/空白/非字符串/不可序列化字符拒绝，有效时截断 300 字符），对象重复键（任一键位，含嵌套）按畸形整体拒绝——不做「后键覆盖」的猜测采纳；拒绝/失败一律保留同轮规则序并披露稳定的脱敏原因（公共原因零供应商原始文本，只显示已知终结枚举或「缺失/未知」），绝不为失败重跑规则引擎；供应商用量如实分类——显式零与仅报 total 是已知，缺报与超过 SQLite 有符号 64 位可存上限、参与落库的入站/派生计数归 unknown（`invalid_provider_usage`，normalized 全 NULL、原始载荷随唯一审计行保留，不因写入溢出丢行）；`rerank` 状态块携带采用/回退结局、wire 模型、有界 summary 与全部物理 attempt 脱敏证据（`usage_known` 与 canonical 汇总/审计行 completeness 同源，行 id 链接既有 llm_usage 不重复记账）；采用时存储保持规则序形状（旧 strict reader 可读真实规则序），采用序以紧凑 `rerank.order` additive 元数据保存，live/`GET /screen/runs` 读回/重启复算共用单一投影恢复采用序与真实旗标——present 状态块先按现行严格 schema 校验，畸形（如 summary 被替换成对象）或与候选集合不一致的元数据投影为 plain rules 并如实披露（存储 audit 证据不动，历史读回不再 HTTP 500），重启复算读同一原始存储行做 overlay（损坏/漂移给出 replay_diverged 披露而非静默丢失）；模型回退不向 generic `degradation` 追加机器编码条目，Web 选股页内置模式默认关勾选 + true-only 请求形状 + 「规则排序＋未采纳」（回退不得声称零生成调用）与无机器状态码的可读原因，`engine=external` opt-in 显式 422。正常回滚=按次关闭功能；存储/回滚语义见 `docs/builtin-screening.md` 模型重排小节。回归 `python -m pytest tests/test_screening_rerank.py tests/test_builtin_screening_api.py tests/test_builtin_screening_contract.py tests/test_builtin_screening_service.py tests/test_alphasift_compat_api.py tests/test_llm_usage.py -q`；Web `npx vitest run`、`npm run lint`、`npm run build`。
- [修复] 原生传输 body 读取截断归一与同别名部署推进（PR #194 独立复审）：流式 SSE 与非流式 JSON 共用的 body 读边界把 httpx 截断传输失败（含声明 Content-Length 超出实际写出的半截响应）归一为既有可回退 native 错误——流式请求（普通分析与 Agent）推进同别名下一个健康部署，大盘复盘 `generate_text` 等非流式请求同样推进部署回退，不再把原始 httpx 异常漏出部署循环后在首个部署上追加 JSON 重发；header 等待期的 send/连接归因、超时窗口与部分交付终局（已交付内容零重放）不变。详见 `docs/llm-native-transport.md`。
- [修复] 大盘复盘原生逐物理请求用量记账（PR #194 独立复审）：原生传输下大盘复盘的每个物理请求各写一行用量审计记录；供应商未报用量的被拒出站在终态补一行未知事实（normalized 列 NULL，与显式已知零可区分，与普通报告入口同一规则）；成功请求不重复写第二行；默认传输记账不变。
- [修复] 内置选股日线资格确定性与合格性（PR #194 独立复审）：同一交易日的矛盾日线观测整组不合格（不再因数据行顺序翻转突破资格与量比评分），完全一致的重复观测折叠为一行，不可能 K 线（最高价低于实体等）整行剔除并披露；截止会话日自身冲突/畸形时整体不可用。详见 `docs/alphasift-compat.md` 日线富化小节。
- [修复] 热点详情预取沿用列表请求的生效引擎（PR #194 独立复审）：带详情的热点刷新不再把内置榜单混上外部详情或写错缓存命名空间；一次列表请求恰好一次外部探测。详见 `docs/alphasift-compat.md` 热点小节。
- [文档] #194 独立复审文档一致性：修正 `/status` 探测、内置选股 engine 省略语义与响应投影、晋升/读回门宽度、兼容回退下的 status/install/后台任务描述，并把策略 YAML 与日线特征模块纳入第三方归因范围。
- [修复] 普通原生传输 header 等待同样受共享调用总预算的绝对截止（#182–#186 批次验收）：所有原生物理请求（普通分析/渠道测试与 Agent 窗口路径）统一经既有 owning send+body 泵发送，半截响应 header 的逐字节滴灌不再借 httpx 不活动超时把 send 拖到滴灌节奏（.45s 预算下 stream 与 JSON 曾拖到 ~1.6s，现按预算及时终结并物理关闭），超时统一归属 `response_total`；流式 header 等待核对停止事实（send 在途零出站及时终局），非流式保持已 admitted 调用跨 header/body 边界一致跑完并按取消事实记账；物理已接受的尝试超时仍恰好一行审计（出站事实、`timeout` 终态），请求未完整写出不计出站，部署/参数回退继续共享同一总预算。默认/留空传输行为不变。回归 `python -m pytest tests/test_llm_native_transport.py tests/test_agent_native_transport.py tests/test_litellm_fallback_pricing.py tests/test_model_attempt_ledger.py tests/test_model_concurrency.py`。
- [新功能] 承接旧 AlphaSift 入口、任务和热点到内置兼容引擎（issue #182）：`ALPHASIFT_ENABLED=true` 且外部包可确认缺失时，省略 engine 的旧客户端入口（status/strategies/screen 同步与入队/旧任务读回/热点与详情）由内置兼容路径承接——pinned 八策略清单与上游 Apache-2.0 归因保留，热点摘要按 runtime profile 决定原生路由且失败直落本地摘要并披露 `summary_source`；不支持的情形保持显式 external 424 语义与晋升写入口既有门，默认与回滚行为不变。语义、回归与端到端验收见 `docs/builtin-screening.md` 与 `docs/alphasift-compat.md`。
- [修复] 内置兼容引擎独立复审修复（issue #182）：内置执行门与历史读回宽门分离（外部已装或异常时显式 `engine=builtin` 的同步与排队请求 403 且零副作用，历史读回、omitted 与显式 external 行为不变）；status/strategies/hotspots 入口单次外部探测共享判定，`/strategies` 新增可选 `engine=builtin|external` 查询（省略仍为生效默认）；日线富化上限冻结进 params 并在重放复用、日线历史改由入围行观测时钟最早值界定（盘后墙钟抓取不再泄漏当日收盘 bar）；Web 选股页开启与挂载共用同一 status 应用、恢复任务按不可变初值保持引擎与目录归属、引擎切换加载所选目录并防过期响应覆盖与旧策略提交。
- [新功能] 大盘、深研及专项的报告直调点迁移原生传输（issue #186，opt-in `LLM_NATIVE_TRANSPORT=native` 续接 #183/#185 边界）：产业链数据与研究评分等既有 LiteLLM 直调点经共享非流式 shim（`native_completion_text`）直连已验证形态部署，与 Agent/分析路径共用 MiniMax effort 与生成参数准备及已学习的参数恢复缓存（重复提取不再重发已知被拒参数），直调未给显式预算时套用 `LLM_STREAM_RESPONSE_TIMEOUT` 每调用硬上限（无界请求不得占住并发名额）；原生分支取生效配置角色别名，legacy 分支保持既有请求形状不变。`LLMSubjectiveScoringService` 保持其取消安全的既有 LiteLLM 路径（deferred，另票再议）。回归 `python -m pytest tests/test_report_native_direct_calls.py tests/test_supply_chain_report_service.py tests/test_model_concurrency.py`，语义见 `docs/llm-native-transport.md`。
- [修复] 配置重载后专项执行器沿用旧端点（issue #186）：供应链/深研执行器与其构建时的确切 Config 对象一起按对象同一性判定缓存（检查与返回同一把锁内完成）——调度进程重载模型配置或 Web 设置保存替换单例后重建执行器，同端点的参数/凭据/开关变化同样生效，异步 Serenity 不再向重载前路由出站；另意图交易时段测试夹具改用共享固定真实交易日（仅测试夹具确定性收口，生产日历策略与原有断言不变）。

- [新功能] 问股工具回合与图像识股迁移原生传输（issue #185，opt-in `LLM_NATIVE_TRANSPORT=native` 续接 #183 边界）：Agent 多轮工具调用与图像识股对已验证形态的部署（wire 前缀 openai/ 且显式 api_base）经共享原生边界直连，与普通分析共用同一 opt-in 判定；不支持协议（gemini/ 等）与默认/留空传输保持既有 LiteLLM 路径完全不变。已交付文本/工具 delta 后中断以失败终局（零回退、零重复执行），纯元数据断流按剩余共享预算走既有模型回退，流在途的 owning run 取消保持取消优先、问股 SSE 客户端断开经请求级停止探针及时关闭物理连接并归还名额；供应商用量只取观测块，`reasoning_content` 与工具分片回放表示逐字保留。回归与语义见 `docs/llm-native-transport.md`。
- [修复] Agent 原生传输独立复审修复（issue #185）：已关闭/停止的请求零新出站——请求级停止探针绑定到派发边界（原生与 LiteLLM 路径共用同一 scoped 绑定），在准入排队轮询、模型回退每个别名派发前（含下一配置为 LiteLLM 协议备用的情形）与每次物理派发（参数恢复重试）前经有界轮询核对，排队等待中的关闭及时退出、owning 泵停止后迟到的连接经写前栅栏不得写出任何请求字节；header 等待由消费侧绝对单调截止约束（逐字节滴灌的半截 header 不能重置窗口）——send→header→首帧共享 `LLM_STREAM_FIRST_CHUNK_TIMEOUT` 一个窗口、其后逐读受 `LLM_STREAM_IDLE_CHUNK_TIMEOUT` 约束，`timeout_phase` 按实际受限窗口如实归属（`first_response`/`idle_chunk`/`response_total`）；[DONE] 无供应商 finish 帧或终结后聚合载荷非法时以结构化部分交付终局（零回退、零执行已交付分片），出站前停止保持 `stopped_pre_outbound`、出站后请求级停止落 `cancelled_in_flight`（owning run 级停止保持取消优先），名额仅在传输关闭后归还。回归 `python -m pytest tests/test_agent_native_transport.py`。
- [修复] API 手动触发定时自选保持 API 模型角色、真实执行并以持久化落库为准（issue #184）：共享 `.env` 中的 Scheduler 专用配置不再进入 API 进程，手动批次补齐 workers 缺省后真正执行并落库真实报告，任务锁保持到终态日志落库；终态成功发布前按 `(stock_code, query_id)` 双列精确复核至少一条已落库（history 写入失败返回 0 时不再凭空引用记成功），队列状态与任务日志对无结果、无任何股票报告及失败一致记 failed；调度日志读取补 id 降序兜底，同一次运行的终态行稳定排在 running 之前。
- [新功能] 原生 HTTPX/SSE 模型传输边界（issue #183，opt-in `LLM_NATIVE_TRANSPORT=native`）：普通个股分析报告与渠道测试对已验证形态的部署（wire 前缀 openai/ 且显式 api_base 的 OpenAI 兼容 Chat Completions）走内置原生传输，其余渠道保持 LiteLLM 并标注原因；opt-in 模式下普通分析入口每个物理请求恰好一条审计记录，供应商已报用量与缺报出站明确区分（已知用量行 vs normalized NULL 的未知行，并发流关闭或自然流终结不改变该记录），默认/留空行为完全不变。交付边界、配置与验收细节见 `docs/llm-native-transport.md`，回归 `python -m pytest tests/test_llm_native_transport.py`。

- [修复] 内置选股 provider 边界保精度：东财 clist 响应以 `response.json(parse_float=Decimal)` 解析——修复前默认 float 解析在供应商边界就把超精度字面量舍入（`f115=15.000000000000000001` 被舍为 15.0，越过 `pe_ttm_max=15` 硬阈值的行被误判合格），现在原始十进制在进入 DataFrame 前不丢精度，硬过滤精确文本判定、去重签名、持久化与重启重放全程一致（回归使用真实 `requests.Response` 原始未加引号字节经公共取数适配与服务链路，含精确最大值 15 与超精度 >15 对照）。
- [修复] 内置选股 f13 市场标志三态分类：真缺失（null/缺键/pandas NaN/空串/"nan" 占位）跳过一致性判定不计数；数值等价（0/0.0/1/1.0、Decimal 与 "0"/"1"/"0.0"/"1.0" 文本，直接与 Decimal 0/1 精确比较）正常校验；显式畸形（2、"2"、略大于 1 的超精度字面量、false/true 布尔、±Inf）与域矛盾一并剔除并计入 `market_mismatch_rows` 披露——修复前显式 2/"2"/false 被当作缺失混过一致性检查、float 2.0 被当作域内深市标志；落库对未数值化列中的 Decimal 保留精确十进制文本（此前 float 舍入会让「略大于 1 的显式标志」原始运行拒绝、重启重放却合格）。
- [修复] 内置选股空结果与非空结果收敛为单一 payload 构造：漏斗恒含 `returned` 阶段（空结果 `count_in=count_out=0`）；空因区分披露 `a_share_admission_empty`（全部行在准入/市场标志判定被剔除）、`dedup_conflict_empty`（全部行同码矛盾重复）、`insufficient_data`（必需字段缺失）、`hard_filter_empty`（数据齐备但均不满足阈值）——修复前空结果省略 returned 阶段，且全部行在准入前被剔时误报为"数据齐备但均不满足阈值"。
- [修复] 晋升 flow fixture setup 失败窗口：原 DB/队列单例的恢复清理注册前移到 detach 边界（模型 loopback 绑定等 setup 中途失败不再丢失原单例），uvicorn stop 清理在服务线程启动后立即注册（就绪等待超时不泄漏服务线程）；新增哨兵单例回归证明注入的 `ThreadingHTTPServer` OSError 在旧注册顺序下确实丢失单例、修复后恢复一致。
- [改进] 收敛 `SystemConfigService.get_config` 与 `mutate_stock_list` 共用的 effective 快照合并（saved-first + runtime fallback）为单一私有入口，消除 Docker 运行时注入值解析规则在两个入口间的漂移面；任务队列批量回滚移除重复 task_id（失败任务已在创建循环记入回滚集合）。
- [文档] `docs/builtin-screening.md`：候选全选控件位置更正为晋升工具栏（非表格表头）；补充 f13 三态分类与 `market_mismatch_rows` 计数口径、provider 边界 `parse_float=Decimal` 保精度链路、漏斗 returned 阶段与空因四分披露。
- [修复] STOCK_LIST 突变（自选 add/remove 与候选晋升共用）基准列表改用与设置 GET 一致的 effective 值解析：显式保存值优先（显式保存的空列表覆盖运行时注入），`STOCK_LIST` 未持久化时回退 Docker 进程环境注入的运行时值——修复前突变只读原始 `.env`，remove 对注入列表报 200 但不生效、add 把注入列表整体替换成只含新码（issue #181 review）。
- [修复] 候选晋升 analysis 动作对终态（FAILED/CANCELLED）已记录任务不再凭内存状态直接重开，与重启后共用同一持久化历史判定：报告已落库（真实管线先存历史后组装响应，组装失败会显示 FAILED）的重试复用原报告 task_id 且零队列重提交，确认无历史才重放；晋升账本初始读取失败同样以 503 `promotion_ledger_unavailable` 拒绝且零队列请求；候选规范形匹配正则显式 ASCII（`[0-9]{6}`）；移除 unreachable 的 `submit_lost` 拒绝原因契约枚举与文档引用（issue #181 review）。
- [测试] 晋升 flow fixture 全量隔离进程状态：整体快照/还原 os.environ（修复 setup_env dotenv 注入与 ENABLED_MARKETS 等键跨文件泄漏）、关闭 fixture 引擎并恢复原 DatabaseManager 单例后才删除临时 DB（自检断言恢复一致）、新增 loopback socket guard 阻断可选开关之外的残余出站；移除无调用者的 `ScreeningPromotionRepository.record`（issue #181 review）。
- [新功能] 选股候选显式晋升接入自选与分析（issue #181）：内置选股已持久化运行（engine=builtin、`persisted=true`）的合格候选可经 `POST /api/v1/alphasift/screen/runs/{run_id}/promote`（action=`watchlist`/`analysis`）显式加入自选或提交现有分析任务；资格完全由服务端校验——run 存在、内置引擎、单快照会话未滚动（run `session_date` 必须等于当前有效会话日，滚动即 410 过期），请求码经规范码归一后必须命中存储候选（页面提供的行情/风险标记/元数据不作权限依据），未列出/禁用市场/空白畸形输入逐码稳定拒绝（`not_in_run`/`market_disabled`/`invalid_code`），混合畸形+合法批次不影响合法码生效；analysis 动作复用现有任务队列准入（in-flight 去重、50 上限、批量回滚）并写晋升账本 `screening_promotions`——同一晋升操作（run+action+规范码）最多产出一份报告：队列任务在跑判 `duplicate`，完成后与队列内存清空（服务重启）后重试判 `already_promoted`（指向同一报告 query_id），失败/取消且确认无报告才重放；新 run 是新的显式操作不受账本约束；凭据经新增的队列准入回调（`admission_callback`，标准调用方默认 None 行为不变）在 `_data_lock` 内、任务 ID 分配后/任何作业执行前单事务落库（accepted+duplicate 一起），写失败整批回滚零作业运行并以 503 拒绝（不吞账本缺口、不做新的队列/模型请求）；晋升与 settings/watchlist 突变共享写契约——`ConfigManager.apply_updates` 新增锁内版本 CAS（`ConfigConflictError` 单类从契约层 re-export），`ConfigManager.read_snapshot` 一次锁内捕获内容+版本+更新时间（设置 GET 与突变共用，杜绝「旧列表+新版本」配对绕过 CAS），STOCK_LIST 突变收敛为 `SystemConfigService.mutate_stock_list` 幂等合并入口（watchlist add/remove 与晋升共用：单快照读、冲突重试合并收敛、两个被接受的编辑都保留；耗尽重试 409 且成功写幸存），晋升端点注入 app 共享 `SystemConfigService`；晋升进程级临界区串行化并发同操作（快速完成的任务不再重复入队）；筛选/复算路径零写入不变；Web 选股页内置结果区加候选选择列与「加入自选/提交分析」（仅已持久化内置 run 显示；晋升进行中锁定选择控件；全选截断到单请求 50 上限并有提示；新筛选运行替换结果时清空过期选择并丢弃飞行中旧响应的反馈；per-action 结果展示含任务 ID 与首页进度链接、逐码拒绝原因）。回归：`python -m pytest tests/test_config_manager_cas.py tests/test_stock_list_mutation.py tests/test_config_write_race.py tests/test_stock_watchlist_api.py tests/test_system_config_api.py tests/test_screening_promotion_service.py tests/test_screening_promotion_api.py tests/test_screening_promotion_flow.py tests/test_analysis_integration.py tests/test_portfolio_api.py tests/test_builtin_screening_api.py tests/test_alphasift_api.py -q`（后端全绿；竞态回归为真实 uvicorn/HTTP 上 Event 注入，无 service mock/sleep）；Web `cd apps/dsa-web && npx vitest run src/pages/__tests__/StockScreeningPage.test.tsx`（28 passed）、`npm run lint`、`npm run build`；flow 集成为真实 uvicorn + 已配置 loopback 模型 + 合成行情回放（401 无副作用、真实报告入历史、完成/重启后重试零第二份、promote 与 settings 真实交错）。文档 `docs/builtin-screening.md`。
- [修复] 内置选股四点终审语义收敛（双独立复审余项）：重启复算的 `observed_at` 按 ISO8601 统一解析（不再按首行推断格式，整数秒/带小数秒 ISO 混合不再在持久化重放时丢行）；软因子覆盖在任一输入列整列缺失时计 0（如 f10 量比整列缺失时 activity/stability 无完整观测，与候选 missing_factors 一致，行级非有限/缺失行为不变）；ST/退市名称排除为必需资格检查——f14 名称缺失/空白按缺失不通过并在 exclude_st 步骤披露 `removed_missing`（不再把未知名称当作确认正常，全缺名称按 insufficient_data 披露）；供应商时钟无容差——观测严格晚于冻结评估时钟即不合格（移除原 +300s 容差，边界等于评估时钟仍合格，过期/混合会话覆盖行为不变）。回归 `python -m pytest tests/test_builtin_screening_engine.py tests/test_builtin_screening_service.py tests/test_builtin_screening_api.py tests/test_builtin_screening_contract.py tests/test_alphasift_api.py -q`（187 passed, 1 xpassed）；`mypy src data_provider api bot` 0 错误、pyright 0 错误。
- [新功能] 内置 A 股双低规则选股引擎（issue #180，策略语义 pinned 自 ZhuLinsen dual_low.yaml v1.2 / AlphaSift 9f52274，Apache-2.0 归因保留）：`SCREENING_BUILTIN_ENABLED` 显式启用（默认关闭，与外部 AlphaSift 独立），选股页引擎切换按所选引擎 gate（内置仅需自身开关，外部开关只 gate 外部操作），请求传 `engine=builtin` 且 market/strategy 目标校验在同步执行与入队前先行（422），部署未启用 cn 在任何取数/入队前 403，`max_results` 严格整数拒绝 bool/字符串；确定性管线——普通 A 股代码段白名单准入（只接受整体 6 位数字，拒绝内嵌标识符，f13 市场标志一致性校验，可转债/ETF/B股/北交债券申购剔除）、规范代码去重（矛盾重复整组排除并计数）、闭区间硬过滤（缺失/不可解析不通过）、七因子池内排名评分（类型化数值边界，无行级 suppressions）、风控与组合约束应用于全部合格队列后再截取返回 N（封顶保持完整排序前缀）、同分按规范代码稳定排序且输入行序反转不变；快照为现有 `AkshareFetcher` 东财 clist 直连（f115 真 PE(TTM) 口径与策略阈值名实一致，不使用 f9 动态口径；f124 行级供应商观测时间戳驱动时钟资格——未知/未来时钟行剔除并披露，整体不可确认时 424 拒绝而非空候选或成功；观测时点与抓取墙钟、完整会话日分开表示；相位/会话日从观测时钟经真实交易所日历判定；分页带总预算，部分/不一致分页明确报错；字段映射基于公开惯例与 akshare/仓库同端点证据，未经真实网络验证，功能默认关闭待 live 证据）；软因子缺失运行级 coverage 与候选级 missing_factors 双层披露；运行按 `run_id` 幂等持久化到 SQLite `screening_runs`（含当时生效参数与归一化输入列式 JSON，重启后零出站复算同排名同因子拆解，读回保持时区，落库失败 `persisted=false` 披露不可晋升）；同步/后台/读回三处候选严格 Pydantic 同形；已配真实 loopback 模型下两实际端点零出站验证。回归 `python -m pytest tests/test_builtin_screening_engine.py tests/test_builtin_screening_service.py tests/test_builtin_screening_api.py tests/test_builtin_screening_contract.py tests/test_alphasift_api.py`（151 passed）；`mypy`/`pyright` 改动模块零错误；Web `cd apps/dsa-web && npx vitest run && npm run lint && npm run build`。文档 `docs/builtin-screening.md`。
- [修复] 内置选股三轮契约收敛（独立复审反例全部闭合）：规范化快照单一定义（`builtin_engine.SNAPSHOT_STORE_COLUMNS`）贯穿归一化、评分与持久化——精确十进制文本伴随列、`market_flag`、行业/名称、软因子可用性与行级观测时钟全部入库并经 `restore_snapshot_frame` 还原，超精度 PE(TTM)（如 `15.000000000000000001`）+ 错误/缺失市场标志行的完整结果（含排除码、排名、计数）跨服务/数据库重启与原始运行一致；精确文本同时进入去重签名（仅精确文本不同的同码重复按矛盾整组排除，行序反转结果不变）；会话窗口资格要求观测不早于会话开盘**且观测日期等于会话日**——周六/假日/盘前抓取时钟不再把非会话观测当"前一日"数据，交易所日盘后发布仍属当日会话；评估时钟单一化（取数后冻结一次，引擎记录 `snapshot_as_of` 供 live 与复算共用，重放不再暗示另一个 now）；非有限数值在归一化边界按缺失（评分/风控/覆盖共用），覆盖改按因子输入联合可用行数计数；结果契约（`src/services/screening/contract.py`）在**存储与成功之前**验证，供应商超长文本字段（如 81 字符行业）在归一化边界截断到契约长度——超长字段不再产生把 GET /runs 打挂的 completed 行（此前 81 字符行业同步 500、后台 failed 但落库 completed、历史 500）；运行载荷补 `snapshot_observed_at`，`max_results` 按引擎分流（`engine=builtin` 严格 JSON 整数 422，engine 省略的外部路径恢复旧 lax 收敛 `"1"`→1）；东财 clist 分页强化：首页与后续页 total 正数且一致、f12 稳定标识跨页唯一（重复/重叠页不能补足 total）、总预算含最后一页处理完成后检查。新增 `src/services/screening/LICENSE`（上游同目录 Apache-2.0 副本）与根 `THIRD_PARTY_NOTICES.md`（AlphaSift 派生范围；根 `LICENSE` 保持 MIT）。回归 `python -m pytest tests/test_builtin_screening_engine.py tests/test_builtin_screening_service.py tests/test_builtin_screening_api.py tests/test_builtin_screening_contract.py tests/test_alphasift_api.py -q`（181 passed, 1 xpassed）；协调者独立反例脚本重放全部闭合；`mypy src data_provider api bot` 0 错误、pyright 0 错误。
- [修复] 内置选股二轮复审收敛：快照会话窗口资格（抓取时钟经真实交易所日历派生当前有效会话，盘中/收盘用当日、开盘前与假日回退上一已完成会话；过期会话行在规则与排名前剔除并披露，全部过期按上游数据过期 424 拒绝；重放用固定记录时钟）；`screening_runs` 时点字段各存其义（`snapshot_observed_at` 存引擎供应商观测 ISO、`snapshot_as_of` 存抓取墙钟规范 ISO，读回保持时区），重放输入补 market_flag，`BuiltinScreeningService.recompute_run` 提供唯一复算入口（矛盾市场行跨重启资格计数与排名一致）；内置结果在同步/后台/历史读回共用同一严格 Pydantic 结果模型（后台结果先验证再落账，结构损坏任务 failed 而非 succeeded 畸形结果）；东财 clist 分页超时/重试绑定剩余总预算，total 缺失与行数不符（含超出）明确报错；硬过滤阈值改用供应商原始十进制文本（超精度字面量不再被 float64 舍入改变资格），f13 市场标志数值归一化（0.0 不再误判缺失），去重签名文本列按文本比较、非有限数值按缺失归一，软因子输入列整体缺失计入 coverage 与 missing_factors；移除全部冗余 cast（协调者 CI 同环境 `mypy src data_provider api bot` 406 文件 0 错误，pyright 0）；loopback 已配模型正对照移入真实服务 E2E（sync 与 queue 实际端点零出站）；内置结果面板文案按所选引擎显示，`.env.example` 与 Web fixture 口径描述对齐 f115。回归 `python -m pytest tests/test_builtin_screening_engine.py tests/test_builtin_screening_service.py tests/test_builtin_screening_api.py tests/test_builtin_screening_contract.py tests/test_alphasift_api.py tests/test_config_registry.py tests/test_config_env_compat.py tests/test_system_config_service.py`（160 passed）；Web `npx vitest run`（1171 passed）、lint、build。

- [修复] 基本面专项按文字展示定性对比说明，兼容同一份结果里混合表格行和文字说明，避免独立生成或完整深研关联时在报告成文阶段失败。
- [改进] Windows 候选打包验收改为手动启用，日常 `main` PR 继续执行常规 CI。
- [修复] PR #190 聚合复审返修（#176/#177/#179 与托管门禁收敛）：`decode_history_cursor` 只接受服务端下发形状——严格 URL-safe Base64（重编码逐字节一致，拒收宽松解码的替代填充/多余位）+ 规范十进制整数字段（拒收浮点/前导零/加号/下划线），`record_id`/`watermark`/`issued_at` 绑定或 TTL 运算前封顶 SQLite 有符号 64 位（越界协议损坏按 400 拒绝，此前误报 500），过期与筛选漂移仍为 `snapshot_expired`、规范下发游标续页不变，注释改按真实微秒+id 决胜口径；首页日筛作用域切换原子化——`setHistoryReportDay` 在同一 set 内落新筛选并清空旧日期行/选中/页链（挂载 `?date=` 入口经 `reload:false` 复用同一原子切换且不重复首发请求），新日期请求失败不回显旧行、迟到旧请求按世代丢弃、选中报告详情独立保留；大盘复盘 Web 观测行按 `firstObservedAt` 键 presence 区分分组包与旧 #171 整包统计时钟（旧包用中性「统计观测时点」标签，显式 null 仍为分组包），双语指南去掉零均值与固定调用次数表述、明确无新闻跳过模型、下一交易日条件随证据可比性出现；桌面快照 `create_logical_snapshot` 在任何 SQLite 打开前把源完整物理组复制为私有工作副本（`TemporaryDirectory` 上下文发布前结束、外层 finally 恒清 snapshot-tmp 临时产物），备份与身份校验读同一副本——原始 main/WAL/SHM 字节零改动（过期 SHM 不被改写、缺失不补建，macOS 自动迁移/手动 CLI/Windows 恢复共用），发布按宿主选择原子不覆盖落位（POSIX `os.link`、Windows `os.rename` 拒绝已存在目标——exFAT/FAT32 无硬链接，绝不 `os.replace`），`FileExistsError` 与其他写失败如实分类，复制失败如实报 `source-copy-failed` 可重试；Windows 恢复 JS 移除冗余 legacy 工作副本与档案侧身份预读（声明文件检查与有效目标优先保留），清理确证死代码（`resolveUpdateBackupManifestPath`/`readUpdateBackupManifest`/`cleanupUpdateBackupRoot`/`normalizeBackupFileList`/`backupPath`）；CI Windows runner 修复（桌面测试改 `node --test` 原生发现并经 `DSA_TEST_PYTHON` 指向 setup-python、证据收集器显式建目录）；托管 Mypy 2.5.0 基线缺口最小澄清（`longtrack_bridge` 返回类型 `AnalysisResult`、chanlun 价格局部非 Optional 声明，零行为变更不降门禁）。回归 `python -m pytest tests/test_history_home_stability.py tests/test_desktop_db_guard.py`、真实 SQLite 四案回放（过期/缺失 SHM 字节保全、已存在输出/孤立 WAL 拒绝）；Web `cd apps/dsa-web && npx vitest run src/pages/__tests__/HomePage.test.tsx src/stores/__tests__/stockPoolStore.test.ts src/components/report/__tests__/MarketReviewReportView.test.tsx`；桌面 `cd apps/dsa-desktop && npm test`（77 用例）。
- [新功能] A 股大盘复盘补充可核验的结构化字段与受控推断（issue #177，移植 ZhuLinsen PR 2440 行为语义）：指数行情逐条携带观测时点/交易日/来源且缺失涨跌幅与观察价不折算零值；市场统计按涨跌家数组成交额组分别记录观测时钟（组内同日同盘段才发布，金额时点不背书家数）；报告新增确定性「数据核验」章节与 payload `evidence` 块，逐字段披露来源与时点，仅在证据同市场、同交易日、同盘段且时点跨度落在行情接近窗口内时给出指数/宽度分化、风格代表指数成对线索与方向感知的下一交易日条件（持平/缺价/方向未定时不给单侧默认）；模型保留一次既有调用按编号选取排序新闻（无自由文本位，失败回退原顺序）；中英正文首段只报观测计数/覆盖，Web 对畸形存档沿用旧 Markdown 或回读历史。回归 `python -m pytest tests/test_market_review_evidence.py tests/test_market_stats_packet.py`；Web `npx vitest run src/components/report/__tests__/MarketReviewReportView.test.tsx`。
- [新功能] 桌面端升级与恢复保护 SQLite 历史（issue #179，移植 ZhuLinsen PR 2695 行为语义）：bundled backend 新增只读守护入口 `--desktop-db-identity-check` 与 `--desktop-db-snapshot`（`src/services/desktop_db_guard`，URI `mode=ro` 打开不改源字节；身份按 `id` 升序全表流式 SHA-256 摘要 + 同读快照计数，能检出「数量相同但记录被替换」，已提交未 checkpoint 的 WAL 记录计入；快照用 `Connection.backup` 产出单文件逻辑库（DELETE journal、无 sidecar），唯一临时名 + 硬链接排他发布，源==输出/输出已存在/旁有无关 sidecar 一律拒绝），macOS 包内旧库迁移重写为目标身份校验先行（无论是否携带旧包文件，无效目标库或无源的孤立 WAL 都阻断可写启动；目标有效则整组跳过源库）、源库经逻辑快照原子落位目标（不再逐文件物理拼接）、包内只剩 sidecar 残片或源库损坏时阻断并保留证据、迁移成功后源目录改名归档；Windows NSIS 更新后的恢复只有一次数据库状态转换（备份库校验→逻辑快照→目标旁临时名→原子落位），已有位置的主库/边车先移入目标同卷隔离目录不删除，缺件/校验失败/快照失败/清单损坏一律保持目标原状并保留 archive；应用内更新备份与 NSIS 预安装快照发布到持久 archive 根（`.dsa-desktop-db-archive/`，NSIS 本次快照优先于旧 archive，不遮蔽），恢复消费只解除活动意图标记（consumedAt）并独立保留已验证快照与原始证据，同版本（更新未发生）的 archive 保留不删，`createWindow` 对被阻断场景不启动可写后端、加载恢复提示错误页；NSIS 手动覆盖安装新增 `customCheckAppRunning` 预安装备份（卸载器路径 `BUILD_UNINSTALLER` guard 不重复备份、backup-only 变量同样 guard 通过 makensis `-WX`，注册表 InstallLocation/UninstallString 推导旧安装路径（$INSTDIR 殿后）、有界等待旧捆绑 backend 不杀任意同名进程，`desktop_db_guard` PyInstaller onefile helper（新增 `scripts/desktop_db_guard_entry.py`，构建管线产出并放进打包资源）对旧库做逻辑快照写 staging、marker 写入经错误标志检查后原子发布到持久 archive（全程不删既有快照，`${APP_PACKAGE_NAME}` 对齐 Electron userData），快照/清单/发布失败在删除旧文件前以 `/SD IDOK` 有界中止安装，静默 all-users/HKLM 无法安全备份的覆盖 lane 在 customInit 有界拒绝）；全新安装、便携目录升级与常规重启不受影响。回归 `python -m pytest tests/test_desktop_db_guard.py tests/test_packaging_build_scripts.py`、`cd apps/dsa-desktop && npm test`。
- [修复] 桌面端恢复路径 R4 回归收敛（issue #179）：恢复意图扫描期对 markerless archive 的孤立 SQLite sidecar（WAL/SHM 无主库）直接阻断（此前 noop 跳过会让目标缺失的安装以可写后端启动到缺失的库上）；`active-intent.txt` 指针显式终结选择——已消费即无待恢复、空/非法/指向缺失或孤立即阻断，绝不回退更旧代 archive；已有且可读的目标库先于任何 archive 证据异常验证并保持权威（无关旧指针不再抢在目标身份验证前阻断），目标有效但必需 `.env` 缺失时从同一 archive 补齐后才解除活动意图（首次恢复临时失败的 retry 路径），补齐失败阻断、不消费、不生成示例 `.env`，legacy 兼容位置与持久 archive 走同一 retry 路径语义；恢复成功后 `.dsa-desktop-update-backup` 兼容位置整体保留（递归删除父目录曾连带删除嵌套 `nsis-preinstall/` 兼容 source 的真实原始库组），原始库组字节先于 guard 只读打开做字节级保留（guard 只读 URI 打开会重建易失 SHM：in-app 备份先归档 `raw/` 再做逻辑快照、legacy 兼容位置在 guard 前保留 `raw-retained-<source>` 原始证据，main/WAL 字节本就不变）；NSIS 预安装备份把原始库组字节归档移到 guard 快照之前，存在的组文件复制失败（`_dsaPreciseCopyExisting` 检查 error flag + 目标 FileExists，错误码 97）与快照/发布失败同样在删除旧文件前以 exit 3 有界中止；Windows 验收 harness 修正（scenario 2b 真正把独立 IDs 种入已有目标 B 并断言 launch/restart 后 B IDs 与 durable archive 的 raw source 字节、scenario 4 证据捕获后把受控 D 修复为有效库对使 scenario 6 可达、scenario 6 安装后清掉先前场景的 active-intent 指针使意图 singular/current 且修复重启再次断言精确行集、scenario 7 在 Wait-BackendReady 之后捕获旧 backend PID（不接受 0）、日志基线在触发 installer 前记录、deliberate restart 后三路渲染改打新实例端口、进程清理对已退出 Electron 仍按记录路径清理孤儿 backend 并用目录边界锚定比较）；三路验收 helper 深研终态改按 `event.type == "done"` 判定并在同一终态事件检查 status/report_id/真实模板正文标记（真实服务终态为 `status='partial'`，此前按 `status=='done'` 判定对真实流恒失败）；`scripts/replay-178-ordinary-cli.py` 显式注入仓库根导入路径并把子进程锚定 repo root（此前从任意 cwd 运行 `ModuleNotFoundError: src`）。回归 `cd apps/dsa-desktop && DSA_TEST_PYTHON=<venv> node --test tests/*.test.js`、`python -m pytest tests/test_desktop_db_guard.py tests/test_packaging_build_scripts.py tests/test_main_schedule_mode.py`、真实 SQLite 回放（markerless 孤立 WAL 阻断、nested nsis-preinstall source 字节保留、有效目标权威、legacy .env retry）。
- [修复] 桌面端恢复意图权威与 legacy 工作副本收敛（issue #179 R6）：恢复选择器三条真实回放反例收敛——consumed 旧指针之后发布的 pending in-app archive（backedAt 晚于消费时刻）直接以该代际收尾接管权威（应用内备份发布成功后写 active-intent 指针；无法证明更新时绝不回退，且不在迭代候选数组上 unshift，根除 for-of 迭代位置错乱死循环）；无显式指针时恰有一个未消费唯一命名 NSIS archive 即为可证明当前的意图（authoritative：证据残缺同样阻断），多个未消费属歧义 fail closed，绝不越过它恢复更旧固定槽位或兼容位置 lane，指针读取与无指针扫描互斥（显式指针在场时唯一命名候选不得凌驾或误阻断）；legacy 兼容位置改用一次性临时工作副本（legacy-guard-work-*）承载 guard 全部读（身份校验与快照源），原始目录三件字节零改动（连只读打开会重建的 SHM 也保持原样），声明文件验证先于任何保留/工作副本动作，工作副本复制失败 fail closed 阻断重试、无半成品残留，替代此前「先保留后校验 + 目录存在即跳过」（曾发布残缺 main-only 保留组并让修复后的完整组永远进不了证据）；三路验收 helper 深研终态接受 type=done/status=success（真实产品存在该终态）并要求真实模板 heading「## 五、评分表：六维加权」与样本名同时在场（纯样本名只证明回显）；Windows 验收 harness 重排——scenario 2b 改为真实注册 A2→已有独立数据 B2（先装老 A2 注册并植入 fixture、B2 不预安装直接建 data 种入并记录散列，candidate 安装后、任何 B2 可写启动前比对目标散列，A2 受控源字节在卸载前记录并与发布 archive 的 raw 对比，本场景 fixture 覆盖主库/WAL 两件、三件组语义由真实 SQLite 回放覆盖，更早 candidate 发布的独立 archive 跨场景保留）；scenario 6 在手工 in-app fixture 清单后显式发布 in-app-update 指针（仅删指针会让无指针唯一命名 finder 选中 D 的归档、遮蔽缺失/损坏 fixture）；scenario 7 新实例端口与 backend PID 一律按触发时刻之后的真实日志时间戳判定（锁定的旧 uninstaller 删除整个旧安装含日志，行数比较恒不可靠），installed exe 用 [IO.Path]::GetFullPath 字面规范路径在轮询期间测试存在性（安装期间可能尚未出现，不再提前 Resolve-Path），自动重启只认无 --type= 的 Electron 主进程，新 backend PID 必须异于旧 PID 并 health 就绪后才断言 IDs，deliberate restart 前用 Stop-TrackedProcesses 清掉已验证实例（只杀 Electron 会留下同路径 backend 构成第二个写同库实例）；深研/基本面三路调用移出 scenario 7（该实例空 profile、Agent 关闭、API 400），workflow 三路步骤改为复制候选 backend 到私有 fixture 目录（exe 目录已知，ordinary 报告真实写在 exe 旁 _internal/reports 并断言盘中决策护栏/行动窗口标记），独立 --serve-only 候选实例以 Mac runner 验证过的 fixture 环境启动（DATABASE_PATH/ENV_FILE 在 Start-Process 之前写入进程环境、探测可用端口、独立日志路径），health 后跑三路 helper，finally 恢复环境并只停本步 spawn 的进程。回归 `cd apps/dsa-desktop && DSA_TEST_PYTHON=<venv> node --test tests/*.test.js`（73 用例）、真实 SQLite 回放（consumed 指针被更晚 in-app 接管、无指针唯一命名 NSIS、工作副本修复/失败注入）、修订后三路 helper 对真实打包 Mac backend（独立 --serve-only、私有 DB/env、fixture 环回模型）硬烟测 exit 0。
- [新功能] 首页普通个股报告跨股票按日回看、稳定报告身份与快照分页（issue #176，移植 ZhuLinsen PR 2568/2821/2725 行为语义）：`save_analysis_history` 在同一 `BEGIN IMMEDIATE` 事务内经高水位表 `analysis_history_id_seq` 显式分配永不复用的报告主键（新装/升级库同路径，启动迁移把存量 `MAX(id)` 固化为种子——升级库「补建空表后先删最高再首写」不复用刚删编号；删除不回退水位），删除最高报告后旧数字链接持续 404、新报告独立身份、并发写入互异，删除清理回测/决策信号契约不变；`analysis_history` 新增 `created_at_utc`（时区可证 UTC 锚点）与 `report_day`（Asia/Shanghai 日历日）双列并与 `created_at` 取同一真实瞬时（上海宿主与洛杉矶宿主对同一 UTC 瞬时归入同一上海日），旧 naive 记录两列 NULL、按原 naive 日期回退日筛、不按迁移主机回填（时区未知由前端标注，列表项附加 `created_at_utc` 供新记录卡片按 Asia/Shanghai 渲染并标注「上海」，不受浏览器本地时区影响）；`GET /api/v1/history` 新增 `normal_only`（simple/full/brief/legacy detailed）、`report_day`（形状+日历双重严格校验，非法含数字时间戳串一律 422；旧 start/end 宽松解析不变）与自包含快照游标 `cursor`（v2：内嵌权威水位+微秒整型排序键+筛选指纹+签发时刻，续页只认游标内嵌水位，客户端不可覆写——翻页期间新写入含回填行不混入页链，边界行删除后凭边界值续页，known→旧档按同一整型键推进到底），过期与筛选漂移显式 `snapshot_expired`（TTL 30 分钟自首快照起算）、畸形游标 400、首页路径存储读失败为 500 且公共错误体固定中性文案不外发 SQLite 异常/SQL/绑定参数（诊断只进服务端日志，不伪装空列表；旧偏移保持 200 空降级）、无游标时 page 偏移在快照路径照常生效；响应附加 `watermark`/`next_cursor`/`snapshot_expired`（仅 normal_only 快照路径，旧偏移调用方为 null 且不做水位查询）/`items[].report_day`/`items[].created_at_utc`；首页快照排序用单一微秒归一键（SQL ORDER BY/游标比较/令牌同式：跨宿主同刻按真实瞬时+id 决胜、升级库秒精度/部分小数文本与全微秒同域比较无幽灵游标），旧偏移与个股栏等内部调用方保持原生 `created_at DESC, id DESC`；大盘/个股趋势/专项入口不变。Web 首页列表固定普通报告全量（去 30 天窗口）、按日筛选（`?date=`，挂载以 URL 为准不继承残留筛选）与稳定深链（`?report=<数字ID>`，已删除/不存在 ID 明确报错且自动选首项不遮盖；深链详情独立于初始列表发起，晚到用户点击凭请求世代胜出）；地址跟随当前可见报告（删除顺延/趋势抽屉切换同步 URL；带直连目标的入口清掉不匹配残留选择、入口携带值不推进地址；深链 404 不改写地址；SPA Back 到已删深链清除残留正文），个股栏按股票删除与批量删除都在决议时刻读取当前可见报告、走显式对账刷新并只在被删对象正是可见报告时清空选择与地址；存在已准入但详情在途的用户选择时删除顺延让位；异步决议的 report-only URL 补丁并入最新活跃路由（不回打用户新改的日筛参数）；用户实际翻页或首个续页在途时例行静默刷新跳过列表更新（第一页照常替换，删除等显式对账重开第一页）；过期「已自动刷新」反馈仅在重开成功后出现，失败走既有 error 态；旧记录列表项标注时区未知、新记录按 Asia/Shanghai 渲染并以本地化标签标注。详见 docs/home-history-review.md。回归 `python -m pytest tests/test_history_home_stability.py tests/test_analysis_history.py tests/test_history_news_evidence_scope.py tests/test_history_news_fallback.py`。

- [修复] 历史报告资讯按记录与证券隔离归属并守护前端请求竞态（issue #175，移植 ZhuLinsen PR 2641）：报告保存时把本次真正采用的标准化资讯证据（title/snippet/url/source/published_date/dimension/provider + 完整内容指纹 fingerprint）冻结进 `run_metadata.adopted_news`（复用 #173 记录锚点、与报告同条 INSERT 原子落库、不受 `SAVE_CONTEXT_SNAPSHOT` 影响、不持久化原始供应商载荷），冻结选择与真实提示词投影同源（`format_intel_report` 的 display_order 六维×每维前 4 条×摘要>20 字截 150；Agent 路径冻结同次回合记录里 delivered tool payload 的结构化条目并按工具入参股票归一限定当前证券——并发比较研究里他证券结果不进本报告 adopted，非 business profile 的 comprehensive 工具 payload 每维条数与 report 文本一致为 4、business 保持 3），第 5 条及非展示维度不再被误标 adopted（此前冻结全部候选与模型实际所见错位）。`GET /api/v1/history/{record_id}/news` 返回记录级 `evidence_status`（frozen/unknown）与逐条 `evidence_class`（adopted=冻结当次版本；supplement=同证券报告锚点窗内的池行新条目与后续版本，版本判定用截断前完整内容指纹——末尾不同的真更正与日期变化不被展示截断折叠，date-only 与午夜发布归一同版本、非午夜时刻不折叠；unknown=旧记录池读取），同 URL 被不同证券或同证券多次报告采用时各报告读回当次证据与版本、晚到改写单独展示不覆盖旧报告；Agent 新闻状态聚合与冻结证据消费同一份按入参股票选样的工具日志（`scope_agent_news_tool_log`）——目标证券超时、比较研究他证券成功时本报告如实 `all_failed` 零结果（此前误计他证券成功为部分失败）；共享批次查询 ID 在查询内先按证券过滤再截 limit、兜底锚定已解析记录本身（不再按 query 重选最新报告），跨证券不再串行；数字 ID 严格按主键解析不重投字符串查询（删除后同数字 legacy query 不再被误读）、ORM 加载异常脱敏报 500 不伪装 404；记录不存在/已删除返回 404（此前 200 空列表）、存储读失败返回固定脱敏 500（此前吞异常伪装空列表）、成功空保持 200 空列表——三态不再互相伪装；抓取（报告 ±6h）与发布日期窗口条件在存储查询 SQL 选择前生效（窗外行不挤占限额，报告距 now 23h、条目在报告前 2h 的合法案例不再被 now−24h 截断裁掉），legacy 直查行的发布日窗口同样在 SQL limit 之前绑定（已知过期行不挤占直查名额，未知日期按 `IS NULL OR in bounds` 保持旧行为保留），无链接文章的公开 URL 在指纹与读取映射统一规范化（内部 `no-url:` 合成去重键不作为公开链接暴露，同版本不再以重复 supplement 复发；存储去重键不变）。`save_news_intel` 的 URL UPSERT 分支区分同证券与跨证券改写：同证券内容随本次观测、查询归属跟随本次查询（脱开旧关联）；跨证券行整体重置为本次写入的连贯投影——上一证券的标题/摘要/来源/日期/查询/请求者上下文不用于补空（B 稀疏更新不再看到 A 的正文，无日期就未知），本次无查询不保留上一查询关联；部署前存量行不回填、旧展示按 unknown。旧契约保持：平铺 `items` 总数受 `limit` 约束，新增可选分组字段 `adopted_items`/`supplement_items`（仅 frozen 记录）保持完整分类内容。Web `ReportNews` 外层按 recordId keyed 渲染内面板：切换报告 A→B 即重挂（载荷/世代/身份一体重置，无渲染期状态突变），卸载面板的在途回调不再写状态，A 的晚到成功/错误/结束都不得改写 B 状态或提前结束 B loading，同记录连续刷新按世代取最新响应；资讯条目按 adopted/supplement 分组展示、旧记录显示「归属未知」标记、文案与 API 归类同义不重复提示。触及的 I/O 模型（NewsIntelItem/NewsIntelResponse/AdoptedNewsItem）按三层防御补 `strict+frozen+validate_assignment`。回归 `python -m pytest tests/test_history_news_evidence_scope.py tests/test_pipeline_news_input_status.py tests/test_history_news_fallback.py tests/test_report_run_metadata_readback.py tests/test_news_intel.py tests/test_agent_search_tools_outcome.py`；Web `cd apps/dsa-web && npx vitest run src/components/report/__tests__/ReportNews.test.tsx`。
- [修复] Agent 工具终态与实际结果一致（issue #174，移植 ZhuLinsen PR 2535）：`ToolRegistry` 新增共享结果终态判定 `classify_tool_result`（顶层 `error`/`success: false`/失败 `status` 为失败、生产者显式 `partial` 与 `get_portfolio_snapshot` 主数据+失败可选块为部分成功、空列表/零行仍成功），`runner._execute_tools` 正常返回路径按生产者契约定终态（此前一律标成功），`tool_start`/`tool_done` 事件与 `tool_calls_log` 增补 `call_id` 与 `status`（success/partial/failed/timeout/cancelled），失败事件携带脱敏稳定 `message`；Python 3.11 下 `concurrent.futures.TimeoutError` 与内建 `TimeoutError` 同类导致取消被误报为工具超时的缺陷修正——取消/预算停止经 `ResearchStopped` 显式分支处理，单工具与并行批次的每个已开始调用在离开前各得恰好一个终态（用户取消→`cancelled`/「用户已取消本次研究」，预算→`timeout`/「报告总时间预算已用完」），迟到完成不再被等待也不得成为证据，run 在位时单工具等待统一走 `wait_for` 轮询与并行批次一致；`ResearchRun.retain`/`retained_tool_facts` 与深研覆盖校验 `_extract_called_tools` 改用同一失败谓词（失败调用不计入层级工具组覆盖、部分成功只保留通过既有校验的字段，`supply_chain_executor` 等按日志 `success` 采纳的下游自动一致）；问股与缠论/郑希/供应链四个执行器把用户可见工具终态摘要（工具名/调用标识/终态/时长/脱敏原因，经 sanitize 防御性清洗，只保留最近 50 条）挂到持久化 assistant 消息新列 `conversation_messages.steps_summary`（幂等 best-effort ADD COLUMN，旧消息 NULL 不回填、模型上下文不读取），`GET /chat/sessions/{id}` 读回返回该摘要、旧消息与无效摘要优雅缺省；前端 `agentChatStore` 恢复会话时把摘要投影为实时步骤形状，四个会话页与深研/排雷/供应链三个报告页经共享 `toolStepStatus` 助手统一「完成/部分成功/失败/超时/已取消」文案与状态样式（新增 warning 样式），旧事件只有 `success` 布尔时按原行为回退。两轮独立复审返修（同工单）：公共终态文案改为固定安全短语+snake_case 白名单类别码（`工具执行失败（provider_error）`/`工具执行超时`），异常串与生产者自由错误文本（含 api_key、原始输入）不再进入 SSE、恢复摘要与非结构化异常的模型侧 outbound tool message（`ToolNotFoundError` 本地协议答复保留供纠错，scope guard 与生产者结构化契约形状不变）；并行批次中 future 自身抛 `ResearchStopped` 的触发调用也补发恰好一个取消终态；证据采纳以生效派发截止时间为条件（守卫住在 `ResearchRun.retain` 本体）——工具等待超时后迟到的合格结果不再进入事实/证据并流入冻结报告，按时成功证据与无关 registry 调用方不受影响；`search_comprehensive_intel` 生产者按已核验维度成败发布顶层 `ok`/`partial`/`failed`（全败不再伪装成功满足层级覆盖，合法空维度计成功，#173 reducer 按维度聚合兼容）；runner 下一步 thinking 文案按共享终态如实措辞（失败/超时不再宣称「已完成」）；legacy `_summarize_collected_data` 与深研汇总走同一失败分类器；`get_capital_flow` Choice 路径顶层块状态按实际窗口成败分类（三窗全败如实 `failed`，真实 partial 含合法 0.0 保持）；两处复审收尾：`ResearchStopped` 自带结构化 `stop_reason`（专项独立作用域内 current_research 已清除，父取消经 parent_check 抛出的终态标注改由异常自带原因驱动——取消不再误标 timeout，缺省保持既有 report_budget 兼容），恢复链路补 `display_name` 透传（PersistedToolStep/toProgressSteps，旧摘要缺省回退 raw 工具名不变）；恢复摘要携带端点本地化 `display_name`，四个会话页终态明细行显示显式动词文本（完成/部分成功/失败/超时/已取消 + 时长 + 安全原因），旧记录按 success 布尔回退渲染。回归 `python -m pytest tests/test_agent_executor.py tests/test_agent_chat_api.py tests/test_deep_research_execution.py tests/test_agent_search_tools_outcome.py tests/test_capital_flow_and_config.py tests/test_data_tools_get_capital_flow.py`；Web `cd apps/dsa-web && npm test -- src/pages/__tests__/ChatPage.test.tsx src/stores/__tests__/agentChatStore.test.ts src/utils/__tests__/toolStepStatus.test.ts`。
- [修复] 报告输入状态按次运行/每只证券固化，区分新闻检索失败、成功零命中、部分源失败、全部失败与检索不可用（issue #173，移植 ZhuLinsen PR 2820）：新增 `analysis_history.run_metadata`（version 1 JSON，幂等 best-effort ADD COLUMN 兼容旧库、旧记录 NULL 不回填），普通与 Agent 管线在保存报告时写入新闻检索结果状态与已采用行情字段溯源。状态以 `SearchResponse` 新增的有界供应商尝试证据 `attempts` + 稳定错误类别 `error_category` 聚合——执行过的尝试全部失败才 `all_failed`、真失败与成功（空或保留数据）并存即部分失败、全部成功看合计命中，与 fallback 覆盖顺序无关；直连搜索的提前返回、缓存写入与全部最终返回都在挂载证据之后（缓存命中回放与直查同形），Agent 工具把证据原样转发、reducer 不再只按选中响应合成单条（失败主源+合法空/命中在 Agent 与普通报告同为部分失败），兜底伪渠道名（Filtered/None/SearchCache）不作真实渠道呈现，失败披露从实际失败的尝试派生（维度名(渠道名)，通知/诊断/重建 Markdown/Web 正反序一致、无悬空空标签）；聚合状态在模型提示词中始终呈现（正文非空时附加于舆情段末尾，无正文时按状态替换笼统文案、legacy 调用保持原文案）；搜索侧诊断记录在进入 run_diagnostics 前把错误归一为稳定类别或本地安全短语（appid/token 原始字符串不进诊断快照与 run-flow 事件）；run_metadata 读回对 attempts 非列表归一为空列表、嵌套条目只保留批准投影键（详情/诊断/Markdown 三面同一优雅读回、不记录无效值）；Zhipu MCP 校验通过的空载荷按成功空结果处理（修复前 `success=bool(results)` 误判失败），MiniMax 全畸形行仍是 `invalid_response` 失败；Agent 搜索工具 handler 对成功与失败维度都输出结构化证据（success/provider/results_count/error_category），失败维度不再静默丢弃；溯源从实际采纳进报告上下文的投影 payload 构建（普通 `enhanced["realtime"]`、Agent `agent_quote_dict`），被 #169 拒绝/剥离的字段不声称，逐字段来源/观测时间/采纳方式含实际采纳的 `change_pct`/`change_60d`，主源全失败、主次源分填不同字段、观测时点不同、时间未知四类如实呈现；重建 Markdown 新增「行情采纳」行、Web 报告页新增溯源紧凑披露（同源同时点字段折叠分组、补充采纳单独标注、未知时间如实、接管前缀披露，只列有用字段）。错误在持久化/公开路径只存允许集合内的稳定类别码（`normalize_error_category`：与 `SourceReadError` reason_code 同源 + `http_NNN`，自由文本折叠 `provider_error`），供应商原始字符串（appid/token/key）不进元数据、历史 API、提示词、工具输出、诊断或报告输入；情报文案失败行按类别短语披露（≠ 零命中「未命中相关结果」），模型不得把缺失新闻推断为无风险/无利好。元数据独立于 `SAVE_CONTEXT_SNAPSHOT` 持久化、完整快照继续关闭；历史详情/运行诊断/在用通知/重建 Markdown（进程重启后 `/history/{id}/markdown`）经同一容错归一入口消费（无效存储计数按 0 fallback 不抛错、不记录验证输入），通知与重建 Markdown 渲染同一份真实状态；Web 报告页资讯区上方按同一元数据渲染新闻输入状态行（全源失败/零命中/部分失败/不可用视觉可区分，成功有结果与旧记录不渲染）；后补资讯文章归属归报告资讯工单（#175），共享记录锚点见 `docs/report-input-status.md`。三次复审：行情采纳与 Web 溯源的观测时间按**存储时钟**显示并显式标注时区（有偏移值显示 `UTC`/`UTC±HH:MM` 原偏移、缺时区旧值保留原时钟标注「时区未知」、缺失或畸形值保持「观测时间未知」），两个渲染入口（`_short_observed_time`/`render_adopted_quote_provenance_text` 与 Web `ReportQuoteProvenance`）不再截掉偏移把 UTC 时刻误读为本地数据时间；元数据/数据库/供应商/通知/历史图表契约不变，不做本地换算、不新增 schema；同轮复审收敛两入口共用的最小 ISO 子集（`YYYY-MM-DD[T ]HH:MM[:SS[.小数]][Z|±HH:MM]`，偏移限 ≤23:59、拒绝 0000 年与 date-only），形状合法但日历/时刻非法（02-30、25:99:99、偏移 `+00:60`）在 Python/TS 两侧一致拒绝为「观测时间未知」，偏移不再被 datetime 归一化成另一时区；Web 溯源字段标签表与历史 API 深度驼峰化后的动态 fields 键对齐（同一 `toCamelCase` 转一次，修复 `changePct`/`circMv` 等键名直出，未知扩展键保持原样可见）。回归 `python -m pytest tests/test_report_input_status.py tests/test_report_run_metadata_readback.py tests/test_pipeline_news_input_status.py tests/test_notification_news_status.py tests/test_search_provider_outcome_wire.py tests/test_agent_search_tools_outcome.py tests/test_search_news_cache_attempts.py`；Web `cd apps/dsa-web && npx vitest run src/components/report/__tests__/ReportQuoteProvenance.test.tsx`。
- [修复] 个股报告最终分数与用户可见解释一致（PR #189）：`_parse_response` 在再锚定后把旧 prompt 形状的行首算式摘要（`score = 50 ±… = N → 区间钳至M。` 及英文 `Score = … → clamped to M`、无箭头确定算式）投影为算式后的定性正文，prompt 不再要求模型在 `analysis_summary` 发布算式（`sentiment_score` 字段照常输出）；历史列表/详情、Markdown 摘要 fallback（无 `core_conclusion.one_sentence` 的老行）与完成任务恢复（`api/v1/endpoints/analysis.py`）按 `dashboard._reanchor_log` 审计在内存中做同一投影，SQLite 行与 `raw_result` 审计 blob 不改写；无审计/形状不符的历史摘要原样保留，钳制段必须以钳制动词+数字并止于句读，其后正文逐字保留。回归 `python -m pytest tests/test_pr189_score_summary_consistency.py`。
- [修复] 再锚定因子提取补回标量 MA 信号（PR #189）：`extract_reanchor_inputs` 对 `dashboard.data_perspective.trend_status.is_bullish` 标量布尔的 dict-only 读取把权重最大（±30）的 MA 项静默丢弃；`resolve_ma_alignment_signal`（icontract Layer 2 契约）按标量与 `ma_alignment` 规范标注词（结构分隔符切一刀，词表小而聚焦）联合判定资格——`true` 无偏空/中性矛盾 → +30，`false` 且偏空标注带肯定性 MA 证据（`空头排列：MA5…`/`bearish: …` 或裸规范词；括号限定语 `空头排列（尚未确认）` 不算）→ -30，无偏空佐证的 `false`（另一生产方对任何"非多头"写 false）、与偏空或显式中性（缠绕/横盘/sideways）矛盾的 `true`、未知 → 中性不加不减，权重与其余因子语义不变；同一捕获输入再生成时真实 688981 的分数从 60 变为 10（50-30+20-20-10），已存档行的存储分数保持不变、不做迁移。契约纳入 Type-Safety 工作流清单。回归 `python -m pytest tests/test_score_reanchor.py tests/test_score_reanchor_contract.py`。
- [修复] 存档报告 UI 另两处陈旧摘要副本按同一审计投影（PR #189）：`investment_conclusion.rationale` 由 `_generate_rationale` 以 `分析摘要: {analysis_summary[:100]}...` 复制旧摘要、100 字截断发生在钳制段之前（算式正则无法安全识别该衍生字段），历史详情与完成任务恢复读回时按审计日志 + 与历史同源的完整持久化摘要构造 producer 位置（首段/整条）的精确原文摘录、仅在完全相等时拼接为投影后摘要的同一衍生格式（共享 `summary_excerpt`），摘录仅由旧算式组成时删除摘录段与其分隔符，rationale 其余文字与 Bayesian/认知差等其他键不动；任务恢复的字符串存储形状保持（无变更逐字返回、有变更才重序列化）；`DecisionSignalRecord.reason` 是 extractor 复制的旧摘要全文，`source_type=analysis` + `source_report_id` 关联的信号在列表/详情/latest 与 create/状态变更响应的共享序列化出口按来源报告审计投影（规范化仅用于复制匹配与输出 redact，投影源与历史同源），reason 以旧算式 head 开头才圈定候选（现代正常信号零额外查询）、每个 distinct 报告一次查询，独立撰写 reason、缺失报告/审计与存储 signal 行原样保留（投影不回写），算式-only 摘要投影为空显示文本。回归 `python -m pytest tests/test_pr189_stale_copy_readback.py`。
- [修复] 大盘护栏与最终动作在文案、徽章、分数、读回信号与回测执行间保持一致（issue #172）：护栏触发的报告顶层分数、dashboard 分数与历史读回投影为同一权威有限封顶分（显式 0 保留，非有限分数不再崩溃分析或伪装默认值），软化建议即时改写 action/action_label 为 watch，罗盘合法进一步降级（含 sell）不受影响，卖出场景的持仓者建议/仓位建议仅在护栏证据存在时按事实动作对齐；报告可见徽章、action/action_label 发射字段、决策信号提取与回测共用同一条动作归一链路——明确否定建议压过期正向 action、最终保守 action 压过期正向建议、双正向保留显式档位，`avoid`/`alert` 按本地化标签展示不暗示卖出；回测执行覆盖仅限护栏证据+最终存储动作，或真实否定买入（英文否定证据含 avoid+冠词+buy 词项，与显式中文「不建议买入/避免买入」，按句读切分子句后无独立肯定动作子句 buy/add/hold/sell/reduce——`Buy at 10, avoid overpaying.`/`回避追高，建议分批买入` 保持既有 up/long，`Do not buy; sell the existing position.` 保持 down/cash、`Do not buy more. Hold the existing position.` 保持 not_down/long、`Do not buy above 11. Buy at 10.` 保持 up/long、`Avoid a strong buy; keep exposure low.` 执行 non-buy），其余遗留散文、纯 watch/hold 措辞、推迟/条件句与无存储动作旧行保持文本语义（watch/wait 子句不豁免覆盖，`Not a strong buy. Wait for confirmation.` 执行 non-buy），已完成回测行不回改；回测结构化动作测试并入既有基类（基线与场景各收集一次，消除 44 条重复执行）。回归 `python -m pytest tests/test_backtest_service.py tests/test_backtest_engine.py tests/test_decision_action.py tests/test_guardrail_report_consistency.py`。
- [修复] A 股大盘统计逐字段披露与观测日契约（issue #171）：四个 A 股统计源（AkShare 东财/新浪、Efinance、Tushare 快照/rt_k、TickFlow 标的池）共享同一逐字段可用性契约——价格资格与成交额资格相互独立，停牌零成交行不计家数、真实零保留，全字段缺失整包不可用返回 None 继续既有有界兜底，部分有效保持部分统计且不跨源拼接；观测日/观测时点仅取自真正贡献的行（逐行证据取显式列合格值，缺失/不可核实时回退该行 aware 派生日或 venue 已知完整 trade_time，宿主 naive 展示时刻不作日期证据），缺失保持未知、不回填宿主报告时间；贡献行交易日互相矛盾（陈旧行混当日行，正反序同判）的统计包在源端整包放弃，manager 自动尝试下一数据源——混合计数不再以「未知观测日」冒充当日宽度产生「上涨家数占比 100%」类强告警，每个实际贡献行只产生一次时间观测；复盘 Prompt/模板/报告对缺失字段逐项披露并注明源端观测日与观测时点，已知昨日观测保留展示但不作今日宽度/涨跌停评分（观测日未知视为可用，真正无日期列的源兼容不变），结构化 payload 观测元数据显式可空、Web 渲染兼容旧 payload。回归 `python -m pytest tests/test_market_stats_packet.py tests/test_market_strategy.py tests/test_market_light_alerts.py tests/test_tickflow_fetcher.py`。
- [修复] 历史行情与报告统一零值/缺失/无定义语义（issue #170）：无效收盘价（None/0/±inf）整根 K 线剔除，无效量/额按缺失处理、行与价格保留；量比要求前 5 日完整有效基线，零均量/缺样本/当日量缺失一律无量比，不再 1.0 占位或产出 inf，真零量对正基线仍为 0；趋势分析新增「量能不可核实」状态（量维度不可核实时量比 null、不显示「量能正常」、不按量能加分），量能方向必须来自合格价格（前收非正/非有限不再崩溃或输出伪方向判词）；盘中 overlay 与 Agent 实时 bar 对缺失量保持缺失（不再伪造 0 产生「缩量洗盘」有利判词），真零停牌保留 0 语义，报价量缺失时保留同日存量行里合格的量（收盘后完整日量不被 NaN 抹掉）、存量不合格置缺失不前向携带坏值，被替换的当日行不残留历史行的陈旧量比，已保存历史序列不被改动，量能分析五日趋势百分比溢出为不可核实（不再 inf 标「放量」，真零 -100% 保留）；放量突破、量价相关与五日趋势要求完整有效样本、不伪造背离；导出与读回把非有限指标输出为 null；量/价变化比走共享公式——有限输入的结果必须有限或缺失（溢出返回缺失不再流入存储与展示，icontract 结果契约 + 契约测试纳入 CI 工作流）。回归 `python -m pytest tests/test_issue170_fetcher_volume_semantics.py tests/test_issue170_storage_volume_semantics.py tests/test_issue170_trend_volume_semantics.py tests/test_issue170_overlay_missing_volume.py tests/test_issue170_tool_export_semantics.py tests/test_data_processing_contract.py`。
- [修复] 腾讯日线对科创板（688/689）返回的成交量单位是「股」而非「手」，此前统一乘以 100 导致科创板 `volume` 偏大 100 倍，现按号段区分换算（issue #169，移植 ZhuLinsen PR 2360）：`data_provider.tencent_fetcher._is_star_market` 接受 `sh688111`/`688111`/`688111.SH` 三种形态，`_lots_to_shares` 按号段区分，无 symbol 的旧调用保持手转股。已入库的科创板历史行按修复前口径可能放大 100 倍，不盲目重标：管线对 `TencentFetcher` 科实行用成交额与日内价格区间核实单位，无法证实的不参与量比指标（主板存量本就是手×100 入库，不受影响）。回归 `python -m pytest tests/test_tencent_fetcher.py`。
- [修复] 腾讯实时量口径与行情时点核对，消除 A 股报告虚假放量（issue #169）：实时成交量只在证据可证时归一（成交额×日内价格区间/换手率推算唯一落界），无法证实或矛盾返回缺失、显式零保留 0，不再无佐证兜底 100x；历史日线量按来源归一（东财手×100、已知股来源直读、其余按金额核实），科创板存量行防 100 倍重标；报价必须通过严格当日 session 准入（可解析 provider_timestamp、当前 session、开盘后、不超前时钟、收盘后仅接受收盘时刻报价）才可覆盖当日 bar 或广告供应商量比，被拒量比的补充记录在消费副本剔除；manager 在补源判据与合并采纳之前按同一准入投影量比——未准入的腾讯量比按缺失处理，不再过早停止补源、不把未准入量比合并进锚 quote，后续源合格量比可被采纳（副本隔离：fetcher 持有的原 quote 不被改写，锚点价格与其余事实保留）；分析视角载荷（实时行情工具与 Agent 管线 realtime_quote/realtime 两个键）共用一次投影：未准入报价的原始量/额在载荷中标记不可用（价格、交叉验证与溯源保留），realtime 键复用已投影 payload 副本、不在收盘边界做第二次独立时钟投影；analyze_trend 实时 bar 合并与主管线共用同一市场本地时钟与准入/单位规则（宿主时区不再把上一交易日库误判为已入库、不再把今日盘中报价盖成宿主日期），量缺失不伪造零，`dataSource` 别名列与金额证据同样参与单位核实。回归 `python -m pytest tests/test_realtime_types.py tests/test_manager_volume_ratio_admission.py tests/test_agent_quote_volume_projection.py tests/test_pipeline_realtime_indicators.py tests/test_analyze_trend_realtime.py tests/test_trading_calendar.py`。
- [修复] Yahoo/Pytdx 日线截止日窗口（issue #168，移植 ZhuLinsen PR 2627/2623 的 date-window hunk）：新增共享 `resolve_daily_end_bound` 把闭区间 `end_date` 夹到最近已完成交易日——经严格 `recent_completed_trading_sessions` 市场本地时区解析（与宿主机时区无关；收盘前上一交易日、收盘后当日、休市日回落），严格日历不可用/超范围时保守压到市场本地昨日自然日（无法验证今日 session 完成即拒绝当日 bar），历史 `end_date` 不受影响；YfinanceFetcher 以上限 +1 天适配 yfinance 排除式 `end` 并在本地按日历日夹取窗口上限（兼容 DatetimeIndex、可解析日期字符串索引与旧版扁平 `Date` 列，coercion 隔离单个坏值——坏值行随窗口外行剔除且不使整帧放弃过滤，数字/全坏值形态原样放行），PytdxFetcher 改按自然日闭区间比较（当日 15:00 bar 不再被零点字符串比较丢掉），可解析缺失行（None→NaT）按既有基线过滤、保留有效 bar，完全畸形值仍由 `to_datetime` 抛错走既有换源；单日窗口与正常历史 loader（`load_history_df` 的 fresh 取数与真实 SQLite 缓存命中，含 distinct future row 不进入结果）取得同一根已完成日线；盘中（北京 15:00 收盘前）两条路径行为不变、不返回当日未完成 bar，上游 HK/US 盘中守卫（pipeline/alert_indicators）不在本批。回归 `python -m pytest tests/test_daily_end_window.py tests/test_history_loader.py`。
- [修复] efinance 空快照不再成为成功缓存（issue #167，移植 ZhuLinsen PR 2636 的空缓存 hunk）：`get_realtime_quote`、ETF 委托 `_get_etf_realtime_quote` 与 `get_market_stats` 的缓存命中条件补「数据非空」，供应商返回 None/空 DataFrame 时经 `circuit_breaker.record_inconclusive` 中性结算（半开探测退回 OPEN 重新冷却、CLOSED 下空操作，不记成败）、不写 A 股/ETF 共享缓存并按既有降级返回 None，TTL 内空→有效可重新取数，股票行情与大盘统计跨调用方共享恢复；`financial_refresh` 强刷绕过、空强刷保留先前有效缓存、600s max age、代理与限速策略、超时取消及 manager 兜底次序不变，`get_market_stats` 不预留该熔断器；部分/全无效行的统计校验归 issue #171。回归 `python -m pytest tests/test_efinance_main_indices.py`。
- [修复] A 股代码路由（issue #166，移植 ZhuLinsen PR 2840 及 PR 2624/2623 的路由 hunk）：YfinanceFetcher 沪市前缀补 `605xxx`/`689xxx`（此前裸代码落默认深市分支，该源取不到日线）、TushareFetcher 与 BaostockFetcher 沪市前缀补 `689xxx`、PytdxFetcher 裸代码市场判定补上交所 ETF `51/52/56/58`；PR 2623 的 Pytdx end-date 修复归 issue #168。回归 `python -m pytest tests/test_a_share_fetcher_code_conversion.py`。
- [修复] 大盘复盘涨跌停按所属板块计算科创板 CDR（issue #166，移植 ZhuLinsen PR 2841）：`data_provider.base.is_kc_cy_stock` 计入 `689xxx`，AkShare/Efinance/Tushare 复盘统计与 TickFlow 涨跌停比例将其从主板 ±10% 修正为科创板 ±20%。回归 `python -m pytest tests/test_star_cdr_price_limit.py`。

- [修复] 财务与板块专项文件预占的占用探测改用 strict 读取（issue #159 边界缺口返修）：历史读取保持吞错返回 None 的既有契约不变，仅两处 `_claim_report_file` guard 经 keyword-only `strict=True` 区分「无记录」与「查库失败/会话不可用」——后者清理本请求预占后中止（窄安全异常消息不含 SQL/路径、底层异常保留为 cause），不再把仅剩记录的旧 ID 当空闲抢占（旧链接在 INSERT 唯一键拒绝前的写入窗口会短暂看到新正文）；#159 测试以真实隔离 SQLite 定向 SELECT 失败的参数化用例替换 fake 探测替身，板块保存失败经真实 INSERT RAISE(ABORT) 触发器验证，财务/板块两 HTTP 入口既有失败契约与 #125 联动历史测试不变。
- [改进] Windows 与 macOS 桌面后端打包共用同一份 PyInstaller 隐藏导入清单：新增 `scripts/pyinstaller-hidden-imports.txt`（41 项，每行一个模块名，`#` 为注释），`scripts/build-backend.ps1` 与 `scripts/build-backend-macos.sh` 按脚本自身位置读取并各自生成 `--hidden-import=` 参数，清单缺失或为空时明确失败；PyInstaller 其余参数、资产收集、打包探针、签名与发布流程不变（#158）。
- [测试] 新增 `tests/test_deep_research_source_preflight.py`（#160）：真实深研 SSE 入口下复用既有分层替身夹具验证行情来源顺序与 iFinD 日线候选/兜底的采纳与派发分离、报告落库来源/口径/截止日（含 `/reports/{id}/dims` 持久化维度与终态一致性）与冷暖日缓存身份（暖命中零新增派发），iFinD 传输按请求窗口合成完整同源会话并断言一次换取与 CPS=6/1 同窗口；兜底场景经 `provider_runs` 结构化诊断锁定 iFinD 缺交易日整窗拒绝及 `fallback_to`；逐域名 wire/代理结论仍由既有离线分层用例承接。
- [文档] 深研文档新增「行情来源与东财出站离线预检（issue #160）」一节：干净 checkout 复跑命令（端点场景与既有分层模块分开列出）、可选回环测试隔离说明、两个参数化场景的证据契约与 #92 真实执行步骤及结果表模板（真实供应商冷暖采样按授权后回填）。
- [文档] 仓库速览新增普通 PDF 与模型渠道凭据两条定位指针，含 API 入口和可直接运行的定向回归命令（#148）。
- [修复] PR 审查提示按当前工作流实际覆盖描述 CI 检查，仅采纳匹配受检提交与检查身份的可信快照证据，无证据或证据不匹配时显示未知，不再宣称 ci_gate.sh 未纳入 CI 或推断 Flake8 通过（#146）。
- [改进] 深度投研优先展示已有研究，页面把章节范围收进「数据说明」。新报告正文和 PDF 省略空指标、占位评级与重复提示，保留实际取数来源和影响结论的限制。
- [修复] iFinD HTTP 刷新凭据失效按鉴权失败记录，资金流日志区分 HTTP 鉴权拒绝与 MCP 金额单位冲突，保留已有兜底和单位校验。

- [改进] 常规分析内嵌长线的评分回填与报告展示在同一次分析内复用同一份产业链基础取数，LLM 基础推断成功且各展示字段完整、内容有意义（无 null/空白/占位空心项）时由两次降为一次；取数失败、解析为空、字段不完整或内容空心时展示仍按原路径取数恢复，结构化评分输入优先级、Serenity 缓存链接与独立占位补查行为不变（#139）。
- [修复] 政策排雷与产业链报告共用浏览器事件流解码，超时后保留错误提示，主动取消回到空闲（#133）。
- [修复] `scripts/deploy-all.sh` 验证阶段改为由同一组检查驱动终端输出、Markdown 报告与退出码（#135）：八项必检（首页、API 文档、两处健康入口、任务列表、模型配置、告警规则、策略技能）显式区分 curl 退出码、HTTP 状态与 JSON 字段形状，模型配置按现行 `models` 列表校验且合法空列表有效，开启管理员认证时未授权请求记为鉴权失败；必检失败后仍完成其余检查并完整写出报告再退出 1，全部通过退出 0，不再出现首页 503 时提前退出无报告或固定误报 9/9。历史列表与当月统计两个可选请求在超时或载荷不可用时分别记为跳过，当月统计改用 `start_date` + API 上限内的 `limit=100` 并只输出汇总；Scheduler 进程与日志仅作观测，缺少证据记为未知且不声称调度健康。移除未使用的重复报告模板与 `grep -P` 依赖，调用方式、报告文件名与 `DEPLOY_BASE_URL` 配置不变。新增 `tests/test_deploy_all_verification.py` 在隔离临时目录用桩替换 Git / npm / pip / curl / pgrep / nohup / date 运行真实脚本，覆盖全通过、503、超时、鉴权拒绝、JSON 错误或缺字段、两个可选请求各自失败、Scheduler 缺席 / 有 PID 无日志 / 无下次时间，并核对退出码、报告完整性与终端一致性；`docs/DEPLOY.md` 与 `docs/DEPLOY_EN.md` 补充必检、可选与观测的区别。
- [chore] 移除已退役搜索实现：删除 Bocha、Brave、SerpAPI、Anspire Search、SearXNG 五个适配器、`html_scrape_news` 公开网页搜索回退模块，以及仅 SerpAPI 使用的 `google-search-results` 依赖。`SearchService` 保留原位置参数、关键字参数、默认值与旧环境变量兼容读取；MiniMax / 智谱套餐搜索、网页正文阅读（`fetch_url_content`）、知识库 URL 导入与 Anspire 大模型网关不变，旧渠道保持零出站。
- [文档] 纠正现行首页及翻译版、双语部署指南、客户端快速上手、设置帮助、套餐搜索专题、政策排雷指引与配置示例中把已退役搜索渠道或 Anspire 网关写成可用搜索的说明；政策排雷公告检索的不可用提示、工具描述与设置页套餐搜索字段说明改为只指向套餐搜索。
- [测试] 新增 `tests/test_search_retired_channels.py`：从正常搜索入口离线覆盖默认 MiniMax、明确选择智谱、智谱缺少凭据、仅遗留 Key，以及套餐失败、空结果与遗留参数并存时旧渠道零出站（复用 `offline_egress_guard`），并覆盖政策排雷公告工具经套餐返回原文地址与不可用时「待核验」；旧适配器专属测试随实现退役，`ANSPIRE_API_KEYS` 兼容读取回归改名 `tests/test_anspire_key_config.py`。
- [chore] 删除供应链数据包内无生产调用的旧概念板块取数与公开双源校验判定层（#134）：`data_provider/supply_chain/concept_board.py`、`cross_source.py` 及其专属测试与契约用例一并删除，旧双源校验方案文档标为历史（该能力自 #45 起退役，两个模块已无包导出、生产导入、打包输入或现行文档引用）。个股最新概念归属仍只由 `get_stock_info` 的 `concept_membership`（iFinD）提供；新增经真实工具注册表执行 `get_stock_info` 的离线出站用例，覆盖 iFinD 成功、证券不匹配缺口、供应商错误与未配置可用服务，旧公开概念探针零出站。共享财务核验器、概念路由、板块东财整报兜底、市场板块排行与 AlphaSift 行情调用未改动。回滚只需还原这两个未被调用的模块及其测试，不得回到 #45 之前会重新启用公开探针的版本，回滚后复验零出站用例。
- [测试] backend-gate 拆分提速：CI 离线 pytest 按 `scripts/pytest_shards.py` 分四片并行（热点历史权重 + 用例数估计，文件内顺序保持，标记过滤仍仅 setup.cfg 一处），`backend-gate` 汇总 job 显式校验确定性检查与四片全 success，Docker 与分片并行、原 smoke 不变；六个曾真实出站的财务/评分/回测/供应链用例补确定性 fixture 并挂 opt-in 出站守卫，conftest 启用 litellm 随包价格快照消除收集期出站。
- [测试] 默认 pytest 门禁排除 `non_a_share` 标记的专属港/美股、加密货币数据获取用例（仅部署 A 股）：setup.cfg 默认与 `ci_gate.sh`、`network-smoke.yml` 同策略，BTC 真实联网用例补标 `network`，`scripts/test.sh` dry-run/all 收敛为仅 A 股（hk/us/mixed 保持 opt-in）。
- [修复] 完整个股深研取消或专项超时后，等待在途取数结束再释放同股门禁。部分报告标明未启动的专项，财务复用按合格估值观测日核对旧档。
- [改进] 左侧导航将「深度投研」移到「首页」下方，并隐藏「选股」「用量」「设置」。已有页面地址仍可访问，首页在基础配置缺失时继续提供「去配置」入口。
- [修复] PR #126 独立复审修正：Web 共享固定版本入口在跨模块导航与页面懒加载窗口下不再把用户拉回旧模块（意图开始捕获浏览器路由、完成时同步核对，卸载作废序号，生成回调同一守卫）；深研取消/预算后不再派发新出站（#123）——财务 stage-0 后的年报/季报实际派发入口、年报 Choice 回退（含 pre_listing）与 iFinD 适配器各期次/MCP 补缺的派发边界核对父取消（`ResearchStopped` 穿透不当供应商失败重试，本地截止耗尽按超时、不伪装取消），板块 `ReportBudget` 经 scope 读取父取消在每次派发边界核对、外层收紧按实际剩余窗口重算取数/收尾与耗尽文案（窄窗口仍有真实取数机会，不再谎报配置总预算）；财务同日复用候选核对本轮已知估值观测（观测点冲突或缺少已知证据的候选跳过、继续检查其余合格候选，独立入口原条件不变）；PDF 站点基地址严格校验（空主机名/非法端口/query/fragment 不作基地址）且含专项链接的报告按基地址纪元命名、补配置或换址后惰性重导（三条链接 annotation 随新站，重导失败可重试），无链接历史报告不重导；基本面原子占位查库失败路径关闭描述符并清理预占文件（失败路径与财务/板块契约一致），三专项重复的正文读取契约收敛单处实现；新增真实编排回归（生产联动调用点、部分报告冻结保留）与跨模块导航/懒加载窗口路由测试。
- [修复] 三专项联动的定点复审修正（#125）：固定版本 404 清掉过时正文（旧固定版本的 Markdown/下载入口不再残留，提示与「已回到模块默认视图」一致），服务器/网络故障仍保留 URL 待重试；财务专项无采用快照时恢复 `_safe_fundamental` 原两参数调用（既有两参 seam 的替换与 mock 不受影响）；同轮估值复用对 MV 经同一资格入口（`reading_input_reasons`）复核规则合格——解码成功但单位不符/过期的读数不省批次、不采信，候选越界值不进聚合结果与 24h 快照缓存；采纳口按专项窗口复核（run 剩余进收尾余量即不采纳，已完成的越界结果同样不采纳，已发布主稿与在途跟踪不受影响）；文档同步三专项各自入口、随机后缀实际位数与重试兜底口径、同轮估值复用的实际观测范围与主报告 `partial_ready`/清理终态等待边界。
- [新功能] 完整双轨深研接入个股财务与个股板块专项（#125）：一次完整双轨深研在终读/终稿之后按基本面 → 财务 → 板块顺序在剩余预算（min(专项自身预算, 父截止-收尾余量)，共享 `research_run` 的独立身份/父取消/预算机制）内关联三份实际存档的专项；财务沿用既有同日资格（财期/时点/来源/口径路由与 `completeness` 谓词单处共用，本轮证据等价才复用——同资格档案零新增取数，年报序列等不等价字段照常走现有取数；正文可读候选同一口径，`FinancialReportInProgressError` 如实显示未关联），板块沿现有流程每次生成新存档（时点敏感的行业证据不标等价复用），`ReportBudget` 总截止经外层 `request_deadline` 收紧——板块预算超时显示「未生成」，主报告与已归档结果照常交付，停止后完成不采纳（晚到不关联）；主报告 fundamental 分节提供财务/板块固定版本链接（`/financial-analysis?report=fa_xxx`、`/sector-analysis?report=sa_xxx`），财务健康分/盈利/成长/安全详文进维度子报告（发布主文去重，与基本面同一 `dsa-mv` 标记派生），本轮财务核验语义、估值快照与行业基率行保留主报告；财务/板块存档 ID 改随机数字后缀（财务在秒级时间后接下划线 + 最多 14 位，板块在分钟级时间后直接拼接最多 17 位、无额外下划线保持 dev 旧白名单可读，均在既有 `max_length=32` 与端点白名单内；删除后随即生成拿到新 ID，不复活旧固定链接，极小概率冲突由逐候选重试兜底）+ `O_CREAT|O_EXCL` 原子独占（同秒/同分钟并发不共享文件、仅剩记录的旧 ID 不覆盖重建、渲染/写入/落库失败不留孤儿文件），财务详情/下载按真实文件口径对齐基本面（缺失/空白 404「该版本已删除或不可用」，权限/解码 503；板块保留既有记录在文件失 500 明确缺失语义与下载 404——与真实删除 404 是不同状态）；财务同日复用候选按实际正文状态跳过；PDF 三专项链接同一可信站点改写/降级边界，版本号反引号代码样式渲染（markdown2 不再把 `fd_a_b` 的下划线解析成强调，pdftotext 可得完整版本号）且可点击文字简短为「查看正文」；Web 财务/板块页面接入与基本面同一固定版本入口 hook（`?report=` 直达、404 回模块默认视图、登录回跳沿用既有认证、单一选择意图防慢请求覆盖）；深研日缓存命中重放原三条版本与状态，强刷另建版本、旧深研不漂移。说明见 `docs/deep-research.md`「三专项关联」。
- [修复] 基本面专项联动复审修复（#124）：深研联动专项执行期的父取消经仅用于取消/模型准入的 `parent_cancel_check` 回调在真实调用链生效——并发层每次模型请求准入与 runner 工具派发入口都核对父 run 取消，首次响应后父已取消时坏 JSON 修复轮等后续模型/工具派发不再发起（原 `current_research` 来源隔离清空后底层准入看不到父 run）；nested `request_deadline` 参与模型请求截止 min，不延长外层截止；专项期间取消时已完成的终读结论与经理终稿经 run 快照保留进冻结（部分）报告，只保留已实际完成的结论、不接受晚到专项；business 维度持久缓存按深研身份分域（深研 scope 纯 iFinD 载荷与独立专项含 Choice 补充的载荷不再互串同日缓存，范围段不含 HTTP 财务开关，非 iFinD 主源键形状不变）；同日复用候选的已读正文单次读取带回（资格确认后文件被删不再返回 500），深研关联二次查库无记录时不以空时间给链接。

- [新功能] 完整双轨深研生成并关联基本面专项报告（#124）：准入唯一判定为「正常保存的完整双轨报告上下文」（web 路径 report_id 存在）且请求范围完整（与日缓存同一未展开请求范围谓词，自选缺项被依赖补齐不算完整；基准脚本/长线批量桥接/快速版/旧引擎不进）；终读结论与经理终稿之后、成文前关联，全部走既有独立基本面生成入口——同日复用其合格且正文可读的存档（资格与独立去重共用同一谓词，单条 dims_json 损坏/正文缺失/空白逐条跳过不中止遍历），否则真实独立生成：执行期局部清除 `current_research`（深研身份谓词不清除会误判收敛，来源阻断根因）、沿既有 `request_deadline` 显式传递 min(专项预算, 父截止-收尾余量)、父取消经窄 check 回调在 business 派发前与写档前核对（已取消不派发模型、不写档）；返回状态在 ResearchRun 既有锁内采纳（锁内核对停止/终态/截止，晚到不替换），取消/超时的冻结报告经快照如实呈现已采纳状态、剩余预算不足收尾不启动；存档 ID 分钟后接随机纯数字后缀（同微秒跨秒删/建不再复活旧固定链接，白名单兼容）+ O_CREAT|O_EXCL 原子独占、已有 DB 记录的 ID 不分配；主报告可见拆分——模板仅注释标记待移动业务详文，发布主文与维度子报告由同一 Markdown 派生（业务子报告保留明细、子报告写成后才发布去重主文，未写成保留全部明细），链接 `/fundamentals?report=fd_xxx` 绑定实际存档版本；Web/桌面端直达固定版本（详情/下载按真实文件口径：缺失/空白 404 提示「该版本已删除或不可用」并回模块默认视图，权限/解码等读取故障按 5xx 呈现），页面当前内容由单一选择意图（URL/历史/生成）控制、慢请求不互相覆盖；登录后导航收敛为 App 守卫单处跳转（浏览器 URL 解析确认站内 redirect 同源，非法值回首页）；深研日缓存命中返回原深研及原关联、强制刷新独立生成新版本且旧深研仍指向原版；PDF 完整固定地址仅在配置可信站点 `REPORT_PUBLIC_BASE_URL` 时写入，非法值/畸形 host 解析异常降级版本文字定位；财务与板块联动属 #125。新增 ADR `docs/adr/0004-deep-research-specialty-report-versions.md`，说明见 `docs/deep-research.md`「基本面专项关联」。
- [修复] 深度投研终读与情报结构化区分引文/评级引用与交易指令，过滤附属操作参数并关闭空引文残留（#114/#115）：带引号的历史机构事实（含引文里的独有语句与括注内跨句读的研究）、完整评级标签（评级谓语与评级迁移两端、槽后经并列/转折连词独立续接的复合研究事实）与括注里的独有事实保留；独立交易指令及其相连触发、附属操作参数（执行对象正词、数量单位、分批与按价参数，经标点/连接词衔接或括注携带的）整条清除，且只延伸到连续参数前缀——参数段之后跟着的独立事实保留，真句界之后的独立语句不附着到前一句的评级或动作；整条清除的引文不留空壳、出处片段随之收口，括注整条随动作删除仅限各段都是已知参数的情形。终读与情报两列同一判定，raw 终读字段、SSE/API 载荷与已保存历史产物不变。判定细则见 `docs/deep-research.md`。
- [修复] 深度投研 iFinD 资金窗口单位适配与 T-1 同源后备（2026-12-04 线上反例）：MCP 逐日主力净流入表金额列接受明确、一致的元/万元/亿元声明（复用既有归一化一次换算，0/负值、逐日字段身份、证券归属、日期、重复日、非法数值校验不变）；指标参数回显与列头注解互相矛盾的列（线上「参数元 vs 列头亿元」形态）按既有 unit_conflict 边界整批拒绝，不按优先级吞冲突。当日 T 窗口 MCP 真实失败或空响应时，唯一一次标准 HTTP 后备请求直接锚定 T-1（enddate=T-1、沿用原绝对截止、不跨渠道拼接），供应商多给的 T 行由解析层丢弃，截至 T-1 的同源 1/5/10 日窗口由既有归集层选择与披露（as_of + pending_day + 真实 MCP 失败原因留存），MCP 非空行仍零 HTTP、部分窗口不追加请求、预算耗尽/停止仍降级；完成交易日历不足两日时 HTTP 不参与、零无效出站。
- [修复] 深度投研财务四比率 MCP 补缺在多期批供应商空返回时的单期化（2026-12-04 真实探针）：`period=None` 且 API 快照全部字段有唯一实际财期时，把现有一次 MCP 补缺请求替换为已验证的无披露日期单期形态（披露日期不在批内就不标注，不伪造），实际发明确期批的候选按请求期归一化不等拒绝拼入；无唯一财期时保留原 `period=None` 多期请求与 protected 各字段自身财期采纳，零新增请求；具体期契约问句形态不变。四比率经既有解析与资格层进入快照（显式「合并报表(调整)」回执走资格选择层、未回显报表类型按 2026-10-14 A 股合并范围确认映射并保留调整口径未知走 P1），金额字段「参数元 vs 列头亿元」冲突按既有单位冲突边界拒绝并保留原始拒因。
- [测试] 深度投研 iFinD 输入恢复回归：脱敏线上表头资金单位反例（亿元/万元一次换算、0/负值、参数与列头冲突拒绝、伪装累计列仍拒）、T-1 锚定路由与短日历零出站、财务补缺单期化与多期保留成对锁定、受控纵向报告入口（确定性研究替身走真实 FastAPI/SSE/资格/SQLite 保存/详情/下载）覆盖线上资金降级部分报告与修复后 T-1 锚定非估值报告成对场景，全程零 Choice 出站。
- [改进] 深度投研首屏与结论收敛（#114）：新报告首屏只保留一句主判断——标题角度与信号一句话相同的句子在经理叙事、概括、论点和终读里不再重复（多句标题副题只去重复句、独有后句继续显示），结论节集中呈现独有叙事、概括与论点并按句去重（已展示正文同句的论点标题只去标题、独有论点正文保留）；终读只保留独有研究句，总评分与综合动作陈述（连同区间标签括注与「中性震荡：证据」括注）剥除而括注证据保留，括注证据自带的问号与句号保真、相邻括注不重复标点，括注里与已展示内容相同的句子不再重复，陈述后转折连词「但/但是」引出的对抗事实保留，加权总分与区间只在六维评分表一处，执行指令不进正文；首屏现价与目标价差以阶段 0 已采用行情为唯一来源，行情缺失时明确显示不可用，部分报告与信号降级按实际状态说明（SSE/API 字段与降级业务说明不变），已保存历史报告按原产物展示。
- [修复] 深度投研事件跟踪与动作守卫收敛（#115）：独立「三条赚钱路径」节移除，路径核验并入「未来事件与跟踪」，同一事件内重复或仅核验动词不同的动作（含带条件的动作）只留一次，独有证据与各自适用情形保留；「操作条件以报告规则作战计划为准」规则提示只由事件表尾注说明一次；交易指令不再借事件应对预案、事件可能结果、旧 playbook、结构化核验或终读进入正文（事件两列同一判定），只去掉指令及其相连触发，两端的事实、括注里的研究、带主语的机构与公司历史事实及对第三方行为客观事实的核验保留；仅有消息面风险时风险节指向消息面，Choice 目标价缺口完整原因只在走势一处；情报专项缓存契约版本随守卫升级，旧 intel 临时缓存失效重算一次。判定细则见 `docs/deep-research.md`「事件跟踪与风险披露」。
- [改进] 深度投研规则作战计划表承载完整计划语义（#116）：技术点位（首批入场、补仓、止损、止盈，保留模拟盘台账编号）与按持仓状态的操作条件合并为一张规则作战计划表，补仓标注「首批成交后」，入场、仓位与风控原文一处可读；仅有观察计划、计划未完成或未选时按实际状态说明，残留点位与命令不渲染；有效点位判定与事件表尾注同源（止损 < 补仓 ≤ 首批、止盈 > 首批，首批与补仓同价不构成违规），页面、Markdown 与 PDF 同一渲染链路。
- [修复] Markdown 转 PDF 表格行不再被页边界拆开：共享 WeasyPrint CSS 增加行级避免分页（不做整表避免分页，长表格按行自然续页），旧 PDF 缓存与历史产物不迁移（#117）。
- [文档] 压缩 docs/deep-research.md 深研使用指南本次相关段落：只保留读者找报告、当前规则/观察/失败状态、核验日期与财期来源及历史兼容说明，修正终读总结字段读取口径（只出现在实时 SSE、同步生成结果与缓存，报告详情从保存的 Markdown 与维度载荷读取），规格历史依据保留在去重规格文档。

- [改进] 深度投研分项证据收敛重复展示（#117）：首屏「财务快照（最新披露期）」整节归入基本面分节——ROE、毛利率、营收/净利同比由盈利质量、成长质量块承载（同一 profitability/growth_quality 源，含评价），与财务核验表采用读数同口径同值的 PE/PB（新报告两者同源 obtained）由核验表承载不重复；旧载荷或不同口径独有估值数值、估值评价与市值（估算市场值，不宣称报告期）落基本面「估值快照」行，与核验表评分采用期各自可辨，合法零值按数值呈现、负 PE 的「亏损不适用」口径说明保留、PE/PB 缺失由核验表与数据缺口行披露，独立财务/基本面共享展示模板不动；仅选情景维度时，情景构建从阶段 0 共享事实取得的合法 TTM PE 在情景/估值节按已知口径保留一次（标注「阶段 0 快照口径，本节未列核验明细」，与核验表或估值快照同值不重复）；资金面与技术面分节不再渲染恰为研究员叙述前缀截断（basis=llm 前缀精确匹配，不模糊相似）的六维指标摘要行，研究员叙述节首保留一次、评分依据仍在六维评分表，规则摘要（缠论规则回退、周线罗盘、支撑指标）与缺口说明原样保留；v2 模板附录移除与分项入口同址重复的「子报告下载索引」表，子报告沿分项章节「本维度详细报告：查看/下载」链接与文字定位（Markdown、PDF 按保存产物携带）；深研页面正文经 ReportMarkdownBody 可选链接可用性谓词按 available_dim_reports 实际产物降级本报告准确生成路径的子报告锚点为纯文本（与顶部入口同一事实源、清单缺失按顶部规则处理；同一行其它链接逐个独立判断，其它报告 id、外部域名同路径、非生成路径形态、真实外链与代码原样保留），已保存历史报告与下载产物不迁移改写。
- [新功能] 个股财务报告对比最新可核实季报，直接标明财期和披露日。iFinD 标准 API 优先，MCP 补充可核验的同财期读数。按累计同比和期末余额展示变化、实际渠道与披露日，保留两类渠道的字段证据，较长的取数任务持续防止同一股票重复生成（#110）。
- [改进] 个股财务报告优先通过 iFinD 标准 API 取最近最多四份已披露年报。整组不可用时回退 Choice。保留分项评价，停发综合健康分，估值单列倍数、观测日与缺口，核实上市前不适用的对比期（#109）。
- [改进] 申万板块分析在最新收盘数据未就绪时，可采用前一交易日的合格收盘行情和连续趋势窗口。报告展示实际日期，完整性按已有证据判定。

- [修复] 板块分析在目标交易日收盘且实时快照缺少合格目标指数时，补查 iFinD 申万一级收盘行情，并在报告标明口径与交易日。31 个指数全部合格才显示全量名次。

- [修复] 板块 PR #105 复审修复二轮（接收时钟相位/无可用字段观测基线/名称与排序基线/趋势预期日期契约/催化独立标题）：① 成员行情接收钟恢复基线——每个新批次响应用自己的接收钟（响应后取 `_received_at_now`），供应商时间戳晚于请求时刻但早于响应到达的行是合法观测（14:00:00 报价、请求 13:59:58、响应 14:00:02 到达 → 采用，此前请求前单钟误拒为未来行情），14:59:56 报价 15:00:02 到达在会话完结后按收盘纪律拒绝（此前被误当合格盘中价），一级保持原接收与诊断；复用候选复核改用原资格谓词 `qualify_quote_rows`（同一日/身份/时间/容差实现，不复制），L2 相位钉定——补查期间（含查询失败）壁钟跨收盘时以最终钟复核全部行、剔除不再合格的旧盘中行并如实披露缺口、保留合格收盘行（14:59:58 复用 A 戳 14:59:56、补查 B 15:00:02 到达戳 15:00:01 → 保留 B 撤销 A；B 失败同样不留旧盘中事实），稳定会话内零补查/只查缺项语义不变；② 资格接纳但无可用字段（金额 -1/涨跌幅缺失、同日有效时间与身份）的新行按基线保留观测（归属日进 `as_of_date`、时点进 `quotes_as_of`、支柱按「无效 1」披露，不丢日期不改报缺失），整行替换门收窄为仅在保护已有可用合格候选时禁止全空/无可用事实的新行替换，补查失败文案如实说明无新的可用报价、已有同日合格事实保留（不声称整批从未有行情）；③ 一级名称基线——同码首行空白不回填后续行名称（名称只在首次出现时采纳，缺失按代码显示），「首空后名」补名仅二级审计模式生效（仍识别矛盾）；一级成交额排序恢复基线 `-amount` 降序键（上下文取负，超出 Decimal 上下文精度的金额差按基线截断为同值、并列按代码升序），二级继续 `copy_negate` 精确降序，两级有限金额护栏共用不变，正额下溢判 invalid 仅二级名次/全量资格/二级复用语境启用、一级恢复基线（原始 Decimal 保留参与选样，公开 float 发布 0.0；同一组切换第 5/6 名边界的金额数据分别验证两种口径）；④ 多窗口趋势出口契约二轮强化——预期日期必须按时间严格递增（有序且唯一，预期与观察双方重复同一日期的「对齐」不再放行），合格观察必须是预期日期的有序子集（无收益的部分观测同样不得含窗外日期或乱序；真正合规的部分观测与日历不足允许），发布收益时保持按序完全等同与规定点数检查；⑤ Markdown 速览催化段以独立三级标题「近七天催化」承载（与「二级同业位置」同级，不再渲染为同业小节子内容，Web 按二级标题裁剪不变），Web 部分检索失败提示改用项目内两主题可读警示色（浅色 amber-700/深色 amber-300，浅色背景可读）；速览首屏缺当日快照时（渲染输入 row={}）不再空印「当日涨跌幅」标签（Jinja Undefined `is not none` 曾恒真渲染空标签，与 Web 缺口语义不一致），合法 0、参考日/正常行、涨跌幅排名与日期渲染不变。

- [修复] 板块 PR #105 复审修复批次（一级兼容/行情复用/目录歧义/趋势契约/两端呈现）：① 同一成分解析入口以 `full_constituent_audit` 开关区分两级消费语义——绑定身份核验（回显冲突表整表不采用）、同码重复名称矛盾置空与非对象表项形状审计仅二级全量资格链显式启用，一级默认恢复基线（issue #100 时期）行为（异常回显表不改变一级既有消费、同码重复行保留首行（首行空白不回填后续行名称）、非对象表项按既有语义跳过、一级缺口文本与基线逐字一致），六位码跨交易所矛盾、异日/空日期剔除、身份格式不合格剔除、超可发布上限防护等两级共用防护不变，一级同业块不再发布 #104 统计结果（`valid_quote_rows`/`change_pct_qualified_rows` 恒 None，schema 兼容默认 None，旧键 `rankable_rows` 照常）；② 二级成员行情按带交易所完整代码、报告目标交易日复用同报告一级已合格报价（保持原供应商行情时点），复用候选按本次接收钟复核会话时间资格（跨收盘边界后 14:59 盘中候选在 15:00 后不可复用且只补该成员），金额合格候选整行采用不重复出站（全复用零行情批次）、仅涨跌幅可用的旧行保留并纳入缺项补查，补查新行至少一项可用事实才整行替换（不拼接不同观测时点字段），补查失败/无该码/资格拒绝/新行全空时保留旧可用行，名单外/异日/异交易所不复用、目标独立行情不复用、一级批次诊断不继承；③ 二级目录构建期把 (父行业, 名称) 重复键标记为不可解析并单独收集（不再抛错阻断模块加载），运行时只降相应二级身份并输出专门歧义缺口，一级报告与其他键不受影响，正式目录唯一性/覆盖测试继续负责发布前数据错误；④ 多窗口收益发布契约强化：出口不变式要求观测日期按序等于本窗完整预期日期且点数等于规定点数（等点数重复日期/错日携带收益拒绝，无收益时允许合法部分观测不要求填满），`TrendWindowSeries.period_return_pct` 禁用非有限值（inf/nan 不可发布，旧一级 20 点块保持既有规则）；⑤ Markdown 速览在趋势与催化之间新增「二级同业位置」三级标题摘要（口径、正额分母、目标成交额名次与涨跌幅相对位置、缺口提示；行业参考与整链未取得如实标注；不破坏网页以二级标题为边界的裁剪，详细表仍在正文）；⑥ 催化首屏摘要在已找到催化时并列标注部分检索渠道失败（复用既有结构化失败数 `partial_search_failures`，state 保持 found、原文与日期照常，两端并列；未取得催化的三态诊断不变，旧存档不标注，compose 与 Pydantic 序列化键形一致存档读回逐键相等）；⑦ Web 首屏「报告速览」标题与二级身份文字改用主题前景色（原无效类在深色主题下继承近黑前景对比度约 1.13:1，两种主题可读）。
- [新功能] 板块报告新增申万二级同业对照与全成分成交额名次（issue #104）：复用 #103 的二级指数身份，在报告首屏、正文「五、同业比较」二级子段与存档载荷新增 `sector_l2_peers` 块——目标交易日的二级指数成分按正成交额取活跃前五、已确认纳入的目标股去重加入，目标未确认纳入时同业为行业参考、目标股独立行情单列且不给成分内名次；全成分成交额名次须通过 iFinD 双接口交叉校验（p03473 原始行先校验后过滤——空日期/异日/畸形/冲突/同码重复名称矛盾/表形状（含非对象表项）/回显身份冲突（冲突表整表不采用，行不进成员集合与目标身份，缺口不回显原始值）任一存在即拒绝，即使过滤后数量与计数吻合；`ths_constituent_num_index` 单指数绑定请求 + 显式同一交易日，核对结果表 thscode（非对象/多余结果表拒绝而非过滤）、输入参数回显中的 FDATE（唯一无矛盾才接受——相同重复去重、矛盾或非字符串值拒绝，不用 last-wins）与唯一无冲突正整数等于同日名单唯一成员数；全体成员同日成交额状态可判定，已知零额计入报价覆盖不参与正额名次与前五），任一门槛失败降级为样本范围名次（比较集为实际入选样本——前五+目标去重，名次/分母取样本内有效正额成员，不给前五之外的隐藏名次）并在块缺口写明缺少哪项证据（精确核验失败随二级块承载，不只合并进总缺口）；成交额名次为顺序名次（正额降序、同额按代码先后，不并列；涨跌幅名次仍并列同名次），页面与 Markdown 注明排名范围、分母、观察成分数、有效报价数与核验结果（复审修正：行情覆盖与正额名次分母分开——`valid_quote_rows` 表达正额+已知零的报价覆盖、分母只取正额可排名行，旧存档无该键时不假定未采集的已知零数；已验证成分数 `verified_constituent_num` 在名单/计数核验通过即发布，与全量名次是否发布独立——目标零额/缺额或行情失败降级样本范围时仍展示已核实成分数与适用缺口；有效涨跌幅覆盖 `change_pct_qualified_rows` 对入选样本一次统计，名次未发布时覆盖事实同样可见；目标股独立行情的实际观察日期 Web 与 Markdown 一致标注；名次出口契约校验有界分母、范围声明与全量核验证据关系，成分数复核独立持有不在契约禁止；复审二轮：计数响应以 parse_float=Decimal 精确解码——JSON 字面 5.0000000000000001 不被二进制浮点解码掩盖为 5.0，精确值含小数即拒绝全量资格（5.0 数值等价仍接受），重复的 scope 字面与名次-分母旧守卫删除并入统一跨字段谓词，样本涨跌幅覆盖对入选样本只统计一次并共用名次/覆盖数/缺口；三轮：计数在原值上校验有限、整值与可发布区间后才 int()——巨数指数字面（如 1e5000）不展开（真实解码器上 int 展开触发整数位数上限 ValueError），拒绝消息不展开巨数也不回显原始值，名次谓词补全成分正额分母等于正额行数的一致性并删除与 Pydantic 重复的基本断言；四轮：成交额排序以 Decimal.copy_negate() 精确降序（上下文 -amount 取负曾把 38 位有效数字的金额差截断成同值，致全量名次/前五资格与样本选取误判），名次与分母直接复用已排序名单不再维护第二套比较器，谓词对缺 rankable_rows 键按 schema 默认 0 对齐不再跳过全量分母一致性检查；五轮：正 Decimal 金额在共享发布边界补充有限 float 条件——wire 字面 1e-400 下溢为 0.0 曾被当正额参与名次与前五（公开转换却发布 0），issue #105 复审收敛两级口径：下溢判 invalid 仅二级名次/全量资格/二级复用语境启用，一级恢复基线（原始 Decimal 保留参与选样，公开 float 发布 0.0），真 0 仍是合格零观测计覆盖不排行（两级一致）；二级全量资格按名单内实际有效成员金额而非诊断文本判定——名单外干扰行已被资格过滤隔离、批次诊断只披露不按字符串提前拒绝，实际缺行/无效金额仍逐成员拒绝；六轮：Web 成交额格式化保留正但不足 1 元（含可表示极小值）的字面——小正数曾显示成 0、与服务端正额排行和真零不排行的语义矛盾，独立行情同一 formatter）；；一只成员缺涨跌幅时仅涨跌幅名次 withhold 给有效覆盖，全成分成交额名次照常；二级成分/行情/计数核验在必需研究后的剩余取数预算内运行，失败只记缺口不触发东财兜底、不降一级完整性，一级同业块行为不变，旧存档按原样读取。
- [新功能] 板块报告首屏与申万行业趋势对照（issue #103 工单 01）：交付有来源与版本的申万二级指数目录——官方发布目录快照 131 项为分类主证据（swsresearch 发布数据，2026-11-20 采集），其中 124 项经 iFinD 侧核验（2026-11-19 代码区间扫描 + 成分归属反推，与官方目录逐项完全一致；验收样本中国平安→保险Ⅱ 801194.SL、三一重工→工程机械 801077.SL），另 7 项官方分类存在但 iFinD 未核验（不产生映射、如实缺口）；目标股二级归属仅在 (父一级, 二级名称) 唯一映射到已核验指数代码时采纳（目录键重复构建期 fail-closed），缺失/歧义/未核验如实缺口不近似匹配；新增二级/一级/沪深 300 的 5/20/60 日多窗口趋势（6/21/61 个连续合格收盘点，报告参考钟链入口取一次贯穿会话归属与多窗口终点避免收盘边界切换终点，旧参考口径分支与一级 20 点趋势维持原有取时（显式传入直传、未传入时内部实时取钟，趋势在快照后查询可把收盘边界后取得的当日纳入 20 点窗口，不误触发东财兜底），单次出站存档全部窗口，切换不重新取数；完整点数才有窗口收益，仅长窗缺点时该序列长窗留空、短窗照常，窗口缺口 scoped 不逐窗复制，同码同日收盘矛盾按日期级隔离——冲突日只影响含它的窗口不放大为整条序列全窗丢失，旧入口 20 点路径保持整码拒绝规则，整链未取得或仅某序列缺席的块级缺口随首屏趋势块直出一次且序列行出口契约校验合格日数与观察明细一致、已发布收益对应完整对齐窗口；复审二轮：极值收盘的发布边界——资格层接受的有限正 Decimal 收盘若无法安全表示为有限正 float（下溢 0/上溢 inf）按缺失语义隔离并注明，极值组合的区间收益 Decimal round/float 不可发布时该序列窗口收益与曲线留空（合格观察保留、只捕 ArithmeticError 数值边界不设业务上限），Web 曲线以收益发布为条件且归一化非有限不画，页面首屏窗口选择按报告 ID 重置且正文在有结构化首屏时跳过 Markdown 自带的重复速览节；三轮：图表可画判定收敛为一份结果（归一化非有限或非正的序列把曲线、Line 与图例一并隔离并解释画线缺口，收益与合格观测保留），目录版本与核验口径随已确认 L2 身份在页面带出；四轮：画线缺口说明改用窗口观测措辞（中间极值同样触发）并直接复用一次构图的隔离结果，不再复制曲线准入谓词；五轮：正收盘比值的中间除法下溢为 0 时尝试先按 100 缩放再除的等价计算（MIN_VALUE/3 类可表示点保留、无假画线缺口），等价式仍不可表示的归一化零与 Infinity 保持禁画）；Markdown 新增「报告速览」节（一级当日/参考日行情与 31 口径排名、二级映射、窗口收益表与 iFinD 数据来源），催化首屏摘要由后端结构化状态驱动（found/none_found/search_failed/partial_failed/search_unavailable/budget_exhausted + 首条引用 ID，不解析 gap 文案），Web 首屏组件与历史回看共用同一存档载荷，参考口径快照排名与涨跌幅用参考日措辞，旧存档按原样读取；二级归属与多窗口查询后置于核心事实、兜底判定与必需研究之后使用剩余取数预算，失败/超预算只记缺口，一级事实、完整性与东财兜底判定不变。
- [修复] 板块申万实时行情以 Decimal 解码并用精确比值复核涨跌幅。超限数字按字段降级，保留同批正常行情和成员的有效成交额。目标行情缺失时，报告保留覆盖信息和缺口。
- [修复] 板块申万快照使用供应商完整时间戳，畸形行情字段按缺失处理，避免辅助时间值导致报告无法存档。
- [修复] 板块申万成分成员行情字段资格拆分（PR #102 复审 Spec，issue #100）：成员/目标独立行情的身份、会话、时间戳资格照常，涨跌幅缺失不再剔除整行——成交额第一的 amount-only 成员保留有效成交额参与选样（第六名不再递补进前五），样本内涨跌幅名次对缺失同行 withhold 并给有效比较范围缺口；涨跌幅存在时交叉复核照常执行；31 指数快照等当日行情口径维持「涨跌幅缺失即不合格」（目标日行情资格与兜底门槛不变）；回归从供应商 wire 响应走到报告（六只成分、成交额第一缺涨跌幅、API 存档与下载断言）。
- [改进] 板块申万二/三级归属参考出站后置（PR #102 复审 Spec，issue #99）：主行业解析只出站 L1 核心口径，可选参考链延迟到核心市场事实（31 指数快照/趋势）、口径选择（保留申万/东财兜底）与必需研究（同业/催化/综合）完成之后，在**真正剩余的取数预算**内查询——一级很快、二级等待耗尽截止时不再让快照、趋势与东财兜底失去机会；东财切换路径零参考出站，取数截止后不发起并记可选缺口，as-of 与凭据/单次超时语义与 L1 同源（同一观察日、同一 `sw_http_config`）；新增慢可选参考（真实解析 + 传输缝）不饿死核心/研究与截止后零出站回归。
- [修复] 板块报告参考口径渲染与目标证据纪律（PR #102 复审 Spec，issue #101）：正文第二节在 `snapshot_mode="reference"` 时统一改用**参考交易日措辞**（标题、涨跌幅/成交额指标、表头与口径说明），上一交易日上涨不再出现在「当日」字段（目标口径与东财口径保持既有「当日」措辞逐字不变）；目标指数无可用行情、其余指数有值时只是**覆盖事实**——30/31 覆盖说明保留在缺口，但不给无数据目标注册可引用的 intraday 市场证据（服务端事实摘要不出现目标涨跌幅段，引用该证据的模型结论在登记表引用校验按未知 ID 拒绝），不冒充目标快照；补实际存档与下载 Markdown 及 API/综合边界断言。
- [测试] 板块 CI 时钟夹具与测试基建修复（随 PR #102 复审）：v101 API 基座 `_freeze` 本地覆盖漏记场景冻结时刻，UTC runner（CI Linux）下 stub 安排会话与请求会话漂移到不同交易日、东财哨兵被兜底命中 500——移除本地覆盖、继承 v100 唯一冻结入口（安排/请求/断言同一冻结时刻）；compose_v100 单元链调用补 `current_time=RECEIVED_AT` 使趋势窗口与夹具同一时钟源（生产时区与资格语义不变）；东财整链测试专用转发入口 `_compose_eastmoney_report` 及其重复的四条后置契约移除，编排/契约/预算测试改走生产拆缝（`_compose_eastmoney_core` + `_compose_eastmoney_report_from_core`）；v99 两组完全一致的「同码一致重复行」测试去重（保留双序与不同时间戳反序验证，夹具单行自合格性修正）；单元编排测试补二/三级参考链离线缝（不读本地凭据、不真实出站）。
- [文档] 板块配置示例与用户文档同步（PR #102 复审）：`.env.example` 更正板块申万链路凭据说明（`IFIND_HTTP_REFRESH_TOKEN` 独立启用板块请求，与个股日线开关 `ENABLE_IFIND_HTTP_API` 无关，无新增配置项）；`docs/sector-analysis.md` 同步交叉复核 Decimal 语义、数值位畸形守卫、成分字段资格拆分、参考链出站后置时序、参考口径渲染措辞与目标证据纪律。
- [改进] 板块分析的行业催化检索与证据准入使用近 7 个自然日（含当天），同时保留来源、日期与行业相关性要求。
- [测试] 板块 v99/v100 API 受控夹具冻结到同一严格日历已完成会话（#98 集成验收发现）：相关场景经既有作用域时钟缝（`_freeze_clocks`）冻结到盘后时刻，安排（wire 戳/会话日）、请求（申万链会话上下文）与断言取值一致——供应商现行合同按**活跃会话**归属报价，上海市场盘中真实时段运行时未冻结场景的请求会话漂移到当日、与夹具的已完成会话安排不一致导致 5 个用例失败（另有 1 个部分覆盖用例静默漂成参考口径场景，冻结后钉住目标口径）；显式盘中/盘后场景（`_install_clock`/v101 各场景冻结）保持各自显式时刻不变，未冻结类行为逐位不变，纯测试基建修订、无生产代码变化。
- [修复] 板块申万研究 #98 复审收敛（issue #101 amend，随原提交合入）：指数日线同一指数拆多表返回不再 last-wins——同码观测逐行合并，日期按既有严格窗口语义归一（同一自然日的不同 wire 形式同键）、请求窗口外行不参与冲突判定、收盘按有限正 Decimal 数值等价比较（``10`` 与 ``"10.00"`` 同值、布尔/非数不作数值）：同日等值去重、矛盾整码保守拒绝且不影响其他指数/基准有效行，不可解析日期行原样透传保留行级诊断；31 指数快照覆盖计数只对核定目录请求身份成立（当日与参考 cohort 先过滤非目录行再计数，30 目录行 + 未知码如实显示覆盖缺口并计数披露，不冒充 31/31 全量）；催化检索诊断按实际检索成功（独立于结果非空）区分——检索成功零行结果与其他渠道失败并存时如实并陈已检索数量与实际失败，不再误报「全部检索失败」；参考口径行情与未确认成分的独立目标行情改为**不可引用证据**（报告与服务端事实摘要保留带真实日期，不进入模型投影、引用校验按未知 ID 拒绝——独立目标事实与成分同业并陈的「成分内强度」断言与跨会话拼接断言在登记表层被切断）；主行业已确认报告的趋势缺失按实际缺失事实判定（严格交易日历不可用与其他趋势失败同样保持部分并保留日历缺口，不再因 `eligible=false` 跳过检查恢复 complete 触发完整性契约 500）；板块页面空态文案改申万口径（指数成分单独核验）。
- [新功能] 板块分析接通催化与证据化综合并验收完整报告（issue #101，父规格 #98）：选定申万口径后运行**一次**既有行业催化检索（统一准入）与证据化综合（登记表校验），`sector_catalysts`/`sector_synthesis` 块随申万载荷透出（东财成功切换仍在东财口径运行一次、部分恢复不运行将被丢弃的研究，#99 语义不变）；催化检索三态如实区分——未发现合格催化（检索成功经准入无合格）、全部检索失败（供应商均失败，sanitized 诊断保留）、部分检索成功但无合格结果且其他渠道失败（两类诊断并陈），均不冒充「窗口内无新闻」；证据日期纪律——证据登记表与服务端摘要按实际行情日期表述（盘中参考口径行情标注 `参考交易日（日期）` 不冒充当日、不与当日截面拼接，同业/目标按成员 wire 行真实归属交易日表述），北交所未确认成分的目标独立行情独立登记（不进入同业证据与成分比较），东财路径无新增键渲染语义不变；报告完整性按实际取得的合格证据恢复——confirmed + 目标日行情（参考口径不算当日证据）+ 合格趋势 + 成分同业 + 已证实催化 + 综合 ok（无拒绝）才为 complete，成分边界差异/参考口径/检索三态/模型失败/混合输出拒绝各自如实 partial 且原因累积可见；必需研究先于概念等可选长链出站（可选缺口不降完整性、不饿死必需研究）；存档读回/Markdown 下载与载荷三方一致，旧报告（含阶段申万报告的 null 研究块）按原存档读取；模板「阶段范围说明」更新为申万口径研究说明（参考口径说明仅在实际参考口径时呈现）；用户文档同步研究接线与完整性语义。
- [修复] 板块东财兜底核心阶段供应商传输失败可诊断降级（issue #101 验收发现的兜底失败行为缺口）：兜底链 core 阶段（如 F10 声明列表出站）的东财传输失败此前会裸抛到 API 层变成 500——现在与取数截止同一保留申万纪律处理：已识别 `requests.RequestException` 类别经脱敏限长随 gaps 回查，保留申万口径可用事实、不切换口径、不运行将被丢弃的研究、不伪报总超时；程序契约错误仍原样上抛（不吞）。
- [修复] 板块申万成分金额发布边界收敛（issue #100 amend 三）：超大原始整数金额（如 10**400）可经 Decimal 排序输入但在发布边界溢出 ±inf，曾致 API/详情序列化为 null 而 Markdown 打印 inf 元——成员与目标独立行情两条路径共享同一公开边界复核（不能以有限 float 表示的原始金额判无效：None + 缺口，Markdown/API 无 inf），JSON 与存档一致；独立行情回归覆盖 standalone BJ 与成员两用路径。
- [修复] 板块申万成分链 schema 上界与诊断区分收紧（issue #100 amend 二，同窄补丁）：成分响应行数超出可发布成员上限（10000，与载荷 schema 上界一致）时成员集合整体不发布——明确有界源缺口承载原始行数、`snapshot_rows`/`member_count` 不发布全集覆盖、不产生载荷校验 500；成分成员行情路径金额改为原样保留首个有限 int/float（不经 float cast，Decimal 排序保原始精度；31 指数快照等既有调用方路径不变）；目标独立行情负额/非有限金额按同一 Decimal 判定置为未知并记缺口（不发布无效数值）；成分未取得（查询失败/未取得该日成分）的 Markdown 文案与「已取得列表未见目标且无完整性元数据」如实区分（不再对无响应情形称「供应商响应未见目标股」）。
- [修复] 板块申万成分链出站时序与身份纪律收紧（issue #100 amend，集成前修订）：成分/成员行情/目标独立行情出站移至兜底门槛判定之后——东财切换成功路径零被弃的 SW 同业出站，保留申万（门槛未触发或双失败保留）且取数截止未过时富化恰好一次、截止已过不出站并如实标注；入站成分成员身份必须 6 位数字 + 沪/深/北交易所后缀（格式不合格行不采用且缺口只含计数、不回显原始畸形标识），剥后缀同码跨交易所矛盾整组剔除并以结构化计数透出（完整性证明的分母依据：任一成员行被剔除/批次缺口/金额未知都使报价全集不可证，已知零额目标的「不在前五」判定同样要求成分全集证据与报价全集齐备）；每批成员行情按本批请求身份集筛选（非本批请求身份的响应行不采用、不覆盖先批已采用行）；目标身份只认带交易所精确匹配（同裸码异交易所 lookalike 绝不标为目标或携带目标证据）；目标股未确认成分时目标独立行情优先于大批次成员行情发起、成分查询失败或成员集为空保持 unknown 且预算允许内仍独立尝试（绝不进入同业），同业 items 的 `as_of_date` 改为来自被接受的成员 wire 行实际归属日（不伪造，供 #101 证据链复用）；用户文档同步出站时序与身份纪律。
- [新功能] 板块分析补齐申万指数成分边界与成分内同业比较（issue #100，父规格 #98）：以同日期申万一级行业指数成分（iFinD `data_pool` 专题报表 p03473，`iv_date`+`iv_zsdm`）做带交易所证券身份匹配，`identity.membership` 区分已纳入（positive evidence，`verified_source="sw_index_members"`）、明确未纳入（需完整集合证据，现场响应无总数/分页元数据故仅受控/证据升级路径可达）与未知（单次无完整性证据的列表未找到目标股不能证明非成员；成分查询失败同样保守未知），三态明细随 `membership.sw_membership`（状态/观察日/观测行数/完整性证据）透出；同业在同一成分快照按合格同日成交额前五 + 已确认成分目标股去重（既有规则；全成分前五资格需要成分全集证据与报价全集同时可证，现场恒不判定、样本内事实保留；样本内涨跌幅名次在覆盖可证时输出，缺失同行 withhold + 有效范围披露；零额成员保留 0 不进活跃前五；剥后缀同码冲突整组剔除；成员行情 `real_time_quotation` 分批 ≤150 只、每批独立同日/时间新鲜度/交叉复核资格、批次失败隔离、供应商时间戳范围随 `quotes_as_of` 标注）；目标股未确认成分（明确未纳入或未知，常见于北交所标的）时行业行情/趋势与可用个股行情保留，同业为行业参考（`sector_peers.industry_reference=true`，items 纯成分前五），成分内名次与前五资格留空，目标股经 `sector_peers.target_independent_quote` 独立展示（含行情归属日期 `as_of_date`，作为独立事实不进入 items 与任何排名），报告为部分并如实标注成分边界原因，该成分差异本身不触发东财兜底；`PeerItem.as_of_date`/`MembershipInfo.sw_membership` 为追加兼容字段（存量 v2 载荷读回与东财路径不受影响，东财 peers 存档 dict 补齐同形默认键保持 API/存档一致）；成分成员/查询失败各自独立降缺口（不 500），板块用户文档同步成分边界与同业口径。
- [新功能] 板块分析接通申万口径阶段报告（issue #99，父规格 #98）：新报告默认以申万 2021 一级行业为主行业（iFinD 标准 HTTP 正式归属按层级单独查询、与核定的 31 个一级指数目录唯一名称匹配，版本与来源随载荷与正文标注；二/三级归属为可选参考，仅在核心口径确认后有界查询），31 个一级指数同日快照给出当日行业行情与全量名次资格（仅 31/31 同日合格才显示全量名次，缺行/混合日期保留有效事实与覆盖说明；快照行经既有会话时间/新鲜度纪律——时间戳不晚于实际接收时刻、已完结会话须过收盘、盘中须在开盘后，盘后供应商推送合法——与涨跌幅交叉复核；同码矛盾重复行（等价键含完整时间戳）保守拒绝；归属响应按精确交易所身份采用、非字符串/超 64 字符值按源错误拒绝、同表内多个不同行业名与同码多表冲突均不取其一且冲突消息只含计数不回显供应商值（按层级降级，绝不 500）；目标指数目标日合格行缺失且目标会话为盘中时，以立即上一已完成交易日且必须含目标行的同日参考口径展示（盘后/休市目标不前向参考）并经 `intraday.snapshot_mode` 显式标注），行业与沪深 300 各自按严格交易日历二十交易日独立给出区间收益（基准缺失保留行业收益、相对收益留空）；数据经既有板块 API 生成、保存、详情读回与 Markdown 下载，载荷版本 3 并新增 `research_basis`/`research_outcome`/`intraday.snapshot_date`/`intraday.snapshot_mode` 追加字段；同业比较与指数成分、行业催化与证据化综合待后续版本接入（阶段报告如实标注，完整性恒为部分）；仅在申万主行业无法确认（含标准 HTTP 凭据未配置或传输不可用）或目标交易日行业涨跌幅与合格行业趋势均不可用时，在同一报告预算内先运行东财核心事实缝、确认至少恢复一项核心行情才切换为东财口径报告并运行同业/研究（恰好一次），F10 路径的成员行情逐股补采延迟到东财兜底研究阶段且补采后的富化快照（含成交额/涨跌幅）用于同业选取与排名（身份阶段只锁定 verified 身份与成分快照，切换未发生零被弃行情出站）、未达门槛不运行将被丢弃的研究——申万已确认保留申万事实、东财主体一致锁定但无核心行情保留为部分恢复（显式区分非成功切换）、双失败原因有界可回查，取数截止已过不启动兜底、兜底核心阶段撞取数截止保留申万部分（均不伪报总超时，真实总截止仍 504 不存档），正常申万路径零东财行业/行情出站；供应商 wire 畸形形状保守降级为缺口/部分报告（不产生未处理 500），401/403 与共享凭据路径一致地强制续用一次并重试同一请求（同一每请求截止内有界），错误消息先凭据脱敏后截断（跨截断边界长回显同样脱敏）、非标量 errorcode 按类型分类不回显内容，申万路由趋势来源在收益未取得时不冒称东财口径且实际取得的收盘观测与合格区间收益分开标注、缺口按路由原因与行情/趋势诊断优先排序；共享认证与有界传输按行为等价复用、板块业务不新增业务缓存，个股日线/深度投研路由与既有报告读回不受影响。
- [文档] 板块分析用户文档新增申万口径阶段报告章节（主行业/快照排名/趋势/有界兜底/阶段范围与兼容），配置表补充板块 iFinD 标准 HTTP 入口（复用 `IFIND_HTTP_REFRESH_TOKEN`/`IFIND_HTTP_TIMEOUT_SECONDS`，独立于日线开关）；新增 ADR 0003（新版板块分析采用申万行业口径）与 GLOSSARY 板块术语（主行业/行业归属/指数成分/部分报告/取消报告生成）。
- [修复] iFinD 财务多期探测预算只在入口预留一次：各单期出站复用入口预留的绝对 API 截止，不再逐期重套预留公式把同一预算重复扣减（600031 生产事件为 90 秒阶段预算、财务半窗 45 秒，两层预留把 API 份额压到 45→27→约 19 秒）；共享父截止、5 秒处理余量、后续财期预算线、已取得读数保留与 MCP 回退语义不变，单期公开入口仍自行预留一次；单次传输在 curl 边界另受该次配置单请求上限收窄（`--max-time` 取剩余与 `IFIND_HTTP_TIMEOUT_SECONDS` 的最小值，传输诊断并列保留剩余预算与实际收窄值）。
- [修复] iFinD 主源深研个股不再调用龙虎榜与板块涨跌榜（2026-11-18 600031 发布验收事件）：榜单只含涨跌排名，无法补个股行业（正式行业已由 iFinD 提供），也不进入深研阶段 0 共享事实，两者在深研身份内零出站跳过，预算留给公共业绩预告/快报/分红详情与主营等实际消费方；跳过块保持既有载荷形状与诚实的未查询语义（not_supported、零错误），不发空 fallback 调用；非深研消费者与主行业、资金块、独立专项行为不变。
- [修复] iFinD 主源深研公司资料不再因阶段预算耗尽而几乎无出站机会：可选的定向 PB 与主营查询先行受限，为末端公司资料保留有界份额；公司已取得字段不因补名失败丢失，预算耗尽与供应商失败在日志中如实区分。仅个股深研且标准 API 实际参与时生效，其他消费者行为不变。
- [改进] iFinD 深研个股资金流当日窗口改为 MCP 优先并消除必被弃置的预取请求：当日 T 值未经定稿证明时不再先取 API 再弃用，MCP 失败或空结果才按既有规则走 API 补充（T-1 保留窗口与失败原因不变）；渠道尝试预算由资金路由统一分配，末位请求不再被二次扣减，停止或预算耗尽后不再发后备请求；资金来源日志按「取得候选/实际采用」如实区分。
- [改进] iFinD 标准 HTTP 传输失败时在日志保留最小现场证据（退出码、HTTP 状态、节点 IP、各阶段耗时、限长过滤后的 request ID；不含 URL 参数、header、正文与凭据），非 200 响应同样保留现场；元数据经独立通道采集，不影响响应字节边界。历史空回复（curl 52）的供应商侧原因仍未定位，本次仅为后续排查补齐证据。
- [文档] 基本面阶段预算配置说明更新：iFinD 主源深研部署可将 `FUNDAMENTAL_STAGE_TIMEOUT_SECONDS` 显式调高（如 90 秒），该值为共享阶段上限、所有读取该配置的消费者等待上限同步变化（通用代码默认仍为 25 秒）；修正中英文使用指南中过时的默认值标注。
- [修复] 限制 AkShare 依赖版本，保留板块趋势所用的指数日线接口，避免全新安装时接口缺失。
- [修复] 个股深研财务指标按已确认口径采纳，口径未知时尝试 MCP 补缺；补缺失败保留合格数据并记录日志。
- [新功能] 个股深研可使用 iFinD 标准 API 获取主力资金流；当日数据未能确认定稿或请求失败时按既有规则回退。
- [新功能] 个股深研可使用 iFinD 标准 API 获取财务快照、公司资料和概念；数据不合格或缺失时保留 MCP 等既有兜底。
- [修复] iFinD 标准 API 日线不写入跨业务共享日线表，避免影响其他业务的数据来源。
- [改进] 按深研数据源身份隔离财务及维度缓存，避免不同来源之间错误复用。
- [新功能] 个股深研可启用 iFinD 标准 API 前复权日线候选；数据须通过窗口资格校验，失败时沿用既有兜底。
- [修复] 统一实时行情采纳边界的非有限数值处理——fetcher 返回的行情对象上可确认的 NaN/±inf 数值标量（`UnifiedRealtimeQuote` 全部数值字段，A 股与港美股入口同契约）在 manager 采纳判断前按缺失处理：主源价格非有限按既有来源顺序降级并保留 `fallback_from`，补充字段非有限视为缺失、由合格备源按既有顺序补齐（已知过期备源拒绝）或保持缺失，`get_realtime_quote` 工具响应不再携带 NaN/±inf。确有非法字段时采纳最小副本，fetcher 原引用（外层字段与嵌套 metadata）不被改写；有效对象原样返回。有效性判定按原生数值类型且不受 numpy errstate 影响：字符串与非数字容器不转换不判定，Decimal 用自身 `is_finite`，大整数恒有限，其它数值标量用原生比较（宽平台上表示范围超出 float64 的有限 longdouble 不误删）。已知边界如实披露：备源字段资格沿用既有 `int/float` 门控（Decimal/np.float32 备源当前不被采纳）；工具响应中 amount 携带 Decimal 等不可序列化标量属既有工具序列化边界；YfinanceFetcher 美股指数路径 fast_info 原始值直传，同样被该边界兜住。来源顺序、取消与降级/超时契约不变。

- [测试] CI backend-gate 两用例的日历冻结与实时行情诊断断言修正：`offline` 作用域 teardown 把作用域内首次导入产生的 pipeline 日历别名恢复为作用域进入值（仅当别名仍指向本次实现时，外层 fixture 补丁保留）；`_pipeline` 冻结断点续传目标入口 `_resolve_resume_target_date`，两 CI 用例业务断言不变；超时用例按真实异常分类断言 `error_type`/`error_message`/`fallback_to`，名实不符用例更名，补港美股入口补充与时效场景。

- [改进] issue #94：深研已采用日线窗口的扩窗需求只尝试同源数据源——已采用来源作为 `DataFetcherManager` 来源约束传入，换源候选（含非同源的 iFinD 预置尝试）不再出站，消除前置研究记录的「iFinD 长窗失败后东财真实出站、候选却被跨源整窗一致性保护拒绝」的注定冗余出站；尝试级预算预留、fallback_to/数据源切换/剩余未尝试计数等预算与诊断按受约束后的真实候选链计算，不为被排除候选预留预算或报告虚假 fallback；换源/重叠冲突拒绝语义、失败原因、超时停止与整窗资格校验不变，候选相对次序不变，约束不适用市场显式失败，不新增配置。标准 HTTP CPS=6 候选默认关闭，显式启用与逐窗口单位资格语义以 issue #91 条目为准；实时主行情与产业链行业涨跌排行保持原路由。

- [修复] issue #94：来源约束下的真实同源长窗失败（manager 错误、源级超时、空窗口、截止裁剪失败）经新增 owner 方法 `record_failed_daily_expansion` 进入持久未满足记录——run 锁内按权威帧复核，无已采纳帧的首取失败不误标、已覆盖需求不记录、取消照常传播不误标，披露以锁内当前帧来源包装成与换源拒绝同形的诚实原因（含真实失败信息）；失败原因在捕获点经既有诊断脱敏规范 `sanitize_diagnostic_text` 统一脱敏限长（loader 三个失败分支的返回值/日志/失败 memo、unmet 两个 owner 写入方法、报告历史装配注记两个入口），保留可诊断错误类型与安全上下文，合成密钥全链路测试覆盖、无敏感数据普通错误回归钉住原文保留；短窗恢复后报告注记按快照重建不丢失、不伪装长窗已满足，后续真正长窗同源采纳在同一把锁内消解（复用既有存储/快照/消解机制，与换源拒绝记录同键空间）。
- [改进] issue #93：深研实时行情逐字段溯源贯通——量比/换手率/振幅随 `field_meta` 携带自身来源、时间、量纲与选择理由（主源 `primary`、按序补充 `quote_supplement`）；补充按配置的 `realtime_source_priority` 有界逐项尝试（每个列表项至多一次出站、只填仍缺且合格字段、字段补齐即停；默认顺序非东财在前、东财公开接口最后兜底，用户自定义顺序可覆盖、重复项按配置逐项尝试）；补充源已知过期或时间在未来不采纳、不产生记录，数据时间未知如实保留，已采纳字段不被覆盖；iFinD 实时快照因时间/单位/字段语义未通过资格验证仍不接入。

- [修复] issue #93：基本面估值块与 `financial_quality` 只承载金融锚点字段记录（现价/PE/PB/市值）——量比/换手率/振幅等非锚点行情记录不再进入金融锚点资格重建（此前会被误标 `unit_incompatible`/`rule_eligible=false` 污染估值元数据与财务质量聚合），深研与普通分析的完整 fundamental context/API 消费链行为一致。

- [修复] issue #86：未满足扩窗状态的记录、消解与快照收敛到 ResearchRun 既有锁的所有权内——拒绝记录先按当前权威帧复核（迟到拒绝不复活已被并发一致采纳满足的需求），成功采纳在同一把锁内消解已覆盖需求（并发重复消解幂等、无 KeyError），报告读取经隔离快照（停止后部分报告仍可用）；扩窗请求跨度起点与覆盖判定保持单一来源定义。

- [修复] issue #86：换源/重叠冲突扩窗的拒绝披露贯通到最终报告——阶段 0 拒绝注记在报告对齐复用保留帧时不再被清除（保留帧短期事实与溯源照常可用），仅在 run 内记录的同一需求被后续同源一致采纳实际覆盖（行数或请求跨度起点）后于成文/中断渲染前清除，不残留假未解决警报；通用缺失/失败注记的既有清理语义与真实短历史（IPO/原源首取）不受影响。

- [测试] issue #86：SDK 取消回归改为确定性顺序——在真实 SDK CancelledError 被观察的外向查询边界立即停止 run（原始异常原样重抛，停止先于适配器分类），替代对平台时延敏感的固定定时器；健康 run 的同型真实取消仍走兜底正例保持不变。

- [修复] issue #86：换源或重叠值冲突的扩窗不再静默当作成功——该次需求经既有错误路径显式失败并携带原因（Agent 历史工具与取数入口如实收到拒绝、阶段 0 限制注记含原因），已采用窗口原样保留给已满足的更短需求复用，同任务同需求失败仍不重复获取；同源一致短窗（IPO/原源真实可得历史）不当作拒绝，停止/外层 deadline 复查保持在失败复用之前。

- [chore] issue #86：`_daily_bar` 的 icontract 移除与 `IfindDailyBar` 严格字段（`Field(gt=0)`）重复的单字段正值校验，仅保留 OHLC 跨字段钳制契约；坏行仍被拒（由 Pydantic 层负责），量额单位 Decimal 换算与供应商错误分类不变。

- [改进] issue #86：报告与下载呈现实际日线溯源——深研在既有 DataDim 规范字段携带来源/口径/日线实际截止（同一已采用共享帧确定性提取；取消/预算中断在正常数据装配前同样携带；短历史降级仍保留；旧载荷缺字段为 None 不回填，新增字段按 Layer 3 严格校验），完整 Markdown/PDF 与规范 dims JSON 呈现同一行（既有分维度子报告不含盘面段，覆盖不变）；普通报告 Markdown 从已保存 context_snapshot 三字段渲染（中英文标签齐全），原源兜底只报来源与截止日，旧记录无元数据保持旧内容；日线实际截止与阶段 0 装配时间分开呈现。

- [修复] issue #86：日线 MCP 在控制预算仍健康时把意外的 SDK `CancelledError` 收成数据源错误并走原链整窗兜底；运行停止或外层 deadline 耗尽仍传出控制信号、不记健康、不兜底。回滚说明改为与既有财务配置契约一致：`FINANCIAL_PRIMARY_SOURCE=ifind` 时必须同时改回 `choice` 并关闭 `ENABLE_IFIND_MCP`，这也会切回财务 iFinD。

- [修复] issue #86：运行槽阻塞读返回后复查停止/外层 deadline，取消不再被当成上下文缺失；Content-Length 只接受 ASCII 十进制，矛盾或重复的 Transfer-Encoding 在折叠前拒绝。

- [修复] issue #86：外层 deadline 在 iFinD 健康记账和锁等待之后仍传出且不发布迟到窗口；重复 CSV 列与冲突响应头在折叠前拒绝；缺单位的后表不再被当成单位冲突；没有外层预算时，趋势分析的本地 TimeoutError 仍按原路径返回空。

- [改进] issue #86：iFinD 日线完整导出改为本机 curl 有界子进程（`-q`、不继承代理/netrc/cookie、正常 TLS、不跟随重定向）；停止与外层 deadline 穿透分析、工具返回和落库；活跃 ResearchRun 日线槽是唯一窗口权威，普通任务作用域在锁内一次采纳并返回实际采用帧；每一张匹配表独立校验量额单位。

- [新功能] issue #86：`DATA_SOURCE_PROFILE=choice` + `ENABLE_IFIND_MCP=true` 且配置有效时，沪深 A 股普通股「截至最新已完成交易日」的现金分红前复权日线优先经 iFinD MCP 获取（新 `IfindDailyFetcher` 复用既有 `IfindFetcher.query`/预算/单飞，不新增客户端/框架/配置）：四个价格字段逐字段现金分红复权元数据、量（股）/额（元）单位与中文倍率 Decimal 换算、严格交易日历整窗六字段齐备、冲突重复/截断/IPO 泛复权/停牌量额缺失整窗拒绝并按既有候选相对次序兜底；证券身份在规范化前判定（`000001.SH` 指数不当 `000001.SZ` 银行出站），ETF/指数/B 股/北交所/港美股与显式历史目标在出站前跳过且不计供应商故障，历史目标把真实截止日传给原源；长窗口必须取 `o.thsi.cn` 已验证结果缓存 CSV 完整导出（与 MCP 共享同一次尝试绝对 deadline、仅允许 HTTP→HTTPS 协议升级且绝不先访问 HTTP、拒绝 userinfo/端口/查询串/片段/重定向/任意 URL、不携带 MCP 凭据、字节/行数/逐块停止有界、不自动重试）
- [改进] issue #86：启用范围内合格读取不采纳持久 DB 命中——同一股票任务经 history_loader 当前窗口作用域（随 frozen_target_date 生命周期）、深研经既有 ResearchRun 槽位复用完整同源窗口；普通断点续传、趋势、今日/昨日上下文、Agent 历史与深研阶段 0 从同一窗口读取，扩窗整窗重取且同源一致才替换、已消费窗口不换源（换源扩窗明确降级保留）、同需求并发/失败只完整获取一次；任何模式下含本票遗留 iFinD 行（含混合）的 DB 缓存窗口被拒绝走原链，纯旧源混存缓存保持既有命中规则（revision-2 守卫，配对回归覆盖）；`data_source_contract` 追加 `-ifind-daily-cashqfq-v1` 段使旧成功报告不沿用新日线窗口
- [新功能] 板块专项东财公共行情出站支持可选代理 `SECTOR_EASTMONEY_PROXY_URL`（opt-in 部署 secret；空/未设置=既有直连行为不变）：仅对板块取数 worker 实际发出的 push2/push2his（含数字分片子域，正确解析主机精确匹配防子串/后缀欺骗）出站路由到配置的正向代理（requests 请求级显式 proxies 覆盖进程 HTTP(S)_PROXY/NO_PROXY 合并结果，不改进程环境变量/Session 默认/原 SDK 优先级），datacenter F10、东财授权、搜索/文章、腾讯基准、iFinD、Choice、LLM 与非板块消费者对同名主机的访问保持既有路径；ContextVar 由 `_ak_with_retry`/`_http_get_json` 在实际执行线程内 bind/reset（成功/供应商失败/截止异常全部恢复，执行器复用与并发非板块请求无泄漏）；scoped 请求不跟随重定向（3xx 含合法形状响应体按 `SectorScopedRedirectError` 显式供应商失败处理，不把 scoped 路径泄漏到其他域），HTTP 4xx/5xx 在共享传输边界、任何 SDK 解析响应体之前按 requests `HTTPError` 类别显式拒绝（已安装 AkShare `stock_board_industry_hist_em` 等接口解析 `.json()` 前不查状态码，502 + 合法形状响应体会被采为业务数据；同体 HTTP 200 采纳为回归对照，wire 状态码与请求数被观测），TLS 校验零改动（测试以自签证书 MITM fixture 证明证书校验保留，并以强制 verify=False 的负向对照证明该断言对降级敏感），代理失败显式记缺口无隐藏直连回退，既有跨供应商 fallback（腾讯基准日线走 proxy.finance.qq.com kline 路由；F10 成员实时补采走 qt.gtimg.cn/q，是不同路由）按既有契约不变；配置启动时显式校验（错误只含变量名不回显值；原始输入控制字符先于空白归一化拒绝、主机按 ipaddress/DNS 形态语法校验），代理地址在异常诊断传播前按实际渲染状态脱敏再截断（先 redact 后 truncate；覆盖异常树 args、OSError strerror/filename/filename2 渲染字段、urllib3 reason、__cause__/__context__ 链接段与 URL 变体 netloc/host:port/userinfo/凭证及编码形态；外层 str/repr、格式化 traceback、日志、报告缺口零 URL/user/password 泄漏，异常类别与 errno 语义保留），registry 显式注册敏感只读展示并加入服务端掩码集合，Config dataclass 字段 repr=False，`export_env()` 与桌面端导出备份以 dotenv 语法感知方式按完整赋值 span 重组并剔除该键（与 ConfigManager 同一解析引擎；覆盖 export 前缀/单双引号键/完整多行引号值/重复赋值/顶层历史注释赋值行，其余内容逐字节保留，导出→回析对无关设置等价；**无法证明已安全剔除时导出显式失败（ConfigExportError，错误只含安全语义）：畸形语句中出现该键名、解析失败、span 序列不完整一律拒绝导出、绝不返回未过滤原文，不含该键名的无关畸形语句原样保留**），部署侧 .env 不受影响；配置值属部署敏感信息不得入仓库/日志/报告；真实稳定服务端出口的多时点生产验收仍是显式缺口（无授权资源，不冒称已修复生产直连故障）；新增 `tests/test_sector_eastmoney_egress.py`（回环伪代理/TLS MITM fixture；**测试模块 import 无副作用**，隔离只在 autouse fixture 作用域内安装并 teardown 完全恢复——普通 pytest 收集不影响同进程其他模块的既有回环测试，新旧测试双顺序组合运行通过；CPython 仅在 darwin 定义的 urllib 系统代理属性按存在性快照/临时中和/恢复，缺席平台（如 Ubuntu/3.11 backend-gate）不报错也不残留；进程级 pre-import 全网守卫由受守卫 runner 承担：TCP 仅放行本进程 fixture 回环端口、DNS 仅放行数字地址与 fixture 主机映射、系统代理自动发现 neutralize，含未持有回环端口不可用的哨兵负向对照，回环放行不等于隔离），文档见 `docs/sector-eastmoney-egress.md`。
- [修复] 板块专项解读自然中文误拒修复并收敛业务定量边界（issue #85）：取消「任何数量字符一律拒绝」逐字禁令，一致/统一/一方面/二手设备/半导体/三一重工/半年报/参考/陆续/一般/一度等普通中文与名称不再因数量形汉字字形被整份拒绝；改为有限明确业务量值合同（四步双视图：原码点字面层 Nd/Nl/No+百分号、原码点结构层量纲词+系词桥+完结数字段/货币/百分比/成/倍数/序数时长等封闭结构、NFKC 折叠字面层兼容符号、NFKC 折叠结构层），明确量值/倍数陈述（市盈率为十/股价统一元/收入增长百分之十/利润翻倍等，含空格冒号分隔与繁体/兼容码点变体）仍整条拒绝且输出原文不改写；名称含字面数字（白酒Ⅱ）无豁免仍拒，身份由服务端 identity 字段保留、模型正文中性指称；已知保守拒绝（第一天/八点半/百倍努力/一元复始/筹备数月）与已知漏检（数十家/破万亿/前三/九成/持续一年/口语个点等有限语法未覆盖的数量或持续表达）如实披露，规则放行不等于事实核实；system/final-user prompt、schema 注释、服务缺口文案、报告渲染口径说明、板块专项文档同步同一合同，校验链/引用资格/行动词/条数上限/服务端事实摘要所有权/混合输出 partial/历史读回兼容保持不变。
- [改进] 板块专项综合 prompt 任务收敛（issue #85 B1 真实验收语义 FAIL 收敛）：明确 identity 只确立目标股行业归属，企业地域/品牌/合规/龙头等属性不得以常识补进陈述（所引材料明确提供的目标事实可依材料陈述），行业作用以条件式关联表达；整合段落目标篇幅 200–300 字（500 硬限不变）并聚焦最主要催化剂主题、同主题合并，与最终判断相关的材料性冲突不因主题省略；市场观察关系只作背景条件与不确定性来源，不得从单期涨跌方向或同业分歧推断催化定价程度/市场认可/资金态度，claims 不复述观察关系；不新增反例词表/句式范例，数量判定/schema/预算/partial 语义全部保持。

- [修复] 板块专项腾讯批量成员行情跨源名称比较：F10 规范名与腾讯行显示名剥除空白后相同即同一成员（固定宽度显示 padding 不再误拒合格成员），等价接受保留 F10 规范名并披露原始供应商名；符号/代码仍精确匹配，大小写/全半角/ST 等变体不归一如实拒绝，其余行情语义不变。
- [新功能] 板块专项成员行情新增腾讯公开行情批量补采（F10 成员行情专用）：生产实证精确成员集合批量返回后，在逐股重试不可用东财端点之前先做有界批量补采（仓内既有腾讯端点与 sh/sz/bj symbol 约定；单批不超过实测 35 符号；同一预算、**每块仅一次尝试**、截止后零出站、接收钟每块 HTTP 后取得）；GBK 赋值体按**逐块 allowlist** 严格 typed 校验（代码/名称不符、未请求符号、raw 重复符号披露；**同键冲突组整组失效**不采信任一行，成员保留走既有缺口补采），供应商时点与金额按会话资格校验，字段35精确金额（Decimal 元）优先、字段37万元兜底仅缺值使用且**真实来源计数（精确/换算）随载荷披露**、畸形/负值不回退不补 0、合法 0 保留、供应商值不可向外表示为有限数值按源错误处理；B 股成员保留但币种可比性未证实（金额未知、不并入 CNY 排名、不重引入）；块失败/预算中断保留已成功行并如实计数；缺口行由既有逐股东财 fallback 仅补实际缺口；来源/时点/覆盖以紧凑 provenance（≤既有 schema 上限）贯穿载荷与报告披露；金额归一边界统一校验字段35/37 解析、Decimal 换算与外投射有限性（溢出/正下溢=金额未知、真实 0 保留）；预算终态单一所有权：耗尽后一次性将全部剩余未获取成员落为未知并只发一份终局汇总（已采成功/采集失败/预算未获取按最终事实计数，不重入补采、零出站）；普通 clist 成功路径与深研共享实现不变，整体 complete 标准不变（板块单标的行情与 BK 历史缺失仍如实 partial）。
- [修复] 板块专项生产 clist 断连窗口数据适配：主行业身份接入东财 F10 归属声明与板块反向完整成员（声明仅用于精确板块锁定，身份剔除/成员不可得时如实 unverified，成功 envelope 严格校验）；成员/板块行情逐股采集，供应商时点以各响应实际接收时刻校验（旧日/未来/盘后截尾/不一致数据按源错误拒绝，盘中允许截至已完成分钟的连续前缀并如实标注数据时点与来源），分钟累计成交额与涨跌幅为 Decimal 衍生口径并随载荷/报告如实标注（非原样字段）；合法零额保留 0 与未知分开；全体报价完整性由实际成员行推导，缺额时排名结论未知并标注有效子集范围；部分数据未取得时报告如实 partial，缺口逐项可见（当前生产 quotes/kline 仍存在可用性缺口，见运行时披露，不视为已修复）。
- [修复] 板块专项 API 程序缺陷响应安全：生成接口对程序内部错误返回固定安全文案 500（响应与日志均不携带异常原文/参数值，日志仅保留异常类型与不含值位置），零存档；仅无效 A 股代码/未启用市场等用户输入错误返回 400；预算耗尽仍为 504 不存档。
- [测试] 修复板块分页预算测试对 AkShare 源码结构的依赖，兼容已验证的两个 SDK 版本，并校验截止后请求与工作线程上下文恢复。
- [修复] 板块专项 AkShare 内部分页服从同一取数截止（PR84 复审 P2）：统一工作线程 `_ak_with_retry` 此前只在 SDK 函数开始前 require_fetch、未在线程内绑定 requests 截止——实际已安装 AkShare `stock_board_industry_name_em → fetch_paginated_data` 内部分页在调用方超时放弃后又发出截止后新 wire（实测 fetch 截止 +0.225s）；现于真正执行 SDK 的工作线程内幂等安装 `eastmoney_patch(budget_only=True)` 并绑定同一 fetch_deadline（所有退出 finally reset），截止后 SDK 内部分页/重试的新派发被既有 patched_request 拒绝（不产生新 wire），同一入口覆盖身份/行业全表/成分/板块与沪深300日线/申万参考链全部 AkShare 出站；保留队列开始前 require_fetch、外层等待钳制、重试退避、迟到结果丢弃与存档语义，成功/供应商失败/截止异常三类退出上下文清理、无 deadline 无关请求保持调用方 timeout、不污染同线程后续任务；不修改共享补丁实现/默认 auth/线程池，搜索/文章/模型既有边界不变；fresh subprocess 真实 AkShare 分页回归只隔离 Session.send 终端（零真实 TCP）验证首 wire timeout 钳制与 deadline 绑定、截止后零新 wire、三类退出清理与默认行为不变。
- [改进] 板块专项证据化综合输出责任收窄（root narrow-output decision：否决词法豁免路线——市盈率为参与基准相比偏低/为参考虑等 4 个金融从句桥接 bypass 证明有限词表无法证明安全，quantitative_statement_reason 与全部 no-exemptions/strict numeric/倍数/行动词/knownrefs/partial 规则逐字不变）：模型请求收窄为**一条**简洁整合段落结论（同段覆盖主要已引用催化剂含义、目标相关性与材料性反面证据/条件风险；市场概览与观察限制由服务端事实摘要承载、模型不复述市场观察/表格数值/免责声明/通用政策背景），替换原「优先 2–3 条」偏好；item 5 反面证据要求与单段对齐（kind 按主导内容从现有枚举选择，材料性冲突以实际 refs 保留段内、不因篇幅省略、无证据反面不编造填充）；公开 1..6 claims 契约/parser/500 字/8 refs/max6/逐条全量校验/rejected→partial/预算/单调用/路由逐字不变——provider 超出请求的额外 claims 照常校验不截断；历史 Markdown/捕获案例原样，topic doc 与扁平 CHANGELOG 如实反映 focused role；无词表/regex/新 kind/schema/方言/设置/新调用。
- [修复] 板块专项证据化综合审查收敛（root ownership review P1–P3）：P1 同业观察关系在任何成员当日涨跌观测缺失（None≠0，零是有效持平观测）时不再断言全样本方向一致/差异，显式披露缺失家数与「无法得出全样本方向结论」，公开载荷成员与有效比较范围缺口原样保留（不缩分母不删成员），覆盖缺一/全缺/零与 None 区分/全已知混合/全已知一致各形态（registry 直测 + public POST→wire→strict 存档断言）；P2 移除产品/模板/schema/topic 中「语义准确性由人工验收把关」的运行时人工门承诺——如实表述模型观点仅通过结构/引用/纯定性校验、语义准确性不由此保证、请以表格与所引原始材料为准，发布级人工语义验收是有限的开发验收环节（pending 如实）而非逐报告运行时步骤，程序化核心字段是唯一确定性边界；P3 所有权注释/文档字符串过期语义收敛（_synthesis_pillar 与登记表 docstring 区分模型 claims 纯定性与服务端摘要含精确市场数值、wire 注释更正为市场 magnitudes 有意排除）、删除零调用者的 EvidenceRegistry.facts_json 死方法（原始 registry/public/archive 值不变）；并用真实 recent_completed_trading_sessions(current_time=盘中时刻) 修正 test_intraday_window_drops_unclosed_session_row 的挂钟依赖（硬编码当日行确定落在窗口外、20 个已完成观测保留、无重复日期缺陷），全部 14 套件零 deselection 实际通过。
- [改进] 板块专项证据化综合所有权收敛（issue #83 真实 sa_202611061429 语义验收背景：accepted 结论曾把 26.3/100 涨跌幅分位（rank 364/496）描述为「相对偏高」并复制进摘要；root-decision 批准的所有权边界）：新生成报告的 `summary`/`uncertainty_note` 由**服务端从已采纳事实程序化生成**（`summary_origin="server_facts"` 追加兼容字段，默认 legacy；精确带符号百分比/排名/样本/窗口与单期限制直接渲染，无阈值/形容词序数/新金融计算），**不消费任何模型 claims 文本**——模型错误句不可能进入两个核心字段；旧记录为历史 validated-claim 拼接（legacy origin）原样读回、渲染按 origin 诚实区分；模型投影的市场字段排除——非市场事实（identity/catalyst）原样保留 title/snippet/date/provenance，市场类证据（intraday/trend/peers/target）的 raw magnitudes（分位/排名/价格/收益）不进模型输入，由 `market_observation_relations` 以确定性定性观察关系替代（当日涨跌符号含持平、已存板块对基准相对关系、样本选取含义、单期范围），原始值逐字保留在公开载荷/存档与服务端表格；模型 claims 限定为催化剂含义/目标相关性/条件风险（prefer 2–3 简短有据，公开 max 6 不变），自由 prose 仍可能出错、claims 单独立示由人工验收把关；strict 定性校验/knownrefs/rejected→partial/绝对预算/单次调用生命周期不变，无 NLP/输出重写/修复循环/新 provider/config/schema 迁移；捕获 1429/1449 对抗回归断言错误句不在两个核心字段、原始事实不变、wire/public API/存档/历史/下载与 partial/错误/预算/legacy 完好。
- [改进] 板块专项证据化综合输入补齐指标口径语义（issue #83 真实 sa_202611061429 语义验收背景：schema 完整报告的已采纳结论曾把涨跌幅分位当正向/持续动量、把成交额活跃代表称龙头、以价格表现推资金偏好）：证据登记表 facts/backgrounds JSON 携带各条目语义标题，intraday 材料附 `metric_meaning` 口径说明（momentum 为有界 0-100 横截面涨跌幅分位、正值不表示收益为正或涨势延续；breadth 为当日上涨家数占比；排名为当前快照无历史动量观测），peers 材料投影权威 `selection_rule`（同一快照成交额前五 + 目标股去重的活跃代表，非市值/基本面龙头）；system 约束新增口径规则——分位正值不等于收益方向或趋势延续、单期快照不外推历史趋势、行情/涨跌幅/换手表现不是资金流入流出或投资者偏好证据、同业按标注选取规则理解不得升格为未经支持的公司分类，结论只依托材料实际支持的内容、不支持的因果或分类解释省略或明确标注为推测并保留真实风险/反面证据；全部原始数值/身份/新闻/引用逐字不变，strict 定性校验、rejected→partial、绝对预算与共享默认不变，无 NLP 校验器/输出重写/新调用/配置变更；公开 POST→真实 wire→strict 存档回归覆盖负日收益+正分位、成交额选取口径与无资金流材料，混合无效输出保持 partial。
- [修复] 板块专项证据化综合 prompt 与纯定性契约同向对齐（issue #83 真实 600036/BK0475 银行报告背景）：该报告 truthful partial，观察到的证据是 3 accepted + 2 rejected 共享 `quantitative_statement:Ⅱ`（被拒结论的原始文本未保留，具体措辞与成因无法确证）；final user prompt 末尾曾裸重复带禁字符的行业分类 label（「目标行业：银行Ⅱ（目标股600036）」），含数量字符的身份标签存在被模型复述进陈述文本的风险；为降低该风险，system 约束与 final-user 指令同向对齐——陈述文本一律中性指称（该板块/目标股/同业），不重印行业分类后缀、板块/股票代码、纯数字名称或带日期编号的标题/季度 label（指向走 evidence_refs），输出前同一调用内逐条自检 text 字段、量词句改写为有证据支持的等价定性表述（无等价支持则省略，不发明替代、不删真实风险/反面证据），final user prompt 不再重复身份 label、身份事实仍原样保留在 identity 证据 JSON（不清洗输入、不改板块 label）；strict 定性校验、rejected_count→partial、引用/来源/模型错误语义、绝对预算与共享 adapter 默认全部不变，无第二次调用/修复循环/豁免/模型设置变更；合成 wire 回归证明输入身份/日期/标题与引用校验链路逐字保持，实际模型效果由后续真实报告验收观察。
- [修复] 板块专项催化/背景表标题含字面 `|` 或反斜杠/方括号不再破坏 GFM 表格与链接（issue #83 live 实录 sa_202611061255 cat-2 + root 相邻回归审查）：真实供应商标题（如「央行重申适度宽松政策，白酒行业持续去库存| 财经日日评」）进入催化/背景表时 `|` 曾被 GFM 当列定界符——日期列被标题后缀+URL 顶替、日期口径列被日期顶替、来源列被口径顶替、实际来源域名被丢弃；新增渲染层 `md_link_text` 投影转义（`\` 先行转义、`|`/`[`/`]` 字面化、换行折叠空格），qualified 与 background 两表同一渲染缝修复，标题原文在链接文本中可见、原始 href/日期/口径/来源各归其位，载荷与存档 JSON 标题原文逐字不动；反斜杠先行转义同时消除奇偶交互——标题已有 `\`（如 `政策\]解读`）若只加倍反斜杠会使紧随的 `]` 提前终止链接文本（adopted URL anchor 1→0），方括号 literalize 后完整标题恒在单一原始 href anchor 内（`政策\[解读| 资讯` 前缀不脱落链接外）；公开 POST 回归覆盖 provider 与 article_metadata 两条日期路径及背景（真实 GFM 渲染断言 5 列结构/列位置/whole anchor 链接完整性，generate/detail/download 三口一致），普通标题、平衡括号、querystring、重定向引用与旧档契约用例保持。
- [测试] 板块专项测试顺序污染修复：tests/test_search_service_concurrency.py 导入期无条件注入 MagicMock `newspaper` 到 sys.modules（'newspaper' 不再是包），拖垮同进程后续真实 newspaper 元数据提取测试；改为仅当真实 newspaper 不可导入时注入 stub （optional dependency 防御语义保持）。
- [新功能] 板块专项行业催化与证据化综合研判（issue #83，v2.2 追加兼容）：行业催化经**统一准入路径**（来源验证→行业相关性→日期获得→同一事件资格/去重登记，供应商带日期与文章探查两分支只在日期获得一步不同，背景条目不存在绕过事件资格的升级捷径）；**来源公共 HTTP(S) 结构契约**——scheme 仅 http/https、可解析 hostname、无 userinfo、显式端口合法、literal IP 必须 global 且非 multicast、localhost/.local 拒绝、hostname 完整保留为来源身份（DNS 全名上限 253，超限本地拒绝——绝不截断后当同源判定身份），供应商字段类型非法/URL 超长本地拒绝计数（不 str(...) 伪合法、不截断伪造），溯源域名一律取实际文章 URL 的完整解析 hostname（provider source 标签不是域名替身、类型非法忽略不 500）；共享 MiniMax 适配器 raw 行类型契约（root 批准的最小共享改动）：organic 行在切片/域名/日期处理前校验实际类型（title/link 必需非空字符串，snippet/date 可选——缺失合法、出现必须字符串），畸形行逐行拒绝并按 `SearchResponse.malformed_rows` 结构化计数（既有复制/过滤/限行路径保留该字段），有效行全部保留、全部畸形为显式数据失败不冒充无新闻、真正空 organic 是合法空，板块准入将供应商畸形行计数并入 `dropped_invalid_field`（与本地准入拒绝作用对象不相交、无双重计数）；文章日期证据合同——URL 日期不单独作证据（URL-only 保持背景）、文章声明日期只接受可识别 HTML 出版元数据且保存实际 meta 标签原始依据（date_basis_detail）、URL/元数据日期冲突保守拒绝，重定向后以**实际终态 URL** 管辖冲突判定、去重键与溯源域名（一致日期重定向照常合格；条目保留原引用 url 并新增可选 final_url 记录实际文章地址；同一实际文章的重定向 alias 按实际文章去重不算独立确认；冲突/回顾/重复 alias 与到达终态的安全失败背景同样保留 `background_items[].final_url`（追加默认 None 字段）与实际域名，生成/详情/下载读回一致），重定向终态非 2xx 是本地文章来源失败（article_http_error，零日期升级、错误 body 不进 parser）；**文章探查同一有界 I/O 契约**——requests stream 逐块读取、单响应字节上限（1MB）读取期间强制超限即关（不走 newspaper Article.download 全量 response.text）、解析只在有界内容上复用已装 parser 元数据提取（不全文提取）、redirects 手动逐跳先校验后连接（重定向不实际连出公共边界、跳数有界），错误显式分类（传输/读取超限/解析数据失败→背景+安全原因；TypeError/AssertionError 程序错误原样传播不伪装无日期），探查耗尽取数预算局部终止不传播整报 504；绝对 requests 预算显式幂等安装 eastmoney_patch(budget_only=True)（sector 搜索/文章/模型出站前，不启用 auth 不改共享默认）——ContextVar 只有 patch 在位才真正钳制真实 requests/Tenacity 传输（fresh 进程验证首请求 timeout≤remaining、fetch_deadline 后绝对零 wire、无上下文请求保持默认）；历史回顾按**标题声明主题时点**降级且**无标题豁免词表**（今天发布的「白酒行业2020年与2019年销量对比」是历史背景不是催化；2026 年 1 月旧月回顾降级；「2026年新政 与2018年版对比」主题在当前不降级；正文引用旧年份不参与判定；声明精度保留——完整日期与窗口起始逐日比较、年月比窗口月、仅年比窗口年，不发明缺失精度），歧义保守降级明确受限背景；跨域同源转载（同题+明确转载标记）合并同一事件保留原始来源与补充链接不产第二个独立 ID；发布日期只作窗口资格、事件日期未知不发明、未来发布日排除；证据化综合按服务端证据登记表约束（实际取得事实按 evidence ID 注册，缺失块不可引用，静态政策/基率先验不注册；**模型输出纯定性**——claim/派生 summary/uncertainty 不含任何数字/日期/价格/比率/代码编号，半角/全角数字与常见中文数量表述都在保守文本边界整条拒绝并记 sanitized 原因，数字事实由服务端从所引条目材料渲染到既有数字表格（wrong-owner 1.65% vs target 1.0、member_count 被借为 PE、target 1.0 借为 PE 1.0 等跨字段/主体/量纲借用与子串/符号问题从根上无存活通道，不做 NLP 事实校验器；明确倍数词与简繁数量字变体同边界拒绝——「企业利润将翻倍/翻番」不因不含数量字符而放行）；自然定性解读+反证/风险的证据关联结论照常 complete 通过；行动词/超长/畸形/第 9 个未知引用整条拒绝；summary/uncertainty 由系统从合格结论派生不消费模型自由文本）；综合无合格催化不调用模型、模型未配置/失败/输出未过校验分别是不同状态且合格事实保留、完整性如实 partial，混合输出（部分结论被拒）以 `rejected_count`（追加默认 0 字段）计数如实 partial；模型出站线程内绑定既有 ResearchRun/request_deadline 绝对截止（队列/fallback/流/每次重试同一取数截止，不重置相对时钟、finally reset 不泄漏上下文、迟到 worker 不改已返回报告）；全部新增搜索/模型/文章诊断先经 run_diagnostics 脱敏再截断（供应商 403 synthetic Bearer 不进载荷/Markdown/日志，显式失败响应不冒充无新闻）；共享 LLMToolAdapter.call_text/call_completion 新增默认 False 的可选 propagate_program_errors（默认行为逐字节不变，仅板块综合 opt-in：终端 TypeError/AssertionError 原样上抛不伪装模型失败）；载荷追加 sector_catalysts/sector_synthesis 可选默认键（已验收 #81/#82 形状仍过严格校验，旧记录缺新键可读，无存储迁移，旧综合总分/分档保持显式退役）；模板新增行业催化与证据化综合章节（定性口径说明同步；已证实催化与背景条目标题一律链接原始引用 URL、背景表显示实际来源域名——原始引用与重定向终态同时可见，生成/存档/详情/下载四入口逐字一致），概念列示前移；测试覆盖统一准入矩阵（正常 provider/文章元数据日期、URL-only、冲突、两条日期路径的历史回顾（含今天发布的对比标题）与转载合并、错行业、个股活动、未来日、403 脱敏、ftp/私网/userinfo 来源本地拒绝）、定性输出矩阵（定量拒绝/自然定性 complete 控制/全角/中文数字形态/证据 ID 不进文本）、来源公共 HTTP(S) 矩阵、文章探查有界读取（真实 socket 证明停止≤上限且关闭连接、redirect 逃逸拒绝、显式错误分类、程序错误传播）、fresh 子进程 requests 边界负控制（初始未装 patch→sector 路径安装→真实 MiniMax/Tenacity 首失败后 deadline 零 wire→无上下文默认保留）、公开 API 全链路（生成→严格响应→临时 SQLite→list/detail/download 一致）。详见 docs/sector-analysis.md。
- [新功能] 个股板块专项基础报告闭环重构（issue #81，v2 载荷+追加兼容）：主行业身份改为同一东财行业板块——精确名称+板块代码双确认锁定并用同板块成分表验证目标股（confirmed/unverified/ambiguous/missing 贯穿载荷/正文/页面/存档；无精确命中不按近似名取首行，多候选不静默确证）；当日行情按身份锁定代码唯一命中、不按名称回退且复用身份同一板块全表快照；申万参考链 Ⅱ/Ⅲ 级后缀命名归一（真实反例 600519 白酒Ⅱ→白酒Ⅲ）且口径单列不与东财成分混算；相关概念经 iFinD 有界读取仅列示——停用/失败/取数预算不足记缺口，超 50 条展示上限时截取并如实标注总量（total_returned/truncated，展示截取非供应商故障）；分类元数据标注体系，层级/版本供应商未返回如实未知；新报告不沿用旧综合总分/分档/行动建议，生成载荷追加 v1 兼容投影（identification/policy/base_rate/prosperity 事实路径可读，sector_score/band 等评分字段显式退役恒 null，policy.score/prosperity.capital 同为显式退役）——「未评分」（评分政策）与「资料不足」「完整性 partial」（资料状态）分开表达；报告总预算 SECTOR_ANALYSIS_REPORT_TIMEOUT_SECONDS（默认 300s、1—300）统一钳制取数/重试/等待且预留收尾余量（渲染/校验/持久化），供应商自身 TimeoutError 按局部缺口保留有效内容不谎报预算耗尽，渲染/保存前检查主截止不存伪成功；报告 ID/文件原子独占（同分钟并发各拥有独立存档，失败只清理本请求文件），严格载荷校验先于写文件/写库；详情存档缺失明确报错不吞 200 空正文，页面下载/查看原文件经统一 API 客户端取回失败页面可见，移动端历史入口与防重复提交保留；存量旧报告原存档可读可下载（列表旧记录仍显示旧综合分）。新增配置见 `.env.example`；详见 `docs/sector-analysis.md`。
- [新功能] 板块专项近期趋势与同业比较（issue #82）：主行业身份 confirmed（名称+代码锁定且成分验证含目标股）才发起板块/基准查询，unverified/ambiguous/missing 保留有效事实、趋势/同业块如实标注未执行不发无资格出站；板块日线走东财行业板块历史行情（板块代码直查，避免内部按名称再映射）、基准为沪深300 指数日线，期望窗口=严格交易日历最近 20 个已完成交易日（盘中未收盘当日剔除、节假日按交易日历非自然日补齐，日历不可用记缺口且不出站）；两源各自 20/20 合格才各有区间收益——20 个收盘形成 19 个间隔复合、Decimal 计算、起止日明确标注不用「20日收益」冒充；**实际 20 日日线（板块与基准各自的日期+收盘观测表）进入载荷并展示于正文/存档**：部分合格时保留实际合格观测与覆盖数 N/20（无发明值、不补自然日），窗口内重复日期冲突该日不展示、其余合格观测保留，基准覆盖与观测表独立于基准收益与板块侧渲染——板块残缺时合格基准的区间收益与观测表仍可见、基准部分合格（如 19/20）时基准实际观测与覆盖数同样进正文并说明相对表现不计算，相对表现不可算时说明需双侧同窗口均合格；缺天/收盘 NaN/±inf/0/负如实注明具体日期与数量、窗口内重复日期冲突整源不合格不静默取其一、不取交集凑 20 不用窗口外旧日凑数、供应商乱序按日期对齐、供应商日线返回错误形状（如 dict）按源错误降对应块记缺口不成程序错误；相对表现为「区间收益差（百分点）」仅在两源对同一期望窗口均合格且日期集完全一致时计算（任何一侧不足各自保留有资格部分，不伪相对比较，百分点是区间收益之差不是相对收益率）；同业比较复用身份验证**同一成分快照**（快照采集时点单列，不二次出站不引入盘中漂移）按成交额前五+目标股去重选「成交活跃代表」（目标在前五则 5 家否则 6 家；成交额原始值经 Decimal 判定后降序并列按代码升序；**成员资格与成交额可排名资格分开**——缺失/0/负/非有限成交额在过滤前分类计数并随载荷/正文暴露观测行数与可排名行数，剩余可排名行充足也不吞限制，无效额行不参与排名但目标股成员仍保留且 top5 资格如实 null 不误报非成员；重复代码冲突整组剔除、目标行重复目标不加入样本、供应商空白名称按代码显示+缺口不整篇失败、快照无成交额列与逐行金额缺失同语义：成员资格保留、成交额均 null、不产成交额前五不伪 top5，已确认目标股带代码/名称/涨跌幅等实际字段保留在样本、无同业可比代表时不输出名次（不产 1/1 伪名次）不补 0 当数据；样本内存在快照当日涨跌幅缺失的同行时不输出全样本名次并披露有效比较范围，不把缺失同行默默排后；**成交额单位为元**随载荷/表头/文档携带并附判定依据——已装 AkShare 成分与全市场快照同为东财 clist f6/fltt=2 原样映射，官方行情文档标注快照成交额为元而板块接口文档未标注单位，按同字段同接口参数推断、不冒称明示；不称市值/基本面龙头、不逐股补市值、不混用申万权重），目标股按快照当日涨跌幅在样本内定位（名次=严格更高数+1并列同名次；涨跌幅缺失位置 null 不按其他指标顶替；快照当日口径与 20 日趋势窗口是不同时间口径分开标注）；趋势/同业结果与缺失状态进入严格载荷（sector_trend/sector_peers 追加顶层可选默认键，compose 新报告总是产出，资格不足 eligible=false+未执行原因；已验收 #81 形状载荷缺新键仍通过严格校验，存量旧记录经详情端点自由 dict 透出缺新键可读，页面渲染 Markdown 存档原文，无存储迁移）；完整性缺口原因**累积可见**而非短路（行情动量缺失不掩盖趋势/同业核心缺口——confirmed 但趋势核心未取得或同业样本为空如实 partial+具体原因；基准失败但板块区间收益已取得不机械降级，板块侧趋势核心未取得才 partial）；编排顺序收敛——必需新块先于申万参考链/概念等可选长链出站（可选阶段耗尽取数预算不会让必需块根本不尝试），趋势/同业供应商失败/超时/取数预算耗尽只降对应块、已取得内容保留走总截止收尾；正文新增「近期板块趋势」（窗口起止/板块合格观测覆盖与实际日线观测表/板块区间收益/基准同窗口区间收益与观测表/相对差单位百分点/19 间隔口径警示）与「同业比较」（选取规则/成交额单位与依据/样本表/目标位置/快照与趋势不同口径警示/非龙头声明）两节，页面/详情/下载读同一存档一致。无新增配置（复用 SECTOR_ANALYSIS_REPORT_TIMEOUT_SECONDS）。详见 `docs/sector-analysis.md`。
- [修复] 板块专项供应商畸形日线不再整篇失败（issue #82 第二轮审查）：日期/收盘列畸形（如重复列名）或日期列整体不可解析按**源错误**降对应块记缺口，不再逃出资格边界被误报为用户 400、零存档；重复日期冲突、收盘无效、真缺失三类源缺陷独立披露具体日期与数量（重复日不再掩盖其他缺口）；趋势/同业块缺口与 assessment 原因单项有界（≤200 字符），长源缺口不再把整份报告炸成载荷校验 500/零存档——合格基准与同业随部分报告保留，详细源限制保留在块内缺口，最终严格 schema 上限不放宽。
- [修复] 板块专项审查反例收敛（issue #81）：当日行情行命中与身份锁定**同键唯一**（板块代码+名称一致且唯一，同代码错名/重复同键/缺代码列记缺口不取首行——真实反例同快照[错误行业/BK1277/99%, 白酒Ⅱ/BK1277/1.65%] 曾把行情绑到错误行业）；完整性依据有效动态事实并累积可见（行情行存在但涨跌幅等核心动态未取得、成分 unverified 归属未确认均如实 partial + 具体原因，部分可选维度缺口不机械降级）；写盘与 DB 提交同一报告截止（文件写入后复核主截止；板块保存入口可选 monotonic deadline 由请求独占连接承载——Session 绑定连接、真实 INSERT 显式 flush 且 flush 后复核同一截止、锁等待经 busy_timeout 钳制到剩余时间、提交前到期 rollback、commit 成功即如实成功，deadline 缺省调用语义不变，连接归还池前恢复原 busy_timeout——请求级锁等待不泄漏给共享池的其他写入）；申万候选成分验证经线程内首出站取数截止守卫（retries=0 保持快速候选切换，晚获得执行权的任务不越过 fetch 截止）；无 stock_name 时名称如实用代码、不为补名调用无截止共享行情 manager（其内部多源 fallback 曾在取数截止后仍启动新数据源）；收尾余量随合法预算缩放 min(5, 预算/2)；pandas NaN/±inf 等非有限数归一为缺失（目标涨跌幅缺失不计算动量/排名、分位分母剔除非有限行，正文不出现 nan%，其余有效事实保留）；当日行情全表排名资格与公式收敛（同行涨跌幅存在缺失/非有限时有效样本 ≠ 观测全表，不输出无依据的全表名次——rank_of=null + 缺口注明有效样本数/观测总量及原因；全部有效时名次=严格高于目标的个数+1，并列最高同为 1；有效样本不足 2 个时动量与全表排名保守 N/A 并注明比较样本不足原因；动量口径说明与真实公式一致——严格低于目标的有效样本数÷(有效样本数−1)×100、并列不计入「低于」数，模板/文档/docstring 同语义收敛）；删除反馈如实区分部分失败（file_cleanup="failed" + 可理解 message，不静默假成功）；移动端历史抽屉删除控件默认可见可点（触屏不依赖 hover）；下载失败 blob 错误体页面内局部解析服务端 message/detail（不再显示「下载失败：{}」）；API 测试基座 env 备份从修改前真实值恢复（继承 endpoint/token 不被tearDown 误删）并在 LiteLLM 导入前启用本地价格表。详见 `docs/sector-analysis.md`。
- [测试] 板块专项 v2 回归：新增报告总预算（配置边界/取数截止收尾余量分离/供应商 TimeoutError 错误分层/截止后不新发重试）、主行业身份 v2（精确锁定/近似不取首行/代码唯一命中不回退/快照复用/成分验证/伪造 _Ctx 移除/申万命名归一）、compose v2 编排契约（completeness/概念截取/可选阶段隔离/兼容投影）、公开 API 闭环（生成→严格响应→临时 DB/文件→历史/详情/下载回读；正常/名称近似/成分不含目标/全缺失默认基率 0.5/供应商超时局部缺口/概念超限/渲染超预算不存档/同分钟并发原子独占/超时不存档/保存失败/详情文件缺失/旧记录兼容/删除流程）与页面行为测试（防重复提交/可见错误/移动历史入口/超时历史提示/统一客户端下载失败反馈）；API 测试基座完整隔离外部边界与运行时环境（受控合法配置组合+保存恢复 env/单例+意外出网 TCP 守卫）；原板块基线测试行为保留/按退役语义适配，评分函数契约随用户确认的评分退役语义退役。
- [修复] 主营分产品较早财期参考说明与表格间块级空行边界（issue #73 线上发布验收）：较早财期参考 blockquote 行后补一个必要空行，修复该说明使 GFM 把随后产品表格吞成竖线文本导致网页产品表消失（PDF 渲染不受影响）；非较早财期路径输出字节不变，各状态（当前明细/直接较早/回查较早/双空/失败）语义与数据不变，未改 Web 解析器，仅影响后续新生成报告（存量已保存 Markdown 不自动变化）。
- [修复] 产品失败不跨报告固化于 business 维度缓存（issue #73 v8，已批准缓存方案）：初查与候选的全部真实产品失败（timeout/权限/额度/invalid_response/资格拒绝/候选错期）完整传播到结构化 product_segments.errors（候选失败 prior:<原因> 前缀，保留本期合法 no_data 与公司/财务/资金，取消/预算未派发不混记为供应商失败）；dim_cache 读写两侧复用同一结构化失败资格与既有 _mapping_version_scoped("business") 三配置判定（深研 orchestrator 与独立 fundamentals_service 共享 business 缓存统一收紧）——含失败结果不写入、同版本旧坏记录读取 miss（真实注入回归覆盖，不靠版本不符或写不进假通过），新 run/强刷可恢复且同报告失败仍共享零旁路；健康当前明细/较早财期参考/正常空覆盖照常命中，business.status 与完成标准不变，Choice/legacy 及其他维度语义不变，无新增缓存版本（spec-v7-business-cache-repro 经 sidecar 复跑 new_run_cache_hit=false）。
- [修复] 主营分产品四出口实际期资格与失败共享范围收敛（issue #73 v7 复审返修）：初查 items 实际期单一非未来时按与研究期关系选择——等于研究期正常采用、严格早于研究期零额外出站直接作较早财期参考（earlier=true、真实期保留、不在 no_data_periods 伪造本期无覆盖、模板用通用较早参考说明不出现空括号）、晚于研究期/未来/混期拒绝并共享准确原因（initial_period_after_research/initial_period_future/initial_period_mixed）；候选 no_data 实际回显期必须匹配该次候选查询，错期记 products_prior:period_mismatch 保留原空事实不发下一候选（spec-v6 两反例经 sidecar 复跑关闭）；初查/失败/已尝试共享与回查全部收窄到真实 iFinD 主源深研身份（参数更名 deep_identity），非深研独立聚合失败恢复原无键语义、business 维持既有 latest_annual 查询资格（spec-v6-nondeep 反例经 sidecar 复跑关闭，deep 零旁路保持）；空覆盖分类结构资格改为合法可关联 rank（名称与至少一种数值结构共享同一合法排名，不相交 rank 拼接/不可解析或非法排名列含空列均资格失败——standards-v6 两红例转绿）；`FUNDAMENTAL_MAPPING_VERSION` 25；渲染补充新拒绝原因中文标签。
- [修复] 主营分产品历史候选实际财期资格、失败状态共享与空覆盖结构资格收紧（issue #73 v6 复审返修）：候选回查采纳前校验全部 items 实际返回财期一致、严格早于本次研究期且非未来（请求候选日期不替代回显日期；同本期/未来/混期分别记 candidate_period_not_earlier/candidate_period_future/candidate_period_mixed 拒绝并保留本期无覆盖与公司/财务/资金，不把非历史数据伪装成参考——root/Spec/Standards 三方独立反例关闭）；本期无覆盖认定增加回显财期与请求研究期一致性（不一致记 period_mismatch，不认定、不回查）；产品失败状态（timeout/权限/额度/invalid_response/资格错误）随共享 research 保留真实原因，business 据键存在不再旁路 latest_annual（错误聚合不缓存，新 run/强刷可恢复）；空覆盖分类结构资格收紧（合法排名≥1、名称列与至少一种数值明细列齐备、结构行须有财期证据；非法排名/仅名称列/缺财期证据为资格失败——缺列≠值空）；`FUNDAMENTAL_MAPPING_VERSION` 24。
- [改进] 主营分产品财期与正常空覆盖（issue #73 v5 实报增补）：iFinD 成功信封中证券/分产品结构/财期证据齐备且明细确为空时不再误抛 invalid_response，分类为该财期的正常无覆盖（`ProductSegments.no_data_periods` 随共享 research 保留，business 研究据键存在不再触发 latest_annual 旁路；2026-11-04 真实 600176 Q3 空回执与同日 H1 成功回执经生产解析锁定）；错证券/缺证券/缺结构/财期冲突或未知/未来期/非空畸形仍准确拒绝，超时/权限/额度/认证不按无覆盖回查。iFinD 主源深研身份内本期正常无覆盖时在公司查询之后、同一绝对 deadline 内至多回查 1 个严格更早候选（Q3→同年H1、Q1→上年年报、H1→上年年报、年报→同年H1，经既有 single_fetch 每报告共享含已知失败），成功则标记 `earlier_period_reference` 作为较早财期主营结构参考并保留本期无覆盖事实、核心本期财务不被替换/混算，两期均空/回查失败分别如实披露；显式财期入口/Choice 主源/股东/独立年报不自动改变目标财期，`FUNDAMENTAL_MAPPING_VERSION` 23 失效旧快照；渲染明确区分本期无覆盖、较早财期参考与整体财务值。
- [修复] 公共详情/公共补充 helper 超时证据改用中性阶段名（issue #73 实报收尾）：`get_fundamental_bundle` 公共详情与 tushare/ifind 公共补充超时原 label 为历史名 `choice_public_details`/`choice_public_supplement`，会随报告警告/限制说明渲染成「choice_public_details 数据查询超时」，在零 Choice 深研报告里误导用户以为仍调用 Choice（2026-11-04 唯一 600176 实报发现 MD 225/397 行与 fundamental.data_quality.warnings）；改为与同段 source_chain 兜底名/selection_reason 一致的 `public_details`/`public_supplement`（均为公开数据 helper，非 Choice 原生出站），超时仍如实记录、公司资料 `ifind:company:timeout` 等真实失败证据不变，真实 Choice 失败仍按 `choice:*` 前缀保留（Choice 主源成对回归覆盖）。
- [新功能] iFinD 主源深研零 Choice 出站与非估值分析完善（issue #73）：零 Choice 收敛只在获准的 iFinD 主源深研身份内生效（深研 run 上下文 + 深研 scope 开关同时成立，`ifind_deep_research_scope_active`），基本面/板块/财务专项等共用 false-scope 入口的独立服务保持既有完整聚合（Choice 补充/目标价/公司）与原无行业榜/股东副作用不变；深研身份内 Choice header/六字段/资产负债/估值/目标价/公司补查/独立核验与资金失败回退全部不再发起，公司事实与公司名称改由 iFinD 公司资料真实字段承载（各字段保留供应商自身截止日期，无日期不补造，不重引入股东查询），`research` 块按实际来源标注 `source=ifind` 且不含 `targets` 键（「目标价未查询」与 Choice 失败/契约异常/成功空覆盖分别表达）；聚合批次未取得合格 PB（含已知中证/% 误映射变体）时按本票获准的最小方案发起至多一次单指标定向补查（同绝对预算、既有 single_fetch 每报告共享含已知失败、不覆盖健康合格值、不放宽解析资格，资金窗口预算先行预留），批次与补查的真实拒绝原因（wrong_indicator_variant/no_qualified_reading/超时）随字段 source_errors 保留，估值/财务块来源链按实际尝试源标注（不把未调用的 Choice 填为来源）；`financial_snapshot` 六项已采纳事实投影不再依赖核验块存在（单源标注 single_source 不伪装 verified），真实缺 PB 时字段级缺口进入 `data_gaps`、财务完整门槛不降低；非估值分支扩展到 iFinD 主源深研未查询目标价场景，F1 整维 status gate 的豁免仅在 iFinD 主源深研策略下、且四个非估值财务评分输入为实际 iFinD 合格读数且 F1 不完整只来自 PE/PB 估值输入时成立（Choice 主源/legacy 维持基线整维 gate，资金未完成、资产负债等非估值缺口或证据空壳仍不放行）；受控纵向回归经真实编排→SQLite 保存→API detail/download→SSE 唯一 done 覆盖非估值成功与核心不足降级两条链路；深研身份进入 manager 进程内缓存读写键与 single_fetch 需求键及阶段 0 快照缓存键（三层一致，非深研与深研 false-scope 冷写/热读双向互不串用，真实 manager 双向回归覆盖）；PB 补查处取消按既有停止语义保留已完成事实（不标供应商失败），补查不合格读数（stale/future/口径/单位）的真实拒绝原因随字段 source_errors 保留；`FUNDAMENTAL_MAPPING_VERSION` 22 一次性失效重算；`choice` 主源行为与独立年报入口不变。详见 `docs/ifind-mcp-integration.md` 与 `docs/adr/0002`。
- [新功能] iFinD 主源当前数据迁移（issue #71）：`FINANCIAL_PRIMARY_SOURCE=ifind` 时当前财务快照新增同财期资产负债（iFinD 同批 `资产总计/负债合计`，两字段同财期/合并报表(调整)/同币种齐备才装配），估值/市值与正式申万一级行业共用一次 `get_stock_info` 有界批次（行业优先于可选补查分派，修复行业在预算归零时未分派），个股资金 1/5/10 日窗口由 iFinD 单源逐日序列+本地严格交易日历归集（日历不可用按 `calendar_unavailable` 披露，不回退 Choice 登录取日历；周末空行不补零；与 Choice 同日口径不同禁止跨源比较）；必要 iFinD 批次间做剩余预算预留，估值超时不吞掉资金窗口机会；供应商只回显字面「最新」或不回显观测日期的估值读数在源读数标 `time_unknown` 不得成为合格主值或覆盖健康 Choice 值；PB 仅在表头「最新」且列参数 `基准日=报表截止日期` 同时成立时按证据认定 MRQ；四比率按用户已批准的 P1 语义以 iFinD 公布值参与单源财务分析（同实际财期、其余资格满足，调整口径保持未知并显式标注未独立核验，质量不伪装 verified，不参与跨源核验/比较，不假设重述）；年报与机构目标价仍走 Choice 并如实标注。详见 `docs/ifind-mcp-integration.md`。
- [修复] 研究取消不丢已取得的 iFinD 早批资金事实（issue #71 审查收敛）：早批资金块取得后即时登记进本报告共享上下文（沿既有 stop/finalized 语义——已停止的冻结上下文不接受晚到写入、证券归属不匹配不串写），早批块在可选公共详情/板块工作前先落位结果块，取消不再以空部分块替换已取得的三窗口/来源/截至日；取消早于资金研究员时中断报告同样从共享上下文留存资金事实（降级/取消口径，零新增出站、不重跑资格门、不伪造评分）；中断前已取得的合格总市值/流通市值经既有 `get_stock_info` 投影随中断资金维度同链路留存，资金块缺失或已存在降级资金维度均不丢失（仅本地追加/去重，不改冻结的上下文与 run 维度）。取消保留契约扩展到全部可选查询退出（iFinD 主营/股东可选批次的取消/停止就地截停，已取得资料照常随块返回，停止后不再发起后续可选出站）与中断所选 sector 维度：取消前已取得的正式 iFinD 行业按既有纯构建器投影进降级 sector（真实来源/级别/截止日期、分类版本未回显按未知，不编造行业或评分），service/save/API/Markdown 同链路留存，报告终态保持降级/取消口径不伪装成功。
- [修复] iFinD 估值全部被拒时拒绝原因仍随字段证据保留（issue #71 审查收敛）：拒绝/不合格原因回填独立于是否存在合格主值——全部候选不合格时不再只剩 Choice 失败原因，缺主值字段按来源合并真实 iFinD 拒绝原因与既有 Choice `source_errors`；健康 Choice 主值/资格保持，不被被拒 iFinD 候选的 input_reasons 污染。
- [修复] 流通市值证据贯穿共享事实与资金链路（issue #71 审查收敛）：带日期批次的 `circ_mv` 字段记录（来源/单位/币种/实际交易日/资格）随估值块投影进入共享上下文、`get_stock_info` 工具材料与资金研究员市值锚点，不再被丢弃成假缺口；可选 `circ_mv` 缺记录不合成占位，Choice 既有快照三必填 status 口径不变。
- [修复] 资金材料来源标签按块实际来源标注（issue #71 审查收敛）：资金工具成功/失败说明与 `source` 一律取块内实际来源（iFinD 主源窗口不得标注为 Choice，iFinD 失败回退 Choice 时实际回退来源与首个 iFinD 失败原因照常保留），不按部署 profile 推断后错写。
- [改进] 资金研究员采纳边界收敛模型输出形态（issue #71 审查收敛）：分析正文只认非空字符串——布尔/数字/容器/空白经 `str()` 不再构成 narrative/`flow_summary` 分析（`str(True)` 不伪装成已完成解读）；选中 `flow_summary` 作为采纳正文时真实模型分析在其被固定资金事实覆写前落 `narrative` 实际保存；无效评分形状（布尔/非数字字符串/非有限数含原始 NaN）在采纳边界降级且原始值归 None，不进契约解析、不借维度/保存/API 或解析异常文本持久化；`CapitalDim` 仍为唯一评分范围权威——越界等契约拒绝经 capital 解析窄边界保留白名单采纳证据的降级维度（`adoption_evidence.outcome=contract_rejected`，不宣称 adopted、固定脱敏失败原因），证据随维度保存/API/历史链路实际持久化，无全局异常框架。
- [修复] iFinD 行业截止日期晚于严格日历请求截至日时拒绝采用（issue #71 审查收敛）：未来日期不作为当前行业、不覆盖健康 Choice 补充，实际返回日期与明确拒绝原因（`industry_time_in_future`）照常保留，不回填请求日期、不补造分类/版本。
- [修复] 财务报告渲染诚实性（issue #71 审查收敛）：财务质量表 PE/PB 行显示实际估值观测时点（有财期显示财期，否则显示观测日期并标注「观察时点」，不再显示「期间未知」，市场观测时间不冒充财期）；F1 资产负债说明沿用既有 `note` 键渲染为「说明」（内部键名不泄漏进报告）；报告尾部行业来源行与免责声明之间保留空段落分隔（不再被空白控制拼接成一行）。
- [修复] Choice 原生 10001009（登录次数达上限）后同一报告内不再重复尝试 Choice 登录：标记在持锁上下文内即时写入、等锁请求获锁后复检止损（未分派按 `authentication_failed` 如实记录）；仅限单次 ResearchRun，下一份报告照常尝试，其他认证错误不做同报告熔断（issue #71）。
- [修复] 线上旧 `fundamental_snapshot` 表缺 `as_of_date` 列导致 ORM 读取必然 OperationalError 并 fail-open：启动期按既有 ensure-column 惯例幂等补 nullable 列与索引，历史行 as_of 保持 NULL，禁止任何从 payload 文本或 created_at 推断历史财期的回填（issue #71；schema-only，不含 `scripts/migrate_fundamental_snapshot_as_of_20260708.py` 的启发式 backfill）。
- [改进] 资金研究员模型分析未形成可用评分/正文时，降级载荷留存最小脱敏证据（采纳门裁决、字段存在性、归一覆写前声明类型、归一后有限性），不含原始模型回复文本，不据此自动重试或补造评分；`CapitalDim` 新增可选 `adoption_evidence`（严格封闭契约），历史载荷解析为 None（issue #71）。
- [改进] iFinD 逐日主力净流入序列边界收紧：要求返回证券身份与单日金额口径（无证券代码列、近N日/累计滚动口径、量/股列、缺单位、外币冲突、同日冲突一律按无效响应拒绝，不静默降级），Choice 为主源时的既有资金路径不变；iFinD 主源失败回退 Choice 时保留首个 iFinD 失败原因于诊断（issue #71）。
- [测试] 新增 `tests/test_ifind_primary_migration.py`（真实探针回执经生产解析/资格/消费层的离线回归：dated/undated 合并批次、资金窗口 oracle 与缺口/T-1/日历不可用、同报告 10001009 顺序与真实锁层并发、预算预留超时隔离、缓存契约、行业冲突/元数据缺失反例）与 `tests/test_ifind_fundamental_adapter.py` 严格序列解析矩阵（错证券/缺单位/股数列/外币冲突/重复日期）。
- [文档] `docs/ifind-mcp-integration.md` 新增 issue #71 迁移语义（同批出站边界、资格边界、资金窗口、10001009 止损、行业、缓存失效、旧库兼容）；`config_registry`/`.env.example` 同步主源能力描述与边界。
- [修复] 指令检测不再把研究主体术语「买方/卖方」误判为交易指令（issue #68 字面术语反例）：情报 `_directive_hit` 与经理 `_prose_carries_directive` 共用同一最小遮蔽实现，词表匹配前只遮蔽这两个精确术语片段（原文保留用于采用与展示，合法条目如核对卖方一致预期、核验买方调研纪要不再被单字 买/卖 误拒绝），术语出现不豁免整句——混合指令（核对卖方预测后36元买入、仓位3%）与既有评级引用豁免、经理/情报豁免差异语义不变。
- [修复] 经理市场摘要现价与已采用行情同源（issue #68 P2 评审收敛）：`_market_digest` 现价改与 `quote_provenance` 同一入口——取本次共享已采用行情（复用 `valid_quote_price` 边界），不再取 `DataDim.perspective`：历史不足 20 条降级时经理三波保留已采用现价（与情报一致），历史充足但行情缺失时 DataDim 末日收盘回退价不再冒充已采用现价（现价如实为空），data 维度缺席时摘要仍携带已采用现价并如实披露维度缺失；现价锚与共享行情不一致（历史回退/缓存旧价）或缺行情时，以其计算的年线偏离/52周距离与「现价」叙述同一谓词置空不随摘要下发，现价权威口径改由三波共有 base_system 一处声明（dims 历史/缓存统计不得覆盖本次现价或缺失披露，波内不再重复）；DataDim 自身历史计算与既有 live 路径（行情与现价锚一致时叙述和派生指标照常携带）不变。
- [修复] 情报事件 outcomes/plans 槽位输入形态归一化（issue #68 真实报告反例）：真实响应把整个槽位写成单个完整字符串时，不再按字符拆成伪条目、伪造「超出上限，丢弃 N 条」披露或让指令检测被字符化绕过——单个字符串按一条完整条目采用并照常经过独立交易指令拒绝、财务阈值与评级引用豁免契约（先于缓存/贝叶斯/保存），字符串数组保持原序与既有上限语义，缺失/空一致为空，错误容器/标量（dict/数字/bool 等）与非字符串数组成员按类型与位置可见拒绝（随「内容限制披露」展示），不清洗成研究内容、不静默消失、不拖垮整个研究；情报研究员 prompt 同步明确 outcomes/plans 必须是字符串数组、不并写成单字符串。
- [修复] 评级引用豁免与引号风格解耦（issue #68 评审收敛）：`_parse_intel` 采用边界对「核验券商维持买入评级、目标价29.4元的研报原文」及其 ASCII/中文引号等价形式按合法研报引用一致保留（含贝叶斯证据条目），豁免改为「评级标签紧邻评级/评分/rating 语境（间隔仅引号/标点/空白）时遮蔽标签本身」；引号内指令（执行"36元买入、仓位3%"）、无评级语境裸标签（若业绩超预期则"买入"）与「核验/若…则」前缀指令照常拒绝，不建设通用 NLP 解析。
- [修复] 无效行情标量不再作为权威现价注入（issue #68 评审收敛）：0/负/NaN/Inf/bool 等无效标量共用 `dim_cache.valid_quote_price` 有效性边界——阶段 0 `_safe_quote` 采纳缝拒收（其余有效字段保留并披露），情报/经理/技术消息、retained facts 与派生维度按「无有效实时行情」披露处理，`quote_market_identity` 归一为明确无行情（可复用）而非身份不足；有效标量缺来源/时点时如实标注「未记录」并保守 miss 缓存。缓存与经理 provenance 的 `rule_eligible` 保留三态，未知不冒充不合格；资格文案在 `rule_eligible=True` 时只投影「合格」，quality（如 verified/conflict）与 input_reasons 单独如实携带，不再硬编码「单源数据，未独立核验」；`EventPlan`/`IntelDim` 过期「交易预案」文档字符串更新为研究核验语义。
- [修复] 统一情报行情依据并收敛事件预案职责（issue #68）：情报研究员消息构建注入本报告已采用行情及来源/观测时点/资格（零新增行情出站），搜索摘录报价明确为文献口径、无有效行情时如实披露不补造；宪法报告级投资决策义务在同一 system 提示的分区职责边界收敛（评级/目标价/时间维度/PM 七问由规则与聚合层负责，研报引用保留），经理终稿波 C 与波 A/B 使用同一市场依据（含行情 provenance）；事件预案（plans）改研究核验/跟踪动作，独立交易指令（T1 编号、N元买入、仓位百分比、引号包裹数字指令等）在解析采用边界拒绝并随「内容限制披露」可见（先于缓存/贝叶斯/保存，合法研报引用与财务核验阈值保留），GR11 对齐为仅缺失核验动作时提示；情报维度缓存核对情报契约版本与已采用行情身份（复用 field_meta 解码校验 scalar 匹配/非有限价/元数据，身份含来源/时点/单位/币种/资格），变价/跨观测时点/无行情混用/身份不足/旧契约 miss 重算，同身份与明确无行情照常复用，搜索资料与无关维度缓存不受影响，身份不足不落盘；历史报告不改写。
- [修复] 终稿研究证据不再被截断/覆盖（issue #66）：经理三波输入改按字段感知投影组织（信封+全部标量含 0/False、叙述与全部可追溯工具事实完整保留，检索摘录单独限量且省略显式标注），废除整体 JSON 前 5000 字符硬截——修复超长业务/新闻资料挤掉资金/技术维度、截断产生非法 JSON 且旧新闻数字留存与已完成研究矛盾的缺陷；技术面/资金面为受保护研究（终稿复用研究员叙述、规则标题与六维框架规则小计，经理旧段落/旧标题/旧小计不覆盖；v2 渲染时规则标题与节名完全相同则只显示单标题，不重复并列），波 A/B 注入已完成研究有界摘要（含来源/时点/单位/资格身份元组与盘面现价）；真实缺失/degraded 不改写成有效结论。
- [修复] 调度停止与市场取数收敛（issue #66）：指数与市场统计取数链（先行源+全部候选）共享任务级截止预算并落实到真正 HTTP 连接/读取（每个候选与重试前、候选内部新 HTTP 派发前（auth/throttle 后派发前复查，停止不误判为授权失败写共享缓存）及先行 SDK 源派发前（源选择后复查）读取所属调度停止 Event，停止/预算耗尽按局部隔离跳过剩余候选；TickFlow 走 SDK 自带超时，不宣称任意 SDK 固定秒退出）；SIGTERM 后调度循环即刻结束、待启股票/重试/后台报告不再启动、在途有界工作自然收尾，终态真实（被打断批次 `partial`、整体失败 `failed`，不再一律 `success`），停止日志区分「循环结束」与「全部完成」并保留超预算存活任务身份与线程栈；pipeline 批量预取与排队 Future 取消遵守同一停止契约；批量行情/名称预取的执行线程携带停止上下文。
- [修复] 任务锁与守卫按真实所有权收敛（issue #66）：存活 owner 的文件锁不因运行时长被判过期/清理（超时不等于所有权丢失，防同任务在另一锁 inode 重复执行）；进程内运行标记持锁期间不强制清理；调度器单/多任务超龄守卫区分活线程（跳过并保留身份）与已结束遗留标记（清理恢复）；`Scheduler.stop()` 同步设置本实例停止 Event，停止意图经 ContextVar+copy_context 随任务线程传播且实例间隔离。
- [修复] Web 六项过时导航/错误边界测试对齐当前隐藏菜单契约（隐藏的持仓/AI 建议/告警入口改为负断言并保留错误页可恢复断言，聊天完成徽标隐藏不误现），趋势罗盘动作改写块与长线摘要卡权重徽标的两处原生 `title` 改用既有 Tooltip 组件；治理检查不弱化，视觉不变。
- [文档] 深研文档新增终稿证据输入与受保护研究说明；自选股指南补充停止语义与锁所有权语义。
- [测试] 新增 issue66 终稿有界输入/受保护研究（含真实编排→SSE→保存→API→Markdown/PDF 垂直链与 fake 旧内容反例）、调度停止（本地慢 HTTP 真截止、受控子进程 SIGTERM/排队股/锁释放/None 对照）与晚位核心键/零值/False/晚位事实记录回归；既有调度/锁超龄测试按真实所有权语义更新。
- [修复] 深研资金链路输入与规则装载修复（issue #64，依据首份真实验证的捕获证据）：深研资金源块与共享投影不再为退役的行业资金榜合成空 `sector_rankings` 占位（实际捕获任务曾携带该空占位；生产者边界整键缺席，`include_sector_flows=True` 既有消费者不变）；资金研究员现行规则改随打包模块 `SKILL.md` 强制注入系统提示词（实际捕获系统消息曾无资金现行规则；缺失/为空时在取数与模型前显式失败，本地旧覆盖不再替换现行范围，SKILL.md 经 `.dockerignore` 例外随镜像分发并接入既有镜像 smoke 断言）；资金字段资格记录质量口径随投影透传（实际捕获记录曾被缺省重置为 `unverified`；`single_source`/`conflict` 等状态与拒绝 reasons 在同一标量前提下保留，否决不放宽）。另修复离线独立复现的既有评分适配兼容回归：数字字符串评分与 `CapitalDim` 契约同口径保留（布尔/非数字/非有限仍真实降级；真实报告原始响应未捕获，不据此归因）。
- [改进] 深度投研有效研究范围收敛为 18 项（issue #64）：股权高管研究、行业资金榜、机构持仓/股东集中度评分退役——阶段0/研究员/评分/渲染全链零出站、零退役缺口占位；历史 19 项报告保留原貌（维度契约、子报告与中文标签可读），旧 19 项/混合请求剔除退役 ID 后受理，仅含退役项受理前 400，未知 ID 仍 422；阶段0已取得的 Choice 控制人与带报告期十大股东名单随业务画像资料区按原来源与财期留存展示，不补查、不推断控制链、不评分。
- [改进] 深研资金面独立完成（issue #64）：三窗口（单日/近5/近10交易日）共同截至最近完整交易日 T，仅 T 缺数且 T-1 起连续 10 个交易日共同完整时一并回退并全程披露实际日期（as_of_date 贯穿 coverage/field_meta/金额说明/评分）；三窗口共同合格才完成，资金总分=合格 flow_score（机构侧评分与合成总分作废），窗口洞/非法数/模型失败仍真实降级；市值锚点带自身时点仅作量级背景，不构成跨日比值。
- [新功能] 深研无可追溯机构目标价时支持合法非估值完成（issue #64）：Choice 目标价查询成功、契约有效（同源/快照日 0-1 天/180 日窗口/targets 标识）但无覆盖，且基本面/资金核心正常、同报告实质非估值证据充分时，情景/结论/信号三项正常完成——valuation_basis=none、目标价/EV/收益空间/价值区间为空、结构化情景数组为空（无概率不伪造）、评级中性/低置信度观察，新报告只保留一处醒目范围说明与合格信号的中性提示（经理稿和终读的独有说明、来源、催化与独立技术限定都保留，同源的日历催化与风险原文各只展示一处）；查询错误、过期快照、证据不足仍真实降级，有效目标价路径不变。
- [改进] 深研评分框架升 v2.2（issue #64）：股权高管（equity_mgmt）与机构持仓变动（institution_change）退休，基本面剩余三项按原 25:35:20 归一（31.25/43.75/25），资金面资金流 100%，六大维度权重不变；加权聚合改 Decimal 精确计算并加总分范围不变式；维度缓存契约 v15、基本面映射 v20，旧缓存重算，报告日缓存 key 含评分口径防串包。
- [改进] 深研缓存与范围隔离（issue #64）：manager 基本面缓存与同报告 single_fetch 身份带范围位，深研（无榜/无股东）与其他消费者互不采用对方聚合；资金维度缓存采用核对保存的实际/预期截至日证据，跨收盘旧回退保守 miss 走既有刷新；legacy 机构侧 fallback 同受深研范围约束，iFinD 股东隐式出站在深研范围禁用（产品保留）。
- [改进] 深研前端（issue #64）：分析范围选择与预设为当前 18 项（退役项不再出现禁用占位），完成计数按报告自身保存范围（历史 19/当前 18）全量校验，子报告链接按实际产物渲染；历史报告股权中文标签与显示保留。
- [文档] 深研专题文档同步 18 项范围、T/T-1 资金日期、非估值完成条件与 v2.2 评分口径；相关错误说明改为真实来源（Choice），不再把 Choice 资金失败写成 push2his/东方财富不可达。
- [修复] 板块资金榜仅消费行业排行接口，不再把默认行业的个股资金表当作板块榜；取消回归测试等待新请求实际出站，避免旧请求残留计数造成误判。
- [修复] 股权完成度区分核心证据与补充资料缺口：核心证据齐全时保留补充缺口与治理评分；核心未核实、格式异常、供应商覆盖不足或模型失败仍降级，旧未分类结果保守兼容，不改写历史报告。
- [改进] 资金研究复用当期股东明细，有界补查上季并计算两期十大股东集中度变化，保留实际财期、百分点单位和单源资格；不当作全体机构增减仓或净买卖，缺项仍如实降级。
- [改进] 阶段决策直接生成规则说明，取消额外模型润色请求，保留原行动窗口、检查时点与日历兜底局限。
- [修复] 补齐组合查询的 ORM 字段与可空聚合结果、Agent 正常/预算耗尽分支的工具结果类型契约；概念归属仅拼接有效字符串，避免异常供应商字段触发格式化错误。保持数据库列规格、工具消息顺序和现有预算规则不变。
- [测试] 修复两个既有门禁测试的确定性缺陷（非运行时行为变更）：锁测试真实建立过期与 same-tick 边界前置（受控常量时钟）；流式超时相位测试与共享 loopback 夹具把 endless 自停锚点移到真实响应开始（绝对 deadline 语义保留），新增真实持槽准入等待 >5s 仍归因 `response_total` 且连接关闭的回归；产品超时预算与锁语义不变。
- [修复] 公共基本面资料不再把股东户数增减冒充机构/十大股东持仓变化：移除 `stock_zh_a_gdhs_detail_em` 户数映射与 `stock_institute_hold`（季度参数默认隐式 20051、泛化"变化"列、无行级期间证据）映射，公共 institution 块保留真实缺口，合格机构持仓仍由 Choice/iFinD 既有资格链提供；辅助表适用记录改为按行级证券代码与指标自身业务期间选择（正序/倒序/打乱行序结果一致），无代码列、无期间证据、日期字段冲突、同期多值且无披露时间可区分时保留缺口不造「最新」，快报/资金流等已发生数据排除未来期间、业绩预告目标期合法保留、同期修订按最新披露时间选择，scoped 资金流按 stock+market 逐股请求并取最新交易日值与观察时间；基本面映射版本升到 19，旧错映射阶段 0 快照不再命中、按当前契约重新取数（资本维度经核实本就不读写维度缓存），历史报告与旧缓存不回写。
- [修复] 深研资金研究员的阶段 0 复用投影（含 opt-in 独立源验证）收回既有资本需求 single_fetch 键内（与有界取数同 supplier/contract/stock/refresh 身份）：验证源失败不进缓存时，同报告重复/并发消费者不再重复出站验证，主块零重取、失败与资格证据保留、消费者各取深拷贝；补真实边界重复/并发回归与调用自身预算（`call_budget`）耐久回归，深研文档超时阶段措辞校正为五个 `timeout_phase` 取值+准入单独状态。
- [修复] 深研主动取消贯通终态与清理：共享 MCP 边界与 iFinD 同步包装按 ResearchRun 自身状态把取消形态异常（裸 CancelledError 或含其的异常组）翻译为 ResearchStopped，真实 SDK 超时不再被误标为用户取消；日线包装不再把 ResearchStopped 包装为 DataFetchError（取消不污染来源失败计数、熔断与 fallback）；阶段 0 收尾读取资料 future 遵守同一契约；API 生命周期保证已接收任务恰好交付一个终态并结束 SSE，无用户停止的意外取消保留真实失败语义，`KeyboardInterrupt`/`SystemExit` 及含其成员的异常组继续传播；有效部分报告与已知/未知用量保留，同股票门禁在真实清理后释放。
- [修复] 部署依赖固定为已验证组合 `mcp==2.3.0`（配合既有 `litellm==1.106.4`）：普通工具声明即使不含 MCP 工具也进入 LiteLLM 懒加载 MCP 导入路径，旧 MCP 1.x 在请求时因 `CacheableResult` 导入失败而 `pip check`/健康检查不报；新增 `scripts/check_tool_deps.py` 预检并接入 `scripts/deploy.sh`（安装后、停止旧服务前），失败保留旧服务运行并中止切换；不建设旧 SDK 兼容路径。
- [修复] 阶段 0 已取得的合格资金块保留进本次运行的共享上下文（金额、交易时点、窗口覆盖、来源、单位与字段资格原样），资金研究员经同一投影函数直接复用、零新增 NETINFLOW 出站；既有 opt-in 交叉验证对复用块与取数块同语义（关闭时空操作零出站，开启时主块零重取、核验二源照常，冲突保持不合格）；资金块不写入 24h 财务快照缓存，命中缓存的新报告不继承前次资金、按自身有界补查取得；部分有效资料保留有效性并如实携带缺口与拒绝元数据，身份/时点不匹配不构成复用依据。
- [改进] 模型尝试账本新增 `timeout_phase` 归因，区分准入等待、首响应（响应头+首 chunk 共用窗口）、chunk 空闲、响应总上限（配置的响应上限为实际限制时钟）、调用自身预算（小于响应上限并先到期，记 `call_budget`——调高响应上限无法修复该类失败）与报告总预算六类耗尽原因并进入报告 sidecar，排队/取消不互相冒充；新增深研取消/资金复用/超时归因/部署预检回归测试（真实入口、无网络）。
- [文档] 深研文档新增取消终态、资金复用与超时阶段归因说明及参数候选实验边界（阶段预算 25→40、取数预算 10→20、首响应 10→30 的本地确定性对照均为候选值而非生产推荐值）；`.env.example` 同步候选实验注释。
- [新功能] 深研公共 Agent 模型调用改为流式接收上游响应并完整聚合后进入原有解析、保存与页面展示，覆盖 Router、直连与既有备用路径，报告接口与载荷契约不变；单次响应上限从真正出站起算整段流墙钟（排队仍消耗报告预算），取消中断流读取并释放名额；供应商用量未返回保持未知，无 finish 证据的流不当成功，不新增流式失败转非流式的静默重试。依赖固定为 `litellm==1.106.4`（本票验收时的当前稳定版；部署需更新依赖/镜像）。
- [修复] 共享同步流式调用（limited_completion）的供应商用量现在递归保留嵌套明细（prompt_tokens_details 缓存命中、completion_tokens_details 推理），与异步 Agent 路径同口径；嵌套 Pydantic 对象不再因被当作不透明对象而丢失，缺失/显式全零/部分字段的未知纪律不变。
- [测试] 流生命周期测试的 choice 级用量用例改为真实渲染 choices[0].usage（Kimi 把用量尾包放在 choice 上）：choice-only 用例与顶层优先（两值不同）用例分开断言，并新增共享同步流嵌套用量明细回归。
- [测试] 修复 tests/test_agent_pipeline.py 在先装 litellm stub 的全新子进程中的导入顺序：stub 移除提前到全部真实 SDK 导入之前，消除 ModuleNotFoundError（模块级 xfail 保持不变）。
- [文档] AGENTS.md 新增 LLM provider 支持范围治理：Gemini 当前无用户、暂不受支持，维护者明确启用前 Gemini 专属问题只记录为 deferred，不展开当前实现 / 修复 / 验收工作、不阻塞发布、不声称已修复或已支持；影响在用 provider 的共享路径问题照常修复，通用测试与共享正确性检查不豁免，正式启用请求时重新评估。
- [文档] 服务商文档、机器人命令文档（中英）、AlphaSift 集成与完整指南（中英）的当前运行时依赖描述同步为精确锁定 `litellm==1.106.4`（带日期的历史线上复核记录保留原约束）；服务商文档注明 Gemini 渠道暂不支持，Gemini 专项发现不作为发布门禁。
- [文档] 深研文档与 `.env.example` 补充流式生命周期与护栏语义；服务商文档与中英文配置指南补充 MiniMax 固定 `temperature=1` 口径、统一温度偏好边界及配置生效/重建边界。
- [改进] Kimi 公开 API 预设与示例默认模型更新为 `kimi-k3.1-pro`：Web 新建 Moonshot 渠道默认收敛为单个当前模型（不把旧 K2.6 混入新建列表），`.env.example` 与服务商文档示例同步；已有自定义渠道模型不迁移。请求层对 `kimi-k3.1-pro`（含 `kimi-k3.1-pro-highspeed` 变体）省略 `temperature`——官方固定 `temperature=1.0`/`top_p=0.95` 等采样参数并要求请求中省略，已保存的 `LLM_TEMPERATURE` 不改写；`kimi-k2.6` 固定温度（thinking 1.0 / non-thinking 0.6）兼容代码与测试原样保留，仅存在于旧配置兼容说明。独立 Scheduler 的 Kimi Code 套餐路由（`openai/k3.1-pro`）不受影响。
- [文档] 温度配置指南（中英）与 `.env.example` 改为按服务商/模型说明温度取值口径（不再写统一 0-2 范围），并引用 Kimi K3.1 Pro 官方快速开始文档；K2.6 历史兼容排障条目保留。
- [文档] 补充模型调用优化分阶段规格：明确调用归因与技术/资金单轮分析试点、后续分析成文收敛及报告有界等待的推进条件，保留19维报告、规则交易计划和真实质量对照要求；规格不表示运行功能已上线。
- [新功能] 技术与资金深度研究改为单轮试点：固定行情/日线/已算指标/缠论结构与有界资金流、机构资料及同报告已装配的市值锚点（总/流通市值整条复用既有字段级资格记录，零新增取数，不参与启动判定）由代码经既有入口准备并在报告内去重后一次注入，两研究员各发一次无工具循环的结构化分析，模型不再规划已知取数；全无可解释资料不启动模型，一侧缺失保留另一侧解释并如实披露缺口，金额量纲仅以字段级资格记录为准（field_meta 规范 unit 且 rule_eligible，normalization_error 否决）、源级 source_unit/currency 不能推翻或替代资格，仅有货币种类不推断金额与方向，输出仍走原解析、评分与规则消费；调用模型前已取得/已计算的可用标量（含合格与拒绝资格）沿既有 retained_facts 机制留存，模型失败/取消后退化报告仍展示真实已知资料，分数保持 null；试点提示明确分区职责边界——评级/目标价/交易行动与免责声明由既有规则与聚合层负责，合格金额复用既有展示入口提供同源展示文本（原始 JSON 与资格元数据不减少），既有统计展示直接引用、等值单位展示保留原值含义与币种、未给的基期与统计子集及其推导金额不当事实，时点以已给时点/财期作解读、未给更新核验结果不声称全局最新、财期截止日不当作观测或披露时间（回滚本条即恢复两研究员的工具循环行为，保留计量与数据源修复）。
- [新功能] 深研报告的模型用量归集改为可信口径：每次真实出站的用量按供应商实际返回记录，未返回为未知、显式全零为确认消耗，二者不再混淆；日缓存命中与历史读取保留原生成运行的用量归属且不重复计账，详见 docs/model-attribution-usage.md。
- [修复] 阶段 0 已取得的个股最新概念归属确定性落入当期深度报告：数据透视维度新增可选 `concept_membership` 字段（证券代码、完整概念名、来源、查询时点最新性质与错误码），报告"盘面"小节完整列出概念名并标明来源与时点口径，不截断、不依赖模型复述；数据维度本就按报告重建（不读维度缓存），历史不足降级、模型失败或中断的部分报告同样保留该字段，仅有已验证概念名也足以让部分报告成文留存（不抬升评分或结论，仅含错误码不算可用数据），供应商错误按原因披露、不补造日期、不推断行业/客户/供应链关系；历史报告维度产物缺该字段按缺失读取且不触发补查。
- [修复] 新报告来源等级只使用 primary/news/industry/inferred/unverified：共享提示、研究员/经理要求和旧总提示不再要求社区来源标签或固定 MX+iFinD 验证字样；F10 聚合页和二手引用不能升为 primary，未知出处保持 unverified。模型残留的社区/筹码评分字段在采用边界丢弃且不补缺失占位；只失效业务维度的旧来源缓存契约，历史报告和历史来源字段保持可读。

- [修复] Choice 必要取数（财务补值、估值、机构目标价）先执行，再由 iFinD 主营/股东决定 Choice 可选缺项，合格字段不重复查 Choice；子查询共享同一绝对截止时间，慢登录后再查询不重置预算。每次调用只有一条开始和一条终态，登录阶段由子进程回执，日志失败不改变业务异常；分派后取消会释放占用的子进程和 pipe。保留原生错误码、脱敏正文与异常链，区分未分派、等锁、登录/查询超时、供应商拒绝与解析失败，本地预算不足不再提示成供应商连接故障。
- [修复] 个股最新概念归属改为独立轻量需求，在阶段 0 与财务聚合并行装配，不再排在聚合链末尾等预算耗尽；同一报告内按证券、实际查询、财期、数据契约与刷新标记单飞一次出站，已知失败同报告复用但不写入成功缓存、不阻止新报告重试，且不把一只股票的阶段概念复用给另一只；等待方使用自己的阶段/请求截止，不被更长 owner 延长；可选主营/股东失败保留原因；共享 MCP 边界按 call_id 记录开始与唯一终态、真实是否进入 tools/call、HTTP 状态、request-id、isError、文本或结构化封套的 code/subCode 与脱敏 msg/subMsg，以及 cause/context/ExceptionGroup 链；未分派也留证据；HTTP 429 只记限流，权限、登录、限流与明确额度分开；GET 405 后成功与会话关闭噪音不误判，日志失败不改变业务结果，已知凭据裸回显不落日志；智谱复用该取证，MiniMax 只补关联证据且不改渠道与计费地址。
- [修复] iFinD 业务封套已返回的 subMsg 与 msg 一起区分权限、鉴权、限流和明确额度；仅有数字 subCode 时不猜测原因。
- [改进] 独立 Scheduler 的 Kimi Code 示例明确指定 K3.1 Pro 与 low 推理强度；Kimi 将第三方请求中的 medium 映射为 high。
- [修复] 合格 iFinD 财务字段按字段省略 Choice 重查：单项缺项不再迫使其他合格字段重查；Choice 缺口只允许在同财期内补位，不因另一字段财期更新而丢掉已合格的 iFinD 字段；估值/目标价/行业 Choice 查询保留，单一 iFinD 来源不标记为已核验。
- [修复] 社区评价不再作为必填或计分来源：深研提示词删除必填社区讨论章节与社区工具调用要求（保留社区传闻不能确认事实的分级规则）；search_clue_hype 不再查询雪球，社区链接不计入炒作分；报告不再要求 Xueqiu/X/Reddit 取数。
- [修复] 文档与设置页不再把 Anspire/SerpAPI/Bocha/Brave/SearXNG 搜索写成可用配置：完整指南（中英）与设置描述改为退休说明（残留配置仅兼容读取，不触发请求），不再指导配置 SearXNG 公共实例；ANSPIRE_API_KEYS 只描述为 Anspire 大模型网关密钥。
- [修复] 搜索渠道收敛为套餐入口：线上 MiniMax、本机同位置智谱 Coding Plan；SearXNG 公共实例自动发现、html_scrape 搜索回退、Bocha/Brave/SerpAPI/Anspire 全部退休，残留 Key 与旧配置不再触发请求，失败不回退其他渠道；网页正文阅读能力保留；设置页与每日分析工作流不再展示或注入退休渠道。回滚须使用仍禁用退休渠道的配套版本：公开探针与公共实例无需 Key，仅不恢复凭据不能停用，不能直接回退会重新启用公开工具的旧版本。
- [修复] 个股最新概念归属改用 iFinD 适配入口（get_stock_info 返回 concept_membership：证券代码、概念列表、来源与"最新"时点性质），退役东财公开概念/成分股与同花顺概念网页探针（verify_supply_chain_evidence 工具、EastMoneyProbe/ThsAkshareProbe 与默认双源校验器删除）；概念标签不再写成客户或供应链事实，候选表以概念归属列替代"双源状态"占位，无数据/拒绝/超时按原因披露不补造日期。回滚须使用仍删除公开探针的配套版本，不能直接回退会重新启用东财/同花顺探针的旧版本。
- [修复] 完整关闭筹码分析与社区评价能力：停用东财/Tushare 筹码取数、历史行情估算回填、共享快照装配、chip_structure 占位回填与模型补造，退役雪球热帖、雪球报价/搜索/热榜旁路与 X/Reddit 社区入口（删除 search_market_discussion 工具、AgentReachService 雪球渠道、SocialSentimentService 与 XSearchProvider）；资金流、机构持仓与机构评价保留并继续披露真实失败。回滚须使用仍停用筹码估算与社区入口的配套版本，不能直接回退会自动启用公开筹码工具或日线估算的旧版本。
- [修复] 六维评分 v2.1：资金面移除筹码指标后资金流/机构变动按原 34:33 归一（资金流80+机构20→50.45），情绪面仅机构评价（100%），退休项不补 50、不算缺失；六维维度权重不变，评分版本 bump 至 v2.1，维度缓存契约 bump 至 13，模型返回筹码/社区字段在解析层丢弃不再形成事实或分数。
- [改进] 报告、模板、通知、运行流与设置页不再出现筹码/社区区块及"缺失/待接入/N/A"占位，历史报告按自身版本回放不重写；ENABLE_CHIP_DISTRIBUTION 与 SOCIAL_SENTIMENT_API_KEY/URL 配置项移除，残留配置安全兼容读取不触发请求，无需补新 Key。
- [修复] 经理操作决策表统一由规则作战计划生成，不采信模型自拟矩阵；所有经理文字出口按交易动作块保守回退到规则或研究员内容，不再以价格、字符距离或角色配对判断指令是否合法。提示词同步只要求事实分析与定性解释；事实数字保留，交易语汇块即使复述正确计划也回退。作战计划对非正/非有限点位、异常支撑与ATR保留观察原因。
- [修复] 六维评分事实按待补指标优先保留相关字段（股权/情绪缺项优先 research、宏观缺项优先板块资金），大对象下钻两层按信息长度保留简短证据（控制人、公告来源），大块序列（如十年财务序列）按需省略并逐字段披露。
- [修复] 技术研究员共享事实注入补齐 MA20、支撑阻力（复用数据透视计算入口）、最新收盘及真实数据日期与日线实际来源（SharedContext 新增 history_source，含同次研究采纳路径透传），不再概括为装配时间；六维评分事实在大对象下按子键保留核心字段与相关证据，不再整块删除；情报条数超限丢弃数量写入报告「内容限制披露」随保存并在渲染展示（IntelDim 新增 truncation_notes，维度缓存契约版本 bump 至 12）。
- [修复] 六维周线过滤改按交易日期 W-FRI 归并周收盘（每周最后有效收盘，复用趋势罗盘既有重采样），不再对 5 日收盘求和；共享快照 260 根日线不足 200 周时按需有界补取一次（load_history_df 新增 min_records 门槛，短历史缓存不再误命中长请求），失败或上市不足时保留明确缺口，不放宽 200 周门槛。技术研究员优先复用同次研究共享快照的行情事实（缠论引擎直接使用共享日线、任务文本注入现价与日线摘要），禁止把局部缺项说成整套行情缺失。
- [修复] 情报解析不再按 200/100/80 字符静默硬截根因四要素、事件、结果与预案正文，合理长度句意、数字与来源完整保留，第 5 条以上结果/预案与第 7 个以上事件不再丢弃，极端超长才按大界截断并明确披露；未来事件与预案改为日期/事件/可能结果/应对预案四列表格（单元格竖线/换行转义），结果与预案数量不等时不逐项配对，两种深研模板共用同一表格片段。
- [修复] 六维补充评分不再覆盖已有研究员评分：LLM 只补真正缺项、失败或返回空时保留 80/76/72 等已采用值，缺口文案区分模型不可用、调用失败、输出截断、响应无效与缺依据句，不推断欠费；评分事实改为整键有界序列化（恒为完整合法 JSON，省略字段明示），单次调用超时继承全局配置上限并受研究剩余预算限制，预算耗尽不再发请求，移除写死的 90 秒常量。
- [修复] 作战计划统一条件买入方案的计算语境：止损改为相对首批入场锚（MA20/1.5×ATR 孰近下沿）计算，不再与现价锚混用；入场、补仓、止损、止盈不满足同一多头方案价格关系时明确保留观察、不输出可执行点位，入场计划与风控文案区分未持仓条件买入与已有持仓参考边界。
- [修复] 股权资料缺口兼容模型返回的 item 对象并保留可识别文字；供应商缺口在校验后统一合并，避免整维校验失败丢失有效研究，真实缺口仍披露并停用评分。
- [改进] 默认 MiniMax 模型切换为 M3.1-Flash，全局请求按 MINIMAX_REASONING_EFFORT（默认 low）设置推理强度并保持 thinking 开启；基本面专项研究预算默认值和上限放宽到 300 秒，页面等待 330 秒，超时保留部分报告并刷新历史，历史刷新失败不再误报生成失败。
- [修复] 基本面验收脚本等待时间与报告预算对齐；MiniMax 设置页新建渠道默认选 M3.1-Flash，并按官方公开价格估算该模型用量，不将其记为零成本。
- [改进] 独立 Scheduler 可通过 SCHEDULER_LITELLM_CONFIG 加载单模型 YAML，启动与任务重载均沿用该模型，普通分析和 Agent 保持一致；无效配置明确失败，不跨模型回退，API 保留原模型配置。
- [修复] 股权研究员把 JSON 数组字符串或带 items 的包装对象在适配边界解包后再过严格条目契约；股东、高管、变动三个列表统一防御，空对象、无法识别形状记为该列表具体缺项，不再拖垮实控人等已取得核心资料，可选变动缺项不降低章节状态，提示词同步明确三个列表的条目结构与空列表约定。
- [修复] 数据局限按采用结果区分：财务指标写明已取得与缺失项，不把部分来源失败写成全部无数据，“快照不缓存”等实现细节移出用户可见文案。筹码分析已随本批关闭，不再有估算来源披露。
- [测试] 本地可控 HTTP 服务验证单次模型响应上限（最小 10 秒钳制）确实作用于真实传输读取，调用者更短预算与排队后剩余预算仍然优先。

- [修复] 财务取数失败按受影响字段保留数据源与具体原因，报告以中文说明登录、权限、额度和超时问题；区分查询失败与成功空值，不影响有效字段或放宽核验资格。
- [修复] 日线缓存按分析时点的已完成交易日复用，慢首选源保留备用源预算；同次研究在剩余预算内复用同一时点历史，超时任务不回写已返回上下文。
- [修复] iFinD 股东查询使用已披露财期并核对实际回传期；未知财期、错配名单和合计比例不再补成有效股东明细。
- [修复] 业务章节仅在核心经营资料不足或研究未完成时限制整章，局部缺口保持具体说明；空情景不再误报概率已归一化，缺目标价时说明受影响的情景、结论和信号。
- [修复] 深度投研财务表格与后续正文保持独立，历史报告读取与下载同步修正“盈利质量”被吞入表格的问题，保留存储原文和代码示例。
- [修复] 区分Choice机构目标价查询失败与成功空窗口，按登录、权限、额度、超时或连接原因提示；失败不采用残留目标价，其他接口失败不误判目标价覆盖。
- [修复] Choice登录和字段查询错误码安全传回主进程并记录诊断日志，保留现有报告/API错误分类，不传输或记录账号密码及SDK原始报错。
- [文档] 补充共享Choice账号的API与调度同进程启动方式，说明旧启动来源停用、错峰及报告重新生成要求。

- [修复] 研究模型返回非法字段或研究提前结束时，基本面与深度投研共用恢复逻辑保留已取得的公司、主营及股东资料，维持严格校验和无评分降级，业务失败可重新生成。

- [修复] 深度投研中断收尾保留已完成研究结论；取消后停止行情、搜索及供应商回退，并等待真实取数线程清理后解除同股去重；拒绝 iFinD 财务响应中明确冲突的交易所身份，保留已取得资料及既有数据资格。
- [修复] iFinD 当前财务使用单次明确范围逐期查询取得实际财期，避免动态“最新一期”标签无法确认财期而始终回退；不从请求补造日期，未知调整口径仍保留限制。
- [文档] 汇总 iFinD 优先版本的上线配置、套餐搜索替代、进程内模型限流、Choice 共享账号及回退步骤，修正 ADR 中过时的实现状态。

- [改进] 深度投研以实际章节状态说明研究完成情况，有效资料先于限制展示，取消“降级占位”和“省钱模式”表述；未形成评分输入不再误称数据源未接线，财务核验、财期及单位中文化，历史、子报告与下载保持语义一致，补齐全维本机验收入口（#31）。

- [修复] 深度投研按唯一运行标识主动取消，等待实际在途清理后结束并保持同股去重；关闭页面只断开监听，原任务继续进入历史，前端明确显示取消中与连接中断（#30）。

- [修复] 深度投研采用包含排队与取数的有限总预算，到期停止后续工作并保留有效资料，区分模型超时、额度等待和研究预算；失败响应不再进入叙述、评分及合成正文，复用规则正文减少纯润色请求（#29）。

- [修复] 所有模块的同步、异步及流式模型请求共享进程内并发额度，等待消耗调用预算，流式关闭后释放；移除整段研究占用额度，非法并发配置明确报错，跨进程仍独立计数（#28）。

- [文档] 发布[进程内模型并发与深度投研执行体验规格](https://github.com/SkillingX/daily_stock_analysis/issues/27)及4张逐票提交、逐票验收的实施工单，明确全模块共享额度、研究预算、取消与断线、部分报告提示及验收；跨进程协调留后续专项。

- [文档] 明确部分报告与主动取消的领域语义，区分有效资料保留、研究未完成及页面断线；对应执行行为待后续实现与验收。

- [改进] Choice 支持默认关闭的强制登录配置，供共享测试账号错峰使用；认证失效释放本地会话，后续请求重新登录，保持凭据脱敏和既有超时边界。

- [修复] 产品及股东明细经过深度投研护栏后，复用 JSON 严格契约校验恢复数值记录，避免字典与数据类不兼容导致重解析失败。

- [改进] 停用 Tavily；支持显式复用智谱 Coding Plan Key 替代 MiniMax Web Search 对应位置，保留其他搜索工具顺序、失败回退和历史报告来源；设置接口脱敏只读 iFinD 与遗留 Tavily 凭据。

- [新功能] 支持显式选择 iFinD 为六项当前财务主源，按最新有效财期由 Choice 同期补缺和核验；来源、资格与缓存同步，年报、估值、资金和目标价保留 Choice，主营及股东明细沿用 iFinD。

- [文档] 记录供应商对 iFinD 加权 ROE 不输出合并报表参数的说明，区分指标参数缺省、数值缺失与调整口径未知，不要求接口补造不存在的参数。

- [文档] 明确 iFinD 常驻服务的持久配置：本机自动读取私有根 `.env`，生产使用部署环境或凭据配置，无需每次启动临时注入 token。

- [修复] 保留 iFinD 主营分产品表的逐行换行，避免基本面及深度投研报告把多条产品记录合并为一行；回归覆盖保存后报告的实际表格行数。

- [新功能] iFinD前十大股东名称、股数和个体持股比例按实际证券/财期/排名接入既有股权报告；正确处理亿股与%倍率，保留Choice资料，错期、重复身份及不完整名单明确降级。

- [新功能] iFinD分产品收入、成本与毛利资料按真实证券/财期/排名接入现有主营章节，保留Choice资料及模型失败后的有效明细；覆盖和单位缺口如实披露，不新增评分。

- [新功能] Choice主源下可显式启用iFinD六项当前财务补值及默认独立核验，基本面/财务/深度投研保留主值、对照证据和失败原因；按本部署约定将A股“元”视为人民币，报表/调整口径不足仍标不可比，不改年度评分。

- [文档] 形成 iFinD 补充 Choice 的正式规格，明确默认六项财务核验、主营/股东范围、数据资格与报告验收边界，并完成独立 reader testing。
- [修复] 配置查询接口对 Choice 账号密码执行服务端遮罩，兼容环境变量与本地文件来源，保存遮罩值不覆盖真实凭据；展示保留变量引用原文，阻止dotenv插值将凭据带到其他字段。

- [改进] Choice 支持部署账号密码登录，保留本机设备文件模式；缺半项或不支持的凭据字符明确报错，保持单会话、不强制踢线及凭据脱敏。
- [文档] 根据供应商答复修正 Docker 激活前置条件，记录分产品、客户供应商与机构持仓实测及报告接入边界。

- [修复] 深度投研接通 Choice 同期资产负债、行业、主营及前十大股东资料；机构目标价综合值保留来源、日期和180日统计窗口，不冒充概率期望值，缺数据时明确降级。
- [修复] 修正维度完成计数、缺资料仍标正常、均线关系及金额精度展示；数值事实使用规则正文，技术点位明确为独立模拟参考；核心依据不足时禁用经理分节改写，保留研究员原始证据，防止分节重新引入综合买卖动作。

- [文档] 通过沪深京三股共30组日样本对照公开同口径金额，确认当前Choice CSD NETINFLOW原值单位为人民币元；按人民币元接入日及五/十交易日完整窗口金额。

- [测试] Choice 本机深度投研验收默认运行全维度并强制刷新，局部测试需显式指定维度，避免将省钱模式样本误当完整上线验收。

- [修复] 资金累计只接受完整交易日窗口，Choice 资金工具披露日期与缺口；已确认 NETINFLOW 人民币元口径，经理全局摘要、操作矩阵、最终 API 结论不能绕过缺数资格，保留有效独立研究。

- [修复] Choice 年报驱动财务与业绩报告，修正现金流/权益错层、期末权益冒称加权 ROE、零值丢失和负债分档顺序；财务页面支持显式刷新并保留真实来源与披露日。
- [修复] 资金累计只接受完整交易日窗口，Choice 资金工具披露真实日期与缺口并保留板块数据；NETINFLOW 按人民币元处理，缺失窗口金额及评分不可用，降级/未选择维度不被经理终稿改写为确定结论。

- [修复] Choice 年报驱动财务与业绩报告，修正现金流/权益错层、加权 ROE、零值和负债分档；PE/PB 统一质量校验，缺数报告明确 partial 且可重试，Choice/legacy 刷新穿透年报缓存，保留真实来源与历史版本。

- [新功能] 接入可选的 Choice 原生财务/估值快照，按来源隔离缓存；Choice 策略停止 MX、iFinD、Choice MCP、Fuyao，并用受控子进程终止卡住的 SDK 请求。
- [修复] 板块报告按实际板块总数校验排名，避免公开来源超过 200 个板块时有效报告被 API 拒绝。

- [新功能] 通过 ENABLED_MARKETS 统一限制新个股操作；禁用市场的历史报告、组合和交易仍可读取，组合只使用已有价格。

- [文档] 建立数据渠道、来源家族与财务日期术语，形成 Choice 接入、A 股准入及旧渠道停用的规格、四张子工单与验收边界。

- [文档] 明确方案与施工的最小复杂度原则，协调错误处理与复用边界，校正本地运行命令、日志路径及审查工作流说明。

- [修复] PR 静态检查移至只读 pull_request，标签/说明与不可信代码隔离；AI 审查显式启用并仅运行可信 base 脚本，fork 跳过且不误报通过。

- [修复] 深度投研事件与术语改为标准 Markdown，股权资料保留详情与来源；历史详情、子报告和下载统一兼容旧标签/对象格式，保留原文件与代码示例。

- [修复] 深度投研取消缺少依据的价格倍数估值，结论与信号同步降级；强制刷新贯穿财务缓存，当前行情派生维度重算，部分报告不再固化为成功日缓存。

- [修复] 财务核心数据先于辅助资料独立保留，源额度与协议失败向报告披露且不缓存业务失败；Fuyao 补值与校验统一使用官方 GET 接口及实际报告期。

- [修复] 合并前回归修正股东指标的单位误判，为交叉核验保留 Fuyao 补值后的预算，终止持续慢 HTTP 响应读取，并把业务画像提示词随 Docker 源码交付。

- [修复] 基本面、个股财务和个股板块报告统一 Markdown 强调，兼容历史字体标签；修复业务内部字段名外露与列表粘连，历史基本面详情和下载同步排版且不改原文件。

- [修复] 基本面研究为最终生成保留预算，收尾与格式修复禁用工具并拒绝截断结果，业务证据缺失如实降级；刷新绕过业务缓存，提供真实 API 生成与重读验收入口。
- [修复] 基本面业务画像聚焦主营、产品和竞争资料，保留来源链接与日期，使用专属提示词并在报告披露业务资料缺口。
- [改进] 提供 GLM-5.3 中档推理 YAML 示例与基于真实 Agent 适配器的脱敏模型请求复跑入口。
- [文档] 配置工程技能的 GitHub 工单、默认分流标签及单上下文领域文档约定。
- [修复] 基本面报告统一研究时限，关闭有预算模型请求的嵌套重试，保存并提示部分结果；搜索逐维度补查、无 Key 公告抓取恢复，财务取数为 MX/核验保留预算并补齐新浪已知指标元数据。

- [修复] 将既有 `LLM_STREAM_RESPONSE_TIMEOUT` 应用到 Analyzer 的流式与非流式 LLM 请求；大盘上下文超时后使用模板回退并继续个股分析。
- [chore] 现有 CI 与类型契约门禁增加手动候选验证入口；手动 CI 同样覆盖 Web 构建，保留原 PR/push 触发条件。
- [测试] 财务报告集成回归固定报告时钟，保留完整品质、评分、API/历史序列化与 Markdown 断言，消除独立构建跨秒产生的误报。

- [修复] 金额规范化保留亿美元、亿港元、万日元等外币单位的倍率，拒绝无法完整识别或相互矛盾的单位，避免等价金额被误判为跨源冲突。

- [修复] 财务字段区分指标水平、同比变化和复合增长率，拒绝异定义输入进入跨源高置信核验及健康评分；MX/AkShare 同比预筛复用集中身份判定，保留归母净利 YoY 零值、负值，并隔离旧财务资格缓存。

- [新功能] 基本面专项支持显式刷新所选股票的财务缓存并追加报告版本，保留历史；并发版本按创建时间与ID稳定排序。

- [修复] 专项与双轨财务报告追加取得、规则可用和评分组件覆盖率；冲突及口径无效字段不进入相关规则，历史无品质报告明确未核验。

- [修复] 基本面按四项财务指标补缺，优先采用已取得的主源财报字段，备用取数和跨源核验共享实际阶段截止时间。

- [修复] 将采用值与字段来源、核验状态绑定，禁止冲突和未证明口径的财务字段作为普通补缺事实。

- [修复] 跨源核验保留全部读数并检查所有可比对，披露少数源冲突、来源家族与失败证据，限制未知时间佐证并隔离核验开关模式缓存。

- [修复] 财务核验同时解析表头与数值单位，以 Decimal 规范金额和百分比，保留原始证据并拒绝未知单位、矛盾单位及不一致币种的高置信核验。

- [修复] 财务核验按源响应实际报告期选值，分别保留请求期与实际期，限制未知或异期的同期验证，并纠正估值口径标签。

- [修复] 基本面财务适配器统一解析转置表与行式备用表，按已确认最新期读取增长、盈利及金额，保留缺口并拒绝旧解析缓存。

- [修复] 基本面共享快照与报告保留合法零值，映射规范市值字段，并跳过旧映射缓存。

- [改进] 深度投研报告卖方笔记体 v3/v4（对标 WorkBuddy 五段式 v2 + 603690 实报审计）：P0 修 4 个格式 bug——节标题重复渲染（结论/盘面/走势节首粗体行与 ## 行重复）、论点标题硬截断成残句（改句读边界截断+strip 尾部标点）、亏损股 PE(TTM) 负值无意义（改显示「PE：亏损不适用｜PB x.x 倍」）、事件日期脏乱（未闭合括号/超长收口清洗，「未知(按A股规则…」→「未知」）；P1 首屏新增评分区间条（五档标尺 0-30 强烈看空/30-45 观望偏空/45-60 中性/60-75 偏多/75+ 强烈看多 + 生成后 1 个月结算验证日期，全规则计算）+三条赚钱路径（按确定性降序带胜率估计）+按持仓状态的操作决策矩阵（空仓/持仓高位/被套/短线/基本面投资者分行）+模拟盘台账编号体系（T1-0 基准/T1-L 左侧/T1-R 右侧/T1-S1 减仓止盈/T1-SL 止损）+三情景「触发条件（可验证）」列+时间层级改两列表格+六维每维度「——小计：定性」；经理终稿波 B 契约扩 money_paths/decision_matrix/scenario_triggers、波 A 扩 dim_verdicts（单字段缺失只降级该块，报告永远能出）；intel 研究员事件预案强制引用台账编号联动、无条件离场事件标「一票否决」；technical/capital/sentiment 研究员 narrative 强制含硬数字（根治评分表「研究员评分 38.0」裸奔，fallback 改「未附论据，低置信」）；删除前端无效裸锚点 `<a name=sec-*>`（react-markdown 丢弃原始 HTML，锚点从未生效且成文本噪音）+目录改纯文本；估值口径尾巴预拼变量收口（修 trim_blocks 吃换行导致的列表粘连）。E2E 实报：603690 全要素产出（论点标题不再残句/触发条件列真实填入/事件预案带编号联动）。单测 +16，全套件 303/303
- [新功能] westock（腾讯自选股）数据源接入：`data_provider/westock_fetcher.py` 包装本机官方 CLI `~/.local/bin/westock`（签名层：财务三大表/筹码分布/融资融券/股东户数，Markdown 表解析状态机）+免鉴权公开端点无凭证保底（qt.gtimg.cn 行情快照/fqkline 日周月 K 线，GBK 解码+v_ 位置字段）；A 股 6 位码市场前缀映射（6/9→sh、0/2/3→sz、4/8→bj）；所有 get_* 失败静默返回 None 对齐多源 fallback 纪律；真实 CLI 冒烟 5 项（603690：筹码均价 24.27/获利盘 2.66%/集中度 5.39/融资余额 3.94 亿/股东户数 98087 序列）+CLI 缺失降级测试
- [改进] 深度投研报告升级研报体 v2（对标卖方深度研报格式）：新增「基金经理终稿」叙事层（`manager_writeup`，3 波 LLM 独立容错——波A 标题定调「股票深度投研：定性短语」+内容概括四句式[定性→判断公式→成立条件→跟踪清单]+11 个观点式节标题；波B 主干四节[投资判断/盘面解读/三种世界观/估值锚]四段式论述；波C 七维度节论述），全部数字事实注入禁止改数；新模板 v2（头部评级条→内容概括→目录[锚点跳转]→一投资判断→二怎么赚钱[点位表]→三盘面解读[根因四要素]→四走势推演[情景表+时间层级+事件预案默认折叠]→五估值锚[EV+贝叶斯]→六六维论据表[一句话放宽 80 字+宏观指标]→七分维度深度[9 节观点式标题，业务/财务/产业链/消息/资金/技术/情绪/中美/股权]→附录[子报告索引+护栏+历史观点同日去重≤5]）；LLM 缺席自动全降级（规则标题+研究员原文），批量桥接（skip_narrations）不受影响；旧报告走旧模板渲染零影响。渲染层修复：dict/JSON 字符串递归中文格式化器 `cn` 过滤器（根治业务画像 JSON 裸奔）；v1 模板「报告结论」重复块在 v2 绝迹；研究员 Pydantic 报错原文收敛为「数据校验未通过」（堆栈进日志）；术语表 +3（inferred→推断/data_gap(s)→数据缺口）；情景名表格内中文化（乐观/中性/悲观）；子报告切分改 `<!-- dim:{id} -->` 标记（观点式标题下锚点不再固定，旧报告回退锚点切分兼容）；`_zh_polish` 机器行保护（dim 标记/锚点名/链接行不做术语替换）；**根治 JSON 裸奔的契约层修复**：BusinessDim 四字段（经营模式/主营产品/行业地位/龙头对比）真正落 Dict 注解（SCHEMA_VERSION 6→7 使旧 str 缓存显式失效，generic_parse 对 Dict 注解原样放行——v6 时代 str 字段被 300 字符截断成永久无效 JSON 是裸奔根因）；coerce 兜底截断 300→2000 且保持合法 JSON。单测 +22（manager_writeup/render v2/契约回归），全套件 121/121
- [改进] 深度投研报告投资人可读性打磨（300623 捷捷微电实报驱动 9 项）：① `_format_cn` 键名专用中文化表（value→数值/source_grade→来源等级/change_pct→涨跌幅/大盘指数代码→中文名等 28 键，结构键与正文替换分离）；② 财务指标块专用渲染（盈利/成长的 {value,score,label} 结构 → 「ROE（净资产收益率）：7.9%（评价：偏弱）」，内部 score 不再外露，剪刀差独立成行）；③ 贝叶斯链投资人可读行（先验 0.2695→「先验胜率 27.0%」，Edge 收敛两位）；④ 经理终稿标题去冒号（`深度投研：中性观察：期望上行…` 双冒号→逗号）；⑤ 写稿规范加第 7 条「数据缺失必须给补齐后看什么的具体建议」（子维度不再干巴巴说缺什么）；⑥ 点位表下「📌 怎么读这张表」白话注释（理想买价=深度回调参考价非追高建议）；⑦ 估值节加「术语速查」折叠（EV/先验后验/Edge/财务健康分白话）；⑧ PE(TTM) 显示收敛 1 位小数、六维明细每维度分段；⑨ 治本：business 研究员 parse 递归剔除 index_environment_for_context_only 噪音键（大盘原始数据块喧宾夺主）；intel 研究员 event_calendar 加时间锚（只列当前时点之后事件，禁列已过去年份——根治「2024 年年报」陈旧事件）。单测 +7（含键名翻译/指标块/噪音键剔除），全套件 127/127

- [新功能] 个股财务分析模块（/financial-analysis，菜单在基本面分析之后）：盈利质量（ROE/毛利率分档）→ 成长质量（营收/净利增速剪刀差，增收不增利自动扣分）→ 财务安全（fuyao 资产负债表现金流：真实资产负债率+利润含金量）→ 估值（PE 分档，亏损股自动切 PB 口径）；fuyao income/balance/cash-flow 三接口拉**最近 4 年年报序列**（24h 快照控频）出多年趋势表；四维度加权健康分（30/30/20/20，标尺 50=减持/65=关注/75=持有）；缺数据记缺口不硬算；端点 /api/v1/financial-analysis（fa_ 白名单）；前端 FinancialAnalysisPage + 菜单 + 双语 i18n；报告沿用排版层（红色双保险/分点/盘古空格）。E2E 茅台实证：健康分 64.8，4 年年报趋势表、剪刀差 -3.32%、PE 19.32 真实数据。另：主菜单屏蔽持仓/AI建议/回测/告警（郑希此前已隐藏）；深度报告渲染层中文化（38 个英文 token 映射，专业名词保留，附录索引带中文标签）
- [新功能] 基本面分析模块（/fundamentals，A股分析菜单按需求仅隐藏、路由保留）：复用 business/sector/financial 三研究员 Skill 出专项报告（经营模式/主营产品/行业地位/与龙头和大盘对比 + 财务体检），同步生成约 1-2 分钟（研究员并行+dim_cache 24h 快照红利），报告头无评分（决策）；落盘 reports/fundamentals/ + SQLite fundamentals_reports 表；端点 /api/v1/fundamentals（generate/reports 列表/详情/markdown 下载/删除，report_id 白名单 fd_ 前缀）；前端 FundamentalsPage（历史侧栏+表单+报告渲染+下载）；E2E 实票产出真实业务画像（搜索受限时诚实标注 inferred 与 10 项数据缺口）
- [新功能] 研究员 Skill 化（19 维，双件套）：每位研究员 = 独立 SKILL.md（researchers/<id>/，category=research 与交易策略隔离）+ 独立代码模块（src/deep_research/researchers/，工具子集/契约解析/类型矫正各归各员）；registry 注册表统一分派（新增研究员=一个模块+一条记录，编排器零改动）；新增基本面研究员（业务画像：经营模式/主营产品/竞争地位/龙头对比，实票产出真实业务分析），F1 正名为财务研究员，18→19 维；子报告头部自动生成自引用查看/下载链接（报告带链接闭环）；schema v5
- [新功能] 基金经理-研究员多 Agent 架构（方案 v3，18 维）：新增 5 个专属研究员 Agent——技术（缠论/支撑压力/MACD-RSI/波浪，计算类工具）、资金（流向/机构持仓/筹码结构）、情绪（机构评价+社区评价，来源等级强制）、股权架构及高管（同花顺数据源双通道，缺数据不编造）、中美竞争（从供应链 Agent 拆分，出口管制/制裁/双链位置/替代进度）；与既有消息面(intel)/供应链/基本面(F1)/板块(F2)研究员构成八大研究员。探索池 5 线程 + 全局 LLM 并发信号量（`DEEP_RESEARCH_LLM_CONCURRENCY` 默认 3，MiniMax 限流保护）；研究员产出直供六维评分（技术/资金/情绪/股权 评分=详情同源，降级自动回退规则分）；基金经理=编排器（分派）+终读结论（汇总，已存在）。段五新增 5.7 中美竞争/5.8 股权架构与高管；schema v4。实票 E2E：18 维全产出、技术与中美研究员真实产出（技术分 40/适用性判定）、信号量限流生效；资本/情绪/股权在搜索源受限环境如实降级（环境治理后自动恢复）
- [新功能] 深度分析报告骨架 v2（方案 v2.1 五段式，用户定稿 2026-10-02）：报告重心从预测转向基本面投研——一、结论（v2 总评分+操作指令+模拟盘声明）；二、盘面解读（结构判定+根因四要素）；三、走势预测（事件日历+三情景+时间层级 1天/1周/1月/1季条件目标位）；四、六维评分总表（六维×细分指标×权重/总结/打分→加权总分）；五、详情分析（基本面30%居首：F1 财务四框架+F2 板块+供应链；消息/资金/技术/情绪/宏观逐指标给分依据）；六、交易参考（择时类折叠置后）；附录子报告下载索引（查看+下载双链接）。**评分框架 v2 单一评分源**：六维（基本面30/情绪15/资金15/消息15/技术15/宏观10）×14 细分指标，段一评分=段四总分=贝叶斯先验输入；打分纪律：缺数据强制中性50+low+缺口明示不编分；技术面=缠论结构（ChanLunEngine）+趋势罗盘周线过滤（derive_l0）+支撑压力/MACD/RSI。**维度 11→13**：新增 F1 财务与基本面（消费 fundamental_context 的 growth/earnings/institution 三个零消费数据块）、F2 板块分析（`lookup_industry_policy_lean`+行业基率）；intel 重定义消息面三分区（根因四要素/未来事件日历+预案/消息分层）；scenarios 加时间层级。**自反思雏形**：`recommendation_journal`（操作指令）+`score_journal`（评分快照）双表 + `scripts/replay_journals.py`（T+1 限价撮合模拟盘回放 + 评分 vs 未来5/10/20日收益 Spearman，样本<30 不出结论）。dim_cache 加 schema_version（契约变更必失效缓存）。E2E 抓修 3 项：全 None 基本面结果固化缓存 24h（缓存污染）、缠论 df date 列类型、LLM 打分 JSON 提取（think 块/夹带文字）。评分 v2 测试 14 个，全套件 154/154
- [改进] 阶段 0 基本面快照缓存（`dim_cache` 通用 `load_snapshot/save_snapshot`，24h TTL）：探针实测阶段 0 四路并行取数 wall 25.0s 中基本面独占 25.0s（history 11.8s/quote 5.4s/chip 4.9s 被并行隐藏），基本面日内不变故缓存——web 热跑 stage0 25.0→11.8s（-53%，现瓶颈为日线网络回源）；行情/日线/筹码刻意不缓存保新鲜，空结果不缓存保留重试。稳态全景：web 日缓存命中 17ms / web 维度缓存热跑 ~40s / 每日桥接单票长线段 13.6s（快照+维度缓存+skip_narrations 三红利叠加，16 只并发 2-3 约 2 分钟）。回归测试 +3（roundtrip/TTL/命中不触 fetcher），全套件 150/150
- [修复] 双轨引擎积压改动审计 3 项（审计 B1-B3）：① 波次 3 重写引入的 scenarios 缓存命中回归——dim_done 双重推送 + store_cache 刷新 saved_at 导致 TTL 被静默改为滑动续期，恢复 from_cache 守卫；② 批量桥接（skip_narrations）会把空叙述的 scenarios payload 写入维度缓存、web 端缓存命中后跳过重叙述导致报告情景节无叙述——orchestrator 新增 `cache_exclude` 按维度排除（桥接排除 scenarios；探索/评分维度 payload 叙述无关照写，批量缓存红利保留）；③ 子报告端点 `?download=1` 此前只存在于 docstring——FileResponse 未读 query 参数，现按参数附带 filename 触发附件下载。回归测试 +3（单次 emit/TTL 不滑动/排除语义），全套件 140/140
- [新功能] 每日分析长线段接入双轨引擎（A 股收敛单实现，开关 `ENABLE_LONGTRACK_DUAL_TRACK` 默认关）：同一股票从此只有一套长线结论——A 股自选股的五段式长线字段改由双轨引擎长线子集产出（`src/services/longtrack_bridge.py` 直调编排器 `dims_filter={supply_chain,intel,six_dim,bayesian,scenarios,conclusion}`，不持久化 deep-research 产物、不污染 web 历史列表），失败/降级/非 A 股自动回退内嵌 `research_framework_integration` 并标注 `longtrack_source`（dual_track/legacy_fallback）；orchestrator 新增 `skip_narrations` 参数（批量场景叙述纯浪费，日省 32 次 LLM 调用）；dim_cache 红利自动生效（次日 supply_chain/six_dim/scenarios 命中）。港美股保持内嵌路径不变；pipeline 集成点零风险分支（开关关 = 现状逐字节一致，对照组 E2E 证实）。验证：桥接单测 6 个（映射形状契约/三类回退/非 A 股绕过/skip_narrations 传播）+ skip_narrations 编排器离线断言；E2E 开关开（`source=dual_track` 落库，五段式含行业基率锚点 0.55 与真实证据链）/开关关（内嵌形状 market_implied 0.7、evidence_log=0，零回归）
- [改进] 双轨引擎性能优化（实测全量冷生成 237.7s → 91.1s，-62%）：① 编排器新增 `[DualTrack][perf]` 阶段计时日志（stage0/wave1/2/3/guardrail/render 分段，可观测性 §8 落地）+ narrate 单次调用计时；② 阶段 0 五路数据装配并行化（`build_shared_context` ThreadPoolExecutor(4)，35.3s→25.0s）；③ 波次 3 四个 LLM 叙述并行化（scenarios/conclusion/plan/signal，89.4s→13.2s，墙钟=最慢一次调用）；④ data 维度叙述移入 wave1 与探索 Agent 重叠（不再阻塞探索启动）。热点结论：LLM roundtrip（7-50s/次）与探索工具网络降级链为主要耗时，结构串行是本轮消除的浪费
- [新功能] 6 大子分析模块「方向 A」补齐（每维度专属处理 + 独立详细子报告）：① 数据/阶段/历史三个纯规则维度接入 LLM 单轮叙述通道（专属 prompt `data.md`/`phase.md`/`history.md`，各 +1 次调用，降级不调用，缓存命中复用叙述），六模块分析深度拉平（此前三档质量：2 探索 Agent / 2 规则+叙述 / 2 纯数字）；② **按维度独立子报告**——成文后按章节锚点切分为 11 份 `{report_id}_dim_<id>.md`（小头+章节正文+免责，内容即合并报告对应章节，天然满足"子报告≥合并报告章节"验收；skipped 维度含"未选择生成"注记），删除/超额清理同步移除；③ 新端点 `GET /reports/{id}/dims/{dim}`（text/markdown 浏览器直接查看，未知维度 404，legacy 报告 404）；④ 前端报告区新增"子报告："链接行（逐维度新标签页查看 + ⬇ 下载）；⑤ narrate 加固：剥除推理模型 `<think>/<thinking>` 思考块泄漏（实测 8.9KB 污染）、取首段、短文本回退默认句（回归测试 3 个）
- [新功能] 深度投研双轨引擎 P3 四项：① 维度子集省钱模式——`POST /generate/stream` 新增 `dims` 数组参数（白名单校验非法 400），后端按依赖图自动补闭包（如选 signal 自动带 conclusion/scenarios/bayesian/six_dim），未选维度标 `skipped`（契约/成文/徽章一致展示"未选择生成"）；前端输入区下方「省钱模式」面板（全部/快速版/长线投研/仅规则四预设 + 11 维复选 + 强制刷新）；② 维度缓存 TTL 分档（`src/deep_research_dims/dim_cache.py`，`data/deep_research/.dim_cache/` 已 gitignore）——情报 4h/数据 24h/六维·情景·产业链 5 交易日，派生维度（贝叶斯/结论/计划/信号）不缓存防固化过期依赖，降级产物不入缓存，`force_refresh=true` 整单跳缓存；③ 行业基率表接入（`data/deep_research/industry_base_rates.json` 关键词→基率，启发式默认可迭代）——`market_implied_p` 由 boards 行业提示 + 产业链定位 + 股票名匹配机器计算，未命中回退 0.5 中性并标注 basis，L2 贝叶斯认知差（Edge）从此有真实锚点；④ PDF 六维宽表排版验收——md2pdf CSS 已含 `table-layout:auto + overflow-wrap:anywhere` 换行防护且六维节为每维独立小表，本机缺 pango 无法实测（weasyprint 优雅降级返回 None 符合契约），列生产 Docker（fonts-noto-cjk）为首验环境
- [新功能] 深度投研双轨多维度引擎（`DEEP_RESEARCH_ENGINE=dual_track`，默认 `legacy` 零回归，方案见 `docs/deep-research-dual-track-agent-requirements.md`）：「短线六件套（信号/数据/情报/计划/阶段/历史）× 长线五段式（结论/产业链/情景/贝叶斯/六维）」双轨结构 + 10 条规则决策护栏 + 六维评分锚（scoring 引擎复用，产业链+基本面 50%/技术面 10%）。11 维度按性质分工：探索型（情报/产业链，ReAct ≤8 步独立降级）、叙述型（信号/计划/结论/情景，LLM 单轮只写叙述、数字机器算）、纯规则（数据/阶段/历史/贝叶斯）；贝叶斯链路机器化（六维总分→先验映射、LR 五档标定表越界即驳回、证据 90 天新鲜度）；报告 Jinja 模板直灌成文（零 LLM 数字漂移）+ 维度 JSON 产物落盘（`{report_id}_dims.json`）。新增端点 `GET /reports/{id}/markdown`（MD 下载）与 `GET /reports/{id}/dims`（维度产物，legacy 报告 404）；done 事件增量字段 `engine/dimensions/guardrail_events/dims_degraded`（旧前端兼容）；新增 `src/schemas/deep_research_dims.py`（11 契约 + GuardrailEvent + LR 标定）与 `src/deep_research_dims/`（9 个维度后台纯函数 + 护栏 + 叙述 + 成文），测试 `tests/test_deep_research_dims.py` 23 个；`.env.example` / config_registry 同步 `DEEP_RESEARCH_ENGINE` / `DEEP_RESEARCH_DIM_MAX_STEPS`
- [新功能] 双轨引擎前端落地（P2）：生成中 11 维度徽章进度（orchestrator 新增 `dim_start`/`dim_done` SSE 事件，pending/running/ok/degraded 四态）；报告区双轨摘要条（维度完成度/降级维度/护栏触发数/数据截至时点）+ 决策护栏事件折叠表 + 「下载 Markdown」「维度 JSON」按钮（历史报告经 `GET /dims` 端点补取）；历史列表双轨报告显示「维度 x/11」（legacy 维持原"不完整"标）；顺手修复 phase 维度 `infer_market_phase` 调用签名错误（真实日历生效，兜底仅作降级备份）、六维叙述「vv1」多余前缀、生成中/空状态过时「五层穿透」文案
- [改进] `DEEP_RESEARCH_ENGINE` 默认值由 `legacy` 翻转为 `dual_track`（config/config_registry/.env.example 同步；E2E 实票已通过，回滚设 `DEEP_RESEARCH_ENGINE=legacy` 即可）
- [修复] 双轨引擎首轮代码审计 9 项：GR1 资金流出双重降级（signal 构建期预降级移除，护栏单一权威）；GR7 冲突只降一级改为收敛到「行动→评级上限」映射（`_ACTION_TO_RATING_CAP`）；结论/信号被护栏 override 后叙述字段自动追加修订说明（`append_override_note`，解决叙述论证旧结论的矛盾）；plan 维度补 narrate 叙述通道；PDF 端点落实 docstring 声称的 Semaphore(1) 渲染限流；S2 五十二周高点空序列保护；orchestrator error 字段路径清理；新增 GR1 单次降级/GR7 上限/override-note 回归测试（27/27）
- [新功能] 新增同花顺 fuyao (aicubes REST) 作为 fundamental 数据第 4 cross-validation 验证源（opt-in 默认关）：`data_provider/fuyao_adapter.py` 新增 `FuyaoFetcher`（`requests.Session` + `urllib3.Retry` 限流/服务端重试，`Bearer` 鉴权，fail-open）+ `FuyaoSource`（SourceAdapter）+ `_to_thscode`（项目 ticker → thscode 带交易所后缀：A 股按 60/688/9 → SH、00/30/20 → SZ、8/4 → BJ 分桶；港股 5 位 → HK；美股字母 → US）+ `_map_period`（用户可见 period → fuyao `YYYY-N`）+ Pydantic v2 `FuyaoResponse/FuyaoItem`（strict + frozen + extra=ignore）。字段 → endpoint 路由：行情 / 估值 / 财务三组 endpoint 分别覆盖 current_price / total_mv / circ_mv / pe / pb / revenue / net_profit / roe / gross_margin / revenue_yoy / net_profit_yoy
- [改进] `src/config.py` 新增 `ENABLE_FUYAO` / `FUYAO_ENDPOINT` / `FUYAO_API_KEY` / `FUYAO_TIMEOUT_SECONDS` 4 个配置项（沿用 Choice MCP 的 None/"" 区分契约与 `parse_env_float(1.0~300.0)` 边界） + `.env.example` 同段新增（`FUYAO_ENDPOINT` 留空占位符，由 fetcher 内置默认回落）；`src/agent/tools/cross_validation_helpers._build_sources` 追加 `FuyaoSource` 装配块（enable=true + key 非空时才挂入第 4 源，默认零回归）
- [测试] `tests/test_fuyao_adapter.py` 新增 85 用例（`_to_thscode` 19 + `_map_period` 16 + `_endpoint_for` 3 + `_parse_fuyao_response` 15 + Pydantic schema 4 + `FuyaoFetcher` mocked 17 + `FuyaoSource` 8 + 凭据脱敏 1；mock 覆盖 401/429/500/timeout/ConnectionError/business error_code≠0/None payload/null fields）；`tests/test_cross_validation_helpers.py` 追加 4 个 fuyao 装配矩阵（opt-in 关/开无 key/开有 key/与 Choice MCP 同开四源装配）。运行时凭据仍走 `~/.config/dsa/credentials` → `FUYAO_API_KEY`（不进 .env、不进 git、不打印任何片段）
- [修复] 东财 Choice MCP（妙想 MCP）生产端到端打通：`MxMcpFetcher.__init__` 区分 `None`（回落默认）与空字符串（显式禁用）endpoint 语义；`_extract_key_value_pairs` 新增 `{"data":[{"columns":[],"items":[["<metric>","<value>",...]]}]}` 真实 shape 分支（先前只认 `{response:{...}}`/Markdown，生产整体读不出）；`_MX_MCP_ANCHOR_QUERIES` 扩展 current_price（加「收盘价（元）」「收盘价」）、pb_ratio（加「市净率PB」）、net_profit（加「归属于母公司股东的净利润」），与服务端真实指标名对齐；`_safe_float` 新增「倍」后缀剥离（pe/pb 倍数指标可解析）。验证：活体 600519 六锚点（current_price/pe_ratio/pb_ratio/total_mv/revenue/net_profit）全部拿到 AnchorReading、走通 `build_cross_validation_block` 双源验证（5/6 conf=high，1/6 conf=low 是 mock primary 偏 1% 的预期行为）；`tests/test_mx_mcp_adapter.py` 新增 4 个真实 shape fixture 用例；39/39 单测通过。运行时凭据仍走 `~/.config/dsa/credentials`（不进 .env / 不进 git），`docs/.env.example` 模板注释保留 opt-in 配置项。
- [修复] Choice MCP 端到端审计闭环：`_judge_numeric` / `_judge_direction` 接受可选 `tertiary` 参数，当 3 源同时返回读数时走 majority vote —— primary+secondary 一致 → high（含 3rd sources tuple）；不一致时 tertiary 偏任一方 → medium（少数派标 outlier，verdict 仍以 primary 值为基准）；3-way 真冲突 → low；2-source 行为字节不变（drop-in 兼容）。`src/config.py` MX_MCP 配置 3 项对齐 `MxMcpFetcher.__init__` 的 None/"" 契约：endpoint 由 `os.getenv("MX_MCP_ENDPOINT") or "default"` 改为「None 回落默认 / "" 透传」分支；`mx_mcp_api_key` 直接读 env 不再 `or None`；`mx_mcp_timeout_seconds` 改用 `parse_env_float(field_name=..., minimum=1.0, maximum=300.0)`（非法输入 warn + fallback，不再阻塞进程启动）。`_safe_float` 「倍」后缀剥离在 ifind 单测加 3 个显式 case（`18.99倍`/`6.155倍`/`18.99元倍`）。验证：146 单测 + 2 xpass 全过（含新增 9 个 3-way 测试覆盖：3-way 全一致 high / tertiary 偏 primary medium / tertiary 偏 secondary medium / 3-way 真冲突 low / direction 偏 primary medium / direction 偏 secondary medium / direction tertiary=0 medium / caliber mismatch 不进入 3-way / tertiary 缺失退化为 2-source）。
- [新功能] 趋势罗盘页新增「罗盘原理说明」（白话为主 + 关键技术参数括注，zh/en 双语，前端静态内联）：输入区下方默认折叠的五段式说明——模块定位与边界（不做无约束短期预测）、四层结构逐层解释（L0 仓位上限三档 / L1 年线 / L2 趋势段 / L3 节奏 + 阶段合成观察窗）、动作改写原则（约束只否决不升级 + 三个真实实例）、择时信号三形态与纪律（触发价/失效价/逆势博弈仓分离）、失效条件与数据纪律；动作改写节内含「全部 14 条硬约束速查表」（§4.5.2 全表白话化）；五段说明整合为单一「罗盘原理说明」折叠框（框内顶部迷你目录 + 各节锚点跳转，表格整表直出不嵌套，小节标题无编号），Collapsible 组件新增 `maxHeightPx` 参数（展开高度走内联 style，避免 Tailwind 动态类名 JIT 缺失）。纯前端改动（TrendCompassPage + Collapsible 复用），无 API/schema 变更
- [修复] 趋势罗盘 L4 择时审计修复（`.claude/reviews/l4-timing-audit.md`，P1-1 + P2 五项）：`derive_l4(timing_enabled=...)` 函数级默认值改为 false（与 `COMPASS_TIMING_ENABLED` 默认关一致，消除未来调用方漏传参绕过开关的隐患）；top_escape 按命中路径输出变体 reason code（`top_escape_exhaustion`/`top_escape_divergence`/`top_escape_ema_loss`，可并存），长卡与前端卡片可区分衰竭/背离/破位三类逃顶触发；前端 `compass.timing` 增加空值防御（旧后端/异常 payload 不再白屏）；rewriter 删除 B7 放行分支与 row 3 互斥的冗余条件；`.env.example` 与 plan §13.8 补充「开关切换需重启当日生效（当日按标的缓存）」与「放行 ≠ 保证买入（仅解除周线否决，其余硬约束照常生效）」语义说明
- [新功能] 趋势罗盘新增日线 L4 择时信号（plan §13.8 冻结决策）：`pullback_entry`（顺势回踩：EMA20 回踩+RSI 复位 40-55+收复+斜率为正）、`bottom_fishing`（RSI<30 超卖+底背离+止跌；weekly_bear 下可出明确买入信号但仓位提示固定「轻仓」，属逆势博弈仓与趋势仓位分离，携带 5 个交易日时间止损）、`top_escape`（超买衰竭/顶背离/跌破 EMA20，全多头 shielded 结构不输出）；信号统一「触发价+失效价+条件说明」形态（armed 状态仅有条件），是条件触发的交易计划而非价格预测，免责声明按新章程改写；实现：`engine.derive_l4`（compute() 签名不变）+ `fetcher.fetch_daily_ohlcv` 零成本取 OHLCV；rewriter §13.1 修正案（B7）：`weekly_bear` 仅放行 bottom_fishing 的 buy（新 reason code `weekly_bear_bottom_fishing_pass`），其余买入照常否决，API 携带 draft 时自动透传罗盘已发出的 bottom_fishing 信号；schema 增量 `MidtrendCompass.timing`（追加字段，compass_version 不变）；长卡新增第 9 节「择时信号（日线 L4）」（无信号亦渲染说明），Web 页新增「择时信号」卡片（状态徽章/逆势警示/触发价/失效价/有效期/仓位提示，reason code 中文解释+hover 原文）；新配置 `COMPASS_TIMING_ENABLED=false`（默认关）+ `.env.example` + config_registry；新增测试 18 个（timing 12 / render 2 / rewriter 3 / api 1，另存量用例补 timing 透传断言）
- [修复] 趋势罗盘长卡第 5 节与改写结果脱节：`long_card` 新增可选 `rewrite=(draft, RewriteResult)` 参数，携带初稿动作时端点将改写结果注入长卡（结论=最终动作，触发约束按评估顺序渲染编号链路「约束说明（动作：X → Y）」），未携带时明确标注「未指定初稿动作，本节为罗盘默认中性结论」；删除指向 API 内部字段的「rewrite 字段」指路注。顺带修正存量类型漂移：`CompassRewriteView.decision_action` 从 3 态放宽为 8 态 `DecisionAction`（与 action_mapper 契约一致，前端类型同步）
- [改进] 趋势罗盘「动作改写」面板全中文化因果链：rewriter 新增 `RewriteStep`（每步记录触发约束与动作值，`RewriteResult.steps` 按评估顺序下发，API `CompassRewriteView` 增量加 `steps` 字段），前端改画「初稿动作 → ①条件——说明，动作由 X 改为 Y → … → 最终结果 + 投资结论」编号链路，并新增「判定依据」行展示触发判定时的实际状态值（周线/年线/主趋势段/节奏/阶段/K线）；reason code 英文标识默认隐藏（移至 hover tooltip），面板标题去文档编号（§4.5.2 仅留 tooltip）；15 个约束码的中文条件标题+效果文案表与后端 i18n `_REASON` 语义对齐
- [改进] 趋势罗盘长卡（long_card）重写为「结论 → 原理 → 关键数字 → 怎么做」四段式：8 节全部双语化（此前第 4/6/7/8 节硬编码中文，en 输出中英混杂）；第 1 节周线过滤新增结论句、原理说明、现价（日线收盘）相对 200 周线百分比距离（weekly_ema200 缺失时自动跳过）与仓位上限操作指引；第 2 节观察量级补执行窗含义说明；第 3 节指标加方向箭头（▲/▼/→）与 EMA20×EMA50 关系表述；第 5 节移除过期的「P1 placeholder」文案，reason codes 逐条展开为解释语句（i18n 表与前端 TrendCompassPage REASON_TEXT 对齐）；价格精度 4 位小数收敛为 2 位、百分比 1 位；头部新增数据截至日期
- [修复] 趋势罗盘 L0 周线过滤层此前对所有股票恒为「样本不足」：fetcher 默认窗口 600 交易日仅产出 ~170 根周 K，低于引擎播种周线 EMA200 所需的 200 根阈值；默认窗口提升至 1200（~5 年），实测 600519 周 K 337 根、L0 正常输出 weekly_bear
- [新功能] 趋势罗盘 Web 页面（`/trend-compass`）：导航新增「趋势罗盘」菜单（首页之下、深度投研之上）；后端新增 `POST /api/v1/compass/analyze`（复用 P2 fetcher/engine/rewriter/action_mapper/render，当日按标的缓存，不写 history 不进 guardrail 链，独立于 COMPASS_ENABLED）；支持可选「假设初稿动作」演示 §4.5.2 硬约束改写与 reason codes；zh/en 双语；bar_status 判定改统一启发式（当日 K 线 15:30 本地时间后视为收盘确认，pipeline 与 API 共用）；前端 TrendCompassPage（股票搜索复用 StockAutocomplete、长卡复用 ReportMarkdownBody）。E2E 实测：600519 真实行情闭环、422/404 契约正确。
- [新功能] 中期趋势罗盘 P2：动作改写接入个股分析主流程。新增 `compass_rewriter`（plan §4.5.2 硬约束表，按 §13 冻结决策实现：weekly_bear 禁 buy / weekly_transition 仅降级 confidence 不改写动作 / L1+L2 bear 默认 sell 且 L3 exhausted 降 watch）与 `compass_action_mapper`（CompassAction → DecisionAction 8 档 / InvestmentConclusion 6 档单一映射函数）；pipeline guardrail 链在 `daily_market_context_guardrail` 之后挂入罗盘改写（普通与 agent 双路径），改写结果写回 `decision_type/action/operation_advice/investment_conclusion`，降级路径 fetch 失败透传不改写；罗盘快照（final_action + reason codes + L0-L3 + phase）按 §13.7 仅 cron/批量路径落盘 `context_snapshot.midtrend_compass`（`run_full_analysis` 开启 `compass_snapshot_write`，Web 手动分析不落盘）；新增 `COMPASS_ENABLED` 配置（默认 false，§13.4 默认关）+ `.env.example` + config_registry；新增 `strategies/midtrend_compass.yaml`（`default_active=false`）；新增测试 57 个（rewriter 27 / action_mapper 11 / pipeline 接线 12 / strategy yaml 7）。PR-B3 周线独立 fetcher 维持 P1 resample 兜底未动。
- [文档] 中期趋势罗盘（Midtrend Compass）设计文档 v2（`docs/midterm-trend-compass-plan.md`）与 P2 实施计划（`docs/midterm-trend-compass-p2-plan.md`）合回 main；plan v2 §13 待确认项第 1-7 条经 maintainer 冻结（周线偏空分级处置 / L1+L2 bear 默认 sell 且 L3 exhausted 降 watch / 大盘复盘部分复用 / 策略默认关 / 配置项命名定稿 / 一期仅 zh+en / 罗盘快照仅 cron 落盘），第 8 条 backtest 时间点待定；P2 前置阻塞解除。P1 可计算内核为 PR #41（schema + engine + i18n + fetcher + render + CLI + 50 测试）。

- [改进] 前端性能：stocks.index.json（3.3MB）改为模块级单例加载（全会话仅 fetch+parse 一次）+ 首屏后 idle 预载/输入框 focus 兜底（此前每页面挂载即拉取并重复主线程解析）；看板 30s 轮询在页面隐藏时跳过（此前后台标签页每小时 ~480 个无用请求）；SSE 断线重连改指数退避（2s 起、封顶 30s、连续 10 次上限），替代固定 3s 无限重连。
- [改进] 长任务线程隔离：agent/chanlun/deep_research/policy_minesweeper/supply_chain_reports 的 SSE 与同步生成任务改投专用有界线程池（8 worker，池满快速 429 而非无限排队），不再与全部同步 API 端点共享 anyio 默认 40 线程池。
- [改进] /api/v1/schedule/trigger 改为 202 异步执行（后台任务队列），不再占用 HTTP 线程跑完整分析；兼容 query param 与 JSON body 两种调用形式（docs 既有 curl 示例不受影响）；gzip 压缩与静态资产缓存头（/assets immutable、stocks.index.json max-age=3600、SSE 排除压缩）
- [修复] Serenity 方案 C（定时自选股后异步生成供应链深度报告 + 30 天缓存复用）审计修复：存量数据库补 `analysis_trace_id` 列迁移（`_ensure_supply_chain_trace_id_column`，此前已有库全部供应链报告读写直接报错）；后台生成改基于 `run_full_analysis` 实际返回的 (query_id, 股票列表) 触发（此前依赖恒为 None 的变量，整段不执行）；Serenity 报告回填 history 改按 `(query_id, code)` 精确关联（此前按"最新一条"可能回填到无关记录）；缓存命中时保留产业链实数据仅叠加 report 字段（此前 upstream/downstream 等全部置空构成回归）；移除无任何消费方的 `report_status=pending` 僵尸占位；修复 `_backfill_serenity_report_url` 的 `get_db` 作用域错误（运行时 NameError + CI F82 门禁必挂）；港股/美股代码支持单股绑定（此前落 NULL 导致缓存永久 miss）；report_id 生成与 executor 单例初始化加锁修复并发竞态；缓存查询只复用 `status=success` 报告；`update_analysis_history_supply_chain` 记录不存在时正确返回 False。
- [测试] 新增方案 C 回归测试：`tests/test_research_framework_serenity_cache.py`（缓存命中保留实数据 / 不重复追加 serenity / 未命中不写 pending）；`tests/test_supply_chain_report_storage.py` 新增 `TestPlanCAuditFixes`（旧库迁移补列、缓存 status 过滤、(query_id, code) 精确查询、update 返回值语义）；`tests/test_supply_chain_report_service.py` 新增 `TestNormalizeStockCode`（A股/港股/美股归一化）。
- [新功能] 供应链深度报告新增 §10.b 产能展望与预测：基于历史产能数据（来自 §10 FinancialQualityV3）+ 下游需求信号（来自 §9 IndustryOutlookV3）+ 扩产进度，由 LLM 推断未来1-12个月产能走势。短期预测（1-3个月）+ 中期展望（6-12个月），支持需求驱动推断 + 行业模板降级。新增 Schema：CapacityOutlookV3 / CapacityForecastPeriodV3 / ExpansionProjectV3；新增工具：analyze_capacity_outlook；新增渲染函数：render_capacity_outlook；扩展行业模板 _INDUSTRY_INFERENCE_TEMPLATES 增加 capacity_unit_hint / benchmark_utilization / seasonal_pattern 字段；扩展 annual_report_provider.py PDF 扫描至50页 + 新增 extract_capacity_disclosures helper。
- [测试] 新增 `tests/test_supply_chain_capacity_outlook.py`（capacity outlook Schema + 渲染器 + 行业模板测试）；修复 `tests/test_supply_chain_v3_tools.py` 和 `tests/test_supply_chain_services.py` 工具计数断言（10 → 11） + name-based 替代 positional 查找。

- [新功能] 首页新增 `WatchlistPanel` 渲染 `STOCK_LIST` 自选股列表：侧边栏顶部新增面板，把后端 `GET /api/v1/stocks/watchlist` 返回的股票代码以 chip 形式展示，点击 chip 复用现有 `handleSubmitAnalysis` 触发单股分析；超过 `maxVisible`（默认 24）折叠为「还有 N 只」徽标。文件：`apps/dsa-web/src/components/dashboard/WatchlistPanel.tsx`（新）+ `__tests__/WatchlistPanel.test.tsx`（新，5 用例）+ `HomePage.tsx` 接入 + i18n zh/en 新增 5 个 `home.watchlist*` 文案键。`useWatchlist` 现有 `isInWatchlist/toggleWatchlist` 行为保持不变。GitHub issue 已在 `.claude/reviews/issue-watchlist-not-shown.md` 落档（仓库 issues 当前禁用）。
- [新功能] `WatchlistPanel` 新增「分析全部」按钮：自选股 ≥ 2 只时显示，点击复用 `submitAnalysis` store action 新增的 `stockCodes` 批量路径（`stockPoolStore.ts` 新增 `submitAnalysisBatch` 顺序循环助手，按 `analyzeBatchSeq` 中断安全），逐个调 `analysisApi.analyzeAsync` + 现有 dedup + DuplicateTaskError 错误面。HomePage 通过现有 `actions` prop slot 传按钮。WatchlistPanel 测试新增 1 例 actions 渲染。`docs/CHANGELOG.md` 入口同段，扁平格式。
- [文档] Loop Engineering Phase 2 完成：新增 `.github/workflows/loop-triage.yml`（每日 Issue/PR 分流）和 `.github/workflows/loop-ci-sweeper.yml`（CI 失败分析）。
- [文档] Loop Engineering Phase 3 完成：新增 `.github/workflows/loop-dep-sweeper.yml`（依赖检查工作流）；更新 `scripts/check_ai_assets.py` 添加 Loop Skills 检查。
- [文档] Loop Engineering Phase 4 完成：新增 `docs/loop-failure-modes.md`（10 种失败模式与应对策略）、`docs/loop-operating.md`（日常运营手册）和 `docs/loop-design-guide.md`（新 Loop 设计指南与检查清单）。Loop Ready Score 达到 80/110 (L2)。
- [文档] Loop Engineering 用户指南：新增 `docs/loop-user-guide.md`，包含快速开始、核心文件速查、日常使用场景（7 个场景）、AI 协作模板（4 个模板）、命令速查、故障排查和最佳实践。
- [文档] Loop Engineering Phase 1 完成：新增核心文件（LOOP.md/STATE.md/LOOP_BUDGET.md/LOOP_CONSTRAINTS.md/gate.yaml/loop-run-log.md）、4 个 Loop Skills（loop-triage/loop-verify/loop-context/loop-plan）和 3 个脚本（loop-gate.sh/loop-audit.sh/loop-budget.sh）。Loop Ready Score 从 0 提升至 74/100。

- [新功能] BaostockFetcher.get_financial_data()：季频财务数据备份链，6 个 Baostock 接口（profit/operation/growth/balance/cash_flow/dupont）合并为统一 DataFrame，35 个字段映射到项目标准字段名（gross_margin_pct/roe_pct/revenue_yoy_pct/debt_to_asset_pct/inventory_turnover_days/operating_cf_to_revenue 等），返回 index=statDate 的季频数据，失败返回 None。文件：`data_provider/baostock_fetcher.py`（`_map_financial_columns` + `get_financial_data`）；`docs/data-sources.md` 新增 §2.3 Baostock 备份链说明。
- [新功能] §10.b 产能展望 Baostock 财务数据注入：`SupplyChainExecutor._call_v3_tools_directly` 在调用 analyze_capacity_outlook 前调用 BaostockFetcher.get_financial_data() 获取最近 4 期季频数据（营收同比/毛利率/ROE/资产负债率/存货周转天数/经营现金流/营收），格式化后注入 analyze_capacity_outlook 的 financial_context 参数，替换或补充 LLM 推断。
- [修复] analyze_capacity_outlook Decimal JSON 序列化：CapacityOutlookV3 的 Decimal 类型字段（predicted_utilization_pct/predicted_output_volume）通过 model_dump() 后无法被 json.dumps 序列化，导致工具返回异常并 fallback insufficient_data。修复：在 `_finalize_capacity_outlook` 和 `_build_fallback_capacity_outlook` 返回前调用 `_json_safe()` 将 Decimal 递归转为 float。

- [修复] 六维详情"宏观与地缘"维度数据源补齐（P5-fix 第三阶段）：
- [修复] 六维详情"宏观与地缘"维度数据源补齐（P5-fix 第三阶段）：扩 LLM `six_dimension_inputs` schema，开放 2 个 LLM 主观键 `us_china_impact`（minimal/limited/significant/severe，宏观与地缘层面中美关系整体冲击，与 `us_china_risk` 产业链脱钩风险区分）和 `regulatory_risk`（low/medium/high，国内监管风险）。`src/analyzer.py` `_SIX_DIM_KEYS` 加 2 键、`_ENUM_LIKE_KEYS` 加 2 键、`_KNOWN_ENUM_TOKENS` 加 4 个 `us_china_impact` 枚举值（`minimal`/`limited`/`significant`/`severe`），SYSTEM_PROMPT 章节（line 4282）追加 2 键 schema + 显式 disambiguation 提示。`src/services/research_framework_integration.py` `_merge_six_dim` `_STR_KEYS` 加 2 键映射（仅当 raw_data 未填时 setdefault，保留 P4/P5 客观值优先权）。这样 macro 维度 5 键全部可填：客观 3 键（P5 第一阶段 sector_policy + P5 第二阶段 monetary/liquidity）+ 主观 2 键（us_china_impact/regulatory_risk 本阶段）。
- [测试] 新增 `tests/test_six_dimension_inputs_p5_keys.py`（30 用例）：`_SIX_DIM_KEYS` 含 2 新键 + `_ENUM_LIKE_KEYS` 含 2 新键 + `_KNOWN_ENUM_TOKENS` 4 枚举值 + `_coerce_six_dim_value` 4×2 枚举解析（含 null/parenthetical/prose noise 鲁棒性）+ `_merge_six_dim` 7 用例（含不覆盖已有值、防御性输入）+ prompt 文本含 2 新键 + 显式 disambiguation。
- [修复] main_indices 代码前缀兼容（生产实测发现 bug）：`_infer_monetary_policy_from_indices` 原 target_codes 只接受 6 位裸代码（`000300`），但实际数据源返回 `sh000300` / `sz399006` / `bj000xxx` 等带前缀格式，导致**所有 main_indices 被过滤为 non-target，永远返回 None**。修复后用 `_NORMALIZE_CODE` 映射表同时接受带/不带前缀的代码，monetary_policy 真实命中率 0% → 100%。
- [测试] `tests/test_macro_indicators_from_market.py` 新增 5 用例：`sh` / `sz` / `bj` 前缀变体 + 真实今日数据 -1.7% 中性场景 + 混合前缀格式。
- [验证] 11 只自选股端到端重跑：macro 维度 **0 DATA_MISSING**（was 11/11） + 10/11 拿到全部 5 个 indicators + 1/11 PARTIAL（2 个指标，LLM sector_position 输出为空，不属代码 bug）。

- [修复] 六维详情"宏观与地缘"维度数据源补齐（P5-fix 第二阶段）：在 P5 第一阶段（`sector_policy` 多源兜底）基础上，从大盘指数 + 市场总成交额客观推断 `liquidity_indicator` + `monetary_policy`，完全不依赖 `daily_market_context` 大盘分析链路。新建 `src/services/macro_indicators_from_market.py`：`infer_objective_macro_indicators(main_indices, market_stats)` 顶层函数 + `_infer_liquidity_from_market_stats`（两市总成交额 1.5 万亿/0.8 万亿阈值，输出 abundant/moderate/scarce）+ `_infer_monetary_policy_from_indices`（沪深300/创业板指/上证指数 涨跌幅均值 > +2% → accommodative / < -2% → tight / 否则 neutral；⚠️ 临时近似，CHANGELOG 明确标注）。`src/core/pipeline.py` 新增 `_attach_market_overview` 方法（在 `_attach_daily_market_context` 后立即调），单只/批量分析都走这条路径，fail-open 静默失败。`src/services/research_framework_integration.py` `_extract_raw_data_from_context` 在 P4 daily_market_context 注入后增加 P5 客观推断（仅当 daily_market_context 未提供时启用，软导入不破坏现有调用链），用 `setdefault` 保证 P4 优先。
- [新功能] macro 维度 objective 路径完全绕开大盘分析：单只/批量分析均可拿到 `liquidity_indicator` + `monetary_policy` 真实数据（之前依赖 `daily_market_context` 永为 None）。
- [测试] 新增 `tests/test_macro_indicators_from_market.py`（36 用例）：abundant/moderate/scarce 三档边界（>= 闭区间） + tight/accommodative/neutral 边界（严格比较） + 字段别名（change vs change_pct） + 非目标 code 过滤 + 部分缺 change 字段 + 防御性输入（None/garbage）。
- [测试] 新增 `tests/test_pipeline_attach_market_overview.py`（10 用例）：正常注入 + 空 fetcher 结果 + None 输入 + 单边 fetcher 异常 + 双边 fetcher 异常 + 空 market 字符串 + purpose 参数可观测性 + 已有 key 不被覆盖。
- [测试] `tests/test_macro_dimension_data_source.py` 扩展 `TestObjectiveMacroIndicatorsIntegration`（5 用例端到端）：market_stats → liquidity 注入 + main_indices → monetary 注入 + daily_market_context 优先于客观推断 + 完整 5 键 macro 注入 + 完全无数据时不抛异常。

- [修复] 六维详情"宏观与地缘"维度数据源补齐（P5-fix）：在 P4 基础上绕开 `daily_market_context` 大盘依赖，从个股路径直接推断 `sector_policy`：`src/services/research_framework_integration.py` `_infer_sector_policy` 升级为 4 级优先级链（LLM 文本 regex → 行业 KB `policy_lean` 静态兜底 → 板块涨跌幅动态兜底 → 中性分）；新增 `_build_industry_hint` 从 `result.sector_position` + `enhanced_context.fundamental_context.boards` 抽取行业关键词（自动过滤宽基/概念噪声）；新增 `_resolve_sector_policy_hints` 串联 hint + rankings 解析。`src/services/supply_chain/industry_dna_loader.py` 新增 `lookup_industry_policy_lean(industry_hint)` 函数；5 个行业 DNA YAML（医药/半导体/电池/白酒/玻纤）各加 `policy_lean` 字段（supportive / neutral / restrictive）+ `policy_lean_rationale` 解释。`src/scoring/indicators/macro.py` 加节流版 observability：5 键全缺失时打 warning（60s 同 evidence 前缀最多 1 条，避免批量日志洪水）。
- [新功能] 行业 KB 静态 policy_lean 暴露：通过 `IndustryDNA.extra["policy_lean"]` 透出，可被 `to_dict()` 序列化为下游消费方使用。
- [测试] 新增 `tests/test_industry_policy_lean.py`（15 用例）：5 个行业映射 + 2 个未命中 + 多关键词优先级 + 中英文逗号分隔 + 非字符串输入防御性 + IndustryDNA.to_dict 透出 + 非法值白名单校验。
- [测试] 新增 `tests/test_sector_policy_multi_source.py`（22 用例）：4 级优先级链（regex > KB > rankings > None）+ rankings 字段别名 + 噪声 board 过滤 + hint 限 3 词 + 空输入防御。
- [测试] `tests/test_score_macro_contract.py::TestScoreMacroObservability`（3 用例）：warning 触发 + 60s 节流 + 数据填入时不打 warning。
- [chore] 11 只自选股模拟：9/11 命中 `sector_policy`（was 1/11），2 只新材料/智能制造无 KB 映射（待 PR-A 扩 KB）。

- [修复] 六维详情"宏观与地缘"维度数据源补齐：`src/services/daily_market_context.py` 新增 `_extract_macro_indicators` + `_MACRO_MONETARY_PATTERNS` + `_MACRO_LIQUIDITY_PATTERNS`（顺序敏感，宽松 > 中性 > 紧缩），从市场复盘文本抽取 `monetary_policy` / `liquidity_indicator`；`DailyMarketContext` 扩 3 个 Optional 字段（`monetary_policy` / `liquidity_indicator` / `sector_policy`）+ `to_safe_dict` + `format_daily_market_context_prompt_section` 同步（中英文双语）；`src/services/research_framework_integration.py` `_extract_raw_data_from_context` 注入 daily_market_context（`monetary_policy` / `liquidity_indicator`）+ 个股行业维度推断 `sector_policy`（`_infer_sector_policy` + `_SECTOR_POLICY_PATTERNS`），`setdefault` 顺序保证客观数据先于 LLM 主观值；`src/scoring/indicators/macro.py` 顺手修 `regulatory_risk` 形参从未使用问题（新增 `_score_regulatory_risk`，权重重新平衡：monetary 0.22 / liquidity 0.18 / sector 0.22 / us_china 0.28 / regulatory 0.10，权重之和=1.0）。
- [测试] 新增 `tests/test_score_macro_contract.py`（17 用例，icontract Layer 2）：覆盖 `score_macro` 落域 / `regulatory_risk` 单调性 / `_extract_first_match` 顺序优先级 / `_extract_macro_indicators` partial match / 中英文 case-insensitive / `_MACRO_*_PATTERNS` 存在性 + icontract 违规反例。
- [测试] 新增 `tests/test_macro_dimension_data_source.py`（5 用例端到端）：`_extract_raw_data_from_context` 注入 daily_market_context 字段 + `_infer_sector_policy` supportive/restrictive 推断 + 无关键词回退 + 完整 `ResearchScoringService.process` 链路断言宏观与地缘维度 indicators 不再含"数据缺失"占位 + macro_score > 60。
- [测试] `tests/test_daily_market_context.py` 新增 5 用例：`DailyMarketContext` 字段填入 + `to_safe_dict` 序列化 + `format_*_prompt_section` 中英文 macro 字段透出 + payload 抽取宽松/充裕关键词。
- [测试] `tests/scoring/test_indicators.py::TestMacro` 新增 4 用例：`regulatory_risk` low/high + 全字段填充时权重归一 + 任一字段填入不再走"数据缺失"占位。

- [修复] 供应链 `_validate_deep_dive_payload` 用 `model_dump(mode="json")` 替代默认 `model_dump()`，让 Pydantic 自动把 `datetime` / `date` 等转 ISO 字符串；修复后 `_collect_deep_dive_json` 走 `json.dumps` 不再抛 `TypeError: Object of type datetime is not JSON serializable`，未来 executor 挂 `deep_dive_obj` 时整条 `generate_report` 不再因 datetime 字段失败。
- [测试] 新增 `tests/test_supply_chain_freshness.py`（12 用例）：覆盖报告生成时间（`created_at` 落库 + md 文件 mtime 落在调用窗口）/ `deep_dive_obj.fetched_at` 落盘（含 datetime）/ v3 tool 实时数据缓存（TTL=300s / `_STOCK_INFO_PAYLOAD` 复用 quote dict / `_STOCK_INFO_INFLIGHT` 并发锁）/ 端到端时长 < 1s。
- [测试] 在 `tests/test_supply_chain_contract.py` 新增 `TestDeepDivePayloadDatetimeContract`（5 用例）：datetime → ISO 字符串契约（`model_dump(mode='json')` 把 `datetime(2026,7,31,10,0,0,tzinfo=utc)` 转 `"2026-07-31T10:00:00Z"`）+ naive datetime 同样序列化 + 无 datetime 字段行为不变 + ISO 字符串反例（`"2026-07-31T10:00:00+00:00"` 字符串输入校验失败走备份层）。
- [修复] 11 个超默认阈值（mcCabe>10）业务函数全部拆分（11→≤10）：`_run_concurrent_v3_fetches` (4 个 fetcher 抽模块级 helper) / `_format_fundamental_lines` (4 字段段落拆 4 个 `_append_*` helper) / `_format_industry_dna_for_prompt` (3 子任务拆 4 个 helper + `_INDUSTRY_DNA_TEMPLATE` 字典) / `_fill_product_revenue_margin` (加权分配 / gross_margin 填充分 2 helper) / `_handle_analyze_product_matrix` (LLM 调用 / ProductLineV3 校验分 2 helper) / `_resolve_v1_legacy_fields` (position+drivers / chokepoints / us_china_chain 分 3 helper) / `generate_report` (入参归一化 / 代码归一化 / deep_dive 合并 / 写文件 / 落库分 5 helper)；拆分过程行为不变，524 测试全过。
- [改进] 5 个供应链核心业务公式加 icontract 契约（15 处装饰器）：`cross_source` 4 公式（`normalize_a_share_code` / `board_match_level` / `constituent_overlap_ratio` / `judge_verification` 落域断言 + 5 档 status / 3 档 confidence / [0,1] overlap_ratio）+ `serenity_scorer` 3 公式（`score` ticker/company 非空 + final_score ∈ [0,100] + verdict 4 档中文；`_kb_relevance` / `_industry_prior` 落 [0,1]）+ `kb_retriever.recency_weight` (half_life 整型 + (0,1] 落域）+ `SupplyChainDeepDiveV3.compute_aggregate_confidence` 3 档返回；命中 `AGENTS.md §1.3` Layer 2 强约束。
- [修复] 9 个 lint 问题（`F401` 未使用导入 4 项 / `F841` 未使用变量 2 项 / `F541` 无占位符 f-string 3 项 + 2 项顺手清理）：`annual_report_provider` 删除 `import os`、修 f-string；`cross_source` 删除 `timedelta` 未用导入；`supply_chain_tools` 删除 `industry_dna_loader.list_slugs` / `find_dna_by_keywords` / `FinancialQualityV3` 未用导入 + `pe/pb/mv_yi` 未用变量；`data_service` 修 2 处无占位符 f-string。
- [改进] 5 个 v1/v2 兼容 Pydantic model 补 `validate_assignment=True`（`KBHitRef` / `DataCompleteness` / `SupplyChainReport` / `SerenityFactorScore` / `SerenityPenaltyScore` / `SerenityScoreResult`），跟 v3 schemas（`ChainNodeV3` / `SupplyChainGraph` / `MarketPositionV3` / `IndustryOutlookV3` / `FinancialQualityV3` / `KeyPartnerV3` / `SupplyChainDeepDiveV3`）配置对齐；7 个 v3 schema 已含 `extra="forbid"`，7 个 v1/v2 故意不加（保护旧数据 roundtrip 兼容）。
- [新功能] `SupplyChainReportService._validate_deep_dive_payload` 静态方法（PR-C+ schema 校验闭环）：识别「顶层含 ticker/company 且不含 `_raw_markdown_section`」的 dict → 走 `SupplyChainDeepDiveV3.model_validate` 触发完整 `@model_validator`（一致性 / TAM 不崩 / 占比加和容忍）→ `model_dump(mode="json")` 后合并到 `deep_dive_data["deep_dive_obj"]`；非法 payload 返回 None 走 markdown 备份层（旧报告完全兼容）。`generate_report` 主流程自动检测 `result.deep_dive_obj` 属性，挂上则走结构化层，否则仅备份层。
- [ci] `.github/workflows/type-safety.yml` 治理模块列表补 `-p src.services.supply_chain.industry_dna_loader`，对齐 `pyproject.toml` `[[tool.mypy.overrides]]` 模块声明（PR-A 引入的 `industry_dna_loader` 已声明严格类型扫描但 CI 未实际跑，本次对齐）。
- [修复] `_section_has_strong_evidence` mypy narrowing 失真（5 个 elif 分支推断为 union of 5 个 list，line 801 推断为 `List[ProductLineV3]` 而非 `List[FinancialQualityV3]`）：显式 `items: Any` 标注 + 注释说明 mpy 类型推断在跨 schema list 上无法正确收窄（行为不变，运行 5 个契约测试覆盖 `compute_aggregate_confidence` 全部行为）。
- [修复] 定时批量分析 Agent 路径下六维数据丢失（pipeline.py Agent path `initial_context` key 名与评分引擎 `_extract_raw_data_from_context` 不匹配：`realtime_quote`→`realtime`、`trend_result`→`trend_analysis`，缺 `today`/`yesterday`。修正：注入正确命名的 key 后传给 `_integrate_research_framework`，同时在提取函数中加 `realtime_quote`/`trend_result` 防御性 fallback）
- [修复] 六维详情「产业链定位」对 LLM 未产出 `six_dimension_inputs` 的股票显示「该维度暂无可用数据」：新增 `_fallback_supply_chain_from_knowledge_base`，当 LLM 仅文本回退（非结构化 JSON）时从 SupplyChainDataService 知识库推导 `chain_position`/`moat_type`/`moat_strength`/`us_china_risk`，覆盖 LLM 文本回退恢复的错误值
- [新功能] 供应链深度小节 v3 PR-C（报告渲染 + DB + API 集成）：① `src/agent/supply_chain_executor.py` system prompt 末尾追加 v3 触发规则段（§10-§14 + 数据完整性披露脚注 + 灰度开关 + 工程约束继承），不动原 9 节骨架；② 新增 `src/services/supply_chain/deep_dive_renderer.py`（8 个独立函数：render_product_matrix / render_market_position / render_key_customers / render_key_suppliers / render_industry_outlook / render_financial_quality / render_section_status / render_deep_dive_sections + extract_deep_dive_section_from_markdown）—— 单节为空跳过整节，单节渲染异常 fail-open，绝不阻断整篇报告；③ `src/storage.py` `SupplyChainReport` 新增 `deep_dive_json` 字段（Text nullable），`to_dict()` 同步暴露（向后兼容历史报告默认 NULL）；新增 `_ensure_supply_chain_deep_dive_column()` 走 best-effort `ALTER TABLE ADD COLUMN deep_dive_json TEXT`（已有 DB 自动迁移，新装走 `Base.metadata.create_all`），`save_supply_chain_report` 增加 `deep_dive_json: Optional[str]` 形参；④ `src/services/supply_chain_report_service.py` `SupplyChainReportService._is_deep_dive_enabled()` 读取 `SERENITY_DEEP_DIVE_V3_ENABLED` 环境变量（默认 false / 1-true-yes-on 启用）+ `_extract_deep_dive_section()` 从 LLM 输出提取 §10-§14 段 + `generate_report` 落库时把 deep_dive_json 透传（灰度关闭时不传，零侵入）；⑤ `api/v1/endpoints/supply_chain.py` `SUPPLY_CHAIN_TOOL_DISPLAY_NAMES` 追加 5 个 v3 工具中文显示名（产品矩阵 / 市场地位 / 客户供应商 / 行业前景 / 财务质量）；`GET /api/v1/supply-chain/reports/{id}` 返回体 `data` 已自动含 `deep_dive_json`（Dict[str, Any] 直接暴露，无需 schema 改动）。新增 `tests/test_supply_chain_deep_dive_renderer.py` 36 用例（6 个单节渲染 + 顶层入口 + extract + 6 个灰度开关 + 2 个 storage roundtrip + 1 个 E2E），`flake8 --select=E9,F63,F7,F82,F821` 0 错误，PR-A 50 + PR-B 37 + PR-C 36 + 旧 supply_chain 155 共 278 用例全过；零现有 9 节骨架改动，零现有工具 / schema / 渲染函数改动。
- [改进] 供应链深度小节章节编号收敛与 §5 白话摘要兜底：① `src/services/supply_chain/deep_dive_renderer.py` 把 §12-§16 全部改为 §6-§10，与 `src/agent/supply_chain_executor.py` system prompt 4 大部分骨架（投资结论 §1-§3 / 基本面分析 §4-§10 / 交易分析 §11-§14 / 附录 §15）一致，避免 LLM 主报告与 renderer 二次渲染出现两套编号并存的契约漂移；`extract_deep_dive_section_from_markdown` 起点从 `## 12.` 改为 `## 6.`；`render_section_status` 脚注标题与 `## 5.1/5.2/5.3/5.4` 子节编号同步；② 新增 `render_market_position_summary(deep_dive, llm_markdown)` —— 基于 `MarketPositionV3` / `ProductLineV3` 结构化数据派生 §5「市场地位与竞品」白话摘要（5.1 行业定位 / 5.2 核心竞争优势与 5.3 与主要竞争对手对比合并表 / 5.4 数据来源），由 `render_deep_dive_sections` 在 LLM 未写 §5 时自动顶位；LLM 已写 `## 5.` 时跳过以避免「白话+量化」重复描述；③ `src/agent/supply_chain_executor.py` system prompt §5.3 与 §7 去重规则段追加：LLM 已写 §5.3 时 §7 `top_competitors` 列不重复列竞品优劣势；LLM 没写 §5 时 §5.2/§5.3 由 §7 数据反推紧凑表，避免割裂；④ schema 注释 `§12-§16` → `§6-§10`（`src/schemas/supply_chain.py`）+ supply_chain_tools 工具 prompt 注释同步（`# §10-§14` → `# §6-§10`）；⑤ `tests/test_supply_chain_deep_dive_renderer.py` 新增 5 个 §5 兜底用例（无数据 / LLM 已写跳过 / 只有 market_position / 只有 product_matrix / 龙头 vs 领先识别）+ 2 个 `TestRenderDeepDiveSections` LLM 已写 §5 跳过兜底与全空不派生 §5 断言；既有 §6-§16 编号断言全部迁移至 §6-§10；`tests/test_supply_chain_deep_dive_v3.py` + `tests/test_supply_chain_v3_tools.py` 章节注释 §10-§14 → §6-§10 同步；renderer 42 + v3 schema 50 + v3 tools 37 + services 17 共 146 用例全过；零现有 schema / 工具 / 业务逻辑改动，仅 renderer 编号常量 + 新增 1 个兜底渲染函数。
- [新功能] 供应链深度小节 v3 PR-B（5 个 LLM 工具层）：`src/agent/tools/supply_chain_tools.py` 追加 5 个新工具 `analyze_product_matrix`（§10 产品矩阵）/ `analyze_market_position`（§11 市场地位）/ `extract_key_partners`（§12 客户供应商）/ `analyze_industry_outlook`（§13 行业前景）/ `analyze_financial_quality`（§14 财务质量），全部 `ToolDefinition` 形式 + `category="analysis"` + 统一三段式契约（输入 ticker/company/market/industry_hint/top_k → KB 检索 → LLM 综合 → Pydantic 校验 → 返回结构化 dict）；共享 3 个辅助函数 `_get_v3_kb_retriever` / `_format_v3_kb_hits` / `_get_v3_chat_llm`（LLM adapter 复用 `LLMToolAdapter.call_text`）+ `_parse_v3_json`（markdown 围栏 + 嵌套 JSON 容错解析）。工具 prompt 强制「找不到字段返回 null 禁止估算」「年报『客户A/前五大之一』`is_anonymous=true` name 保留占位」「分业务占比加和须在 95-105%」「衰退行业 TAM 可豁免 50% 阈值」等 7 项契约。LLM 输出任何一条不通过 Pydantic 校验 → 跳过该条 + 保留其它 + 不抛异常（fail-open）。`ALL_SUPPLY_CHAIN_TOOLS` 从 5 → 10 个工具；`build_supply_chain_executor` 自动通过 `ALL_SUPPLY_CHAIN_TOOLS` 引用复用（零额外注册代码）。`tests/test_supply_chain_services.py` 工具数断言同步更新（5→10）；新增 `tests/test_supply_chain_v3_tools.py` 37 用例（注册 + 5 套 prompt 模板 + 5 个 handler fail-open/正常路径/契约违反跳过 + JSON 解析 + KB 命中格式化 + factory 源码引用校验），`flake8 --select=E9,F63,F7,F82,F821` 0 错误，PR-A 50 + PR-B 37 + 旧 supply_chain 155 共 242 用例全过。零现有工具改动（5 个旧工具 handler/prompt 0 改），仅追加；PR-C（executor system prompt 追加 + report_service 渲染 + DB 列 + API 字段）后续 PR 推进。
- [新功能] 供应链深度小节 v3 PR-A（基础设施层）：`src/schemas/supply_chain.py` 追加 6 个 Pydantic v2 模型（`ProductLineV3` §10 / `MarketPositionV3` §11 / `KeyPartnerV3` §12 / `IndustryOutlookV3` §13 / `FinancialQualityV3` §14 / 顶层 `SupplyChainDeepDiveV3`），全部走 `ConfigDict(strict=True, frozen=True, validate_assignment=True, extra="forbid")` + `@model_validator` 守业务不变式（TAM 衰退豁免 / 营收占比加和容忍 5% / rank-share 一致性）；新增 `src/services/supply_chain/industry_dna_loader.py` 静态兜底数据加载器（lru_cache 缓存 + YAML 安全解析 + PyYAML/JSON 降级 + fail-open 单文件异常隔离），新增 4 个核心行业 DNA（半导体/白酒/新能源电池/医药），`src/services/supply_chain/paths.py` 追加 `industry_dna_dir` / `industry_dna_path` 路径辅助（`SUPPLY_CHAIN_DNA_DIR` 环境变量覆盖）；`.env.example` 新增灰度开关 `SERENITY_DEEP_DIVE_V3_ENABLED=false`（PR-B/PR-C 完成后逐步开启）。零现有代码改动（6 个新模型全部追加到 schema 文件末尾，不动 v1/v2 任何模型）；`pyproject.toml` 把 `industry_dna_loader` 加入 pyright 严格类型扫描列表；新增 `tests/test_supply_chain_deep_dive_v3.py` 50 用例（schema 边界 / 契约校验 / DNA loader 全路径 / 损坏 YAML 容错），`flake8 --select=E9,F63,F7,F82,F821` 0 错误，旧 supply_chain 测试套件 155 用例全过（共 205 passed）。PR-B（5 个 LLM 工具 + handler + prompt）/ PR-C（executor system prompt 追加 + report_service 渲染 + DB 列 + API 字段）后续 PR 推进。
- [新功能] 供应链分析报告生成链路深度优化（v2）：① 新增 `src/services/supply_chain/kb_retriever.py` `SupplyChainKBRetriever` —— 包装共享 `KnowledgeBaseService.search`，多路召回（stock_code/stock_name/industry_hint/默认关键词）+ 多维加权（tag_weight × stock_match × recency_decay，half-life=180 天）+ cold start 4 段策略（cold_start / sparse / partial / rich），KB 命中作为一等公民流入报告生成；② 新增 `two_pass_extractor.py` `TwoPassSupplyChainExtractor` —— 解决 v1 一次抽取丢失"前五大供应商"等关系强度信息的痛点，第一轮识别实体、第二轮对每个候选实体反向检索 KB 全文 + 调公开数据补字段；③ 新增 `field_enrichment.py` `SupplyChainFieldEnricher` —— 接入 Tushare `top10_holders` / `main_business` 补 `concentration_pct` 和 `geographic_distribution`（失败降级，绝不编造），KB 二次检索补 `substitutability`；④ 新增 `graph_builder.py` `SupplyChainGraphBuilder` —— 合并 KB/LLM/公开数据产出 `SupplyChainGraph` 结构化图谱，自动算数据完整度披露（DataCompleteness）和 KB 覆盖率；⑤ 新增 `serenity_scorer.py` `SerenityScorer` —— 统一两条评分路径（修复 v1 单股路径与主题路径不一致的定时炸弹），按 `KB_DRIVEN_FACTORS` / `INDUSTRY_PRIOR_FACTORS` 分类加权（KB 加成上限 0.2 防止 KB 丰富标的上评分虚高），`SERENITY_SCORER_V2=false` 环境变量回退旧启发式。⑥ `src/services/supply_chain_data_service.py` 新增 `fetch_all_v2()` 主入口返回 `SupplyChainV2`（同时容纳 v1 字段向后兼容），`fetch_all_v2_legacy_compat()` 同时返回 v1+v2 dict 便于平滑迁移；⑦ `src/agent/tools/supply_chain_tools.py` 新增 `search_supply_chain_kb` 工具（category=knowledge），`SupplyChainExecutor` system prompt 强制要求第一步必调 KB 检索 + 报告新增「知识库参考」小节 + 「数据完整性披露」小节；⑧ `src/schemas/supply_chain.py` 新增 `ChainNodeV3`（每字段来源标注 + 字段来源一致性契约）/ `SupplyChainGraph` / `KBHitRef` / `DataCompleteness` / `SupplyChainV2` / `SerenityScoreResult` 等 v2 schema，全部走 Pydantic v2 `ConfigDict(strict=True, frozen=True, validate_assignment=True)`。完整 41 个新增测试全过（`tests/test_supply_chain_v2/`），旧 supply_chain 测试套件 267 个全过（共 308 passed），`py_compile` / `flake8` 0 错误。
- [改进] 报告页（深度投研 / 政策与公告双维度排雷 / 供应链分析 / 知识库）页面级布局改为「整页可滚动 + 报告区自然撑开」：根容器从 `h-[calc(100vh-...)] overflow-hidden` 改为 `min-h-[calc(100vh-...)]`，报告容器去掉 `flex-1 overflow-y-auto` 改为自然高度，桌面侧栏改为 `sticky top-X self-start max-h-[calc(100vh-Xrem)]` 自己滚自己。解决浏览器放大（zoom 200%+）后报告区域被 `overflow-hidden` 截断、用户只能看到一小段内容的问题；聊天类页面（缠论 / 郑希 / SupplyChain Chat / ChatPage）保持原有锁高度 + 消息流内部滚动模式。
- [修复] 六维详情「产业链定位」对 600176 / 601208 / 688002 等被标记「该维度暂无可用数据」：`src/analyzer.py:4213-4217` 之前用 `cleaned_text.find("{")` + `rfind("}")` 取 JSON 范围，遇到 LLM 在 prose 中夹带 `{` `}`（如 prompt 文本 "Start with { and end with }"）或在 JSON 后追加不完整第二段时会取错区间，导致 `result.six_dimension_inputs` 解析失败、`score_supply_chain` 7 个主观键全空、回退到 `数据缺失，使用中性分` 占位指标。新增 `GeminiAnalyzer._extract_json_candidate` 与模块级 helper `_candidate_json_open_positions` + `_scan_json_object_end`：① 优先解析 `\`\`\`json ... \`\`\`` 围栏块（手工 bracket-match 跨越嵌套对象）；② 否则从 `,` `:` `[` `{` `换行` 后出现的 `{` 起步，逐个候选做 bracket-match + JSON 解析；③ 优先选最大且带 `dashboard` / `six_dimension_inputs` / `code + operation_advice` 根键的对象，避免被 `intelligence.latest_news` 这种嵌套子对象抢匹配；④ fallback 找不到合法 JSON 时，扫描 LLM 思维链中的 "Six Dimension Inputs" markdown 子弹列表（`- chain_position: midstream (电子材料产业链中游)` 之类）通过 `_recover_six_dimension_inputs_from_prose` 重构出 `six_dimension_inputs` 子对象并合成最小 JSON 信封（标 `_recovered_from_prose: true`），让被 token 截断的 601208 / 688002 也能恢复 7 个键中的若干。新增 `tests/test_analyzer_json_extract.py` 15 用例：覆盖纯 JSON / prose 含 stray brace / markdown 围栏 / 嵌套对象 / 字符串含 `{}` / 转义引号 / 第二段不完整 JSON / 真实 600176 截断响应 / 真实 688002 围栏响应 / 截断 prose 恢复 / 思维链 prose 恢复 / 最小键数守卫。e2e 验证 8 只自选股全部 OK（修复前 600176 / 601208 / 688002 三只 NO_ROOT_KEYS，现全部 OK，其中 601208 / 688002 走 prose 恢复）。
- [修复] Web UI 治理与可访问性收敛：① `DeepResearchPage` 删除按钮（`<span role="button">`）和历史刷新按钮移除原生 `title=` 属性，改用 `aria-label` + 图标 `aria-hidden="true"`，符合 `tests/ui_governance.test.ts` 治理规则（禁止 `<button|a|input|textarea|select|div|span>` 出现 native title）。② `PolicyMinesweeperPage` 状态徽章 `<span>` 移除 `title={ok ? '成功' : '失败/降级' : '未知'}` 原生属性，改为 `aria-label="${label}：成功 | 失败或降级 | 状态未知"`。③ `ReportOverview` 市场阶段 Badge 和日线未完成 Badge 加 `role="img" aria-label=`，满足 `getByLabelText` 测试；关联板块容器由 `<div>` 升级为 `<section role="region" aria-label={text.relatedBoards}>`，内部 `<div>` 加 `home-related-board-list flex flex-nowrap gap-2 overflow-x-auto` 类，让 `getByRole('region', { name: '关联板块' })` 和 `.home-related-board-list` 选择器都能命中。④ `apps/dsa-web/src/index.css` 新增 `.home-related-board-list` 滚动条样式（`scrollbar-width` + WebKit `::-webkit-scrollbar` 配套），让 flex-nowrap + overflow-x-auto 在窄屏滚动时视觉一致。⑤ `apps/dsa-web/src/setupTests.ts` 增加全局 `afterEach` 自动清理 `localStorage`，降低跨测试并发污染导致 `ChatPage` / `StockScreeningPage` 等偶发失败；同步在 `ChatPage.test.tsx` 顶部 `afterEach` 中调用 `vi.restoreAllMocks()`。⑥ `DeepResearchPage` 删除按钮 aria-label 使用 `item.stock_name || item.stock_code || item.id`（与 `DeepResearchReportItem` 类型字段对齐）。
- [改进] 设置功能中英混搭收敛（v2）：① 新建 `apps/dsa-web/src/locales/settingsText.ts` 与 helper（`getSettingsProtocolLabel` / `getSettingsCapabilityLabel|Hint` / `getSettingsChannelStatusLabel` / `getSettingsStageLabel` / `getNotificationErrorCodeLabel` / `getNotificationChannelDisplayName` / `formatSettingsText`），覆盖 LLM 渠道、通知测试、设置占位等高频用户场景；② `LLMChannelEditor` 协议下拉改为「OpenAI 兼容协议 / DeepSeek / Gemini / Anthropic / Vertex AI / Ollama」；渠道卡 `protocol` 徽章通过 `getSettingsProtocolLabel` 渲染（不再裸露 `openai` / `vertex_ai` / `ollama` 等原始 enum）；能力选择和结果徽章（`JSON` / `Tools` / `Stream` / `Vision`）本地化为「JSON 输出 / 工具调用 / 流式输出 / 视觉能力」；状态徽章 `连接正常 / 连接失败 / 测试中 / 未填写 API Key`；阶段标签 `model_discovery` 「模型发现」→「模型列表获取」、`chat_completion` 「聊天调用」→「模型调用」；保存按钮「保存中...」→「保存中…」「保存 AI 配置 / 保存渠道配置」；模型计数「`{n} 个模型已配置` / `未配置模型`」按 `useUiLanguage` 切换；能力检测摘要「通过 {n} 项，失败 {n} 项，跳过 {n} 项」；发现提示「支持 `/models` 的 OpenAI Compatible 渠道可自动拉取模型」→「支持 /models 接口的 OpenAI 兼容渠道可自动拉取模型列表」；YAML 路由提示由「运行时主模型 / 备选模型 / Vision / Temperature ……」「运行时主模型、备用模型、视觉模型和采样温度 ……」；`buildLlmFailureText` 拼接「（原始摘要：…）」→「（{语言}rawMessagePrefix：…）」；③ `NotificationTestPanel` 渠道下拉复用 `getNotificationChannelDisplayName`（企业微信 / WeCom、飞书 Webhook / Feishu Webhook、邮件 / Email、Server酱 3 / ServerChan 3、自定义 Webhook / Custom Webhook）；尝试列表 `Attempt {n}`→「第 {n} 次尝试」；`HTTP {code}`→「HTTP 状态码 {code}」；`{n} ms`→「耗时 {n} 毫秒」；`errorCode` 原始值映射为「配置不完整 / 网络异常 / 请求超时 / HTTP 错误 / 鉴权失败」（含 `http_500/502/503/504`）；`target` 缺失时回落到「通知渠道：{label}」而非显示原始 `serverchan3` / `wechat`；④ `SettingsField` `normalizeSelectOptions` 在「label === option value」时渲染为「未知选项 ({raw})」替代直接展示原始 enum；⑤ `SettingsHelpButton` 头部新增「配置键 / Configuration key」副标题 + 等宽字体 `fieldKey`，避免与正标题混淆；⑥ `systemConfigI18n.ts` 修订：分类描述 `与多 Agent 编排` → `和多 Agent 编排`；`TELEGRAM_MESSAGE_THREAD_ID` 「Telegram 话题 Thread ID」→「Telegram 话题 ID」；`PUSHPLUS_TOPIC` 「PushPlus 分组 Topic」→「PushPlus 分组主题」；`PUSHOVER_USER_KEY` 「Pushover User Key」→「Pushover 用户 Key」；`CUSTOM_WEBHOOK_BODY_TEMPLATE` 「Body 模板」→「请求体模板」；`ADMIN_AUTH_ENABLED` 「鉴权」→「认证」；`AGENT_DEEP_RESEARCH_BUDGET` 加「深度研究」中文主名；`AGENT_CONTEXT_COMPRESSION_TRIGGER_TOKENS` 「tokens」→「Token 数」；`AGENT_CONTEXT_PROTECTED_TURNS` 「轮次」→「轮数」；`REPORT_LANGUAGE` 描述补「zh 表示中文，en 表示英文」；`MARKET_REVIEW_REGION` 描述补「例如 A 股 cn / 港股 hk / 美股 us」；`MARKET_REVIEW_COLOR_SCHEME` 描述 raw enum 用 `` `green_up` `` / `` `red_up` `` 反引号包裹。⑦ 同步更新 `SettingsField.test.tsx` / `LLMChannelEditor.test.tsx` / `NotificationTestPanel.test.tsx`；新增 `apps/dsa-web/src/locales/__tests__/settingsText.test.ts`（7 用例覆盖协议 / 能力 / 阶段 / 状态 / 错误码 / 渠道 / 模板）。
- [改进] 中英混搭 UI 文案收敛（v1）：① 新建 `apps/dsa-web/src/locales/knowledgeText.ts`，`KnowledgeSearchResults` / `KnowledgeDocumentList` 接入 `useUiLanguage()` 并将 `source_type`（text/markdown/pdf/url）、`validation_status`（VERIFIED/CONFLICT/USER_ONLY/PENDING）、`chunks`、删除按钮 aria 等原始枚举/英文单位映射为中英本地化文案；② 新建 `getRunFlowEventTypeLabel`，`RunFlowEventList` 事件 `type` 不再直接渲染后端内部事件名（`task_created`、`provider_fallback` 等），未知类型回落到「其他事件 / Other event」；③ `uiText.ts` 关键文案修订：`usage.breakdown` 「Breakdown」→「用量明细」；`usage.promptTokens`/`usage.completionTokens`/`usage.totalTokens` 统一为「输入 Token / 输出 Token / 总 Token 数」；`usage.callTypeDetail` 同步；`usage.eyebrow` 「Usage」→「用量」；`usage.recentCallsDescription` 中 `token` 大小写统一；`decisionSignals.activeOnly` / `archiveConfirm` / `invalidateConfirm` / `latestDescription` / `noLatestDescription` 中「active」改为「有效」；`runFlow.summary.task`/`trace` 「Task/Trace」→「任务 ID / 链路 ID」；`runFlow.events.filter.problems`「失败/告警」→「失败或告警」；`runFlow.events.filter.fallback`「降级回退/重试」→「降级或重试」；`runFlow.summary.fallbackCount` 同步；`runFlow.status.fallback`「降级回退」→「已回退」；`runFlow.edge.fallback` / `nodeDetails.count.fallback`「降级回退」→「降级或回退」；`runFlow.graph.startedAt`「开始」→「开始时间」；`settings.authSetPasswordPlaceholder` 中文括号 `()` → `（）`；`settings.fieldAddKey`「添加 Key」→「添加密钥项」；`layout.appFallbackDescription` 中文「Web workspace」→「Web 工作台」；④ `featureText.ts` 告警 `scoreDropAtLeast`「Score 下降 >= {value}」→「评分下降不少于 {value}」；`ALERT_FORM_TEXT.scoreDropThreshold` 同步；`ALERT_MARKET_REGION_OPTIONS` 中文选项去除 `(cn)/(hk)/(us)` 内嵌代码（与 A 股 / 港股 / 美股等用户视角一致），同步 `components/alerts/AlertRuleForm.tsx` 与 `pages/PortfolioPage.tsx`；⑤ 桌面端 `apps/dsa-desktop/renderer/loading.html` 启动页全英文文案 → 中文（`<html lang="zh-CN">`，标题/状态/提示/错误全部本地化，保留 CJK 字体栈），错误块从「Error: raw」改为「本地服务启动失败，请查看桌面端日志后重试：raw」；⑥ 同步更新 `KnowledgeSearchResults.test.tsx` / `KnowledgeDocumentList.test.tsx` / `RunFlowEventList.test.tsx` / `RunFlowPanel.test.tsx` / `RunFlowGraph.test.tsx` / `AlertRuleList.test.tsx` 断言。新增 `apps/dsa-web/src/locales/knowledgeText.ts` 与 `getRunFlowEventTypeLabel` 工具函数。
- [修复] type-safety CI 阻断：pyright 在 `src/scheduler.py:225` 报 `Object of type "None" cannot be called`（`_task_callback: Optional[Callable]` 在 `_wrapped()` 闭包内调用），闭包无法跨函数追踪 `set_daily_task` 已通过的 None 守卫。改为在调用闭包前先把 `self._task_callback` 抓取到本地变量 `task_callback` 并显式 None 守卫，再让闭包只引用本地变量；同时 20 个 `__all__` 含 `__getattr__` lazy import 的 `reportUnsupportedDunderAll` warning（在 `src.agent` / `src.services` / `src.agent.skills` 等通过模块级 `__getattr__` 延迟加载重依赖的包中产生，pyright 不跟踪 `__getattr__`）在 `pyproject.toml` 关闭该规则以保留 lazy import 契约。
- [修复] 基本面 snapshot 陈旧数据被错标 `ok`：根因 `data_provider/base.py` 的 `_infer_block_status` 只看 payload 是否非空，AkShare 三个失败接口（`stock_yjyg_em` / `stock_yjkb_em` / `stock_gdfx_top_10_em`）在异常路径上回退到的旧文本（如 `earnings.forecast_summary="预计2020年1-3月..."`、`quick_report_summary="2023-04-14"`）仍被标 `ok`，下游五段式投研（`research_integration_service`）直接消费 payload 生成供应链/价值/情景章节，导致报告"停在 2023/2024 年"。新增 `DataFetcherManager._detect_payload_staleness`（扫描字符串中的 4 位年份，最新年份 < `current_year - 1` 视为陈旧）+ `_downgrade_for_staleness`（仅作用于 `ok`→`partial`），在 `growth` / `earnings` / `valuation` / `institution` 四处 `_infer_block_status` 之后插入降级；下游 `block_statuses` 聚合 `result_ctx.status` 自动落 `partial`（多级降级：陈旧 → partial → 失败链路可继续降为 failed）。正则原用 `\b` 单词边界，**中文文本里 `2020年` 后续是汉字而非 word boundary 会漏匹配**（验证中先误报 22/48 命中），改为 `(?<![0-9])(20[12]\d)(?![0-9])` 数字邻接界定后命中 48/268，且不误判 `12020` / `20205`。零依赖新增、零 schema 变更、不动 `fundamental_snapshot` 表结构、不影响 `_should_cache_fundamental_context`（陈旧块仍不缓存）。新增 `tests/test_fundamental_staleness.py`（10 用例覆盖：空 payload / 阈值年 / 陈旧年 / 嵌套 dict 扫描 / 无年份 / `_downgrade_for_staleness` 仅降 `ok` / 中文字符后年份 / 数字邻居非年份）；现有 `test_fundamental_context.py` / `test_fundamental_adapter.py` / `test_yfinance_fundamental_adapter.py` 81 用例全过；`py_compile data_provider/base.py` 通过；`flake8 --select=E9,F63,F7,F82` 0 错误。真实 DB 复现：268 条 snapshot 中 48 条 `earnings` 块从 `ok` 自动降 `partial`（覆盖 8 只代码：300260/300623/300054/300003/002957/002617/688002/688486）；e2e 模拟用真实陈旧 bundle 走完整 `get_fundamental_context` 路径：整体 `result_ctx.status` 从 `ok` 落 `partial`，各 block 经多级降级到 `failed`，**真实新鲜数据**（如 600519 snapshot 270 `institution.institution_holding_change=0.0`）不被误杀保持 `ok`。iFinD 3 个测试失败为历史测试顺序污染（iFinD fetcher 单例缓存 `available=True` 跨测试泄漏），与本改动无关。
- [修复] AkShare 三个失败接口下 Tushare/iFinD 兜底缺失：原 `get_fundamental_context` A 股路径只调一次 `AkshareFundamentalAdapter.get_fundamental_bundle`，AkShare 三个失败接口（`stock_yjyg_em` / `stock_yjkb_em` / `stock_gdfx_top_10_em`）在当前 Python 环境抛 `TypeError` / `KeyError` / `FileNotFoundError` 时**直接吞掉**——`growth.data` 4 个 anchor 全 `None`、`earnings` 空、`institution` 空，五个核心字段（`revenue_yoy` / `net_profit_yoy` / `roe` / `gross_margin` / `top10_holder_change`）从未到达 `fundamental_snapshot` 表，下游 `_assemble_five_section_report` 全部用 null/旧文本。即便 #1 修复把陈旧数据降级为 partial，**根因**（无真实数据流入）仍未解决。新增 `data_provider/tushare_ifind_fundamental_adapter.py`（`TushareIfindFundamentalAdapter`），与 `AkshareFundamentalAdapter.get_fundamental_bundle` 同形态；优先 iFinD MCP（13 个 anchor 真实可调），Tushare 在 basic-plan token 缺财务接口时 fail-open 静默跳过；iFinD 不支持文本类字段（`forecast_summary` / `quick_report_summary`）时**不构造虚假文本**，避免再产生 #1 描述的 2020 陈旧数据。`growth` 4 个 anchor 用 `asyncio.gather` 并发（`asyncio.run` 在 worker thread 内启动独立事件循环）以应对 iFinD MCP 高延迟；测试用 fake 验证 `max_in_flight=4` 真的并发。`_normalize_ts_code` 把 6 位 A 股归一为 ts_code（600xxx→SH/000xxx→SZ/300xxx→SZ/688xxx→SH/920xxx→BJ）。`data_provider/base.py` 新增 `_is_growth_block_thin` / `_is_earnings_block_thin` / `_is_institution_block_thin` 三个 thin 检测；A 股路径在 AkShare bundle 后插入 fallback 触发：仅当任一块 thin 且 adapter.available=True 时调用，**只填 None 字段**不覆盖 AkShare 已返回的非空值。`fallback_budget` 用 `max(min(8.0, fetch_timeout), remaining_seconds - 4.0)` 保证 capital_flow / dragon_tiger / boards 后续阶段还有 budget（修复 `test_non_etf_board_budget_not_forced_to_zero` 回归）。source_chain 通过 `bundle_chain.extend(fallback_chain)` 把 iFinD 溯源（4 个 anchor）注入到 `growth` 块的 source_chain，blocks aggregation 阶段把同一 list 复制给 3 个块导致重复 3 次——这是历史行为，非本次引入，未触动。新增 `tests/test_fundamental_fallback.py`（15 用例：薄块检测 6 + adapter 行为 6 + ts_code 归一 3 + concurrent 路径 1 `max_in_flight=4`）；`test_fundamental_staleness.py` 10 + `test_fundamental_context.py` 21 + `test_fundamental_adapter.py` 19 + `test_yfinance_fundamental_adapter.py` 18 共 83 个相关用例全过；`py_compile` / `flake8 --select=E9,F63,F7,F82` 0 错误。E2E（用工作的 iFinD fake 通过 service 路径）：`get_fundamental_context("600519")` 跑通，`growth` 块从 `failed` 升为 **`ok`**，4 个 anchor 注入 `revenue_yoy=8.5 / net_profit_yoy=-4.5 / roe=33.5 / gross_margin=91.0`，source_chain 写入 12 条 iFinD 溯源。**未验证项**：真实 iFinD MCP 在当前服务端对 `get_stock_financials` 返回 `Received session ID → Negotiated protocol → GET stream disconnected, reconnecting in 1000ms` 无限循环（已通过日志观察到 13 次 session id），是上游 iFinD MCP 服务端问题而非本代码 bug——`IfindFetcher._async_fetch` 真实网络路径下被 8-30s budget 截断时 `AnchorReading` 返回 None。修复路径建议：把 `IfindFetcher` 改为常驻事件循环 + 复用 MCP session（已在文件注释中标记 Phase 0），下次单独 PR。
- [新功能] `fundamental_snapshot` 表新增 `as_of_date` 列（`YYYY-MM-DD`），把 AkShare / iFinD / Tushare 三层数据源真正"锚定到哪一天"写进 schema，让 staleness 检测器、报告模板和未来回测都能直接读这个字段而不用再扫文本。`src/storage.py` 在 `FundamentalSnapshot` model 加 `as_of_date = Column(String(10), nullable=True, index=True)` + `__table_args__` 新增 `ix_fundamental_snapshot_as_of` 索引（与 `created_at` 索引并列）；`save_fundamental_snapshot` 增加 `as_of_date: Optional[str] = None` 形参，调用方 `src/core/pipeline.py:482` 显式 `as_of_date=fundamental_context.get("as_of")` 透传。新增 `scripts/migrate_fundamental_snapshot_as_of_20260708.py`（幂等迁移）：先 `PRAGMA table_info` 探测列再 `ALTER TABLE ADD COLUMN`，避免重复迁移报错；索引同样 `IF NOT EXISTS`；回填两步：① 从 `payload` 内 `earnings` / `growth` / `institution` / `valuation` 块扫描最大 4 位年份（用 `(?<![0-9])(20[12]\d)(?![0-9])` 避免误匹配 `12020` / `20205`），② 当 payload 完全没有年份时按 `created_at` 上一年 12-31 回填（A 股年报披露窗口 1-4 月，保守锚点用 prior year）。运行结果：279 行 100% backfill，分布 `2020-12-31 × 26`（含 2020 文本的旧 AkShare forecast）+ `2023-12-31 × 22`（含 2023 文本的旧 quick_report）+ `2025-12-31 × 231`（基于 created_at 推算），再跑一次 `[SKIP] no NULL as_of_date rows to backfill` 确认幂等。`data_provider/base.py` 新增 `_derive_as_of_date(result_ctx)`：① 优先 `result_ctx["as_of"]`（iFinD 兜底写为 `YYYY1231` 紧凑格式，归一为 `YYYY-MM-DD`），② fallback 扫 earnings→growth→institution→valuation 取最大年份→`YYYY-12-31`，③ 都没有返回 `None`。两处 `get_fundamental_context` 路径（离岸 + A 股）都在 `result_ctx["status"]` 聚合后立刻写入 `result_ctx["as_of"] = self._derive_as_of_date(result_ctx)`。iFinD/Tushare 兜底块在合并完 anchor 后用 `result_ctx.setdefault("as_of", fb_as_of)` 把 iFinD 报告的 `as_of` 透传——这是真实路径中 as_of 真正落库的关键。`_detect_payload_staleness` 增加 `isinstance(payload, dict) and "as_of" in payload` 早返回：拿到 result ctx 时**优先信任 as_of_date 而不是文本扫描**，确保"新 2025 数据里残留一段 2020 历史注释"不会被误判陈旧；block-level fallback 路径仍走文本扫描。`_parse_as_of_year(as_of)` 静态方法：`YYYY-MM-DD` 和 `YYYYMMDD` 都接受。新增 `tests/test_fundamental_as_of.py`（13 用例：`_derive_as_of_date` 7 含 `YYYY1231` / `YYYY-MM-DD` 归一 / 块内 fallback / max across blocks / None cases；`_detect_payload_staleness` 4 含 "fresh as_of 覆盖 stale text" / "stale as_of 强制降级" / 边界 / 文本扫描 fallback；`_parse_as_of_year` 3）。全 fundamental suite 79 用例全过（含已有 66 + 新增 13）。E2E（真实 service 路径）：`POST /api/v1/analysis/analyze {"stock_code":"600519","force_refresh":true}` 跑通后 snapshot 281 写入 `as_of_date=2025-12-31`，`payload` 顶层 `as_of=2025-12-31`，`growth` 块 status 从 `#1/#2 修复`后的 `failed/partial` 进一步升 **`ok`**，4 个 anchor 中 `net_profit_yoy=-4.5323` 和 `gross_margin=91.2934` 是 iFinD 兜底拿到的真实 2025-12-31 期间数据（`revenue_yoy` / `roe` 在当前 iFinD 服务端仍 reconnect 循环中未拿到，与 `#2 修复` 文末已记录的"上游 iFinD MCP 服务端问题"一致）。`flake8 --select=E9,F63,F7,F82` 0 错误；`py_compile` 通过。**未验证项**：旧的 `save_fundamental_snapshot` 调用方若不传 `as_of_date` 也能兼容（默认 None，列 NULL-able）；`get_latest_fundamental_snapshot` 等读路径未变（write-only 仍写优先）；报告模板未在本 PR 改动——`as_of` 在 payload 顶层已可用，下游模板可选择性展示。
- [改进] iFinD MCP 客户端升级为常驻 daemon 循环 + 共享 session：`IfindFetcher.__init__` 默认 timeout 30s（之前 8s）+ 新增 `_ensure_loop` 在首次 `fetch` 时启动 daemon 线程 + `_submit` 通过 `asyncio.run_coroutine_threadsafe` 把协程投到该 loop（而不是每次 `asyncio.run` 启停 loop + 重建 streamablehttp 连接）；`_async_fetch` 改为通过 `_ensure_session` 共享 `ClientSession`，跨 anchor 复用同一 session；`_close_session` 在 transport error 时主动 teardown 让下次 call 重连；`fetch_main_inflow_series` 同样走 daemon loop 替代 `asyncio.run`。`TushareIfindFundamentalAdapter._gather_growth_reads` 改为 `ThreadPoolExecutor(max_workers=4)` + `as_completed` 并发读 4 个 anchor + 5 个 period 候选，每个 worker 调 `IfindSource.read` 同步（不创建新 event loop），测试用 `max_in_flight=4` 验证真并发。`DataFetcherManager.__init__` 仅在 `IFIND_MCP_TOKEN` 和 `IFIND_MCP_ENDPOINT` 都配置时才创建 IfindSource（避免无 env 时也建 daemon thread）；fallback 块 `if isinstance(fallback_bundle, dict):` 缩进修正（之前 `fb_earnings` / `fb_institution` 没缩进到 if 块内导致 `NoneType.get` AttributeError）。新增 `TestIfindFetcherDaemonLoop` 2 用例（loop 幂等 + available=False 时不启动）；`test_concurrent_path_with_async_fetcher` 改为 `test_concurrent_path_with_thread_pool`（fake 用 `read` 同步，验证 `max_in_flight=4`）。`test_etf_market_downgrades_to_partial_or_not_supported` 显式 mock `manager._tushare_ifind_adapter` 为 `available=False` 避免触发真实 iFinD 客户端。所有 fundamental suite 122 用例全过（含已有 79 + #2 fallback 17 + ifind daemon 2 + ETF 1 修复 + #3 as_of 13 + concurrency test refactor）。`flake8 --select=E9,F63,F7,F82` 0 错误；`py_compile` 通过。**未验证项**：当前 iFinD MCP 服务端 `Received session ID → Negotiated protocol → GET stream disconnected, reconnecting in 1000ms` 无限循环（13+ 次 session id），`fallback` 块触发但 `IfindFetcher._async_fetch` 内部 `_ensure_session` 阻塞在 streamable_http_client 握手，**4 个 anchor 全部返回 None**。snapshot 286/289 在新代码下 0 anchor（之前 snapshot 281 拿到 2 个 anchor 仅为服务端瞬时正常）——这是上游 iFinD MCP 服务端问题不是本客户端代码 bug。修复路径建议：把 `streamablehttp_client` 换为 long-lived SSE 流（已在 iFinD fetcher 注释中标记 Phase 1.5），单独 PR。
- [新功能] 报告模板加陈旧数据提示 + `as_of` 日期透出：原模板只渲染 `score / signal_emoji / operation_advice / trend_prediction`，用户看不到"基本面数据是哪一天的"，出现 `#1` 修复描述的"供应链分析停在 2023/2024 年"时无任何 UI 提示。`src/services/report_renderer.py` 把 `_is_stale` / `data_freshness_line` 提取到 module 顶层（可被测试 import）：`_is_stale(as_of, current_year)` 返回 `True` 当 as-of 年份 < current_year - 1；`data_freshness_line(as_of, language, current_year)` 中文返回 `📅 数据截至 YYYY-MM-DD。`（新鲜）/ `⚠ 数据截至 YYYY-MM-DD，可能已陈旧，请结合最新公告判断。`（陈旧），英文对应 `📅 Data anchored to YYYY-MM-DD.` / `⚠ Data is anchored to YYYY-MM-DD — content may be stale. Treat with caution.`。`render` 路径：每个 `enriched` 条目从 `result.fundamental_context["as_of"]` 提取 as-of 计算 `is_stale_fundamental` + 生成 `data_freshness_badge`，注入 Jinja context。`templates/report_markdown.j2` 在每个 stock heading 后插入 `{% if e.data_freshness_badge %}{{ e.data_freshness_badge }}{% endif %}`；summary 列表每行末尾追加 `{% if e.is_stale_fundamental %} · ⚠{{ e.as_of_date }}{% endif %}` 让 summary 也能一眼看出陈旧。`templates/report_wechat.j2` 同样在 `###` 标题行后插入 freshness 行。`templates/report_brief.j2` 不加（summary_only 风格一致）。新增 `tests/test_report_freshness.py`（12 用例：`_is_stale` 4 含新鲜/阈值/陈旧/无效输入；`data_freshness_line` 5 含中英文新鲜/陈旧/空；render 端到端 3 含 markdown 模板含 / 不含 as-of 各场景）。`py_compile` / `flake8` 0 错误。**E2E**：用 `AnalysisResult(fundamental_context={"as_of":"2023-12-31"})` 调 `render("markdown", [result])`，输出含 `🟡 **新莱应材(300260)**: 持有 | 评分 55 | 震荡 · ⚠2023-12-31` 摘要行 + 详细行 `⚠ 数据截至 **2023-12-31**，可能已陈旧，请结合最新公告判断。`——用户报告的"供应链/价值停在 2023 年"现象**现在 UI 明确警示**。
- [修复] 供应链分析 PDF 下载文件名被前端硬编码覆盖：根因 `apps/dsa-web/src/api/supplyChainReports.ts` 的 `downloadPdf` 仍走旧的 `a.download = `supply_chain_${reportId}.pdf` 直接覆盖，导致后端 `FileResponse` 正确发出的 `科瑞技术（002957）供应链分析报告20260630.pdf` / `AI半导体供应链供应链分析报告20260630.pdf` 在浏览器侧丢失，始终下载到 `supply_chain_sc_xxx_1.pdf`。改为复用共享 `downloadPdfFromUrl(url, 'supply_chain', reportId)`（与 `deepResearch.ts` / `policyMinesweeper.ts` 一致），由 helper 解析 `Content-Disposition: filename*=UTF-8''...` 后写入 `a.download`。测试 `apps/dsa-web/src/api/__tests__/supplyChainReports.test.ts` `downloadPdf 成功` 用例补 `content-disposition` 头 mock（业务文件名断言与 `policyMinesweeper.test.ts` 对齐），验证 helper 路径生效。供应链后端逻辑（`api/v1/endpoints/supply_chain_reports.py` 已正确分支单股型 / 主题型）零改动。
- [新功能] PDF 业务文件名（按 `docs/pdf-download-filename-plan.md`）：单股报告（深度投研 / 政策与公告排雷）用 `股票名（代码）报告类型YYYYMMDD.pdf` 命名（如 `科瑞技术（002957）深度投研报告20260630.pdf`）；供应链分析用主题型 `主题供应链分析报告YYYYMMDD.pdf`（阶段 1，按文档 §供应链报告边界）。日期取 `created_at` 而非下载当天，股票名为空 fallback 到代码；后端新增 `src/services/report_filename.py` 共享 helper，前端新增 `apps/dsa-web/src/api/download.ts` 解析 RFC 5987 `filename*=UTF-8''...`，三 API wrapper 改用共享 helper 不再硬编码 `<a download>`。
- [修复] 政策与公告双维度排雷：放宽 Pydantic `stock_code` 入口约束并加 `field_validator` 调 `normalize_code` 自动归一化（`600519.SH` / `SH600519` / `920493.BJ` → `600519` / `600519` / `920493`），与 deep_research 的 `endpoint 层 normalize_a_share 兜底` 行为一致；保留 `model_config=ConfigDict(strict=True, frozen=True, validate_assignment=True)`，畸形输入（空 / 美股 / 港股 / 乱码）仍 422。修复前端 `StockAutocomplete` 传 `canonicalCode`（含 `.SH/.SZ/.BJ` 后缀）触发的 422 报错。
- [文档] 审计并重写知识库功能方案，收敛为 SQLite FTS5 优先的私有资料库 MVP，明确知识库证据优先级、API/数据模型、安全边界、报告集成规则、测试矩阵与向量 RAG 后续阶段。
- [新功能] 知识库 MVP（Phase 0）：SQLite FTS5 全文检索私有资料库。新增 schemas/knowledge_base.py（Pydantic v2 schemas）、services/knowledge_base_parser.py（文本/Markdown/PDF 解析 + SSRF 防护）、services/knowledge_base_service.py（文档 CRUD + 全文检索）、api/v1/endpoints/knowledge.py（REST API）、agent/tools/knowledge_base_tools.py（Agent 工具 search_knowledge_base）。支持文本/Markdown 上传、PDF 解析、URL 抓取（best-effort）、文档管理（增删列表）、全文检索（支持股票代码/名称/标签过滤）。新增 .env.example 知识库配置项。知识库证据优先级低于公告/结构化数据。
- [测试] 新增知识库测试套件（78 用例）：test_knowledge_base_schema.py（schema 验证）、test_knowledge_base_parser.py（文本/Markdown 解析 + SSRF 防护）、test_knowledge_base_service.py（服务层 CRUD + 检索）、test_knowledge_base_tools.py（Agent 工具）、test_knowledge_base_api.py（API 端点）。
- [新功能] 消息源新增 x.com（海外媒体，复用 adanos per-ticker，全市场）：新增 `XSearchProvider`（`src/search_service.py`），经查证复用现有 adanos `/x/stocks/v1/stock/{ticker}`（一次调用同时返回聚合舆情 buzz/sentiment/bullish/bearish + `top_tweets`），**零新外部依赖、零新 env**（复用 `SOCIAL_SENTIMENT_API_KEY`/`SOCIAL_SENTIMENT_API_URL`，与 `SocialSentimentService` 共享同一账号）。按市场自适应解析 ticker（新增纯函数 `resolve_x_ticker`：US 代码即 ticker、HK/A 股非美格式返回 None），`top_tweets` → `SearchResult`（合成稳定 `x.com/{author}/status/{...}` URL 便于 NewsIntel 去重），聚合舆情作首条摘要行。经 SearchService 自动流入 `search_stock_news`/`search_comprehensive_intel`（`isinstance(XSearchProvider)` 分支传 `ticker`，类比 Tavily `topic`/Brave `search_lang` 特殊参数处理）。可靠性复用 `BaseSearchProvider` key 轮询 + tenacity 重试 + per-ticker TTL 缓存（单飞）+ 熔断（连续失败冷却跳过）+ fail-open（`found:false`/无 ticker/HTTP 错误/异常 → 空结果，绝不抛）。现实覆盖：美股全直连、港股靠 ADR、A 股大概率 `found:false` 静默跳过（x.com 客观现实，非设计缺陷）。仅作 LLM 文本上下文，**不改** `score_sentiment()`。新增 `tests/test_x_search.py`（39 用例 + 2 个 opt-in 真 API 集成测试，离线 mock adanos，新代码 100% 覆盖）。
- [改进] PDF 渲染器统一（按 `docs/pdf-generation-unification-plan.md`）：`src/md2pdf.py` 不再依赖 `formatters.markdown_to_html_document`（其面向 web/邮件的 `table { display: block; overflow-x: auto }`、`:hover`、`max-width: 900px` 等 CSS 污染 PDF 分页）。改为 `markdown2.markdown` + 静态 HTML 模板 + PDF 专用 CSS（`@page 20mm 18mm`、CJK 字体栈、表格 `table-layout: auto` + `overflow-wrap: anywhere`、h1-h6 机构研报样式）。公共契约 `markdown_to_pdf_file(md, out) -> Optional[str]` 不变；保留 `_prepare_weasyprint_env`/`_pdf_lock`/`_PDF_LOCK_TIMEOUT` 三个底层基础设施；不传 `base_url`、不加载远程资源、输入仅系统生成 markdown。
- [改进] 彩色 emoji 剥离下沉到 `src/md2pdf.py`（共享 `strip_emoji_for_pdf`），删除 `src/services/supply_chain_report_service.py` 局部 `_EMOJI_STRIP_RE` + `strip_emoji_for_pdf`（旧 import 路径保留为 back-compat re-export 不破坏现有调用方）。深度投研 / 政策与公告排雷 / 供应链分析三处报告自动受益，避免单点补丁式修复。
- [改进] 三个 PDF 下载端点（`api/v1/endpoints/{deep_research,policy_minesweeper,supply_chain_reports}.py`）的 `FileResponse` 增加 `Cache-Control: no-store, no-cache, must-revalidate` + `Pragma: no-cache` + `Expires: 0`，禁止浏览器/中间层缓存旧 PDF（服务端 `pdf_path` 缓存仍复用，no-store 只要求浏览器回源）。
- [改进] 补 h1-h6 默认样式（PDF 必有标题，文档 §6.3 漏规定，PR 实施时补充）：h1=18pt、h2=15pt、h3=13pt、h4=12pt、h5=11pt、h6=11pt #555。防止 h1 跳到 WeasyPrint UA 默认 24pt（过大）、h5/h6 比正文 11pt 还小（反直觉）。
- [文档] 新增 `docs/x-media-source-plan.md`（v3 查证定稿）：x.com 海外媒体消息源接入方案，记录 adanos 查证结论（标准账号可用 per-ticker 情绪 + top_tweets）、Path A 集成架构、市场覆盖现实、可靠性策略、TDD 实现计划与回滚路径。
- [文档] 新增 PDF 下载文件名统一方案，规划深度投研、政策与公告排雷、供应链报告的中文可读下载名、前后端收口、测试矩阵与供应链主题型报告边界。
- [新功能] 新增 `AgentReachService` 底层数据源服务（`src/services/agent_reach_service.py`）：封装 Agent-Reach web（Jina Reader，零配置） + 雪球（官方 API + cookie）双渠道，统一输出 frozen dataclass；懒加载委托，fail-open（未安装/渠道异常返回 `None`/`[]`），绝不拖垮主流程；`agent_reach` 零依赖声明。公共 API：`read_url(url)` / `get_xueqiu_hot_posts/stock_quote/search_stocks/hot_stocks` / `health_check()` / `is_available()` / `unavailable_reason()`。`tests/test_agent_reach_service.py`（33 用例，100% 行覆盖，零真实网络）。
- [新功能] 供应链分析新增「双源校验」工具 `verify_supply_chain_evidence`：对报告中的「公司 / 板块归属」事实做东方财富 + 同花顺结构化双源校验，返回 `status`（confirmed/partial/conflict/unverified/not_applicable）+ `confidence`（high/medium/low）+ 两源证据 + 成分股重合度 + matched_by 维度。新增 `data_provider/supply_chain/cross_source.py`（纯逻辑判定层，镜像 `data_provider/cross_source_validator.py` 的 Protocol + fail-open 设计）：归一纯函数（A 股 6 位代码归一 / 名称标准化 / 板块匹配 / 成分股 Jaccard 重合度）+ 决策表纯函数 `judge_verification` + `SupplyChainSourceProbe` Protocol（N 源可插拔）+ `EastMoneyProbe`（复用 `ConceptBoardProvider`）+ `ThsAkshareProbe`（akshare `stock_board_concept_name_ths` 概念列表 + 同花顺概念详情页分页抓取成分股——akshare 1.18 已无 `stock_board_concept_cons_ths`，成分股走 `q.10jqka.com.cn/gn/detail/code/{code}/order/desc/page/{N}/` GBK 正则翻页，封顶 10 页；`http_get` 可注入便于离线单测，源标记 `akshare_ths`）+ `SupplyChainCrossSourceValidator` 编排（归一 → 逐源 fail-open 收集 → 判定，单源异常绝不拖垮另一源，"未核验"语义非"否定"）。非 A 股（港股/美股/无法归一 6 位）直接 `not_applicable` 不联网；校验失败不阻断报告生成。iFinD 当前仅覆盖数值锚点不支持板块成分股，留 Protocol seam 后续接入，不建未测的 NL 解析。仅注册进供应链 executor（`ALL_SUPPLY_CHAIN_TOOLS`，4 个专属工具），问股/郑希/排雷零影响。真实数据端到端实测：贵州茅台/白酒=confirmed(high,overlap0.75)、比亚迪/新能源车=partial(同花顺无该概念)、宁德时代/锂电池=conflict(东财含300750而同花顺锂电池概念55只不含，真实口径差)、腾讯=hk→not_applicable。
- [改进] 供应链 system prompt 增加「A 股双源校验规则」standing 段 + 最终报告表格契约：A 股候选标的进最终候选表前必调 `verify_supply_chain_evidence`；未得 `confirmed` 不得写成已确认事实，按 status 如实落字（双源确认/单源支持待核验/口径冲突/待核验/不适用）；最终表格新增「东财校验 / 同花顺校验 / 双源状态」三列（未调写「待核验」不得省略）；明确搜索型线索（`search_clue_hype`/`search_semianalysis`）只证「被提及」≠ 板块归属证据，不得混用。
- [测试] 新增 `tests/test_supply_chain_cross_source_validation.py`（88 用例：归一纯函数全分支 / 板块匹配 / 重合度阈值 / 决策表全分支 confirmed-partial-conflict-unverified-not_applicable / fail-open 探针异常隔离 / keyword 回退 / 工具注册+handler 输出契约+前缀代码归一 / prompt 14 项约束，镜像 clue_hype 测试的鸭子类型 fake，无真实网络）；`data_provider/supply_chain/cross_source.py` 100% 覆盖（194 语句 0 miss）。同步 `test_supply_chain_services.py` 工具数断言 3→4（`ALL_SUPPLY_CHAIN_TOOLS`）。
- [文档] 新增供应链报告东方财富 + 同花顺双源校验方案文档，明确 A 股范围、iFinD/公开同花顺降级、待核验输出、工具契约、判定规则、测试矩阵与回滚路径。
- [修复] 供应链分析报告 PDF `⚠️` 等彩色 emoji 乱码（豆腐块）：WeasyPrint 无法把彩色 emoji 位图（sbix/CBDT）嵌入 PDF，`⚠️`(U+26A0+U+FE0F) 路由到 `Apple-Color-Emoji` 字体时渲染成空白豆腐块。新增 `supply_chain_report_service.strip_emoji_for_pdf` 纯函数，在 `_generate_pdf` 渲染前剥掉彩色 emoji + 变体选择符（**保留** CJK / ①②③④⑤ / ≤ / μm / • / → / —— 等信息性字符，这些经 PingFang SC 正常渲染）。`.md` 原文不动（Web/Markdown 视图仍显示 emoji），**只影响 PDF 渲染**；作用域仅供应链（深度投研/排雷同 renderer 但报告基本无 emoji，零影响）。真实报告 `sc_202606280945_1` 重生成后 PDF 无 `⚠`、警告正文保留、不再嵌入 Apple-Color-Emoji。新增 `tests/test_supply_chain_report_pdf_emoji.py`（12 用例：纯函数 10 + 渲染回归 2）。
- [新功能] 供应链分析新增「线索多源炒作检索」工具 `search_clue_hype`：用户提供了「供应链线索」时必调，跨 5 个固定国内财经源——新浪财经（`site:finance.sina.com.cn`）/雪球（`site:xueqiu.com`）/同花顺（`site:10jqka.com.cn`）/巨潮公司公告（`site:cninfo.com.cn`）/全网 Google（不限）——用 `site:` 限定逐源检索线索（半年窗 180 天，每源样本默认 3 条）。**任一媒体提及即题材炒作加分项**，返回每源提及情况 + 提及源列表 + 信号强度（无/弱/中/强，按提及源数 0/1-2/3-4/≥5）。**单源异常/失败不拖垮整体**（逐源 try/except，失败源计 0 提及）。复用本文件已有 `_get_search_service`/`_pick_search_provider`（SemiAnalysis 引入，零重复），仅注册进供应链 executor（`ALL_SUPPLY_CHAIN_TOOLS`，3 个专属工具），问股/郑希/排雷零影响；服务不可用 fail-open 返回 error 让 agent 标「待核验」。实测 Tavily 命中新浪/雪球/同花顺/巨潮/全网 5 源真实文章。
- [改进] 供应链 system prompt「线索核验规则」加第 6 条 standing 规则（仅用户提供线索时触发）：必须调用 `search_clue_hype` 加大搜索面跨国内财经媒体检索线索；任一媒体提及=题材炒作加分项——报告新增「题材炒作信号」小节列出提及媒体名+原文链接+每源条数+`hype_signal`，并把提及广度纳入既有 `hype_risk`（炒作风险）评分（提及源越多 hype_risk 越高，5 源全中=强炒作；未被任何源提及时不额外上调）。可用工具清单与中文显示名（「线索炒作检索」）同步。
- [测试] 新增 `tests/test_supply_chain_clue_hype_tool.py`（query 构造/hype_signal 分级/handler 多源逐源检索含单源容错/全源无命中/搜索失败/结果封顶/days 透传/工具元数据/prompt 规则，镜像 semianalysis 测试的鸭子类型 fake，无真实网络）；同步 `test_supply_chain_services.py` 工具数断言 2→3。pyright/mypy 新工具文件 0 error。
- [修复] 供应链分析报告 PDF 宽多列表格列宽塌缩（表头/单元格被压成「1 字竖排」格式错误）：根因 `formatters.markdown_to_html_document` 注入面向 web 的 `table { display: block; overflow-x: auto }`（GitHub 式横向滚动表格），WeasyPrint 分页 PDF 不支持横向滚动，把宽表渲染为块、列宽塌缩；`md2pdf._PDF_CSS`（注入在 formatters `<style>` 之后、同优先级后者生效）补 `display: table` + `table-layout: fixed` + 单元格 `overflow-wrap: anywhere` / `vertical-align: top` 覆盖，恢复真正表格布局（fixed 列宽均分 + 长 CJK 在格内换行）。供应链「线索验证」「核心标的」6 列长 CJK 表格恢复正常网格；深度投研/排雷报告同 renderer 无回归（深度投研以散文为主、表格少，重渲染 739KB 内容完整无乱码）。新增 `tests/test_md2pdf.py` 两条回归：`test_wide_table_columns_not_collapsed`（6 列宽表不塌缩）+ `test_pdf_css_overrides_table_display_block`（CSS 契约）。
- [新功能] 供应链分析新增 SemiAnalysis 检索工具 `search_semianalysis`：半导体/AI 主题（芯片/SoC、HBM/存储、先进封装/CoWoS、光刻/设备/材料、晶圆代工、GPU/AI 加速卡、数据中心 AI 硬件、硅光子/CPO/薄膜铌酸锂、电源/散热等）必调，按主题/卡点环节构造英文关键词检索 semianalysis.com 一级研究文章，返回标题/摘要/**原文 url**/来源/日期 + source_note。`site:semianalysis.com` 站点限定由 query 字符串承载（所有 provider 尊重 Google `site:` 操作符，**零改共享 `search_service`**），时间窗 365 天（长青研究）；复用共享 SearchService provider（配置 `TAVILY_API_KEYS` 等后可用），无可用 provider fail-open 返回 error 让 agent 标「待核验」。仅注册进供应链 executor（`ALL_SUPPLY_CHAIN_TOOLS`），问股/郑希/排雷零影响；本地自包含 `_get_search_service`/`_pick_search_provider`/`_build_semianalysis_query`，不跨 feature import。
- [改进] 供应链 system prompt 增加「半导体/AI 主题 SemiAnalysis 检索规则」standing 段（仅相关主题生效）：必调 `search_semianalysis`、证据强度 `analysis`（含产业链一手调研升 `primary`）、付费墙内容只引可见标题/摘要不编造、与行情/基本面/新闻交叉验证冲突标注、证据区 `[标题](url)` 渲染原文地址；非半导体/AI 主题（如锂电/光伏）不必调用。可用工具清单同步加 `search_semianalysis` 条目；工具中文显示名「SemiAnalysis 检索」。
- [测试] 新增 `tests/test_supply_chain_semianalysis_tool.py`（query 构造/provider 选择/handler DI 全路径——无 provider/service None/成功站点限定+days=365+max_results 透传/搜索失败/异常/长摘要截断/结果封顶/工具元数据/prompt 规则，镜像排雷公告检索测试的鸭子类型 fake，无真实网络）；新工具 100% 覆盖；同步 `test_supply_chain_services.py` 工具数断言 1→2（`ALL_SUPPLY_CHAIN_TOOLS`）。pyright/mypy 在新工具文件 0 error。
- [新功能] 供应链分析升级为表单式报告流：`/supply-chain` 由聊天式改为表单式报告页（输入分析主题 → SSE 生成 → 报告展示 → 历史列表 → PDF 下载），双栏布局（左历史报告 desktop w-64 / mobile Drawer，右表单+进度+报告+操作）+ 主题快捷模板按钮，报告正文复用 `ReportMarkdownBody`。新增 `SupplyChainReportPage`、`useSupplyChainReport` hook（idle/generating/done/error 状态机 + AbortController + 90s watchdog + 断线提示去历史列表）、`api/supplyChainReports.ts`（getReports/getReport/deleteReport 走 axios + generateStream/downloadPdf 走 fetch blob）。`App.tsx` 路由 element 改指新页，路径 `/supply-chain` 不变；旧聊天页/store/api 保留可回滚。新页面用 `aria-label` 符合 UI governance。
- [新功能] 供应链报告「增加供应链线索」一次性调查目标：线索非空时 service 把用户输入包装成高权重调查指令拼进本轮 user message（主动搜索/两类来源交叉验证/支持-冲突-证伪/写入「线索验证」小节），内部 session `supply_chain_report:{report_id}` 与旧聊天会话 `supply_chain:` 隔离；纯函数 `build_supply_chain_user_message` / `_status_from_result`。前端线索发送后清空、不回填历史线索。
- [新功能] 供应链报告 PDF 惰性下载与历史 CRUD：新增 `SupplyChainReport`（表 `supply_chain_reports`）+ 6 个 DatabaseManager CRUD（save/get/list 倒序/delete 返回路径/set_pdf/prune）、`supply_chain_report_service`（生成→落盘→清理，复用 `src/md2pdf.markdown_to_pdf_file` 惰性生成 PDF）、5 个 `/api/v1/supply-chain/*` 报告端点（新文件 `supply_chain_reports.py`，与旧 chat 同前缀路径不冲突，旧 chat 端点零改动保留）。`report_id` 白名单 `^sc_\d{12}(_\d+)?$`（纯 ASCII，topic 不进路径）+ `_resolve_safe_path` 双重防路径穿越；请求 schema Pydantic v2 `ConfigDict(strict/frozen)` + `Field(min/max_length)`（空/超长主题解析期 422），不新增配置项（保留数量用 service 常量 200）。从 `AgentResult` 派生 status success/partial/failed（partial 仍落盘可查）。
- [改进] 供应链 system prompt 增加线索核验规则段（`_SUPPLY_CHAIN_SYSTEM_PROMPT_TEMPLATE`，仅用户给线索时生效）：线索是调查目标非事实、优先级低于工具证据、必须找支持/冲突/证伪、订单/客户/供应商/产能/市占率/政策须标来源强度、不能因用户给线索就强行确认、报告须含「线索验证」小节（验证状态限已确认/部分确认/未找到可靠证据/存在冲突/已证伪）。仅改字符串常量，不改 `chat()`/`build_supply_chain_system_prompt()` 逻辑，旧聊天（无线索）行为不变。
- [测试] 新增供应链报告后端 3 个测试文件（78 用例：storage 18 + service 38 + api 22，镜像 policy_minesweeper 三件套，离线 mock 不依赖真实 LLM/网络）与前端 3 个测试文件（31 用例：api 8 + hook 14 + page 9）；pyright/mypy 在新文件 0 error；旧 supply_chain_services/e2e + md2pdf 回归全绿。
- [改进] 政策与公告排雷按「类型-契约-数据三层防御」规范（`docs/type-contract-data-defense.md`）硬化：① **Layer 3 Pydantic v2**——`PolicyMinesweeperRequest` 加 `model_config=ConfigDict(strict/frozen/validate_assignment)` + `stock_code: Annotated[str, Field(pattern=^\d{6}$)]` + `horizon: Literal["short","medium","long"]`，畸形输入解析期直接 422（不浪费 SSE 线程）；响应模型加 `model_config`；移除与 Pydantic 重复的 endpoint 层 `normalize_a_share` 调用（避免「重复校验」陷阱，语义校验下沉 service）。② **Layer 1 类型**——`policy_minesweeper_service` 3 处 `Any` 收窄为 `TYPE_CHECKING` 字符串注解（`PolicyMinesweeperExecutor`/`PolicyMinesweeperReport`）；scorecard `TIERS: List[Dict[str,Any]]` → `List[Tier]`（TypedDict）。③ **Layer 2 icontract**——scorecard `score()` 加 `@ensure(lambda r: -100<=r["final"]<=100)` 后置条件守公式结果。新增 `test_policy_minesweeper_scorecard_contract.py`（4 契约用例）+ API 测试改测 422 分层（畸形/空/非法 horizon）+ `generate_stream` 返回注解。pyright+mypy 在 PM 文件 0 error；4 模块仍 100% 覆盖（456 语句）；后端 PM 全量 174 用例通过。
- [新功能] 政策与公告双维度排雷后端：左侧菜单「深度投研」下方新增「政策与公告排雷」功能，真·三 Agent 并行裁决（α 公司公告/经营事件扫描 + β 国家政策/产业互动分析 用 ThreadPoolExecutor 并行 → Ω 综合裁决）。新增 `policy_minesweeper_scorecard`（六维加权确定性评分卡：事件重要性/政策暴露度/盈利影响/估值影响/股价敏感度/时间紧迫度 + 时间窗动态权重 short0.7/0.3·medium0.5/0.5·long0.3/0.7，综合分 -100~+100、5 档等级含仓位指令加仓/增持/持有观望/减持/清仓回避）、`policy_minesweeper_executor`（DI 注入 `loop_runner` 使并行编排与各级降级 100% 可测，任一腿失败走 partial/failed 降级）、`score_policy_minesweeper` 工具（Ω 调用）、`policy_minesweeper_service`（A 股校验→生成→落盘→best-effort 解析评分→清理）、SQLite 表 `policy_minesweeper_reports`、5 个 API `/api/v1/policy-minesweeper/*`（SSE 生成 + 报告 CRUD + PDF 下载，复用 WeasyPrint md2pdf）；`report_id` 白名单 `^\d{6}_\d{12}(_\d+)?$` + 路径收敛双重防路径穿越；`build_policy_minesweeper_executor` 在 factory 精确筛选 5 个问股工具 + 1 个评分工具装入独立 ToolRegistry（不污染问股单例）。报告含强制免责声明、证据来源+日期、「预期冲击为历史经验区间非预测」、「待核验」标注。
- [新功能] 政策与公告双维度排雷前端：表单输入 A 股代码/名称 + 时间窗口（短/中/长期）生成排雷报告，含 α/β/Ω 三角色执行状态指示、PDF 下载与历史报告列表（双栏 + mobile Drawer）。新增 `PolicyMinesweeperPage`、`usePolicyMinesweeper` hook（SSE + 90s 心跳 watchdog + 可取消）、`api/policyMinesweeper.ts`；路由 `/policy-minesweeper`、侧边栏 `ShieldAlert` 图标、i18n（zh「政策与公告排雷」/ en「Policy & Filing Minesweeper」）；新页面用 `aria-label` 符合 UI governance（无原生 `title=`）。
- [改进] 新增配置项 `POLICY_MINESWEEPER_MAX_REPORTS`（默认 200，保留排雷报告数量上限，超出删最旧含 .md/.pdf，`0`=不清理），同步 `.env.example`。
- [测试] 新增政策与公告排雷后端 7 个测试文件（147 用例：scorecard 31 + tools 13 + executor 23 + service 37 + storage 18 + api 18 + factory 7）与前端 3 个测试文件（14 用例：api 7 + hook 4 + page 3），离线 mock 不依赖真实 LLM/网络；scorecard/service/executor/tools 4 模块 100% 覆盖（409 语句 0 miss），factory 新增函数 100% 覆盖。详见 `docs/policy-minesweeper-test-report.md`。
- [文档] 新增 `docs/policy-minesweeper.md`（功能定位/架构/接口/评分模型/配置/边界/排障）与 `docs/policy-minesweeper-test-report.md`（测试报告）。
- [新功能] 政策与公告排雷新增「公司公告检索」工具 `search_company_announcements`：α 专属，复用共享 SearchService 的 Tavily provider（走原生 `.search()` 绕过面向新闻的过滤/再排序，保留一手公告源），返回带**公告原文地址 `url`** + `is_official`（巨潮资讯/交易所/官网标注一手，腾讯/新浪等媒体标注二手）的结果，实测命中巨潮资讯网/新浪证券 `vCB_AllBulletin`/东方财富公告页/公司官网；服务不可用时返回 error 让 α 标注「待核验」。仅注册进 PM executor（5 wengu + score + 公告检索 = 7 工具），**不改共享 `search_service.py`/`search_tools.py`**（零影响问股/供应链/深度投研）。配置 `TAVILY_API_KEYS` 后可用（`.env.example` 已有占位）。新增 16 用例（query 构造/provider 选择/源分类/handler DI 全路径），tools 模块 100% 覆盖（51 语句），后端 PM 全量 169 用例通过。
- [改进] 政策与公告排雷证据链补「公司公告原文地址」：α 公告扫描的公司公告类证据必须附**公告原文地址 `url`**（取自 `search_stock_news`/`search_comprehensive_intel` 结果中的 `url` 字段，非编造），报告证据区以 `[原文](url)` 可点击链接渲染，取不到地址的 `source` 标注「待核验」。三处同步：scorecard `to_markdown` 渲染 url + score 工具 evidence 参数文档化 url + system_prompt 红线（仅 PM 模块，不影响问股/供应链/深度投研）；新增 6 用例（scorecard 4 + tool 2），scorecard/tools 仍 100% 覆盖，后端 PM 全量 153 用例通过。
- [修复] 深度投研报告 PDF 列表项目符号乱码（渲染成"煉"）与「产业链图谱」代码块黑条：根因是 `xhtml2pdf` + reportlab CID 字体（`STSong-Light`）的 `<li>` list marker CMap 错位（bullet→"煉"）与 `<pre>` + CJK 元素级渲染整片黑条，无法靠字符净化根治。`src/md2pdf.py` 渲染引擎由 xhtml2pdf 切换为 **WeasyPrint**（Pango/Cairo），正确处理列表项目符号、`<pre>` 代码块、emoji、箭头、表格；接口契约不变（`markdown_to_pdf_file` 返回路径或 None，失败降级 404，不影响报告生成主流程）。macOS 自动探测 Homebrew lib 路径免手动配置 `DYLD_FALLBACK_LIBRARY_PATH`；Docker/CI 同步装 pango/cairo/fonts-noto-cjk。`requirements.txt` 移除 xhtml2pdf/reportlab、加 weasyprint；新增 `tests/test_md2pdf.py` 14 用例覆盖（含两条核心回归断言：bullet 不含"煉"、代码块"上游/→"可提取）。
- [修复] 深度投研报告 6.2 资金流向「主力净流入（5日累计）数据缺失（接口超时）」：根因是 akshare 三个资金流接口均打 `push2his`/`push2.eastmoney.com`，本机代理下 404/超时不可达且无 em 备份源，`inflow_5d`/`inflow_10d`/`main_net_inflow` 全超时为 None；MX 仅返回单日、无多日累计。现以 iFinD 为稳定多日源：新增 `capital_flow_provider`（纯函数 `compute_cumulative` 求 5/10 日窗口累计 + `get_main_inflow_cumulative` 编排 fail-open）、iFinD 新增 `_parse_ifind_markdown_series` 多行序列解析与 `fetch_main_inflow_series`（实测「近 N 个交易日」措辞才返回多行，「近 N 日」会被折叠为最新单值）；`get_capital_flow` 在交叉验证开关开时回填——`main_net_inflow` 优先 MX+iFinD 双源方向验证值（conf=high），`inflow_5d`/`inflow_10d` 取 iFinD 多日累计，已有值不覆盖，status 提升 partial 并附 `capital_flow_fallback` 来源标注，原 failed note 移除。开关关 / iFinD 未配 → 零回归。新增纯函数单测 100% 覆盖。
- [修复] 深度投研报告毛利率/营收增速「数据缺失，growth模块返回null」：这两字段原仅 AkShare 单源，东财爬虫限流/超时即全空且无兜底。现接入交叉验证层——新增 `gross_margin`/`revenue_yoy` 锚点规格（容差放宽、口径非标准化关 caliber 判定）、MX 新增 `_pick_growth_value` 专门取「同比增长率」列（与 `_pick_value` 取绝对值互补）并在 `query_financials` 增查毛利率/营收同比、iFinD 增两锚点查询；`get_stock_info` 在 growth 块为空时用验证结果回填 `revenue_yoy`/`gross_margin`/`roe` 并把 status 提升到 partial。同步修 revenue/net_profit/roe「单源 MX」：交叉验证传入最新年报报告期驱动 iFinD 财务类查询，MX 带期取不到自动回退最新（零回归）。新增纯函数单测覆盖。
- [修复] 定时任务调度：大盘复盘任务补充任务级文件锁避免重复执行；手动触发接口锁超时改为读取 `SCHEDULE_LOCK_TIMEOUT` 配置；清理 `tests/conftest.py` 测试收集警告。
- [修复] 端到端测试发现 `analysis_history` 表缺少 `research_framework`/`bayesian_framework`/`supply_chain`/`value_scenarios`/`investment_conclusion` 五段式投研新字段，导致报告保存失败；新增 `scripts/migrate_analysis_history_20250625.py` 迁移脚本对已有 SQLite 数据库自动补列，并兼容创建 `scheduled_task_log` 表。
- [修复] 双源适配器数值解析经 Phase 0 真实数据探测后修复三处缺陷：① `_safe_float` 增加中文金额单位换算（万亿/亿/万 + 元 复合单位，如「1709亿元」→1.709e11）；② MX 财务 query 跳过「同比增长率/增长率/环比」列，避免营收/净利关键词误命中增长率（15.66%）取到错误值；③ iFinD 适配器按 Phase 0 实测的真实 schema 重写——iFinD 工具均为自然语言 `query` 参数、返回 Markdown 表格（非结构化字段），新增 `_parse_ifind_markdown_table`/`_parse_ifind_response` 纯函数解析；缺失锚点 `value` 由占位 `0.0` 改为 `None`（不误导 LLM 编造为 0）。
- [新功能] 深度投研报告关键锚点支持 MX Data 主源 + iFinD 双源交叉验证：新增 `data_provider/cross_source_validator.py`（N 源可插拔验证核心，容差/口径/报告期三重判定）、`mx_data_adapter.py`（东财妙想主源，移植自 uzi-skill，30min 缓存控配额）、`ifind_fundamental_adapter.py`（同花顺 iFinD MCP 验证源，单例连接池），opt-in 开关 `DEEP_RESEARCH_CROSS_VALIDATE` 默认关闭零回归。
- [新功能] 资金流锚点按方向+量级验证：主力净流入因东财/同花顺算法口径不同，验证用「方向一致+量级同档」非严格数值比对；融资余额为交易所确定数据用 ±0.5% 严格一致；筹码集中度算法强依赖源仅作参考标注。
- [改进] `get_stock_info`/`get_realtime_quote`/`get_capital_flow` 三个工具在开关开启时注入 `cross_validation` 块进 LLM 上下文（当前价主源=盘中实时行情、估值/财务/资金主源=MX，均由 iFinD 验证），关闭时工具返回与改动前完全一致。
- [改进] 深度投研 prompt 新增「双源验证标注」原则，关键数字按置信度标 ✓双源一致（附差异%/口径/报告期）/ ⚠冲突 / 单源 / 数据缺失；validator 增加双源标注信息性统计（不参与 passed/score 判定）。
- [文档] 新增 `docs/data-sources.md` 三源职责、主源分流、锚点容差/口径/报告期语义、资金流验证策略说明。
- [测试] 新增 `cross_source_validator`/`mx_data_adapter`/`ifind_fundamental_adapter`/`cross_validation_helpers` 四模块单测，均 100% 覆盖（离线 mock，不依赖真实 key）。
- [chore] 新增 `scripts/probe_data_sources.py` Phase 0 可行性探测脚本；`requirements.txt` 加 `mcp>=1.0.0`；`.env.example` 加 `MX_APIKEY`/`IFIND_MCP_*`/`DEEP_RESEARCH_CROSS_VALIDATE`/`MX_CALL_BUDGET` 占位符。
- [修复] 深度投研报告多处「数据缺失」根因：fundamental pipeline 超时默认值过紧（fetch 3s/stage 8s），代理/限流环境下可达的 em 接口（realtime_quote ~4s、业绩报表 stock_yjbb_em 全量分页 ~5s）被误判超时 → 估值/财务/机构/龙虎榜全 failed。放宽默认值（fetch 3→10s、stage 8→25s，同步 `.env.example`），正常环境（em 快）用不到额外时间，仅慢接口受益；实测 valuation/growth/institution/dragon_tiger 从全 failed 恢复为 ok/partial。
- [改进] `get_capital_flow` 资金流失败诚实降级：资金流源 `stock_individual_fund_flow` 走 push2his.eastmoney.com（代理/限流不可达、无 em 备份源），失败时返回明确 `note`（"资金流数据源暂不可用，请结合成交量/换手率判断"），避免 LLM 误判「数据缺失」而编造。
- [修复] `get_chip_distribution` 工具筹码数据缺失：`ak.stock_cyq_em` 是唯一筹码源，em 网络/代理不可达时全失败且无 fallback。新增 fail-open 估算降级——em 失败时用历史K线（tencent 等可用源）按成交量加权估算 `avg_cost`/`profit_ratio`/`cost_70/90`/`concentration`，返回带 `estimated=True` 标记的数据供 LLM 标注精度；估算失败仍返回 error 不阻塞；只改工具层，不影响 base/fetcher。
- [修复] `get_stock_info` 工具估值「数据缺失」：`get_fundamental_context` 的 valuation 步骤受严格 fetch 超时（默认 3s）限制，而 `get_realtime_quote` 带 em→sina→tencent fallback 实测可达 4-5s，em 源失败时易超时 → pe/pb/市值全 None。新增 fail-open 兜底：`_handle_get_stock_info` 检测 valuation 缺 pe 时，用无超时的 `get_realtime_quote` 补全缺失字段（已有值不覆盖），兜底失败仍保持原值不阻塞；只改工具层，不影响 fundamental pipeline 主流程/alphasift。
- [改进] 深度投研报告保存健壮性：① `report_id` 同分钟同股票冲突保护——生成前检测 DB，已存在则追加 `_1/_2/...` 序号后缀（避免 `save` 的 merge 覆盖旧记录导致 .md/.pdf 文件孤儿），同步放宽 report_id 白名单为 `^\d{6}_\d{12}(_\d+)?$`（路径穿越防护不变）；② `stock_name` 缺省（前端未传）时反查真实中文名（复用 `get_realtime_quote.name`），避免元数据 `stock_name` 退化成代码，反查失败仍 fallback 到 code 不阻塞生成。
- [修复] 修复深度投研（及所有 agent）盘中报告「当前价」用过时昨收价的问题：`analyze_trend` 的 `current_price` 原取自历史日线最后一根 close（盘中今日未入库 → 昨收），现于 `_fetch_trend_data` 盘中自动合并今日实时行情 bar，使 `current_price`/MA/bias 等统一反映实时价；收盘后/非交易日/实时失败时零行为变化（优雅降级）。
- [修复] 深度投研报告 PDF 下载 404：重构 `src/md2pdf.py` 渲染引擎，从 `imgkit`（`wkhtmltoimage` 封装，PDF 非其原生能力）切换为 `xhtml2pdf`（纯 Python）+ `reportlab` 内置 CID 字体（`STSong-Light`），修复了 imgkit 找错二进制 + macOS Homebrew 6.0+ 无 `wkhtmltopdf` formula 的双重问题；纯 Python 零系统依赖，macOS / Linux / Docker 全平台一致；`download_pdf` 端点区分「报告不存在」与「渲染失败」两种 404 文案；前端 `downloadPdf` 解析后端 `detail` 回显更具体错误原因。
- [新功能] A股深度投研报告模块：左侧菜单（首页下方）新增「深度投研」入口（`/deep-research`），表单输入 A 股代码/名称生成机构级五层穿透（宏观/产业/财务/估值/博弈）深度研报，支持 PDF 下载与历史报告列表。
- [新功能] 深度投研后端：新增 `deep_research_executor`（复用问股 10 个工具 + 五层穿透 prompt）、`deep_research_validator`（三层防线质量校验）、`md2pdf`（wkhtmltopdf 惰性生成 + Semaphore 限流）、SQLite 存储表 `deep_research_reports`（替代易损坏的 index.json）、5 个 API 接口 `/api/v1/deep-research/*`（SSE 生成 + 报告 CRUD + PDF 下载，含路径穿越白名单防护）。
- [新功能] 深度投研前端：新增 `DeepResearchPage`（双栏：历史列表 + 表单/报告）、`useDeepResearch` hook（SSE + 心跳 watchdog + 可取消）、`api/deepResearch.ts`、`.deep-research-prose` 表格样式（修正 nowrap、数字右对齐）。
- [改进] `StockAutocomplete` 新增 `mode`（`instant`/`form`）参数，适配表单流（选中不立即提交）；`.env.example` 新增 `DEEP_RESEARCH_MAX_REPORTS` 配置项。
- [文档] 新增 `docs/deep-research.md` 深度投研报告专题文档。
- [改进] Web 端将「问股」导航菜单及对应页面标题、浏览器标签页标题、新消息提示与空状态引导文案统一更名为「A股分析」，同步更新相关单测与 e2e 断言文案；用量分类、配置说明、会话导出标题等非导航语境的「问股」保持不变。
- [修复] 修复供应链与郑希对话刷新页面后当前会话内容丢失的问题：后端会话列表返回的 session_id 去掉命名空间前缀（与前端 localStorage 无前缀格式对齐），GET/DELETE 会话端点兼容无前缀 id；问股不加前缀不受影响。
- [新功能] 五段式长线产业链投研报告（P0/P1/P2）：
  - [P0] 新增 `src/schemas/report_schema.py` 五段式字段（investment_conclusion/supply_chain/value_scenarios/bayesian_framework/research_framework）
  - [P0] 新增 `src/services/research_integration_service.py` 五段式报告编排服务
  - [P0] 新增 `apps/dsa-web/src/components/report/FiveSectionReportView.tsx` 五段式报告整合视图
  - [P0] 新增 `apps/dsa-web/src/components/report/SupplyChainPanel.tsx` 产业链解读面板
  - [P0] 新增 `apps/dsa-web/src/components/report/BayesianScoreTable.tsx` 贝叶斯评分表
  - [P0] 新增 `apps/dsa-web/src/components/report/InvestmentConclusionCard.tsx` 投资结论卡片
  - [P0] 新增 `apps/dsa-web/src/components/report/ValueScenariosCard.tsx` 价值情景卡片
  - [P0] 修改 `ReportSummary.tsx` 集成五段式报告展示
- [新功能] P1 六维详情展开面板：新增 `apps/dsa-web/src/components/report/DimensionDetailPanel.tsx` 展示六维每个细分指标的详细分析
- [新功能] P1 Feature Flag 配置：新增 `RESEARCH_FRAMEWORK_ENABLED`、`BAYESIAN_FRAMEWORK_ENABLED`、`SUPPLY_CHAIN_ANALYSIS_ENABLED`、`VALUE_SCENARIOS_ENABLED`、`ENABLE_AGENT_ANALYSIS` 环境变量配置
- [新功能] P2 数据提供者：验证 `data_provider/supply_chain/` 模块（概念板块/机构持仓/北向资金）已完整可用
- [新功能] P3 产业链 Agent：新增 src/agent/agents/supply_chain_agent.py，继承 BaseAgent，实现产业链定位分析、护城河评估、中美链风险识别和客户集中度分析。
- [新功能] P3 价值 Agent：新增 src/agent/agents/value_agent.py，继承 BaseAgent，实现长期价值情景分析（乐观/基准/悲观）、价值区间锚定和投资边缘计算。
- [新功能] P3 价值情景 Prompt：新增 src/agents/prompts/value_prompts.py，包含完整价值情景分析 Prompt 模板和摘要生成 Prompt。
- [新功能] P3 评分服务集成：ResearchScoringService 新增 _init_agents、analyze_supply_chain_agent、analyze_value_agent、enrich_with_agent_analysis 方法，支持 P3 Agent 自动调用和数据增强。
- [新功能] P3 前端 Agent 分析面板：新增 apps/dsa-web/src/components/report/AgentAnalysisPanel.tsx，展示产业链分析、价值情景分析和催化剂/风险。
- [新功能] P2 前端展示：新增 apps/dsa-web/src/components/report/ResearchFrameworkPanel.tsx 前端组件，展示六维评分、贝叶斯分析和仓位建议，支持紧凑和完整两种模式。
- [新功能] P2 产业链数据：新增 data_provider/supply_chain 数据提供模块，包含概念板块（ConceptBoardProvider）、机构持仓（InstitutionalHoldingsProvider）、北向资金（NorthboundFlowProvider）三个数据源，支持 akshare 数据接入和 mock 数据降级。
- [新功能] P2 产业链 Prompt：新增 src/agents/prompts/supply_chain_prompts.py，包含完整产业链分析 Prompt 模板和 LLM 分析指引。
- [新功能] P2 LLM 主观评分：新增 src/services/llm_subjective_service.py，实现基于 LiteLLM 的产业链、价值情景、情绪推断等主观评分服务。
- [新功能] P2 评分服务集成：ResearchScoringService 新增 enrich_with_p2_data 和 process_with_p2_enrichment 方法，支持 P2 数据自动增强和混合评分。
- [新功能] P1 长线投研框架：新增贝叶斯概率引擎（map_prior/calculate_edge/update_posterior/map_position）、六维评分引擎（产业链/基本面/资金面/技术面/情绪/宏观）、持仓/评分账本（PositionLedger/ScoreLedger）及对应 Repository/Service。
- [新功能] P1 新增 `/api/v1/research-framework/positions` 持仓 CRUD API、`/api/v1/research-framework/positions/concentration` 集中度查询 API、`/api/v1/research-framework/research/validate` 仓位验证 API。
- [新功能] P1 将研究框架集成到主分析流程（StockAnalysisPipeline._integrate_research_framework），分析结果包含 research_framework 和 investment_conclusion 字段。
- [新功能] P1 新增 `ENABLE_RESEARCH_FRAMEWORK` 配置开关，默认启用。
- [测试] P1 完成 72 项完整验证测试，覆盖贝叶斯引擎、六维评分、指标模块、持久化层、API 端点和主流程集成。
- [文档] P1 新增长线投研框架实施文档（docs/long-term-research-implementation-v2.md），规划 P1-P4 实施路线。
- [修复] AlphaSift 热点题材刷新在 EastMoney 瞬断且无缓存时返回友好空态，并让桌面更新保留 AlphaSift 热点缓存。
- [修复] 问股从历史报告进入后的追问会持续携带当前标的，切回或重载已有会话时可从历史消息恢复基础当前标的，并由后端阻断未明确切换时的错误股票工具调用、交易所片段和指标缩写误路由。
- [修复] 自选股加入和删除按等价股票代码匹配港股及大小写美股变体，避免 `00700`、`HK00700`、`00700.HK` 或 `aapl`、`AAPL` 被误判为不同标的。
- [改进] #1390 P0 为个股分析与历史/回测展示新增可选八态 `action` / `action_label` 建议动作字段，保留 `operation_advice` 自由文本和 `decision_type=buy|hold|sell` 统计口径，不新增迁移或配置项。
- [新功能] #1390 P1 新增独立 `DecisionSignal` 存储、Repository、Service 与 `/api/v1/decision-signals` API，支持按来源类型/市场/股票/动作/期限/阶段去重、按 `source_report_id` / `trace_id` 查询、同源过期信号续期且保留来源身份字段、禁止 expired 直接 PATCH 复活、价格计划校验、状态更新、懒过期、cache-only 持仓过滤、敏感信息脱敏、敏感 `trace_id` 拒绝和仅清理 `source_type=analysis` 历史绑定信号的历史删除联动。
- [改进] #1390 P1 补充 Web decision-signals typed API wrapper 与契约隔离测试，暂不接入 UI。
- [改进] #1390 P3 为 `DecisionSignal` 补齐默认生命周期、同源窄 relaxed 去重、相反 active 信号自动 invalidated、terminal 状态不可 PATCH 复活和自动提取低敏 market phase hints，保持 API 响应 schema 不变。
- [新功能] #1390 P4 新增 Web AI 建议页、持仓页最新 active 信号摘要和历史报告提取信号展示，复用既有 DecisionSignal API 且不新增后端契约或配置项。
- [修复] #1390 P4 修复 Web AI 建议页筛选/状态更新分页、价格计划单边入场价展示、持仓 latest 信号刷新、详情 JSON 安全渲染和卡片交互语义问题。
- [修复] #1390 收紧建议动作 legacy fallback：英文 `not to ...` 与 `avoid selling/reducing/trimming ...` 等否定/回避表达不再误判为买卖动作，Web 旧记录不再把中文金融上下文、`buy or sell`、多 guard 歧义文本或 `buyback` / `buy-back` / `buy back` / `selloff` / `sell-off` / `sell off` 等英文复合词渲染成 action badge，并在有结构化 `action` 时让回测/历史趋势等入口按界面语言显示 action 标签。
- [改进] 完善运行时日志上下文，补充 logger name、触发来源、市场统计与实时行情预取链路状态，便于排查调度、API、Bot 和数据源降级路径。
- [改进] #1595 P0a 新增 legacy LLM usage provider/cache telemetry 与 message HMAC 诊断字段，保持 prompt、provider 请求参数、fallback 与用量 summary API 行为不变。
- [新功能] 新增分析任务与历史报告运行流快照 API，提供 lanes、nodes、edges、events、summary 等统一契约，并从任务队列、运行诊断和 AnalysisContextPack overview 构建脱敏数据流/信息流。
- [新功能] Web 端为活跃任务、历史报告和大盘复盘报告补充运行流视图入口，支持查看运行摘要、拓扑节点、事件流和基础排障详情。
- [修复] 修复历史报告运行流快照在混合时区事件时间戳下返回 500 的问题。
- [改进] #1459 持仓管理页新增持仓账户删除入口，复用现有账户软删除接口，误建账户会从默认列表、快照、风险、录入入口和事件列表隐藏且不物理清理历史流水。
- [修复] 修复运行流 live SSE 事件未复用快照层递归脱敏规则的问题，避免本地路径、prompt/raw response、代理头等敏感诊断字段在 refetch 前短暂暴露。
- [修复] 修复 Web 首页分析任务卡片在窄侧栏下挤压股票信息、进度和运行诊断文案的问题。
- [修复] 隔离个股分析自动生成的大盘上下文运行诊断，避免大盘复盘与个股报告共用 query_id 导致运行流重复展示“保存报告”和“推送通知”，并兼容通知跳过时 `attempts=0` 的运行流快照。
- [改进] 运行流 active task 增加 provider 与 LLM started 实时事件，长耗时步骤开始时先显示 running 卡片，完成后复用同一节点更新结果，避免重复卡片。
- [修复] 运行流为筹码分布补齐 provider started/result 事件，个股分析触发筹码数据源调用时可显示“筹码结构”运行卡片并记录降级尝试。
- [修复] 修复个股运行流活跃任务后期 LLM/通知卡片临时重复、数据源聚合卡片过早显示成功，并为个股所属板块补齐运行流卡片。
- [新功能] #1649 新增 Token 用量监控看板与 `/api/v1/usage/dashboard` 接口，展示 LLM 调用总量、Prompt/Completion 拆分、模型用量、调用类型分布和最近调用明细。
<!-- 新条目格式：- [类型] 描述（类型取值：新功能/改进/修复/文档/测试/chore）-->
<!-- 每条独立一行追加到本段末尾，无需分类标题，合并时冲突最小 -->
- [修复] 发布说明生成查询 PR 作者失败时保留降级并输出包含 PR 编号和异常类型的 warning，便于排查 token、权限、网络或 GitHub API 异常。
- [改进] DSA 数据源链路新增 Tencent 日 K 直连 fetcher、daily source health 短期熔断，并升级 AlphaSift 默认 pin/runtime bridge，默认启用 `DAILY_SOURCE=auto`、Sina snapshot 优先级和候选级 quote context。
- [文档] 新增性能优化方案设计文档 `docs/performance-optimization-plan.md`，基于 2026-06-23 单股 dry-run `cProfile` 实测采样，覆盖真实热点（大盘分析占 89% 耗时）、修正后的 P0~P4 优先级清单、放弃项与待测场景规划。
- [文档] 补充 AlphaSift 迁移与回退边界：明确 `ALPHASIFT_INSTALL_SPEC` 显式覆盖语义、`requirements.txt + DEFAULT_ALPHASIFT_INSTALL_SPEC` 与运行时兼容边界、以及回滚路径（关闭功能/完整 revert）说明，覆盖旧 pin 用户升级行为。

- [新功能] 个股分析历史成功保存后会从最终报告 best-effort 提取 `DecisionSignal` 决策信号，复用现有信号去重、计划质量计算和脱敏契约。
- [文档] 新增个股分析报告优化设计文档（docs/report-optimization-design.md），规划长线产业链/供应链投研、贝叶斯概率框架（先验/Edge/后验/仓位）、中美平行竞争链与自反思记录系统，作为后续分阶段实现的真源。

- [新功能] 新增「郑希投研分析」对话框（侧栏 /zhengxi）：基于郑希公开观点语料、投资方法与真实基金数据的可溯源投研问答，数据迁移自 zhengxi-views 知识库（MIT，公开内容）。
- [新功能] 郑希专属 Agent executor（独立 ToolRegistry + 郑希 system prompt 注入 method/scorecard/诚实红线），3 个工具（语料检索/基金数据/六维评分），复用问股的 run_agent_loop/LLMToolAdapter/SSE/会话持久化基建，不污染问股工具集。
- [新功能] 郑希会话用 `zhengxi:` 前缀隔离（复用 storage 的 session_prefix 过滤，后端零 schema 改动）；前端 chat store 工厂化（createAgentChatStore）支持问股与郑希各自独立实例，问股行为零回归。
- [测试] 新增郑希数据完整性校验（scripts/check_zhengxi_data.py）与检索召回验证（scripts/check_zhengxi_retrieval.py，15 条溯源黄金集 + 主题同义词扩展表）。
- [文档] 新增郑希投研专题文档（docs/zhengxi-research.md），说明能力边界、诚实红线、数据时效与后续版本规划。

- [新功能] 新增「供应链分析」对话框（侧栏 /supply-chain）：基于 Serenity 9 步深度调研方法（市场故事→系统变化→产业链层级→稀缺卡点→候选公司→证据→证伪），集成自 serenity-skill（MIT）。
- [新功能] SupplyChainExecutor（复用问股 get_tool_registry 工具集 + 1 个供应链瓶颈打分工具；max_steps=40 / wall_clock=1200s 长任务，硬编码不碰问股/郑希的 config.agent_max_steps）；system prompt 注入 SKILL.md + 核心 5 个 references + 合规红线 + 工具结果摘要约束（防 context 爆炸）。
- [新功能] 供应链会话用 `supply_chain:` 前缀隔离（与问股/郑希 3 路不串台）；前端第 3 个 chat store 实例（createAgentChatStore 工厂化，问股/郑希零回归）。
- [改进] serenity_scorecard 纯函数通过 importlib 直接加载（无需 subprocess），包装为 score_supply_chain_bottleneck 工具（8 因子 + 8 惩罚，满分 100，含非法值容错）。
- [测试] 供应链数据完整性校验（scripts/check_supply_chain_data.py）+ scorecard/工具 pytest；serenity-skill 自带 6 个 evals 可作回归（3/5/6 廉价 CI smoke，1 离线完整评估）。
- [文档] 新增供应链分析专题文档（docs/supply-chain-research.md），含 nginx 部署超时配置（proxy_read_timeout 960s）与成本预期（50–200K tokens/次）。
- [改进] 深度投研框架迁移（按 `docs/deep-research-chain-news-logic-plan.md`）：分析重心由"五层穿透 + 技术节奏"改为"消息面+产业链主导"，技术面降权为择时辅助（≤ 15% 篇幅，不得推翻产业链主判断）。`data/deep_research/system_prompt.md` 替换为新八章骨架（投资结论 + 一~八：消息面与产业政策 / 产业链位置与瓶颈环节 / 国产替代与平行替换 / 材料工艺独特地位 / 中美产业链关系 / 财务与估值验证 / 技术面与筹码节奏 / 风险证伪），新增 10 条硬约束（消息面+产业链主导、国产替代/中美链必先答适用性、来源等级标注、社区源只做市场分歧线索、技术面降权、PE 估值口径一致性等）。`DeepResearchExecutor._build_user_message` / `_FALLBACK_SYSTEM_PROMPT` / `progress_callback` 文案同步更新。
- [改进] `DeepResearchValidator` 重新设计（新 `_LAYER_REQUIREMENTS` 七层 + 新 `_REQUIRED_SECTIONS` 九个 + 技术面层标记 `optional=True`）：旧"宏观/产业/财务/估值/博弈"五层映射为新"消息面与产业政策 / 产业链位置 / 国产替代 / 材料工艺独特地位 / 中美产业链关系 / 财务与估值 / 技术面与筹码节奏"。技术面层缺工具 / 缺关键词只降分不阻断（标记"缺少择时信息"）；国产替代 / 中美链章节未显式给出适用性判断（强相关 / 低相关 / 不适用）各扣 5 分；新增 `_extract_layer_section` / `_has_applicability_judgment` 辅助函数（适用性判断**限定到该层所在章节**，避免跨章节误判）。修复底层 `layer_score` 截断到 100 之前先扣分导致满分报告扣分不可见的 bug。PE 估值口径一致性检测保留（回归保护）。
- [新功能] P1：深度投研工具集新增 `verify_supply_chain_evidence`（东方财富 + 同花顺 A 股公司/板块归属双源校验，已注册到供应链 executor，深度投研也可用）。`src/agent/factory._DEEP_RESEARCH_TOOL_NAMES` 从 10 → 11 个工具，docstring 与注释同步更新。
- [新功能] P2：新增 `search_market_discussion` Agent 工具（`src/agent/tools/search_tools.py`），复用 `AgentReachService` 的雪球热帖渠道，输出结构含 `source_type`（community_cn / community_global）/ `source_name` / `title` / `snippet` / `url` / `published_date` / `claim` / `reliability_hint`（社区源固定 low，绝不标 high）。**fail-open**：agent_reach 不可用 / 渠道异常 / 海外渠道（x_global）未接入 → 返回 `status=unavailable` + 空 results + 真实错误信息，不抛异常不阻断主报告。未知 source 也返回 unavailable 而非抛错。已加入 `ALL_SEARCH_TOOLS` 列表。
- [测试] 新增 `tests/test_deep_research_chain_news_logic.py`（29 用例）：`_LAYER_REQUIREMENTS` / `_REQUIRED_SECTIONS` 结构性测试、新八章满分支满分、强相关行业缺适用性扣 10 分 / 单个缺扣 5 分、白酒低相关 + 缺技术面工具仍 passed（技术面降权）、空报告/缺必需层/概率和回归、`_has_applicability_judgment` 跨章节隔离、`search_market_discussion` 契约（fail-open / reliability_hint=low / 未知 source / x_global 海外渠道）、`_build_user_message` 反映新框架、`system_prompt.md` 含新八章标题、PE 估值口径一致性回归保护。同步更新 `tests/test_deep_research.py` 的 `GOOD_MD` / `FULL_TOOLS` / `test_empty_report_scores_zero`（5 → 7 层）/ `test_missing_tool_flags_layer`（宏观 → 消息面与产业政策）/ `test_missing_content_keyword_flags_layer` fixture。深研相关 117 个测试全过。
- [新功能] P3（按 `docs/deep-research-chain-news-logic-plan.md` §工具调整 P3）：news_intel 新增 `source_type`（official / news / industry / community_cn / community_global）+ `reliability_hint`（high / medium / low / unverified）两列；`_ensure_news_intel_source_columns` best-effort ALTER 老库（参考 `_ensure_supply_chain_stock_columns` 模式）。`save_news_intel` 接受 `source_type/reliability_hint` 入参。`search_market_discussion` 在 results 非空时按 `dimension=community_cn/community_global` + `source_type=community_cn/community_global` + `reliability_hint=low` 入库（构造最小 `SearchResponse` 走 `_persist_news_response` 通道，best-effort 不抛异常不阻断主报告）。社区源可靠性**绝不标 high**（按文档 §信息源策略）。
- [测试] 新增 `tests/test_deep_research_e2e_structure.py`（15 用例，**无 LLM**）：从 `deep_research_reports` 拉最近一份真实报告，跑结构断言覆盖文档 §测试计划 e2e mock 4 条（结论先给消息面/产业链 / 产业链章节含双源校验 / 国产替代含适用性 / 中美链含适用性）+ 3 条扩展（九大章节必含 / 技术面 ≤ 20% 篇幅 / 每章首句【结论】）+ 白酒 fixture（不硬套国产替代）+ 5 个结构工具单测。模块级 fixture（module-scope）避免 class-scope PytestRemovedIn10Warning。**真实报告验证**：688486 龙迅股份 2 份 deep research 报告全部 7 项断言通过（技术面 7.8% / 6.8% 远低于 15% 上限，国产替代/中美链均含"强相关 / 适用"判断，产业链章节含"东方财富+同花顺+confirmed"双源校验）。
- [修复] 修 `scripts/ci_gate.sh` 裸调 `python`（复盘文档 §6）：脚本环境假设与本地 venv 不一致导致 icontract/fastapi 等依赖缺失而失败。改为探测 `./venv/bin/python` → `./.venv/bin/python` → 系统 `python3` 的 fallback 链，未找到则报错退出。
- [修复] Chanlun DataFetcher 测试 vs 实现契约不一致（3 个失败）：`ChanlunDataFetcher` 缺类属性 `CRYPTO_SYMBOLS`（仅模块级）；缺 `_normalize_yfinance_df` 方法。补 `CRYPTO_SYMBOLS = CRYPTO_SYMBOLS` 类属性别名 + `_normalize_yfinance_df` 标准化 yfinance 风格（Open/High/Low/Close/Volume → 小写 + date 由索引推断）。
- [修复] 个股历史代码归一化：测试期望用任一写法（`.SH`/`.SS`/无后缀/`HK` 前缀/补 0）查询应返回**全部变体**的历史记录，但 `get_history_list` 只取 `candidates[0]` 单一查询。改为 `candidates` 多于 1 时传 `List[str]` 触发 `IN` 查询（`get_analysis_history_paginated` 已支持）。4 个 `test_history_list_matches_*` 用例全过。
- [修复] PDF 文件名日期漂移：endpoint 在 record 缺 `created_at` 字段（如测试 mock / 历史数据迁移）时回退到今天，违反 `docs/pdf-download-filename-plan.md` "日期取 `created_at` 而非下载当天"。改为从 `report_id`（格式 `{code}_{YYYYMMDDHHmm}[_seq]`）推断日期兜底。`test_no_store_coexists_with_content_disposition` 通过。
- [修复] 统一环境变量模型渠道的密钥判定。设置遵循 LiteLLM YAML 优先级，按对应级别提示不可用模型，保留本地免密和已有直连凭据，Anspire 共享密钥为空时提示配置（#142）。

- [修复] Docker、macOS 与 Windows 产物携带 Jinja 报告模板（issue #178，移植 ZhuLinsen PR 2764）：Dockerfile 补 `COPY templates/`，macOS/Windows PyInstaller 构建补 `--add-data templates` 并在打包后校验 `_internal/templates` 存在性与 `.j2` 数量，electron-builder extraResources 整树拷贝打包后端使模板随桌面包分发；容器与桌面端的三路渲染（普通 / 深研 / 代表性专项）从安装资源根读取模板，不依赖源码 checkout；CI 新增 `desktop-windows-build` 普通构建测试作业（windows-latest，跑 `build-all.ps1`、Desktop node 测试与 updater 产物校验，不发 tag、不发布）。回归 `python -m pytest tests/test_packaging_build_scripts.py tests/test_installed_template_renderers.py`。
- [修复] `.env.example` 不再携带真实样式的 `TUSHARE_TOKEN` 值：示例文件随桌面产物分发并首启复制进用户 `.env`，现收敛为注释空赋值（与相邻凭据变量惯例一致），首启后按未配置处理；新增守卫测试防止真实凭据回归示例文件。
## [3.22.0] - 2026-06-13

### 发布亮点

- feat: 新增 DecisionSignal 独立存储与 API、运行流快照 API 和 Web 运行流视图，补齐建议动作结构化字段与历史/回测展示链路。
- feat: AlphaSift 热点题材链路升级为新版合约，支持热点榜单、题材详情、发酵路线、概念股详情、缓存与兜底数据源。
- feat: 个股分析默认注入当日大盘环境摘要，并在高风险/退潮环境下软化激进买入建议。
- fix: 修复问股历史追问标的上下文、自选股等价代码匹配、低质量新闻过滤、运行流脱敏与 AlphaSift 热点详情展示等稳定性问题。

### 新功能

- 新增独立 `DecisionSignal` 存储、Repository、Service 与 `/api/v1/decision-signals` API，支持来源/市场/股票/动作/期限/阶段去重、查询、续期、状态更新、懒过期、持仓过滤和敏感信息脱敏。
- 新增分析任务与历史报告运行流快照 API，提供 lanes、nodes、edges、events、summary 等统一契约，并从任务队列、运行诊断和 AnalysisContextPack overview 构建脱敏数据流/信息流。
- Web 端为活跃任务、历史报告和大盘复盘报告补充运行流视图入口，支持查看运行摘要、拓扑节点、事件流和基础排障详情。
- 新增 AlphaSift 热点题材链路：后端提供 `/api/v1/alphasift/hotspots` 与 `/api/v1/alphasift/hotspots/{topic}` API，Web 选股页新增热点题材区域并支持发酵路线与概念股查看。

### 改进

- 个股分析新增按当日/市场复用的大盘环境摘要，普通 Pipeline 与 Agent 分析 Prompt 可读取低敏大盘背景；新增默认开启的 `DAILY_MARKET_CONTEXT_ENABLED` 配置，用户仍可显式关闭。
- 个股分析与历史/回测展示新增可选八态 `action` / `action_label` 建议动作字段，保留 `operation_advice` 自由文本和 `decision_type=buy|hold|sell` 统计口径。
- 补充 Web decision-signals typed API wrapper 与契约隔离测试，暂不接入 UI。
- 完善运行时日志上下文，补充 logger name、触发来源、市场统计与实时行情预取链路状态，便于排查调度、API、Bot 和数据源降级路径。
- 持仓管理页新增持仓账户删除入口，复用现有账户软删除接口，误建账户会从默认列表、快照、风险、录入入口和事件列表隐藏且不物理清理历史流水。
- AlphaSift 依赖锁定更新到 `d038c52c468543726fc1fd830b53c27d3f09d6da`，并为新版 last-good snapshot、日线历史、行业/概念 provider cache、hotspot 榜单、题材发酵路线、概念股详情、上次成功热点缓存与 post-analysis 元信息补齐 DSA 运行期和 Web 适配。
- AlphaSift 热点题材读取默认优先使用上次成功缓存，手动刷新才实时拉取并覆盖缓存，实时拉取失败时尽量回退旧缓存。
- AlphaSift 热点题材区域改为默认折叠，展开并选中具体题材后再读取详情；发酵路线改为带时间标记的时间线展示，概念股可点击进入首页并直接启动分析。
- AlphaSift 热点题材数据链路复用同一次东方财富板块异动快照，并从真实涨跌幅、异动次数和高频个股推导趋势分、持续分、阶段与龙头样本。
- AlphaSift 热点题材刷新在合约层返回少量或缺少关键字段时改用 DSA 东方财富板块异动直连榜单，忽略少于 3 条的本地热点缓存，并补齐板块兜底字段。
- AlphaSift 热点题材卡片改为更紧凑的多列布局，概念股列表改为独立“分析”按钮触发个股分析；详情优先合并东方财富成分股、同花顺解析和板块异动龙头兜底并按日聚合发酵时间线。
- AlphaSift 热点题材详情新增 DSA 侧 30 分钟磁盘缓存，重复点开同一题材时复用发酵时间线与概念股详情；题材事件仅展示 AlphaSift 合约时间线、同花顺摘要、已配置新闻搜索或东财板块异动等真实来源。
- AlphaSift 热点题材消息催化改为摘要展示：配置 LLM 时优先压缩为一句题材催化摘要，未配置或调用失败时回退本地短摘要。
- AlphaSift 热点题材列表新增可选 `include_details` 详情预取，Web 默认随热点列表批量带回 Top 题材发酵路线与概念股并复用前端内存缓存；新闻催化在 LLM 不可用时改为本地事件归纳。
- 改造 `main.py --webui-only` 启动行为：若 FastAPI 监听端口已被占用，启动即 fail-fast 抛出明确错误并退出。

### 修复

- 问股从历史报告进入后的追问会持续携带当前标的，切回或重载已有会话时可从历史消息恢复基础当前标的，并由后端阻断未明确切换时的错误股票工具调用、交易所片段和指标缩写误路由。
- 自选股加入和删除按等价股票代码匹配港股及大小写美股变体，避免 `00700`、`HK00700`、`00700.HK` 或 `aapl`、`AAPL` 被误判为不同标的。
- 收紧建议动作 legacy fallback：否定/回避表达、中文金融上下文、`buy or sell`、多 guard 歧义文本以及英文复合词不再误渲染成 action badge；有结构化 `action` 时回测/历史趋势等入口按界面语言显示 action 标签。
- 股票新闻与多维情报搜索在相关度排序后新增域名无关的准入过滤，剔除下载/安装包/应用评分页及成人/招嫖服务垃圾页，并在同批已有有效标的/行业候选时移除 `score=0` 背景填充项。
- 修复历史报告运行流快照在混合时区事件时间戳下返回 500 的问题。
- 修复运行流 live SSE 事件未复用快照层递归脱敏规则的问题，避免本地路径、prompt/raw response、代理头等敏感诊断字段在 refetch 前短暂暴露。
- AlphaSift 热点题材默认加载在无缓存且旧适配层缺少 `alphasift.hotspot` 模块时返回空态，不再一打开选股页就显示 AlphaSift 未就绪；手动刷新仍会提示依赖需更新。
- 为 THS 发酵路线补充列名兜底：当 `stock_board_concept_summary_ths` 返回缺列时仅跳过该来源富化，不影响热点题材详情 API 返回。
- 桌面发布打包改用冻结可执行文件运行时探针校验 `alphasift.dsa_adapter`，避免 macOS PyInstaller 将模块内嵌进可执行文件时被文件系统/zip 扫描误判为缺失。
- AlphaSift 热点题材详情展示改为优先使用后端融合后的 `route`，避免旧 `timeline` 覆盖新闻/LLM 摘要；手动刷新热点榜单时会同步绕过同题材详情缓存。

### 文档

- README 与繁中 README 快速开始入口补充视频教程链接，并将桌面客户端入口文案调整为客户端配置教程。
- 补充 `docs/alphasift-integration.md`：明确 AlphaSift 锁定 commit 来源、Hotspot 契约边界、LLM/LiteLLM 兼容语义与关闭开关下回退路径。
- 补充 #1381 运行时范围、兼容边界、官方语义依据与常规发布回滚说明。

### 测试

- 覆盖 #1381 后端 runtime 与兼容核验：`tests/test_main_schedule_mode.py`、`tests/test_pipeline_daily_market_context.py`、`tests/test_daily_market_context.py`、`tests/test_daily_market_context_guardrail.py`、`tests/test_agent_executor.py`、`tests/test_config_env_compat.py`、`tests/test_config_registry.py` 与 `apps/dsa-web/tests/system_config_i18n.test.ts`。
- 新增/更新 AlphaSift 后端回归：`python -m pytest tests/test_alphasift_api.py -q`、`python -m pytest tests/test_docker_entrypoint.py -q`、`python -m pytest tests/test_main_schedule_mode.py -q -k "start_api_server_fails_before_thread_when_port_is_busy"`。

## [3.21.0] - 2026-06-07

### 发布亮点

- feat: 新增 Web UI 中英文界面语言切换和飞书 App Bot 通知模式，提升多人部署和企业通知场景体验。
- feat: 大盘复盘报告、历史入口和个股栏继续收口到结构化数据与统一 Markdown/GFM 渲染，Web/API 人工触发入口不再被交易日 gate 短路。
- feat: AlphaSift 选股链路改为可恢复后台任务，并完善 DSA LLM runtime bridge、默认适配层预置和兼容回归。
- fix: 修复英文界面残留中文、诊断展示、运行时环境变量展示、健康检查、桌面更新路径、工作流变量读取和多处 Web 窄布局问题。

### 新功能

- WebUI 新增独立界面语言状态与中英文切换入口，覆盖主导航、首页、登录、设置页和通用控件文案；UI 语言与 `report_language` 解耦，不改写报告语言链路。
- 飞书通知新增应用机器人（App Bot）模式，支持通过 `FEISHU_APP_ID` / `FEISHU_APP_SECRET` / `FEISHU_CHAT_ID` 配置，无需额外创建自定义机器人。
- Web 大盘复盘报告新增专用展示视图，历史入口和首页即时结果统一使用 Markdown/GFM 渲染并隐藏个股专属模块。
- 大盘复盘新增结构化 `market_review_payload`，Web、历史详情和推送统一基于结构化数据渲染，并保留 Markdown 兼容展示。
- 新增默认关闭的 AlphaSift 选股页签，通过 `ALPHASIFT_ENABLED` 明确控制，并保留 `/install` 作为显式修复路径。

### 改进

- Web/API 大盘复盘人工触发入口不再因交易日检查或相关市场休市而短路跳过；定时任务、GitHub Actions 手动运行和 CLI 默认入口仍保持原交易日 gate。
- AlphaSift Web 选股改为后台任务提交与状态轮询，新增可恢复任务状态展示，避免外部快照、行情或 LLM 变慢时浏览器长请求超时。
- AlphaSift 选股 API 与服务层收敛到 `AlphaSiftService`，endpoint 仅做路由参数接收与错误映射。
- AlphaSift 与 DSA 的运行时 LLM 兼容桥接改为调用期注入，保留 `provider/model/base_url/custom headers/fallback` 语义链路，不做持久化迁移。
- Web 首页侧栏不再单独展示大盘复盘历史集合，最新大盘复盘作为 `MARKET` 并入个股栏，按最近分析时间参与排序，并复用个股栏的选择、删除、完整报告与历史趋势查看能力。
- 多股通知报告将市场阶段收敛为总览下方单行 `市场状态`，不再在每只股票摘要下重复展示数据质量和限制详情。
- API 错误响应构造收敛到共享 helper，保持既有错误 envelope 形状并降低 endpoint 重复代码。
- WebUI 绑定公网地址或 CORS 全开放且未启用管理员认证时新增运行时 warning；仅增加可观测性，不阻断启动、不改写配置。
- 数据库初始化新增 `schema_migrations` baseline 标记表与幂等记录，用于后续 schema 演进追踪；不迁移、不清理、不改写既有业务表数据。
- #1386 P6 复用市场阶段与 AnalysisContextPack 公开摘要联动告警、持仓手动分析、历史、回测和通知展示，不新增数据库迁移。

### 修复

- Web 英文界面补齐回测、组合风险与告警规则相关文案本地化，避免英文模式下残留中文筛选器、按钮和枚举标签。
- 综合情报搜索中的机构分析与业绩预期维度改用 180 天 provider 请求窗口，避免默认短新闻窗口漏掉财报、研报等周期性财经材料。
- Web 个股栏和历史卡片在窄布局下不再让市场阶段标签遮挡股票名称。
- 问股自由文本追问不再将 TTM、PE、YOY 等金融缩写误识别为新股票代码。
- [修复] GitHub Actions 每日分析工作流读取 SearXNG 自建实例地址时支持 Variables 优先、Secrets 回退，修复仅配置 Variables 时 URL 不生效的问题。
- Web/桌面端左侧导航选中态改用 border 实现，避免蓝色竖条指示器溢出侧栏边界；侧栏展开宽度 116px -> 136px，新增 rail 紧凑模式。
- Windows 桌面端自动更新安装目录不再预先加引号，避免带空格路径在自动安装时触发“缺少快捷方式 / 找不到 Daily Stock Analysis.exe”的系统弹窗。
- Agent 分析路径生成 AnalysisContextPack overview 前复用已落库日线分析上下文，避免日线已抓取成功仍显示 `daily_bars_missing`。
- 修正大盘复盘结构化 `breadth` 的可用性判断：当市场不支持或抓取失败时不下发 `breadth`，前端展示“暂无数据”，避免误导性 0 值。
- 大盘复盘语言行为遵循全局 `report_language`，并在美股中文场景下本地化市场标签与策略蓝图，避免混入英文策略段落。
- Docker Web 设置页读取配置时在活跃 `.env` 文件缺项时回退展示启动注入的同名环境变量，并补清相关挂载边界文档。
- 报告页运行诊断会区分数据源抓取成功与进入 LLM 分析输入，相关新闻区标注为报告页补充/后续检索资讯，避免与输入数据块状态互相误读。
- `/health` 根路径健康检查现在始终返回 JSON，避免静态 Web fallback 吞掉健康探针；`/api/health` 与 `/api/v1/health` 继续保持兼容。
- `ALPHASIFT_ENABLED` 关闭时不触发 `alphasift` 运行时注入；开启后优先复用已配置的 DSA/provider 配置并注入 `LITELLM_*` 与 `LLM_*` 运行时变量。
- 补齐 openai-compatible 场景下 base URL、`extra_headers` 与 `LITELLM_FALLBACK_MODELS` 的兼容路径与回退链验证。
- 桌面/镜像打包链路保持与运行时一致的 AlphaSift 适配层预置，避免 `pip install` 作为线上修复依赖。

### 文档

- 明确 Issue #777 UI 语言切换采用仓内 `UiLanguageContext` + `uiText` 实现，持久化 key 为 `dsa.uiLanguage`，并补充对应可视化验收指引。
- 明确大盘复盘展示链路、结构化 payload、语言行为、交易日 gate 差异和回滚边界。
- 补充 LLM / LiteLLM 兼容键在 Settings 展示与校验上下文中的回退边界，说明不改写、不迁移、不清理用户现有 provider/model/base URL 持久化配置。
- 补齐 #1602 运行诊断口径修复覆盖范围，说明仅统一输入与展示口径，回滚方式为常规发布回滚。
- 明确 AnalysisContextPack P6 文档、迁移与回滚边界，并同步既有 `SAVE_CONTEXT_SNAPSHOT` 到 `.env.example`、配置注册表、Web 设置帮助和完整指南。
- 补齐 #1386 P7 盘前/盘中/盘后分析的入口、迁移、回滚和用户可见说明。
- 为 AlphaSift runtime bridge 增加官方兼容依据落点，明确 provider/model/base_url/extra_headers/fallback 与回退边界。

### 测试

- Web 方向执行 `npm run lint`、`npm run build`、相关 Vitest 和 smoke 命令；未设置 `DSA_WEB_SMOKE_PASSWORD` 时 smoke 用例按设计 skip。
- Web 测试运行时声明 Node `>=20.19.0 <27` 与 npm `>=10`，并补 localStorage 测试兜底以稳定 Vitest。
- 增补 AlphaSift runtime bridge 与打包脚本静态验证，覆盖 `LLM_CHANNELS`、`LITELLM_FALLBACK_MODELS`、`alphasift.dsa_adapter`、`--collect-all alphasift`。

### chore

- 移除随 issue / PR 验收流程误入库的截图资产，并明确一次性截图证据应保留在 PR 描述、评论、附件或 artifact 中，不作为仓库文件合入。

## [3.20.0] - 2026-06-03

### 发布亮点

- feat: 新增 AlphaSift 选股入口、自动安装与稳定适配层，支持 Web 策略执行、LLM 重排展示和默认关闭的可控启用。
- feat: 完善个股历史、自选队列、市场阶段与 AnalysisContextPack 可见性，增强 Web 报告和 API 的结构化上下文能力。
- feat: MiniMax 默认模型升级到 `MiniMax-M3`，并补齐相关价格、预设和测试覆盖。
- fix: 修复健康检查、Windows 桌面更新与首次运行编码、ETF 日线 secid、LLM base_url 校验和 Agent 日线上下文误判等稳定性问题。

### 新功能

- 新增默认关闭的 AlphaSift 选股页签，通过 `ALPHASIFT_ENABLED` 开启后经由稳定适配层读取策略并执行选股。
- Web 首页左侧栏改为个股栏，按股票去重展示，大盘复盘置顶，点击个股加载最新报告，支持按代码变体（.SZ/.SH/.SS）归一化去重合并。保留全选、批量删除和删除确认入口；新增按股票代码批量删除 API `DELETE /api/v1/history/by-code/{stock_code}`。
- 报告详情右侧栏新增自选操作入口，支持查看当前股票是否在自选队列、一键加入或移除；大盘复盘报告不显示该操作。
- 问股页面输入区上方新增自选操作按钮，用户发送包含股票代码的消息后自动显示加入自选/从自选删除入口。
- Web 报告页新增同股历史趋势抽屉入口，历史列表摘要补充趋势、摘要、模型和分析时行情字段，支持按当前股票查看历史分析并加载更多。
- AnalysisContextPack P4 低敏 overview 接入历史详情、同步分析响应、completed 任务状态和 Web 报告页，展示数据块状态、来源、缺失原因与降级摘要。
- #1386 P5 为个股分析报告新增 `dashboard.phase_decision` 盘中决策护栏，并在保存历史前按市场阶段与数据质量限制高置信盘中买卖结论。
- #1386 P4a 新增 `analysis_phase=auto|premarket|intraday|postmarket` API 参数，并在异步任务 accepted、内存 status、list、SSE 与分析 pipeline 中透传请求阶段。
- #1386 P4b Web 报告页新增最终市场阶段标签，任务面板展示请求阶段，并复用 AnalysisContextPack 低敏数据质量摘要。
- MiniMax 渠道模型列表升级：新增 `MiniMax-M3` 并作为默认，按官方 OpenAI-compatible 文档支持 1M 输入上下文（项目保守注册为 `<=512K` 价格档：context_window 512K、`max_tokens` 128K，对应 $0.6/M 输入、$2.4/M 输出，>512K 输入价格档未建模），保留 `MiniMax-M2.7` 与 `MiniMax-M2.7-highspeed`，并保留 `MiniMax-M2.5` legacy 价格条目以兼容现有用户配置的成本估算。Web 设置页 MiniMax 预设模型与价格按 M3 刷新。
- 新增 AnalysisContextPack P1 内部契约与脱敏序列化测试。
- 市场阶段低敏摘要接入历史详情、同步分析响应和 completed 任务状态的 report metadata。

### 改进

- 首次运行配置校验补充缺失 AI Key、空 STOCK_LIST、Telegram/邮件成对字段和 Webhook URL 前缀诊断。
- AlphaSift 选股入口在 Web 侧边栏中移动到“问股”下方，贴近 Agent/研究辅助工作流。
- Docker 镜像构建阶段预置默认 AlphaSift 适配层，与桌面发布包一样避免运行期额外安装。
- AlphaSift 选股改为依赖 `alphasift.dsa_adapter` 的稳定接口，Web 策略列表由 AlphaSift 动态提供，不再在前端硬编码。
- AlphaSift 选股页补充 Run ID、快照数、过滤后数量、因子和风险详情，展开候选时展示真实明细，并暂时仅开放当前支持的 A 股市场。
- Web 设置页新增 AlphaSift 选股开关卡片，可直接开启或关闭选股页签。
- 开启 AlphaSift 选股时先切换 `ALPHASIFT_ENABLED` 并检查适配层可用性，缺失时自动调用受控安装接口，不再要求用户额外点击安装。
- AlphaSift 已开启但适配层缺失时，策略列表和选股接口会串行化自动安装锁定来源，并强制重装以覆盖旧版 `alphasift` 包。
- AlphaSift 选股页合并重复的快照源 fallback 提示，并保留 AlphaSift 自身的 Tushare 优先快照源逻辑。
- AlphaSift 选股页在 LLM 重排降级时展示 warning/source error/parse error，并避免把本地因子评分误显示为 LLM 判断。
- Web 设置页不再把 `ALPHASIFT_ENABLED` 作为普通数据源配置项重复展示，该值仅作为“开启选股”按钮背后的持久化状态。
- AlphaSift 关闭时隐藏 Web 左侧“选股”导航入口，避免误导未开启用户。
- 补充 AlphaSift 选股自定义策略显示逻辑，避免未匹配预设项时误显示“均衡多因子”。
- 新增 GET /api/v1/history/stocks 端点按 code 分组返回不重复个股列表；新增 GET /api/v1/stocks/watchlist、POST /api/v1/stocks/watchlist/add、POST /api/v1/stocks/watchlist/remove 端点支持自选队列增删查。STOCK_LIST 读写保持原样，不做自动归一化；add/remove 时归一化比较判断等价代码变体。
- 新增 useWatchlist hook 统一管理自选队列前端状态，复用 SystemConfigService 的 STOCK_LIST 配置项实现持久化。
- AnalysisContextPack P5 增加数据质量评分、`fetch_failed` 状态、Prompt 数据限制区块和 Web 低敏质量展示。
- #1386 P2-full 在 AnalysisContextPack Prompt 数据限制中追加市场阶段与降级数据的交叉约束，并修正中文分析 Prompt 的阶段化行情标签。
- 通知报告默认发送路径恢复既有渠道兼容转换与分片逻辑，新增 renderer 能力仅保留为未来扩展基础。
- 关联板块缺少类型数据时改为单行展示板块名称，避免生成整列 `N/A` 的板块表格。
- 优化 Web 报告详情页信息层级，将输入数据块和运行诊断下移为主体内容后的折叠辅助信息。
- 盘中分析补齐实时行情获取时间、provider 时间、stale、fallback 与 partial/estimated 标记，供 AnalysisContextPack 映射输入数据限制。

### 修复

- Agent 分析路径生成 AnalysisContextPack overview 前复用已落库日线分析上下文，避免日线已抓取成功仍显示 `daily_bars_missing`。
- 注册 /api/v1/health 路由并加入认证豁免，修复该路径返回 404 以及开启 ADMIN_AUTH_ENABLED 后健康探针收到 401 的问题。
- Windows 本地首次运行环境检查兼容非 UTF-8 控制台输出，并将 `requirements.txt` 注释改为 ASCII 以降低默认代码页下的依赖安装失败概率。
- AlphaSift DSA 适配层默认开启 LLM 重排，后端显式请求 `use_llm=True`，选股页展示 LLM 分数、判断、覆盖率和关注项。
- AlphaSift 嵌入 DSA 时复用 DSA 已解析的 LLM 模型、渠道和密钥配置，避免 Web 已配置 LLM 但选股 LLM 重排仍因缺少 provider key 降级。
- AlphaSift 选股复用 DSA LLM 路由时过滤未声明的托管 provider 备选模型，并把已声明渠道模型补入回退链，避免残留 Gemini fallback 覆盖可用的 DSA 渠道。
- AlphaSift 默认安装来源改为锁定 commit 的受信任 GitHub 地址；桌面模式自动安装不要求管理员会话，非桌面部署要求管理员认证会话，并继续限制安装来源。
- 修复 Web 开启 AlphaSift 时先安装后写配置导致默认关闭状态无法开启的问题。
- AlphaSift 状态与安装接口不再返回 `install_spec` 明文，仅返回 `install_spec_is_default` 等非敏感状态字段。
- AlphaSift 状态探测区分可选依赖缺失与非预期异常，异常场景记录 warning 并返回非敏感诊断信息。
- 调整 AlphaSift 筛选调用兼容：`screen` 以 `max_results` 为主并支持历史 `max_output` 关键词，同时允许策略透传以对齐前端手动策略参数。
- AlphaSift Web 选股请求使用独立长超时，避免开启 LLM 重排后被通用 30 秒 API 超时提前中断。
- 桌面端打包阶段预置 AlphaSift 并收集适配层，避免发布包运行时再要求管理员自动安装。
- AlphaSift 自动安装仅在 `status` 诊断为 `missing_module` 时触发（仅模块缺失场景）；适配层可导入但运行时异常不再自动 `pip install`，而是返回 `424` 并保留诊断，避免把真实运行时故障掩盖为重装。
- 收口 Web 中文界面残留英文文案与设置页 help 缺口，回测页改为中文展示，并让 Web 设置页仅展示已注册且带说明的配置项。
- Windows 桌面端自动更新静默安装时显式复用当前安装目录，避免自定义安装目录场景下卸载旧版本文件失败。
- Windows 安装器重试旧卸载器时对 `_?=` 安装目录参数加引号，修复旧版本安装在带空格路径时返回 2 导致自动更新失败。
- Windows 桌面端自动更新传给 NSIS 的 `/D=` 目录参数在包含空格时自动加引号，避免安装位置注册表被截断。
- 加固 LLM channel base_url 校验，避免解析差异导致 SSRF 绕过。
- 修正 efinance ETF 日线 Eastmoney secid 路由，避免沪市 ETF 被按深市 quote id 查询导致日线为空。

### 文档

- 明确 AlphaSift 与 LiteLLM 兼容边界：仅桥接 DSA 已声明 provider/model/base URL 为调用期注入，不对 `.env` 做 provider/model 路由迁移；回退方式为关闭 AlphaSift 并恢复原有 `LITELLM_*`/`LLM_*` 配置。
- 明确 AlphaSift 仅复用 DSA 现有 LLM/LiteLLM 配置语义，不新增 `LITELLM_MODEL`、`OPENAI_MODEL`、`OPENAI_BASE_URL`、`LLM_TIMEOUT_SEC` 等模型语义迁移；失败提示与回退路径统一沿用既有系统配置链路，仅影响 AlphaSift 选股能力本身。
- 明确 AlphaSift 自动安装来源锁定、`missing_module` 与运行时异常行为边界，以及 LLM/provider/base URL 与自定义通道回退路径，便于问题溯源与回滚到原有 LLM 配置。
- 明确同股历史趋势新增模型字段为历史快照展示元数据，不影响运行时 LLM Provider/Model/Base URL 路由与配置迁移清理；回退方式为按常规发布回滚本变更。
- 明确 #1311 的兼容性边界：渲染层仅消费分析结果 `model_used` 展示字段，未改动 `wechat/slack/feishu/telegram` sender 发送链路，不触发 provider/model/base_url 兼容迁移。
- 明确 AlphaSift 锁定 commit 的 `alphasift.dsa_adapter` 契约依据，以及当前 DSA API/Web 调用结构的兼容边界。
- 明确 Settings 页面对 LLM 配置仅做展示分组与字段归并，不改写或触发 LLM 迁移/回退路径；兼容现有 `LLM` 配置保存与回退语义。
- 新增 AnalysisContextPack P0 上下文盘点。
- 补齐告警中心 P8 文档与配置收口说明，明确 legacy JSON、高级规则、Web/API、Docker、GitHub Actions 与 Desktop 边界。

### 测试

- 同步更新 `llmProviderTemplates`、LiteLLM fallback pricing 与 MiniMax 预设相关单测，断言新默认模型。
- 补充 ETF 日线数据源路由、输入变体、fallback 与 MA 字段回归覆盖。

### chore

- 新增通知报告渠道能力画像、PreparedMessage 与结构感知 Markdown 分片基础设施，为 #1311 全渠道渲染适配打底。
- 预置企业微信、飞书、Telegram、钉钉、Slack 平台 renderer 元数据，暂不改变默认推送报告入口和可见版式。

## [3.19.0] - 2026-05-29

### 新功能

- 落地 #1391 Phase 1 运行诊断最小链路：任务/SSE 追加 trace_id，并记录日线与实时行情 ProviderRun 快照。
- 告警中心新增 P7 大盘红绿灯结构化规则，支持 `market_light_status` 与 `market_light_score_drop` 并复用现有 worker、触发历史、通知和冷却链路。
- 落地 #1391 Phase 2 运行诊断摘要：生成用户可读 RunDiagnosticSummary，提供历史报告诊断 API 与脱敏复制文本。
- 落地 #1391 Phase 3 运行诊断可见性：报告详情和任务面板默认折叠展示运行状态、trace 与可复制排障信息；后端通过 `api/v1/history/{record_id}/diagnostics` 与 `context_snapshot.diagnostics` 提供历史链路回填。
- 新增 AnalysisContextPack P1 内部契约与脱敏序列化测试。
- 新增 AnalysisContextPack P2 builder，从普通分析 pipeline 已有 artifacts 组装内部上下文包。
- 问股新增默认关闭的可见对话上下文压缩，支持 Web 开关、Agent 高级 preset、滚动摘要和最近轮次原文保护，降低长会话 token 消耗。
- 股票自动补全索引默认支持从 GitHub main 远程刷新并缓存到本地，Web/CLI 分析入口失败时自动降级到内置索引，降低摘帽和更名后旧简称污染分析的概率。
- 普通分析与 Agent 运行时 Prompt 接入 AnalysisContextPack 低敏摘要，保持 history/API/Web 输出兼容。

### 改进

- `scripts/fetch_tushare_stock_list.py` 可对 A 股中带 `XD`/`XR`/`DR`/`N`/`C` 前缀的名称进行回填修正，供自动补全刷新流程默认使用。
- Web 路由页面改为按需加载，降低首包体积并增加路由加载失败恢复提示。
- Web 完整报告 Markdown 抽屉改为按需加载。
- 新增市场阶段推断基线并明确盘前、盘中、午休、临近收盘、盘后和非交易日语义。
- 新增运行态市场阶段上下文构造与降级测试。
- 设置页配置帮助阶段性补齐 Web 设置页实际展示/可配置字段的中英双语文案，覆盖 Agent、回测、报告、通知路由、系统运行时、AI legacy、数据源和通知高级配置。
- P2-min：LLM Prompt 注入市场阶段上下文。

### 修复

- 股票自动补全索引生成缺少 `pypinyin` 时改为直接失败，避免写出缺失拼音字段的降级索引。
- 归一腾讯实时行情成交量为股口径，避免量能变化倍数被放大并误导分析报告。
- Docker 默认部署移除 `.env` 单文件挂载，避免 WebUI 保存配置时因 `os.replace` 更新挂载点触发 `Device or resource busy`。
- 收敛 #1391 Phase 0 A 股代码归属边界：补齐 `SH`/`SZ` 前缀场景的归属一致性，明确 `data_provider/baostock_fetcher.py`、`data_provider/pytdx_fetcher.py`、`data_provider/tushare_fetcher.py` 的本轮修复范围。
- 修复 `STOCK_LIST` 使用裸 A 股代码时 Baostock 等数据源 fallback 的内部格式转换，保持用户配置继续使用 6 位股票编号。
- Windows 桌面端自动更新在用户确认重启安装后改为静默执行安装器，并在停止内置后端后清理进程引用，降低安装器提示“每日股票分析无法关闭”的概率。
- macOS 桌面端将运行时配置迁移到用户数据目录，并在旧 `.app` 包内文件仍可访问时迁移 `.env`、数据库和日志，避免后续替换升级后重新配置。
- 恢复 Agent/历史兼容快照中的关联板块与板块联动字段提取，修复新版首页报告缺少“板块联动”的回归问题。
- 修正 Web 设置帮助中 legacy 告警 JSON 字段名与静默时段投递语义说明。
- 修复 Web 中文设置页在数据源、通知、系统与 Agent 区域的配置标题、说明和关键下拉选项漏翻问题。
- 修复问股会话切换和首页任务重连后可能残留 Agent/分析任务进行中状态的问题。
- 问股 single-agent 新增 provider-aware trace 分轨，跨轮保留 DeepSeek V4 thinking + tool-call 的 `reasoning_content` 与工具协议材料。
- 为 Akshare 新浪/腾讯 A 股历史兜底接口增加调用级超时，并补齐 Tushare `605xxx` 沪市代码路由回归测试，避免定时分析因数据源无响应而挂起。
- 将 `exchange-calendars` 依赖下限提升到 `4.13.0`，避免 pandas 3 环境导入交易日历时因 Timedelta 单位 `T` 失效导致分析失败。
- 交互式命令（钉钉会话、飞书会话、Telegram）触发的分析结果只回到来源会话，不再同时广播到静态通知渠道。
- 适配 Longbridge OAuth 2.0 认证与 token 缓存恢复，避免新后台无 Legacy Access Token 时长桥数据源被误判为未配置。
- Longbridge OAuth 路径在当前 SDK 不支持 `OAuthBuilder` / `Config.from_oauth` 时明确日志降级，避免 Linux/Docker 仅可安装旧 SDK 时构建失败。
- 兼容 YFinance 日线返回未命名日期索引的场景，避免标准化后缺少 `date` 列导致美股日线 fallback 中断。

### 文档

- 新增 #1391 Phase 0 运行诊断契约文档，明确 trace_id、诊断摘要、关键链路范围与脱敏/fail-open/retention 边界。
- 补齐告警中心 P8 文档与配置收口说明，明确 legacy JSON、高级规则、Web/API、Docker、GitHub Actions 与 Desktop 边界。
- 说明本次桌面修复仅覆盖 Windows NSIS 更新安装链路与后端进程生命周期清理；未改动设置项保存/模型运行时清理语义。移除此前误入的 `docker/Dockerfile` `npm registry` 变更，恢复部署构建与更新修复的职责隔离。
- 新增 AnalysisContextPack P0 上下文盘点，明确字段质量状态、现有状态映射和首版 pack 边界。
- 明确 #1391 Phase 2 的结构化检测告警为非配置迁移信号：`agent_max_steps`/`agent_orchestrator_timeout_s` 非法值会 fallback 至默认并产生日志告警，新增诊断链路仅新增 `context_snapshot`/`RunDiagnosticSummary` 读写字段，不改写 `litellm_model`、`agent_litellm_model`、`openai_base_url`、LLM channel 路由或配置迁移语义。
- 补充 #1391 Phase 3 兼容性说明：记录后端诊断持久化、历史查询与通知回写链路变更边界与回滚策略，并补齐后端门禁级验证要求。

### 测试

- 收敛 #1391 Phase 3 后端/API 与 Web 回归检查：`./scripts/ci_gate.sh`、`test_pipeline_market_phase_context.py`、`test_analysis_api_contract.py`、`test_analysis_history.py`、`npm run lint`、`npm run build`。
- 执行 `python -c "import exchange_calendars as xcals; xcals.get_calendar('XSHG'); print('ok')"` 通过验证，以覆盖导入与交易日历初始化兼容性。

## [3.18.0] - 2026-05-21

### 发布亮点

- feat: 告警中心扩展到 P2-P6，补齐后台评估、真实通知结果、业务冷却、技术指标规则，以及自选股 / 持仓 / 账户联动规则。
- feat: 个股分析支持策略选择，新增热点题材、事件驱动、成长质量和预期重估策略，并为 HK/US 报告补充基本面、财务摘要、股东回报和关联板块。
- feat: 新增 Finnhub / AlphaVantage 美股数据源适配器，扩展美股日线 failover 链，提升美股行情获取韧性。
- fix: 修复桌面端发布打包、分析状态接口、AlphaVantage 涨跌幅、持仓实时估值、告警历史去重、数据库冷启动和 fallback pricing 注册等稳定性问题。

### What's Changed

- feat: Add alert-center P2-P6, Web strategy selection, HK/US fundamental context, static-report financial sections, and Finnhub / AlphaVantage US-market fallback.
- improve: Refine LiteLLM parameter recovery, yfinance currency/dividend handling, RSI calculation, market-review presentation, stock-news relevance ranking, and report table rendering.
- fix: Harden desktop packaging/update assets, completed analysis-status responses, AlphaVantage pct_chg routing, portfolio realtime snapshots, alert trigger dedupe, DatabaseManager cold start, and fallback pricing registration.
- docs/tests: Add beginner setup and settings-help docs, document compatibility/rollback boundaries, and extend regression coverage for API, alert, packaging, and release paths.

## [3.17.1] - 2026-05-16

### 发布亮点

- fix: 桌面端 Windows / macOS 打包脚本显式关闭 electron-builder 自动发布，避免 tag 构建时因缺少 `GH_TOKEN` 在本地打包完成后失败；Release workflow 继续负责上传和发布产物。

### What's Changed

- fix: Add `--publish never` to the Windows and macOS Electron packaging scripts so tag builds only create local artifacts and GitHub Actions handles release upload/publish.

## [3.17.0] - 2026-05-16

### 发布亮点

- feat: 新增 Alert API MVP，支持告警规则 CRUD、启停、一次性测试以及触发/通知结果查询，首版覆盖 `price_cross` / `price_change_percent` / `volume_spike` 并保持 legacy 配置兼容。
- feat: 通知网关新增 ntfy 与 Gotify 一等渠道，并补齐通知降噪、静态渠道隔离、诊断、Web 测试和 GitHub Actions env 对照校验。
- feat: Windows 桌面安装版接入自动更新安装链路，支持后台下载、确认重启安装、运行时文件备份/恢复和发布产物元数据校验。
- improve: 大盘复盘新增概念排行、人气股、涨停池等底层数据源，支持指数涨跌颜色语义配置，并将复盘结果写入历史记录。
- improve: Web 设置页支持 `.env` 配置备份导入/导出和通知/Agent 区域局部错误兜底；报告新增 `REPORT_SHOW_LLM_MODEL` 开关控制模型信息展示。
- improve: Docker 启动入口自动修复挂载目录权限并在日志目录不可写时降级到控制台，减少普通部署的手动修复步骤。
- fix: 数据源缺凭据或连接失败时更温和降级，Longbridge / Pytdx 加入冷却，资金流缺失时避免输出高置信买入结论。
- fix: 分析与报告链路兼容 OpenAI-compatible `content_blocks` 响应，归一策略价格字段，并修复大盘复盘滚动和历史记录丢失问题。
- docs: 补齐通知、告警中心、桌面打包、README / 指南和 PR title 治理说明，明确多处配置兼容边界与回滚路径。
- test: 增加 Alert API、通知降噪/路由、Docker entrypoint、数据源预取、桌面更新链路和分析历史等回归覆盖。

### What's Changed

- feat: Add an Alert API MVP with rule CRUD, enable/disable, one-shot testing, trigger history, notification results, and legacy config compatibility.
- feat: Promote ntfy and Gotify to first-class notification channels with Web tests, routing, Actions integration, diagnostics, and noise control.
- feat: Add the Windows desktop auto-update install flow with runtime state backup/restore and release artifact metadata verification.
- improve: Extend market review data sources, add configurable index color semantics, and persist market review results into analysis history.
- improve: Add Web `.env` backup import/export, local settings panel error boundaries, and a report model visibility toggle.
- improve: Harden Docker startup by repairing mounted directory permissions and falling back to console logging when mounted logs are not writable.
- fix: Cool down unavailable optional fetchers, reduce noisy Longbridge/Pytdx retries, and downgrade buy advice when capital flow data is missing.
- fix: Handle OpenAI-compatible `content_blocks`, normalize strategy price fields, and recover market review scrolling/history behavior.
- docs/tests: Update notification, alert, desktop packaging, README/guide, and governance docs; add focused regression coverage for the new release paths.

## [3.16.0] - 2026-05-10

### 发布亮点

- feat: Web 首页新增“大盘复盘”触发入口、任务轮询与完成后报告直出；首次启动配置状态可提示缺口并引导到系统设置。
- feat: 新增通知路由策略，支持按 report、alert、system_error 将通知收窄到指定渠道；Web 设置页支持通知渠道一键测试。
- feat: 系统设置页新增配置项帮助入口与多语言帮助文案基础设施，首批覆盖自选股、LLM 主模型、LLM 渠道、飞书 Webhook 与 WebUI 监听地址。
- improve: 大盘复盘 API、CLI、Bot 共用 `build_market_review_runtime` 装配路径，补齐 `litellm_model` / `llm_model_list` 与 legacy key 回退说明。
- improve: 个股报告操作建议结合支撑/压力、量能、筹码与主力资金流校准，减少买入/卖出剧烈切换，并补强 Agent 决策兜底。
- improve: Docker 镜像支持非 root 用户运行，LiteLLM 依赖约束放宽到后续安全 1.x 修复版本。
- fix: 修正 LLM 渠道测试中 `Model disabled`、provider blocked 等错误分类，避免被误报为网络异常。
- fix: 港股日线跳过不支持港股的内置历史数据源；北交所 `BJ` 前缀与 `.BJ` 后缀代码校验保持一致。
- fix: Web 大盘复盘按钮可观测性、Windows fallback 锁进程探测和催化线索展示更稳健。
- docs: 新增文档中心与配置帮助维护说明，清理 README、完整指南与配置指南中的临时 PR/文档同步说明。

### What's Changed

- feat: Add a Web home market-review trigger with task polling and inline report display; setup status now points users to missing configuration.
- feat: Add notification routing by report, alert, and system_error; add one-click notification channel testing in Web settings.
- feat: Add settings field help infrastructure with multilingual help text for the first batch of core configuration fields.
- improve: Share `build_market_review_runtime` across API, CLI, and Bot market review paths; document `litellm_model` / `llm_model_list` and legacy key fallback behavior.
- improve: Calibrate stock advice with support/resistance, volume, chips, and main-force capital flow; strengthen Agent decision fallback behavior.
- improve: Run Docker images as a non-root user and relax LiteLLM constraints to allow safe future 1.x fixes.
- fix: Classify `Model disabled`, provider blocked, and related LLM channel test errors more accurately instead of reporting them as generic network failures.
- fix: Avoid unsupported built-in historical providers for Hong Kong daily data; align Beijing Stock Exchange `BJ` prefix and `.BJ` suffix validation.
- fix: Improve Web market-review observability, Windows fallback lock probing, and market catalyst snippet rendering.
- docs: Add the documentation index and settings-help maintenance guide; remove temporary PR/doc-sync notes from README and user-facing guides.

## [3.15.0] - 2026-05-05

### 发布亮点

- LLM 渠道配置体验继续升级：新增 Anspire OpenAI-compatible 网关接入，并补齐常用服务商预设、官方来源、能力标签、配置注意事项和 GitHub Actions 显式映射。
- Web LLM 配置检测更可诊断：细分错误 reason，并支持用户显式触发 JSON、tools、vision、stream 运行时 smoke。
- LLM 运行时配置清理更稳健：只清理托管 provider 的失效运行时选择，并保留 `cohere/*`、`google/*`、`xai/*` 等直连 provider 兼容语义。
- 通知与 Bot 状态可观测性增强：自定义 Webhook 支持 JSON body 模板，Bot `/status` 展示更完整的 LLM、Agent 与通知渠道状态。
- 大盘复盘、实时告警、Agent weak 兜底和持仓估值继续补强，降低默认值覆盖、缺价污染和配置排障成本。

### 新功能

- 支持 `ANSPIRE_API_KEYS` 默认接入 Anspire OpenAI-compatible 大模型网关，并在 LLM 渠道编辑器补充 Anspire Open 预设。
- 自定义 Webhook 支持 `CUSTOM_WEBHOOK_BODY_TEMPLATE` JSON body 模板，便于适配 AstrBot、NapCat 和自建推送服务。
- 大盘复盘结构化区块新增大盘红绿灯结论，基于盘面温度输出 green/yellow/red、核心原因和操作建议。
- EventMonitor 支持 `price_change_percent` 涨跌幅阈值规则，可按上涨或下跌方向触发实时告警。
- Web LLM 渠道编辑器新增常用服务商配置模板与预设，覆盖 MiniMax、火山方舟、OpenAI、Claude、Gemini、Kimi、Qwen、GLM、豆包等入口。

### 改进

- Web LLM 配置检测补充细分错误分类，并新增显式触发的 JSON/tools/vision/stream 运行时 smoke；默认测试和保存流程不变，检测结果仅作为当前配置的一次 best-effort 诊断。
- Bot `/status` 展示统一 LLM 主模型、Agent 模型、渠道模式、YAML 配置和更多通知渠道状态。
- Web LLM 渠道编辑器展示 provider 能力标签、官方来源链接和配置注意事项提示；这些标签仅用于配置参考，不代表运行时能力已验证通过。
- 抽出 Web LLM provider preset 单一模板数据源，保持现有配置保存语义不变。
- 补齐 LLM provider channel 在 GitHub Actions 中的显式映射，并同步 `.env` 示例与配置文档。

### 修复

- Agent weak 完整性兜底在模型缺少评分、趋势、操作建议或 dashboard 关键块时优先保留本地趋势分析结果，并只补齐真正缺失的仪表盘字段，避免首页评分被默认 50 覆盖。
- 统一持仓快照输出现价、市值、浮盈亏、收益率与价格元信息，避免缺价或 stale 价格污染持仓估值。
- LLM 渠道测试补充结构化诊断与设置页排障提示，便于定位 provider、模型、Base URL 和鉴权配置问题。
- 明确 runtime 清理兼容边界：仅对托管 provider（`gemini`、`vertex_ai`、`anthropic`、`openai`、`deepseek`）触发保存前失效值清理，`cohere/*`、`google/*`、`xai/*` 直连值按 legacy 兼容路径保留，不做无提示迁移或覆写。
- 将 MiniMax 预设调整为官方 OpenAI-compatible Base URL 和当前模型示例，并补充 MiniMax、火山方舟、LiteLLM 兼容来源与回退说明。
- 移除截图识别对 Gemini 3 Vision 模型的过时降级逻辑，默认推断改用当前 Gemini 模型配置。

### 文档

- 完善 LLM provider 配置文档，补充配置方式选择、Actions 变量对照、运行时检测边界、错误 reason 排障和回滚路径（#1180）。
- 补充 LLM 渠道编辑器的官方来源、依赖兼容窗口、保存时的运行时模型清理规则，以及旧配置回退路径说明。
- 为 `cohere/*`、`google/*`、`xai/*` 直连语义补充官方 provider/model 说明、`litellm>=1.80.10,<1.82.7` 兼容依据引用，并明确示例模型名仅为配置保留行为说明而非可用性背书。
- 明确 `price_change_percent` 事件告警仅为配置与运行时规则扩展，未变更模型/provider/base URL/LiteLLM 兼容语义；回退路径为关闭/移除 Event Monitor 配置。
- 同步 README、DEPLOY、full-guide、Anspire、AIHubMix 与 SerpAPI 相关说明，统一外链、配置口径和评审一致性说明。

### 测试

- 补齐 AI 配置页与 `task_queue` 的 LLM 运行时清理/同步回归证据：恢复渠道模型时保留 fallback、编辑模型列表期间不静默清空运行时选择，渠道无可用模型时清理失效 runtime 引用，并覆盖 legacy key 与 `cohere/*`、`google/*`、`xai/*` 直连 provider 保留语义。
- 覆盖 Web LLM 配置检测的细分错误分类，以及 JSON、tools、vision、stream 运行时 smoke 的显式触发路径。

## [3.14.2] - 2026-04-30

### 发布亮点

- 大盘复盘扩展到港股，并让 Bot `/market` 与 CLI/调度入口使用一致的交易日过滤语义。
- 问股与 Agent 链路增强配置缺失、决策 fallback 和多策略选择体验。
- LLM 与分析报告链路提升稳定性：非法 JSON 响应会继续尝试备用模型，LiteLLM DEBUG 日志默认降噪。
- 新增只读首次启动配置状态接口，为后续配置向导和 smoke run 奠定基础。

### 新功能

- 大盘复盘支持港股市场：`MARKET_REVIEW_REGION` 新增 `hk` 选项；`both` 扩展为 A股+港股+美股，并新增港股指数（HSI/HSTECH/HSCEI）复盘链路。
- 新增只读首次启动配置状态接口 `GET /api/v1/system/config/setup/status`，用于识别 LLM、Agent、自选股、通知和本地存储配置缺口；该接口不会重载运行时、写入 `.env` 或创建数据库文件。

### 改进

- 问股页面支持组合选择多个 Agent 策略。

### 修复

- Bot `/market` 命令复用 `get_open_markets_today()` / `compute_effective_region()` 做交易日过滤：结果作为 `override_region` 透传给 `run_market_review`；若结果为空字符串则跳过复盘并推送“今日相关市场休市”，与 CLI/调度入口行为一致。
- 问股 Agent 在未配置可用 LLM 时保留后端真实错误原因并维持 `done.success=false` 失败语义，避免前端把配置缺失误当成成功回答。
- Agent 模式未生成有效决策仪表盘时保留本地趋势分析的评分、趋势和操作建议，并将强买/强卖 fallback 归一到兼容的 `buy`/`sell` 决策类型，避免首页结果被 `50 / 观望 / 未知` 缺省值覆盖。
- 持仓快照现价缺失时不再静默回退为持仓成本；当天快照优先使用历史收盘价，仅在缺失时使用实时价 fallback，缺价持仓不再污染市值与未实现盈亏汇总，并为持仓明细返回价格来源、日期、stale 与缺价状态。
- 分析 Prompt 在注入 `trend_analysis` 前按最终 `trend_status` / `ma_alignment` 清洗互斥理由：空头结构移除看多理由、多头结构移除空头结构风险，并在事件/技术冲突与异常放量（>10 倍）时强制提示“事件先行、技术待确认”与量能降权。
- LLM 返回非 JSON 响应时同样触发备用模型切换：主模型成功返回但无法解析 JSON 时，不再立即降级为纯文本 fallback，而是依次尝试 `LITELLM_FALLBACK_MODELS` 中的备用模型；所有模型均无法返回合法 JSON 时，再降级为文本 fallback。
- LiteLLM 内部 DEBUG 日志默认压低到 WARNING，避免流式生成时 token 级日志污染 `stock_analysis_debug_*.log`；如需排查 LiteLLM 内部细节，可临时设置 `LITELLM_LOG_LEVEL=DEBUG`（Fixes #1156）。

### 文档

- 补充 LLM 配置指南与 FAQ，明确问股 Agent 对 `LITELLM_CONFIG` / `LLM_CHANNELS` / legacy `GEMINI_*` `OPENAI_*` `ANTHROPIC_*` 的兼容优先级、回退路径与“不静默迁移旧配置”的结论。

### 测试

- 新增 `tests/test_bot_market_command.py`，覆盖 `MARKET_REVIEW_REGION=both` + open markets `{"cn","us"}` / `{"cn","hk"}` 的 `override_region` 透传断言，并覆盖全市场休市跳过与关闭交易日检查路径；新增 `tests/test_yfinance_hk_indices.py` 覆盖港股指数符号映射与部分/全部失败降级路径。
- 补齐 `task_queue` 轻量导入 stub 的股票代码规范化函数，恢复 `tests/test_task_queue_config_sync.py` 收集与运行。

## [3.14.1] - 2026-04-26
- [测试] 修正大盘复盘 prompt 测试对“明日交易计划”标题的断言，并同步桌面端版本号，恢复发布 gate。

## [3.14.0] - 2026-04-26

### 发布亮点

- 📊 **大盘复盘升级为盘后工作台式结构** — A 股复盘固定输出盘面温度、指数明细、板块 Top 表、新闻催化、明日交易计划和风险提示，减少纯文字复盘的重复与空泛。
- 🖥️ **桌面端新增 GitHub Release 更新提醒** — Windows/macOS 桌面端启动后自动检测新版本，也可从设置页手动检查并跳转下载页。
- 🤖 **Pipeline Agent 数据加载大幅降噪** — K 线工具改为 DB-first 并预热 240 天历史数据，避免同一只股票重复 HTTP 请求。
- 🐳 **Docker 发布链路整理** — 发布工作流收敛为正式发布与手动补发两条路径，官方 Docker Hub 镜像名统一为 `zhulinsen/daily_stock_analysis`。
- 🔧 **LLM 渠道与 DeepSeek V4 配置补强** — GitHub Actions 定时分析补齐多渠道变量透传，DeepSeek 官方渠道预设与示例同步到 V4。
- 🧩 **桌面端静态资源一致性校验** — 打包链路和运行时都能更早发现静态资源错配，降低 Release 包白屏排查成本。

### 新功能

- 🏠 **Web 首页历史报告区新增重新分析入口** — 支持基于原始 prompt 重做同一只股票同日期的分析。
- 🖥️ **Windows/macOS 桌面端新增 GitHub Release 更新提醒** — 启动后自动检测新版本，并支持从设置页手动检查后跳转下载页。

### 改进

- 📊 **A 股大盘复盘报告改为结构化盘后工作台版式** — 固定输出盘面温度、指数明细、板块 Top 表、新闻催化和明日交易计划。
- 🐳 **Docker 发布工作流收敛** — 更清晰地区分正式发布与手动补发链路，并统一官方 Docker Hub 镜像名为 `zhulinsen/daily_stock_analysis`。
- 🤖 **Agent 日线工具优先复用本地缓存** — 同时持久化新获取的日线与新闻情报，减少重复数据源调用。

### 修复

- 🤖 **Pipeline Agent K 线工具 DB-first 加载** — `get_daily_history` / `analyze_trend` / `calculate_ma` / `get_volume_analysis` / `analyze_pattern` 改为优先读取本地 DB，消除同一只股票 9x5=45 次重复 HTTP 请求（Fixes #1066）。
- 🤖 **Pipeline Agent 执行前按需预热 240 天 K 线历史到 DB** — 正常情况下 K 线工具调用无需重复网络请求。
- 🕒 **冻结 `target_date` 并通过 ContextVar 透传到 Pipeline Agent K 线工具线程** — 消除跨收盘边界时间漂移。
- 🪟 **Windows 桌面端后端日志转抄编码修复** — 转抄 stdout/stderr 时优先使用 UTF-8，并兼容本地代码页回退，避免中文日志乱码。
- ⚙️ **GitHub Actions 每日分析工作流补齐 LLM 渠道变量透传** — 支持 `LLM_CHANNELS`、多 Key 与常用 `LLM_<NAME>_*`，避免本地可用的多模型配置在云端定时任务中失效（Fixes #1063, #872）。
- 📈 **历史报告详情接口修正 `change_pct` 取值** — 使用 `is None` 判断避免把 0.0（平盘）当作缺失值丢弃，移除错误的 `change_60d` 兜底，并在缺失时回退到原始实时行情字段（Fixes #1084）。
- 🔧 **DeepSeek 官方渠道预设与示例配置同步到 V4** — 保留 legacy `deepseek-chat` 默认值并增加废弃提示，同时修正模型发现后旧运行时选择导致保存失败的问题（Fixes #1108, #1109）。
- 🧩 **桌面端打包链路新增静态资源一致性检查** — `scripts/check_static_assets.py` 会在源 `static/` 与 PyInstaller 产物中校验 `index.html` 引用的资源是否真实存在，运行时也会在错配时写入明确日志，避免重现 Release 包打开后白屏（Refs #1064 / #1065 / #1050）。
- 🧩 **后端 `/assets/*` 改为显式路由托管** — 资源缺失时返回与请求扩展名匹配的 `text/javascript` / `text/css` 404，减少默认 JSON 错误响应带来的排查误导（Refs #1064）。
- 🌙 **`kimi-k2.6` 自动使用固定温度** — 主分析、大盘复盘和 Agent 调用该模型时自动使用 `temperature=1.0`，避免模型拒绝默认温度请求（Fixes #1102）。

### 文档

- 🐳 **补充官方 Docker 镜像使用说明** — 增加镜像拉取、`docker run` 用法与 `.env` / 数据目录映射说明，不再只覆盖 Compose 部署路径。
- 📨 **修正飞书自定义机器人 Webhook 示例** — `feishu_sender.py` 中的示例改为 interactive card JSON，并补充飞书自动化 Webhook 触发器配置教程。
- 📚 **优化根 README 结构** — 保留首页级功能特性、技术栈、快速开始、推送效果、Web、Agent、赞助商和新闻源入口，将细配置、交易纪律和基本面语义收口到完整指南，并将 Docker 徽章指向官方镜像页。
- 🌐 **同步英文与繁中 README 的精简入口结构** — 同时补齐完整指南中的 LLM 用量 API 与持仓管理说明。
- 🤝 **调整 AI 协作与 PR 模板中的 README 维护规则** — 明确 README 非必要不更新，细节优先进入专题文档。

### 测试

- 🧪 **稳定市场复盘相关测试的 LiteLLM stub 行为** — 避免本机安装的 LiteLLM 在测试收集顺序变化时影响市场复盘单元测试。
- 🧪 **pytest 默认跳过前端依赖目录** — 本地存在 `apps/dsa-web/node_modules` 时不再被后端测试递归扫描，避免发布前 gate 被无关目录拖慢。

## [3.13.0] - 2026-04-21

### 发布亮点

- 🌉 **长桥 OpenAPI 数据源接入** — 美股/港股行情优先使用 Longbridge，YFinance / AkShare 自动兜底；未配置时行为不变。
- 📈 **Tushare 港股全链路扩展** — 港股日线通过 `hk_daily` 获取；筹码分布对港股返回 `None`；换算单位跟随港股口径，不再套用 A 股手/千元规则。
- 🔍 **Anspire Search 语义搜索接入** — 配置 `ANSPIRE_*` 后即可使用 Anspire Search 获取实时行情及资讯，未配置时完全透明。
- 🚀 **普通分析链路支持 LLM 流式生成** — 首页任务 SSE 新增 `task_progress` 事件，进度更细化；不支持流式的 provider 自动回退到非流式调用。
- 🤖 **Web 渠道编辑器支持按需拉取可用模型列表** — `/v1/models` 统一模型发现入口，多选写回 `LLM_{CHANNEL}_MODELS`，拉取失败时保留手动输入降级。
- 🛡️ **Agent 稳定性与预算护栏全面补强** — `AGENT_MAX_STEPS` 语义统一、技能降级不中断管线、SSE 异常透传、技能加载 warning 日志补齐。
- 🛠️ **SQLite 写入链路原子化** — 批量原子 upsert + WAL + `busy_timeout` + 有限写入重试，显著降低批量分析并发锁竞争。

### 新功能

- 🌉 **集成 Longbridge OpenAPI 作为美股/港股可选数据源**（fixes #981）— 配置 `LONGBRIDGE_*` 后优先使用长桥获取日线与实时行情，YFinance / AkShare 兜底；未配置时行为与此前一致。联调使用 `tests/longbridge_live_smoke.py`（手动脚本，不参与 pytest 收集）。
- 📈 **Tushare 支持港股日线查询** — 配置 Tushare 凭证后调用 `hk_daily` 接口获取港股数据；权限不足时抛出异常，与原流程一致。
- 🔍 **集成 Anspire Search 可选语义搜索后端** — 配置 `ANSPIRE_*` 可使用 Anspire Search 获取实时行情及新闻资讯；未配置时行为与此前一致。联调使用 `tests/test_anspire_search.py`（手动脚本）。
- 🚀 **普通分析链路支持 LiteLLM 流式生成与更细任务进度** — 股票分析在 LLM 阶段优先尝试 `stream=True` 并在服务端累积 chunk，首页任务 SSE 新增 `task_progress` 事件与更细的 `message/progress` 更新；仅在最终 JSON 解析成功后持久化历史报告；不支持流式的 provider 自动回退到非流式调用。
- 🤖 **Web AI 模型配置支持按渠道获取可用模型列表** — 渠道编辑器支持调用 `/v1/models` 拉取可用模型，并以多选方式写回 `LLM_{CHANNEL}_MODELS`；拉取失败时保留手动输入作为降级路径。

### 改进

- 🔎 **SerpAPI 正文补抓范围收敛** — 自然搜索结果不再逐条同步抓取网页正文；仅对极少数高位且摘要不足的结果做延迟补抓，优先复用 SerpAPI 已返回的结构化摘要，降低搜索链路尾延迟与慢站点放大风险。
- 🤖 **LLM 接入体验简化** — 面向用户的 AI 模型接入文案统一为"主模型 / Agent 主模型 / 备选模型 / 模型渠道"，不再把 LiteLLM 当作普通用户必学概念，现有 `LITELLM_*` / `LLM_CHANNELS` 配置键保持兼容。
- 🧠 **IntelAgent 新增公司公告搜索与主力资金流工具** — 增加上交所/深交所/cninfo 公告搜索维度与 `get_capital_flow` 工具，修复 Agent 模式下公告和资金流数据经常缺失的问题。
- 📦 **后端股票名称解析优先复用 `stocks.index.json`** — 懒加载缓存前端静态索引，纯后端/缺失静态资源场景静默降级回 `STOCK_NAME_MAP` 与原有数据源回退链路。
- 📊 **TushareFetcher 港股单位适配** — `get_chip_distribution` 对港股直接返回 `None`（港股暂不支持筹码分布）；`_normalize_data` 对港股（`hk_daily`）不再做 A 股手→股、千元→元的缩放，与 Tushare 港股字段语义一致。
- ⏱️ **Agent 超步数错误增加 `AGENT_MAX_STEPS` 调整提示** — 帮助用户自助排查步数限制问题。
- ⚙️ **GitHub Actions 分析任务超时支持 `vars` 配置** — `daily_analysis.yml` 任务超时从 repository variables 读取，无需修改代码即可调整运行超时上限（fixes #1014）。

### 修复

- 📣 **大盘复盘链路接入 `REPORT_LANGUAGE`** — `REPORT_LANGUAGE=en` 时，A 股/合并复盘的 Prompt、章节标题、模板兜底文案与通知包装标题统一输出英文，避免英文正文搭配中文标题的混排问题。
- 📈 **EfinanceFetcher 指数开盘价映射兼容**（fixes #1043）— `get_main_indices()` 的开盘价映射改为兼容 `今开 → 开盘 → open`，修复部分 efinance 版本下指数开盘价被读成缺失值的问题。
- 🤖 **AGENT_MAX_STEPS 语义统一**（fixes #1026）— 在 orchestrator 多 Agent 模式下明确为"各子 Agent 步数上限而非硬覆盖"；TechnicalAgent 等高默认值 Agent 会被封顶，低默认值 Agent 保持原值；用户主动调高（>10）时统一覆盖所有子 Agent。修复了用户设置 12 但 TechnicalAgent 仍以默认 6 步运行并报 "Agent exceeded max steps" 的问题。
- 🛡️ **Specialist（Skill）Agent 失败改为优雅降级** — 技能 Agent 失败不再中断整个分析管线，与 intel/risk 保持相同的降级策略。
- 🔧 **MiniMax-M2.7 连接测试修复** — 修复 LLM 通道连接测试在 MiniMax-M2.7 下返回 "Empty response" 的问题；将 `max_tokens` 上限从 8 提升至 256 以容纳思考过程，并添加 `content_blocks` 格式解析逻辑。
- 📊 **移除 `sentiment_score` 范围约束**（fixes #942）— 移除 `HistoryItem` 与 `ReportSummary` 响应 Schema 中 `sentiment_score` 的 `ge=0/le=100` 约束，历史库中存储的超范围值不再触发 Pydantic ValidationError。
- 🖥️ **WebUI 前端资源缺失时发出明确警告** — `webui_frontend.py` 在 `static/index.html` 存在但 `static/assets/` 缺失时发出 warning，避免 CSS/JS 资源缺失导致页面异常变大却无从排查（fixes #944）。
- 🔗 **分析管线可选服务降级初始化** — `StockAnalysisPipeline` 搜索服务与社交舆情服务任一初始化异常时，记录 warning 并以禁用状态继续运行，避免外部依赖抖动阻塞主分析链路。
- 🖥️ **桌面端版本展示统一读取 `package.json`** — 统一读取 `apps/dsa-desktop/package.json`，移除 preload 中硬编码的 `0.1.0`，设置页展示真实桌面端版本；修复版本号显示错误（fixes #1048）。
- 🐋 **港股名称获取失败修复**（fixes #940）— 修复主数据源字段缺失时无法正确回退到备用字段获取港股名称的问题。
- 🔄 **SSE 任务流断开时 `CancelledError` 正确 re-raise**（fixes #967）— 修复 SSE 流中断时异常被静默吞掉导致故障无日志可查的问题。
- 🔄 **Agent SSE 清理阶段后台任务异常正确上报**（fixes #969）— 流结束时后台执行器异常现在正确记录并上报，避免错误无法感知。
- 🔇 **技能加载异常补充 `logger.warning` 日志**（fixes #970）— 在 `ask.py`、`skills/aggregator.py`、`skills/router.py` 的静默 except 块补充日志，确保技能列表为空时有日志可查。
- 🛠️ **SQLite 写入链路原子化**（fixes #878）— `stock_daily(code,date)` 使用批量原子 upsert；文件型 SQLite 连接默认启用 WAL + `busy_timeout` + 有限写入重试；"新增数"改按本次真正插入窗口计算。
- 💰 **多 Agent / 单 Agent 预算护栏语义统一** — 剩余预算低于最小阈值时主动跳过并降级；已完成阶段可构建降级报告时返回 `success=True` 并携带非空内容，否则返回 `success=False`。
- ⚙️ **GitHub Actions `daily_analysis.yml` 补齐 `REPORT_LANGUAGE` 注入**（fixes #1013）— 修复用户在 Secrets/Variables 中配置 `REPORT_LANGUAGE` 后不生效的问题。
- 📊 **任务状态 API 补齐实时价格字段**（fixes #983）— `GET /api/v1/analysis/status/{task_id}` 从数据库回填已完成任务时补齐 `current_price` / `change_pct`，修复首页报告股票名旁不显示实时价格的问题。
- 📅 **非交易日数据返回最近交易日**（fixes #1009）— 修复非交易日（周末/节假日）筹码分布与板块排行返回倒数第二个交易日数据的问题，现在正常返回最近交易日数据。
- 🔍 **A 股资讯搜索恢复中文优先** — `search_stock_news()` 在首个 provider 主要返回英文资讯时继续尝试后续引擎，并将同批结果中的中文资讯排到前面；非美股查询不再默认沿用 Brave 的 `en/US` 区域语言偏好。
- 📨 **飞书群机器人通知支持签名校验** — 飞书通知现在支持 `FEISHU_WEBHOOK_SECRET` / `FEISHU_WEBHOOK_KEYWORD`；Web 设置与文档明确区分 Webhook 推送模式和 `FEISHU_APP_ID` / `FEISHU_APP_SECRET` 应用模式，降低误配风险。
- ⚡ **LLM 适配层新增 `RateLimitError` 和 `ContextWindowExceeded` 检测** — 识别并处理速率限制与上下文窗口超出错误，提升分析链路在高负载或长文本场景下的健壮性（fixes #1002）。

### 测试

- 🧪 **TushareFetcher 港股相关单元测试** — 新增 `get_chip_distribution` 筹码分布获取与 `_normalize_data` 港股/A 股/ETF 单位处理的单元测试，覆盖港股特殊路径。

### 文档

- 📘 **DEPLOY.md 补充 UI 元素异常变大排查步骤** — 新增重建 Docker 镜像或手动执行 `npm run build` 的排查指南；`deploy-webui-cloud.md` 同步更新。
- 📨 **飞书 Webhook 配置说明补全** — 强调 `FEISHU_WEBHOOK_URL` 是群通知必填项、签名校验须两端同时启用或关闭、`FEISHU_APP_SECRET` 仅用于应用/Stream Bot 模式；`.env.example` 补充内联注释；同步英文指南。
- 🤝 **FAQ 补充 Ollama 连接失败排障条目（Q12c）** — 覆盖服务未启动、URL 配置错误、模型前缀缺失、模型未下载、远程防火墙等 5 个检查点（fixes #854）。
- 🌉 **README 补充长桥数据源使用说明** — 中/英/繁 README 明确长桥"首选 / 兜底 / 未配置不调用"边界；`docs/` 内相对路径链接修复；`LONGBRIDGE_PRINT_QUOTE_PACKAGES` 配置与代码及 `.env.example` 对齐。
- 🐋 **Docker 安装场景版本说明** — 补充最小化文档，明确 Docker 安装场景下应以 Git tag / 镜像 tag 判断版本（fixes #1091）。

## [3.12.0] - 2026-04-01

### 发布亮点

- 📊 **回测页新增"次日验证"视图** — 可按股票与日期范围查看 AI 预测 vs 次日实际涨跌，复用历史分析与 1 日回测结果，快速验证分析准确率。
- 🔧 **LLM 接入体验简化** — 用户侧文案统一收口为"主模型 / 备选模型 / 模型渠道"，不再把 LiteLLM 当作普通用户必学概念，现有配置键保持兼容。
- 🐳 **Docker / WebUI 运行时稳态补强** — 修复系统设置保存后配置不生效、启动早期日志缺失、预构建静态资源复用等问题，降低容器化部署的运维摩擦。
- 🔒 **安全与并发稳定性同步增强** — Discord 入站 Webhook 补齐 Ed25519 验签，修复并发执行时共享状态未加锁、单股推送模式通知并发复用等问题。
- 🖥️ **桌面端与定时任务细节打磨** — Windows 安装器支持自选安装目录，内置定时调度器感知运行中 SCHEDULE_TIME 变更，断点续传改按市场时区判断。

### 新功能

- 📊 **回测页新增"次日验证 / 1 日窗口"视图** — 可按股票代码与分析日期范围查看 AI 预测、次日实际涨跌及筛选区间准确率，复用历史分析与 1 日回测结果实现。
- 🏷️ **Web 设置页新增版本信息卡片** — `apps/dsa-web` 现在会在构建时注入前端包版本与构建时间，系统设置页新增只读"版本信息"区块，展示 `WebUI 版本 / 构建标识 / 构建时间`；当 `package.json` 仍为占位版本 `0.0.0` 时，会自动回退为构建标识，方便 Docker 重建后快速确认当前静态资源是否已经生效。
- 🪟 **Windows 桌面安装器支持自选安装目录** — 安装器改为支持在安装向导中自定义安装目录，安装到非默认盘符后仍沿用现有打包态目录逻辑在安装目录旁读写 `.env`、`data/stock_analysis.db` 和 `logs/desktop.log`，同时保留 `win-unpacked` 免安装分发方式。安装器仅支持当前用户安装、已禁用管理员提权（`allowElevation: false`），并通过 NSIS `.onVerifyInstDir` 阻止选择系统保护目录。

### 改进

- 🔎 **SerpAPI 正文补抓范围收敛** — 自然搜索结果不再逐条同步抓取网页正文；现在仅对极少数高位且摘要明显不足的结果，在更短超时预算内做延迟补抓，并优先复用 SerpAPI 已返回的结构化摘要，降低搜索链路尾延迟与慢站点放大风险。
- 🤖 **LLM 接入体验简化** — 面向用户的 AI 模型接入文案已统一收口为"主模型 / Agent 主模型 / 备选模型 / 模型渠道 / 高级模型路由配置"；Web 设置页、配置元数据、校验提示与中英文文档不再把 LiteLLM 当作普通用户默认必学概念，现有 `LITELLM_*` / `LLM_CHANNELS` 配置键仍保持兼容。

### 修复

- 🚀 **启动早期失败时暴露真实根因** — `python main.py` 现在通过 stderr 暴露真实根因，bootstrap 阶段不再向硬编码 `logs/` 目录写入文件日志，文件日志推迟到 `config.log_dir` 可用后创建，避免健康启动在非预期路径残留日志文件。
- 🐳 **Docker WebUI 运行时优先复用预构建静态资源** — `prepare_webui_frontend_assets()` 现在会先检查镜像内已有的 `static/index.html` 是否可直接复用；当容器运行时不包含 `apps/dsa-web` 源码目录且未安装 `npm` 时，也不会误报"未找到前端项目，无法自动构建"，从而恢复 Docker 部署后的 WebUI 打开能力。
- 🐳 **Docker WebUI 系统设置保存后配置生效** — Docker 场景下 WebUI 保存 `STOCK_LIST`、`SCHEDULE_ENABLED`、`SCHEDULE_TIME`、`SCHEDULE_RUN_IMMEDIATELY`、`RUN_IMMEDIATELY` 后，`Config` 会优先读取持久化 `.env` 中的新值，避免被容器创建时注入的旧环境变量覆盖。
- 📈 **市场复盘 LLM max_tokens 提升** — 市场复盘生成链路将 LLM `max_tokens` 从 `2048` 提升到 `8192`，降低长复盘输出因 `MAX_TOKENS` 提前截断导致内容未完成的概率。
- ⏰ **内置定时调度器感知 SCHEDULE_TIME 运行时变更** — 调度器现在会在运行中感知 WebUI 保存后的 `SCHEDULE_TIME` 变化，并在下一轮检查时重绑 daily job。
- 🪟 **Windows Release 渠道编辑器保留 MiniMax 模型前缀** — 渠道模式下填写 `minimax/<模型名>` 时，后端归一化与 Web 设置页运行时模型列表都会保留该值原样，不再误改写成 `openai/minimax/<模型名>`。
- 🤖 **Discord 入站 Webhook 补齐 Ed25519 验签** — `DiscordPlatform` 现在会基于 `X-Signature-Ed25519`、`X-Signature-Timestamp` 和原始请求体校验 Discord Interaction 签名；缺失签名头、公钥格式非法或签名不匹配时直接拒绝请求，同时对 timestamp 做 ±5 分钟时效窗口校验以防御重放攻击。
- ⚙️ **STOCK_GROUP_N / EMAIL_GROUP_N 配置关系明确化** — 明确与 `STOCK_LIST` 的关系，并在配置校验中对超出 `STOCK_LIST` 的邮件分组给出 warning。
- 🗓️ **断点续传改按市场时区和交易日历判断**（fixes #880）— 股票数据存在性检查不再直接使用服务器自然日，而是按 A 股 / 港股 / 美股各自市场时区解析"最新可复用交易日"。
- 📨 **单股推送模式不再并发复用共享通知实例** — `StockAnalysisPipeline.run()` 现在会保留个股分析并发，但把 `SINGLE_STOCK_NOTIFY=true` 下的即时通知挪到结果收集侧串行发送。
- 🔇 **实时行情降级提示收口为单次告警** — 分析主流程获取股票名称时不再提前触发一次实时行情查询，只有在全部数据源都不可用时才提示已降级为历史收盘价继续分析。
- 🔍 **A 股中文资讯搜索恢复中文优先** — `search_stock_news()` 现在会在首个 provider 主要返回英文资讯时继续尝试后续引擎，并将同批结果中的中文资讯排到前面。
- 🔒 **并发执行时共享状态补齐统一加锁** — 修复并发执行时共享状态缺少统一加锁的问题，避免多线程场景下的数据竞争。

### 测试

- 🧪 **补充设置页版本信息回归测试** — 新增 Web 设置页版本信息渲染断言，并覆盖占位版本 `0.0.0` 自动回退为构建标识的逻辑。
- 🧪 **UI 治理与关键路径回归补强** — 补充 `SidebarNav`、`ChatPage`、`BacktestPage` 等组件测试，并新增 UI governance 守卫，持续防止交互元素重新引入原生 `title` 属性或旧 `input-terminal` 样式回流。同步更新 smoke / markdown drawer 相关验证，覆盖主题升级后的关键主链路。

## [3.11.0] - 2026-03-27

### 发布亮点

- 🎨 **Web 工作台完成一轮 UI 统一与双主题升级** — 首页、问股、回测、持仓和设置页进一步收口到统一设计 token、输入表面和状态表达；新增完整浅色主题，并支持浅色 / 深色一键切换与持久化保存。
- 🤖 **Bot / Agent 能力重新补回主分支** — 恢复 `/history`、`/strategies`、`/research` 等命令，`/ask` 继续支持多股对比与组合视角；Deep Research、事件监控与 schedule 轮询链路重新接回主线能力。
- 🔒 **安全性与运行稳态同步补强** — 修复 `X-Forwarded-For` 限流绕过风险，恢复 LiteLLM 官方 PyPI 安装路径，Tushare 初始化不再依赖本地 SDK，降低 Docker、桌面打包和环境重建时的脆弱点。
- 🖥️ **日常使用细节继续打磨** — 修复首页港股自动补全提交、登录页首屏主题闪烁、历史长股票名重叠，以及 Telegram Markdown 解析失败时整条通知发送中断等问题。

### 新功能

- 🎨 **全新浅色主题与双主题切换上线** — Web 工作台新增完整浅色主题，并支持在侧边栏中一键切换浅色 / 深色模式；主题选择会持久化保存，刷新页面后仍保持当前偏好。此次升级不是局部配色微调，而是对卡片层级、边界对比、输入表面、状态提示和页面背景做了一整套 light theme 重绘。
- 🤖 **补回主分支缺失的 Agent / Bot 能力** — `#648` / `#649` 已重新补回 `main`：Bot 恢复 `/history`、`/strategies`、`/research`，`/ask` 保留多股对比与组合视角；Deep Research 与 Event Monitor 的配置重新在 Web 设置页可见并可编辑，schedule 模式也重新接入事件告警轮询。

### 改进

- 🖥️ **核心页面统一到同一套工作台视觉语言** — `Home / Chat / Backtest / Portfolio / Settings` 进一步收口到共享设计 token、`input-surface` 输入体系、空态/错误态表达和抽屉遮罩语义，减少页面之间的视觉割裂与局部私有样式漂移。
- 💬 **问股交互可达性与反馈增强** — 问股页补强了会话导出、通知发送、消息复制、历史删除与追问上下文提示；AI 回复操作不再过度依赖 hover，触屏设备和小屏场景下也能直接触达关键按钮。
- 📊 **回测与持仓页表面和状态表达继续标准化** — 回测页筛选控件、布尔状态、结果表格与汇总卡片统一到共享输入/状态原语；持仓页的导入反馈、汇率刷新提示、空态与警示信息进一步归口到共享组件，减少页面级重复实现。
- 🧭 **导航与页面壳层协同优化** — 侧边栏主题切换、问股完成角标、移动端抽屉遮罩和主内容滚动契约进一步统一，首页、问股和回测在桌面端与移动端的切页体验更稳定。

### 测试

- 🧪 **UI 治理与关键路径回归补强** — 补充 `SidebarNav`、`ChatPage`、`BacktestPage` 等组件测试，并新增 UI governance 守卫，持续防止交互元素重新引入原生 `title` 属性或旧 `input-terminal` 样式回流。同步更新 smoke / markdown drawer 相关验证，覆盖主题升级后的关键主链路。

### 修复

- 🌗 **Web 首屏默认主题预设为深色** — `apps/dsa-web/index.html` 现在会在 React 挂载前读取本地保存的主题偏好；若没有已保存值，则立即给 `<html>` 预设 `dark` 并同步 `color-scheme`，避免首页和登录页首屏先闪出浅色主题。
- 🔐 **登录页独立主题层收口** — 登录页输入框、标签、切换按钮和按钮文案现在使用独立的 `--login-*` 视觉 token，不再继承全局浅/深主题文字色；即使浏览器缓存了浅色主题，登录页仍保持稳定的深色视觉与青色密码输入表现，避免密码圆点和文案落成黑色。
- 🖥️ **首页港股代码输入修复** — Web 首页分析输入框现在可正确接受港股代码与自动完成选中的港股项，补齐 `00700.HK` / `HK00700` 等格式识别，避免提交时误报“请输入有效的股票代码或股票名称”。

- 🔒 **认证限流 X-Forwarded-For 取值修复（CWE-345）**（#841 / #842）— `get_client_ip()` 从取 `X-Forwarded-For` 最左值改为最右值，防止攻击者通过伪造首部旋转限流桶绕过暴力破解保护；仅影响 `TRUST_X_FORWARDED_FOR=true` 且单层可信反向代理的部署场景，多级代理环境需按部署文档评估配置。
- 📦 **恢复 LiteLLM 官方 PyPI 安装并锁定安全上限** — `requirements.txt` 重新使用 `pip install litellm` 的官方 PyPI 安装路径，并在保留历史最低要求 `>=1.80.10` 的同时增加 `<1.82.7` 的安全上限，避免误装已被移除的 `1.82.7` / `1.82.8` 风险版本；Windows 桌面打包脚本也同步回退到标准 `pip install -r requirements.txt` 链路，减少特殊下载分支带来的维护成本。
- 📨 **Telegram Markdown 解析失败回退纯文本**（fixes #850）— `src/notification_sender/telegram_sender.py` 现在会在 Telegram 返回 `HTTP 400` 且包含 `can't parse entities` / Markdown 解析错误时，自动去掉 `parse_mode` 后重试纯文本发送，避免 `*ST` 等正文内容直接导致整条通知失败。
- 🔢 **A 股同码实时行情保留交易所提示**（fixes #852）— `DataFetcherManager` 与 `TushareFetcher` 现在会保留 `SZ000001` / `000001.SZ` 这类显式沪深提示，旧版 Tushare 实时行情降级分支不再把深市 `000001` 误判成 `sh000001` 上证指数。
- 🎯 **多 Agent 次优买点不再盲目复制理想买点**（fixes #851）— 当多智能体结果缺少独立 `secondary_buy` 时，仪表盘现在优先展示 `N/A` 而不是把 fallback 值硬拷贝成与 `ideal_buy` 完全相同，减少误导性的双买点展示。
- 🧩 **Tushare 初始化不再强依赖本地 SDK 包** — `TushareFetcher` 现在直接使用内置 HTTP client 访问 Tushare Pro，不再在启动阶段先 `import tushare` 才能初始化；修复了 Docker、桌面打包或环境重建后因缺少 `tushare` 包而提前报 `No module named 'tushare'` 的问题，并补充对应回归测试。
- ⚙️ **`daily_analysis` 工作流补齐 `DEEPSEEK_API_KEY` 映射** — GitHub Actions 每日分析工作流现在会正确透传 `DEEPSEEK_API_KEY`，避免云端任务配置了密钥却在运行时拿不到对应环境变量。
- 🖥️ **历史列表过长股票名称截断与悬停展示**（fixes #815）— 历史列表中过长的股票名称, 现在会按字符类型自动截断（英文15/中文8/混合10字符），默认显示截断结果，悬停时展示完整名称；解决 1920x1080 分辨率下股票名称与右侧状态标签文字重叠的问题。新增 `stockName.ts` 工具函数并补充对应测试。

### 文档

- 🧾 **README 捐赠入口更新为小红书二维码** — README 及中英文说明中的赞助入口更新为小红书二维码素材，保持展示口径一致。

## [3.10.1] - 2026-03-24

### 新功能

- 🔔 **Web 端分析推送通知开关**（#808）— 首页分析按钮旁新增「推送通知」复选框，默认勾选；取消勾选时本次分析不发送 Telegram/企业微信等推送。API `POST /api/v1/analysis/analyze` 新增 `notify` 字段（`bool`，默认 `true`），不传时行为与修改前一致，Bot 和定时任务不受影响。

### 改进

- 🖥️ **问股 / 回测页面布局与壳层协同优化** — 统一 Chat / Backtest 页面容器、共享 UI 状态和跟随问答交互路径，移除部分硬编码高度限制，让导航框架内的填充与滚动行为更连贯。
- 🎨 **全局视觉与共享组件继续收敛** — Light theme 引入动态 HSL 阴影体系，统一侧边栏激活态、告警组件对比度和聊天气泡样式，并把部分零散内联样式收口为语义化 CSS 变量，提升一致性与可维护性。

### 修复

- 🖼️ **系统设置智能导入文件选择恢复** — 修复了“系统设置 > 基础设置 > 智能导入”模块中 “选择图片 / 选择文件” 两个按钮点击无响应的问题。
- 🖥️ **移动端滚动与交互层级修复** — 解决主题切换菜单在移动端被主内容遮挡的 z-index 冲突，并恢复首页长报告场景下的正常纵向滚动，不影响其他页面现有滚动行为。
- 🧾 **Markdown 纯文本复制清洗增强** — 改进纯文本导出算法，复制分析报告时会更稳定地清除表格分隔符等 Markdown 痕迹，提升分享和归档内容的纯净度。
- 🧠 **Trading philosophy injection 覆盖 legacy + Agent 全链路**（#810）— `GeminiAnalyzer`、单 Agent 模式和 skill-aware Prompt 现在共享同一套策略注入状态；只有隐式回落到内置默认 `bull_trend` 时才保留旧的趋势型提示，显式策略选择或自定义默认 skill 不再被偷偷叠加 `MA5>MA10>MA20` 多头基线。
- 🛠️ **后端 CI 依赖安装链路稳态化**（#835）— 拆分 backend gate 阶段、为依赖安装增加重试，并把 CI 用的 `litellm` 安装来源调整为更稳定的 GitHub 源，降低依赖解析抖动导致的 backend gate 偶发失败。
- 🪟 **Windows 桌面发版构建恢复 LiteLLM 安装兼容性** — `scripts/build-backend.ps1` 现在会先过滤 `requirements.txt` 中的 LiteLLM GitHub 源包，再下载对应 tag 的 zipball 到本地移除上游可选 `enterprise/` 目录后安装，绕过 Windows runner 上 Poetry 构建 wheel 时把目录误当文件打包导致的失败；同时补上 `pip install` 退出码检查，避免依赖安装失败后只在后续 `python-multipart` 校验阶段才暴露成次生报错。

### 测试

- 🧪 **问股 / 回测 / 智能导入回归覆盖补齐** — 同步更新 E2E 冒烟期望，补充 `DashboardStateBlock`、Chat 页、智能导入文件选择与相关交互回归断言，确保近期 UI 调整后的关键路径仍可稳定通过。

## [3.10.0] - 2026-03-24

### 发布亮点

- 🔎 **自动补全与索引工具扩展到三市场** — 补全索引生成链路现在同时覆盖 A 股、港股、美股，配套新增 Tushare 股票列表抓取工具与更完整的静态索引数据，让首页搜索入口从“能用”走向“更全、更稳”。
- 🖥️ **Dashboard 与报告查看体验继续收口** — 首页 Dashboard 面板、状态边界、字体层级和完整报告表格密度完成一轮统一；报告详情也补齐了 Markdown/纯文本复制与更可靠的按钮交互，减少历史报告查看与分享时的摩擦。
- 🤖 **Agent skill 与市场语义边界更清晰** — skill bundle、默认策略、回测汇总语义和兼容接口进一步收敛；同时分析 Prompt 不再默认写死 A 股上下文，美股和港股分析也能按各自市场规则生成更贴切的内容。
- ⏰ **定时与桌面配置能力更贴近真实使用场景** — 桌面端支持 `.env` 导入导出；`python main.py --schedule --stocks ...` 也不再把启动时股票快照错误带入后续计划执行，定时任务会跟随最新保存的 `STOCK_LIST`。
### 新功能

- 💾 **桌面端 `.env` 备份/恢复入口**（#754）— 桌面模式下的系统设置页新增 `导出 .env` / `导入 .env` 按钮，可直接备份当前已保存配置，或把备份文件中的键值合并恢复到当前桌面端 `.env`；导入沿用现有 `config_version` 冲突保护与运行时重载链路，不改变现有桌面端便携模式路径。
- 📊 **Tushare 股票列表获取工具** — 新增 `scripts/fetch_tushare_stock_list.py`，支持从 Tushare Pro 获取 A股、港股、美股列表信息并保存为 CSV，配有分页读取、智能限流、错误处理和进度提示；新增对应使用文档 `docs/TUSHARE_STOCK_LIST_GUIDE.md`。
- 🔎 **索引生成脚本多市场支持** — `generate_index_from_csv.py` 重构为支持 Tushare 和 AkShare 双数据源，同时覆盖 A股、港股、美股三个市场；新增按市场分类的别名映射（A股、港股常见别名，美股常用股票英文缩写）；添加 `--source` 参数切换数据源、`--test` 参数验证模式；严格过滤美股 DUMMY 记录。
- 🔎 **索引生成脚本增强** — `generate_stock_index.py` 新增 `--test`/`-t` 测试模式和 `--verbose`/`-v` 详细输出模式，添加市场分布统计，优化 JSON 输出格式。
- 📋 **首页完整报告支持双模式复制** — 历史报告详情头部新增“复制 Markdown 源码”和“复制纯文本”工具按钮；前者保留原始 Markdown 结构，后者去除常见 Markdown 格式符号，方便分享、归档和跨报告比对。复制按钮文案会跟随 `REPORT_LANGUAGE` 保持中英文一致，避免英文报告页出现中文固定文案。
- 🧩 **个股分析页补齐关联板块展示**（#669）— A 股分析写路径现在会把 `belong_boards` 一次性写入 `fundamental_context` / `fundamental_snapshot`，结构化报告详情同步新增 `belong_boards` 与 `sector_rankings` 字段，Web 个股分析页首屏可直接展示所属板块及其是否命中当日板块涨跌榜；无数据时保持 fail-open 隐藏，不影响现有分析主流程。

### 改进

- 🖥️ **Dashboard 面板统一化（PR7-2）** — 新增 `DashboardPanelHeader` 和 `DashboardStateBlock` 作为历史、报告、资讯、任务和透明度等面板的通用组件；统一了各面板标题层级、加载/空态/错误态和 CSS 变量 token。
- 🖥️ **HomePage 状态边界收口（PR7-2）** — 引入 `useHomeDashboardState` hook，集中 `stockPoolStore` 状态选取逻辑，移除 `HomePage` 中重复的本地状态派生和回调定义。
- 🧭 **Agent skill 统一到单一配置语义** — Multi-Agent runtime、API、Web chat 和配置元数据统一围绕 `skill` 概念收敛；`/api/v1/agent/skills` 成为主发现入口，`AGENT_SKILL_*` 成为主配置面，内置 skill 元数据也开始声明默认启用、排序优先级、market regime tag 等信息，减少默认策略散落在代码里的隐式耦合。
- 🔎 **自动补全索引数据更新** — 重新生成 `stocks.index.json`，涵盖 A股、港股、美股三个市场，提升自动补全覆盖率。
- 🧾 **Dashboard 字体与完整报告表格密度微调** — 收敛首页侧栏、空状态、历史操作区的字体层级，并将完整 Markdown 报告表格 `th/td` 的内边距调整到更紧凑的 4-6px 区间，让信息密度与现有 Dashboard 视觉节奏更一致。

### 修复

- ⏰ **定时模式不再锁定启动时 CLI 股票快照** — `python main.py --schedule --stocks ...` 现在不会让后续计划执行沿用启动时的旧股票列表；定时任务每次触发前都会重新读取最新保存的 `STOCK_LIST`，确保 WebUI 或 `.env` 更新后的自选股配置能参与后续推送。
- 🌍 **LLM Prompt 按股票市场动态注入上下文** — 分析链路不再把市场规则写死成 A 股；系统 Prompt 会根据股票代码识别 A 股、港股或美股，并注入对应的角色描述与交易规则提示，减少跨市场分析出现口径错位或结论失真的问题。
- 🔎 **美股自动补全复用 ticker 去重** — `generate_index_from_csv.py` 在导入 Tushare `us_basic` CSV 时会先按 `ts_code` 折叠复用的美股 ticker，优先保留更可能仍在使用的记录，避免 `stocks.index.json` 出现重复 `canonicalCode` 后让 Web 自动补全展示历史名称或提交歧义代码。
- 🧾 **Web 报告详情复制交互稳定性修复**（#749）— `ReportDetails` 中“原始分析结果 / 分析快照”的复制按钮补齐可点击层级，避免被下方 JSON 内容覆盖；两个面板的复制提示也改为各自独立，不再出现复制一个后两个按钮同时显示“已复制”的误导反馈。
- 📊 **Agent skill 回测与兼容接口语义收敛** — `get_skill_backtest_summary` 现在要求显式传入 `skill_id`，缺失时返回明确校验提示；仓库尚未持久化真实 skill 级汇总时会返回明确的 unsupported/info 响应，并保留 `normalized` 与 `*_pct` 兼容字段，避免沿用 overall 指标误导 Agent 或用户。
- 🔧 **Skill 默认选择与兼容层行为加固** — `allowed-tools` 会继续仅作为 `SKILL.md` bundle 元数据保留，不再泄露到运行时工具选择；`/api/v1/agent/strategies` 恢复旧 payload 形状；显式传入 `skills: []` 时会清空陈旧上下文；当用户明确选择策略 skill 时不再偷偷叠加默认 bull-trend，而在 `AGENT_SKILLS` 为空时则统一只回落到单一主默认 skill。

### 测试

- 🧪 **Dashboard 组件测试覆盖率扩展（PR7-2）** — 新增 `ReportNews` 和 `TaskPanel` 测试；对 `HistoryList`、`ReportDetails`、`HomePage`、`useDashboardLifecycle` 和 `stockPoolStore` 增强了断言覆盖，包括删除回退、移动端抽屉和任务生命周期等场景。
- 🧪 **多市场索引生成测试补齐** — 新增 `tests/test_generate_index_from_csv.py`，覆盖 Tushare/AkShare 双数据源解析、多市场判断、美股 DUMMY 过滤与重复 ticker 去重等核心路径。
- 🧪 **关联板块写入与 API 契约回归** — 新增 `tests/test_pipeline_related_boards.py`，并补充分析历史与分析接口契约测试，确保 `belong_boards` / `sector_rankings` 只做增量扩展且保持 fail-open。
- 🧪 **定时模式股票列表语义回归测试** — 新增 `tests/test_main_schedule_mode.py`，覆盖定时模式忽略启动时 `--stocks` 快照、单次运行仍保留 CLI 股票覆盖的边界场景。

### 文档

- 📘 **新增 Tushare 股票列表工具文档** — 新增 `docs/TUSHARE_STOCK_LIST_GUIDE.md`，说明股票列表抓取工具的使用方法、数据格式和常见问题。
- 🌍 **补齐定时模式与关联板块的双语说明** — `docs/full-guide.md` / `docs/full-guide_EN.md` 现在明确说明 scheduled mode 会在每次执行前重新读取 `STOCK_LIST`，并同步补充个股关联板块展示能力说明，减少配置预期偏差。
- 🧭 **调整 Agent 术语兼容文案** — README、双语文档、设置页与问股界面继续以“策略”作为用户入口主称呼，同时补充 `skill` 作为内部统一命名，降低迁移期理解成本。

## [3.9.0] - 2026-03-20

### 发布亮点

- 🤖 **模型链路与报告语言更灵活** — Agent 现在可以通过 `AGENT_LITELLM_MODEL` 独立选择模型链路，普通分析与 Agent 报告也可通过 `REPORT_LANGUAGE=zh|en` 输出统一语言，减少“英文内容 + 中文壳子”这类混排问题，并允许团队分别权衡主分析与 Agent 的成本、速度和能力。
- 🔎 **首页分析体验完成一轮闭环优化** — 首页新增 A 股自动补全，支持代码、中文名、拼音和别名检索；同时 Dashboard 状态收口到统一 store，历史、报告、新闻与 Markdown 抽屉的交互更稳定，“Ask AI” 追问也会优先携带当前报告上下文。
- 💬 **通知与检索能力继续外扩** — 新增 Slack 一等通知渠道；SearXNG 在未配置自建实例时可以自动发现公共实例并按受控轮询降级；Tavily 时效新闻链路修复后，严格时效过滤不再错误丢光有效结果。
- 💼 **持仓与市场复盘链路更稳** — A 股 market review 可选接入 TickFlow 强化指数与涨跌统计；持仓账本写入改为串行化以缩小并发超卖窗口；汇率刷新入口和禁用态提示也更加清晰，减少用户误判。

### 新功能

- 🔎 **Web 股票自动补全 MVP** — 首页分析输入框新增本地索引驱动的自动补全，支持股票代码、中文名、拼音和别名匹配；选中候选后会提交 canonical code，并透传 `stock_name`、`original_query`、`selection_source` 到分析请求、任务状态和 SSE 事件；索引加载失败时自动退回旧输入模式，不阻断原有提交流程。同步补充了静态索引加载器、索引生成脚本和前后端契约测试。分阶段进行开发，第一阶段仅支持 A 股。
- 💬 **Slack 一等通知渠道** — 新增 Slack 原生通知支持，同时支持 Bot Token 和 Incoming Webhook 两种接入方式；同时配置时优先使用 Bot API，确保文本与图片发送到同一频道；Bot Token 模式支持图片上传（raw body POST，不使用 multipart）；新增 `SLACK_BOT_TOKEN`、`SLACK_CHANNEL_ID`、`SLACK_WEBHOOK_URL` 配置项，GitHub Actions 工作流同步补齐对应 Secrets 传递。
- 🌍 **报告输出语言可配置**（Issue #758）— 新增 `REPORT_LANGUAGE=zh|en`，默认 `zh`；语言设置会同步注入普通分析与 Agent Prompt，并覆盖 Markdown/Jinja 模板、通知 fallback、历史/API `report_language` 元数据及 Web 报告页固定文案，避免“英文内容 + 中文壳子”的混合输出。
- 🚀 **Agent 与普通分析模型解耦**（Issue #692）— 新增 `AGENT_LITELLM_MODEL`（留空继承 `LITELLM_MODEL`，无前缀按 `openai/<model>` 归一）；Agent 执行链路与 `/api/v1/agent/models` 的 `is_primary/is_fallback` 标记改为基于 Agent 实际模型链路；系统配置与启动期校验补齐 `AGENT_LITELLM_MODEL` 的 `unknown_model/missing_runtime_source` 检查；Web 设置页新增 Agent 主模型选择并与渠道模式运行时配置同步。
- 🔎 **SearXNG 公共实例自动发现与受控轮询**（#752）— 新增 `SEARXNG_PUBLIC_INSTANCES_ENABLED`，在未配置 `SEARXNG_BASE_URLS` 时默认从 `searx.space` 拉取公共实例列表，并按受控轮询顺序选择实例；同次请求内遇到超时、连接错误、HTTP 非 200 或无效 JSON 会自动切换到下一个实例。已配置自建实例的用户保持原有优先级与语义不变；`daily_analysis` GitHub Actions 工作流也已支持显式透传该开关并在启动日志中展示当前状态。
- 📈 **TickFlow market review enhancement** (#632) — 新增可选 `TICKFLOW_API_KEY`；配置后，A 股大盘复盘的主要指数行情优先尝试 TickFlow；若当前 TickFlow 套餐支持标的池查询，市场涨跌统计也会优先尝试 TickFlow。失败或权限不足时立即回退到现有 `AkShare / Tushare / efinance` 链路；板块涨跌榜回退顺序保持不变。接入层同时适配了真实 SDK 契约：主指数查询按单次请求上限分批拉取，并将 TickFlow 返回的比例型 `change_pct` / `amplitude` 统一转换为项目内部的百分比口径。

### 改进

- **Dashboard state slice and workspace closure** — moved Home / Dashboard state into `stockPoolStore`, consolidated history selection, report loading, task syncing, polling refresh, and markdown drawer handling under a single state slice.
- **Dashboard panel standardization** — kept the current dashboard layout contract stable while unifying history, report, news, and markdown presentation with shared tokens, standardized states, and bounded in-panel scrolling for the history list.
- **Dashboard-to-chat follow-up bridge** — routed “Ask AI” follow-ups through report-context hydration instead of direct cross-page state coupling, while keeping chat sends usable when enriched history context is still loading.
- 💼 **持仓账本并发写入串行化**（#742）— 持仓源事件写入/删除现在会在 SQLite 下先获取串行化写锁，减少并发卖出把超售流水写入账本的窗口；直接持仓写接口在锁竞争时返回 `409 portfolio_busy`，CSV 导入保持逐条提交并把 busy 计入 `failed_count`。
- 💱 **持仓页汇率手动刷新入口补齐**（#748）— Web `/portfolio` 页面现在会在“汇率状态”卡片中展示“刷新汇率”按钮，直接调用现有 `POST /api/v1/portfolio/fx/refresh` 接口；刷新后会仅重载快照与风险数据，并以内联摘要反馈“已更新 / 仍 stale / 刷新失败”的结果，减少用户对 `fxStale` 长时间停留的误解。

### 修复

- 🔎 **Web 自动补全 Enter 提交语义修正** — 股票自动补全在搜索命中候选时不再默认高亮第一项；候选列表展开但用户尚未用方向键或鼠标明确选中时，按 Enter 会继续提交原始输入，避免手动输入被第一条候选静默覆盖。
- 🌍 **补齐 `REPORT_LANGUAGE` 启动解析与历史展示本地化边界** — `Config` 在启动时继续遵循“真实环境变量优先、`.env` 兜底”的既有语义，并在两者冲突时输出显式告警，减少 `REPORT_LANGUAGE` 来源不清带来的误判；同时 `/api/v1/history/{id}` 英文详情响应会同步本地化 `sentiment_label`，历史 Markdown 也会正确识别英文 `bias_status` 的风险等级 emoji，避免出现 `乐观` 或 `🚨Safe` 这类中英混排/误报展示。
- 📰 **Tavily 时效新闻检索发布时间映射修复**（#782）— Tavily 在股票新闻和严格时效的情报维度中现在会显式使用 `topic="news"`，并兼容 `published_date` / `publishedDate` 两种发布时间字段；修复了 Tavily 明明返回结果却在后续硬过滤阶段被全部记为 `drop_unknown` 丢弃的问题，同时将机构分析、业绩预期、行业分析等分析型维度恢复为宽源搜索，不再被统一压缩成新闻模式。
- 💱 **持仓页汇率刷新禁用语义修正**（#772）— 当 `PORTFOLIO_FX_UPDATE_ENABLED=false` 时，`POST /api/v1/portfolio/fx/refresh` 现在会返回显式 `refresh_enabled=false` 与 `disabled_reason`，Web `/portfolio` 页面会明确提示“汇率在线刷新已被禁用”，不再误报“当前范围无可刷新的汇率对”。
- 🤖 **Agent timeout and config hardening** — `AGENT_ORCHESTRATOR_TIMEOUT_S` now also protects the legacy single-agent ReAct loop, parallel tool batches stop waiting once the remaining budget is exhausted, and invalid numeric `.env` values fall back to safe defaults with warnings instead of crashing startup.
- 🌐 **CORS wildcard + credentials compatibility** — `CORS_ALLOW_ALL=true` no longer combines `allow_origins=["*"]` with credentialed requests, avoiding browser-side cross-origin failures in demo/development setups.
- 🧭 **Unavailable Agent settings hidden from Web UI** — Deep Research / Event Monitor controls are now treated as compatibility-only metadata in the current branch and are removed from the Settings page to avoid exposing non-functional toggles.

### 文档

- 新增 Ollama 本地模型配置说明，同步更新 `README.md` 与 `docs/README_EN.md`（Fixes #690）
- 完善 Ollama 配置说明：`docs/full-guide.md` / `docs/full-guide_EN.md` 环境变量表与 Note 补充 `OLLAMA_API_BASE`，避免英文用户误以为 Ollama 不能作为独立配置入口；合并重复的 `OLLAMA_API_BASE` 条目为单一条目
- 明确文档同步治理边界：补充 `README.md`、专题文档、双语文档与交付说明之间的默认同步规则，减少后续文档漂移

## [3.8.0] - 2026-03-17

### 发布亮点

- 🎨 **Web 界面完成一轮骨架升级** — 新的 App Shell、侧边导航、主题能力、登录与系统设置流程已经串成统一体验，桌面端加载背景也完成对齐。
- 📈 **分析上下文继续补强** — 美股新增社交舆情情报，A 股补齐财报与分红结构化上下文，Tushare 新接入筹码分布和行业板块涨跌数据。
- 🔒 **运行稳定性与配置兼容性提升** — 退出登录会立即让旧会话失效，定时启动兼容旧配置，运行中的 `MAX_WORKERS` 调整和新闻时效窗口反馈更清晰。
- 💼 **持仓纠错链路更完整** — 超售会被前置拦截，错误交易/资金流水/公司行为可以直接删除回滚，便于修复脏数据。

### 新功能

- 📱 **美股社交舆情情报** — 新增 Reddit / X / Polymarket 社交媒体情绪数据源，为美股分析提供实时社交热度、情绪评分和提及量等补充指标；完全可选，仅在配置 `SOCIAL_SENTIMENT_API_KEY` 后对美股生效。
- 📊 **A 股财报与分红结构化增强**（Issue #710）— `fundamental_context.earnings.data` 新增 `financial_report` 与 `dividend` 字段；分红统一按“仅现金分红、税前口径”计算，并补充 `ttm_cash_dividend_per_share` 与 `ttm_dividend_yield_pct`；分析/历史 API 的 `details` 追加 `financial_report`、`dividend_metrics` 可选字段，保持 fail-open 与向后兼容。
- 🔍 **接入 Tushare 筹码与行业板块接口** — 新增筹码分布、行业板块涨跌数据获取能力，并统一纳入配置化数据源优先级；默认按上海时间区分盘中/盘后交易日取数，优先使用 Tushare 同花顺接口，必要时降级到东财。
- 🧱 **Web UI 基础骨架升级** — 重建共享设计令牌与通用组件，新增 App Shell、Theme Provider、侧边导航，并同步调整 Electron 加载背景，为 Web / Desktop 的统一体验打底。
- 🔐 **登录与系统设置流程重做** — 重构 Login、Settings 与 Auth 管理流程，补上显式的认证 setup-state 处理，并让 Web 端与运行时认证配置 API 行为对齐。
- 🧪 **前端回归与冒烟覆盖补强** — 新增并扩展登录、首页、聊天、移动端 Shell、设置页、回测入口等关键路径的组件测试与 Playwright smoke coverage。

### 变更

- 🧭 **页面接入新 Shell 布局契约** — Home、Chat、Settings、Backtest 已统一接入新的页面容器、抽屉和滚动约定，降低 UI 迁移期间的页面行为不一致。
- 💾 **设置页状态同步更稳** — 优化草稿保留、直接保存同步与冲突处理，减少模块级保存后前后端配置状态不一致的问题。
- 🎭 **登录页视觉基线回归** — 登录页恢复到既有 `006` 分支的视觉基线，同时保留新的认证状态逻辑和统一表单交互模型。
- 🏛️ **AI 协作治理资产加固** — 收敛并加强 `AGENTS.md`、`CLAUDE.md`、Copilot 指令和校验脚本的一致性约束，降低治理资产长期漂移风险。

### Added

- **Web UI foundation refresh** — rebuilt shared design tokens and common primitives, introduced the app shell, theme provider, sidebar navigation, and Electron loading background alignment for the upgraded desktop/web experience
- **Settings and auth workflow overhaul** — rebuilt the Login, Settings, and Auth management flows, added explicit auth setup-state handling, and aligned the Web UI with the runtime auth configuration APIs
- **UI regression coverage and smoke checks** — expanded targeted frontend tests and added Playwright smoke coverage for login, home, chat, mobile shell, settings, and backtest entry flows

### Changed

- **Shell-driven page integration** — aligned Home, Chat, Settings, and Backtest with the new shell layout contract so routing, drawer behavior, and page-level scrolling are consistent during the UI migration
- **Settings state consistency** — refined draft preservation, direct-save synchronization, and conflict handling so module-level saves no longer leave the page out of sync with backend config state
- **Login visual baseline** — restored the login page visual treatment to the established `006` branch baseline while keeping the newer auth-state logic and unified form interaction model

### 修复

- ⏰ **定时启动立即执行兼容旧配置**（Issue #726）— `SCHEDULE_RUN_IMMEDIATELY` 未设置时会回退读取 `RUN_IMMEDIATELY`，修复升级后旧 `.env` 在定时模式下的兼容性问题；同时澄清 `.env.example` / README 中两个配置项的适用范围，并注明 Outlook / Exchange 强制 OAuth2 暂不支持。
- 🧵 **运行期 `MAX_WORKERS` 配置生效与可解释性增强**（#633）— 修复异步分析队列未按 `MAX_WORKERS` 同步的问题；新增任务队列并发 in-place 同步机制（空闲即时生效、繁忙延后），并在设置保存反馈与运行日志中明确输出 `profile/max/effective`，减少“参数未生效”误解。
- 🔐 **退出登录立即失效现有会话** — `POST /api/v1/auth/logout` 现在会轮换 session secret，避免旧 cookie 在退出后仍可继续访问受保护接口；同浏览器标签页和并发页面会被同步登出。认证开启时，该接口也不再属于匿名白名单，未登录请求会返回 `401`，避免匿名请求触发全局 session 失效。
- 🧮 **Tushare 板块/筹码调用限流与跨日缓存修复** — 新增的 `trade_cal`、行业板块排行、筹码分布链路统一接入 `_check_rate_limit()`；交易日历缓存改为按自然日刷新，避免服务跨天运行后继续沿用旧交易日判断取数日期。
- 💼 **持仓超售拦截与错误流水恢复**（#718）— `POST /api/v1/portfolio/trades` 现在会在写入前校验可卖数量，超售返回 `409 portfolio_oversell`；持仓页新增交易 / 资金流水 / 公司行为删除能力，删除后会同步失效仓位缓存与未来快照，便于从错误流水中直接恢复。
- 📧 **邮件中文发件人名编码**（#708）— 邮件通知现在会对包含中文的 `EMAIL_SENDER_NAME` 自动做 RFC 2047 编码，并在异常路径补充 SMTP 连接清理，修复 GitHub Actions / QQ SMTP 下 `'ascii' codec can't encode characters` 导致的发送失败。
- 🐛 **港股 Agent 实时行情去重与快速路由** — 统一 `HK01810` / `1810.HK` / `01810` 等港股代码归一规则；港股实时行情改为直接走单次 `akshare_hk` 路径，避免按 A 股 source priority 重复触发同一失败接口；Agent 运行期对显式 `retriable=false` 的工具失败增加短路缓存，减少同轮分析中的重复失败调用。
- 📰 **新闻时效硬过滤与策略分窗**（#697）— 新增 `NEWS_STRATEGY_PROFILE`（`ultra_short/short/medium/long`）并与 `NEWS_MAX_AGE_DAYS` 统一计算有效窗口；搜索结果在返回后执行发布时间硬过滤（时间未知剔除、超窗剔除、未来仅容忍 1 天），并在历史 fallback 链路追加相同约束，避免旧闻再次进入“最新动态/风险警报”。

### 文档

- ☁️ **新增云服务器 Web 界面部署与访问教程**（Fixes #686）— 补充从云端部署到外部访问的落地说明，降低远程自托管门槛。
- 🌍 **补齐英文文档索引与协作文档** — 新增英文文档索引、贡献指南、Bot 命令文档，并补充中英双语 issue / PR 模板，方便中英文协作与外部贡献者理解项目入口。
- 🏷️ **本地化 README 补充 Trendshift badge** — 在多语言 README 中同步补上新版能力入口标识，减少中英文说明面不一致。

## [3.7.0] - 2026-03-15

### 新功能

- 💼 **持仓管理 P0 全功能上线**（#677，对应 Issue #627）
  - **核心账本与快照闭环**：新增账户、交易、现金流水、企业行为、持仓缓存、每日快照等核心数据模型与 API 端点；支持 FIFO / AVG 双成本法回放；同日事件顺序固定为 `现金 → 企业行为 → 交易`；持仓快照写入采用原子事务。
  - **券商 CSV 导入**：支持华泰 / 中信 / 招商首批适配，含列名别名兼容；两阶段接口（解析预览 + 确认提交）；`trade_uid` 优先、key-field hash 兜底的幂等去重；前导零股票代码完整保留。
  - **组合风险报告**：集中度风险（Top Positions + A 股板块口径）、历史回撤监控（支持回填缺失快照）、止损接近预警；多币种统一换算 CNY 口径；汲取失败时回退最近成功汇率并标记 stale。
  - **Web 持仓页**（`/portfolio`）：组合总览、持仓明细、集中度饼图、风险摘要、全组合 / 单账户切换；手工录入交易 / 资金流水 / 企业行为；内嵌账户创建入口；CSV 解析 + 提交闭环与券商选择器。
  - **Agent 持仓工具**：新增 `get_portfolio_snapshot` 数据工具，默认紧凑摘要，可选持仓明细与风险数据。
  - **事件查询 API**：新增 `GET /portfolio/trades`、`GET /portfolio/cash-ledger`、`GET /portfolio/corporate-actions`，支持日期过滤与分页。
  - **可扩展 Parser Registry**：应用级共享注册，支持运行时注册新券商；新增 `GET /portfolio/imports/csv/brokers` 发现接口。

- 🎨 **前端设计系统与原子组件库**（#662）
  - 引入渐进式双主题架构（HSL 变量化设计令牌），清理历史 Legacy CSS；重构 Button / Card / Badge / Collapsible / Input / Select 等 20+ 核心组件；新增 `clsx` + `tailwind-merge` 类名合并工具；提升历史记录、LLM 配置等页面可读性。

- ⚡ **分析 API 异步契约与启动优化**（#656）
  - 规范 `POST /api/v1/analysis/analyze` 异步请求的返回契约；优化服务启动辅助逻辑；修复前端报告类型联合定义与后端响应对齐问题。

### 修复

- 🔔 **Discord 环境变量向后兼容**（#659）：运行时新增 `DISCORD_CHANNEL_ID` → `DISCORD_MAIN_CHANNEL_ID` 的 fallback 读取；历史配置用户无需修改即可恢复 Discord Bot 通知；全部相关文档与 `.env.example` 对齐。
- 🔧 **GitHub Actions Node 24 升级**（#665）：将所有 GitHub 官方 actions 升级至 Node 24 兼容版本，消除 CI 日志中的 Node.js 20 deprecation warning（影响 2026-06-02 强制升级窗口）。
- 📅 **持仓页默认日期本地化**：手工录入表单默认日期改用本地时间（`getFullYear/Month/Date`），修复 UTC-N 时区用户在当天晚间出现日期偏移的问题。
- 🔁 **CSV 导入去重逻辑加固**：dedup hash 纳入行序号作为区分因子，确保同字段合法分笔成交不被误折叠；同时在 `trade_uid` 存在时也持久化 hash，防止混合来源重复写入。

### 变更

- `POST /api/v1/portfolio/trades` 在同账户内 `trade_uid` 冲突时返回 `409`。
- 持仓风险响应新增 `sector_concentration` 字段（增量扩展），原有 `concentration` 字段保持不变。
- 分析 API `analyze` 接口异步行为契约文档化；前端报告类型联合更新。

### 测试

- 新增持仓核心服务测试（FIFO / AVG 部分卖出、同日事件顺序、重复 `trade_uid` 返回 409、快照 API 契约）。
- 新增 CSV 导入幂等性、合法分笔成交不误去重、去重边界、风险阈值边界、汇率降级行为测试。
- 新增 Agent `get_portfolio_snapshot` 工具调用测试。
- 新增分析 API 异步契约回归测试。

## [3.6.0] - 2026-03-14

### Added
- 📊 **Web UI Design System** — implemented dual-theme architecture and terminal-inspired atomic UI components
- 📊 **UI Components Refactoring** — integrated `clsx` and `tailwind-merge` for robust class composition across Web UI

- 🗑️ **History batch deletion** — Web UI now supports multi-selection and batch deletion of analysis history; added `POST /api/v1/history/batch-delete` endpoint and `ConfirmDialog` component.
- 🔐 **Auth settings API** — new `POST /api/v1/auth/settings` endpoint to enable or disable Web authentication at runtime and set the initial admin password when needed
- openclaw Skill 集成指南 — 新增 [docs/openclaw-skill-integration.md](openclaw-skill-integration.md)，说明如何通过 openclaw Skill 调用 DSA API
- ⚙️ **LLM channel protocol/test UX** — `.env` and Web settings now share the same channel shape (`LLM_CHANNELS` + `LLM_<NAME>_PROTOCOL/BASE_URL/API_KEY/MODELS/ENABLED`); settings page adds per-channel connection testing, primary/fallback/vision model selection, and protocol-aware model prefixing
- 🤖 **Agent architecture Phase 0+1** — shared protocols (`AgentContext`, `AgentOpinion`, `StageResult`), extracted `run_agent_loop()` runner, `AGENT_ARCH` switch (`single`/`multi`), config registry entries
- 🔍 **Bot NL routing** — two-layer natural-language routing: cheap regex pre-filter (stock codes + finance keywords) → lightweight LLM intent parsing; controlled by `AGENT_NL_ROUTING=true`; supports multi-stock and strategy extraction
- 💬 **`/ask` multi-stock analysis** — comma or `vs` separated codes (max 5), parallel thread execution with 150s timeout (preserves partial results), Markdown comparison summary table at top
- 📋 **`/history` command** — per-user session isolation via `{platform}_{user_id}:{scope}` format (colon delimiter prevents prefix collision); lists both `/chat` and `/ask` sessions; view detail or clear
- 📊 **`/strategies` command** — lists available strategy YAML files grouped by category (趋势/形态/反转/框架) with ✅/⬜ activation status
- 🔧 **Backtest summary tools** — `get_strategy_backtest_summary` and `get_stock_backtest_summary` registered as read-only Agent tools
- ⚙️ **Agent auto-detection** — `is_agent_available()` auto-detects from `LITELLM_MODEL`; explicit `AGENT_MODE=true/false` takes full precedence
- 🏗️ **Multi-Agent orchestrator (Phase 2)** — `AgentOrchestrator` with 4 modes (`quick`/`standard`/`full`/`strategy`); drop-in replacement for `AgentExecutor` via `AGENT_ARCH=multi`; `BaseAgent` ABC with tool subset filtering, cached data injection, and structured `AgentOpinion` output
- 🧩 **Specialised agents (Phase 2-4)** — `TechnicalAgent` (8 tools, trend/MA/MACD/volume/pattern analysis), `IntelAgent` (news & sentiment, risk flag propagation), `DecisionAgent` (synthesis into Decision Dashboard JSON), `RiskAgent` (7 risk categories, two-level severity with soft/hard override)
- 📈 **Strategy system (Phase 3)** — `StrategyAgent` (per-strategy evaluation from YAML skills), `StrategyRouter` (rule-based regime detection → strategy selection), `StrategyAggregator` (weighted consensus with backtest performance factor)
- 🔬 **Deep Research agent (Phase 5)** — `ResearchAgent` with 3-phase approach (decompose → research sub-questions → synthesise report); token budget tracking; new `/research` bot command with aliases (`/深研`, `/deepsearch`)
- 🧠 **Memory & calibration (Phase 6)** — `AgentMemory` with prediction accuracy tracking, confidence calibration (activates after minimum sample threshold), strategy auto-weighting based on historical win rate
- 📊 **Portfolio Agent (Phase 7)** — `PortfolioAgent` for multi-stock portfolio analysis (position sizing, sector concentration, correlation risk, cross-market linkage, rebalance suggestions)
- 🔔 **Event-driven alerts (Phase 7)** — `EventMonitor` with `PriceAlert`, `VolumeAlert`, `SentimentAlert` rules; async checking, callback notifications, serializable persistence
- ⚙️ **New config entries** — `AGENT_ORCHESTRATOR_MODE`, `AGENT_RISK_OVERRIDE`, `AGENT_DEEP_RESEARCH_BUDGET`, `AGENT_MEMORY_ENABLED`, `AGENT_STRATEGY_AUTOWEIGHT`, `AGENT_STRATEGY_ROUTING` — all registered in `config.py` + `config_registry.py` (WebUI-configurable)

### Changed
- 🔐 **Auth password state semantics** — stored password existence is now tracked independently from auth enablement; when auth is disabled, `/api/v1/auth/status` returns `passwordSet=false` while preserving the saved password for future re-enable
- 🔐 **Auth settings re-enable hardening** — re-enabling auth with a stored password now requires `currentPassword`, and failed session creation rolls back the auth toggle to avoid lockout
- ♻️ **AgentExecutor refactored** — `_run_loop` delegates to shared `runner.run_agent_loop()`; removed duplicated serialization/parsing/thinking-label code
- ♻️ **Unified agent switch** — Bot, API, and Pipeline all use `config.is_agent_available()` instead of divergent `config.agent_mode` checks
- 📖 **README.md** — expanded Bot commands section (ask/chat/strategies/history), added NL routing note, updated agent mode description
- 📖 **.env.example** — added `AGENT_ARCH` and `AGENT_NL_ROUTING` configuration documentation
- 🔌 **Analysis API async contract** — `POST /api/v1/analysis/analyze` now documents distinct async `202` payloads for single-stock vs batch requests, and `report_type=full` is treated consistently with the existing full-report behavior

### Fixed
- 🐛 **Analysis API blank-code guardrails** — `POST /api/v1/analysis/analyze` now drops whitespace-only entries before batch enqueue and returns `400` when no valid stock code remains
- 🐛 **Bare `/api` SPA fallback** — unknown API paths now return JSON `404` consistently for both `/api/...` and the exact `/api` path
- 🎮 **Discord channel env compatibility** — runtime now accepts legacy `DISCORD_CHANNEL_ID` as a fallback for `DISCORD_MAIN_CHANNEL_ID`, and the docs/examples now use the same variable name as the actual workflow/config implementation
- 🐛 **Session secret rotation on Windows** — use atomic replace so auth toggles invalidate existing sessions even when `.session_secret` already exists
- 🐛 **Auth toggle atomicity** — persist `ADMIN_AUTH_ENABLED` before rotating session secret; on rotation failure, roll back to the previous auth state
- 🔧 **LLM runtime selection guardrails** — YAML 模式下渠道编辑器不再覆盖 `LITELLM_MODEL` / fallback / Vision；系统配置校验补上全部渠道禁用后的运行时来源检查，并修复 `vertexai/...` 这类协议别名模型被重复加前缀的问题
- 🐛 **Multi-stock `/ask` follow-up regressions** — portfolio overlay now shares the same timeout budget as the per-stock phase and is skipped on timeout instead of blocking the bot reply; `/history` now stores the readable per-stock summary instead of raw dashboard JSON; condensed multi-stock output now renders numeric `sniper_points` values
- 🐛 **Decision dashboard enum compatibility** — multi-agent `DecisionAgent` now keeps `decision_type` within the legacy `buy|hold|sell` contract and normalizes stray `strong_*` outputs before risk override, pipeline conversion, and downstream统计/通知汇总
- 🛟 **Multi-Agent partial-result fallback** — `IntelAgent` now caches parsed intel for downstream reuse, shared JSON parsing tolerates lightly malformed model output, and the orchestrator preserves/synthesizes a minimal dashboard on timeout or mid-pipeline parse failure instead of always collapsing to `50/观望/未知`
- 🐛 **Shared LiteLLM routing restored** — bot NL intent parsing and `ResearchAgent` planning/synthesis now reuse the same LiteLLM adapter / Router / fallback / `api_base` injection path as the main Agent flow, so `LLM_CHANNELS` / `LITELLM_CONFIG` / OpenAI-compatible deployments behave consistently
- 🐛 **Bot chat session backward compatibility** — `/chat` now keeps using the legacy `{platform}_{user_id}` session id when old history already exists, and `/history` can still list / view / clear those pre-migration sessions alongside the new `{platform}_{user_id}:chat` format
- 🐛 **EventMonitor unsupported rule rejection** — config validation/runtime loading now reject or skip alert types the monitor cannot actually evaluate yet, so schedule mode no longer silently accepts permanent no-op rules
- 🐛 **P0 基本面聚合稳定性修复** (#614) — 修复 `get_stock_info` 板块语义回归（新增 `belong_boards` 并保留 `boards` 兼容别名）、引入基本面上下文精简返回以控制 token、为基本面缓存增加最大条目淘汰，并补齐 ETF 总体状态聚合与 NaN 板块字段过滤，保证 fail-open 与最小入侵。
- 🔧 **GitHub Actions 搜索引擎环境变量补充** — 工作流新增 `MINIMAX_API_KEYS`、`BRAVE_API_KEYS`、`SEARXNG_BASE_URLS` 环境变量映射，使 GitHub Actions 用户可配置 MiniMax、Brave、SearXNG 搜索服务（此前 v3.5.0 已添加 provider 实现但缺少工作流配置）
- 🤖 **Multi-Agent runtime consistency** — `AGENT_MAX_STEPS` now propagates to each orchestrated sub-agent; added cooperative `AGENT_ORCHESTRATOR_TIMEOUT_S` budget to stop overlong pipelines before they cascade further
- 🔌 **Multi-Agent feature wiring** — `AGENT_RISK_OVERRIDE` now actively downgrades final dashboards on hard risk findings; `AGENT_MEMORY_ENABLED` now injects recent analysis memory + confidence calibration into specialised agents; multi-stock `/ask` now runs `PortfolioAgent` to add portfolio-level allocation and concentration guidance
- 🔔 **EventMonitor runtime wiring** — schedule mode can now load alert rules from `AGENT_EVENT_ALERT_RULES_JSON`, poll them at `AGENT_EVENT_MONITOR_INTERVAL_MINUTES`, and send triggered alerts through the existing notification service
- 🛠️ **Follow-up stability fixes** — multi-stock `/ask` now falls back to usable text output when dashboard JSON parsing fails; EventMonitor skips semantically invalid rules instead of aborting schedule startup; background alert polling now runs independently of the main scheduled analysis loop
- 🧪 **Multi-Agent regression coverage** — added orchestrator execution tests for `run()`, `chat()`, critical-stage failure, graceful degradation, and timeout handling
- 🧹 **PortfolioAgent cleanup** — `post_process()` now reuses shared JSON parsing and removed stale unused imports
- 🚦 **Bot async dispatch** — `CommandDispatcher` now exposes `dispatch_async()`; NL intent parsing and default command execution are offloaded from the event loop, DingTalk stream awaits async handlers directly, and Feishu stream processing is moved off the SDK callback thread
- 🌐 **Async webhook handler** — new `handle_webhook_async()` function in `bot/handler.py` for use from async contexts (e.g. FastAPI); calls `dispatch_async()` directly without thread bridging
- 🧵 **Feishu stream ThreadPoolExecutor** — replaced unbounded per-message `Thread` spawning with a capped `ThreadPoolExecutor(max_workers=8)` to prevent thread explosion under message bursts
- 🔒 **EventMonitor safety** — `_check_volume()` now safely handles `get_daily_data` returning `None` (no tuple-unpacking crash); `on_trigger` callbacks support both sync and async callables via `asyncio.to_thread`/`await`
- 🧹 **ResearchAgent dedup** — `_filtered_registry()` now delegates to `BaseAgent._filtered_registry()` instead of duplicating the filtering logic
- 🧹 **Bot trailing whitespace cleanup** — removed W291/W293 whitespace issues across `bot/handler.py`, `bot/dispatcher.py`, `bot/commands/base.py`, `bot/platforms/feishu_stream.py`, `bot/platforms/dingtalk_stream.py`
- 🐛 **Dispatcher `_parse_intent_via_llm` safety** — replaced fragile `'raw' in dir()` with `'raw' in locals()` for undefined-variable guard in `JSONDecodeError` handler
- 🐛 **筹码结构 LLM 未填写时兜底补全** (#589) — DeepSeek 等模型未正确填写 `chip_structure` 时，自动用数据源已获取的筹码数据补全，保证各模型展示一致；普通分析与 Agent 模式均生效
- 🐛 **历史报告狙击点位显示原始文本** (#452) — 历史详情页现优先展示 `raw_result.dashboard.battle_plan.sniper_points` 中的原始字符串，避免 `analysis_history` 数值列把区间、说明文字或复杂点位压缩成单个数字；保留原有数值列作为回退
- 🐛 **Session prefix collision** — user ID `123` could see sessions of user `1234` via `startswith`; fixed with colon delimiter in session_id format
- 🐛 **NL pre-filter false positives** — `re.IGNORECASE` caused `[A-Z]{2,5}` to match common English words like "hello"; removed global flag, use inline `(?i:...)` only for English finance keywords
- 🐛 **Dotted ticker in strategy args** — `_get_strategy_args()` didn't recognize `BRK.B` as a stock code, leaving it in strategy text; now accepts `TICKER.CLASS` format
- ⏱️ **efinance 长调用挂起修复** (#660) — 为所有 efinance API 调用引入 `_ef_call_with_timeout()` 包装（默认 30 秒，可通过 `EFINANCE_CALL_TIMEOUT` 配置）；使用 `executor.shutdown(wait=False)` 确保超时后不再阻塞主线程，彻底消除 81 分钟挂起问题
- 🛡️ **类型安全内容完整性检查** (#660) — `check_content_integrity()` 现在将非字符串类型的 `operation_advice` / `analysis_summary` 视为缺失字段，避免下游 `get_emoji()` 因 `dict.strip()` 崩溃
- 📄 **报告保存与通知解耦** (#660) — `_save_local_report()` 不再依赖 `send_notification` 标志触发，`--no-notify` 模式下本地报告照常保存
- 🔄 **operation_advice 字典归一化** (#660) — Pipeline 和 BacktestEngine 现在将 LLM 返回的 `dict` 格式 `operation_advice` 通过 `decision_type`（不区分大小写）映射为标准字符串，防止因模型输出格式变化导致崩溃
- 🛡️ **runner.py usage None 防护** (#660) — `response.usage` 为 `None` 时不再抛出 `AttributeError`，回退为 0 token 计数
- 📋 **orchestrator 静默失败改为日志警告** (#660) — `IntelAgent` / `RiskAgent` 阶段失败现在记录 `WARNING` 而非静默跳过，便于诊断

### Notes
- ⚠️ **Multi-worker auth toggles** — runtime auth updates are process-local; multi-worker deployments must restart/roll workers to keep auth state consistent

## [3.5.0] - 2026-03-12

### Added
- 📊 **Web UI full report drawer** (Fixes #214) — history page adds "Full Report" button to display the complete Markdown analysis report in a side drawer; new `GET /api/v1/history/{record_id}/markdown` endpoint
- 📊 **LLM cost tracking** — all LLM calls (analysis, agent, market review) recorded in `llm_usage` table; new `GET /api/v1/usage/summary?period=today|month|all` endpoint returns aggregated token usage by call type and model
- 🔍 **SearXNG search provider** (Fixes #550) — quota-free self-hosted search fallback; priority: Bocha > Tavily > Brave > SerpAPI > MiniMax > SearXNG
- 🔍 **MiniMax web search provider** — `MiniMaxSearchProvider` with circuit breaker (3 failures → 300s cooldown) and dual time-filtering; configured via `MINIMAX_API_KEYS`
- 🤖 **Agent models discovery API** — `GET /api/v1/agent/models` returns available model deployments (primary/fallback/source/api_base) for Web UI model selector
- 🤖 **Agent chat export & send** (#495) — export conversation to .md file; send to configured notification channels; new `POST /api/v1/agent/chat/send`
- 🤖 **Agent background execution** (#495) — analysis continues when switching pages; badge notification on completion; auto-cancel in-progress stream on session switch
- 📝 **Report Engine P0** — Pydantic schema validation for LLM JSON; Jinja2 templates (markdown/wechat/brief) with legacy fallback; content integrity checks with retry; brief mode (`REPORT_TYPE=brief`); history signal comparison
- 📦 **Smart import** — multi-source import from image/CSV/Excel/clipboard; Vision LLM extracts code+name+confidence; name→code resolver (local map + pinyin + AkShare); confidence-tiered confirmation
- ⚙️ **GitHub Actions LiteLLM config** — workflow supports `LITELLM_CONFIG`/`LITELLM_CONFIG_YAML` for flexible AI provider configuration
- ⚙️ **Config engine refactor & system API** (#602) — unified config registry, validation and API exposure
- 📖 **LLM configuration guide** — new `docs/LLM_CONFIG_GUIDE.md` covering 3-tier config, quick start, Vision/Agent/troubleshooting

### Fixed
- 🐛 **analyze_trend always reports No historical data** (#600) — now fetches from DB/DataFetcher instead of broken `get_analysis_context`
- 🐛 **Chip structure fallback when LLM omits it** (#589) — auto-fills from data source chip data for consistent display across models
- 🐛 **History sniper points show raw text** (#452) — prioritizes original strings over compressed numeric values
- 🐛 **GitHub Actions ENABLE_CHIP_DISTRIBUTION configurable** (#617) — no longer hardcoded, supports vars/secrets override
- 🐛 **`.env` save preserves comments and blank lines** — Web settings no longer destroys `.env` formatting
- 🐛 **Agent model discovery fixes** — legacy mode includes LiteLLM-native providers; source detection aligned with runtime; fallback deployments no longer expanded per-key
- 🐛 **Stooq US stock previous close semantics** — no longer misuses open price as previous close
- 🐛 **Stock name prefetch regression** — prioritizes local `STOCK_NAME_MAP` before remote queries
- 🐛 **AkShare limit-up/down calculation** (#555) — fixed market analysis statistics
- 🐛 **AkShare Tencent source field index & ETF quote mapping** (#579)
- 🐛 **Pytdx stock name cache pagination** (#573) — prevents cache overflow
- 🐛 **PushPlus oversized report chunking** (#489) — auto-segments long content
- 🐛 **Agent chat cancel & switch** (#495) — cancel no longer misreports as failure; fast switch no longer overwrites stream state
- 🐛 **MiniMax search status in `/status` command** (#587)
- 🐛 **config_registry duplicate BOCHA_API_KEYS** — removed duplicate dict entry that silently overwrote config

### Changed
- 🔎 **Fetcher failure observability** — logs record start/success/failure with elapsed time, failover transitions; Efinance/Akshare include upstream endpoint and classified failure categories
- ♻️ **Data source resilience & cleanup** (#602) — fallback chain optimization
- ♻️ **Image extract API response extension** — new `items` field (code/name/confidence); `codes` preserved for backward compatibility
- ♻️ **Import parse error messages** — specific failure reasons for Excel/CSV; improved logging with file type and size

### Docs
- 📖 LLM config guide refactored for clarity (#583)
- 📖 `image-extract-prompt.md` with full prompt documentation
- 📖 AkShare fallback cache TTL documentation
## [3.4.10] - 2026-03-07

### Fixed
- 🐛 **EfinanceFetcher ETF OHLCV data** (#541, #527) — switch `_fetch_etf_data` from `ef.fund.get_quote_history` (NAV-only, no OHLCV, no `beg`/`end` params) to `ef.stock.get_quote_history`; ETFs now return proper open/high/low/close/volume/amount instead of zeros; remove obsolete NAV column mappings from `_normalize_data`
- 🐛 **tiktoken 0.12.0 `Unknown encoding cl100k_base`** (#537) — pin `tiktoken>=0.8.0,<0.12.0` in requirements.txt to avoid plugin-registration regression introduced in 0.12.0
- 🐛 **Web UI API error classification** (#540) — frontend no longer treats every HTTP 400 as the same "server/network" failure; now distinguishes Agent disabled / missing params / model-tool incompatibility / upstream LLM errors / local connection failures
- 🐛 **北交所代码识别失败** (#491, #533) — 8/4/92 开头的 6 位代码现正确识别为北交所；Tushare/Akshare/Yfinance 等数据源支持 .BJ 或 bj 前缀；Baostock/Pytdx 对北交所代码显式切换数据源；避免误判上海 B 股 900xxx
- 🐛 **狙击点位解析错误** (#488, #532) — 理想买入/二次买入等字段在无「元」字时误提取括号内技术指标数字；现先截去第一个括号后内容再提取

### Added
- **Markdown-to-image for dashboard report** (#455, #535) — 个股日报汇总支持 markdown 转图片推送（Telegram、WeChat、Custom、Email），与大盘复盘行为一致
- **markdown-to-file engine** (#455) — `MD2IMG_ENGINE=markdown-to-file` 可选，对 emoji 支持更好，需 `npm i -g markdown-to-file`
- **PREFETCH_REALTIME_QUOTES** (#455) — 设为 `false` 可禁用实时行情预取，避免 efinance/akshare_em 全市场拉取
- **Stock name prefetch** (#455) — 分析前预取股票名称，减少报告中「股票xxxxx」占位符
- 📊 **分析报告模型标记** (#528, #534) — 在分析报告 meta、报告末尾、推送内容中展示 `model_used`（完整 LLM 模型名）；Agent 多轮调用时记录并展示每轮实际使用的模型（支持 fallback 切换）

### Changed
- **Enhanced markdown-to-image failure warning** (#455) — 转图失败时提示具体依赖（wkhtmltopdf 或 m2f）
- **WeChat-only image routing optimization** (#455) — 仅配置企业微信图片时，不再对完整报告做冗余转图，避免误导性失败日志
- **Stock name prefetch lightweight mode** (#455) — 名称预取阶段跳过 realtime quote 查询，减少额外网络开销

## [3.4.9] - 2026-03-06

### Added
- 🧠 **Structured config validation** — `ConfigIssue` dataclass and `validate_structured()` with severity-aware logging; `CONFIG_VALIDATE_MODE=strict` aborts startup on errors
- 🖼️ **Vision model config** — `VISION_MODEL` and `VISION_PROVIDER_PRIORITY` for image stock extraction; provider fallback (Gemini → Anthropic → OpenAI → DeepSeek) when primary fails
- 🚀 **CLI init wizard** — `python -m dsa init` 3-step interactive bootstrap (model → data source → notification), 9 provider presets, incremental merge by default
- 🔧 **Multi-channel LLM support** with visual channel editor (#494)

### Changed
- ♻️ **Vision extraction** — migrated from gemini-3 hardcode to `litellm.completion()` with configurable model and provider fallback; `OPENAI_VISION_MODEL` deprecated in favor of `VISION_MODEL`
- ♻️ **Market analyzer** — uses `Analyzer.generate_text()` for LLM calls; fixes bypass and Anthropic `AttributeError` when using non-Router path
- ♻️ **Config validation refinements** — test_env output format syncs with `validate_structured` (severity-aware ✓/✗/⚠/·); Vision key warning when `VISION_MODEL` set but no provider API key; market_analyzer test covers `generate_market_review` fallback when `generate_text` returns None
- ⚙️ **Auto-tag workflow defaults to NO tag** — only tags when commit message explicitly contains `#patch`, `#minor`, or `#major`
- ♻️ **Formatter and notification refactor** (#516)

### Fixed
- 🐛 **STOCK_LIST not refreshed on scheduled runs** — `.env` or WebUI changes to `STOCK_LIST` now hot-reload before each scheduled analysis (#529)
- 🐛 **WebUI fails to load with MIME type error** — SPA fallback route now resolves correct `Content-Type` for JS/CSS files (#520)
- 🐛 **AstrBot sender docstring misplaced** — `import time` placed before docstring in `_send_astrbot`, causing it to become dead code
- 🐛 **Telegram Markdown link escaping** — `_convert_to_telegram_markdown` escaped `[]()` characters, breaking all Markdown links in reports
- 🐛 **Duplicate `discord_bot_status` field** in Config dataclass — second declaration silently shadowed the first
- 🧹 **Unused imports** — removed `shutil`/`subprocess` from `main.py`
- 🔧 **Config validation and Vision key check** (#525)

### Docs
- 📝 Clarified GitHub Actions non-trading-day manual run controls (`TRADING_DAY_CHECK_ENABLED` + `force_run`) for Issue #461 / PR #466

## [3.4.8] - 2026-03-02

### Fixed
- 🐛 **Desktop exe crashes on startup with `FileNotFoundError`** — PyInstaller build was missing litellm's JSON data files (e.g. `model_prices_and_context_window_backup.json`). Added `--collect-data litellm` to both Windows and macOS build scripts so the files are correctly bundled in the executable.

### CI
- 🔧 Cache Electron binaries on macOS CI runners to prevent intermittent EOF download failures when fetching `electron-vX.Y.Z-darwin-*.zip` from GitHub CDN
- 🔧 Fix macOS DMG `hdiutil Resource busy` error during desktop packaging

### Docs
- 📝 Clarify non-trading-day manual run controls for GitHub Actions (`TRADING_DAY_CHECK_ENABLED` + `force_run`) (#474)

## [3.4.7] - 2026-02-28

### Added
- 🧠 **CN/US Market Strategy Blueprint System** (#395) — market review prompt injects region-specific strategy blueprints with position sizing and risk trigger recommendations

### Fixed
- 🐛 **`TRADING_DAY_CHECK_ENABLED` env var and `--force-run` for GitHub Actions** (#466)
- 🐛 **Agent pipeline preserved resolved stock names** (#464) — placeholder names no longer leak into reports
- 🐛 **Code cleanup** (#462, Fixes #422)
- 🐛 **WebUI auto-build on startup** (#460)
- 🐛 **ARCH_ARGS unbound variable** (#458)
- 🐛 **Time zone inconsistency & right panel flash** (#439)

### Docs
- 📝 Clarify potential ambiguities in code (#343)
- 📝 ENABLE_EASTMONEY_PATCH guidance for Issue #453 (#456)

## [3.4.0] - 2026-02-27

### Added
- 📡 **LiteLLM Direct Integration + Multi API Key Support** (#454, Fixes #421 #428)
  - Removed native SDKs (google-generativeai, google-genai, anthropic); unified through `litellm>=1.80.10`
  - New config: `LITELLM_MODEL`, `LITELLM_FALLBACK_MODELS`, `GEMINI_API_KEYS`, `ANTHROPIC_API_KEYS`, `OPENAI_API_KEYS`
  - Multi-key auto-builds LiteLLM Router (simple-shuffle) with 429 cooldown
  - **Breaking**: `.env` `GEMINI_MODEL` (no prefix) only for fallback; explicit config must include provider prefix

### Changed
- ♻️ **Notification Refactoring** (#435) — extracted 10 sender classes into `src/notification_sender/`

### Fixed
- 🐛 LLM NoneType crash, history API 422, sniper points extraction
- 🐛 Auto-build frontend on WebUI startup — `WEBUI_AUTO_BUILD` env var (default `true`)
- 🐛 Docker explicit project name (#448)
- 🐛 Bocha search SSL retry (#445, #446) — transient errors retry up to 3 times
- 🐛 Gemini google-genai SDK migration (Fixes #440, #444)
- 🐛 Mobile home page scrolling (Fixes #419, #433)
- 🐛 History list scroll reset (#431)
- 🐛 Settings save button false positive (fixes #417, #430)

## [3.3.22] - 2026-02-26

### Added
- 💬 **Chat History Persistence** (Fixes #400, #414) — `/chat` page survives refresh, sidebar session list
- 🎨 Project VI Assets — logo icon set, PSD, vector, banner (#425)
- 🚀 Desktop CI Auto-Release (#426) — Windows + macOS parallel builds

### Fixed
- 🐛 Agent Reasoning 400 & LiteLLM Proxy (fixes #409, #427)
- 🐛 Discord chunked sending (#413) — `DISCORD_MAX_WORDS` config
- 🐛 yfinance shared DataFrame (#412)
- 🐛 sniper_points parsing (#408)
- 🐛 Agent framework category missing (#406)
- 🐛 Date inconsistency & query id (fixes #322, #363)

## [3.3.12] - 2026-02-24

### Added
- 📈 **Intraday Realtime Technical Indicators** (Issue #234, #397) — MA calculated from realtime price, config: `ENABLE_REALTIME_TECHNICAL_INDICATORS`
- 🤖 **Agent Strategy Chat** (#367) — full ReAct pipeline, 11 YAML strategies, SSE streaming, multi-turn chat
- 📢 PushPlus Group Push — `PUSHPLUS_TOPIC` (#402)
- 📅 Trading Day Check (Issue #373, #375) — `TRADING_DAY_CHECK_ENABLED`, `--force-run`

### Fixed
- 🐛 DeepSeek reasoning mode (Issue #379, #386)
- 🐛 Agent news intel persistence (Fixes #396, #405)
- 🐛 Bare except clauses replaced with `except Exception` (#398)
- 🐛 UUID fallback for HTTP non-secure context (fixes #377, #381)
- 🐛 Docker DNS resolution (Fixes #372, #374)
- 🐛 Agent session/strategy bugs — multiple follow-up fixes for #367
- 🐛 yfinance parallel download data filtering

### Changed
- Market review strategy consistency — unified cn/us template
- Agent test assertions updated (`6 -> 11`)

## [3.2.11] - 2026-02-23

### 修复（#patch）
- 🐛 **StockTrendAnalyzer 从未执行** (Issue #357)
  - 根因：`get_analysis_context` 仅返回 2 天数据且无 `raw_data`，pipeline 中 `raw_data in context` 始终为 False
  - 修复：Step 3 直接调用 `get_data_range` 获取 90 日历天（约 60 交易日）历史数据用于趋势分析
  - 改善：趋势分析失败时用 `logger.warning(..., exc_info=True)` 记录完整 traceback

## [3.2.10] - 2026-02-22

### 新增
- ⚙️ 支持 `RUN_IMMEDIATELY` 配置项，设为 `true` 时定时任务触发后立即执行一次分析，无需等待首个定时点

### 修复
- 🐛 修复 Web UI 页面居中问题
- 🐛 修复 Settings 返回 500 错误

## [3.2.9] - 2026-02-22

### 修复
- 🐛 **ETF 分析仅关注指数走势**（Issue #274）
  - 美股/港股 ETF（如 VOO、QQQ）与 A 股 ETF 不再纳入基金公司层面风险（诉讼、声誉等）
  - 搜索维度：ETF/指数专用 risk_check、earnings、industry 查询，避免命中基金管理人新闻
  - AI 提示：指数型标的分析约束，`risk_alerts` 不得出现基金管理人公司经营风险

## [3.2.8] - 2026-02-21

### 修复
- 🐛 **BOT 与 WEB UI 股票代码大小写统一**（Issue #355）
  - BOT `/analyze` 与 WEB UI 触发分析的股票代码统一为大写（如 `aapl` → `AAPL`）
  - 新增 `canonical_stock_code()`，在 BOT、API、Config、CLI、task_queue 入口处规范化
  - 历史记录与任务去重逻辑可正确识别同一股票（大小写不再影响）

## [3.2.7] - 2026-02-20

### 新增
- 🔐 **Web 页面密码验证**（Issue #320, #349）
  - 支持 `ADMIN_AUTH_ENABLED=true` 启用 Web 登录保护
  - 首次访问在网页设置初始密码；支持「系统设置 > 修改密码」和 CLI `python -m src.auth reset_password` 重置

## [3.2.6] - 2026-02-20
### ⚠️ 破坏性变更（Breaking Changes）

- **历史记录 API 变更 (Issue #322)**
  - 路由变更：`GET /api/v1/history/{query_id}` → `GET /api/v1/history/{record_id}`
  - 参数变更：`query_id` (字符串) → `record_id` (整数)
  - 新闻接口变更：`GET /api/v1/history/{query_id}/news` → `GET /api/v1/history/{record_id}/news`
  - 原因：`query_id` 在批量分析时可能重复，无法唯一标识单条历史记录。改用数据库主键 `id` 确保唯一性
  - 影响范围：使用旧版历史详情 API 的所有客户端需同步更新

### 修复
- 修复美股（如 ADBE）技术指标矛盾：akshare 美股复权数据异常，统一美股历史数据源为 YFinance（Issue #311）
- 🐛 **历史记录查询和显示问题 (Issue #322)**
  - 修复历史记录列表查询中日期不一致问题：使用明天作为 endDate，确保包含今天全天的数据
  - 修复服务器 UI 报告选择问题：原因是多条记录共享同一 `query_id`，导致总是显示第一条。现改用 `analysis_history.id` 作为唯一标识
  - 历史详情、新闻接口及前端组件已全面适配 `record_id`
  - 新增后台轮询（每 30s）与页面可见性变更时静默刷新历史列表，确保 CLI 发起的分析完成后前端能及时同步，使用 `silent` 模式避免触发 loading 状态
- 🐛 **美股指数实时行情与日线数据** (Issue #273)
  - 修复 SPX、DJI、IXIC、NDX、VIX、RUT 等美股指数无法获取实时行情的问题
  - 新增 `us_index_mapping` 模块，将用户输入（如 SPX）映射为 Yahoo Finance 符号（如 ^GSPC）
  - 美股指数与美股股票日线数据直接路由至 YfinanceFetcher，避免遍历不支持的数据源
  - 消除重复的美股识别逻辑，统一使用 `is_us_stock_code()` 函数

### 优化
- 🎨 **首页输入栏与 Market Sentiment 布局对齐优化**
  - 股票代码输入框左缘与历史记录 glass-card 框左对齐
  - 分析按钮右缘与 Market Sentiment 外框右对齐
  - Market Sentiment 卡片向下拉伸填满格子，消除与 STRATEGY POINTS 之间的空隙
  - 窄屏时输入栏填满宽度，响应式对齐保持一致

## [3.2.5] - 2026-02-19

### 新增
- 🌍 **大盘复盘可选区域**（Issue #299）
  - 支持 `MARKET_REVIEW_REGION` 环境变量：`cn`（A股）、`us`（美股）、`both`（两者）
  - us 模式使用 SPX/纳斯达克/道指/VIX 等指数；both 模式可同时复盘 A 股与美股
  - 默认 `cn`，保持向后兼容

## [3.2.4] - 2026-02-18

### 修复
- 🐛 **统一美股数据源为 YFinance**（Issue #311）
  - akshare 美股复权数据异常，统一美股历史数据源为 YFinance
  - 修复 ADBE 等美股股票技术指标矛盾问题

## [3.2.3] - 2026-02-18

### 修复
- 🐛 **标普500实时数据缺失**（Issue #273）
  - 修复 SPX、DJI、IXIC、NDX、VIX、RUT 等美股指数无法获取实时行情的问题
  - 新增 `us_index_mapping` 模块，将用户输入（如 SPX）映射为 Yahoo Finance 符号（如 `^GSPC`）
  - 美股指数与美股股票日线数据直接路由至 YfinanceFetcher，避免遍历不支持的数据源

## [3.2.2] - 2026-02-16

### 新增
- 📊 **PE 指标支持**（Issue #296）
  - AI System Prompt 增加 PE 估值关注
- 📰 **新闻时效性筛查**（Issue #296）
  - `NEWS_MAX_AGE_DAYS`：新闻最大时效（天），默认 3，避免使用过时信息
- 📈 **强势趋势股乖离率放宽**（Issue #296）
  - `BIAS_THRESHOLD`：乖离率阈值（%），默认 5.0，可配置
  - 强势趋势股（多头排列且趋势强度 ≥70）自动放宽乖离率到 1.5 倍

## [3.2.1] - 2026-02-16

### 新增
- 🔧 **东财接口补丁可配置开关**
  - 支持 `EFINANCE_PATCH_ENABLED` 环境变量开关东财接口补丁（默认 `true`）
  - 补丁不可用时可降级关闭，避免影响主流程

## [3.2.0] - 2026-02-15

### 新增
- 🔒 **CI 门禁统一（P0）**
  - 新增 `scripts/ci_gate.sh` 作为后端门禁单一入口
  - 主 CI 改为 `backend-gate`、`docker-build`、`web-gate` 三段式
  - CI 触发改为所有 PR，避免 Required Checks 因路径过滤缺失而卡住合并
  - `web-gate` 支持前端路径变更按需触发
  - 新增 `network-smoke` 工作流承载非阻断网络场景回归
- 📦 **发布链路收敛（P0）**
  - `docker-publish` 调整为 tag 主触发，并增加发布前门禁校验
  - 手动发布增加 `release_tag` 输入与 semver/changelog 强校验
  - 发布前新增 Docker smoke（关键模块导入）
- 📝 **PR 模板升级（P0）**
  - 增加背景、范围、验证命令与结果、回滚方案、Issue 关联等必填项
- 🤖 **AI 审查覆盖增强（P0）**
  - `pr-review` 纳入 `.github/workflows/**` 范围
  - 新增 `AI_REVIEW_STRICT` 开关，可选将 AI 审查失败升级为阻断

## [3.1.13] - 2026-02-15

### 新增
- 📊 **仅分析结果摘要**（Issue #262）
  - 支持 `REPORT_SUMMARY_ONLY` 环境变量，设为 `true` 时只推送汇总，不含个股详情
  - 默认 `false`，多股时适合快速浏览

## [3.1.12] - 2026-02-15

### 新增
- 📧 **个股与大盘复盘合并推送**（Issue #190）
  - 支持 `MERGE_EMAIL_NOTIFICATION` 环境变量，设为 `true` 时将个股分析与大盘复盘合并为一次推送
  - 默认 `false`，减少邮件数量、降低被识别为垃圾邮件的风险

## [3.1.11] - 2026-02-15

### 新增
- 🤖 **Anthropic Claude API 支持**（Issue #257）
  - 支持 `ANTHROPIC_API_KEY`、`ANTHROPIC_MODEL`、`ANTHROPIC_TEMPERATURE`、`ANTHROPIC_MAX_TOKENS`
  - AI 分析优先级：Gemini > Anthropic > OpenAI
- 📷 **从图片识别股票代码**（Issue #257）
  - 上传自选股截图，通过 Vision LLM 自动提取股票代码
  - API: `POST /api/v1/stocks/extract-from-image`；支持 JPEG/PNG/WebP/GIF，最大 5MB
  - 支持 `OPENAI_VISION_MODEL` 单独配置图片识别模型
- ⚙️ **通达信数据源手动配置**（Issue #257）
  - 支持 `PYTDX_HOST`、`PYTDX_PORT` 或 `PYTDX_SERVERS` 配置自建通达信服务器

## [3.1.10] - 2026-02-15

### 新增
- ⚙️ **立即运行配置**（Issue #332）
  - 支持 `RUN_IMMEDIATELY` 环境变量，`true` 时定时任务启动后立即执行一次
- 🐛 修复 Docker 构建问题

## [3.1.9] - 2026-02-14

### 新增
- 🔌 **东财接口补丁机制**
  - 新增 `patch/eastmoney_patch.py` 修复 efinance 上游接口变更
  - 不影响其他数据源的正常运行

## [3.1.8] - 2026-02-14

### 新增
- 🔐 **Webhook 证书校验开关**（Issue #265）
  - 支持 `WEBHOOK_VERIFY_SSL` 环境变量，可关闭 HTTPS 证书校验以支持自签名证书
  - 默认保持校验，关闭存在 MITM 风险，仅建议在可信内网使用

## [3.1.7] - 2026-02-14

### 修复
- 🐛 修复包导入错误（package import error）

## [3.1.6] - 2026-02-13

### 修复
- 🐛 修复 `news_intel` 中 `query_id` 不一致问题

## [3.1.5] - 2026-02-13

### 新增
- 📷 **Markdown 转图片通知**（Issue #289）
  - 支持 `MARKDOWN_TO_IMAGE_CHANNELS` 配置，对 Telegram、企业微信、自定义 Webhook（Discord）、邮件发送图片格式报告
  - 邮件为内联附件，增强对不支持 HTML 客户端的兼容性
  - 需安装 `wkhtmltopdf` 和 `imgkit`

## [3.1.4] - 2026-02-12

### 新增
- 📧 **股票分组发往不同邮箱**（Issue #268）
  - 支持 `STOCK_GROUP_N` + `EMAIL_GROUP_N` 配置，不同股票组报告发送到对应邮箱
  - 大盘复盘发往所有配置的邮箱

## [3.1.3] - 2026-02-12

### 修复
- 🐛 修复 Docker 内运行时通过页面修改配置报错 `[Errno 16] Device or resource busy` 的问题

## [3.1.2] - 2026-02-11

### 修复
- 🐛 修复 Docker 一致性问题，解决关键批次处理与通知 Bug

## [3.1.1] - 2026-02-11

### 变更
- ♻️ `API_HOST` → `WEBUI_HOST`：Docker Compose 配置项统一

## [3.1.0] - 2026-02-11

### 新增
- 📊 **ETF 支持增强与代码规范化**
  - 统一各数据源 ETF 代码处理逻辑
  - 新增 `canonical_stock_code()` 统一代码格式，确保数据源路由正确

## [3.0.5] - 2026-02-08

### 修复
- 🐛 修复信号 emoji 与建议不一致的问题（复合建议如"卖出/观望"未正确映射）
- 🐛 修复 `*ST` 股票名在微信/Dashboard 中 markdown 转义问题
- 🐛 修复 `idx.amount` 为 None 时大盘复盘 TypeError
- 🐛 修复分析 API 返回 `report=None` 及 ReportStrategy 类型不一致问题
- 🐛 修复 Tushare 返回类型错误（dict → UnifiedRealtimeQuote）及 API 端点指向

### 新增
- 📊 大盘复盘报告注入结构化数据（涨跌统计、指数表格、板块排名）
- 🔍 搜索结果 TTL 缓存（500 条上限，FIFO 淘汰）
- 🔧 Tushare Token 存在时自动注入实时行情优先级
- 📰 新闻摘要截断长度 50→200 字

### 优化
- ⚡ 补充行情字段请求限制为最多 1 次，减少无效请求

## [3.0.4] - 2026-02-07

### 新增
- 📈 **回测引擎** (PR #269)
  - 新增基于历史分析记录的回测系统，支持收益率、胜率、最大回撤等指标评估
  - WebUI 集成回测结果展示

## [3.0.3] - 2026-02-07

### 修复
- 🐛 修复狙击点位数据解析错误问题 (PR #271)

## [3.0.2] - 2026-02-06

### 新增
- ✉️ 可配置邮件发送者名称 (PR #272)
- 🌐 外国股票支持英文关键词搜索

## [3.0.1] - 2026-02-06

### 修复
- 🐛 修复 ETF 实时行情获取、市场数据回退、企业微信消息分块问题
- 🔧 CI 流程简化

## [3.0.0] - 2026-02-06

### 移除
- 🗑️ **移除旧版 WebUI**
  - 删除基于 `http.server.ThreadingHTTPServer` 的旧版 WebUI（`web/` 包）
  - 旧版 WebUI 的功能已完全被 FastAPI（`api/`）+ React 前端替代
  - `--webui` / `--webui-only` 命令行参数标记为弃用，自动重定向到 `--serve` / `--serve-only`
  - `WEBUI_ENABLED` / `WEBUI_HOST` / `WEBUI_PORT` 环境变量保持兼容，自动转发到 FastAPI 服务
  - `webui.py` 保留为兼容入口，启动时直接调用 FastAPI 后端
  - Docker Compose 中移除 `webui` 服务定义，统一使用 `server` 服务

### 变更
- ♻️ **服务层重构**
  - 将 `web/services.py` 中的异步任务服务迁移至 `src/services/task_service.py`
  - Bot 分析命令（`bot/commands/analyze.py`）改为使用 `src.services.task_service`
  - Docker 环境变量 `WEBUI_HOST`/`WEBUI_PORT` 更名为 `API_HOST`/`API_PORT`（旧名仍兼容）

## [2.3.0] - 2026-02-01

### 新增
- 🇺🇸 **增强美股支持** (Issue #153)
  - 实现基于 Akshare 的美股历史数据获取 (`ak.stock_us_daily()`)
  - 实现基于 Yfinance 的美股实时行情获取（优先策略）
  - 增加对不支持数据源（Tushare/Baostock/Pytdx/Efinance）的美股代码过滤和快速降级

### 修复
- 🐛 修复 AMD 等美股代码被误识别为 A 股的问题 (Issue #153)

## [2.2.5] - 2026-02-01

### 新增
- 🤖 **AstrBot 消息推送** (PR #217)
  - 新增 AstrBot 通知渠道，支持推送到 QQ 和微信
  - 支持 HMAC SHA256 签名验证，确保通信安全
  - 通过 `ASTRBOT_URL` 和 `ASTRBOT_TOKEN` 配置

## [2.2.4] - 2026-02-01

### 新增
- ⚙️ **可配置数据源优先级** (PR #215)
  - 支持通过环境变量（如 `YFINANCE_PRIORITY=0`）动态调整数据源优先级
  - 无需修改代码即可优先使用特定数据源（如 Yahoo Finance）

## [2.2.3] - 2026-01-31

### 修复
- 📦 更新 requirements.txt，增加 `lxml_html_clean` 依赖以解决兼容性问题

## [2.2.2] - 2026-01-31

### 修复
- 🐛 修复代理配置区分大小写问题 (fixes #211)

## [2.2.1] - 2026-01-31

### 修复
- 🐛 **YFinance 兼容性修复** (PR #210, fixes #209)
  - 修复新版 yfinance 返回 MultiIndex 列名导致的数据解析错误

## [2.2.0] - 2026-01-31

### 新增
- 🔄 **多源回退策略增强**
  - 实现了更健壮的数据获取回退机制 (feat: multi-source fallback strategy)
  - 优化了数据源故障时的自动切换逻辑

### 修复
- 🐛 修复 analyzer 运行后无法通过改 .env 文件的 stock_list 内容调整跟踪的股票

## [2.1.14] - 2026-01-31

### 文档
- 📝 更新 README 和优化 auto-tag 规则

## [2.1.13] - 2026-01-31

### 修复
- 🐛 **Tushare 优先级与实时行情** (Fixed #185)
  - 修复 Tushare 数据源优先级设置问题
  - 修复 Tushare 实时行情获取功能

## [2.1.12] - 2026-01-30

### 修复
- 🌐 修复代理配置在某些情况下的区分大小写问题
- 🌐 修复本地环境禁用代理的逻辑

## [2.1.11] - 2026-01-30

### 优化
- 🚀 **飞书消息流优化** (PR #192)
  - 优化飞书 Stream 模式的消息类型处理
  - 修改 Stream 消息模式默认为关闭，防止配置错误运行时报错

## [2.1.10] - 2026-01-30

### 合并
- 📦 合并 PR #154 贡献

## [2.1.9] - 2026-01-30

### 新增
- 💬 **微信文本消息支持** (PR #137)
  - 新增微信推送的纯文本消息类型支持
  - 添加 `WECHAT_MSG_TYPE` 配置项

## [2.1.8] - 2026-01-30

### 修复
- 🐛 修正日志中 API 提供商显示错误 (PR #197)

## [2.1.7] - 2026-01-30

### 修复
- 🌐 禁用本地环境的代理设置，避免网络连接问题

## [2.1.6] - 2026-01-29

### 新增
- 📡 **Pytdx 数据源 (Priority 2)**
  - 新增通达信数据源，免费无需注册
  - 多服务器自动切换
  - 支持实时行情和历史数据
- 🏷️ **多源股票名称解析**
  - DataFetcherManager 新增 `get_stock_name()` 方法
  - 新增 `batch_get_stock_names()` 批量查询
  - 自动在多数据源间回退
  - Tushare 和 Baostock 新增股票名称/列表方法
- 🔍 **增强搜索回退**
  - 新增 `search_stock_price_fallback()` 用于数据源全部失败时
  - 新增搜索维度：市场分析、行业分析
  - 最大搜索次数从 3 增加到 5
  - 改进搜索结果格式（每维度 4 条结果）

### 改进
- 更新搜索查询模板以提高相关性
- 增强 `format_intel_report()` 输出结构

## [2.1.5] - 2026-01-29

### 新增
- 📡 新增 Pytdx 数据源和多源股票名称解析功能

## [2.1.4] - 2026-01-29

### 文档
- 📝 更新赞助商信息

## [2.1.3] - 2026-01-28

### 文档
- 📝 重构 README 布局
- 🌐 新增繁体中文翻译 (README_CHT.md)

### 修复
- 🐛 修复 WebUI 无法输入美股代码问题
  - 输入框逻辑改成所有字母都转换成大写
  - 支持 `.` 的输入（如 `BRK.B`）

## [2.1.2] - 2026-01-27

### 修复
- 🐛 修复个股分析推送失败和报告路径问题 (fixes #166)
- 🐛 修改 CR 错误，确保微信消息最大字节配置生效

## [2.1.1] - 2026-01-26

### 新增
- 🔧 添加 GitHub Actions auto-tag 工作流
- 📡 添加 yfinance 兜底数据源及数据缺失警告

### 修复
- 🐳 修复 docker-compose 路径和文档命令
- 🐳 Dockerfile 补充 copy src 文件夹 (fixes #145)

## [2.1.0] - 2026-01-25

### 新增
- 🇺🇸 **美股分析支持**
  - 支持美股代码直接输入（如 `AAPL`, `TSLA`）
  - 使用 YFinance 作为美股数据源
- 📈 **MACD 和 RSI 技术指标**
  - MACD：趋势确认、金叉死叉信号（零轴上金叉⭐、金叉✅、死叉❌）
  - RSI：超买超卖判断（超卖⭐、强势✅、超买⚠️）
  - 指标信号纳入综合评分系统
- 🎮 **Discord 推送支持** (PR #124, #125, #144)
  - 支持 Discord Webhook 和 Bot API 两种方式
  - 通过 `DISCORD_WEBHOOK_URL` 或 `DISCORD_BOT_TOKEN` + `DISCORD_MAIN_CHANNEL_ID` 配置
- 🤖 **机器人命令交互**
  - 钉钉机器人支持 `/分析 股票代码` 命令触发分析
  - 支持 Stream 长连接模式
- 🌡️ **AI 温度参数可配置** (PR #142)
  - 支持自定义 AI 模型温度参数
- 🐳 **Zeabur 部署支持**
  - 添加 Zeabur 镜像部署工作流
  - 支持 commit hash 和 latest 双标签

### 重构
- 🏗️ **项目结构优化**
  - 核心代码移至 `src/` 目录，根目录更清爽
  - 文档移至 `docs/` 目录
  - Docker 配置移至 `docker/` 目录
  - 修复所有 import 路径，保持向后兼容
- 🔄 **数据源架构升级**
  - 新增数据源熔断机制，单数据源连续失败自动切换
  - 实时行情缓存优化，批量预取减少 API 调用
  - 网络代理智能分流，国内接口自动直连
- 🤖 Discord 机器人重构为平台适配器架构

### 修复
- 🌐 **网络稳定性增强**
  - 自动检测代理配置，对国内行情接口强制直连
  - 修复 EfinanceFetcher 偶发的 `ProtocolError`
  - 增加对底层网络错误的捕获和重试机制
- 📧 **邮件渲染优化**
  - 修复邮件中表格不渲染问题 (#134)
  - 优化邮件排版，更紧凑美观
- 📢 **企业微信推送修复**
  - 修复大盘复盘推送不完整问题
  - 增强消息分割逻辑，支持更多标题格式
  - 增加分批发送间隔，避免限流丢失
- 👷 **CI/CD 修复**
  - 修复 GitHub Actions 中路径引用的错误

## [2.0.0] - 2026-01-24

### 新增
- 🇺🇸 **美股分析支持**
  - 支持美股代码直接输入（如 `AAPL`, `TSLA`）
  - 使用 YFinance 作为美股数据源
- 🤖 **机器人命令交互** (PR #113)
  - 钉钉机器人支持 `/分析 股票代码` 命令触发分析
  - 支持 Stream 长连接模式
  - 支持选择精简报告或完整报告
- 🎮 **Discord 推送支持** (PR #124)
  - 支持 Discord Webhook 推送
  - 添加 Discord 环境变量到工作流

### 修复
- 🐳 修复 WebUI 在 Docker 中绑定 0.0.0.0 (fixed #118)
- 🔔 修复飞书长连接通知问题
- 🐛 修复 `analysis_delay` 未定义错误
- 🔧 启动时 config.py 检测通知渠道，修复已配置自定义渠道情况下仍然提示未配置问题

### 改进
- 🔧 优化 Tushare 优先级判断逻辑，提升封装性
- 🔧 修复 Tushare 优先级提升后仍排在 Efinance 之后的问题
- ⚙️ 配置 TUSHARE_TOKEN 时自动提升 Tushare 数据源优先级
- ⚙️ 实现 4 个用户反馈 issue (#112, #128, #38, #119)

## [1.6.0] - 2026-01-19

### 新增
- 🖥️ WebUI 管理界面及 API 支持（PR #72）
  - 全新 Web 架构：分层设计（Server/Router/Handler/Service）
  - 核心 API：支持 `/analysis` (触发分析), `/tasks` (查询进度), `/health` (健康检查)
  - 交互界面：支持页面直接输入代码并触发分析，实时展示进度
  - 运行模式：新增 `--webui-only` 模式，仅启动 Web 服务
  - 解决了 [#70](https://github.com/ZhuLinsen/daily_stock_analysis/issues/70) 的核心需求（提供触发分析的接口）
- ⚙️ GitHub Actions 配置灵活性增强（[#79](https://github.com/ZhuLinsen/daily_stock_analysis/issues/79)）
  - 支持从 Repository Variables 读取非敏感配置（如 STOCK_LIST, GEMINI_MODEL）
  - 保持对 Secrets 的向下兼容

### 修复
- 🐛 修复企业微信/飞书报告截断问题（[#73](https://github.com/ZhuLinsen/daily_stock_analysis/issues/73)）
  - 移除 notification.py 中不必要的长度硬截断逻辑
  - 依赖底层自动分片机制处理长消息
- 🐛 修复 GitHub Workflow 环境变量缺失（[#80](https://github.com/ZhuLinsen/daily_stock_analysis/issues/80)）
  - 修复 `CUSTOM_WEBHOOK_BEARER_TOKEN` 未正确传递到 Runner 的问题

## [1.5.0] - 2026-01-17

### 新增
- 📲 单股推送模式（[#55](https://github.com/ZhuLinsen/daily_stock_analysis/issues/55)）
  - 每分析完一只股票立即推送，不用等全部分析完
  - 命令行参数：`--single-notify`
  - 环境变量：`SINGLE_STOCK_NOTIFY=true`
- 🔐 自定义 Webhook Bearer Token 认证（[#51](https://github.com/ZhuLinsen/daily_stock_analysis/issues/51)）
  - 支持需要 Token 认证的 Webhook 端点
  - 环境变量：`CUSTOM_WEBHOOK_BEARER_TOKEN`

## [1.4.0] - 2026-01-17

### 新增
- 📱 Pushover 推送支持（PR #26）
  - 支持 iOS/Android 跨平台推送
  - 通过 `PUSHOVER_USER_KEY` 和 `PUSHOVER_API_TOKEN` 配置
- 🔍 博查搜索 API 集成（PR #27）
  - 中文搜索优化，支持 AI 摘要
  - 通过 `BOCHA_API_KEYS` 配置
- 📊 Efinance 数据源支持（PR #59）
  - 新增 efinance 作为数据源选项
- 🇭🇰 港股支持（PR #17）
  - 支持 5 位代码或 HK 前缀（如 `hk00700`、`hk1810`）

### 修复
- 🔧 飞书 Markdown 渲染优化（PR #34）
  - 使用交互卡片和格式化器修复渲染问题
- ♻️ 股票列表热重载（PR #42 修复）
  - 分析前自动重载 `STOCK_LIST` 配置
- 🐛 钉钉 Webhook 20KB 限制处理
  - 长消息自动分块发送，避免被截断
- 🔄 AkShare API 重试机制增强
  - 添加失败缓存，避免重复请求失败接口

### 改进
- 📝 README 精简优化
  - 高级配置移至 `docs/full-guide.md`

## [1.3.0] - 2026-01-12

### 新增
- 🔗 自定义 Webhook 支持
  - 支持任意 POST JSON 的 Webhook 端点
  - 自动识别钉钉、Discord、Slack、Bark 等常见服务格式
  - 支持配置多个 Webhook（逗号分隔）
  - 通过 `CUSTOM_WEBHOOK_URLS` 环境变量配置

### 修复
- 📝 企业微信长消息分批发送
  - 解决自选股过多时内容超过 4096 字符限制导致推送失败的问题
  - 智能按股票分析块分割，每批添加分页标记（如 1/3, 2/3）
  - 批次间隔 1 秒，避免触发频率限制

## [1.2.0] - 2026-01-11

### 新增
- 📢 多渠道推送支持
  - 企业微信 Webhook
  - 飞书 Webhook（新增）
  - 邮件 SMTP（新增）
  - 自动识别渠道类型，配置更简单

### 改进
- 统一使用 `NOTIFICATION_URL` 配置，兼容旧的 `WECHAT_WEBHOOK_URL`
- 邮件支持 Markdown 转 HTML 渲染

## [1.1.0] - 2026-01-11

### 新增
- 🤖 OpenAI 兼容 API 支持
  - 支持 DeepSeek、通义千问、Moonshot、智谱 GLM 等
  - Gemini 和 OpenAI 格式二选一
  - 自动降级重试机制

## [1.0.0] - 2026-01-10

### 新增
- 🎯 AI 决策仪表盘分析
  - 一句话核心结论
  - 精确买入/止损/目标点位
  - 检查清单（✅⚠️❌）
  - 分持仓建议（空仓者 vs 持仓者）
- 📊 大盘复盘功能
  - 主要指数行情
  - 涨跌统计
  - 板块涨跌榜
  - AI 生成复盘报告
- 🔍 多数据源支持
  - AkShare（主数据源，免费）
  - Tushare Pro
  - Baostock
  - YFinance
- 📰 新闻搜索服务
  - Tavily API
  - SerpAPI
- 💬 企业微信机器人推送
- ⏰ 定时任务调度
- 🐳 Docker 部署支持
- 🚀 GitHub Actions 零成本部署

### 技术特性
- Gemini AI 模型（gemini-3-flash-preview）
- 429 限流自动重试 + 模型切换
- 请求间延时防封禁
- 多 API Key 负载均衡
- SQLite 本地数据存储

---

[Unreleased]: https://github.com/ZhuLinsen/daily_stock_analysis/compare/v3.22.0...HEAD
[3.22.0]: https://github.com/ZhuLinsen/daily_stock_analysis/compare/v3.21.1...v3.22.0
[3.21.1]: https://github.com/ZhuLinsen/daily_stock_analysis/compare/v3.21.0...v3.21.1
[3.21.0]: https://github.com/ZhuLinsen/daily_stock_analysis/compare/v3.20.0...v3.21.0
[3.20.0]: https://github.com/ZhuLinsen/daily_stock_analysis/compare/v3.19.0...v3.20.0
[3.19.0]: https://github.com/ZhuLinsen/daily_stock_analysis/compare/v3.18.0...v3.19.0
[3.18.0]: https://github.com/ZhuLinsen/daily_stock_analysis/compare/v3.17.1...v3.18.0
[3.17.1]: https://github.com/ZhuLinsen/daily_stock_analysis/compare/v3.17.0...v3.17.1
[3.17.0]: https://github.com/ZhuLinsen/daily_stock_analysis/compare/v3.16.0...v3.17.0
[3.16.0]: https://github.com/ZhuLinsen/daily_stock_analysis/compare/v3.15.0...v3.16.0
[3.15.0]: https://github.com/ZhuLinsen/daily_stock_analysis/compare/v3.14.2...v3.15.0
[3.14.2]: https://github.com/ZhuLinsen/daily_stock_analysis/compare/v3.14.1...v3.14.2
[3.14.1]: https://github.com/ZhuLinsen/daily_stock_analysis/compare/v3.14.0...v3.14.1
[3.14.0]: https://github.com/ZhuLinsen/daily_stock_analysis/compare/v3.13.0...v3.14.0
[3.13.0]: https://github.com/ZhuLinsen/daily_stock_analysis/compare/v3.12.0...v3.13.0
[3.12.0]: https://github.com/ZhuLinsen/daily_stock_analysis/compare/v3.11.0...v3.12.0
[3.11.0]: https://github.com/ZhuLinsen/daily_stock_analysis/compare/v3.10.1...v3.11.0
[3.10.1]: https://github.com/ZhuLinsen/daily_stock_analysis/compare/v3.10.0...v3.10.1
[3.10.0]: https://github.com/ZhuLinsen/daily_stock_analysis/compare/v3.9.0...v3.10.0
[3.9.0]: https://github.com/ZhuLinsen/daily_stock_analysis/compare/v3.8.0...v3.9.0
[3.8.0]: https://github.com/ZhuLinsen/daily_stock_analysis/compare/v3.7.0...v3.8.0
[3.7.0]: https://github.com/ZhuLinsen/daily_stock_analysis/compare/v3.6.0...v3.7.0
[3.6.0]: https://github.com/ZhuLinsen/daily_stock_analysis/compare/v3.5.0...v3.6.0
[3.5.0]: https://github.com/ZhuLinsen/daily_stock_analysis/compare/v3.4.10...v3.5.0
[3.4.10]: https://github.com/ZhuLinsen/daily_stock_analysis/compare/v3.4.9...v3.4.10
[3.4.9]: https://github.com/ZhuLinsen/daily_stock_analysis/compare/v3.4.8...v3.4.9
[3.4.8]: https://github.com/ZhuLinsen/daily_stock_analysis/compare/v3.4.7...v3.4.8
[3.4.7]: https://github.com/ZhuLinsen/daily_stock_analysis/compare/v3.4.0...v3.4.7
[3.4.0]: https://github.com/ZhuLinsen/daily_stock_analysis/compare/v3.3.22...v3.4.0
[3.3.22]: https://github.com/ZhuLinsen/daily_stock_analysis/compare/v3.3.12...v3.3.22
[3.3.12]: https://github.com/ZhuLinsen/daily_stock_analysis/compare/v3.2.11...v3.3.12
[3.2.11]: https://github.com/ZhuLinsen/daily_stock_analysis/compare/v3.2.10...v3.2.11
[2.3.0]: https://github.com/ZhuLinsen/daily_stock_analysis/compare/v2.2.5...v2.3.0
[2.2.5]: https://github.com/ZhuLinsen/daily_stock_analysis/compare/v2.2.4...v2.2.5
[2.2.4]: https://github.com/ZhuLinsen/daily_stock_analysis/compare/v2.2.3...v2.2.4
[2.2.3]: https://github.com/ZhuLinsen/daily_stock_analysis/compare/v2.2.2...v2.2.3
[2.2.2]: https://github.com/ZhuLinsen/daily_stock_analysis/compare/v2.2.1...v2.2.2
[2.2.1]: https://github.com/ZhuLinsen/daily_stock_analysis/compare/v2.2.0...v2.2.1
[2.2.0]: https://github.com/ZhuLinsen/daily_stock_analysis/compare/v2.1.14...v2.2.0
[2.1.14]: https://github.com/ZhuLinsen/daily_stock_analysis/compare/v2.1.13...v2.1.14
[2.1.13]: https://github.com/ZhuLinsen/daily_stock_analysis/compare/v2.1.12...v2.1.13
[2.1.12]: https://github.com/ZhuLinsen/daily_stock_analysis/compare/v2.1.11...v2.1.12
[2.1.11]: https://github.com/ZhuLinsen/daily_stock_analysis/compare/v2.1.10...v2.1.11
[2.1.10]: https://github.com/ZhuLinsen/daily_stock_analysis/compare/v2.1.9...v2.1.10
[2.1.9]: https://github.com/ZhuLinsen/daily_stock_analysis/compare/v2.1.8...v2.1.9
[2.1.8]: https://github.com/ZhuLinsen/daily_stock_analysis/compare/v2.1.7...v2.1.8
[2.1.7]: https://github.com/ZhuLinsen/daily_stock_analysis/compare/v2.1.6...v2.1.7
[2.1.6]: https://github.com/ZhuLinsen/daily_stock_analysis/compare/v2.1.5...v2.1.6
[2.1.5]: https://github.com/ZhuLinsen/daily_stock_analysis/compare/v2.1.4...v2.1.5
[2.1.4]: https://github.com/ZhuLinsen/daily_stock_analysis/compare/v2.1.3...v2.1.4
[2.1.3]: https://github.com/ZhuLinsen/daily_stock_analysis/compare/v2.1.2...v2.1.3
[2.1.2]: https://github.com/ZhuLinsen/daily_stock_analysis/compare/v2.1.1...v2.1.2
[2.1.1]: https://github.com/ZhuLinsen/daily_stock_analysis/compare/v2.1.0...v2.1.1
[2.1.0]: https://github.com/ZhuLinsen/daily_stock_analysis/compare/v2.0.0...v2.1.0
[2.0.0]: https://github.com/ZhuLinsen/daily_stock_analysis/compare/v1.6.0...v2.0.0
[1.6.0]: https://github.com/ZhuLinsen/daily_stock_analysis/compare/v1.5.0...v1.6.0
[1.5.0]: https://github.com/ZhuLinsen/daily_stock_analysis/compare/v1.4.0...v1.5.0
[1.4.0]: https://github.com/ZhuLinsen/daily_stock_analysis/compare/v1.3.0...v1.4.0
[1.3.0]: https://github.com/ZhuLinsen/daily_stock_analysis/compare/v1.2.0...v1.3.0
[1.2.0]: https://github.com/ZhuLinsen/daily_stock_analysis/compare/v1.1.0...v1.2.0
[1.1.0]: https://github.com/ZhuLinsen/daily_stock_analysis/compare/v1.0.0...v1.1.0
[1.0.0]: https://github.com/ZhuLinsen/daily_stock_analysis/releases/tag/v1.0.0

- [chore] Draft PR preparation: branch feat/watchlist-panel cut at f9f8641, awaiting review.
