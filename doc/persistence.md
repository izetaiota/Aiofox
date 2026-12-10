# 断点续爬与 Redis

一次抓取被中断（Ctrl+C、进程被杀、机器重启）之后，可以从断点继续而不是从头再来。Aiofox 提供两种方式，按调度器选择：

| | 单机续爬 | Redis 多 worker |
|---|---|---|
| 调度器 | `MemoryScheduler`（默认） | `RedisScheduler` |
| 状态保存在 | 本地目录 `JOBDIR` | Redis |
| 适用场景 | 单进程抓取，开发与中小型任务 | 多个进程 / 多台机器共用一个队列 |
| 进程被强杀后 | 从最近一次快照续爬，快照之间的请求会重新抓取 | 在途请求由其它 worker 接手 |

两种方式都建立在同一套机制上：请求从调度器取出后一直算作「在途」，直到它的响应（或下载失败）被爬虫处理完才确认完成；爬虫关闭时，所有未完成的请求都会回到队列。

---

## 1. 正常退出

`Ctrl+C` 或 `SIGTERM` 不再直接杀掉任务，而是走正常关闭流程：

1. 每个打开的爬虫以 `shutdown` 为原因关闭，最多等待 `SHUTDOWN_TIMEOUT`（默认 10 秒）；
2. 正在下载、排队等待处理的请求放回调度器；
3. 日志与统计里 `finish_reason` 为 `shutdown`。

再按一次 `Ctrl+C` 则立即退出。正常跑完的抓取 `finish_reason` 为 `finished`。

---

## 2. 单机续爬：`JOBDIR`

在 `settings.py` 或 `custom_settings` 里指定一个目录：

```python
class MySpider(Spider):
    name = "my_spider"
    custom_settings = {"JOBDIR": "crawl-state/my_spider"}
```

引擎运行期间每隔 `JOBDIR_SAVE_INTERVAL`（默认 30 秒）把状态写到 `crawl-state/my_spider/crawl_state.pickle`，关闭时再强制写一次。写入先落到临时文件再原子替换，中途被杀不会留下半截文件。状态包含三部分：

- 队列里还没下载的请求；
- 正在处理（在途）的请求；
- 去重过滤器已经见过的指纹。

下次用**同一个 `JOBDIR`** 启动时，日志出现

```text
Resuming crawl from crawl-state/my_spider: 812 pending request(s), 1430 seen request(s)
```

队列与指纹被恢复，`start_requests()` 被跳过（那些种子要么在队列里，要么已经抓过）。

### 什么时候清空

| 结束方式 | 状态文件 |
|---|---|
| `finish_reason == "finished"`（正常跑完） | 删除 |
| `shutdown`（Ctrl+C / SIGTERM）或进程被杀 | 保留，供下次续爬 |

想从头开始，删掉 `JOBDIR` 目录即可。

### 需要知道的几件事

- **中断后新增的种子不会生效。** 续爬会跳过 `start_requests()`，要加入新的起始 URL，先清空 `JOBDIR`。
- **两次快照之间完成的请求会被再抓一次。** 默认 30 秒一次快照，被强杀时最多损失一个间隔内的进度；对时效敏感的站点可以把 `JOBDIR_SAVE_INTERVAL` 调小。
- **回调必须是爬虫的方法。** 回调写成本地函数或 lambda 的请求无法保存，日志会给出 `Cannot save request …` 的警告，这类请求不会被续爬。
- **Item 可能重复。** 续爬只恢复请求，不记录已经导出的 Item；配合追加写的导出文件时，请在下游按业务主键去重。
- **`meta` 里只能放能被 pickle 的对象。** 调度队列会序列化请求，lambda、闭包这类对象无法入队（见 [中间件与缓存](./middlewares.md) 里关于页面动作的说明）。

---

## 3. Redis 队列与去重

```python
# settings.py
SCHEDULER = "aiofox.core.scheduler.redis.RedisScheduler"
DUPEFILTER_CLASS = "aiofox.dupefilters.RedisDupeFilter"

# 二选一：连接 URL，或连接参数
REDIS_URI = "redis://:password@10.0.0.7:6379/1"
# REDIS_TCP = {"host": "10.0.0.7", "port": 6379, "password": "password", "db": 1}
```

连接参数取 `REDIS_URI`（URL 字符串）或 `REDIS_TCP`（传给 `redis.asyncio.Redis` 的关键字参数），前者优先。两者都不配置时，客户端按 `redis.asyncio` 的默认值连接本机 `127.0.0.1:6379`。连不上 Redis 时不会悄悄退回内存队列：日志先给出一条 `Could not reach Redis` 警告，抓取在第一次入队时以 `ConnectionError` 失败。

### Redis 里的键

| 键 | 类型 | 内容 |
|---|---|---|
| `QUEUE_KEY`（默认 `%(spider)s:requests`） | ZSET | 待下载的请求，分数为 `-priority`（优先级大的先出队） |
| `<QUEUE_KEY>:workers` | ZSET | 每个 worker 的心跳时间 |
| `<QUEUE_KEY>:inflight:<worker_id>` | ZSET | 该 worker 取走、尚未完成的请求 |
| `<QUEUE_KEY>:starts` | HASH | 这一轮抓取已经入队的起始请求（见下面「起始请求」） |
| `DUPEFILTER_KEY`（默认 `%(spider)s:dupefilter`） | ZSET | 已见过的请求指纹 |

### 取出与确认

`pop` 由一段 Lua 脚本原子完成「出队 + 写入在途集合 + 刷新心跳」；请求处理完后 `finish` 确认，从在途集合删除。因此 **worker 被强杀不会丢单**：

- 某个 worker 超过 `REDIS_WORKER_TTL`（默认 30 秒）没有心跳，即被视为死亡，它在途的请求由任意存活 worker **立即**放回队列；
- 存活 worker 的请求在途超过 `REDIS_INFLIGHT_TIMEOUT`（默认 600 秒，`0` 关闭）也会被放回，用于卡死的请求。

每个 worker 空闲时（或队列取空时）都会做一次回收检查，至多每 10 秒一次。自己的任务做完但**其它存活 worker 仍有在途请求**时，worker 不会退出——那些请求可能产出新的请求。

### 去重

`RedisDupeFilter` 用一条 `ZADD key fp now NX` 完成判重，所有 worker 共享同一份指纹。`DUPEFILTER_TIMEOUT`（秒）给指纹加上首次出现后的过期时间，默认 `None` 永不过期。不配 `DUPEFILTER_CLASS` 时，默认的内存去重在多 worker 之间各管各的，同一个请求可能被不同的 worker 各抓一次。

### 起始请求

每个 worker 都会执行 `start_requests()`，而起始请求带着 `dont_filter`（下一轮抓取还要从起始页出发），去重过滤器不管它们。`RedisScheduler` 因此在 Redis 里记下这一轮已经入队的起始请求（`<QUEUE_KEY>:starts`）：第一个取到它的 worker 把它入队，其余的跳过，并在日志里说明一句（`Left 1 start request(s) of my_spider to the worker that took them first`），统计项 `scheduler/start_requests/skipped` 计数——否则起始页会被每个晚启动的 worker 再抓一遍。

这份记录随 worker 的心跳续期（`REDIS_WORKER_TTL` 秒），晚启动的 worker 要在上一个 worker 失去心跳之前启动才算同一轮。由此而来的一些行为：

- **抓取正常结束**：最后一个离开的 worker 删除它，下一次启动是新一轮抓取，起始页照常请求。
- **抓取半路停下**（Ctrl+C、被杀、全部 worker 挂掉）：记录留着。在 `REDIS_WORKER_TTL` 秒（默认 30）之内重启的 worker 不再去请求起始页（它还没抓完的那份在队列里，或由回收检查放回队列）；隔得更久，记录自行过期，重启的 worker 把起始页再入队一次——已经抓过的会再抓一次，它的 Item 也再导出一份。
- **自定义的 `start_requests()`** 同样适用：一个起始请求按队列对它的编码来辨认，同一个 URL 用两个回调请求就是两个起始请求。

### 需要知道的几件事

- **超时短于最长请求耗时会重复处理。** `REDIS_INFLIGHT_TIMEOUT` 必须大于单个请求可能占用的最长时间（含重试），否则还在正常处理的请求会被放回队列、再抓一次。
- **续爬靠的是同一个爬虫名。** 队列键与指纹键都带 `%(spider)s`，换名字等于换了一个队列。
- **Item 同样可能重复。** 被放回的请求已经导出过 Item 时，会再导出一次。
- **Redis 不可用时不会丢数据，但会刷日志。** 心跳与回收失败只记录警告，恢复后自动继续。

要把请求固定分给各个节点（每一片一个队列，由一个节点负责），用 `ShardedRedisScheduler`：同一套心跳、确认与在途回收，见[分布式分片与节点状态](./distributed.md)。

---

## 4. 相关设置

| 设置 | 默认值 | 说明 |
|---|---|---|
| `JOBDIR` | `None` | 单机续爬的状态目录，设置后启用 |
| `JOBDIR_SAVE_INTERVAL` | `30` | 两次状态快照之间的秒数 |
| `SHUTDOWN_TIMEOUT` | `10` | Ctrl+C / SIGTERM 时等待爬虫正常关闭的秒数 |
| `REDIS_URI` / `REDIS_TCP` | — | Redis 连接，URL 或参数字典 |
| `QUEUE_KEY` | `%(spider)s:requests` | 队列键 |
| `REDIS_WORKER_TTL` | `30` | worker 多少秒没有心跳算作死亡 |
| `REDIS_INFLIGHT_TIMEOUT` | `600` | 存活 worker 的请求在途多少秒后被放回，`0` 关闭 |
| `DUPEFILTER_CLASS` | `aiofox.dupefilters.MemoryDupeFilter` | 设为 `aiofox.dupefilters.RedisDupeFilter` 使用 Redis 去重 |
| `DUPEFILTER_KEY` | `%(spider)s:dupefilter` | Redis 去重键 |
| `DUPEFILTER_TIMEOUT` | `None` | 指纹过期秒数 |

---

## 5. 怎么确认续爬生效

- 中断后看统计的 `finish_reason`：`shutdown` 表示正常关闭，请求已放回；`JOBDIR` 目录下有 `crawl_state.pickle`。
- 再次启动，日志里应有 `Resuming crawl from …` 一行。
- 把两次运行的导出结果按 URL 合并去重后，与不中断的一次完整抓取对比：数量应一致，缺失为 0。
