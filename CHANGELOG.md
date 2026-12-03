# Changelog

本项目变更记录遵循 [Keep a Changelog](https://keepachangelog.com/zh-CN/1.1.0/) 规范，版本号遵循语义化版本（Semantic Versioning）。

---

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
