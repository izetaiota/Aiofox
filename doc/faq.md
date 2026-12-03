# 高频问题与源码级踩坑指南（FAQ）

本文档汇总了 Aiofox 在实际开发与迁移过程中最容易遇到的问题，所有解释均基于当前源码实现。

---

## Q1：Redis 分布式模式下报 `ValueError: Function ... is not an instance method`？

**原因**：
`aiofox/queue/convert.py` 中的 `request_to_dict()` 会将 `callback` 和 `errback` 反查为 Spider 的方法名字符串存入 Redis，出队时再由 `getattr(spider, name)` 还原。因此**不能传入 `lambda`、嵌套局部函数或模块级普通函数**。

**解决**：
将回调函数定义为 Spider 类的实例方法，通过 `self.parse_detail` 传入：

```python
# 错误
yield Request(url, callback=lambda r: self.handle(r))

# 正确
yield Request(url, callback=self.parse_detail, cb_kwargs={"tag": "detail"})
```

---

## Q2：普通 `Request(method="POST", body=...)` 经 Redis 队列后请求体丢失？

**原因**：
查看 `aiofox/queue/convert.py` 中的 `request_from_dict()`：反序列化还原请求体时，框架会依据 `_class` 字段识别 `FormRequest` 和 `JsonRequest` 并恢复 `body` / `json` 字典；普通 `Request` 的 `body` 不会被自动恢复。

**解决**：
分布式模式下发送 POST 表单或 JSON 请求时，统一使用 `FormRequest(formdata=...)` 或 `JsonRequest(jsondata=...)`（并通过 `call_grace_instance` 构造）。

---

## Q3：重写了 `start_requests()` 后，为什么内存模式报 `Crawler not found task exists in spider.start_urls`？

**原因**：
`aiofox/crawler.py` 第 49 行在启动前会对内存调度器执行检查：

```python
if not self.spider.start_urls and "memory" in self.settings['SCHEDULER']:
    raise self.di.get("exceptions").UsageError("Crawler not found task exists in spider.start_urls.")
```

因此即使完全重写了 `start_requests()`，如果 `start_urls` 为空也会触发该校验。

**解决**：
在内存调度模式下保留至少一个非空 `start_urls`（例如放入口 URL 列表，并在 `start_requests()` 中遍历它）。

---

## Q4：为什么在 `Spider.custom_settings` 中修改 `DOWNLOAD_HANDLER` 或 `SCHEDULER` 没有生效？

**原因**：
`aiofox/utils/tools.py` 中的 `get_project_settings()` 在项目启动初期就把 `SCHEDULER` 和 `DOWNLOAD_HANDLER` 绑定到了 `DI_CONFIG['scheduler']` 与 `DI_CREATE_CLS['downloader_handler']`。后续 `Crawler.__init__()` 合并 `Spider.custom_settings` 时，不会重新刷新全局变量 `settings_ins['DI_CREATE_CLS']`。

**解决**：
将 `DOWNLOAD_HANDLER` 和 `SCHEDULER` 配置在以下任一位置：
1. 项目 `settings.py` 中（推荐）；
2. 环境变量中：`AIOFOX_DOWNLOAD_HANDLER=...`、`AIOFOX_SCHEDULER=...`。

---

## Q5：运行期间调用 `crawler.settings.set(...)` 报 `TypeError: Trying to modify an immutable Settings object`？

**原因**：
`Crawler.__init__()` 在初始化完成后会调用 `self.settings.freeze()` 将配置对象冻结为不可变状态，防止运行中意外篡改全局配置。

**解决**：
- 业务动态状态不要回写到 `crawler.settings`，改为存放在 Spider 实例属性、中间件实例属性或 `request.meta` 中；
- 若在单元测试或插件中测试动态调参逻辑，可先用 `settings.copy()` 生成未冻结副本。

---

## Q6：执行 `aiofox crawl quotes -o out.json` 为什么没有生成 `out.json` 文件？

**原因**：
`aiofox/commands/__init__.py` 的 `BaseRunSpiderCommand` 目前仅解析了 `-o` / `-O` / `-t` 参数，底层尚未实现 Scrapy 式的 Feed Export 文件导出器。

**解决**：
通过自定义 `ItemPipeline`（推荐，见 [示例手册：JSONL 落盘](./examples.md#4-自定义-item-pipeline-数据落盘jsonl)）或在单文件爬虫的 `process_item(self, item)` 中自行写入文件/数据库。

---

## Q7：爬虫抓完后一直不退出，或者 Redis 队列刚空就立刻退出了？

**原因**：
由 `SPIDER_IDLE` 控制（`aiofox/spider.py` 的 `spider_idle()` 监听 `signals.spider_idle`）：
- `SPIDER_IDLE = False`（`default_settings.py` 默认值）：队列和下载/解析槽均空闲时，引擎自动关闭爬虫。
- `SPIDER_IDLE = True`：`spider_idle()` 抛出 `DontCloseSpider`，爬虫保持常驻等待新请求。

**解决**：
- 一次性采集任务：确保 `SPIDER_IDLE = False`；
- Redis 分布式常驻消费：设置 `SPIDER_IDLE = True`。

---

## Q8：Windows 终端输出日志图标乱码或字符错位怎么办？

**原因**：
部分 Windows 控制台使用 GBK 编码，或对 VS16 emoji（如 `⚠️`）渲染宽度为 2 列但光标只前进 1 列。

**解决**：
`aiofox/utils/log.py` 已内置自动适配机制：
- 自动检测 `sys.stdout.encoding`，不支持 Unicode 图标时自动去掉图标；
- Windows 下自动对窄基字符 VS16 图标补空格防重叠；
- 如需手动彻底关闭控制台图标，可在 `settings.py` 中设 `LOG_ICON = False`；文件日志默认已关闭图标（`LOG_FILE_ICON = False`）。

---

## Q9：升级到 Python 3.12 后，`httpx` 代理或自定义下载器报错？

**原因**：
`httpx >= 0.28` 移除了 `AsyncClient(proxies=...)`，改为 `proxy=`（单字符串）和 `mounts=`（字典映射）；`aiohttp >= 3.10` 弃用了 `TCPConnector(verify_ssl=False)` 并在无运行事件循环时限制创建 `TCPConnector`。

**解决**：
Aiofox `0.1.0` 已在内置 `HttpxDownloadHandler` 与 `AioHttpDownloadHandler` 中完成适配。如你有自定义下载器子类，请同步：
- `httpx`：改用 `proxy=` / `mounts=`、`content=`（bytes）、`AsyncClient(cookies=...)`、`await response.aread()`；
- `aiohttp`：改用 `ssl=False`、在异步方法内惰性创建 `TCPConnector`、`aiohttp.ClientTimeout(total=...)`。

---

## Q10：统计中的 `start_time` / `finish_time` 与 `datetime.now()` 相减报 `TypeError: can't subtract offset-naive and offset-aware datetimes`？

**原因**：
Python 3.12 弃用了 `datetime.utcnow()`，`CoreStats` 已升级为 timezone-aware 的 `datetime.now(timezone.utc)`。

**解决**：
在你的扩展或脚本中也使用带时区的 UTC 时间：

```python
from datetime import datetime, timezone

elapsed = (datetime.now(timezone.utc) - stats.get_value("start_time")).total_seconds()
```

---

## Q11：如何排查爬取慢、卡顿或内存持续增长？

1. **查看 5 秒心跳日志**（设 `LOG_LEVEL = "DEBUG"`）：
   观察 `<logstats: ...> transferring / queue / active / ingress / scraper-active / scraper-queue / scraper-size`：
   - `active` 长期等于 `CONCURRENT_REQUESTS` → 下载慢或目标站响应慢，可适当提高 `CONCURRENT_REQUESTS_PER_DOMAIN` 或检查代理延迟；
   - `scraper-size` 接近 `SCRAPER_SLOT_MAX_ACTIVE_SIZE`（默认 5 MB）→ 解析或 Pipeline 写入过慢，需优化 `process_item` 为异步非阻塞或提高 `CONCURRENT_ITEMS`。
2. **调整内存回收频率**：确认 `GC_ENABLED = True`，内存敏感场景可将 `GC_FREQUENCY` 从 `10` 调小（如 `5`）。
3. **CPU 热点剖析**：使用 `aiofox crawl <spider> --profile run.prof`，再用 `python -m pstats run.prof` 分析耗时函数。
