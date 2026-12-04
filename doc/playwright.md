# Playwright 浏览器渲染

Aiofox 内置基于 [Playwright](https://playwright.dev/python/) 的浏览器下载后端：同一个爬虫里，静态页面照常走 HTTP 下载器，只有需要执行 JavaScript 的请求才交给浏览器。路由按请求粒度切换，用 `request.meta["playwright"] = True` 标记即可，不需要另写一套"浏览器爬虫"。

完整可运行的示例见仓库根目录的 [`example/hybrid_quotes.py`](../example/hybrid_quotes.py)。

---

## 1. 安装

`playwright` 是可选依赖，不安装时 Aiofox 的其余功能不受影响：

```shell
pip install "aiofox[playwright]"
python -m playwright install chromium
```

第二条命令下载浏览器内核（Chromium 约 300 MB，装到用户目录的 `ms-playwright/` 下）。网络受限时可先设置 `PLAYWRIGHT_DOWNLOAD_HOST` 指向镜像源再执行。

未安装 `playwright` 包、或装了包但没下载内核时，浏览器请求会以 `NotConfigured` 失败并在日志里给出明确的安装提示（见 [FAQ Q16](./faq.md)），不会退回 HTTP 下载器悄悄抓到空页面。

---

## 2. 快速上手

```python
from aiofox.http import Request
from aiofox.spider import Spider


class JsQuotesSpider(Spider):
    name = "js_quotes"
    start_urls = ["https://quotes.toscrape.com/js/"]  # 页面内容由脚本生成，纯 HTTP 抓到的是空的

    async def start_requests(self):
        # 默认的 start_requests() 不带 meta，这里自己构造请求
        yield Request(self.start_urls[0], meta={"playwright": True})

    async def parse(self, response):
        # response 已经是浏览器执行完脚本后的 DOM
        for quote in response.css("div.quote"):
            yield {
                "text": quote.css("span.text::text").get(),
                "author": quote.css("small.author::text").get(),
            }
        next_page = response.css("li.next a::attr(href)").get()
        if next_page is not None:
            # 翻页请求同样需要标记
            yield response.follow(next_page, meta={"playwright": True})
```

```shell
aiofox runspider js_quotes.py -o quotes.jsonl -L INFO
```

`meta["playwright"]` 必须在**构造请求时**设置（`start_requests()`、`response.follow(..., meta=...)` 或回调里 `yield Request(...)`），因为下载器据此选择下载 Slot 与处理器。

---

## 3. 工作原理

### 3.1 按请求路由

```
                 ┌──────────────────────────── Downloader ────────────────────────────┐
   Request ────► │ meta["playwright"] 为假 ──► Slot "<host>"          ──► HTTP 处理器    │ （DOWNLOAD_HANDLER）
                 │ meta["playwright"] 为真 ──► Slot "playwright:<host>" ──► Playwright 处理器 │
                 └──────────────────────────────────────────────────────────────────────┘
                                                                          │
                                               BrowserPool（每个爬虫一个）    ▼
                                               ┌─────────────── 一个浏览器实例 ───────────────┐
                                               │ 匿名上下文池（复用，最多 PLAYWRIGHT_MAX_CONTEXTS 个）│
                                               │ 会话上下文（每个 session_id 一个，抓取期间常驻）      │
                                               └───────────────────────────────────────────────┘
```

- 浏览器请求与同一域名的 HTTP 请求**互不排队**：浏览器请求使用独立的 `playwright:<host>` Slot，`DOWNLOAD_DELAY` 对两个 Slot 分别计时。
- 浏览器处理器与浏览器池都是**懒加载**的：第一个浏览器请求出现时才导入 Playwright、启动浏览器；整个抓取没有任何浏览器请求时，开销为零。浏览器随下载器在爬虫结束时关闭。
- 浏览器请求走**同一条下载中间件链**：重试、统计、自适应并发对它同样生效。

### 3.2 一个请求的生命周期

1. 从池中取一个 `BrowserContext`（匿名请求复用空闲上下文；带 `session_id` 的请求使用专属上下文，见第 5 节；带 Cookie 或代理的匿名请求使用一次性上下文）。
2. 新开页面；若启用了资源拦截，注册 `page.route('**/*', ...)`。
3. `page.goto(url, wait_until=..., timeout=...)`；按需等待选择器出现（见第 4 节）。
4. 按需执行页面动作（见 3.3），然后按需截图（见 3.4）。
5. 读取主文档响应的状态码与响应头、`page.content()`（渲染后的完整 HTML）、上下文中的全部 Cookie，然后关闭页面。
6. 把上下文还给池子（一次性的上下文直接关闭），构造响应交给引擎。

得到的 `TextResponse` 可以照常使用 `css()` / `xpath()`：

| 属性 | 浏览器响应中的含义 |
|---|---|
| `response.text` / `response.body` | **渲染后**的 DOM（`page.content()`），不是原始 HTML |
| `response.url` | 跳转后的最终 URL |
| `response.status` / `response.headers` | 主文档响应的状态码与响应头（重复头以 `, ` 合并） |
| `response.cookies` | 该上下文中的全部 Cookie（含脚本写入的） |
| `response.flags` | 包含 `"playwright"`，可据此判断响应来源 |

### 3.3 页面交互：点击、填表、滚动

`meta["playwright_page_action"]` 让浏览器在读取页面之前先做一串动作。用声明式的写法不需要了解 Playwright：

```python
yield Request(url, meta={
    "playwright": True,
    "playwright_page_action": [
        {"fill": ["#keywords", "aiofox"]},   # 往输入框里填内容
        {"press": "Enter"},                  # 按键
        {"wait_for": ".result"},             # 等这个选择器出现
        {"scroll": 800},                     # 向下滚动（像素）
        {"wait": 500},                       # 再等 500 毫秒
    ],
})
```

| 步骤 | 作用 | 对应的 Playwright 调用 |
|---|---|---|
| `{"click": 选择器}` | 点击 | `page.click()` |
| `{"fill": [选择器, 值]}` | 填写输入框 | `page.fill()` |
| `{"press": 按键}` | 按键，如 `"Enter"`、`"ArrowDown"` | `page.keyboard.press()` |
| `{"scroll": 像素}` | 像滚轮一样向下滚动（负数向上） | `page.mouse.wheel()`，并等滚动停稳 |
| `{"wait_for": 选择器}` | 等元素出现 | `page.wait_for_selector()` |
| `{"wait": 毫秒}` | 等一段时间 | `page.wait_for_timeout()` |

只有一步时可以不写列表，直接写 `{"click": "#more"}`。动作按顺序执行，发生在 `playwright_wait_for` 等待**之后**、截图与读取页面**之前**。

需要更复杂的操作时传一个可调用对象，它接收 Playwright 的 `page`，可以是协程函数：

```python
async def open_menu(page):
    await page.hover("#menu")
    await page.click("#menu a:nth-child(2)")

yield Request(url, meta={"playwright": True, "playwright_page_action": open_menu})
```

> **可调用对象必须能被序列化。** 请求经过调度队列时会被 pickle，lambda 与闭包无法入队：请用模块级的函数。写错了的声明式步骤（不认识的动作名、参数个数不对）会让该请求以 `DownloadError` 失败，错误信息里写明原因。

**时间预算。** 导航、等待、页面动作与截图共用一个时间预算：默认是 `PLAYWRIGHT_PAGE_TIMEOUT`（30 秒），每个请求可以用 `meta["playwright_timeout"]`（秒）单独设置。预算耗尽时请求以 `TimeoutError` 失败，交给内置重试。`wait` 一步最多等到预算用完。

### 3.4 截图

```python
meta = {"playwright": True, "playwright_screenshot": True}                 # 整个视口，PNG
meta = {"playwright": True, "playwright_screenshot": {"full_page": True}}  # 选项同 page.screenshot()
```

截图的 PNG 字节放在 `response.meta["playwright_screenshot"]`（响应与请求共用同一份 `meta`，所以在请求的 `meta` 里也能读到）。

要把文件直接写到磁盘，用 `meta["playwright_screenshot_path"]`：

| 值 | 行为 |
|---|---|
| 目录（如 `"screenshots"`） | 每页一个文件，名字是 URL 的哈希：`screenshots/3f9a1c….png`；目录不存在会自动创建 |
| 以 `.png` / `.jpg` / `.jpeg` / `.webp` 结尾的路径 | 就写到这个文件 |

写出的文件路径放在 `response.meta["playwright_screenshot_file"]`。只给路径时响应里不带图片字节；两个都给时，截图只做一次。截图发生在页面动作之后，拍到的是动作之后的样子。

> **默认拦截图片，所以默认的截图里没有图片。** 要拍到完整的页面，给这个请求加 `meta["playwright_block_resources"] = False`（见第 6 节）。

> **HTTP 缓存不保存截图。** 开启 `HTTPCACHE_ENABLED` 后，缓存命中读回的响应没有 `playwright_screenshot`，需要截图的请求请加 `meta["dont_cache"] = True`，或接受从磁盘上的文件读取。

### 3.5 浏览器指纹：UA、视口、语言、时区、初始化脚本

池里每个上下文在创建时带上同一组参数，由这几个设置拼成：

```python
PLAYWRIGHT_USER_AGENT = "Mozilla/5.0 (Windows NT 10.0; Win64; x64) …"
PLAYWRIGHT_VIEWPORT = {"width": 1366, "height": 768}
PLAYWRIGHT_LOCALE = "zh-CN"
PLAYWRIGHT_TIMEZONE_ID = "Asia/Shanghai"
PLAYWRIGHT_EXTRA_CONTEXT_ARGS = {"device_scale_factor": 2}   # 其它 new_context() 参数
```

不设置时沿用 Playwright 自己的默认值（视口 1280×720，其余跟随浏览器）。`PLAYWRIGHT_VIEWPORT` 与 `PLAYWRIGHT_EXTRA_CONTEXT_ARGS` 也可以写成 JSON 字符串（便于用 `-s` 传）。

**在每个页面里先运行一段脚本**：`PLAYWRIGHT_INIT_SCRIPTS` 是一组 JS 字符串（以 `.js` 结尾的条目是文件路径），每个浏览器上下文创建时注册它们，上下文里每个新页面、每次导航都会先运行，页面的脚本开始执行时它们已经生效：

```python
PLAYWRIGHT_INIT_SCRIPTS = [
    'Object.defineProperty(navigator, "webdriver", {get: () => undefined});',
    "stealth.js",       # 文件路径
]
```

脚本要自己写，Aiofox 不附带现成的反检测脚本；说明见[代理池与反爬检测 §3](./anti-block.md)。

---

## 4. 等待页面渲染完成

`page.goto()` 默认在 `load` 事件时返回。对于在 `load` **之后**才通过 XHR / fetch 拉取数据再渲染的 SPA，此时 DOM 可能还是空的，需要显式等待：

```python
yield Request(url, meta={
    "playwright": True,
    # 等到该 CSS 选择器出现再取 HTML（适合"知道页面长什么样"的场景）
    "playwright_wait_for": "#app .quote",
})
yield Request(url, meta={
    "playwright": True,
    # 等到网络空闲：500 ms 内没有新的网络请求
    "playwright_wait_until": "networkidle",
})
```

| 方式 | 取值 | 说明 |
|---|---|---|
| 全局默认 | `PLAYWRIGHT_WAIT_UNTIL`（默认 `"load"`） | 可选 `load` / `domcontentloaded` / `networkidle` / `commit` |
| 单请求覆盖 | `meta["playwright_wait_until"]` | 同上，仅对该请求生效 |
| 单请求等待选择器 | `meta["playwright_wait_for"]` | CSS 选择器；出现后立即继续，超时按 `TimeoutError` 处理 |

导航、等待选择器、页面动作与截图**共用**一个时间预算，默认是 `PLAYWRIGHT_PAGE_TIMEOUT`（30 秒），单请求可用 `meta["playwright_timeout"]`（秒）覆盖（见 3.3）。超时抛出 `aiofox.exceptions.TimeoutError`，由内置重试处理。

---

## 5. 会话隔离（`session_id`）

浏览器上下文（`BrowserContext`）拥有独立的 Cookie 与本地存储。给请求设置 `meta["session_id"]` 后，它会使用该会话**专属**的上下文，整个抓取期间保持不变：

```python
# 同一个 session_id 的请求共享 Cookie / localStorage，例如登录态
yield Request(url, meta={"playwright": True, "session_id": "account-a"})
yield Request(url, meta={"playwright": True, "session_id": "account-b"})  # 与 account-a 完全隔离
```

- 不同 `session_id` 之间、会话与匿名请求之间互不可见，适合多账号并抓、需要登录态的站点。
- 页面加载失败（超时等）**不会**丢失会话；只有上下文本身被关闭、或浏览器崩溃重启时才会丢失，此时该 `session_id` 的下一个请求会拿到一个全新的上下文（需要重新建立登录态）。
- 不带 `session_id` 的请求从匿名上下文池中取用，上下文会被多个请求先后复用（默认渲染 50 个页面或空闲 60 秒后回收）。因此匿名请求之间**可能**通过 Cookie 相互影响；对 Cookie 敏感的页面请始终使用 `session_id`。

> 当前版本不提供跨爬虫持久化会话（导入 / 导出 `storage_state`），见第 9 节。

### 5.1 按请求设置 Cookie 与代理

```python
# 把一组 Cookie 交给浏览器。写成字典时，Cookie 属于本次请求的 URL
yield Request(url, meta={"playwright": True, "playwright_cookies": {"session": "abc123"}})

# 也可以是 Playwright 格式的 Cookie 列表（每个 Cookie 自带 domain 或 url）
yield Request(url, meta={"playwright": True, "playwright_cookies": [
    {"name": "session", "value": "abc123", "domain": "example.com", "path": "/", "httpOnly": True}]})

# 代理：字符串或 Playwright 的 proxy 参数字典
yield Request(url, meta={"playwright": True, "playwright_proxy": "http://user:pass@10.0.0.1:8080"})
```

| | 带 `session_id` | 不带 `session_id` |
|---|---|---|
| `playwright_cookies` | 加到该会话的上下文上，之后这个会话的请求都带着 | 使用一个**只属于这次请求**的上下文，用完即关，Cookie 不会串给别的请求 |
| `playwright_proxy` | 在这个会话的上下文**第一次创建**时生效并固定下来；之后换代理不起作用，日志给出一次警告 | 同上，一次性上下文 |

代理是上下文的属性，所以会话不能中途换代理：需要不同代理就用不同的 `session_id`。一次性上下文计入 `PLAYWRIGHT_MAX_CONTEXTS` 的上限；池子满而又有空闲上下文时，空闲的那个会让出位置。

`playwright_cookies` / `playwright_proxy` 不参与请求去重的指纹，同一 URL 换不同 Cookie 的多个请求需要加 `dont_filter=True`。

---

## 6. 拦截静态资源

浏览器模式默认拦截图片、音视频与字体（`PLAYWRIGHT_BLOCK_RESOURCES = ["image", "media", "font"]`），显著减少流量并加快 `load`。单请求可覆盖：

```python
meta = {"playwright": True,
        "playwright_block_resources": False}             # 本请求不拦截
meta = {"playwright": True,
        "playwright_block_resources": ["image", "font"]} # 只拦截这两类
```

拦截通过 `page.route('**/*')` 实现，需要截图或需要字体参与布局计算时请关闭。

---

## 7. 并发、限速与调度

| 项目 | 作用范围 | 默认值 |
|---|---|---|
| `PLAYWRIGHT_MAX_PAGES` | **全局**同时渲染的页面数（跨所有域名） | `4` |
| `CONCURRENT_REQUESTS_PER_DOMAIN`（或 `CONCURRENT_REQUESTS_PER_IP`） | 每个域名 `playwright:<host>` Slot 的并发上限 | `8` |
| `CONCURRENT_REQUESTS` | 全局排队上限（HTTP + 浏览器请求合计） | `16` |
| `DOWNLOAD_DELAY` | 同一 `playwright:<host>` Slot 内两次请求的间隔 | `0` |

浏览器请求的实际并发取前两者的较小值。超出的请求在 Slot 队列中排队，不占用浏览器资源；自适应并发开启时，浏览器 Slot 的并发也会随全局并发按比例缩放。

---

## 8. 崩溃恢复与错误处理

| 情况 | 行为 |
|---|---|
| 浏览器进程崩溃 / 被杀 | 立刻重新拉起浏览器并**重试当前请求**，每个请求最多 `PLAYWRIGHT_MAX_RESTARTS`（默认 1）次；日志 `Browser crashed while rendering ... restarting`。所有会话上下文随浏览器丢失 |
| 单个页面加载失败（超时、导航错误） | 只丢弃该请求所在的匿名上下文（防止把卡住的上下文继续发给别的请求），异常转换为 Aiofox 异常后交给中间件与 `errback` |
| 页面超时 | `aiofox.exceptions.TimeoutError` → 内置重试（指数退避） |
| `net::ERR_*` 网络错误（连接重置、拒绝、DNS 失败等） | `aiofox.exceptions.ConnectionError` → 内置重试 |
| 其他 Playwright 错误 | `aiofox.exceptions.DownloadError`（不重试） |
| 非 GET 请求 | `NotSupported`，不会启动浏览器 |

重试次数与退避参数复用 `RETRY_*` 配置，统计项与 HTTP 请求一致（`retry/count`、`retry/exception_type_count/...`）。

---

## 9. 当前限制

- 只支持 **GET**。请求自己带的请求头与请求体**不会**传给浏览器（`DEFAULT_HEADERS`、`USER_AGENT`、模板里 `process_request` 设置的请求头对浏览器请求无效），浏览器的 UA 用 `PLAYWRIGHT_USER_AGENT` 设置。
- 给浏览器请求带 Cookie 与代理只能用 `meta["playwright_cookies"]` / `meta["playwright_proxy"]`：`Request(url, cookies=...)` 与 `meta["proxy"]` 对浏览器请求不起作用。
- 页面交互限于 3.3 列出的几种动作；要执行任意的 JavaScript 或用到更复杂的 Playwright 接口，只能写自己的可调用对象。不支持导出 PDF，响应正文只有渲染后的 HTML。
- 可调用形式的页面动作必须能被 pickle（模块级的函数），lambda 与闭包无法进入调度队列。
- 没有会话持久化（`storage_state` 导入导出），会话只在一次抓取内有效。
- HTTP 缓存不保存截图（见 3.4）。
- 不内置反检测 / 指纹伪装方案：3.5 的设置只是把上下文参数和初始化脚本开放出来，脚本要自己写。

还需要更多页面交互能力时，可以让回调直接用 `engine.download()` 发起一个带页面动作的浏览器请求，见[文件与图片管道 §6](./pipelines.md)。

---

## 10. 配置项速查

| 配置项 | 默认值 | 说明 |
|---|---|---|
| `PLAYWRIGHT_HANDLER` | 内置处理器 | 浏览器下载处理器类路径 |
| `PLAYWRIGHT_BROWSER_TYPE` | `"chromium"` | `chromium` / `firefox` / `webkit` |
| `PLAYWRIGHT_HEADLESS` | `True` | 调试时可设为 `False` 观察浏览器窗口 |
| `PLAYWRIGHT_LAUNCH_ARGS` | `[]` | 浏览器启动参数列表 |
| `PLAYWRIGHT_USER_AGENT` | `None` | 上下文的 UA，`None` 时用浏览器自己的 |
| `PLAYWRIGHT_VIEWPORT` | `{}` | 视口，如 `{"width": 1366, "height": 768}` |
| `PLAYWRIGHT_LOCALE` | `None` | 上下文语言，如 `"zh-CN"` |
| `PLAYWRIGHT_TIMEZONE_ID` | `None` | 上下文时区，如 `"Asia/Shanghai"` |
| `PLAYWRIGHT_EXTRA_CONTEXT_ARGS` | `{}` | 其它 `new_context()` 参数 |
| `PLAYWRIGHT_INIT_SCRIPTS` | `[]` | 每个浏览器上下文先于页面脚本运行的 JS；`.js` 结尾的条目是文件路径 |
| `PLAYWRIGHT_MAX_PAGES` | `4` | 全局同时渲染的页面数 |
| `PLAYWRIGHT_MAX_CONTEXTS` | `8` | 同时存在的匿名上下文上限（含一次性上下文） |
| `PLAYWRIGHT_CONTEXT_MAX_USES` | `50` | 匿名上下文渲染多少页面后回收 |
| `PLAYWRIGHT_CONTEXT_IDLE_TIMEOUT` | `60` | 匿名上下文空闲多少秒后回收 |
| `PLAYWRIGHT_PAGE_TIMEOUT` | `30` | 导航、等待、页面动作与截图共用的总时间预算（秒） |
| `PLAYWRIGHT_WAIT_UNTIL` | `"load"` | 默认的导航停止条件 |
| `PLAYWRIGHT_BLOCK_RESOURCES` | `["image", "media", "font"]` | 默认拦截的资源类型 |
| `PLAYWRIGHT_MAX_RESTARTS` | `1` | 浏览器崩溃后每个请求最多重启重试次数 |

单请求的 `meta` 选项：`playwright_timeout`、`playwright_wait_for`、`playwright_wait_until`、`playwright_page_action`、`playwright_screenshot`、`playwright_screenshot_path`、`playwright_cookies`、`playwright_proxy`、`playwright_block_resources`。

完整说明见[配置手册 §2.11](./settings.md)。

---

## 11. 排错

- **请求报 `NotConfigured`**：没有安装 `playwright` 或浏览器内核，见 [FAQ Q16](./faq.md)。
- **抓到空白页面**：页面在 `load` 之后才渲染，加 `playwright_wait_for` 或改用 `networkidle`（第 4 节）。
- **想看浏览器在做什么**：设置 `PLAYWRIGHT_HEADLESS = False`。
- **登录态丢失**：浏览器发生过崩溃重启（日志中有 `Browser crashed`），会话随之丢失。
- **截图是空白的或没有图片**：默认拦截图片与字体，给请求加 `meta["playwright_block_resources"] = False`。
- **页面动作报 `DownloadError`**：声明式步骤写错了（不认识的动作名、参数个数不对），错误信息里写明原因；动作耗时过长则是 `TimeoutError`，见 3.3 的时间预算。
- **日志里有 `Dropping <…>: the queue cannot encode it`**：请求的 `meta` 里有无法 pickle 的对象（常见于写成 lambda 的页面动作），该请求被丢弃、计入统计 `scheduler/enqueued/error`；换成模块级的函数。
- **不知道哪些页面需要浏览器**：开启自动路由，由响应来决定，见[内置中间件与缓存 §2](./middlewares.md)。
- **相关测试**：`tests/test_playwright_pool.py`（用假 Playwright 覆盖池与处理器的各种分支）；`tests/test_crawl_e2e.py` 中的 `TestHybridCrawlWithBrowser` / `TestLateMarkupWithBrowser` / `TestPageActionsWithBrowser` / `TestPageOptionsWithBrowser`（需要真实浏览器，未安装时自动跳过）。
