"""The Web UI as a whole: its account, where its requests may come from, crawls it starts
and reads back while they run, the event stream, its pages, and ``aiofox web`` in a process
of its own."""
import argparse
import asyncio
import json
import os
import re
import subprocess
import sys
import tempfile
import threading
import time
import unittest
import urllib.error
import urllib.request
from pathlib import Path
from unittest.mock import patch

import aiofox
from aiohttp.test_utils import TestClient, TestServer

from aiofox.cmdline import _get_commands_dict
from aiofox.commands import web as web_command
from aiofox.exceptions import UsageError
from aiofox.libs.webui import app as app_module
from aiofox.libs.webui import auth as auth_module
from aiofox.libs.webui import files
from aiofox.libs.webui.app import INFO, MANAGER, create_app
from aiofox.libs.webui.auth import COOKIE
from aiofox.libs.webui.jobs import pid_alive
from aiofox.settings import Settings, default_settings
from aiofox.utils.common import closest_aiofox_cfg
from test_crawl_e2e import _Handler, _Server
from test_webui_jobs import make_project

FAST = {'TASK_BEAT_IDLE_SLEEP': 0.1}  # the crawl notices that it is idle sooner than once a second
SENT = {'TASK_BEAT_IDLE_SLEEP': '0.1'}  # the same, as the command line takes it
LEVELS = ('TRACE', 'DEBUG', 'INFO', 'SUCCESS', 'WARNING', 'ERROR', 'CRITICAL')


async def events(response):
    """The events of a stream, as (name, data), until it ends."""
    name, data = None, []
    while True:
        line = await response.content.readline()
        if not line:
            return
        line = line.decode('utf-8').rstrip('\n')
        if line.startswith('event: '):
            name = line[7:]
        elif line.startswith('data: '):
            data.append(line[6:])
        elif not line and data:
            yield name, json.loads('\n'.join(data))
            name, data = None, []


class _UiCase(unittest.IsolatedAsyncioTestCase):
    """A project with spiders, the site they crawl, and the UI served for it without a password."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.project = make_project(Path(self.tmp.name).resolve() / 'demo')
        self.server = _Server(('127.0.0.1', 0), _Handler)
        threading.Thread(target=self.server.serve_forever, daemon=True).start()
        self.addCleanup(self.server.server_close)
        self.addCleanup(self.server.shutdown)
        self.base = f'http://127.0.0.1:{self.server.server_port}'
        self.token = None

    async def asyncSetUp(self):
        self.client = await self.serve(self.ui_settings())

    async def asyncTearDown(self):
        """Whatever a test came to, its crawls are over before their files are removed."""
        manager = self.manager()
        for job in manager.find(state='running'):
            await manager.stop(job.id)
        deadline = time.monotonic() + 60
        while manager.find(state='running') and time.monotonic() < deadline:
            await asyncio.sleep(0.2)
        for process in manager.processes.values():
            if process.returncode is None:
                process.kill()
                await process.wait()

    def ui_settings(self, **settings):
        """What ``aiofox web`` is given in this project: the project's settings, and whatever else.
        A password is not among them unless a test says so: here nobody is asked for one."""
        return Settings({'BOT_NAME': 'demo', 'WEB_PASSWORD': '', **settings})

    def manager(self):
        return self.client.server.app[MANAGER]

    async def serve(self, settings: Settings) -> TestClient:
        client = TestClient(TestServer(create_app(settings, self.project)))
        await client.start_server()
        self.addAsyncCleanup(client.close)
        return client

    async def call(self, method, path, *, logged_in=True, **request):
        """(status, envelope) of a request to the API."""
        headers = dict(request.pop('headers', {}))
        if logged_in and self.token:
            headers.setdefault('Authorization', self.token)
        response = await self.client.request(method, path, headers=headers, **request)
        return response.status, await response.json(content_type=None)

    async def data(self, method, path, status=200, **request):
        """What a request to the API answers with, once it is checked to have gone as meant."""
        got, envelope = await self.call(method, path, **request)
        self.assertEqual(got, status, envelope)
        self.assertEqual(envelope['code'], status)
        if status == 200:
            self.assertEqual(envelope['msg'], 'ok')
        return envelope['data']

    async def login(self, user_name='', password=''):
        response = await self.client.post('/api/auth/login', json={'userName': user_name, 'password': password})
        envelope = await response.json(content_type=None)
        self.login_cookie = response.headers.get('Set-Cookie', '')
        self.token = envelope['data']['token'] if response.status == 200 else None
        return response.status, envelope

    async def start(self, spider='site', **body):
        """Start a crawl of the site; return what the API says of the new job."""
        body = {'spider': spider, 'args': {'start': self.base}, 'settings': FAST, **body}
        return await self.data('POST', '/api/jobs', json=body)

    async def detail(self, job_id):
        return await self.data('GET', f'/api/jobs/{job_id}')

    async def until_ended(self, job_id, timeout=120):
        """The job's detail once its crawl is over."""
        deadline = time.monotonic() + timeout
        detail = None
        while time.monotonic() < deadline:
            detail = await self.detail(job_id)
            if detail['state'] != 'running':
                return detail
            await asyncio.sleep(0.2)
        tail = '\n'.join(detail['log']['lines'][-8:])
        self.fail(f'the crawl of {job_id} did not end in {timeout} s:\n{tail}')

    async def until_seen(self, job_id, **at_least):
        """The job's detail once its numbers are at least ``at_least``, while it runs."""
        deadline = time.monotonic() + 60
        while time.monotonic() < deadline:
            detail = await self.detail(job_id)
            if all(detail['counts'].get(key, 0) >= value for key, value in at_least.items()):
                return detail
            await asyncio.sleep(0.1)
        self.fail(f'the crawl of {job_id} did not get to {at_least} in time')

    def job_dir(self, job_id):
        return self.project / '.aiofox' / 'jobs' / job_id

    def log_file(self, job_id):
        """The crawl's log: its text, and its lines as the UI shows them."""
        raw = (self.job_dir(job_id) / files.LOG_FILE).read_bytes().decode('utf-8')
        return raw, [line.rstrip('\r') for line in raw.split('\n')[:-1]]

    def static(self, *built):
        """A place with a built front end in it: (name, content) of its files."""
        directory = Path(self.tmp.name) / 'static'
        directory.mkdir(exist_ok=True)
        for name, content in built:
            path = directory / name
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(content, encoding='utf-8')
        return directory


# -- the account -------------------------------------------------------------------


class TestTheAccount(_UiCase):

    async def test_nothing_but_the_login_is_open_to_a_visitor(self):
        status, envelope = await self.call('GET', '/api/jobs')
        self.assertEqual((status, envelope), (401, {'code': 401, 'msg': 'not logged in', 'data': None}))
        status, envelope = await self.call('GET', '/api/jobs/some-job/events')
        self.assertEqual(status, 401)
        self.assertEqual(await self.data('GET', '/api/auth/status'),
                         {'authRequired': False, 'defaultLogin': False})
        self.assertEqual(await self.data('GET', '/api/user/info', status=401), None)

    async def test_without_a_password_every_login_is_one(self):
        status, envelope = await self.login()
        self.assertEqual((status, envelope['data']['token']), (200, self.token))
        self.assertIn(f'{COOKIE}={self.token}; HttpOnly; Path=/; SameSite=Strict', self.login_cookie)
        self.assertNotIn('secure', self.login_cookie.lower())  # the UI is http, on this machine
        self.assertEqual((await self.data('GET', '/api/user/info'))['userName'], 'aiofox')

    async def test_the_token_goes_with_the_header_and_in_a_cookie_the_page_cannot_read(self):
        await self.login()
        cookies = self.client.session.cookie_jar.filter_cookies(self.client.make_url('/'))
        self.assertEqual(cookies[COOKIE].value, self.token)
        self.assertIn('HttpOnly', self.login_cookie)  # no script of the page reads it
        self.assertIn('SameSite=Strict', self.login_cookie)  # and another site's page does not bring it along
        response = await self.client.get('/api/user/info')  # the cookie alone carries the login
        self.assertEqual(response.status, 200)
        for header in (f'Bearer {self.token}', self.token):
            response = await self.client.get('/api/user/info', headers={'Authorization': header})
            self.assertEqual(response.status, 200)

    async def test_what_it_says_of_the_user_and_of_itself(self):
        await self.login()
        user = await self.data('GET', '/api/user/info')
        self.assertEqual((user['userName'], user['roles'], user['buttons'], user['email']),
                         ('aiofox', ['R_SUPER'], [], ''))
        info = await self.data('GET', '/api/system/info')
        self.assertEqual((info['version'], info['bot_name'], info['auth_required'], info['local']),
                         (aiofox.__version__, 'demo', False, True))
        self.assertEqual((info['project'], info['jobs_dir']),
                         (str(self.project), str(self.project / '.aiofox' / 'jobs')))
        self.assertRegex(info['started'], r'^\d{4}-\d{2}-\d{2}T')

    async def test_a_token_nobody_handed_out_is_no_login(self):
        response = await self.client.get('/api/jobs', headers={'Authorization': 'made-up'})
        self.assertEqual(response.status, 401)

    async def test_logging_out_ends_the_login(self):
        await self.login()
        self.assertIsNone(await self.data('POST', '/api/auth/logout'))
        status, _ = await self.call('GET', '/api/jobs')
        self.assertEqual(status, 401)
        response = await self.client.get('/api/jobs')  # and the cookie went with it
        self.assertEqual(response.status, 401)
        cookies = self.client.session.cookie_jar.filter_cookies(self.client.make_url('/'))
        self.assertNotIn(COOKIE, cookies)


class TestTheAccountWithAPassword(_UiCase):

    async def asyncSetUp(self):
        self.client = await self.serve(self.ui_settings(WEB_PASSWORD='secret', WEB_USERNAME='operator'))

    async def test_a_password_is_asked_for_and_a_wrong_one_is_refused_slowly(self):
        self.assertEqual(await self.data('GET', '/api/auth/status'),
                         {'authRequired': True, 'defaultLogin': False})
        with patch.object(auth_module, 'DELAY', 0.05):
            started = time.monotonic()
            for user_name, password in (('operator', 'nope'), ('nobody', 'secret'), ('', '')):
                with self.subTest(user_name=user_name):
                    status, envelope = await self.login(user_name, password)
                    self.assertEqual((status, envelope),
                                     (400, {'code': 400, 'msg': 'wrong username or password', 'data': None}))
                    self.assertIsNone(self.token)
            self.assertGreaterEqual(time.monotonic() - started, 3 * 0.05)  # guessing stays slow
            self.assertEqual(self.login_cookie, '')
        status, envelope = await self.login('operator', 'secret')
        self.assertEqual(status, 200)
        self.assertTrue(envelope['data']['token'])
        self.assertEqual((await self.data('GET', '/api/user/info'))['userName'], 'operator')

    async def test_a_login_that_ran_out_is_no_login(self):
        await self.login('operator', 'secret')
        self.client.server.app[app_module.AUTH].tokens[self.token] = time.monotonic() - 1  # half a day later
        status, _ = await self.call('GET', '/api/jobs')
        self.assertEqual(status, 401)


class TestTheDefaultLogin(_UiCase):
    """A project that says nothing of an account: aiofox / aiofox, which the pages are told."""

    async def asyncSetUp(self):
        self.client = await self.serve(Settings({'BOT_NAME': 'demo'}))

    async def test_the_account_every_aiofox_starts_with(self):
        self.assertEqual((default_settings.WEB_USERNAME, default_settings.WEB_PASSWORD),
                         (auth_module.DEFAULT_USERNAME, auth_module.DEFAULT_PASSWORD))
        status = await self.data('GET', '/api/auth/status')
        self.assertEqual(status, {'authRequired': True, 'defaultLogin': True})
        with patch.object(auth_module, 'DELAY', 0):  # three wrong logins, and no time lost on them
            for user_name, password in (('', ''), ('aiofox', ''), ('admin', 'admin')):
                with self.subTest(user_name=user_name, password=password):
                    status, _ = await self.login(user_name, password)
                    self.assertEqual(status, 400)
        status, _ = await self.login(auth_module.DEFAULT_USERNAME, auth_module.DEFAULT_PASSWORD)
        self.assertEqual(status, 200)
        self.assertEqual((await self.data('GET', '/api/user/info'))['userName'], 'aiofox')

    async def test_an_account_of_the_project_own_is_not_said_to_be_the_default(self):
        for settings, asked in (({'WEB_PASSWORD': 'of-my-own'}, True), ({'WEB_USERNAME': 'someone'}, True),
                                ({'WEB_USERNAME': 'someone', 'WEB_PASSWORD': 'of-my-own'}, True),
                                ({'WEB_PASSWORD': ''}, False)):
            with self.subTest(settings=settings):
                self.client = await self.serve(Settings({'BOT_NAME': 'demo', **settings}))
                self.assertEqual(await self.data('GET', '/api/auth/status'),
                                 {'authRequired': asked, 'defaultLogin': False})


# -- where a request may come from -------------------------------------------------


class TestWhereARequestComesFrom(_UiCase):

    async def test_a_page_of_another_site_may_not_change_anything(self):
        await self.login()
        for origin in ('https://evil.example', 'null', 'http://localhost.evil.example:3006'):
            with self.subTest(origin=origin):
                status, envelope = await self.call('POST', '/api/jobs', headers={'Origin': origin}, json={})
                self.assertEqual((status, envelope['code'], envelope['msg']),
                                 (403, 403, 'a page of another site may not use this API'))
        status, _ = await self.call('GET', '/api/jobs', headers={'Origin': 'https://evil.example'})
        self.assertEqual(status, 200)  # reading is the login's to allow

    async def test_this_site_and_a_page_of_this_machine_may(self):
        await self.login()
        same = str(self.client.make_url('/')).rstrip('/')
        for origin in (same, 'http://localhost:3006', 'http://127.0.0.1:5173', None):
            with self.subTest(origin=origin):
                headers = {} if origin is None else {'Origin': origin}
                self.assertIsNone(await self.data('POST', '/api/auth/logout', headers=headers))
                await self.login()

    async def test_listening_for_other_machines_this_machine_is_not_trusted_either(self):
        self.client = await self.serve(self.ui_settings(WEB_HOST='0.0.0.0', WEB_PASSWORD='secret'))
        await self.login('aiofox', 'secret')  # the account is the default one here
        status, _ = await self.call('POST', '/api/auth/logout', headers={'Origin': 'http://localhost:3006'})
        self.assertEqual(status, 403)
        self.assertFalse((await self.data('GET', '/api/system/info'))['local'])


# -- crawls started from the UI ----------------------------------------------------


class TestCrawlsStartedFromTheUi(_UiCase):

    async def test_a_crawl_runs_in_a_process_of_its_own_and_is_followed_to_its_end(self):
        await self.login()
        job = await self.start()
        job_id = job['id']
        self.assertEqual((job['state'], job['spider'], job['source'], job['stopping']), ('running', 'site', 'ui', False))
        self.assertEqual(job['command'], ['aiofox', 'run', 'site', '-a', f'start={self.base}',
                                          '-s', 'TASK_BEAT_IDLE_SLEEP=0.1'])
        self.assertEqual((job['args'], job['settings'], job['cwd']), ({'start': self.base}, SENT, str(self.project)))
        self.assertTrue(pid_alive(job['pid']))
        detail = await self.until_ended(job_id)
        self.assertEqual((detail['state'], detail['reason'], detail['exit_code']), ('finished', 'finished', 0))
        self.assertEqual({key: detail['counts'][key] for key in ('pages', 'items', 'failed')},
                         {'pages': 5, 'items': 5, 'failed': 0})
        self.assertEqual(sorted(item['url'].rsplit('/', 1)[-1] for item in detail['items']),
                         ['a', 'b', 'list?n=0', 'list?n=1', 'list?n=2'])
        self.assertEqual((detail['item_total'], detail['directory']), (5, str(self.job_dir(job_id))))
        self.assertEqual((detail['stats']['item_scraped_count'], detail['stats']['finish_reason']), (5, 'finished'))
        self.assertIn('Spider(site) closed (finished)', '\n'.join(detail['log']['lines']))
        self.assertTrue(any('DEBUG' in line for line in detail['log']['lines']))
        self.assertEqual(self.server.hits['/list?n=1'], 1)
        self.assertFalse(pid_alive(job['pid']))
        saved = files.read_json(self.job_dir(job_id) / files.JOB_FILE)
        self.assertEqual((saved['state'], saved['exit_code'], saved['command'], saved['id']),
                         ('finished', 0, job['command'], job_id))
        self.assertLessEqual(saved['ended'], files.now())

    async def test_what_the_log_of_the_crawl_is(self):
        await self.login()
        job = await self.start()
        await self.until_ended(job['id'])
        raw, lines = self.log_file(job['id'])
        self.assertNotIn('\x1b', raw)  # a file takes no colors, whatever the console would have had
        self.assertIn('💡', raw)  # and it keeps the icons of the levels
        self.assertRegex(raw, r'\d{4}-\d{2}-\d{2} \d{2}:\d{2}:\d{2} \[aiofox\.core\.engine\] 💡 INFO    : ')
        self.assertEqual(lines[-1], lines[-1].rstrip())  # the file's line ends are not the UI's to show
        self.assertEqual(sorted(path.name for path in self.job_dir(job['id']).iterdir()),
                         ['items.jsonl', 'job.json', 'log.txt', 'status.json'])

    async def test_what_is_seen_of_it_while_it_runs(self):
        await self.login()
        job = await self.start()
        detail = await self.until_seen(job['id'], pages=1, items=1)
        self.assertEqual(detail['state'], 'running')
        self.assertGreaterEqual(len(detail['log']['lines']), 5)
        self.assertEqual(detail['log']['first'], 0)
        self.assertEqual(tuple(detail['log_counts']), LEVELS)
        self.assertGreaterEqual(sum(detail['log_counts'].values()), 1)
        listed = await self.data('GET', '/api/jobs')
        self.assertEqual(((listed['total'], listed['current'], listed['size']), [record['id'] for record in listed['records']]),
                         ((1, 1, 20), [job['id']]))
        self.assertEqual((listed['records'][0]['state'], listed['records'][0]['stopping']), ('running', False))
        self.assertGreaterEqual(listed['records'][0]['counts']['pages'], 1)

    async def test_the_settings_and_the_log_level_reach_the_crawl(self):
        await self.login()
        job = await self.start(settings={**FAST, 'BOT_NAME': 'renamed'}, loglevel='info')
        detail = await self.until_ended(job['id'])
        self.assertEqual((detail['state'], detail['loglevel'], detail['settings']),
                         ('finished', 'INFO', {**SENT, 'BOT_NAME': 'renamed'}))
        self.assertEqual(job['command'][-2:], ['-L', 'INFO'])
        lines = detail['log']['lines']
        self.assertTrue(any('(bot: renamed)' in line for line in lines), '\n'.join(lines[:12]))
        self.assertFalse([line for line in lines if ' DEBUG ' in line])

    async def test_a_crawl_is_stopped_as_ctrl_c_would_stop_it(self):
        await self.login()
        job = await self.start('endless')
        await self.until_seen(job['id'], pages=1)
        stopping = await self.data('POST', f"/api/jobs/{job['id']}/stop")
        self.assertEqual((stopping['state'], stopping['stopping']), ('running', True))
        self.assertTrue((self.job_dir(job['id']) / files.STOP_FILE).exists())
        started = time.monotonic()
        detail = await self.until_ended(job['id'])
        self.assertLess(time.monotonic() - started, 30)
        self.assertEqual((detail['state'], detail['reason'], detail['exit_code'], detail['stopping']),
                         ('stopped', 'shutdown', 0, False))
        self.assertIn('Spider(endless) closed (shutdown)', '\n'.join(detail['log']['lines']))
        self.assertFalse((self.job_dir(job['id']) / files.STOP_FILE).exists())
        status, envelope = await self.call('POST', f"/api/jobs/{job['id']}/stop")  # it is over: there is nothing to stop
        self.assertEqual((status, envelope['code'], envelope['msg']),
                         (409, 409, f"the job is not running: {job['id']}"))

    async def test_a_crawl_that_cannot_start_is_a_job_that_failed(self):
        await self.login()
        job = await self.start('no-such-spider')
        detail = await self.until_ended(job['id'])
        self.assertEqual((detail['state'], detail['counts']['pages'], detail['spider']), ('failed', 0, 'no-such-spider'))
        self.assertTrue(detail['log']['lines'])

    async def test_a_job_runs_again_as_it_ran(self):
        await self.login()
        job = await self.start()
        await self.until_ended(job['id'])
        again = await self.data('POST', f"/api/jobs/{job['id']}/rerun")
        self.assertNotEqual(again['id'], job['id'])
        for field in ('spider', 'args', 'settings', 'loglevel', 'command', 'source'):
            self.assertEqual(again[field], job[field], field)
        self.assertEqual((await self.until_ended(again['id']))['state'], 'finished')

    async def test_the_list_is_pages_of_the_latest(self):
        await self.login()
        first = await self.start()
        await self.until_ended(first['id'])
        second = await self.start('endless')
        listed = await self.data('GET', '/api/jobs', params={'size': 1})
        self.assertEqual((listed['total'], len(listed['records']), listed['records'][0]['id']), (2, 1, second['id']))
        listed = await self.data('GET', '/api/jobs', params={'size': 1, 'current': 2})
        self.assertEqual((listed['records'][0]['id'], listed['current'], listed['size']), (first['id'], 2, 1))
        listed = await self.data('GET', '/api/jobs', params={'size': 1, 'current': 50})
        self.assertEqual(listed['records'], [])
        for query, ids in (({'state': 'finished'}, [first['id']]), ({'spider': 'endless'}, [second['id']]),
                          ({'state': 'running', 'spider': 'site'}, []), ({'state': 'failed'}, [])):
            with self.subTest(query=query):
                listed = await self.data('GET', '/api/jobs', params={**query, 'size': 1})
                self.assertEqual(([record['id'] for record in listed['records']], listed['total']), (ids, len(ids)))
        listed = await self.data('GET', '/api/jobs', params={'size': 0, 'current': 0})  # no page narrower than one row
        self.assertEqual((listed['current'], listed['size'], len(listed['records'])), (1, 1, 1))
        overview = await self.data('GET', '/api/jobs/summary')  # and is not taken for a job of that name
        self.assertEqual((overview['running'], overview['today']), (1, {'finished': 1, 'failed': 0, 'stopped': 0}))
        self.assertGreaterEqual(overview['pages_today'], 5)  # what the finished crawl got by now
        self.assertGreaterEqual(overview['items_today'], 5)

    async def test_what_may_be_deleted(self):
        await self.login()
        job = await self.start()
        await self.until_ended(job['id'])
        path = f"/api/jobs/{job['id']}"
        self.assertEqual(await self.data('DELETE', '/api/jobs'), {'deleted': 1})
        self.assertFalse(self.job_dir(job['id']).exists())
        await self.data('GET', path, status=404)
        status, envelope = await self.call('DELETE', path)
        self.assertEqual((status, envelope['code'], envelope['msg']), (404, 404, f'no such job: {job["id"]}'))
        self.assertEqual(await self.data('DELETE', '/api/jobs'), {'deleted': 0})
        running = await self.start('endless')
        status, envelope = await self.call('DELETE', f"/api/jobs/{running['id']}")
        self.assertEqual((status, envelope['code'], envelope['msg']),
                         (409, 409, f"the job is still running: {running['id']}"))
        self.assertEqual(await self.data('DELETE', '/api/jobs'), {'deleted': 0})
        await self.data('POST', f"/api/jobs/{running['id']}/stop")
        await self.until_ended(running['id'])

    async def test_log_pages_and_downloads(self):
        await self.login()
        job = await self.start()
        await self.until_ended(job['id'])
        path = f"/api/jobs/{job['id']}"
        raw, lines = self.log_file(job['id'])
        total = len(lines)
        self.assertGreater(total, 20)
        page = await self.data('GET', f'{path}/log', params={'limit': 4})
        self.assertEqual(page, {'first': total - 4, 'total': total, 'lines': lines[-4:]})
        page = await self.data('GET', f'{path}/log', params={'limit': 4, 'before': total - 4})
        self.assertEqual(page, {'first': total - 8, 'total': total, 'lines': lines[-8:-4]})
        response = await self.client.get(f'{path}/log/download')
        self.assertEqual((response.status, response.headers['Content-Disposition']),
                         (200, f'attachment; filename="{job["id"]}.log"'))
        self.assertEqual(await response.text(), raw)
        response = await self.client.get(f'{path}/items/download')
        self.assertEqual((response.status, len((await response.text()).splitlines())), (200, 5))
        await self.data('DELETE', path)
        await self.data('GET', f'{path}/log/download', status=404)


# -- the event stream --------------------------------------------------------------


class TestTheEventStream(_UiCase):

    async def test_a_page_hears_of_a_job_as_it_writes_and_of_its_end(self):
        await self.login()
        job = await self.start()
        response = await asyncio.wait_for(self.client.get(f"/api/jobs/{job['id']}/events"), 10)
        self.assertEqual((response.status, response.headers['Content-Type'], response.headers['Cache-Control']),
                         (200, 'text/event-stream', 'no-cache'))
        heard = []

        async def listen():
            async for name, data in events(response):
                heard.append((name, data))

        await asyncio.wait_for(listen(), 120)  # the stream ends with the job
        names = [name for name, _ in heard]
        self.assertEqual(names[:2], ['status', 'state'])  # how the job stands when the page starts listening
        self.assertEqual((heard[0][1], heard[1][1]), ({}, {'state': 'running', 'stopping': False}))
        self.assertEqual(heard[-1], ('state', {'state': 'finished', 'stopping': False}))
        self.assertEqual(names.count('state'), 2)
        logs = [data for name, data in heard if name == 'log']
        self.assertGreaterEqual(len(logs), 2)
        self.assertEqual(logs[0]['first'], 0)
        for before, after in zip(logs, logs[1:]):  # no line twice, and none left out
            self.assertEqual(after['first'], before['first'] + len(before['lines']))
        items = [data for name, data in heard if name == 'items']
        self.assertGreaterEqual(len(items), 1)
        self.assertEqual(items[-1]['total'], 5)
        statuses = [data for name, data in heard if name == 'status']
        self.assertEqual((statuses[0], statuses[-1]['state'], statuses[-1]['reason']), ({}, 'closed', 'finished'))

    async def test_the_stream_takes_the_cookie_and_is_for_jobs_that_exist(self):
        response = await self.client.get('/api/jobs/some-job/events')
        self.assertEqual((response.status, (await response.json())['code']), (401, 401))
        await self.login()
        response = await self.client.get('/api/jobs/no-such-job/events')
        self.assertEqual((response.status, (await response.json())['code']), (404, 404))


# -- the pages ---------------------------------------------------------------------


class TestThePages(_UiCase):

    async def test_the_front_end_is_served_and_its_routes_are_its_own(self):
        directory = self.static(('index.html', '<html>the app</html>'), ('assets/index-9f2a.js', 'export default 1'),
                                ('logo.svg', '<svg/>'), ('../secret.txt', 'outside the front end'))
        with patch.object(app_module, 'STATIC_DIR', directory):
            for path in ('/', '/jobs/20260102-030405-site-ab12', '/some/route'):
                response = await self.client.get(path)
                self.assertEqual((response.status, await response.text(), response.headers['Cache-Control']),
                                 (200, '<html>the app</html>', 'no-cache'), path)
            response = await self.client.get('/assets/index-9f2a.js')
            self.assertEqual((response.status, response.headers['Cache-Control'], await response.text()),
                             (200, 'public, max-age=31536000, immutable', 'export default 1'))
            self.assertIn('javascript', response.headers['Content-Type'])
            response = await self.client.get('/logo.svg')
            self.assertEqual((response.status, response.headers['Cache-Control'], await response.text()),
                             (200, 'public, max-age=3600', '<svg/>'))
            for path in ('/assets/%2e%2e/secret.txt', '/assets/..%2fsecret.txt', '/%2e%2e/secret.txt',
                         '/assets/%2e%2e/%2e%2e/secret.txt'):
                response = await self.client.get(path)
                self.assertEqual((await response.text(), 'outside' in response.headers.get('Content-Type', '')),
                                 ('<html>the app</html>', False), path)

    async def test_without_the_pages_the_address_says_how_to_build_them(self):
        with patch.object(app_module, 'STATIC_DIR', Path(self.tmp.name) / 'nowhere'):
            for path in ('/', '/jobs/abc'):
                response = await self.client.get(path)
                self.assertEqual((response.status, response.headers['Cache-Control']), (200, 'no-cache'))
                self.assertIn('pnpm build', await response.text())

    async def test_every_answer_says_what_a_browser_may_do_with_it(self):
        with patch.object(app_module, 'STATIC_DIR', self.static(('index.html', '<html></html>'))):
            for path in ('/api/auth/status', '/', '/api/nothing'):
                response = await self.client.get(path)
                with self.subTest(path=path):
                    self.assertEqual(response.headers['X-Frame-Options'], 'DENY')
                    self.assertEqual(response.headers['X-Content-Type-Options'], 'nosniff')
                    self.assertEqual(response.headers['Referrer-Policy'], 'same-origin')
                    self.assertIn("script-src 'self'", response.headers['Content-Security-Policy'])
                    self.assertIn("frame-ancestors 'none'", response.headers['Content-Security-Policy'])
            self.assertEqual((await self.client.get('/api/auth/status')).headers['Cache-Control'], 'no-store')
            response = await self.client.post('/', data=b'x')
            self.assertEqual(response.status, 405)


# -- what is asked wrongly ---------------------------------------------------------


class TestWhatIsAskedWrongly(_UiCase):

    async def test_the_api_says_what_is_wrong_in_its_envelope(self):
        await self.login()
        for method, path, status, message in (
                ('GET', '/api/nothing', 404, 'no such API: GET /api/nothing'),
                ('PUT', '/api/jobs', 404, 'no such API: PUT /api/jobs'),
                ('GET', '/api/jobs/no-such-job', 404, 'no such job: no-such-job'),
                ('DELETE', '/api/jobs/no-such-job', 404, 'no such job: no-such-job'),
                ('POST', '/api/jobs/no-such-job/stop', 404, 'no such job: no-such-job'),
                ('POST', '/api/jobs/no-such-job/rerun', 404, 'no such job: no-such-job'),
                ('GET', '/api/jobs/no-such-job/log', 404, 'no such job: no-such-job'),
                ('GET', '/api/jobs/no-such-job/events', 404, 'no such job: no-such-job'),
                ('POST', '/api/jobs', 400, 'the body must be a JSON object'),
                ('POST', '/api/auth/login', 400, 'the body must be a JSON object'),
                ('GET', '/api/jobs?size=many', 400, 'size must be a whole number'),
                ('GET', '/api/jobs?current=1.5', 400, 'current must be a whole number'),
                ('GET', '/api/jobs/none/log?before=late', 400, 'before and limit must be whole numbers')):
            with self.subTest(path=path):
                got, envelope = await self.call(method, path, data=b'nope' if method == 'POST' else None)
                self.assertEqual(got, status, envelope)
                self.assertEqual(envelope, {'code': status, 'msg': message, 'data': None})

    async def test_a_crawl_that_is_asked_for_wrongly_is_not_started(self):
        await self.login()
        for body in ({}, {'spider': 'my spider'}, {'spider': 'site', 'args': {'a b': 1}}, {'spider': 'site', 'args': 'x'},
                     {'spider': 'site', 'settings': {'x=y': 1}}, {'spider': 'site', 'loglevel': 'loud'}):
            with self.subTest(body=body):
                got, envelope = await self.call('POST', '/api/jobs', json=body)
                self.assertEqual((got, envelope['code']), (400, 400))
        self.assertEqual((await self.data('GET', '/api/jobs'))['total'], 0)
        self.assertEqual(list((self.project / '.aiofox' / 'jobs').iterdir()), [])


# -- the spiders -------------------------------------------------------------------


class TestTheSpiders(_UiCase):

    async def test_the_spiders_of_the_project(self):
        await self.login()
        self.assertEqual(await self.data('GET', '/api/spiders'), {'spiders': ['endless', 'site'], 'error': None})


# -- aiofox web in a process of its own ---------------------------------------------


def opts(**values):
    return argparse.Namespace(**{'host': None, 'port': None, 'open_browser': None, **values})


class TestTheWebCommand(unittest.TestCase):

    def command(self, **settings):
        command = web_command.Command()
        command.settings = Settings(settings)
        return command

    def test_it_is_a_command_of_a_project(self):
        self.assertNotIn('web', _get_commands_dict(Settings(), inproject=False))
        command = _get_commands_dict(Settings(), inproject=True)['web']
        self.assertIsInstance(command, web_command.Command)
        self.assertEqual((command.requires_project, command.requires_process), (True, False))

    def test_it_takes_no_argument_and_will_not_be_open_to_the_world_on_a_default_password(self):
        with self.assertRaises(UsageError) as caught:
            self.command().run(['extra'], opts())
        self.assertIn('takes no argument', str(caught.exception))
        for host in ('0.0.0.0', '::', '192.168.1.2'):
            # the default password is in the manual, and no password at all is none
            for settings in ({}, {'WEB_PASSWORD': ''}):
                with self.subTest(host=host, settings=settings), self.assertRaises(UsageError) as caught:
                    self.command(**settings).run([], opts(host=host, open_browser=False))
                self.assertIn('WEB_PASSWORD', str(caught.exception))
        # a password of the project's own will do
        with patch('aiofox.libs.webui.app.create_app'), patch('aiofox.libs.webui.server.serve') as served:
            self.command(WEB_PASSWORD='of-my-own').run([], opts(host='0.0.0.0', open_browser=False))
        self.assertEqual(served.call_args.args[1:3], ('0.0.0.0', 8090))

    def test_it_says_of_itself_where_it_listens_not_only_what_the_settings_say(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        project = make_project(Path(tmp.name) / 'demo')

        def local(host=None, **settings):
            """Whether the UI made this way can only be reached from this machine, as it says."""
            return create_app(Settings({'BOT_NAME': 'demo', 'WEB_PASSWORD': 'secret', **settings}), project,
                              host)[INFO]['local']

        self.assertIs(local(), True)  # 127.0.0.1 unless told otherwise
        self.assertIs(local('0.0.0.0'), False)  # told so on the command line
        self.assertIs(local(WEB_HOST='192.168.1.2'), False)  # or by the settings
        self.assertIs(local('127.0.0.1', WEB_HOST='192.168.1.2'), True)  # the command line comes first

    def test_the_address_it_is_given_is_the_one_it_is_made_for(self):
        command = self.command(WEB_PASSWORD='secret')
        project = Path(closest_aiofox_cfg() or '.').resolve().parent
        with patch('aiofox.libs.webui.app.create_app') as made, patch('aiofox.libs.webui.server.serve') as served:
            command.run([], opts(host='0.0.0.0', port=8123, open_browser=False))
        made.assert_called_once_with(command.settings, project, '0.0.0.0')
        served.assert_called_once_with(made.return_value, '0.0.0.0', 8123, False)

    def test_it_serves_the_project_with_its_settings_until_it_is_stopped(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        project = make_project(Path(tmp.name) / 'demo')
        process, said = self.start_ui(project)
        url = self.address_of(process, said)
        self.assertRegex(url, r'^http://127\.0\.0\.1:\d+/$')
        self.assertNotEqual(url, 'http://127.0.0.1:8090/')  # 0 had a port picked
        with urllib.request.urlopen(f'{url}api/auth/status', timeout=20) as response:
            self.assertEqual((response.status, json.loads(response.read())['data']),
                             (200, {'authRequired': True, 'defaultLogin': False}))
        with self.assertRaises(urllib.error.HTTPError) as refused:
            urllib.request.urlopen(f'{url}api/jobs', timeout=20)
        self.assertEqual(refused.exception.code, 401)
        with urllib.request.urlopen(url, timeout=20) as response:
            self.assertEqual(response.status, 200)
        self.end(process)
        self.assertIn(f'Open {url} for the Web UI', ''.join(said))
        if sys.platform != 'win32':  # where terminate() is SIGTERM, which it answers by ending
            self.assertEqual((process.returncode, ''.join(said).count('The Web UI ended')), (0, 1))

    def test_the_crawls_it_started_go_on_running_when_it_ends_and_are_taken_up_again(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        project = make_project(Path(tmp.name) / 'demo')
        server = _Server(('127.0.0.1', 0), _Handler)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        site = f'http://127.0.0.1:{server.server_port}'
        login = {'userName': 'operator', 'password': 'secret'}
        process, said = self.start_ui(project)
        url = self.address_of(process, said)
        token = self.call(url, 'POST', '/api/auth/login', login)['token']
        job = self.call(url, 'POST', '/api/jobs',
                        {'spider': 'endless', 'args': {'start': site}, 'settings': SENT}, token)
        job_dir = project / '.aiofox' / 'jobs' / job['id']
        self.addCleanup(self.end_crawl, job_dir, job['pid'])
        first = self.reported_after(job_dir)  # the crawl is on its way

        self.end(process)  # SIGTERM where there are signals: the UI ends, the crawl does not
        self.assertTrue(pid_alive(job['pid']))
        self.reported_after(job_dir, first['updated'])

        # the next start of the UI takes the crawl up again, and its pages can stop it
        process, said = self.start_ui(project)
        url = self.address_of(process, said)
        token = self.call(url, 'POST', '/api/auth/login', login)['token']
        taken = self.call(url, 'GET', f"/api/jobs/{job['id']}", token=token)
        self.assertEqual((taken['state'], taken['source'], taken['pid']), ('running', 'ui', job['pid']))
        self.assertGreaterEqual(taken['counts']['pages'], 1)
        self.assertTrue(taken['log']['lines'])
        self.call(url, 'POST', f"/api/jobs/{job['id']}/stop", {}, token)
        deadline = time.monotonic() + 60
        while taken['state'] == 'running':
            self.assertLess(time.monotonic(), deadline, 'the crawl did not end on being stopped from the pages')
            time.sleep(0.2)
            taken = self.call(url, 'GET', f"/api/jobs/{job['id']}", token=token)
        self.assertEqual((taken['state'], taken['exit_code']), ('stopped', None))  # not this UI's process: no code

    def start_ui(self, project):
        """``aiofox web`` of the project, in a process of its own and on a port of its own, with a
        password; gives the process and what it said so far. It is ended with the test."""
        process = subprocess.Popen(
            [sys.executable, '-m', 'aiofox', 'web', '--port', '0', '--no-browser', '-s', 'WEB_PASSWORD=secret',
             '-s', 'WEB_USERNAME=operator'],
            cwd=project, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True, encoding='utf-8',
            errors='replace', env={**os.environ, 'PYTHONIOENCODING': 'utf-8'})
        said = []
        reader = threading.Thread(target=lambda: said.extend(process.stdout), daemon=True)
        reader.start()
        self.addCleanup(self.end, process, reader)
        return process, said

    def end(self, process, reader=None):
        """End the UI: SIGTERM where there are signals, which it answers by ending."""
        process.terminate()
        process.wait(timeout=60)
        if reader is not None:
            reader.join(timeout=30)
            process.stdout.close()  # the pipe is this test's to close

    def call(self, url, method, path, body=None, token=None):
        """What the API of the UI at ``url`` answers, once it is checked to have gone as meant."""
        headers = {'Content-Type': 'application/json'}
        if token:
            headers['Authorization'] = f'Bearer {token}'
        ask = urllib.request.Request(url.rstrip('/') + path, data=json.dumps(body).encode(), headers=headers,
                                     method=method)
        try:
            with urllib.request.urlopen(ask, timeout=20) as response:
                envelope = json.loads(response.read())
        except urllib.error.HTTPError as refused:
            said = refused.read()[:300]
            refused.close()
            self.fail(f'{method} {ask.full_url} was refused: {refused.code} {said!r}')
        self.assertEqual(envelope['code'], 200, envelope)
        return envelope['data']

    def reported_after(self, job_dir, later_than=''):
        """The crawl's latest snapshot once it is newer than ``later_than``, which is a moment it gave."""
        deadline = time.monotonic() + 60
        while time.monotonic() < deadline:
            status = files.read_json(job_dir / files.STATUS_FILE)
            if status and status['updated'] > later_than:
                return status
            time.sleep(0.1)
        self.fail(f'the crawl did not report after {later_than or "its start"}')

    def end_crawl(self, job_dir, pid):
        """A crawl a test leaves behind is asked to end as the UI asks it, and is waited for."""
        if not pid_alive(pid):
            return
        (job_dir / files.STOP_FILE).touch()
        deadline = time.monotonic() + 60
        while pid_alive(pid) and time.monotonic() < deadline:
            time.sleep(0.2)
        self.assertFalse(pid_alive(pid), f'the crawl {pid} did not end on the stop file')

    def address_of(self, process, said, timeout=120):
        """The address the command says it listens on, from what it said so far."""
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            found = re.search(r'Open (http://\S+) for the Web UI', ''.join(said))
            if found:
                return found.group(1)
            if process.poll() is not None:
                break
            time.sleep(0.05)
        self.fail('aiofox web did not say where it listens:\n' + ''.join(said))
