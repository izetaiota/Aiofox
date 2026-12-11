# Web UI（aiofox web）

Aiofox 自带一个 Web UI：在项目目录下运行 `aiofox web`，在浏览器里启动、观察和停止这个项目的爬虫。它随 aiofox 一起发布（`pip install aiofox` 即有，不需要额外的 Python 依赖，也不联网取任何资源），界面基于开源模板 [Art Design Pro](https://artd.pro)（MIT 许可），用 Vue 3、Element Plus 和 ECharts 构建。

```shell
cd myproject
aiofox web                # 打开 http://127.0.0.1:8090/，账号和密码默认都是 aiofox
```

---

## 1. 启动与退出

```shell
aiofox web                               # 监听 WEB_HOST:WEB_PORT（默认 127.0.0.1:8090），并打开浏览器
aiofox web --port 8091 --no-browser      # 换一个端口，不打开浏览器
aiofox web --host 0.0.0.0 --port 8090    # 让别的机器也能访问：必须先把 WEB_PASSWORD 换成自己的，否则拒绝启动
```

- `aiofox web` 只能在项目里运行（有 `aiofox.cfg` 的目录或其子目录）。
- 按 `Ctrl+C`（POSIX 上也可以向界面进程发 `SIGTERM`，例如 `kill <进程号>`）只结束界面，**它启动的抓取继续运行**；下次启动界面时重新接上，运行中的照常实时显示，已结束的留在历史里。Windows 上直接关掉终端窗口则会连同抓取一起结束，要让抓取继续跑，请用 `Ctrl+C` 退出界面。
- 界面退出时还在运行的抓取由后来的界面接上，状态、日志和统计照常；只是它的退出码无从得知（它不是这次启动的界面启动的进程），任务页上显示为「—」。
- 从仓库源码安装、还没构建界面时，`/` 显示一段说明文字，`/api/` 下的接口照常可用；构建方法见[第 8 节](#8-开发与构建界面)。

---

## 2. 页面

| 页面 | 内容 |
|---|---|
| **登录** | 账号和密码（默认都是 `aiofox`，还是默认时表单里已经填好，点「登录」即可），右上角切换语言和主题 |
| **概览** | 四张同样大小的卡片：运行中的任务，今日完成 / 失败，今日抓到的 item；「今日完成」「今日 item」两张卡片上另有今天被停止的任务数和抓到的页面数（卡片窄的时候不显示，鼠标悬停可见）。下面是最近的任务 |
| **爬虫** | 项目的爬虫列表（即 `aiofox list` 的结果）和各自最近一次的运行；点「运行」填 `-a` 参数、`-s` 设置和日志级别后启动，可以直接进入它的任务页；列表里没有的爬虫也能按名字运行 |
| **任务** | 项目的全部任务，最新的在前；按爬虫和状态筛选，停止运行中的任务，重跑、删除已结束的任务，一次清理全部已结束的任务 |
| **任务详情** | 它是怎么启动的（可复制的等价命令行）、用时、进程号、退出码与结束原因；页面 / item / 失败请求 / 丢弃 item 四个数字和进度曲线；实时日志（暂停自动滚动、按级别筛选、搜索、加载更早的行、下载）；最近抓到的 item；运行统计 |
| **关于** | Aiofox 版本、Python、系统、监听方式、任务目录，以及开源许可声明 |

界面有中文和英文、浅色和深色主题，右上角切换。运行中的任务由服务端推送进度（Server-Sent Events：界面每半秒看一眼任务目录，有新内容就推给页面），任务列表每两秒刷新一次。

---

## 3. 任务是怎么运行的

每个任务对应任务目录（`WEB_JOBS_DIR`，默认 `.aiofox/jobs`）下的一个子目录，名字是「日期-时间-爬虫名-随机码」，例如 `20261207-153000-quotes-3f9a`：

| 文件 | 内容 |
|---|---|
| `job.json` | 任务是什么：爬虫名、来源、开始时间、启动它的命令行、进程号、工作目录，以及结束后的状态、退出码 |
| `log.txt` | 界面启动的任务：标准输出和标准错误都写在这里（不带颜色码），包括 `print()` 和崩溃堆栈；别处启动的：日志另写一份在这里（`WEB_REPORT_LOG`，从爬虫打开时起） |
| `status.json` | 最新一份快照：状态、已用时、页面 / item / 失败 / 丢弃计数、按级别的日志条数、完整统计 |
| `items.jsonl` | 最近抓到的 item，每行一个 JSON |
| `STOP` | 界面写入的停止信号，抓取看到它就按 `Ctrl+C` 的方式收尾；任务结束后删除 |

从界面启动一个爬虫，就是在这个目录里运行 `python -m aiofox run <爬虫> …`——和终端里敲的命令完全一样，只是输出进了 `log.txt`，并把进度写进 `status.json`（扩展 `WebReporter`，见[核心组件](./components.md)）。抓取是独立的进程，崩溃不影响界面。

一个任务怎样算结束：

| 状态 | 含义 |
|---|---|
| `finished` | 正常收尾（爬虫自己跑完，`spider_closed` 的原因是 `finished`） |
| `stopped` | 被停止：界面请求过停止，或抓取按 `Ctrl+C` / `SIGTERM` 的方式收尾 |
| `failed` | 退出码非零，或者没有正常收尾（崩溃、被强杀） |

**停止**：点「停止」后，界面往任务目录里写入 `STOP` 文件，抓取在半秒内看到它并正常关闭爬虫（在途请求放回调度器、发出 `spider_closed`），和按 `Ctrl+C` 一样。过了 `WEB_STOP_TIMEOUT` 秒（默认 10）还没结束，界面才依次中断、终止、强杀它启动的进程。

**历史**：界面启动时按 `WEB_KEEP_JOBS`（默认 100）只保留最新的这么多已结束任务，更旧的连目录一起删除；任务页里也可以手动删除或清理。

**日志**：任务运行期间界面在内存里留着最近的 2000 行，页面用「加载更早」翻到之前的行，「下载日志」得到的是完整的 `log.txt`。「下载 Item」得到的是 `items.jsonl` 里最近的那部分 item（`WEB_REPORT_ITEMS`，默认 200 条），完整的抓取结果仍然靠 `-o` / `FEEDS` 导出。

---

## 4. 在别处启动的爬虫

终端、cron、Docker 里启动的抓取，以及 `start.py` 这类脚本里启动的抓取，也能出现在界面里：在项目的 `settings.py` 里加上一行

```python
WEB_REPORT_DIR = '.aiofox/jobs'   # 与界面的任务目录相同
```

之后这个项目里启动的每次抓取都会自己建一个任务目录、上报进度，启动后两秒内出现在任务列表里，带着「别处启动」的标签；日志、item、统计、进度曲线和界面启动的任务一样看，也能在界面里停止（同样靠 `STOP` 文件，Windows 上也可以）。爬虫页在项目还没有这一行时会给出提示。

几点说明：

- `WEB_REPORT_DIR` 是相对路径时，相对的是**抓取进程的工作目录**，所以要在项目目录下启动抓取（或写绝对路径）。临时试一次也可以用 `-s WEB_REPORT_DIR=.aiofox/jobs`。
- 它必须和界面读取的任务目录（`WEB_JOBS_DIR`）是同一个目录，两边不一致时爬虫页会说明。不要在 `settings.py` 里设 `WEB_REPORT_ID`——那是界面给每次抓取指定目录用的，写死在设置里会让所有抓取挤进同一个目录。
- 别处启动的抓取靠进程号判断是否结束：进程不在了就算结束，有收尾快照的按快照判定（`finished` / `stopped`），没有的（崩溃、被强杀）记为 `failed`。进程号可能被系统重用，这个判断只是提示性的。
- 别处启动的任务不能在界面里「重跑」：界面只记下了它的命令行，没有可供重填的参数。想重跑，复制任务页上的命令到终端里。
- 停止别处启动的抓取只有 `STOP` 文件这一步，没有超时后的中断和强杀（那不是界面启动的进程）。
- 不用界面时这个设置同样有用：自己的脚本读 `status.json` 就能拿到一次抓取的进度，往目录里放一个 `STOP` 文件就能让抓取正常收尾——比发信号温和，也不挑平台。

---

## 5. 登录与访问安全

- 账号和密码默认都是 **`aiofox`**：打开界面先是登录页，还是默认账号时表单里已经填好（页面上也会注明），点「登录」即可。要换成自己的，在项目的 `settings.py` 里设置 `WEB_USERNAME` 和 `WEB_PASSWORD`。
- `WEB_PASSWORD = ''` 表示不设密码：打开就能用，不需要登录。这只允许监听本机地址（默认的 `127.0.0.1`）。
- 监听别的机器能访问的地址（`--host 0.0.0.0` 等）时，`WEB_PASSWORD` 不能为空，也不能还是默认的 `aiofox`，否则 `aiofox web` 拒绝启动。
- 登录得到的令牌只保存在界面进程的内存里，12 小时有效，界面重启后需要重新登录；它同时写在一个 `HttpOnly`、`SameSite=Strict` 的 Cookie 里，供页面的实时推送使用，页面脚本读不到它。
- 登录失败延时半秒并给出统一的提示，不透露是账号还是密码不对。
- 别的站点的页面发来的写请求一律 403；每个响应都带 CSP 等安全头；页面的所有资源（脚本、样式、图标）都在包里，不请求任何外部地址。
- 界面不提供 HTTPS。要跨公网使用，放在带 HTTPS 的反向代理后面，或者走 SSH 端口转发：`ssh -L 8090:127.0.0.1:8090 user@host`。

---

## 6. 设置一览

| 设置 | 默认 | 说明 |
|---|---|---|
| `WEB_HOST` | `'127.0.0.1'` | 监听地址；非回环地址必须同时设置自己的 `WEB_PASSWORD`（不能为空或是默认值） |
| `WEB_PORT` | `8090` | 端口，`0` 表示由系统分配 |
| `WEB_USERNAME` | `'aiofox'` | 登录账号 |
| `WEB_PASSWORD` | `'aiofox'` | 登录密码；为空即不设密码、不需要登录（仅限监听本机地址） |
| `WEB_OPEN_BROWSER` | `True` | 启动时打开浏览器 |
| `WEB_JOBS_DIR` | `'.aiofox/jobs'` | 任务目录，相对项目目录 |
| `WEB_KEEP_JOBS` | `100` | 界面启动时保留的已结束任务数 |
| `WEB_STOP_TIMEOUT` | `10` | 停止任务后等它自己结束的秒数，之后才中断、终止、强杀 |
| `WEB_REPORT_DIR` | `None` | 抓取上报进度的目录；每次抓取在它下面建一个子目录 |
| `WEB_REPORT_ID` | `None` | 上报到哪个子目录；由 `aiofox web` 启动任务时指定，不要写在 `settings.py` 里 |
| `WEB_REPORT_INTERVAL` | `1.0` | 两份进度快照之间的秒数 |
| `WEB_REPORT_LOG` | `True` | 别处启动的抓取是否把日志另写一份到任务目录的 `log.txt` |
| `WEB_REPORT_ITEMS` | `200` | `items.jsonl` 保留的最新 item 数 |

只有 `aiofox web` 读取 `WEB_HOST` 到 `WEB_STOP_TIMEOUT`；`WEB_REPORT_*` 对每一次抓取都生效。

---

## 7. 接口

界面靠 `/api/` 下的一组接口工作，它们也可以直接调用（脚本、curl）。每个响应都是 `{code, msg, data}`，出错时 `code` 是 HTTP 状态码、`msg` 是原因。登录后的请求带 `Authorization: Bearer <令牌>`，或者带登录时种下的 Cookie：

```shell
# 登录；没设密码时也走这一步，账号和密码留空
curl -s -c cookies.txt -X POST http://127.0.0.1:8090/api/auth/login \
     -H 'Content-Type: application/json' -d '{"userName": "", "password": ""}'
curl -s -b cookies.txt http://127.0.0.1:8090/api/jobs                       # 任务列表
curl -s -b cookies.txt -X POST http://127.0.0.1:8090/api/jobs \
     -H 'Content-Type: application/json' \
     -d '{"spider": "quotes", "args": {"tag": "humor"}, "settings": {"DOWNLOAD_DELAY": "1"}, "loglevel": "INFO"}'
```

| 方法 | 路径 | 作用 |
|---|---|---|
| `GET` | `/api/auth/status` | 是否需要密码登录（`authRequired`）；账号是否还是默认的 `aiofox` / `aiofox`（`defaultLogin`） |
| `POST` | `/api/auth/login` | 登录：`userName`、`password`，返回令牌 |
| `POST` | `/api/auth/logout` | 退出登录 |
| `GET` | `/api/user/info`、`/api/system/info` | 当前账号；版本、项目名、任务目录、是否需要密码等 |
| `GET` | `/api/spiders` | 项目的爬虫名列表 |
| `GET` | `/api/jobs` | 任务列表：`current`、`size` 分页，`state`、`spider` 筛选 |
| `POST` | `/api/jobs` | 启动任务：`spider`，可选 `args`（`-a`）、`settings`（`-s`）、`loglevel`（`-L`） |
| `GET` | `/api/jobs/summary` | 概览的数字：运行中的任务数、今日各状态的任务数、今日的页面和 item |
| `DELETE` | `/api/jobs` | 清理全部已结束的任务 |
| `GET` | `/api/jobs/{id}` | 任务详情：元数据、最新计数和统计、日志尾部、最近的 item |
| `DELETE` | `/api/jobs/{id}` | 删除一个已结束的任务 |
| `POST` | `/api/jobs/{id}/stop` | 停止一个运行中的任务 |
| `POST` | `/api/jobs/{id}/rerun` | 以相同的参数再跑一次（只限界面启动的任务） |
| `GET` | `/api/jobs/{id}/log` | 日志的一页：`before`（从第几行往前）、`limit` |
| `GET` | `/api/jobs/{id}/log/download`、`/items/download` | 下载日志、item |
| `GET` | `/api/jobs/{id}/events` | 一个任务的实时推送（Server-Sent Events）：`log`、`items`、`status`、`state` 四种事件 |

---

## 8. 开发与构建界面

界面的源码在仓库的 `web/` 目录，构建产物提交在 `aiofox/libs/webui/static/` 并随 wheel 发布。重复构建的结果逐字节相同，CI 会重新构建并与提交的文件比对，所以**改了 `web/` 里的任何文件都要重新构建并一起提交**。界面构建时读取 `aiofox/VERSION`，所以改了版本号也要重新构建；忘了的话，CI 的 `build` 作业（`.github/scripts/check_wheel.py`）和测试套件都会报出页面是为哪个版本号构建的。

需要 Node.js 20.19 或更高版本和 pnpm：

```shell
cd web
pnpm install            # 按 pnpm-lock.yaml 安装
pnpm dev                # 开发服务器：接口代理到本机正在运行的 aiofox web（默认 8090）
pnpm lint               # ESLint
pnpm lint:stylelint     # 样式检查
pnpm build              # 类型检查（vue-tsc）后构建到 aiofox/libs/webui/static/
```

几点约定：

- 界面带着严格的 CSP（不允许 `eval` 和内联脚本），所以文案在构建时由 `@intlify/unplugin-vue-i18n` 预编译、图标在构建时从 `@iconify-json/ri` 里挑出来打进包里。**开发服务器不发 CSP**，有些问题（比如运行时编译文案）只在构建后的页面里出现，改动请在 `aiofox web` 提供的页面上再走一遍。
- `web/build/` 里是两个构建用的 Vite 插件：`icons.ts`（只打包用到的图标）、`notice.ts`（生成随界面发布的 `NOTICE.txt`：模板的出处和每个开源包的许可全文）。
- `web/src/types/import/` 下的声明和 `web/.auto-import.json` 由插件在每次构建时生成，但也在仓库里——全新克隆要靠它们通过类型检查和 lint。
- `web/**` 的换行符固定为 LF（根目录 `.gitattributes`），构建产物不做换行转换并标记为生成文件；这样在哪个平台上构建，结果都一样。

测试见[测试、调试与开发贡献指南](./testing-and-contributing.md)。

---

## 9. 当前限制

- 单用户：只有一组账号密码，没有用户和权限管理。
- 不做定时调度：要定时运行，交给 cron 等工具启动抓取，再用第 4 节的方式让它们出现在界面里。
- 不能在线编辑或部署爬虫代码，也不管理多台机器上的抓取。
- 别处启动的任务不能在界面里重跑；停止它只有 `STOP` 文件这一步。
- 界面不提供 HTTPS，见第 5 节。
