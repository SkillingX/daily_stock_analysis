# 套餐搜索配置

本版本停用 Tavily。遗留 `TAVILY_API_KEYS` 仅兼容读取，不参与调用或能力判断；设置页只读显示“已停用”。只读 iFinD Token 和遗留 Tavily Key 由服务端脱敏，不回传凭据原值。历史报告保留原来的来源记录。

## 本机使用智谱 Coding Plan

在项目根目录私有 `.env` 中配置：

```dotenv
CODING_PLAN_SEARCH_PROVIDER=zhipu
LLM_ZHIPU_API_KEY=<已有的智谱套餐Key>
```

已有 `LLM_ZHIPU_API_KEY` 时直接复用，不要再复制一份搜索密钥。无需 `MINIMAX_API_KEYS`，也不需要另启 MCP 服务或临时在 shell 注入变量。本地进程环境变量优先于 `.env`；修改后重启对应 Web/API、调度或 CLI 进程。设置页可查看当前选择，此项从部署配置修改。

这是两项分别配置的替代：模型继续使用现有 `LITELLM_CONFIG` / LLM 渠道配置中的智谱套餐模型入口 `https://open.bigmodel.cn/api/coding/paas/v4`；上述变量只选择联网搜索，不更改模型、推理或上下文配置。不要将现有模型路由改回普通 `api/paas/v4`。

搜索使用官方套餐 Remote MCP：`https://open.bigmodel.cn/api/mcp/web_search_prime/mcp`，Bearer 认证。官方文档称其为 `webSearchPrime`；本次真实 `tools/list` 返回的工具名是 `web_search_prime`，参数为 `search_query`、`search_recency_filter`、`content_size`。适配器使用实测名称与响应，不调用普通 Web Search API、通用 MCP broker 或模型对话内搜索。当前账号在本项目使用套餐的授权已由用户确认；路由记录本身不构成账单归属证明。

## 线上配置与旧渠道

`CODING_PLAN_SEARCH_PROVIDER` 默认为 `minimax`，维持原 MiniMax Web Search 的实现、Key 和 Host。选择 `zhipu` 只替换套餐搜索这一个位置，搜索入口不再装配其他渠道：

```text
MiniMax 或 Zhipu
```

Bocha、Brave、SerpAPI、Anspire Search、SearXNG 适配器与公开网页搜索回退已停用并删除（issue #47、#132），残留 Key 与旧配置仅兼容读取、不参与调用；本地使用智谱模型也不会自动切换搜索工具。选择智谱而缺少 `LLM_ZHIPU_API_KEY` 时明确配置失败。鉴权、额度、MCP 业务异常、空结果或超时不会改走智谱按量地址，也不回退其他渠道。

普通服务启动继续复用项目入口（例如配置了项目虚拟环境后的 `python main.py --serve-only`）。本地多项目并行时，应按目标 PID 和工作目录重启，避免使用会全局终止 uvicorn/Vite 的脚本。

## 验证与回退

可用现有服务的基本面或深度投研生成功能验证，并在报告引用/搜索诊断中核对提供方 `Zhipu`、原始网站链接及日期。搜索摘要作为研究资料，不作为已核验财务数据。MCP 未给独立发布时间时保持未知；近期新闻严格过滤，业务研究资料使用原有较宽窗口，不把未知日期补成今天。

离线回归：

```bash
.venv/bin/python -m pytest tests/test_zhipu_search.py tests/test_search_comprehensive_intel.py tests/test_search_retired_channels.py
```

测试保存公开真实响应，替换 MCP/HTTP 传输，经过实际参数、解析、日期过滤、共享服务构造与报告上下文消费；不读取测试机密钥。真实调用受报告剩余预算和单次超时限制，无后台重试。

回退时把 `.env` 中 `CODING_PLAN_SEARCH_PROVIDER` 改回 `minimax` 并重启，恢复原 MiniMax 位置；旧搜索渠道保持停用，历史报告和原模型配置不改写。iFinD/Choice 主次单独由 [财务配置](ifind-mcp-integration.md) 控制。

官方参考：[套餐联网搜索 MCP](https://docs.bigmodel.cn/cn/coding-plan/mcp/search-mcp-server)。

## 可选的火山 Web 补充搜索

iFinD HTTP 公告目录供本地回读，不代表已取得原文，也不作为网页查询内容。股票新闻、行业催化、政策与供应链等仍需公开网页佐证。只发送公开检索词，禁止输入内部材料、签名链接或账号数据。仅在确认供应商授权、余额及项目日预算后选择 `CODING_PLAN_SEARCH_PROVIDER=volc`。

- `VOLC_SEARCH_API_KEY` 由部署环境提供。设 `VOLC_SEARCH_DAILY_LIMIT` 为正整数才可出站，默认 0。无需其他搜索密钥。设置页只读脱敏，备份导出不含火山密钥和日上限，导入不授予新权限。
- 可选 `ZHIPU_FALLBACK_DAILY_LIMIT` 默认 0。设为正整数且有 `LLM_ZHIPU_API_KEY` 时，仅短时超时、明确限流和 5xx 在剩余预算内允许一次智谱套餐请求。缺凭据、正常空、部分结果、筛空、身份或参数错误、配额耗尽、取消与过期均不回退。原 minimax 和 zhipu 单选策略不读取这两项预算。
- API、调度和 CLI 必须使用同一台主机同一 SQLite 文件及一致配置。按上海自然日、渠道逐次预占，80% 告警，到上限停止。表 `web_search_reservations` 只记录渠道、时间、检索指纹和结果类别。失败或崩溃保留预占，reserved 代表结果未确认。按 day/provider/outcome 分组计数用于核对项目预算，实际请求与收费以供应商为准。数据库不可用时拒绝付费搜索。不同数据库间无法共用预算。
- 火山策略下，供应链线索仅接受本地证券映射中的代码或简称。热点列表预取可按公开题材补证，手输题材不外发；共享热点缓存仅保留榜单，不保存付费搜索详情。行业、政策和供应链保留各自的来源与时间限制。
- 修改或回滚均需重启全部进程。先将两个日上限清零，恢复原套餐选择及凭据；历史报告保留。没有自动购包、正文下载或生产启用。
