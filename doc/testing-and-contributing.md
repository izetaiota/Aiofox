# 测试、调试与开发贡献指南

本文档面向 Aiofox 开发者，涵盖测试执行、端到端验证、性能剖析、打包发布规范及开源合规要求。

---

## 1. 开发环境准备

```shell
git clone https://github.com/izetaiota/Aiofox.git
cd Aiofox
python -m venv .venv
source .venv/Scripts/activate   # Windows Git Bash（Linux/macOS 用 .venv/bin/activate）
pip install -e .
```

确认环境版本：

```shell
python --version   # 需 Python 3.12+
aiofox version     # AIOFOX 0.1.0
```

---

## 2. 运行测试与质量检查

### 2.1 单元测试套件

测试目录位于 `tests/`，包含以下测试模块：

| 测试文件 | 覆盖范围 |
|---|---|
| `tests/test_engine_memory_management.py` | `ExecutionEngine.heart_beat` 定期 GC 与异常处理 |
| `tests/test_engine_task_beat.py` | `ExecutionEngine.task_beat` 批量拉取、活跃/空闲节拍与背压 |
| `tests/test_httpx_handler.py` | `HttpxDownloadHandler` 成功请求、bytes `content=`、代理（str/dict）与异常映射 |
| `tests/test_adaptive_concurrency.py` | `AdaptiveConcurrencyMiddleware` 耗时统计、动态调并发与上下限保护 |
| `tests/test_py312_upgrade.py` | Python 3.12 升级、打包元数据、`CoreStats` UTC、`AioHttpDownloadHandler`、`AsyncRedis.aclose`、`cmdline`、`find_spec`、`AIOFOX_*` 环境变量与 `aiofox.cfg` 回归测试 |
| `tests/test_downloader_slots.py` | 按域名划分的下载 Slot、浏览器 Slot 与页面并发上限、`download_slot` 分组、Slot 延迟、运行期并发调整与请求路由 |
| `tests/test_dupefilter.py` | 请求指纹、`MemoryDupeFilter`、调度器去重（`dont_filter`、统计、关闭时在途请求回队） |
| `tests/test_retry_middleware.py` | `RetryMiddleware` 的状态码 / 异常重试、指数退避、`Retry-After` 与放弃规则 |
| `tests/test_playwright_pool.py` | 用假 Playwright 测试 `BrowserPool` 与 `PlaywrightDownloadHandler`：上下文复用与回收、崩溃重启、会话上下文、资源拦截、等待与错误映射 |
| `tests/test_feed_export.py` | `Item` / `Field` 校验、JSON Lines / CSV 导出器、`FeedExporter` 与 CLI 导出选项 |
| `tests/test_cli_commands.py` | `aiofox new`、`aiofox run` 与 `-L` / `--logfile` / `--nolog` 日志选项 |
| `tests/test_crawl_e2e.py` | 通过真实 `CrawlerProcess` 对本地 HTTP 服务做端到端抓取（去重、重试、导出、自适应并发、普通回调），以及真实浏览器抓取 |

运行全部测试（建议开启 `-W default` 检查弃用警告）：

```shell
python -W default -m tests.run_tests
```

全套约 80 秒：端到端抓取每个都要等待引擎 5 秒心跳判定空闲。其中两个真实浏览器用例需要 `pip install "aiofox[playwright]" && python -m playwright install chromium`，未安装时自动跳过，其余用例不依赖 Playwright。

运行单个测试文件：

```shell
python -W default -m unittest tests/test_py312_upgrade.py -v
```

生成测试覆盖率报告（需安装 `coverage`）：

```shell
pip install coverage
coverage run -m tests.run_tests
coverage report
coverage html
```

### 2.2 全仓语法与转义告警检查

Python 3.12 对无效转义字符会抛出 `SyntaxWarning`，提交前建议运行：

```shell
python -W error::SyntaxWarning -m compileall -q aiofox cegex example tests start.py setup.py
```

### 2.3 端到端冒烟验证

```shell
# 1. 单文件爬虫（默认 HttpxDownloadHandler）
python -W default example/single_quotes.py

# 2. 项目模式爬虫（验证 aiofox.cfg 与 find_spec 加载）
cd example/project_quotes
aiofox crawl quotes

# 3. 切换为 AioHttpDownloadHandler 验证
AIOFOX_DOWNLOAD_HANDLER="aiofox.core.downloader.handlers.aiohttp.AioHttpDownloadHandler" \
  python -W default example/single_quotes.py

# 4. HTTP 与浏览器混合抓取，并导出 JSON Lines（需 pip install "aiofox[playwright]" 与 chromium）
aiofox runspider example/hybrid_quotes.py -o quotes.jsonl -L INFO
```

---

## 3. 性能剖析与调试

### 3.1 使用 `--profile` 进行 CPU 剖析

所有 `aiofox` CLI 命令均支持 `--profile FILE`：

```shell
aiofox crawl quotes --profile crawl.prof
python -m pstats crawl.prof
```

### 3.2 排查背压与并发状态

在 `LOG_LEVEL = "DEBUG"` 下，`ExecutionEngine.heart_beat` 每 5 秒输出一行实时状态：

```text
<logstats: quotes> pid: 14476, transferring: 4, queue: 12, active: 0, ingress: 16, scraper-active: 2, scraper-queue: 0, scraper-size: 24576
```

- `transferring`：正在网络传输中的请求数
- `queue`：各下载 Slot 中排队待发的请求数之和
- `active`：已进入下载器但尚未完成的请求数（`transferring + queue`，达到 `CONCURRENT_REQUESTS` 触发背压）
- `ingress`：引擎层面正在流转中的请求总数
- `scraper-size`：解析器中积压的响应体总字节数（超过 `SCRAPER_SLOT_MAX_ACTIVE_SIZE` 触发背压）

---

## 4. 打包与版本发布

项目采用标准 **PEP 621** 打包配置：

- 元数据单一配置源：`pyproject.toml`（动态读取 `aiofox/VERSION`）
- 兼容入口：`setup.py`（仅调用 `setuptools.setup()`）
- 静态资源清单：`MANIFEST.in`（确保 `aiofox/VERSION` 与 `aiofox/templates/` 随源码包 `sdist` 一起打包）

本地构建分发包：

```shell
pip install build twine
python -m build
twine check dist/*
```

更新版本号只需修改 `aiofox/VERSION`（例如改为 `0.1.1`），重新构建即可，构建过程不会自动篡改版本号。

---

## 5. 编写测试与贡献规范

1. **新增异步测试**：请继承 `unittest.IsolatedAsyncioTestCase`（不要把 `async def test_*` 写在普通 `unittest.TestCase` 中）。
2. **使用真实 `Settings` 对象**：测试配置相关逻辑请使用 `aiofox.settings.Settings({...})`，避免向内置 `dict` 动态挂载属性。
3. **新增测试纳入入口**：新增 `tests/test_*.py` 后请同步注册到 `tests/run_tests.py`。
4. **Python 3.12 编码风格**：
   - 使用标准 `datetime.now(timezone.utc)` 而非 `datetime.utcnow()`
   - 使用 `inspect.iscoroutinefunction` 而非 `asyncio.iscoroutinefunction`
   - 不使用 Python 2 遗留语法（`class X(object):`、`super(Cls, self)`、`from __future__ import ...`）
   - 若新增非 `.py` 包内静态文件，请同步更新 `MANIFEST.in` 与 `pyproject.toml` 中的 `[tool.setuptools.package-data]`
5. **开源协议合规**：本项目采用 MIT 协议并 fork 自 `ihandmine/aioscpy`，修改与分发时请保留 `LICENSE` 中上游原作者与本项目的版权声明。
