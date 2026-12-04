# 调试工具

写解析器时最花时间的往往不是框架本身，而是「这个选择器为什么取不到」。Aiofox 提供四个工具：交互式控制台、爬虫列表、详细日志、离线快照。

---

## 1. `aiofox shell`：交互式控制台

抓一个页面（或打开一份快照），然后在一个带着这次抓取的全部上下文的 Python 控制台里试选择器：

```shell
aiofox shell https://quotes.toscrape.com/page/2/
```

```text
[aiofox] shell: 200 https://quotes.toscrape.com/page/2/ (52341 bytes) bound to `response`
Shell helpers:
  fetch(url=None, browser=False, **kwargs)   download a URL (the last request again by default)
                                             and bind the result to `response`; `browser=True`
                                             renders the page with Playwright
  await_(coro)                               run a coroutine on the engine's event loop
  view(response=None)                        open the response in the web browser
  shelp()                                    show this help
Also available: crawler, settings, spider, request, response
```

```python
>>> response.status
200
>>> len(response.css("div.quote"))
10
>>> await_(response.json)              # json 是异步属性，要经 await_() 取值
{'…': '…'}
>>> fetch("https://quotes.toscrape.com/author/Albert-Einstein/")   # 再抓一页，response 随之切换
>>> view()                             # 在浏览器里打开当前响应
```

| 名字 | 说明 |
|---|---|
| `response` / `request` | 最近一次抓取的响应与请求（`fetch()` 会更新它们） |
| `fetch(url=None, browser=False, **kwargs)` | 下载一个 URL（不带参数则重抓上一次的请求）；`**kwargs` 传给 `Request`（`headers`、`method`、`body`、`meta`…），`browser=True` 用 Playwright 渲染 |
| `await_(coro)` | 在引擎的事件循环上执行协程并返回结果；控制台自己不在事件循环里，`await` 要靠它 |
| `view(response=None)` | 把响应正文写到临时文件并用默认浏览器打开 |
| `shelp()` | 打印上面的帮助 |
| `spider` / `settings` / `crawler` | 当前爬虫、设置与 crawler |

下载走的是真正的引擎：项目里启用的下载器中间件（请求头、Cookie、缓存…）全部生效。装了 IPython 就用 IPython，否则是标准 Python 控制台。

### 选项

| 选项 | 说明 |
|---|---|
| `--spider NAME` | 用项目里这个爬虫的钩子与 `custom_settings`（默认用一个没有回调的空爬虫 `shell`） |
| `--browser` | 首次抓取用 Playwright 渲染 |
| `--snapshot FILE` | 不联网，打开一份快照（见第 4 节） |
| `-c CODE` | 不进入交互，直接执行 `CODE`；代码抛异常时退出码为 1 |
| `-s NAME=VALUE` 等 | 与其它命令相同的全局选项 |

`shell` 不抓取任何东西：它忽略 `JOBDIR`，既不会读取也不会清掉进行中的抓取状态，关闭时的原因为 `shell`。

### 非交互用法

`-c` 和标准输入让 shell 可以写进脚本和测试里：

```shell
aiofox shell https://example.com -c "print(response.status, response.css('title::text').get())"
echo "print(len(response.css('a')))" | aiofox shell https://example.com
```

标准输入不是终端时（管道、重定向），shell 读入其中的代码执行后退出。

### 项目内外

`aiofox shell` 在项目外同样可用。项目内启动时，项目 `settings.py` 里的设置生效。

---

## 2. `aiofox list`

列出项目里的爬虫名，每行一个，按名称排序。只在项目目录内可用：

```shell
$ aiofox list
alpha
zeta
```

---

## 3. 详细日志：`VERBOSE_LOGGING`

打开后，每个请求与响应的头和正文以 DEBUG 级别打进日志：

```shell
aiofox runspider spider.py -L DEBUG -s VERBOSE_LOGGING=True
```

```text
🐞 DEBUG   : (verbose) Request <GET https://example.com/>
Headers:
User-Agent: aiofox/0.2
Accept: */*
Body: (empty)
```

| 设置 | 默认值 | 说明 |
|---|---|---|
| `VERBOSE_LOGGING` | `False` | 启用详细日志 |
| `VERBOSE_LOGGING_MAX_BODY` | `2048` | 每个正文最多记录多少字符，超出部分以 `… (N more characters)` 提示 |

正文按 UTF-8 解码，无法解码的字节被替换，不会因为二进制内容报错；表单体（dict）按其字符串形式记录。

---

## 4. 离线快照：`SNAPSHOT_DIR`

打开后每个响应连同它的请求各存为一个 pickle 文件，之后可以离线打开：

```python
# settings.py
SNAPSHOT_DIR = "snapshots"
```

```shell
aiofox runspider spider.py                      # 抓一遍，snapshots/ 下每页一个文件
aiofox shell --snapshot snapshots/3f9a….pickle  # 不联网，在控制台里慢慢试选择器
```

- 文件名是「方法 + URL」的哈希：`<16 位十六进制>.pickle`，同一个请求再次抓到时覆盖。
- 用 `meta["dont_snapshot"] = True` 排除某个请求（大文件、二进制内容）。
- 快照只记录响应本身（状态码、头、正文）和请求的 URL、方法、头；`cached` / `fresh` 这类描述后续处理的标志不记入。

也可以在代码里用：

```python
from aiofox.libs.downloadermiddlewares.snapshot import load_snapshot

response = load_snapshot("snapshots/3f9a….pickle")
response.css("…")       # 一个带 snapshot 标志的 TextResponse，response.request 也已还原
```

> **重要提示**：pickle 文件会执行其中包含的代码，只打开自己生成的快照。

---

## 5. 类型注解与类型检查

整个 `aiofox` 包带完整的类型注解并随包发布 `py.typed` 标记，编辑器与 [mypy](https://mypy-lang.org/) 能据此检查使用 Aiofox 的代码：

```shell
pip install "aiofox[dev]"
mypy aiofox          # 仓库根目录；配置见 pyproject.toml 的 [tool.mypy]
```

`tests/test_type_annotations.py` 守住这一点：它检查包里每个函数的参数与返回值都有注解，并在装了 mypy 时运行 `mypy`。
