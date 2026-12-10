# 代理池与反爬检测

两个内置的下载器中间件，都只在 `settings.py` 里打开，爬虫代码不用改：

- `ProxyPoolMiddleware`（`PROXY_POOL_ENABLED`）给每个请求分配一个代理，连接出错时立即换一个，连续失败的代理暂停使用，还能定期检查代理是否可用。
- `BanDetectionMiddleware`（`BAN_DETECTION_ENABLED`）认出被站点拒绝的响应（403、429、验证码页面），打上标记，并按配置换一种方式重新请求：等一会儿、换代理，或者改走浏览器。

---

## 1. 代理池

### 1.1 启用

```python
# settings.py
PROXY_POOL_ENABLED = True
PROXY_LIST = ["127.0.0.1:7890", "127.0.0.1:7891"]
```

每个请求发出之前，中间件从池里取一个代理写进 `request.meta["proxy"]`，五个 HTTP 处理器都认这个键。中间件的权重是 760：在 HTTP 缓存（750）外侧、自动路由（800）内侧，所以命中缓存的请求不占代理，而经代理的连接错误在到达内置重试之前就先被换掉了。

### 1.2 代理从哪里来

三个来源可以同时用，重复的代理只留一份：

| 设置 | 内容 |
|---|---|
| `PROXY_LIST` | 一个列表 |
| `PROXY_LIST_FILE` | 一个文本文件，每行一个，空行和 `#` 开头的行忽略 |
| `PROXY_LIST_URL` | 一个接口地址：返回每行一个代理，或一个 JSON 数组（也可以是含有数组的 JSON 对象） |

代理可以写成 `host:port`、`user:pass@host:port`，或者带协议的完整地址（`socks5://host:port`）。没写协议的按 `PROXY_SCHEME`（默认 `http`）补全。

设置了 `PROXY_LIST_URL` 时，列表每 `PROXY_REFRESH_INTERVAL` 秒重新读一次，池子改成接口给出的那一份；两次读取之间一直在列表里的代理保留自己的记录（失败次数、暂停状态）。启动时池子是空的，或者间隔是 `0`，会先读一次再开始抓取。

日志和统计里只出现代理的 `host:port`，不出现账号密码。

### 1.3 怎么选下一个代理

`PROXY_STRATEGY` 决定：

| 策略 | 做法 |
|---|---|
| `round_robin`（默认） | 按加入池子的顺序轮流用；被暂停的代理跳过，不打乱轮次 |
| `random` | 每次在可用的代理里随机选 |
| `fastest` | 上一次请求最快的优先；还没用过的排在后面 |

### 1.4 代理出错了怎么办

- **立即换一个**：请求经某个代理超时或连接失败时，这个代理记一次失败，请求马上换一个代理重新发出，最多换 `PROXY_RETRY_TIMES` 次（默认 2）。失败的代理记在 `meta["proxy_failed"]` 里，同一个请求不会再选它们。超过次数后交给内置的 `RetryMiddleware`，由它按退避时间重试，重试的请求同样从池里取代理。代理回复 407（要的是代理自己的账号密码）时也记一次失败，响应照常往下走。
- **暂停**：一个代理连续失败 `PROXY_MAX_FAILURES` 次（默认 3），就暂停 `PROXY_BAN_TIME` 秒（默认 300），之后再用一次试试。
- **健康检查**：设置 `PROXY_HEALTHCHECK_URL` 后，每 `PROXY_HEALTHCHECK_INTERVAL` 秒（默认 30）经每个代理各请求一次这个地址；连续失败 `PROXY_HEALTHCHECK_FAILS` 次（默认 10）的代理永久剔除，直到进程结束。检查用 httpx 直接经代理发出，超时 10 秒；没装 `socksio` 时不检查 SOCKS 代理。
- **一个可用代理都没有**：由 `PROXY_ON_EXHAUSTED` 决定。`fail`（默认）让请求以 `ProxyExhausted` 结束，它是 `IgnoreRequest` 的子类，请求带有 `errback` 时交给 `errback`，否则丢弃，这样请求不会带着本机 IP 发出去。`direct` 让请求不用代理直接发出。

### 1.5 在爬虫里控制

按请求：

```python
from aiofox.http import Request

# 这个请求不用代理池
Request(url, meta={"dont_use_proxy": True})

# 这个请求用指定的代理，代理池不改动它（也不记它的成败）
Request(url, meta={"proxy": "http://127.0.0.1:7890"})
```

池子挂在 `crawler.proxy_pool` 上，是一个 `aiofox.libs.proxypool.ProxyPool`，可以在爬虫里读它、改它：

```python
pool = self.crawler.proxy_pool
pool.counts()            # {"total": 10, "available": 8, "banned": 2, "dead": 0}
pool.available()         # 现在能用的 Proxy 对象
pool.add_all(["10.0.0.3:8080"])
proxy = pool.get("http://10.0.0.1:8080")
proxy.disable(60)        # 让某个代理暂停 60 秒
```

### 1.6 各处理器支持的代理协议

下表是测试里实际跑通的组合（每个处理器都经本地代理抓取本地页面）：

| 处理器 | `http://` 代理 | `socks5://` / `socks5h://` 代理 | 需要另装的包 |
|---|---|---|---|
| `HttpxDownloadHandler` | ✅ | ✅ | `socksio` |
| `AioHttpDownloadHandler` | ✅ | ✅ | `aiohttp-socks` |
| `RequestsDownloadHandler` | ✅ | ✅ | `PySocks` |
| `CurlCffiDownloadHandler` | ✅ | ✅ | 无 |
| `PyHttpxDownloadHandler` | 代码只把代理交给 `https` 键，未测试 | 不支持 | — |

- SOCKS 代理需要的包都在可选依赖 `socks` 里：`pip install "aiofox[socks]"`。用 aiohttp 处理器而没装 `aiohttp-socks` 时，走 SOCKS 代理的请求以 `NotConfigured` 失败，错误信息里写着该装什么。
- `socks5h` 表示域名由代理解析。
- `https://` 代理取决于各 HTTP 库，本项目的测试没有覆盖。
- 只有 httpx 处理器支持字典形式的代理（`{"http://": ..., "https://": ...}`）。

### 1.7 统计

代理池的每个动作都记在 `crawler.stats` 里：

| 统计项 | 含义 |
|---|---|
| `proxy/assigned` | 分配出去的次数 |
| `proxy/success/<host:port>` | 经该代理拿到响应的次数 |
| `proxy/failure/<host:port>` | 该代理失败的次数 |
| `proxy/retried` | 立即换代理重试的次数 |
| `proxy/exhausted` | 没有可用代理的次数 |
| `proxy/refresh/added`、`proxy/refresh/removed` | 重新读取列表时加进来、移出去的代理数 |
| `proxy/evicted` | 被健康检查永久剔除的代理数 |

---

## 2. 反爬检测

### 2.1 启用

```python
# settings.py
BAN_DETECTION_ENABLED = True
BAN_ACTION = "retry"       # 被封之后怎么办，见 2.4
```

被站点拒绝的响应往往不是正常的页面：可能是一个 403，也可能是一个状态码 200 的验证码页。开了反爬检测之后，这类响应会被标记出来，爬虫能把它和真正的页面区分开；配置了 `BAN_ACTION` 时，请求还会换一种方式重新发一次。

中间件的权重是 810，在自动路由（800）外侧：先判断站点是不是拒绝了这次请求，再决定下一步从哪里取页面。

### 2.2 什么算被封

按下面的顺序判断，命中第一条即算：

| 规则 | 设置 | 原因（`ban_reason`） |
|---|---|---|
| 爬虫钩子 `is_banned(response)` 返回真（它先被调用） | 写在爬虫类里 | `spider` |
| 状态码在列表里 | `BAN_STATUS_CODES`（默认 `[403, 429]`） | `status_403` 这样的 `status_<状态码>` |
| 正文里找到正则（不区分大小写） | `BAN_PATTERNS`（默认 `[]`），如 `captcha`、`verify you are human` | `pattern` |
| HTML 里出现某个 CSS 选择器 | `BAN_SELECTORS`（默认 `[]`），如 `#captcha`、`form.g-recaptcha` | `selector` |

- 爬虫钩子排在最前面：它先被调用，返回 `False` 表示「这不是封禁，是正常页面」，后面的规则不再判断；返回 `None` 表示不判断，交给规则。钩子可以是协程函数。
- 选择器规则只检查 HTML 响应；JSON 接口、文件不检查。正则规则对任何文本正文都生效。

```python
class QuotesSpider(Spider):
    def is_banned(self, response):
        if response.url.endswith("/login"):
            return False        # 登录页本来就返回 403，不算
        return None             # 其余交给规则
```

### 2.3 标记

被判为封禁的响应：

- `response.ban_reason` 是原因字符串（见上表）；没被封时是 `None`。
- `response.flags` 里有 `banned` 和 `banned_<原因>`，例如 `["banned", "banned_status_403"]`。

回调里可以这样处理：

```python
def parse(self, response):
    if response.ban_reason:
        self.logger.warning(f"Refused: {response.url} ({response.ban_reason})")
        return
```

### 2.4 被封之后怎么办

`BAN_ACTION` 决定中间件做什么：

| 取值 | 做法 |
|---|---|
| `none`（默认） | 只标记，响应照常往下走 |
| `retry` | 等 `BAN_RETRY_DELAY` 秒（默认 5）后重新请求同一个 URL。响应是 429 / 503 且带 `Retry-After` 时等得更久：取两者中较长的，但不超过 `RETRY_MAX_AFTER` |
| `proxy` | 把请求刚才用的代理在代理池里暂停 `PROXY_BAN_TIME` 秒（默认 300），然后换一个代理重新请求。需要开启代理池；请求不是经代理池的代理发出的，就只标记，并在日志里提示一次 |
| `browser` | 改走浏览器（`meta["playwright"] = True`）重新请求，需要安装 Playwright。请求原来带代理时，浏览器沿用同一个代理（写进 `meta["playwright_proxy"]`），不会改从本机 IP 发出 |

几点说明：

- **重新请求的次数有上限**：一个请求最多重新请求 `BAN_MAX_DIVERT` 次（默认 1）。用完之后响应原样交给回调（带着标记），同时记一条 WARNING。之后交给内置重试：比如 429 仍在 `RETRY_HTTP_CODES` 里，`RetryMiddleware` 会按它自己的退避继续重试。
- 重新发出的请求跳过去重过滤器，并带着 `meta["ban_reason"]`（原因）和 `meta["ban_diverted"]`（已经重新请求了几次）。
- 已经是从浏览器拿到的响应不会再改走浏览器，只标记。
- 从 HTTP 缓存读出的响应只标记，不重新请求。
- `meta["dont_detect_ban"] = True` 的请求不做检测。

### 2.5 自己决定怎么处理

爬虫类里写 `handle_ban(response, reason)`，返回要发出的请求（一个 `Request`，或者一组），中间件就照此重新请求，不再按 `BAN_ACTION`：

```python
from aiofox.http import Request

class QuotesSpider(Spider):
    def handle_ban(self, response, reason):
        # 换一个接口地址再取一次
        return Request(
            response.url.replace("http://", "https://api."),
            meta={"impersonate": "chrome124"},
        )
```

- 返回 `None` 表示交给 `BAN_ACTION`；返回空的列表或元组表示什么都不做。
- 这里返回的请求同样受 `BAN_MAX_DIVERT` 限制，带着 `ban_reason` 和 `ban_diverted`，并跳过去重。
- 返回几个请求时，第一个作为这次响应的结果交给引擎，其余的直接交给引擎调度。

### 2.6 和其它中间件的先后

响应按权重从大到小经过中间件，反爬检测（810）在自动路由（800）、HTTP 缓存（750）、重试（550）、HTTP 错误过滤（50）的外侧：

- 被封的响应先由反爬检测处理。只标记（`BAN_ACTION = "none"`，或者已经到达次数上限）的响应继续往下走，`RetryMiddleware` 对 429 的退避重试、`HttpErrorMiddleware` 对 403 的丢弃都照常生效。
- 开了自动路由（`AUTO_BROWSER_ENABLED`）时同理：被换方式重新请求的响应，自动路由看不到；只标记的响应会走到自动路由，由它按自己的规则判断。
- `BAN_ACTION = "proxy"` 时当前代理被暂停，重新请求时代理池会换一个（§1.4）。

### 2.7 统计

| 统计项 | 含义 |
|---|---|
| `ban/detected` | 被判为封禁的响应数 |
| `ban/reason/<原因>` | 按原因计数：`status_403`、`pattern`、`selector`、`spider` |
| `ban/diverted/<方式>` | 重新请求的次数：`retry`、`proxy`、`browser`、`spider` |
| `ban/max_divert` | 因到达 `BAN_MAX_DIVERT` 上限而原样交给回调的响应数 |

---

## 3. 指纹配置

站点除了看 IP，还会看请求像不像浏览器。Aiofox 开放了三处配置，都只是把参数接进去，不含现成的反检测方案：

| 处理器 | 配置 | 做法 |
|---|---|---|
| curl_cffi | `CURL_IMPERSONATE` | 模仿指定浏览器的 TLS 指纹与请求头（`User-Agent`、`sec-ch-ua` 等），如 `"chrome124"`；写成列表时每个请求随机选一个 |
| curl_cffi | `meta["impersonate"]` | 只对这个请求生效，优先于 `CURL_IMPERSONATE`；设为 `False` 表示这个请求不模仿 |
| curl_cffi | `CURL_IMPERSONATE_USER_AGENT` | 默认 `True`：模仿浏览器的请求带该浏览器自己的 `User-Agent` 和 `sec-ch-ua*`，请求自带的这几个请求头不发（见下面「UA 与 TLS 指纹联动」）；`False` 时发请求自己的 `User-Agent`，没有才发浏览器的 |
| curl_cffi | `meta["impersonate_user_agent"]` | 只对这个请求改上一项：`False` 发请求自己的 `User-Agent`，`True` 在全局关闭时也联动 |
| httpx / aiohttp | `TLS_CIPHERS = True` | 随机选用 TLS 加密套件（4 组轮换） |
| requests | `TLS_CIPHERS = True` | 调整 urllib3 的默认套件 |
| Playwright | `PLAYWRIGHT_USER_AGENT`、`PLAYWRIGHT_VIEWPORT`、`PLAYWRIGHT_LOCALE`、`PLAYWRIGHT_TIMEZONE_ID`、`PLAYWRIGHT_EXTRA_CONTEXT_ARGS` | 每个浏览器上下文的参数，见 [Playwright 浏览器渲染 §3.5](./playwright.md) |
| Playwright | `PLAYWRIGHT_INIT_SCRIPTS` | 每个浏览器上下文先于页面脚本运行的 JS |

- curl_cffi 不设 `CURL_IMPERSONATE` 时，`TLS_CIPHERS = True` 仍然让它在内置的一组浏览器里随机选一个（原有行为）。
- 可用的浏览器档位以所装 curl_cffi 版本为准；写了不认识的档位名，请求以 curl_cffi 的错误失败（`Impersonating ... is not supported`）。

### 3.1 UA 与 TLS 指纹联动

站点把 `User-Agent` 和 TLS 指纹（JA3）、客户端提示（`sec-ch-ua`）放在一起看时，“Firefox 的 UA、Chrome 的 TLS 指纹”这样的请求比老老实实的爬虫 UA 更显眼。所以 `CurlCffiDownloadHandler` 模仿哪个浏览器，请求就带哪个浏览器自己的这几个请求头：

- **联动的请求头**：`User-Agent`、`sec-ch-ua`、`sec-ch-ua-mobile`、`sec-ch-ua-platform`（以及其它 `sec-ch-ua*`）。请求自带的（`USER_AGENT`、`DEFAULT_HEADERS` 给的，或爬虫写在请求上的）不发，由 curl_cffi 按所模仿的浏览器补上。每次随机换一个浏览器时，UA 也跟着换。
- **其余请求头照发**：`Accept`、`Accept-Language`、`Referer`、Cookie、自定义头都不受影响；请求原本没带 `User-Agent` 时，行为和以前一样。
- **由 curl_cffi 决定发什么**：Aiofox 不另存一份 UA，所以 curl_cffi 升级、新增浏览器档位后也不会对不上。代价是这类请求的 `request.headers` 里没有 `User-Agent`（它被拿掉了）；请求原本带了 UA 时，DEBUG 日志里有一行说明。
- **只在 curl_cffi 模仿浏览器时生效**：不模仿的请求、httpx / aiohttp / requests 处理器（它们只换 TLS 加密套件，没有浏览器档位可对应）照旧。

要在模仿浏览器的请求里发自己的 UA（比如写明爬虫的身份），关掉它，或只对某个请求关掉：

```python
# settings.py：所有请求都发自己的 User-Agent（USER_AGENT），TLS 指纹照旧模仿
CURL_IMPERSONATE_USER_AGENT = False
```

```python
# 只对这个请求：自己的 UA 配浏览器的 TLS 指纹
yield Request(url, headers={"User-Agent": "ExampleBot/1.0 (+https://example.com/bot)"},
              meta={"impersonate": "chrome124", "impersonate_user_agent": False})
```

`PLAYWRIGHT_INIT_SCRIPTS` 是一组 JS 字符串（以 `.js` 结尾的条目是文件路径）。上下文里每个新页面、每次导航都会先运行它们，适合改掉页面脚本能看到的浏览器特征：

```python
# settings.py
PLAYWRIGHT_INIT_SCRIPTS = [
    'Object.defineProperty(navigator, "webdriver", {get: () => undefined});',
    "stealth.js",       # 文件路径
]
```

没有内置验证码识别或破解，也没有 Canvas / WebGL 指纹的伪造：初始化脚本要自己写，上面的 `navigator.webdriver` 只是一个配置示例。

---

## 4. 设置一览

代理池：

| 配置项 | 默认值 | 说明 |
|---|---|---|
| `PROXY_POOL_ENABLED` | `False` | 启用代理池中间件 |
| `PROXY_LIST` | `[]` | 代理列表 |
| `PROXY_LIST_FILE` | `None` | 代理文件路径 |
| `PROXY_LIST_URL` | `None` | 代理接口地址 |
| `PROXY_REFRESH_INTERVAL` | `300` | 重新读取 `PROXY_LIST_URL` 的间隔（秒），`0` 只读一次 |
| `PROXY_SCHEME` | `"http"` | 没写协议的代理按它补全：`http` / `https` / `socks5` / `socks5h` |
| `PROXY_STRATEGY` | `"round_robin"` | `round_robin` / `random` / `fastest` |
| `PROXY_MAX_FAILURES` | `3` | 连续失败多少次后暂停 |
| `PROXY_BAN_TIME` | `300` | 暂停多少秒 |
| `PROXY_HEALTHCHECK_URL` | `None` | 健康检查地址，设置后开始检查 |
| `PROXY_HEALTHCHECK_INTERVAL` | `30` | 两轮健康检查的间隔（秒） |
| `PROXY_HEALTHCHECK_FAILS` | `10` | 连续失败多少次后永久剔除 |
| `PROXY_RETRY_TIMES` | `2` | 一个请求最多立即换几次代理 |
| `PROXY_ON_EXHAUSTED` | `"fail"` | 没有可用代理时：`fail` 请求失败，`direct` 直连 |

反爬检测：

| 配置项 | 默认值 | 说明 |
|---|---|---|
| `BAN_DETECTION_ENABLED` | `False` | 启用反爬检测中间件 |
| `BAN_STATUS_CODES` | `[403, 429]` | 命中即判为封禁的状态码 |
| `BAN_PATTERNS` | `[]` | 在正文里查找的正则（不区分大小写） |
| `BAN_SELECTORS` | `[]` | HTML 里出现即判为验证页的 CSS 选择器 |
| `BAN_ACTION` | `"none"` | `none` 只标记 / `retry` 等一会儿重抓 / `proxy` 换代理 / `browser` 改走浏览器 |
| `BAN_RETRY_DELAY` | `5` | `retry` 之前等待的秒数 |
| `BAN_MAX_DIVERT` | `1` | 每个请求最多重新请求几次 |

指纹：

| 配置项 | 默认值 | 说明 |
|---|---|---|
| `TLS_CIPHERS` | `False` | 随机 TLS 加密套件；curl_cffi 处理器为随机浏览器指纹 |
| `CURL_IMPERSONATE` | `None` | curl_cffi 处理器模仿的浏览器：一个名字，或一个列表 |
| `CURL_IMPERSONATE_USER_AGENT` | `True` | 模仿浏览器的请求带该浏览器自己的 `User-Agent` 和 `sec-ch-ua*`，请求自带的这几个请求头不发；单请求 `meta["impersonate_user_agent"]` 可改，见第 3.1 节 |
| `PLAYWRIGHT_INIT_SCRIPTS` | `[]` | 每个浏览器上下文先运行的 JS；`.js` 结尾的条目是文件路径 |
