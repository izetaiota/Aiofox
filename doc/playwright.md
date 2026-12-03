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

1. 从池中取一个 `BrowserContext`（匿名请求复用空闲上下文；带 `session_id` 的请求使用专属上下文，见第 5 节）。
2. 新开页面；若启用了资源拦截，注册 `page.route('**/*', ...)`。
3. `page.goto(url, wait_until=..., timeout=...)`；按需等待选择器出现（见第 4 节）。
4. 读取主文档响应的状态码与响应头、`page.content()`（渲染后的完整 HTML）、上下文中的全部 Cookie，然后关闭页面。
5. 把上下文还给池子，构造响应交给引擎。

得到的 `TextResponse` 可以照常使用 `css()` / `xpath()`：

| 属性 | 浏览器响应中的含义 |
|---|---|
| `response.text` / `response.body` | **渲染后**的 DOM（`page.content()`），不是原始 HTML |
| `response.url` | 跳转后的最终 URL |
| `response.status` / `response.headers` | 主文档响应的状态码与响应头（重复头以 `, ` 合并） |
| `response.cookies` | 该上下文中的全部 Cookie（含脚本写入的） |
| `response.flags` | 包含 `"playwright"`，可据此判断响应来源 |
| `response._response` | 不存在（没有底层 HTTP 客户端响应对象） |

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

导航与等待选择器**共用** `PLAYWRIGHT_PAGE_TIMEOUT`（默认 30 秒）这一份时间预算；超时抛出 `aiofox.exceptions.TimeoutError`，由内置重试处理。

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

> 当前版本不提供跨爬虫持久化会话（导入 / 导出 `storage_state`）与 HTTP 请求头、Cookie、代理透传给浏览器的功能，见第 9 节。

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

以下能力**尚未实现**，属于后续路线图（见 [`ROADMAP.md`](../ROADMAP.md)）：

- 只支持 **GET**；请求头、Cookie、请求体与 `meta["proxy"]` **不会**传给浏览器（模板里 `process_request` 设置的 `anti_header` 请求头对浏览器请求无效）。
- 只做"打开页面并取回 DOM"：不支持点击、滚动、输入、执行 JavaScript、截图、导出 PDF 等页面交互；等待条件仅支持第 4 节列出的两种。
- 没有会话持久化（`storage_state` 导入导出），会话只在一次抓取内有效。
- 浏览器启动参数可通过 `PLAYWRIGHT_LAUNCH_ARGS` 调整（如 `--user-agent=...`），但语言、时区、视口等上下文选项暂未暴露为配置项。
- 不包含反检测 / 指纹伪装能力。

---

## 10. 配置项速查

| 配置项 | 默认值 | 说明 |
|---|---|---|
| `PLAYWRIGHT_HANDLER` | 内置处理器 | 浏览器下载处理器类路径 |
| `PLAYWRIGHT_BROWSER_TYPE` | `"chromium"` | `chromium` / `firefox` / `webkit` |
| `PLAYWRIGHT_HEADLESS` | `True` | 调试时可设为 `False` 观察浏览器窗口 |
| `PLAYWRIGHT_LAUNCH_ARGS` | `[]` | 浏览器启动参数列表 |
| `PLAYWRIGHT_MAX_PAGES` | `4` | 全局同时渲染的页面数 |
| `PLAYWRIGHT_MAX_CONTEXTS` | `8` | 匿名上下文池上限 |
| `PLAYWRIGHT_CONTEXT_MAX_USES` | `50` | 匿名上下文渲染多少页面后回收 |
| `PLAYWRIGHT_CONTEXT_IDLE_TIMEOUT` | `60` | 匿名上下文空闲多少秒后回收 |
| `PLAYWRIGHT_PAGE_TIMEOUT` | `30` | 导航 + 等待的总超时（秒） |
| `PLAYWRIGHT_WAIT_UNTIL` | `"load"` | 默认的导航停止条件 |
| `PLAYWRIGHT_BLOCK_RESOURCES` | `["image", "media", "font"]` | 默认拦截的资源类型 |
| `PLAYWRIGHT_MAX_RESTARTS` | `1` | 浏览器崩溃后每个请求最多重启重试次数 |

完整说明见[配置手册 §2.11](./settings.md)。

---

## 11. 排错

- **请求报 `NotConfigured`**：没有安装 `playwright` 或浏览器内核，见 [FAQ Q16](./faq.md)。
- **抓到空白页面**：页面在 `load` 之后才渲染，加 `playwright_wait_for` 或改用 `networkidle`（第 4 节）。
- **想看浏览器在做什么**：设置 `PLAYWRIGHT_HEADLESS = False`。
- **登录态丢失**：浏览器发生过崩溃重启（日志中有 `Browser crashed`），会话随之丢失。
- **相关测试**：`tests/test_playwright_pool.py`（用假 Playwright 覆盖池与处理器的各种分支）、`tests/test_crawl_e2e.py` 中的 `TestHybridCrawlWithBrowser` / `TestLateMarkupWithBrowser`（需要真实浏览器，未安装时自动跳过）。
