# iFinD 与 Choice 接入：当前财务主源选择

## 仅启用标准 HTTP 的本机验证

使用 `DATA_SOURCE_PROFILE=choice`、`FINANCIAL_PRIMARY_SOURCE=ifind`、`ENABLE_IFIND_MCP=false`、`ENABLE_IFIND_HTTP_API=true`，提供有效 `IFIND_HTTP_REFRESH_TOKEN` 和有限正超时，并同时打开 `IFIND_HTTP_DAILY_FIRST`、`IFIND_HTTP_FINANCIAL_FIRST`、`IFIND_HTTP_PROFILE_FIRST`、`IFIND_HTTP_DETAILS_FIRST`。保存后重启各进程。启动仅检查配置，认证和额度仍需实测。关闭时即使残留端点和令牌，legacy 和探测脚本也不会调用 iFinD MCP。智谱搜索独立。账号重载后，后续日线及旧交叉验证器按当前配置获取 MCP 客户端。资金和基本面入口先核对显式交易所，再进行个股代码归一化，避免把上证指数当作深圳个股。

手动个股、问股财务、专项和深研沿用各自授权范围。自选股调度与手动分析共用优先开关，问股及调度衍生的供应链工具也遵守财务优先策略。深研仍禁止 Choice 补缺。旧报告可回读，新请求按渠道隔离缓存。收盘当日资金未定稿时历史窗口仅展示，不能替代评分输入。主营成本不一致的行只展示收入，十大股东每股每期最多十次排名查询，停订前应核实预算、续期与实际覆盖。

纯 HTTP 主源回滚时，关闭下列任一优先开关前须恢复有效 MCP 配置或将主源改回 Choice。下文的 MCP 必选说明仅适用于未配置完整 HTTP 的旧路径。

2026-10-15 新决策（工单 #23）：在已接通的六项当前财务、主营分产品和个人股东明细内优先 iFinD，Choice 同期补缺和独立核验。下面原规格记录此前 Choice 优先的施工背景；本节主次规则优先生效，原数据资格与验收护栏继续适用。

## 概念归属独立取数与同报告资料复用（issue #51）

个股最新概念归属是独立的轻量数据需求，在阶段 0 与行情、日线一起和整套财务聚合并行装配，不再排在财务聚合链末尾等待剩余预算。为取概念不再重跑整套财务，也不重新发放无限或叠加预算；概念仍受既有单次、阶段、报告时限及取消约束，预算已耗尽或研究已取消时不发起请求，只记录未查询原因。

同一份报告内，证券、实际查询需求、财期、数据契约与刷新标记相同的资料只出站一次：并发请求同一资料共享同一次结果，已知失败及其原因同样供本报告消费，但不写入成功缓存，不阻止新报告重新尝试。一次强刷报告内共享本次结果；不同证券、不同财期、不同刷新标记互不串用。阶段 0 已取得的概念只在证券代码一致时复用，不会把一只股票的概念归属写给另一只。已停止或历史运行的结果不复活。等待方使用自己的阶段剩余时间和既有请求截止，不会被更长的 owner 或报告总截止延长。

可选的主营分产品与股东明细查询失败时保留供应商、操作与原因证据，不再静默丢弃，其错误不抹掉已取得的财务或概念结果。

阶段 0 已取得的概念归属会被确定性采纳进当期报告：数据透视维度（`data`，按报告重建、不读维度缓存）新增可选 `concept_membership` 字段（证券代码、完整概念名列表、来源 `ifind`、时点性质"查询时点最新"、错误码），报告"盘面"小节按该字段列出全部概念名，不截断、不依赖模型复述。日线历史不足降级、模型失败或研究中断的部分报告同样保留该字段；仅有已验证概念名（无行情/历史/财务）也足以让部分报告成文留存，不抬升评分或投资结论；仅有错误码、无概念名不算可用数据。供应商错误以"本次未取得（原因）"披露，不补造日期，也不把概念推断为行业、客户或供应链关系。历史报告的维度产物没有该字段时按缺失读取，不触发任何补查。

共享 MCP 边界在映射丢弃信息前，按 `call_id` 记录一次开始和唯一终态、可获得的 run/维度、是否真正进入 `tools/call`、有效预算、耗时、HTTP 状态、上游 request-id（存在才记）、MCP `isError`、结构化或文本封套中的标量 code/subCode（畸形对象只记类型，不落载荷）与脱敏 msg/subMsg，或异常的 cause/context/ExceptionGroup 链。预算耗尽或取消发生在分派前时仍有这条证据，且 `dispatched` 为假，不记成已经发出。HTTP 429 只证明传输层限流，记为 `rate_limited`；权限不足、登录失败、限流和明确额度证据各自保持独立，不把权限写成登录失败，也不从泛化的 429 推断额度耗尽。业务分类同时读取已返回的 msg 与 subMsg 文本，不从数字 subCode 猜测原因。GET 405 后 POST 正常成功、退出会话时的正常取消，都不误判为业务失败；业务请求实际超时不被会话关闭噪音掩盖。日志失败不改变业务结果。已知调用凭据即使被供应商裸回显也不落日志。智谱套餐搜索复用同一取证边界；MiniMax 搜索沿用既有 HTTP 与业务错误处理，只补 `call_id` 关联证据，不改渠道与计费地址，查询正文不落日志。

没有新增供应商框架、全局缓存服务、重试系统或配置组合。回滚本票提交即可恢复原装配顺序与错误归类；历史报告与退休公开概念探针保持禁用，不重启生产服务。

## 当前部署配置

原 MCP 主源示例如下。纯 HTTP 主源请使用文首配置。

```dotenv
DATA_SOURCE_PROFILE=choice
ENABLE_IFIND_MCP=true
FINANCIAL_PRIMARY_SOURCE=ifind
IFIND_MCP_ENDPOINT=<供应商提供的地址>
IFIND_MCP_TOKEN=<供应商提供的授权值>
IFIND_MCP_TIMEOUT_SECONDS=30
FUNDAMENTAL_STAGE_TIMEOUT_SECONDS=90
```

配置修改后重启实际后端/分析/调度进程，无需每次启动临时注入。主源默认 `choice`，保持已有部署兼容；选择 `ifind` 时按文首或本节提供完整配置。回退设置 `FINANCIAL_PRIMARY_SOURCE=choice`；可进一步关闭 iFinD，停用 MX、旧 Choice MCP 和 Fuyao 的部署策略不变。

**`FUNDAMENTAL_STAGE_TIMEOUT_SECONDS=90`（2026-11-18 部署调整）**：iFinD 主源深研必要财务/估值/资金与可选主营串行实测会耗满 60 秒预算并把末端公司资料挤到不足 1 秒（见公司预算预留段），本部署显式把整个基本面阶段预算从 60 调到 90 秒。该值是**共享配置**：普通 pipeline、工具入口、独立基本面与深研阶段 0 等所有读取该配置的消费者等待上限同步提高（最多 +30 秒），路由与采纳资格不因此变化，既有请求级/更短外层截止仍优先。通用代码默认仍为 25 秒，未配置部署不受影响。生产修改列入后续发布清单，重启实际进程后生效。

当前快照按两源实际返回选最新有效累计/年度财期，不由请求日期补造。同期内合格 iFinD 值优先，Choice 同期补位；更新财期有缺项时不倒退用旧期填充。单独缺披露日保留有效资料，但不因此声称历史时点可得。四个比率缺调整口径时仍不默认重述后，可比性与规则资格继续按字段证据判断。冲突保留已采用主值与两家证据，限制相应确定性评分/动作。

查询当前财务时，iFinD 使用一次明确日期范围的逐期请求，要求每行实际报告期；“最新一期”参数本身不能证明财期。范围由运行日期计算，不以 Choice 的返回日期锁定 iFinD；未披露期的空行不作为选期依据。若供应商仍未提供实际财期，保留候选和缺口，不从请求补造。股东查询不复用这套财务逐期扫描；只有当前研究已经确认、且截至分析时点已披露的财期，才用来构造一次明确股东查询，实际期仍以供应商回传为准。

完整年度财报仍由 Choice 提供，机构目标价在 `choice` 主源与深研外的消费者保持 Choice 出站（iFinD 主源深研 scope 不查询目标价，见下方 issue #73 节）；日线和实时行情沿用原渠道。主营及股东资料保留各自实际财期，不强行跟随财务快照或 Choice 名称表的旧期。混合来源报告按字段标明实际来源。主次策略进入既有缓存身份，切换或强刷不会给新值贴旧核验；历史报告不重标。

## issue #71：iFinD 主源下的当前数据迁移（2026-11）

`FINANCIAL_PRIMARY_SOURCE=ifind` 时，当前财务快照（六字段+同财期资产负债）、当前估值/市值、正式申万一级行业与个股资金 1/5/10 日窗口由 iFinD 主源提供，Choice 降为有界补充；`choice` 主源的既有行为完全不变。

- **同批出站边界**：财务六字段+资产/负债共用一次 `get_stock_financials`；估值/市值与正式行业共用一次 `get_stock_info`。供应商必须回显实际日期——只回显字面「最新」或不回显观测时间的估值读数在源读数上标 `time_unknown`，不参与合格主值，也不得覆盖健康的 Choice 值；请求日期来自本地严格交易日历（`recent_completed_trading_sessions`，不登录 Choice、不用自然日兜底），且不替代返回日期。iFinD 估值候选全部被拒时，真实拒绝原因仍随字段证据保留：拒绝/不合格原因回填独立于是否存在合格主值，缺主值字段按来源合并 iFinD 拒绝原因与既有 Choice `source_errors`，健康 Choice 主值/资格不被被拒候选污染；流通市值（`circ_mv`）的字段记录随估值块投影进入共享上下文、`get_stock_info` 材料与资金研究员市值锚点，可选缺记录不合成占位、不影响三必填 status 口径。
- **资格边界（含 P1 已批准语义）**：供应商仍未回显四比率的调整口径（真实探针证实）。经用户 2026-11-01 明确批准，`FINANCIAL_PRIMARY_SOURCE=ifind` 下 ROE/毛利率/营收同比/归母净利同比的同实际财期公布值可作**单源**财务分析采用：仅当其余资格（证券/定义/单位/合并范围）满足且只缺调整口径时采纳，field_meta 保留 `adjustment_unknown`、`selection_reason=ifind_published_single_source`，质量不得伪装 verified；财务评估显式标注「调整口径未知、未独立核验，不与其他来源混算」，不参与跨源核验/比较（交叉核验证据仍为 not_comparable），不假设重述。资产负债两字段须同财期、合并报表(调整)、同币种齐备才装配，混币种拒绝且不虚构币种标签。PB 仅在表头「最新」且该列参数 `基准日=报表截止日期` 同时成立时按证据认定为 MRQ，不做全局词表映射。估值批次观测日期必须落在最近已完成交易日窗口（严格日历 T/T-1），缺失/字面「最新」/过期/未来日期分别标 `time_unknown`/`stale`/`time_in_future`；行业批次无更低时效下界，仅拒绝晚于请求截至日的未来截止日期（标 `industry_time_in_future`）。拒绝原因随 field_meta/errors 留存且不覆盖健康 Choice 值。
- **资金窗口**：期望交易日只来自严格交易日历；日历不可用按 `calendar_unavailable` 披露，不以自然日/工作日兜底或回退 Choice 登录取日历。周末空行不补零、不前向填充；窗口缺口如实标记。与 Choice 同名指标口径不同（同日金额实测不同），来源标注 ifind，禁止跨源比较或拼接。必要查询之间做剩余预算预留，估值批次超时不吞掉资金窗口的有界机会。资金工具/模型材料的来源说明一律按块内实际 `source` 标注（iFinD 主源窗口不得写成 Choice；iFinD 失败回退 Choice 时实际回退来源与首个 iFinD 失败原因照常保留），不按部署 profile 推断。**标准 HTTP API 补充（第十一轮接入，仅深研执行上下文）**：深研资格（`http_financial_participation_active` 同款判定：开关+个股深研执行上下文+出站资格）时个股资金逐日序列可经 `date_sequence` + `ths_net_inflow_amt_stock` API 取得（官方日期序列模板**空参数**、`Days=Tradedays, Fill=Blank`），失败/不可靠解析回退 MCP 原路径。**当前分流（出站前先按参考日与日历比较判定窗口形态；参考日与窗口日历同一时区语义——`get_market_now("cn", current_time)` 与日历内部转换同源，不复用 current_time.isoformat()/本地系统时区，跨时区 anchor 不误判历史日）**：当日 T（expected[0] ≥ 参考日）窗口**直接 MCP 优先**（深研正常一次，例外补取见下文）——MCP 非空序列（含全 null/日期不合格/不完整形态）一律交既有归一化/窗口聚合披露缺口、零 API 补查；仅 MCP 真实失败或空结果才走**唯一一次 HTTP 后备请求，直接锚定 T-1**（enddate=T-1，沿用原绝对截止，不跨渠道拼接；供应商多给的 T 行由解析层丢弃，截至 T-1 同源窗口 + pending_day + 真实失败原因 ``ifind:<code>`` 结构化随 result.errors 保留照常披露，不把 T-1 伪装为 T）；T 日值定稿未经证明且供应商当日行不稳定——2026-12-04 线上 300857 反例中 T 请求的当日行因定稿未证明整批拒绝，1/5/10 窗口全不可用，故后备请求窗口不含 T；MCP 空序列不构成成功（不虚构失败原因），MCP 取消照原语义穿透。历史日（expected[0] 早于参考日）窗口 API 优先，非空照常采纳（四证券×20 交易日双源对照背书）。**数据新鲜度边界**：请求起止由本地完成交易日历锚定（历史窗口 enddate=最近已完成交易日，当日 T 后备 enddate=T-1），解析层丢弃晚于锚定日的任何行——盘中未定稿值不因非空而伪装收盘完成；null 保留为缺值行（停牌/T 缺 → 既有 T-1 回退 + pending_day/window_n_incomplete 披露，不补零）；不可解释形态（errorcode≠0/错股/长度不一致/bool/文本/非有限/同日冲突/空序列/**全 null 零有效数值**）整体拒绝回 MCP——全 null 不能证明「正常无数据」，MCP 可提供完整数据时不得因 API 全空而三窗口全缺；解析层严格请求窗口边界：早于 startdate 的**窗口外旧日行不采信**（与上界对称）；**有效性按 expected 交易日集合判定**（第十四轮：expected 内零有效值——含全 null、或区间内周末等非交易日行非空而 expected 全 null——视同不合格回 MCP，不得跳过兜底；单个 expected 日 null 仍为缺值行不补零）；取消穿透零 MCP 出站、API 超时回退且 MCP 兜底拿正剩余预算；非深研与 HTTP 关闭形态 MCP 原路径零变化。MCP 逐日表的金额单位与币种声明同样逐个校验（2026-12-04）：列头、指标参数与行级的每个明确单位声明按原文精确匹配元/万元/亿元，币种声明须为人民币别名，单元格取共享归一识别的币种——已识别非人民币、单位不明或声明互相矛盾整批拒绝，不把外币或单位不明当人民币。**尝试预算只在资金路由层分配一次**：MCP 首试份额只按实际剩余 R 的有界比例预留（30%，最多 8 秒；MCP 是独立渠道，其窗口不受 HTTP cap 影响，MCP 自身 timeout 在 query 边界仍生效）；末位 API 不再内部二次预留，但适配入口仍将本次尝试截止与当前父截止、HTTP 自建上限（配置 timeout + 解析余量）夹取（认证/强刷/业务请求同窗，更短外层照旧优先）——20 秒窗口内 MCP 首试耗 14 秒后末位 API 仍可完成 5 秒请求；停止/总预算耗尽不再发后备出站、不重置 deadline。历史窗口仍 API 优先（既有 API cap + 兜底预留语义随路由层分配保持）；API 失败后的 MCP 兜底与 API 同用路由建立的窗口（调用未显式传 deadline 时按取数超时建窗，后备不重开更长窗口、超时如实披露），HTTP 不参与形态保持原 deadline/None 语义。底层资金 API 日志改「取得候选」语义，实际采用渠道由资金消费层确认后记录（候选被拒绝时底层日志不宣称已采用）。证据边界（样本级声明）：四证券（600519/600031/000001/301269）×20 交易日双源对照 80 日期重合、相对差均 <0.1%（MCP 严格元口径——样本支持 API 数值为元，非供应商书面保证）；停牌 null 样本为 600176 单次停牌窗口，不外推全部停牌形态。资金窗口不进 24h 快照缓存（既有「资金块只随 run 装配」语义不变）。
- **深研资金补取**：启用 HTTP 财务优先且 MCP 可用时，阶段 0 资金问句遇到明确的无数据短答、传输超时或 502/503/504，且原截止前仍有时间，可换用明确要求 CSV 的问句再查一次。同一报告相同资金需求共享结果。鉴权、限额、单位冲突、错股和已有表格不追加查询。联动专项仍按原有独立作用域执行，不能覆盖已完成的主研。
- **取消保留**：早批已取得的合格资金块取得后即时登记进本报告共享上下文，并在可选公共详情/板块工作之前先落位结果块——之后任一点研究取消（`ResearchStopped`），已取得的三窗口/来源/截至日不因退出路径被空部分块替换；登记沿既有 `stop`/`finalized` 语义（已停止的冻结上下文不接受晚到写入、证券归属不匹配不串写）。取消早于资金研究员启动时，中断报告同样从共享上下文留存资金事实（降级/取消口径，零新增出站、不重跑资格门、不伪造评分）；中断前已取得的合格总市值/流通市值（`field_meta` 既有 `get_stock_info` 记录）经既有 `get_stock_info` 投影随中断资金维度一并留存，资格/来源/实际日期/单位币种原样随行，不因资金块缺失或已存在降级资金维度而丢失（已有维度仅本地追加/去重，不改冻结的共享上下文与 run 维度）。
- **Choice 10001009 止损**：Choice 原生 `10001009`（登录次数达上限）后，同一报告内不再重复尝试 Choice 登录，未分派请求按 `authentication_failed` 如实记录，等锁请求在锁内复检止损；下一份报告照常尝试，不构成跨报告熔断。其他认证错误不做同报告熔断。
- **行业**：只消费「所属申万行业/所属申万行业代码」列；同批矛盾行业整批拒绝，级别/截止日期缺失记录 `industry_metadata_missing`（600519 真实验收证实该批次形态实际出现；独立探针同问句回显齐全，供应商行为不稳定）：正式资格保持严格——该类名称不作行业提示、不覆盖具备口径的 Choice `HISSW2021`、不进正式事实、不标 ok（与 `research_omit` 省去判定同口径），仅证券匹配合法的名称落入独立 `research.industry_name_unverified` 键，由 sector 维度叙述尾部列作低优先级未核验提示（受限状态、评分不变，无证据不提升，完整正式记录优先）；含任何其他错误码（矛盾/未来日期/无名称）不写入提示键。行业列单元格显式 None 按缺失处理（`_ifind_tables` 行值恒为 str，该防御为纵深防御）。行业批次真实失败原因可诊断：`ifind:industry:*`、`choice:industry:*`（复用 scenarios_dim 提取共享的既有 reason_code 人话映射）与 `ifind:current_info:*` 批次失败（含预算耗尽批次未发出的 `budget_exhausted` 诊断——此前未发出零诊断不可归因）以人话映射透出 sector 缺口与降级原因，披露只含受控码映射、未知码按未分类处理不透传供应商字符串，无诊断时保持「所属行业未取得」不造原因；行业截止日期晚于严格日历请求截至日为供应商未来日期，拒绝采用（`industry_time_in_future` 随 research errors 留存、实际返回日期保留，不回填请求日期、不补造分类/版本），健康 Choice 补充不被覆盖；供应商未回显分类版本则 `classification_version` 保持空，不把请求文本中的版本写成返回事实；概念列不作为行业。共享上下文的行业提示优先级为合格 iFinD 行业 > Choice `HISSW2021` > 板块兜底。
- **缓存**：主源策略已含于 `data_source_contract`（`-primary-ifind-v1`），切换即隔离；本版对受影响研究员/快照缓存做一次性映射版本失效（`FUNDAMENTAL_MAPPING_VERSION` 21 / `source_policy_version`），历史报告不回写。
- **旧库兼容**：`fundamental_snapshot` 缺 `as_of_date` 的部署库由启动期幂等补列（nullable + 索引，无任何历史回填）兼容，读取不再依赖 fail-open。
- **资金采纳证据**：资金研究员模型分析未形成可用评分/正文时，降级载荷带最小脱敏证据（字段存在性、声明类型、采纳门裁决），不含原始回复文本，不据此重试或补造评分。分析正文只认非空字符串——布尔/数字/容器经 `str()` 不构成分析（`str(True)` 不伪装成已完成解读）；选中 `flow_summary` 作为采纳正文时，真实模型分析在其被固定资金事实覆写前落 `narrative` 实际保存。无效评分形状（布尔/非数字字符串/非有限数含原始 NaN）在采纳边界降级且原始值归 None——不进契约解析、不借维度/保存/API 或解析异常文本持久化。`CapitalDim` 仍为唯一评分范围权威：越界等契约拒绝经 capital 解析窄边界保留白名单证据的降级维度（`adoption_evidence.outcome=contract_rejected`，不宣称 adopted、固定脱敏失败原因），证据随维度保存/API/历史链路实际持久化。

本节为中文部署与行为说明；未维护平行英文规格，避免复制两套不断变化的数据契约。英文首页无需扩展。

## issue #73：iFinD 主源深研零 Choice 出站与非估值分析（2026-11）

`DATA_SOURCE_PROFILE=choice` + `FINANCIAL_PRIMARY_SOURCE=ifind` + `ENABLE_IFIND_MCP=true` 的深度投研，在 Choice 完全不可用/无凭据时仍可完成：**深研身份**（深研 run 上下文 + 深研 scope 开关 `include_sector_flows=False` 同时成立，判定见 `ifind_deep_research_scope_active`）内所有路径的 Choice 实际出站为 0；独立专项服务（基本面/板块/财务专项报告）与 `choice` 主源行为不变。

- **深研身份，不是行业开关**：零 Choice 收敛的唯一判定是「深研 run + false-scope 开关 + iFinD 主源」三者同时成立。独立专项服务共用同一 false-scope 入口但无深研 run——保持既有完整聚合（Choice 补充/目标价/公司）与原副作用（无行业榜/股东）逐字不变；`include_sector_flows=False` 本身不构成深研身份。**缓存身份三层一致**：manager 进程内缓存读写键与 single_fetch 需求键、阶段 0 快照缓存键（`_d` 段）都携带同一深研身份——非深研 false-scope（Choice 形状）与深研 false-scope（iFinD 形状）的冷写/热读互不串用（真实 manager 双向回归覆盖），同身份热读命中自身缓存零新增出站。
- **聚合零 Choice**：深研身份内 Choice header/六字段/资产负债/估值/目标价/公司补查/独立核验全部不再发起（不再依赖 10001009 止损兜底）；`research` 块按实际来源标注 `source=ifind` 且不含 `targets` 键——「目标价未查询」是设计语义，与 Choice 失败（`choice:targets:*`）、契约异常、成功空覆盖分别表达，不互相改写。
- **公司资料迁移**：公司名称/主营/主营产品/公司简介/实际控制人及类型由 iFinD 公司资料批次提供（问句为 root 授权探针真实验证过的写法），各字段保留供应商原文值与该列自身截止日期（列未提供日期的字段保持未标注，不补造；不从十大股东表推断控制人、不从概念标签推断产品）。**证券归属只用「证券代码」列**并经既有 `normalize_stock_code` 规范化后精确匹配（叙述文本中的代码字样不构成行归属，外证券行整批拒绝）；列匹配只接受精确语义列名或带认可单位后缀（`（单位：…）`）的同一列名——绝不用类型/比例列补控制人，空/占位单元格保持字段缺失，raw_column 记录实际命中列名。置于必要财务/估值/资金之后同一 deadline 内的有界可选出站，恰一次，失败/取消照常保留 `ifind:company:*` 原因；消费层（业务画像正常装配、失败/取消留存）按块内实际 source 标注来源（不硬编码 Choice），历史 Choice 载荷保持原标注。**公司预算预留（2026-11-18 修复，仅标准 API 实际参与形态）**：深研身份（`http_financial_participation_active` 同款资格——开关+深研上下文+profile+凭据+timeout）在进入定向 PB/主营初查等可选工作前计算一次剩余时间 R，预留 C=min(8 秒, 30%×R, 配置单次基本面预算)——定向 PB 实际查询与其 single_fetch 等待、主营初查共享 `阶段 deadline − C`；公司资料与历史主营候选仍用原阶段 deadline（全局停止/返回检查不缩短）；HTTP 关闭或凭据缺失时公司 API 不出站、预留无受益方，PB/主营保持原阶段截止；公司 API 部分成功不被 MCP 补名失败丢弃，真实补缺错误随 `ifind:company:*` 披露；预算耗尽时保持既有不出站语义，诊断日志区分本地预算耗尽、请求实际发起后超时、供应商拒绝与空结果（不把未派发描述为供应商接口超时）。非深研消费者不套用该预留。**标准 HTTP API 补充（第五十九轮接入）**：`company_profile_with_fallback` 统一入口——深研 scope 公司事实 API 五字段优先（profile/main_business/main_products/controller/controller_type；官方模板出参：corp_profile/profile_products 无参、main_businuess/controller/type D=查询基准日），失败/不合格走 MCP 原路径（快照级回退不变）；**部分资料补缺**：API 部分字段+MCP 同字段补缺（字段渠道标注经 raw_column 区分不伪装同源）、MCP errors 随返回对象传播至 base.py company 分支 errors（`ifind:company:*` 同构）；**name 契约边界**：API 无独立名称指标——深研 scope 零 Choice header 下 `stock_name` 仍由 company.NAME 承载、缺失时保持空（既有「不从概念标签补造」语义不变）。
- **来源归因真实**：当前资料批次失败（超时/无效响应）时缺失估值字段的 `source_errors` 保留真实 iFinD 失败原因，估值/财务块来源链默认按实际尝试源标注（深研 scope 为 ifind）——不把未调用的 Choice 填为来源；公共详情/公共补充 helper（公开数据适配器，非 Choice 原生）的超时证据用中性阶段名 `public_details` / `public_supplement`（与既有 source_chain 兜底名及 selection_reason 一致），零 Choice 报告不残留 `choice_` 前缀误导；真实 Choice 失败仍按 `choice:*` 前缀原样保留。PB 缺合格读数时区分 `wrong_indicator_variant`（回执含已知中证/% 误映射变体）与 `no_qualified_reading`，随字段证据保留；快照/研究的请求日期与实际观测日期保持区分，不从请求补造 as_of。
- **PB 定向补查（每报告至多一次）**：聚合批次未取得合格 PB（含中证/% 变体）时，用 root 已捕获验证过的单指标定向问句（`市净率(PB,最新)`、`基准日=报表截止日期`、单位为倍、明确不使用中证发布/不把百分比当倍数）做一次有界补全：同绝对预算（不新增预算，资金窗口预算先行预留；2026-11-18 起其实际查询与 single_fetch 等待使用公司预留后的可选前序截止 `阶段 deadline − C`，见公司资料段）、既有 single_fetch 每报告共享（含已知失败，无重试框架），不覆盖健康合格值、不放宽任何解析资格。补查返回的不合格读数（stale/future/口径或单位未知等）不采纳，真实拒绝原因经既有 `source_errors` 边界保留（`directed_pb:<reason>`）；**补查处取消不是供应商失败**——不写拒绝原因，已完成的财务/估值/行业/资金/research 事实沿既有聚合装配照常保留，停止后不再发起新出站，停止原因由 run 自身状态承载。
- **核验投影不丢事实**：`financial_snapshot` 六项已采纳事实的投影不再依赖 `cross_validation` 块存在——单源资格如实标注（`single_source`，不合成 verified 记录）；渲染层「当前财务快照」表按存在实际读数渲染，全部字段无读数时不渲染空表。
- **真实缺口列明**：真实缺 PB 时字段级缺口（`市净率PB`）进入 `data_gaps`，不再出现「财务未完整而缺口 0 项」假象；财务完整门槛不降低。
- **主营分产品财期与正常空覆盖（v5-v7，四出口实际期资格）**：初查 items 实际期须单一非未来——等于研究期正常采用；严格早于研究期可零额外出站直接作较早财期参考（`earlier_period_reference=True`、真实期保留、不伪造本期无覆盖）；晚于研究期/未来/混期拒绝（`initial_period_after_research`/`initial_period_future`/`initial_period_mixed`）。初查 no_data 仅回显期与请求研究期一致才认定本期正常空覆盖（否则 `period_mismatch` 不回查）。候选 items 实际期单一、严格早于研究期、非未来才作历史参考（`candidate_period_not_earlier`/`_future`/`_mixed` 拒绝）；候选 no_data 的实际回显期必须匹配该次候选查询（否则 `products_prior:period_mismatch`，保留原空事实、不发下一候选）。失败/已尝试状态共享与全部上述自动选择语义**仅 iFinD 主源深研身份**（`deep_identity`）生效——非深研消费者维持既有失败语义与 latest_annual 重试资格。空覆盖分类结构资格：合法排名（≥1，不可解析/非法排名列不静默忽略）且名称与数值结构**可按同一合法 rank 关联**、结构行须有财期证据。
- **产品失败不跨报告固化（v8，已批准方案）**：初查与候选的真实产品失败（timeout/权限/额度/invalid_response/资格拒绝/错期）完整传播到结构化 `product_segments.errors`（候选失败带 `prior:` 前缀，保留本期合法 no_data 事实与公司/财务/资金；取消/预算未派发不伪造成供应商失败）；business 维度缓存读写两侧复用同一结构化失败资格（适用策略复用既有 `_mapping_version_scoped("business")` 三配置判定，深研 orchestrator 与独立 fundamentals_service 共享缓存统一收紧）——携带失败的结果不写入、同版本旧坏记录读取 miss，下一报告有真实重取机会；健康当前明细/合格较早财期参考/有证据正常空覆盖照常缓存命中，business.status 与完成标准不变，Choice 主源/legacy 及其他维度资格不变；不新增缓存版本（既有 21→25 失效已覆盖已知旧缓存，QA 丢失 metadata 的不可识别边界如实保留）。独立专项服务的**取数/显式财期查询/默认补查/完成与评分标准等原路径不变**——本 v8 收紧的仅是其与深研共用的 business 维度缓存对携带产品失败记录的读写资格（错误缓存 miss 是明确的行为变化）。
- **资金失败不回退**：深研身份内 iFinD 资金供应商失败按缺口如实披露（失败原因随块保留，来源标签仍为实际 iFinD），不回退 Choice 补窗；非深研消费者既有有界回退保持。阶段 0 资金块复用与资金核验回填路径同样禁回退。
- **龙虎榜与板块涨跌榜深研跳过（2026-11-18 600031 发布验收事件）**：真实深研身份内基本面聚合不再调用龙虎榜与板块涨跌榜——榜单只含涨跌排名，无法补个股行业（正式行业已由 iFinD 提供），也不进入阶段 0 共享事实；两者零出站跳过（块保持既有载荷形状与诚实的未查询语义 `not_supported`、零错误，不造错误、不发空 fallback 调用），预算留给公共业绩预告/快报/分红详情与主营等实际消费方。行业提示兜底与 `belong_boards` 概念归属路径不受影响（`industry_hint` 优先 iFinD 正式行业，概念走 iFinD 独立入口）；非深研消费者（含无深研 run 的 false-scope 独立专项）龙虎榜/板块榜行为不变。
- **非估值分支**：iFinD 主源深研不查询机构目标价，与 Choice 成功空覆盖一样可在充分证据下完成定性情景/结论/观察信号（`valuation_basis=none`、无目标价/EV/估值驱动买卖评级）。F1 整维 status gate 的豁免**仅限 iFinD 主源深研策略**且要求四个非估值财务评分输入（ROE/毛利率/营收同比/归母净利同比）为实际 iFinD 合格读数、F1 不完整只来自 PE/PB 估值输入——Choice 主源/legacy 维持基线整维 gate；核心字段缺失/不合格、资产负债等非估值缺口、资金未完成或证据空壳仍不放行，F1 自身保持 degraded 并列明真实缺口；情景/结论/信号既有实质内容谓词与六维/贝叶斯校验不变。
- **受控纵向验收**：非估值成功链路与核心不足降级链路各有一条真实编排→SQLite 保存→API detail/download→SSE 唯一 done 的受控回归（仅外部传输受控，编排/资格/保存为真实代码路径），全链路零 Choice 原生出站断言。
- **缓存**：阶段 0 快照缓存键按深研身份分段（`_d0`/`_d1`），深研（零 Choice）与独立服务完整聚合快照互不串用；受影响阶段 0/研究员快照按 `FUNDAMENTAL_MAPPING_VERSION` 25 一次性失效重算（21→25 各版本随 #71/#73 v5-v7 各语义变更递增）；历史报告不回写、不重标来源。
- **回滚**：revert 本票提交并把 `FUNDAMENTAL_MAPPING_VERSION` 回退即可恢复原行为；无数据库结构变更、无历史报告删除/回填。

## issue #86：合格 iFinD 现金分红前复权日线接入（2026-11）

`DATA_SOURCE_PROFILE=choice` + `ENABLE_IFIND_MCP=true` + 有效 endpoint/token/超时（同一既有启用条件，不新增配置）时，沪深 A 股普通股「截至当前最新已完成交易日」的现金分红前复权日线优先来自 iFinD，经既有 `IfindFetcher.query` MCP 边界与 `DataFetcherManager` 候选链：合格成功时本次请求不再调用东财等后续候选；任一失败按既有候选相对次序兜底并保留真实原因。已验证口径（600519/600031 各 260 严格交易日）：现金分红前复权 OHLC 按分位四舍五入后与东财逐日一致、成交额逐日一致；泛「前复权」曾产生显著价格差，必须逐价格字段回显「前复权(现金分红)」。

- **资格边界**：证券身份在 `normalize_stock_code` 之前判定（`000001.SH` 指数不得归为 `000001.SZ` 银行，`399001.SZ`/`399006.SZ` 等深市指数不出站）；仅已确认普通股代码段（沪 6 开头、深 000/001/002/003/300/301）合格，ETF/指数/B 股/北交所/港美股不出站、不计供应商故障；显式历史目标在任何 iFinD 调用前跳过并把真实截止日传给原源（显式 baseDate 实测被忽略，不支持固定历史基点）；严格交易日历不可用即跳过，不退 weekday。窗口整窗合格：四个价格字段独立现金分红复权元数据、成交量单位股、成交额单位元（万/亿倍率 Decimal 换算）、请求窗口内所有严格交易日的六字段齐备且合法（开高低收跨字段不变式契约保证）；上市前占位/停牌量额缺失/IPO 泛复权/冲突重复/截断均整窗拒绝并兜底，非交易日占位按严格日历剔除，不造零量或前填 bar。
- **完整导出**：超过预览上限必须取完整 CSV 导出（截断提示存在时内联表不作为全量）；一次完整尝试（MCP+CSV GET+解码+解析+最终采纳）共享同一个有限绝对 deadline。导出使用本机 `curl` 子进程（参数向量、`-q` 为第一个参数、不继承代理/curlrc/netrc/cookie/MCP 凭据、正常 TLS、不跟随重定向、不重试）。父进程在启动前、轮询（≤20ms）、退出后和资格判定前复查绝对 deadline 与停止信号；取消或失败时终止并回收该子进程。`--max-filesize` 只是补充上限，父进程自己限制响应头与正文实际字节，并拒绝错误状态、非 `text/csv`/`application/csv`、非 identity 编码、矛盾或超限 Content-Length 与截断正文。缺少 curl 或当前平台无法有界排空管道时，该可选源明确失败并走既有兜底，不声称 Windows 已验证。外层无 deadline 时按「MCP 配置超时 + 导出阶段余量」自建并为后续源预留 fallback 份额。仅允许 `o.thsi.cn` 的已验证结果缓存 CSV 路径；唯一允许 HTTP→HTTPS 协议升级（仅改协议、绝不先访问 HTTP），拒绝 userinfo/端口/查询串/片段/相似域/其他路径与协议。
- **同报告复用与缓存**：活跃 ResearchRun 的日线槽是该报告内唯一权威窗口（同时存在股票作用域时也不再分叉）；没有 run 时，当前股票任务作用域在同一把锁里采纳、标记已消费并返回实际采用帧。启用范围内不采纳持久 DB 命中：断点续传、趋势、今日/昨日上下文、Agent 历史与深研阶段 0 都从这一帧读取；扩窗整窗重取，同源且重叠一致才替换，已消费窗口不换源——换源或重叠值冲突的扩窗对该次需求显式失败（拒绝原因随既有错误路径到达 Agent 工具、取数入口与阶段 0 限制注记，已采用帧保留给已满足的更短需求复用；最终报告在复用保留帧的同时如实保留该未满足扩窗注记，仅在 run 内记录的同一需求被后续一致采纳实际覆盖（行数或请求跨度起点）后清除——该状态的记录、消解与快照统一在 run 既有锁内（迟到拒绝按当前权威帧复核、不复活已解决状态，并发消解幂等）；同源一致短窗是真实可得历史如 IPO，不当作拒绝）。停止与外层 deadline 在复用、发布、落库和工具返回前复查，不把取消或超时收成缺失数据。跨报告/进程重新取全窗是本票明确代价。任何模式下读取范围含本票遗留 iFinD 行（含混合）的 DB 窗口都被拒绝并整窗走原链重取——该资格边界统一覆盖断点续传、趋势、普通/Agent 今日昨日上下文、Agent 预取与工具入口；启用范围内共享窗口获取失败时不以旧 DB 行复活；纯旧源混存缓存保持既有规则；不删除历史报告、不重写全局缓存最小行数。窗口记录与派生上下文统一携带真实日线来源（`data_source`）、iFinD 窗口的价格口径（前复权(现金分红)）与窗口实际截止日（不冒充供应商回传 baseDate），报告上下文包按实际来源标注。每一张匹配表在采纳其行之前独立校验量/额实际单位，后表不能因前表缺单位而跳过。
- **契约与回滚**：日线口径纳入 `data_source_contract`（`-ifind-daily-cashqfq-v1` 段），旧成功报告不沿用新日线窗口。回滚不是只关一个开关：若当前 `FINANCIAL_PRIMARY_SOURCE=ifind` 且没有完整 HTTP 配置，必须同时设 `FINANCIAL_PRIMARY_SOURCE=choice` 与 `ENABLE_IFIND_MCP=false`，并保持 `DATA_SOURCE_PROFILE=choice` 后按现有入口重启。这一对设置也会把既有财务 iFinD 切回 Choice，不是日线单独回滚；仅在文首 HTTP 组合就绪时可以单独关闭 `ENABLE_IFIND_MCP`。缓存读取仍拒绝含 iFinD 遗留行的不合格窗口，纯旧源缓存行为保留，不删除历史报告。板块目录/成员/指数/排行、公告、分钟行情、其他市场与北交所未获资格，保持原路由。

## issue #94：扩窗需求的同源来源约束（2026-11）

前置研究（[Issue #89](https://github.com/SkillingX/daily_stock_analysis/issues/89)）记录的真实场景：iFinD 长窗口失败后候选链真实请求东财日线，但换源候选注定被既有跨源整窗一致性保护拒绝，出站完全浪费且该扩窗需求仍未满足。启用范围内已采用窗口未被替换前，扩窗需求（含强制刷新）把已采用来源作为 `DataFetcherManager.get_daily_data` 新增的 `constraint_source` 约束传入——只有同名数据源出站（iFinD 预置尝试仅当约束即 `IfindDailyFetcher` 时参与），其余候选跳过并在错误摘要中如实记录「未出站」，不冒充供应商故障；约束在不适用市场显式失败而非静默忽略。

保护与语义不变：换源/重叠冲突的拒绝路径（`_expansion_rejection`）原样保留作为兜底，失败原因、真实缺项、超时/停止复查、整窗资格校验、候选相对次序全部不变；不传约束的调用方（普通分析、告警、回测等）行为不变，不新增配置。约束使换源候选不再产生「成功取数后被拒」的结果，因此同源真实失败（manager 错误、源级超时、空窗口、截止裁剪失败）改经 run owner 方法 `record_failed_daily_expansion` 进入同一份持久未满足记录：锁内按当前权威帧复核——无已采纳帧的首取失败不误标（通用缺项语义不变）、已覆盖需求不记录、取消照常传播不误标；披露以锁内帧来源包装成与换源拒绝同形的诚实原因。失败原因统一脱敏限长（issue #94 复审收敛）：manager 异常串会经 loader 三个失败分支进日志、失败 memo、直接返回值与 run 持久未满足，再进报告 limitations——loader 在原因构造处统一走既有诊断脱敏规范 `run_diagnostics.sanitize_diagnostic_text`（与供应商诊断同一标准，保留非敏感端点 URL 等安全上下文，限长 300），保留可诊断错误类型名；unmet 两个 owner 写入方法（`record_unmet_daily_window`/`record_failed_daily_expansion`）在持久边界再次入库前脱敏，报告历史装配注记两个入口（`_safe_history` 的缺失原因注记与装配异常注记）按同一规范入库；合成密钥全链路测试与无敏感数据普通错误回归钉住该语义。报告侧 `sync_unmet_history_notes` 的清除/重建闭环照常工作：短窗恢复（复用保留帧）不丢失长窗未满足注记，后续真正长窗同源采纳在采纳锁内按既有覆盖消解机制清除。标准 HTTP CPS=6 同口径整窗候选仅在已验证的证券范围内可选启用，见下方 issue #91；扩大范围仍需供应商单位契约或充分可重复的资格证据。iFinD 实时快照（时间/量单位未合格）与深研产业链行业涨跌排行（同分类来源均为东财，非东财分类不同不可冒充）保持原路由，未覆盖项如实披露。

预算与诊断同样按受约束后的真实候选链计算，不为被排除候选预留或报告：约束为 `IfindDailyFetcher` 时通用链不存在任何同源候选，iFinD 预置尝试不再为幻影 fallback 预留尝试预算（否则仅剩 iFinD 可尝试且外层剩 20 秒时，预留 `min(8, 20×0.3)`=6 秒会把本可在 16 秒完成的请求提前截断到约 14 秒），失败诊断的 `fallback_to` 也不再报告将被跳过的来源；约束为某个普通候选时，该候选之后没有同源候选，同样不预留预算、不报告虚假 fallback、不出现指向被跳过源的「数据源切换」日志，「预算耗尽剩余 N 个数据源未尝试」的 N 只计入真实可尝试候选。无约束路径的上述预算与诊断逐位保持既有行为（非末位候选预留、末位候选不预留、fallback 链照旧）。

## 标准 HTTP 主营分产品和十大股东

在 `DATA_SOURCE_PROFILE=choice` 下配置有效的 `IFIND_HTTP_REFRESH_TOKEN`、`ENABLE_IFIND_HTTP_API=true` 和 `IFIND_HTTP_DETAILS_FIRST=true` 后重启。开关默认关闭，独立于普通财务和公司资料开关。手动个股、专项和深研在原有取数边界内使用 HTTP，独立明细支持指定财期。自选股调度也适用。深研资金研究员不补查股东，业务研究员仅补缺主营。关闭 MCP 后，可使用 Choice 主源或文首完整 HTTP 组合。

- 主营按产品读取同一张表，要求同证券、同财期、排名和金额回显一致，金额以人民币元计。以初披合并营业总收入、营业成本核对分项。成本不匹配时只保留已核对收入。毛利及毛利率须符合收入减成本及毛利除以收入，缺项不补零。整期确无明细时沿用原有深研前期参考规则，单独读取不自动跨期。年度比较只认同名同口径产品，不按排名推断改名。
- 十大股东按名次分十次读取，股数以股为单位，明确冲突的单位拒绝。总股本必须是正整数，十名合计不得超过总股本，复算总持股占比与披露合计相差不得超过 0.005 个百分点。不能用流通股东或流通股本替代。完整两期名单的比较是集中度之差，单位为百分点，不能解释成任何股东的增减持。排名重复、披露滞后、总量矛盾时不出变动结论。
- 一组明细共享 HTTP 超时与外层剩余预算，按较短者执行。合格结果可缓存，强刷跳过旧值。未核实的字段保留缺口，禁止把残留密钥当作 MCP 授权。Choice 原有补缺资格不变。在 MCP 已启用或 Choice 主源下关闭 `IFIND_HTTP_DETAILS_FIRST` 并重启即可恢复原路径，无需迁移数据。

## 标准 HTTP 估值、公司和概念

在 Choice 部署开启 `ENABLE_IFIND_HTTP_API` 并配置刷新令牌后，可独立设置 `IFIND_HTTP_PROFILE_FIRST=true`。不要求同时启用普通财务或日线优先开关。重启使用该配置的进程后生效。

- 现有 iFinD 主源的手动个股、财务与基本面专项、个股深研在最近已完成交易日用不复权日线核对收盘价、成交量及金额。仅有报价、请求日期或停牌时重复的旧值不能证明实际成交。估值基础函数要求证券和日期逐项匹配，PE TTM 用公告日基准 101，PB 只采纳专用 `ths_pb_mrq_stock`，不以最新 PB 补缺。总市值和流通市值为人民币元。无法证明的项保留缺口及原有 Choice 补缺边界，不放宽零 Choice 深研限制。
- 同步复用板块服务的申万 2021 一级目录。观察日来自查询条件，指数代码独立标注。概念只代表查询时最新归属，不能推断历史行业。公司批次增加无参股票简称，缺项仍按 MCP 开关及预算补缺。主营明细和股东查询保持原路由。
- Agent 和行业报告共用 HTTP 概念入口。Choice 主源的估值仍走 Choice。iFinD 主源在完整 HTTP 配置下可以独立启动，是否停订需另行评估。关闭 MCP 后交叉验证不使用残留凭据。
- 在 MCP 已启用或 Choice 主源下关闭 `IFIND_HTTP_PROFILE_FIRST` 并重启恢复原路由，旧报告保留可读，相关报告与快照按策略分隔。自选股调度和手动个股共享该策略。

## 标准 HTTP 财务和主力资金

在 `DATA_SOURCE_PROFILE=choice` 下启用 `ENABLE_IFIND_HTTP_API`、配置刷新令牌并显式设置 `IFIND_HTTP_FINANCIAL_FIRST=true`，重启后对手动普通个股、财务分析和基本面专项生效，iFinD 主源的独立问股和自选股调度同样适用。预警、回测和罗盘保持原范围。深研、年报和季报已有的 HTTP 路由独立于此开关。

- 保持主源选择。Choice 主源时 HTTP 可独立同财期核验和补缺，资金仍走 Choice。iFinD 主源需配置 MCP 或文首完整 HTTP 组合。HTTP 与 MCP 同属同花顺，不能互证。快照按合并调整口径读取金额，年报序列用初披合并口径，未证明调整口径的比例不冒充合并调整值。仅接受日期参数的 ROE、毛利率和两项同比若缺合并报表口径，保留比较读数，不纳入当前单源评分。
- 双开且启用财务优先时，收盘当天的资金或历史 HTTP 失败后的 MCP 补查按明确日期区间请求（常规向前 180 个自然日，短问句常只有缩放预览）。同一回执有导出时复用日线的受限 CSV 下载，要求参数元、原始金额列无缩放、证券和日期一致，逐项核对亿元预览（四位小数最大舍入差 5000 元）。无导出时仍严格拒绝单位冲突。验证失败走原有回退，不将不同渠道拼成整窗。额外下载消耗同一截止预算，增加调度流量，上线前需核对授权和配额。
- iFinD 主源历史资金按上海交易日取单源人民币元，1/5/10 日不跨渠道拼接。收盘当天双开先查 MCP，若最新已收盘交易日 T 缺失，所有 iFinD 渠道只展示完整 T−1 窗口并注明实际日期。资金维度降级、保留证据，不启动资金模型评分。盘中和休市日按交易日历确定 T。**当日定稿时效尚未证实，仍阻断完全停用 MCP**。禁止 Choice 回退的深研不补查 Choice。
- 在 MCP 已启用或 Choice 主源下关闭 `IFIND_HTTP_FINANCIAL_FIRST` 并重启即可回滚。普通财务报告及快照按实际参与身份追加 `-http-fin-v1`，切换时旧报告仍可查阅，不跨策略复用。无需迁移数据。

## 标准 HTTP 现金分红前复权日线

默认关闭 HTTP。只启用 `ENABLE_IFIND_HTTP_API` 时保留旧策略，个股深研优先 MCP，再尝试 HTTP，普通分析不增加 HTTP 请求。

同时设置 `IFIND_HTTP_DAILY_FIRST=true` 后，手动 Web/API、机器人、CLI 普通个股任务及个股深研先尝试 HTTP。仅在首取失败或不可用时，按已有资格尝试 MCP 和其他来源。单独使用 HTTP 日线可关闭 MCP，财务主源独立启用条件见文首。本开关不改变财务、资金、概念或公司资料的调用资格。

普通分析只授权当前任务的目标证券。内置定时任务（含 API 手动触发的自选股批次）及外部定时器调用普通 CLI 时，与手动分析共用策略。预警、回测、罗盘和独立历史查询保持原路由。Docker 继续通过 env_file 注入配置。修改后重启使用该配置的进程。

### 配置

| 环境变量 | 默认 | 说明 |
|---|---|---|
| `IFIND_HTTP_DETAILS_FIRST` | `false` | 启用主营分产品及十大股东 HTTP 策略，需要总开关开启 |
| `IFIND_HTTP_PROFILE_FIRST` | `false` | 启用 iFinD 估值、公司、行业及概念 HTTP 策略，需要总开关开启 |
| `IFIND_HTTP_FINANCIAL_FIRST` | `false` | 普通财务及历史资金 HTTP 优先，需要总开关开启 |
| `IFIND_HTTP_DAILY_FIRST` | `false` | 显式启用手动普通个股与深研的 HTTP 日线优先策略，需要下方总开关开启 |
| `ENABLE_IFIND_HTTP_API` | `false` | 总开关；启用要求 `DATA_SOURCE_PROFILE=choice` + 有效凭据 + 有限正超时，缺任一项启动校验显式失败 |
| `IFIND_HTTP_REFRESH_TOKEN` | （空） | 唯一凭据（长期有效；网页版超级命令「账号详情」可获取）。进程内自动获取/缓存 access_token，过期或被 401/403 拒绝时经官方端点续用（不调用 update access token、不改变 refresh_token） |
| `IFIND_HTTP_TIMEOUT_SECONDS` | `30` | 单次尝试预算（经绝对 deadline 由 curl `--max-time` 硬性承载） |

- 凭据与 MCP token 独立互不通用、互不充当对方启用条件；凭据只进请求 header 与 0600 临时文件，不落日志/仓库/报告；设置页/registry 掩码显示；首次配置经私有 `.env`/部署秘密注入。
- 配额（官方权限页）：正式/试用行情 1.5 亿条/周；双请求成本每窗口约 `2×6×N` 单元格（250 日约 3000 条）。历史行情取值年限：试用/免费账号仅最近 5 年，更长窗口按供应商拒绝走兜底。

### 路由范围（沪深普通股资格段，代表样本验证）

- HTTP 候选对 `qualified_daily_identity` 的**全部沪深普通股资格段**路由（第十九轮段级方案，第十一轮 8 股白名单已删除）：沪 6 开头 + 深 000/001/002/003/300/301；ETF（沪 51/52/56/58、深 15/16/18）、B 股（900/200）、指数（含 `000001.SH` 显式身份）、北交所、港美股、格式错误仍在既有资格层拒绝——返回 None、保持原有候选（MCP/东财兜底），不出站、不计供应商故障。
- 任务窗口读取与候选路由按同一范围判定。合格任务绕过持久化日线命中，扩窗时只允许已采用的来源，不混拼 MCP 与 HTTP。历史截止日早于最近已完成交易日时仍跳过两种 iFinD 日线。
- **证据是代表样本级，不是全市场或接口契约证明**：官方对 THS_HQ 量额单位零声明（手册/FAQ/权限页均无）。量纲绝对单位（股/元）由交易所官方公开数据对照验证——沪市 `query.sse.com.cn` 官方概况接口 603259@2024-07-03 单股单日精确锚（量额差 ±50 容差内）+ 10 只×2 个交易日量纲锚；深交所个股页快照 4 只（003816/003021/301269/301308）amount 粗量纲锚（亿元两位小数，偏差 −0.014%~−0.172%）；此前 16 只与东财的逐日量额对照（600519/600031 各 250 日 + 其余各 47 日）。样本覆盖已采样段 600/601/603/605/688 与深 000/001/002/003/300/301——**沪市资格实现是「6 开头」，覆盖 689（CDR）等未采样前缀，未采样前缀与未采样标的均不称作已验证**；交易所概况/快照与供应商行情存在 0.01%~0.2% 的系统统计差（成因未定源），量级对照不宣称精确等价，也不宣称长期恒定，更不构成供应商对全市场的官方保证。
- **范围外保持原有候选**：资格段外的证券不出站；资格段内的证券每个窗口仍须通过量额自洽校验（见下），任一不满足整窗拒绝走兜底——「尽量减少东财调用」以逐窗口量额自洽校验（同 iFinD 双 CPS）与代表样本跨源对照承载，不逐股认证。

### 财务快照八项

- `ENABLE_IFIND_HTTP_API` 开关扩展为标准 HTTP API 两类能力：日线候选（范围见上文）+ **财务快照八项**（营业收入/归母净利润/加权ROE/销售毛利率/营收同比/归母同比/资产总计/负债合计，`financial_snapshot` 八字段）。参与资格由 `http_financial_participation_active` 统一判定，深研使用原授权，普通个股与专项另需启用财务优先开关。
- 接入形态（第三十二轮收敛）：`financial_snapshot_with_fallback` 统一入口——`period=None` 主源多期语义经 API **字段级「有值的最新期」合并**（第三十九轮对齐 `select_current_financials` protected 契约、第四十一轮修正：从最近季度末往回逐期请求、每字段在最先遇到的有值期定格——**资产/负债单侧候选按真实期入快照**（第四十四轮定稿：不为其旧期配对额外扫描——同主期装配契约（`_qualified_ifind_balance` 同财期）裁决其采纳，不满足则缺口如实披露走既有 MCP/Choice 同主期兜底）；**逐字段最新承诺**（第四十五轮定稿）：缺失字段在候选期与预算线内继续探测有值最新期（探测优先于 MCP 补缺），自然缺项探测后仍缺则安全降级走 MCP 补缺/缺口披露不假称等价；全字段齐提前完成（通常 1-3 次出站，实测单期 ~0.6s）；后续期非取消失败时保留已合并合格字段（不整体丢弃）转交补缺/披露；通常 1-3 次出站）；具体报告期走单期入口。每字段按官方 `get_indicator_params` 模板出参（roe 仅 TD、毛利率/同比/披露日仅 D、四指标 D+C——不给单参指标传多余参数）；API 部分缺失由 MCP 补缺，财期契约**按调用形态区分**（第四十轮修正第三十九轮的过宽合并）：具体期（Choice 次源/单期契约）MCP 候选经归一化比较等于请求期才拼（指定 2026-09-30 不得填入 2025-12-31）；period=None 主源多期为 protected 语义（MCP 候选携带自身财期真实标注补入——不同财期不混称同一期）；每字段来源渠道/家族标注保持真实；API 整体失败/不合格快照级回退 MCP；MCP 失败按既有 `SourceReadError` 传播走 Choice 等兜底。401/403 鉴权强制续用重试一次（与日线 authorized 模式一致）；**预算预留按实际可用计算与候选能力**（第三十八/四十六轮：choice 主源核验预留按真正合格候选——只含实际开启且合格的候选（MCP 按开关；HTTP 按开关+凭据+资格，关闭或资格不满足不虚占默认 timeout）而不仅 enable_ifind_mcp——MCP 关/HTTP 开时慢 Choice 与可选研究不得占满总 deadline 使 HTTP 补充无时间；`available=deadline-now`、`budget=min(cap+解析余量, available)`、`reserve=min(8, budget×30%)`——短预算下 reserve 不被外层 deadline 截断，HTTP 用满 API 份额后 MCP 兜底仍有正剩余；bool 值不是财务数字显式拒绝，不伪装合格、不阻止 MCP 同期补缺）；MCP 兜底/补缺参与按**显式开关+实际配置**同时判定（用户关闭 MCP 但遗留 endpoint/token 时不得错误出站；关闭即 API 失败按实际类别上抛——超时→timeout、401/403→authentication_failed、429→rate_limited、其他 http→http_XXX 具体状态、资格→permission_denied、凭据缺失→invalid_configuration——诊断文本在脱敏日志、异常链保留，走既有 Choice 兜底）；错误层级收敛——用户取消（`ResearchStopped` 是 `TimeoutError` 子类）显式穿透不回退不消耗 MCP 出站，curl/token 的 deadline `TimeoutError` 与网络/认证/格式失败同按既有单源失败契约回退 MCP（MCP 复用同一绝对 deadline，不延长原预算）；**多期探测只在入口预留一次（2026-11-18 修复）**——各单期出站复用入口预留的同一绝对 API 截止，不再逐期重套预留公式把同一预算重复扣减（600031 生产事件：90 秒阶段预算、财务半窗 45 秒，两层预留把 API 份额压到 45→27→约 19 秒）；共享父截止、处理余量、后续财期预算线、已取得读数保留与取消穿透语义不变，单期公开入口仍自行预留一次。单次传输在 curl 边界另受**该次配置单请求上限**收窄：finance 出站 `--max-time` 取「API 阶段剩余」与 `IFIND_HTTP_TIMEOUT_SECONDS` 的最小值（cap=8 时 API 阶段=cap+余量-reserve=9.1s，单次传输仍 ≤8s；该上限随配置取值，不硬编码 30），传输诊断并列保留 `budget_at_start`（真实剩余预算）与 `max_time`（实际收窄值），其他端点不受影响。
- 资格语义（第三十二轮）：缺失不伪装（自然缺项不进快照、不补零不推算）；`disclosed_at` 只取披露日指标实际值；**采纳前按分析时点校验披露时点**——披露日缺失（未披露期，供应商可能回退旧值）或晚于今日 → 该期拒绝（`invalid_response`，细分原因进日志）走 MCP 兜底；报表口径按字段证据（第二十轮审查收敛）：仅 **D+C 指标**（营收/归母/资产/负债，请求携带 C='3' 合并报表(调整) 枚举）标注 `statement_scope="consolidated"` + `adjustment="restated"`（经既有采纳门 `_eligible_current_financial` 合格）；**d_only 指标**（ROE/毛利率/营收同比/归母同比——请求仅日期参数，数值与 D+C 接近不构成调整口径证据）口径按真实未知（None）标注、不伪装 restated——fallback 按「口径待补」交既有 MCP 补缺——补缺财期契约按调用形态区分（既有第四十轮两形态，对口径待补同样适用）：``period`` 具体值要求 MCP 候选经归一化**等于请求期**才拼；``period=None``（主源多期）protected 语义下 MCP 候选**携带自身真实财期**补入（不要求与 API 期一致，消费层按字段自身期处理）；候选须值有限，渠道标注保持 MCP 原样。MCP 补缺真实失败（SourceReadError/传输/超时）按既有补缺失败契约处理：日志保真留痕（脱敏 warning，超时同样记日志）、有效 API 字段保留、无资格值不采信、不吞取消——失败原因不透传最终报告（``normalization_error`` 保留口径未知等原始拒因，不借其扩展诊断协议）。`period_basis`（年报 annual/其余 YTD）不变。来源标注（第三十三轮修正）：`source="ifind"` + `source_family` 不显式设置由 AnchorReading 自动推导 `"ths"`（与 MCP 读数同供应商家族——同花顺 HTTP 与 MCP 是同一来源，不得被交叉验证独立性判定误判为独立来源；传输渠道区分仅存在于回退警告日志，日志经 refresh token 二次脱敏），caliber 对齐 MCP 规范值（weighted_roe/operating_revenue/parent_net_profit/gross_margin/balance_sheet_total 等）。
- 缓存按财务策略分段。iFinD 主源启用 HTTP 时，深研缓存额外区分收盘时效版本，旧报告可回读。盘中 HTTP 窗口跨收盘后须刷新。

### 四年已披露年报序列（个股财务专项，issue #109）

- **出站条件与深研门分离**：`ENABLE_IFIND_HTTP_API` 的第三类能力——个股财务专项的四年年报序列（`ifind_http_annual_series`）。出站条件按 #108 定义：choice profile + 开关 + 有效 refresh_token 与超时 + 证券资格（不含深研执行上下文门——深研快照八项的参与判定 `http_financial_participation_active` 不变，深研与其他财务入口的取数策略不受本节影响）。开关关闭或资格不满足时专项直接走既有 Choice 年报路径，零标准 API 出站。
- **请求形态**：显式报告期（去年年末往前 YYYY1231）逐期单批请求，**候选窗取 limit+2 期**（沿用既有 Choice 年报候选窗），取得满四份已披露年报即止——1~4 月最新财年确未披露时不漏取更早年；同一 `basic_data_service` 端点复用既有认证传输与预算预留（入口一次预留，各期复用绝对截止）；金额指标用 **C='1' 合并报表（初次披露）**——营收/归母净利/总资产/总负债之外新增经营现金流净额 `ths_ncf_from_oa_stock`（官方模板：报告期+报表类型）；披露加权 ROE 与毛利率仅带报告期，口径未证明，不贴 C=1 标签（与快照 d_only 同一标注纪律）；C=1 的 D+C 读数标 `consolidated/unadjusted`（与 Choice 年报 unadjusted 契约对齐），资产负债率按同口径金额 Decimal 计算。
- **响应回显核对（仅专项路径）**：真实响应形态（300260.SZ 20251231 C=1 实测核对，参考 `sector_sw_market` 同形态处理）——回显在**响应根** `payload['inputParams']['params']`（不在 tables[0]，后者只有 `thscode`/`table`），每条目 `{"function": 指标, "id": ..., "params": [{"name": "FDREPORT"（报告期）/"FL"（报表类型 C 枚举）, "value": ...}]}`，披露组 `function=ths_regular_report_actual_dd_stock` 同样携带 FDREPORT。专项路径单遍核对所有已知组的相关回显：日期按严格 YYYYMMDD/YYYY-MM-DD 归一化（不截断）、同名参数矛盾重复（[错误, 正确] last-wins 陷阱）与错误 FDREPORT/FL 一律整期按期次级 `invalid_response` 拒绝并继续更早候选——不按请求期冒充财期、不给数值贴错误 C 口径；无回显无从核对如实跳过；日志只记内部矛盾类型不回显供应商原串；共享快照路径默认不核对（`period_echo=False`），既有语义不变；证券归属矛盾在专项路径同为期次级拒绝（可继续更早候选），共享路径保持既有 `DataFetchError`。
- **跨年展示**：1 至 4 月查询上一年度，业务成功、证券及期次校验通过，且实际披露日和七项指标均明确返回单元素空值数组时，标记 `pending_annual_year`。该年份不参与计算或计为缺口，报告列出实际采用年度。待确认不代表已证明未披露。完整性仍要求其余年报、季报证据达标，手动刷新可获取新披露数据。
- **未知与失败语义**：除上述完整空行和已核实的上市前不适用期外，披露日缺失、占位符和不可解析文本均按 `invalid_response` 处理——**没有供应商正证据不宣称「确定未披露」，不使用硬编码披露日历推断**；期次级响应矛盾继续更早候选，硬失败（配额/认证/权限）与传输失败保留已取得序列并停止，首期即失败传播回退；用户取消（`ResearchStopped`）穿透不回退；预算中断的剩余候选期记 `budget_exhausted` 缺口（不凭 missing 空白把短序列伪装成完整）。相关披露窗口可参见[深交所上市规则第 5.2.2 条](https://docs.static.szse.cn/www/lawrules/rule/stock/W020260424747613955674.pdf#page=61)。年度保留条件：该期读数至少含一项核心金额（营收/归母净利/经营现金流净额/总资产/总负债）；仅非核心值（ROE/毛利率）的年份不保留（`no_core_amount`）。整组无任何含核心金额年度读数 → `SourceReadError` 由专项回退 Choice 整组（防混拼两种调整口径）。
- **专项消费与完整性**：报告状态与同日复用按统一完整性判定（五项核心金额齐备+年度覆盖完整+最新两期相邻同口径；**覆盖完整要求四份已披露年报，短序列完整需要同证券已证实的上市/披露覆盖证据**——iFinD 标准 API 在专项财务批次中可返回同证券首次上市日 `ths_sfssrq_stock`。常规披露窗口在上市前已结束且同财期实际披露日返回空值时，缺失视为上市前不适用。仍采用合格的上市前读数，身份、日期或取数失败保持缺口；见 `docs/choice-quantapi-integration.md` 年度财报与财务报告节）。专项不设独立数据缓存（`generate_report` 取数前总是设置 `financial_refresh`，独立缓存会被正常入口绕过成死层），频控由同日报告复用承载；legacy 专项投影（`project_balances`）不读写共享 `fin_series_legacy_v2` 缓存，共享输出键集不变（业绩分析等消费方不受影响）。

### 最新已披露季报锁定与比较期（个股财务专项，issue #110 修订）

- **单 slot 采集路径**：三个 slot（本期锁定探测 / 上年同期 / 上年末）共用一条 `ifind_http_quarterly_current → _acquire_slot` 路径——标准 API 资格内先读（披露门合格但金额全空也保留已验证披露日，窄参数 `allow_disclosed_empty` 仅专项路径、共享/年报默认拒绝语义不变）；HTTP 失败、不合格或该 slot 必需字段缺失时，已启用且具备有效配置的 MCP 对**同一精确期**至多尝试一次，候选逐字段过统一资格门后并入缺项；HTTP 已接受字段优先不被覆盖；全槽位覆盖（含比较期角色外字段如上年末收入/成本缺失）不发 MCP。标准 API 不参与时 MCP 可单独承载（凭据独立）；两渠道均不可用零出站返回结构化缺口。
- **季度 MCP 批次**（`IfindFetcher.quarterly_snapshot`）：显式期问句只含季度组所需字段（营收/归母净利/经营现金流净额/营业成本/资产/负债，合并报表（调整）），逐字段复用共享 `_parse_ifind_response` 出证（实际报告期/单位/币种/报表类型/调整口径/披露日期列）；共享 `financial_snapshot` 默认问句与字段集逐字不变。`op_cash_flow`/`operating_cost` 为增量字段（`_PERIOD_FIELDS`/`MONEY_ANCHORS`/caliber 映射），既有字段语义不变。实测披露列常为空、元数据可致 `unit_conflict`——资格门如实拒绝留缺口，不放宽、不由 HTTP/请求日代拟。
- **统一资格门**（`_quarterly_mcp_rejection`，承载/补缺/同源核对共用）：字段 caliber 与季报规格一致；单位 currency_base、币种 CNY、无 `normalization_error`；财期与请求**精确相等**（真实解析器的实际报告期，不由请求期冒充）；期间基数匹配 slot 角色（非年末期 YTD 累计、上年末 annual，`single_quarter` 单季列一律拒绝）；报表口径 consolidated + restated（与 C='3' 组一致）；披露证据独立可证实（真实解析器产出、可解析、严格晚于报告期、不晚于今日——不接纳披露字符串真值性）。健康值零验证出站、不因数字碰巧相等交叉标记；资格门通过且与标准 API 一致的重合字段标 `cross_checked`（同源核对——同属同花顺家族，非独立核验）；渠道逐字段保留（`field_meta.channel`）。
- **选期与展示**：从最近的候选期往前，选取第一份能核实披露的季报。披露日为空、占位或不可解析时继续查较早候选。报告展示实际采用的财期和披露日。较新一期未核实只记取数诊断，季报核心金额和比较值按实际采用期核对。传输或业务失败先尝试同一期 MCP，两渠道均无证据时结束探测。
- **预算**：标准 API 入口一次预留（`_finance_api_deadline`，与年报序列同模式），HTTP 读取受其子截止约束；**MCP 读取原阶段/父预算**——MCP 阶段临时恢复外层 `request_deadline`（`mcp_client`/`query` 取 outer min，不恢复会被剪到 API 子截止，真耗尽时回退不可用）；slot 预算门（floor）只跳过 HTTP 读取，不反向阻断原预算内的 MCP；两预算均耗尽才记 `budget_exhausted`。
- **消费与完整性**：季报核心证据纳入统一完整性判定（本期五项核心金额 + 上年同期累计三项流量可比 + 上年末两项余额可比）——报告状态与同日复用同一结论；同证券上市日晚于比较期的常规披露窗口，且该期没有合格披露证据时，上市前比较缺项不影响完整性；两渠道均无合格季报时保留已取得年报并保存部分报告；无锁定季报时 `analysis.quarterly` 为 None（严格 Pydantic 视图 `FinancialQuarterly`/`FinancialQuarterlyRow`/`FinancialQuarterlySlot`/`FinancialQuarterlyField`，历史报告原样可读）；视图按期次呈现真实渠道徽标与披露日（`slots`），两渠道实际采用字段的逐值证据（`field_evidence`，含营业成本、期间、单位、口径和披露日）；槽位切换到 MCP 后保留标准 API 的脱敏缺口或失败原因；视图行由 service 以 Decimal 预计算，模板缺项为独立破折号。
### 量额资格与能力边界

- 每个窗口采纳前做两笔请求（CPS=6 取数 + CPS=1 不复权对照），要求：两响应日期集合一致、量额逐日精确相等（不随复权变动）、未复权成交均价 `amount/volume` ∈ 当日**未复权** `[low, high]`（一字板闭区间成立）。任一不满足整窗拒绝走兜底；价格比较只用未复权行。
- **能力边界**：把量额以同一倍率缩放（如各 ×100，百股/百元量纲）VWAP 不变、判据照样通过——双请求证明的是「量额互一致、未复权、比率正确」，**不能证明绝对单位是 股/元**，该同倍率缩放不可被当前运行时校验检测（测试锁定），绝对单位证据来自交易所官方对照与供应商间一致性（段级代表性），不虚构拦截。价格侧已知差异：605499 除息（2026-09-24）前后 17/47 条 CPS=6 前复权价与第三方存在约 −0.03 元的未定源差异（交易所证实除息、算法根因未证实）——复权价无运行时判据，如实披露。

### 失败 / 取消 / 超时

- **传输**：本机 curl 子进程（复用 MCP 导出的可中断传输模式）——`--max-time` 限制请求总时间（配置预算与剩余 deadline 取小）；父进程每 20ms 检查停止信号与 deadline，取消（`ResearchStopped`）时终止并回收子进程；字节边界由父进程自数。子进程环境只继承 PATH（无代理/curlrc/netrc/cookie），正常 TLS、不跟随重定向、不重试；Windows 明确失败走既有兜底。**失败诊断元数据（2026-11-18，最小化）**：curl `--write-out` 经 `%{stderr}` 重定向到独立 stderr 通道（curl ≥7.75 为环境前置条件，本机与生产 curl 均满足；帧有界累积，元数据只从 stderr 提取、任何情况下不改写业务 stdout——正文含哨兵文本亦原样保留，正文边界检查只看 stdout）——传输失败与非 200 响应按白名单解析并记一行 warning：端点标签、curl 退出码、HTTP 状态、实际节点 IP、DNS/TCP/TLS/首字节/总耗时、尝试开始剩余预算与耗时、可取得的 `x-request-id`（白名单字符过滤 + 限长 128）、当前 run 关联（可取得时）；不输出 URL 参数/header/正文/原始 stderr/凭据；硬截止或取消杀进程时缺项如实标不可得，不为等统计延长请求；诊断采集失败不覆盖原异常或令失败变成功。非 200 响应（传输完成、HTTP 层异常）同样以 warning 保留现场（不推断额度/限流原因，正文与 header 不记录），200 成功路径仅 debug 级（不显著增加常规日志量）。历史 curl 52（空回复）的供应商侧根因仍未定位，该诊断用于下一次真实失败时匹配接入层日志，不宣称已修复外部断连。
- **token 生命周期**：access_token 官方有效期 7 天（`expired_time` 防御解析，缺失按 6 天回退、60 秒提前刷新）；被 401/403 拒绝时强制续用并重试同一请求一次，仍被拒则错误指向 refresh_token 有效性/账号权限；刷新后的 5xx/网络/超时保留真实原因，首次换取成功后的业务失败原因保真不重试。token 等待锁分段轮询（每 0.1s 响应停止/deadline），并发换取单飞（每凭据一次出站），并发强制刷新按换取时间去重。
- **熔断与诊断**：健康熔断按 `daily_data:cn:IfindHttpDailyFetcher` 独立计数，取号（探测名额）只发生在真正出站；`fallback_to` 是诊断观察时点的下一候选（纯读观察），**不是并发保证**——观察与实际出站之间熔断状态可被并发请求改变，以实际出站结果为准。预算与 fallback 语义与 MCP 预置尝试同构（约束生效时不为被排除来源预留或报告）。
- **缓存身份**：`data_source_contract` 在原 HTTP 策略含 `-ifind-http-daily-v1`，HTTP 优先策略改用 `-ifind-http-daily-first-v1`——MCP×HTTP 四象限身份互不相同，HTTP 开启后普通非强刷不复用关闭期旧报告/维度缓存（重新获取让新源出站）。普通财务与日线开关独立，见上方财务策略。
- **共享 `StockDaily` 表契约（第二十四轮）**：标准 HTTP 日线行**不落跨业务共享日线表**——`save_daily_data` 在存储层统一过滤 `IfindHttpDailyFetcher` 来源（精确匹配，判定单一来源 `is_ifind_http_daily_source`），覆盖深研工具、主流程、Agent 预取等全部现有与后续写库入口。深研窗口只在内存共享作用域（run 槽位/股票任务作用域）内复用与扩窗，深研读取路径不读该表，因此不入库不影响深研任何行为；旧源（东财兜底等）与 MCP 来源行照常按既有 UPSERT 语义写库，普通链路读库始终命中的是未被覆盖的旧源行（含混合来源语义不变）。真实 SQLite 库完整序列回归（旧源行→深研首取/复用/扩窗→普通读库→直接读表→HTTP 失败回退→全关对照→并发旧源写入）见 `tests/test_ifind_http_daily_shared_db.py`。

### 回滚

1. 只回滚日线优先策略时，关闭 `IFIND_HTTP_DAILY_FIRST` 并重启。要完全关闭个股 HTTP，先关闭日线、财务、公司资料和明细优先开关，**同时将 `ENABLE_IFIND_HTTP_API` 设为 `false`** 并重启——恢复既有链路（MCP/东财兜底）。注意不能只移除 `IFIND_HTTP_REFRESH_TOKEN`：开关仍为 true 时缺凭据会被启动校验拒绝。
2. 确认回滚稳定后，可按需移除 `IFIND_HTTP_REFRESH_TOKEN` 并再次重启。
3. 缓存身份：HTTP 启用期生成的成功报告/维度缓存带上述对应策略身份段，回滚关闭后**保留可读但不再作为当前身份命中**（同日需按原身份重新获取或等次日）；HTTP 引入前的历史报告命中行为不变；无数据库迁移。

## 从 Choice 单源版本升级的配置变更

代码升级不会自动开启 iFinD、切换模型或覆盖部署凭据。本次取消/证券校验修复不新增配置项；整批版本相对 Choice 单源版本的配置变化如下。生产使用部署平台的环境变量和凭据配置，本机使用被忽略的根 `.env`；已有进程环境变量优先于文件。

| 配置 | 兼容默认 / 变化 | 本次部署的设置 |
| --- | --- | --- |
| `DATA_SOURCE_PROFILE` | 沿用既有策略，示例默认 `legacy` | 本部署保持 `choice`，不要通过 `legacy` 恢复退休渠道 |
| `ENABLE_IFIND_MCP` | 默认 `false`，仅残留 Token 不会启用 | 使用本批能力设为 `true` |
| `FINANCIAL_PRIMARY_SOURCE` | 新增，默认 `choice` | 本次 iFinD 优先设为 `ifind` |
| `IFIND_MCP_ENDPOINT` / `IFIND_MCP_TOKEN` | 沿用供应商地址和授权值；服务器不需 iFinD SDK/设备激活 | 两项都必须由部署配置提供，不提交到仓库或镜像 |
| `IFIND_MCP_TIMEOUT_SECONDS` | 默认由 `8` 秒调整为 `30` 秒 | 可保持 `30`；旧部署显式配置不会被自动改写，仍受阶段总预算限制 |
| `CODING_PLAN_SEARCH_PROVIDER` | 新增，默认 `minimax` | 线上保留 `minimax`；本地替代原 MiniMax 搜索位置时设 `zhipu` |
| `LLM_ZHIPU_API_KEY` | 复用已有套餐 Key，仅选智谱搜索时必需 | 本机提供，不另申请搜索 Key；线上继续使用原 MiniMax 配置 |
| `TAVILY_API_KEYS` | 本版本停用 Tavily，遗留值不再触发调用 | 无需补配；可从部署凭据中移除，其余搜索工具不变 |
| `DEEP_RESEARCH_LLM_CONCURRENCY` | 默认 `3`；行为改为限制同一进程所有模块的实际模型请求 | 当前共享 Coding Plan 建议显式设 `1`；独立后端、CLI、调度进程分别计数 |
| `DEEP_RESEARCH_TIMEOUT_SECONDS` | 有限报告总预算默认 `2400` 秒，包含取数、排队、研究与收尾 | 可保持默认；结束预算后保存有效资料，在途资源清理不被伪装成已完成 |
| `LLM_STREAM_RESPONSE_TIMEOUT` | 既有单次模型响应上限，未统一改默认值（最小钳制 10 秒） | 本机 GLM 验收用 `180` 秒，依据实测返回耗时；三个超时维度的生产对照建议在 120–180 秒范围做一次有界验证（首选 180 候选），需单独授权后执行；线上按实际模型设置，不机械照搬 |
| `CHOICE_FORCE_LOGIN` | 新增，默认 `false` | 共享试用账号错峰且明确允许挤掉另一端时才设 `true`；不增加同时登录容量 |
| `CHOICE_USERNAME` / `CHOICE_PASSWORD`、`ENABLED_MARKETS` | 沿用既有配置 | Choice 保留原登录方式和 SDK；本部署保持 `ENABLED_MARKETS=cn` |

模型仍由原 `LITELLM_CONFIG` / 渠道配置决定。线上 MiniMax 模型入口不因本次升级改变；本机智谱保持套餐入口 `https://open.bigmodel.cn/api/coding/paas/v4`，模型与推理参数见现有 YAML。搜索选择不自动切换模型，失败也不改走智谱普通按量 API；路由本身不作为账单归属证明。套餐搜索细节见[搜索配置](coding-plan-search.md)，模型执行边界见[深度投研说明](deep-research.md)。

上线顺序：先提供上述部署配置及现有 Choice SDK/登录条件，更新代码或镜像，再重启实际 API、分析及调度进程；不要直接复制本机 `.env`。核对生效的主次/搜索/并发配置时只输出非敏感值，Token 和账号密码保持遮罩。启动成功后强刷普通企业及金融行业报告，检查采用源、实际财期、核验状态、有效明细、取消后无新请求及历史/下载一致；Choice 回退可用不等于 iFinD 主源正向验收通过。

优先保留新代码，只回退配置：设 `FINANCIAL_PRIMARY_SOURCE=choice`、`ENABLE_IFIND_MCP=false` 并重启；智谱搜索可独立恢复 `CODING_PLAN_SEARCH_PROVIDER=minimax`。完整代码回滚会恢复旧版 Tavily 入口，必须保留 Tavily 退休变更，或先停用所有运行环境及 Actions 中的 `TAVILY_API_KEYS` 注入，再 revert 对应 PR 并重启；不能假定残留 Key 在旧代码中仍无效。无数据库迁移，原报告与其他凭据不清空。共享账号的另一端会话不会因代码回滚自动恢复。

---

# iFinD 补充 Choice 与核心财务独立核验规格

状态：四项产品决策已确认；两名独立 reader 均通过，正式规格已发布为 [Issue #15](https://github.com/SkillingX/daily_stock_analysis/issues/15)（`ready-for-agent`），已开始施工；各票验收证据见实施记录。实施分支 `feat/ifind-integration` 从本地 `dev`（`1e27128`）创建。以 GitHub Issue 跟踪工作状态，本文保留规格正文；规格修改应同步，不能维护互相竞争的工单状态。

术语采用项目领域词表，来源决策依据 ADR 0001 与 ADR 0002。该规格只有限恢复 iFinD，不代表当前运行时已启用。

实施子工单：[六项财务核验 #16](https://github.com/SkillingX/daily_stock_analysis/issues/16)、[主营分产品 #17](https://github.com/SkillingX/daily_stock_analysis/issues/17)、[股东明细 #18](https://github.com/SkillingX/daily_stock_analysis/issues/18)。每票一次提交；#17、#18 均以 #16 验收完成为前置，彼此不阻塞。工单正文和原生依赖以 GitHub 为准。

## Problem Statement

报告读者需要财务数据完整、可追溯，并能知道不同供应商是否相互印证。当前部署以 Choice 为主源，旧 iFinD 路径被隔离；主源缺项时无法利用本次获准的 iFinD 服务补充，已有值也不能获得同花顺来源的独立核验。主营分产品及股东明细存在补充需求。

已有 iFinD 代码可以复用，但真实 demo 已证明原样打开并不可用：多表格结果可能漏读，表头“元”与数值“万/亿”的组合会被误判为单位冲突，部分日期只在指标参数中。供应商返回本身也存在“表格明确日期、参数写最新一期”、公告日有时缺失等语义问题。请求成功、返回有数和报告正确是三个不同结论。

## Solution

保留 Choice 为常规财务/行情主数据源，以 iFinD 补充当前财务快照六项核心指标、主营分产品和前十大股东资料。启用后，即使 Choice 数据齐全，也默认核验这六项；同一批返回兼顾缺项补值与已有值核验，复用有效缓存，资料按需补充。

六项指标为：营业收入、归母净利润、加权 ROE、销售毛利率、营业收入同比、归母净利润同比。它们必须对应同一实际财期及相容的报表、调整、币种和计量口径。供应商冲突、不可比、单源、未完成核验分别表达，不以平均值或静默覆盖掩盖差异。

证券、数值、单位和实际财期等足够明确的资料，不因单独缺公告日或原文链接整块丢弃；报告披露缺项，参与补值、计算或独立核验仍须满足各自的数据资格。失败和超时保留有效 Choice 内容，报告等待受既有总预算约束。

## User Stories

1. As a report reader, I want Choice to remain the primary source, so that existing report behavior remains predictable.
2. As a report reader, I want six core financial metrics independently checked even when populated, so that completeness is not mistaken for correctness.
3. As a report reader, I want eligible iFinD values to fill missing fields, so that a partial primary response does not unnecessarily remove useful facts.
4. As a report reader, I want a supplemented value to retain its actual source, so that supplementation is not presented as independent verification.
5. As a report reader, I want the actual reporting period displayed, so that older data cannot silently substitute for the current period.
6. As a report reader, I want annual, year-to-date and single-quarter values distinguished, so that incompatible financial periods are not compared.
7. As a report reader, I want parent-attributable profit and weighted ROE identified correctly, so that nearby but different metrics cannot replace them.
8. As a report reader, I want units, currencies and numeric scales preserved, so that values differing by ten thousand are not treated as equivalent.
9. As a report reader, I want zero and negative values retained, so that legitimate business results are not mistaken for missing data.
10. As a report reader, I want conflicting supplier readings disclosed, so that I can see uncertainty without losing the primary facts.
11. As a report reader, I want dependent scores and conclusions to respect data quality, so that an attractive narrative cannot override a conflict.
12. As a report reader, I want unavailable verification distinguished from agreement, so that timeouts and permission errors never look like successful checks.
13. As a report reader, I want usable facts retained when a disclosure date or original link is missing, so that one missing metadata field does not erase a whole section.
14. As a report reader, I want missing disclosure dates explicitly identified, so that a financial period end cannot masquerade as a publication date.
15. As a report reader, I want supplier traceability distinguished from an original filing citation, so that the evidence is not overstated.
16. As a report reader, I want product-level revenue, cost and gross profit presented with their period and coverage, so that business composition is understandable.
17. As a report reader, I want product margins distinguished from the company margin, so that segment data cannot distort the overall financial assessment.
18. As a report reader, I want shareholder names, quantities and percentages joined by identity and period, so that one shareholder's values cannot appear against another.
19. As a report reader, I want incomplete shareholder or product coverage disclosed, so that a partial table is not presented as exhaustive.
20. As a report reader, I want fundamental, financial and deep-research views to preserve the same facts and quality, so that changing pages does not change the evidence.
21. As a report reader, I want generated, reread and downloaded reports to agree, so that saved evidence remains trustworthy.
22. As a report reader, I want a failed secondary source to leave valid primary content available, so that a bounded failure does not destroy the report.
23. As a report reader, I want forced refresh to update values and evidence together, so that new values cannot inherit stale verification.
24. As a report reader, I want effective caching and shared acquisition, so that repeated consumers do not duplicate supplier work unnecessarily.
25. As an operator, I want iFinD enabled explicitly, so that leftover credentials cannot unexpectedly restore retired providers.
26. As an operator, I want deployments without iFinD to retain Choice behavior, so that the integration remains optional.
27. As an operator, I want safe errors without credentials, so that troubleshooting does not disclose secrets.
28. As a maintainer, I want real supplier fixtures exercised through the existing report pipeline, so that tests cover the failures readers actually encounter.
29. As a maintainer, I want an entire local deep-research report verified, so that a successful isolated demo is not mistaken for finished integration.
30. As an operator, I want a bounded rollback to Choice-only behavior, so that recovery does not reactivate other retired channels or rewrite history.

## Implementation Decisions

1. **单一启用语义。** 保留 Choice 主源策略，增加一个默认关闭的 iFinD 显式启用项，复用现有 endpoint、token、timeout 配置。该项在 Choice 策略内统一控制本批补值、资料补充和默认核验；不能再被某个旧的深度投研专用开关静默关闭。旧部署及 legacy 策略保持既有语义，不新增各页面开关。缺必要配置时校验明确失败，远端鉴权/额度失败按供应商错误处理。配置示例、设置页、服务/CLI 实际行为同步说明；Choice 策略下默认关闭且仅残留旧密钥时零 iFinD 调用；此约束不改写 legacy 已有渠道规则。
2. **复用供应商适配边界。** 沿用现有 MCP 客户端和指标读数契约。以证券身份及表头选择相关表，保留空单元格位置、字段标签、原始数值、倍率、单位、币种、财期、披露日及供应商工具信息。处理 MCP 与业务层错误，不把空表、错误文本或无资格值伪装成功。仅按实测必要范围处理响应差异，不建设通用 Markdown 数据库或插件框架。
3. **元数据证据。** 请求参数仅表达意图，不能自动成为返回事实。表中明确日期可作为相应数据的实际日期证据；参数中的“最新一期”等动态默认标签不是另一个确定财期。若不同位置有互相矛盾的明确日期或单位，标为不可采用，不能择一掩盖。币种、合并/母公司、调整口径由返回或已经验证的供应商指标契约证明，不能仅因 A 股或查询提示词默认补齐。
4. **六项快照完整接通。** 现有 Choice 快照只有本批六项中的四个比率；必须通过既有原生财务调用补入同期营收和归母净利，并让它们连同字段证据进入共享财务上下文与报告。复用已有指标定义，不拿上一年年报数额与当前季度比率拼接，不扩展为四年年报替代。个股财务报告以最小的当前快照证据区块承载本批数值和核验状态，年度序列及其评分口径保持不变。
5. **字段采纳与独立核验。** 先保留 Choice 有效值，再将 iFinD 合格缺项按字段补入。Choice 已有值必须保留为核验主读数；只有跨来源家族且同证券、实际财期、期间口径、币种、单位、报表/调整口径可比时使用现有容差判断。单源补值不标通过，只有旧财期候选不补当前快照。主源无财期时，候选必须自行建立明确且一致的实际财期，不能放宽资格要求。
6. **资格与最终结论一致。** 可展示资料与规则输入分开。缺公告日/原文链接不一律删除资料，但不能宣称公告原文核验或历史时点可得性；依赖这些元数据的计算继续受限。冲突保留主源展示值、候选证据和原因，阻断依赖冲突的确定性评分与行动结论；不删除无关有效章节，经理总结或模型改写不能重新引入已被规则禁止的结论。本批六个核验指标不等于既有 F1 的六个评分字段，不替换评分字段、不新增评分公式；六项核验通过也不代表 PE/PB 或整份报告已独立核验。
7. **主营及股东窄适配。** 沿用已有研究资料与报告章节，补充产品收入、成本、毛利金额/毛利率及股东名称、股数、持股比例。只采用实际存在的字段；分项不重复求和，不把部分覆盖标为全集。股东名称表与数值表按证券、实际财期、排名连接；前十大合计比例不可分配给每位股东。资料块可有自己的真实财期并清晰标注，不能因为拼进同一报告就冒称与财务快照同一期。
8. **一次采集、多处消费。** 在既有共享财务上下文组织本批数据，相关页面、Agent 工具、质量投影与报告消费它；同一报告不各自再建供应商调用链。六项默认核验与补值复用同批结果，资料按需取。复用现有超时和总预算，为核验分配有限预算，避免 Choice 已耗完总时限后名义上启用核验；无缓存整报告耗时需实测，不拿单次 demo 延迟作承诺。
9. **缓存与刷新。** 扩展既有缓存身份以区分渠道策略、数据契约、证券、实际财期及必要口径；值、元数据和质量同步更新。强制刷新贯穿相关缓存，失败不固化为成功报告；可保留既有历史版本，但不能将旧核验贴到新值上。关闭 iFinD 或切换策略后不得继续展示来自另一策略缓存的已核验状态。无必要不新增缓存服务。
10. **兼容与回滚。** 在既有数据载荷上追加必要证据，保持已有字段与历史报告可读；API、持久化、页面和下载使用同一来源/质量语义。回滚恢复本批前 Choice 行为及配置，MX、Fuyao、旧 Choice MCP 仍关闭。生产部署、账户购买和 Git 提交/推送不是本规格发布授权的一部分。

## Testing Decisions

### 主验收边界

用户已确认沿用现有报告入口和本机完整报告验收。以“实际报告生成 → 持久化 → API 重读 → Markdown 下载 → 页面展示”为主要外部行为边界，复用现有报告检查脚本与 API/SSE 测试。断言读者看到的数值、来源、财期、质量和结论资格，不测试私有调用步骤或精确方法次数。

供应商 transport 是必要的受控替换边界：回放本轮真实 MCP 返回，让生产解析器、质量判断、共享上下文和真实报告编排继续执行，不能 mock 掉它们以证明自己。单位/财期等金融不变式沿用现有契约测试，作为少量精确反例补充；不为每层建立新测试框架。

已有先例包括 Choice transport 到共享上下文的集成测试、数值与金融身份契约、质量冲突穿透 Agent 工具的投影测试、财务刷新与历史缓存测试，以及研究资料通过真实报告服务/SSE/持久化重读的测试。扩展这些现有测试类型，不复制平行实现。

### 必须覆盖的行为

| 编号 | 场景 | 验收结果 |
| --- | --- | --- |
| A1 | Choice 六项有效，iFinD 已启用 | 即使无缺项也执行默认核验或复用有效证据；可比且一致才通过，营收/归母净利确实到达消费端 |
| A2 | Choice 部分字段缺失，iFinD 同期合格 | 仅补缺项，字段标真实来源；iFinD 单源值不标独立核验通过 |
| A3 | 实际财期不同、累计/单季不同、币种或口径不明 | 不混期、不比较、不用请求期补造返回期，保留不可采用原因 |
| A4 | 表头元且数值万/亿，百分比、零值、负数、多表和空单元格 | 正确缩放且不重复乘倍率，字段不错位；异常输入不会变成合格数值 |
| A5 | 已有有效值与 iFinD 可比但超容差冲突 | 主值与冲突保留到报告/API/下载，依赖冲突的评分和行动结论受到限制 |
| A6 | 缺公告日或原文链接 | 有效资料仍可读、缺项清楚；不能冒称原文核验或历史可得性，计算资格不被绕过 |
| A7 | 超时、远端鉴权/额度错误、协议异常 | 总预算内结束、保留 Choice 内容、正确披露未完成核验；无无限后台重试或失败成功缓存 |
| A8 | 股东名/数分表、排名缺项、分产品只有部分覆盖 | 不错配财期与排名，不把合计比例当个体比例，不把产品毛利率当整体毛利率 |
| A9 | 缓存命中、刷新、策略切换与失败后再试 | 值/证据/质量一致更新，未启用不能继承已核验状态，历史版本保持原始内容 |
| A10 | Choice 策略下 iFinD 未启用但存在旧密钥；或显式启用但必需配置缺失 | 前者保持 Choice-only 且退休渠道零调用，后者配置失败明确，不静默关闭；legacy 维持既有规则 |
| A11 | 模型失败或经理重写 | 原始合格资料保留，规则已禁止的评分/动作不能被改写恢复 |
| A12 | 实际生成、重读、下载与页面展示 | 同一报告事实、来源、财期、质量一致，显示正常；历史报告兼容 |

### 本机真实验收与完成门槛

- 真实供应商样本至少包含 300260 和一只金融行业样本，明确区分“不适用”“供应商未提供”和“实现漏读”。当前 demo 只有普通企业有限样本，不能冒充金融行业已验收。
- 至少取得一组真实同证券、同财期、同口径的 Choice/iFinD 核心财务证据并完成核验路径，同时展示一次实际有效补充资料；只展示全部降级或使用合成数据，不能证明本批能力已交付。缺少供应商元数据时继续核实其指标契约，不能填默认值过关；确实无法得到时报告具体未验收项。
- 生成本机基本面、个股财务及至少一次全维度深度投研报告，检查受影响章节和页面/API/历史/下载一致。深度报告保留既有 Choice 年报、行情、资金等能力，不把全维度验收扩大成 iFinD 的全能力替代。受影响板块路径按实际消费做回归，未受影响页面不重构。
- 执行适用的后端 gate、类型/契约检查及受影响 Web 验证。代码检查、真实接口、本机完整报告三类证据分别列出，不能互相替代。截图放在 PR 附件或外部验收位置，不提交一次性截图。
- 业务侧确实缺失允许在报告明确降级；实现错误、未接通消费者、预算使核验从未执行、全样本始终不可比不能以“降级正常”关闭交付。报告记录样本、实际财期、取数/生成时间、来源状态及剩余限制。

## Out of Scope

- iFinD 全功能替代 Choice、双主源自动切换或整份报告无条件互备。
- iFinD 四年完整年报补齐、资金流窗口替代、行情主源切换、机构目标价、新闻/宏观工具接入；本批不改变现有 Choice 相应能力。
- 港美股及其他市场扩展、回测或历史时点可得性系统。
- 通用供应商框架、新数据平台、新缓存服务、全量双跑或各页面独立开关。
- 商务有效期、套餐、团队/报告展示授权谈判与生产发布；这些不作为当前开发测试前置。
- 根目录工作区已有的 Choice 登录等未提交改动，不自动包含在本规格交付中。

## Further Notes

- 发布前由两名独立 reader 分别检查可理解性、可施工性、范围、复杂度与现有代码复用，均判定可进入 `ready-for-agent`，无阻断项。已吸收 Choice/legacy 启用边界、六项核验与 F1 评分区别、财务专项最小证据展示三项澄清；这只代表规格可施工，不代表实现或供应商验收完成。

- 用户已确认双源职责、首批范围、元数据缺失展示原则和默认核验时机，无待决产品问题。父规格发布阶段只创建 #15；随后用户批准拆为 #16、#17、#18 三张子工单，发布链接与依赖见本文开头。父 Issue 中“不额外拆票”描述此前阶段，不限制这次已批准的拆分；本轮未改写父 Issue 正文。
- demo 成功完成 MCP 初始化、工具枚举与财务/股东/资金请求，五份保留结果耗时约4–11秒。返回是 JSON 中的表格及指标参数，不是完整固定输出 schema；部分参数仍写最新一期，披露日仅部分查询返回，未取得原始公告链接/标准指标代码。只证明候选能力，不证明全证券覆盖或业务验收。
- 旧 iFinD 适配器在2026-06-25的提交中已存在；协议/工具可复用不意味着旧解析器可原样启用。当前 Choice 消费路径中的旧核验禁用、零预算和固定单源标记必须一并收敛。
- 官方参考：[接入准备](https://mcp.51ifind.com/#/docs/guide-prepare)、[数据范围](https://mcp.51ifind.com/#/domains)、[登录后工具目录](https://mcp.51ifind.com/#/profile)。公开能力说明与账号实测证据分别对待；发布正文不包含凭据或私有账号信息。
- 领域依据：[术语表](../GLOSSARY.md)、[初始 Choice 决策](adr/0001-choice-native-data-policy.md)、[有限恢复 iFinD 决策](adr/0002-ifind-complements-choice.md)。

## 实施配置与财务快照（#16）

Choice profile 下在本机私有 `.env` 或部署环境配置：

```dotenv
ENABLE_IFIND_MCP=true
IFIND_MCP_ENDPOINT=<官方A股专用Streamable HTTP地址>
IFIND_MCP_TOKEN=<账号生成的Authorization值>
IFIND_MCP_TIMEOUT_SECONDS=30
```

默认不开启；显式启用必须同时给 endpoint/token 和有限正超时。配置在设置页只读展示，token 为敏感项；修改后重启实际服务进程。仍使用 `DATA_SOURCE_PROFILE=choice`，不改成 legacy，也不恢复其他停用渠道。若 `FINANCIAL_PRIMARY_SOURCE=ifind`，停用 iFinD 必须同时设 `FINANCIAL_PRIMARY_SOURCE=choice` 与 `ENABLE_IFIND_MCP=false` 并重启：财务回到 Choice，日线回到既有候选链（东财等原链），不是「Choice 日线」；历史报告保留生成时证据。

持续运行应使用持久配置来源。本机把上述四项放在项目根目录被 Git 忽略的 `.env`，现有 CLI/API 启动入口会自动加载，无需每次手工 `export`、从浏览器取 token 或借助临时重启工具。指定 `ENV_FILE` 时改读该文件；启动时已有的环境变量优先于文件。原有 Choice 账密和模型配置继续使用各自的现有入口。

生产环境通过部署平台的环境变量或凭据配置提供同名项；现有 Docker Compose 的 `env_file` 会将部署侧配置传给应用，不把本机私有 `.env` 或 token 合入仓库或镜像。iFinD MCP 本身不需要在服务器安装 SDK 或进行设备激活；Choice 原生 SDK 的安装和登录按其独立部署说明准备。配置变更后须按部署入口重新加载并验证实际服务的取数结果，不能仅凭进程存活认定接入成功。

一次当前财务调用同时供补值和六项核验。Choice 快照增加同期营收/归母净利润；基本面、深度投研和财务专项报告追加当前快照证据，不改既有年度评分和 F1 公式。报告保留主值、对照原值、来源、财期、单位、质量及失败原因。共享上下文和 Agent 复用管理器已资格筛选的补值，旧财期或财期未知的候选仅保留在对照证据中，不在下游重新补进当前快照。失败不作为成功缓存，强制刷新更新值和证据。即使 Choice 规则输入有效、深度报告总体成功，快照存在核验源错误时仍拒绝日缓存读写，恢复后可重试。

Choice SDK 设备登录授权过期（如错误码10001020、要求reactivate）属于鉴权失败；设备模式须恢复授权并重新激活，也可按[Choice 部署配置](choice-quantapi-integration.md)改用账号密码登录。这不等于 iFinD 接入失败。iFinD 合格补值可以继续展示，但不能冒称双源核验，也不能代替 Choice 的年报、行情和资金能力。

2026-10-14 用户追加明确部署约定：iFinD 本批 A 股返回中标为“元”的金额按人民币处理。这是本部署约定，原始返回缺币种的事实仍保留在 `raw_currency` 中；不是供应商明确返回币种，也不适用于 legacy/非 A 股/未知单位。显式返回其他币种或矛盾单位仍拒绝比较，不因该约定覆盖供应商证据。

[同花顺官方 FAQ](https://quantapi.51ifind.com/gwstatic/static/ds_web/quantapi-web/help-center/faq.html)区分首次披露的合并报表和后续前期调整/差错更正的合并调整数据。解析器只把实际返回“合并报表(调整)”映射为 consolidated/restated；请求中的重述字样不作为返回事实。响应缺失的元数据可由下述已确认的指标契约补足；尚无证据的调整口径仍保持不可比，不猜默认值。

真实 300260 的 2026-06-30 样本已取得六项值；同期 Choice/iFinD 的营收与归母净利可在上述明确人民币约定下正向核验。四个比率真实返回缺失的合并范围按下述确认处理，调整口径仍未知，保留 Choice 数值、披露不可比原因；不能宣称六项均通过或整报告通过。

2026-10-14 供应商经用户转述确认：加权 ROE、销售毛利率及两项同比基于合并报表。当前 A 股批次可据此补足缺失的报表范围，但不是调整口径确认；四个比率在调整口径未明确前仍保留不可比状态。显式返回母公司等其他口径时保留实际返回，不以契约覆盖冲突。

2026-10-15 供应商经用户转述进一步说明：MCP 数据来自 iFinD 终端数据浏览器，浏览器的 ROE 加权指标没有合并报表参数，故 MCP 也不会输出该参数。这解释了该指标的参数缺省，不代表 ROE 数值获取失败，也没有否定前述合并报表口径确认。无需继续要求接口输出不存在的参数；沿用已确认的报表范围、保留实际 ROE 数值，仍不把参数缺失推断为调整前或重述后。该回复没有确认公布值在财报更正后是否回溯更新，因而不单独解除调整口径的可比性限制，也不扩展为其他三个比率具有相同参数限制。

2026-12-04 真实探针（300857，只读）：① 资金逐日表列头标注「主力净流入额（单位：亿元）」而 `get_stock_performance` 指标参数回显「元」（问句镜像，改写问句措辞不消除回显）——参数与列头互相矛盾的列按既有 unit_conflict 边界整批拒绝；逐日金额列接受明确、一致的元/万元/亿元声明（参数不回显或与列头一致时按列头倍率一次换算）。当日 T 行在两次探针间间歇出现/消失，进一步支持 T-1 锚定请求。② 财务快照多期批（`period=None` 形态）无论含不含「同时查询各期定期报告实际披露日期」子查询均整批空返回（tables=0），不视为全市场契约；单期批含披露日期子查询时同样空返回，去该子句后稳定返回全部字段，四比率经既有解析进入快照（加权 ROE 随供应商显式「合并报表(调整)」回执标 consolidated/restated 走资格选择层；三项比率供应商未回显报表类型时按 2026-10-14 A 股合并范围确认映射 consolidated、调整口径未知保留，走既有 P1 单源公布值资格）。金额字段列头「单位：亿元」与参数回显「元」冲突，按既有单位冲突边界拒绝并保留原始拒因。深研标准 HTTP 补缺在 API 快照字段有唯一实际财期时以无披露日期的单期形态发批（批内无披露日期就不标注，不伪造；实际发明确期批的候选按请求期归一化不等拒绝拼入）；无唯一财期时保留原 `period=None` 多期请求与 protected 各字段自身财期采纳，零新增请求。具体期契约问句形态不变。

## 主营分产品的原有 MCP 路径（#17）

现有主营章节按需查询最近完整年度的分产品资料（可有独立于当前快照的财期），按实际返回的证券、财期与排名连接名称和金额。缺名称关联、跨期或重复身份不得拼接。默认请求上一年年末仅表达查询意图，采纳仍依赖返回的明确财期。

收入、成本、毛利金额保留各自单位；没有明确单位的产品毛利率显示原始数值及“单位未知”，不推断比例/百分点。明细始终标“部分覆盖”，不汇总、不把产品毛利率替代公司毛利率。披露日/原文未返回时如实说明；既有Choice简介保留。模型调用失败、输出未通过严格字段校验，或阶段0之后提前中断时，共用事实恢复逻辑保留已经取得的公司、产品和股东资料；该章节仍标未完成，不生成缺失评分。基本面与深度投研一致，Choice/iFinD 模式的业务降级报告不作为当日成功缓存，后续可重新生成；legacy 模式保留原有同日复用与显式刷新语义。模型不能制造或改写结构化明细。

资料复用同一启用、客户端、现有快照缓存与刷新标记；业务研究使用阶段0传入的研究资料，不为补主营重取六项财务。基本面强制刷新覆盖财务及主营获取；主营错误不命中同日报告缓存，恢复后可重试。空响应及非法排名披露为供应商错误，保留其他有效来源资料，已取得事实进入基本面和深度投研的现有章节。

基本面与深度投研共用分产品模板，每条记录保留独立 Markdown 表格行；正文、历史读取和下载均应完整显示已取得的产品，不能仅以结构化数据中的记录数量作为展示验收。

## 股东明细的原有 MCP 路径（#18）

现有股权章节按需取得前十大股东明细。查询使用当前研究里已经确认、且不晚于分析时点的财期，并要求供应商返回实际截止日期；没有财期时不逐期扫描。披露日晚于分析时点的财期不用于查询。“最新”或与请求不一致的返回仍记为财期未知或不匹配，不用请求日期或财务快照日期补成股东实际期。名称表和数值表仅按返回的证券、明确财期和排名连接。十个唯一排名均有合格股数及百分比才标名单完整，否则显示缺项/部分覆盖；这不是独立双源核验，也不表示整个股权研究完成。不能把合计比例赋给个体，不能从持股数据推导实控人、关联关系或高管背景。Choice现有控制人和股东信息保留。

股数的万/亿倍率和表头%按各自单位解析，字段名“比例”不等于原值是0—1比例。零值保留；数量为负、比例超范围、单位矛盾不作为合格持股数值。模型失败仍保留已取得明细，披露日和原文链接未返回时明确列缺项。与主营共用同一客户端、既有缓存/刷新/期限处理，不增加历史股东系统或新页面。

资金研究员不再补查股东或对股东持仓评分。只有明确取得两期合格名单时，才能按各期独立的前十名计算持股集中度差值（百分点）。不得把退出前十解释成清仓或把集中度变动解释为机构净买卖。HTTP 明细的授权、核验和回滚见上方「标准 HTTP 主营分产品和十大股东」。

## 本地公告目录

在 choice 数据源配置中启用标准 HTTP 和刷新令牌，再显式设置 `IFIND_HTTP_ANNOUNCEMENTS=true`。默认关闭，独立于日线、MCP 和网页新闻。对应进程重启后生效。目录只作为本机报告附录，普通分析及 Agent 报告的历史详情见 `run_metadata.announcements`，双轨深研的终态和详情见 `announcements`。不进入模型、新闻 URL 去重或采用条数，不下载正文，不包含下载链接。老报告缺少该字段时不补查。

按新闻窗口天数查询 `report_query`。发布时间参数放在 `functionpara`，顶层公告日向前后各扩 7 天限制意外回包，跨出该宽窗的极端日期差可能漏收。按上海时区假定解析 ctime，保留报告日，未确认供应商时区及边界，不能当成最早可交易时点。按证券、序号、发布时间、公告日与标题保留版本及更正、补充、撤回标记，不臆测被替代的序号。状态 ok / empty / partial / unavailable 分别表示目录返回、确认空、部分可用、无法取得。遇到分页线索或超过 500 条时标注截断，不自动翻页。目录不构成公告原文核验。关闭开关并重启可回退，已生成的历史记录仍可查阅。
