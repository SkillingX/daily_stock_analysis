# 小白客户端安装与配置指南

这份文档写给不会代码、只想下载客户端直接用的用户。目标很简单：下载客户端，填一个模型服务密钥（Key），填股票代码，然后生成第一份分析报告。

> 本项目生成的是辅助分析报告，不构成投资建议。真实交易请自行判断风险。

## 先准备

1. Windows 或 macOS 电脑。
2. 一个模型服务密钥（Key），推荐从下面任选一个：
   - [Anspire Open](https://open.anspire.cn/?share_code=QFBC0FYC)：支持全球主流模型，一个 Key 即可开始，第一次配置最省事。
   - [AIHubMix](https://aihubmix.com/?aff=CfMq)：支持全球主流模型，适合想在一个平台切换多种模型的用户。
3. 想分析的股票代码，例如 `600519,hk00700,AAPL`。

## 1. 下载客户端

打开发布页：

<https://github.com/ZhuLinsen/daily_stock_analysis/releases/latest>

在页面下方 `Assets`（附件）里下载：

| 电脑 | 下载哪个 |
| --- | --- |
| Windows | `daily-stock-analysis-windows-installer-<版本号>.exe` |
| Windows 不想安装 | `daily-stock-analysis-windows-noinstall-<版本号>.zip` |
| macOS Apple 芯片 | `daily-stock-analysis-macos-arm64-<版本号>.dmg` |
| macOS Intel 芯片 | `daily-stock-analysis-macos-x64-<版本号>.dmg` |

不用下载 `latest.yml`、`*.blockmap`，它们不是客户端安装包。

不知道 Mac 是哪种芯片：点击左上角苹果图标 -> 关于本机，看到 M1/M2/M3/M4 就选 `arm64`，看到 Intel 就选 `x64`。

## 2. 安装并打开

- Windows 安装包：双击 `.exe`，按提示安装，安装目录用默认位置即可。
- Windows 免安装包：解压 `.zip`，双击 `Daily Stock Analysis.exe`。
- macOS：双击 `.dmg`，把应用拖到 `Applications`。如果提示来自未验证开发者，在系统设置的隐私与安全性里允许打开。

macOS 用户升级前建议先导出一次配置备份：基础配置未完成时可在首页「去配置」进入系统设置导出；已配置的桌面端可直接备份运行时 `.env` 文件（见 `docs/desktop-package.md`）。

## 3. 配置 AI 模型

打开客户端，首次使用时基础配置未完成，首页会出现「基础配置未完成」提示，点击「去配置」进入系统设置（新版导航默认不再显示「设置」入口）：

`系统设置 -> AI 模型`

只选下面一个方案即可。

> 重要：每次改完设置后，都要点击页面上的保存按钮；看到保存成功提示后，再切换页面或回到首页。

### 方案 A：Anspire Open

1. 打开 [Anspire Open](https://open.anspire.cn/?share_code=QFBC0FYC)，注册 / 登录后创建 API Key。
2. 回到客户端，在快速添加渠道里选择 `Anspire Open`。
3. 粘贴 API Key。
4. 模型名选择控制台里已开通的模型；不确定就先选控制台推荐或轻量模型。
5. 点击保存；看到保存成功后，再点击测试连接。

### 方案 B：AIHubMix

1. 打开 [AIHubMix](https://aihubmix.com/?aff=CfMq)，注册 / 登录后创建 API Key。
2. 回到客户端，在快速添加渠道里选择 `AIHubmix（聚合平台）`。
3. 粘贴 API Key。
4. 模型名选择控制台里已开通的模型；不确定就先选控制台推荐模型。
5. 点击保存；看到保存成功后，再点击测试连接。

看到测试成功，就继续下一步。

## 4. 填写自选股

进入：

`系统设置 -> 基础设置`

找到 `自选股列表`，填写：

`600519,hk00700,AAPL`

多个股票用英文逗号隔开。常见写法：

- A 股：`600519`、`300750`、`000001`
- 港股：`hk00700`、`hk09988`
- 美股：`AAPL`、`TSLA`、`NVDA`

填完点击保存，看到保存成功后再回首页。

## 5. 建议配置新闻源

新闻源不是必填，但建议配置。它会影响近期新闻、公告、事件驱动、热点题材和风险提示。

进入：

`系统设置 -> 数据源`

新闻搜索需要单独选择服务商（默认 MiniMax）；已在用智谱的，可复用现有智谱 Key：

1. 默认用 MiniMax：找到 `MiniMax API Keys`，填入 MiniMax Coding Plan 的 Key，保存成功后即可。
2. 已有智谱 Coding Plan：在 `.env` 或部署配置中设置 `CODING_PLAN_SEARCH_PROVIDER=zhipu` 并复用 `LLM_ZHIPU_API_KEY`（此项不从设置页修改），详见[套餐搜索配置](coding-plan-search.md)。

Anspire Open、SerpAPI、Bocha、Brave、SearXNG 等旧搜索渠道已停用，残留配置仅兼容读取，不触发请求。

想先试用也可以跳过新闻源，客户端仍然能生成基础分析。

## 6. 开始分析

回到首页：

1. 输入股票代码，例如 `600519`。
2. 点击分析。
3. 等任务从排队、分析中变成分析完成。
4. 在历史记录里查看报告。

## 常见问题

### 下载页面里文件很多，该下哪个？

普通 Windows 用户下载 `.exe` 安装包。不要下载 `latest.yml` 或 `*.blockmap`。

### API Key 填了还是不能用？

检查这几项：

1. Key 是否复制完整，没有多余空格。
2. 平台账号是否有余额或额度。
3. 当前模型是否已开通。
4. 测试连接里是否提示模型不存在、权限不足或余额不足。

### 配置乱了怎么办？

基础配置未完成时，首页的「去配置」可以进入系统设置，导出配置备份。出问题时可以导入之前的备份；桌面端也可以直接备份/恢复运行时 `.env` 文件（见 `docs/desktop-package.md`）。重新配置时，尽量在一次设置访问里完成 AI 模型、自选股、新闻源这三项。
