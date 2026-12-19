# 内置规则选股引擎（A 股 pinned 策略）

内置规则选股是随应用发布的确定性选股路径，作为外部 AlphaSift 选股的显式可选补充（`SCREENING_BUILTIN_ENABLED` 默认关闭；#182 起旧配置 `ALPHASIFT_ENABLED=true` 且外部包可确认缺失时按兼容回退自动承接，见 `docs/alphasift-compat.md`）。#180 首版交付 A 股双低策略（`dual_low` v1.2）；#182 起扩展为旧 AlphaSift 的 pinned 八策略（注册表见 `src/services/screening/legacy_strategies.py`，语义见 `docs/alphasift-compat.md`），其中带日线硬过滤的策略经注入回调完成有界日线富化。规则模式**不发起任何模型生成调用**——同步接口与后台任务路径在已配置真实可用模型的环境下均保持零出站。

策略语义 pinned 自上游 `ZhuLinsen/daily_stock_analysis` `src/services/screening/strategies/dual_low.yaml`（version 1.2，派生自 AlphaSift revision `9f522747caafd3c0b1ddb7e14d5cf44c8580b6cf`，Apache-2.0 许可，归因保留在 `src/services/screening/builtin_engine.py` 头部）。过滤、评分与风控公式按该 pinned 版本移植；本模块不复制外部 AlphaSift 包代码。许可证与归因：`src/services/screening/LICENSE`（上游同目录 Apache-2.0 副本）与根 `THIRD_PARTY_NOTICES.md`（AlphaSift 派生范围说明；仓库根 `LICENSE` 保持 MIT，仅覆盖本仓库原创代码）。快照源的 A 股市场过滤（fs 组合）与字段编号参考 akshare（MIT License）`stock_zh_a_spot_em` 的公开实现，归因见 `data_provider/akshare_fetcher.py` 注释。

## 启用与回滚

- 启用：`.env` 设 `SCREENING_BUILTIN_ENABLED=true`（或设置页开关「内置规则选股」），重启服务。与外部 AlphaSift 的 `ALPHASIFT_ENABLED` 相互独立，互不依赖。
- 使用：选股页切换到「内置引擎」，或 API 请求显式传 `engine: "builtin"`。#182 起未传 `engine` 的请求按服务端生效引擎执行（`SCREENING_BUILTIN_ENABLED` / 外部适配层可用性 / 旧配置兼容回退，见 `docs/alphasift-compat.md`）；显式 `engine=external` 保持外部路径不变。
- 未启用任何引擎时内置路径返回 `403 screening_builtin_disabled`；部署 `ENABLED_MARKETS` 未含 `cn` 时在**任何取数或入队前**返回 `403 screening_market_disabled`。
- 回滚：置 `SCREENING_BUILTIN_ENABLED=false` 并重启；不影响分析、报告与通知链路。**注意**：仅 `ALPHASIFT_ENABLED=true` 的旧配置部署在外部包**可确认缺失**时，#182 兼容回退仍会让内置引擎生效——此时只关内置开关不足以回切外部，需恢复外部包在位（见 `docs/alphasift-compat.md` 的引擎解析表）。运行历史读回在任一 screening 入口启用时保持可用（回切外部仍可读既有内置历史）。

## 策略语义（pinned：dual_low v1.2）

硬过滤（全部闭区间，缺失/不可解析数据**不通过**而非当作满足）：

| 过滤器 | 阈值 | 单位 |
| --- | --- | --- |
| 排除 ST/退市 | 名称含 `ST` 或 `退` | 名称缺失按缺失处理（不通过，`removed_missing` 计数披露） |
| 成交额下限 | ≥ 50,000,000 | 元（当日） |
| PE(TTM) 区间 | 0 ≤ pe_ttm ≤ 15 | 倍（f115，TTM 口径） |
| PB 区间 | 0 ≤ pb ≤ 2.0 | 倍 |
| 总市值区间 | 50 亿 ≤ total_mv ≤ 3000 亿 | 元 |
| 价格区间 | 3 ≤ price ≤ 80 | 元 |
| 当日涨跌幅区间 | -4.5% ≤ change_pct ≤ 4.5% | % |

因子权重：value 0.34 / stability 0.20 / liquidity 0.14 / momentum 0.10 / activity 0.10 / reversal 0.06 / size 0.06（归一化后生效）。评分公式（含 `scoring_profile` 覆盖项与池内排名分）按上游 scorer 语义移植，综合分 0-100；类型化数值边界见 `builtin_engine._numeric_column`。

风控：软扣分 overlay（单日追高风险、放量异常、高换手、PE(TTM) ≤ 0、高 PB 等，按点数累计并受 12 分上限约束），不启用高风险硬否决。组合集中度：金融/地产链/周期三个桶内超过 2 只时对后续候选按 3.0 分/只软扣分（封顶 3 倍步长）。**风险与组合约束应用于全部合格队列后再截取返回 N**——封顶运行的输出是完整最终排序的前缀。

排序确定性：综合分降序 → 因子分（按权重降序）→ 证券代码升序（规范 ID 稳定打破同分），稳定归并排序；输入行顺序反转不改变输出。

结果 payload 单一结构：空结果与非空结果共用同一构造（同一漏斗形状），漏斗恒含 `returned` 阶段——空结果该阶段 `count_in=count_out=0`，不省略尾部阶段。空结果按空因区分披露，不把"无合格输入"误报为"数据齐备但均不满足阈值"：`a_share_admission_empty`（全部行在 A 股准入/市场标志判定被剔除，含全部行标志畸形）、`dedup_conflict_empty`（全部行同码矛盾重复整组排除）、`insufficient_data`（进入硬过滤但必需字段缺失）、`hard_filter_empty`（数据齐备但均不满足阈值）。

## 数据源、快照资格与时钟语义

- 快照来源：现有 `AkshareFetcher` 下的东财 clist 直连（`push2.eastmoney.com/api/qt/clist/get`，`fltt=2` 实值、短退避重试、每页超时与重试均绑定到**剩余总预算**）。分页完整性契约：首页与后续页都声明**正数且一致**的 total；跨页行以 f12 稳定标识校验唯一性——**重复/重叠页不能补足 total**；总预算在每页响应处理完成后（含最后一页）检查，超预算的部分数据明确失败；total 缺失/非正/跨页不一致、行数不符（含超出）与预算耗尽均明确报错。单源；获取失败明确报错，不静默降级。字段映射的 parser 与单位绑定在 `builtin_engine.normalize_snapshot`，端到端测试使用 raw f 字段形状 fixture。**字段映射未经真实网络探测验证**（本地直连被代理拦截）；功能保持默认关闭，live 证据待补。
- 财务口径：`pe_ttm` 取东财 clist **f115（市盈率 TTM）**，与策略阈值 `pe_ttm` 名实一致；不使用 f9（动态市盈率），不做动态口径到 TTM 语义的替换。`effective_params.pe_ttm_caliber` 与 `data_scope` 披露口径。
- A 股准入：部署级沿用统一市场准入；行级按**普通 A 股代码段白名单**判定（沪主板 600/601/603/605、科创板 688 与存托凭证 689、深主板 000/001/002/003、创业板 300/301、北交所普通股 430/920/830-839/870-879；排除 81/82/88 债券申购段）。代码归一化**只接受整体 6 位数字**，拒绝内嵌/前后缀标识符；f13 市场标志与代码前缀矛盾的行显式剔除。市场标志（f13）按三态分类：**真缺失**（null/缺键/pandas 缺失填充 NaN/空串/"nan" 占位）跳过一致性判定不计数；**数值等价**（int/float/Decimal 与 "0"/"1"/"0.0"/"1.0" 数值文本，直接与 Decimal 0/1 精确比较）正常校验；**显式畸形**（2、"2"、略大于 1 的超精度字面量、false/true 布尔、±Inf 等无法解释或超出 0/1 域的显式值）与域矛盾一并剔除并计入 `market_mismatch_rows` 披露——畸形标志不得当作缺失混过一致性检查，重放判定与原始运行一致（存储保留精确十进制文本，不做 float 舍入）。
- 去重：同规范代码关键值一致的重复合并保留一行（计数披露）；矛盾的重复（同码不同关键值）**整组排除**并计数。
- 时钟资格：行级供应商观测时间戳（f124，Unix 秒）——缺失或来自未来的行**不得进入筛选**并逐项披露；全部行时钟不可确认（含全部观测晚于抓取时刻的上游异常）时运行抛出 `snapshot_clock_unqualified`（424），**不得表现为空候选、通用 500 或成功**。
- 会话窗口资格：以抓取时钟经**真实交易所日历**派生当前有效会话（盘中与收盘后用当日 session；开盘前与周末/假日合法使用上一已完成 session）。行级观测必须**不早于该会话开盘且观测本地日期等于会话日**——仅比较"不早于开盘"会让周六观测或盘前观测冒充上一会话数据；交易所日盘后发布（晚于收盘）仍属于当日会话，不受影响。不属于当前有效会话的行在应用规则与排名**之前**剔除（stale_session_rows 披露），全部行过期时按上游数据过期不可用拒绝。重放（复算）使用存储的固定评估时钟，窗口与排名可复现。观测时点（供应商时钟）、抓取墙钟与实际评估时钟分开披露；观测跨度超过 4 小时披露 mixed-session。
- 相位与会话日：相位从供应商观测时钟经真实交易所日历判定（fail-closed）；会话日取自同一会话窗口（同一日历派生，无第二条会话判定路径）。快照策略（dual_low 等无日线过滤策略）不消费日线、无日线相关调用；带日线硬过滤的策略（volume_breakout / shrink_pullback）另见 `docs/alphasift-compat.md` 的日线 as-of（入围行观测时钟界定）与有界富化语义。
- 数值精度：provider 边界即保精度——clist 响应以 `response.json(parse_float=Decimal)` 解析，浮点字面量（如 `f115=15.000000000000000001`）在进入 DataFrame 前不被 float64 舍入；硬过滤阈值判定使用供应商**原始十进制文本**（float64 转换会把超精度字面量舍入到边界值上改变资格）；float 转换发生在资格判定之后（评分与展示）。精确文本同时进入**去重签名**——仅精确文本不同的同码重复行按矛盾重复整组排除，行序反转不影响结果；精确文本伴随列随规范化输入**持久化**（含 f13 的精确文本，未数值化列中的 Decimal 落库为精确字符串）并在重启复算时还原，保证资格判定跨重启一致。非有限数值（±Inf）在归一化边界按缺失处理，评分、风控与覆盖共用同一语义。
- 供应商文本字段（名称/行业）在归一化边界截断到结果契约长度（80 字符），超长供应商字段不会制造落库后使历史读回崩溃的运行。
- 软缺失披露：运行级 `factor_data_coverage` 给出各软因子输入在合格队列上**可联合使用**的行数（该因子全部输入齐备的行数，非各列计数取 min）；候选级 `missing_factors` 列出该候选按策略降级取中性分的因子——中性兜底不再沉默。

## 零生成保证

- 内置引擎代码路径不导入、不调用任何 LLM/LiteLLM 组件；后台任务与同步接口共用该路径。
- 回归验证：`tests/test_builtin_screening_api.py` 启动本机 loopback OpenAI 兼容服务器作为已配置模型端点（模型已配置且真实可用），同步与后台两条实际端点断言 loopback **零请求**——零出站在真实配置下成立，而非仅在未配置模型时成立。
- 内置路径不经过外部 AlphaSift 的 DSA 增强，也不触发新闻抓取。

## API 契约

- `POST /api/v1/alphasift/screen`：请求增加 `engine: "external" | "builtin"`。`engine` **省略时按服务端生效引擎执行**（共享解析：显式内置开关 / 外部适配层可用性 / 旧配置兼容回退，见 `docs/alphasift-compat.md`；并非固定默认 external——仅未启用任何引擎时保持旧 403/424 默认外部语义）。`max_results` 分引擎收紧：`engine=builtin` 要求严格 JSON 整数（字符串/`true` 直接 422）；`engine` 省略且外部生效的路径保留旧 lax 收敛行为（`"1"`→1、`true`→1，不可转换值 422），旧客户端无感知。`engine=builtin` 目标校验先行：`market` 必须为 `cn`、`strategy` 必须为 pinned 注册表内的策略（#182 起共八策略，dual_low 仅是其中之一），其他值在同步执行与后台入队前均返回 `422 screening_builtin_invalid_target`。`builtin` 响应为严格 Pydantic 模型 `BuiltinScreeningRunResultPayload`（候选模型 `BuiltinScreeningCandidate`），字段含 `persisted/requested_max_results/returned_count/funnel/filter_waterfall/qualification_counts/factor_data_coverage/snapshot_observed_at/snapshot_fetched_at/snapshot_as_of/snapshot_phase/session_date/data_scope/degradation`（三个时点字段均为带偏移 ISO，`snapshot_as_of` 为实际评估时钟）；候选含 `screen_score/final_score/pe_ttm/factor_scores/missing_factors/risk_flags/portfolio_penalty` 与规则解释 `reason`。兼容内置响应在严格契约之外为旧客户端附加 `score`（= `final_score` 的 REST 别名投影）：**同步响应与后台任务 `result` 携带该投影，持久化历史读回保持严格形状（无 `score` 键）**。契约模型统一定义在 `src/services/screening/contract.py`，服务在**存储与返回成功之前**先经验证——结构不合格的运行不落库、不表现为成功。
- `POST /api/v1/alphasift/screen/tasks` + `GET /api/v1/alphasift/screen/tasks/{task_id}`：同一请求模型与前置校验；内置任务 `report_type=builtin_screening`，任务状态带 `engine`。显式 `engine=builtin` 与同步路径共用同一执行门（显式开关或实际兼容生效；legacy-only + 已装/异常外部在提交前 403，不产生任务）。外部任务查询行为不变。
- `GET /api/v1/alphasift/screen/runs[/{run_id}]`：持久化运行读回（严格模型），含当时生效参数与完整结果。
- `GET /api/v1/alphasift/status`：新增 `builtin` 块（enabled/engine/strategy/strategy_version/market）。

## 持久化与复算

运行保存在现有 SQLite（`screening_runs` 表）：按 `run_id` 幂等，保存状态、快照来源、**供应商观测时点（`snapshot_observed_at`，引擎 ISO）**与**实际评估时钟（`snapshot_as_of`，带偏移 ISO）**——两个字段各存其义，读回保持时区；另保存会话相位、交易日、漏斗与资格计数、当时生效参数（含 `requested_max_results`）、完整结果 JSON（`persisted` 状态先写入再序列化，读回含 `persisted=true`），以及**实际使用的归一化输入**（紧凑列式 JSON，`snapshot_json` 列，列清单即引擎规范快照定义 `builtin_engine.SNAPSHOT_STORE_COLUMNS`：身份、硬过滤数值列及其**精确十进制文本伴随列**、`market_flag`、行业/名称、软因子可用性与行级观测时钟）。落库失败不吞结果：响应 `persisted=false` + `persist_failed` 降级披露，日志告警；未落库的运行不可读回、不可晋升。重启复算：`BuiltinScreeningService.recompute_run(run_id)` 是唯一清晰入口——用存储的归一化输入（`builtin_engine.restore_snapshot_frame` 按同一规范定义还原，含精确文本与时区）与存储的 `snapshot_as_of` 时钟调用同一纯函数，得到相同的候选、排除码、排名与资格计数（测试覆盖超精度 PE、错误/缺失市场标志行跨重启一致），零数据/模型出站；复算不回写存储、不在 Web 暴露原始重放载荷；无独立回放端点、无平行缓存。

## Web 行为

- 选股页提供「AlphaSift 引擎 / 内置引擎」切换；**提交门槛按所选引擎**——内置模式只要求内置开关启用，外部 AlphaSift 的开关/可用性仅 gate 外部操作（热点等）。
- 选股页策略区展示所选引擎的目录清单：内置引擎为 pinned 八策略（含 dual_low），外部引擎为 `list_strategies` 真实目录；引擎切换按所选引擎加载各自目录。服务端清单未载入时内置模式保留双低卡兜底。提交走后台任务并轮询现有任务状态接口。
- 结果区展示引擎/版本、准入与漏斗计数、供应商观测时点与抓取墙钟（分开）、会话相位/交易日、`data_scope` 口径披露、降级与**存储失败警告**；候选表格评分列显示 `final_score`，展开详情含因子拆解、`missing_factors` 软缺失披露；规则排序的 LLM 列显示 `—`；完成的空结果渲染「本次运行无合格候选」空态，不显示外部引擎引导文案。

## 验证记录

- `python -m pytest tests/test_builtin_screening_engine.py tests/test_builtin_screening_service.py tests/test_builtin_screening_api.py tests/test_builtin_screening_contract.py tests/test_alphasift_api.py -q`（181 passed, 1 xpassed）
- `ICONTRACT_SLOW=true python -m pytest tests/test_builtin_screening_contract.py -q`
- `mypy src data_provider api bot`（0 errors）；pyright `src data_provider api bot`（0 errors）
- `cd apps/dsa-web && npx vitest run`、`npm run lint`、`npm run build`

## 模型重排（#187：可降级的原生模型重排）

规则引擎仍是唯一候选来源与默认排序；模型重排是**逐请求显式 opt-in** 的可选步骤，不改变成员集合、晋升资格与规则指标（漏斗、瀑布、分数、覆盖全部保留）。

- **请求 opt-in**：`POST /screen` 与 `/screen/tasks` 请求的 `enable_model_rerank` 为 `StrictBool`（全引擎严格，`"true"`/`1` 等 lax 值一律 422——builtin 默认部署下省略 engine 的请求也不会因收敛误触付费请求）；默认 False，规则模式零模型调用不变。Web 选股页内置模式提供「模型重排」勾选（默认关，true-only 请求形状：未勾选不携带该字段）。`engine=external` 下 opt-in 显式 422（`screening_model_rerank_unsupported`），不静默忽略。
- **候选集合**：规则轮最终 `candidates`（已过全部硬过滤[含 ST]、软风险叠加、组合约束与 `max_results` 截断）。当前 pinned 策略无已启用硬风险否决谓词（`RISK_VETO_HIGH=False` 仅为参数披露），全部现有硬约束天然先于模型 prompt；重排只接收该集合的精确排列，不查新数据、不发明分数（采纳时 `final_score`/`screen_score` 保持规则分，只有顺序与 `rank` 变化）。
- **统一生成入口**：仅经原生传输（`LLM_NATIVE_TRANSPORT=native` 的已验证形态：openai 兼容 + 显式 api_base）发起**一次逻辑重排尝试**——沿用既有传输语义，传输 failover（同别名备用部署）与参数恢复重试可能产生多于一次物理请求，每个物理请求各有一条逐笔审计行；与既有路径共享并发名额与调用预算，不新增 LiteLLM 回退路径。路由不可用（传输未启用/模型别名缺失/形态不接管）时不出站，返回同轮规则序并披露 `unavailable`。审计 entry=`screen_rerank`：出站即有逐笔用量行，与普通报告入口同一规则。用量 presence 语义与全局一致：供应商显式零值与仅报 `total_tokens`（归一化 0 或正数）都是已知用量（行 `completeness=partial/known`），缺报=normalized NULL 的未知行；任一参与归一/落库的计数（入站接受字段或派生总量）超过 SQLite 有符号 64 位可存上限的供应商载荷同样归一为 unknown（`invalid_provider_usage`，normalized 全 NULL、原始载荷随行保留；无关明细字段保持原样，不使合法核心用量失效），审计行不因写入溢出丢失，也不冒充已知零。
- **紧凑响应与精确校验**：请求只带 `code/name/screen_score/industry/factor_scores`（既有字段）；prompt 向模型请求 `{"order": [全部候选代码的完整排列], "summary": "不超过100字的排序依据"}`，公共/存储侧的 `summary` 硬上界是 300 字符（有效时超长截断）。严格 `json.loads`（仅剥一层 Markdown 围栏，不用宽容修复；超过解析上界、病态深嵌套或**对象重复键**——任一键位出现两次，含 `order`/`summary`/嵌套对象——按畸形拒绝，不冒泡、不做「后键覆盖」的猜测采纳）；未知码、重复码、漏报、畸形 JSON/形状一律拒绝——**数量恰好等于候选数的表面满覆盖也不例外**（未知/重复可能顶替应出现的候选）。`summary` 是采纳条件的数据校验：缺失、空白、非字符串或含不可序列化字符（wire 转义的孤立代理对）都拒绝回退，不做清洗采纳。拒绝原因只报数量，不回显模型返回的外来标识。
- **终结状态 fail-closed（只认 stop）**：只有 owning attempt（本次逻辑运行内产出返回内容的物理请求，返回后立即读取，无陈旧上下文）被供应商标记为观察到的 `finish_reason=stop` 才可能采纳。`length`/`content_filter`（截断）、缺失/null/`tool_calls`/未知终结状态一律拒绝——完整 JSON 不构成豁免，统一回退同轮规则序并披露 `fallback_truncated` 与稳定的脱敏原因。回退原因不携带供应商原始终结文本：只原样显示已知终结枚举（`length`/`content_filter`/`tool_calls`/`function_call`），缺失显示「缺失」，其余任何值（含 wire 转义的畸形 Unicode）一律显示「未知」，避免畸形字符经持久化/序列化打挂严格契约并丢掉已出站已记账的回退结果。
- **回退语义**：超时（`fallback_timeout`）、供应商失败（`fallback_provider_error`）、校验失败（`fallback_invalid_response`）、非成功终结（`fallback_truncated`）、路由不可用（`unavailable`）、空池（`no_candidates`）都保留同轮规则顺序并附准确原因；**绝不为失败结果重跑规则引擎**。typed `rerank` 状态块是唯一权威的用户解释：模型回退不再向 generic `degradation` 追加机器编码条目，baseline 的市场/数据类披露与复算分叉披露不受影响。采用（`applied`）是成功结局，不追加 degradation。
- **attempt 证据**：结果 `rerank.attempts` 携带同一逻辑运行内**全部**物理 attempt 的脱敏摘要（含 503→备用成功、排队超时零出站等情形，无数量上限：有界 failover 链的完整证据不得让契约验证把整轮筛选变失败；`usage_known` 与 canonical attempt 汇总/审计行 completeness 同源——任一可归一化核心用量（显式零、仅 total）即 known，`usage_record_id` 链接既有 llm_usage 逐笔行，不重复记账）。`rerank.model` 是实际出站 wire 模型。`rerank` 是可选 additive 键：纯规则运行与旧记录该字段为 `null`（缺省），仅显式请求重排的运行携带状态块。
- **持久化与复算（规则序存储 + 采用序元数据）**：存储的 `result` 始终是规则形状——候选保持规则序、`llm_ranked=false`、`ranking_mode="factor"`（候选列表只存一份）；applied 时采用序以紧凑 `rerank.order`（代码从高到低、恰好一次）作为 additive 元数据写入 `rerank` 状态块。live 公共结果、`GET /screen/runs` 列表/详情与重启复算共用同一投影 `project_adopted_result`：present 状态块先按现行严格 schema 校验——`order` 与候选集合精确一致（长度相等且集合相等）时恢复采用序、重编 rank 并把顶层/候选级旗标置真；元数据缺失/畸形（如 supplemental 字段被替换成对象，会让旧实现的历史读回在严格序列化处 HTTP 500）或与候选集合不一致（重复码顶替缺失码等）时投影为 plain rules——清除状态块（存储侧 audit 证据不变）、保持规则序并披露 `model_rerank_metadata_diverged`；有效非 applied 块（回退/不可用）原样保留状态与原因。重启复算 `recompute_run` 读同一原始存储行（非投影形状）做重排 overlay：确定性规则重放后按存储采用序恢复（复算集合与存储不一致时保持复算规则序并披露 `model_rerank_replay_diverged`），损坏元数据同样如实给出分叉披露而非静默丢失，全程零模型调用。
- **Web 行为**：结果区「规则排序（零生成调用）」仅在无 rerank 块（纯规则运行）时显示；rerank 存在但未采纳时显示「规则排序＋未采纳」（回退可能已出站计费，不得声称零请求）并只展示可读原因，机器状态码（`fallback_*`）留在数据契约不面向用户。采用结果的结果介绍如实说明「候选顺序为已采用的模型重排结果，评分与因子披露仍来自内置固定规则」；回退原因不再在 generic 降级区重复出现（baseline 降级保持原样）。

**回滚边界**（持久化采用序与旧版本契约）：

- **正常回滚 = 按次关闭功能**：不勾选「模型重排」（或请求不带 `enable_model_rerank`）即可回到纯规则行为；已持久化的采用序 run 仍可被当前版本读回（采用序来自投影），规则 run 与历史形状不变。不需要 schema 迁移或额外配置开关。
- **代码回退 + 保留 SQLite 是安全边界**：存储形状恒为规则序 + false 旗标 + `ranking_mode="factor"`（采用序只是 `rerank` 块内的 additive 元数据，旧 reader 按未知键忽略），因此旧版本（dev 上 `ranking_mode=Literal["factor"]`、`llm_ranked=Literal[False]`，候选级同样为 `Literal[False]`）读回混合历史（规则行 + applied 行）都能通过契约验证并看到真实规则序。重新部署当前版本后，同一历史恢复显示采用序。ec75a964 的预览行（`llm_ranked=true`、无 `order` 元数据）只存在于未发布的 scratch 库，不做迁移：当前代码读回时投影为 plain rules 并披露 `model_rerank_metadata_diverged`。

## 范围边界与未决证据

- 不含 ETF/可转债轮动。自选/分析写入（#181，见下方「候选晋升」）、旧 AlphaSift 入口接管（#182，见 `docs/alphasift-compat.md`）与模型重排（#187，见上方「模型重排」）已交付。
- **待 live 验证**：东财 clist 字段映射（f115/f124/f23 等）与分页行为基于公开接口惯例、akshare 同源实现与仓库内同端点 provider 证据，本地与协调者的直连探测均被代理拦截；真实网络证据待有可达环境补充，在此之前功能保持默认关闭。模型重排的 failover/截断/用量证据经本机回环真实 HTTP 服务器与协调者独立真实 Uvicorn/SQLite 验证；真实外部模型端点的最终验收由维护者按发布流程另行执行。

## 候选晋升（#181：自选与分析写入）

已持久化的内置运行（engine=builtin、`persisted=true`）的合格候选可显式晋升——加入自选或提交**现有**分析任务。筛选与复算路径不经过晋升，不产生任何写入；promotion 本身不做行情/新闻/模型请求（分析动作产出的报告走现有分析任务全链路）。

### API 契约

- `POST /api/v1/alphasift/screen/runs/{run_id}/promote`：请求 `{action: "watchlist" | "analysis", codes: [原始码, ...]}`（1–50 个，元素 1–32 字符，strict JSON）。响应为逐码稳定结果 `{run_id, action, session_date, items: [{code（canonical 形态，畸形输入允许空串）, requested_code, status, task_id?, existing_task_id?, reason?}], added/submitted/duplicate/already_promoted/rejected 各计数}`。
- 逐码 `status`：`added`（新加入自选）/ `submitted`（新分析任务）/ `duplicate`（已在自选，或同码任务在跑含其他入口提交的 in-flight）/ `already_promoted`（该操作已产出过报告，带原任务 ID 即报告 query_id）/ `rejected`（`reason`：`not_in_run`/`market_disabled`/`invalid_code`）。等价码变体（`600519`、`SH600519`、`600519.SH`）收敛为同一条结果。
- 运行级错误码：`403 screening_builtin_disabled`、`404 screening_run_not_found`、`410 screening_run_expired`、`409 config_version_conflict`（自选合并重试耗尽，与 settings 同形含 `current_config_version`）、`503 promotion_ledger_unavailable`（账本判定/写入失败，未提交任何请求）、`422`（请求形状：空 codes、>50、非法 action、非字符串元素）。认证沿用全局中间件：未认证 401 且零副作用。**晋升门与读回门不同宽**：晋升保持严格 `SCREENING_BUILTIN_ENABLED` 显式开关（兼容回退只授权筛选与历史读取，不开放自选/分析写入；legacy-only + 外部缺失的部署读回可用但晋升 403，见 `docs/alphasift-compat.md`）。

### 服务端资格：页面数据不作依据

- run 必须存在且为内置引擎持久化运行；`run.session_date` 必须等于当前有效会话日（`builtin_engine.effective_session_date`，真实交易日历：盘中/收盘后为当日 session，盘前与非交易日为上一已完成 session——周五的 run 周六仍可晋升）。会话滚动后旧 run 的快照不再代表当前会话，晋升拒绝（410）。
- 请求码经 canonical 归一（去交易所前后缀、统一大写）后必须命中该 run 存储结果中的候选；页面提供的行情、风险标记、评分或元数据一律不作权限或资格依据。候选码在自选已存在也不构成晋升资格（`not_in_run`）。
- 单请求 distinct 规范码上限 50，与现有 `/analyze` 批量准入一致；不新增全局自选规模上限。

### analysis 幂等（pinned）

- 同一晋升操作 =（run_id, action, 规范码）。操作级幂等由 SQLite 账本 `screening_promotions`（`UNIQUE(run_id, action, code)`）承载，**不依赖**队列的 in-flight 去重：
  - 任务在队列且处于 pending/processing → `duplicate`（带 existing_task_id）；
  - 任务完成、或队列内存清空（服务重启）后账本行经分析历史确认有报告 → `already_promoted`，不创建第二份报告；
  - 任务失败/取消且历史确认无报告 → 同操作重放提交并覆盖账本 task_id；
  - 队列已有其他入口（如普通 `/analyze`）提交的同码 in-flight 任务 → `duplicate` 并记账，该任务完成后同操作重试指向它，不产生第二份报告；
  - 不同 run 是新的显式操作，不受账本约束，按既有队列准入语义正常提交。普通分析入口行为不变（终态后可重新分析）。
- **凭据原子性**：`AnalysisTaskQueue.submit_tasks_batch` 新增可选 `admission_callback`——在本批任务 ID 与重复项全部确定之后、任何作业开始执行之前、`_data_lock` 临界区内被调用一次（含仅重复的批次）；晋升在该回调内以**单事务**写入全部 accepted+duplicate 凭据（`ScreeningPromotionRepository.record_many`）。写失败走既有整批回滚：零作业运行、零模型请求，请求以 503 结束，可安全重试。标准调用方不传该参数，行为不变。
- **并发同操作**：账本读 → 凭据写 → 入队整个 handoff 在晋升服务进程级临界区内串行；快速完成的任务不会在账本行可见前被并发请求重复入队。多实例部署本就有单进程约束（见大盘复盘接口同款说明）。

### 与 settings / 自选编辑的并发契约

- `ConfigManager.apply_updates` 支持 `expected_version`：在 mutation lock 内做版本 CAS，过期提交抛 `ConfigConflictError`（定义在契约层 `src.core.config_manager`，服务层单类 re-export——API 捕获的类与 lock 时冲突实际抛出的类一致）。
- `ConfigManager.read_snapshot` 一次锁内捕获（config map, config_version, updated_at）：设置页读回（GET）与 STOCK_LIST 突变共用同一一致快照，杜绝「旧列表 + 新版本」配对绕过 CAS。
- STOCK_LIST 突变收敛为 `SystemConfigService.mutate_stock_list`：自选 add/remove 与晋升共用——单快照读 + 幂等合并（HK 5 位/US 大小写等价匹配同现有 watchlist 语义，新码保留原始输入形态）+ 版本冲突时以最新快照重读合并重试。基准列表取与设置 GET 相同的 effective 值解析：显式保存值优先（显式保存的空列表覆盖运行时注入），`STOCK_LIST` 未持久化时回退 Docker 进程环境注入的运行时值——突变不会把运行时注入的列表整体替换成只含新码的列表。与 settings 编辑并发时**两个被接受的编辑都保留**；重试上限（4 次）内仍冲突返回 409，成功写幸存。
- 晋升端点注入 app 生命周期的共享 `SystemConfigService`（`api.deps.get_system_config_service`），与 settings/watchlist 共享同一 ConfigManager 的锁与 CAS 边界。

### Web 行为

- 选股页内置结果区：已持久化运行显示候选选择列（行选择 + 晋升工具栏全选，与「加入自选」「提交分析」按钮同区）与「加入自选」「提交分析」按钮；外部引擎候选无服务端 run 身份，不显示晋升控件。
- 晋升请求进行中锁定选择控件（含全选）；全选在候选超过 50 时截断到前 50 并提示（与单请求上限一致，避免不透明 422）。
- 新筛选运行替换结果时清空过期选择并丢弃飞行中旧请求的响应反馈（按 run ID 判定）；晋升反馈逐码展示计数、拒绝原因（含原始码）、analysis 的任务 ID 与「到首页查看进度与报告」链接。

### 验证记录

- `python -m pytest tests/test_config_manager_cas.py tests/test_stock_list_mutation.py tests/test_config_write_race.py tests/test_stock_watchlist_api.py tests/test_system_config_api.py tests/test_screening_promotion_service.py tests/test_screening_promotion_api.py -q`（全绿）
- `python -m pytest tests/test_screening_promotion_flow.py -q`（真实 uvicorn + 已配置 loopback 模型 + 合成行情回放：401 无副作用、真实报告入历史、完成/重启后重试零第二份、promote 与 settings 真实交错，全绿）
- `cd apps/dsa-web && npx vitest run src/pages/__tests__/StockScreeningPage.test.tsx`（28 passed）、`npm run lint`、`npm run build`
- 类型检查见交付说明（mypy/pyright 改动模块）。
