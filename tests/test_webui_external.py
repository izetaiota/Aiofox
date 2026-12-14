"""Crawls that started elsewhere and report where the Web UI reads: taken in while they run,
read like the UI's own, stopped from here, and judged once they are over."""
import asyncio
import os
import signal
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest.mock import patch

from aiofox.libs.webui import files
from aiofox.libs.webui import jobs as module
from aiofox.libs.webui.app import INFO, create_app
from aiofox.libs.webui.jobs import FAILED, FINISHED, RUNNING, STOPPED, JobError, JobManager
from aiofox.settings import Settings
from test_webui_jobs import ended_pid, make_project
from test_webui_server import _UiCase

FAST = 'TASK_BEAT_IDLE_SLEEP=0.1'  # the crawl notices that it is idle sooner than once a second
KILL = getattr(signal, 'SIGKILL', signal.SIGTERM)  # os.kill() ends a Windows process with either
COUNTS = {'pages': 3, 'items': 2, 'item_dropped': 0, 'failed': 0}


class TestTakingInCrawlsFromElsewhere(unittest.IsolatedAsyncioTestCase):
    """``scan``: the directory looked through for what started elsewhere since the last look."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.manager = JobManager(self.root / 'jobs', self.root, poll_interval=0.01)
        self.manager.directory.mkdir()

    def leave(self, job_id, pid, snapshot=None):
        """A directory as a crawl started elsewhere leaves it: its job file, and maybe its snapshot."""
        path = self.manager.directory / job_id
        path.mkdir()
        files.write_json(path / files.JOB_FILE, {'id': job_id, 'source': files.EXTERNAL_SOURCE, 'spider': 'site',
                                                 'pid': pid, 'started': files.now(), 'argv': ['run', 'site']})
        if snapshot is not None:
            files.write_json(path / files.STATUS_FILE, {'pid': pid, **snapshot})
        return path

    GOING = {'state': 'running', 'summary': {'pages': 1, 'items': 1}}
    OVER = {'state': 'closed', 'reason': 'finished', 'summary': COUNTS}

    async def test_what_appeared_since_the_last_look_is_taken_in(self):
        self.manager.load()
        self.leave('theirs-1', os.getpid(), self.GOING)
        self.leave('theirs-2', os.getpid(), self.GOING)
        taken = self.manager.scan()
        self.assertEqual([(job.id, job.source, job.state, job.pid) for job in taken],
                         [('theirs-1', files.EXTERNAL_SOURCE, RUNNING, os.getpid()),
                          ('theirs-2', files.EXTERNAL_SOURCE, RUNNING, os.getpid())])
        self.assertEqual(self.manager.scan(), [])  # nothing is taken twice
        self.assertEqual(sorted(job.id for job in self.manager.find()), ['theirs-1', 'theirs-2'])
        self.assertEqual(self.manager.status(taken[0])['summary'], {'pages': 1, 'items': 1})

    async def test_what_is_no_job_is_left_alone_until_it_is_one(self):
        directory = self.manager.directory
        (directory / 'empty-1').mkdir()
        (directory / 'half-1').mkdir()
        (directory / 'half-1' / files.JOB_FILE).write_text('{not json', encoding='utf-8')
        self.leave('other-id', os.getpid())
        files.write_json(directory / 'other-id' / files.JOB_FILE, {'id': 'not-the-directory', 'spider': 'site'})
        self.assertEqual(self.manager.scan(), [])
        # the crawl that was still writing its file is through by now
        files.write_json(directory / 'half-1' / files.JOB_FILE,
                         {'id': 'half-1', 'source': files.EXTERNAL_SOURCE, 'spider': 'site', 'pid': os.getpid()})
        self.assertEqual([job.id for job in self.manager.scan()], ['half-1'])

    async def test_one_that_is_over_before_it_is_seen_is_judged_at_once(self):
        gone = ended_pid()
        self.leave('done-1', gone, self.OVER)
        self.leave('crashed-1', gone, self.GOING)  # it never got to say that it was over
        self.leave('nothing-1', gone)  # it never opened its spider
        self.assertEqual(sorted(job.id for job in self.manager.scan()), ['crashed-1', 'done-1', 'nothing-1'])
        self.assertEqual({job.id: job.state for job in self.manager.find()},
                         {'done-1': FINISHED, 'crashed-1': FAILED, 'nothing-1': FAILED})
        self.assertEqual(self.manager.get('done-1').counts, COUNTS)

    async def test_one_that_runs_is_read_like_a_job_started_here_and_ends_when_it_does(self):
        path = self.leave('live-1', os.getpid(), self.GOING)
        self.assertEqual([job.state for job in self.manager.scan()], [RUNNING])
        (path / files.LOG_FILE).write_text('a line of its log\n', encoding='utf-8')
        (path / files.ITEMS_FILE).write_text('{"url": "http://example"}\n', encoding='utf-8')
        self.manager.tick()
        detail = self.manager.detail('live-1')
        self.assertEqual((detail['log']['lines'], detail['items'], detail['counts']),
                         (['a line of its log'], [{'url': 'http://example'}],
                          {'pages': 1, 'items': 1, 'item_dropped': 0, 'failed': 0}))
        with patch.object(module, 'ZOMBIE_GRACE', 0.2):
            files.write_json(path / files.STATUS_FILE, {'pid': os.getpid(), **self.OVER})
            self.manager.tick()
            self.assertEqual(self.manager.get('live-1').state, RUNNING)  # its process has not gone yet
            await asyncio.sleep(0.25)
            self.manager.tick()
        done = self.manager.detail('live-1')
        self.assertEqual((done['state'], done['counts'], done['reason'], done['exit_code']),
                         (FINISHED, COUNTS, 'finished', None))

    async def test_a_crawl_being_started_here_is_not_taken_for_one_from_elsewhere(self):
        # start() writes the job file before its crawl runs, and tells of the job itself once it does
        self.leave('mine-1', os.getpid(), self.GOING)
        self.manager.starting.add('mine-1')
        self.assertEqual(self.manager.scan(), [])
        self.manager.starting.clear()
        self.assertEqual([job.id for job in self.manager.scan()], ['mine-1'])

    async def test_the_directory_is_left_alone_while_a_crawl_is_being_started(self):
        self.manager.python = str(self.root / 'no-such-python')
        launch = asyncio.create_subprocess_exec

        async def slow(*args, **options):
            await asyncio.sleep(0.1)  # the UI looks through the directory meanwhile
            return await launch(*args, **options)

        with patch.object(asyncio, 'create_subprocess_exec', slow):
            starting = asyncio.create_task(self.manager.start('site'))
            await asyncio.sleep(0.05)
            self.assertTrue(list(self.manager.directory.glob(f'*/{files.JOB_FILE}')))  # its file is there
            self.assertEqual(self.manager.scan(), [])
            with self.assertRaises(JobError):
                await starting
        self.assertEqual(self.manager.starting, set())
        self.assertEqual([(job.spider, job.state) for job in self.manager.find()], [('site', FAILED)])

    async def test_watching_looks_through_the_directory_now_and_then(self):
        with patch.object(module, 'SCAN_INTERVAL', 0.0):
            self.manager.load()
            watcher = asyncio.create_task(self.manager.watch())
            try:
                self.leave('theirs-1', os.getpid(), self.GOING)
                for _ in range(100):
                    await asyncio.sleep(0.01)
                    if 'theirs-1' in self.manager.jobs:
                        break
            finally:
                watcher.cancel()
                with self.assertRaises(asyncio.CancelledError):
                    await watcher
        self.assertEqual(self.manager.get('theirs-1').state, RUNNING)


class TestWhereCrawlsReport(unittest.IsolatedAsyncioTestCase):
    """What the UI says of where crawls started elsewhere report, and whether that is where it reads."""

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.project = make_project(Path(tmp.name).resolve() / 'demo')

    def info(self, **settings):
        return create_app(Settings({'BOT_NAME': 'demo', **settings}), self.project)[INFO]

    async def test_crawls_started_elsewhere_are_seen_when_they_report_where_the_ui_reads(self):
        nowhere = self.info()
        self.assertEqual((nowhere['report_dir'], nowhere['reports_here']), ('', False))
        elsewhere = self.info(WEB_REPORT_DIR='reports')
        self.assertEqual((elsewhere['report_dir'], elsewhere['reports_here']), ('reports', False))
        for report_dir in ('.aiofox/jobs', '.aiofox/./jobs/', str(self.project / '.aiofox' / 'jobs')):
            with self.subTest(report_dir=report_dir):  # however the same directory is spelled
                info = self.info(WEB_REPORT_DIR=report_dir)
                self.assertEqual((info['report_dir'], info['reports_here']), (report_dir, True))


class _CrawlsFromElsewhere(_UiCase):
    """A project whose settings say where its crawls report, and a way to start one as a terminal
    does: ``aiofox run``, in a process of its own."""

    def setUp(self):
        super().setUp()
        # what the project's settings say: a crawl reports where the UI reads, wherever it is started
        settings = self.project / 'settings.py'
        settings.write_text(settings.read_text(encoding='utf-8') + "WEB_REPORT_DIR = '.aiofox/jobs'\n",
                            encoding='utf-8')
        self.elsewhere = []

    def ui_settings(self, **settings):
        """The UI is told what the project's settings say (``aiofox web`` reads them there)."""
        return super().ui_settings(WEB_REPORT_DIR='.aiofox/jobs', **settings)

    async def asyncTearDown(self):
        await self.end_the_crawls()
        await super().asyncTearDown()

    async def end_the_crawls(self):
        """The crawls started elsewhere are over before their files are removed: asked as the UI
        asks them, and their processes are gone for should one not hear."""
        for path in (self.project / '.aiofox' / 'jobs').glob(f'*/{files.JOB_FILE}'):
            (path.parent / files.STOP_FILE).touch()
        for process in self.elsewhere:
            try:
                await asyncio.wait_for(process.wait(), 30)
            except TimeoutError:
                process.kill()
                await process.wait()

    async def start_elsewhere(self, spider='site', *more):
        """A crawl started as ``aiofox run`` is from a terminal, in a process of its own."""
        process = await asyncio.create_subprocess_exec(
            sys.executable, '-m', 'aiofox', 'run', spider, '-a', f'start={self.base}', '-s', FAST, *more,
            cwd=self.project, stdin=asyncio.subprocess.DEVNULL, stdout=asyncio.subprocess.DEVNULL,
            stderr=asyncio.subprocess.STDOUT, env={**os.environ, 'PYTHONIOENCODING': 'utf-8'})
        self.elsewhere.append(process)
        return process

    async def taken_in(self, timeout=60):
        """The one job there is, once the UI took it in."""
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            listed = await self.data('GET', '/api/jobs')
            if listed['records']:
                self.assertEqual(listed['total'], 1)
                return listed['records'][0]
            await asyncio.sleep(0.1)
        left = sorted(path.name for path in (self.project / '.aiofox' / 'jobs').iterdir())
        self.fail(f'the crawl started elsewhere was not taken in within {timeout} s; the directory holds {left}')


class TestCrawlsStartedElsewhere(_CrawlsFromElsewhere):
    """Real crawls, started as a terminal or a cron job starts them, while the UI runs."""

    async def asyncSetUp(self):
        await super().asyncSetUp()
        await self.login()  # as the front end does, with or without a password

    async def test_it_is_taken_in_while_it_runs_and_read_like_one_started_here(self):
        await self.start_elsewhere('endless')
        job = await self.taken_in()
        said = files.read_json(self.job_dir(job['id']) / files.STATUS_FILE)  # what the crawl says of itself
        self.assertEqual((job['source'], job['state'], job['pid'], job['cwd']),
                         ('external', 'running', said['pid'], str(self.project)))
        self.assertEqual(job['argv'], ['-m', 'aiofox', 'run', 'endless', '-a', f'start={self.base}', '-s', FAST])
        self.assertEqual(job['command'], ['aiofox', 'run', 'endless', '-a', f'start={self.base}', '-s', FAST])
        detail = await self.until_seen(job['id'], pages=1, items=1)
        self.assertEqual((detail['items'][0]['url'], detail['state']), (f'{self.base}/list', 'running'))
        # what it wrote to its log since it opened its spider, read from the first line
        self.assertTrue(any(self.base in line for line in detail['log']['lines']), detail['log']['lines'][-5:])
        info = await self.data('GET', '/api/system/info')
        self.assertEqual((info['report_dir'], info['reports_here']), ('.aiofox/jobs', True))
        # it is not this UI's to run again
        await self.data('POST', f"/api/jobs/{job['id']}/rerun", status=409)

    async def test_one_that_ends_on_its_own_is_finished_with_what_it_got(self):
        process = await self.start_elsewhere('site', '-a', 'pages=4')
        job = await self.taken_in()
        self.assertEqual(await asyncio.wait_for(process.wait(), 120), 0)
        done = await self.until_ended(job['id'])
        self.assertEqual((done['state'], done['exit_code'], done['reason']), ('finished', None, 'finished'))
        self.assertGreaterEqual(done['counts']['pages'], 3)
        self.assertGreaterEqual(done['counts']['items'], 3)
        self.assertTrue(any(self.base in line for line in done['log']['lines']))
        self.assertTrue((self.job_dir(job['id']) / files.LOG_FILE).is_file())  # the log its crawl wrote
        await self.data('DELETE', f"/api/jobs/{job['id']}")  # history now: it may go
        self.assertFalse(self.job_dir(job['id']).exists())

    async def test_one_is_stopped_from_here_as_one_started_here_is(self):
        process = await self.start_elsewhere('endless')
        job = await self.taken_in()
        asked = await self.data('POST', f"/api/jobs/{job['id']}/stop")
        self.assertEqual((asked['state'], asked['stopping']), ('running', True))
        self.assertTrue((self.job_dir(job['id']) / files.STOP_FILE).exists())
        done = await self.until_ended(job['id'])
        self.assertEqual((done['state'], done['reason']), (STOPPED, 'shutdown'))
        self.assertEqual(await asyncio.wait_for(process.wait(), 60), 0)
        self.assertFalse((self.job_dir(job['id']) / files.STOP_FILE).exists())

    async def test_one_killed_without_a_word_is_failed_with_what_it_had(self):
        process = await self.start_elsewhere('endless')
        job = await self.taken_in()
        await self.until_seen(job['id'], pages=1)
        os.kill(job['pid'], KILL)  # the crawl itself: no goodbye, no final snapshot
        await asyncio.wait_for(process.wait(), 60)
        done = await self.until_ended(job['id'])
        self.assertEqual((done['state'], done['reason'], done['exit_code']), ('failed', None, None))
        self.assertGreaterEqual(done['counts']['pages'], 1)  # as its last snapshot said


class TestACrawlThatRanBeforeTheUi(_CrawlsFromElsewhere):
    """The UI started after the crawl: what ran overnight is history from the start."""

    async def asyncSetUp(self):
        pass  # a test starts the UI when it says so

    async def asyncTearDown(self):
        await self.end_the_crawls()
        if hasattr(self, 'client'):  # whatever a test came to, the UI is closed if it was opened
            await _UiCase.asyncTearDown(self)

    async def test_what_ran_before_the_ui_is_history_once_it_starts(self):
        process = await self.start_elsewhere('site')
        self.assertEqual(await asyncio.wait_for(process.wait(), 120), 0)
        [job_dir] = [path for path in (self.project / '.aiofox' / 'jobs').iterdir() if path.is_dir()]
        self.client = await self.serve(self.ui_settings())
        await self.login()
        listed = await self.data('GET', '/api/jobs')
        self.assertEqual([(job['id'], job['source'], job['state']) for job in listed['records']],
                         [(job_dir.name, 'external', FINISHED)])
        detail = await self.detail(job_dir.name)
        self.assertGreaterEqual(detail['counts']['items'], 3)
        self.assertTrue(any(self.base in line for line in detail['log']['lines']), detail['log']['lines'][-5:])


