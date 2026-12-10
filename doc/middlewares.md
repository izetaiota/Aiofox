# 内置中间件与缓存

下载器中间件处在引擎与下载处理器之间：请求发出前（`process_request`）、响应回来后（`process_response`）、下载失败时（`process_exception`）各有一个入口。Aiofox 自带一批内置中间件，全部登记在 `DOWNLOADER_MIDDLEWARES_BASE` 里：

- **默认开启**：`AdaptiveConcurrencyMiddleware`、`RetryMiddleware`、`MetricsMiddleware`、`DownloaderStats`；
- **按需开启**：其余的默认不生效，各自的设置打开后才启用（未启用时不打警告、不占开销）。

在项目的 `settings.py`（或爬虫的 `custom_settings`）里打开：

```python
REDIRECT_ENABLED = True
COOKIES_ENABLED = True
HTTPCACHE_ENABLED = True
DEFAULT_HEADERS = {"Accept-Language": "zh-CN,zh;q=0.9"}
USER_AGENT = ["Mozilla/5.0 (Windows NT 10.0; Win64; x64) …", "Mozilla/5.0 (Macintosh…)"]
```

---

## 1. 总览

权重越小越靠近引擎。请求按权重**从小到大**经过，响应按**从大到小**返回。

| 中间件 | 权重 | 开关 | 作用 |
|---|---|---|---|
| `HttpErrorMiddleware` | 50 | `HTTPERROR_ENABLED` | 丢弃不在允许范围内的错误状态码 |
| `UserAgentMiddleware` | 400 | `USER_AGENT` | 设置 `User-Agent` |
| `AdaptiveConcurrencyMiddleware` | 500 | 始终开启 | 按响应时间调整并发 |
| `DefaultHeadersMiddleware` | 550 | `DEFAULT_HEADERS` | 补充请求里没有的头 |
| `RetryMiddleware` | 550 | 始终开启 | 超时 / 连接错误与指定状态码的重试 |
| `RedirectMiddleware` | 600 | `REDIRECT_ENABLED` | 在引擎里跟随重定向 |
| `CookiesMiddleware` | 700 | `COOKIES_ENABLED` | 记住并回传 Cookie |
| `HttpCacheMiddleware` | 750 | `HTTPCACHE_ENABLED` | 把响应缓存到磁盘 |
| `ProxyPoolMiddleware` | 760 | `PROXY_POOL_ENABLED` | 给每个请求分配代理，连接出错立即换一个，见[代理池](./anti-block.md#1-代理池) |
| `HybridRoutingMiddleware` | 800 | `AUTO_BROWSER_ENABLED` | 需要 JavaScript 的页面自动改走浏览器 |
| `AutoThrottleMiddleware` | 805 | `AUTOTHROTTLE_ENABLED` | 按各域名的响应延迟调整请求间隔，被拒绝时立刻放慢，见[自动限速](#10-自动限速autothrottle) |
| `BanDetectionMiddleware` | 810 | `BAN_DETECTION_ENABLED` | 认出被站点拒绝的响应（403、验证码页），标记，并换一种方式重新请求，见[代理池与反爬检测](./anti-block.md) |
| `MetricsMiddleware` | 845 | `METRICS_ENABLED` | 按爬虫和域名记录尝试、响应、失败与耗时，见[运行指标与 Prometheus](./metrics.md) |
| `DownloaderStats` | 850 | `DOWNLOADER_STATS` | 请求 / 响应计数与字节数 |
| `VerboseLoggingMiddleware` | 900 | `VERBOSE_LOGGING` | 打印每个请求与响应的头和正文 |
| `SnapshotMiddleware` | 950 | `SNAPSHOT_DIR` | 把每个响应存成快照文件 |

最后两个属于调试工具，见[调试工具](./debugging.md)。

---

## 2. 自动路由到浏览器

不必事先知道哪些页面由 JavaScript 渲染。开启后，请求照常走 HTTP，**响应**表明页面需要浏览器时，再由浏览器重新请求一次：

```python
custom_settings = {
    "AUTO_BROWSER_ENABLED": True,
    "AUTO_BROWSER_URL_PATTERNS": [r"/js/"],          # URL 命中任一正则
    "AUTO_BROWSER_STATUS_CODES": [403, 521],          # 或状态码在列表里
    "AUTO_BROWSER_MISSING_SELECTORS": ["div.quote"],  # 或这些选择器一个都不在页面里
}
```

三条规则命中任意一条即路由。另可在爬虫里写一个钩子做自己的判断（可以是协程函数）：

```python
def needs_browser(self, response):
    return "enable JavaScript" in response.text
```

- 路由后的请求带 `meta["playwright"] = True` 与 `meta["auto_routed"]`（值是命中的规则名：`url_pattern` / `status_code` / `missing_selectors` / `spider`），**只路由一次**，响应带 `playwright` 标志。
- 浏览器请求本身、已路由的请求、缓存命中的响应都不会被再次检查；选择器规则只检查 HTML 响应。
- 选择器规则的含义是「页面里**一个都**找不到」，用来识别「服务器返回的源码里没有预期内容」的页面。注意它对没有这些元素的页面（比如作者详情页）同样成立，规则要与站点结构匹配，或改用 URL 正则 / `needs_browser`。
- 统计里 `hybrid/routed` 与 `hybrid/routed/<规则>` 记录路由次数。

代价是每个被路由的页面都多一次 HTTP 请求。完整示例见 [`example/auto_routing_quotes.py`](../example/auto_routing_quotes.py)。

---

## 3. 请求头

```python
DEFAULT_HEADERS = {"Accept": "text/html", "Accept-Language": ["zh-CN", "en-US"]}
USER_AGENT = "aiofox/0.2"
```

- `DEFAULT_HEADERS` **只补请求里没有的头**；值可以是字符串、列表或可调用对象。列表值按下载槽（域名）随机选一个并保持不变，同一个域名的请求始终用同一个值。
- `USER_AGENT` 可以是字符串、列表或 `callable(request, spider)`，列表的行为同上。
- 这两个设置只作用于 HTTP 请求：浏览器请求的 `User-Agent` 由 Playwright 的 `PLAYWRIGHT_USER_AGENT` 决定；`curl_cffi` 处理器模仿浏览器的请求带所模仿浏览器自己的 `User-Agent` 和 `sec-ch-ua*`，这两个设置给的 `User-Agent`、`sec-ch-ua*` 不发（`CURL_IMPERSONATE_USER_AGENT`，默认开启，见[代理池与反爬检测 §3.1](./anti-block.md#31-ua-与-tls-指纹联动)）。

请求头的读写工具在 `aiofox.utils.headers`（`get_header` / `get_all` / `set_header` / `has_header` / `delete_header`），兼容 `dict`、`anti_header.Headers` 以及 httpx / aiohttp / requests 各自的头容器。

---

## 4. 重定向

`REDIRECT_ENABLED = True` 时，由中间件在引擎里跟随重定向（HTTP 处理器自身默认跟随；开启后中间件让处理器不跟随，于是每个中间件都能看到 30x 响应本身）。

| 设置 | 默认值 | 说明 |
|---|---|---|
| `REDIRECT_MAX_TIMES` | `20` | 最多跟随次数，超过则放弃并打警告，响应原样交给回调 |
| `REDIRECT_STATUSES` | `[301, 302, 303, 307, 308]` | 跟随的状态码 |

- 新请求由 `request.replace()` 生成，保留原请求的头；`301 / 302 / 303` 把 `POST` 改成 `GET` 并去掉请求体相关的头。
- 跳到**另一个主机**时，去掉 `Cookie`、`Authorization`、`Proxy-Authorization`，避免凭证泄漏。
- `meta["redirect_urls"]` 是经过的 URL 列表，`meta["redirect_times"]` 是次数；最终响应的 `flags` 里有 `redirected` 与 `redirected_<状态码>`。
- `meta["dont_redirect"] = True` 的请求不跟随；浏览器请求不经过这个中间件（由浏览器自己处理）。

---

## 5. Cookie

`COOKIES_ENABLED = True` 后，响应里的 `Set-Cookie` 被记住并在此后的请求里回传（基于 `http.cookiejar`）。

- `meta["cookiejar"]`：给请求指定一个 Cookie 罐。同一个爬虫里登录与匿名抓取各用一个罐，互不串味：

  ```python
  yield Request(url, meta={"cookiejar": "logged-in"})
  ```

- `meta["dont_merge_cookies"] = True`：这个请求设置的 Cookie 不并入罐（一次性请求）。
- `Request(url, cookies={"a": "1"})` 的 Cookie 会随请求发出。
- `COOKIES_DEBUG = True` 时，每次发送与接收 Cookie 都打 DEBUG 日志。
- **重定向途中的 Cookie 也记得住**：登录这类「提交表单后被 302 带走」的流程，会话 Cookie 就设在那个 302 上。无论重定向由 HTTP 库自己跟随（默认）还是由 `RedirectMiddleware` 跟随，途中的每个响应都按各自的地址读进 Cookie 罐，跳到别的主机时设的 Cookie 留在那个主机上。
- **请求里手写的 `Cookie` 头**：原样发出，再补上 Cookie 罐里适用于这个请求的 Cookie（同名以手写的为准）。重定向或重试产生的新请求会继承这个头，中间件记着自己写了什么：其中手写的部分继续保留，站点后来新设的值优先于旧值。
- 浏览器请求由 Playwright 的上下文自己管理 Cookie，不经过这个中间件；给浏览器请求带 Cookie 用 `meta["playwright_cookies"]`，见 [Playwright 浏览器渲染](./playwright.md)。

---

## 6. HTTP 错误状态码

`HTTPERROR_ENABLED = True` 后，2xx 以外的响应默认**不进回调**：

```python
HTTPERROR_ALLOWED_CODES = [404, 410]   # 这些状态码照常交给回调
```

也可以按爬虫（`handle_httpstatus_list`、`handle_httpstatus_all`）或按请求（`meta["handle_httpstatus_list"]`、`meta["handle_httpstatus_all"]`）放行。被丢弃的响应抛出 `aiofox.exceptions.HttpError`（`IgnoreRequest` 的子类）：

- 请求有 `errback` 时交给 `errback`，异常的 `response` 属性就是那个响应；
- 没有 `errback` 时静默跳过，不算爬虫错误。

统计里 `httperror/ignore/<状态码>` 记录各状态码被丢弃的次数。

---

## 7. HTTP 缓存

开发解析器时反复请求同一批页面既慢又给站点添麻烦。开启缓存后，第二次请求同一个 URL 直接读磁盘：

```python
HTTPCACHE_ENABLED = True
```

| 设置 | 默认值 | 说明 |
|---|---|---|
| `HTTPCACHE_DIR` | `httpcache` | 缓存目录（相对工作目录），按爬虫名分子目录 |
| `HTTPCACHE_EXPIRATION_SECS` | `0` | 缓存多少秒后过期并重新下载，`0` 永不过期；存在 Redis 里时同时是 Redis 的过期时间 |
| `HTTPCACHE_IGNORE_HTTP_CODES` | `[429, 500, 502, 503, 504]` | 这些状态码的响应不缓存 |
| `HTTPCACHE_IGNORE_SCHEMES` | `['file']` | 这些协议的请求不缓存 |
| `HTTPCACHE_POLICY` | `aiofox.libs.httpcache.DummyPolicy` | 决定缓存什么、何时使用 |
| `HTTPCACHE_STORAGE` | `aiofox.libs.httpcache.FileSystemCacheStorage` | 决定存在哪里：本地磁盘，或 Redis（`aiofox.libs.httpcache.RedisCacheStorage`） |
| `HTTPCACHE_KEY` | `'%(spider)s:httpcache'` | 存在 Redis 里时的键前缀 |

- **命中**：响应带 `cached` 标志（未过期时再加 `fresh`）。统计 `httpcache/hit` / `miss` / `store` / `stale`。
- **过期**：超过 `HTTPCACHE_EXPIRATION_SECS` 的响应不使用，页面重新下载并覆盖。
- **按请求控制**：`meta["dont_cache"] = True` 不缓存；`meta["cache_key"]`（字符串或可调用对象）自定义缓存键，同一 URL 的不同变体（登录前后、不同参数）可以分开缓存。
- **浏览器渲染结果也会缓存**：缓存键里带 `playwright` 标记，渲染后的页面和它的原始 HTML 各存一份。截图不缓存：从缓存读回的响应没有 `meta["playwright_screenshot"]`。

### 缓存钩子

`HTTPCACHE_POLICY` 指向的类就是缓存钩子：构造函数接收 `Settings`，实现下面几个方法即可换成自己的规则（按响应头、按 URL 模式……）：

```python
from aiofox.libs.httpcache import CachePolicy


class ByHeaderPolicy(CachePolicy):
    def should_cache_request(self, request):
        return request.method == "GET" and not request.meta.get("dont_cache")

    def should_cache_response(self, response, request):
        return "no-store" not in response.headers.get(b"Cache-Control", b"")

    def is_cached_response_fresh(self, response, request):
        return True   # 这里可以用 response.cached_at 与响应头计算有效期
```

`HTTPCACHE_POLICY = 'myproject.policies.ByHeaderPolicy'` 即生效。

**换存储**：继承 `aiofox.libs.httpcache.CacheStorage`（或照它的样子写一个类），实现 `retrieve_response(spider, key)`（返回 `TextResponse`，没有就返回 `None`）与 `store_response(spider, key, response)`。两个方法都是**同步**的，在工作线程里被调用：可以阻塞，不要碰事件循环。有 `close()` 的话，爬虫结束时会被调用。`aiofox.libs.httpcache.storage` 里的 `cache_entry(response)` 与 `response_from_entry(entry)` 是两种内置存储共用的编解码，自己写存储时可以直接用。

### 存到 Redis

几台机器一起开发同一个爬虫，或者本机不想留缓存目录时，把缓存放进 Redis：

```python
HTTPCACHE_ENABLED = True
HTTPCACHE_STORAGE = "aiofox.libs.httpcache.RedisCacheStorage"
REDIS_URI = "redis://127.0.0.1:6379/1"   # 或 REDIS_TCP，与调度器、去重是同一个约定
```

- 每个响应是 Redis 里的一个值：第一行是 JSON（状态码、URL、响应头、标志、存入时间），后面是原始正文。**不用 pickle**：共享的 Redis 上，谁都不该反序列化别人写进去的东西。
- 键是 `<HTTPCACHE_KEY>:<缓存键>`；`HTTPCACHE_KEY` 默认 `%(spider)s:httpcache`，每个爬虫各有一段。
- `HTTPCACHE_EXPIRATION_SECS` 直接作为 Redis 的过期时间，到期的条目由 Redis 自己删除；`0` 表示一直留着。
- **Redis 连不上时抓取照常进行**：读不到当作未命中，写不进去记一条警告，两种情况都计入统计 `httpcache/error`（写失败的那次不计 `httpcache/store`）。连接和读写的超时都是 5 秒。
- 缓存键、命中标志、`meta["cache_key"]`、`meta["dont_cache"]`、浏览器渲染结果的缓存，都与存在磁盘上时一样。

---

## 8. 反爬检测

`BAN_DETECTION_ENABLED = True` 后，被站点拒绝的响应会被标记出来：

| 规则 | 设置 | 原因 |
|---|---|---|
| 状态码在列表里 | `BAN_STATUS_CODES`（默认 `[403, 429]`） | `status_403` 这样的 `status_<状态码>` |
| 正文里找到正则（不区分大小写） | `BAN_PATTERNS`，如 `captcha` | `pattern` |
| HTML 里出现某个 CSS 选择器 | `BAN_SELECTORS`，如 `#captcha` | `selector` |
| 爬虫钩子 `is_banned(response)` 返回真 | 写在爬虫类里，可以是协程函数 | `spider` |

被判为封禁的响应带 `ban_reason`（原因），`flags` 里有 `banned` 与 `banned_<原因>`。接着做什么由 `BAN_ACTION` 决定：

| 取值 | 做法 |
|---|---|
| `none`（默认） | 只标记，响应照常往下走 |
| `retry` | 等 `BAN_RETRY_DELAY` 秒（默认 5）后重新请求 |
| `proxy` | 把当前代理暂停 `PROXY_BAN_TIME` 秒，换一个代理重新请求（需要开启代理池） |
| `browser` | 改走浏览器重新请求 |

每个请求最多重新请求 `BAN_MAX_DIVERT` 次（默认 1），之后响应带着标记交给回调。爬虫类里还可以写 `handle_ban(response, reason)`，返回自己要发的请求，代替 `BAN_ACTION`。

```python
def parse(self, response):
    if response.ban_reason:
        self.logger.warning(f"Refused: {response.url} ({response.ban_reason})")
        return
```

判断顺序、与重试 / 缓存 / 自动路由的先后、统计项见[代理池与反爬检测](./anti-block.md)。

---

## 9. 调整顺序、替换与禁用

项目里用 `DOWNLOADER_MIDDLEWARES` 在内置清单之上叠加，数值为 `None` 表示禁用：

```python
DOWNLOADER_MIDDLEWARES = {
    "aiofox.libs.downloadermiddlewares.redirect.RedirectMiddleware": None,  # 关掉重定向
    "myproject.middlewares.MyMiddleware": 560,                              # 加在自己的位置
}
```

自己写中间件：一个带 `from_crawler(crawler)` 类方法的普通类，按需实现 `process_request(request, spider)`、`process_response(request, response, spider)`、`process_exception(request, exception, spider)`（都可以是协程函数），不想启用时在 `from_crawler` 里 `raise NotConfigured`。

`process_request` 返回 `None` 继续往下走，返回 `Response` 直接当作下载结果，返回 `Request` 交给引擎重新调度；`process_response` 必须返回响应或请求；`process_exception` 返回 `None` 表示不处理。

---

## 10. 自动限速（AutoThrottle）

`AUTOTHROTTLE_ENABLED = True` 后，每个域名（下载槽位）的请求间隔跟着它自己的响应延迟走：站点越慢，问得越稀；站点拒绝或失败时，立刻放慢。

```python
AUTOTHROTTLE_ENABLED = True
AUTOTHROTTLE_TARGET_CONCURRENCY = 8   # 希望每个域名保持在途的请求数
AUTOTHROTTLE_TARGET_LATENCY = 1.0     # 目标延迟（秒）
```

**间隔怎么算**：每收满 `AUTOTHROTTLE_WINDOW_SIZE` 个响应，取它们的平均延迟 `L`，间隔定为 `max(L, 目标延迟) / 目标并发`，再夹在上下限之间。

- 站点再快，一个域名每秒也不会被问超过「目标并发 / 目标延迟」次（默认 8 次）；延迟超过目标后按比例继续放慢——延迟是目标的两倍，请求频率就减半。
- 目标并发高于该域名的并发上限（`CONCURRENT_REQUESTS_PER_DOMAIN`）时，以并发上限为准。
- 算出的间隔不足 5 毫秒时按 0 处理。下载器在一个域名的间隔到期时立刻发出下一个请求，间隔能保持到系统计时器的精度（Linux 约 1 毫秒，Windows 约 15 毫秒）。

**惩罚**：遇到下面任何一种情况，当前间隔立刻乘以 `AUTOTHROTTLE_PENALTY`（默认翻倍），之后每收满一个健康的窗口回落 10%：

- 状态码在 `AUTOTHROTTLE_PENALTY_STATUS_CODES` 里（默认 429、500、502、503、504；404 这类不算）；
- 传输错误（超时、连接失败）；
- 开启了反爬检测时，被判为封禁的响应，或被它换一种方式重新请求的请求。

**间隔跟着域名走**：一个域名调出来的间隔在整次抓取里一直有效。下载器在一个域名没有排队和在途的请求时回收它的下载槽位，下一个请求来时再新建一个——被拒绝的请求交回引擎、重试还没取走的这一瞬间就是这样；新建的槽位接着用这个域名上一次的间隔，不退回 `DOWNLOAD_DELAY`，所以连续的拒绝照旧一次比一次慢。

**不参与**：浏览器请求（渲染本来就慢，数量由 `PLAYWRIGHT_MAX_PAGES` 控制）和缓存命中的响应。

**和 `DOWNLOAD_DELAY` 的关系**：`DOWNLOAD_DELAY` 仍然是间隔的下限（`AUTOTHROTTLE_MIN_DELAY` 也是），`RANDOMIZE_DOWNLOAD_DELAY` 照常在间隔上加随机抖动。

**和自适应并发的区别**：两个可以同时开。`AdaptiveConcurrencyMiddleware` 调的是整个抓取允许多少请求在途；AutoThrottle 调的是每个域名隔多久问一次。

| 设置 | 默认值 | 说明 |
|---|---|---|
| `AUTOTHROTTLE_ENABLED` | `False` | 是否开启自动限速 |
| `AUTOTHROTTLE_TARGET_CONCURRENCY` | `8` | 每个域名希望保持在途的请求数 |
| `AUTOTHROTTLE_TARGET_LATENCY` | `1.0` | 目标延迟（秒）；比它快的站点也按这个延迟对待 |
| `AUTOTHROTTLE_MIN_DELAY` | `0.0` | 间隔下限（秒）；`DOWNLOAD_DELAY` 同样是下限 |
| `AUTOTHROTTLE_MAX_DELAY` | `60.0` | 间隔上限（秒） |
| `AUTOTHROTTLE_WINDOW_SIZE` | `20` | 每隔多少个响应调一次 |
| `AUTOTHROTTLE_PENALTY` | `2.0` | 惩罚系数 |
| `AUTOTHROTTLE_PENALTY_STATUS_CODES` | `[429, 500, 502, 503, 504]` | 触发惩罚的状态码 |
| `AUTOTHROTTLE_DEBUG` | `False` | 每次调整间隔时打一条 INFO 日志 |

抓取结束时，每个调整过的域名在统计里留下三项：`autothrottle/<域名>/delay`（最后的间隔，秒）、`autothrottle/<域名>/latency`（最后一次的平均延迟，秒）、`autothrottle/<域名>/penalties`（惩罚次数）。

想让它快一些：把 `AUTOTHROTTLE_TARGET_LATENCY` 调小（比如 `0.25`，每个域名每秒最多 32 次），或者把 `AUTOTHROTTLE_TARGET_CONCURRENCY` 调大。
