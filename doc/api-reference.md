# 核心类与工具集 API 参考

本文档补充介绍 Aiofox 中除 `Spider` / `Request` / `Response` 之外的核心管理类与实用工具函数。

---

## 1. 配置管理（`aiofox.settings`）

`Settings`（继承自 `BaseSettings`，实现 `MutableMapping`）提供带优先级的类型安全配置访问接口：

| 方法 | 返回类型 | 说明 |
|---|---|---|
| `get(name, default=None)` | `Any` | 获取原始配置值 |
| `getbool(name, default=False)` | `bool` | 支持 `0`/`1`、`True`/`False`、`'0'`/`'1'`、`'True'`/`'False'`、`'true'`/`'false'` |
| `getint(name, default=0)` | `int` | 转为整数 |
| `getfloat(name, default=0.0)` | `float` | 转为浮点数 |
| `getlist(name, default=None)` | `list` | 列表返回副本；字符串按逗号 `,` 自动拆分（适合环境变量） |
| `getdict(name, default=None)` | `dict` | 字典返回副本；字符串按 JSON 自动反序列化 |
| `getwithbase(name)` | `BaseSettings` | 合并 `<name>_BASE` 与 `<name>`（如 `DOWNLOADER_MIDDLEWARES`） |
| `set(name, value, priority='project')` | `None` | 仅当新优先级 `>=` 原优先级时覆盖 |
| `setdict(values, priority='project')` | `None` | 批量写入配置字典 |
| `setmodule(module, priority='project')` | `None` | 加载模块中所有全大写属性 |
| `getpriority(name)` / `maxpriority()` | `int \| None` | 查询单个配置或全局最高优先级 |
| `freeze()` / `frozen` | `None` / `bool` | 冻结配置使其不可变（`copy()` 返回可变副本） |
| `copy_to_dict()` | `dict` | 导出为普通字典 |

辅助函数：
- `aiofox.settings.overridden_settings(settings)`：迭代返回所有被用户覆写（值不同于 `default_settings`）的 `(key, value)` 键值对。

---

## 2. 统计收集器（`aiofox.libs.statscollectors`）

爬虫运行过程中可通过 `crawler.stats`（或在 Spider 中通过 `self.crawler.stats`）读写运行时指标：

| 类 | 说明 |
|---|---|
| `StatsCollector` | 统计基类，爬虫关闭时受 `STATS_DUMP` 控制打印汇总 |
| `MemoryStatsCollector`（默认） | 内存统计收集器，并在 `spider_stats[spider.name]` 保留关闭后的统计字典 |
| `DummyStatsCollector` | 空实现，高吞吐下不需要统计时可通过 `STATS_CLASS` 切换以零开销关闭统计 |

常用方法：
- `get_value(key, default=None, spider=None)` / `get_stats(spider=None)`
- `set_value(key, value, spider=None)` / `set_stats(stats, spider=None)`
- `inc_value(key, count=1, start=0, spider=None)`
- `max_value(key, value, spider=None)` / `min_value(key, value, spider=None)`
- `clear_stats(spider=None)`

---

## 3. 队列与请求序列化（`aiofox.queue`）

### 3.1 请求序列化转换（`aiofox.queue.convert`）
- `request_to_dict(request, spider=None) -> dict`：将 `Request` 转为可序列化字典，`callback` / `errback` 转为 Spider 实例方法名。
- `request_from_dict(d, spider=None) -> Request`：将字典还原为经过 `call_grace_instance` 包装的请求对象（支持恢复 `FormRequest` / `JsonRequest`）。

### 3.2 内置队列工厂函数

| 模块与函数 | 同步/异步 | 底层后端 | 典型用途 |
|---|---|---|---|
| `aiofox.queue.memory.memory_queue(spider)` | 异步 | `asyncio.Queue` | `MemoryScheduler` 默认后端 |
| `aiofox.queue.redis.aio_priority_queue(key, redis_tcp, spider)` | 异步 | `redis.asyncio` ZSET | `RedisScheduler` 分布式消费后端 |
| `aiofox.queue.redis.priority_queue(key, redis_tcp)` | 同步 | `redis.StrictRedis` ZSET | 外部脚本同步向分布式队列推送任务 |
| `aiofox.queue.redis.create_redis_client(redis_tcp)` / `create_sync_redis_client(redis_tcp, **defaults)` | 异步 / 同步 | `redis.asyncio` / `redis` 客户端 | 按 `REDIS_URI`（URL）或 `REDIS_TCP`（参数字典）建一个客户端；同步的给事件循环之外用（Redis 缓存存储、`aiofox nodes`） |
| `aiofox.queue.shards.shard_of(request, count, by)` / `shard_queue_key(key, shard, count)` | 同步（只做计算） | — | 分片调度器与投递脚本共用的规则：一个请求归哪一片、那一片的队列叫什么（也导出在 `aiofox.queue.redis` 下） |
| `aiofox.queue.rabbitmq.priority_queue(key, mq)` | 同步 | `pika.BlockingConnection` | RabbitMQ 优先级消息队列（需 `aiofox[rabbitmq]`） |

异步 Redis 队列带**确认与在途回收**：`pop` 由 Lua 脚本原子完成「出队 + 写入该 worker 的在途集合 + 刷新心跳」，处理完后调度器调用 `finish(request)` 确认删除；worker 心跳（`REDIS_WORKER_TTL`，默认 30 秒）过期或请求在途超过 `REDIS_INFLIGHT_TIMEOUT`（默认 600 秒，`0` 关闭）时，`recover(timeout)` 把它们放回队列。起始请求走 `push_start(request)`：入队与「这一轮已经取走」由一段 Lua 脚本一次完成，几个 worker 里的第一个把它入队，其余的跳过；抓取结束时 `release_starts()` 清掉这份记录。内存队列额外提供 `peek_all()` / `extend(items)`，供 `JOBDIR` 续爬快照与恢复使用。详见[断点续爬与 Redis](./persistence.md)。

分片调度器 `ShardedRedisScheduler` 用的是同一批队列，每片一个：`shard_of(request, count, by)` 按稳定哈希给出请求的分片号（`by` 是 `'domain'` 或 `'request'`），`shard_queue_key(key, shard, count)` 给出那一片的队列键（`<key>:<shard>`）。队列的 `live_workers_size()` 是心跳仍在有效期内的节点数，分片调度器据此判断别的分片有没有节点在负责。详见[分布式分片与节点状态](./distributed.md)。

---

## 4. 依赖注入接口（`aiofox.inject`）

- `call_grace_instance(obj, *args, only_instance=None, **kwargs)`：
  - `obj` 可传入类本身，或传入 `DI_CREATE_CLS` 中注册的字符串名称（如 `"crawler_process"`、`"engine"`）；
  - 通过元类 `object_ref` 自动为目标类注入 `di` 与 `logger` 类属性；
  - `only_instance=True` 返回包装后的类本身而非实例。
- `load_object(path: str)`：按完整点路径（如 `"aiofox.http.Request"`）动态导入并返回类/函数/对象。
- `walk_modules(path: str)`：递归导入并返回包路径下的所有子模块。
- `DependencyInjection.load_all_spider(dirname: str) -> dict`：基于 `importlib.util.module_from_spec` + `find_spec` 扫描目录并返回 `{spider.name: spider_cls}` 映射。

---

## 5. 常用工具函数（`aiofox.utils`）

### 5.1 `aiofox.utils.tools`

| 函数 | 说明 |
|---|---|
| `get_project_settings() -> Settings` | 读取 `aiofox.cfg`、项目 `settings.py` 与 `AIOFOX_*` 环境变量并返回合并后的 `Settings` |
| `get_config(use_closest=True) -> ConfigParser` | 读取所有层级 `aiofox.cfg` 配置文件 |
| `init_env(project='default', set_syspath=True)` | 初始化项目环境变量与 `sys.path` |
| `call_helper(f, *args, **kwargs)` | 统一调用同步或异步可调用对象（基于 `inspect.iscoroutinefunction`） |
| `async_generator_wrapper(wrapped)` | 将异步生成器、协程、同步生成器或普通返回值统一包装为 `AsyncGeneratorType` |
| `to_unicode(text, encoding=None, errors='strict')` / `to_bytes(...)` | `bytes` 与 `str` 安全互转 |
| `dumps_compact(obj, **kwargs) -> str` | `json.dumps`，各部分之间不留空格（`{"a":1,"b":[1,2]}`；给了 `indent` 时冒号后留一个空格）。抓取写出去就不再改动的 JSON 文本都由它写：JSON Lines 导出的一行、CSV 单元格里的列表或字典、aiohttp 处理器发出的 JSON 请求体、请求指纹与 JSON 队列里存的请求体、进度上报的 `items.jsonl`。除此之外 Aiofox 直接用标准库的 `json`，不替换也不包装 |
| `referer_str(request)` | 安全提取适合日志打印的 `Referer` 请求头 |
| `singleton(cls)` | 轻量单例类装饰器 |
| `memoizemethod_noargs(method)` | 基于 `WeakKeyDictionary` 的无参方法结果缓存装饰器 |
| `exec_js_func(js_file_path, func_name, func_params=None, cwd_path=None, cmd_path='node')` | 通过 `PyExecJS` 调用 Node.js 执行本地 JS 文件中的指定函数 |

### 5.2 `aiofox.utils.common`

- `inside_project() -> bool`：检查是否配置了 `AIOFOX_SETTINGS_MODULE` 或存在 `aiofox.cfg`。
- `closest_aiofox_cfg(path='.') -> str`：从 `path` 向上查找最近的 `aiofox.cfg` 路径。
- `build_component_list(compdict, custom=None) -> list`：按权重排序中间件/管道/扩展字典并剔除值为 `None` 的禁用项。
- `arglist_to_dict(arglist) -> dict`：将 `['k1=v1', 'k2=v2']` 转为字典。

### 5.3 `aiofox.utils.othtypes`

- `urlparse_cached(request_or_response) -> ParseResult`：基于弱引用缓存的 `urllib.parse.urlparse`，避免重复解析同一请求 URL。
- `CaselessDict`：键大小写不敏感的字典类。
- `LocalCache(limit=None)`：基于 `OrderedDict` 的定长 FIFO 内存缓存（模块内置 `dnscache = LocalCache(10000)`）。
- `LocalWeakReferencedCache(limit=None)`：支持容量上限的弱引用键缓存。
- `SequenceExclude(seq)`：用于取反成员判断的辅助对象。

---

## 6. 续爬状态目录（`aiofox.libs.job`）

`JobDir(path)` 封装 `JOBDIR` 指向的一个目录，状态是其中的单个 pickle 文件 `crawl_state.pickle`：

| 方法 | 说明 |
|---|---|
| `load() -> dict \| None` | 读取保存的状态；文件不存在或无法反序列化（被截断等）时返回 `None`，抓取从头开始 |
| `save(state)` | 先写临时文件再 `os.replace` 原子替换，中途崩溃不会留下半截文件 |
| `clear()` | 删除状态文件（正常跑完、`finish_reason == "finished"` 时由调度器调用） |
| `exists -> bool` | 状态文件是否已存在 |

由 `MemoryScheduler` 在设置了 `JOBDIR` 时使用（见[断点续爬与 Redis](./persistence.md)）。

---

## 7. 媒体下载管道（`aiofox.libs.pipelines`）

| 类 / 异常 | 说明 |
|---|---|
| `FilesPipeline` | 下载 Item 的 `FILES_URLS_FIELD`（默认 `file_urls`）字段列出的文件，按内容 SHA-1 存到 `FILES_STORE`，记录（`url` / `path` / `checksum` / `status`）写入 `FILES_RESULT_FIELD`（默认 `files`）；`FILES_STORE` 未设置时 `from_crawler` 抛 `NotConfigured` |
| `ImagesPipeline` | 在文件管道基础上按文件魔数校验图片；装 Pillow 后支持 `IMAGES_THUMBS` 缩略图与 `IMAGES_MIN_WIDTH` / `IMAGES_MIN_HEIGHT` 尺寸过滤 |
| `FileException` / `ImageException` | 在 `media_content` 等钩子里抛出以拒绝某个文件 |

可覆盖的钩子：`get_media_requests(item, spider)`、`media_content(request, response, item=None)`、`file_path(request, response, item=None)`、`media_downloaded(result, request, response, item=None)`、`item_completed(results, item, spider)`。下载经由 `ExecutionEngine.download()`，全部下载器中间件生效。详见[文件与图片管道](./pipelines.md)。

---

## 8. 调试用下载器中间件（`aiofox.libs.downloadermiddlewares.debug` / `snapshot`）

- `debug.VerboseLoggingMiddleware`：`VERBOSE_LOGGING = True` 启用，把每个请求与响应的头和正文以 DEBUG 级别打进日志；`VERBOSE_LOGGING_MAX_BODY`（默认 `2048`）限制每个正文的字符数。模块级 `body_preview(body, limit)` 与 `headers_preview(headers)` 负责截断与格式化。
- `snapshot.SnapshotMiddleware`：设置 `SNAPSHOT_DIR` 后启用，每个响应连同其请求存为一个 pickle 文件；`snapshot_name(request)` 生成文件名（「方法 + URL」SHA-1 前 16 位），`meta["dont_snapshot"] = True` 排除单个请求。模块级 `save_snapshot(path, request, response)` 与 `load_snapshot(path) -> TextResponse`（响应带 `snapshot` 标志、`response.request` 已还原；pickle 会执行其中的代码，只打开可信来源的快照）。

详见[调试工具](./debugging.md)。

---

## 9. 命令模块（`aiofox.commands.shell` / `aiofox.commands.list`）

- `shell.Command`：`aiofox shell` 的实现（`requires_project = False`）。主要部件：`ShellSpider`（不带 `--spider` 时使用的空爬虫，`name = "shell"`）、`EngineThread`（在独立线程里运行引擎，`run(coro)` 把协程交给它的事件循环并返回结果）、`Console`（控制台命名空间与 `fetch` / `view` / `await_` / `shelp` 助手）。命令默认覆盖 `JOBDIR = None` 与 `STATS_DUMP = False`（不读取、不清掉进行中的抓取状态），控制台退出时引擎以 `shell` 为原因关闭。
- `list.Command`：`aiofox list` 的实现（`requires_project = True`），加载 `NEWSPIDER_MODULE`（默认 `spiders/`）目录并逐行打印排序后的爬虫名。

详见[调试工具](./debugging.md)。
