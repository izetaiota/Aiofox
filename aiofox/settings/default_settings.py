from __future__ import annotations

from typing import Any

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

# AutoThrottle (aiofox.libs.downloadermiddlewares.autothrottle): the pause between two requests
# of a domain follows the latency of its responses
AUTOTHROTTLE_ENABLED = False
AUTOTHROTTLE_TARGET_CONCURRENCY = 8  # requests to keep in flight per domain when the latency is at the target
AUTOTHROTTLE_TARGET_LATENCY = 1.0  # seconds; a slower site is asked for less, in proportion
AUTOTHROTTLE_MIN_DELAY = 0.0  # seconds; DOWNLOAD_DELAY is a floor of the delay as well
AUTOTHROTTLE_MAX_DELAY = 60.0  # seconds
AUTOTHROTTLE_WINDOW_SIZE = 20  # responses between two adjustments
AUTOTHROTTLE_PENALTY = 2.0  # the delay is multiplied by this on a request the site refused or failed to answer
AUTOTHROTTLE_PENALTY_STATUS_CODES: list[int] = [429, 500, 502, 503, 504]
AUTOTHROTTLE_DEBUG = False  # log every adjustment at INFO

# Download settings
DOWNLOAD_DELAY = 0
DOWNLOAD_TIMEOUT = 20
RANDOMIZE_DOWNLOAD_DELAY = True
DOWNLOAD_KEEP_ALIVE = True  # the HTTP handlers keep their connections open between requests
DOWNLOAD_TLS_VERIFY = True  # verify TLS certificates; False for the ones that cannot be verified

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
PLAYWRIGHT_LAUNCH_ARGS: list[str] = []
PLAYWRIGHT_MAX_PAGES = 4  # browser pages in flight, across every domain
PLAYWRIGHT_MAX_CONTEXTS = 8  # browser contexts kept alive by the pool
PLAYWRIGHT_CONTEXT_MAX_USES = 50  # recycle a pooled context after this many pages
PLAYWRIGHT_CONTEXT_IDLE_TIMEOUT = 60  # seconds before an unused pooled context is recycled
PLAYWRIGHT_PAGE_TIMEOUT = 30  # seconds to wait for a page to load
PLAYWRIGHT_WAIT_UNTIL = "load"  # goto() stop condition: load / domcontentloaded / networkidle / commit
PLAYWRIGHT_BLOCK_RESOURCES = ["image", "media", "font"]  # resource types blocked in browser mode
PLAYWRIGHT_MAX_RESTARTS = 1  # browser relaunches after a crash, per request
# Browser fingerprint: the arguments of every Browser.new_context() call. An
# empty / None value leaves Playwright's own default (1280x720 viewport).
PLAYWRIGHT_USER_AGENT = None
PLAYWRIGHT_VIEWPORT: dict[str, int] = {}  # {"width": 1280, "height": 720}
PLAYWRIGHT_LOCALE = None  # e.g. "en-US"
PLAYWRIGHT_TIMEZONE_ID = None  # e.g. "Asia/Shanghai"
PLAYWRIGHT_EXTRA_CONTEXT_ARGS: dict[str, Any] = {}  # any other new_context() argument, e.g. {"device_scale_factor": 2}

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
# Shards (aiofox.core.scheduler.redis.ShardedRedisScheduler, see doc/distributed.md): a crawl split
# in SHARD_COUNT queues, each served by one node, the one given its number in SHARD_ID
SHARD_COUNT = 1
SHARD_ID = None  # the shard this node serves; it has to be set when SHARD_COUNT is above 1
SHARD_BY = 'domain'  # what decides the shard of a request: 'domain' (its host) or 'request' (its fingerprint)
# What a node says of itself in Redis for `aiofox nodes` (aiofox.libs.extensions.nodestatus)
NODE_STATUS_ENABLED = False
NODE_STATUS_INTERVAL = 5  # seconds between two reports of a running node
NODE_STATUS_TTL = 3600  # seconds a finished node stays listed
NODE_STATUS_KEY = '%(spider)s:nodes:'  # the key of a node is this and the node's id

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


# What a crawl reports of itself for the Web UI (aiofox.libs.webui.reporter, see doc/webui.md):
# with a directory here, a crawl writes its progress to one directory of its own in it
WEB_REPORT_DIR = None
WEB_REPORT_ID = None  # the directory to write to; None: a new one, named after the crawl
WEB_REPORT_INTERVAL = 1.0  # seconds between two snapshots of the crawl
WEB_REPORT_LOG = True  # also write the log to log.txt in the crawl's directory
WEB_REPORT_ITEMS = 200  # latest items kept in items.jsonl

# The Web UI (aiofox web, see doc/webui.md); only that command reads these
WEB_HOST = '127.0.0.1'  # an address other machines can reach needs a WEB_PASSWORD of your own
WEB_PORT = 8090  # 0: one the system picks
WEB_USERNAME = 'aiofox'  # the account of the Web UI
WEB_PASSWORD = 'aiofox'  # its password; empty: no login, which is allowed on this machine alone
WEB_OPEN_BROWSER = True  # open the UI in a browser when it starts
WEB_JOBS_DIR = '.aiofox/jobs'  # one directory per job; relative to the project directory
WEB_KEEP_JOBS = 100  # ended jobs kept when the UI starts
WEB_STOP_TIMEOUT = 10  # seconds a stopped crawl gets to end on its own before it is interrupted

EXTENSIONS_BASE = {
    'aiofox.libs.extensions.corestats.CoreStats': 0,
    'aiofox.libs.extensions.logstats.LogStats': 0,
    'aiofox.libs.extensions.nodestatus.NodeStatus': 0,
    'aiofox.libs.metrics.prometheus.PrometheusExporter': 0,
    'aiofox.libs.webui.reporter.WebReporter': 0,
    'aiofox.libs.extensions.feedexport.FeedExporter': 500,

}

DOWNLOADER_MIDDLEWARES_BASE = {
    # Engine side
    'aiofox.middleware.adaptive_concurrency.AdaptiveConcurrencyMiddleware': 500,
    'aiofox.libs.downloadermiddlewares.httperror.HttpErrorMiddleware': 50,
    'aiofox.libs.downloadermiddlewares.useragent.UserAgentMiddleware': 400,
    'aiofox.libs.downloadermiddlewares.defaultheaders.DefaultHeadersMiddleware': 550,
    'aiofox.libs.downloadermiddlewares.retry.RetryMiddleware': 550,
    'aiofox.libs.downloadermiddlewares.redirect.RedirectMiddleware': 600,
    'aiofox.libs.downloadermiddlewares.cookies.CookiesMiddleware': 700,
    'aiofox.libs.httpcache.HttpCacheMiddleware': 750,
    'aiofox.libs.downloadermiddlewares.proxypool.ProxyPoolMiddleware': 760,
    'aiofox.libs.downloadermiddlewares.hybridrouting.HybridRoutingMiddleware': 800,
    # between those two: a request the ban detection sends another way is a refusal and costs
    # a pause, while the browser routing hands requests back for a reason of its own
    'aiofox.libs.downloadermiddlewares.autothrottle.AutoThrottleMiddleware': 805,
    'aiofox.libs.downloadermiddlewares.bandetect.BanDetectionMiddleware': 810,
    'aiofox.libs.metrics.middleware.MetricsMiddleware': 845,
    'aiofox.libs.downloadermiddlewares.stats.DownloaderStats': 850,
    'aiofox.libs.downloadermiddlewares.debug.VerboseLoggingMiddleware': 900,
    'aiofox.libs.downloadermiddlewares.snapshot.SnapshotMiddleware': 950,
    # Downloader side
}
DOWNLOADER_STATS = True

# Built-in downloader middlewares. All but the metrics one are opt-in: each
# one stays out of the way until its setting turns it on (see doc/middlewares.md).
DEFAULT_HEADERS: dict[str, Any] = {}  # headers added to the requests that lack them; a list value rotates per domain
USER_AGENT = None  # str: everywhere; list: one picked per domain; callable(request, spider)
REDIRECT_ENABLED = False  # follow redirects in the engine, so every response meets the middlewares
REDIRECT_MAX_TIMES = 20
REDIRECT_STATUSES = [301, 302, 303, 307, 308]
COOKIES_ENABLED = False  # remember the cookies sites set and send them back
COOKIES_DEBUG = False
HTTPERROR_ENABLED = False  # drop the responses whose status code is not allowed
HTTPERROR_ALLOWED_CODES: list[int] = []
HTTPCACHE_ENABLED = False  # serve repeated requests from disk (see doc/middlewares.md)
HTTPCACHE_DIR = 'httpcache'  # relative to the working directory
HTTPCACHE_EXPIRATION_SECS = 0  # download again a cached response older than this; 0 never expires
HTTPCACHE_IGNORE_HTTP_CODES = [429, 500, 502, 503, 504]  # responses with these statuses are not stored
HTTPCACHE_IGNORE_SCHEMES = ['file']  # requests with these URL schemes are not cached
HTTPCACHE_POLICY = 'aiofox.libs.httpcache.DummyPolicy'
HTTPCACHE_STORAGE = 'aiofox.libs.httpcache.FileSystemCacheStorage'  # or RedisCacheStorage, which needs REDIS_URI / REDIS_TCP
HTTPCACHE_KEY = '%(spider)s:httpcache'  # prefix of the keys of the cache kept in Redis
AUTO_BROWSER_ENABLED = False  # send to the browser the responses that need JavaScript
AUTO_BROWSER_URL_PATTERNS: list[str] = []  # regular expressions
AUTO_BROWSER_STATUS_CODES: list[int] = []
AUTO_BROWSER_MISSING_SELECTORS: list[str] = []  # CSS selectors: routed when none of them is in the response

# Debugging downloader middlewares (see doc/debugging.md)
VERBOSE_LOGGING = False  # log the headers and the body (truncated) of every request and response, at DEBUG level
VERBOSE_LOGGING_MAX_BODY = 2048  # characters of each body that are logged
SNAPSHOT_DIR = None  # directory every response is saved to, one pickle per request (aiofox shell --snapshot)

# FilesPipeline / ImagesPipeline (aiofox.libs.pipelines), registered in ITEM_PIPELINES (see doc/pipelines.md)
FILES_STORE = None  # directory of the downloaded files; setting it is what enables FilesPipeline
FILES_URLS_FIELD = 'file_urls'  # item field listing the URLs to download
FILES_RESULT_FIELD = 'files'  # item field that receives one record per stored file
IMAGES_STORE = None
IMAGES_URLS_FIELD = 'image_urls'
IMAGES_RESULT_FIELD = 'images'
IMAGES_THUMBS: dict[str, tuple[int, int]] = {}  # {"small": (50, 50), "big": (270, 270)}: thumbnails written for each image (needs Pillow)
IMAGES_MIN_WIDTH = 0  # smaller images are refused (needs Pillow)
IMAGES_MIN_HEIGHT = 0
CONCURRENT_MEDIA_REQUESTS = 16  # downloads in flight, across every item

# MongoPipeline (aiofox.libs.pipelines.mongo), registered in ITEM_PIPELINES (see doc/databases.md);
# its driver comes with the extra aiofox[mongodb]
MONGO_URI = None  # e.g. "mongodb://127.0.0.1:27017"; with MONGO_DATABASE, what enables the pipeline
MONGO_DATABASE = None
MONGO_COLLECTION = '%(spider)s'
MONGO_UNIQUE_KEY = None  # item field a document is known by: an item is stored once per value of it
MONGO_BATCH_SIZE = 100  # items written at a time
MONGO_FLUSH_INTERVAL = 5  # seconds between two writes of what is waiting

# MySQLPipeline (aiofox.libs.pipelines.mysql), registered in ITEM_PIPELINES (see doc/databases.md);
# its driver comes with the extra aiofox[mysql]
MYSQL_HOST = '127.0.0.1'
MYSQL_PORT = 3306
MYSQL_USER = None  # the server's own default when left out
MYSQL_PASSWORD = ''
MYSQL_DB = None  # what enables the pipeline
MYSQL_TABLE = '%(spider)s'  # created when missing: the item as JSON, and its unique key if any
MYSQL_CHARSET = 'utf8mb4'
MYSQL_CONNECT_ARGS: dict[str, Any] = {}  # any other argument of pymysql.connect()
MYSQL_UNIQUE_KEY = None  # item field a row is known by: an item is stored once per value of it
MYSQL_BATCH_SIZE = 100
MYSQL_FLUSH_INTERVAL = 5

# Plugins (aiofox.plugins): packages outside aiofox that bring their own middlewares, pipelines and
# settings. A plugin only acts on a crawl that names its class here (see doc/plugins.md)
PLUGINS: dict[str, Any] = {}

# what plugins register their item pipelines in; merged with ITEM_PIPELINES the way
# DOWNLOADER_MIDDLEWARES_BASE is with DOWNLOADER_MIDDLEWARES
ITEM_PIPELINES_BASE: dict[str, Any] = {}

# Feed export settings
FEED_ENABLED = True
FEEDS: dict[str, dict[str, Any]] = {}

LOGSTATS_INTERVAL = 60.0
STATS_CLASS = 'aiofox.libs.statscollectors.MemoryStatsCollector'
STATS_DUMP = True
SCRAPER_SLOT_MAX_ACTIVE_SIZE = 5000000

# Runtime metrics (aiofox.libs.metrics, see doc/metrics.md): the downloader middleware is on by
# default, the Prometheus endpoint only when PROMETHEUS_ENABLED is True
METRICS_ENABLED = True
METRICS_MAX_DOMAINS = 1000  # hostnames with a label of their own; the others count as "other"
PROMETHEUS_ENABLED = False
PROMETHEUS_HOST = '127.0.0.1'
PROMETHEUS_PORT = 8080  # 0: a port the system picks, given in the log
PROMETHEUS_PATH = '/metrics'

# Proxy pool (aiofox.libs.downloadermiddlewares.proxypool, see doc/anti-block.md)
PROXY_POOL_ENABLED = False  # give every request a proxy of the pool
PROXY_LIST: list[str] = []  # proxies: "host:port" (taken as PROXY_SCHEME) or full URLs with their scheme
PROXY_LIST_FILE = None  # a file with one proxy per line
PROXY_LIST_URL = None  # an address answering one proxy per line, or a JSON array
PROXY_REFRESH_INTERVAL = 300  # seconds between two reads of PROXY_LIST_URL
PROXY_SCHEME = 'http'  # http / https / socks5 / socks5h: the scheme of a proxy written without one
PROXY_STRATEGY = 'round_robin'  # round_robin / random / fastest
PROXY_MAX_FAILURES = 3  # failures in a row before a proxy is left out
PROXY_BAN_TIME = 300  # seconds a proxy is left out for
PROXY_HEALTHCHECK_URL = None  # an address tried through every proxy when set
PROXY_HEALTHCHECK_INTERVAL = 30  # seconds between two rounds of health checks
PROXY_HEALTHCHECK_FAILS = 10  # health checks failed in a row before a proxy is put out for good
PROXY_RETRY_TIMES = 2  # how many times a failed proxy is swapped at once for one request
PROXY_ON_EXHAUSTED = 'fail'  # no proxy left: fail (the request is dropped) or direct (it goes without one)

# Ban detection (aiofox.libs.downloadermiddlewares.bandetect, see doc/anti-block.md): mark the
# responses the site refused, and fetch their requests again another way
BAN_DETECTION_ENABLED = False  # mark the responses that show the site refused the request
BAN_STATUS_CODES: list[int] = [403, 429]  # status codes that count as banned
BAN_PATTERNS: list[str] = []  # case-insensitive regular expressions searched in the body of a response
BAN_SELECTORS: list[str] = []  # CSS selectors: banned when one of them is in the HTML
BAN_ACTION = 'none'  # what to do about a banned response: none / retry / proxy / browser
BAN_RETRY_DELAY = 5  # seconds to wait before the request is fetched again (BAN_ACTION = 'retry')
BAN_MAX_DIVERT = 1  # how many times a request is fetched again another way, at the most

# Browser fingerprint (see doc/anti-block.md and doc/playwright.md)
PLAYWRIGHT_INIT_SCRIPTS: list[str] = []  # JavaScript run in every page before its own scripts; a ".js" entry is a file
CURL_IMPERSONATE = None  # the browser curl_cffi imitates: a name, or a list one is picked from per request
CURL_IMPERSONATE_USER_AGENT = True  # a request that imitates a browser goes with that browser's User-Agent

TLS_CIPHERS = False

