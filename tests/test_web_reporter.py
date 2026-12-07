"""What a crawl writes for the Web UI (setting ``WEB_REPORT_DIR``): the job files, the
reporter on its own, and real crawls reporting themselves."""
import asyncio
import json
import os
import re
import sys
import tempfile
import unittest
from datetime import datetime, timezone
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock, patch

from loguru import logger

from aiofox.exceptions import NotConfigured
from aiofox.libs.webui import files
from aiofox.libs.webui import reporter as module
from aiofox.libs.webui.reporter import WebReporter
from aiofox.settings import Settings
from test_crawl_e2e import ItemSpider, _CrawlCase

SPIDER = MagicMock()
SPIDER.name = 'quotes'
PAGES = {'/list', '/a', '/b', '/flaky', '/ok'}  # where ItemSpider ends up from /list


class _Stats:
    """What a crawler's stats collector answers."""

    def __init__(self, stats):
        self.stats = stats

    def get_stats(self):
        return self.stats


class NoisyItemSpider(ItemSpider):
    """ItemSpider, with a warning and an error in the log of every page."""

    name = 'webreporter_items'

    async def parse(self, response):
        logger.warning('webreporter warning {url}', url=response.url)
        logger.error('webreporter error {url}', url=response.url)
        async for yielded in ItemSpider.parse(self, response):
            yield yielded


class StopSpider(ItemSpider):
    """ItemSpider that never goes idle, and asks to be stopped at its first page."""

    name = 'webreporter_stopped'
    custom_settings = {'SPIDER_IDLE': True}
    stop_in = None  # the directory to lay the stop file into

    async def parse(self, response):
        async for yielded in ItemSpider.parse(self, response):
            yield yielded
        if StopSpider.stop_in is not None:
            (Path(StopSpider.stop_in) / files.STOP_FILE).touch()
            StopSpider.stop_in = None


class _TempDir(unittest.TestCase):

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.dir = Path(tmp.name)

    def reporter(self, **options):
        stats = _Stats({'response_received_count': 3, 'item_scraped_count': 2,
                        'downloader/exception_count': 5, 'httperror/ignore/404': 2})
        reporter = WebReporter(self.dir, stats, interval=0, **options)
        reporter.logger = MagicMock()
        self.addCleanup(reporter.spider_closed, SPIDER, 'finished')
        return reporter


class TestJobFiles(_TempDir):
    """What the crawl that reports and the UI that reads agree on."""

    def test_a_job_id_says_when_it_started_and_which_spider(self):
        first = files.new_job_id('quotes')
        self.assertRegex(first, r'^\d{8}-\d{6}-quotes-[0-9a-f]{4}$')
        self.assertNotEqual(first, files.new_job_id('quotes'))
        # what a directory name cannot hold becomes an underscore
        self.assertRegex(files.new_job_id('my spider/v2'), r'^\d{8}-\d{6}-my_spider_v2-[0-9a-f]{4}$')
        self.assertRegex(files.new_job_id('///'), r'^\d{8}-\d{6}-spider-[0-9a-f]{4}$')
        spider = re.match(r'^\d{8}-\d{6}-(.*)-[0-9a-f]{4}$', files.new_job_id('x' * 100)).group(1)
        self.assertEqual(len(spider), 40)

    def test_jsonable_makes_room_for_what_stats_and_items_hold(self):
        moment = datetime(2026, 12, 7, 1, 2, 3, tzinfo=timezone.utc)
        value = json.loads(json.dumps(
            {'at': moment, 'path': self.dir, 'tags': {'b', 'a'}, 'raw': b'\xff', 'other': object()},
            default=files.jsonable))
        self.assertEqual(value['at'], '2026-12-07T01:02:03+00:00')
        self.assertEqual(value['path'], str(self.dir))
        self.assertEqual(sorted(value['tags']), ['a', 'b'])
        self.assertEqual(value['raw'], '\ufffd')
        self.assertTrue(value['other'].startswith('<object object at'))
        plain = {'n': 1, 's': 'x', 'f': 1.5, 'none': None, 'list': [1, 'a']}
        self.assertEqual(json.loads(json.dumps(plain, default=files.jsonable)), plain)

    def test_a_json_file_is_replaced_whole_or_left_as_it_was(self):
        path = self.dir / 'job.json'
        self.assertIsNone(files.read_json(path))
        files.write_json(path, {'spider': 'quotes', 'n': 1})
        self.assertEqual(files.read_json(path), {'spider': 'quotes', 'n': 1})
        files.write_json(path, {'spider': 'books'})
        self.assertEqual(files.read_json(path), {'spider': 'books'})

        def stops_half_way(f):
            f.write('{"spider": ')
            raise RuntimeError('half way')

        with self.assertRaises(RuntimeError):
            files.replace_file(path, stops_half_way)
        # what was there before is still there, and nothing is left next to it
        self.assertEqual(files.read_json(path), {'spider': 'books'})
        self.assertEqual([entry.name for entry in self.dir.iterdir()], ['job.json'])

    def test_a_file_that_is_not_json_reads_as_missing(self):
        (self.dir / 'status.json').write_text('{not json', encoding='utf-8')
        self.assertIsNone(files.read_json(self.dir / 'status.json'))

    def test_the_command_is_what_would_be_typed(self):
        python = '/demo/.venv/bin/python'
        cases = [  # what the interpreter was given, and what the UI shows for it
            ([python, '-m', 'aiofox', 'run', 'site', '-a', 'x=1'], ['aiofox', 'run', 'site', '-a', 'x=1']),
            ([python, 'D:/demo/.venv/Scripts/aiofox.exe', 'crawl', 'site'], ['aiofox', 'crawl', 'site']),
            ([python, 'start.py'], [python, 'start.py']),  # a script of the project that starts the crawl
            ([python, '-m', 'other', 'spider'], [python, '-m', 'other', 'spider']),
            ([python], [python]),
        ]
        for given, command in cases:
            with self.subTest(given=given), patch.object(sys, 'orig_argv', given), \
                    patch.object(sys, 'executable', python):
                self.assertEqual(module.started_with(), command)
        with patch.object(sys, 'orig_argv', [python, 'start.py']), patch.object(sys, 'executable', None):
            self.assertEqual(module.started_with(), ['python', 'start.py'])


class TestWebReporter(_TempDir, unittest.IsolatedAsyncioTestCase):

    async def test_nothing_is_reported_unless_a_directory_is_set(self):
        crawler = MagicMock()
        crawler.settings = Settings()
        with self.assertRaises(NotConfigured):
            WebReporter.from_crawler(crawler)
        self.assertEqual(crawler.signals.connect.call_count, 0)

        crawler.settings = Settings({'WEB_REPORT_DIR': str(self.dir), 'WEB_REPORT_INTERVAL': '0.5',
                                     'WEB_REPORT_ITEMS': '5', 'WEB_REPORT_LOG': '0'})
        reporter = WebReporter.from_crawler(crawler)
        self.assertIs(reporter.crawler, crawler)
        self.assertEqual((reporter.root, reporter.interval, reporter.limit, reporter.log),
                         (self.dir, 0.5, 5, False))
        self.assertEqual(crawler.signals.connect.call_count, 3)

    async def test_the_snapshot_summarises_the_stats(self):
        reporter = self.reporter()
        reporter.spider_opened(SPIDER)
        self.assertIsNotNone(reporter.task)
        status = reporter.snapshot(None)
        self.assertEqual(status['state'], 'running')
        self.assertEqual((status['spider'], status['pid']), ('quotes', os.getpid()))
        self.assertIsNone(status['reason'])
        self.assertEqual(status['summary'], {'pages': 3, 'items': 2, 'item_dropped': 0, 'failed': 3})
        self.assertEqual(status['log']['ERROR'], 0)
        self.assertLessEqual(status['started'], status['updated'])
        self.assertGreaterEqual(status['elapsed'], 0)

        reporter.spider_closed(SPIDER, 'finished')
        self.assertIsNone(reporter.task)
        status = files.read_json(reporter.directory / files.STATUS_FILE)
        self.assertEqual((status['state'], status['reason'], status['spider']), ('closed', 'finished', 'quotes'))

    async def test_the_stop_file_closes_the_spider_like_ctrl_c(self):
        reporter = self.reporter()
        reporter.spider_opened(SPIDER)
        reporter.crawler = MagicMock()
        engine = reporter.crawler.engine  # what _stop_crawl() reaches for
        engine.spider = SPIDER
        engine.close_spider = AsyncMock()
        # nothing is asked: the spider stays open
        await asyncio.sleep(0.7)
        engine.close_spider.assert_not_awaited()
        (reporter.directory / files.STOP_FILE).touch()
        for _ in range(40):
            if reporter.task.done():
                break
            await asyncio.sleep(0.1)
        reporter.task.result()  # it ended on its own, not on an error
        await asyncio.sleep(0.05)  # the close it asked for is a task of its own
        engine.close_spider.assert_awaited_once_with(SPIDER, reason='shutdown')

    async def test_a_directory_that_cannot_be_made_is_logged_once_and_missed(self):
        (self.dir / 'file').write_text('not a directory', encoding='utf-8')
        reporter = WebReporter(self.dir / 'file', _Stats({}), interval=0)
        reporter.logger = MagicMock()
        reporter.spider_opened(SPIDER)
        self.assertIsNone(reporter.directory)
        self.assertEqual(reporter.logger.error.call_count, 1)
        # the crawl goes on: none of this is its business
        reporter.item_scraped({'url': 'http://a'}, MagicMock(), SPIDER)
        reporter.spider_closed(SPIDER, 'finished')
        self.assertEqual(reporter.logger.error.call_count, 1)


class TestWebReporterWhileRunning(unittest.IsolatedAsyncioTestCase):

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.dir = Path(tmp.name)

    async def test_the_snapshot_keeps_coming_until_the_spider_closes(self):
        stats = _Stats({})
        reporter = WebReporter(self.dir, stats, job_id='job', interval=0.02)
        reporter.logger = MagicMock()
        reporter.spider_opened(SPIDER)
        try:
            before = files.read_json(self.dir / 'job' / files.STATUS_FILE)['updated']
            stats.stats['item_scraped_count'] = 7
            await asyncio.sleep(0.1)
            status = files.read_json(self.dir / 'job' / files.STATUS_FILE)
            self.assertGreater(status['updated'], before)
            self.assertEqual(status['summary']['items'], 7)
        finally:
            reporter.spider_closed(SPIDER, 'cancelled')
        self.assertTrue(reporter.task is None)

        # a closed crawl is not written any more
        closed = (self.dir / 'job' / files.STATUS_FILE).read_bytes()
        stats.stats['item_scraped_count'] = 9
        await asyncio.sleep(0.1)
        self.assertEqual((self.dir / 'job' / files.STATUS_FILE).read_bytes(), closed)
        self.assertEqual(files.read_json(self.dir / 'job' / files.STATUS_FILE)['reason'], 'cancelled')


class TestWebReporterOnACrawl(_CrawlCase):
    """Real crawls, reporting themselves the way a job of the Web UI does."""

    def setUp(self):
        super().setUp()
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name) / 'reports'

    def job_dirs(self):
        return sorted(path for path in self.root.iterdir() if path.is_dir())

    def lines(self, path):
        return path.read_text(encoding='utf-8').splitlines()

    async def test_a_crawl_writes_what_it_does(self):
        await self.crawl(NoisyItemSpider, start_urls=[f'{self.base}/list'],
                         WEB_REPORT_DIR=str(self.root), WEB_REPORT_INTERVAL=0.2, LOG_LEVEL='INFO')
        [job] = self.job_dirs()
        self.assertRegex(job.name, r'^\d{8}-\d{6}-webreporter_items-[0-9a-f]{4}$')
        self.assertEqual(sorted(entry.name for entry in job.iterdir()),
                         ['items.jsonl', 'job.json', 'log.txt', 'status.json'])

        job_file = files.read_json(job / files.JOB_FILE)
        self.assertEqual((job_file['source'], job_file['spider'], job_file['pid'], job_file['cwd'],
                          job_file['argv'], job_file['command']),
                         (files.EXTERNAL_SOURCE, 'webreporter_items', os.getpid(), os.getcwd(),
                          sys.orig_argv[1:], module.started_with()))

        status = files.read_json(job / files.STATUS_FILE)
        self.assertEqual((status['state'], status['reason'], status['spider'], status['pid']),
                         ('closed', 'finished', 'webreporter_items', os.getpid()))
        self.assertEqual(status['summary']['items'], len(PAGES))
        self.assertGreaterEqual(status['summary']['pages'], len(PAGES))
        self.assertEqual(status['summary']['item_dropped'], 0)
        self.assertGreaterEqual(status['log']['WARNING'], len(PAGES))
        self.assertGreaterEqual(status['log']['ERROR'], len(PAGES))
        self.assertGreaterEqual(status['log']['INFO'], 1)
        self.assertEqual(status['log']['CRITICAL'], 0)
        self.assertEqual(status['stats']['finish_reason'], 'finished')
        self.assertIsInstance(status['stats']['start_time'], str)  # a datetime, as text
        self.assertGreaterEqual(status['elapsed'], 0)
        self.assertEqual(job_file['started'], status['started'])

        items = [json.loads(line) for line in self.lines(job / files.ITEMS_FILE)]
        self.assertEqual({item['url'].removeprefix(self.base) for item in items}, PAGES)
        self.assertEqual(sorted({tuple(item) for item in items}), [('url', 'title')])

        # the way a log file has its lines: no colors, no icons
        log = self.lines(job / files.LOG_FILE)
        self.assertEqual([line for line in log if '\x1b' in line or '\U0001f4a1' in line], [])
        mine = [line for line in log if 'webreporter ' in line]
        self.assertGreaterEqual(len(mine), 2 * len(PAGES))
        for line in mine:
            self.assertRegex(line, r'^\d{4}-\d\d-\d\d \d\d:\d\d:\d\d \[\S+\] (WARNING|ERROR)\s*: webreporter ')

        # nothing is written to the job once the crawl is over
        logger.info('webreporter-after-the-crawl')
        self.assertNotIn('webreporter-after-the-crawl', self.lines(job / files.LOG_FILE))

    async def test_the_directory_the_ui_made_is_used_as_it_is(self):
        # the UI writes the job file, and the crawl's own log goes elsewhere (its output)
        job = self.root / 'ui-job'
        job.mkdir(parents=True)
        files.write_json(job / files.JOB_FILE, {'id': 'ui-job', 'source': files.UI_SOURCE, 'spider': 'x'})
        await self.crawl(NoisyItemSpider, start_urls=[f'{self.base}/list'],
                         WEB_REPORT_DIR=str(self.root), WEB_REPORT_ID='ui-job', WEB_REPORT_LOG=False)
        self.assertEqual(self.job_dirs(), [job])
        self.assertEqual(files.read_json(job / files.JOB_FILE), {'id': 'ui-job', 'source': 'ui', 'spider': 'x'})
        self.assertEqual(sorted(entry.name for entry in job.iterdir()),
                         ['items.jsonl', 'job.json', 'status.json'])
        self.assertEqual(files.read_json(job / files.STATUS_FILE)['state'], 'closed')

    async def test_only_the_latest_items_are_kept(self):
        await self.crawl(NoisyItemSpider, start_urls=[f'{self.base}/list'],
                         WEB_REPORT_DIR=str(self.root), WEB_REPORT_ITEMS=2)
        [job] = self.job_dirs()
        lines = self.lines(job / files.ITEMS_FILE)
        # cut back to 2 once the fourth was written; the fifth came after
        self.assertEqual(len(lines), 3)
        urls = {json.loads(line)['url'].removeprefix(self.base) for line in lines}
        self.assertLessEqual(urls, PAGES)
        self.assertEqual(files.read_json(job / files.STATUS_FILE)['summary']['items'], len(PAGES))

    async def test_a_stop_file_ends_the_crawl(self):
        StopSpider.stop_in = self.root / 'stopped'
        crawler, _ = await self.crawl(StopSpider, start_urls=[f'{self.base}/list'],
                                      WEB_REPORT_DIR=str(self.root), WEB_REPORT_ID='stopped', LOG_LEVEL='INFO')
        self.assertIsNone(StopSpider.stop_in)  # its first page asked
        status = files.read_json(self.root / 'stopped' / files.STATUS_FILE)
        self.assertEqual((status['state'], status['reason']), ('closed', 'shutdown'))
        self.assertEqual(crawler.stats.get_value('finish_reason'), 'shutdown')
        self.assertIn('Stopped from the Web UI',
                      (self.root / 'stopped' / files.LOG_FILE).read_text(encoding='utf-8'))
