# 贡献指南

感谢你对本项目的关注！欢迎任何形式的贡献。

## 🐛 报告 Bug

1. 先搜索 [Issues](https://github.com/ZhuLinsen/daily_stock_analysis/issues) 确认问题未被报告
2. 使用 Bug Report 模板创建新 Issue
3. 提供详细的复现步骤和环境信息

## 💡 功能建议

1. 先搜索 Issues 确认建议未被提出
2. 使用 Feature Request 模板创建新 Issue
3. 详细描述你的使用场景和期望功能

## 🔧 提交代码

### 开发环境

```bash
# 克隆仓库
git clone https://github.com/ZhuLinsen/daily_stock_analysis.git
cd daily_stock_analysis

# 创建虚拟环境
python -m venv venv
source venv/bin/activate  # Linux/Mac
# venv\Scripts\activate   # Windows

# 安装依赖
pip install -r requirements.txt

# 配置环境变量
cp .env.example .env
```

### 提交流程

1. Fork 本仓库
2. 创建特性分支：`git checkout -b feature/your-feature`
3. 提交改动：`git commit -m 'feat: add some feature'`
4. 推送分支：`git push origin feature/your-feature`
5. 创建 Pull Request

### Commit 规范

使用 [Conventional Commits](https://www.conventionalcommits.org/) 规范：

```
feat: 新功能
fix: Bug 修复
docs: 文档更新
style: 代码格式（不影响功能）
refactor: 重构
perf: 性能优化
test: 测试相关
chore: 构建/工具相关
```

示例：
```
feat: 添加钉钉机器人支持
fix: 修复 429 限流重试逻辑
docs: 更新 README 部署说明
```

### 代码规范

- Python 代码遵循 PEP 8
- 函数和类需要添加 docstring
- 重要逻辑添加注释
- 新功能需要更新相关文档

### CI 自动检查

提交 PR 后，CI 会自动运行以下检查：

| 检查项 | 说明 | 必须通过 |
|--------|------|:--------:|
| backend-gate | 汇总门禁：`backend-gate-deterministic`（py_compile + flake8 严重错误 + 本地核心脚本）与 `backend-tests-shard`（离线 pytest 分四片并行）任一非 success 即失败 | ✅ |
| docker-build | Docker 镜像构建与关键模块导入 smoke（与离线分片并行运行） | ✅ |
| web-gate | 前端变更时执行 `npm run lint` + `npm run build` | ✅（触发时） |
| network-smoke | 定时/手动执行 `pytest -m "network and not non_a_share"` + `scripts/test.sh quick`（非阻断） | ❌（观测项） |

**离线测试分片**：CI 按测试文件把离线 pytest 分成四个并行 job（`scripts/pytest_shards.py` 插件，热点文件用历史耗时权重、其余按用例数估计，新增用例自动参与；文件内用例顺序保持不变）。标记过滤只在 setup.cfg addopts 一处，分片不做额外过滤。每片上传 JUnit 与 `--durations=30` 慢项日志。回滚：revert `ci.yml` 与 `backend-tests-shard.yml` 即恢复单 job 串行 backend-gate；分片插件与测试修复可独立回滚。四片并行后的实际 runner 耗时与排队开销尚未经真实 CI 运行验证。

**本地运行检查：**

```bash
# backend gate（推荐；offline-tests 为本地全量入口，与 CI 分片同一默认过滤）
pip install -r requirements.txt
pip install flake8 pytest
./scripts/ci_gate.sh

# 离线测试（默认门禁：排除 network 与 non_a_share 标记的用例；本仓库当前仅部署 A 股，
# 专属港股/美股/加密货币数据获取测试不进默认集合，opt-in 见 AGENTS.md「后端验证」）
python -m pytest tests

# 单片本地核对（收集层面）：四片 --collect-only 的并集应等于默认收集且无重叠
python -m pytest -p scripts.pytest_shards --dsa-shard 1 --dsa-shards 4 --collect-only -qq

# 前端 gate（如修改了 apps/dsa-web）
cd apps/dsa-web
npm ci
npm run lint
npm run build
```

## 📋 优先贡献方向

查看 [Roadmap](README.md#-roadmap) 了解当前需要的功能：

- 🔔 新通知渠道（钉钉、飞书、Telegram）
- 🤖 新 AI 模型支持（GPT-4、Claude）
- 📊 新数据源接入
- 🐛 Bug 修复和性能优化
- 📖 文档完善和翻译

## ❓ 问题解答

如有任何问题，欢迎：
- 创建 Issue 讨论
- 查看已有 Issue 和 Discussion

再次感谢你的贡献！ 🎉
