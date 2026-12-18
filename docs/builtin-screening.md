# 内置规则选股引擎（A 股双低）

内置规则选股是随应用发布的确定性选股路径，作为外部 AlphaSift 选股的**显式可选补充**，默认关闭。首版交付 A 股双低策略（`dual_low` v1.2）：从全市场快照按固定硬过滤与因子权重评分，产出可解释、可复算的候选列表与运行详情。规则模式**不发起任何模型生成调用**——同步接口与后台任务路径在已配置有效模型的环境下均保持零生成。

策略语义 pinned 自上游 `ZhuLinsen/daily_stock_analysis` `src/services/screening/strategies/dual_low.yaml`（version 1.2，派生自 AlphaSift revision `9f522747caafd3c0b1ddb7e14d5cf44c8580b6cf`，Apache-2.0 许可，归因保留在 `src/services/screening/builtin_engine.py` 头部）。过滤、评分与风控公式按该 pinned 版本移植；本模块不复制外部 AlphaSift 包代码。

## 启用与回滚

- 启用：`.env` 设 `SCREENING_BUILTIN_ENABLED=true`（或设置页开关「内置规则选股」），重启服务。与外部 AlphaSift 的 `ALPHASIFT_ENABLED` 相互独立，互不依赖。
- 使用：选股页切换到「内置引擎」，或 API 请求显式传 `engine: "builtin"`。未传 `engine` 的请求保持外部 AlphaSift 行为，旧客户端无感知。
- 未启用时内置路径返回 `403 screening_builtin_disabled`。
- 回滚：置 `SCREENING_BUILTIN_ENABLED=false` 并重启；不影响外部选股、分析、报告与通知链路。

## 策略语义（pinned：dual_low v1.2）

硬过滤（全部闭区间，缺失/不可解析数据**不通过**而非当作满足）：

| 过滤器 | 阈值 | 单位 |
| --- | --- | --- |
| 排除 ST/退市 | 名称含 `ST` 或 `退` | 名称缺失不匹配（放行） |
| 成交额下限 | ≥ 50,000,000 | 元（当日） |
| PE 区间 | 0 ≤ pe ≤ 15 | 口径见下节 |
| PB 区间 | 0 ≤ pb ≤ 2.0 | 倍 |
| 总市值区间 | 50 亿 ≤ total_mv ≤ 3000 亿 | 元 |
| 价格区间 | 3 ≤ price ≤ 80 | 元 |
| 当日涨跌幅区间 | -4.5% ≤ change_pct ≤ 4.5% | % |

因子权重：value 0.34 / stability 0.20 / liquidity 0.14 / momentum 0.10 / activity 0.10 / reversal 0.06 / size 0.06（归一化后生效）。评分公式（含 `scoring_profile` 覆盖项与池内排名分）按上游 scorer 语义移植，综合分 0-100。

风控：软扣分 overlay（单日追高风险、放量异常、高换手、PE ≤ 0、高 PB 等，按点数累计并受 12 分上限约束），不启用高风险硬否决。组合集中度：金融/地产链/周期三个桶内超过 2 只时对后续候选按 3.0 分/只软扣分（封顶 3 倍步长）。

排序确定性：综合分降序 → 因子分（按权重降序）→ 证券代码升序，稳定归并排序；同分候选按代码稳定打破，相同快照 + 相同策略版本重放结果逐字段一致。

## 数据源、快照资格与口径披露

- 快照来源：现有 `AkshareFetcher` 下的东方财富全市场 A 股快照（`ak.stock_zh_a_spot_em`，有限超时子进程调用）。首版为单源，获取失败明确报错，不静默降级。
- A 股准入：沿用统一市场准入（`ENABLED_MARKETS` 必须包含 `cn`）；行级按**普通 A 股代码段白名单**判定（`is_ordinary_a_share_code`）：沪主板 600/601/603/605、科创板 688 与存托凭证 689、深主板 000/001/002/003、创业板 300/301、北交所普通股 430/920/830-839/870-879。可转债（110/113/127 等）、ETF/基金（5/15/16 段）、B 股（900/200）、北交债券/优先股（81/82）、申购段（889）等非股票证券一律剔除并计入漏斗。`_market_tag` 只识别境外市场，不作为普通股准入依据。
- 快照会话：相位取自交易所日历（`infer_market_phase`，fail-closed）；交易日取最新可复用的已完成交易日（`get_effective_trading_date`），**不是本机抓取墙钟**。会话状态未知时在 `degradation` 披露 `snapshot_session_unknown`。
- 因子数据范围：全部来自快照时点字段，引擎不消费日线，因此不存在晚于快照或未完成的日线输入；每次运行的 `data_scope` 字段以用户可读文本披露来源、观测时点、会话与交易日。
- **PE 口径（已知缺口，待协调者复审）**：东财 spot 接口的 `市盈率-动态` 为动态市盈率（f9），**不是 PE(TTM)**（该接口不返回 f115）。本批沿用 pinned 快照源的动态口径，未改标为 TTM；`effective_params.pe_ratio_caliber`（`eastmoney_dynamic_pe_f9`）与 `data_scope` 明确披露该口径。若后续接入已验证的 TTM 全市场源，再按策略阈值 `pe_ttm` 的名义口径替换。

## 零生成保证

- 内置引擎代码路径不导入、不调用任何 LLM/LiteLLM 组件；后台任务与同步接口共用该路径。
- 回归验证：`tests/test_builtin_screening_api.py` 在配置有效模型（`litellm_model` + API key）的环境下，以哨兵监视 `litellm.completion`，分别通过同步接口与后台任务端点断言零生成调用。
- 内置路径不经过外部 AlphaSift 的 DSA 增强（`_enrich_candidates_with_dsa`），也不触发新闻抓取。

## API 契约

- `POST /api/v1/alphasift/screen`：请求增加 `engine: "external" | "builtin"`（默认 `external`，严格 Literal 校验）。`engine=builtin` 时目标校验先行：`market` 必须为 `cn`、`strategy` 必须为 `dual_low`，其他值在同步执行与后台入队前均返回 `422 screening_builtin_invalid_target`，不会被静默忽略；`external` 路径保持既有行为不变。`builtin` 响应含 `engine/strategy_version/funnel/filter_waterfall/eligible_count/snapshot_source/snapshot_as_of/snapshot_phase/session_date/data_scope/effective_factor_weights/degradation` 等载荷；候选含 `factor_scores/risk_flags/risk_penalty/risk_level/portfolio_penalty` 与规则解释 `reason`。
- `POST /api/v1/alphasift/screen/tasks` + `GET /api/v1/alphasift/screen/tasks/{task_id}`：同一请求模型与同一目标校验；内置任务使用 `report_type=builtin_screening`，任务状态响应带 `engine` 字段。现有外部任务（`alphasift_screen`）查询行为不变。
- `GET /api/v1/alphasift/screen/runs`：内置运行历史列表（严格 Pydantic 响应模型，`strict/frozen/validate_assignment`）。
- `GET /api/v1/alphasift/screen/runs/{run_id}`：单次运行读回，含当时生效参数（`params`：硬过滤阈值、因子权重、scoring/risk/portfolio profile、`pe_ratio_caliber`、引擎版本）与完整结果（`result`）。
- `GET /api/v1/alphasift/status`：新增 `builtin` 块（enabled/engine/strategy/strategy_version/market）。

## 持久化

运行结果保存在现有 SQLite（`screening_runs` 表，`src/storage.py` + `src/repositories/screening_repo.py`）：按 `run_id` 幂等，保存状态、快照来源/时点/会话/交易日、漏斗计数、当时生效参数与完整结果 JSON。落库失败不吞掉运行结果：响应中披露 `persist_failed` 降级并记录告警日志。无平行文件缓存、无独立回放路由；复算通过保存的快照语义（确定性纯函数 `run_screen`）与读回契约覆盖。

## Web 行为

- 选股页提供「AlphaSift 引擎 / 内置引擎」切换；内置开关未启用时该选项禁用并提示配置项。
- 内置模式下策略卡片固定展示双低策略（版本随 status 显示），提交走后台任务并轮询现有任务状态接口。
- 结果区展示引擎/版本、准入与漏斗计数、快照来源/观测时点/会话/交易日、`data_scope` 口径披露与降级提示；候选卡片复用现有因子拆解展示。

## 验证记录

- `python -m pytest tests/test_builtin_screening_engine.py tests/test_builtin_screening_service.py tests/test_builtin_screening_api.py -q`
- `ICONTRACT_SLOW=true python -m pytest tests/test_builtin_screening_contract.py -q`
- `python -m pytest tests/test_alphasift_api.py tests/test_config_registry.py tests/test_config_env_compat.py tests/test_system_config_service.py -q`（外部 AlphaSift 与配置回归）
- `cd apps/dsa-web && npx vitest run`、`npm run lint`、`npm run build`

## 范围边界

- 不含模型重排（#187）、自选/分析写入（#181）、旧 AlphaSift 入口接管（#182）、ETF/可转债轮动。
- 首版单快照源（东财动态 PE 口径缺口见上节）；快照获取失败为明确错误，无 last-good 文件缓存兜底。
