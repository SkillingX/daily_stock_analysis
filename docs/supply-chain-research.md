# 供应链分析（Serenity 方法）

「供应链分析」入口在侧栏 `/supply-chain`，用 **Serenity「供应链卡点猎手」9 步深度调研方法**做投研：主题扫描、单公司挑战、候选对比、瓶颈打分。所有结论**标注证据强度、不编造数据、不给买卖指令**。当前主路径为**表单式报告流**（输入分析主题 → SSE 生成 → 报告展示 → 历史列表 → PDF 下载，可选附「供应链线索」一次性调查目标）；旧聊天式端点保留可用。

## 普通个股报告的补充提取

手动分析和自选股调度在主分析之后补充供应链信息。评分回填、展示补查共用最多 30 秒的模型请求预算，若全局单次超时更短则取较短值。预算耗尽或模型请求超时后，保留已有主分析，按知识库或资料缺失降级，不再为同一提取重新分配完整时限。此限制不改变独立供应链报告或深研本身的总时限。复查调度日志时可检索“供应链提取”及阶段标识 `base`、`enrichment`。

工具按数据策略和证券复用 5 分钟内的成功资料。并发等待只接收当前批次结果，超时不回读旧批次数据。

## 功能定位

用户提问 → 系统按 9 步 pipeline 深度调研 → 返回白话排序 + 卡点层 + 证据 + 证伪条件。

方法论来源：开源 skill [serenity-skill](https://github.com/gyc567/serenity-skill)（MIT，复刻公开投研方法），落盘在 `data/supply_chain_skill/`。

## 9 步 pipeline（核心方法论）

```
市场故事 → 系统变化 → 需要的零部件 → 产业链层级 → 稀缺约束（卡点）
       → 上市公司 → 证据 → 市场可能忽略了什么 → 什么会证伪
```

- 先排**价值链层级**（8 层 checklist：终端/集成/模块/芯片/工艺/设备/材料/基础设施），再排公司
- **稀缺层识别**：客户无它无法扩产、供应商少、验证周期长、扩产需特种设备/许可
- 候选池 ≥20 家（含"需降级的热门股"），证据 ≥25 源（条件性，工具/时间不允许则声明"初步筛选"）
- 证据分级：`primary`（交易所文件/年报/电话会/官方订单）/ `media` / `analysis` / `social` / `rumor`，无源标"待核验"

## 能力

| 能力 | 触发问法 | 工具 |
|---|---|---|
| 主题扫描 | "分析 A 股 AI 半导体供应链" | 复用问股工具（行情/新闻/基本面）+ 9 步 pipeline |
| 单公司挑战 | "挑战中际旭创是不是 CPO 核心" | 复用问股工具查数据 + 卡点核查 |
| 候选对比 | "比较几家光通信设备商" | 复用问股工具 + 横向排序 |
| 瓶颈打分 | "给 XX 打供应链瓶颈分" | `score_supply_chain_bottleneck`（8 因子 + 8 惩罚，满分 100） |
| 半导体/AI 一级研究 | "HBM3E 供给""CoWoS 产能""Blackwell 供应链" | `search_semianalysis`（站点限定检索 semianalysis.com，返回带原文 url 的分析文章） |
| 线索炒作信号 | 用户提供线索时 | `search_clue_hype`（跨新浪财经/同花顺/巨潮公司公告/全网检索线索；不查询社区，社区提及不计分；新闻或公告提及=题材炒作加分项，返回提及源+信号强度无/弱/中/强） |
| 概念归属 | 个股最新所属概念 | `get_stock_info` 的 `concept_membership`（iFinD 最新归属，只证明最新时点，不证明客户/供应链事实；公开双源校验已退役） |
| 研究/学习对话 | "带我学这套方法" | serenity-dialogue-protocol（每轮一问） |

## 合规红线（必须遵守）

1. **禁止直接买卖指令**。强制措辞："我会按优先研究价值排序。买卖动作由你自己决定。"
2. **禁止炒作小票/社交驱动标的**；遇到先拉回证据、流动性、稀释、估值。
3. **禁止编造**价格/文件/客户/订单/合同/市值。数字必须有源，无源标"待核验"。
4. 输出先结论（纯文本，非券商报告腔）→ 层级排序 → 紧凑表格（标的|卡住的环节|为什么排这里|关键证据|主要风险）→ 证伪条件 + 下一步。

## 技术架构

- **executor**：`src/agent/supply_chain_executor.py` 的 `SupplyChainExecutor`，复用 `run_agent_loop` / `LLMToolAdapter` / `conversation_manager` / SSE 包装。
- **工具集**：**复用问股 `get_tool_registry()` 的 18 个工具**（行情/基本面/新闻/技术）+ 3 个供应链专属工具（`score_supply_chain_bottleneck` 瓶颈打分 + `search_semianalysis` 半导体/AI 主题检索 semianalysis.com + `search_clue_hype` 线索多源炒作检索），装入独立 ToolRegistry 实例（复制问股工具，不污染全局单例；专属工具仅注册给供应链 executor，问股/郑希/排雷零影响）。
- **线索炒作检索**：`search_clue_hype` 在用户提供「供应链线索」时，复用共享 `SearchService` provider，跨新闻与公告源——新浪财经（`site:finance.sina.com.cn`）/同花顺（`site:10jqka.com.cn`）/巨潮公司公告（`site:cninfo.com.cn`）/全网（不限站点，但社区链接不计分）——用 `site:` 限定逐源检索线索（半年窗 180 天）。不查询社区，社区提及不计炒作分。**单源异常/失败不拖垮整体**（逐源 try/except）。新闻或公告提及即题材炒作加分项；按提及源数给信号强度（无/弱/中/强）。prompt 已加 standing 规则：线索非空必调，不要求社区讨论；报告新增「题材炒作信号」小节列出提及媒体+原文链接，并把提及广度纳入 `hype_risk`（炒作风险）评分。
- **SemiAnalysis 检索**：`search_semianalysis` 复用共享 `SearchService` 的 provider（配置 MiniMax 或智谱 Coding Plan 套餐搜索后可用），query 前缀 `site:semianalysis.com` 站点限定（零改共享 `search_service`），时间窗 365 天（长青研究），返回带 `url` 的结果；无可用 provider 时 fail-open 返回 error，agent 标注「待核验」。prompt 已加 standing 规则：半导体/AI 主题（芯片/HBM/先进封装/光刻/GPU/数据中心 AI 硬件/硅光子 CPO 等）必调，证据强度按 `analysis`（一手调研升 `primary`），付费墙内容只引可见摘要。
- **打分**：`src/services/supply_chain/scorecard.py` 通过 importlib 加载 `data/supply_chain_skill/scripts/serenity_scorecard.py`（纯函数，无需 subprocess）。
- **system prompt**：运行时组装 SKILL.md + 核心 5 references（deep-research-workflow / evidence-ladder / market-source-playbook / serenity-dialogue-protocol / output-style-and-language）+ 合规红线 + **工具结果摘要约束**。
- **API**：`api/v1/endpoints/supply_chain.py`（旧聊天，`POST /api/v1/supply-chain/chat/stream` + 会话 CRUD，保留）+ `api/v1/endpoints/supply_chain_reports.py`（新报告流，`POST /generate/stream` + `/reports` CRUD + `/reports/{id}/pdf`，与旧 chat 同前缀路径不冲突）。
- **会话隔离**：旧聊天 `supply_chain:` 前缀（复用 `session_prefix` 过滤，与问股/郑希 3 路不串台）；新报告流走独立表 `supply_chain_reports`，内部 session `supply_chain_report:{report_id}`，与旧聊天互不可见。
- **报告 service**：`src/services/supply_chain_report_service.py`，编排生成→落盘→清理→PDF 惰性生成（复用 `src/md2pdf.py`），不新增配置项（保留数量用 service 常量 200）。
- **前端**：`pages/SupplyChainReportPage.tsx`（新主页面，表单式报告流）+ `useSupplyChainReport` hook + `api/supplyChainReports.ts`；旧 `pages/SupplyChainChatPage.tsx` / store / api 保留可回滚。

## 表单式报告流（报告端点 / 线索 / PDF）

主路径从聊天式升级为表单式报告流：表单输入分析主题（+ 可选供应链线索）→ SSE 生成 → 报告展示 → 历史报告 → PDF 下载。

**表单字段**（仅两个核心字段，第一阶段不强约束 `mode`）：

| 字段 | 必填 | 说明 |
| --- | --- | --- |
| 分析主题 | 是 | 如「A 股 AI 半导体供应链」「光模块产业链瓶颈」「中际旭创是不是 CPO 核心卡点」；前端提供快捷模板按钮填充 |
| 增加供应链线索 | 否 | 本轮一次性调查目标（客户/供应商/订单/技术路线/产能/政策关键词）；发送后清空、不回填历史线索、不污染下一轮 |

**报告端点**（`/api/v1/supply-chain/...`，与旧 chat 同前缀、路径不冲突）：

- `POST /generate/stream` —— SSE 流式生成（事件 `thinking` / `tool_start` / `tool_done` / `generating` / `heartbeat` / `done` / `error`，30s 心跳）。`done` 携带 `report_id` / `markdown` / `status` / `total_steps` / `total_tokens` / `provider`；`tool_start`/`tool_done` 携带 `call_id`，`tool_done` 另有 `status`（success/partial/failed/timeout/cancelled）与脱敏 `message`（issue #174）。
- `GET /reports` / `GET /reports/{id}` / `DELETE /reports/{id}` —— 历史报告列表（按时间倒序）/ 详情（含 Markdown 正文）/ 删除（元数据 + `.md` + `.pdf`）。
- `GET /reports/{id}/pdf` —— PDF 惰性下载（首次请求触发渲染，后续直接发文件）。

**线索规则与注入**：线索非空时，service 把用户输入包装成高权重调查指令拼进本轮 user message（主动搜索公告/财报/新闻/上下游、关键说法至少两类来源交叉验证、同时找支持-冲突-证伪、把验证结果写入「线索验证」小节、说明对层级排序/候选标的/瓶颈分/风险的影响）。线索为空时只发分析主题，行为与普通供应链报告一致。system prompt 新增「线索核验规则」standing 段：线索是调查目标非事实、优先级低于工具证据、不能因用户给线索就强行确认、订单/客户/供应商/产能/市占率/政策须标来源强度；报告须含「线索验证」小节（验证状态限 `已确认 / 部分确认 / 未找到可靠证据 / 存在冲突 / 已证伪`，无线索可省略）。

**`report_id` 与安全**：格式 `sc_{YYYYMMDDHHmm}_{数字后缀}`（纯 ASCII，topic 不进路径），白名单 `^sc_\d{12}(_\d+)?$` + `_resolve_safe_path`（resolve 后须在 `reports/supply_chain/` 内）双重防路径穿越，越界按 404 不泄露真实路径。请求 schema 用 Pydantic v2 `ConfigDict(strict/frozen)` + `Field(min_length/max_length)`（空/超长主题解析期 422）。status 从 `AgentResult` 派生：`success` / `partial`（失败但有正文，仍落盘可查）/ `failed`。

开始调用模型前，按随机数字后缀独占创建 Markdown 文件，用同一个编号隔离会话、文件和数据库。旧序号仍可读取。空正文、生成异常或写入失败时释放预占；写盘成功但入库失败时保留文件排查，不返回可用编号。并发重复编号不得更新旧记录。

调度补充分析使用任务绑定的股票代码和名称，其他股票的工具结果不并入本股结构化小节。Baostock 季度财务查询使用独立进程隔离 SDK 的共享连接，单次最多等待 120 秒，超时或证券不符时舍弃该补充源，不中断主报告。此上限仅针对该项补充查询，不是专项全程的时限。

手动报告的股票绑定仅用于展示和 PDF 命名，不能作为调度个股报告自动复用。调度回填核对股票、分析任务、成功状态和存档路径。历史详情仅展示可确认同股的报告链接，同股有效缓存允许跨批次复用。缺失或错配时保留个股摘要，隐藏附件并将 `report_status` 置为 `unavailable`，不改写历史存档。

**回滚**：前端 `/supply-chain` 路由 element 改回 `SupplyChainChatPage`；后端移除 `supply_chain_reports` 端点文件与 router 一行即可恢复原聊天功能；新表与旧会话隔离，删 `reports/supply_chain/` 清理新产物。

## 长任务特性（与问股/郑希的关键差异）

供应链是**深度调研**，不是快速问答：

- `max_steps=40`（问股/郑希 10），9 步 pipeline 多次工具调用
- `wall_clock=1200s`（20 分钟上限），单次问答通常 5–15 分钟
- SSE：现行 `POST /generate/stream` 走共享事件流，**每 30s 心跳保活**（`api/sse.py`）；历史 `/chat/stream` 的 1200s event 间隔 timeout 仅存在于旧聊天入口，现行流式生成不依赖该长间隔
- 前端空态/副标题提示"深度调研模式，预计 5–10 分钟"
- SSE 进度事件（thinking/tool_start/tool_done）实时显示调研过程，是天然进度条
- `max_steps` 硬编码在 `build_supply_chain_executor`（方案 A），**不碰 `config.agent_max_steps`**，问股/郑希零影响

## 概念归属（iFinD 最新，issue #45）

公开双源校验（东财概念板块 + 同花顺概念网页探针）已退役：该路径曾出现单次 1400 秒超时，且公开探针无需 Key 无法靠撤凭据停用。

- **入口**：`get_stock_info` 返回 `concept_membership`（iFinD `get_stock_info` 适配，证券代码 + 概念列表 + 来源 + "最新"时点性质）。
- **边界**：只证明查询时点的最新归属，不补造历史日期，不混用行业分类；概念标签不是客户或供应链事实，供应链与中美分析仍以新闻/公告证据为准。
- **错误可区分**：无数据、字段错误、证券不匹配、鉴权/额度拒绝、超时分别披露，不回退公开概念接口，不写"待核验"占位。
- **报告契约**：候选表含「概念归属」列并标注来源；不得写成"双源确认"或独立核验通过。

## 成本预期

单次深度调研 = 40 步 LLM 往返 + 几十次工具调用 ≈ **50–200K tokens**（约为问股/郑希的 10–20 倍）。成本计入系统 `llm_usage`（`/api/v1/usage` 可查）。当前版本无配额限速，后续可加每会话深度调研次数限制。

## 数据局限（诚实处理）

Serenity 要求 ≥25 源含公告/招投标/环评/专利等深度源；项目 `data_provider` 只有行情/新闻/基本面。pipeline 会完整跑，但深度源靠：
- 复用问股工具（`search_comprehensive_intel` 间接搜公告/财报线索）
- LLM 自身知识
- evidence-ladder 的"待核验"标注

二期接公告/招投标专用源可提升证据精度。

## 部署提示（nginx / 反向代理超时分层）

**部署调优**：[`proxy_read_timeout`](https://nginx.org/en/docs/http/ngx_http_proxy_module.html#proxy_read_timeout) 计时的是**两次成功读操作之间**的空闲间隔，不是总生成时长；只要在配置间隔内收到下一个 SSE event（含心跳）即重置，不会触发空闲超时。共享部署保留现有 1200/1300s 读超时调优即可，运维只需确保允许当前报告心跳间隔（`/generate/stream` 每 30s 一条）通过；历史 `/chat/stream` 聊天入口的 1200s event 间隔时序另见上文「长任务特性」。

项目自带链路（FastAPI + uvicorn）**不会截断** 1200s 长任务。若部署在 nginx/反向代理后，按下述配置：

```nginx
location /api/ {
    proxy_read_timeout 1200s;     # 共享部署沿用 1200/1300s 读超时调优
    proxy_send_timeout 1200s;
    proxy_buffering off;          # 或依赖响应头 X-Accel-Buffering: no（后端已设）
}
```

**客户端断连的孤儿线程成本（已知边界）**：SSE 端点把 executor 跑在线程池里，Python 线程无法强制取消。若客户端中途断开或代理提前掐断，后端 executor 仍会跑到自身 `wall_clock=1200s` 上限才结束——最坏情况会多消耗约一次深度调研的 token（50–200K）。当前不做协同取消（避免改动共享 `run_agent_loop`，保持问股/郑希零影响）；二期可给 `run_agent_loop` 加可选取消信号。

## 验证

```bash
python scripts/check_supply_chain_data.py        # 数据完整性
python -m pytest tests/test_supply_chain_services.py tests/test_supply_chain_semianalysis_tool.py tests/test_supply_chain_clue_hype_tool.py   # scorecard + 工具 + SemiAnalysis 检索工具
python -m pytest tests/test_supply_chain_report_storage.py tests/test_supply_chain_report_service.py tests/test_supply_chain_report_api.py   # 报告流 storage/service/api
cd apps/dsa-web && npm run lint && npm run build   # 前端（表单式报告页）
```

## 配置

复用现有 Agent 配置（`AGENT_MODE` / LLM 渠道），无新增环境变量。Agent 未启用时供应链端点返回 400。`max_steps=40` / `wall_clock=1200s` 在 `build_supply_chain_executor` 硬编码（后续可抽到 config）。

### 单股调度正文收尾

调度单股报告沿用现有研究截止机制，为正文保留总时限的 15%（最多 180 秒）。默认 1200 秒内，前 1020 秒可取数。后续轮次的资料预算剩余不超过 8 秒或进入最后一步时，关闭工具，要求仅根据已有证据成文。截止后仍可复用已取得的数据，不主动补取。模型本身超时、拒绝或输出截断仍据实记录，不自动重放已交付的内容。

### 结构化章节补充

单股分析成功后，按工具名、请求及响应中的股票代码核对已有结果。产品、市场地位、合作伙伴、行业、财务和产能六类工具共用同一套字段转换与严格校验。正常返回空列表代表已查询但无数据，后处理不再主动补取，模型下一轮仍可重新查询。缺失、异股或校验失败的章节最多直接补取一次，产能最后执行。缺少数据的章节记入 `sections_skipped`，其他有效章节照常保存。未识别到标的的普通话题不主动补取单股数据。

部分报告可复用已校验的工具结果，不追加补取。手动报告只从主题识别单一标的，不从调查线索或下载文件名推断。财务补充仅采用报告期和口径可确认的同名指标，净利润同比不能替代经营现金流同比。仅展示已结束的财务报告期，同期核验值优先于模型输出。无原文链接的模型分析不默认标记为一手证据。产能展望为 `insufficient_data` 时仅表示资料不足，空结果不会覆盖已取得的预测。

行业单位提示无效时只忽略该可选提示。预测产量缺少对应单位时，仍拒绝该期数据，不猜测或截断计量单位。

### 同一轮报告的只读工具复用

仅对上述六类结构化工具启用。沿用 ZhuLinsen 14460e7e 的同批处理方式，相同工具名和相同 JSON 参数（忽略对象键顺序）执行一次，分别按原调用 ID 回传。跨步骤只复用校验成功且有数据的结果。参数变化、部分结果、失败、超时及取消不写入成功缓存，原有不可重试失败规则仍适用。新报告重新取数。

日志 `action=tool_read` 按报告编号展示执行步骤、工具、参数指纹和复用标记。指纹使用单轮随机密钥，不能跨报告关联，诊断日志不包含原始参数。统计模型费用应查用量记录，工具步骤数包含复用结果。

## 后续版本（未实现）

- **token budget 熔断**：单次输出上限、步骤数与总时限不能限制整份报告的累计 Token；二期给 `run_agent_loop` 加可选 `token_budget` 参数（默认 None 不影响问股/郑希）。
- **公告/招投标/环评专用工具**：提升证据精度（当前靠搜索间接）。
- **每会话深度调研配额**：控制成本。
- **深度调研长任务 UI**：更明显的进度/取消/后台化。
