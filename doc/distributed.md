# 分布式分片与节点状态

几个进程或几台机器共用一个 Redis 队列抓取时（[断点续爬与 Redis](./persistence.md) 第 3 节），`RedisScheduler` 的做法是「谁空闲谁取」：哪个 worker 取到哪个请求没有约定，同一个站点会被几台机器同时抓。本文是另外两样东西：

- **`ShardedRedisScheduler`**：把一次抓取分成几片（shard），每片一个队列，由一个节点负责。一个请求归哪一片只由请求自己决定，每台机器算出来的结果都一样，所以节点之间不需要任何协调，去重过滤器也还是一份。
- **`NodeStatus` 扩展与 `aiofox nodes` 命令**：每个节点把自己的进度写进 Redis，在任意一台机器上一条命令看到全部节点。

---

## 1. 怎么跑

```python
# settings.py（或爬虫的 custom_settings）
SCHEDULER = "aiofox.core.scheduler.redis.ShardedRedisScheduler"
SHARD_COUNT = 3                    # 分片数，每个节点都要一样

DUPEFILTER_CLASS = "aiofox.dupefilters.RedisDupeFilter"   # 各节点共享去重，分片时必须
REDIS_URI = "redis://:password@10.0.0.7:6379/1"
```

每个节点启动时给自己的编号（`0` 到 `SHARD_COUNT - 1`），一个节点一片：

```shell
aiofox crawl my_spider -s SHARD_ID=0
aiofox crawl my_spider -s SHARD_ID=1     # 另一个终端，或另一台机器
aiofox crawl my_spider -s SHARD_ID=2
```

`SHARD_COUNT` 大于 1 而 `SHARD_ID` 没给、给的不是一个合法编号，或者 `SHARD_BY` 写错了，抓取都不启动：命令以退出码 1 结束，并说明缺什么。没配 `RedisDupeFilter` 时启动日志里有一条警告（见第 7 节）。

启动后日志里有一行说明这个节点是谁：

```text
Shard 1 of 3 for my_spider: taking requests out of my_spider:requests:1, requests go to a shard by domain
```

所有节点跑的是同一个爬虫，也就有同一份 `start_urls`，每个节点都会执行 `start_requests()`。起始请求不经过去重（它们带着 `dont_filter`，下一轮抓取还要从起始页出发），所以由 Redis 记下这一轮已经入队的起始请求：第一个取到它的节点把它入队，其余节点把它留给这个节点，起始页整轮只抓一次——只要后启动的节点赶在上一个节点失去心跳之前（`REDIS_WORKER_TTL` 秒，默认 30）；隔得更久，记录已过期，它把起始页当作新一轮的再入队一次（第 4 节「接着抓」）。让出它的节点在日志里说明一句（`Left 1 start request(s) of my_spider to the worker that took them first`），统计项 `scheduler/start_requests/skipped` 计数。节点先后启动即可，不必同一时刻；但一轮抓取结束之前每一片都要有节点启动过，原因见第 4 节。

---

## 2. 一个请求怎么走

1. **入队**：任何一个节点的回调产出请求，调度器先交给去重过滤器（所有节点共用 `DUPEFILTER_KEY` 下的指纹），再算出它属于哪一片，推进那一片的队列。属于自己的也走 Redis 队列，不在内存里留。
2. **取出**：负责这一片的节点只从自己的队列取。取出时请求进入这个节点的在途集合，机制与 `RedisScheduler` 相同（一段 Lua 脚本完成「出队 + 记入在途 + 刷新心跳」）。
3. **确认**：响应被爬虫处理完，请求才从在途集合删除。

所以一个页面不管被哪个节点发现，都只由一个节点抓取一次。

### 请求归哪一片：`SHARD_BY`

| `SHARD_BY` | 决定分片的键 | 效果 |
|---|---|---|
| `"domain"`（默认） | 下载槽位的键：`meta["download_slot"]`，没有则是小写的主机名（端口不参与） | 一个站点永远在同一个节点手里，它的并发上限和 `DOWNLOAD_DELAY` 由一个节点掌握，与单机抓取一样；适合站点多的抓取 |
| `"request"` | 请求指纹（方法、规范化后的 URL、请求体） | 页面均匀打散到各片，适合站点少、页面多的抓取；同一个站点的请求分散在几个节点上，每个节点各有一份该站点的并发上限和延迟 |

分片号是键的 BLAKE2b 哈希对 `SHARD_COUNT` 取模，不用 Python 的 `hash()`（它每个进程的结果都不一样）。算分片的三个函数在 `aiofox.queue.shards` 里，爬虫之外也能用：

```python
from aiofox.queue.redis import shard_of, shard_queue_key   # 也可从 aiofox.queue.shards 导入

shard_of(request, SHARD_COUNT, SHARD_BY)            # -> 0 .. SHARD_COUNT - 1
shard_queue_key("my_spider:requests", shard, SHARD_COUNT)   # -> "my_spider:requests:1"
```

`shard_of` 接受 `Request`，也接受投递脚本给队列的映射（`{"url": ..., "callback": ...}`）。

---

## 3. Redis 里的键

以 `QUEUE_KEY = "my_spider:requests"`、3 片为例：

| 键 | 类型 | 内容 |
|---|---|---|
| `my_spider:requests:0` … `my_spider:requests:2` | ZSET | 各片待下载的请求，分数为 `-priority` |
| `my_spider:requests:<片>:workers` | ZSET | 这一片各节点的心跳时间 |
| `my_spider:requests:<片>:inflight:<节点 id>` | ZSET | 这个节点取走、尚未确认的请求 |
| `my_spider:requests:starts` | HASH | 这一轮已经入队的起始请求，各片共用一份（键是 `QUEUE_KEY` 加 `:starts`，不带分片号）；每个节点的心跳给它续期，抓取结束后由最后一个离开的节点删除 |
| `DUPEFILTER_KEY`（默认 `%(spider)s:dupefilter`） | ZSET | 全部节点共用的请求指纹 |
| `<NODE_STATUS_KEY><节点 id>`（开了节点状态时） | HASH | 一个节点的状态，见第 5 节 |

`SHARD_COUNT = 1` 时不分片：队列键就是 `QUEUE_KEY` 本身，与 `RedisScheduler` 用的是同一批键。

---

## 4. 什么时候结束

引擎每次心跳（5 秒）问一次调度器还有没有活干。对分片调度器来说，下面两条都成立，节点才结束：

1. **自己这一片的队列空了**；
2. **其它每一片**，要么没有存活的节点（`REDIS_WORKER_TTL` 内有心跳的节点数是 0），要么队列里没有排队的、也没有在途的请求——那些请求的回调可能产出新的请求，其中也许有自己这一片的。

由此而来的一些行为：

- **先干完的节点会等**其它有存活节点的分片，直到它们也没有排队和在途的请求。
- **没人负责的分片不拖住别人**：它的队列原样留着，等这一片的节点下次启动时再取。所以一轮抓取结束前每一片都要有节点启动过，否则留在那一片的请求没人抓。
- **节点挂了不丢请求**：它取走的请求还在在途集合里。任意一个节点的回收检查（至多每 10 秒一次，判断是否结束时再加一次）发现它的心跳过了 `REDIS_WORKER_TTL`，就把这些请求放回**它所在那一片**的队列；等那一片的节点再次启动时取走。已经导出过的 Item 可能再导出一次，与 `RedisScheduler` 一样。
- **接着抓**：抓取中断后（全部节点被停掉，或个别节点挂了），用同样的设置再启动各节点即可——请求和指纹都还在 Redis 里，已经入队的起始请求也还记着：全部节点停下后 `REDIS_WORKER_TTL` 秒（默认 30）之内重启的，不再去请求起始页；隔得更久的节点把它当作新一轮抓取，起始页再入队一次（已经抓过的会再抓一次，它的 Item 也再导出一份；翻出来的页面已被指纹过滤）。`DUPEFILTER_TIMEOUT` 不要设得比一轮抓取还短。
- **常驻采集**用 `SPIDER_IDLE = True`：节点不自己结束，请求由外部脚本投递（第 6 节）。

---

## 5. 节点状态：`NODE_STATUS_ENABLED` 与 `aiofox nodes`

默认关闭。打开后，每个节点在 Redis 里写一个小哈希，键是 `NODE_STATUS_KEY` 加上节点 id（`主机名:进程号:随机后缀`）：

```python
NODE_STATUS_ENABLED = True
```

### 写了什么

| 字段 | 内容 |
|---|---|
| `node` / `host` / `pid` | 节点 id、主机名、进程号 |
| `shard` | 负责的分片（`SHARD_ID`） |
| `status` | 运行中是 `running`；结束时是关闭原因（`finished`、`shutdown` …） |
| `started` / `updated` | 打开和最近一次写入的时间，UTC，ISO 8601 |
| `elapsed` | 打开至今的秒数 |
| `pages` / `items` / `failed` | 收到的响应数、导出的 Item 数、下载失败的请求数（不含被 HTTP 错误过滤器丢弃的响应） |

- 运行中的节点每 `NODE_STATUS_INTERVAL` 秒（默认 5）写一次，每次写入把键的过期时间设成 3 个周期（向上取整到秒）。节点崩溃后不再写入，最多 3 个周期就从 Redis 里消失。
- 节点结束时最后写一次（带关闭原因），保留 `NODE_STATUS_TTL` 秒（默认 3600）。
- Redis 写不进去只记一条警告（`Could not write the node status to Redis: …`，一次故障一条），抓取照常进行。状态是给看的，不是给调度用的。

### 看：`aiofox nodes`

```shell
aiofox nodes                          # 每个有节点的爬虫
aiofox nodes my_spider                # 只看一个爬虫
aiofox nodes my_spider --watch        # 每 2 秒刷新，Ctrl+C 停止（--interval SEC 改间隔）
aiofox nodes --json                   # JSON 数组，只输出一次
```

```text
my_spider: 3 node(s), 2 running
NODE                   SHARD  STATUS    PAGES  ITEMS  FAILED  ELAPSED  STARTED
host-a:41012:3f9c2a71      0  running     812   9360       3    05:12  19:34:56
host-a:41055:0be17d44      1  running     790   9134       0    05:12  19:34:56
host-b:917:5c2e8f10        2  finished   2450  28102      12    20:50  19:19:18
total                                    4052  46596      15
```

`STARTED` 按本机时区显示。`--json` 输出上表每个字段的 JSON 对象数组，外加所属的 `spider`：

```json
[
  {
    "node": "host-a:41012:3f9c2a71",
    "host": "host-a",
    "pid": 41012,
    "shard": 0,
    "status": "running",
    "started": "2026-12-09T11:34:56+00:00",
    "updated": "2026-12-09T11:40:08+00:00",
    "elapsed": 312,
    "pages": 812,
    "items": 9360,
    "failed": 3,
    "spider": "my_spider"
  }
]
```

- 连接和键前缀取自设置 `REDIS_URI`（或 `REDIS_TCP`）与 `NODE_STATUS_KEY`：在项目目录里运行时读项目的 `settings.py`，否则用 `-s` 给出，如 `aiofox nodes my_spider -s REDIS_URI=redis://127.0.0.1:6379/0`。不在项目里也能运行。
- Redis 里一个节点都没有时打印 `No node reports in Redis (a crawl reports with NODE_STATUS_ENABLED = True).`（指定了爬虫时是 `No node of the spider <名字> reports in Redis.`）；`--json` 时输出 `[]`。
- 连不上 Redis 时打印 `Could not read the nodes from Redis: …`，退出码为 1。
- `NODE_STATUS_KEY` 里 `%(spider)s` 后面要留点东西（默认的 `:nodes:`）：不带爬虫名的 `aiofox nodes` 靠它认出各个爬虫的节点。

---

## 6. 从爬虫之外投递

投递脚本不经过任何节点，直接往各片的队列里写。用与节点相同的两个函数算出该写哪个队列：

```python
from aiofox.queue.redis import priority_queue, shard_of, shard_queue_key

QUEUE_KEY, SHARD_COUNT = "my_spider:requests", 3
redis_tcp = {"host": "10.0.0.7", "port": 6379, "password": "password", "db": 1}

queues = [priority_queue(key=shard_queue_key(QUEUE_KEY, shard, SHARD_COUNT), redis_tcp=redis_tcp)
          for shard in range(SHARD_COUNT)]

request = {"url": "https://example.com/page/1", "callback": "parse", "priority": 10}
queues[shard_of(request, SHARD_COUNT, "request")].push(request)
```

请求的写法与投给 `RedisScheduler` 的一样（见[实战场景示例手册 §5](./examples.md#5-redis-分布式多机采集与外部任务投递)）。`SHARD_COUNT` 和 `SHARD_BY` 要与节点的一致：节点不重新计算队列里请求的分片，请求进的是哪一片的队列，就由哪一片的节点抓取。由外部持续投递的采集，节点用 `SPIDER_IDLE = True` 常驻。

---

## 7. 需要知道的几件事

- **分片是静态的。** `SHARD_COUNT` 和 `SHARD_BY` 在一轮抓取里不能变：变了之后键也变了，旧队列里的请求没有节点去取，直到按原配置再启动。没有运行中的再均衡，也不跨多个 Redis 实例（是同一个 Redis 上的几个队列）。
- **必须用 `RedisDupeFilter`。** 默认的内存去重在各个节点各管各的，同一个页面会被两个节点各抓一次。调度器启动时对此给出警告：`The memory dupefilter is not shared: a page that two nodes find is fetched twice. Set DUPEFILTER_CLASS to 'aiofox.dupefilters.RedisDupeFilter' for a crawl in shards`。
- **每片一个节点。** 同一片跑两个进程不在设计之内：它们共用一个队列，其中一个会在自己队列空了、另一个手里还有在途请求时先结束。
- **站点少时用 `"request"`。** 按 `domain` 分片，只有一个站点的抓取会整个落在一片上，其余节点没事干（下面的示例因此用 `SHARD_BY = "request"`）。
- **分片数与节点数。** 分片数可以多于节点数，多出来的分片队列照常接收请求，等节点启动时再抓；抓取要收尾，每一片都得有节点跑过一遍。

---

## 8. 示例与部署

| 文件 | 内容 |
|---|---|
| [`example/redis_shards/quotes_shard.py`](../example/redis_shards/quotes_shard.py) | 每个节点运行的爬虫：3 片、按请求分片、`RedisDupeFilter`、节点状态打开；`SHARD_ID` / `SHARD_COUNT` / `REDIS_URI` 取自环境变量 |
| [`example/redis_shards/feeder.py`](../example/redis_shards/feeder.py) | 从外部往各片的队列投递前 N 页 |
| [`deploy/docker-compose.shards.yml`](../deploy/docker-compose.shards.yml) | 一个 Redis 加三个分片节点，`docker compose -f deploy/docker-compose.shards.yml up --build` |

```shell
SHARD_ID=0 REDIS_URI=redis://127.0.0.1:6379/0 aiofox runspider example/redis_shards/quotes_shard.py -L INFO
SHARD_ID=1 REDIS_URI=redis://127.0.0.1:6379/0 aiofox runspider example/redis_shards/quotes_shard.py -L INFO
SHARD_ID=2 REDIS_URI=redis://127.0.0.1:6379/0 aiofox runspider example/redis_shards/quotes_shard.py -L INFO

aiofox nodes sharded_quotes -s REDIS_URI=redis://127.0.0.1:6379/0 --watch
```

三个节点都从第一页出发，这一页只入队一次（第 1 节）；之后谁发现的新页面归哪一片，各节点算得一样。站点共 60 页，按请求分片后三个节点分别抓到 17、21、22 页，导出 35、48、67 条 Item。全部抓完后三个节点各自结束，`aiofox nodes` 里它们的状态变成 `finished`，保留一小时。

---

## 9. 相关设置

| 设置 | 默认值 | 说明 |
|---|---|---|
| `SCHEDULER` | `MemoryScheduler` | 分片时设为 `"aiofox.core.scheduler.redis.ShardedRedisScheduler"` |
| `SHARD_COUNT` | `1` | 分片数，每个节点都要一样；`1` 时不分片 |
| `SHARD_ID` | `None` | 本节点负责的分片编号，`0` 到 `SHARD_COUNT - 1`；`SHARD_COUNT > 1` 时必须给 |
| `SHARD_BY` | `"domain"` | 请求按什么归片：`"domain"` 或 `"request"` |
| `NODE_STATUS_ENABLED` | `False` | 节点是否把自己的状态写进 Redis |
| `NODE_STATUS_INTERVAL` | `5` | 运行中的节点几秒写一次状态；`0` 或负数等于关闭 |
| `NODE_STATUS_TTL` | `3600` | 结束的节点保留多少秒 |
| `NODE_STATUS_KEY` | `"%(spider)s:nodes:"` | 节点状态的键前缀，`%(spider)s` 替换为爬虫名 |
| `QUEUE_KEY` / `REDIS_URI` / `REDIS_TCP` / `REDIS_WORKER_TTL` / `REDIS_INFLIGHT_TIMEOUT` / `DUPEFILTER_*` | — | 与 `RedisScheduler` 相同，见[断点续爬与 Redis](./persistence.md) 第 4 节 |

---

## 10. 测试

- `tests/test_sharded_scheduler.py`：请求归哪一片（主机名而不是端口或大小写决定、`download_slot` 优先、按请求指纹、映射与 `Request` 结果一致、换个进程结果不变）、每个节点只取自己那一片、发现的请求进它该去的队列、共享指纹、挂掉的节点的在途请求回到自己那一片、什么时候等别的分片、什么时候不用等、关闭时把未完成的请求放回、回收检查每一片都做、Redis 不可用时不拖垮节点、按设置构造与设置错误时的提示、内存去重的警告、各节点把起始请求只入队一次；以及三次真实抓取（本地测试站，13 页各抓一次；按域名分片时整个站点在一个节点上；晚启动的节点不再请求起始页）。跑在 fakeredis 上。
- `tests/test_redis_scheduler.py` 的 `TestTheStartRequestsOfACrawl`：起始请求一轮只入队一次（先后启动、同时启动、下一轮重新来过、半路停下、worker 的存活与过期、最后一个离开时清除、同一个 URL 两种请求、清空队列）。跑在 fakeredis 上。
- `tests/test_node_status.py`：运行中按周期写、键的过期时间、停止写入后自动消失、结束时写关闭原因并保留、Redis 写不进去只是警告；读取（按爬虫、字节与文本、缺字段）；`aiofox nodes` 的表格、JSON、`--watch`、没有节点、连不上 Redis、连接取自设置；以及一次自己报告自己的真实抓取。
- `tests/test_integration_services.py` 的 `TestACrawlInShardsOnAServer`：对真实 Redis，同一进程里两个分片抓本地测试站，每页恰好一次，晚启动的节点不再请求起始页。只有设置了 `TEST_REDIS_URI` 才会跑；2026-12-10 对着一次性的真实 Redis 跑过，通过。
