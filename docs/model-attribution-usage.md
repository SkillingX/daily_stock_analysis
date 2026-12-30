# 模型尝试计量链与用量归集（issue #55 阶段一）

本文定义深度投研报告中模型调用的归因、用量记录与完整性语义。实施背景见 [GitHub Issue #53](https://github.com/SkillingX/daily_stock_analysis/issues/53) 与施工票 #55；本文描述已落地行为。

## 范围

- 覆盖现有深研报告入口（双轨引擎）内的全部模型出站：研究员探索循环、维度叙述、六维补充评分、终读结论与经理成文。
- 不改变分析轮数、报告准入、兼容恢复与备用模型触发策略、超时与并发配置；本链路只做如实计量。

## 模型尝试账本（ModelAttempt）

每次真实准入尝试（`src/llm/concurrency.py` 的 `limited_completion`）在当前 `ResearchRun` 上记录一条 `ModelAttempt`（`src/llm/attempt.py`）。尝试在进入传输时即入账本（状态 `in_flight`，出站尚无证据），响应或失败在**同一对象**上覆盖更新，因此取消时的 partial_ready 快照已经可见在途尝试，而不会被"尚未返回"误记为成功。`outbound` 只由传输层证据置位：本地校验失败（请求从未交给传输层）保持 `False`，实际出站数不虚增。

| 字段 | 语义 |
| --- | --- |
| `attempt_id` / `run_id` | 尝试与所属研究运行 |
| `entry` / `purpose` | 业务入口与目的（见下表） |
| `dim` | 归因维度（来自 `research_dimension`） |
| `target_model` | 调用方配置的目标模型 |
| `wire_model` | 实际出站模型；来源与优先级见下节「wire_model 归因」。未选择部署时为 `None`（未知），不伪造、不用配置 `target_model` 补造 |
| `outbound` | HTTPX 记录到请求头写完时置位。在途快照可见。排队、准入、连接建立和本地校验都不能证明已经出站 |
| `transport_observed` | 同上传输证据口径；不由异常类名推断 |
| `status` | 终态（见下表） |
| `usage_presence` | `provided` / `absent` / `unset`：归一化前的供应商 usage 存在性 |
| `usage_provided` | 供应商真实提供的 usage 键（白名单过滤）；缺失键保持缺失 |
| `usage_record_id` | `llm_usage` 审计行 ID（该尝试 usage 已持久化时）；不伪造 |
| `queue_seconds` / `exec_seconds` | 出站前等待 / 出站后执行耗时 |
| `finish_reason` | 供应商返回的完成原因 |

业务入口（`entry`）：

| entry | 调用点 |
| --- | --- |
| `agent` | 研究员 ReAct 循环（`run_agent_loop`） |
| `narrate` | 维度叙述单轮调用 |
| `scoring` | 六维补充评分 |
| `final_conclusion` | 终读结论 |
| `manager_writeup` | 经理终稿三波 |

终态分类：

| status | 含义 | 出站 |
| --- | --- | --- |
| `in_flight` | 已进入传输，响应未返回（快照中间态，不是成功） | 尝试中 |
| `ok` | 供应商正常返回 | 是 |
| `truncated` | 返回但 `finish_reason` 为 `length`/`content_filter` | 是 |
| `parse_error` | 返回后解析失败（`_parse_litellm_response` 抛错） | 是 |
| `timeout` | 实际请求/读取超时 | 见 `outbound` |
| `rejected` | 供应商拒绝（限流/鉴权/权限） | 是 |
| `provider_error` | 其他供应商或传输错误。若在本地校验阶段失败则未出站 | 见 `outbound` |
| `cancelled_in_flight` | 已出站后运行被取消，响应仍返回并保留 usage | 是 |
| `queue_timeout` | 等待名额超时，从未出站 | 否 |
| `stopped_pre_outbound` | 出站前因取消或预算终止 | 否 |

参数恢复重试与备用模型 fallback 各自成独立尝试，额外请求不藏在一次逻辑调用内。

### wire_model 归因来源与优先级

`target_model` 是配置的别名。`wire_model` 取获准部署的实际请求模型，在发送前写入，响应中的别名不会覆盖。连接失败时也可能已经选好模型，因此统计物理请求必须同时核对 `outbound`。

## usage 存在性取证（确认零 vs 缺失）

在上游标准化前读取同一个 JSON 或 SSE 事件，顶层 `usage` 优先，`choices[0].usage` 兜底。失败请求同样提取错误响应体中的用量。只持久化白名单计数字段，不保存完整响应。流终结时采纳最后一次观测，早关和中断时保留已报值。

- 实报全零记 `provided`，各字段为零。缺失字段不补零。
- 完整响应未报告用量记 `absent`。没有可靠观测的路径可以保留 `unset`。
- 输入与输出都已知时可推算合计。实际报告了哪些字段以 `usage_provided` 为准。

## 完整性语义

`summarize_attempts`（报告归集）：

- `known.input_tokens/output_tokens/total_tokens` 合计归一化后已知的字段（`normalize_litellm_usage` 的 `normalized_*`，`None` 即未知）。
- `unknown_fields.*` 计数未知字段；`completeness` 按逐字段判定：`complete`（三个核心字段全部已知）/ `partial`（至少一个字段确认且至少一个未知）/ `unknown`（无任何确认 usage）/ `no_outbound`。
- 部分字段 usage（如仅 `prompt_tokens`）是 `partial`；缺可选 reasoning/cache 明细不把已知输入/输出/总量降为未知；推理与缓存明细是输入/输出的组成部分，不重复叠加进总量。
- 旧数值接口兼容：`DualTrackResult.total_tokens` 与报告元数据 `total_tokens` 列保持"已知合计"语义；完整性通过追加的 `model_usage` 字段表达。

## 逐次审计与账本的关系（不双计）

- `llm_usage` 表的持久化点移入传输层尝试生命周期（`limited_completion` 内）：每次物理尝试（含参数恢复与备用模型的每次、解析失败/截断/传输异常但供应商已返回 usage 的失败）恰好写一行（`call_type=entry`），模型名沿用请求模型名与历史行一致，usage 先经既有归一化器（供应商缺失字段保持 NULL）。同一尝试的 `usage_record_id` 幂等一次；深研出站前终止或无 usage 不写行、不伪造行 ID，也不会把上一个成功尝试的 usage 重绑到新尝试。无 entry 的调用点（问股等）保持原状。
- `record_llm_usage` / `persist_llm_usage` 返回已提交行 ID；attempt 账本记录 `usage_record_id`，报告 sidecar 通过行 ID 与既有逐次表精确对账，不扩表、不回填、不双账本。写入失败不返回伪造 ID。个股分析和大盘复盘按原入口规则另记已出站但用量未知的审计行。
- 出站前终止（等待超时/取消/预算）不写审计行，不伪装真实调用。

## 流式与结构化解析的终态

- 收到流对象后仍处于 `in_flight`。自然耗尽时先核对取消，再核对截断和终结证据。缺终结帧、`length`、`content_filter` 或提前关闭不能记为成功。即使已见 `[DONE]`，Agent 仍需检查供应商结束原因与工具参数。
- 交付正文或工具片段后中断不重放。关闭失败也要释放并发名额。回环入口见[传输与记账](llm-native-transport.md#传输与记账)。
- 业务层结构化解析失败（研究员 JSON 提取、六维补充评分、经理终稿三波）归因到刚返回的同一尝试（`parse_error`），截断与取消终态优先级不被覆盖，已返回 usage 不丢。

## 报告产物、取消时序与读取归属

- 生成完成（含中断冻结）后，`{report_id}_dims.json` 追加 `model_usage`（`attempts` 为计数、`attempt_records` 为逐次明细，含 `origin_run_id`/`origin_report_id` 与 `usage_record_id`），SSE `done` 事件同步透传。
- 取消时序：渲染时刻的快照（`partial_ready` 前的 service 落盘）保留在途尝试的 `in_flight`/未知语义；**清理完成后**（`ResearchRun` finalized 且全部在途 future 返回，API `clean()` 内、终态事件发出与同股票去重释放之前）刷新：重算账本 → 重写 `_dims.json` 的 `model_usage` → 按 `report_id` 单列更新 DB `total_tokens` → 同步日缓存 payload → 更新同一 done 事件的 `model_usage`。正常完成路径该刷新幂等。
- 日缓存命中与历史读取引用原生成运行的 `model_usage`（`origin_run_id`），本次读取不新增模型出站、不复制用量记录；缓存命中路径（`cache_hit=True`）与 `origin_run_id` 非本次运行的终态不触发回写，调用者复用旧 run_id 也不会把旧报告用量重算归零。
- 历史报告缺少 `model_usage`（#55 之前生成）时按缺失读取，不回填虚构用量。

## 用量页口径

`TokenUsagePage` 展示的是**已确认的供应商用量**：仅 `llm_usage` 入表记录计入（供应商未返回 usage 的尝试不入表，空记录不代表零消耗或零调用）。行级追加 `completeness` 与 `unknown_fields`：供应商未提供的字段显示"未知"而非 0；`persist_llm_usage` 不再把 `normalized_*` 的 `None` 回填为 legacy 数值 0，部分字段未知在 API/页面可见。旧数值字段与旧客户端兼容。

## 基线与对照入口

[工作流基线](llm-native-transport.md#离线预检与工作流基线)在本地回环供应商和冻结样本上运行当前源码树的编排，输出版本、事实身份、规则输入、模型/推理强度、维度选择、缓存条件、逐次尝试、重复查询与模型占用；产物默认写 `.claude/reviews/stage1-baseline/`（非入库证据）。本地回环仅作计量 dry-run；真实质量与性能对照由维护者在同模型/推理强度/证据/缓存/并发条件下交错旧新各三次执行。

## #161 离线单轮与共享流式预检（2026-12-16）

issue #161 的可复跑离线验收记录，只验收该子票。本节新增的顶层验收变体只有两个（下表前两行，`tests/test_report_usage_attribution.py` 内，均走 `/generate/stream` 正常入口）；其余列为补充证据，各自入口不同，并非都经这一个端点。所有场景替换外部服务响应（本地回环模型服务 + 既有合成 Choice SDK 夹具），覆盖真实编排、准入、SDK 流式传输、解析、采纳、SQLite 审计、sidecar、保存与历史读；阶段 0 共享上下文为测试注入的冻结资料，不验证数据装配本身；冻结的成功夹具只证明结构化文本的真实采纳链路，不证明财务数字准确性。不发真实付费调用。

可复跑命令（干净 checkout，无需真实网络与凭据；六文件合计 70 用例，2026-12-16 观测全过）：

```bash
ENV_FILE=/dev/null python -m pytest tests/test_report_usage_attribution.py tests/test_model_concurrency.py tests/test_agent_stream_lifecycle.py tests/test_deep_research_lifecycle.py tests/test_single_pass_pilots.py tests/test_issue66_manager_evidence.py -q
```

| 层级 | 用例/文件 | 入口 | 证明 |
| --- | --- | --- | --- |
| 顶层新增·充分资料 | `test_report_usage_attribution.py::test_pilot_single_pass_success_sends_one_streamed_request_per_dim_and_saves_adopted_report` | `/generate/stream` | 技术面深度分析/资金面深度分析各恰好一次流式出站；服务端逐请求任务标记记录（未识别请求不归入两维）与同 run 产品账本对账；两维采纳进 `{report_id}_dims.json`、`/reports/{id}` 与 Markdown |
| 顶层新增·无合格资料 | `test_report_usage_attribution.py::test_pilot_missing_qualified_material_never_dispatches_models_and_saves_honest_gaps` | `/generate/stream` | 技术行情/日线与资金交易日历窗口返回值整体不可达；服务端 HTTP 请求为零、账本出站为零（`outbound == 0`、`completeness == "no_outbound"`），两维保留真实缺口 |
| 补充证据（既有，未改断言） | `test_model_http_reject_keeps_prepared_facts_in_saved_report` | 同一 `/generate/stream` | HTTP 429 拒绝后阶段 0 事实保留、报告诚实 partial |
| 补充证据（既有） | `tests/test_agent_stream_lifecycle.py` | 适配器层（非报告端点） | 流式首块/正文聚合、尾部用量、失败/取消清理、后续请求继续 |
| 补充证据（既有） | `tests/test_deep_research_lifecycle.py` | 同一 `/generate/stream` + `/runs/{run_id}/cancel` | 真实取消等待清理、断连续跑、同股票去重、queued 请求未派发 |
| 补充证据（既有） | `tests/test_single_pass_pilots.py` | 研究员单元级 | 单轮门控、部分资料、事实保留 |
| 补充证据（既有） | `tests/test_issue66_manager_evidence.py` | 报告呈现（模型适配器为替身，无实际传输） | 最终 Markdown/PDF 保留技术资金正确内容；传输证据以上各行单列 |

### 本机离线观测记录（2026-12-16，PR #162 树）

两个顶层 pilot 用例经 JUnit `record_property` 输出轻量验收证据，可复跑并自动采集（`-o junit_family=xunit1` 落 JUnit XML，逐属性读回）：

```bash
ENV_FILE=/dev/null python -m pytest tests/test_report_usage_attribution.py \
  -k "pilot_single_pass_success or pilot_missing_qualified_material" \
  -o junit_family=xunit1 --junitxml=evidence.xml -q
```

版本身份（精确 rev-parse，分别记录不混用）：

| 版本 | rev-parse | 说明 |
| --- | --- | --- |
| 精确 dev 基线（回归确认树） | `db8573ddb24429ccbfee2f13226cde4e082fef90` | 独立审查者在其 git archive 生产树上确认 #160 晚到报价违例（生产字节相同） |
| 本节观测运行的生产源码 revision | `9ec56878ec47b3e1c7944071017037be97b765fb`（base `d50ea1825a0a164339addb69b440fe58aa880342` + #159 返修） | 生产源码即此 revision；`_record_pilot_evidence` 采集代码在本次交付的 PR 工作树夹具中（严格 9ec 提交内不含），复跑须使用本 PR 交付的测试树 |
| 旧对照 | `ae820e012951a20e1bdc803f98434b89d9ae04cf` | 该树尚无 `src/llm/attempt.py`，同条件比较需独立验证测量方式与源码内容身份（与 db8573dd 为不同历史点，不混用） |

单轮观测值（`record_property` 逐项；排队/占用为产品账本合计口径，报告墙钟为 HTTP 入口至响应完成的同一单调时钟，`first_visible_delta_seconds` 如实 unknown——首块时延只能在同一 SDK/适配器边界同钟两点观测，报告页时间不替代）：

| 场景 | outbound | 排队(s) | 模型占用(s) | 报告墙钟(s) | usage 完整性 | 首块 |
| --- | --- | --- | --- | --- | --- | --- |
| 充分资料（技术/资金各一次） | 2 | 0.0 | 1.715 | 0.9988 | complete | unknown |
| 缺资料（零外发） | 0 | 0 | 0 | 0.1114 | no_outbound | unknown |
| 充分资料·pre-fix d50 对照（`pilot-probe-initial.log`，一次观测） | 2 | 0.0 | 2.125 | 1.3197 | complete | unknown |
| 缺资料·pre-fix d50 对照（同上） | 0 | 0 | 0 | 0.1141 | no_outbound | unknown |

两轮观测都是单次样本（非分组样本/中位），且并行调用的合计模型占用与报告墙钟本属不同指标——只如实记录，不据此宣称性能损失或收益。

历史基线缺失披露（不宣称旧基线可用、不宣称真实 A5/A6 已完成；上表 pre-fix 对照是 d50 单次观察的真实遥测值，不是同条件历史 A5 基线）：`scripts/model_workflow_baseline.py` 的 `--label old/new` 只影响报告标签，**不会自行切换源码树**——协调者在完整 `d50ea1825a0a164339addb69b440fe58aa880342` 树上分别运行 `--label old` 与 `--label new --samples sufficient --runs 1 --provider fixture`，两者都复现同一确定性失败（`frozen_fundamental` 旧签名不接受现行 `include_sector_flows`，事实采纳 guard 随之拒绝基本面缺项），因此把该旧标签命令称为「可用旧基线」不成立。可复跑的 dry-run 失败见证（固定 `d50ea1825a0a164339addb69b440fe58aa880342` 树 + 显式 `--provider fixture`，零真实出站；预期以该确定性失败收场；精确 dev `db8573dd` 是 #160 取消 baseline 的独立重放证据，与本脚本测试无关）：

```bash
ENV_FILE=/dev/null python scripts/model_workflow_baseline.py --label old --runs 1 --provider fixture
```

### A5/A6 授权执行清单（真实付费对照，保持原判）

权威来源：[#53](https://github.com/SkillingX/daily_stock_analysis/issues/53)、[#56](https://github.com/SkillingX/daily_stock_analysis/issues/56)、[#57](https://github.com/SkillingX/daily_stock_analysis/issues/57)、[#161](https://github.com/SkillingX/daily_stock_analysis/issues/161)。阶段边界与完整规格以原 issue 为准，本节只给可执行步骤；须待维护者确认模型/接口/推理强度/样本/额度后执行，本节离线证据不替代、不改变其准入。

A5 旧新交错对照（每轮按下方模板记一行）：

1. 冻结样本三类各备齐：资料充分 / 关键资料缺失 / 新闻与治理证据矛盾（#55 冻结口径；冷/热取数分开，冻结输入与真实在线证据分开）。
2. 每类旧实现与新实现交错执行各 ≥3 次；单轮对照固定同种传输，流式对照固定相同研究逻辑；其他维度/研究员配置保持不变。
3. 每次记录身份字段：代码 revision、模型与接口、推理强度、缓存模式、预算/超时、并发、股票、时间、单位口径、所选维度。
4. 判据：两个试点请求数应比旧基线减少（原本已是一轮的样本保持一轮）且合计模型占用中位数不高于基线，质量门槛全部通过；证据不足或供应商波动如实标注不足，单有请求减少不得宣称整体提速。
5. 计量四项：排队等待（`model_wait_seconds`）、首个非空可见正文块、模型执行（`model_exec_seconds`）、报告墙钟（API 接收至 `done`）。首块等待只在受权且可观测时，于**同一 SDK/适配器边界、同一时钟**分别记录「模型派发」与「首个非空可见内容增量」两点后相减得到；公开账本只暴露 queue/exec，内部 `started_at` 是单调时钟，报告页/SSE 不逐模型发增量——页面/SSE 墙钟只作报告级时延，不得与账本出站起点相减。两个观测点任一不可观测时该格如实记未知而非零。既有首块协议证明见 `tests/test_model_attempt_ledger.py`：流式尝试在输出消费完成前保持 `in_flight`、显式提前 close 记 `truncated` 不记 ok（`test_explicit_early_close_is_truncated_not_ok`、`test_stream_success_releases_permit_and_records_usage_unknown`），首块不冒充终态。
6. usage 逐次与合计一致：known / unknown / partial / 确认零分别记录（既有分类回归同在 `tests/test_model_attempt_ledger.py`：`test_absent_usage_stays_unknown_vs_confirmed_zero`、`test_confirmed_zero_plus_absent_usage_is_partial`、`test_partial_usage_fields_are_partial_not_complete`、`test_confirmed_zero_usage_writes_audit_row`）；恢复与失败独立归属，不漏计、不双计。质量门槛按同一核对口径执行：采纳事实的来源、实际日期（观测时点/财期）与单位逐项可溯，真实缺口如实填入备注列，规则侧结论与模型正文一致才计通过。

A6 完整报告（授权后一次）：

- 原 19 项完整质量验证：生成、页面、历史、维度数据、Markdown/PDF 有效内容与状态一致；逐项解释真实缺口，区分目标价实际无覆盖与模型/代码失败，不凭保存成功或 partial 判全量通过。
- 当前产品默认 18 项的结果单独记录（#64 ownership 退役），阶段门槛不因此调整。

结果行模板（A5 每轮一行；A6 另起表，列改为 19/18 项逐项核对与缺口说明）：

```text
| 样本类 | 旧/新 | revision | 模型/接口 | 推理 | 缓存 | 预算 | 并发 | 股票 | 时间 | 单位口径 | 维度 | 请求数 | 模型占用(s)/中位 | 排队(s) | 首有效块 | 报告墙钟(s) | usage 完整性 | 质量门槛 | 缺口/备注 |
```

历史基线缺失与 `--label` 语义见上「本机离线观测记录」的披露段：baseline 脚本标签不切换源码树，`d50ea1825a0a164339addb69b440fe58aa880342` 全树 dry run 的确定性失败与三版本 rev-parse 都在该段记录，此处不重复展开。

## 回滚

回滚本链路实现改动即可恢复旧行为：runner 恢复自身的逐次持久化点、报告不再携带 `model_usage`、页面恢复纯数值显示。历史报告、`llm_usage` 审计行与 `_dims.json` 均为追加数据，回滚不删除任何用量记录。
