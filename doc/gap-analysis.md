# 与成熟框架的差距分析与优化路线

本文档对照 Scrapy、Crawlee、scrapy-playwright、aioscpy，逐层梳理 Aiofox 的差距，并给出定位取舍与补齐顺序，作为后续迭代的工程 backlog。

> **适用基线**：`v0.1.0`，`main` @ `a367b42`（2026-12-03）。
>
> **更新（2026-12-03）**：`v0.1.x` MVP 已在工作区实现（尚未发布）。标注「已实现（v0.1.x）」的条目是落地后的最新状态，其后的「基线 `a367b42`」保留原始核实结果；第 9 节进度与附录 B 已同步更新。
>
> **文档性质**：本文是「分析 + 待办清单」，不是已实现功能的说明。`doc/` 下其它文档只描述已落地的代码，本文正好相反——「差距与待办」栏的内容除标注「已实现（v0.1.x）」者外都还没有实现。每完成一项，请同步更新「Aiofox 现状」并勾选第 9 节的进度。
>
> 按版本编排的迭代计划见根目录 [ROADMAP.md](../ROADMAP.md)，与本文的对应关系见附录 A。

---

## 0. 阅读说明

| 栏目 / 标记 | 含义 |
|---|---|
| 成熟框架做法 | 目标参照，取自 Scrapy / Crawlee / scrapy-playwright 等已验证的设计 |
| Aiofox 现状 | 对照 `a367b42` 源码逐项核实的结果（标注「已实现（v0.1.x）」的条目为落地后的最新状态），不是推测；其中自适应并发一项经实跑确认 |
| ✅ | 已具备 |
| 🟡 | 部分具备，或名义上存在但有已知缺陷 |
| ❌ | 缺失 |
| 差距与待办 | 需要补齐的内容 |
| P1–P6 | 第 9 节的补齐优先级，P1 最高 |

源码位置写作 `路径:行号`，行号以 `a367b42` 为准。

---

## 1. 架构与调度层面

Scrapy / Crawlee / aioscpy 已经沉淀了很稳的调度底座，差距最先体现在这里。

### 1.1 队列、持久化、断点续爬

| 能力 | 成熟框架做法 | Aiofox 现状 | 差距与待办 |
|---|---|---|---|
| 队列后端 | Redis / 外部队列 | ✅ 内存队列（默认）与 Redis 队列（`redis.asyncio` 有序集合优先级队列 + 同步生产者队列）；RabbitMQ 队列模块已存在，但没有对应的调度器类 | — |
| 分布式多节点 | scrapy-redis 等分布式方案 | ✅ `RedisScheduler` 多实例共用同一队列键 | ❌ 无显式分片 / 任务分配策略 |
| 暂停恢复、断点续爬 | Scrapy job 持久化；Crawlee 状态持久化 | ❌ 无 job 持久化机制；内存队列随进程退出清空 | 持久队列 + 断点续爬 |
| 去重过滤器（dupefilter） | dupefilter | ✅ 已实现（v0.1.x）：`aiofox.dupefilters.MemoryDupeFilter` + `request_fingerprint()`（HTTP 方法 + 规范化 URL + 请求体），`MemoryScheduler` / `RedisScheduler` 入队前判重，`DUPEFILTER_CLASS = None` 关闭。基线 `a367b42`：❌ `Request.dont_filter` 只被透传和序列化（`aiofox/queue/convert.py:38`），调度器从不判重，重复入队的 URL 会被重复抓取 | Redis 实现（指纹跨进程共享） |

### 1.2 并发、域限速、自动限流（AutoThrottle）

| 能力 | 成熟框架做法 | Aiofox 现状 | 差距与待办 |
|---|---|---|---|
| 全局并发 | 全局并发上限 + 背压 | ✅ `CONCURRENT_REQUESTS`，用于引擎背压（`Downloader.needs_backout`） | — |
| 按域名 / IP 独立并发 | 每域名一个 slot，各自限并发，避免封 IP | ✅ 已实现（v0.1.x）：下载器按主机名（或 `meta["download_slot"]`）为每个请求划分 Slot，各自限并发与延迟；浏览器请求走独立的 `playwright:<host>` Slot（`aiofox/core/downloader/__init__.py`）。基线 `a367b42`：🟡 `CONCURRENT_REQUESTS_PER_DOMAIN` / `_PER_IP` 配置项存在，但下载器只创建**一个全局 `Slot`**（`aiofox/core/downloader/__init__.py:78-79`），`DOWNLOAD_SLOT` 常量定义后从未使用——实际效果是所有域名共用一个并发上限 | —（按 IP 划分需自行用 `download_slot` 指定分组键） |
| 请求延迟 | 按域名独立延迟，带随机抖动 | ✅ 已实现（v0.1.x）：`DOWNLOAD_DELAY` / `RANDOMIZE_DOWNLOAD_DELAY` 下沉到各 Slot，按域名独立计时。基线 `a367b42`：🟡 `DOWNLOAD_DELAY` + `RANDOMIZE_DOWNLOAD_DELAY` 生效，但延迟加在全局出队循环里（`aiofox/core/downloader/__init__.py:97-98`），是全局节拍而非按域名 | — |
| 自动限流 | AutoThrottle：根据响应速度自动降速，避免封 IP | ✅ 已实现（v0.1.x）：改为 `Downloader.set_total_concurrency()` 直接作用于运行中的下载器（全局与各 Slot 一起缩放），不再写 `Settings`；默认仍关闭。基线 `a367b42`：🟡 `AdaptiveConcurrencyMiddleware` 存在但默认关闭，且**开启后启动即失败**：初始化调用 `settings.set('CONCURRENT_REQUESTS', …)`（`aiofox/middleware/adaptive_concurrency.py:36`），而 `Crawler.__init__` 已执行 `settings.freeze()`（`aiofox/crawler.py:34`），实测抛出 `TypeError: Trying to modify an immutable Settings object`。即使写入成功，`Downloader` 也只在启动时读取一次并发值，运行期修改设置不会生效 | —（更细的 AutoThrottle 式延迟调节见 ROADMAP `v0.3.x`） |

### 1.3 混合模式调度（最核心的差异化点）

Aiofox 的卖点是 HTTP 快请求 + Playwright 浏览器混合。成熟方案里很多是「全部走浏览器」或者「插件外挂浏览器」，没有原生统一调度。要做出差异化，需要一套统一规则：什么时候用纯 HTTP、什么时候自动切浏览器、浏览器实例池如何复用、实例如何回收、如何避免频繁启停浏览器（浏览器是巨大的资源开销）。风险点也很明确：如果没有池化，大量任务反复启动 Playwright，内存暴涨、稳定性变差。

| 能力 | Aiofox 现状 | 差距与待办 |
|---|---|---|
| 下载器分发层 | ✅ 已实现（v0.1.x）：`Downloader` 按 `meta["playwright"]` 把请求路由到 `PlaywrightDownloadHandler`，其余走 `DOWNLOAD_HANDLER`；浏览器处理器按需懒加载。基线 `a367b42`：❌ 下载器只实例化**单个** `DOWNLOAD_HANDLER`（`aiofox/core/downloader/__init__.py:61`），没有按请求路由到不同 handler 的层 | — |
| 浏览器池 | ✅ 已实现（v0.1.x）：`BrowserPool`（`aiofox/core/downloader/browser_pool.py`）在整个抓取期间复用一个浏览器实例，匿名上下文按使用次数 / 空闲时间回收，`session_id` 使用专属上下文。基线 `a367b42`：❌ 包内没有任何 Playwright 代码，`pyproject.toml` 仅预留了 `playwright` extra | — |
| 槽位隔离 | ✅ 已实现（v0.1.x）：浏览器请求使用独立的 `playwright:<host>` Slot，另受全局 `PLAYWRIGHT_MAX_PAGES` 页面数上限约束。基线 `a367b42`：❌ 只有一个全局 Slot，将来的浏览器请求会与 HTTP 请求争抢同一并发额度 | — |
| 自动路由规则 | ❌ 无 | 何时 HTTP、何时自动切浏览器（如检测到需要 JS 渲染） |

---

## 2. 浏览器 & Playwright

Crawlee 原生就做了浏览器上下文池、指纹、代理健康检查、页面自动等待；Playwright 本身有 auto-wait，但框架层要封装好。Aiofox 在 `v0.1.x` 落地了最小可用集（上下文池、会话隔离、资源拦截、等待策略、崩溃恢复），下表其余条目仍是空白。

| 差距点 | 成熟参照 | Aiofox 现状 |
|---|---|---|
| 浏览器上下文隔离、Cookie / Session 隔离 | Crawlee 上下文池 | 🟡 部分实现（v0.1.x）：浏览器侧 `meta["session_id"]` 绑定独立 `BrowserContext`（Cookie / 存储隔离，页面失败不丢会话），匿名请求复用上下文池。基线 `a367b42`：❌ 无浏览器代码；HTTP 侧同样没有会话隔离（httpx 后端每个请求新建 `AsyncClient`，响应的 `Set-Cookie` 不会自动带入后续请求） |
| 指纹管理：User-Agent、viewport、WebGL、Canvas 指纹，stealth 集成 | Crawlee fingerprint | ❌ 无 |
| 代理健康检测：失效代理自动剔除、代理轮换策略 | Crawlee（这块做得很成熟） | ❌ 无 |
| 交互封装：点击、滚动、表单、等待选择器、拦截不必要资源（图片、字体，节省带宽） | Playwright auto-wait | 🟡 部分实现（v0.1.x）：已支持等待选择器（`playwright_wait_for`）、导航停止条件（`playwright_wait_until`）与默认拦截 `image` / `media` / `font`（`PLAYWRIGHT_BLOCK_RESOURCES`）；点击 / 滚动 / 表单交互未实现。基线 `a367b42`：❌ 无 |
| 异常兜底：页面崩溃、浏览器进程卡死、超时、页面无响应时自动重启实例 | Crawlee | ✅ 已实现（v0.1.x）：浏览器断开即自动重启并重试当前请求（`PLAYWRIGHT_MAX_RESTARTS`）；页面超时 / `net::ERR_*` 映射为 `TimeoutError` / `ConnectionError` 交给内置重试；失败的页面其匿名上下文被回收。基线 `a367b42`：❌ 无 |

与 scrapy-playwright 的区别：它是插件模式，而 Aiofox 要做原生混合。这是优势，但也意味着这套生命周期要自己维护，坑更多。

---

## 3. 数据链路、Item、Pipeline、导出

Scrapy 的 Item / ItemLoader、校验、清洗、多条 Pipeline 链（入库、去重、图片下载、导出）、内置 Feed Exporter（json / csv / xml）是多年沉淀；Crawlee 也有数据集存储。

| 能力 | Aiofox 现状 | 差距与待办 |
|---|---|---|
| 声明式数据模型 | ✅ 已实现（v0.1.x）：`aiofox.item.Item` / `Field`（类型、默认值、必填），`ItemPipelineManager` 执行前自动校验并抛出 `ItemValidationError`；裸 `dict` 仍兼容。基线 `a367b42`：❌ Item 就是普通 `dict`，仅有 `DropItem` 异常供 Pipeline 丢弃数据 | — |
| 结构化数据校验、字段清洗 | 🟡 部分实现（v0.1.x）：字段校验已内置（`Item.validate()`，失败触发 `item_error`）；字段清洗 / ItemLoader 未实现。基线 `a367b42`：❌ 无 | 清洗（ItemLoader 式的输入 / 输出处理） |
| Pipeline 链 | ✅ `ITEM_PIPELINES` 按优先级组成链，支持 `process_item` 及 `open_spider` / `close_spider` 钩子（`aiofox/middleware/itempipeline.py`、`aiofox/middleware/manager.py`） | — |
| 内置导出（Feed Exporter） | ✅ 已实现（v0.1.x）：`FeedExporter` + JSON Lines / CSV 导出器（`aiofox/libs/extensions/feedexport.py`、`aiofox/exporters.py`），CLI `-o` / `-O` / `-t` 与 `FEEDS` 生效。基线 `a367b42`：❌ CLI 的 `-o` / `-O` / `-t` 选项已声明（`aiofox/commands/__init__.py:110-115`）但从未被读取，传入后**静默无效**；文档只给了自定义 JSONL Pipeline 示例（`doc/examples.md` §4） | XML 等更多格式 |
| 文件 / 图片批量下载 | ❌ 无 | 批量下载、自动重命名、去重 |
| 多后端输出 | 🟡 部分实现（v0.1.x）：本地文件与标准输出已内置；S3、数据库、消息队列仍需自写 Pipeline。基线 `a367b42`：❌ 无内置，需自写 Pipeline | S3、数据库（MySQL / Mongo）、消息队列 |

---

## 4. 中间件、扩展生态

成熟框架的中间件体系是护城河。如果中间件体系单薄，后续用户写自定义逻辑会很痛苦。

| 能力 | Aiofox 现状 | 差距与待办 |
|---|---|---|
| 扩展机制（不改源码接入自定义逻辑） | ✅ `MiddlewareManager` + `DOWNLOADER_MIDDLEWARES` / `ITEM_PIPELINES` / `EXTENSIONS`；Spider 上也可直接定义 `process_request` / `process_response` / `process_exception` 钩子（`aiofox/core/downloader/__init__.py:104-120`） | — |
| 内置下载中间件 | ✅ 已实现（v0.1.x）：新增 `RetryMiddleware`（权重 550），与 `AdaptiveConcurrencyMiddleware`、`DownloaderStats` 共三个。基线 `a367b42`：🟡 只有 `AdaptiveConcurrencyMiddleware` 和 `DownloaderStats` 两个（`aiofox/settings/default_settings.py:105-110`） | DefaultHeaders / UA 轮换 / Cookies / Redirect / HttpCache |
| Header、Cookie、UA、缓存中间件 | ❌ 均无；UA 随机化需借助 `anti-header` / `anti-useragent` 在 `process_request` 里手写 | DefaultHeaders / UA 轮换 / Cookies / HttpCache |
| 代理 | 🟡 仅 `meta["proxy"]` 指定单个代理（5 个 HTTP 后端均支持） | 代理池见第 5 节 |
| 重定向 | 🟡 交给 HTTP 客户端库处理，没有 Redirect 中间件；httpx 后端写死 `follow_redirects=True` | Redirect 中间件，支持按请求关闭 |
| 重试 | ✅ 已实现（v0.1.x）：`aiofox.libs.downloadermiddlewares.retry.RetryMiddleware`，对超时 / 连接类异常与 `RETRY_HTTP_CODES` 自动重试。基线 `a367b42`：❌ 包内没有任何重试逻辑：下载失败后除非中间件 / Spider 钩子把请求转回队列，否则该请求只会留下错误日志，不会重试 | — |
| 重试策略 | ✅ 已实现（v0.1.x）：区分可重试（超时、连接错误、`RETRY_HTTP_CODES`）与不可重试（404 等），指数退避 + 上限 + 最大次数，遵循 `Retry-After`。基线 `a367b42`：🟡 `doc/examples.md` §3 给出了自定义示例（状态码集合 + 超时 / 连接异常 + 最大次数 + 指数退避），但未内置，也未处理 `Retry-After` | — |

---

## 5. 反爬、指纹、稳定性

这是现在爬虫框架最容易拉开差距的地方。

| 能力 | Aiofox 现状 | 差距与待办 |
|---|---|---|
| 基础：UA 池、Header 随机化 | ❌ 未内置；`anti-header`、`anti-useragent` 已在依赖中，但要在 `process_request` 里手写 | UA / Header 轮换中间件 |
| 进阶：TLS 指纹 / JA3 | 🟡 `TLS_CIPHERS = True`（全局或单请求 `meta`）时，`curl_cffi` 后端随机模拟浏览器 TLS 指纹（chrome99 … safari15_5，`aiofox/core/downloader/handlers/curl_cffi.py:58-59`）；aiohttp / httpx / requests 后端只做随机 cipher 套件。UA 与 TLS 指纹不联动，也不能按请求指定浏览器 | UA 与 TLS 指纹联动；按请求 / 会话固定浏览器 |
| 浏览器指纹 | ❌ 无 | 见第 2 节 |
| Cloudflare / 人机验证识别 | ❌ 无 | **只做检测与分流，不内置破解验证** |
| 错误分类：封禁、验证码、网络波动、页面结构变更 | 🟡 只有基础异常类型（`TimeoutError`、`ConnectionError`、`DownloadError`、`IgnoreRequest`） | 封禁 / 验证码 / 波动 / 结构变更分类 |
| 监控指标：成功率、失败率、每个域名耗时、代理错误统计 | 🟡 `CoreStats` + `LogStats` + 内存 Stats：请求 / 响应计数、状态码分布、item 数、总耗时；没有按域名的统计，也没有代理错误统计 | 按域名指标、代理统计、Prometheus 指标 |
| 会话保持 | 🟡 部分实现（v0.1.x）：浏览器侧 `session_id` 独立上下文已实现；HTTP 侧无会话池，也不支持代理 / 指纹绑定。基线 `a367b42`：❌ 无会话池；httpx 后端每请求新建客户端（无连接复用），aiohttp 后端开启 `REQUESTS_SESSION_STATS` 后全局共享一个会话 | HTTP 会话隔离池：独立 Cookie、指纹、代理绑定；浏览器会话持久化（`storage_state`） |

---

## 6. 文档、CLI、调试、可观测性

开源项目最容易被忽略的部分：很多技术原型功能能跑，但没法推广。

| 能力 | Aiofox 现状 | 差距与待办 |
|---|---|---|
| CLI 基础命令 | ✅ `startproject`、`genspider`、`onespider`、`crawl`、`runspider`、`version`；`v0.1.x` 新增 `new`、`run` | — |
| 交互调试 | ❌ 没有 `shell`（Scrapy shell 非常好用），也没有 `list`、`parse`、`fetch`、`bench` | 交互式 selector 测试、`shell`、`list` |
| 完整文档 | ✅ `doc/` 下 11 篇（快速开始、架构、配置参考、组件、示例、FAQ、API、迁移、测试贡献、中英文索引）+ `CHANGELOG.md`；`v0.1.x` 新增 `doc/playwright.md` | 反爬专题文档（随功能落地） |
| 示例 | 🟡 `doc/examples.md` 8 个场景 + `example/` 两个示例；缺 SPA 动态页面、登录态、代理池场景；`v0.1.x` 新增 `example/hybrid_quotes.py`（静态 HTTP + JS 渲染混合） | 登录态、代理池、分布式示例 |
| 日志分级 | ✅ loguru 分级、级别图标、文件轮转（`LOG_FILE`） | — |
| 请求 / 响应快照、错误栈 | 🟡 异常有 traceback 日志；没有请求 / 响应快照 | 快照与回放 |
| 监控 | ❌ 没有 Prometheus 指标；进度输出只有 `LogStats` 周期日志；没有 Web UI | Prometheus 指标、进度输出、Web UI（可选） |
| 测试与 CI | 🟡 12 个测试模块共 155 个用例（`python -W default -m tests.run_tests`，含本地 HTTP 服务端到端与真实浏览器测试）；没有 CI 配置（仓库无 `.github/`） | None |

---

## 7. 生态、发布、维护

| 事项 | Aiofox 现状 | 差距与待办 |
|---|---|---|
| 标准打包 | ✅ PEP 621 `pyproject.toml`，`requires-python >= 3.12` | — |
| 版本号、changelog、semver | ✅ `aiofox/VERSION` + `CHANGELOG.md`（Keep a Changelog + Semantic Versioning） | 持续维护 |
| 类型注解 | 🟡 约 7% 的函数带返回类型注解（522 个中 38 个） | 强类型，方便 IDE 提示 |
| 社区流程 | ❌ 没有 issue 模板、PR 模板、`CONTRIBUTING.md`（已有 `doc/testing-and-contributing.md` 作为贡献指南） | issue 模板、PR 模板、贡献指南 |
| 兼容性 | ✅ 声明 Python 3.12 / 3.13，Windows / macOS / Linux；❌ 没有 Dockerfile | Docker 一键运行 |
| 依赖锁定 | 🟡 `playwright` extra 未锁版本；浏览器内核需手动执行 `playwright install chromium`，没有自动安装流程 | None |
| 工具链配置 | ❌ `pyproject.toml` 中没有 pytest / ruff / mypy 配置段 | 统一 lint、类型检查、测试配置 |

---

## 8. 定位取舍建议

不要直接对标 Scrapy 的全量生态，那是十几年的积累。Aiofox 最好聚焦：

> **原生混合调度：优先轻量 HTTP，遇到 JS 渲染 / 交互需求自动路由到 Playwright 浏览器池，一套 spider 写法，两种执行模式。**

---

## 9. 优先补齐顺序

| 优先级 | 主题 | 关键事项 | 对应章节 | 现状要点 |
|---|---|---|---|---|
| P1 | 浏览器池 + 混合调度策略（最核心差异化） | 下载器分发层（按 `meta["playwright"]` 路由）；浏览器上下文池、实例回收；HTTP 槽与浏览器槽分离；自动路由规则；崩溃 / 卡死自动重启 | 1.3、2 | 已完成：按 `meta["playwright"]` 路由、浏览器上下文池、独立浏览器 Slot、崩溃自动重启（`v0.1.x`）；仅「自动路由规则」未做 |
| P2 | 持久队列 + 断点续爬、基础去重 | request fingerprint + seen 集合（内存 / Redis）；job 持久化、暂停恢复 | 1.1 | 基础去重已完成（`MemoryDupeFilter`）；持久队列 + 断点续爬未开始 |
| P3 | 标准中间件、重试、限速 | 内置 RetryMiddleware（错误分类、最大次数、指数退避、`Retry-After`）；DefaultHeaders / UA / Cookies / Redirect 中间件；按域名 slot；修复自适应并发 | 1.2、4 | 内置重试、按域名 Slot 已完成，自适应并发已修复；DefaultHeaders / UA / Cookies / Redirect 未做 |
| P4 | Item 与 Pipeline 导出 | Item / 校验；Feed Exporter（打通已声明的 `-o` / `-O` / `-t`）；文件 / 图片 Pipeline | 3 | `Item` / 校验、Feed Exporter 已完成（`-o` / `-O` / `-t` 已打通）；文件 / 图片 Pipeline 未做 |
| P5 | 文档、示例、CLI、调试 shell | `aiofox shell` / `list`；分场景示例；CI；issue / PR 模板 | 6、7 | `aiofox new` / `run`、`doc/playwright.md` 与混合示例已完成；`shell` / `list`、CI、issue / PR 模板未做 |
| P6 | 代理健康、指纹、监控指标 | 代理池 + 健康检测 + 轮换策略；UA / TLS 指纹联动；Prometheus 指标 | 5 | `curl_cffi` 浏览器模拟已可用，可作为基础 |

### 9.1 进度跟踪

- [x] **P1** 浏览器池 + 混合调度策略 — `v0.1.x` 已完成（自动路由规则除外）
- [ ] **P2** 持久队列 + 断点续爬、基础去重 — 基础去重已完成；持久队列 / 断点续爬未开始
- [ ] **P3** 标准中间件、重试、限速 — 重试、按域名 Slot、自适应并发修复已完成；其余中间件未做
- [ ] **P4** Item 与 Pipeline 导出 — Item / 校验 / Feed Exporter 已完成；文件 / 图片 Pipeline 未做
- [ ] **P5** 文档、示例、CLI、调试 shell — CLI 快捷命令、Playwright 文档与示例已完成；shell / CI / 模板未做
- [ ] **P6** 代理健康、指纹、监控指标

---

## 10. 与主要对手的一句话对比

| 框架 | 一句话对比 |
|---|---|
| **Scrapy** | 生态最强、大规模静态爬首选；JS 渲染依赖插件，不是原生混合 |
| **scrapy-playwright** | 插件外挂，受 Scrapy 原有调度限制 |
| **Crawlee** | 成熟浏览器优先，Node 生态，Python 开发者迁移成本高 |
| **aioscpy** | async 复刻 Scrapy，偏向 HTTP，浏览器渲染不是原生一等公民 |
| **Aiofox（目标）** | Python 生态、原生「HTTP 优先，浏览器按需」混合框架 |

---

## 附录 A：与 ROADMAP 的对应关系

根目录 [ROADMAP.md](../ROADMAP.md) 是按版本编排的迭代计划（`v0.1.x` MVP → `v0.2.x` → `v0.3.x ~ v1.0.0`），本文是按差距编排的工程 backlog，两者描述的是同一批工作：

| 本文优先级 | 对应 ROADMAP 条目 |
|---|---|
| P1 浏览器池 + 混合调度策略 | `v0.1.x` Core Hybrid Scheduler（浏览器池、统一路由、资源拦截、会话隔离、异常兜底）；`v0.2.x` Browser Capabilities（交互封装、指纹配置、上下文级代理绑定） |
| P2 持久队列 + 断点续爬、基础去重 | `v0.1.x` Basic Scheduler（`MemoryDupeFilter`）；`v0.2.x` Persistence & Resume（`RedisDupeFilter`、断点续爬） |
| P3 标准中间件、重试、限速 | `v0.1.x` Basic Scheduler（按域名 slot、`RetryMiddleware`、运行时可调并发）；`v0.2.x` Middleware & Caching；`v0.3.x` Extra Features（AutoThrottle） |
| P4 Item 与 Pipeline 导出 | `v0.1.x` Data Model & Export（Item、JSONL / CSV 导出打通 `-o` / `-O` / `-t`）；`v0.2.x` Pipeline Extensions（文件 / 图片下载、MongoDB / MySQL 参考管道） |
| P5 文档、示例、CLI、调试 shell | `v0.1.x` Minimal CLI、Documentation & Examples；`v0.2.x` Debugging & Engineering Quality（`aiofox shell`、请求快照、类型注解、集成测试）；`v0.3.x` Community & Deployment |
| P6 代理健康、指纹、监控指标 | `v0.3.x` Anti-Crawling & Proxy Pool、Observability |

## 附录 B：核实中发现的现有缺陷

以下不是「差距」，而是核实 `a367b42` 时发现的已有功能问题。它们均已随 `v0.1.x` 的实现修复（见 [CHANGELOG](../CHANGELOG.md) › Unreleased），保留在此作为记录：

| 缺陷 | 位置 | 现象 |
|---|---|---|
| ✅ 已修复：自适应并发开启即崩溃 | `aiofox/middleware/adaptive_concurrency.py:36`、`aiofox/crawler.py:34` | `ADAPTIVE_CONCURRENCY_ENABLED = True` 时启动抛 `TypeError: Trying to modify an immutable Settings object`；并发值在 `Downloader` 启动后不再读取，即使修掉冻结问题也不会生效 |
| ✅ 已修复：`-o` / `-O` / `-t` 静默无效 | `aiofox/commands/__init__.py:110-115` | 选项出现在 `--help` 中，但没有任何代码读取它们 |
| ✅ 已修复：按域名并发未生效 | `aiofox/core/downloader/__init__.py:78-79` | 配置项名为 `_PER_DOMAIN` / `_PER_IP`，实际是单个全局 Slot |
| ✅ 已修复：去重未生效 | `aiofox/queue/convert.py:38` | `dont_filter` 被序列化，但从未被判断 |
| `--logfile` 路径被忽略 | `aiofox/commands/__init__.py`、`aiofox/utils/log.py` | 选项把路径写进 `LOG_FILE`，日志实际写往 `LOG_FILENAME`；`-L` / `--nolog` / `-s LOG_LEVEL` 也因日志只在导入时配置而不生效 |
| 回调不带 `yield` 时解析器死循环 | `aiofox/core/scraper.py` | 普通协程回调（非异步生成器）让 `handle_spider_output` 无限报错 |
| 中间件重试后仍调用 Spider 钩子 | `aiofox/core/downloader/__init__.py` | 中间件返回重试 `Request` 后，Spider 的 `process_response` / `process_exception` 仍被调用并拿到 `Request` |
| 被丢弃的 Item 仍计为已抓取 | `aiofox/core/scraper.py` | Pipeline 抛出 `DropItem` 后 `item` 未绑定引发二次报错，且该 Item 仍触发 `item_scraped` |
