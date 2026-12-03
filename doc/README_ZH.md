![Aiofox](./images/aiofox-logo.svg)

# Aiofox 中文文档中心

> 基于 Python 3.12+ `asyncio` 生态构建的高性能异步 Web 爬取与数据抓取框架。

[English README](../README.md) | **中文文档中心** | [更新日志](../CHANGELOG.md)

---

## 文档导航

| 文档 | 内容摘要 |
|---|---|
| [快速入门与开发指南](./quickstart.md) | Python 3.12+ 安装与可选依赖组、全部 CLI 命令与参数、`aiofox.cfg` 配置查找、项目/单文件开发模式、`Spider`/`Request`/`Response`/`cURL` API 与示例索引 |
| [系统架构与运行原理](./architecture.md) | 整体异步数据流图、源码目录结构、依赖注入容器（`DI`/`CSlot`）、`task_beat` 调度节拍、背压与内存 GC、优雅信号退出 |
| [配置项完全参考手册](./settings.md) | 5 级配置优先级、`AIOFOX_*` 环境变量规则，以及源码全量 **52 项**配置参考表格（含 `LOG_ICON` / `LOG_FILE_ICON`） |
| [核心组件指南](./components.md) | 5 种 HTTP 下载后端（`httpx`/`aiohttp`/`requests`/`curl_cffi`/`pyhttpx`）、内存/Redis 分布式调度与 RabbitMQ 队列、下载中间件、Item Pipeline、扩展、15 个信号、异常体系与日志系统 |
| [实战场景示例手册](./examples.md) | 表单/JSON POST、单请求与中间件代理轮换、状态码/异常自动重试中间件、JSONL 落盘 Pipeline、Redis 分布式外部投递、多 Spider 编排、`curl_cffi` TLS 指纹、cURL 导入与 Node.js JS 签名 |
| [核心类与工具集 API 参考](./api-reference.md) | `Settings` 类型安全读取、`StatsCollector`、队列工厂与序列化转换、`call_grace_instance` 依赖注入、`aiofox.utils.tools` 与 `othtypes` 工具集 |
| [高频问题与源码级踩坑指南（FAQ）](./faq.md) | Redis 回调序列化限制、POST Body 恢复规则、空 `start_urls` 校验、`custom_settings` 生效范围、`Settings.freeze`、`-o` 参数现状、`SPIDER_IDLE`、Windows 图标兼容与性能排障 |
| [从 aioscpy 迁移与 Python 3.12 升级指南](./migrate-from-aioscpy.md) | `aioscpy` → `aiofox` 全量命名对照、分步迁移清单、Python 3.12 与现代依赖（`httpx`/`aiohttp`/`redis`）变更说明及排错表 |
| [测试、调试与开发贡献指南](./testing-and-contributing.md) | `.venv` 开发环境、30 个单元测试与覆盖率、语法与端到端冒烟验证、`--profile` 剖析、PEP 621 打包发布与贡献规范 |
| [版本变更日志（CHANGELOG）](../CHANGELOG.md) | 各版本新增、变更与修复记录 |

---

## 项目简介

Aiofox 衍生自 [ihandmine/aioscpy](https://github.com/ihandmine/aioscpy)，保留 Scrapy 风格的开发体验，并面向 **Python 3.12+** 完成全面现代化升级：

- **全异步引擎**：基于 `asyncio` + `anyio`，配合 `task_beat` 批量调度与 `heart_beat` 周期垃圾回收
- **Scrapy 风格开发体验**：提供 `Spider`、`Request`/`FormRequest`/`JsonRequest`、`TextResponse`（CSS / XPath / `follow` / `follow_all`）、Middleware、Pipeline、Extension 与 Signal 完整生态
- **多 HTTP 下载后端**：原生内置 `httpx`（默认）、`aiohttp`、`requests`、`curl_cffi`、`pyhttpx` 五种下载器，支持代理与 TLS 指纹切换
- **开箱即用的分布式能力**：内置基于 `redis.asyncio` 的异步优先级队列调度器（`RedisScheduler`）及同步生产者队列
- **自适应并发与背压保护**：内置 `AdaptiveConcurrencyMiddleware` 与下载/解析双侧背压机制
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
```

### 3. 运行仓库自带示例

```shell
# 单文件爬虫示例
python example/single_quotes.py

# 项目模式示例
cd example/project_quotes
aiofox crawl quotes
```

### 4. 运行测试套件

```shell
python -W default -m tests.run_tests
```

---

## 文档边界说明

- `doc/` 目录下的全部文档均严格对应**当前仓库已实现的代码与功能**，可直接对照源码使用。
- 根目录 [README.md](../README.md) 中标注 `🚧 规划中` 的 Playwright 浏览器混合采集、代理池与会话隔离池等属于后续路线图扩展，待相关模块落地后会补充对应专题文档。

---

## 许可与致谢

本项目基于 [MIT License](../LICENSE) 开源，衍生自以下优秀开源项目：

- [aioscpy](https://github.com/ihandmine/aioscpy)（上游来源项目）
- [Scrapy](https://github.com/scrapy/scrapy)
- [httpx](https://github.com/encode/httpx) / [aiohttp](https://github.com/aio-libs/aiohttp/)
- [loguru](https://github.com/Delgan/loguru) / [parsel](https://github.com/scrapy/parsel)
