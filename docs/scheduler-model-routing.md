# API 与 Scheduler 分别使用模型

适用于 API 与 Scheduler 独立进程部署。两者共用业务 `.env`，API 沿用
`LITELLM_CONFIG` / `LLM_CHANNELS` / legacy 模型配置，Scheduler 可单独指定模型 YAML。
本机 API 可保留 GLM 等开发配置，线上 API 可继续使用 MiniMax。

启用双轨专用 `DEEP_RESEARCH_LITELLM_CONFIG` 时也须分别启动 API 与 Scheduler。同进程启动会被拒绝，防止调度重载清空 API 的专用部署。调度进程不加载该部署。

## 配置

在项目根目录私有 `.env`（或当前 `ENV_FILE`）中新增：

```dotenv
LLM_KIMI_API_KEY=填写Kimi_Code控制台创建的套餐Key
SCHEDULER_LITELLM_CONFIG=docs/examples/litellm_kimi_code.example.yaml
```

旧模板中的 `allowed_openai_params: ["reasoning_effort"]` 可以保留。新模板直接设置 `reasoning_effort`。若自定义白名单排除了该字段，删除白名单会改变请求。

密钥不进入 YAML。示例 YAML 使用 `https://api.kimi.com/coding/v1`、
模型 ID `k3.1-pro` 和 `low` 推理强度。K3.1 Pro 只支持 `low`、`high`、`max`；
Kimi 将第三方请求的 `medium` 映射为 `high`。按账号地域和模型权益修改 YAML；
海外入口为 `https://api.kimi.ai/coding/v1`。
Kimi Code 套餐 Key 与 Moonshot 开放平台按量计费 Key 不通用。
后台批量调用须符合账号实际开通范围；本次接入的后台调用范围已由项目方确认。
接口、模型及 Key 创建入口见 [Kimi 官方说明](https://www.kimi.com/en/help/kimi-code/membership-guide)。

Scheduler YAML 必须只有一个 deployment，包含非空 `model_name`、
`litellm_params.model`、HTTP(S) `api_base` 和有效密钥引用。
该 deployment 同时用于 Scheduler 的普通分析和 Agent，常规备用列表为空。若授权在限额时切换，另设 `SCHEDULER_LLM_QUOTA_FALLBACK_CONFIG` 指向单独的单部署 YAML，见[限额备用模型](llm-native-transport.md#限额备用模型)。
配置文件缺失、为空、多个 deployment、密钥未解析或部署参数不受支持时明确失败，避免退回 API 模型。
未设置 `SCHEDULER_LITELLM_CONFIG` 时保留原有行为。

## 启动与重载

使用现有虚拟环境分别启动，CLI 参数无需新增：

```bash
python main.py --serve-only --host 0.0.0.0 --port 8000
python main.py --schedule --no-run-immediately
```

实际部署可继续通过现有 nohup 或进程管理入口运行这两条命令。
启用专用模型时拒绝同时在一个进程中启动 Web 与 Scheduler，避免一个进程内的全局模型混用。
`--serve-only` 进程不启用 Scheduler 专用模型，即使共享配置设置了 `SCHEDULE_ENABLED=true`。

Scheduler 启动及每次任务执行前都加载专用配置，业务 `.env` 的重载继续生效。
启动日志显示 `Scheduler LLM: model=..., source=litellm_config`，不输出 Key。
修改模型、地址、Key 后重启实际 Scheduler 进程，以重建已缓存的客户端；
Web 设置页的普通模型设置只管理 API 模型，不管理 Scheduler YAML。
两侧的模型并发额度仍分别在各自进程内计算。

分流按执行进程决定：定时自动触发使用 Scheduler 模型；页面/API 手动触发
`/api/v1/schedule/trigger` 当前在 API 进程执行，因此使用 API 模型——触发
直接使用请求时的 API 角色配置，不读取 `SCHEDULER_LITELLM_CONFIG`，也不
重载 API 进程全局（Web 设置页保存已负责 API 配置重载；本次执行内重读
最新持久化自选）。任务锁保持到任务日志终态落库后释放；队列状态与任务
日志一致：成功必须落库真实报告，无结果、无任何股票报告或执行失败一律
记失败。手动大盘复盘共用同一 API 角色全局，同样不读取专用配置。手动大盘复盘将已保存的结果返回任务队列，手动和定时大盘任务在历史保存失败时记为失败，保留原通知流程。独立定时自选批次也按股票代码与查询 ID 复核历史，至少能回读一份报告才记成功。
搜索服务、Choice、iFinD、任务时间、通知和报告规则沿用各自现有配置。

## 验证与回滚

本地确定性检查使用模拟供应商和虚拟 Key，不调用付费接口：

```bash
python -m pytest tests/test_scheduler_llm_routing.py -q
```

检查独立进程请求去向、任务重载、模型拒绝时不跨渠道回退、无效专用配置明确失败，
以及未启用专用模型时的兼容行为。同一测试还包含两条真实批次案例：API 手动触发
经真实任务队列完成普通自选分析（核对队列终态与任务日志一致、history 与用量归属），
Scheduler 真实注册回调执行普通自选批次（核对任务前重载后的端点、
`reasoning_effort=low` 与用量）。真实验收分别从 API 与 Scheduler 执行一项业务任务，
核对日志中的模型及供应商控制台用量；接口路由成功本身不替代套餐用量核对。

已有模型诊断入口也可单独验证 Scheduler，以下命令会实际请求模型，
只输出模型、结束原因等脱敏元数据，不执行请求中的工具：

```bash
python scripts/probe_agent_model.py request.json --scheduler --timeout 120
```

`request.json` 沿用该脚本原有的 `messages` / `tools` JSON 格式；不加
`--scheduler` 则验证普通 API 模型配置。它验证模型链路，不替代完整业务报告验收。

关闭限额备用时清空 `SCHEDULER_LLM_QUOTA_FALLBACK_CONFIG`。回滚独立主模型时删除或清空 `SCHEDULER_LITELLM_CONFIG`，重启 Scheduler，恢复共用全局模型配置。
API 配置无需调整；无需修改数据库或报告历史。
