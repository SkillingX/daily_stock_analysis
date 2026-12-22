# 旧 AlphaSift 入口的内置兼容路径（#182）

旧选股客户端与用户配置（`ALPHASIFT_ENABLED=true`）在切换到内置引擎后仍能理解状态：旧热点、缓存、任务与已存历史按原引擎读取。本文描述兼容引擎的选择语义、各入口行为与回退边界。

## 生效引擎解析（共享一次判定）

省略 `engine` 字段的请求由同一解析函数（`src/services/screening/compat.resolve_screening_engine`）决定生效引擎，status / strategies / screen 同步 / screen 入队共用：

| 条件 | 生效引擎 | `engine_source` |
| --- | --- | --- |
| `SCREENING_BUILTIN_ENABLED=true` | builtin | `screening_builtin_enabled` |
| 仅 `ALPHASIFT_ENABLED=true` | builtin | `alphasift_builtin_compat` |
| 两个开关都关闭 | 禁用 | `disabled_default` |

发行环境不再加载外部适配层。显式要求 external 的旧请求保留不可用错误，旧任务和历史记录仍按原引擎读取。加入自选和提交分析仍要求显式开启内置开关。

## 各入口的兼容行为

- **`GET /status`**：旧载荷字段不变；additive 新增 `engine`（生效引擎）、`engine_source`、`compatibility_note`（兼容时）。兼容路径下 `available=true`（启用的筛选入口可服务）且外部缺失诊断（`diagnostics.reason=missing_module`）如实保留；`builtin.enabled` 报告生效态（显式开关或兼容回退均为 true）。真实的市场准入拒绝仍由各执行入口独立给出。载荷、内置块与兼容语义共享同一入口级单次探测（见上）。
- **`GET /strategies`**：省略 `engine` 返回生效默认引擎目录——生效引擎为 builtin（显式开关或兼容）时返回内置 pinned 八策略清单（`strategies/screening/*.yaml`：`balanced_alpha` / `capital_heat` / `dual_low` / `momentum_quality` / `oversold_reversal` / `quality_value` / `shrink_pullback` / `volume_breakout`，响应含 `engine: "builtin"`）；否则保持外部 `list_strategies` 行为（未启用 403、不可用 424）。additive 可选查询参数 `engine=builtin|external`（已校验枚举）显式选择目录：`engine=builtin` 要求内置执行门（显式开关或实际兼容生效，否则 403）；`engine=external` 保持**严格外部语义**（不落入兼容回退，外部不可用时按既有 424 诊断失败）——双 flag 启用且外部在位的部署可显式读取真实外部目录（如自定义策略），Web 在引擎切换时按所选引擎加载各自目录。
- **`POST /screen` 与 `POST /screen/tasks`**：省略 engine 按生效引擎执行；显式 `engine=external` 保持外部路径与既有错误语义（同步路径包缺失/异常直接 424 `alphasift_unavailable`——已装外部包用户的回退尝试诚实失败，不静默改道；排队路径先 202 受理，同一不可用失败在任务轮询的 `error`/`status=failed` 中异步披露）。显式 `engine=builtin` 保持 #180 语义（严格整数、目标校验），并要求**执行门**：共享解析判定内置实际生效（显式 `SCREENING_BUILTIN_ENABLED` 或旧配置兼容回退）。历史读回的「任一 flag」宽门**不授权执行**——仅配 `ALPHASIFT_ENABLED` 且外部已装或异常的 legacy-only 部署下，status 如实报告内置不可用（engine=external），显式 `engine=builtin` 的同步与排队请求返回 `403 screening_builtin_disabled`，不产生任何运行记录或任务；omitted 与显式 external 行为不变。兼容内置响应在严格契约之外为旧客户端附加 `score`（= `final_score` 的 REST 别名投影）；同步与任务 `result` 同样投影，**持久化历史保持严格形状**。任务 `report_type` 钉住实际引擎（`builtin_screening` / `alphasift_screen`），任务状态 `engine` 即实际引擎。
- **`GET /screen/runs[/{run_id}]`**：读回在「任一 screening 入口启用」（`SCREENING_BUILTIN_ENABLED` 或 `ALPHASIFT_ENABLED`）时放行——内置历史在 SQLite，读取不需要外部包在位；回切外部引擎（外部包恢复安装）后仍可读取既有内置持久化历史。两者都未启用保持 `403 screening_builtin_disabled`。**晋升写入口不在此放行范围**：`POST /screen/runs/{run_id}/promote` 保持严格 `SCREENING_BUILTIN_ENABLED` 门（兼容回退只授权筛选与历史读取，不自动开放自选/分析写操作）。
- **`GET /hotspots`、`GET /hotspots/{topic}`**：生效内置引擎（显式开关或兼容）时由现有 `DsaEastMoneyHotspotProvider`（`hotspot_rows` / `hotspot_detail`）直接承接，跳过外部适配层导入；时间归一化、连接失败回退（`eastmoney_hotspot_unavailable`）与 `source/source_errors` 区分语义不变。`include_details=true` 的列表刷新在详情预取时**沿用列表入口已判定的生效引擎**（调用共享详情正文，不重新解析引擎、不二次探测）——同一请求内列表与详情保持同一引擎与同一缓存命名空间，探测状态在预取中途翻转也不会把内置榜单混上外部详情。缓存命名空间按引擎分离：内置刷新写 `hotspots-builtin.json` 与 `hotspot_details_builtin/`；**内置命名空间未命中、行数不足/schema 无效或（详情）已过期时，旧外部缓存只读回退、不覆写不迁移**（内置可用时保持优先，两个文件原位保留）——已装外部包用户回退后旧缓存完好。`refresh=true` 刷新失败时与外部路径共用同一缓存回退语义：按 provider 读取内置命名空间（未命中只读回退旧缓存），附 `live refresh failed` 诊断与 `fallback_used`/`cache_used` 披露返回缓存，不写入任何缓存文件；无缓存时连接类失败按 `eastmoney_hotspot_unavailable` 空载荷语义返回，非连接类异常保持 424。未启用任何引擎保持 403。
- **`POST /install`** 保留鉴权，仅返回内置引擎安装状态，忽略旧安装来源，永不执行安装命令。
- **热点摘要** 使用原生模型。不可用时返回本地摘要，并在详情中披露 `summary_source=local` 和 `hotspot_summary_fallback`。

## pinned 策略与日线硬过滤

- 策略 YAML 资产位于 `strategies/screening/`（随 Docker/桌面打包，与根目录自然语言技能 `strategies/*.yaml` 不冲突），派生自上游 in-tree 快照（Apache-2.0，归因保留在文件头与 `legacy_strategies.py`）。dual_low 的运行时常量以 `builtin_engine` 为准并有测试防漂移；shrink_pullback 保持旧安装版（14e74fc）**有效上一版规则**——不含上游 v1.1 未升版追加的 volatility/drawdown/ATR 三个硬过滤否决及对应 stability 覆盖（版本号维持 1.1）。其余七策略与上游一致。
- 全部八策略都配置了 `factor_weights`，`tech_weight` 回退路径不触发。四个策略给 `theme_heat` 赋权（balanced_alpha 0.05 / momentum_quality 0.06 / capital_heat 0.10 / volume_breakout 0.08）：报价源快照带行业/题材字段时使用**实测热度值**（可选板块热度列 `board_heat_score` 等，见 `builtin_engine._THEME_HEAT_NUMERIC_COLUMNS`，进入规范快照列与重复身份——实测热度随运行持久化并在复算中保持同分同序）；报价源无行业/题材字段时按中性分 50 计入并以 `theme_heat_neutral` 降级披露（旧无热度 run 的复算行为不变）。不新增可选的上游行业映射摄取。
- `volume_breakout` 与 `shrink_pullback` 带日线硬过滤（`require_ma_bullish` / `signal_score_min` / `volume_ratio_20d_*` / `pullback_to_ma20_pct_*` 等）：快照侧过滤先执行，随后按快照分对临时入围队列做**有界日线富化**（上限 `DAILY_ENRICH_MAX_CANDIDATES`，默认 100，沿用旧环境变量名）。实际应用的上限随运行冻结进 `params`（`daily_enrich_max_candidates`），重启复算与配置变更后的重放使用冻结值——存储输入、候选排序与 `daily_enrich` 诊断在配置变更后仍与 live 精确一致；无该键的 #180 旧记录按引擎默认（100）重放，历史保持可读。日线经 `src/services/history_loader.py`（目标截止日 = **已完成交易日**，由**入围行行级观测时钟的最早值**经真实交易日历推导——观测时钟已被逐行时钟资格校验保证有效且不晚于评估时钟；周五 14:30 盘中观测的快照即使 17:00 盘后墙钟抓取，当日收盘 bar 在快照时点不可见，日线仍只到周四；观测已过收盘（≥15:00）的合法会话日线使用不变。快照会话日与日线 as-of 在结果中分开披露：`session_date` / `daily_as_of`）。窗口**严格收在 as-of 且逐行严格合格**（#194 起）：缺失/非有限 open/high/low/volume 的行与**不可能 K 线关系**（`low <= min(open, close) <= max(open, close) <= high` 不成立，如 high 低于实体）的行整行剔除、不补值，剔除数入质量旗标；同一会话日的多行观测在有效性过滤前裁定——完全一致的重复观测折叠为一行（折叠数随剔除数披露），存在互异观测的矛盾会话整组不合格（`strict_daily_conflict_dropped_rows` 单独披露），输入行序不影响特征与资格；迟于 as-of 的行剔除；窗口未收在 as-of 整体不可用（fail-closed，as-of 会话日自身冲突/畸形同样不可用）。日线读取把 DB 命中阈值提高到 `min_records=61`（特征需要 SMA60 / 60 日涨幅）：真实 SQLite 只刷新了短窗口时经现有 fetcher 补齐完整历史，真实较短的 provider 响应（IPO 等）仍按既有资格规则如实分级。实际消费的特征随运行持久化（快照载荷 `daily` 段），重启复算经存储特征零出站重放；日线特征缺失的候选在日线过滤上 fail-closed 并披露。RSI 沿用旧 pinned 简单均值口径：零损失窗口返回 neutral（不归一化为 100）——该约定影响资格边界（全涨窗口的恰 60 分候选），不是纯评分细节。

更多用法见 [内置选股](builtin-screening.md)。
