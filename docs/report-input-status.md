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
  "generated_at": "2026-12-17T..."
}
```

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

## 持久化与读回

- **写入**：`DatabaseManager.save_analysis_history(..., run_metadata=...)`；普通与 Agent 两条管线在保存报告时组合并传入。`run_metadata` 与 `save_snapshot` 相互独立——`SAVE_CONTEXT_SNAPSHOT=false` 时快照列保持 NULL、元数据照常落库。
- **列**：`analysis_history.run_metadata`（nullable TEXT）。新装走 `create_all`；旧库走启动期幂等 best-effort `ALTER TABLE ... ADD COLUMN`，不做数据回填。
- **历史 API**：`GET /api/v1/history/{record_id}` 的 `details.run_metadata` 返回结构化 `ReportRunMetadata`（读回统一经容错归一入口：非法计数按 0、错误自由文本折叠为 `provider_error`、坏载荷降级为 `null`、attempts 非列表归一为空列表且嵌套条目只保留批准投影键 provider/success/result_count/error_category；**不记录验证输入载荷**）。旧记录该字段为 `null`。
- **读回统一契约**：历史详情、运行诊断、在用通知与重建 Markdown（`/history/{id}/markdown`，进程重启后）经同一容错归一入口消费 `run_metadata`，无效存储值一致 fallback，不再出现详情降级而诊断抛 `ValueError` 的分歧。
- **诊断快照与 run-flow 事件**：搜索侧 `_record_news_search_run` 在进入 `run_diagnostics` 前把错误统一为稳定类别或本地安全短语（BaseException 经 `source_failure_reason`，非允许集合自由文本折叠为类别码），供应商原始字符串（appid/token）不进诊断快照、run-flow 事件或任何持久化面。
- **行情采纳紧凑披露**：重建 Markdown（`行情采纳` 行）与 Web 报告页（`ReportQuoteProvenance`）从同一 `adopted_quote_fields` 渲染逐字段实际来源与观测时间——同源同时点字段折叠为一组、补充采纳单独标注、未知观测时间如实标注、主源失败接管在前缀披露；payload 中不存在的字段（被拒量比）不显示。只列有用字段，不堆砌装饰。
- **Web 报告页**：资讯区上方按 `details.runMetadata.news` 渲染输入状态行（`ReportNewsInputStatus`）——全源失败（danger）/ 零命中、部分失败（warning）/ 不可用（灰）视觉可区分；成功有结果与旧记录不渲染。补充资讯区（`/news` 端点）保持独立，请求顺序与文章归属归 #175。
- **运行诊断**：`GET /api/v1/history/{record_id}/diagnostics` 的 news 组件优先按 `run_metadata.news` 区分失败/零命中/不可用（`evidence_scope=run_metadata`）；旧记录无元数据时保持原有判断逻辑。
- **通知**：`result.report_run_metadata.news` 渲染状态行——`success_with_results` 不追加（新闻内容本身可见），其余状态在仪表盘、企业微信、单股与简报渲染（jinja 模板与 legacy 回退两条路径）如实披露，中英文随报告语言。
- **LLM 提示词**：`analyze(..., news_status_text=...)` 的聚合状态在提示词中**始终呈现**——正文（`format_intel_report`）非空时附加在舆情段末尾（正文只描述各维度选中响应，聚合状态承载真实失败的供应商披露，二者不冲突、不重复），无正文时按状态替换笼统的「未搜索到」并约束模型不得把缺失新闻推断为「无风险/无利好」；无状态（legacy 调用）保持原 fallback 文案。情报文案 `format_intel_report` 对失败维度显示「检索失败（provider）：类别短语」、成功零命中显示「检索成功但未命中相关结果」。

## 与 #175 的共享边界

`analysis_history.run_metadata`（记录级锚点：query_id + code，version 1 信封）是 **#173 与 #175 的共享契约**：

- **#173 拥有**：`news`（本次检索结果状态）与 `adopted_quote_fields`（已采用行情字段溯源）的形状、判定语义与读回；后补资讯的查询状态与报告输入**分开展示**，不在本契约内。
- **#175 将复用**：同一记录锚点扩展**文章级归属与版本**（同一 URL 被多只证券或同一证券多次报告采用时的当次证据读回）。#175 扩展信封时应递增/追加字段，不改写 #173 已有字段的语义；旧记录中无法证明归属的文章按 #175 的语义标明未知或后补。

## 兼容性

- 旧记录：`run_metadata` 列为 NULL，详情 API 返回 `null`，通知与诊断保持原有行为，不回填、不改写存量行。
- 存量入口：`save_analysis_history` 新增带默认值的可选参数；`GeminiAnalyzer.analyze` 新增 `news_status_text` 可选参数；`ReportDetails` 新增可选字段——均为追加式变更。
- `news_content` 列语义不变（仍是情报文本或 NULL）；失败维度的文本披露变化只影响新报告，旧记录原样保留。

## 错误类别 allowlist（复审修订）

持久化与公开路径的错误字段只存**允许集合内的稳定类别码**（`normalize_error_category`：与 `SourceReadError` 的 reason_code 集合同源，含 `http_NNN` 形态；无法归类的自由文本一律折叠为 `provider_error`）。`format_intel_report` 的失败行以 `source_failure_text(category)` 的用户短语呈现；供应商原始异常字符串（含 `appid=` / token / key 形态）只存在于运行日志与 `error_message` 日志语义字段，不进 `run_metadata`、历史 API、模型提示词、工具输出、诊断摘要或报告输入。诊断状态保持可读（失败/零命中/不可用与失败维度如实披露，非空占位）。
