BOT_NAME = "aiofox"

# Concurrency settings
CONCURRENT_REQUESTS = 16
CONCURRENT_REQUESTS_PER_DOMAIN = 8
CONCURRENT_REQUESTS_PER_IP = 0
CONCURRENT_ITEMS = 16

# Adaptive concurrency settings
ADAPTIVE_CONCURRENCY_ENABLED = False
ADAPTIVE_CONCURRENCY_TARGET_RESPONSE_TIME = 1.0  # seconds
ADAPTIVE_CONCURRENCY_MIN_REQUESTS = 8
ADAPTIVE_CONCURRENCY_MAX_REQUESTS = 32
ADAPTIVE_CONCURRENCY_WINDOW_SIZE = 20
ADAPTIVE_CONCURRENCY_ADJUSTMENT_INTERVAL = 10  # seconds

# Download settings
DOWNLOAD_DELAY = 0
DOWNLOAD_TIMEOUT = 20
RANDOMIZE_DOWNLOAD_DELAY = True

# Retry settings
RETRY_ENABLED = True
RETRY_TIMES = 2  # maximum number of retries per request
RETRY_HTTP_CODES = [408, 429, 500, 502, 503, 504, 522, 524]
RETRY_PRIORITY_ADJUST = -1
RETRY_BACKOFF_BASE = 1.0  # seconds to wait before the first retry; 0 disables the backoff
RETRY_BACKOFF_MAX = 30.0  # upper bound of the exponential backoff
RETRY_MAX_AFTER = 60.0  # a Retry-After above this many seconds is not honored

# Duplicate filter settings
DUPEFILTER_CLASS = 'aiofox.dupefilters.MemoryDupeFilter'  # None disables duplicate filtering
DUPEFILTER_DEBUG = False
DUPEFILTER_LOGCOUNT = 60  # duplicates logged per crawl when DUPEFILTER_DEBUG is False
DUPEFILTER_KEY = '%(spider)s:dupefilter'  # Redis key of aiofox.dupefilters.RedisDupeFilter
DUPEFILTER_TIMEOUT = None  # seconds a fingerprint survives in RedisDupeFilter; None never expires

# Playwright (browser) settings; only used by requests with meta["playwright"] = True
PLAYWRIGHT_HANDLER = "aiofox.core.downloader.handlers.playwright.PlaywrightDownloadHandler"
PLAYWRIGHT_BROWSER_TYPE = "chromium"
PLAYWRIGHT_HEADLESS = True
PLAYWRIGHT_LAUNCH_ARGS = []
PLAYWRIGHT_MAX_PAGES = 4  # browser pages in flight, across every domain
PLAYWRIGHT_MAX_CONTEXTS = 8  # browser contexts kept alive by the pool
PLAYWRIGHT_CONTEXT_MAX_USES = 50  # recycle a pooled context after this many pages
PLAYWRIGHT_CONTEXT_IDLE_TIMEOUT = 60  # seconds before an unused pooled context is recycled
PLAYWRIGHT_PAGE_TIMEOUT = 30  # seconds to wait for a page to load
PLAYWRIGHT_WAIT_UNTIL = "load"  # goto() stop condition: load / domcontentloaded / networkidle / commit
PLAYWRIGHT_BLOCK_RESOURCES = ["image", "media", "font"]  # resource types blocked in browser mode
PLAYWRIGHT_MAX_RESTARTS = 1  # browser relaunches after a crash, per request

# Memory optimization settings
GC_ENABLED = True
GC_FREQUENCY = 10  # Run garbage collection every 10 heartbeats

# Task beat settings
TASK_BEAT_ACTIVE_SLEEP = 0.2  # Sleep when active (seconds)
TASK_BEAT_IDLE_SLEEP = 1.0    # Sleep when idle (seconds)
TASK_BEAT_BATCH_SIZE = 100    # Max requests per batch

# Handler and scheduler settings
# DOWNLOAD_HANDLER = "aiofox.core.downloader.handlers.aiohttp.AioHttpDownloadHandler"
DOWNLOAD_HANDLER = "aiofox.core.downloader.handlers.httpx.HttpxDownloadHandler"
# DOWNLOAD_HANDLER = "aiofox.core.downloader.handlers.requests.RequestsDownloadHandler"
# SCHEDULER = "aiofox.core.scheduler.redis.RedisScheduler"
SCHEDULER = "aiofox.core.scheduler.memory.MemoryScheduler"
REQUESTS_SESSION_STATS = False

SPIDER_IDLE = False

# LOG CONFIG
LOG_LEVEL = "DEBUG"
LOG_ICON = True
LOG_FILE = False
LOG_FILENAME = f"{BOT_NAME}.log"
LOG_ENCODING = "utf-8"
LOG_ROTATION = "1 week"
LOG_RETENTION = "30 days"

DI_CONFIG = {
    "scheduler": f"{SCHEDULER}",
    "log_formatter": "aiofox.logformatter.LogFormatter",
    "extension": "aiofox.middleware.ExtensionManager",

}
DI_CONFIG_CLS = {
    "request": "aiofox.http.Request",
    "response": "aiofox.http.TextResponse",
    "form_request": "aiofox.http.FormRequest",
    "json_request": "aiofox.http.JsonRequest",
    "logger": "aiofox.utils.log.logger",
    "log": "aiofox.utils.log",
    "exceptions": "aiofox.exceptions",
    "tools": "aiofox.utils.tools",
    'downloader_middleware': 'aiofox.middleware.DownloaderMiddlewareManager',
    "item_processor": "aiofox.middleware.ItemPipelineManager",
}
DI_CREATE_CLS = {
    'crawler': 'aiofox.crawler.Crawler',
    'crawler_process': 'aiofox.crawler.CrawlerProcess',
    'engine': 'aiofox.core.engine.ExecutionEngine',
    'spider': 'aiofox.spider.Spider',
    'downloader_handler': f'{DOWNLOAD_HANDLER}',
    'stats': 'aiofox.libs.statscollectors.MemoryStatsCollector',
    'scraper': 'aiofox.core.scraper.Scraper',
    "downloader": "aiofox.core.downloader.Downloader",
}

# message config
# RABBITMQ_TCP = {
#     "host": "172.16.8.147",
#     # "port": 5672,
#     # "username": "admin",
#     # "password": "admin",
#     # "key": "message:queue",
#     # "max_priority": 100
# }
QUEUE_KEY = '%(spider)s:requests'
REDIS_WORKER_TTL = 30  # seconds without a heartbeat before a RedisScheduler worker counts as dead
REDIS_INFLIGHT_TIMEOUT = 600  # seconds a live worker may keep a request in flight before it is given back; 0 disables

# Crawl state of the in-memory scheduler (see doc/persistence.md)
JOBDIR = None  # directory the crawl state is written to; set it to resume an interrupted crawl
JOBDIR_SAVE_INTERVAL = 30  # seconds between two state snapshots

# Shutdown
SHUTDOWN_TIMEOUT = 10  # seconds open spiders get to close on SIGINT / SIGTERM before they are cancelled

# REDIS_TCP = {
#     "host": "172.16.7.172",
#     "port": 6379,
#     "password": "123456",
#     "db": 15
# }
# REDIS_URI = "redis://:123456@172.16.7.172:6379/1"


EXTENSIONS_BASE = {
    'aiofox.libs.extensions.corestats.CoreStats': 0,
    'aiofox.libs.extensions.logstats.LogStats': 0,
    'aiofox.libs.extensions.feedexport.FeedExporter': 500,

}

DOWNLOADER_MIDDLEWARES_BASE = {
    # Engine side
    'aiofox.middleware.adaptive_concurrency.AdaptiveConcurrencyMiddleware': 500,
    'aiofox.libs.downloadermiddlewares.retry.RetryMiddleware': 550,
    'aiofox.libs.downloadermiddlewares.stats.DownloaderStats': 850,
    # Downloader side
}
DOWNLOADER_STATS = True

# Feed export settings
FEED_ENABLED = True
FEEDS = {}

LOGSTATS_INTERVAL = 60.0
STATS_CLASS = 'aiofox.libs.statscollectors.MemoryStatsCollector'
STATS_DUMP = True
SCRAPER_SLOT_MAX_ACTIVE_SIZE = 5000000

TLS_CIPHERS = False

