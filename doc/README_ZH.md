![Aiofox](./images/aiofox-logo.svg)

# Aiofox 中文文档中心

> 基于 Python 3.12+ `asyncio` 生态构建的高性能异步 Web 爬取与数据抓取框架。

[English README](../README.md) | **中文文档中心** | [Roadmap](../ROADMAP.md) | [更新日志](../CHANGELOG.md)

---

## 文档导航

| 文档 | 内容摘要 |
|---|---|
| [快速入门与开发指南](./quickstart.md) | Python 3.12+ 安装与可选依赖组、全部 CLI 命令与参数、`aiofox.cfg` 配置查找、项目/单文件开发模式、`Spider`/`Request`/`Response`/`cURL` API 与示例索引 |
| [系统架构与运行原理](./architecture.md) | 整体异步数据流图、源码目录结构、依赖注入容器（`DI`/`CSlot`）、`task_beat` 调度节拍、背压与内存 GC、优雅信号退出 |
| [配置项完全参考手册](./settings.md) | 6 级配置优先级（含插件写入的 `addon`）、`AIOFOX_*` 环境变量规则，以及源码全量配置参考表格（含自动重试、请求去重、续爬、内置中间件与缓存、自动限速、插件、Playwright、Item 导出、文件 / 图片管道、数据库管道、Web UI 与抓取进度上报） |
| [核心组件指南](./components.md) | 5 种 HTTP 下载后端（`httpx`/`aiohttp`/`requests`/`curl_cffi`/`pyhttpx`）、内存/Redis 分布式调度与分片调度、RabbitMQ 队列、请求去重过滤、下载中间件、`Item` 模型与 Item Pipeline、扩展（含 `FeedExporter`、`WebReporter`、`NodeStatus`）、14 个信号、异常体系、日志系统与命令 |
| [断点续爬与 Redis](./persistence.md) | Ctrl+C 优雅退出（在途请求放回调度器）、`JOBDIR` 单机续爬、Redis 队列的确认与在途回收、`RedisDupeFilter` 跨进程去重 |
| [分布式分片与节点状态](./distributed.md) | `ShardedRedisScheduler`：每片一个 Redis 队列、一个节点负责，请求按稳定哈希归片（按域名或按请求）；节点什么时候结束、挂了之后怎么接着抓；从外部往各片投递；`NodeStatus` 扩展与 `aiofox nodes` 查看各节点进度 |
| [内置中间件与缓存](./middlewares.md) | 全部内置下载器中间件（按设置开启）：自动路由到浏览器、默认请求头 / UA、重定向、Cookie、HTTP 错误状态码过滤、HTTP 缓存，以及自定义中间件写法 |
| [文件与图片管道](./pipelines.md) | `FilesPipeline` / `ImagesPipeline` 按内容哈希存储、缩略图与尺寸过滤（Pillow）、`engine.download()` 接口 |
| [数据库管道](./databases.md) | `MongoPipeline` / `MySQLPipeline`：Item 转成的文档、攒批写入与统计、写失败时的保留重试与放弃规则、唯一键（后来覆盖先来的）、写自己的存储、可选依赖 `aiofox[mongodb]` / `aiofox[mysql]` |
| [插件](./plugins.md) | 把中间件、管道、扩展和设置做成 Aiofox 之外的包：项目在 `PLUGINS` 里点名才生效，插件写的一切都在 `addon` 优先级（项目始终说了算）；`aiofox newplugin` 从模板生成插件包，`aiofox plugins` 列出已安装的插件和它们登记的组件 |
| [调试工具](./debugging.md) | `aiofox shell` 交互式控制台、`aiofox list`、`VERBOSE_LOGGING` 详细日志、`SNAPSHOT_DIR` 离线快照、类型注解与 mypy |
| [Playwright 浏览器渲染](./playwright.md) | 按请求切换 HTTP / 浏览器、安装、等待页面渲染、页面动作与截图、按请求的 Cookie 与代理、上下文指纹设置、`session_id` 会话隔离、资源拦截、并发与崩溃恢复、当前限制与排错 |
| [运行指标与 Prometheus](./metrics.md) | 内置指标（按爬虫和域名的尝试 / 响应 / 失败 / 耗时、Item 去向、下载器 gauge）、`crawler.metrics` 读取与自定义指标、统计汇总、`/metrics` 端点与相关设置 |
| [Web UI](./webui.md) | `aiofox web`：启动与退出、登录页（默认账号 `aiofox` / `aiofox`）与五个页面、任务目录与任务的结束判定、别处启动的爬虫（`WEB_REPORT_DIR`）、登录与访问安全、设置一览、接口一览、开发与构建界面、当前限制 |
| [代理池与反爬检测](./anti-block.md) | 内置代理池中间件：三种来源与定时刷新、轮换策略、连接失败立即换代理、暂停与健康检查、池子耗尽时的两种选择、各处理器对 http / SOCKS 代理的支持与统计；内置反爬检测中间件：状态码 / 正则 / 选择器 / 爬虫钩子四种判断、响应标记、等一会儿 / 换代理 / 改走浏览器三种重新请求方式与次数上限；curl_cffi 与 Playwright 的指纹配置、curl_cffi 模仿浏览器时 UA 与 TLS 指纹的联动 |
| [本地抓包配合图片管道](./capture-pipeline.md) | 接口带客户端签名、HTTP 下载器与浏览器都抓不到时怎么办：真实客户端发请求，本机 `mitmproxy` 记下返回的 JSON（只解包目标域名、系统代理可恢复、每轮一个目录），合并去重后交给 Aiofox 的 `ImagesPipeline` 下载图片；`Item` 声明、用 `file_path` 钩子改文件名、缩略图地址换成原图、这一过程实际用到的框架能力；以美团小程序的推荐菜为例，含局限与不做的事 |
| [实战场景示例手册](./examples.md) | 表单/JSON POST、登录（CSRF 令牌）、JSON 接口翻页、代理池、内置重试配置与自定义重试中间件、`Item` 模型与 JSONL/CSV 导出、自定义 Pipeline、Redis 分布式采集与外部投递（多进程共享队列示例）、一个节点负责一片的分片抓取、多 Spider 编排、`curl_cffi` TLS 指纹、cURL 导入与 Node.js JS 签名、JS 渲染页面抓取 |
| [核心类与工具集 API 参考](./api-reference.md) | `Settings` 类型安全读取、`StatsCollector`、队列工厂与序列化转换、`call_grace_instance` 依赖注入、`aiofox.utils.tools` 与 `othtypes` 工具集 |
| [高频问题与源码级踩坑指南（FAQ）](./faq.md) | Redis 回调序列化限制、POST Body 恢复规则、空 `start_urls` 校验、`custom_settings` 生效范围、`Settings.freeze`、`-o` 导出格式与追加规则、重复请求被去重丢弃、自动重试开关、按域名并发、CLI 日志选项、Playwright 安装、`SPIDER_IDLE`、Windows 图标兼容与性能排障、别处启动的爬虫没出现在 Web UI 里、界面尚未构建、Web UI 登录页的账号和密码 |
| [从 aioscpy 迁移与 Python 3.12 升级指南](./migrate-from-aioscpy.md) | `aioscpy` → `aiofox` 全量命名对照、分步迁移清单、Python 3.12 与现代依赖（`httpx`/`aiohttp`/`redis`）变更说明及排错表 |
| [测试、调试与开发贡献指南](./testing-and-contributing.md) | `.venv` 开发环境、911 个单元与端到端测试（真实浏览器 / fakeredis / Pillow / mypy 缺失时相应测试自动跳过）、`python -m mypy` 类型检查、`ruff` 静态检查、GitHub Actions 持续集成、界面（`web/`）的检查与构建、语法与端到端冒烟验证、`--profile` 剖析、PEP 621 打包发布、Docker 镜像与贡献规范 |
| [版本路线图（ROADMAP）](../ROADMAP.md) | `v0.1.0` 至 `v1.0.0` 各阶段已完成的内容（标明哪些已发布、哪些还没有）、设计取舍与三个待议事项的结论 |
| [差距分析与优化路线](./gap-analysis.md) | 对照 Scrapy / Crawlee / scrapy-playwright / aioscpy 的逐层差距分析、经源码核实的「Aiofox 现状」、P1–P6 补齐顺序、与 ROADMAP 的对应关系、现有缺陷清单，以及 `v1.0.x` 这一轮留下的待核验事项与已知问题 |
| [版本变更日志（CHANGELOG）](../CHANGELOG.md) | 各版本新增、变更与修复记录 |
| [贡献指南（CONTRIBUTING，英文）](../CONTRIBUTING.md) | 改 Aiofox 本身：开始之前、开发环境、各项检查、测试与文档的写法、提交与 Pull Request 约定、发布 |

---

## 项目简介

Aiofox 衍生自 [ihandmine/aioscpy](https://github.com/ihandmine/aioscpy)，保留 Scrapy 风格的开发体验，并面向 **Python 3.12+** 完成全面现代化升级：

- **全异步引擎**：基于 `asyncio` + `anyio`，配合 `task_beat` 批量调度与 `heart_beat` 周期垃圾回收
- **Scrapy 风格开发体验**：提供 `Spider`、`Request`/`FormRequest`/`JsonRequest`、`TextResponse`（CSS / XPath / `follow` / `follow_all`）、Middleware、Pipeline、Extension 与 Signal 完整生态
- **多 HTTP 下载后端**：原生内置 `httpx`（默认）、`aiohttp`、`requests`、`curl_cffi`、`pyhttpx` 五种下载器，支持 http / socks5 代理与 TLS 指纹切换；前四个在请求之间复用连接，默认校验 HTTPS 证书
- **开箱即用的分布式能力**：内置基于 `redis.asyncio` 的异步优先级队列调度器（`RedisScheduler`，带 worker 心跳、请求确认与在途回收）及同步生产者队列，`RedisDupeFilter` 跨进程共享指纹；`ShardedRedisScheduler` 把一次抓取分成几片、每片由一个节点负责，`aiofox nodes` 查看各节点的进度
- **自适应并发与背压保护**：内置 `AdaptiveConcurrencyMiddleware` 与下载/解析双侧背压机制，下载并发按域名分 Slot 隔离
- **内置重试与去重**：`RetryMiddleware` 指数退避重试并遵循 `Retry-After`，`MemoryDupeFilter` 在调度前过滤重复请求
- **代理池与反爬检测**：`ProxyPoolMiddleware` 给每个请求分配代理（列表 / 文件 / 接口三种来源），连接出错立即换，连续失败暂停并做健康检查；`BanDetectionMiddleware` 按状态码、正文正则、CSS 选择器或爬虫钩子认出被站点拒绝的响应，打上标记并等一会儿 / 换代理 / 改走浏览器重新请求
- **运行指标与 Prometheus**：`MetricsMiddleware` 按爬虫和域名记录尝试、响应、失败、耗时与 Item 去向，挂在 `crawler.metrics` 上可读可扩展；`PROMETHEUS_ENABLED` 一键提供 `/metrics` 端点，不引入运行时依赖
- **Web UI**：`aiofox web` 在浏览器里启动、观察和停止项目的爬虫——每次抓取是一个独立的进程，日志、item、统计与进度曲线实时更新；终端、cron、Docker 里启动的抓取设置 `WEB_REPORT_DIR` 后同样出现在里面。随包发布，不引入新的 Python 依赖
- **断点续爬与优雅退出**：`Ctrl+C` / `SIGTERM` 走正常关闭流程（在途请求放回调度器，`finish_reason` 为 `shutdown`）；设置 `JOBDIR` 后队列、在途请求与去重指纹落盘，中断后可从断点继续
- **内置中间件与 HTTP 缓存**：全部登记在 `DOWNLOADER_MIDDLEWARES_BASE`、按设置开启——自动路由到浏览器、默认请求头 / UA（列表值按域名随机选取并保持）、重定向（跨主机去凭证）、Cookie、HTTP 错误状态码过滤、磁盘 HTTP 缓存
- **HTTP / 浏览器混合采集**：带 `meta["playwright"] = True` 的请求交给 Playwright 浏览器池（会话隔离、资源拦截、崩溃自动重启），其余请求照常走 HTTP；支持声明式页面动作（点击 / 填表 / 滚动 / 等待）、截图、按请求的 Cookie 与代理、上下文指纹设置
- **Item 模型与数据导出**：声明式 `Item` / `Field` 自动校验，`-o` / `-O` / `-t` 一键导出 JSON Lines / CSV；`FilesPipeline` / `ImagesPipeline` 按内容哈希下载文件与图片（缩略图、尺寸过滤），`engine.download()` 供回调与管道直接下载；`MongoPipeline` / `MySQLPipeline` 把 Item 攒批存进 MongoDB / MySQL（可选依赖，按唯一键去重，发不出去的批次留着重试）
- **调试命令与完整类型注解**：`aiofox shell` 交互式控制台（`fetch` / `view` / `--snapshot`）、`aiofox list`；全包类型注解并随包发布 `py.typed`，mypy 检查保持 0 错误（配置见 `pyproject.toml`）；GitHub Actions 在 Python 3.12 / 3.13 上跑 ruff、mypy 与全量测试，并重新构建界面与提交的文件比对，仓库自带 `Dockerfile` 与 `deploy/docker-compose.yml`
- **插件**：自己的中间件、管道、扩展和设置可以做成独立的 pip 包，项目在 `PLUGINS` 里点名才生效，插件写的配置都低于项目自己的；`aiofox newplugin` 生成一个现成的插件包，`aiofox plugins` 列出装了哪些、各自登记了什么
- **轻量依赖注入与日志适配**：通过 `call_grace_instance` 自动注入 `self.di` 与 `loguru` 日志器，自动适配控制台 Unicode 图标

---

## 极速上手

### 1. 安装（Python 3.12+）

```shell
git clone https://github.com/izetaiota/Aiofox.git
cd Aiofox
python -m venv .venv
source .venv/Scripts/activate   # Windows Git Bash（Linux/macOS 用 .venv/bin/activate）
pip install -e .
```

### 2. 创建并运行项目

```shell
aiofox startproject myproject
cd myproject
aiofox genspider myspider
aiofox crawl myspider

# 或者在浏览器里启动、观察和停止这个项目的爬虫（http://127.0.0.1:8090，登录 aiofox / aiofox）
aiofox web
```

### 3. 运行仓库自带示例

```shell
# 单文件爬虫示例
python example/single_quotes.py

# HTTP 与浏览器混合抓取示例（需 pip install "aiofox[playwright]" && playwright install chromium）
aiofox runspider example/hybrid_quotes.py -o quotes.jsonl -L INFO

# 自动路由示例：页面先走 HTTP，命中规则的再交给浏览器渲染并截图（依赖同上）
aiofox runspider example/auto_routing_quotes.py -o auto_quotes.jsonl -L INFO

# 登录示例：带 CSRF 令牌的表单，登录后带着会话 Cookie 抓取
aiofox runspider example/login_quotes.py -o login_quotes.jsonl -L INFO

# JSON 接口示例：直接读 /api/quotes，翻页信息来自返回的 JSON
aiofox runspider example/ajax_quotes.py -o ajax_quotes.jsonl -L INFO

# 代理池示例：把 PROXY_LIST 换成你自己的代理，或在命令行上传入
aiofox runspider example/proxy_pool_quotes.py -s PROXY_LIST=127.0.0.1:7890,127.0.0.1:7891 -L INFO

# Redis 多进程示例：每个终端一个 worker，再用 feeder.py 投递种子请求
REDIS_URI=redis://127.0.0.1:6379/0 aiofox runspider example/redis_workers/quotes_worker.py -L INFO
REDIS_URI=redis://127.0.0.1:6379/0 python example/redis_workers/feeder.py 10

# 分片示例：每个终端一个节点，各给一个编号；aiofox nodes 看各节点的进度
SHARD_ID=0 REDIS_URI=redis://127.0.0.1:6379/0 aiofox runspider example/redis_shards/quotes_shard.py -L INFO
SHARD_ID=1 REDIS_URI=redis://127.0.0.1:6379/0 aiofox runspider example/redis_shards/quotes_shard.py -L INFO
aiofox nodes sharded_quotes -s REDIS_URI=redis://127.0.0.1:6379/0

# 项目模式示例
cd example/project_quotes
aiofox crawl quotes
```

### 4. 运行测试套件

```shell
python -W default -m tests.run_tests

# 静态检查与类型检查（需 pip install "aiofox[dev]"）
python -m ruff check
python -m mypy
```

---

## 文档边界说明

- `doc/` 目录下的功能文档均严格对应**当前仓库已实现的代码与功能**，可直接对照源码使用；唯一的例外是 [差距分析与优化路线](./gap-analysis.md)——它是前瞻性的差距分析与待办清单，描述的是**尚未实现**的能力（文中「Aiofox 现状」一栏已对照源码核实）。[本地抓包配合图片管道](./capture-pipeline.md) 里 Aiofox 的部分同样对照源码；其中的抓包脚本不属于本框架，不随仓库发布（该文开头有说明）。
- 已实现的浏览器渲染见 [Playwright 浏览器渲染](./playwright.md)，代理池与反爬检测见 [代理池与反爬检测](./anti-block.md)，运行指标见 [运行指标与 Prometheus](./metrics.md)，Web UI 见 [Web UI](./webui.md)，断点续爬、内置中间件（含可换存储的 HTTP 缓存）、文件 / 图片管道、数据库管道与调试工具分别见 [断点续爬与 Redis](./persistence.md)、[内置中间件与缓存](./middlewares.md)、[文件与图片管道](./pipelines.md)、[数据库管道](./databases.md)、[调试工具](./debugging.md)，分布式分片与节点状态见 [分布式分片与节点状态](./distributed.md)。

---

## 许可与致谢

本项目基于 [MIT License](../LICENSE) 开源，衍生自以下优秀开源项目：

- [aioscpy](https://github.com/ihandmine/aioscpy)（上游来源项目）
- [Scrapy](https://github.com/scrapy/scrapy)
- [httpx](https://github.com/encode/httpx) / [aiohttp](https://github.com/aio-libs/aiohttp/)
- [loguru](https://github.com/Delgan/loguru) / [parsel](https://github.com/scrapy/parsel)
- [Art Design Pro](https://github.com/Daymychen/art-design-pro)（Web UI 基于的开源模板，MIT 许可；它和界面里各开源组件的许可声明随界面一起发布）
