# 从 aioscpy 迁移与 Python 3.12 升级指南

Aiofox fork 自 [ihandmine/aioscpy](https://github.com/ihandmine/aioscpy)（基于 `0.3.13`），已完成品牌重命名（版本号重置为 `0.1.0`）并整体升级适配 **Python 3.12+** 与新一代异步生态依赖。本文档帮助你快速完成存量项目的迁移。

---

## 1. 命名变更对照表

| 类别 | 原 `aioscpy` | 现 `aiofox` |
|---|---|---|
| Python 包名 | `aioscpy` | `aiofox` |
| CLI 命令 | `aioscpy` | `aiofox` |
| 项目配置文件 | `aioscpy.cfg` | `aiofox.cfg` |
| 全局配置路径 | `/etc/aioscpy.cfg`、`~/.aioscpy.cfg`、`c:\aioscpy\aioscpy.cfg` | `/etc/aiofox.cfg`、`~/.aiofox.cfg`、`c:\aiofox\aiofox.cfg` |
| 环境变量 | `AIOSCPY_SETTINGS_MODULE`、`AIOSCPY_PROJECT`、`AIOSCPY_*` | `AIOFOX_SETTINGS_MODULE`、`AIOFOX_PROJECT`、`AIOFOX_*` |
| CLI 插件 Entry Point 分组 | `aioscpy.commands` | `aiofox.commands` |
| 默认 `BOT_NAME` | `"aioscpy"` | `"aiofox"` |
| 命令基类与帮助格式器 | `ASCommand` / `ASHelpFormatter` | `AiofoxCommand` / `AiofoxHelpFormatter` |
| 废弃警告类 | `AioscpyDeprecationWarning` | `AiofoxDeprecationWarning` |
| 配置查找辅助函数 | `closest_aioscpy_cfg` | `closest_aiofox_cfg` |
| 启动 Banner 日志函数 | `std_log_aioscpy_info` | `std_log_aiofox_info` |

---

## 2. 存量项目迁移步骤

### 第 1 步：升级 Python 环境并安装 Aiofox

确保运行环境为 **Python 3.12+**，卸载旧包并安装 `aiofox`：

```shell
pip uninstall -y aioscpy
pip install aiofox
# 或本地源码安装：pip install -e .
```

### 第 2 步：重命名项目配置文件

将项目根目录的 `aioscpy.cfg` 重命名为 `aiofox.cfg`（文件内容格式完全不变）：

```shell
mv aioscpy.cfg aiofox.cfg
```

### 第 3 步：替换代码导入路径

将业务爬虫、中间件、管道和启动脚本中的包导入替换为 `aiofox`：

```python
# 迁移前
from aioscpy.spider import Spider
from aioscpy.http import Request, FormRequest, JsonRequest
from aioscpy.crawler import call_grace_instance
from aioscpy.utils.tools import get_project_settings
from aioscpy.exceptions import DropItem

# 迁移后
from aiofox.spider import Spider
from aiofox.http import Request, FormRequest, JsonRequest
from aiofox.crawler import call_grace_instance
from aiofox.utils.tools import get_project_settings
from aiofox.exceptions import DropItem
```

### 第 4 步：更新 `settings.py` 中的字符串类路径

`settings.py` 中的组件路径以字符串动态加载，**务必全部替换为 `aiofox.` 前缀**：

```python
# 下载器后端
DOWNLOAD_HANDLER = "aiofox.core.downloader.handlers.httpx.HttpxDownloadHandler"
# DOWNLOAD_HANDLER = "aiofox.core.downloader.handlers.aiohttp.AioHttpDownloadHandler"

# 调度器
SCHEDULER = "aiofox.core.scheduler.memory.MemoryScheduler"
# SCHEDULER = "aiofox.core.scheduler.redis.RedisScheduler"

# 统计收集器
STATS_CLASS = "aiofox.libs.statscollectors.MemoryStatsCollector"
```

> 顺便检查是否使用了旧版模板中写错的路径 `*.core.downloader.http.AioHttpDownloadHandler`，正确路径应为 `aiofox.core.downloader.handlers.aiohttp.AioHttpDownloadHandler`。

### 第 5 步：更新环境变量与启动命令

- 将脚本/CI/Docker 中的 `AIOSCPY_*` 环境变量替换为 `AIOFOX_*`。
- 将 CLI 调用由 `aioscpy crawl <spider>` 替换为 `aiofox crawl <spider>`。

---

## 3. Python 3.12 升级与行为变化说明

升级到 Python 3.12+ 时，框架内部同步完成了以下重要兼容改造，请留意对业务代码的潜在影响：

1. **最低 Python 版本要求**：`pyproject.toml` 声明 `requires-python = ">=3.12"`，不再支持 Python 3.8–3.11。
2. **UTC 统计时间戳带时区信息**：
   - `CoreStats` 中 `start_time` 与 `finish_time` 由已弃用的 naive `datetime.utcnow()` 升级为 timezone-aware `datetime.now(timezone.utc)`。
   - 若你的自定义扩展或监控脚本对 `start_time` / `finish_time` 做差值计算，请同样使用 `datetime.now(timezone.utc)`（避免 naive 与 aware datetime 直接相减触发 `TypeError`）。
3. **下载器异常类补全**：
   - `aiofox.exceptions` 新增了 `DownloadError`、`TimeoutError`、`ConnectionError`，`HttpxDownloadHandler` 超时或网络失败时现在会正确抛出这些异常，不再报 `AttributeError`。
4. **`httpx >= 0.28` 适配**：
   - 代理参数由已移除的 `proxies=` 升级为 `proxy=`（字符串）与 `mounts=`（字典）。
   - 请求 `bytes` 主体改传 `content=`、`cookies` 改传至 `AsyncClient(cookies=...)`，消除弃用警告。
5. **`aiohttp >= 3.10` 适配**：
   - `AioHttpDownloadHandler` 不再在 `__init__` 阶段无事件循环时创建 `TCPConnector`，改为在异步调用阶段惰性初始化。
   - 弃用的 `verify_ssl=False` 改为 `ssl=False`，超时数值统一包装为 `aiohttp.ClientTimeout`。
6. **Windows 事件循环变更**：
   - 移除 Python 3.7 遗留分支与 `asyncio.sslproto._SSLProtocolTransport` 私有 monkey patch，Windows 上默认使用 Python 3.12 标准 `ProactorEventLoop`（原生兼容子进程调用与未来 Playwright 扩展）。
7. **Redis 异步关闭**：
   - `AsyncRedis.close()` 内部升级为调用 `redis.asyncio.Redis.aclose()`（适配 `redis>=5.0` / `8.x`）。
8. **模块与命令发现升级**：
   - `DependencyInjection.load_all_spider()` 使用 `find_spec` + `module_from_spec` + `exec_module` 替代 Python 3.12 已移除的 `find_module` / `load_module`。
   - `cmdline.py` 使用标准库 `importlib.metadata.entry_points(group=...)` 替代已弃用的 `pkg_resources`。

---

## 4. 常见迁移问题排查

| 现象 | 原因 | 解决方法 |
|---|---|---|
| `ModuleNotFoundError: No module named 'aioscpy'` | `settings.py`、`DI_*` 或业务代码中仍有遗留的 `aioscpy` 字符串/导入 | 全局搜索 `aioscpy` 替换为 `aiofox` |
| `aiofox` 提示 `no active project`，缺少 `crawl` 命令 | 未将 `aioscpy.cfg` 改为 `aiofox.cfg`，或环境变量仍是 `AIOSCPY_SETTINGS_MODULE` | 重命名为 `aiofox.cfg` 并更新环境变量名 |
| 在 `Spider.custom_settings` 里改了 `DOWNLOAD_HANDLER` 但未生效 | `DI_CREATE_CLS['downloader_handler']` 在 `get_project_settings()` 时已绑定 | 将 `DOWNLOAD_HANDLER` 配置在项目 `settings.py` 或 `AIOFOX_DOWNLOAD_HANDLER` 中 |
| 爬虫抓取完 1 页后没有退出一直在等待 | `SPIDER_IDLE` 被设为 `True` | 单次抓完即退出请设为 `SPIDER_IDLE = False` |
