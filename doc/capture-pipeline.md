# 本地抓包配合图片管道：小程序接口的数据怎么拿

有些数据不在任何公开网页上，只在 App 或小程序里，接口还带客户端签名。这类站点用 HTTP 下载器或 Playwright 都抓不到。本文以美团小程序的「推荐菜」为例，说明一种可行的做法：**让真实客户端去请求，本地代理把返回的 JSON 记下来，再用 Aiofox 下载其中的图片**。

先把范围说清楚，免得误会：

| 环节 | 由谁完成 | 是否 Aiofox |
|---|---|---|
| 打开小程序、通过签名校验 | PC 版微信里的美团小程序 | 否 |
| 记下接口返回的 JSON | `mitmproxy` 的 `response` 钩子 | 否 |
| 合并分页、去重、导出 CSV | 一个普通 Python 脚本 | 否 |
| 下载全部菜品图片 | `Spider`、`Item` / `Field`、`ImagesPipeline`、`FeedExporter` 及内置下载中间件 | 是 |

也就是说，**菜品数据本身不是 Aiofox 抓的**。Aiofox 在这里只负责后半段：把一批图片地址下载到本地并整理成清单。

文中这套做法是半自动的：打开小程序、滑动列表这两步要人来做。让它全自动（由程序去操作微信窗口）在技术上行得通，但没有实现，见[第 7 节](#7-局限)。

> **关于代码：** [第 5 节](#5-aiofox-这一段用图片管道下载)的代码是 Aiofox 的用法，四个代码块合起来就是一个能运行的爬虫（`aiofox runspider`），文中对框架行为的描述都对照源码核实过。第 3、4 节的抓包与合并脚本**不在仓库里**：它们属于 `mitmproxy` 和普通 Python，不是 Aiofox 的一部分，文中只给出关键片段。

---

## 1. 为什么不能直接请求接口

小程序的推荐菜列表来自：

```text
GET https://apimeishi.meituan.com/meishi/weixinapp/v1/poi/recommendDishList/{poiId}?limit=25&offset=0
```

每页 25 条，返回结构很直接：

```json
{
  "code": 0,
  "data": {
    "title": "网友推荐(156)",
    "count": 156,
    "dishList": [
      {"id": 412373253, "name": "鱼泡鱼籽火锅", "price": 5800,
       "recommendCount": 30, "frontImgUrl": "https://…/xxx.jpg%40254w_190h…",
       "isPraised": false}
    ]
  }
}
```

`price` 的单位是分（`5800` 即 58 元），`offset` 每次加 25 翻页。

这个接口在网关层校验请求头里的 `mtgsig` 签名。实测三种请求都返回 `403 Forbidden`：

- 不带任何请求头的裸请求；
- 带小程序的 `Referer` 与 `User-Agent`；
- 把抓到的完整请求头（含登录态）原样重放，只去掉 `mtgsig`。

所以剩下两条路：自己复现签名算法，或者让真实客户端去算。本文用后者：签名由微信里的美团小程序正常产生，我们只在本机把它返回的数据记下来。

> 小程序的分享口令 `#小程序://美团/xxxx` 只有微信客户端能解析，在微信之外打不开；它指向的 `wxaurl.cn` 短链会跳到微信的「无法访问」提示页。

---

## 2. 整体流程

```text
 PC 微信里的美团小程序                本机                          Aiofox
 ───────────────────────       ──────────────────────        ─────────────────────
 请求 recommendDishList  ─────►  mitmproxy（127.0.0.1:8899）
 带着微信算出的 mtgsig            只解包美团 / 点评域名
                                 把 JSON 写进 events.jsonl
                                 每轮一个目录  session_时间戳/
                                       │
                                       ▼
                                 export_meituan_dishes.py
                                 合并 7 页、按菜品 id 去重
                                 写出 dishes.jsonl ─────────────►  meituan_dish_images.py
                                                                  读 dishes.jsonl，每道菜一个 Item
                                                                  ImagesPipeline 下载全部图片
                                                                  FeedExporter 导出 CSV
```

三段互相独立，中间靠文件衔接，任何一段都可以单独重跑。

---

## 3. 抓包这一段（不属于 Aiofox）

### 3.1 准备

`mitmproxy` 装在一个单独的虚拟环境里，不进项目的 `.venv`：

```shell
uv venv .mitm-venv --python 3.12
uv pip install --python .mitm-venv/Scripts/python.exe mitmproxy
```

HTTPS 的内容是加密的，要解包就得让系统信任 mitmproxy 的根证书：

```shell
certutil -user -addstore Root "%USERPROFILE%\.mitmproxy\mitmproxy-ca-cert.cer"
```

这条命令把证书装进**当前 Windows 用户**的「受信任的根证书颁发机构」。装了它，这个用户账户下任何程序发出的 HTTPS 流量都能被本机代理解开，所以它只应在抓包期间存在，用完删掉：

```shell
certutil -user -delstore Root mitmproxy
```

### 3.2 只解包目标域名

 mitmproxy 默认会拦截经过它的全部 HTTPS 流量，连同微信登录、其它网站的请求一起。用 `--allow-hosts` 限定范围，名单外的连接原样转发、不解包：

```text
--allow-hosts "^(.+\.)?(meituan|dianping|sankuai)\.com(:\d+)?$"
```

### 3.3 记录响应的 addon

addon 是 mitmproxy 在每个响应上回调的 Python 对象。下面这段只留下目标域名返回的 JSON，把正文存成文件，再往 `events.jsonl` 追加一行摘要：

```python
import json
import os
from pathlib import Path

from mitmproxy import http

# 启动器通过环境变量告诉它这一轮写到哪里（见 3.5）
OUT_DIR = Path(os.environ["MEITUAN_CAPTURE_DIR"])
RESP_DIR = OUT_DIR / "responses"
TARGET_SUFFIXES = ("meituan.com", "dianping.com", "sankuai.com")


class CaptureAddon:
    def __init__(self):
        RESP_DIR.mkdir(parents=True, exist_ok=True)
        self.seq = 0

    def response(self, flow: http.HTTPFlow) -> None:
        host = (flow.request.pretty_host or "").lower()
        if not any(host == s or host.endswith("." + s) for s in TARGET_SUFFIXES):
            return
        text = flow.response.get_text(strict=False) or ""
        if not text.lstrip().startswith(("{", "[")):
            return
        self.seq += 1
        resp_file = RESP_DIR / f"{self.seq:04d}.json"
        resp_file.write_text(text, encoding="utf-8")
        # events.jsonl 里只放请求行、请求头和这个文件名
        with (OUT_DIR / "events.jsonl").open("a", encoding="utf-8") as f:
            f.write(json.dumps({"seq": self.seq, "url": flow.request.pretty_url,
                                "resp_file": str(resp_file)}, ensure_ascii=False) + "\n")
```

### 3.4 系统代理要能恢复

PC 微信跟随 Windows 的系统代理。抓包时把它指向 `127.0.0.1:8899`，抓完必须改回去，否则关掉 mitmproxy 之后这台机器上所有程序都连不上网。代理设置在注册表里：

```text
HKEY_CURRENT_USER\Software\Microsoft\Windows\CurrentVersion\Internet Settings
    ProxyEnable   (DWORD)  0 或 1
    ProxyServer   (字符串) 127.0.0.1:8899
```

启动器要做三件事：改之前先把原值存进备份文件；监听结束时写回去，无论它是正常结束、超时还是被 Ctrl+C 打断；写回后调用 `InternetSetOptionW` 通知系统设置变了。`ProxyOverride` 里要写上本机地址（`localhost;127.*;<local>`），它们不走代理。

### 3.5 踩到的一个坑：每轮抓包要用自己的目录

addon 给文件编号是从 1 开始的。第二轮抓包如果写进第一轮的目录，`0012.json` 会直接盖掉上一轮的 `0012.json`。而 `events.jsonl` 是追加的，两轮的记录都在，于是第二轮的记录指向了正确的文件，第一轮的记录指向了被覆盖的文件。

这次就丢了门店信息（店名、人均、评分）：第一轮的第 12 号文件是 `/poi/base/` 的返回，第二轮的第 12 号是另一个接口。菜品数据没丢，因为第二轮把 7 页都重新抓到了。解决办法是每轮建一个 `session_时间戳/` 目录，环境变量 `MEITUAN_CAPTURE_DIR` 把它传给 addon。

---

## 4. 合并与导出（不属于 Aiofox）

`events.jsonl` 里同一个 `offset` 可能出现好几次（每次回到列表页都会重新请求 `offset=0`），所以要按菜品 `id` 去重，并按 `offset` 排序保持小程序里的顺序：

```python
pages = {}                      # offset -> {菜品 id: 菜品}
for event in events:
    if "recommendDishList" not in event["path"]:
        continue
    offset = int(query_of(event["url"])["offset"][0])
    data = json.load(open(event["resp_file"]))["data"]
    for dish in data["dishList"]:
        pages.setdefault(offset, {})[dish["id"]] = dish

dishes = []
for offset in sorted(pages):
    for dish in pages[offset].values():
        dishes.append({
            "rank": len(dishes) + 1,
            "dish_id": dish["id"],
            "name": dish["name"],
            "price": dish["price"] / 100,        # 分 -> 元
            "recommend_count": dish["recommendCount"],
            "picture": dish["frontImgUrl"],
        })
```

结果是一个 JSON Lines 文件，每行一道菜。它就是下一段的输入。

单道菜的详情页另有一个接口 `recommendDishDetail/{dishId}`，带多张图片。只有在小程序里点开过的菜才有这部分数据；没点开的只有列表页的一张封面。

---

## 5. Aiofox 这一段：用图片管道下载

从这里开始才是框架的内容。要做的事情是：读 `dishes.jsonl`，每道菜产出一条 Item，由管道把图片下载到本地，最后导出一份带本地路径的 CSV。

### 5.1 Item

`Item` 只接受声明过的字段。`ImagesPipeline` 从一个字段里读图片地址，下载完把记录写进另一个字段，这两个字段都要事先声明（默认名是 `image_urls` 和 `images`）：

```python
from aiofox.item import Field, Item


class DishImageItem(Item):
    rank = Field(py_type=int)               # 列表里的顺序
    name = Field(py_type=str, required=True)
    price = Field(py_type=float)
    recommend_count = Field(py_type=int)
    dish_id = Field(py_type=int)
    image_urls = Field(py_type=list, default=list)   # IMAGES_URLS_FIELD
    images = Field(py_type=list, default=list)       # IMAGES_RESULT_FIELD
```

### 5.2 缩略图地址换成原图地址

小程序给的封面地址带一个尺寸后缀，`@` 被写成了 `%40`：

```text
https://p0.meituan.net/dishpic/52db0d83….jpg%40254w_190h_0e_1l%7Cwatermark%3D0
                                              └────── 254×190 的缩略图 ──────┘
```

去掉 `@` 之后的部分就是原图。实测同一张图：带后缀 15939 字节、254×185；不带后缀 78844 字节、700×510。

```python
from urllib.parse import unquote


def original_picture(url: str) -> str:
    path, _, query = unquote(url).partition("?")
    return path.partition("@")[0] + (f"?{query}" if query else "")
```

这里要先 `unquote`：按字面的 `@` 去切是切不到 `%40` 的。

### 5.3 Spider

```python
import json
from pathlib import Path

from aiofox.spider import Spider

# 图床要求请求带 Referer；这两个头由 DEFAULT_HEADERS 中间件补到每个缺它们的请求上
BROWSER_HEADERS = {
    "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
                  "(KHTML, like Gecko) Chrome/143.0.0.0 Safari/537.36",
    "Referer": "https://servicewechat.com/",
}


def load_dishes(path: Path) -> list[dict]:
    """The dishes export_meituan_dishes.py wrote, one dict per line."""
    if not path.exists():
        raise ValueError(f"{path} not found")
    lines = path.read_text(encoding="utf-8").splitlines()
    return [json.loads(line) for line in lines if line.strip()]


class MeituanDishImagesSpider(Spider):
    name = "meituan_dish_images"
    custom_settings = {
        "ITEM_PIPELINES": {f"{__name__}.NamedImagesPipeline": 1},
        "IMAGES_STORE": "meituan_dishes/images",
        "DEFAULT_HEADERS": BROWSER_HEADERS,
        "CONCURRENT_REQUESTS": 4,
        "DOWNLOAD_DELAY": 0.5,
    }

    def __init__(self, dishes_file="meituan_dishes/dishes.jsonl", **kwargs):
        self.dishes_file = Path(dishes_file)
        # 爬虫没有 start_urls 不肯启动（FAQ 的 Q3）。
        # 这里不需要抓任何页面：拿第一张图片的地址当起点，parse() 不读它的内容
        dishes = load_dishes(self.dishes_file)
        first = next(d["picture"] for d in dishes if d.get("picture"))
        super().__init__(start_urls=[original_picture(first)], **kwargs)

    async def parse(self, response):
        for dish in load_dishes(self.dishes_file):
            pictures = []
            for url in [dish.get("picture"), *dish.get("pictures", [])]:
                if url:
                    url = original_picture(url)
                    if url not in pictures:
                        pictures.append(url)
            if pictures:
                yield DishImageItem(rank=dish["rank"], name=dish["name"], price=dish["price"],
                                    recommend_count=dish["recommend_count"],
                                    dish_id=dish["dish_id"], image_urls=pictures)
```

`parse()` 不看 `response`，它只是一个触发点：引擎请求完起始地址后调用它，它从磁盘读数据并产出 Item。没有图片的菜不产出 Item，所以不会去下载空地址。

`DEFAULT_HEADERS` 只补请求里没有的头，已有的不覆盖。所以它对起始地址和管道发出的图片请求都生效，不需要在每个 `Request` 上重复写。

### 5.4 管道：改掉默认的文件名

`ImagesPipeline` 默认把图片存成 `<IMAGES_STORE>/ab/cd/<内容 SHA-1>.jpg`。这样同内容的图片只存一份，但文件名看不出是哪道菜。它留了几个钩子，重写 `file_path()` 就能改成「序号_菜名」：

```python
from pathlib import Path

from aiofox.http import Request
from aiofox.libs.pipelines import ImagesPipeline


class NamedImagesPipeline(ImagesPipeline):

    def get_media_requests(self, item, spider):
        # 每张图片一个请求，记下它是这道菜的第几张
        for position, url in enumerate(item.get(self.urls_field) or (), start=1):
            yield Request(url, meta={"picture_position": position})

    def file_path(self, request, response=None, item=None):
        # 先让基类算出扩展名（取自响应的 Content-Type，说不清时取自地址）
        hashed = super().file_path(request, response=response, item=item)
        if item is None or not item.get("name"):
            return hashed
        name = "".join(c if c.isalnum() else "_" for c in item["name"]).strip("_")
        position = request.meta.get("picture_position", 1)
        suffix = "" if position == 1 else f"_{position}"
        return f"{item['rank']:03d}_{name}{suffix}{Path(hashed).suffix}"
```

两点说明：

- **扩展名要用基类算出来的那个。** 这些地址都以 `.jpg` 结尾，但实际下载到一张 PNG。自己从地址里取扩展名会存错。
- **位置要放在请求的 `meta` 里，不能靠 `item` 推算。** `file_path()` 是每张图片调用一次，拿不到「这是这道菜的第几张」。而 `item` 也不能用来记状态：一个地址被多道菜引用时，管道只下载一次，钩子看到的是第一道菜的 Item。所以把位置写进每个请求自己的 `meta`。

小炒黄牛肉有 3 张图，存下来是 `007_小炒黄牛肉.jpg`、`007_小炒黄牛肉_2.jpg`、`007_小炒黄牛肉_3.jpg`。

### 5.5 运行

```shell
aiofox runspider meituan_dish_images.py -o meituan_dishes/dishes_with_images.csv -t csv -L INFO
```

`Item` 的 `images` 字段里是每张图片的记录：

```json
[{"url": "https://p0.meituan.net/dishpic/52db0d83b75f33ae6a8c23e339c6a398111075.jpg",
  "path": "002_杂胡椒炒肥肠.jpg",
  "checksum": "c1d94b2ab9de7f095e9988ac53251870dbb360b1",
  "status": "downloaded"}]
```

### 5.6 实际用到的框架能力

| 能力 | 在这里起的作用 |
|---|---|
| `Spider` + `custom_settings` | 管道、存储目录、并发和间隔都写在爬虫类里，单文件就能运行 |
| `Item` / `Field` | 声明字段和类型；`py_type` 在赋错类型时直接报错 |
| `ImagesPipeline` | 读 `image_urls`、逐张下载、按文件头校验是不是图片、写盘、把记录写回 `images` |
| 管道钩子 `get_media_requests` / `file_path` | 给每个请求带位置信息；把文件名改成看得懂的名字 |
| `engine.download()` | 管道的下载走引擎，不绕过框架 |
| `RetryMiddleware` | 图片请求失败时按指数退避重试（默认开启） |
| `DefaultHeadersMiddleware` | 给缺少 `Referer` / `User-Agent` 的请求补上，图床要求带这个头 |
| 按域名分 Slot | 四个图床（`img.meituan.net`、`p0.meituan.net`、`p1.meituan.net`、`qcloud.dpfile.com`）各自限速，互不阻塞 |
| `FeedExporter`（`-o` / `-t`） | 把带着下载记录的 Item 导出成 CSV |
| 统计（`image_downloaded_count` 等） | 抓完从日志直接看到下载了多少张、有没有失败 |

「走引擎」是这里用框架而不是自己写一个 `httpx.get` 循环的主要理由：重试、请求头、按域名限速、统计都不用自己写，而且对图片请求和对页面请求是同一套机制。这一批 142 张图片全部成功，日志里的统计是：

```text
'downloader/response_status_count/200': 142,
'image_count': 142,
'image_downloaded_count': 141,
'image_uptodate_count': 1,
```

`uptodate` 那一张是起始地址本身：它作为起始页请求过一次，随后又作为第一道菜的图片被管道请求，管道发现同一地址已经存过，就没有再写一次。

管道的去重是按内容算的。换成原图地址后有 2 张图内容完全相同，于是 144 个地址存成了 142 个文件。

---

## 6. 一次完整运行的结果

| | 数量 |
|---|---|
| 推荐菜 | 156（接口返回的 `count` 也是 156） |
| 有价格 | 152 |
| 有图片的菜 | 140 |
| 没有图片的菜 | 16（商家没有上传，接口返回的 `frontImgUrl` 为空） |
| 图片文件 | 141，共 28.4 MB |
| 整个过程发出的请求 | 抓包阶段不计；Aiofox 阶段 142 次，全部 200 |

图片大多是原图，宽度在 600 到 2048 像素之间。有 6 张仍是缩略图尺寸（143–254 像素宽），它们在另一个图床 `qcloud.dpfile.com` 上，那个地址只提供这一种尺寸，加尺寸参数也不变。

---

## 7. 局限

- **它是半自动的。** 打开小程序、把列表滑到底是人做的。全自动需要用界面自动化去操作微信窗口（`uiautomation`、`pywinauto`）或驱动安卓模拟器，让程序代替人去点击和滑动，代理照旧收数据。这条路没有实现；实现后也有代价：微信窗口必须在前台可见、PC 微信改版会让脚本失效、短时间内连续抓很多家店可能触发风控。
- **每次抓取都需要有人在微信里操作**，所以它适合偶尔跑几十家店，不适合定期抓几百家。
- **不做的事情**：自己计算 `mtgsig`、伪造设备指纹、识别验证码。这些要么一更新就失效，要么会给实际使用的账号带来风险。
- **抓包文件里有登录凭证。** `events.jsonl` 的请求头里有账号的 token、openid 和 `mtgsig`。这些文件不要提交进仓库，不需要时删掉。
- **根证书只应在抓包期间存在**，见[3.1](#31-准备)。
- **不适用于站点按 IP 拒绝请求的情况。** 那种情况用代理池和反爬检测，见[代理池与反爬检测](./anti-block.md)。

---

## 8. 相关文档

| 文档 | 内容 |
|---|---|
| [文件与图片管道](./pipelines.md) | `ImagesPipeline` 的全部钩子、缩略图、尺寸过滤、`engine.download()` |
| [内置中间件与缓存](./middlewares.md) | `RetryMiddleware`、`DefaultHeadersMiddleware` 等内置中间件的设置 |
| [代理池与反爬检测](./anti-block.md) | 站点按 IP 或请求特征拒绝请求时：换代理、认出被拒的响应并换一种方式重新请求 |
| [实战场景示例手册](./examples.md) | §12 文件与图片管道的入门写法 |
