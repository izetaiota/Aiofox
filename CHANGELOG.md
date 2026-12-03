# Changelog

本项目变更记录遵循 [Keep a Changelog](https://keepachangelog.com/zh-CN/1.1.0/) 规范，版本号遵循语义化版本（Semantic Versioning）。

---

## [Unreleased]

### Added
- **HTTP / Playwright 混合抓取**：带 `meta["playwright"] = True` 的请求交给浏览器下载处理器（`aiofox.core.downloader.handlers.playwright`），其余请求照常走 HTTP 后端，两种请求可在同一个 Spider 中产出 Item。
  - `BrowserPool`（`aiofox/core/downloader/browser_pool.py`）在整个抓取期间复用一个浏览器实例与一组 `BrowserContext`，按需启动、随爬虫关闭；`meta["session_id"]` 把请求绑定到独立的会话上下文。
  - 浏览器模式默认拦截 `image` / `media` / `font`（`PLAYWRIGHT_BLOCK_RESOURCES`，单请求可用 `meta["playwright_block_resources"]` 覆盖）。
  - 等待页面渲染：`PLAYWRIGHT_WAIT_UNTIL` / `meta["playwright_wait_until"]`（`load` / `domcontentloaded` / `networkidle` / `commit`）与 `meta["playwright_wait_for"]`（等待 CSS 选择器出现）。
  - 浏览器崩溃后自动重启并重试当前请求（`PLAYWRIGHT_MAX_RESTARTS`）；页面超时与 `net::ERR_*` 网络错误分别映射为 `TimeoutError` / `ConnectionError`，交给内置重试处理。
  - 未安装 `playwright` 包或浏览器内核时抛出带安装提示的 `NotConfigured`，不会退回 HTTP 下载器。
- **内置重试中间件** `RetryMiddleware`（权重 550）：对 `RETRY_HTTP_CODES` 与超时 / 连接类异常按指数退避重试，遵循 429 / 503 的 `Retry-After`；新增 `RETRY_ENABLED` / `RETRY_TIMES` / `RETRY_HTTP_CODES` / `RETRY_PRIORITY_ADJUST` / `RETRY_BACKOFF_BASE` / `RETRY_BACKOFF_MAX` / `RETRY_MAX_AFTER`。
- **请求去重过滤**：`aiofox.dupefilters.MemoryDupeFilter` 与 `request_fingerprint()`（HTTP 方法 + 规范化 URL + 请求体），由调度器在入队前调用；新增 `DUPEFILTER_CLASS` / `DUPEFILTER_DEBUG` / `DUPEFILTER_LOGCOUNT`。
- **`Item` 数据模型**：`aiofox.item.Item` / `Field` 声明字段、类型、默认值与必填约束，Pipeline 执行前自动校验，失败抛出 `ItemValidationError`。
- **数据导出**：`FeedExporter` 扩展与 JSON Lines / CSV 导出器，CLI 的 `-o` / `-O` / `-t` 与 `FEEDS` 配置生效；新增 `FEED_ENABLED` / `FEEDS`。
- **CLI**：新增 `aiofox new`（`startproject` 的快捷写法）与 `aiofox run`（运行单文件爬虫，或在项目内按名称 / 唯一爬虫运行）。
- **按域名划分的下载 Slot**：每个主机名（以及浏览器请求）拥有独立的并发与延迟额度，可用 `meta["download_slot"]` 自定义分组键。
- **文档与示例**：新增 `doc/playwright.md` 与混合抓取示例 `example/hybrid_quotes.py`。
- **测试**：新增下载 Slot、去重、重试、浏览器池与处理器、`Item` 与导出、CLI 命令及端到端抓取测试，全套共 155 个用例。端到端测试使用本地 HTTP 服务；浏览器测试需要 `playwright install chromium`，未安装时自动跳过。

### Changed
- **运行期并发调整**：`AdaptiveConcurrencyMiddleware` 改为通过 `Downloader.set_total_concurrency()` 作用于运行中的下载器，不再写入已冻结的 `Settings`。
- **手动重新调度需要 `dont_filter`**：调度器现在会过滤重复请求，在 `process_response` 中原样 `return request` 的旧写法会被判定为重复而丢弃；模板与示例已移除该写法（超时、连接错误与 429 / 5xx 由内置重试处理）。
- **Spider 回调**：除异步生成器外，也接受返回 `None`、单个 `Request` / `dict` 或其列表的普通协程。
- **中间件短路时跳过 Spider 钩子**：中间件已返回 `Request` 时，不再调用 Spider 的 `process_response` / `process_exception` 钩子。
- **Pipeline 结果语义**：被 `DropItem` 丢弃的 Item 记录为 `item_dropped`，其他 Pipeline 异常触发 `item_error`，两者都不再计入 `item_scraped`、也不会被导出。
- **CLI 日志选项**：`-L` / `--logfile` / `--nolog` / `-s LOG_LEVEL` 在 `CrawlerProcess` 启动时按最终配置生效。

### Fixed
- 修复开启 `ADAPTIVE_CONCURRENCY_ENABLED` 时向已冻结的 `Settings` 写入导致的 `TypeError`。
- 修复 `--logfile FILE` 指定的路径被忽略、日志仍写入 `LOG_FILENAME` 的问题。
- 修复回调不带 `yield`（非异步生成器）时解析器无限循环的问题。
- 修复 Pipeline 抛出异常后 `item` 未绑定引发的二次报错，以及被丢弃的 Item 仍被计为已抓取的问题。

## [0.1.0] - 2026-12-03

基于上游 [ihandmine/aioscpy](https://github.com/ihandmine/aioscpy) `0.3.13` 独立演进的首个 Aiofox 版本，完成品牌重命名、Python 3.12+ 整体升级、现代依赖兼容修复、测试套件修复与完整文档体系建设。

### Added
- **现代打包配置**：新增 PEP 621 标准 `pyproject.toml`（`requires-python = ">=3.12"`、SPDX `license = "MIT"`、动态读取 `aiofox/VERSION`、`[project.scripts]` 与可选依赖分组）。
- **核心下载异常类**：在 `aiofox/exceptions.py` 补齐 `DownloadError`、`TimeoutError`、`ConnectionError`，匹配 `HttpxDownloadHandler` 异常处理分支。
- **日志图标自适应**：在 `aiofox/utils/log.py`、`default_settings.py` 与项目模板新增 `LOG_ICON`（默认 `True`）与 `LOG_FILE_ICON`（默认 `False`），自动探测控制台编码能力并修正 Windows 下 VS16 emoji 对齐宽度。
- **Python 3.12 回归测试**：新增 `tests/test_py312_upgrade.py`（10 个用例）与 `tests/__init__.py`，全套测试共 30 个用例全部通过。
- **完整中文与英文文档体系**：在 `doc/` 下新建并完善 `README_ZH.md`、`README_EN.md`、`quickstart.md`、`architecture.md`、`settings.md`、`components.md`、`examples.md`、`faq.md`、`api-reference.md`、`migrate-from-aioscpy.md`、`testing-and-contributing.md` 及 `aiofox-logo.svg`。

### Changed
- **全仓更名为 `aiofox`**：
  - 主包目录 `aioscpy/` → `aiofox/`，CLI 命令 `aioscpy` → `aiofox`，项目配置 `aioscpy.cfg` → `aiofox.cfg`，插件分组 `aioscpy.commands` → `aiofox.commands`。
  - 环境变量由 `AIOSCPY_*` 更名为 `AIOFOX_*`，并采用 `str.removeprefix('AIOFOX_')` 避免前缀截断。
  - 命令基类与警告类更名为 `AiofoxCommand`、`AiofoxHelpFormatter`、`AiofoxDeprecationWarning`；启动日志更名为 `std_log_aiofox_info` 并更新为 `aiofox` ASCII Banner。
  - `LICENSE` 保留上游 `Copyright (c) 2022 ihandmine` 并追加 `Copyright (c) 2026 izetaiota`。
- **Python 3.12+ 标准库现代化**：
  - `CoreStats`：`datetime.utcnow()` → `datetime.now(timezone.utc)`。
  - `DependencyInjection.load_all_spider()`：`find_module`/`load_module` → `find_spec`/`module_from_spec`/`exec_module`。
  - `cmdline.py`：`pkg_resources.iter_entry_points` → 标准库 `importlib.metadata.entry_points(group=...)`。
  - 全仓 `asyncio.iscoroutinefunction` → `inspect.iscoroutinefunction`，`events._get_running_loop()` → `asyncio.get_running_loop()`。
  - 清理 Python 2 遗留语法（`class X(object):`、`super(Cls, self)`、`from __future__ import ...`）与 Python 3.7 死代码。
  - 移除 Windows 强制 `WindowsSelectorEventLoopPolicy` 与 `asyncio.sslproto._SSLProtocolTransport` 私有 monkey patch，默认使用 Python 3.12 标准事件循环。
- **现代三方依赖兼容升级**：
  - `HttpxDownloadHandler`（适配 `httpx >= 0.28`）：`proxies=` → `proxy=`/`mounts=`，bytes 请求体改用 `content=`，`cookies` 移至 `AsyncClient(cookies=...)`，响应体改用 `await response.aread()`。
  - `AioHttpDownloadHandler`（适配 `aiohttp >= 3.10`）：`verify_ssl=False` → `ssl=False`，`TCPConnector` 改为异步惰性创建，`timeout` 统一封装为 `aiohttp.ClientTimeout`。
  - `AsyncRedis`（适配 `redis >= 5.0` / `8.x`）：`.close()` → `.aclose()`。
  - 补全 `loguru`、`anti-useragent`、`requests` 至核心安装依赖，精简 `setup.py` 并去除隐式版本号自增。

### Fixed
- 修复 `aiofox/commands/version.py` 原拼写错误 `AIOSPCY` → `AIOFOX`。
- 修复 `aiofox/cmdline.py` 将抽象基类 `BaseRunSpiderCommand` 误显示为空命令 `commands` 的问题。
- 修复模板与示例中的错误 `AioHttpDownloadHandler` 类路径注释/配置。
- 修复既有 4 个单元测试（改用 `unittest.IsolatedAsyncioTestCase`、`aiofox.settings.Settings`、`unittest.TestLoader().loadTestsFromTestCase` 及异步 `sleep` stub）。
