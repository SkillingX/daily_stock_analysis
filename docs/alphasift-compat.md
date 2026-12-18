# 旧 AlphaSift 入口的内置兼容路径（#182）

旧选股客户端与用户配置（`ALPHASIFT_ENABLED=true`）在切换到内置引擎后仍能理解状态：旧热点、缓存、任务与已存历史按原引擎读取。本文描述兼容引擎的选择语义、各入口行为与回退边界。

## 生效引擎解析（共享一次判定）

省略 `engine` 字段的请求由同一解析函数（`src/services/screening/compat.resolve_screening_engine`）决定生效引擎，status / strategies / screen 同步 / screen 入队共用：

| 条件 | 生效引擎 | `engine_source` |
| --- | --- | --- |
| `SCREENING_BUILTIN_ENABLED=true` | builtin | `screening_builtin_enabled` |
| `ALPHASIFT_ENABLED=true` 且外部适配层可用 | external | `external_adapter` |
| `ALPHASIFT_ENABLED=true` 且外部包**可确认缺失** | builtin | `alphasift_builtin_compat` |
| 其余（未启用任何开关） | external | `disabled_default`（保持旧 403/424 语义） |

「可确认缺失」只指 `alphasift` / `alphasift.dsa_adapter` 的 `ModuleNotFoundError`（与既有诊断分类一致）。无关的 ImportError/RuntimeError **不**进入兼容路径：status 保持 `available=false` 与异常诊断披露，外部路径照常失败，不把运行时漂移吞成兼容可用。

判定优先级：显式开关 > 外部适配层可用 > 旧配置兼容回退。已安装外部包的用户升级后仍走外部路径（回退不变）；外部包恢复在位后自动回到外部，无需改配置。

## 各入口的兼容行为

- **`GET /status`**：旧载荷字段不变；additive 新增 `engine`（生效引擎）、`engine_source`、`compatibility_note`（兼容时）。兼容路径下 `available=true`（启用的筛选入口可服务）且外部缺失诊断（`diagnostics.reason=missing_module`）如实保留；`builtin.enabled` 报告生效态（显式开关或兼容回退均为 true）。真实的市场准入拒绝仍由各执行入口独立给出。
- **`GET /strategies`**：生效引擎为 builtin（显式开关或兼容）时返回内置 pinned 八策略清单（`strategies/screening/*.yaml`：`balanced_alpha` / `capital_heat` / `dual_low` / `momentum_quality` / `oversold_reversal` / `quality_value` / `shrink_pullback` / `volume_breakout`，响应含 `engine: "builtin"`）；否则保持外部 `list_strategies` 行为（未启用 403、不可用 424）。
- **`POST /screen` 与 `POST /screen/tasks`**：省略 engine 按生效引擎执行；显式 `engine=external` 保持外部路径与既有错误语义（包缺失 424 `alphasift_unavailable`——已装外部包用户的回退尝试诚实失败，不静默改道）；显式 `engine=builtin` 保持 #180 语义（严格整数、目标校验）。兼容内置响应在严格契约之外为旧客户端附加 `score`（= `final_score` 的 REST 别名投影）；同步与任务 `result` 同样投影，**持久化历史保持严格形状**。任务 `report_type` 钉住实际引擎（`builtin_screening` / `alphasift_screen`），任务状态 `engine` 即实际引擎。
- **`GET /screen/runs[/{run_id}]`**：读回在「任一 screening 入口启用」（`SCREENING_BUILTIN_ENABLED` 或 `ALPHASIFT_ENABLED`）时放行——内置历史在 SQLite，读取不需要外部包在位；回切外部引擎（外部包恢复安装）后仍可读取既有内置持久化历史。两者都未启用保持 `403 screening_builtin_disabled`。**晋升写入口不在此放行范围**：`POST /screen/runs/{run_id}/promote` 保持严格 `SCREENING_BUILTIN_ENABLED` 门（兼容回退只授权筛选与历史读取，不自动开放自选/分析写操作）。
- **`GET /hotspots`、`GET /hotspots/{topic}`**：生效内置引擎（显式开关或兼容）时由现有 `DsaEastMoneyHotspotProvider`（`hotspot_rows` / `hotspot_detail`）直接承接，跳过外部适配层可用性检查与导入；时间归一化、连接失败回退（`eastmoney_hotspot_unavailable`）与 `source/source_errors` 区分语义不变。缓存命名空间按引擎分离：内置刷新写 `hotspots-builtin.json` 与 `hotspot_details_builtin/`，**旧外部缓存文件只读回退、不覆写**——已装外部包用户回退后旧缓存完好。未启用任何引擎保持 403。
- **`POST /install`**：同一鉴权门（桌面模式或已启用管理员认证的有效会话）之后，生效引擎为内置（显式开关或旧配置兼容）时直接返回兼容状态 `{installed: true, already_installed: true, install_spec_is_default}`，**零安装器调用**（不执行 pip、不把外部包及其 LiteLLM 依赖装回）。生效引擎为外部时保持既有修复安装行为。
- **热点摘要**：runtime profile（`LLM_NATIVE_TRANSPORT=native` 且部署形态可接管）决定 native 路由——经共享 `native_completion_text`（#186）发送一次物理请求，prompt 与旧实现实质一致（题材催化摘要短语保留），无归属 scope 时按普通分析入口逐请求记账；非原生 profile 保持既有 LiteLLM 直调与 DSA 头路由。模型失败直落本地摘要（不叠加 LiteLLM 二次尝试），事件附 `summary_source: "model" | "local"`，本地回退同时写入 detail `source_errors`（`hotspot_summary_fallback`，Web 已渲染），新闻 provider 的 `source`/URL 不变。

## pinned 策略与日线硬过滤

- 策略 YAML 资产位于 `strategies/screening/`（随 Docker/桌面打包，与根目录自然语言技能 `strategies/*.yaml` 不冲突），派生自上游 in-tree 快照（Apache-2.0，归因保留在文件头与 `legacy_strategies.py`）。dual_low 的运行时常量以 `builtin_engine` 为准并有测试防漂移；shrink_pullback 保持旧安装版（14e74fc）**有效上一版规则**——不含上游 v1.1 未升版追加的 volatility/drawdown/ATR 三个硬过滤否决及对应 stability 覆盖（版本号维持 1.1）。其余七策略与上游一致。
- 全部八策略都配置了 `factor_weights`，`tech_weight` 回退路径不触发。四个策略给 `theme_heat` 赋权（balanced_alpha 0.05 / momentum_quality 0.06 / capital_heat 0.10 / volume_breakout 0.08）：可选板块热度列（`board_heat_score` 等，见 `builtin_engine._THEME_HEAT_NUMERIC_COLUMNS`）进入规范快照列与重复身份——实测热度随运行持久化并在复算中保持同分同序；无热度输入时按中性分 50 计入并以 `theme_heat_neutral` 降级披露（旧无热度 run 的复算行为不变）。
- `volume_breakout` 与 `shrink_pullback` 带日线硬过滤（`require_ma_bullish` / `signal_score_min` / `volume_ratio_20d_*` / `pullback_to_ma20_pct_*` 等）：快照侧过滤先执行，随后按快照分对临时入围队列做**有界日线富化**（上限 `DAILY_ENRICH_MAX_CANDIDATES`，默认 100，沿用旧环境变量名）。日线经 `src/services/history_loader.py`（目标截止日 = **已完成交易日**，由冻结评估时钟经真实交易日历推导——周五 10:30 盘中抓取时快照会话是周五、日线只到周四；两者在结果中分开披露：`session_date` / `daily_as_of`）。窗口**严格收在 as-of 且逐行严格有限 OHLCV**（缺失 open/high/low/volume 的行整行剔除、不补值，剔除数入质量旗标）；迟于 as-of 的行剔除；窗口未收在 as-of 整体不可用（fail-closed）。实际消费的特征随运行持久化（快照载荷 `daily` 段），重启复算经存储特征零出站重放；日线特征缺失的候选在日线过滤上 fail-closed 并披露。RSI 沿用旧 pinned 简单均值口径：零损失窗口返回 neutral（不归一化为 100）——该约定影响资格边界（全涨窗口的恰 60 分候选），不是纯评分细节。

## 与后续工单的边界

- 模型重排（#187）、外部依赖整体迁移/拆除（#188）不在本路径范围；兼容路径全程零模型生成调用（仅热点摘要一次请求，见上）。
- 外部可选读取任意外部策略的能力经外部路径保持不变（外部包在位时行为不变）。

## 验证记录

- `python -m pytest tests/test_builtin_screening_daily.py tests/test_alphasift_compat_api.py tests/test_alphasift_hotspot_summary.py tests/test_alphasift_api.py tests/test_builtin_screening_api.py tests/test_builtin_screening_engine.py tests/test_builtin_screening_service.py tests/test_builtin_screening_contract.py -q`
- Web：`cd apps/dsa-web && npx vitest run src/pages/__tests__/StockScreeningPage.test.tsx src/api/__tests__/alphasift.test.ts && npm run lint && npm run build`
- 真无包端到端（外部验收脚本，非仓库文件）：`verify-no-package-screening.sh <candidate> <out> candidate`，含 `DSA_VALIDATE_DAILY_SCREENING=yes` 的八策略真实 API 资格 + 历史读回 + 盘中日期分离 + 无 socket 重放；浏览器 Chrome 实跑 `/screening`（队列任务、候选渲染、热点原生摘要与本地回退可见）。
