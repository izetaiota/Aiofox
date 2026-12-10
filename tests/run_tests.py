import os
import sys
import unittest

# Ensure project root and tests directory are importable regardless of cwd or invocation mode
TESTS_DIR = os.path.dirname(os.path.abspath(__file__))
ROOT_DIR = os.path.abspath(os.path.join(TESTS_DIR, '..'))
for path in (ROOT_DIR, TESTS_DIR):
    if path not in sys.path:
        sys.path.insert(0, path)

from test_engine_memory_management import TestEngineMemoryManagement
from test_engine_task_beat import TestEngineTaskBeat
from test_httpx_handler import TestHttpxHandler
from test_handler_connections import TestHandlerConnections, TestHandlerTlsFlags
from test_metrics import (
    TestLogStats,
    TestMetricTypes,
    TestMetrics,
    TestMetricsMiddleware,
    TestPrometheusExporter,
    TestPrometheusText,
    TestMetricsEndToEnd,
)
from test_ban_detection import TestBanDetectionEndToEnd, TestBanDetectionMiddleware
from test_proxy_pool import (
    TestProxy,
    TestProxyPool,
    TestProxyPoolEndToEnd,
    TestProxyPoolMiddleware,
    TestSocksWithAiohttp,
)
from test_fingerprints import (
    TestImpersonate,
    TestImpersonateEndToEnd,
    TestInitScripts,
    TestInitScriptsWithBrowser,
    TestTheUserAgentOfTheImitatedBrowser,
)
from test_ci_report import TestCiReport, TestCiReportOnTheCommandLine
from test_check_wheel import TestCheckWheel, TestTheBuiltFrontEndOfTheRepository
from test_adaptive_concurrency import (
    TestAdaptiveConcurrencyMiddleware,
    TestAdaptiveConcurrencyWithRealDownloader,
)
from test_autothrottle import TestAutoThrottle, TestAutoThrottleEndToEnd, TestSlotOf
from test_py312_upgrade import TestPy312Upgrade
from test_downloader_slots import (
    TestDownloaderDelayPrecision,
    TestDownloaderHandlerSetting,
    TestDownloaderRoutingAndConcurrency,
    TestDownloaderSlots,
)
from test_downloader_signals import TestDownloaderSignals
from test_dupefilter import (
    TestDupefilterFromCrawler,
    TestMemoryDupeFilter,
    TestRequestFingerprint,
    TestSchedulerDupeFiltering,
)
from test_retry_middleware import TestRetryMiddleware
from test_playwright_pool import TestBrowserPool, TestPlaywrightDownloadHandler
from test_feed_export import (
    TestCliFeedOptions,
    TestExporters,
    TestFeedExporter,
    TestItem,
    TestPipelineIntegration,
)
from test_cli_commands import (
    TestCliLoggingOptions,
    TestCommandHelp,
    TestCommandsAreRegistered,
    TestGenspiderCommand,
    TestNewCommand,
    TestRunCommand,
)
from test_engine_request_tracking import TestDownloaderOutputTracking, TestScraper
from test_error_logs import TestErrorLogs
from test_stats import TestStatsClass
from test_redis_scheduler import (
    TestProducerQueue,
    TestRedisConfiguration,
    TestRedisDupeFilter,
    TestRedisQueue,
    TestRedisScheduler,
    TestTheStartRequestsOfACrawl,
)

from test_debugging import (
    TestConsole,
    TestListCommand,
    TestShellCommand,
    TestShellWithAProjectSpider,
    TestSnapshot,
    TestVerboseLogging,
)
from test_type_annotations import TestMypy, TestTypeAnnotations

# End-to-end crawls come last: every one of them waits for the engine's 5s idle heartbeat.
# The browser ones skip themselves when Playwright or its browser is not installed.
from test_crawl_e2e import (
    TestCrawlEndToEnd,
    TestEngineDownload,
    TestMediaPipelinesEndToEnd,
    TestHybridCrawlWithBrowser,
    TestLateMarkupWithBrowser,
    TestPageActionsWithBrowser,
    TestPageOptionsWithBrowser,
)
from test_jobdir import TestJobDir, TestMemorySchedulerJobDir, TestJobDirResumeEndToEnd
from test_json_text import TestJsonBodiesEndToEnd, TestTheJsonModule, TestTheTextACrawlWrites
from test_web_reporter import (
    TestJobFiles,
    TestWebReporter,
    TestWebReporterOnACrawl,
    TestWebReporterWhileRunning,
)
from test_webui_jobs import (
    TestJob,
    TestJobLive,
    TestJobManagerOverDirectories,
    TestPairs,
    TestPidAlive,
    TestSpidersOfAProject,
    TestWatching,
)
from test_webui_server import (
    TestCrawlsStartedFromTheUi,
    TestTheAccount,
    TestTheAccountWithAPassword,
    TestTheDefaultLogin,
    TestTheEventStream,
    TestThePages,
    TestTheSpiders,
    TestTheWebCommand,
    TestWhatIsAskedWrongly,
    TestWhereARequestComesFrom,
)
from test_webui_external import (
    TestACrawlThatRanBeforeTheUi,
    TestCrawlsStartedElsewhere,
    TestTakingInCrawlsFromElsewhere,
    TestWhereCrawlsReport,
)
from test_webui_browser import TestThePagesInABrowser
from test_files_pipeline import TestFilesPipeline, TestImagesPipeline, TestPipelineConstruction
from test_graceful_shutdown import TestCloseOpenSpiders, TestGracefulShutdownEndToEnd
from test_queue_convert import TestRequestRoundTrip
from test_builtin_middlewares import (
    TestHeaderHelpers,
    TestOptIn,
    TestDefaultHeaders,
    TestUserAgent,
    TestRedirect,
    TestHttpError,
    TestCookies,
    TestHybridRouting,
    TestHttpCache,
    TestDownloadErrorMapping,
    TestHeadersContainer,
    TestIgnoredRequests,
    TestResponseJson,
)
from test_middlewares_e2e import (
    TestRedirectsEndToEnd,
    TestCookiesEndToEnd,
    TestRequestHeadersEndToEnd,
    TestHttpErrorEndToEnd,
    TestHttpCacheEndToEnd,
    TestBrowserCacheEndToEnd,
    TestAutoRoutingEndToEnd,
)
from test_httpcache_redis import (
    TestRedisCacheStorage,
    TestRedisHttpCacheEndToEnd,
    TestSyncRedisClient,
    TestTheCacheMiddlewareOnRedis,
)
from test_db_pipelines import (
    TestBufferedPipeline,
    TestDbPipelinesEndToEnd,
    TestDocument,
    TestHowTheCrawlerBuildsThem,
    TestMongoStore,
    TestMySQLStore,
)
from test_plugins import (
    TestPluginsEndToEnd,
    TestPluginsOnACrawl,
    TestTheNewPluginCommand,
    TestThePluginsCommand,
    TestWhatAPluginMayStore,
)
from test_sharded_scheduler import (
    TestACrawlOnShards,
    TestTheShardedScheduler,
    TestWhichShardARequestBelongsTo,
)
from test_node_status import (
    TestNodesOnACrawl,
    TestTheNodesCommand,
    TestWhatANodeSaysOfItself,
    TestWhatIsReadOfThem,
)
# Against real servers, only when the environment says where they are: they skip themselves otherwise
from test_integration_services import (
    TestACrawlInShardsOnAServer,
    TestTheCacheOnAServer,
    TestTheDatabasePipelinesOnACrawl,
    TestTheMongoPipelineOnAServer,
    TestTheMySQLPipelineOnAServer,
)


TEST_CASES = (
    TestEngineMemoryManagement,
    TestEngineTaskBeat,
    TestHttpxHandler,
    TestHandlerTlsFlags,
    TestHandlerConnections,
    TestMetricTypes,
    TestMetrics,
    TestMetricsMiddleware,
    TestPrometheusText,
    TestPrometheusExporter,
    TestLogStats,
    TestProxy,
    TestProxyPool,
    TestProxyPoolMiddleware,
    TestSocksWithAiohttp,
    TestBanDetectionMiddleware,
    TestInitScripts,
    TestImpersonate,
    TestTheUserAgentOfTheImitatedBrowser,
    TestAdaptiveConcurrencyMiddleware,
    TestAdaptiveConcurrencyWithRealDownloader,
    TestAutoThrottle,
    TestSlotOf,
    TestPy312Upgrade,
    TestDownloaderSlots,
    TestDownloaderDelayPrecision,
    TestDownloaderRoutingAndConcurrency,
    TestDownloaderHandlerSetting,
    TestDownloaderSignals,
    TestRequestFingerprint,
    TestMemoryDupeFilter,
    TestSchedulerDupeFiltering,
    TestDupefilterFromCrawler,
    TestTheJsonModule,
    TestTheTextACrawlWrites,
    TestRetryMiddleware,
    TestBrowserPool,
    TestPlaywrightDownloadHandler,
    TestItem,
    TestExporters,
    TestFeedExporter,
    TestCliFeedOptions,
    TestPipelineIntegration,
    TestNewCommand,
    TestGenspiderCommand,
    TestRunCommand,
    TestCliLoggingOptions,
    TestCommandsAreRegistered,
    TestCommandHelp,
    TestDownloaderOutputTracking,
    TestScraper,
    TestErrorLogs,
    TestStatsClass,
    TestRedisQueue,
    TestProducerQueue,
    TestRedisScheduler,
    TestTheStartRequestsOfACrawl,
    TestRedisDupeFilter,
    TestRedisConfiguration,
    TestRequestRoundTrip,
    TestFilesPipeline,
    TestImagesPipeline,
    TestPipelineConstruction,
    TestHeaderHelpers,
    TestOptIn,
    TestDefaultHeaders,
    TestUserAgent,
    TestRedirect,
    TestHttpError,
    TestCookies,
    TestHybridRouting,
    TestHttpCache,
    TestDownloadErrorMapping,
    TestHeadersContainer,
    TestIgnoredRequests,
    TestResponseJson,
    TestSyncRedisClient,
    TestRedisCacheStorage,
    TestTheCacheMiddlewareOnRedis,
    TestDocument,
    TestBufferedPipeline,
    TestHowTheCrawlerBuildsThem,
    TestMongoStore,
    TestMySQLStore,
    TestWhatAPluginMayStore,
    TestPluginsOnACrawl,
    TestThePluginsCommand,
    TestTheNewPluginCommand,
    TestWhichShardARequestBelongsTo,
    TestTheShardedScheduler,
    TestWhatANodeSaysOfItself,
    TestWhatIsReadOfThem,
    TestTheNodesCommand,
    TestVerboseLogging,
    TestSnapshot,
    TestListCommand,
    TestConsole,
    TestShellCommand,
    TestShellWithAProjectSpider,
    TestTypeAnnotations,
    TestCiReport,
    TestCiReportOnTheCommandLine,
    TestCheckWheel,
    TestTheBuiltFrontEndOfTheRepository,
    TestMypy,
    TestJobDir,
    TestMemorySchedulerJobDir,
    TestJobFiles,
    TestWebReporter,
    TestWebReporterWhileRunning,
    TestJob,
    TestPairs,
    TestPidAlive,
    TestJobLive,
    TestJobManagerOverDirectories,
    TestWatching,
    TestSpidersOfAProject,
    TestTheAccount,
    TestTheAccountWithAPassword,
    TestTheDefaultLogin,
    TestWhereARequestComesFrom,
    TestThePages,
    TestWhatIsAskedWrongly,
    TestTheWebCommand,
    TestTakingInCrawlsFromElsewhere,
    TestWhereCrawlsReport,
    TestCloseOpenSpiders,
    TestCrawlEndToEnd,
    TestJobDirResumeEndToEnd,
    TestWebReporterOnACrawl,
    TestCrawlsStartedFromTheUi,
    TestTheEventStream,
    TestTheSpiders,
    TestCrawlsStartedElsewhere,
    TestACrawlThatRanBeforeTheUi,
    TestThePagesInABrowser,
    TestGracefulShutdownEndToEnd,
    TestEngineDownload,
    TestMediaPipelinesEndToEnd,
    TestHybridCrawlWithBrowser,
    TestLateMarkupWithBrowser,
    TestRedirectsEndToEnd,
    TestCookiesEndToEnd,
    TestRequestHeadersEndToEnd,
    TestHttpErrorEndToEnd,
    TestHttpCacheEndToEnd,
    TestBrowserCacheEndToEnd,
    TestAutoRoutingEndToEnd,
    TestMetricsEndToEnd,
    TestProxyPoolEndToEnd,
    TestBanDetectionEndToEnd,
    TestInitScriptsWithBrowser,
    TestImpersonateEndToEnd,
    TestPageActionsWithBrowser,
    TestPageOptionsWithBrowser,
    TestAutoThrottleEndToEnd,
    TestRedisHttpCacheEndToEnd,
    TestDbPipelinesEndToEnd,
    TestPluginsEndToEnd,
    TestACrawlOnShards,
    TestNodesOnACrawl,
    TestJsonBodiesEndToEnd,
    TestTheCacheOnAServer,
    TestACrawlInShardsOnAServer,
    TestTheMongoPipelineOnAServer,
    TestTheMySQLPipelineOnAServer,
    TestTheDatabasePipelinesOnACrawl,
)


def run_tests():
    """Run all the tests."""
    loader = unittest.TestLoader()
    test_suite = unittest.TestSuite()
    for test_case in TEST_CASES:
        test_suite.addTests(loader.loadTestsFromTestCase(test_case))

    runner = unittest.TextTestRunner(verbosity=2)
    result = runner.run(test_suite)

    return result.wasSuccessful()


if __name__ == '__main__':
    success = run_tests()
    sys.exit(0 if success else 1)
