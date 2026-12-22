# AlphaSift 旧配置迁移

旧版的 `ALPHASIFT_ENABLED=true` 继续启用策略、选股任务、历史与热点。后端已内置八个策略，不再安装外部 Python 包。自定义外部策略不会自动移植。若依赖此类策略，请在迁移完成前保留上版环境。

- [兼容入口与历史](alphasift-compat.md)
- [内置策略、模型重排和候选写入权限](builtin-screening.md)
- [依赖预检和回滚](llm-native-transport.md)
