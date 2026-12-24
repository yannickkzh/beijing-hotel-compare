# 北京酒店全网比价系统（京住比价）体验诊断与全链路优化方案

> **适用范围**：`beijing-hotel-compare`（FastAPI + SQLite 4,747 家北京酒店基准库 + 携程 / 美团 / 飞猪异步比价引擎 + 原生 HTML/CSS/JS 前端）  
> **建设目标**：对标「识货（Shihuo）」及主流 OTA / 元搜索引擎（去哪儿、携程、Trivago、Google Hotels）的真实上线标准，消除假数据、死链、交互断点与边界异常，完成面向真实用户的全链路可用性升级。

---

## 一、当前 MVP 全链路体验诊断

经逐文件代码审计、接口实测与无头 Chrome 对目标 OTA 落地页的真实连通性验证，现有 MVP 存在以下 5 个核心环节断点：

### 1. 搜索框视觉引导与下拉联想缺失（`app/static/index.html`、`app/main.py`、`app/database.py`）
- **视觉信号缺失**：`#searchInput` 为纯空白输入框，缺少业内通行的左侧放大镜图标与一键清空按钮，首屏「搜索入口」识别度弱。
- **联想直达能力缺失**：后端无 `/api/hotels/suggest` 联想接口，前端也无下拉联想栏（Autocomplete Dropdown），用户无法在输入中途预览候选酒店的商圈、品牌、星级与参考档位，更无法在空白聚焦时查看热门推荐酒店。
- **高频输入竞态与筛选冲突**：`input` 事件直接同步触发 `loadHotels()`，无防抖（Debounce）与 `AbortController` 请求取消机制，快速输入易发生旧请求覆盖新结果；同时，若用户此前选择了某个商圈/品牌/星级筛选条件，再通过搜索框找其他商圈酒店时易因残留筛选被过滤为空。

### 2. 列表筛选、档位语义误导与分页截断（`app/database.py`、`app/main.py`、`app/static/index.html`）
- **「参考档位」与「实时报价」混淆**：`app/database.py` 中的 `_classify_hotel` 基于酒店名称关键词与评分生成静态估值（`est_price`: 240/450/880/2200 与 `price_tier`），但前端直接渲染成绿色标签 `¥300-600`，易让真实用户误以为是已核实的全网实时价格。
- **列表总数失真与无法翻页**：`search_hotels()` 默认 `limit=100`，`GET /api/hotels` 直接返回 `{"total": len(hotels), ...}`，当命中超过 100 家酒店（如全北京 4,747 家或某大商圈/某品牌）时，`total` 被错误截断为 `100`，且无 `offset` 翻页或「加载更多」能力。
- **空态清理不完整**：当搜索或 4 维度筛选命中 0 家酒店时，右侧 `#comparePanel` 仍残留上一次选中的酒店比价结果，造成「左侧无结果、右侧却在比价」的认知割裂。

### 3. 比价假数据与用户信任危机（`app/adapters/mock_ota.py`、`app/models.py`、`app/service.py`）
- **确定性伪造价格**：当前 `app/adapters/mock_ota.py` 使用 `_deterministic_offset(f"ctrip:{hotel.id}:{checkin}", ...)` 与 `star_rating * 180` 为每家酒店、每个平台各编造 2–3 条房型报价（如「携程黑钻专享」「需美团神会员券」「飞猪F4/88VIP」），完全脱离真实平台库存与价格。
- **缺乏价格溯源与状态模型**：`RawRoomQuote` 与 `HotelCompareResponse` 缺少 `source`（数据来源域名）、`fetched_at`（抓取时间戳）、`platform_statuses`（三平台各自抓价状态）、`has_live_quotes` 与 `partial_failure` 字段。一旦真实采集接入后出现单个或全部平台触发反爬风控（403/验证码）、需要登录、超时或满房，现有模型既无法如实表达，也无法在前端透明告知用户。

### 4. 「去预订」预订链接全部为死链 / 占位路径（`beijing_hotels.db`、`app/adapters/mock_ota.py`）
- **占位 ID 污染**：SQLite `hotels` 表中 4,747 家酒店的 `ctrip_id`、`meituan_id`、`fliggy_id` 均为 `ct_1001`、`mt_8801`、`fg_3001` 格式的合成占位符（0 条真实纯数字 OTA ID）。
- **死链与登录墙陷阱**：`mock_ota.py` 直接拼接 `https://hotels.ctrip.com/hotels/ct_1001.html`、`https://hotel.meituan.com/mt_8801/`、`https://hotel.fliggy.com/hotel_detail2.htm?shid=fg_3001`，点击后全为 404 或错误页。且经真实无头 Chrome 实测，携程 PC 列表页（`hotels.ctrip.com/hotels/list`）、美团 H5 列表页（`i.meituan.com/awp/h5/hotel/list/list.html`）与飞猪旧版列表（`hotel.fliggy.com/hotel_list3.htm`）在未登录浏览器中均会触发强登录墙重定向（`passport`/`账号登录`/`login.taobao.com`），普通游客无法直接核价下单。

### 5. 异常兜底、日期安全、XSS 风险与移动端适配缺失（`app/main.py`、`app/service.py`、`app/static/index.html`）
- **硬编码日期与 500 崩溃**：前后端均硬编码默认日期 `"2026-12-25"` / `"2026-12-26"`，未按北京时间（`UTC+8`）动态初始化；且后端 `_calc_nights` 未校验日期格式与先后顺序，传入非法日期或 `checkout <= checkin` 时会触发未捕获 `ValueError` 返回 HTTP 500。
- **并发无超时与无边界缓存**：`asyncio.gather` 未使用 `return_exceptions=True` 也未设置单平台超时，任一适配器异常或卡死会拖垮整个比价请求；`_COMPARE_CACHE` 为无上限字典，长期运行存在内存增长风险；极端情况下若三平台同时瞬时超时，错误结果不应被缓存 15 分钟。
- **前端工程健壮性与多端适配**：`innerHTML` 直接拼接酒店名、房型名等字段，缺少 `escapeHtml()` 转义；所有 `fetch()` 调用均未校验 `!res.ok`；缺少加载骨架屏（Skeleton）；在 `375x812` 移动端视口下，固定宽度/未换行区域与长房型文本容易引起布局挤压或横向溢出。

---

## 二、同类比价项目经验借鉴

结合 **「识货（Shihuo）」** 全网比价体系与 **去哪儿 / 携程 / Trivago / Google Hotels** 等垂类比价产品经验，提炼以下 5 项可落地的核心设计原则：

| 借鉴来源 | 核心产品机制 | 对本系统的直接迁移设计 |
| :--- | :--- | :--- |
| **识货（Shihuo）** | **1. 「全网比价矩阵 + 渠道状态明示」**：单品详情顶部直接列出淘宝、京东、得物、拼多多等渠道的当前状态与底价，不因个别渠道缺货或限流隐藏整行入口。 | 在比价面板顶部增设 **「三平台实时状态矩阵」**（携程 / 美团 / 飞猪），同步显示实时最低价、数据来源与抓价时间，或明确展示状态徽章（`反爬风控受限` / `需登录查看` / `请求超时` / `暂无可订房型` / `抓取异常`），并始终保留可点击的「去核价/预订 ↗」直达入口。 |
| **识货（Shihuo）** | **2. 「去伪存真」信任体系**：绝不拿历史估值冒充实时报价；明确区分「专享/券后门槛价」与普通价，并标注抓价时间戳与刷新按钮。 | 彻底删除 `mock_ota.py` 假价格代码；为每条报价增加 `source` 与 `fetched_at`，保留 `会员专享` 徽章提示购买门槛；提供「刷新实时报价」按钮（`force_refresh=true`）与缓存剩余有效时长提示。 |
| **识货（Shihuo）** | **3. 「全网最低 & 省钱差额」价值锚点**：在同款规格对比组内，首行高亮全网最低价并给出具体节省金额。 | 保留并强化 `RoomComparisonGroup` 对齐卡片：突出 **「全网最低」** 与 **「比最高省 ¥XX」** 标签，在同房型、同早餐、同取消政策下直观对比三平台差价。 |
| **识货 / 去哪儿** | **4. 「聚焦热搜 + 实时下拉联想直达」**：搜索框自带放大镜图标，空输入聚焦推荐热门标的，输入即时出下拉候选并高亮关键词，点击一键直达比价。 | 搜索框内置放大镜 SVG + 清空按钮；接入 `/api/hotels/suggest`，支持键盘上下键/回车与鼠标点击选中，并在选中联想结果时自动协调重置冲突筛选条件，确保目标酒店立刻定位并展示比价。 |
| **Trivago / Google Hotels / 携程** | **5. 「语义分层 + 容错降级 + 免登录落地页兜底」**：列表先以参考档位辅助筛选，详情并发查价与单平台超时隔离；无直连详情 ID 时落地到已携带城市、关键词和入离日期的搜索页。 | 列表标签明确标为 `参考档位`；后端单平台 6s 超时与异常隔离（`partial_failure` 友好横幅）；通过无头 Chrome 实测验证三平台免登录墙落地 URL（`m.ctrip.com/webapp/hotel/`、`i.meituan.com/awp/h5/hotel/search/search.html`、`www.fliggy.com/jiudian/`），无真实数字 ID 时自动携带北京、酒店名与入离日期跳转，有真实数字 ID 时直达详情页。 |

---

## 三、优先级改造清单（P0 / P1 / P2）与前后端具体方案

### P0：阻断级真实性与核心链路修复（必须上线前全部完成）

1. **消除假报价，建立诚实实时采集与状态模型**
   - **后端**：删除 `app/adapters/mock_ota.py`；在 `app/models.py` 新增 `PlatformStatus`（`live` / `no_room` / `rate_limited` / `auth_required` / `timeout` / `error`）与 `PlatformFetchResult`，并在 `RawRoomQuote`、`HotelCompareResponse` 扩展 `source`、`fetched_at`、`platform_statuses`、`has_live_quotes`、`partial_failure`。
   - **采集器**：新增 `app/adapters/live_ota.py`，异步探测携程 / 美团 / 飞猪实时页面/接口，支持可注入 `httpx.AsyncClient` / `MockTransport` 与可选环境变量 Cookie，精准识别 HTTP 403/429、反爬验证页、登录墙重定向、超时与真实房型 JSON 载荷；无真实可解析房型时绝不编造价格。
2. **修复「去预订」死链，确保 100% 可打开有效落地页**
   - **后端**：新增 `app/adapters/booking_links.py`，实现 `is_real_platform_id`（仅接受纯数字平台 ID，显式屏蔽 `ct_*`/`mt_*`/`fg_*` 占位符），对真实 ID 生成标准详情页 URL，对占位 ID 生成经无头 Chrome 实测无 404、无强制登录拦截、携带北京城市 + `urllib.parse.quote` 编码酒店名 + 入离日期的三平台搜索落地 URL。
3. **搜索框放大镜图标 + 下拉联想栏 + 筛选协调**
   - **后端**：在 `app/database.py` 新增 `suggest_hotels(query, limit)`（空查询返回多商圈高分热门酒店 `hot`，非空查询按精确/前缀名称 > 名称子串 > 商圈/Python 计算品牌 > 地址分级排序，严格避免在 SQLite 查询不存在的 `brand` 列）；在 `app/main.py` 暴露 `GET /api/hotels/suggest`。
   - **前端**：在 `#searchInput` 内部左侧植入放大镜 SVG 图标与右侧清空按钮；实现 180ms 防抖 + `AbortController` 控制的 `#suggestDropdown`，支持键盘导航与点击直达，并在选中联想酒店时重置冲突的 4 维度筛选。
4. **动态日期默认、合法性校验与服务容错**
   - **后端**：以北京时间（`Asia/Shanghai` / `UTC+8`）动态计算默认入离日期（今天 / 明天）；在接口层与服务层统一校验日期格式、`checkin >= today`、`checkout > checkin` 及连续入住不超过 30 晚（违规返回 HTTP 400 中文提示，杜绝 500）；在 `app/service.py` 为每个适配器增加 6s 超时与 `return_exceptions=True` 异常隔离，使用 500 条上限的有序缓存并拒绝缓存「三平台全瞬态失败」的结果。

### P1：信息透明化、分页准确度与前端鲁棒性升级

1. **真实命中总数与分页加载**
   - **后端**：在 `app/database.py` 新增 `search_hotels_paged(...) -> Tuple[List[HotelBase], int]`，在 `GET /api/hotels` 增加 `limit` / `offset` 并返回真实命中总数 `total` 与 `returned`。
   - **前端**：酒店列表顶部展示「共找到 N 家北京酒店」，底部提供「加载更多」按钮；将列表中 `price_tier` 明确标注为「参考档位」。
2. **比价交互透明化与降级体验**
   - **前端**：渲染三平台状态矩阵卡片、缓存命中/实时核价状态条、「刷新实时报价」按钮、单平台受限/全平台降级说明横幅、加载骨架屏（Skeleton）以及「重设筛选条件」空态操作。
3. **前端安全与错误处理**
   - **前端**：所有动态文本插入 `innerHTML` 前统一经过 `escapeHtml()` 转义防 XSS；所有 `fetch()` 均校验 `!res.ok` 并展示可读中文错误提示，保证零 `console.error` 与零未捕获异常。

### P2：多端响应式体验与全链路自动化回归体系

1. **桌面端与移动端视口零溢出适配**
   - **前端**：保留 `>=1280x800` 双栏布局，在 `<=860px`（重点覆盖 `375x812` 手机视口）下优化为单栏弹性布局，关键容器设置 `min-width: 0`、标签与报价行允许安全换行，确保零横向滚动溢出（`scrollWidth <= innerWidth`）且所有按钮可点击。
2. **双模式真实浏览器 E2E 与单元测试矩阵**
   - **测试**：更新 `tests/test_compare.py`，新增 `tests/test_adapters_and_links.py` 与 `tests/e2e_browser_verify.py`，覆盖单元逻辑、`MockTransport` 模拟实时比价渲染、真实服务降级响应、真实无头 Chrome CDP 桌面/移动双视口测试，以及全部「去预订」跳转 URL 的真实浏览器连通性验证。

---

## 四、已落地代码改动对应关系与验证证据

> 本表对应本次全链路改造（M1–M4）的实际代码文件、核心符号与最终自动化/浏览器验证实证（已全部落地并验证通过）。

| 优化编号与任务项 | 对应已落地文件与核心符号 | 里程碑 | 最终状态与实证记录 |
| :--- | :--- | :--- | :--- |
| **R1 体验诊断与优化方案**（识货等同类比价借鉴、诊断、优先级清单与映射表） | `docs/EXPERIENCE_OPTIMIZATION_PLAN.md` | M1 / M4 | **已完成**：完成 5 环节全链路诊断、识货/OTA 借鉴、P0/P1/P2 清单，并随 M2–M4 验证同步更新完整实证。 |
| **R3 诚实报价与状态模型**（去伪存真状态机、溯源时间戳与联想返回模型） | `app/models.py`（`PlatformStatus`、`PlatformFetchResult`、`HotelSuggestion`、`HotelSuggestResponse`、`RawRoomQuote` 扩展 `source`/`fetched_at`、`HotelCompareResponse` 扩展 `fetched_at`/`cache_expires_in_seconds`/`platform_statuses`/`has_live_quotes`/`partial_failure`） | M1 | **已完成**：后端 Pydantic 模型与前后端状态契约兼容落地。 |
| **R2/R3 联想排序与真实分页计数**（空查询热门酒店、多字段分级联想与真实命中总数） | `app/database.py`（`suggest_hotels`、`search_hotels_paged`） | M1 | **已完成**：基于 Python `_classify_hotel` 完成多维联想排序（精确/前缀名称 > 名称子串 > 商圈 > 品牌 > 地址）及真实 `total` 分页切片，保留全部既有函数签名。 |
| **R3 预订链接修复**（纯数字 ID 判定 + 经无头 Chrome 实测免登录墙搜索落地页） | `app/adapters/booking_links.py`（`is_real_platform_id`、`build_ctrip_booking_url`、`build_meituan_booking_url`、`build_fliggy_booking_url`、`build_booking_url`） | M1 | **已完成**：彻底屏蔽 `ct_*`/`mt_*`/`fg_*` 占位死链，实数 ID 直达详情页、占位 ID 自动生成携带北京/酒店名/入离日期的有效 `http/https` 落地页。 |
| **R3/R4 真实异步采集器、删除假价格、服务层超时容错与接口升级** | `app/adapters/base.py`（`fetch_result`、向后兼容 `fetch_quotes`）；`app/adapters/live_ota.py`（`CtripAdapter`、`MeituanAdapter`、`FliggyAdapter` 真实接口探测、风控/登录墙/超时识别、实体匹配与零假价）；**已删除** `app/adapters/mock_ota.py`；`app/service.py`（`beijing_today`、`validate_dates`、`CACHE_TTL_SECONDS = 900`、`MAX_CACHE_ENTRIES = 500`、`ADAPTER_TIMEOUT_SECONDS = 6.0`、三平台全瞬态失败不缓存策略、非破坏性房型筛选）；`app/main.py`（`GET /api/hotels/suggest`、增强 `GET /api/hotels` 返回 `total`/`returned`/`offset`、`GET /api/hotels/{id}/compare` 动态 UTC+8 默认日期与 HTTP 400 日期校验）；`tests/test_compare.py`（5 项核心测试） | M2 | **已完成**：`app/` 内已无任何写死或确定性伪造价格；`python -m pytest -v` 回归通过。 |
| **R2/R3/R4 前端搜索放大镜、联想下拉、防 XSS、骨架屏与多端响应式适配** | `app/static/index.html`（`#searchInput` 内置 `<svg>` 放大镜与 `#clearSearchBtn`、防抖 + `AbortController` 守卫的 `#suggestDropdown` 含键盘导航与筛选冲突重置、`escapeHtml()`/`safeUrl()` 防 XSS、`!res.ok` 异常提示、UTC+8 动态日期与前置日期校验、加载骨架屏、`参考档位` 语义标注与「加载更多」分页、三平台实时状态矩阵、降级与缓存横幅、`全网最低`/`省 ¥XX`/`会员专享` 房型卡片、`1280x800` 桌面与 `375x812` 移动响应式零溢出样式） | M3 | **已完成**：全链路前端交互、安全转义与多端视口适配均已落地并通过真实 Chrome 自动化校验。 |
| **R4 适配器/链接专项单测与双模式真实 Chrome CDP 端到端验证** | `tests/test_adapters_and_links.py`（60 项单测）+ `tests/test_compare.py`（5 项核心测试）；`tests/e2e_browser_verify.py`（真实无头 Chrome CDP 端到端脚本） | M4 | **已验证通过**：<br>1. `python -m pytest -v`：**65 passed**（覆盖联想、分页、日期校验、900s 缓存、`MockTransport` 实时解析、降级状态及全部预订 URL 构造）。<br>2. `python tests/e2e_browser_verify.py`：**PASSED**：真实 Chrome CDP 下完成 Mode A 实服验证（`1280x800` 桌面端与 `375x812` 移动端零控制台报错、零页面未捕获异常、零横向溢出）、Mode B `MockTransport` 房型比价与筛选切换验证，以及携程/美团/飞猪 3 平台「去预订」真实跳转页面连通性验证（HTTP 200、非 404/非登录墙拦截）。 |
