# 代理池

内置的下载器中间件 `ProxyPoolMiddleware`（`PROXY_POOL_ENABLED = True`）给每个请求分配一个代理：连接出错时立即换一个重试，连续失败的代理暂停使用，还能定期检查代理是否可用。它只在 `settings.py` 里打开，爬虫代码不用改。

---

## 1. 启用

```python
# settings.py
PROXY_POOL_ENABLED = True
PROXY_LIST = ["127.0.0.1:7890", "127.0.0.1:7891"]
```

每个请求发出之前，中间件从池里取一个代理写进 `request.meta["proxy"]`，五个 HTTP 处理器都认这个键。中间件的权重是 760：在 HTTP 缓存（750）外侧、自动路由（800）内侧，所以命中缓存的请求不占代理，而经代理的连接错误在到达内置重试之前就先被换掉了。

## 2. 代理从哪里来

三个来源可以同时用，重复的代理只留一份：

| 设置 | 内容 |
|---|---|
| `PROXY_LIST` | 一个列表 |
| `PROXY_LIST_FILE` | 一个文本文件，每行一个，空行和 `#` 开头的行忽略 |
| `PROXY_LIST_URL` | 一个接口地址：返回每行一个代理，或一个 JSON 数组（也可以是含有数组的 JSON 对象） |

代理可以写成 `host:port`、`user:pass@host:port`，或者带协议的完整地址（`socks5://host:port`）。没写协议的按 `PROXY_SCHEME`（默认 `http`）补全。

设置了 `PROXY_LIST_URL` 时，列表每 `PROXY_REFRESH_INTERVAL` 秒重新读一次，池子改成接口给出的那一份；两次读取之间一直在列表里的代理保留自己的记录（失败次数、暂停状态）。启动时池子是空的，或者间隔是 `0`，会先读一次再开始抓取。

日志和统计里只出现代理的 `host:port`，不出现账号密码。

## 3. 怎么选下一个代理

`PROXY_STRATEGY` 决定：

| 策略 | 做法 |
|---|---|
| `round_robin`（默认） | 按加入池子的顺序轮流用；被暂停的代理跳过，不打乱轮次 |
| `random` | 每次在可用的代理里随机选 |
| `fastest` | 上一次请求最快的优先；还没用过的排在后面 |

## 4. 代理出错了怎么办

- **立即换一个**：请求经某个代理超时或连接失败时，这个代理记一次失败，请求马上换一个代理重新发出，最多换 `PROXY_RETRY_TIMES` 次（默认 2）。失败的代理记在 `meta["proxy_failed"]` 里，同一个请求不会再选它们。超过次数后交给内置的 `RetryMiddleware`，由它按退避时间重试，重试的请求同样从池里取代理。代理回复 407（要的是代理自己的账号密码）时也记一次失败，响应照常往下走。
- **暂停**：一个代理连续失败 `PROXY_MAX_FAILURES` 次（默认 3），就暂停 `PROXY_BAN_TIME` 秒（默认 300），之后再用一次试试。
- **健康检查**：设置 `PROXY_HEALTHCHECK_URL` 后，每 `PROXY_HEALTHCHECK_INTERVAL` 秒（默认 30）经每个代理各请求一次这个地址；连续失败 `PROXY_HEALTHCHECK_FAILS` 次（默认 10）的代理永久剔除，直到进程结束。检查用 httpx 直接经代理发出，超时 10 秒；没装 `socksio` 时不检查 SOCKS 代理。
- **一个可用代理都没有**：由 `PROXY_ON_EXHAUSTED` 决定。`fail`（默认）让请求以 `ProxyExhausted` 结束，它是 `IgnoreRequest` 的子类，请求带有 `errback` 时交给 `errback`，否则丢弃，这样请求不会带着本机 IP 发出去。`direct` 让请求不用代理直接发出。

## 5. 在爬虫里控制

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

## 6. 各处理器支持的代理协议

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

## 7. 统计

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

## 8. 设置一览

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
