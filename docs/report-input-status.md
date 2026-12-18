# 报告输入状态契约（issue #173）

本文件描述按次运行、每只证券固化的「报告输入状态」最小持久元数据：新闻检索结果状态与已采用行情字段的来源及观测时间。契约实现位于 `src/services/report_input_status.py`，持久化在 `analysis_history.run_metadata`（JSON，version 1），历史 API 与运行诊断读回，在用通知与 LLM 提示词按同一状态语义渲染。

上游参考：[ZhuLinsen PR 2820](https://github.com/ZhuLinsen/daily_stock_analysis/pull/2820)。

## 问题与目标

修复前，新闻检索失败、检索成功但零命中、搜索服务不可用在报告提示词、情报文案与运行诊断中共用同一句「未搜索到/无结果」，读者无法判断资讯维度可信度；已采用行情字段（尤其次源补充字段）的来源与观测时间只存在于完整上下文快照中，`SAVE_CONTEXT_SNAPSHOT=false` 时彻底丢失。

本期交付后：

- 报告读者能区分**成功有结果 / 成功零命中 / 部分源失败 / 全部失败 / 检索不可用**；
- 报告与历史 API 保留实际采用的行情字段**各自的来源与观测时间**（含时间未知 → `null`）；
- 上述元数据**独立于 `SAVE_CONTEXT_SNAPSHOT`** 持久化；关闭快照时仅保留这些必要元数据，完整快照继续关闭。

## run_metadata（version 1）

```
{
  "version": 1,
  "query_id": "...",              // 本次运行
  "stock_code": "600519",         // 本次证券
  "news": {
    "status": "success_with_results | success_empty | partial_failure | all_failed | unavailable",
    "service_available": true,
    "attempted_dimensions": 2,    // 实际执行的检索维度数（0 = 未执行）
    "total_results": 4,           // 成功维度合计命中条数
    "dimensions": [
      {"dimension": "latest_news", "provider": "bocha", "success": true,
       "result_count": 4, "error": null}
    ]
  },
  "adopted_quote_fields": {
    "quote_source": "tencent",        // 最终主源
    "fallback_from": "efinance",      // 主源全失败时的失败首选源；无整源 fallback 为 null
    "provider_timestamp": null,       // 主源观测时间；供应商未给出 → null（时间未知）
    "fields": {
      "current_price": {"source": "tencent", "observed_at": null,
                        "fetched_at": "...", "selection_reason": "primary",
                        "is_stale": null},
      "volume_ratio": {"source": "akshare_em", "observed_at": "...",
                       "fetched_at": "...", "selection_reason": "quote_supplement",
                       "is_stale": false}
    }
  },
  "adopted_news": [
    {"title": "公告标题", "snippet": "与提示词同规则的截断摘要", "url": "https://...",
     "source": "媒体名", "published_date": "2026-12-17",
     "dimension": "latest_news", "provider": "bocha"}
  ],
  "generated_at": "2026-12-17T..."
}
```

`adopted_news`（issue #175）是报告保存时冻结的本次采用资讯证据：与模型提示词投影（`format_intel_report`：display_order 六个维度、每维度前 4 条、摘要 >20 字截 150）**同一选择同源**，只有真实供给模型的候选才声称 adopted；Agent 路径冻结同次回合记录（`tool_calls_log`）里 delivered tool payload 的结构化条目，并按工具入参股票归一限定当前证券（并发比较研究里另一证券的结果不进本报告 adopted）；非 business profile 的 comprehensive 工具 payload 每维度条数与 report 文本一致。总量有界（≤50 条/维度 4 条），冻结的是标准化证据值，不是可被 UPSERT 修改的新闻池行 ID。`fingerprint` 是完整（展示截断前）内容的窄稳定版本标识，读取侧用它区分"同版本"与"真更正/日期变化"。**空列表表示本次已知零采用**；键缺失（旧记录）表示归属未知。

### 新闻状态判定矩阵

状态由生产者结构化契约（`SearchResponse.success / results / error_category / attempts`）直接计算，**不从展示文本反推、不依赖覆盖顺序**：

| 条件（以每次供应商尝试证据为准） | status |
| --- | --- |
| 服务不可用，或 0 个维度实际执行 | `unavailable` |
| 执行过的尝试全部失败 | `all_failed` |
| 存在真失败且存在成功（空或保留数据） | `partial_failure` |
| 全部尝试成功且合计命中 > 0 | `success_with_results` |
| 全部尝试成功且合计命中 = 0 | `success_empty` |

`SearchResponse` 携带两块有界尝试证据（不重复计新闻、不改变既有调用方消费的结果）：

- `error_category`：稳定失败类别码（`source_failure_reason` 输出域，如 `timeout` / `rate_limited` / `business_error` / `invalid_response` / `http_503`）；原始供应商异常文本保留在 `error_message` 仅供日志排障，**不进任何持久化或公开面**。
- `attempts`：该维度每次供应商尝试一条（provider/success/result_count/error_category），由 fallback 循环挂到选中响应上——失败主源后的空成功/数据成功与反序覆盖都如实披露。

合法空供应商载荷是成功空结果，不是失败：Zhipu（MCP）校验通过的空列表返回 `success=True`（修复前 `success=bool(results)` 把合法空误判失败）；MiniMax 全畸形行仍为 `invalid_response` 失败、真正空 organic 是合法空。

普通路径消费 `search_comprehensive_intel` 的逐维度结果；Agent 路径的工具 handler（`search_stock_news` / `search_comprehensive_intel`，comprehensive 与 business profile）对**成功与失败维度**都输出结构化证据（success/provider/results_count/error_category/attempts，失败维度不再静默丢弃），并把生产者挂载的 `attempts` **原样转发**给下游（reducer 不再只按选中响应合成单条）——失败主源 + 合法空/命中的直连与综合在 Agent 与普通报告同为部分失败。`search_stock_news` 的直连命中提前返回、写缓存与全部最终返回都在挂载 attempts 之后（缓存命中回放与直查同形）；兜底响应的伪渠道名（`Filtered` / `None` / `SearchCache`）不作为真实渠道呈现，展示名回退为尝试证据中的真实供应商。工具执行失败（超时等）按该维度失败计，类别 `tool_failed`。

**失败披露从实际失败的尝试派生**（维度名(渠道名)，保留渠道身份、不含原始错误文本）：部分失败下选中响应可能成功（空/命中），按选中口径列维度会产生空标签——通知、诊断、重建 Markdown 与 Web 状态行统一从 `attempts` 派生，正反两个 fallback 顺序文案一致。

### 已采用行情字段溯源

溯源从**实际采纳进报告上下文的 payload**（普通路径 `enhanced["realtime"]`、Agent 路径 `agent_quote_dict`）构建，而非较早的原始报价：payload 中不存在的字段（如被 #169 拒绝或投影剥离的量比）不得出现在 provenance。字段集合覆盖实际采纳的行情事实键（价格、涨跌、涨跌额、量/额、量比、换手、振幅、OHLC、估值、市值、`change_60d`、52 周高低等）；`name` / `source` / `fetched_at` / `provider_timestamp` 等元数据键不是字段证据。

每字段来源与观测时间优先取 `field_meta` 的逐字段采纳记录（锚点 `current_price`/`pe_ratio`/`pb_ratio`/`total_mv`/`circ_mv` 与补充字段，含 `selection_reason` `primary` / `quote_supplement`）；无逐字段记录的字段如实标注 quote 级主源来源与 quote 级观测时间（该字段确实来自主源整响应），未知时间为 `null`。四类验收回放：

1. **主源全失败**：整源 fallback，`quote_source` = 次源、`fallback_from` = 失败首选源，全部字段记录来自次源；
2. **主次源分别填不同字段**：补充合并采纳的字段记录带 `selection_reason="quote_supplement"` 与补充源身份；
3. **主次源观测时点不同**：各字段记录保留各自 `observed_at`；
4. **未知时间**：供应商未给出时间时 `observed_at=null`、`provider_timestamp=null`，如实为 null，不以宿主时间冒充。

观测时间的展示（重建 Markdown 与 Web 同形）：两个入口只接受同一最小 ISO 子集 `YYYY-MM-DD[T ]HH:MM[:SS[.小数]][Z|±HH:MM]`（偏移限 ≤23:59、拒绝 0000 年；date-only 不接受，不编造 00:00 时分），按**存储时钟**显示并显式标注时区——有偏移值标注 `UTC` / `UTC±HH:MM`（不在消费方换算本地时钟、不归一化偏移，避免 UTC 时刻被误读为本地数据时间）；缺时区的旧值保留原时钟并标注「时区未知」；缺失、形状或日历/时刻非法（如 02-30、25:99、偏移 `+00:60`）的值一致保持「观测时间未知」。

## 持久化与读回

- **写入**：`DatabaseManager.save_analysis_history(..., run_metadata=...)`；普通与 Agent 两条管线在保存报告时组合并传入。`run_metadata` 与 `save_snapshot` 相互独立——`SAVE_CONTEXT_SNAPSHOT=false` 时快照列保持 NULL、元数据照常落库。
- **列**：`analysis_history.run_metadata`（nullable TEXT）。新装走 `create_all`；旧库走启动期幂等 best-effort `ALTER TABLE ... ADD COLUMN`，不做数据回填。
- **历史 API**：`GET /api/v1/history/{record_id}` 的 `details.run_metadata` 返回结构化 `ReportRunMetadata`（读回统一经容错归一入口：非法计数按 0、错误自由文本折叠为 `provider_error`、坏载荷降级为 `null`、attempts 非列表归一为空列表且嵌套条目只保留批准投影键 provider/success/result_count/error_category；**不记录验证输入载荷**）。旧记录该字段为 `null`。
- **读回统一契约**：历史详情、运行诊断、在用通知与重建 Markdown（`/history/{id}/markdown`，进程重启后）经同一容错归一入口消费 `run_metadata`，无效存储值一致 fallback，不再出现详情降级而诊断抛 `ValueError` 的分歧。
- **诊断快照与 run-flow 事件**：搜索侧 `_record_news_search_run` 在进入 `run_diagnostics` 前把错误统一为稳定类别或本地安全短语（BaseException 经 `source_failure_reason`，非允许集合自由文本折叠为类别码），供应商原始字符串（appid/token）不进诊断快照、run-flow 事件或任何持久化面。
- **行情采纳紧凑披露**：重建 Markdown（`行情采纳` 行）与 Web 报告页（`ReportQuoteProvenance`）从同一 `adopted_quote_fields` 渲染逐字段实际来源与观测时间——同源同时点字段折叠为一组、补充采纳单独标注、未知观测时间如实标注、观测时间按存储时钟显式标注时区（UTC/UTC±HH:MM，缺时区旧值标注时区未知、缺失或畸形保持未知）、主源失败接管在前缀披露；payload 中不存在的字段（被拒量比）不显示。只列有用字段，不堆砌装饰。
- **Web 报告页**：资讯区上方按 `details.runMetadata.news` 渲染输入状态行（`ReportNewsInputStatus`）——全源失败（danger）/ 零命中、部分失败（warning）/ 不可用（灰）视觉可区分；成功有结果与旧记录不渲染。补充资讯区（`/news` 端点）保持独立并按 `adopted`/`supplement` 分组，请求世代守卫与文章归属见 issue #175 节。
- **运行诊断**：`GET /api/v1/history/{record_id}/diagnostics` 的 news 组件优先按 `run_metadata.news` 区分失败/零命中/不可用（`evidence_scope=run_metadata`）；旧记录无元数据时保持原有判断逻辑。
- **通知**：`result.report_run_metadata.news` 渲染状态行——`success_with_results` 不追加（新闻内容本身可见），其余状态在仪表盘、企业微信、单股与简报渲染（jinja 模板与 legacy 回退两条路径）如实披露，中英文随报告语言。
- **LLM 提示词**：`analyze(..., news_status_text=...)` 的聚合状态在提示词中**始终呈现**——正文（`format_intel_report`）非空时附加在舆情段末尾（正文只描述各维度选中响应，聚合状态承载真实失败的供应商披露，二者不冲突、不重复），无正文时按状态替换笼统的「未搜索到」并约束模型不得把缺失新闻推断为「无风险/无利好」；无状态（legacy 调用）保持原 fallback 文案。情报文案 `format_intel_report` 对失败维度显示「检索失败（provider）：类别短语」、成功零命中显示「检索成功但未命中相关结果」。

## 与 #175 的共享边界

`analysis_history.run_metadata`（记录级锚点：query_id + code，version 1 信封）是 **#173 与 #175 的共享契约**：

- **#173 拥有**：`news`（本次检索结果状态）与 `adopted_quote_fields`（已采用行情字段溯源）的形状、判定语义与读回；后补资讯的查询状态与报告输入**分开展示**，不在本契约内。
- **#175 已交付**：同一记录锚点上的**文章级归属与版本**（`adopted_news` 冻结证据 + 历史资讯读取的证据归类），见下节。

## 历史资讯的证据归属与请求隔离（issue #175）

修复前，同一 URL 被不同证券或同一证券多次报告采用时，全局新闻池的 URL 去重 + UPSERT（更新摘要/来源/抓取时间、保留首写证券）使历史报告的资讯读取把「池中当前版本」冒充「本报告采用的版本」：A 报告读到 B 的标题或晚到改写的摘要，批次共享 query_id 时还会串到其他证券的行。

### 冻结与读回

- **写入**：普通/Agent 管线保存报告时把本次真正采用的标准化证据（title/snippet/url/source/published_date/dimension/provider）冻结进 `run_metadata.adopted_news`，与报告**同一条 INSERT 原子落库**，不受 `SAVE_CONTEXT_SNAPSHOT` 影响；不持久化原始工具/供应商载荷。
- **读取**：`GET /api/v1/history/{record_id}/news` 返回 `evidence_status` 与逐条 `evidence_class`：
  - `adopted`：报告保存时冻结的版本——晚到改写、同 URL 重用都不覆盖它；
  - `supplement`：同证券、报告锚点窗口（抓取 ±6h、发布日历窗）内的池行新条目与后续版本；与冻结证据完全同版本的行不重复展示（版本判定用完整内容指纹 `fingerprint`，展示截断不影响版本区分）；
  - `unknown`：旧记录（无 `adopted_news` 键）按池行读取，限定**本证券**（共享批次查询 ID 不串股），兜底锚定已解析记录本身（不再按 query 重选最新报告）；直查行已知过期发布日期按同一窗口约定过滤，未知日期保持旧行为保留。
  - 记录不存在/已删除 → `404`（数字 ID 严格按主键解析、不重投字符串查询）；存储读失败 → `500`（固定脱敏文案，不回显异常细节）；成功零结果 → `200` 空列表。三态不再互相伪装。
- **池归属**：`save_news_intel` 的 URL UPSERT 分支区分同证券与跨证券改写：同证券重写内容字段随本次观测、查询归属跟随本次查询（脱开旧关联）；跨证券改写行整体重置为本次写入的连贯投影——上一证券的标题/摘要/来源/日期/查询/请求者上下文都不可用于补空，本次没有的字段如实为空，本次无查询则不保留上一查询关联。部署前的存量行不回填（归属不可证 → `unknown`）。
- **窗口与 limit**：抓取/发布日期窗口条件在存储查询的 SQL 选择前生效（窗外行不挤占限额）；`limit` 约束平铺 `items`（旧契约），分组视图 `adopted_items`/`supplement_items`（仅 frozen 记录提供、可选）各自保持完整分类内容——旧客户端只读 `items`/`total` 不受影响，Web 端按分组渲染。

### 前端请求隔离

`ReportNews` 外层按 `recordId` keyed 渲染内面板：切换报告即重挂，载荷/世代/身份一体重置（无渲染期状态突变），卸载面板的在途回调不再写状态；同记录重复刷新由请求世代（generation）守卫——旧请求的成功/失败/结束回调不得覆盖最新响应。资讯条目按 `adopted`/`supplement` 分组展示；旧记录显示「归属未知」标记（unknown 无分组标签，平铺外观与历史一致）。

## 兼容性

- 旧记录：`run_metadata` 列为 NULL，详情 API 返回 `null`，通知与诊断保持原有行为，不回填、不改写存量行；无 `adopted_news` 键的旧记录按 `unknown` 证据读回。
- 存量入口：`save_analysis_history` 新增带默认值的可选参数；`GeminiAnalyzer.analyze` 新增 `news_status_text` 可选参数；`ReportDetails`、`NewsIntelItem`、`NewsIntelResponse` 新增可选字段；`get_news_intel_by_query_id`/`get_news_intel` 新增可选 `code` 限定——均为追加式变更，旧客户端（只读 title/snippet/url）不受影响。
- `news_content` 列语义不变（仍是情报文本或 NULL）；失败维度的文本披露变化只影响新报告，旧记录原样保留。
- `/news` 端点新增 404：此前删除/不存在的记录返回 200 空列表；报告详情入口本就返回 404，资讯端点现与详情入口语义一致。

## 错误类别 allowlist（复审修订）

持久化与公开路径的错误字段只存**允许集合内的稳定类别码**（`normalize_error_category`：与 `SourceReadError` 的 reason_code 集合同源，含 `http_NNN` 形态；无法归类的自由文本一律折叠为 `provider_error`）。`format_intel_report` 的失败行以 `source_failure_text(category)` 的用户短语呈现；供应商原始异常字符串（含 `appid=` / token / key 形态）只存在于运行日志与 `error_message` 日志语义字段，不进 `run_metadata`、历史 API、模型提示词、工具输出、诊断摘要或报告输入。诊断状态保持可读（失败/零命中/不可用与失败维度如实披露，非空占位）。
