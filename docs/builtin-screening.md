# 内置规则选股引擎（A 股双低）

内置规则选股是随应用发布的确定性选股路径，作为外部 AlphaSift 选股的**显式可选补充**，默认关闭。首版交付 A 股双低策略（`dual_low` v1.2）：从全市场快照按固定硬过滤与因子权重评分，产出可解释、可复算的候选列表与运行详情。规则模式**不发起任何模型生成调用**——同步接口与后台任务路径在已配置真实可用模型的环境下均保持零出站。

策略语义 pinned 自上游 `ZhuLinsen/daily_stock_analysis` `src/services/screening/strategies/dual_low.yaml`（version 1.2，派生自 AlphaSift revision `9f522747caafd3c0b1ddb7e14d5cf44c8580b6cf`，Apache-2.0 许可，归因保留在 `src/services/screening/builtin_engine.py` 头部）。过滤、评分与风控公式按该 pinned 版本移植；本模块不复制外部 AlphaSift 包代码。许可证与归因：`src/services/screening/LICENSE`（上游同目录 Apache-2.0 副本）与根 `THIRD_PARTY_NOTICES.md`（AlphaSift 派生范围说明；仓库根 `LICENSE` 保持 MIT，仅覆盖本仓库原创代码）。快照源的 A 股市场过滤（fs 组合）与字段编号参考 akshare（MIT License）`stock_zh_a_spot_em` 的公开实现，归因见 `data_provider/akshare_fetcher.py` 注释。

## 启用与回滚

- 启用：`.env` 设 `SCREENING_BUILTIN_ENABLED=true`（或设置页开关「内置规则选股」），重启服务。与外部 AlphaSift 的 `ALPHASIFT_ENABLED` 相互独立，互不依赖。
- 使用：选股页切换到「内置引擎」，或 API 请求显式传 `engine: "builtin"`。未传 `engine` 的请求保持外部 AlphaSift 行为，旧客户端无感知。
- 未启用时内置路径返回 `403 screening_builtin_disabled`；部署 `ENABLED_MARKETS` 未含 `cn` 时在**任何取数或入队前**返回 `403 screening_market_disabled`。
- 回滚：置 `SCREENING_BUILTIN_ENABLED=false` 并重启；不影响外部选股、分析、报告与通知链路。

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

## 数据源、快照资格与时钟语义

- 快照来源：现有 `AkshareFetcher` 下的东财 clist 直连（`push2.eastmoney.com/api/qt/clist/get`，`fltt=2` 实值、短退避重试、每页超时与重试均绑定到**剩余总预算**）。分页完整性契约：首页与后续页都声明**正数且一致**的 total；跨页行以 f12 稳定标识校验唯一性——**重复/重叠页不能补足 total**；总预算在每页响应处理完成后（含最后一页）检查，超预算的部分数据明确失败；total 缺失/非正/跨页不一致、行数不符（含超出）与预算耗尽均明确报错。单源；获取失败明确报错，不静默降级。字段映射的 parser 与单位绑定在 `builtin_engine.normalize_snapshot`，端到端测试使用 raw f 字段形状 fixture。**字段映射未经真实网络探测验证**（本地直连被代理拦截）；功能保持默认关闭，live 证据待补。
- 财务口径：`pe_ttm` 取东财 clist **f115（市盈率 TTM）**，与策略阈值 `pe_ttm` 名实一致；不使用 f9（动态市盈率），不做动态口径到 TTM 语义的替换。`effective_params.pe_ttm_caliber` 与 `data_scope` 披露口径。
- A 股准入：部署级沿用统一市场准入；行级按**普通 A 股代码段白名单**判定（沪主板 600/601/603/605、科创板 688 与存托凭证 689、深主板 000/001/002/003、创业板 300/301、北交所普通股 430/920/830-839/870-879；排除 81/82/88 债券申购段）。代码归一化**只接受整体 6 位数字**，拒绝内嵌/前后缀标识符；f13 市场标志与代码前缀矛盾的行显式剔除。
- 去重：同规范代码关键值一致的重复合并保留一行（计数披露）；矛盾的重复（同码不同关键值）**整组排除**并计数。
- 时钟资格：行级供应商观测时间戳（f124，Unix 秒）——缺失或来自未来的行**不得进入筛选**并逐项披露；全部行时钟不可确认（含全部观测晚于抓取时刻的上游异常）时运行抛出 `snapshot_clock_unqualified`（424），**不得表现为空候选、通用 500 或成功**。
- 会话窗口资格：以抓取时钟经**真实交易所日历**派生当前有效会话（盘中与收盘后用当日 session；开盘前与周末/假日合法使用上一已完成 session）。行级观测必须**不早于该会话开盘且观测本地日期等于会话日**——仅比较"不早于开盘"会让周六观测或盘前观测冒充上一会话数据；交易所日盘后发布（晚于收盘）仍属于当日会话，不受影响。不属于当前有效会话的行在应用规则与排名**之前**剔除（stale_session_rows 披露），全部行过期时按上游数据过期不可用拒绝。重放（复算）使用存储的固定评估时钟，窗口与排名可复现。观测时点（供应商时钟）、抓取墙钟与实际评估时钟分开披露；观测跨度超过 4 小时披露 mixed-session。
- 相位与会话日：相位从供应商观测时钟经真实交易所日历判定（fail-closed）；会话日取自同一会话窗口（同一日历派生，无第二条会话判定路径）。引擎不消费日线，无日线相关调用。
- 数值精度：硬过滤阈值判定使用供应商**原始十进制文本**（float64 转换会把超精度字面量舍入到边界值上改变资格）；float 转换发生在资格判定之后（评分与展示）。精确文本同时进入**去重签名**——仅精确文本不同的同码重复行按矛盾重复整组排除，行序反转不影响结果；精确文本伴随列随规范化输入**持久化**并在重启复算时还原，保证资格判定跨重启一致。市场标志（f13）按数值归一化（0/0.0/1/1.0 等价），只有真正缺失的标志才跳过一致性检查。非有限数值（±Inf）在归一化边界按缺失处理，评分、风控与覆盖共用同一语义。
- 供应商文本字段（名称/行业）在归一化边界截断到结果契约长度（80 字符），超长供应商字段不会制造落库后使历史读回崩溃的运行。
- 软缺失披露：运行级 `factor_data_coverage` 给出各软因子输入在合格队列上**可联合使用**的行数（该因子全部输入齐备的行数，非各列计数取 min）；候选级 `missing_factors` 列出该候选按策略降级取中性分的因子——中性兜底不再沉默。

## 零生成保证

- 内置引擎代码路径不导入、不调用任何 LLM/LiteLLM 组件；后台任务与同步接口共用该路径。
- 回归验证：`tests/test_builtin_screening_api.py` 启动本机 loopback OpenAI 兼容服务器作为已配置模型端点（模型已配置且真实可用），同步与后台两条实际端点断言 loopback **零请求**——零出站在真实配置下成立，而非仅在未配置模型时成立。
- 内置路径不经过外部 AlphaSift 的 DSA 增强，也不触发新闻抓取。

## API 契约

- `POST /api/v1/alphasift/screen`：请求增加 `engine: "external" | "builtin"`（默认 `external`）。`max_results` 分引擎收紧：`engine=builtin` 要求严格 JSON 整数（字符串/`true` 直接 422）；`engine` 省略的外部路径保留旧 lax 收敛行为（`"1"`→1、`true`→1，不可转换值 422），旧客户端无感知。`engine=builtin` 目标校验先行：`market` 必须为 `cn`、`strategy` 必须为 `dual_low`，其他值在同步执行与后台入队前均返回 `422 screening_builtin_invalid_target`。`builtin` 响应为严格 Pydantic 模型 `BuiltinScreeningRunResultPayload`（候选模型 `BuiltinScreeningCandidate`），字段含 `persisted/requested_max_results/returned_count/funnel/filter_waterfall/qualification_counts/factor_data_coverage/snapshot_observed_at/snapshot_fetched_at/snapshot_as_of/snapshot_phase/session_date/data_scope/degradation`（三个时点字段均为带偏移 ISO，`snapshot_as_of` 为实际评估时钟）；候选含 `screen_score/final_score/pe_ttm/factor_scores/missing_factors/risk_flags/portfolio_penalty` 与规则解释 `reason`。同步、后台任务 `result` 与持久化读回三处候选形状一致，契约模型统一定义在 `src/services/screening/contract.py`，服务在**存储与返回成功之前**先经验证——结构不合格的运行不落库、不表现为成功。
- `POST /api/v1/alphasift/screen/tasks` + `GET /api/v1/alphasift/screen/tasks/{task_id}`：同一请求模型与前置校验；内置任务 `report_type=builtin_screening`，任务状态带 `engine`。外部任务查询行为不变。
- `GET /api/v1/alphasift/screen/runs[/{run_id}]`：持久化运行读回（严格模型），含当时生效参数与完整结果。
- `GET /api/v1/alphasift/status`：新增 `builtin` 块（enabled/engine/strategy/strategy_version/market）。

## 持久化与复算

运行保存在现有 SQLite（`screening_runs` 表）：按 `run_id` 幂等，保存状态、快照来源、**供应商观测时点（`snapshot_observed_at`，引擎 ISO）**与**实际评估时钟（`snapshot_as_of`，带偏移 ISO）**——两个字段各存其义，读回保持时区；另保存会话相位、交易日、漏斗与资格计数、当时生效参数（含 `requested_max_results`）、完整结果 JSON（`persisted` 状态先写入再序列化，读回含 `persisted=true`），以及**实际使用的归一化输入**（紧凑列式 JSON，`snapshot_json` 列，列清单即引擎规范快照定义 `builtin_engine.SNAPSHOT_STORE_COLUMNS`：身份、硬过滤数值列及其**精确十进制文本伴随列**、`market_flag`、行业/名称、软因子可用性与行级观测时钟）。落库失败不吞结果：响应 `persisted=false` + `persist_failed` 降级披露，日志告警；未落库的运行不可读回、不可晋升。重启复算：`BuiltinScreeningService.recompute_run(run_id)` 是唯一清晰入口——用存储的归一化输入（`builtin_engine.restore_snapshot_frame` 按同一规范定义还原，含精确文本与时区）与存储的 `snapshot_as_of` 时钟调用同一纯函数，得到相同的候选、排除码、排名与资格计数（测试覆盖超精度 PE、错误/缺失市场标志行跨重启一致），零数据/模型出站；复算不回写存储、不在 Web 暴露原始重放载荷；无独立回放端点、无平行缓存。

## Web 行为

- 选股页提供「AlphaSift 引擎 / 内置引擎」切换；**提交门槛按所选引擎**——内置模式只要求内置开关启用，外部 AlphaSift 的开关/可用性仅 gate 外部操作（热点等）。
- 内置模式下策略卡片固定展示双低策略（版本随 status 显示），提交走后台任务并轮询现有任务状态接口。
- 结果区展示引擎/版本、准入与漏斗计数、供应商观测时点与抓取墙钟（分开）、会话相位/交易日、`data_scope` 口径披露、降级与**存储失败警告**；候选表格评分列显示 `final_score`，展开详情含因子拆解、`missing_factors` 软缺失披露；规则排序的 LLM 列显示 `—`；完成的空结果渲染「本次运行无合格候选」空态，不显示外部引擎引导文案。

## 验证记录

- `python -m pytest tests/test_builtin_screening_engine.py tests/test_builtin_screening_service.py tests/test_builtin_screening_api.py tests/test_builtin_screening_contract.py tests/test_alphasift_api.py -q`（181 passed, 1 xpassed）
- `ICONTRACT_SLOW=true python -m pytest tests/test_builtin_screening_contract.py -q`
- `mypy src data_provider api bot`（0 errors）；pyright `src data_provider api bot`（0 errors）
- `cd apps/dsa-web && npx vitest run`、`npm run lint`、`npm run build`

## 范围边界与未决证据

- 不含模型重排（#187）、自选/分析写入（#181）、旧 AlphaSift 入口接管（#182）、ETF/可转债轮动。
- **待 live 验证**：东财 clist 字段映射（f115/f124/f23 等）与分页行为基于公开接口惯例、akshare 同源实现与仓库内同端点 provider 证据，本地与协调者的直连探测均被代理拦截；真实网络证据待有可达环境补充，在此之前功能保持默认关闭。
