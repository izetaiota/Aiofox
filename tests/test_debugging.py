"""Debugging tools: verbose logging, snapshots, ``aiofox list`` and ``aiofox shell``.

The shell is exercised in its two non-interactive forms (``-c CODE`` and code
piped on stdin) against a local HTTP server; the console itself needs a
terminal."""
import argparse
import contextlib
import io
import os
import subprocess
import sys
import tempfile
import threading
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

from aiofox import call_grace_instance
from aiofox.commands import list as list_command
from aiofox.commands import shell as shell_command
from aiofox.commands import startproject
from aiofox.commands.shell import HELP, Console
from aiofox.crawler import Crawler
from aiofox.exceptions import NotConfigured, UsageError
from aiofox.http import Request, TextResponse
from aiofox.libs.downloadermiddlewares.debug import (
    VerboseLoggingMiddleware, body_preview, headers_preview)
from aiofox.libs.downloadermiddlewares.snapshot import (
    SnapshotMiddleware, load_snapshot, save_snapshot, snapshot_name)
from aiofox.settings import Settings
from aiofox.spider import Spider
from aiofox.utils.headers import get_header
from aiofox.utils.log import LogFormatter, logger

from test_crawl_e2e import _Handler, _Server, playwright_available

SPIDER = SimpleNamespace(name='debugging')


def setUpModule():
    LogFormatter.get_logger(logger, settings=Settings({'LOG_LEVEL': 'CRITICAL'}))


class _Spider(Spider):
    name = 'debugging'

    async def parse(self, response):
        yield


def make_middleware(cls, **settings):
    """A middleware built the way the middleware manager builds it."""
    crawler = call_grace_instance(Crawler, _Spider, settings=Settings(settings))
    return call_grace_instance(cls, only_instance=True).from_crawler(crawler)


class _ServerCase(unittest.TestCase):
    """A local HTTP server, started once for the class."""

    @classmethod
    def setUpClass(cls):
        cls.server = _Server(('127.0.0.1', 0), _Handler)
        cls.thread = threading.Thread(target=cls.server.serve_forever, daemon=True)
        cls.thread.start()
        cls.base = f'http://127.0.0.1:{cls.server.server_port}'

    @classmethod
    def tearDownClass(cls):
        cls.server.shutdown()
        cls.server.server_close()
        cls.thread.join(timeout=5)

    def setUp(self):
        self.server.hits.clear()


# -- verbose logging ----------------------------------------------------------


class TestVerboseLogging(unittest.IsolatedAsyncioTestCase):

    def test_off_unless_the_setting_turns_it_on(self):
        with self.assertRaises(NotConfigured) as caught:
            make_middleware(VerboseLoggingMiddleware)
        self.assertEqual(caught.exception.args, ())  # silent: nothing asks for it
        self.assertEqual(make_middleware(VerboseLoggingMiddleware, VERBOSE_LOGGING=True).max_body, 2048)
        self.assertEqual(make_middleware(
            VerboseLoggingMiddleware, VERBOSE_LOGGING=True, VERBOSE_LOGGING_MAX_BODY=10).max_body, 10)

    async def test_request_and_response_details_are_logged(self):
        middleware = make_middleware(VerboseLoggingMiddleware, VERBOSE_LOGGING=True)
        middleware.logger = MagicMock()
        request = Request('http://example.com/page', headers={'X-A': '1'}, method='POST', body=b'a=1')
        response = TextResponse('http://example.com/page', headers={b'Content-Type': [b'text/html']},
                                body=b'<html>hi</html>')

        await middleware.process_request(request, SPIDER)
        self.assertIs(await middleware.process_response(request, response, SPIDER), response)

        sent, received = middleware.logger.debug.call_args_list
        self.assertEqual(sent.args[0], '(verbose) Request <{method} {url}>\nHeaders:\n{headers}\nBody: {body}')
        self.assertEqual(sent.kwargs['extra'], {'spider': SPIDER})
        self.assertEqual((sent.kwargs['method'], sent.kwargs['headers'], sent.kwargs['body']),
                         ('POST', 'X-A: 1', 'a=1'))
        self.assertEqual((received.kwargs['status'], received.kwargs['method'], received.kwargs['url']),
                         (200, 'POST', 'http://example.com/page'))
        self.assertEqual((received.kwargs['headers'], received.kwargs['body']),
                         ('Content-Type: text/html', '<html>hi</html>'))

    def test_what_a_preview_shows(self):
        self.assertEqual(body_preview(b'', 10), '')
        self.assertEqual(body_preview(b'x' * 100, 10), 'xxxxxxxxxx… (90 more characters)')
        self.assertEqual(body_preview({'a': 1}, 10), "{'a': 1}")  # a form body
        self.assertEqual(body_preview(b'caf\xc3\xa9', 10), 'café')
        self.assertEqual(body_preview(b'\xff\xfe', 10), '��')  # not text: replaced, never an error
        self.assertEqual(headers_preview({b'Set-Cookie': [b'a=1', b'b=2']}), 'Set-Cookie: a=1, b=2')
        self.assertEqual(headers_preview({}), '')


# -- snapshots ----------------------------------------------------------------


def page(url='http://example.com/page', body=b'<html><body><h1>saved</h1></body></html>'):
    request = Request(url, headers={'X-A': '1'})
    response = TextResponse(url, headers={b'Content-Type': [b'text/html; charset=utf-8'],
                                          b'Set-Cookie': [b'a=1', b'b=2']}, body=body)
    response.request = request
    return request, response


class TestSnapshot(unittest.IsolatedAsyncioTestCase):

    def test_off_unless_a_directory_is_set(self):
        with self.assertRaises(NotConfigured) as caught:
            make_middleware(SnapshotMiddleware)
        self.assertEqual(caught.exception.args, ())
        with tempfile.TemporaryDirectory() as tmp:
            self.assertEqual(make_middleware(SnapshotMiddleware, SNAPSHOT_DIR=tmp).directory, Path(tmp))

    async def test_every_response_is_saved_and_loads_back(self):
        with tempfile.TemporaryDirectory() as tmp:
            middleware = SnapshotMiddleware(tmp)
            request, response = page()
            self.assertIs(await middleware.process_response(request, response, SPIDER), response)
            files = os.listdir(tmp)
            self.assertEqual(files, [snapshot_name(request)])

            loaded = load_snapshot(os.path.join(tmp, files[0]))
            self.assertEqual((loaded.status, loaded.body, loaded.url), (200, response.body, request.url))
            self.assertEqual(loaded.css('h1::text').get(), 'saved')
            self.assertEqual(loaded.headers[b'Content-Type'], b'text/html; charset=utf-8')
            self.assertEqual(loaded.headers[b'Set-Cookie'], b'a=1, b=2')  # joined, as on the wire
            self.assertEqual(loaded.flags, ['snapshot'])
            self.assertEqual((loaded.request.url, loaded.request.method), (request.url, 'GET'))
            self.assertEqual(get_header(loaded.request.headers, 'X-A'), '1')  # values come back as bytes

    async def test_one_file_per_request_and_a_replay_is_not_saved_again(self):
        with tempfile.TemporaryDirectory() as tmp:
            middleware = SnapshotMiddleware(tmp)
            first, second, third = page(), page(url='http://example.com/other'), page()
            third[1].flags.append('snapshot')  # a response that came from a snapshot
            for request, response in (first, second, third):
                await middleware.process_response(request, response, SPIDER)
            self.assertEqual(sorted(os.listdir(tmp)),
                             sorted([snapshot_name(first[0]), snapshot_name(second[0])]))

            # the same request answered again replaces its snapshot
            again = page(body=b'<html>again</html>')[1]
            await middleware.process_response(first[0], again, SPIDER)
            self.assertEqual(load_snapshot(middleware.path_of(first[0])).body, b'<html>again</html>')

    async def test_dont_snapshot_keeps_a_request_out(self):
        with tempfile.TemporaryDirectory() as tmp:
            middleware = SnapshotMiddleware(tmp)
            request, response = page()
            request.meta['dont_snapshot'] = True
            await middleware.process_response(request, response, SPIDER)
            self.assertEqual(os.listdir(tmp), [])

    def test_the_cache_flags_are_not_part_of_a_snapshot(self):
        with tempfile.TemporaryDirectory() as tmp:
            request, response = page()
            response.flags += ['cached', 'fresh', 'playwright']
            path = save_snapshot(os.path.join(tmp, 'nested', snapshot_name(request)), request, response)
            self.assertTrue(path.exists())
            self.assertEqual(load_snapshot(path).flags, ['playwright', 'snapshot'])

    def test_post_requests_have_a_file_of_their_own(self):
        self.assertNotEqual(snapshot_name(Request('http://example.com/page')),
                            snapshot_name(Request('http://example.com/page', method='POST')))


# -- aiofox list --------------------------------------------------------------


PROJECT_SPIDERS = {
    'zeta.py': "from aiofox.spider import Spider\n\n\nclass Zeta(Spider):\n    name = 'zeta'\n",
    'alpha.py': "from aiofox.spider import Spider\n\n\nclass Alpha(Spider):\n    name = 'alpha'\n",
}


class _ProjectCase(unittest.TestCase):
    """A project with two spiders, as the working directory."""

    def setUp(self):
        self.cwd = os.getcwd()
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        os.chdir(self.tmp.name)
        self.addCleanup(os.chdir, self.cwd)
        command = startproject.Command()
        command.settings = Settings(startproject.Command.default_settings)
        with contextlib.redirect_stdout(io.StringIO()):
            command.run(['fresh'], None)
        os.chdir('fresh')
        for name, source in PROJECT_SPIDERS.items():
            with open(os.path.join('spiders', name), 'w', encoding='utf-8') as f:
                f.write(source)


class TestListCommand(_ProjectCase):

    def command(self, **settings):
        command = list_command.Command()
        command.settings = Settings({'NEWSPIDER_MODULE': 'spiders', **settings})
        return command

    def test_lists_the_project_spiders_sorted(self):
        output = io.StringIO()
        with contextlib.redirect_stdout(output):
            self.command().run([], None)
        self.assertEqual(output.getvalue().split(), ['alpha', 'zeta'])

    def test_needs_a_project(self):
        with self.assertRaises(UsageError) as caught:
            self.command(NEWSPIDER_MODULE=None).run([], None)
        self.assertIn('No active project', str(caught.exception))

    def test_takes_no_argument(self):
        with self.assertRaises(UsageError):
            self.command().run(['extra'], None)


# -- aiofox shell -------------------------------------------------------------


def opts(**values):
    return argparse.Namespace(**{'spider': None, 'browser': False, 'snapshot': None, 'code': None, **values})


class TestShellCommand(_ServerCase):

    def command(self, **settings):
        command = shell_command.Command()
        command.settings = Settings({'LOG_LEVEL': 'CRITICAL', **settings})
        return command

    def shell(self, args, options=None, stdin=None):
        """Run the shell once; return (exitcode, stdout, stderr)."""
        command, output, errors = self.command(), io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(output), contextlib.redirect_stderr(errors), \
                patch('sys.stdin', stdin if stdin is not None else io.StringIO('')):
            command.run(args, options or opts())
        return command.exitcode, output.getvalue(), errors.getvalue()

    def test_code_runs_with_the_response_bound(self):
        code, out, err = self.shell([f'{self.base}/a'], opts(code="print(response.status, response.css('h1::text').get())"))
        self.assertEqual((code, out), (0, '200 a\n'))
        self.assertEqual(err, '')

    def test_code_read_from_stdin_when_no_terminal_is_attached(self):
        code, out, err = self.shell([f'{self.base}/a'], stdin=io.StringIO('print(request.url, response.status)\n'))
        self.assertEqual((code, out), (0, f'{self.base}/a 200\n'))

    def test_the_log_options_are_applied(self):
        # no CrawlerProcess starts a shell: -L, --nolog and -s LOG_LEVEL are applied by the
        # command itself. A real process: the logs go to whatever stdout was when the
        # logger was configured, which a sink of this test could not capture
        def shell_in_a_process(*options):
            return subprocess.run(
                [sys.executable, '-m', 'aiofox', 'shell', f'{self.base}/a', '-c', 'print(response.status)', *options],
                capture_output=True, text=True, encoding='utf-8', errors='replace', timeout=90,
                env={**os.environ, 'PYTHONIOENCODING': 'utf-8'})

        for options in (('-s', 'LOG_LEVEL=CRITICAL'), ('-L', 'WARNING'), ('--nolog',)):
            with self.subTest(options=options):
                quiet = shell_in_a_process(*options)
                self.assertEqual((quiet.returncode, quiet.stdout), (0, '200\n'))
                self.assertEqual(quiet.stderr, '')
        verbose = shell_in_a_process('-s', 'LOG_LEVEL=INFO')
        self.assertEqual((verbose.returncode, verbose.stderr), (0, ''))
        self.assertIn('200', verbose.stdout)
        self.assertIn('Closing spider(shell) (shell)', verbose.stdout)

    def test_the_console_names(self):
        code, out, err = self.shell([f'{self.base}/a'], opts(
            code="print(spider.name, settings['BOT_NAME'], crawler is spider.crawler, type(response).__name__)"))
        self.assertEqual((code, out), (0, 'shell aiofox True TextResponse\n'))

    def test_fetch_downloads_more_pages_through_the_engine(self):
        code, out, err = self.shell([f'{self.base}/a'], opts(
            code="second = fetch('%s/b')\nprint(second.status, response is second, request.url)" % self.base))
        self.assertEqual((code, out), (0, f'200 True {self.base}/b\n'))

    def test_fetch_without_a_url_repeats_the_last_request(self):
        code, out, err = self.shell([f'{self.base}/a'], opts(code="again = fetch()\nprint(again.status, again.css('h1::text').get())"))
        self.assertEqual((code, out), (0, '200 a\n'))

    def test_await_runs_a_coroutine_on_the_engine_loop(self):
        code, out, err = self.shell([f'{self.base}/a'], opts(
            code="def later():\n    async def coro():\n        return 'later'\n    return coro()\nprint(await_(later()))"))
        self.assertEqual((code, out), (0, 'later\n'))

    def test_requests_go_through_the_downloader_middlewares(self):
        # DefaultHeadersMiddleware is a downloader middleware: what it adds reaches the site
        command = self.command(DEFAULT_HEADERS={'X-From-Shell': 'yes'})
        with contextlib.redirect_stdout(io.StringIO()) as output, patch('sys.stdin', io.StringIO('')):
            command.run([f'{self.base}/echo'], opts(code="print(await_(response.json)['x-from-shell'])"))
        self.assertEqual((command.exitcode, output.getvalue()), (0, 'yes\n'))

    def test_a_failing_download_is_reported(self):
        with self.assertRaises(UsageError) as caught:
            self.shell(['http://127.0.0.1:9/'], opts(code="print('never run')"))
        self.assertIn('Could not fetch http://127.0.0.1:9/', str(caught.exception))

    def test_an_error_in_the_code_sets_the_exit_code(self):
        code, out, err = self.shell([f'{self.base}/a'], opts(code="print('before')\n1 / 0\nprint('after')"))
        self.assertEqual((code, out), (1, 'before\n'))
        self.assertIn('ZeroDivisionError', err)

    def test_a_snapshot_is_opened_without_touching_the_site(self):
        with tempfile.TemporaryDirectory() as tmp:
            request, response = page(url=f'{self.base}/saved')
            path = save_snapshot(os.path.join(tmp, 'saved.pickle'), request, response)
            code, out, err = self.shell([], opts(snapshot=str(path), code="print(response.css('h1::text').get(), response.flags)"))
        self.assertEqual((code, out), (0, "saved ['snapshot']\n"))
        self.assertEqual(self.server.hits, {})

    def test_a_broken_snapshot_is_reported(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / 'broken.pickle'
            path.write_bytes(b'not a pickle')
            with self.assertRaises(UsageError) as caught:
                self.shell([], opts(snapshot=str(path), code="print('never run')"))
            self.assertIn('Cannot open snapshot', str(caught.exception))

    def test_what_it_refuses(self):
        for args, options, fragment in (
                ([], opts(), 'needs a URL'),
                (['a', 'b'], opts(), 'at most one URL'),
                (['http://example.com/'], opts(snapshot='x.pickle'), 'cannot be combined'),
                (['http://example.com/'], opts(spider='nope'), 'No active project')):
            with self.subTest(args=args):
                with self.assertRaises(UsageError) as caught:
                    self.shell(args, options)
                self.assertIn(fragment, str(caught.exception))

    def test_the_engine_stops_with_the_shell(self):
        code, out, err = self.shell([f'{self.base}/a'], opts(code="print('done')"))
        self.assertEqual(out, 'done\n')
        self.assertEqual([t.name for t in threading.enumerate() if t.name == 'aiofox-shell'], [])

    @unittest.skipUnless(playwright_available(), "Playwright is not installed (pip install aiofox[playwright])")
    def test_browser_renders_the_page(self):
        code, out, err = self.shell([f'{self.base}/needs-js'], opts(browser=True, code="print(response.css('.rendered::text').get())"))
        if "Playwright has no browser binary installed" in err or 'Executable' in err:
            self.skipTest('Playwright has no browser installed')
        self.assertEqual((code, out), (0, 'js\n'))


class TestShellWithAProjectSpider(_ProjectCase, _ServerCase):

    def test_the_spider_option_binds_a_project_spider(self):
        command = shell_command.Command()
        command.settings = Settings({'LOG_LEVEL': 'CRITICAL', 'NEWSPIDER_MODULE': 'spiders'})
        output = io.StringIO()
        with contextlib.redirect_stdout(output), patch('sys.stdin', io.StringIO('')):
            command.run([f'{self.base}/a'], opts(spider='alpha', code="print(spider.name, type(spider).__name__, response.status)"))
        self.assertEqual((command.exitcode, output.getvalue()), (0, 'alpha Alpha 200\n'))

    def test_an_unknown_spider_is_reported(self):
        command = shell_command.Command()
        command.settings = Settings({'LOG_LEVEL': 'CRITICAL', 'NEWSPIDER_MODULE': 'spiders'})
        with self.assertRaises(UsageError) as caught:
            command.run([f'{self.base}/a'], opts(spider='nope', code="print('never run')"))
        self.assertIn('Spider not found: nope', str(caught.exception))


class TestConsole(unittest.TestCase):

    def console(self, body=b'<html><body>page</body></html>'):
        console = Console(SimpleNamespace(crawler=object(), spider=object(), run=MagicMock()), Settings())
        self.addCleanup(console.close)
        response = TextResponse('http://example.com/dir/page.html', body=body)
        response.request = Request(response.url)
        return console, console.bind(response)

    def test_nothing_to_view_yet(self):
        console = Console(SimpleNamespace(crawler=object(), spider=object(), run=MagicMock()), Settings())
        self.addCleanup(console.close)
        output = io.StringIO()
        with contextlib.redirect_stdout(output):
            self.assertIsNone(console.view())
        self.assertIn('fetch(url)', output.getvalue())

    def test_view_writes_the_page_and_opens_it(self):
        console, response = self.console()
        with patch('webbrowser.open', return_value=True) as open_browser:
            path = console.view()
        self.assertEqual(Path(path).read_bytes(), response.body)
        self.assertEqual(Path(path).name, 'page.html')
        self.assertTrue(open_browser.call_args.args[0].startswith('file:'))

        # no usable name in the URL: the Content-Type decides the extension
        with patch('webbrowser.open', return_value=False), contextlib.redirect_stdout(io.StringIO()) as output:
            image = TextResponse('http://example.com/download?id=7', headers={b'Content-Type': [b'image/png']}, body=b'\x89PNG')
            path = console.view(image)
        self.assertEqual(Path(path).suffix, '.png')
        self.assertEqual(Path(path).read_bytes(), b'\x89PNG')
        self.assertIn('no web browser', output.getvalue())

    def test_the_plain_console_shares_the_namespace(self):
        console, response = self.console()
        seen = {}

        def fake_interact(banner, local, exitmsg):
            seen.update(banner=banner, names=set(local), exitmsg=exitmsg)
            local['response'] = 'changed in the console'

        import code
        with patch.object(code, 'interact', fake_interact):
            console.interact('welcome')
        self.assertEqual((seen['banner'], seen['exitmsg']), ('welcome', ''))
        self.assertTrue({'fetch', 'await_', 'view', 'shelp', 'request', 'response', 'spider', 'settings',
                         'crawler'} <= seen['names'])
        self.assertEqual(console.response, 'changed in the console')

    def test_shelp_prints_the_help(self):
        output = io.StringIO()
        with contextlib.redirect_stdout(output):
            Console.help()
        self.assertEqual(output.getvalue(), HELP + '\n')


if __name__ == '__main__':
    unittest.main()
