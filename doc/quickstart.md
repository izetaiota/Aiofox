# 快速入门与开发指南

本指南覆盖 Aiofox 的安装、CLI 命令、项目结构、配置文件及 Spider/Request/Response 核心开发用法。

---

## 1. 环境要求与安装

- **Python 版本**：`>= 3.12`（已在 Python 3.12.9 验证）
- **操作系统**：Linux、Windows、macOS、BSD

### 1.1 推荐：创建虚拟环境并本地可编辑安装

```shell
git clone https://github.com/izetaiota/Aiofox.git
cd Aiofox

python -m venv .venv
# Git Bash / Linux / macOS
source .venv/Scripts/activate      # Windows Git Bash
# source .venv/bin/activate        # Linux / macOS
# .venv\Scripts\Activate.ps1       # Windows PowerShell

pip install -e .
```

### 1.2 安装方式与可选依赖组

`pyproject.toml` 定义了以下依赖分组：

| 安装命令 | 包含的额外依赖 | 适用场景 |
|---|---|---|
| `pip install aiofox` | `aiohttp`, `httpx`, `requests`, `anti-header`, `anti-useragent`, `w3lib`, `parsel`, `PyDispatcher`, `redis`, `anyio`, `ujson`, `loguru` | 默认完整核心运行环境 |
| `pip install "aiofox[httpx]"` | `httpx[http2]>=0.23.0` | 需要 HTTP/2 支持的 `HttpxDownloadHandler` |
| `pip install "aiofox[aiohttp]"` | `aiohttp`, `cryptography` | `AioHttpDownloadHandler` |
| `pip install "aiofox[requests]"` | `requests` | `RequestsDownloadHandler` |
| `pip install "aiofox[curl_cffi]"` | `curl_cffi` | 使用浏览器 TLS 指纹模拟的 `CurlCffiDownloadHandler` |
| `pip install "aiofox[pyhttpx]"` | `pyhttpx` | `PyHttpxDownloadHandler` |
| `pip install "aiofox[socks]"` | `httpx[socks]`, `requests[socks]`, `aiohttp-socks` | `socks5://` / `socks5h://` 代理（httpx、requests、aiohttp 处理器；curl_cffi 处理器原生支持，见[代理池与反爬检测](./anti-block.md)） |
| `pip install "aiofox[rabbitmq]"` | `pika` | 使用 RabbitMQ 队列模块 |
| `pip install "aiofox[playwright]"` | `playwright` | 渲染 JS 页面的浏览器下载后端（装完还需执行 `playwright install chromium` 下载浏览器内核，见 [Playwright 浏览器渲染](./playwright.md)） |
| `pip install "aiofox[images]"` | `Pillow>=10` | `ImagesPipeline` 的缩略图生成与尺寸过滤（见 [文件与图片管道](./pipelines.md)） |
| `pip install "aiofox[mongodb]"` | `pymongo>=4.6` | `MongoPipeline`，把 Item 存进 MongoDB（见 [数据库管道](./databases.md)） |
| `pip install "aiofox[mysql]"` | `pymysql>=1.1` | `MySQLPipeline`，把 Item 存进 MySQL（见 [数据库管道](./databases.md)） |
| `pip install "aiofox[dev]"` | `mypy>=2.4`, `ruff`, `fakeredis[lua]>=2.24`, `Pillow>=10`, `prometheus_client`, `httpx[socks]`, `requests[socks]`, `aiohttp-socks` | 开发环境：静态检查、类型检查与测试（见 [测试、调试与开发贡献指南](./testing-and-contributing.md)） |
| `pip install "aiofox[all]"` | `cryptography`, `httpx[http2]>=0.23.0`, `curl_cffi`, `pika` | 安装全部 HTTP 后端与消息队列依赖（不含 `playwright`、`images`、`mongodb`、`mysql`、`pyhttpx`、`socks`，按需单独安装） |

### 1.3 验证安装

```shell
aiofox version
# 输出：AIOFOX 0.3.0

aiofox -h
```

---

## 2. CLI 命令参考

Aiofox 安装后会注册命令行入口 `aiofox`（也可通过 `python -m aiofox` 调用）。

### 2.1 子命令总览

| 命令 | 语法 | 需要项目目录 | 说明 |
|---|---|---|---|
| `startproject` | `aiofox startproject <project_name> [project_dir]` | 否 | 生成标准 Aiofox 项目脚手架 |
| `new` | `aiofox new <project_name> [project_dir]` | 否 | `startproject` 的快捷写法 |
| `newplugin` | `aiofox newplugin <name> [project_dir]` | 否 | 从模板生成一个可 `pip install` 的插件包（默认建在 `aiofox-<name>/`），见 [插件](./plugins.md) |
| `genspider` | `aiofox genspider [options] <name> [domain]` | 否（项目内写入 `spiders/`） | 根据模板生成爬虫（默认 `basic` 模板），从 `domain` 开始抓取 |
| `onespider` | `aiofox onespider [options] <name> [domain]` | 否 | 生成可独立运行的单文件爬虫（默认 `crawl` 模板），从 `domain` 开始抓取 |
| `crawl` | `aiofox crawl [options] <spider>` | **是** | 在项目目录中按 `Spider.name` 启动爬虫 |
| `runspider` | `aiofox runspider [options] <spider_file>` | 否 | 直接运行单个 `.py` 爬虫文件，无需创建项目 |
| `run` | `aiofox run [options] [<spider_file> \| <spider>]` | 否 | 传入 `.py` 文件时等同 `runspider`；传入爬虫名时等同 `crawl`；在只有一个爬虫的项目目录中不带参数可直接运行 |
| `shell` | `aiofox shell [options] [url]` | 否 | 抓取一个 URL（或用 `--snapshot` 打开离线快照）并进入带完整抓取上下文的交互式控制台，试选择器（见 [调试工具](./debugging.md)） |
| `list` | `aiofox list` | **是** | 列出项目内全部爬虫名，每行一个，按名称排序 |
| `plugins` | `aiofox plugins` | 否 | 列出已安装的插件和每个插件登记的中间件、管道、扩展与设置；在项目目录内还标出哪些已被 `PLUGINS` 启用（见 [插件](./plugins.md)） |
| `nodes` | `aiofox nodes [spider] [--watch] [--json]` | 否 | 从 Redis 读出各抓取节点报告的进度（节点以 `NODE_STATUS_ENABLED` 打开报告）：按爬虫列出每个节点的主机、分片、状态、页数、Item 数与失败数；连接取 `REDIS_URI` / `REDIS_TCP` 设置（见 [分布式分片与节点状态](./distributed.md)） |
| `web` | `aiofox web [--host ADDRESS] [--port PORT] [--no-browser]` | **是** | 打开项目的 Web UI：在浏览器里启动、观察和停止爬虫，默认监听 `127.0.0.1:8090` 并打开浏览器，登录的账号和密码默认都是 `aiofox`（见 [Web UI](./webui.md)） |
| `version` | `aiofox version [-v]` | 否 | 打印当前 Aiofox 版本号 |

### 2.2 常用选项

**全局选项（所有子命令通用）**：

| 选项 | 说明 |
|---|---|
| `-s NAME=VALUE`, `--set NAME=VALUE` | 命令行覆盖配置项（可重复多次，优先级最高 `cmdline=40`） |
| `-L LEVEL`, `--loglevel LEVEL` | 设置日志级别（`TRACE`/`DEBUG`/`INFO`/`WARNING`/`ERROR`/`CRITICAL`） |
| `--logfile FILE` | 启用文件日志并指定日志文件路径 |
| `--nolog` | 禁用日志输出 |
| `--profile FILE` | 使用 `cProfile` 采集性能数据并写入 `FILE` |
| `--pidfile FILE` | 将当前进程 PID 写入 `FILE` |

**爬虫运行命令专属选项（`crawl` / `runspider` / `run`）**：

| 选项 | 说明 |
|---|---|
| `-a NAME=VALUE` | 传入 Spider 初始化参数（可重复），注入到 Spider 实例属性中 |
| `-o FILE`, `--output FILE` | 把通过 Pipeline 的 Item **追加**写入 `FILE`（可重复）。格式按扩展名推断：`.json` / `.jsonl` / `.jl` / `.ndjson` 为 JSON Lines，`.csv` 为 CSV；`-` 表示标准输出 |
| `-O FILE`, `--overwrite-output FILE` | 同 `-o`，但覆盖已有文件 |
| `-t FORMAT`, `--output-format FORMAT` | 指定导出格式（`jsonlines` 或 `csv`）；扩展名无法推断或输出到标准输出时必填 |

```shell
aiofox crawl quotes -o quotes.jsonl -O quotes.csv
aiofox runspider single_quotes.py -o - -t jsonlines   # 导出到标准输出
```

**代码生成命令专属选项（`genspider` / `onespider`）**：

| 选项 | 说明 |
|---|---|
| `-l`, `--list` | 列出所有可用模板（内置 `basic`、`crawl`） |
| `-d TEMPLATE`, `--dump TEMPLATE` | 将指定模板源码打印到终端 |
| `-t TEMPLATE`, `--template TEMPLATE` | 指定模板名称（`genspider` 默认 `basic`，`onespider` 默认 `crawl`） |
| `--force` | 目标文件已存在时强制覆盖 |

`<name>` 后面可以跟一个要抓取的域名或完整 URL，它成为生成爬虫的 `start_urls`：`aiofox genspider quotes quotes.toscrape.com` 得到 `start_urls = ['https://quotes.toscrape.com/']`；不带域名时从 `https://example.com/` 开始。生成的爬虫不用修改就能运行——`basic` 模板每个页面产出一条含 `url` 与 `title` 的 Item——把 `start_urls` 和 `parse` 换成你自己的页面与选择器即可。

**调试与检查命令（`shell` / `list`）**：

```shell
aiofox shell https://quotes.toscrape.com/page/2/   # 抓一页，在控制台里试选择器
aiofox shell --snapshot snapshots/3f9a….pickle     # 不联网，离线打开一份快照
aiofox list                                        # 列出项目里的爬虫名
```

- `shell` 把响应绑定为 `response`，并提供 `fetch(url)`（经引擎再抓一页，`browser=True` 用 Playwright 渲染）、`view(response)`（浏览器里打开）、`await_(coro)` 等助手；`-c CODE` 可非交互执行一段代码，便于写进脚本。它不抓取任何东西：忽略 `JOBDIR`，既不读取也不清掉进行中的抓取状态。
- `list` 只在项目目录内可用，项目外执行报 `UsageError`。

选项与更多用法（`--spider`、`--browser`、stdin 管道等）见[调试工具](./debugging.md)。

---

## 3. 项目结构与 `aiofox.cfg`

执行 `aiofox startproject myproject` 后，会生成如下目录结构：

```text
myproject/
├── __init__.py
├── aiofox.cfg        # 项目识别与配置入口
├── middlewares.py    # 自定义下载器中间件
├── pipelines.py      # 自定义数据管道
├── settings.py       # 项目配置文件
├── spiders/
│   ├── __init__.py
│   └── myspider.py   # 执行 aiofox genspider myspider 后生成
└── start.py          # Python 代码启动入口示例
```

### `aiofox.cfg` 配置说明

```ini
[package_env]
path = ../

[settings]
default = settings

[deploy]
#url = http://localhost:6800/
project = myproject
```

- `[settings]`：将项目名（默认 `default`，可通过环境变量 `AIOFOX_PROJECT` 切换）映射到 Python settings 模块路径。
- `[package_env]`：可选，将 `path` 追加到 `sys.path`。
- **配置文件查找顺序**（由 `aiofox.utils.tools.get_sources()` 决定，后者覆盖前者）：
  1. `/etc/aiofox.cfg`
  2. `c:\aiofox\aiofox.cfg`
  3. `$XDG_CONFIG_HOME/aiofox.cfg`（默认 `~/.config/aiofox.cfg`）
  4. `~/.aiofox.cfg`
  5. 从当前工作目录逐级向上查找到的最近一个 `aiofox.cfg`（`closest_aiofox_cfg()`）

---

## 4. 两种开发与运行方式

### 4.1 方式一：标准项目模式

```shell
# 1. 创建项目
aiofox startproject quotes_proj
cd quotes_proj

# 2. 创建爬虫（从 quotes.toscrape.com 开始；生成的爬虫可以先直接运行，再改 parse）
aiofox genspider quotes quotes.toscrape.com

# 3. 运行爬虫
aiofox crawl quotes -o quotes.jsonl

# 也可通过命令行覆盖参数和配置
aiofox crawl quotes -a category=humor -s CONCURRENT_REQUESTS=8 -L INFO
```

也可以通过项目内的 `start.py` 以编程方式运行：

```python
from aiofox.crawler import call_grace_instance
from aiofox.utils.tools import get_project_settings


def run_by_name():
    process = call_grace_instance("crawler_process", get_project_settings())
    process.crawl("quotes", path="./spiders")
    process.start()


def run_all_spiders():
    process = call_grace_instance("crawler_process", get_project_settings())
    process.load_spider(path="./spiders", spider_like="")
    process.start()


if __name__ == "__main__":
    run_by_name()
```

### 4.2 方式二：单文件爬虫脚本

适用于快速验证或轻量任务，无需 `aiofox.cfg`：

```shell
aiofox onespider single_quotes
python single_quotes.py
# 或者
aiofox runspider single_quotes.py
```

单文件爬虫示例（参考仓库 `example/single_quotes.py`）：

```python
from pprint import pformat
from anti_header import Header
from aiofox.spider import Spider


class SingleQuotesSpider(Spider):
    name = "single_quotes"
    custom_settings = {
        "SPIDER_IDLE": False,
    }
    start_urls = [
        "https://quotes.toscrape.com/",
    ]

    async def process_request(self, request):
        request.headers = Header(
            url=request.url, platform="windows", connection=True
        ).random
        return request

    # Timeouts, connection errors and 5xx / 429 responses are retried
    # automatically by the built-in RetryMiddleware (RETRY_* settings).

    async def parse(self, response):
        for quote in response.css("div.quote"):
            yield {
                "author": quote.xpath("span/small/text()").get(),
                "text": quote.css("span.text::text").get(),
            }

        next_page = response.css('li.next a::attr("href")').get()
        if next_page is not None:
            yield response.follow(next_page, callback=self.parse)

    async def process_item(self, item):
        self.logger.info("{item}", item=pformat(item))


if __name__ == "__main__":
    SingleQuotesSpider().start()
```

---

## 5. Spider 生命周期与内置钩子

`aiofox.spider.Spider` 自动通过依赖注入获得了 `self.di` 和 `self.logger` 属性。

### 5.1 核心属性与方法

| 成员 | 类型 | 说明 |
|---|---|---|
| `name` | `str` | 爬虫唯一名称（必填），用于 CLI 发现、日志与 Redis 队列 key 命名 |
| `start_urls` | `list[str]` | 初始 URL 列表，默认由 `start_requests()` 转为 `Request(url, dont_filter=True)` |
| `custom_settings` | `dict \| None` | 爬虫级配置覆盖字典（优先级 `spider=30`） |
| `start_requests(self)` | `async def` | 异步生成器，产出初始 `Request` / `FormRequest` / `JsonRequest` |
| `parse(self, response)` | `async def` | 默认响应解析回调，可 `yield` 字典（Item）、新的 `Request` 或 `None` |
| `closed(self, reason)` | `def`（可选） | 爬虫关闭时自动调用的回调钩子，接收关闭原因 `reason` |
| `log(self, message, level='DEBUG', **kw)` | `def` | 封装 `self.logger.log()` 的快捷日志方法 |
| `Spider.start()` | `@classmethod` | 独立启动当前爬虫的便捷入口 |

### 5.2 Spider 级快捷中间件/管道钩子

除在 `settings.py` 中配置全局中间件和 Pipeline 外，Aiofox 还支持直接在 Spider 类上定义以下同步或异步方法（特别适合单文件脚本）：

- `process_request(self, request)`：在下载器中间件之后、真正发起 HTTP 请求之前执行。返回 `None` 或 `Request` 继续下载，返回 `Response` 直接短路返回。
- `process_response(self, request, response)`：在下载器中间件 `process_response` 之后执行。返回 `Response` 进入解析，返回 `Request` 重新入队——需先设置 `request.dont_filter = True`，否则会被去重过滤器判定为重复而丢弃；若某个中间件已经返回了 `Request`（如内置重试），本钩子不会再被调用。
- `process_exception(self, request, exc)`：下载抛出异常且**没有**中间件把它转换成 `Response` / `Request` 时执行。超时、连接错误与 429 / 5xx 已由内置 `RetryMiddleware` 处理，一般无需再手动重试。
- `process_item(self, item)`：在全局 `ITEM_PIPELINES` 处理完 Item 之后执行。

> 注意：`SPIDER_IDLE` 默认配置在 `default_settings.py` 中为 `False`（队列空闲即自动关闭爬虫）；但在 `Spider.spider_idle()` 中若未显式设置或设为 `True`，会抛出 `DontCloseSpider` 使爬虫常驻等待（常用于 Redis 分布式消费模式）。

---

## 6. Request 与 Response API

### 6.1 请求对象

位于 `aiofox.http`：

- **`Request(url, callback=None, method='GET', headers=None, body=None, json=None, cookies=None, meta=None, encoding='utf-8', priority=0, dont_filter=False, errback=None, flags=None, cb_kwargs=None)`**
  - `priority`：整数优先级，数值越大在 Redis 优先级队列中越先被取出（内部按 `-priority` 存入 ZSET）。
  - `meta`：字典，用于传递请求上下文：代理（`proxy`）、TLS 指纹开关（`TLS_CIPHERS`）、浏览器渲染开关（`playwright`，见 [Playwright 浏览器渲染](./playwright.md)）、浏览器会话隔离（`session_id`）、下载 Slot 分组键（`download_slot`）、关闭重试（`dont_retry`）等。
  - `cb_kwargs`：额外关键字参数字典，会解包传入 `callback(response, **cb_kwargs)`。
  - `copy()` / `replace(**kwargs)`：复制或基于当前请求构造新请求。
- **`FormRequest(url, formdata={...}, ...)`**：当传入 `formdata` 且未指定 `method` 时自动设为 `POST`，并设置 `Content-Type: application/x-www-form-urlencoded`。
- **`JsonRequest(url, jsondata={...}, ...)`**：当传入 `jsondata` 且未指定 `method` 时自动设为 `POST`，并设置 `Content-Type: application/json`。

```python
from aiofox import call_grace_instance
from aiofox.http import Request, FormRequest, JsonRequest

# GET 请求
req = Request("https://httpbin.org/get", callback=self.parse, meta={"proxy": "http://127.0.0.1:7890"})

# 表单 POST
form_req = call_grace_instance(
    FormRequest,
    "https://httpbin.org/post",
    formdata={"key": "value"},
    callback=self.parse_post,
)

# JSON POST
json_req = call_grace_instance(
    JsonRequest,
    "https://httpbin.org/post",
    jsondata={"page": 1, "size": 20},
    callback=self.parse_json,
)
```

### 6.2 响应对象（`TextResponse`）

默认 DI 注入的响应类为 `aiofox.http.TextResponse`（继承自 `Response`），支持：

| 属性 / 方法 | 说明 |
|---|---|
| `response.url` / `response.status` / `response.headers` / `response.cookies` | 响应基础元数据 |
| `response.body` | 原始字节体（`bytes`） |
| `response.text` | 自动检测编码并解码后的字符串（`str`） |
| `await response.json` | 异步属性，兼容 `httpx`/`aiohttp`/`requests` 底层响应解析 JSON |
| `response.css(query)` | 基于 `parsel.Selector` 的 CSS 选择器，支持 `.get()` / `.getall()` |
| `response.xpath(query, **kwargs)` | 基于 `parsel.Selector` 的 XPath 选择器 |
| `response.urljoin(url)` | 将相对链接拼接为完整绝对 URL |
| `response.follow(url, callback=None, ...)` | 构造跟进请求，支持相对 URL 或 `parsel.Selector`（如 `<a>` / `<link>` 节点） |
| `response.follow_all(urls=None, css=None, xpath=None, ...)` | 批量构造跟进请求生成器（`urls`、`css`、`xpath` 三选一） |
| `response.meta` / `response.cb_kwargs` | 访问关联 `request` 的 `meta` 和 `cb_kwargs` |
| `response._response` | 访问底层 HTTP 客户端原始响应对象 |

### 6.3 cURL 命令转请求参数工具

`aiofox.utils.curl.curl_to_request_kwargs(curl_command)` 可将浏览器 DevTools 复制的 cURL 命令解析为构造 `Request` 所需的参数字典（注意：返回的 `headers` 字段为 `list[tuple[str, str]]`，建议按需转换为 `dict`）：

```python
from aiofox.utils.curl import curl_to_request_kwargs
from aiofox.http import Request

kwargs = curl_to_request_kwargs("curl 'https://httpbin.org/get' -H 'Accept: application/json'")
if "headers" in kwargs:
    kwargs["headers"] = dict(kwargs["headers"])
req = Request(**kwargs)
```

---

## 7. 仓库内置示例脚本索引

仓库根目录自带以下可直接参考或运行的示例：

| 路径 | 说明 |
|---|---|
| `example/single_quotes.py` | 单文件爬虫完整示例：展示 `anti_header` 请求头、分页跟进与 Spider 级钩子 |
| `example/hybrid_quotes.py` | HTTP 与浏览器混合抓取：列表页走 HTTP、详情页走 Playwright 渲染，带会话隔离与 JSONL 导出（见 [Playwright 浏览器渲染](./playwright.md)） |
| `example/auto_routing_quotes.py` | 自动路由到浏览器：`AUTO_BROWSER_MISSING_SELECTORS` 把需要 JS 的页面自动送进 Playwright 渲染并保存整页截图（见 [内置中间件与缓存](./middlewares.md)） |
| `example/login_quotes.py` | 登录：取出表单里的 CSRF 令牌，用 `FormRequest` 提交，带着会话 Cookie 抓取（`COOKIES_ENABLED`，见[实战场景示例手册 §14](./examples.md)） |
| `example/ajax_quotes.py` | JSON 接口：读 `/api/quotes`，翻页信息来自返回的 JSON（见[实战场景示例手册 §15](./examples.md)） |
| `example/proxy_pool_quotes.py` | 代理池：每个请求经池里的代理发出，被站点拒绝的页面换代理重抓（见[代理池与反爬检测](./anti-block.md)） |
| `example/boss_zhipin.py` | 另一个站点的 Playwright 示例：BOSS 直聘的职位列表在一段 JavaScript 质询之后——整次抓取共用一个浏览器会话，页面动作在滚动加载时截下接口返回的 JSON，解析回落到 CSS 选择器，要求验证的页面由反爬检测标记 |
| `example/redis_workers/` | 多进程共享 Redis 队列：`quotes_worker.py` 每个 worker 进程跑一份，`feeder.py` 从外部投递种子请求（见[实战场景示例手册 §16](./examples.md)） |
| `example/redis_shards/` | 分片抓取：每片一个队列、一个节点负责，`quotes_shard.py` 每个节点跑一份并给自己的编号，`feeder.py` 往各片的队列投递（见[分布式分片与节点状态](./distributed.md)） |
| `example/project_quotes/` | 标准项目模式完整示例（含 `aiofox.cfg`、`settings.py`、`spiders/quotes.py`、`start.py`） |
| `cegex/baidu.py` | 切换 `RequestsDownloadHandler` 与 `TLS_CIPHERS` 的演示脚本 |
| `cegex/httpbin.py` | 异步解析 JSON（`await response.json`）与并发控制示例 |
| `cegex/httpbin_post.py` | 使用 `FormRequest` / `JsonRequest` 发起 POST 请求的示例 |
| `cegex/ja3.py` | 使用 `AioHttpDownloadHandler` + `TLS_CIPHERS` 测试 JA3 指纹的示例 |
| `start.py` | 通过 `CrawlerProcess` 编程式加载 `cegex/` 目录爬虫的启动示例 |
