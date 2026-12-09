# 数据库管道（MongoDB / MySQL）

`MongoPipeline` 把 Item 存成 MongoDB 文档，`MySQLPipeline` 把 Item 存成 MySQL 表的一行。两者都是内置的可选管道，需要在 `ITEM_PIPELINES` 里显式注册，并装上各自的驱动：

```shell
pip install "aiofox[mongodb]"   # pymongo
pip install "aiofox[mysql]"     # PyMySQL
```

---

## 1. 用法

```python
# settings.py
ITEM_PIPELINES = {"aiofox.libs.pipelines.MongoPipeline": 300}
MONGO_URI = "mongodb://127.0.0.1:27017"
MONGO_DATABASE = "aiofox"
```

```python
# settings.py
ITEM_PIPELINES = {"aiofox.libs.pipelines.MySQLPipeline": 300}
MYSQL_HOST = "127.0.0.1"
MYSQL_USER = "aiofox"
MYSQL_PASSWORD = "..."
MYSQL_DB = "aiofox"
```

爬虫照常产出 Item（字典或 `Item` 都可以），管道在抓取过程中攒批写入。没有设置数据库（`MONGO_URI` / `MONGO_DATABASE`、`MYSQL_DB`）时管道不启用；注册了却没装驱动时抓取直接报 `ImportError` 并提示该装哪个 extra——存数据的管道不会被悄悄跳过。

开始抓取前管道先连一次数据库（MongoDB 是 `ping`，MySQL 还会建表）：连不上就报错退出，一页也不抓。

---

## 2. 存成什么

Item 先转成一份「文档」，MongoDB 存的就是它，MySQL 存的是它的 JSON：

| Item 里的值 | 文档里写成 |
|---|---|
| `str` / `int` / `float` / `bool` / `None` | 原样 |
| `list` / `tuple`、`dict` | 列表、嵌套文档（键转成字符串） |
| `datetime` / `date` / `time` | ISO 8601 文本，如 `2026-12-09T15:30:00+00:00` |
| `Decimal`、`Fraction` | 文本 |
| `bytes` | base64 文本 |
| `set` | 按文本排序后的列表 |
| 其他对象 | `str()` 的结果 |
| `NaN`、无穷大 | 文本（JSON 表示不了） |
| 孤立代理字符（坏 JSON 转义出来的） | U+FFFD（任何编码都存不下） |

- **MongoDB**：一个 Item 一个文档，存进 `MONGO_COLLECTION`（默认是爬虫名），`_id` 自动生成。Item 里自带 `_id` 时按它存，重复的 `_id` 被拒绝并放弃。
- **MySQL**：一个 Item 一行，存进 `MYSQL_TABLE`（默认是爬虫名）。表不存在时自动建，列为 `id`、`data`（JSON）、`uniq`、`uniq_hash`、`created`、`updated`。表名只能是字母、数字、下划线，最多 59 个字符。

---

## 3. 攒批写入

Item 先留在内存里，凑够 `*_BATCH_SIZE` 个写一批；不满一批的每 `*_FLUSH_INTERVAL` 秒写一次；爬虫结束时把剩下的写完再关连接。写入在工作线程里同步进行，不阻塞事件循环，同一时刻只有一个存储调用。

| 统计 | 含义 |
|---|---|
| `mongo_count` / `mysql_count` | 写进去的 Item 数 |
| `mongo_flush_count` / `mysql_flush_count` | 写过东西的刷写次数（一次刷写可能分成几批交给数据库） |
| `mongo_error_count` / `mysql_error_count` | 出过问题的刷写次数：写失败、半途停下、有条目被放弃，各算一次 |

---

## 4. 写失败时

管道的原则是**数据库出问题不丢 Item**，只有数据库明确拒绝某条数据时才放弃它：

- **某一批发不出去**（连接断了、数据库超时）：记一条带堆栈的错误日志 `Could not write N item(s) to mysql; they are kept for the next try`，这批留在缓冲里，下一次刷写再试。到爬虫结束还没写进去的，日志里明说 `N item(s) were not written to mysql`。
- **MySQL 连接被服务器关掉**（空闲超时、服务器重启、网络断开）：管道当场换一条连接，把这一批再写一次，不需要等到下一次刷写。旧的连接不可能留下半批：事务随连接一起没了。
- **MongoDB 逐条拒绝**（`_id` 重复、集合的校验规则不通过等）：被拒的放弃，其余的照常写入。日志给出原因：`MongoDB refused 2 item(s): E11000 duplicate key error …`。
- **MongoDB 整批被拒、不说明是哪条**（典型的是有一条超过 16 MB，这是 MongoDB 单个文档的上限）：服务器拒绝的是整条命令，同批其余条目也进不去。管道把批次对半分开重试，直到分出被拒的那几条，放弃它们，其余的写入。日志是 `The database will not take 1 item(s) of mongo: BSONObj size …`。如果怎么分都没有一半被接受，说明问题不在数据上（权限、集合不可写等），整批保留、按「发不出去」处理。
- **MySQL 单个条目超过 `max_allowed_packet`**（默认 64 MB）：这条永远写不进去，又和网络断线报同样的错，管道分不出来；它会一直留在缓冲里，结束时计入「没写进去」的条数。

---

## 5. 唯一键

设置 `MONGO_UNIQUE_KEY` / `MYSQL_UNIQUE_KEY` 为 Item 的某个字段后，这个字段的每个值只存一条记录，后来的覆盖先来的——重跑爬虫、几个进程同时抓，都不会存出重复记录：

```python
MONGO_UNIQUE_KEY = "url"
MYSQL_UNIQUE_KEY = "url"
```

- **MongoDB**：开始时在集合上给这个字段建唯一索引（已有就不动）。没有这个字段（或值为 `None`）的 Item 不走覆盖，各自存成一条文档。索引只包含有这个字段的文档，所以这类文档可以有很多条。已有的集合里这个字段有重复值时，建索引会失败，抓取不启动，错误信息里带着重复的键。
- **MySQL**：键的文本（字符串原样，其他值按 JSON 写出，最多 255 个字符）存进 `uniq`，键全文的 SHA-256 存进 `uniq_hash`，唯一索引建在 `uniq_hash` 上，所以键再长也不会重复。没有这个字段（或值为 `None`）的 Item 各自存成一行。

唯一键应该是标量（字符串、数字）。不设唯一键时每个 Item 都是一条新记录。

---

## 6. 写自己的存储

`BufferedPipeline` 负责攒批、定时刷写、失败重试和统计，换一个数据库只需要给它一个存储。存储是任何有 `open()`、`write(documents)`、`close()` 三个同步方法的对象：

- `write(documents)` 整批写入，返回**放弃了几条**（正常是 `0`）；发不出去就抛异常，这一批会被留着下次再试。
- 可选的 `refuses(exc)`：判断 `write()` 抛出的异常是不是「数据库永远不肯收这一批、又不指明是哪条」。返回 `True` 时管道对半分开重试（见上一节 MongoDB 的做法）。

```python
# myproject/pipelines.py
import json
import sqlite3

from aiofox.libs.pipelines import BufferedPipeline


class SQLiteStore:
    def __init__(self, path):
        # 管道在工作线程里调用存储（同一时刻只有一个调用）；SQLite 默认只许创建它的线程使用
        self.connection = sqlite3.connect(path, check_same_thread=False)

    def open(self):
        with self.connection:
            self.connection.execute("CREATE TABLE IF NOT EXISTS items (id INTEGER PRIMARY KEY, data TEXT)")

    def write(self, documents):
        with self.connection:  # 一个事务：整批写入，或者都不写
            self.connection.executemany(
                "INSERT INTO items (data) VALUES (?)",
                [(json.dumps(document),) for document in documents])
        return 0

    def close(self):
        self.connection.close()


class SQLitePipeline(BufferedPipeline):
    name = "sqlite"  # 统计的前缀：sqlite_count、sqlite_flush_count、sqlite_error_count

    @classmethod
    def from_crawler(cls, crawler):
        return cls(SQLiteStore("items.db"), stats=crawler.stats)
```

```python
# settings.py
ITEM_PIPELINES = {"myproject.pipelines.SQLitePipeline": 300}
```

`BufferedPipeline` 的构造参数是 `(store, stats=None, batch_size=100, flush_interval=5.0)`；管道自己的设置（批大小、间隔、表名等）在 `from_crawler` 里从 `crawler.settings` 读。

---

## 7. 相关设置

### MongoDB

| 设置 | 默认值 | 说明 |
|---|---|---|
| `MONGO_URI` | `None` | 连接地址；与 `MONGO_DATABASE` 都设置后管道才启用 |
| `MONGO_DATABASE` | `None` | 数据库名 |
| `MONGO_COLLECTION` | `"%(spider)s"` | 集合名，可用 `%(spider)s` 代入爬虫名 |
| `MONGO_UNIQUE_KEY` | `None` | 唯一键所在的 Item 字段 |
| `MONGO_BATCH_SIZE` | `100` | 攒够多少个 Item 写一批 |
| `MONGO_FLUSH_INTERVAL` | `5` | 不满一批时每隔多少秒写一次，`0` 为不定时写 |

### MySQL

| 设置 | 默认值 | 说明 |
|---|---|---|
| `MYSQL_HOST` | `"127.0.0.1"` | 服务器地址 |
| `MYSQL_PORT` | `3306` | 端口 |
| `MYSQL_USER` | `None` | 用户名，不设则由驱动决定 |
| `MYSQL_PASSWORD` | `""` | 密码 |
| `MYSQL_DB` | `None` | 数据库名；设置后管道才启用 |
| `MYSQL_TABLE` | `"%(spider)s"` | 表名，不存在时自动建；字母、数字、下划线，最多 59 个字符 |
| `MYSQL_CHARSET` | `"utf8mb4"` | 连接与表的字符集 |
| `MYSQL_CONNECT_ARGS` | `{}` | 传给 `pymysql.connect()` 的其他参数，如 `{"unix_socket": "/tmp/mysql.sock"}` |
| `MYSQL_UNIQUE_KEY` | `None` | 唯一键所在的 Item 字段 |
| `MYSQL_BATCH_SIZE` | `100` | 攒够多少个 Item 写一批 |
| `MYSQL_FLUSH_INTERVAL` | `5` | 不满一批时每隔多少秒写一次，`0` 为不定时写 |

连接、读写各等待 5 秒，驱动报「连接已断开」时重连一次。MySQL 一侧在 MySQL 8.3 上验证过。

---

## 8. 测试

- `tests/test_db_pipelines.py`：不连真库，用替身集合 / 替身连接验证攒批、重试、对半分开、唯一键、断线重连和文档转换；没装驱动时其中两组自动跳过。
- `tests/test_integration_services.py`：对真实服务器写、读回，含 17 MB 的条目、唯一键覆盖、连接被服务器断开后的重连和两次真实抓取。只有设置了环境变量才会连：`TEST_MONGO_URI`，以及 `TEST_MYSQL_HOST`（可配 `TEST_MYSQL_PORT` / `TEST_MYSQL_USER` / `TEST_MYSQL_PASSWORD` / `TEST_MYSQL_DB`，默认 3306 / `root` / 空 / `aiofox`）。测试写的数据放在自己新建的库和表里，结束后删除。
