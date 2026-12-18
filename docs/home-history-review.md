# 首页历史回看：稳定身份、上海归档日与快照分页

Issue #176（移植上游 ZhuLinsen PR 2568 / 2821 / 2725 的行为语义）。本文描述普通个股报告在首页的跨股票按日回看契约：报告身份永不复用、上海归档日与时区溯源、首页快照分页与旧调用方兼容。

## 稳定报告身份

- `analysis_history` 主键由 `save_analysis_history` 在同一写入事务（SQLite `BEGIN IMMEDIATE` 写锁内）显式分配：取「高水位表 `analysis_history_id_seq` 与现存 `MAX(id)` 的较大者 + 1」，报告行与高水位同事务落库，编号单调、永不回收。
- 全新库经 `create_all` 建高水位表；升级库由启动迁移补齐（见下）。**任何删除（含最高 ID）不会回退水位**：删除最高报告后再生成新报告，新报告使用全新编号，旧数字链接持续 404，不会静默打开新报告。
- 启动种子：`DatabaseManager` 初始化完成时把现存 `MAX(id)` 固化为高水位种子行（`_seed_analysis_history_id_seq`）。这保证升级库在承接第一次删除之前水位已固化——否则「补建空表 → 删最高 → 首次写入」会按 `max(rowid)+1` 复用刚删除的编号。
- 数字 ID 详情读取保持 #175 契约：`GET /api/v1/history/{record_id}` 数字值严格按主键解析，删除/不存在返回 404；非数字值保留 legacy query_id 入口。存量已错误复用的历史编号无法追溯修复（迁移前已删除且无记录的编号无法证明归属）。

## 上海归档日与时区溯源

新报告写入时取**同一真实瞬时**派生三个时间字段（`save_analysis_history` 内一次 `now`）：

| 字段 | 口径 | 用途 |
| --- | --- | --- |
| `created_at` | naive 宿主本地墙钟（既有契约，不变） | 全站旧展示/排序口径 |
| `created_at_utc` | UTC naive（新增列，时区可证锚点） | 时区溯源；由 naive `created_at` 可反推原始偏移 |
| `report_day` | `Asia/Shanghai` 日历日（新增 DATE 列，SQL 可筛） | 首页按日回看的归档口径 |

- 上海日界换算经宿主时区还原真实瞬时再转上海（`datetime.now()` → `astimezone(Asia/Shanghai)`），因此同一 UTC 瞬时在 上海宿主 / 洛杉矶宿主 归入同一 `report_day`（例如 `15:59:59Z → 12-15`、`16:00:00Z → 12-16`，与宿主无关）。
- **旧记录兼容（null 处理选择）**：存量 naive 记录 `created_at_utc` / `report_day` 均为 NULL，启动迁移**不做任何按迁移主机时区的日期回填**。旧记录参与日筛时回退其原 naive `date(created_at)`（写入宿主的原始日历日，迁移后仍按存储值匹配、不再改变）；列表项 `report_day`/`created_at_utc` 为 null，前端按原 naive 日期展示并标注「时区未知」。
- 列表项 `created_at_utc` 附加暴露（新增字段，旧调用方可忽略）：带锚点的新记录卡片时间按 `Asia/Shanghai` 渲染，时区标注按 UI 语言本地化（中文「上海」/英文 "Shanghai"，不在公共格式化器硬编码），与按日筛选口径一致、不受浏览器本地时区影响；旧记录保持原 naive 日期 + 「时区未知」标注。
- 升级库补列：`_ensure_analysis_history_time_identity_columns` 幂等 `ALTER TABLE` 加 `created_at_utc DATETIME` / `report_day DATE` 并 best-effort 建 `ix_analysis_history_report_day`；新装库走 `create_all`。

## 列表 API（GET /api/v1/history）

既有参数与契约全部保持：`stock_code` / `report_type` / `start_date` / `end_date` / `page` / `limit`（旧偏移分页，宽松日期解析）。新增可选参数仅服务首页：

| 参数 | 说明 |
| --- | --- |
| `normal_only=true` | 仅普通个股报告：`report_type IN (simple, full, brief, detailed)`（`detailed` 为旧版完整报告存量值）；大盘复盘与专项不返回 |
| `report_day=YYYY-MM-DD` | 按 `report_day` 筛选（旧记录回退原 naive 日期）；**形状（`^\d{4}-\d{2}-\d{2}$`）与日历双重校验，非法（含 `2026-1-2`、空白、数字时间戳串、`2026-13-01`）返回 422**（R1；旧 `start_date`/`end_date` 保持宽松解析不变） |
| `cursor` | 快照续页游标（不透明 token）；给定时忽略 `page` 走 keyset 续页。**无游标时 `page` 偏移照常生效**（`?normal_only=true&page=2` 返回第二页，R2 明确化） |

响应新增字段（旧调用方可忽略）：快照机制仅作用于 `normal_only`（首页）路径——`watermark`（快照主键上界）、`next_cursor`（续页游标；服务端多取一条精确判定链耗尽，耗尽为 null）、`snapshot_expired`；旧偏移调用方这些字段为 null，且不做水位查询、不产游标（R1 收敛）。`items[].report_day`/`items[].created_at_utc` 两种路径都返回（旧记录为 null）。

排序（R1 收敛）：首页快照路径使用单一精确时间键——`COALESCE(created_at_utc, created_at)` 归一为固定微秒整型（SQL 与游标投影/比较完全同式），已知 UTC 记录按真实瞬时排序、与写入宿主墙钟及 DST 回退无关；旧记录原值参与排序、时区来源未知（不引入分层）。同键并列由单调 id 决胜（id 即写入时序）。微秒归一使升级库秒精度/部分小数（`.10`/`.01`）文本与全微秒文本在整型域比较，Python datetime 绑定补小数位不再产生幽灵游标，同秒逆插入按真实瞬时排序。旧偏移分页、个股栏与其他内部调用方保持原生 `created_at DESC, id DESC` 排序不变。

## 首页快照分页

- 第一页（无 `cursor`）：服务端计算快照水位 = 筛选命中的 `MAX(id)`，响应携带 `watermark` 与 `next_cursor`。
- 续页：客户端只回传 `next_cursor`（**自包含**：游标内嵌权威水位、微秒整型排序键+id、筛选指纹、签发时刻，v2 结构）。服务端以游标内嵌水位为准，客户端无法覆写——翻页期间的新写入（含 id 更大的回填行）不混入未完成的页链；已消费的边界行被删除后，游标凭边界值本身续页，不重复、不漏读；known→旧档续页按同一整型键继续推进到底。游标字段做结构与取值校验（畸形 → 400），这是客户端分页协议校验，不含签名/鉴权设施。
- 失效（正常生命周期，HTTP 200）：`snapshot_expired=true`、`items=[]`、`watermark=null`、`next_cursor=null`。触发条件：游标超过有效期（`SNAPSHOT_CURSOR_TTL_SECONDS`，30 分钟，自首快照签发起算）或筛选指纹与游标不匹配（跨筛选混页）。客户端应丢弃旧快照重开第一页；失效反馈保持可见（前端提示「快照已过期并刷新」），直到下一次显式筛选变更/对账才复位。
- 畸形游标（服务端从未发出过的 token）：HTTP 400 `invalid_request`，不静默当第一页。首页路径的存储读失败返回 500 且公共错误体为固定中性文案（不外发 SQLite 异常串/SQL/绑定参数，诊断细节只进服务端日志；R2），与真实空列表可区分；旧偏移路径保持既有 200 空列表降级契约（R1）。
- 前端（`stockPoolStore`）：首页列表固定 `normal_only`，不再有 30 天窗口；例行静默刷新（30 秒定时 / 任务完成 / 恢复可见）在用户实际翻页（`currentPage > 1`）或首个续页在途时跳过列表更新，避免把新快照混入旧页链或作废在途下一页；仅停第一页时整页替换照常进行（新报告可见、已删行消失）。删除等显式对账即使链进行中也重开第一页。大盘复盘列表、个股趋势列表与专项页面继续走旧 `page/limit` 偏移契约。快照过期的「已自动刷新」成功反馈只在重开第一页**成功**后出现；重开失败走既有 error 态（页链已断开，定时刷新可重试），不虚报成功（R1）。

## 首页 URL 与深链

- `/?report=<稳定数字ID>`：打开指定报告；已删除/不存在的 ID 显示明确错误，初始列表的自动选首项不遮盖该错误。
- `/?date=YYYY-MM-DD`：按日筛选（与 `report_day` 参数同口径）。URL 是日筛的唯一入口：每次挂载以合法 `?date=` 为准，无参数即清除全局 store 中残留的筛选（路由跳转后重进首页不继承旧筛选）。清理筛选即移除该参数并重开第一页。
- 点击报告 / 修改筛选以 `history.replaceState` 同步 URL；URL 只承载稳定报告标识与日期筛选。地址始终描述当前可见报告（单一来源跟随 `selectedReport`）：批量删除后自动顺延、趋势抽屉选择等合法切换都会同步地址；深链 404（无可见报告）不改写地址，保持可复制的明确不可用状态。带直连目标的入口（`?report=N`）先清掉不匹配的全局残留选择，入口携带的旧选择不推进地址（R2），因此详情解析期间与 404 后地址都保持直连目标。异步决议（如按股票删除在途期间用户又改了日筛）发出的 report-only URL 补丁并入最新活跃路由（实时读取当前地址合成参数，不把用户新改的参数打回旧值；R2）。个股栏按股票删除与批量删除两个入口都在**决议时刻**读取当前可见报告（R2），在途删除期间用户切换的新报告不被误清；存在已准入但详情在途的用户选择时，删除顺延让位（不再发起第二次详情请求）；被删股票/记录正是可见报告时清空选择与地址。SPA 内路由往返（如去缠论再 Back）回到已删除深链时，同一次详情 404 会清掉全局残留的旧正文（旧请求失败与更新选择互不干扰）。大盘、单股趋势、深研与各专项固定版本入口的链接规则不变。

## 验证入口

- 单测：`python -m pytest tests/test_history_home_stability.py tests/test_analysis_history.py`（身份稳定 / 上海日界跨宿主 / 同刻与同秒异微秒排序 / 日筛回退 / 快照水位与自包含游标 / 旧分数精度页链 / 过期与漂移 / 422 边界 / 失败可区分 / 旧契约）。
- 根验收回放（协调者夹具）：`replay-176-identity.py --assert-candidate`、`replay-176-concurrent-identity.py --assert-candidate`、`replay-176-day.py`（上海/洛杉矶宿主各一次）。
