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
| `aiofox.queue.rabbitmq.priority_queue(key, mq)` | 同步 | `pika.BlockingConnection` | RabbitMQ 优先级消息队列（需 `aiofox[rabbitmq]`） |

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
| `referer_str(request)` | 安全提取适合日志打印的 `Referer` 请求头 |
| `singleton(cls)` | 轻量单例类装饰器 |
| `memoizemethod_noargs(method)` | 基于 `WeakKeyDictionary` 的无参方法结果缓存装饰器 |
| `exec_js_func(js_file_path, func_name, func_params=None, cwd_path=None, cmd_path='node')` | 通过 `PyExecJS` 调用 Node.js 执行本地 JS 文件中的指定函数 |
| `monkey_patch_json()` / `install_patch_method()` | 将标准库 `json.dumps` / `json.loads` 替换为 `ujson`（在 `CrawlerProcess.start()` 自动调用） |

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
