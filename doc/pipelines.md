# 文件与图片管道

`FilesPipeline` 下载 Item 里列出的文件并保存到本地，`ImagesPipeline` 在此基础上只接收图片，并可生成缩略图、过滤小图。两者都需要在 `ITEM_PIPELINES` 里显式注册：

```python
# settings.py
ITEM_PIPELINES = {
    "aiofox.libs.pipelines.FilesPipeline": 1,
    "aiofox.libs.pipelines.ImagesPipeline": 2,
}
FILES_STORE = "files"      # 不设置则 FilesPipeline 不启用
IMAGES_STORE = "images"
```

---

## 1. 用法

在 Item 类里声明「待下载 URL」和「结果」两个字段（`Item` 只接受声明过的字段，结果字段必须事先声明）：

```python
from aiofox.item import Field, Item


class PaperItem(Item):
    title = Field(py_type=str, required=True)
    file_urls = Field(py_type=list, default=list)   # FILES_URLS_FIELD
    files = Field(py_type=list, default=list)       # FILES_RESULT_FIELD


class ArticleItem(Item):
    title = Field(py_type=str, required=True)
    image_urls = Field(py_type=list, default=list)  # IMAGES_URLS_FIELD
    images = Field(py_type=list, default=list)      # IMAGES_RESULT_FIELD
```

爬虫照常产出 Item：

```python
yield PaperItem(title="Aiofox", file_urls=["https://example.com/aiofox.pdf"])
```

管道下载完成后，把每个文件的记录写进结果字段：

```python
{
    "url": "https://example.com/aiofox.pdf",
    "path": "9b/2f/9b2f6a…e10.pdf",   # 相对于 FILES_STORE
    "checksum": "9b2f6a…e10",         # 文件内容的 SHA-1
    "status": "downloaded",           # 或 "uptodate"：文件已经存在
}
```

下载经由引擎（`engine.download`），**下载器中间件全部生效**：重试、`DEFAULT_HEADERS`、Cookie、HTTP 缓存都照常工作，每个文件请求也计入 `downloader/*` 统计。爬虫要等 Item 的文件全部处理完才算空闲，文件没下完抓取不会结束。

---

## 2. 存储方式

每个文件保存为 `<STORE>/<哈希前两位>/<次两位>/<完整哈希>.<扩展名>`：

- **文件名是内容的 SHA-1**：两个 URL 内容相同只存一份；同一文件再次出现时不再写盘，记录状态为 `uptodate`。
- **扩展名**取自响应的 `Content-Type`；类型是 `application/octet-stream` 这类说明不了问题的，或没有类型时，取自 URL 路径。图片两者都没有时按 `.jpg` 保存。
- **一个 URL 一次抓取里只下载一次**：多个 Item 引用同一个 URL 时共用一次下载，后来的 Item 直接得到 `uptodate`。Item 内部重复列出的 URL 也只算一个。
- 写盘先写临时文件再原子改名，中途中断不会在内容哈希的名字下留下半截文件。

一个文件下载失败只影响它自己：记一条警告日志、计入统计，Item 带着其余文件照常往下走。

---

## 3. 图片管道

`ImagesPipeline` 按文件头（魔数）校验是不是图片（JPEG / PNG / GIF / BMP / WebP），不是图片的响应被拒绝并计入 `image_error_count`。

安装 Pillow 后（`pip install "aiofox[images]"`）多两个能力：

```python
IMAGES_THUMBS = {"small": (50, 50), "big": (270, 270)}   # 每张图生成这些尺寸的缩略图
IMAGES_MIN_WIDTH = 200                                    # 小于这个尺寸的图片不保存
IMAGES_MIN_HEIGHT = 150
```

- 缩略图保存为 `<IMAGES_STORE>/thumbs/<名称>/<哈希分目录>/<哈希>.jpg`，记录里多一个字段：`"thumbnails": {"small": "thumbs/small/…jpg", "big": "…jpg"}`。缩略图只缩小不放大，带透明通道的图铺在白底上。
- 尺寸过滤需要 Pillow 能读出图片；读不出的文件视为无效图片。

没装 Pillow 时只做魔数校验，`IMAGES_THUMBS` 与尺寸设置不起作用。

---

## 4. 定制

管道的这几个方法可以覆盖：

| 方法 | 作用 |
|---|---|
| `get_media_requests(item, spider)` | 为 Item 生成下载请求（默认每个 URL 一个 `Request`）；需要带 Referer、Cookie 时在这里构造 |
| `media_content(request, response, item=None)` | 返回要保存的字节；抛出 `FileException` 拒绝这个文件 |
| `file_path(request, response, item=None)` | 返回相对存储目录的保存路径 |
| `media_downloaded(result, request, response, item=None)` | 文件保存后调整记录（加缩略图等） |
| `item_completed(results, item, spider)` | 把结果写进 Item；`results` 是 `(记录, True)` 与 `(异常, False)` 的列表，顺序与请求一致 |

```python
from aiofox.libs.pipelines import FilesPipeline


class BySitePipeline(FilesPipeline):
    def file_path(self, request, response=None, item=None):
        host = request.url.split("/")[2]
        return f"{host}/{super().file_path(request, response=response, item=item)}"
```

注意：一个 URL 的下载被所有引用它的 Item 共用，所以带 `item` 参数的钩子看到的是**第一个**请求这个 URL 的 Item。

---

## 5. 相关设置

| 设置 | 默认值 | 说明 |
|---|---|---|
| `FILES_STORE` | `None` | 文件保存目录，设置后 `FilesPipeline` 才启用 |
| `FILES_URLS_FIELD` | `file_urls` | 列出待下载 URL 的 Item 字段 |
| `FILES_RESULT_FIELD` | `files` | 接收下载记录的 Item 字段 |
| `IMAGES_STORE` | `None` | 图片保存目录 |
| `IMAGES_URLS_FIELD` | `image_urls` | 列出待下载图片 URL 的 Item 字段 |
| `IMAGES_RESULT_FIELD` | `images` | 接收图片记录的 Item 字段 |
| `IMAGES_THUMBS` | `{}` | 缩略图：`{名称: (宽, 高)}`，需要 Pillow |
| `IMAGES_MIN_WIDTH` / `IMAGES_MIN_HEIGHT` | `0` | 小于此尺寸的图片不保存，需要 Pillow |
| `CONCURRENT_MEDIA_REQUESTS` | `16` | 同时进行的文件下载数（跨所有 Item） |

统计：`file_count` / `file_downloaded_count` / `file_uptodate_count` / `file_error_count` / `file_dupe_count`，图片管道把前缀换成 `image_`。

---

## 6. `engine.download()`

管道背后的接口也可以直接用：在回调或管道里 `await spider.crawler.engine.download(request, spider)` 拿到响应。

- 请求**不经过调度器**：不过滤重复、不入队、不产生 `response_received_count`（没有回调处理它）；下载器中间件与 `downloader/*` 统计照常；
- 成功返回响应；下载失败（含重试耗尽）把异常抛给调用方，不会进入 `errback`；
- 在途的下载计入爬虫的忙碌状态，抓取不会在它完成前结束。

```python
async def parse(self, response):
    detail = await self.crawler.engine.download(
        response.follow("/api/detail", callback=None), self)
    yield {"page": response.url, "detail": detail.text}
```
