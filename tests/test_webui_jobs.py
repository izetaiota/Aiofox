"""The jobs of the Web UI on their own: what a job remembers, reading what a crawl wrote,
the manager over directories that are already there, and the spiders of a project."""
import asyncio
import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from aiofox.libs.webui import files
from aiofox.libs.webui import jobs as module
from aiofox.libs.webui.jobs import (
    FAILED, FINISHED, RUNNING, STOPPED, Job, JobError, JobLive, JobManager, JobNotFound,
    JobStillRunning, pid_alive,
)

SETTINGS_PY = "BOT_NAME = 'demo'\nSPIDER_MODULES = ['spiders']\nNEWSPIDER_MODULE = 'spiders'\n"

SPIDERS = '''from aiofox.http import Request
from aiofox.spider import Spider


class SiteSpider(Spider):
    """Crawls `pages` pages of the site at `start`, following two links of each: it ends."""

    name = 'site'

    def __init__(self, start=None, pages='3', **kwargs):
        super().__init__(start_urls=[f'{start}/list?n={n}' for n in range(int(pages))], **kwargs)
        self.start = start
        self.pages = int(pages)

    async def parse(self, response):
        yield {'url': response.url, 'title': response.css('h1::text').get()}
        for href in response.css('a::attr(href)').getall()[:2]:
            yield Request(response.urljoin(href))


class EndlessSpider(Spider):
    """Crawls one page, then stays open until it is stopped."""

    name = 'endless'
    custom_settings = {'SPIDER_IDLE': True}

    def __init__(self, start=None, **kwargs):
        super().__init__(start_urls=[f'{start}/list'], **kwargs)

    async def parse(self, response):
        yield {'url': response.url}
'''


def make_project(root: Path, spiders: str = SPIDERS) -> Path:
    """A project as small as a command takes: the three files it looks for, and its spiders."""
    (root / 'spiders').mkdir(parents=True)
    (root / 'aiofox.cfg').write_text('[settings]\ndefault = settings\n', encoding='utf-8')
    (root / 'settings.py').write_text(SETTINGS_PY, encoding='utf-8')
    (root / 'spiders' / '__init__.py').write_text('', encoding='utf-8')
    (root / 'spiders' / 'site.py').write_text(spiders, encoding='utf-8')
    return root


def ended_pid() -> int:
    """The pid of a process that is over."""
    process = subprocess.Popen([sys.executable, '-c', 'pass'])
    try:
        process.wait(timeout=60)
    except subprocess.TimeoutExpired:
        process.kill()
        raise AssertionError('a Python that only passes did not end')
    return process.pid


class TestJob(unittest.TestCase):

    def test_what_a_file_lacks_or_misstates_is_taken_as_its_default(self):
        self.assertEqual(Job.from_dict({}), Job(id='', spider='', source=files.EXTERNAL_SOURCE, started=''))
        damaged = {'id': 12, 'spider': None, 'state': 'over', 'pid': '4311', 'args': 'a=b', 'settings': None,
                   'command': 'aiofox', 'argv': {'run': 1}, 'loglevel': 4, 'ended': '', 'cwd': 'c', 'counts': [1]}
        self.assertEqual(Job.from_dict(damaged), Job(id='12', spider='None', source=files.EXTERNAL_SOURCE,
                                                     started='', loglevel='4', cwd='c'))

    def test_a_job_comes_back_from_its_file_as_it_went_in(self):
        job = Job('20260102-030405-site-ab12', 'site', files.UI_SOURCE, files.now(), state=FINISHED, pid=4311,
                  ended='2026-01-02T03:04:09.000000+00:00', exit_code=0, args={'pages': '4'},
                  settings={'DOWNLOAD_DELAY': '1'}, loglevel='debug', command=['aiofox', 'run', 'site'],
                  cwd='C:\\demo', counts={'pages': 4, 'items': 4, 'item_dropped': 0, 'failed': 0})
        self.assertEqual(Job.from_dict(job.to_dict()), job)


class TestPairs(unittest.TestCase):

    def test_values_become_what_the_command_line_takes(self):
        self.assertEqual(module._pairs('args', {'a': True, 'b': None, 'c': 1.5, 'd': [1, 2]}),
                         {'a': 'True', 'c': '1.5', 'd': '[1, 2]'})
        self.assertEqual(module._pairs('args', None), {})

    def test_what_is_no_object_or_has_no_name_is_refused(self):
        for bad in ('a=b', ['a'], 12, {'a b': 1}, {'': 1}, {'a=b': 1}, {'1a': 1}, {3: 1}):
            with self.subTest(bad=bad), self.assertRaises(ValueError):
                module._pairs('args', bad)


class TestPidAlive(unittest.TestCase):

    def test_this_process_runs_and_nobody_has_the_id_zero(self):
        self.assertTrue(pid_alive(os.getpid()))
        self.assertFalse(pid_alive(0))
        self.assertFalse(pid_alive(-1))

    def test_a_process_that_ended_does_not(self):
        self.assertFalse(pid_alive(ended_pid()))


# -- reading what a job wrote ------------------------------------------------------


class TestJobLive(unittest.TestCase):

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.directory = Path(self.tmp.name)
        self.live = JobLive()

    def append(self, data):
        with open(self.directory / files.LOG_FILE, 'ab') as handle:
            handle.write(data if isinstance(data, bytes) else data.encode('utf-8'))

    def test_what_is_appended_is_read_once_and_the_rest_of_a_line_waits_for_its_end(self):
        self.assertFalse(self.live.poll(self.directory))  # nothing there yet
        self.append('one\ntwo')
        self.assertTrue(self.live.poll(self.directory))
        self.assertEqual((self.live.line_count, list(self.live.lines)), (1, ['one']))
        self.append('-more\nthree\r\n')
        self.assertTrue(self.live.poll(self.directory))
        self.assertEqual((self.live.line_count, list(self.live.lines)), (3, ['one', 'two-more', 'three']))
        self.assertFalse(self.live.poll(self.directory))

    def test_a_character_cut_in_two_by_the_writer_is_read_whole(self):
        self.append('café'.encode('utf-8')[:4])
        self.live.poll(self.directory)
        self.append(b'\xa9\n')
        self.live.poll(self.directory)
        self.assertEqual(list(self.live.lines), ['café'])

    def test_bytes_that_are_no_text_do_not_stop_the_reading(self):
        self.append(b'a \xff\xfe b\nok\n')
        self.live.poll(self.directory)
        self.assertEqual([line.replace('\ufffd', '?') for line in self.live.lines], ['a ?? b', 'ok'])

    def test_color_codes_are_dropped(self):
        self.append(b'\x1b[32m2026\x1b[0m [a] \x1b[1m\x1b[33mtext\x1b[0m\x1b[K\n')
        self.live.poll(self.directory)
        self.assertEqual(list(self.live.lines), ['2026 [a] text'])

    def test_a_log_written_anew_goes_on_counting_and_keeps_what_it_held(self):
        self.append(''.join(f'line {n}\n' for n in range(5)))
        self.live.poll(self.directory)
        (self.directory / files.LOG_FILE).write_text('a\nb\n', encoding='utf-8')  # rotated
        self.assertTrue(self.live.poll(self.directory))
        self.assertEqual(self.live.lines_after(0),
                         (0, 7, ['line 0', 'line 1', 'line 2', 'line 3', 'line 4', 'a', 'b']))
        self.assertEqual(self.live.lines_after(4), (4, 7, ['line 4', 'a', 'b']))

    def test_lines_nobody_holds_any_more_are_not_made_up(self):
        with patch.object(module, 'LOG_LINES', 3):
            self.live = JobLive()
        self.append('1\n2\n3\n4\n')
        self.live.poll(self.directory)
        self.assertEqual(self.live.lines_after(0), (1, 4, ['2', '3', '4']))  # the first is gone, and it says so
        self.assertEqual(self.live.lines_after(9), (4, 4, []))

    def test_a_huge_log_is_read_in_pieces(self):
        with patch.object(module, 'CHUNK', 30):
            self.append(''.join(f'{n:03d}\n' for n in range(20)))
            first, more = self.live.poll(self.directory), self.live.poll(self.directory)
            while self.live.poll(self.directory):
                pass
        self.assertEqual((first, more), (True, True))
        self.assertEqual((self.live.line_count, list(self.live.lines)), (20, [f'{n:03d}' for n in range(20)]))

    def items_file(self, *items):
        with open(self.directory / files.ITEMS_FILE, 'w', encoding='utf-8') as handle:
            handle.write(''.join(json.dumps(item) + '\n' for item in items))

    def test_items_are_counted_and_only_json_objects_are_items(self):
        with open(self.directory / files.ITEMS_FILE, 'w', encoding='utf-8') as handle:
            handle.write('not json\n{"n": 1}\n[1, 2]\n{"n": 2}\n')
        self.assertTrue(self.live.poll(self.directory))
        self.assertEqual((self.live.item_count, list(self.live.items)), (2, [{'n': 1}, {'n': 2}]))
        self.assertEqual(self.live.items_after(1), (1, 2, [{'n': 2}]))

    def test_the_latest_items_keep_their_numbers_when_their_file_is_written_anew(self):
        # the crawl keeps the latest items by writing their file anew from them (see WebReporter)
        with patch.object(module, 'ITEMS', 2):
            self.live = JobLive()
            self.items_file({'n': 0}, {'n': 1}, {'n': 2}, {'n': 3})
            self.live.poll(self.directory)
            self.assertEqual((self.live.item_count, list(self.live.items)), (4, [{'n': 2}, {'n': 3}]))
            self.items_file({'n': 2}, {'n': 3}, {'n': 4})
            self.assertTrue(self.live.poll(self.directory))
            self.assertEqual((self.live.item_count, list(self.live.items)), (5, [{'n': 3}, {'n': 4}]))
            self.assertEqual(self.live.items_after(4), (4, 5, [{'n': 4}]))  # the one item that is news
            self.assertFalse(self.live.poll(self.directory))

    def test_a_new_snapshot_is_news_once(self):
        status = self.directory / files.STATUS_FILE
        self.assertFalse(self.live.poll(self.directory))
        status.write_text('{"state": "running", "pages": 1}', encoding='utf-8')
        self.assertTrue(self.live.poll(self.directory))
        self.assertEqual(self.live.status, {'state': 'running', 'pages': 1})
        self.assertFalse(self.live.poll(self.directory))
        status.write_text('{"state": "running", "pages": 2}', encoding='utf-8')
        self.assertTrue(self.live.poll(self.directory))
        self.assertEqual(self.live.status['pages'], 2)

    def test_standing_at_the_end_keeps_the_tail_of_a_job_that_is_over(self):
        self.append(''.join(f'line {n}\n' for n in range(1200)))
        self.items_file(*({'n': n} for n in range(5)))
        self.live.seek_end(self.directory)
        self.assertEqual((self.live.line_count, len(self.live.lines)), (1200, module.LOG_TAIL))
        self.assertEqual(self.live.lines_after(1199), (1199, 1200, ['line 1199']))
        self.assertEqual((self.live.item_count, len(self.live.items)), (5, 5))
        self.assertFalse(self.live.poll(self.directory))

    def test_readers_are_woken_once_per_change_and_no_more_once_gone(self):
        queue = self.live.subscribe()
        self.live.wake()
        self.live.wake()
        self.assertEqual(queue.qsize(), 1)
        self.live.unsubscribe(queue)
        self.live.wake()
        self.assertEqual(queue.qsize(), 1)


# -- the manager over what is there ------------------------------------------------


class TestJobManagerOverDirectories(unittest.IsolatedAsyncioTestCase):

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        (self.root / 'project').mkdir()
        self.manager = JobManager(self.root / 'jobs', self.root / 'project', keep=3)

    def make(self, job_id, *, state=RUNNING, snapshot=None, pid=None, spider='site',
             source=files.UI_SOURCE, started='2026-01-02T03:04:05.000+00:00', **extra):
        """A job directory as the UI or a crawl leaves it. ``snapshot`` is what its status
        file says; None leaves the file out, as a crawl that never opened its spider does."""
        path = self.manager.directory / job_id
        path.mkdir(parents=True)
        files.write_json(path / files.JOB_FILE, {'id': job_id, 'spider': spider, 'source': source,
                                                 'started': started, 'state': state, 'pid': pid, **extra})
        if snapshot is not None:
            files.write_json(path / files.STATUS_FILE, {'pid': pid, **snapshot})
        return path

    CLOSED = {'state': 'closed', 'summary': {'pages': 3, 'items': 2, 'item_dropped': 1, 'failed': 0},
              'log': {'ERROR': 1}, 'stats': {'response_received_count': 3}}
    COUNTS = {'pages': 3, 'items': 2, 'item_dropped': 1, 'failed': 0}

    async def test_jobs_that_are_over_are_history_the_latest_first(self):
        self.make('a-site-0001', state=FINISHED, counts=self.COUNTS)
        self.make('b-site-0002', state=FAILED, started='2026-01-03T03:04:05.000+00:00', exit_code=1,
                  spider='other')
        self.manager.load()
        jobs = self.manager.find()
        self.assertEqual([job.id for job in jobs], ['b-site-0002', 'a-site-0001'])
        summary = self.manager.summary(jobs[1])
        self.assertEqual((summary['counts'], summary['exit_code']), (self.COUNTS, None))
        self.assertEqual([job.id for job in self.manager.find(state=FAILED)], ['b-site-0002'])
        self.assertEqual(self.manager.find(spider='other')[0].id, 'b-site-0002')
        self.assertEqual(self.manager.find(state=RUNNING), [])

    async def test_a_running_job_whose_process_is_gone_is_over(self):
        self.manager.keep = 10
        gone = ended_pid()
        self.make('finished-1', pid=gone, snapshot={**self.CLOSED, 'reason': 'finished',
                                                    'updated': '2026-01-02T03:05:00.000+00:00'})
        self.make('stopped-1', pid=gone, snapshot={**self.CLOSED, 'reason': 'shutdown'})
        self.make('cancelled-1', pid=gone, snapshot={**self.CLOSED, 'reason': 'cancelled'})
        self.make('nothing-1', pid=gone)  # the crawl never opened its spider: there is no snapshot
        self.manager.load()
        self.assertEqual({job.id: job.state for job in self.manager.find()},
                         {'finished-1': FINISHED, 'stopped-1': STOPPED, 'cancelled-1': FAILED,
                          'nothing-1': FAILED})
        for job in self.manager.find():
            self.assertEqual(job.exit_code, None)
            self.assertIsNotNone(job.ended)
        self.assertEqual(self.manager.get('finished-1').ended, '2026-01-02T03:05:00.000+00:00')  # as its crawl said
        self.assertEqual(self.manager.get('finished-1').counts, self.COUNTS)

    async def test_a_running_job_whose_process_runs_is_followed(self):
        self.make('mine-1', pid=os.getpid(), snapshot={'state': 'running', 'summary': {'pages': 1}})
        self.manager.load()
        job = self.manager.get('mine-1')
        self.assertEqual(job.state, RUNNING)
        self.manager.tick()
        self.assertEqual(self.manager.status(job)['summary']['pages'], 1)
        with open(self.manager.directory / 'mine-1' / files.LOG_FILE, 'w', encoding='utf-8') as handle:
            handle.write('line\n')
        self.manager.tick()
        self.assertEqual(list(self.manager.live['mine-1'].lines), ['line'])

    async def test_the_overview_counts_what_runs_and_what_ended_today(self):
        now = files.now()
        self.make('running-1', pid=os.getpid(), snapshot={'state': 'running'})
        self.make('old-1', state=FINISHED, started='2026-01-02T03:04:05.000+00:00', counts=self.COUNTS)
        self.make('done-1', state=FINISHED, started=now, ended=now, counts=self.COUNTS)
        self.make('gone-1', pid=ended_pid(), snapshot={**self.CLOSED, 'reason': 'shutdown', 'updated': now})
        self.manager.load()
        self.assertEqual(self.manager.overview(),
                         {'running': 1, 'today': {'finished': 1, 'failed': 0, 'stopped': 1},
                          'pages_today': 6, 'items_today': 4})

    async def test_a_closed_crawl_whose_process_lingers_is_over_after_a_grace(self):
        # a process that did not wait for its child may keep its pid around a while
        self.make('lingering-1', pid=os.getpid(), snapshot={**self.CLOSED, 'reason': 'finished'})
        with patch.object(module, 'ZOMBIE_GRACE', 0.2):
            self.manager.load()
            self.assertEqual(self.manager.get('lingering-1').state, RUNNING)
            self.manager.tick()
            self.assertEqual(self.manager.get('lingering-1').state, RUNNING)
            await asyncio.sleep(0.25)
            self.manager.tick()
        self.assertEqual(self.manager.get('lingering-1').state, FINISHED)

    async def test_what_was_asked_to_stop_is_stopped_and_the_stop_file_goes(self):
        path = self.make('asked-1', pid=ended_pid(), snapshot={**self.CLOSED, 'reason': 'shutdown'})
        (path / files.STOP_FILE).touch()
        self.manager.load()
        self.assertEqual(self.manager.get('asked-1').state, STOPPED)
        self.assertFalse((path / files.STOP_FILE).exists())

    async def test_a_running_job_that_nothing_can_say_more_of_is_over(self):
        self.make('nobody-1')  # no pid anywhere
        self.manager.load()
        self.assertEqual(self.manager.get('nobody-1').state, FAILED)

    async def test_only_whole_job_files_are_taken_in(self):
        directory = self.manager.directory
        directory.mkdir(parents=True)
        (directory / 'broken-1').mkdir()
        (directory / 'broken-1' / files.JOB_FILE).write_text('{not json', encoding='utf-8')
        (directory / 'other-id').mkdir()
        files.write_json(directory / 'other-id' / files.JOB_FILE, {'id': 'not-the-directory', 'spider': 'site'})
        (directory / 'nameless-1').mkdir()
        files.write_json(directory / 'nameless-1' / files.JOB_FILE, {'id': 'nameless-1', 'spider': ''})
        self.make('fine-1', state=FINISHED)
        self.manager.load()
        self.assertEqual([job.id for job in self.manager.find()], ['fine-1'])

    async def test_the_oldest_jobs_are_dropped_past_the_number_kept(self):
        for n in range(5):
            self.make(f'{n}-site-000{n}', state=FINISHED, started=f'2026-01-0{n + 1}T03:04:05.000+00:00')
        self.manager.load()
        self.assertEqual(sorted(job.id for job in self.manager.find()), ['2-site-0002', '3-site-0003', '4-site-0004'])
        self.assertEqual(sorted(path.name for path in self.manager.directory.iterdir()),
                         ['2-site-0002', '3-site-0003', '4-site-0004'])

    async def test_what_may_be_deleted(self):
        self.make('over-1', state=FINISHED)
        self.make('going-1', pid=os.getpid(), snapshot={'state': 'running'})
        self.manager.load()
        with self.assertRaises(JobStillRunning):
            self.manager.delete('going-1')
        self.manager.delete('over-1')
        self.assertFalse((self.manager.directory / 'over-1').exists())
        self.assertEqual(self.manager.clear(), 0)  # the running one stays
        with self.assertRaises(JobNotFound):
            self.manager.delete('over-1')
        files.write_json(self.manager.directory / 'going-1' / files.STATUS_FILE,
                         {'pid': ended_pid(), **self.CLOSED, 'reason': 'shutdown'})
        self.manager.tick()
        self.assertEqual(self.manager.get('going-1').state, STOPPED)
        self.assertEqual(self.manager.clear(), 1)
        self.assertEqual((self.manager.find(), list(self.manager.directory.iterdir())), ([], []))

    async def test_a_crawl_that_is_asked_for_wrongly_starts_nothing(self):
        for spider, args, settings, loglevel in (('my spider', None, None, None), ('', None, None, None),
                                                 ('--help', None, None, None), ('site', 'a=1', None, None),
                                                 ('site', {'a b': 1}, None, None), ('site', None, {'x=y': 1}, None),
                                                 ('site', None, None, 'loud')):
            with self.subTest(spider=spider, args=args, settings=settings, loglevel=loglevel):
                with self.assertRaises(ValueError):
                    await self.manager.start(spider, args, settings, loglevel)
        self.assertEqual(self.manager.find(), [])
        self.assertFalse(self.manager.directory.exists())

    async def test_a_crawl_that_cannot_start_is_a_job_that_failed(self):
        self.manager.python = str(self.root / 'no-such-python')
        with self.assertRaises(JobError):
            await self.manager.start('site')
        job, = self.manager.find()
        self.assertEqual((job.state, job.spider, job.pid), (FAILED, 'site', None))
        self.assertEqual(files.read_json(self.manager.directory / job.id / files.JOB_FILE)['state'], FAILED)

    async def test_only_jobs_started_here_run_again(self):
        self.make('theirs-1', state=FINISHED, source=files.EXTERNAL_SOURCE)
        self.manager.load()
        with self.assertRaises(JobError):
            await self.manager.rerun('theirs-1')
        with self.assertRaises(JobNotFound):
            await self.manager.rerun('nope')

    async def test_pages_of_a_log(self):
        path = self.make('logged-1', state=FINISHED)
        (path / files.LOG_FILE).write_text(''.join(f'line {n}\n' for n in range(10)), encoding='utf-8')
        self.manager.load()
        self.assertEqual(self.manager.log_page('logged-1', limit=3),
                         {'first': 7, 'total': 10, 'lines': ['line 7', 'line 8', 'line 9']})
        self.assertEqual(self.manager.log_page('logged-1', before=3, limit=10)['lines'], ['line 0', 'line 1', 'line 2'])
        self.assertEqual(self.manager.log_page('logged-1', before=99, limit=2)['lines'], ['line 8', 'line 9'])
        self.assertEqual(self.manager.log_page('logged-1', limit=0)['lines'], ['line 9'])
        detail = self.manager.detail('logged-1')
        self.assertEqual((detail['log']['first'], len(detail['log']['lines']), detail['directory']),
                         (0, 10, str(path)))
        self.assertEqual((detail['items'], detail['stats']), ([], {}))


class TestWatching(unittest.IsolatedAsyncioTestCase):
    """``watch``: the loop behind ``tick``, and ``close``, which ends the looking after the jobs."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.manager = JobManager(self.root / 'jobs', self.root, poll_interval=0.01)
        self.manager.directory.mkdir()

    async def test_watching_takes_in_what_is_there_and_follows_it_until_it_is_cancelled(self):
        path = self.manager.directory / 'mine-1'
        path.mkdir()
        files.write_json(path / files.JOB_FILE, {'id': 'mine-1', 'spider': 'site', 'state': RUNNING})
        files.write_json(path / files.STATUS_FILE, {'pid': os.getpid(), 'state': 'running'})
        self.manager.load()
        watcher = asyncio.create_task(self.manager.watch())
        try:
            with open(path / files.LOG_FILE, 'w', encoding='utf-8') as handle:
                handle.write('line\n')
            files.write_json(path / files.STATUS_FILE, {'pid': ended_pid(), 'state': 'closed', 'reason': 'finished'})
            for _ in range(100):
                await asyncio.sleep(0.01)
                if self.manager.get('mine-1').state != RUNNING:
                    break
        finally:
            watcher.cancel()
            with self.assertRaises(asyncio.CancelledError):
                await watcher
        job = self.manager.get('mine-1')
        self.assertEqual((job.state, list(self.manager.live['mine-1'].lines)), (FINISHED, ['line']))

    async def test_closing_ends_what_the_manager_started_but_no_crawl(self):
        self.manager._spawn(asyncio.sleep(60))
        self.assertEqual(len(self.manager.tasks), 1)
        await self.manager.close()
        self.assertEqual(self.manager.tasks, set())


# -- the spiders of a project ------------------------------------------------------


class TestSpidersOfAProject(unittest.IsolatedAsyncioTestCase):

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)

    async def test_the_project_is_asked_once_and_the_answer_stands_a_moment(self):
        manager = JobManager(self.root / 'jobs', make_project(self.root / 'demo'))
        self.assertEqual(await manager.spiders(), (('endless', 'site'), None))
        with patch.object(manager, '_list_spiders', wraps=manager._list_spiders) as listing:
            self.assertEqual(await manager.spiders(), (('endless', 'site'), None))
        listing.assert_not_called()

    async def test_what_goes_wrong_is_said(self):
        empty = self.root / 'empty'
        empty.mkdir()
        manager = JobManager(self.root / 'jobs', empty, python=str(self.root / 'no-such-python'))
        names, error = await manager.spiders()
        self.assertEqual(names, ())
        self.assertIn('could not start', error)
        manager.python = sys.executable
        with patch.object(module, 'SPIDER_CACHE_SECONDS', 0.0):  # outside a project, aiofox list is refused
            names, error = await manager.spiders()
            self.assertEqual(names, ())
            self.assertTrue(error)
            manager.project = make_project(self.root / 'demo')
            self.assertEqual(await manager.spiders(), (('endless', 'site'), None))
