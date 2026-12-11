# Changelog

本项目变更记录遵循 [Keep a Changelog](https://keepachangelog.com/zh-CN/1.1.0/) 规范，版本号遵循语义化版本（Semantic Versioning）。

---

## [Unreleased]

### Changed
- **发版时多一道核对**：`.github/scripts/check_wheel.py` 除了核对 wheel 里带着与仓库一致的全部界面文件和模板文件，还核对界面是为 wheel 自己的版本号构建的——前端的构建会读取 `aiofox/VERSION` 并把版本号编进脚本，所以改了版本号就要在 `web/` 里重新构建页面。测试套件里对应多了一条用例，对仓库里提交的页面做同样的核对（发 `1.0.0` 时的第一个提交改了版本号却没有重新构建，当时只有 CI 的 `web` 作业报了出来）。

## [1.0.0] - 2026-12-11

这一版同时发出 Web UI（`aiofox web`，路线图里 `v0.4.x` 阶段的内容）和路线图 `v1.0.0` 阶段的内容，没有单独的 0.4.0。

### Added
- **HTTP 缓存存进 Redis**（`HTTPCACHE_STORAGE = 'aiofox.libs.httpcache.RedisCacheStorage'`，默认仍是磁盘）：几台机器共用一份缓存。每个响应是 Redis 里的一个值——一行 JSON（状态码、URL、响应头、标志、存入时间）加原始正文，不用 pickle；键是 `<HTTPCACHE_KEY>:<缓存键>`（`HTTPCACHE_KEY` 默认 `'%(spider)s:httpcache'`），`HTTPCACHE_EXPIRATION_SECS` 直接作为 Redis 的过期时间。连接取 `REDIS_URI` / `REDIS_TCP`，连接与读写的超时都是 5 秒。Redis 连不上时抓取照常进行：读不到当未命中，写不进去记一条警告，两种情况都计入统计 `httpcache/error`。缓存的存储有了基类 `aiofox.libs.httpcache.CacheStorage`（两个同步方法 `retrieve_response` / `store_response`，爬虫结束时调用可选的 `close()`）；`aiofox.libs.httpcache.storage` 里的 `cache_entry()` 与 `response_from_entry()` 是内置的两种存储共用的编解码。另增 `aiofox.queue.redis.create_sync_redis_client()`：给事件循环之外用的同步 Redis 客户端（线程里的存储、命令行），入参与 `create_redis_client()` 相同。
- **自动限速 AutoThrottle**（下载器中间件 `AutoThrottleMiddleware`，权重 805，`AUTOTHROTTLE_ENABLED`，默认关闭）：每个域名的请求间隔跟着它自己的响应延迟走——每收满 `AUTOTHROTTLE_WINDOW_SIZE`（默认 20）个响应，间隔定为 `max(平均延迟, AUTOTHROTTLE_TARGET_LATENCY) / AUTOTHROTTLE_TARGET_CONCURRENCY`，夹在 `max(DOWNLOAD_DELAY, AUTOTHROTTLE_MIN_DELAY)` 与 `AUTOTHROTTLE_MAX_DELAY` 之间；所以一个域名每秒最多被问「目标并发 / 目标延迟」次（默认 8 次），比目标更慢的站点按比例再放慢。状态码在 `AUTOTHROTTLE_PENALTY_STATUS_CODES` 里（默认 429、500、502、503、504）、传输出错、被反爬检测判为封禁或换一种方式重新请求时，间隔立刻乘以 `AUTOTHROTTLE_PENALTY`（默认 2），之后每收满一个健康的窗口回落 10%；`AUTOTHROTTLE_DEBUG` 打印每一次调整。浏览器请求和缓存命中的响应不参与；可以和自适应并发同时开启（一个管整个抓取的并发，一个管每个域名的间隔）。抓取结束时的统计里有 `autothrottle/<域名>/delay`、`autothrottle/<域名>/latency` 与 `autothrottle/<域名>/penalties`。
- **UA 与 TLS 指纹联动**（`CURL_IMPERSONATE_USER_AGENT`，默认开启）：`curl_cffi` 处理器模仿浏览器时（`CURL_IMPERSONATE`、`TLS_CIPHERS = True` 或单请求 `meta["impersonate"]`），请求带该浏览器自己的 `User-Agent` 和客户端提示（`sec-ch-ua`、`sec-ch-ua-mobile`、`sec-ch-ua-platform` 等），请求自带的这几个请求头——`USER_AGENT`、`DEFAULT_HEADERS` 给的，或爬虫写在请求上的——不再发出；`Accept`、`Accept-Language`、`Referer`、Cookie 等其它请求头照发。以前设置了 `USER_AGENT`，发出去的就是自己的 UA 配所模仿浏览器的 TLS 指纹和 `sec-ch-ua`，`TLS_CIPHERS = True` 每次随机换浏览器时更是如此。这几个请求头由 curl_cffi 按所模仿的浏览器补上，Aiofox 不另存一份 UA（curl_cffi 升级、新增浏览器档位后也不会对不上），所以这类请求的 `request.headers` 里没有 `User-Agent`；请求原本带了 UA 时，DEBUG 日志里有一行说明。要在模仿浏览器的请求里发自己的 UA（比如写明爬虫的身份），设 `CURL_IMPERSONATE_USER_AGENT = False`，或只对某个请求设 `meta["impersonate_user_agent"] = False`。说明见 `doc/anti-block.md` 第 3.1 节。
- **MongoDB / MySQL 管道**（`aiofox.libs.pipelines.MongoPipeline` / `MySQLPipeline`，在 `ITEM_PIPELINES` 里注册；可选依赖 `aiofox[mongodb]`（pymongo）与 `aiofox[mysql]`（PyMySQL），`aiofox[all]` 不变）：Item 先转成文档（时间 → ISO 8601 文本、`Decimal` → 文本、`bytes` → base64、集合 → 排序后的列表，`NaN` 与孤立代理字符也写得进去），MongoDB 一个 Item 一个文档（`MONGO_COLLECTION`，默认是爬虫名），MySQL 一个 Item 一行（`MYSQL_TABLE`，默认是爬虫名，表不存在时自动建，`data` 列是 Item 的 JSON）。Item 攒批写入（`*_BATCH_SIZE` 默认 100，`*_FLUSH_INTERVAL` 默认 5 秒），结束时把剩下的写完再关连接；统计 `mongo_count` / `mysql_count`、`*_flush_count` 与 `*_error_count`。开始时连不上数据库就报错退出，一页也不抓；没装驱动时报 `ImportError` 并提示该装哪个 extra，不被悄悄跳过；没设数据库（`MONGO_URI` / `MONGO_DATABASE`、`MYSQL_DB`）时管道不启用。抓取中发不出去的批次留着下一次刷写再试，到结束还没写进去的在日志里明说；MySQL 的连接被服务器关掉时当场换一条连接、把这一批再写一次；只有数据库明确拒绝的条目才放弃（MongoDB 逐条拒绝的带着原因记日志；有一条超过 16 MB 时服务器拒绝的是整批，管道把批次对半分开重试，分出被拒的那几条）。设置 `MONGO_UNIQUE_KEY` / `MYSQL_UNIQUE_KEY` 后这个字段的每个值只存一条记录，后来的覆盖先来的（MongoDB 开始时建唯一索引，只包含有这个字段的文档；MySQL 建在键的 SHA-256 上，键再长也不重复）。两个管道共用 `aiofox.libs.pipelines.buffer.BufferedPipeline`，给它一个有 `open()` / `write()` / `close()` 的存储就能接别的数据库。文档见 `doc/databases.md`。
- **对真实服务器的测试**（`tests/test_integration_services.py`）：Redis 上的 HTTP 缓存、同一进程里两个分片对本地测试站的抓取、MongoDB / MySQL 管道的真写真读和两次真实抓取。只有环境变量指明服务器（`TEST_REDIS_URI` / `TEST_MONGO_URI` / `TEST_MYSQL_HOST`）时才连，否则整组跳过；`tests/test_db_pipelines.py` 用替身覆盖同样的行为，不需要驱动。
- **插件**（设置 `PLUGINS`，命令 `aiofox newplugin` 与 `aiofox plugins`）：把下载器中间件、Item 管道、扩展和设置做成 Aiofox 之外的 pip 包，项目在 `settings.py` 的 `PLUGINS = {"aiofox_foo.Plugin": 0}` 里点名才生效——装了包什么都不变。插件是一个带类方法 `add_or_modify_settings(settings)` 的类，在里面写设置的默认值、往 `DOWNLOADER_MIDDLEWARES_BASE` / `ITEM_PIPELINES_BASE` / `EXTENSIONS_BASE` 登记组件。插件写的每一样东西都在新增的 **`addon` 优先级（15）**：高于内置默认值和命令的默认值，低于项目、爬虫和命令行——插件在代码里要别的优先级也会被压下来，所以项目里的同名设置、`custom_settings` 和 `-s` 始终优先，项目写 `None` 就关掉插件的某个组件，给它另一个数字就改了顺序。几个插件按 `PLUGINS` 里的顺序生效（值不参与排序）；点名的类加载不到、或者没有 `add_or_modify_settings` 时抓取直接报错，不会被悄悄跳过。`aiofox newplugin <name> [目录]` 从模板生成一个可 `pip install` 的插件包（插件类、一个下载器中间件、一个 Item 管道、测试和 README，包名 `aiofox_<name>`，入口点分组 `aiofox.plugins`）；`aiofox plugins` 列出已安装的插件和每个插件登记的中间件、管道、扩展与设置，在项目目录里运行时还标出哪些已被启用，有插件加载不了时退出码为 1。默认设置新增 `PLUGINS = {}` 与 `ITEM_PIPELINES_BASE = {}`；CI 的 `build` 任务同时确认 wheel 里带着 `aiofox/templates/` 下的全部模板。文档见 `doc/plugins.md`。
- **分片调度器 `ShardedRedisScheduler`**（`aiofox.core.scheduler.redis`，`RedisScheduler` 的子类）：把一次抓取分成 `SHARD_COUNT` 片，Redis 里每片一个队列（`<QUEUE_KEY>:<分片号>`），每个节点启动时用 `-s SHARD_ID=<编号>` 指定自己负责的一片，只从这一片取。任何节点发现的请求都由 `queue_for(request)` 算出分片、推进那一片的队列——分片只由请求自己决定：`SHARD_BY = 'domain'`（默认）按下载槽位的键（`meta['download_slot']` 或主机名），一个站点永远在同一个节点手里，它的并发上限和延迟也由一个节点掌握；`'request'` 按请求指纹，页面均匀打散。哈希用 BLAKE2b 而不是 Python 的 `hash()`，每台机器算得一样；去重过滤器还是共用的一份（分片时要配 `RedisDupeFilter`，没配时启动日志里有警告）。心跳、确认与在途回收沿用 Redis 队列的机制，回收检查对每一片都做，挂掉节点的在途请求回到它自己那一片。节点结束的条件：自己的队列空了，且其它每一片要么没有存活节点（这一片队列里的请求留着，等它的节点下次启动），要么没有排队和在途的请求。`SHARD_COUNT` 大于 1 而没给 `SHARD_ID`、编号不合法或 `SHARD_BY` 写错时抓取不启动（退出码 1）；`SHARD_COUNT = 1` 时就是不分片的抓取，队列键与 `RedisScheduler` 相同。`aiofox.queue.shards` 的 `shard_of()` 与 `shard_queue_key()`（也导出在 `aiofox.queue.redis` 下）给投递脚本用；`Scheduler` 基类新增钩子 `queue_for(request)`，异步 Redis 队列新增 `live_workers_size()`。示例 `example/redis_shards/`（`quotes_shard.py` 与 `feeder.py`）与 `deploy/docker-compose.shards.yml`（一个 Redis 加三个分片节点）。文档见 `doc/distributed.md`。
- **节点状态与命令 `aiofox nodes`**：扩展 `NodeStatus`（`aiofox.libs.extensions.nodestatus`，登记在 `EXTENSIONS_BASE`，`NODE_STATUS_ENABLED` 默认关闭）让每个节点每 `NODE_STATUS_INTERVAL` 秒（默认 5）把自己的状态写进 Redis 的一个哈希（键是 `NODE_STATUS_KEY` 加节点 id）：主机名、进程号、分片、状态、开始时间、收到的响应数、导出的 Item 数和失败的请求数。运行中的键 3 个周期过期、每次写入续期，崩溃的节点因此自己从列表里消失；结束时最后写一次（带关闭原因），保留 `NODE_STATUS_TTL` 秒（默认 3600）。Redis 写不进去只告警，抓取不受影响。新命令 `aiofox nodes [spider]` 从 Redis 读出这些状态，按爬虫列出每个节点和合计；`--watch` 持续刷新，`--json` 输出一次 JSON；连接取 `REDIS_URI` / `REDIS_TCP` 设置，不在项目目录里也能运行，Redis 连不上时退出码为 1。
- **文档**：新增 `doc/distributed.md`（怎么跑、请求怎么走与 `SHARD_BY`、Redis 里的键、什么时候结束、节点状态与 `aiofox nodes`、从外部投递、注意事项）；`doc/examples.md` 新增分片一节，`doc/persistence.md`、`doc/settings.md`、`doc/components.md`、`doc/architecture.md`、`doc/quickstart.md`、`doc/api-reference.md`、`doc/faq.md`、`doc/testing-and-contributing.md` 与两份文档索引相应更新；项目模板的 `settings.py` 里有分片的注释示例。
- **测试**：分片调度器（请求归哪一片、每一片只由自己的节点取、共享指纹、挂掉的节点的在途回请求回到自己那一片、什么时候等别的分片，加两次真实抓取）与节点状态（按周期写、过期、结束时写关闭原因、`aiofox nodes` 的输出，加一次真实抓取）：`tests/test_sharded_scheduler.py`、`tests/test_node_status.py`，跑在 fakeredis 上。
- **测试**：起始请求一轮只入队一次——`tests/test_redis_scheduler.py` 的 `TestTheStartRequestsOfACrawl`，分片调度器上各节点只入队一次与晚启动的节点不再请求起始页的两次真实抓取，`TestACrawlInShardsOnAServer` 里对真实 Redis 的一条；后一组用例、分片示例与 `deploy/docker-compose.shards.yml` 在 2026-12-10 对着一次性的真实 Redis 跑过并通过（三个节点 60 页、150 条 Item）。
- **测试**：UA 与 TLS 指纹联动——`tests/test_fingerprints.py` 的 `TestTheUserAgentOfTheImitatedBrowser`（设置开关、单请求覆盖、客户端提示、`Headers` 容器、日志），以及对本地回显服务的四次真实抓取：设置了 `USER_AGENT` 时发出去的仍是浏览器的 UA；`CURL_IMPERSONATE` 为列表时 20 个请求里 Chrome 与 Safari 各带各的请求头；关掉之后发自己的；单请求保留自己的。
- **测试**：`tests/test_json_text.py`——抓取启动之后 `json` 模块原样未动（`json.load()`、`object_hook`、`json.JSONDecodeError`），以及 JSON Lines 导出、CSV 单元格、请求指纹、JSON 队列里存的请求体、aiohttp 处理器发出的请求体都是紧凑格式。
- **贡献指南**：新增英文的 `CONTRIBUTING.md`（开始之前、开发环境、各项检查、测试与文档的写法、提交与 Pull Request 约定），README 与两份文档索引加了链接。`doc/testing-and-contributing.md` 里关于 `from __future__` 的说法与代码对齐：`aiofox/` 下的模块都以 `from __future__ import annotations` 开头，它不在禁用之列。`doc/architecture.md` 的目录结构补上此前漏掉的模块（`aiofox web` 的命令、AutoThrottle、Redis 缓存存储、数据库管道），`doc/gap-analysis.md` 的文档篇数、示例数与测试数按现状更新。
- **抓取进度上报**（扩展 `WebReporter`，`aiofox.libs.webui.reporter`，默认不生效）：设置 `WEB_REPORT_DIR` 后，每次抓取把自己的进度写进该目录下的一个子目录——目录名由 `WEB_REPORT_ID` 指定，不指定则按「时间-爬虫名-随机码」新建。`status.json` 是最新快照（爬虫开始时、每 `WEB_REPORT_INTERVAL` 秒、结束时各写一次，含统计、按级别的日志条数与汇总），`items.jsonl` 保留最近 `WEB_REPORT_ITEMS` 条 item，`WEB_REPORT_LOG`（默认开启）时日志另写一份到 `log.txt`；目录里还没有 `job.json` 时补写一份（爬虫名、pid、命令行、工作目录）。往该目录里放一个名为 `STOP` 的文件，抓取就按 Ctrl+C 的方式收尾（在途请求放回调度器、发出 `spider_closed`，原因为 `shutdown`）。文件写不进去只记一次 ERROR，抓取照常进行。
- **Web UI（命令 `aiofox web`）**：在项目目录下运行，在本机的 `WEB_HOST:WEB_PORT`（默认 `127.0.0.1:8090`）提供界面并打开浏览器（`--host`、`--port`、`--no-browser`，或 `WEB_OPEN_BROWSER`）。界面启动的每个抓取是一个独立的 `aiofox run` 子进程：输出写进 `.aiofox/jobs/<任务id>/log.txt`（不带颜色码），`job.json` 记下它是怎么启动的（`-a` 参数、`-s` 设置、`-L` 级别）和怎么结束的——`finished`（正常收尾）、`stopped`（被停止）、`failed`（退出码非零，或没有正常收尾）。Ctrl+C 或 SIGTERM 只结束界面，抓取照常运行，界面下次启动时重新接上。`WEB_JOBS_DIR` 改任务目录，`WEB_KEEP_JOBS` 是启动时保留的已结束任务数（默认 100）。
- **停止任务**：界面往任务目录里放 `STOP` 文件，抓取在半秒内按 Ctrl+C 的方式收尾；过了 `WEB_STOP_TIMEOUT` 秒（默认 10）还没结束，才依次中断、终止、强杀。
- **接口**（`/api/`，与界面同源，统一答 `{code, msg, data}`）：登录（`/api/auth/*`）、用户与系统信息、爬虫列表（`/api/spiders`）、任务的汇总（`/api/jobs/summary`）/ 列表 / 启动 / 详情 / 停止 / 重跑 / 删除 / 清理、日志分页与下载、item 下载，以及单个任务的进度推送（`/api/jobs/{id}/events`，Server-Sent Events：日志行、item、快照、状态）。别的站点的页面发来的写请求一律 403；每个响应都带 CSP 等安全头。
- **登录**：账号和密码默认都是 `aiofox`——打开界面先是登录页（左侧是 Aiofox 的标志和一张「网」，右侧是表单），还是默认账号时表单里已经填好，页面上也注明这是默认的账号和密码；要换成自己的，在 `settings.py` 里设置 `WEB_USERNAME` 和 `WEB_PASSWORD`。`WEB_PASSWORD` 置空则不设密码、不需要登录（只允许监听本机地址）。要监听别的机器能访问的地址，`WEB_PASSWORD` 不能为空、也不能还是默认值，否则拒绝启动。令牌只保存在界面进程的内存里，12 小时有效；登录失败延时半秒并给出统一的提示。
- **界面**（随 aiofox 一起发布，构建产物在 `aiofox/libs/webui/static/`）：基于开源模板 [Art Design Pro](https://artd.pro)（MIT 许可）的精简版——Vue 3、Element Plus、Tailwind CSS、ECharts，中文 / 英文、浅色 / 深色主题，图标和依赖都打进包里，不请求任何外部地址。
  - **概览**：运行中的任务，今日完成 / 失败 / 被停止的任务数，今日抓到的页面和 item，最近的任务。
  - **爬虫**：项目的爬虫列表；点「运行」填 `-a` 参数、`-s` 设置和日志级别后启动，可以直接进入它的任务页。不在列表里的爬虫也可以按名字运行。
  - **任务**：按爬虫和状态筛选，停止运行中的任务，重跑、删除已结束的任务，一次清理全部已结束的任务。
  - **任务详情**：启动命令（可复制的等价 `aiofox run` 命令行）、用时、退出码与原因，页面 / item / 失败请求 / 丢弃 item 四个数字和进度曲线，实时日志（可暂停自动滚动、按级别筛选、搜索、加载更早的行、下载），最近抓到的 item，运行统计。
  - **关于**：Aiofox 版本、Python、系统、监听方式、任务目录，以及开源许可声明 `NOTICE.txt`。
  - 源码在 `web/`：`pnpm install` 之后 `pnpm dev` 开发（接口代理到本机的 `aiofox web`），`pnpm build` 重新生成包里的界面（同样的源码在哪个平台上构建，结果都逐字节相同），`pnpm lint` 和 `pnpm lint:stylelint` 检查代码。wheel 因此从约 210 KB 变成约 850 KB。
- **别处启动的爬虫出现在界面里**：在项目的 `settings.py` 里设置 `WEB_REPORT_DIR = '.aiofox/jobs'`（与界面的任务目录相同）后，在终端、cron、Docker 里，或者用 `start.py` 这类脚本启动的抓取，会各自建一个任务目录上报进度，启动后两秒内带着「别处启动」的标签出现在任务列表里；日志、item、统计和界面启动的任务一样看，也能在界面里停止（同样靠 `STOP` 文件，Windows 上也可以）。它们是否结束靠进程号判断：留有收尾快照的记为 `finished` / `stopped`，崩溃或被强杀的记为 `failed`。别处启动的任务不能在界面里重跑。这类任务的 `job.json` 记下启动它的命令行（`command`，照原样、可直接复制；`argv` 是解释器拿到的参数）。爬虫页在项目没有设置 `WEB_REPORT_DIR`、或者把它设成了别的目录时给出提示，关于页说明上报目录；新建项目的 `settings.py` 模板里有这一行的注释。
- **测试**：Web UI 的测试（进度上报、任务管理、接口与页面、别处启动的爬虫、wheel 是否带着界面文件），以及用 Playwright 打开构建好的界面走一遍的冒烟测试（`tests/test_webui_browser.py`，没有 chromium 或没有构建产物时跳过）。
- **文档**：新增 `doc/webui.md`（启动与退出、页面、任务的运行与结束、别处启动的爬虫、登录与安全、设置、接口、开发与构建界面）；`doc/settings.md` 补上 Web UI 与进度上报的设置，`doc/quickstart.md`、`doc/components.md`、`doc/architecture.md`、`doc/faq.md`、`doc/testing-and-contributing.md` 与 `doc/gap-analysis.md` 相应更新。
- **文档与示例**：新增 `doc/capture-pipeline.md`——接口带客户端签名、HTTP 下载器与浏览器都抓不到时，让真实客户端去请求、本机 `mitmproxy` 记下返回的 JSON，合并去重后交给 `ImagesPipeline` 下载图片（以美团小程序的推荐菜为例；抓包脚本不属于框架，不随仓库发布）；新增 `example/boss_zhipin.py`——用 Playwright 抓 BOSS 直聘的职位列表：整次抓取共用一个浏览器会话，一个可 pickle 的页面动作在列表滚动加载时截下接口返回的 JSON，解析以 JSON 为准、回落到渲染后的卡片，内置反爬检测标记要求验证的页面。

### Changed
- **不再用 ujson 替换标准库的 `json`**：从 aioscpy 继承来的做法是 `aiofox crawl` / `runspider` / `run` 启动时（`CrawlerProcess.start()`）把 `json.loads` / `json.dumps` 换成 ujson 的，此后整个进程用的都是 ujson——自己写的 `await process.run()` 不经过这一步，又是标准库。现在不再替换，抓取进程里的 `json` 就是标准库的；`ujson` 不再是依赖（`requirements.txt` 同步），`aiofox.utils.tools.install_patch_method()` 与 `monkey_patch_json()` 删除。写出去就不再改动的 JSON 文本仍是紧凑格式，由新增的 `aiofox.utils.tools.dumps_compact()` 写：JSON Lines 导出的每一行、CSV 单元格里的列表或字典、aiohttp 处理器发出的 JSON 请求体、请求指纹和进度上报的 `items.jsonl`——与命令行启动的抓取以前写出的相比，只有 `\/` 这种写法没有了（网址里的斜杠照原样写；指数写法的小数写成标准库的样子，如 `1e-7` 写成 `1e-07`）。只被 Aiofox 自己读回去的文本改用标准库的默认格式（逗号和冒号后多一个空格），内容不变：Redis 队列里存的请求、HTTP 缓存条目、MySQL 管道写的行、任务目录里的 `status.json`；已有的队列值和缓存条目照常读得出来。**带 JSON 或表单请求体的 POST 请求，请求体文本里含 `/`（网址、路径）或指数写法的小数（如 `1e-07`）的指纹变了**，其余请求不变：升级时若带着旧的去重记录续爬（`RedisDupeFilter`、`JOBDIR`），这些请求会再抓一遍。
- **下载器按间隔准时发请求**：某个域名的请求间隔（`DOWNLOAD_DELAY`）一到期，下载器就发出下一个请求，不再等到下一次固定 0.1 秒一次的检查；`DOWNLOAD_DELAY` 的小数值（比如 0.05 秒）因此更准。
- **持续集成**：新增 `web` 任务——Node.js 22 与 pnpm 下安装前端的依赖，跑 ESLint、样式检查、类型检查与构建，再把构建结果与仓库里提交的界面文件逐字节比对，不一致就失败；`build` 任务多一步确认 wheel 里带着与仓库一致的全部界面文件（`.github/scripts/check_wheel.py`）。

### Fixed
- **自动限速的惩罚在重试的间隙被忘掉**：下载器一发现某个域名的槽位空闲就回收它，下一个请求来时新建的槽位从 `DOWNLOAD_DELAY` 重新开始；被拒绝的响应交回引擎、重试还没取走的那一瞬间槽位正好空闲，重试的请求于是拿到一个间隔归零的新槽位，上一次惩罚（以及按延迟调出来的间隔）就丢了——`AUTOTHROTTLE_ENABLED` 下连续两次 503 之后的间隔本该是 0.5 秒，实际有时只有 0.25 秒，取决于下载器的循环和重试谁先运行（Windows 的计时器粒度约 15 毫秒，碰上的概率不低）。现在下载器记着每个槽位键上一次的间隔，新建的槽位接着用它；在运行中改过槽位的 `delay`（`crawler.engine.downloader.slots[...]`）也不会因为槽位被回收而复原。
- **几个 worker 共用 Redis 队列时，起始页被晚启动的 worker 再抓一遍**：每个 worker 都会执行 `start_requests()`，而起始请求带着 `dont_filter`（下一轮抓取还要从起始页出发），去重过滤器不管它们；先启动的 worker 把起始页取走之后，晚启动的 worker 又把自己那一份推进队列，于是每来一个 worker 起始页就再抓一次（`RedisScheduler` 与 `ShardedRedisScheduler` 都是这样：分片示例 `example/redis_shards` 的三个节点相隔几秒启动，60 页的站点抓成 61 页，150 条 Item 抓成 160 条）。现在调度器在 Redis 里记下这一轮已经入队的起始请求（`<QUEUE_KEY>:starts`，分片时各片共用一份）：第一个取到它的 worker 把它入队，其余的跳过，并在日志里说明一句（`Left 1 start request(s) of <爬虫名> to the worker that took them first`），计入统计项 `scheduler/start_requests/skipped`。这份记录随 worker 的心跳续期（`REDIS_WORKER_TTL` 秒）：抓取正常结束时由最后一个离开的 worker 删除，下一轮照常请求起始页；抓取半路停下时留着，`REDIS_WORKER_TTL` 秒（默认 30）之内重启的 worker 不再去请求起始页；隔得更久才启动的 worker 面对的是新一轮——记录已自行过期，起始页再入队一次，抓过的会再抓一次。`Scheduler` 基类新增钩子 `enqueue_start_request()`（默认同 `enqueue_request()`），异步 Redis 队列新增 `push_start()`（入队与认领由一段 Lua 脚本一次完成，worker 中途被杀不会留下「已认领却不在队列里」的请求）与 `release_starts()`，`clear()` 也清掉这份记录。
- **抓取进程里的标准库 `json`**：抓取启动之后，`json.load()`、`json.loads(s, object_hook=...)` 这类标准库用法会报 `TypeError`（ujson 的 `loads` 不接受 `json.load()` 传的那几个关键字参数），解析失败抛的是 `ujson.JSONDecodeError`，`except json.JSONDecodeError` 接不住——仓库自带的 `example/boss_zhipin.py` 里就有这样一句：页面里内嵌的数据不是 JSON 时本该返回空字典，实际会抛异常。管道、扩展和第三方库里的同类代码都受影响。现在都按标准库的行为工作，不管抓取是怎么启动的。
- **抓取启动失败时的退出码**：抓取在启动阶段就失败——调度器构造时出错、Item 管道在 `open_spider` 里报错（比如数据库连不上）、爬虫没有起始请求——时，日志里有一条 ERROR，进程的退出码却是 0，启动它的脚本、容器和 cron 因此发现不了。现在 `aiofox crawl` / `runspider` / `run` 以退出码 1 结束。抓取过程中单个请求出错不受影响：照旧记日志、计入统计，抓取正常结束。
- **命令行帮助里折在冒号后面的文字**：某个选项的帮助文字恰好折在冒号后面时（80 列终端下的 `aiofox nodes -h` 就是），这一行被当成章节标题——每个词的首字母被大写，下面还多出一条等号线。现在只有真正的标题（`Options`、`Global Options`）才加下划线。

## [0.3.0] - 2026-12-07

### Added
- **持续集成**：GitHub Actions 工作流 `.github/workflows/ci.yml` 在推送到 `main` / `feat/**` / `fix/**` 与每个 Pull Request 上运行：`ruff` + 字节码编译检查 + `mypy`，Python 3.12 / 3.13 上的全量测试（含 Playwright chromium），以及构建与元数据检查；测试失败时，每个失败的用例在运行页面上有一条注解（测试名、抛出位置、异常），页面顶部有汇总；同批加入 Issue 模板与 Pull Request 模板。
- **容器镜像**：`Dockerfile`（`http`：只有 HTTP 处理器；默认的 `browser`：另带 Playwright 与 Chromium）与 `.dockerignore`。
- **ruff 静态检查**：`pyproject.toml` 新增 `[tool.ruff]`，规则集是最小的一档（`E9`、`F`），不强制格式；`ruff` 进入 `dev` extra。
- **可选依赖**：新增 extras `pyhttpx`（pyhttpx 处理器）与 `socks`（`httpx[socks]` / `requests[socks]` / `aiohttp-socks`，用于 `socks5://` / `socks5h://` 代理）；`dev` extra 加入 `prometheus_client` 与这三个 SOCKS 库（测试用）。
- **代理池**（`aiofox.libs.proxypool`，`PROXY_POOL_ENABLED`，默认关闭）：
  - 下载器中间件 `ProxyPoolMiddleware`（权重 760）给每个请求分配一个代理，写进 `meta["proxy"]`，五个 HTTP 处理器都认；请求经代理超时或连接失败时立即换一个代理重发（最多 `PROXY_RETRY_TIMES` 次，默认 2），之后交给内置重试。连续失败 `PROXY_MAX_FAILURES` 次的代理暂停 `PROXY_BAN_TIME` 秒。
  - 代理可以来自 `PROXY_LIST`、`PROXY_LIST_FILE` 与 `PROXY_LIST_URL`（每 `PROXY_REFRESH_INTERVAL` 秒重新读取）；没写协议的按 `PROXY_SCHEME` 补全。`PROXY_STRATEGY` 选择轮换方式：`round_robin`（默认）/ `random` / `fastest`。日志和统计里只有 `host:port`，不出现账号密码。
  - `PROXY_HEALTHCHECK_URL`：定期经每个代理请求一次这个地址，连续失败的代理永久剔除。
  - 没有可用代理时由 `PROXY_ON_EXHAUSTED` 决定：`fail`（默认）让请求以 `ProxyExhausted` 结束，不带着本机 IP 发出去；`direct` 不用代理直连。
  - 按请求控制：`meta["dont_use_proxy"]` 不用代理池；请求自带的 `meta["proxy"]` 代理池不改动。池子挂在 `crawler.proxy_pool` 上。
- **aiohttp 处理器支持 SOCKS 代理**：`socks5://` / `socks5h://`（需装 `aiofox[socks]`，没装时请求以说明原因的 `NotConfigured` 失败）；HTTP 代理仍随请求传递，SOCKS 代理各有一组会话。
- **反爬检测**（`aiofox.libs.downloadermiddlewares.bandetect`，`BAN_DETECTION_ENABLED`，默认关闭）：
  - 下载器中间件 `BanDetectionMiddleware`（权重 810）认出被站点拒绝的响应：状态码在 `BAN_STATUS_CODES`（默认 `[403, 429]`）里、正文里找到 `BAN_PATTERNS` 中的正则（不区分大小写）、HTML 里出现 `BAN_SELECTORS` 中的选择器，或爬虫钩子 `is_banned(response)` 返回真（钩子返回假可以否定规则，可以是协程函数）。
  - 被判为封禁的响应带 `ban_reason`（`status_<状态码>` / `pattern` / `selector` / `spider`），`flags` 里有 `banned` 与 `banned_<原因>`。
  - `BAN_ACTION` 决定接着做什么：`none`（默认）只标记；`retry` 等 `BAN_RETRY_DELAY` 秒后重新请求（429 / 503 带 `Retry-After` 时等得更久）；`proxy` 把当前代理暂停 `PROXY_BAN_TIME` 秒并换一个代理重新请求；`browser` 改走浏览器重新请求。每个请求最多重新请求 `BAN_MAX_DIVERT` 次（默认 1）。爬虫钩子 `handle_ban(response, reason)` 可以返回自己要发的请求。
  - `meta["dont_detect_ban"] = True` 的请求不做检测；从 HTTP 缓存读出的响应只标记，不重新请求。
- **指纹配置**：
  - `PLAYWRIGHT_INIT_SCRIPTS`：每个浏览器上下文先于页面脚本运行的 JS（`.js` 结尾的条目是文件路径）。
  - `CURL_IMPERSONATE` 与单请求 `meta["impersonate"]`：指定 curl_cffi 处理器模仿的浏览器（一个名字，或每个请求随机选一个的列表）。不设置时仍是原行为（`TLS_CIPHERS = True` 才随机模仿）。
- **示例与部署**：新增 `example/login_quotes.py`（带 CSRF 令牌的登录表单）、`example/ajax_quotes.py`（JSON 接口翻页）、`example/proxy_pool_quotes.py`（代理池 + 反爬检测）与 `example/redis_workers/`（多个 worker 进程共享 Redis 队列，`feeder.py` 从外部投递）；新增 `deploy/docker-compose.yml`（Redis 与共享队列的 worker）。
- **文档**：新增 `doc/metrics.md`、`doc/anti-block.md`（代理池、反爬检测、指纹配置）；`doc/examples.md` 新增登录、JSON 接口、Redis 多进程三节，代理一节改为内置代理池。
- **运行指标**（`aiofox.libs.metrics`，不引入运行时依赖）：
  - 下载器中间件 `MetricsMiddleware`（权重 845，`METRICS_ENABLED`，默认开启）按爬虫和域名记录：请求尝试数、按状态码的响应数、按异常的失败数、每次尝试的耗时直方图，以及 Item 的去向（`scraped` / `dropped` / `error`）；下载器的在途、排队、传输中与并发上限作为 gauge 在采集时实时读取。域名标签上限 `METRICS_MAX_DOMAINS`（默认 1000），超出部分记为 `other`。
  - 指标挂在 `crawler.metrics` 上（进程级注册表），可读取，也可加自定义的 counter / gauge / histogram。
  - 爬虫关闭时，请求数最多的 20 个域名的汇总写进统计：`metrics/<domain>/attempts`、`metrics/<domain>/failures`、`metrics/<domain>/latency_avg`。
  - 新扩展 `PrometheusExporter`（`PROMETHEUS_ENABLED`）：自己渲染 Prometheus 文本格式，用 aiohttp 起 `/metrics` 端点；一个进程只有一个端点，随第一个启用的爬虫启动、最后一个结束而关闭；端口被占用时记 ERROR，抓取照常进行。新增 `PROMETHEUS_HOST` / `PROMETHEUS_PORT`（`0` 为系统分配）/ `PROMETHEUS_PATH`。

### Changed
- **HTTP 处理器默认复用连接**：httpx、aiohttp、requests 处理器把客户端（会话）留给之后的请求，curl_cffi 处理器保留一个 `AsyncSession`，都到爬虫结束时才关闭（0.2.0 每个请求新建一个）。请求头、请求体、Cookie、超时、重定向仍按请求传递。
  - 新增 `DOWNLOAD_KEEP_ALIVE`（默认 `True`；`False` 回到每个请求新建客户端）与 `DOWNLOAD_TLS_VERIFY`（默认 `True`，是否校验 HTTPS 证书）。
  - httpx / aiohttp / requests 的客户端一次只借给一个请求：同时在途的请求各占一个，空闲的留给之后的请求（httpx / aiohttp 每个代理、每种加密套件最多留 4 个，requests 最多留 4 个 `Session`；requests 的请求在线程池里发出，`Session` 不属于某个线程）。httpx 只能在创建客户端时指定代理，所以每个在用的代理各有一组客户端，最多记 64 个。
  - `TLS_CIPHERS` 开启时，httpx / aiohttp 处理器按 4 个加密套件各留一组客户端，请求随机选一组（0.2.0 是每个请求随机一次）。
  - Cookie 的处理与 0.2.0 一致：请求自带的 `cookies` 随请求发出，HTTP 库自己跟随重定向时途中的 Cookie 在这条重定向链里有效，但请求结束后客户端的 Cookie 罐被清空，不带到下一个请求。httpx 处理器不再使用 httpx 已弃用的逐请求 `cookies=` 参数；aiohttp 处理器的 Cookie 罐现在接受来自 IP 地址主机的 Cookie（与其余处理器一致）。
  - `REQUESTS_SESSION_STATS` 不再读取，留在 `settings.py` 里没有作用。
  - `pyhttpx` 处理器没有改动，仍是每个请求新建会话。
- `LogStats` 的周期日志行加上了失败请求数（不含被 `HttpErrorMiddleware` 丢弃的响应）和已用时间。
- 分类器改为 `Development Status :: 4 - Beta`；`README.md` 里的链接与 logo 改为 GitHub 绝对地址（PyPI 页面上相对路径不生效）。

### Fixed
- 修复 `aiofox new` / `startproject` 生成的项目中间件模板引用了未导入的 `signals`，启用项目自带的下载器中间件即报 `NameError` 的问题。
- aiohttp 处理器现在默认校验 TLS 证书（0.2.0 的连接器写死 `ssl=False`，不校验）。抓自签名或证书链不完整的站点时设 `DOWNLOAD_TLS_VERIFY = False`，该设置对 httpx / aiohttp / requests / curl_cffi 处理器都生效。
- 修复默认的 httpx 处理器下，429 / 503 响应不带 `Retry-After` 头时 `RetryMiddleware` 抛 `AttributeError` 的问题（0.2.0 里这样的请求既不重试也不进回调，只记一条 ERROR）。
- 修复 `COOKIES_ENABLED` 开启后登录这类「提交后被重定向」的流程留不住会话的问题（0.2.0 同样存在，两种重定向方式各有一处）：HTTP 库自己跟随重定向时（默认），`CookiesMiddleware` 只看得到重定向终点的响应，302 上的 `Set-Cookie` 没有进 Cookie 罐；由引擎跟随时（`REDIRECT_ENABLED = True`），重定向出来的请求带着上一次写进去的旧 `Cookie` 头，同名旧值盖住了站点新设的值。现在重定向途中的每个响应都按各自的地址读入 Cookie 罐（httpx / aiohttp / requests / curl_cffi 处理器），重定向或重试出来的请求只沿用其中手写的部分，Cookie 罐里的新值优先。
- 修复文档里的外部生产者写法（`priority_queue(...).push({...})`）无法使用的问题：同步队列把映射当 `Request` 对象编码，抛 `AttributeError`，JSON 序列化还要求 `body` 与 `headers` 键必须存在（0.2.0 里这条路径不可用）。现在生产者可以直接给 `{"url": ..., "callback": "parse", ...}` 这样的映射，缺的键按默认值处理。
- 修复没装 `uvloop` / `playwright`（都是可选依赖）时 `python -m mypy` 报这两个包找不到的问题：它们已加入 `[tool.mypy]` 的可选依赖列表。

## [0.2.0] - 2026-12-04

### Added
- **HTTP / Playwright 混合抓取**：带 `meta["playwright"] = True` 的请求交给浏览器下载处理器（`aiofox.core.downloader.handlers.playwright`），其余请求照常走 HTTP 后端，两种请求可在同一个 Spider 中产出 Item。
  - `BrowserPool`（`aiofox/core/downloader/browser_pool.py`）在整个抓取期间复用一个浏览器实例与一组 `BrowserContext`，按需启动、随爬虫关闭；`meta["session_id"]` 把请求绑定到独立的会话上下文。
  - 浏览器模式默认拦截 `image` / `media` / `font`（`PLAYWRIGHT_BLOCK_RESOURCES`，单请求可用 `meta["playwright_block_resources"]` 覆盖）。
  - 等待页面渲染：`PLAYWRIGHT_WAIT_UNTIL` / `meta["playwright_wait_until"]`（`load` / `domcontentloaded` / `networkidle` / `commit`）与 `meta["playwright_wait_for"]`（等待 CSS 选择器出现）。
  - 浏览器崩溃后自动重启并重试当前请求（`PLAYWRIGHT_MAX_RESTARTS`）；页面超时与 `net::ERR_*` 网络错误分别映射为 `TimeoutError` / `ConnectionError`，交给内置重试处理。
  - 未安装 `playwright` 包或浏览器内核时抛出带安装提示的 `NotConfigured`，不会退回 HTTP 下载器。
- **内置重试中间件** `RetryMiddleware`（权重 550）：对 `RETRY_HTTP_CODES` 与超时 / 连接类异常按指数退避重试，遵循 429 / 503 的 `Retry-After`；新增 `RETRY_ENABLED` / `RETRY_TIMES` / `RETRY_HTTP_CODES` / `RETRY_PRIORITY_ADJUST` / `RETRY_BACKOFF_BASE` / `RETRY_BACKOFF_MAX` / `RETRY_MAX_AFTER`。
- **请求去重过滤**：`aiofox.dupefilters.MemoryDupeFilter` 与 `request_fingerprint()`（HTTP 方法 + 规范化 URL + 请求体），由调度器在入队前调用；新增 `DUPEFILTER_CLASS` / `DUPEFILTER_DEBUG` / `DUPEFILTER_LOGCOUNT`。
- **`Item` 数据模型**：`aiofox.item.Item` / `Field` 声明字段、类型、默认值与必填约束，Pipeline 执行前自动校验，失败抛出 `ItemValidationError`。
- **数据导出**：`FeedExporter` 扩展与 JSON Lines / CSV 导出器，CLI 的 `-o` / `-O` / `-t` 与 `FEEDS` 配置生效；新增 `FEED_ENABLED` / `FEEDS`。
- **CLI**：新增 `aiofox new`（`startproject` 的快捷写法）与 `aiofox run`（运行单文件爬虫，或在项目内按名称 / 唯一爬虫运行）。
- **按域名划分的下载 Slot**：每个主机名（以及浏览器请求）拥有独立的并发与延迟额度，可用 `meta["download_slot"]` 自定义分组键。
- **文档与示例**：新增 `doc/playwright.md` 与混合抓取示例 `example/hybrid_quotes.py`。
- **测试**：新增下载 Slot、去重、重试、浏览器池与处理器、`Item` 与导出、CLI 命令及端到端抓取测试，全套共 155 个用例。端到端测试使用本地 HTTP 服务；浏览器测试需要 `playwright install chromium`，未安装时自动跳过。
- **断点续爬与优雅退出**：
  - `Ctrl+C` / `SIGTERM` 不再直接取消任务：打开的爬虫按正常流程关闭（关闭原因 `shutdown`，最多等待 `SHUTDOWN_TIMEOUT`，默认 10 秒），在途请求放回调度器。
  - `JOBDIR` 单机续爬：设置后调度器把待下载队列、在途请求与去重指纹写入该目录的 `crawl_state.pickle`（每 `JOBDIR_SAVE_INTERVAL` 秒，默认 30 秒，以及爬虫关闭时），中断后用同一个目录启动即恢复并跳过 `start_requests()`；正常结束（`finished`）时状态文件被清除。新模块 `aiofox.libs.job`。
  - Redis 队列带取出确认与在途回收：取出的请求先记入该 worker 的在途集合，被爬虫处理完才确认；worker 超过 `REDIS_WORKER_TTL`（默认 30 秒）没有心跳即视为死亡，其在途请求由其它 worker 放回队列，存活 worker 在途超过 `REDIS_INFLIGHT_TIMEOUT`（默认 600 秒，`0` 关闭）的请求同样放回。
  - `RedisDupeFilter`（`DUPEFILTER_CLASS = "aiofox.dupefilters.RedisDupeFilter"`）：所有 worker 共享同一份请求指纹；新增 `DUPEFILTER_KEY` / `DUPEFILTER_TIMEOUT`。
- **内置下载器中间件（按需开启）**：全部登记在 `DOWNLOADER_MIDDLEWARES_BASE`，各自的设置打开后才启用。
  - `HybridRoutingMiddleware`（`AUTO_BROWSER_ENABLED`）：响应表明页面需要 JavaScript（URL 命中 `AUTO_BROWSER_URL_PATTERNS`、状态码在 `AUTO_BROWSER_STATUS_CODES` 里、`AUTO_BROWSER_MISSING_SELECTORS` 一个都不在页面里，或爬虫的 `needs_browser(response)` 返回真）时，带 `meta["playwright"] = True` 重新请求一次。
  - `DefaultHeadersMiddleware`（`DEFAULT_HEADERS`，只补请求里没有的头）与 `UserAgentMiddleware`（`USER_AGENT`：字符串、按域名选取并保持的列表，或可调用对象）。
  - `RedirectMiddleware`（`REDIRECT_ENABLED` / `REDIRECT_MAX_TIMES` / `REDIRECT_STATUSES`）：在引擎里跟随重定向，跳到另一个主机时去掉 Cookie 与认证头；`meta["dont_redirect"]` 按请求关闭。
  - `CookiesMiddleware`（`COOKIES_ENABLED` / `COOKIES_DEBUG`）：记住并回传 Cookie，`meta["cookiejar"]` 分罐，`meta["dont_merge_cookies"]` 留给 HTTP 库处理。
  - `HttpErrorMiddleware`（`HTTPERROR_ENABLED` / `HTTPERROR_ALLOWED_CODES`）：不在允许范围内的非 2xx 响应以新的 `HttpError`（`IgnoreRequest` 的子类）丢弃，请求有 `errback` 时交给它。
  - `HttpCacheMiddleware`（`HTTPCACHE_ENABLED` / `HTTPCACHE_DIR` / `HTTPCACHE_EXPIRATION_SECS` / `HTTPCACHE_IGNORE_HTTP_CODES` / `HTTPCACHE_IGNORE_SCHEMES` / `HTTPCACHE_POLICY` / `HTTPCACHE_STORAGE`）：把响应缓存到磁盘，`meta["dont_cache"]` 不缓存、`meta["cache_key"]` 自定义缓存键；浏览器渲染的结果同样缓存，策略类即缓存钩子。
- **Playwright 页面交互**：
  - `meta["playwright_page_action"]`：声明式的页面动作（`click` / `fill` / `press` / `scroll` / `wait_for` / `wait`），或接收 `page` 的可调用对象。
  - `meta["playwright_screenshot"]` / `meta["playwright_screenshot_path"]`：截图放进 `response.meta["playwright_screenshot"]`，或直接写到磁盘。
  - `meta["playwright_timeout"]`：导航、等待、页面动作与截图共用的时间预算，覆盖 `PLAYWRIGHT_PAGE_TIMEOUT`。
  - `meta["playwright_cookies"]` / `meta["playwright_proxy"]`：带 `session_id` 时作用于会话上下文（代理在上下文首次创建时固定），否则使用一次性上下文，不与其它请求串用。
  - 上下文指纹设置：`PLAYWRIGHT_USER_AGENT` / `PLAYWRIGHT_VIEWPORT` / `PLAYWRIGHT_LOCALE` / `PLAYWRIGHT_TIMEZONE_ID` / `PLAYWRIGHT_EXTRA_CONTEXT_ARGS`。
- **直接下载与媒体管道**：`engine.download(request, spider)` 不经过调度器、带着全部下载器中间件下载一个请求；`aiofox.libs.pipelines.FilesPipeline` / `ImagesPipeline` 下载 Item 列出的文件并按内容 SHA-1 存储（缩略图与尺寸过滤需要 Pillow）。新增 `FILES_STORE` / `FILES_URLS_FIELD` / `FILES_RESULT_FIELD` / `IMAGES_STORE` / `IMAGES_URLS_FIELD` / `IMAGES_RESULT_FIELD` / `IMAGES_THUMBS` / `IMAGES_MIN_WIDTH` / `IMAGES_MIN_HEIGHT` / `CONCURRENT_MEDIA_REQUESTS`。
- **调试工具**：`aiofox shell`（`--spider` / `--browser` / `--snapshot` / `-c`；命名空间里有 `fetch()` / `await_()` / `view()` 与 `response` / `request` / `spider` / `settings` / `crawler`）与 `aiofox list`；`VERBOSE_LOGGING` / `VERBOSE_LOGGING_MAX_BODY` 以 DEBUG 级别记录每个请求与响应的头和正文；`SNAPSHOT_DIR` 把每个响应存成快照，可用 `aiofox shell --snapshot` 离线打开。
- **类型注解**：`aiofox/` 全部函数带参数与返回值注解，随包发布 `py.typed`；`pyproject.toml` 新增 `[tool.mypy]`（`python -m mypy` 0 错误），以及可选依赖 `dev`（`mypy`、`fakeredis[lua]`、`Pillow`）与 `images`（`Pillow`）。
- **文档与示例**：新增 `doc/persistence.md`、`doc/middlewares.md`、`doc/pipelines.md`、`doc/debugging.md` 与自动路由示例 `example/auto_routing_quotes.py`。
- **测试**：新增续爬、优雅退出、Redis 调度器与去重、内置中间件、页面交互、媒体管道、调试工具与类型注解的测试，全套共 424 个用例。Redis 测试跑在 `fakeredis` 上，未安装时自动跳过。
- **下载器信号**：`request_reached_downloader`（请求从下载槽取出、进入下载器中间件之前）与 `response_downloaded`（下载器拿到响应、交给引擎之前，早于 `response_received`），处理器可以是协程；`request_left_downloader` 仅为兼容保留，框架不发送。

### Changed
- **运行期并发调整**：`AdaptiveConcurrencyMiddleware` 改为通过 `Downloader.set_total_concurrency()` 作用于运行中的下载器，不再写入已冻结的 `Settings`。
- **手动重新调度需要 `dont_filter`**：调度器现在会过滤重复请求，在 `process_response` 中原样 `return request` 的旧写法会被判定为重复而丢弃；模板与示例已移除该写法（超时、连接错误与 429 / 5xx 由内置重试处理）。
- **Spider 回调**：除异步生成器外，也接受返回 `None`、单个 `Request` / `dict` 或其列表的普通协程。
- **中间件短路时跳过 Spider 钩子**：中间件已返回 `Request` 时，不再调用 Spider 的 `process_response` / `process_exception` 钩子。
- **Pipeline 结果语义**：被 `DropItem` 丢弃的 Item 记录为 `item_dropped`，其他 Pipeline 异常触发 `item_error`，两者都不再计入 `item_scraped`、也不会被导出。
- **CLI 日志选项**：`-L` / `--logfile` / `--nolog` / `-s LOG_LEVEL` 在 `CrawlerProcess` 启动时按最终配置生效（`aiofox shell` 同样）。
- **在途请求的确认时机**：请求从调度器取出后一直算作在途，直到响应（或下载失败）被爬虫处理完才向调度器确认；下载器中间件返回新请求时（重试、自动路由），原始请求立即结束。爬虫的空闲判定计入这些在途请求。
- **响应即刻进入解析**：响应到达后由事件唤醒解析器，不再每 2 秒轮询一次。
- **被忽略的请求不算爬虫错误**：`IgnoreRequest`（如 `HttpError`）在请求没有 `errback` 时静默跳过。
- **HTTP 处理器行为统一**：五个处理器都按 `meta["allow_redirects"]` 决定是否跟随重定向，并把超时 / 连接错误映射为 Aiofox 的 `TimeoutError` / `ConnectionError`。
- **`TextResponse.json` 不再依赖底层库对象**：浏览器渲染与缓存回放的响应同样可用。
- **无法入队的请求只丢弃自身**：请求不能被调度队列编码时（例如 `meta` 里有 lambda），记一条 ERROR 日志并计入统计 `scheduler/enqueued/error`，抓取继续。
- **`LogStats` 的关闭日志**：爬虫关闭时改为一条 DEBUG 日志（此前每次关闭都输出一条措辞有误的 WARNING）。
- **`aiofox genspider <name> [domain]`**：可选的第二个参数是爬虫的起点域名，写进 `start_urls`（缺省为 `https://example.com/`），多出的参数会报错而不是被忽略；`basic` 模板不再带有写死的 XPath，直接产出页面的 `url` 与 `title`，生成的爬虫不做修改即可运行。

### Fixed
- 修复开启 `ADAPTIVE_CONCURRENCY_ENABLED` 时向已冻结的 `Settings` 写入导致的 `TypeError`。
- 修复 `--logfile FILE` 指定的路径被忽略、日志仍写入 `LOG_FILENAME` 的问题。
- 修复回调不带 `yield`（非异步生成器）时解析器无限循环的问题。
- 修复 Pipeline 抛出异常后 `item` 未绑定引发的二次报错，以及被丢弃的 Item 仍被计为已抓取的问题。
- 修复 `Ctrl+C` 时在途请求既不放回调度器也不落盘、直接丢失的问题。
- 修复 Redis 队列取出请求后没有确认、进程被杀即丢单的问题；出队优先级改为读取 `Request.priority`。
- 修复下载器中间件替换请求后原始请求一直留在下载 Slot 中、爬虫无法结束的问题。
- 修复 `FormRequest` / `JsonRequest` 经队列往返后请求体没有还原的问题。
- 修复同一进程内以不同工作目录调用 `load_all_spider()` 时沿用旧的目录缓存、报 `Spider not found` 的问题。
- 修复 `aiofox.http` 与 `aiofox.queue.*` 的 `__all__` 里放的是对象而非名字，`from aiofox.http import *` 抛 `TypeError` 的问题。
- 修复 `CrawlerProcess` 分多批运行爬虫时，`Ctrl+C` 的关闭流程因对已完成的批次调用 `.cancel()` 而中断的问题。
- 修复信号处理器异常、起始请求生成失败、向调度器确认失败、爬取状态保存失败、调度器心跳失败、关闭爬虫失败这 6 处 ERROR 日志没有 traceback 的问题（loguru 不识别标准库的 `exc_info` 参数）。
- 修复 `STATS_CLASS` 设置不生效的问题：统计收集器始终是默认的 `MemoryStatsCollector`，无法换成 `DummyStatsCollector` 或自定义类。

## [0.1.0] - 2026-12-03

基于上游 [ihandmine/aioscpy](https://github.com/ihandmine/aioscpy) `0.3.13` 独立演进的首个 Aiofox 版本，完成品牌重命名、Python 3.12+ 整体升级、现代依赖兼容修复、测试套件修复与完整文档体系建设。

### Added
- **现代打包配置**：新增 PEP 621 标准 `pyproject.toml`（`requires-python = ">=3.12"`、SPDX `license = "MIT"`、动态读取 `aiofox/VERSION`、`[project.scripts]` 与可选依赖分组）。
- **核心下载异常类**：在 `aiofox/exceptions.py` 补齐 `DownloadError`、`TimeoutError`、`ConnectionError`，匹配 `HttpxDownloadHandler` 异常处理分支。
- **日志图标自适应**：在 `aiofox/utils/log.py`、`default_settings.py` 与项目模板新增 `LOG_ICON`（默认 `True`）与 `LOG_FILE_ICON`（默认 `False`），自动探测控制台编码能力并修正 Windows 下 VS16 emoji 对齐宽度。
- **Python 3.12 回归测试**：新增 `tests/test_py312_upgrade.py`（10 个用例）与 `tests/__init__.py`，全套测试共 30 个用例全部通过。
- **完整中文与英文文档体系**：在 `doc/` 下新建并完善 `README_ZH.md`、`README_EN.md`、`quickstart.md`、`architecture.md`、`settings.md`、`components.md`、`examples.md`、`faq.md`、`api-reference.md`、`migrate-from-aioscpy.md`、`testing-and-contributing.md` 及 `aiofox-logo.svg`。

### Changed
- **全仓更名为 `aiofox`**：
  - 主包目录 `aioscpy/` → `aiofox/`，CLI 命令 `aioscpy` → `aiofox`，项目配置 `aioscpy.cfg` → `aiofox.cfg`，插件分组 `aioscpy.commands` → `aiofox.commands`。
  - 环境变量由 `AIOSCPY_*` 更名为 `AIOFOX_*`，并采用 `str.removeprefix('AIOFOX_')` 避免前缀截断。
  - 命令基类与警告类更名为 `AiofoxCommand`、`AiofoxHelpFormatter`、`AiofoxDeprecationWarning`；启动日志更名为 `std_log_aiofox_info` 并更新为 `aiofox` ASCII Banner。
  - `LICENSE` 保留上游 `Copyright (c) 2022 ihandmine` 并追加 `Copyright (c) 2026 izetaiota`。
- **Python 3.12+ 标准库现代化**：
  - `CoreStats`：`datetime.utcnow()` → `datetime.now(timezone.utc)`。
  - `DependencyInjection.load_all_spider()`：`find_module`/`load_module` → `find_spec`/`module_from_spec`/`exec_module`。
  - `cmdline.py`：`pkg_resources.iter_entry_points` → 标准库 `importlib.metadata.entry_points(group=...)`。
  - 全仓 `asyncio.iscoroutinefunction` → `inspect.iscoroutinefunction`，`events._get_running_loop()` → `asyncio.get_running_loop()`。
  - 清理 Python 2 遗留语法（`class X(object):`、`super(Cls, self)`、`from __future__ import ...`）与 Python 3.7 死代码。
  - 移除 Windows 强制 `WindowsSelectorEventLoopPolicy` 与 `asyncio.sslproto._SSLProtocolTransport` 私有 monkey patch，默认使用 Python 3.12 标准事件循环。
- **现代三方依赖兼容升级**：
  - `HttpxDownloadHandler`（适配 `httpx >= 0.28`）：`proxies=` → `proxy=`/`mounts=`，bytes 请求体改用 `content=`，`cookies` 移至 `AsyncClient(cookies=...)`，响应体改用 `await response.aread()`。
  - `AioHttpDownloadHandler`（适配 `aiohttp >= 3.10`）：`verify_ssl=False` → `ssl=False`，`TCPConnector` 改为异步惰性创建，`timeout` 统一封装为 `aiohttp.ClientTimeout`。
  - `AsyncRedis`（适配 `redis >= 5.0` / `8.x`）：`.close()` → `.aclose()`。
  - 补全 `loguru`、`anti-useragent`、`requests` 至核心安装依赖，精简 `setup.py` 并去除隐式版本号自增。

### Fixed
- 修复 `aiofox/commands/version.py` 原拼写错误 `AIOSPCY` → `AIOFOX`。
- 修复 `aiofox/cmdline.py` 将抽象基类 `BaseRunSpiderCommand` 误显示为空命令 `commands` 的问题。
- 修复模板与示例中的错误 `AioHttpDownloadHandler` 类路径注释/配置。
- 修复既有 4 个单元测试（改用 `unittest.IsolatedAsyncioTestCase`、`aiofox.settings.Settings`、`unittest.TestLoader().loadTestsFromTestCase` 及异步 `sleep` stub）。
