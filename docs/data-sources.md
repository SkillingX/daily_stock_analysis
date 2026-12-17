# 数据源与交叉验证

> 本文档说明项目所有数据源的架构、fallback 链设计、关键锚点交叉验证机制，以及置信度语义。
>
> 相关：[`deep-research.md`](./deep-research.md)（深度投研报告专题）、[`deep_research_executor.py`](../src/agent/deep_research_executor.py)（ReAct 编排）、[`system_prompt.md`](../data/deep_research/system_prompt.md)（五层穿透 prompt）。

## 1. 两套报告体系与数据源分工

项目有两套独立报告体系，共享底层 `DataFetcherManager` 但有不同上层策略：

| 报告体系 | 入口 | 数据源策略 |
|---------|------|-----------|
| **每日供应链分析**（main.py / SupplyChainExecutor） | `DataFetcherManager.get_daily_data` / `get_realtime_quote` | fail-open fallback 链（Efinance → Akshare → Pytdx → Baostock） |
| **深度投研报告**（deep-research） | MX Data API + iFinD MCP + `DataFetcherManager` | 主源（MX/iFinD）→ 验证层 → 兜底（AkShare） |

---

## 2. 每日分析数据源链（fail-open fallback）

`DataFetcherManager` 按 `priority` 升序遍历已注册 fetcher，**第一个成功返回的源即采用，永远只来自一个源**。

### 2.1 日线 K 线（A 股）

| 优先级 | Fetcher | 说明 |
|-------|---------|------|
| 启用时最前 | IfindDailyFetcher | 仅 `DATA_SOURCE_PROFILE=choice` + `ENABLE_IFIND_MCP=true` + 有效配置启用（issue #86）：沪深普通股「截至最新已完成交易日」的现金分红前复权日线，失败/不合格按原链兜底 |
| 启用时第二 | IfindHttpDailyFetcher | 标准 HTTP 同口径整窗候选（issue #91；`cmd_history_quotation`，`CPS=6` 现金分红前复权）。**默认关闭**，显式启用（`ENABLE_IFIND_HTTP_API=true` + 独立凭据）后作为 MCP 之后的第二预置候选，**仅个股深研执行上下文参与**（第二十二轮：预警/回测/罗盘/定时任务等非深研调用 HTTP 零出站、保持既有候选顺序与 DB 路径；读取作用域按 MCP/HTTP 各自证券资格求并集，MCP 语义原样、HTTP 贡献限定深研上下文，HTTP-only 深研时资格内标的的共享窗口/DB 拒绝命中/同源扩窗与 MCP 启用同语义；HTTP 行为纳入 `data_source_contract` 缓存身份，开启后非强刷不复用关闭期旧报告/维度缓存；同一开关第三十一轮起亦启用**财务快照八项**（`financial_snapshot_with_fallback`，仅个股深研执行上下文参与；issue #109 起另启用**个股财务专项四年年报序列** `ifind_http_annual_series`——出站条件为 choice profile+开关+凭据+超时+证券资格（不含深研上下文门），整组无合格核心金额回退 Choice 整组年报，详见 `docs/ifind-mcp-integration.md` 年报序列节：**D+C 四项**（营收/归母/资产/负债，请求携带 C='3' 合并报表(调整) 枚举）携带证据口径 API 优先；**d_only 四项**（ROE/毛利率/营收同比/归母同比，请求仅日期参数）口径未证明——按真实未知处理、以「口径待补」交 MCP 补缺（指定期归一化相等才拼；period=None 主源多期 MCP 候选携带自身真实财期）；失败/不合格回退 MCP 原路径，缺失如实保留、披露日只取披露日指标值，详见 `docs/ifind-mcp-integration.md` 财务快照节）；普通财务缓存（财务报告/财务分析/manager 财务聚合）使用 `financial_cache_contract` 身份（**不含 HTTP 开关段**——非深研财务来源与该开关无关，不随开关翻转失效）；深研参与形态的来源隔离由消费键参与段承载（manager 进程内键 `-http-fin-v1`、阶段 0 快照键 `_h{0/1}`、维度持久缓存键 `_httpfin`/`_plain`，统一资格判定随凭据实时收敛）；阶段 0 基本面快照与维度持久缓存以完整 `data_source_contract`（含 HTTP 段）为基底，随开关翻转一次性失效重取（24h TTL/重建语义内有界）；供给链工具进程内 TTL 缓存不走 HTTP 财务、保持完整契约（第二十五轮核实））。**共享 `StockDaily` 表契约（第二十四轮）**：HTTP 日线行不落跨业务共享日线表（存储层统一过滤该来源，深研窗口仅内存共享作用域复用与扩窗，深研读取不读该表）；旧源与 MCP 来源行照常按既有 UPSERT 语义写库，普通链路读库始终命中未被覆盖的旧源行；每次窗口采纳前双 CPS 现场出证量额资格（另取 CPS=1 不复权对照：量额须逐日与复权响应完全一致、未复权成交均价 ∈ 当日未复权区间，任一不满足整窗拒绝走兜底）。**路由范围与能力边界**（第十九轮段级方案，8 股白名单已删）：候选对全部沪深普通股资格段路由（沪 6 开头 + 深 000/001/002/003/300/301；ETF/指数/B 股/北交所既有资格层拒绝，保持原有候选 MCP/东财兜底与旧缓存行为，不出站不计供应商故障）；判据证明量额比率自洽与未复权一致性，**不能证明绝对单位是 股/元**（等比缩放 VWAP 不变且不可被运行时检测，测试锁定）——绝对量纲证据是代表样本级：沪市交易所官方概况 603259@2024-07-03 精确锚 + 10 只量纲锚、深交所快照 4 只 amount 粗锚、16 只东财逐日对照；**沪市「6 开头」覆盖 689 等未采样前缀，未采样段不称作已验证**；交易所概况/快照与供应商行情存在 0.01%~0.2% 系统统计差（成因未定源），量级对照不宣称精确或长期恒定；605499 除息前后前复权价与第三方存在未定源差异。真实验收：东财对照（价差 ≤0.011 元、手转股量差 <100 股、额差 ≤1 元）；交易所官方锚（±50 容差内精确一致）；真实自动链实跑两股各 24 日成功；真实深研 `600519_202611160112` 日线 348→1593 同源扩窗成功、最终 partial 仅 supply_chain degraded（LLM 返回字符串致校验失败——模型错误非数据源回归），重读下载一致。传输为本机 curl 子进程硬截止（`--max-time` + 父进程轮询停止/deadline + kill 回收）；凭据唯一为 `IFIND_HTTP_REFRESH_TOKEN`（长期有效，网页版超级命令账号详情可获取；进程内自动获取/缓存/过期或 401 时经官方 `get_access_token` 端点续用，分段可取消等待、并发单飞、脱敏），与 MCP token 独立互不混用。详见 `docs/ifind-mcp-integration.md` issue #91 节 |
| P0 | EfinanceFetcher | 免费，无需 token，速度快 |
| P1 | AkshareFetcher | 东财爬虫，字段全；依赖范围 `akshare>=1.12.0,<1.20`，保留板块基准日线所用的 `stock_zh_index_daily_em`；2026-11-17 已验证线上 1.18.64、本地 1.19.1 与约束解析版本 1.19.5 均含该接口，新版 1.20.65 已缺失 |
| P2 | PytdxFetcher | 通达信协议，离线可用 |
| P3 | BaostockFetcher | 免费，无需登录，稳定 |
| P4 | YfinanceFetcher | 仅美股，不适合 A 股 |

**iFinD 日线资格与兜底（issue #86）**：合格 iFinD 成功时本次日线请求不再调用东财等后续候选；任一环节失败（传输/业务/资格/截断/停牌量额缺失/IPO 泛复权元数据/日历不可用）按既有候选相对次序兜底，真实失败原因保留在决策日志。资格边界：证券身份在代码规范化**之前**判定（`000001.SH` 上证指数不会当作 `000001.SZ` 平安银行出站），仅已确认普通股代码段（沪 6 开头、深 000/001/002/003/300/301）合格，ETF/指数（含 000001.SH 上证指数与 399001.SZ 等深市指数）/B 股/北交所/港美股不向 iFinD 出站也不计供应商故障；显式历史目标（结束日早于最新已完成交易日）在任何 iFinD 调用前跳过并把真实截止日传给原源；不声称支持固定历史复权基点（显式 baseDate 实测被供应商忽略）。窗口必须整窗合格：四个价格字段逐字段回显「前复权(现金分红)」（泛「前复权」「分红再投」不合格）、成交量单位股、成交额单位元、量额中文倍率按 Decimal 换算、请求窗口内所有严格交易日均有合格六字段（非交易日占位按严格日历剔除；上市前占位/停牌量额缺失/冲突重复/截断均整窗拒绝），开高低收跨字段不变式由契约保证。长窗口超过预览上限时必须取完整 CSV 导出（一次完整尝试共享同一个有限绝对 deadline——外层无 deadline 时按「MCP 超时+导出余量」自建并预留 fallback 份额；本机 curl 有界子进程下载，父进程限制实际字节并在停止/超时时回收子进程，不自动重试）：仅允许 `o.thsi.cn` 的已验证结果缓存路径，唯一允许 HTTP→HTTPS 协议升级且绝不先访问 HTTP，拒绝 userinfo/端口/查询串/片段/相似域/重定向，使用禁用 netrc/环境代理发现的隔离传输、不携带 MCP 凭据，字节/行数上限有界。
**缓存策略**：启用范围内的合格读取不采纳持久 DB 命中——同一股票任务经共享窗口作用域复用完整同源窗口（深研用既有 ResearchRun 槽位），扩窗整窗重取且同源一致才替换，已消费窗口不换源——换源/重叠冲突扩窗对该次需求显式失败并携带原因（同源一致短窗不算拒绝）；跨报告/进程重新取全窗是本票明确代价。任何模式下，读取范围含本票遗留 iFinD 行（含 iFinD/旧源混合）的 DB 窗口都被拒绝并走原链；纯旧源混存缓存保持既有命中规则。回滚：若 `FINANCIAL_PRIMARY_SOURCE=ifind`，同时设 `FINANCIAL_PRIMARY_SOURCE=choice` 与 `ENABLE_IFIND_MCP=false` 并重启；这也会把既有财务 iFinD 切回 Choice，不能只关日线开关。

**A 股代码路由与涨跌停口径（issue #166）**：YfinanceFetcher 将裸 `605xxx` 主板与 `689xxx` 科创板 CDR 归为沪市 `.SS`（此前落默认深市分支，Yahoo 无对应 `.SZ` 行情）；TushareFetcher 将 `689xxx` 归为 `.SH`；BaostockFetcher 在既有沪市精确元组中加入 `689xxx`（`sh.`）；PytdxFetcher 裸代码市场判定加入上交所 ETF `51/52/56/58`（归上海市场）。复盘涨跌停分类（`is_kc_cy_stock` 消费方：AkShare/Efinance/Tushare 的 `_calc_market_stats` 与 TickFlow 的 `_get_limit_ratio`）将 `689xxx` 科创板 CDR 从主板 ±10% 修正为科创板 ±20%；主板 ±10%、北交所 ±30%、ST ±5% 分类不变——修正前 `689xxx` 的真实 ±20% 涨跌停会被漏计、±10% 收盘会被误计。上游移植：ZhuLinsen PR 2840/2841 与 PR 2624/2623 中的路由 hunk；PR 2623 的 Pytdx end-date 修复归属 issue #168，不在本批。回归：`python -m pytest tests/test_a_share_fetcher_code_conversion.py tests/test_star_cdr_price_limit.py`。

**日线截止日窗口（issue #168）**：`PytdxFetcher` 与 `YfinanceFetcher` 的日线窗口以 `end_date` 为闭区间日历日，且包含截止日的已完成 bar。此前两条路径都会丢截止日 bar：pytdx 日线 `datetime` 带 15:00 收盘时间部分，与截止日零点字符串比较后当日被滤掉；yfinance 的 `end` 参数是排除式（inclusive start / exclusive end，官方文档明确），闭区间日历日被原样透传后截止日不返回。现由共享的 `resolve_daily_end_bound`（`data_provider/base.py`）把 `end_date` 夹到最近已完成交易日（经严格 `recent_completed_trading_sessions` 在市场本地时区解析，与宿主机时区无关；收盘前上一交易日、收盘后当日、休市日回落上一已完成交易日；历史 `end_date` 不受影响。严格日历不可用或超范围时无法验证今日 session 是否已完成，保守把上限压到市场本地昨日自然日——宁可少当日 bar，也不接受当日未完成 bar，证据上该降级模式不区分盘中/收盘后）：Yahoo 以该上限 +1 天作排除式 `end` 调用 `yf.download`，并在本地按日历日夹取窗口上限——返回帧含截止日之后的数据时不泄漏（no future data）；日期识别与 `_normalize_data` 既有路径一致（DatetimeIndex、可解析日期字符串索引、旧版扁平 `Date`/`Datetime` 列），coercion 隔离单个坏值——坏值行随窗口外行剔除且不使整帧放弃过滤，数字或全坏值形态原样放行保持旧行为；pytdx 按自然日闭区间比较，当日 15:00 bar 纳入，可解析缺失行（None→NaT）按既有基线过滤、保留有效 bar，完全畸形值仍由 `to_datetime` 抛错走既有换源契约。盘中（北京时间 15:00 收盘前）两条路径与既有行为一致，不返回当日未完成 bar；正常历史 loader（`load_history_df`）的 fresh 取数与真实 SQLite 缓存命中（缓存中的 distinct future row 不进入结果）与 provider 窗口取得同一根已完成日线。单日查询（`start_date == end_date`）恰好返回该已完成交易日一根 bar。上游移植：ZhuLinsen PR 2627/2623 中的 date-window hunk；PR 2627 的 HK/US 盘中守卫（pipeline/alert_indicators）不在本批，盘中消费者行为不变。回归：`python -m pytest tests/test_daily_end_window.py`。

### 2.2 实时行情

| 优先级 | Fetcher | 说明 |
|-------|---------|------|
| P0 | EfinanceFetcher | 免费，速度快 |
| P1 | AkshareFetcher | 东财爬虫，字段全；依赖范围 `akshare>=1.12.0,<1.20`，保留板块基准日线所用的 `stock_zh_index_daily_em`；2026-11-17 已验证线上 1.18.64、本地 1.19.1 与约束解析版本 1.19.5 均含该接口，新版 1.20.65 已缺失 |
| P2 | TencentFetcher | 腾讯财经，兜底稳定 |
| P3 | BaostockFetcher | 免费但有 T+1 延迟 |

### 2.3 财务数据（季频）—— Baostock 备份链

财务数据原本只有 Tushare 可用（Quota 是瓶颈），现已建立备份链：

| 优先级 | 数据源 | 数据内容 |
|-------|--------|---------|
| P0（主） | TushareFetcher | 营收、净利润、毛利率、ROE、存货周转等季频财务数据 |
| P1（备份） | **BaostockFetcher** | 同上 6 个维度（见下表），免费稳定无需 token |
| P2 | （空） | 无更多备份 |

**Baostock 财务数据接口（6 个）**：

| 接口 | 数据维度 | §10.b 用途 |
|------|---------|-----------|
| `query_profit_data()` | 盈利能力：营收、净利润、毛利率、ROE | 营收同比、毛利率 → 产能推断 |
| `query_operation_data()` | 营运能力：存货周转、应收周转、资产周转 | 存货天数 → 产能状态 |
| `query_growth_data()` | 成长能力：营收增速、利润增速、资产增速 | 需求趋势判断 |
| `query_debtpaying_data()` | 偿债能力：资产负债率、流动比率、速动比率 | 扩产资金能力 |
| `query_cash_flow_data()` | 现金流量：经营现金流、投资现金流、筹资现金流 | 现金流趋势 → capex 支撑力 |
| `query_dupont_data()` | 杜邦分析：ROE 拆解（净利率/资产周转率/权益乘数） | 综合质量评估 |

**集成点**：`SupplyChainExecutor._call_v3_tools_directly()` 之前调用 `BaostockFetcher.get_financial_data()` 获取季频真实数据，格式化后注入 `analyze_capacity_outlook` 的 `financial_context` 参数（替换或补充 LLM 推断）。数据粒度为季频，月度预测仍由 LLM 推断。

**回滚**：Baostock 无需 token，免费稳定；失败则回退到 LLM 推断，不阻塞主流程。

### 2.4 其他数据源

| Fetcher | 市场 | 优先级 | 说明 |
|---------|------|-------|------|
| TushareFetcher | A 股 | P0（主） | 配额有限，用于日线/实时/财务 |
| YfinanceFetcher | 美股 | P4 | 行情/财务 |
| LongbridgeFetcher | 港股/美股 | P5 | 港股/美股兜底 |
| FinnhubFetcher | 美股 | P6 | 备用 |
| AlphaVantageFetcher | 美股 | P7 | 备用 |

---

## 3. 深度投研数据源（cross-validation）

### 3.1 背景：fail-open fallback vs cross-validation

项目原有 `DataFetcherManager`（`data_provider/base.py`）实现的是 **fail-open fallback**：同一数据点按优先级链取，第一个成功返回的源即采用，**永远只来自一个源**。这对「数据存在」是够用的，但无法保证「数据真实」——单点依赖在网络封锁、源数据错误时无任何校验。

深度投研报告面向机构级分析，要求**有效性、真实性、实时性**。因此新增一层 **cross-validation**：对报告关键锚点（PE/PB/市值/营收/净利/ROE/主力净流入/融资余额等），用**两个独立来源**独立取数、容差比对、标注置信度，让每个关键数字可追溯、可纠错、冲突不掩盖。

> **关键区别**：cross-validation 与 fail-open 是两层独立机制。fail-open 链保证「能取到数」，cross-validation 层保证「取到的数可被另一源佐证」。验证层是只读、fail-open、opt-in 的——任一源失败不阻塞主流程。

### 3.2 三源职责

| 源 | 角色 | 类型 | 取数方式 | 失败行为 |
|---|---|---|---|---|
| **MX Data**（东财妙想） | **主源**（估值/财务/资金类锚点） | 结构化 HTTP API | 自然语言查询 `POST /claw/query`，header `apikey` | fail-open，30min 缓存控配额 |
| **同花顺 iFinD** | **验证源** | MCP streamablehttp | async client，单例连接池复用 | fail-open + breaker 熔断 |
| **AkShare / 东财 / sina / tencent** | **兜底** | 爬虫（既有链） | `DataFetcherManager` fallback 链 | 既有 fail-open 链不变 |

- **实时性**：盘中行情（当前价/涨跌幅）主源是 `get_realtime_quote`（已有 em→sina→tencent 实时 fallback），**不是** MX snapshot。MX snapshot 仅作验证。
- **token 安全**：`MX_APIKEY` / `IFIND_MCP_TOKEN` 只从环境变量读取，不入库、不写日志、`.env.example` 仅占位符。

### 3.3 主源分流

```
行情类锚点（当前价/涨跌幅）──── get_realtime_quote(主,盘中实时) ◄── MX/iFinD 验证
估值类锚点（PE/PB/总市值/流通市值）── MX(主) ◄── iFinD 验证 ◄── AkShare 兜底
财务类锚点（营收/归母净利/ROE）───── MX(主,带报告期) ◄── iFinD 验证 ◄── AkShare 兜底
资金类（主力净流入/融资余额）── MX(主) ◄── iFinD 双向验证 ◄── AkShare 兜底（筹码分布已随 issue #46 退休）
```

### 3.4 关键锚点分级 · 容差 · 口径 · 报告期

定义见 `data_provider/cross_source_validator.py` 的 `ANCHOR_SPECS`。

| 分级 | 锚点 | 主源 | 验证源 | 容差/策略 | 口径·报告期要求 |
|---|---|---|---|---|---|
| 核心·双源 | `current_price` 当前价 | realtime_quote | MX/iFinD | ±1%（数值） | 同一时点 |
| 核心·双源 | `pe_ratio` / `pb_ratio` | MX | iFinD | ±10%（数值） | 记录口径（TTM），口径不同→medium |
| 核心·双源 | `total_mv` / `circ_mv` 市值 | MX | iFinD | ±5%（数值） | 总/流通口径一致 |
| 核心·双源 | `revenue` / `net_profit` | MX | iFinD | ±3%（数值） | **强制同报告期** |
| 核心·双源 | `roe` | MX | iFinD | ±3%（数值） | 强制同报告期 |
| 核心·双源 | `main_inflow` 主力净流入 | MX | iFinD | **方向+量级**（非数值） | 算法口径不同，见 §5 |
| 核心·双源 | `margin_balance` 融资余额 | MX | iFinD | ±0.5%（严格数值） | 交易所每日确定数据 |

> **报告期对齐（防误判）**：财务锚点 query 强制带报告期（如「2024年报」），MX/iFinD 同期比对；若两源返回报告期不一致（如 MX 取快报、iFinD 取正式报），直接判 `medium` 并标注「报告期不一致」，**不做数值容差比对**。
>
> **口径对齐（防误判）**：PE/PB 的 TTM / 静态 / 动态口径不同会导致数值本就不同。口径不一致时判 `medium` + 标注，**不做数值比对**。

### 3.5 资金流锚点的特殊性（方向 + 量级，非严格数值）

主力净流入的东财口径（MX/AkShare）与同花顺口径（iFinD）**算法不同**（单笔阈值、大单分类不同），数值本就不同——盲目数值比对会误报。验证策略：

| 两源关系 | 判定 | 标注 |
|---|---|---|
| 方向一致（都净流入/流出）+ 量级同档（如都是「千万级」） | `high` | ✓ 双源验证，方向一致 |
| 方向一致但量级差异大 | `medium` | 两源算法口径差异，方向一致但量级分歧 |
| 方向相反 | `low` | ⚠ 冲突，需核对 |

- **融资余额**：沪深交易所每日公布的**确定数据**，MX/iFinD 应严格一致（±0.5%），不一致即冲突。
- **筹码集中度**：已随 issue #46 退休，不再取数、估算或评分。

### 3.6 置信度语义

`AnchorVerification.confidence` 三档：

| 置信度 | 含义 | 报告标注 |
|---|---|---|
| `high` | 独立来源在同一财期、同一口径下数值处于容差内（或方向+量级一致） | 写明来源家族、财期、口径和差异。品牌组合本身不是已验证 |
| `medium` | 口径/报告期不同、或单源可用、或方向一致量级分歧 | `（单源/口径不同/报告期不一致，未严格验证）` |
| `low` | 读数超容差或方向相反 | 披露各来源的具体读数与差异，不得掩盖，也不要把品牌名写成核验证明 |

新报告按 [`system_prompt.md`](../data/deep_research/system_prompt.md) 的核验标注写关键数字：以来源家族、财期和口径为依据，**冲突必须披露**。不要求固定的 MX+iFinD 验证字样。

### 3.7 工具注入点

`src/agent/tools/data_tools.py` 在开关开启时向三个工具的返回注入 `cross_validation` 块：

| 工具 | 注入锚点 | 主源 |
|---|---|---|
| `get_realtime_quote` | `current_price` | 盘中实时行情（realtime），MX/iFinD 验证 |
| `get_stock_info` | `pe_ratio`/`pb_ratio`/`total_mv`/`circ_mv`/`revenue`/`net_profit`/`roe` | MX（主），iFinD 验证 |
| `get_capital_flow` | `main_inflow`/`margin_balance` | MX（主），iFinD 双向验证 |

`cross_validation` 块结构（compact，省 token）：

```json
{
  "enabled": true,
  "anchors": {
    "pe_ratio": {"v": 30.5, "conf": "high", "src": ["mx","ifind"], "diff": 0.3, "caliber": "TTM", "period": "2024年报"}
  },
  "summary": "7/9 双源通过; 主力净流入单源"
}
```

### 3.8 配置

| 环境变量 | 默认 | 说明 |
|---|---|---|
| `DEEP_RESEARCH_CROSS_VALIDATE` | `false` | 验证总开关，**opt-in**，关闭=零回归 |
| `MX_APIKEY` | （空） | 东财妙想 API key，未配置则 MX 源 fail-open 跳过 |
| `IFIND_MCP_ENDPOINT` | （空） | 同花顺 iFinD MCP endpoint |
| `IFIND_MCP_TOKEN` | （空） | iFinD MCP Authorization token |
| `IFIND_MCP_TIMEOUT_SECONDS` | `8.0` | 单次 iFinD 调用超时（独立 budget，不挤占 fundamental pipeline） |
| `MX_CALL_BUDGET` | `50` | 单次报告 MX 调用上限（控配额） |

**回滚**：`DEEP_RESEARCH_CROSS_VALIDATE=false` 时，三个工具返回与改动前完全一致，零行为变化。

### 3.9 Phase 0 可行性验证（已实测，2026-06-25）

启用真实 key 跑探测脚本验证数据源硬前提：

```bash
python scripts/probe_data_sources.py          # 连通性 + MX 字段结构 + iFinD 工具列表
python scripts/probe_e2e_cross_validate.py    # 真实双源交叉验证（600519 全锚点置信度）
python scripts/probe_e2e_data_tools.py        # data_tools 工具注入 cross_validation 块
```

**实测结论**：

| 项 | 结果 |
|---|---|
| MX Data 连通 + 字段 | ✅ snapshot/financials/capital 三类 query 全部返回，字段含中文金额单位（万亿/亿） |
| iFinD MCP 连通 + 工具 | ✅ stock MCP 10 个工具：`get_stock_info`/`get_stock_financials`/`get_stock_performance`/`stock_highfreq_quotes` 等 |
| iFinD 工具参数格式 | ⚠️ **全部为自然语言 `query` 字符串**，非结构化字段；返回 Markdown 表格（`data.answer`） |
| 600519 双源验证（9 锚点） | ✅ **7 high / 2 medium / 0 low**：PE 18.33(diff0.43%)、总市值1.516万亿(diff0.42%)、营收1709亿(diff0%)、归母净利862亿(diff0%)、融资余额199.4亿(diff0.19%) 全部双源一致 |
| 主力净流入方向验证 | ⚠️ MX -8.699亿 vs iFinD -37631（股单位，量级口径不同），方向一致（均净流出）→ 验证为方向参考 |
| MX 港股歧义 | ⚠️ `300750`（宁德时代）MX financials 误关联港股 03750.HK（返回「亿**港元**」），A 股代码需带 `.SZ` 后缀消歧 |

**已知限制**（fail-open 处理，不阻塞）：
- iFinD 主力净流入返回「股」单位量级异常，方向可参考但量级比对不可靠。
- MX 对部分代码（如 300750）有港股歧义，需 `.SH`/`.SZ` 后缀消歧（当前 query 仅用 6 位代码）。
- MX snapshot 在 `get_stock_info` 长流程中间歇性失败（并发/限流），fail-open 降级到 iFinD 单源 medium。

### 3.10 验证（离线测试）

新增模块均以离线 mock 测试，100% 覆盖，不依赖真实 key：

```bash
# 单模块覆盖率（绕过 numpy+coverage C 扩展冲突的自定义 runner）
./.venv/bin/python scripts/run_module_coverage.py data_provider.cross_source_validator tests.test_cross_source_validator

# 全部新模块 + 深度投研回归
./.venv/bin/python -m pytest tests/test_cross_source_validator.py \
  tests/test_mx_data_adapter.py tests/test_ifind_fundamental_adapter.py \
  tests/test_cross_validation_helpers.py tests/test_deep_research.py -v
```
