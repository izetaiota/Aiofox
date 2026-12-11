# 测试、调试与开发贡献指南

本文档面向 Aiofox 开发者，涵盖测试执行、类型检查、端到端验证、性能剖析、打包发布规范及开源合规要求。

---

## 1. 开发环境准备

```shell
git clone https://github.com/izetaiota/Aiofox.git
cd Aiofox
python -m venv .venv
source .venv/Scripts/activate   # Windows Git Bash（Linux/macOS 用 .venv/bin/activate）
pip install -e .
pip install -e ".[dev]"         # 开发 / 测试依赖：mypy、fakeredis[lua]、Pillow、ruff、prometheus_client 与三个 SOCKS 库（见 pyproject.toml 的 [project.optional-dependencies]）
```

确认环境版本：

```shell
python --version   # 需 Python 3.12+
aiofox version     # AIOFOX 1.0.0
```

---

## 2. 运行测试与质量检查

### 2.1 单元测试套件

测试目录位于 `tests/`，包含以下测试模块：

| 测试文件 | 覆盖范围 |
|---|---|
| `tests/test_engine_memory_management.py` | `ExecutionEngine.heart_beat` 定期 GC 与异常处理 |
| `tests/test_engine_task_beat.py` | `ExecutionEngine.task_beat` 批量拉取、活跃/空闲节拍与背压 |
| `tests/test_engine_request_tracking.py` | 引擎把请求记为「在途」直到结果被处理完（持久化调度器据此在关闭时归还未完成请求）、调度器 `release` 与解析器输出处理 |
| `tests/test_httpx_handler.py` | 用替身替换 httpx：`HttpxDownloadHandler` 发出的请求参数（请求体、Cookie、重定向）、按代理与加密套件借出和收回客户端（在途各占一个、空闲上限、代理数上限）、异常映射与 `close()` |
| `tests/test_handler_connections.py` | 四个 HTTP 处理器对本地服务的连接计数（12 个请求只占 1 个连接，并发时在途各占一个）、`DOWNLOAD_KEEP_ALIVE = False`、请求级 Cookie 不串到下一个请求、库自己跟随重定向时的 Cookie、`DOWNLOAD_TLS_VERIFY` 与 `close()` |
| `tests/test_metrics.py` | 指标类型（counter / gauge / histogram）与注册表、`MetricsMiddleware` 的计数（响应、失败、被错误过滤丢弃的响应、域名上限、统计汇总、下载器 gauge、Item 去向）、Prometheus 文本格式（用官方解析器校验）、端点的启停与端口占用、`LogStats` 日志行，以及本地抓取后的指标与 `/metrics` 端到端测试 |
| `tests/test_proxy_pool.py` | 代理与代理池（规范化、选择策略、失败暂停与恢复、刷新与剔除）、`ProxyPoolMiddleware` 单元测试（分配、绕过、换代理重试、耗尽）、aiohttp 处理器缺 `aiohttp-socks` 时的提示，以及经本地转发代理的端到端抓取：五个 HTTP 处理器各用自己的代理、出错即换、暂停后恢复、从接口读取代理、健康检查剔除、代理用完时的两种选择、SOCKS 代理（`tests/proxies.py` 里的极简 SOCKS5 服务，没装对应的 SOCKS 库时自动跳过） |
| `tests/test_ban_detection.py` | `BanDetectionMiddleware` 单元测试（状态码 / 正则 / 选择器 / 爬虫钩子四种判断与标记、只标记 / 等一会儿 / 换代理 / 改走浏览器、次数上限、缓存命中、`handle_ban` 自定义分流），以及本地服务 403 与验证码页面上的端到端抓取（标记后进回调、等一会儿拿到真页面、分流用完之后内置重试接手、经另一个代理、在浏览器里；浏览器用例未装 Playwright 时自动跳过） |
| `tests/test_fingerprints.py` | `PLAYWRIGHT_INIT_SCRIPTS`（用假 Playwright 看每个上下文收到的脚本、`.js` 文件条目、缺 `add_init_script` 时的提示，加一次真实浏览器抓取）、`CURL_IMPERSONATE` / `meta["impersonate"]` 与 UA / TLS 指纹联动（`CURL_IMPERSONATE_USER_AGENT` / `meta["impersonate_user_agent"]`：用替身记录 curl_cffi 收到的参数，加几次对本地回显服务的真实请求，看发出去的 `User-Agent` 和 `sec-ch-ua` 是所模仿浏览器自己的）；依赖缺失时自动跳过 |
| `tests/test_adaptive_concurrency.py` | `AdaptiveConcurrencyMiddleware` 耗时统计、动态调并发与上下限保护 |
| `tests/test_autothrottle.py` | `AutoThrottleMiddleware`：按域名（下载槽位）记延迟、间隔的算法与上下限、惩罚（429 / 5xx、传输异常、被标记封禁的响应）与回落、浏览器请求与缓存命中不参与、收尾时的统计，加一次真实抓取；`Downloader.slot_of()` |
| `tests/test_httpcache_redis.py` | 同步 Redis 客户端、`RedisCacheStorage`（存取一致、键、值是 JSON 行加原始正文、过期时间、连不上时）、缓存中间件换用 Redis 存储，以及两次抓取（第二次由 Redis 提供）；跑在 fakeredis 上，未安装时自动跳过 |
| `tests/test_py312_upgrade.py` | Python 3.12 升级、打包元数据、`CoreStats` UTC、`AioHttpDownloadHandler`、`AsyncRedis.aclose`、`cmdline`、`find_spec`、`AIOFOX_*` 环境变量与 `aiofox.cfg` 回归测试 |
| `tests/test_downloader_slots.py` | 按域名划分的下载 Slot、浏览器 Slot 与页面并发上限、`download_slot` 分组、Slot 延迟、运行期并发调整、请求路由与 `DOWNLOAD_HANDLER` 设置（含无项目环境） |
| `tests/test_dupefilter.py` | 请求指纹、`MemoryDupeFilter`、调度器去重（`dont_filter`、统计、关闭时在途请求回队） |
| `tests/test_retry_middleware.py` | `RetryMiddleware` 的状态码 / 异常重试、指数退避、`Retry-After` 与放弃规则 |
| `tests/test_playwright_pool.py` | 用假 Playwright 测试 `BrowserPool` 与 `PlaywrightDownloadHandler`：上下文复用与回收、崩溃重启、会话上下文、资源拦截、等待与错误映射、指纹设置、页面动作（click / fill / press / scroll / wait）、截图、按请求的 Cookie 与代理、`playwright_timeout` 时间预算 |
| `tests/test_feed_export.py` | `Item` / `Field` 校验、JSON Lines / CSV 导出器、`FeedExporter` 与 CLI 导出选项 |
| `tests/test_cli_commands.py` | `aiofox new`（含生成的项目中间件可被启用）、`aiofox run`、`aiofox genspider`（可选域名、生成的爬虫不做修改即可运行）、抓取在启动阶段失败时进程以退出码 1 结束、每个命令的帮助都能格式化（恰好折在冒号后面的帮助文字不会被当成标题）、`-L` / `--logfile` / `--nolog` 日志选项 |
| `tests/test_queue_convert.py` | `Request` / `FormRequest` / `JsonRequest` 经调度队列序列化往返后字段完整保留 |
| `tests/test_redis_scheduler.py` | Redis 队列（出队 + 在途集合 + Lua 脚本回收死亡 worker 的请求）、`RedisScheduler`、起始请求一轮只入队一次（先后启动的 worker、下一轮重新来过、半路停下、worker 的存活与过期）、连接配置（`REDIS_URI` / `REDIS_TCP`）与 `RedisDupeFilter`；跑在 `fakeredis[lua]` 上，未安装时自动跳过 |
| `tests/test_sharded_scheduler.py` | 分片调度器 `ShardedRedisScheduler`：请求归哪一片（主机名而不是端口或大小写决定、`download_slot` 优先、按请求指纹、映射与 `Request` 结果一致、换个进程结果不变）、每个节点只取自己那一片、发现的请求进它该去的队列、共享指纹、挂掉的节点的在途回请求回到自己那一片、什么时候等别的分片、设置错误时的提示与内存去重的警告、各节点把起始请求只入队一次，以及三次真实抓取（本地测试站的 13 页各抓一次；晚启动的节点不再请求起始页）；跑在 `fakeredis[lua]` 上，未安装时自动跳过 |
| `tests/test_node_status.py` | `NodeStatus` 扩展（按周期写、键的过期时间、停止写入后自动消失、结束时写关闭原因并保留、Redis 写不进去只是警告）、状态的读取（按爬虫、字节与文本、缺字段）、`aiofox nodes` 的表格 / JSON / `--watch` / 没有节点 / 连不上 Redis，以及一次自己报告自己的真实抓取；跑在 fakeredis 上，未安装时自动跳过 |
| `tests/test_jobdir.py` | `JOBDIR` 状态写入与恢复：队列 / 在途 / 指纹三部分、临时文件原子替换、正常跑完清空、跳过 `start_requests()`，以及端到端续爬 |
| `tests/test_graceful_shutdown.py` | Ctrl+C / SIGTERM 走正常关闭：在途请求放回调度器、`finish_reason = shutdown`、状态落盘，含端到端用例 |
| `tests/test_builtin_middlewares.py` | 内置下载器中间件单元测试（按中间件管理器的方式经依赖注入构建）：请求头工具、按设置启用（opt-in）、`DefaultHeaders`、`UserAgent`、`Redirect`、`HttpError`、`Cookies`、自动路由 `HybridRouting`、HTTP 缓存（含自定义 Policy / Storage）、下载异常映射与被忽略的请求 |
| `tests/test_middlewares_e2e.py` | 内置中间件的端到端抓取：重定向、Cookie、请求头、HTTP 错误过滤、HTTP 缓存（含浏览器渲染页缓存）与自动路由；浏览器用例未装 Playwright 时自动跳过 |
| `tests/test_files_pipeline.py` | `FilesPipeline` / `ImagesPipeline` 单元测试（用假 `engine.download` 代替真实下载）：内容哈希存储、`uptodate` 复用、统计、管道构造，缩略图与尺寸过滤（未装 Pillow 时自动跳过） |
| `tests/test_db_pipelines.py` | MongoDB / MySQL 管道：Item 转文档、攒批与定时刷写、发不出去的批次保留重试、整批被拒时对半分开、收尾时正在写的刷写被等完、唯一键、MySQL 断线重连、按设置构造与缺驱动时的报错，以及用替身存储和 SQLite 存储的端到端抓取；两个存储的用例未装驱动时自动跳过 |
| `tests/test_integration_services.py` | 对真实服务器：Redis 上的 HTTP 缓存（两次抓取）、分片抓取（同一进程里两个分片抓本地测试站，每页恰好一次；晚启动的节点不再请求起始页）、MongoDB / MySQL 管道真写真读（唯一键覆盖、17 MB 的条目、连接被服务器断开后的重连）和两次真实抓取。只有设置了 `TEST_REDIS_URI` / `TEST_MONGO_URI` / `TEST_MYSQL_HOST` 才会连，否则整组跳过 |
| `tests/test_plugins.py` | 插件：插件能写什么（压到 `addon` 优先级、项目 / 爬虫 / 命令行优先、删不掉项目给的配置、出错后配置对象恢复原状）、点了名的插件在 `Crawler` 上的结果（组件、顺序、项目关掉插件的组件、不是插件时的报错）、`aiofox plugins`（用假的入口点验输出与退出码）、`aiofox newplugin`（生成的文件、名字校验、生成的包能加载并把它自带的测试跑一遍），以及两次真实抓取 |
| `tests/test_debugging.py` | 调试工具：`VERBOSE_LOGGING` 详细日志、快照存取（`load_snapshot`）、`aiofox list`、`aiofox shell`（`-c`、标准输入、`fetch` / `view` / `await_`、`--snapshot`、`--spider`、退出码与引擎停止） |
| `tests/test_downloader_signals.py` | 下载器发送 `request_reached_downloader` / `response_downloaded` 的时机与顺序、失败的信号处理器不影响下载、`request_left_downloader` 不发送 |
| `tests/test_error_logs.py` | 引擎从错误中恢复时的 ERROR 日志带 traceback（起始请求失败、向调度器确认失败、爬取状态保存与心跳失败、关闭爬虫失败） |
| `tests/test_stats.py` | `STATS_CLASS` 选择统计收集器：默认、`DummyStatsCollector`、自定义类 |
| `tests/test_type_annotations.py` | 检查包内每个函数的参数与返回值都有注解；装了 mypy 时实际运行 `mypy`（未安装时自动跳过） |
| `tests/test_ci_report.py` | `.github/scripts/ci_report.py`：从 `unittest` 日志里读出失败与错误的用例，写成注解（测试名、抛出位置、异常）与运行页汇总；日志没有结论时给出日志末尾 |
| `tests/test_crawl_e2e.py` | 通过真实 `CrawlerProcess` 对本地 HTTP 服务做端到端抓取（去重、重试、导出、自适应并发、普通回调、被丢弃的 Item、`engine.download()`、文件 / 图片管道），以及真实浏览器抓取（页面动作、Cookie / 截图 / 超时 / 指纹） |
| `tests/test_web_reporter.py` | 抓取进度上报（`WEB_REPORT_DIR`）：任务文件的约定（整份替换、读不出按没有算）、`WebReporter` 各自的行为（快照、item 截断、日志文件、写不进去只记一次、记录启动它的命令行）、真实抓取上报自己、`STOP` 文件让它收尾 |
| `tests/test_webui_jobs.py` | Web UI 的任务管理：`job.json` 的读回、`-a` / `-s` 参数的校验、进程存活判断、增量读取日志和 item（含 item 文件被重写时的编号）、对已有任务目录的接管（已结束的判定、僵留进程的宽限、保留数量、删除规则）、启动失败、监听循环、`aiofox list` 结果的缓存 |
| `tests/test_webui_server.py` | `aiofox web` 的接口与页面：登录（默认账号 aiofox / aiofox、免密、密码、令牌与 Cookie、失败延时）、请求来源的限制、从界面启动抓取并读回（参数、状态、停止、重跑、删除、清理）、列表分页与汇总、事件流（Server-Sent Events）、静态文件与单页应用的回退、未构建界面时的说明、`aiofox web` 在独立进程里运行 |
| `tests/test_webui_external.py` | 别处启动的抓取：任务目录的扫描（只认写完整的文件、启动中的不被抢占）、上报目录与任务目录是否同一个、真实的 `aiofox run` 进程被界面接管、读回、停止、被强杀记为失败、界面启动前就跑完的抓取作为历史出现 |
| `tests/test_webui_browser.py` | 用 Playwright 打开构建好的界面：从爬虫页启动一个抓取，在它的任务页看到结束，在任务列表里看到它已完成（没有 chromium 或没有构建产物时自动跳过） |
| `tests/test_check_wheel.py` | `.github/scripts/check_wheel.py`：wheel 里是否带着与仓库一致的全部界面文件和全部模板文件（`aiofox startproject` / `aiofox newplugin` 复制的那一批），界面是否是为 wheel 自己的版本号构建的；仓库里提交的页面也要与 `aiofox/VERSION` 的版本号对得上 |

运行全部测试（建议开启 `-W default` 检查弃用警告）：

```shell
python -W default -m tests.run_tests
```

端到端抓取是整套测试的主要耗时来源：每个用例都要等待引擎 5 秒心跳判定空闲。以下用例在依赖缺失时自动跳过（`pip install "aiofox[playwright]" && python -m playwright install chromium` 装齐浏览器环境；`pip install "aiofox[dev]"` 装齐 fakeredis / Pillow / mypy / SOCKS 库）：

- 真实浏览器用例（`test_crawl_e2e.py`、`test_middlewares_e2e.py`、`test_ban_detection.py`、`test_fingerprints.py` 与 `test_debugging.py` 中驱动真实浏览器的部分）需要 Playwright 与 chromium；`test_webui_browser.py` 还需要构建好的界面（构建产物在仓库里，只有把它删掉时才会跳过）；
- `test_redis_scheduler.py` 里连接 Redis 的用例（`TestRedisQueue` / `TestProducerQueue` / `TestRedisScheduler` / `TestTheStartRequestsOfACrawl` / `TestRedisDupeFilter`）需要 `fakeredis[lua]`（`TestRedisConfiguration` 只构造客户端，不需要）；`test_sharded_scheduler.py` 同样需要 `fakeredis[lua]`（回收走 Lua 脚本），`test_node_status.py` 只需要 `fakeredis`；
- `test_proxy_pool.py` 的 SOCKS 用例只跑装了对应 SOCKS 库的处理器（httpx 需要 `socksio`，requests 需要 `PySocks`，aiohttp 需要 `aiohttp-socks`），curl_cffi 用例与 `test_fingerprints.py` 的 `CURL_IMPERSONATE` 用例需要 curl_cffi；
- `test_files_pipeline.py` 的图片管道用例（`TestImagesPipeline`，含缩略图与尺寸过滤）需要 Pillow；
- `test_db_pipelines.py` 的 `TestMongoStore` / `TestMySQLStore` 需要 pymongo / pymysql（`pip install "aiofox[mongodb]"` / `pip install "aiofox[mysql]"`）；其余用例用替身，不需要驱动；
- `test_integration_services.py` 只在环境变量指明服务器时才连：`TEST_REDIS_URI`、`TEST_MONGO_URI`、`TEST_MYSQL_HOST`（可配 `TEST_MYSQL_PORT` / `TEST_MYSQL_USER` / `TEST_MYSQL_PASSWORD` / `TEST_MYSQL_DB`）。它对服务器是真写（含 17 MB 的条目），只该指向一次性的测试服务器，例如：

  ```shell
  docker run -d --rm -p 127.0.0.1:26379:6379 redis:7-alpine
  docker run -d --rm -p 127.0.0.1:27018:27017 mongo:7
  docker run -d --rm -p 127.0.0.1:23306:3306 -e MYSQL_ROOT_PASSWORD=secret mysql:8.3
  TEST_REDIS_URI=redis://127.0.0.1:26379/0 TEST_MONGO_URI=mongodb://127.0.0.1:27018 TEST_MYSQL_HOST=127.0.0.1 \
      TEST_MYSQL_PORT=23306 TEST_MYSQL_PASSWORD=secret python -m unittest tests/test_integration_services.py -v
  ```

  Redis 上的两组用例用自己的键前缀并在结束时删掉它们（缓存条目、分片的队列和指纹），不清空整个库。这套用例对真实服务器跑通的记录见[差距分析与优化路线 §9.2](./gap-analysis.md#92-v10x-这一轮的核验记录)。
- `test_type_annotations.py` 的 `TestMypy` 需要 mypy。

其余用例不依赖这些可选包。

运行单个测试文件：

```shell
python -W default -m unittest tests/test_py312_upgrade.py -v
```

生成测试覆盖率报告（需安装 `coverage`）：

```shell
pip install coverage
coverage run -m tests.run_tests
coverage report
coverage html
```

### 2.2 全仓语法检查与静态检查（ruff）

Python 3.12 对无效转义字符会抛出 `SyntaxWarning`，提交前建议运行：

```shell
python -W error::SyntaxWarning -m compileall -q aiofox cegex example tests start.py setup.py
```

静态检查用 [ruff](https://docs.astral.sh/ruff/)，规则集是最小的一档（`select = ["E9", "F"]`：语法错误与 pyflakes 能确定的问题，如未使用的导入、未定义的名字），**不强制格式**：

```shell
pip install "aiofox[dev]"     # ruff 在 dev extra 里
ruff check .
```

配置在 `pyproject.toml` 的 `[tool.ruff]`；`cegex/` 与根目录的 `start.py` 是随仓库保留的旧演示脚本，不在检查范围内。

### 2.3 端到端冒烟验证

```shell
# 1. 单文件爬虫（默认 HttpxDownloadHandler）
python -W default example/single_quotes.py

# 1b. 登录、JSON 接口两个示例（对 quotes.toscrape.com 实跑，各导出 100 条）
aiofox runspider example/login_quotes.py -o login_quotes.jsonl -L INFO
aiofox runspider example/ajax_quotes.py -o ajax_quotes.jsonl -L INFO

# 2. 项目模式爬虫（验证 aiofox.cfg 与 find_spec 加载）
cd example/project_quotes
aiofox crawl quotes

# 3. 切换为 AioHttpDownloadHandler 验证
AIOFOX_DOWNLOAD_HANDLER="aiofox.core.downloader.handlers.aiohttp.AioHttpDownloadHandler" \
  python -W default example/single_quotes.py

# 4. HTTP 与浏览器混合抓取，并导出 JSON Lines（需 pip install "aiofox[playwright]" 与 chromium）
aiofox runspider example/hybrid_quotes.py -o quotes.jsonl -L INFO
```

### 2.4 类型检查（mypy）

整个 `aiofox` 包带完整类型注解并随包发布 `py.typed` 标记。开发时在仓库根目录运行：

```shell
pip install "aiofox[dev]"
python -m mypy
```

- 配置在 `pyproject.toml` 的 `[tool.mypy]`：检查范围是 `aiofox` 包（`files = ["aiofox"]`）、`python_version = "3.12"`、`no_implicit_optional` 等；没有类型信息的第三方库在 `[[tool.mypy.overrides]]` 里单独忽略。
- 目标是 **0 错误**：提交前 `python -m mypy` 应当以 `Success: no issues found` 结束。
- `dev` extra 要求 `mypy >= 2.4`，代码按这个版本校验，其它版本的结果可能不同。它对「返回类型含 `None` 的函数在末尾隐式返回」会报错，所以包内这类函数一律写显式的 `return None`。确实无法用注解表达的动态部分才用 `# type: ignore[错误码]`，并且必须带错误码（`warn_unused_ignores` 开着，多余的 ignore 本身会报错）。
- `tests/test_type_annotations.py` 守住这一点：它检查包内每个函数的参数与返回值都有注解（只依赖标准库），并在装了 mypy 时实际运行 `python -m mypy`（未安装时自动跳过）。新增或修改包内代码时请保持注解完整，否则该测试会失败。

### 2.5 持续集成（GitHub Actions）

`.github/workflows/ci.yml` 在每次推送到 `main`、`feat/**`、`fix/**` 以及每个 Pull Request 上运行，同一分支上的新推送会取消尚未结束的旧运行：

| 任务 | 内容 |
|---|---|
| `lint` | Python 3.12：`ruff check .`、`compileall`（告警视为错误）、`python -m mypy` |
| `test` | Python 3.12 与 3.13 各一遍：安装 `.[dev,playwright]` 与 chromium 后运行 `python -W default -m tests.run_tests`；每个失败的用例以注解的形式标在运行页面上（测试名、抛出位置、异常），页面顶部有汇总；失败时保留测试日志产物 |
| `build` | `python -m build`、`twine check dist/*`，确认 wheel 里带着与仓库一致的全部界面文件和全部模板文件、界面是为 wheel 自己的版本号构建的（`.github/scripts/check_wheel.py`），并上传构建出的分发包 |
| `web` | Node.js 22 与 pnpm：安装前端的依赖，ESLint、样式检查、类型检查与构建，然后把构建结果与仓库里提交的界面文件逐字节比对（见 [2.6 节](#26-界面web)） |

Pull Request 模板（`.github/pull_request_template.md`）里的清单就是这几项：测试全绿、`ruff` 与 `mypy` 无报告、文档与实际行为一致。Issue 模板在 `.github/ISSUE_TEMPLATE/`。

注解与汇总由 `.github/scripts/ci_report.py` 写出：它读测试日志（`unittest` 的输出格式），每个 `FAIL` / `ERROR` 段落对应一条注解，内容是测试名、抛出异常的位置（检出目录内的文件与行号）和完整的异常信息；日志里没有结论行（套件没有跑起来或中途停止）时，把日志末尾作为一条注解。日志本身和产物要登录才能查看，注解不用。

### 2.6 界面（`web/`）

Web UI 的源码在 `web/`，是一个独立的 Node 工程（Node.js 20.19+、pnpm）。改了它之后：

```shell
cd web
pnpm install
pnpm lint               # ESLint
pnpm lint:stylelint     # 样式
pnpm build              # vue-tsc 类型检查，然后构建到 aiofox/libs/webui/static/
```

- 构建产物提交进仓库并随 wheel 发布，所以**改了 `web/` 里的任何文件都要重新 `pnpm build`，并把产物一起提交**。同样的源码在哪个平台上构建结果都逐字节相同（`web/**` 的换行符固定为 LF，构建产物不做换行转换），CI 会重新构建并与提交的文件比对，不一致就失败。构建会读取 `aiofox/VERSION`（`web/vite.config.ts`），所以**改版本号也算**。
- `web/src/types/import/` 下的声明和 `web/.auto-import.json` 由插件在每次构建时生成，但也在仓库里：全新克隆靠它们通过类型检查和 lint。
- 开发时 `pnpm dev` 起开发服务器（`http://localhost:3006`），接口代理到本机正在运行的 `aiofox web`（8090）。开发服务器不带 CSP，改动请在 `aiofox web` 提供的构建后页面上再走一遍。
- `tests/test_webui_browser.py` 用 Playwright 打开构建好的界面走一遍（启动一个抓取，看着它结束），需要 chromium。

更详细的约定见 [Web UI](./webui.md) 第 8 节。

---

## 3. 性能剖析与调试

### 3.1 使用 `--profile` 进行 CPU 剖析

所有 `aiofox` CLI 命令均支持 `--profile FILE`：

```shell
aiofox crawl quotes --profile crawl.prof
python -m pstats crawl.prof
```

### 3.2 排查背压与并发状态

在 `LOG_LEVEL = "DEBUG"` 下，`ExecutionEngine.heart_beat` 每 5 秒输出一行实时状态：

```text
<logstats: quotes> pid: 14476, transferring: 4, queue: 12, active: 0, ingress: 16, scraper-active: 2, scraper-queue: 0, scraper-size: 24576
```

- `transferring`：正在网络传输中的请求数
- `queue`：各下载 Slot 中排队待发的请求数之和
- `active`：已进入下载器但尚未完成的请求数（`transferring + queue`，达到 `CONCURRENT_REQUESTS` 触发背压）
- `ingress`：引擎层面正在流转中的请求总数
- `scraper-size`：解析器中积压的响应体总字节数（超过 `SCRAPER_SLOT_MAX_ACTIVE_SIZE` 触发背压）

---

## 4. 打包与版本发布

项目采用标准 **PEP 621** 打包配置：

- 元数据单一配置源：`pyproject.toml`（动态读取 `aiofox/VERSION`）
- 兼容入口：`setup.py`（仅调用 `setuptools.setup()`）
- 静态资源清单：`MANIFEST.in`（确保 `aiofox/VERSION`、`aiofox/templates/` 与构建好的界面 `aiofox/libs/webui/static/` 随源码包 `sdist` 一起打包）

本地构建分发包：

```shell
pip install build twine
python -m build
twine check dist/*
python .github/scripts/check_wheel.py dist/*.whl   # wheel 里带着与仓库一致的全部界面文件和模板文件，界面是为这个版本号构建的
```

更新版本号只需修改 `aiofox/VERSION`（例如改为 `0.1.1`），重新构建即可，构建过程不会自动篡改版本号。界面构建时也读这个文件（`web/vite.config.ts` 把版本号编进页面），所以改了版本号还要在 `web/` 里重新 `pnpm build`，并把 `aiofox/libs/webui/static/` 里的产物一起提交；忘了的话，`check_wheel.py` 和测试套件（`tests/test_check_wheel.py`）会报出页面是为哪个版本号构建的。

### 4.1 容器镜像（Docker）

仓库根目录的 `Dockerfile` 基于 `python:3.12-slim`，有两个 target：

```shell
docker build -t aiofox .                     # 默认：HTTP 处理器 + Playwright 与 Chromium
docker build --target http -t aiofox:http .  # 只有 HTTP 处理器，镜像小得多
```

镜像以非 root 用户运行，入口是 `aiofox` 命令。挂载本机的爬虫项目来跑：

```shell
docker run --rm -v "$PWD:/project" -w /project aiofox crawl myspider
```

`browser` target 支持两个构建参数：`PLAYWRIGHT_VERSION` 固定 playwright 包的版本（它对应的 Chromium 构建必须存在于下载源上），`PLAYWRIGHT_DOWNLOAD_HOST` 指向浏览器下载源的镜像，官方 CDN 很慢的网络用得上：

```shell
docker build \
  --build-arg PLAYWRIGHT_VERSION=1.57 \
  --build-arg PLAYWRIGHT_DOWNLOAD_HOST=https://cdn.npmmirror.com/binaries/playwright \
  -t aiofox .
```

浏览器装在 `/ms-playwright`（`PLAYWRIGHT_BROWSERS_PATH`），所有用户可用。`.dockerignore` 把测试、文档、示例、界面的源码（`web/`，镜像用的是包里已构建的界面）与本地缓存挡在构建上下文之外，镜像里只有包本身。

---

## 5. 编写测试与贡献规范

英文的贡献指南见 [CONTRIBUTING.md](../CONTRIBUTING.md)，与本节说的是同一套约定。

1. **新增异步测试**：请继承 `unittest.IsolatedAsyncioTestCase`（不要把 `async def test_*` 写在普通 `unittest.TestCase` 中）。
2. **使用真实 `Settings` 对象**：测试配置相关逻辑请使用 `aiofox.settings.Settings({...})`，避免向内置 `dict` 动态挂载属性。
3. **新增测试纳入入口**：新增 `tests/test_*.py` 后，请把其中的测试类注册到 `tests/run_tests.py` 的 `TEST_CASES` 列表（端到端测试放在列表末尾）；只有出现在 `TEST_CASES` 里的用例才会被 `python -m tests.run_tests` 执行。
4. **类型注解**：包内新增或修改的函数请带完整的参数与返回值注解（`tests/test_type_annotations.py` 会检查，`python -m mypy` 需保持 0 错误）。
5. **Python 3.12 编码风格**：
   - 使用标准 `datetime.now(timezone.utc)` 而非 `datetime.utcnow()`
   - 使用 `inspect.iscoroutinefunction` 而非 `asyncio.iscoroutinefunction`
   - 不使用 Python 2 遗留语法（`class X(object):`、`super(Cls, self)`、`from __future__ import division`）；`from __future__ import annotations` 不在其列——`aiofox/` 下的模块都以它开头，`tests/` 下的模块不用
   - 若新增非 `.py` 包内静态文件，请同步更新 `MANIFEST.in` 与 `pyproject.toml` 中的 `[tool.setuptools.package-data]`（界面文件和 `aiofox/templates/` 下的模板由 `.github/scripts/check_wheel.py` 核对确实进了 wheel）
6. **开源协议合规**：本项目采用 MIT 协议并 fork 自 `ihandmine/aioscpy`，修改与分发时请保留 `LICENSE` 中上游原作者与本项目的版权声明。
7. **改了界面**：`web/` 里的任何改动（包括 `aiofox/VERSION`，界面构建时读取它）都要重新构建（`pnpm build`）并把 `aiofox/libs/webui/static/` 里的产物一起提交，否则 CI 的比对会失败；第三方许可声明 `NOTICE.txt` 由构建生成，不用手改（见 [2.6 节](#26-界面web)）。
