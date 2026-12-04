# 运行指标与 Prometheus

Aiofox 自带一套运行指标：下载器中间件 `MetricsMiddleware` 默认开启，按**爬虫**和**域名**记录请求尝试、响应、失败和耗时；扩展 `PrometheusExporter`（`PROMETHEUS_ENABLED = True`）把指标以 Prometheus 文本格式暴露在一个 HTTP 端点上。指标实现在 `aiofox.libs.metrics`，不依赖任何第三方客户端库。

---

## 1. 内置指标

| 指标 | 类型 | 标签 | 含义 |
|---|---|---|---|
| `aiofox_download_attempts_total` | counter | `spider`, `domain` | 到达下载器的请求，每次尝试计一次（重试、重定向后产生的新请求各算一次） |
| `aiofox_responses_total` | counter | `spider`, `domain`, `status` | 拿到的响应，按 HTTP 状态码 |
| `aiofox_download_failures_total` | counter | `spider`, `domain`, `exception` | 以异常结束的尝试，按异常类名（`TimeoutError`、`ConnectionError` …） |
| `aiofox_download_latency_seconds` | histogram | `spider`, `domain` | 一次尝试从进入下载器到拿到响应或失败所用的时间（秒） |
| `aiofox_items_total` | counter | `spider`, `outcome` | Item 的去向：`scraped`（通过了全部 Pipeline）、`dropped`（被 Pipeline 丢弃）、`error`（Pipeline 抛出了其它异常） |
| `aiofox_downloader_active` | gauge | `spider` | 下载器已接手、还没结束的请求数 |
| `aiofox_downloader_queued` | gauge | `spider` | 在下载器里等待轮到自己 Slot 的请求数 |
| `aiofox_downloader_transferring` | gauge | `spider` | 正在下载的请求数 |
| `aiofox_downloader_concurrency` | gauge | `spider` | 当前生效的并发上限（`CONCURRENT_REQUESTS`，含运行期调整） |

几点说明：

- **每次尝试都经过它**：`MetricsMiddleware` 的权重是 845，紧贴 `DownloaderStats` 的内侧。一个尝试即使被内侧中间件变成了新的请求（重定向、按状态码重试），它的响应也已经计入，因为响应先回到这里。
- **不算失败的情况**：被 `HttpErrorMiddleware` 丢弃的响应（如 404）已经按响应计过，不再计为失败。
- **浏览器请求**（`meta["playwright"] = True`）同样计入尝试、响应、失败和耗时。
- **HTTP 缓存**：命中缓存的请求也计为一次尝试，它同样经过了下载器。
- **域名标签有上限**：前 `METRICS_MAX_DOMAINS`（默认 1000）个主机名各有自己的标签，之后的都记为 `other`，宽泛的抓取不会把内存撑大。
- **gauge 是实时读取的**：采集时才去下载器里读，爬虫结束后这些序列消失。

---

## 2. 在代码里读取：`crawler.metrics`

`crawler.metrics` 是进程级的指标注册表（`aiofox.libs.metrics.registry`，一个 `Metrics` 对象），同一进程里的每个爬虫都往里写，靠 `spider` 标签区分：

```python
from aiofox.libs.metrics.middleware import ATTEMPTS, FAILURES, RESPONSES

attempts = crawler.metrics.get(ATTEMPTS).value('my_spider', 'example.com')
failures = crawler.metrics.get(FAILURES).value('my_spider', 'example.com', 'TimeoutError')
ok = crawler.metrics.get(RESPONSES).value('my_spider', 'example.com', '200')
```

也可以加自己的指标，它们同样出现在 `/metrics` 上：

```python
from aiofox.libs.metrics import registry

class MySpider(Spider):

    async def parse(self, response):
        # 计数：标签值按位置给出
        registry.counter('my_pages_total', ('spider',), 'Pages of mine').inc(self.name)
        # 可增可减的值
        registry.gauge('my_pending', ('spider',), 'Requests waiting in the spider').set(self.name, value=3)
        # 耗时分布
        registry.histogram('my_parse_seconds', ('spider',), 'Time parse() took').observe(self.name, value=0.12)
```

三种指标的用法：

| 类型 | 方法 | 说明 |
|---|---|---|
| `Counter` | `inc(*labels, amount=1)`、`value(*labels)` | 只增不减；`amount` 只能按关键字传 |
| `Gauge` | `set(*labels, value=x)`、`inc(*labels, amount=1)`、`get(*labels)`、`set_callback(reader, *labels)` | `set_callback` 登记一个无参函数，每次采集时调用它取值 |
| `Histogram` | `observe(*labels, value=x)`、`get(*labels)` | `get` 返回（各桶的累计个数，总数）；默认的桶是 0.005 到 10 秒，`histogram(name, labels, help, buckets=(...))` 可自定义 |

同名指标只会创建一次：名字已存在而类型或标签名不同时抛出 `ValueError`。

---

## 3. 统计里的汇总

爬虫关闭时，请求数最多的 20 个域名会写进 `crawler.stats`，出现在结束时的统计里：

```
'metrics/example.com/attempts': 120,
'metrics/example.com/failures': 2,
'metrics/example.com/latency_avg': 0.311,
```

`LogStats` 的周期日志行也带上了失败数和已用时间：

```
<quotes> Crawled 200 pages (at 240 pages/min), scraped 2000 items (at 2400 items/min), 3 failed requests, 50 s elapsed
```

其中「失败」不含被 `HttpErrorMiddleware` 丢弃的响应。

---

## 4. Prometheus 端点

```python
# settings.py
PROMETHEUS_ENABLED = True
PROMETHEUS_HOST = "127.0.0.1"
PROMETHEUS_PORT = 8080
PROMETHEUS_PATH = "/metrics"
```

启动时日志给出地址（`Prometheus metrics on http://127.0.0.1:8080/metrics`），抓取期间读取：

```console
$ curl http://127.0.0.1:8080/metrics
# HELP aiofox_download_attempts_total Requests that reached the downloader, one per attempt
# TYPE aiofox_download_attempts_total counter
aiofox_download_attempts_total{spider="quotes",domain="quotes.toscrape.com"} 5
# HELP aiofox_download_latency_seconds Time an attempt took, in seconds, answered or failed
# TYPE aiofox_download_latency_seconds histogram
aiofox_download_latency_seconds_bucket{spider="quotes",domain="quotes.toscrape.com",le="0.5"} 2
...
aiofox_download_latency_seconds_bucket{spider="quotes",domain="quotes.toscrape.com",le="+Inf"} 5
aiofox_download_latency_seconds_sum{spider="quotes",domain="quotes.toscrape.com"} 6.0149999998975545
aiofox_download_latency_seconds_count{spider="quotes",domain="quotes.toscrape.com"} 5
aiofox_downloader_active{spider="quotes"} 0
aiofox_downloader_concurrency{spider="quotes"} 16
aiofox_downloader_queued{spider="quotes"} 0
aiofox_downloader_transferring{spider="quotes"} 0
aiofox_responses_total{spider="quotes",domain="quotes.toscrape.com",status="200"} 5
```

Prometheus 侧的抓取配置：

```yaml
scrape_configs:
  - job_name: aiofox
    scrape_interval: 15s
    static_configs:
      - targets: ["127.0.0.1:8080"]
```

- **一个进程只有一个端点**：第一个启用的爬虫启动它，最后一个结束时关闭。同一台机器上的多个进程要各用各的 `PROMETHEUS_PORT`。
- **`PROMETHEUS_PORT = 0`**：由系统分配端口，实际端口见启动日志。
- **端口被占用**：记一条 ERROR，抓取照常进行，只是没有指标端点。
- **默认只监听本机**（`127.0.0.1`）。要让别的机器上的 Prometheus 来抓，把 `PROMETHEUS_HOST` 设为 `"0.0.0.0"` 并自行限制访问；端点里只有指标，没有请求 URL。
- **很短的爬取**可能在两次抓取之间就结束了，Prometheus 看不到它：这种情况读统计里的汇总（第 3 节）。用容器镜像时端口默认不开放，需要 `-p 8080:8080` 并把 `PROMETHEUS_HOST` 设为 `"0.0.0.0"`。

---

## 5. 相关设置

| 配置项 | 默认值 | 说明 |
|---|---|---|
| `METRICS_ENABLED` | `True` | 是否启用 `MetricsMiddleware`；`False` 时不再记录内置指标 |
| `METRICS_MAX_DOMAINS` | `1000` | 拥有自己域名标签的主机名个数，超出部分记为 `other` |
| `PROMETHEUS_ENABLED` | `False` | 是否启动 Prometheus 端点 |
| `PROMETHEUS_HOST` | `"127.0.0.1"` | 端点监听的地址 |
| `PROMETHEUS_PORT` | `8080` | 端点端口，`0` 表示由系统分配 |
| `PROMETHEUS_PATH` | `"/metrics"` | 端点路径 |
