# 插件（Plugins）

插件是 Aiofox 之外的 Python 包，自带下载器中间件、Item 管道、扩展和它们用到的设置。项目在 `settings.py` 的 `PLUGINS` 里点名，插件才生效——装上包什么都不会变。

```
aiofox_demo/                 ← 一个 pip 包
├── pyproject.toml           ← 入口点 aiofox.plugins：让 `aiofox plugins` 能列出它
└── aiofox_demo/
    ├── __init__.py          ← 插件类 Plugin：声明它登记哪些组件、带哪些设置的默认值
    ├── middlewares.py
    └── pipelines.py
```

```python
# 项目的 settings.py
PLUGINS = {"aiofox_demo.Plugin": 0}
```

内置组件之外的东西——换一套请求头、加一种存储、接一个服务的客户端——都可以做成插件，不用改 Aiofox，也不用把代码复制进每一个项目。

---

## 1. 在项目里启用

```python
# settings.py
PLUGINS = {
    "aiofox_demo.Plugin": 0,
    "aiofox_other.Plugin": 0,
}
```

- 只有写在 `PLUGINS` 里的插件才生效；`pip install` 装了包不会启用任何东西。
- 值不参与排序：字典里的顺序就是插件生效的顺序，两个插件写同一个配置项时后生效的赢。
- 每次抓取启动时，`Crawler` 读完项目和爬虫的配置之后应用插件，日志里有一行 `Enabled plugins for <爬虫名>`，列出生效的插件类。
- 点名的类加载不到、或者没有 `add_or_modify_settings` 方法，抓取直接报错（`ImportError` / `TypeError`），不会被悄悄跳过。

想看机器上装了哪些插件、各自登记了什么：

```shell
aiofox plugins
```

---

## 2. 项目始终说了算

插件写进配置的每一样东西都在 **`addon` 优先级（15）**：比内置默认值（`default`，0）和命令的默认值（`command`，10）高，比项目（`project`，20）、爬虫（`spider`，30）和命令行（`cmdline`，40）低。插件在代码里写 `priority='cmdline'` 也没有用：不管它要哪个优先级，存进去的都不会超过 `addon`。

所以项目可以覆盖插件的任何一个配置项，包括它的组件的顺序：

```python
PLUGINS = {"aiofox_demo.Plugin": 0}

DEMO_HEADER = "2"                                       # 插件给的 "1" 不会盖掉它
DOWNLOADER_MIDDLEWARES = {"aiofox_demo.middlewares.DemoMiddleware": None}    # 不要这个中间件
DOWNLOADER_MIDDLEWARES_BASE = {"aiofox_demo.middlewares.DemoMiddleware": 100}  # 或者给它另一个顺序
```

同理，爬虫的 `custom_settings` 和命令行 `-s NAME=VALUE` 也都压得过插件。插件也删不掉项目给的配置：`settings.delete()` 在插件里只在被删的配置本身不高于 `addon` 时才起作用。

---

## 3. 写一个插件

一个插件就是一个类，带一个类方法 `add_or_modify_settings(settings)`。`settings` 是一个还没冻结的 `Settings`，和 `settings.py` 被加载后拿到的是同一种对象：

```python
# aiofox_demo/__init__.py
class Plugin:

    @classmethod
    def add_or_modify_settings(cls, settings):
        # 带默认值的设置：项目里写同名的配置项就覆盖它
        settings.set('DEMO_HEADER', '1', priority='addon')
        settings.set('DEMO_KEEP', 100, priority='addon')

        # 组件登记在 *_BASE 里，和内置组件同一处；数字是顺序，含义与内置中间件 / 管道相同
        settings['DOWNLOADER_MIDDLEWARES_BASE'].set(
            'aiofox_demo.middlewares.DemoMiddleware', 600, priority='addon')
        settings['ITEM_PIPELINES_BASE'].set(
            'aiofox_demo.pipelines.DemoPipeline', 300, priority='addon')
```

约定与写法：

| 要做的事 | 写法 |
|---|---|
| 给一个设置写默认值 | `settings.set('DEMO_TIMES', 3, priority='addon')` |
| 登记下载器中间件 | `settings['DOWNLOADER_MIDDLEWARES_BASE'].set(类路径, 顺序, priority='addon')` |
| 登记 Item 管道 | `settings['ITEM_PIPELINES_BASE'].set(类路径, 顺序, priority='addon')` |
| 登记扩展 | `settings['EXTENSIONS_BASE'].set(类路径, 顺序, priority='addon')` |
| 关掉一个内置组件 | `settings['DOWNLOADER_MIDDLEWARES_BASE'].set(内置组件的类路径, None, priority='addon')` |
| 批量写设置 | `settings.update({...}, priority='addon')`、`settings.setdict({...}, 'addon')` |

- **组件登记在 `*_BASE` 里**，项目的 `DOWNLOADER_MIDDLEWARES` / `ITEM_PIPELINES` / `EXTENSIONS` 才能照常叠在上面：项目写 `None` 关掉它，写一个数字改它的顺序。
- 中间件、管道、扩展就是普通的组件类，照常支持 `from_crawler(crawler)`——需要 `crawler.settings` 或 `crawler.stats` 时用它来构造。
- 设置名带上插件的前缀（`DEMO_`），免得和别的插件、和项目撞名。
- `add_or_modify_settings` 只该写配置：它在每次抓取启动时运行一次，这时还没有爬虫实例，也不该去连任何服务。要连接的东西在组件的 `open_spider` 里做。

要分发给别人的插件用模板生成，见下一节。

---

## 4. 用模板新建：`aiofox newplugin`

```shell
aiofox newplugin demo [目录]
```

在 `目录`（默认 `aiofox-demo`）里生成一个可以 `pip install` 的插件包。名字规则与模块名相同：小写字母开头，只用小写字母、数字和下划线；包名固定是 `aiofox_<名字>`。目标目录里已经有 `pyproject.toml`、或者 `aiofox_<名字>` 这个模块已经能被导入时，命令报错退出（退出码 1），不写任何文件。

```
aiofox-demo/
├── pyproject.toml                  ← 依赖 aiofox，声明入口点 demo = "aiofox_demo:Plugin"
├── README.md
├── .gitignore
├── src/aiofox_demo/
│   ├── __init__.py                 ← 插件类 Plugin
│   ├── middlewares.py              ← DemoMiddleware：给每个请求加一个请求头
│   └── pipelines.py                ← DemoPipeline：把最新的几个 Item 留在 recent 里
└── tests/
    └── test_plugin.py              ← 不连任何服务，验的就是插件登记了什么
```

模板里的插件带一个下载器中间件、一个 Item 管道和两个设置，改成自己的即可：

| 组件 | 顺序 | 设置 |
|---|---|---|
| `aiofox_demo.middlewares.DemoMiddleware` | 600 | `DEMO_HEADER`（默认 `"1"`）：加到每个请求上的 `X-Demo` 请求头的值 |
| `aiofox_demo.pipelines.DemoPipeline` | 300 | `DEMO_KEEP`（默认 `100`）：`recent` 里留多少个最新的 Item |

接下来的步骤：

```shell
cd aiofox-demo
pip install -e .                     # 入口点随安装登记，`aiofox plugins` 从此列出它
python -m unittest discover tests    # 包自带的测试
aiofox plugins
```

然后在某个项目的 `settings.py` 里写 `PLUGINS = {"aiofox_demo.Plugin": 0}`。

---

## 5. `aiofox plugins`

列出机器上装了的插件——包的 `pyproject.toml` 里声明了入口点 `[project.entry-points."aiofox.plugins"]` 的那些——以及每个插件登记的中间件、管道、扩展和设置：

```
Installed plugins:
demo (aiofox-demo 0.1.0)  enabled
    downloader middlewares  aiofox_demo.middlewares.DemoMiddleware (600)
    item pipelines  aiofox_demo.pipelines.DemoPipeline (300)
    settings  DEMO_HEADER = '1', DEMO_KEEP = 100
```

- 插件按名称排序；每行后面括号里是它所在的包和版本。
- 在项目目录里运行时，每行还说这个项目是否启用了它（`enabled` / `not enabled`）；`PLUGINS` 里点了名、却没有包声明入口点的插件也一并列出，并注明没有入口点。
- 有插件加载不了时，它那一行写出原因，命令的退出码为 1。
- 一个插件都没装时打印 `No plugin is installed (aiofox newplugin <name> creates one).`。

入口点只用来被发现。**声明了入口点不等于启用**：生效与否只看项目的 `PLUGINS`。

插件包还可以顺带分发命令：在入口点分组 `aiofox.commands` 下声明一个 `AiofoxCommand` 子类，它会和内置命令一起出现在 `aiofox -h` 里；项目自己的命令模块则是 `COMMANDS_MODULE` 设置。

---

## 6. 相关设置

| 配置项 | 默认值 | 说明 |
|---|---|---|
| `PLUGINS` | `{}` | 要启用的插件 `{插件类路径: 任意值}`，按字典顺序生效；详见[插件](./plugins.md) |
| `ITEM_PIPELINES_BASE` | `{}` | 框架内置与插件登记的 Item 管道 `{类路径: 权重}`，与 `ITEM_PIPELINES` 合并后按权重从小到大执行；插件往这里登记 |
| `DOWNLOADER_MIDDLEWARES_BASE` / `EXTENSIONS_BASE` | 内置组件 | 插件也往这里登记，见[配置手册 §2.8](./settings.md) |
| `TEMPLATES_DIR` | 未设置（默认包内 `templates/`） | 自定义目录时，插件模板放在它下面的 `plugin/` |

---

## 7. 接口（`aiofox.plugins`）

| 函数 | 说明 |
|---|---|
| `apply_plugins(settings)` | 把 `settings` 依次交给 `PLUGINS` 里的每个插件，返回这些插件类。`Crawler` 在启动时调用它；自己的代码要在别处应用插件时也可以用 |
| `additions_of(插件类路径)` | 这个插件会登记什么：`Additions(downloader_middlewares, item_pipelines, extensions, settings)`，组件是 `(类路径, 顺序)` 元组，顺序为 `None` 表示它把该组件关掉。让它作用于一份独立的配置得到，不看任何项目 |
| `describe(additions)` | 把上面的结果写成 `aiofox plugins` 打印的那几行 |

---

## 8. 测试

- `tests/test_plugins.py`：插件能写什么、不能写什么（压到 `addon`、项目 / 爬虫 / 命令行优先、删不掉项目给的配置、出错后配置对象恢复原状）；点了名的插件在 `Crawler` 上的结果（组件被启用、顺序、项目关掉插件的组件、不是插件时的报错）；`aiofox plugins` 用假的入口点验输出与退出码；`aiofox newplugin` 生成的文件、名字校验、生成的包能加载，并把它自带的测试跑一遍；以及两次真实抓取（自己的插件、模板生成的插件）。
- 模板自带的 `tests/test_plugin.py` 用 `additions_of()` 和 `apply_plugins()` 验插件登记了什么、项目是否占先，不需要任何服务。
