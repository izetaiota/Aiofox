import argparse
import asyncio
import contextlib
import importlib.util
import io
import itertools
import os
import sys
import tempfile
import textwrap
import types
import unittest
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

from aiofox import call_grace_instance
from aiofox.commands import genspider, new, onespider, run, runspider, startproject
from aiofox.crawler import Crawler
from aiofox.exceptions import UsageError
from aiofox.http import Request, TextResponse
from aiofox.settings import Settings
from aiofox.spider import Spider
from aiofox.utils.log import LogFormatter, logger


class _SpiderA(Spider):
    name = 'a'


class _SpiderB(Spider):
    name = 'b'


PROJECT_FILES = ('aiofox.cfg', 'settings.py', 'middlewares.py', 'pipelines.py', 'start.py',
                 'spiders/__init__.py')


class _TempCwd(unittest.TestCase):

    def setUp(self):
        self.cwd = os.getcwd()
        self.tmpdir = tempfile.mkdtemp()
        os.chdir(self.tmpdir)

    def tearDown(self):
        os.chdir(self.cwd)


class TestNewCommand(_TempCwd):
    """`aiofox new` is a shortcut for `aiofox startproject`."""

    def command(self, module):
        command = module.Command()
        command.settings = Settings(module.Command.default_settings)
        return command

    def test_creates_a_project(self):
        self.command(new).run(['fresh', 'fresh_dir'], None)
        for name in PROJECT_FILES:
            self.assertTrue(os.path.exists(os.path.join('fresh_dir', name)), name)
        with open('fresh_dir/aiofox.cfg', encoding='utf-8') as f:
            self.assertIn('project = fresh', f.read())

    def test_same_result_as_startproject(self):
        self.command(new).run(['via_new'], None)
        self.command(startproject).run(['via_startproject'], None)
        for name in PROJECT_FILES:
            with open(os.path.join('via_new', name), 'rb') as a, \
                    open(os.path.join('via_startproject', name), 'rb') as b:
                # the two projects differ only by their name (and its CamelCase form)
                self.assertEqual(a.read().replace(b'ViaNew', b'X').replace(b'via_new', b'X'),
                                 b.read().replace(b'ViaStartproject', b'X')
                                  .replace(b'via_startproject', b'X'), name)

    def test_refuses_to_overwrite_an_existing_project(self):
        self.command(new).run(['fresh'], None)
        again = self.command(new)
        again.run(['fresh'], None)
        self.assertEqual(again.exitcode, 1)

    def test_the_generated_middleware_can_be_enabled(self):
        with contextlib.redirect_stdout(io.StringIO()):
            self.command(new).run(['shop'], None)
        middlewares = load_module(os.path.join(self.tmpdir, 'shop', 'middlewares.py'), 'generated_middlewares')
        crawler = call_grace_instance(Crawler, _SpiderA, settings=Settings({'BOT_NAME': 'shop'}))
        # what DownloaderMiddlewareManager does with the middlewares a project enables
        middleware = middlewares.ShopDownloaderMiddleware.from_crawler(crawler)
        self.assertIsInstance(middleware, middlewares.ShopDownloaderMiddleware)
        self.assertIsNone(middleware.process_request(Request('http://example.com/'), crawler.spider))


def load_module(path, name):
    """The module defined by the Python file at *path*."""
    spec = importlib.util.spec_from_file_location(name, path)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def generated_spider(path):
    """The spider class the generated file at *path* defines."""
    module = load_module(path, 'generated_spider')
    return next(value for value in vars(module).values()
                if isinstance(value, type) and issubclass(value, Spider) and value is not Spider)


def genopts(**values):
    return SimpleNamespace(**{'list': False, 'dump': None, 'template': 'basic', 'force': False, **values})


async def collect(agen):
    """Everything the async generator *agen* yields."""
    return [item async for item in agen]


class TestGenspiderCommand(_TempCwd):
    """`aiofox genspider <name> [domain]` writes a spider that runs as it is."""

    def command(self, module=genspider, **settings):
        command = module.Command()
        command.settings = Settings({**module.Command.default_settings, **settings})
        return command

    def test_a_spider_without_a_domain_starts_at_the_default_page(self):
        with contextlib.redirect_stdout(io.StringIO()):
            self.command().run(['quotes'], genopts())
        spider = generated_spider(os.path.join(self.tmpdir, 'quotes.py'))()
        self.assertEqual((spider.name, spider.start_urls), ('quotes', ['https://example.com/']))
        # nothing left to edit: the page title comes out as an item
        page = TextResponse('https://example.com/', body=b'<html><head><title>Example</title></head></html>')
        self.assertEqual(asyncio.run(collect(spider.parse(page))),
                         [{'url': 'https://example.com/', 'title': 'Example'}])

    def test_the_domain_is_where_the_spider_starts(self):
        cases = [('quotes.toscrape.com', 'https://quotes.toscrape.com/'),
                 ('quotes.toscrape.com/', 'https://quotes.toscrape.com/'),
                 ('example.com/page/2', 'https://example.com/page/2'),
                 ('http://127.0.0.1:8000', 'http://127.0.0.1:8000/')]
        with contextlib.redirect_stdout(io.StringIO()):
            for index, (target, _) in enumerate(cases):
                self.command().run([f's{index}', target], genopts())
        for index, (target, url) in enumerate(cases):
            with self.subTest(target=target):
                spider = generated_spider(os.path.join(self.tmpdir, f's{index}.py'))()
                self.assertEqual(spider.start_urls, [url])

    def test_a_name_and_a_domain_are_all_it_takes(self):
        with contextlib.redirect_stdout(io.StringIO()), self.assertRaises(UsageError) as caught:
            self.command().run(['quotes', 'example.com', 'extra'], genopts())
        self.assertIn('optionally, the domain', str(caught.exception))
        self.assertFalse(os.path.exists('quotes.py'))

    def test_onespider_starts_from_the_domain_too(self):
        with contextlib.redirect_stdout(io.StringIO()):
            self.command(onespider).run(['single', 'example.com'], genopts(template='crawl'))
        spider = generated_spider(os.path.join(self.tmpdir, 'single.py'))()
        self.assertEqual(spider.start_urls, ['https://example.com/'])

    def test_inside_a_project_the_spider_joins_the_spiders_package(self):
        with contextlib.redirect_stdout(io.StringIO()):
            self.command(new).run(['shop'], None)
        project = os.path.join(self.tmpdir, 'shop')
        os.chdir(project)
        sys.path.insert(0, project)
        try:
            with contextlib.redirect_stdout(io.StringIO()):
                self.command(NEWSPIDER_MODULE='spiders', BOT_NAME='shop').run(['items', 'shop.example'], genopts())
            self.assertTrue(os.path.exists(os.path.join(project, 'spiders', 'items.py')))
            self.assertEqual(generated_spider(os.path.join(project, 'spiders', 'items.py'))().start_urls,
                             ['https://shop.example/'])
        finally:
            sys.path.remove(project)
            sys.modules.pop('spiders', None)


class TestRunCommand(unittest.TestCase):

    def command(self, **settings):
        command = run.Command()
        command.settings = Settings(settings)
        command.crawler_process = MagicMock()
        command.crawler_process.bootstrap_failed = False
        return command

    def test_runs_a_standalone_file_like_runspider(self):
        module = types.ModuleType('fake_spiders')
        module.SpiderA = _SpiderA
        _SpiderA.__module__ = 'fake_spiders'
        with tempfile.TemporaryDirectory() as tmpdir:
            spider_file = os.path.join(tmpdir, 'spider.py')
            open(spider_file, 'w').close()
            command = self.command()
            with patch.object(run, '_import_file', return_value=module):
                command.run([spider_file], SimpleNamespace(spargs={'x': '1'}))
        command.crawler_process.crawl.assert_called_once_with(_SpiderA, x='1')
        command.crawler_process.start.assert_called_once_with()
        self.assertEqual(command.exitcode, 0)

    def test_project_with_a_single_spider_runs_without_arguments(self):
        command = self.command(NEWSPIDER_MODULE='spiders')
        with patch.object(run.DependencyInjection, 'load_all_spider',
                          return_value={'only': _SpiderA}) as load:
            command.run([], SimpleNamespace(spargs={}))
        load.assert_called_once_with('./spiders')
        command.crawler_process.crawl.assert_called_once_with(_SpiderA)

    def test_project_with_several_spiders_needs_a_name(self):
        spiders = {'b': _SpiderB, 'a': _SpiderA}
        with patch.object(run.DependencyInjection, 'load_all_spider', return_value=spiders):
            command = self.command(NEWSPIDER_MODULE='spiders')
            with self.assertRaises(UsageError) as caught:
                command.run([], SimpleNamespace(spargs={}))
            self.assertIn('a, b', str(caught.exception))
            command.crawler_process.crawl.assert_not_called()

            command = self.command(NEWSPIDER_MODULE='spiders')
            command.run(['b'], SimpleNamespace(spargs={}))
        command.crawler_process.crawl.assert_called_once_with(_SpiderB)

    def test_unknown_spider_name(self):
        with patch.object(run.DependencyInjection, 'load_all_spider', return_value={'a': _SpiderA}):
            command = self.command(NEWSPIDER_MODULE='spiders')
            with self.assertRaises(UsageError):
                command.run(['zzz'], SimpleNamespace(spargs={}))

    def test_project_without_spiders(self):
        with patch.object(run.DependencyInjection, 'load_all_spider', return_value={}):
            command = self.command(NEWSPIDER_MODULE='spiders')
            with self.assertRaises(UsageError):
                command.run([], SimpleNamespace(spargs={}))

    def test_outside_a_project(self):
        command = self.command()
        with self.assertRaises(UsageError) as caught:
            command.run([], SimpleNamespace(spargs={}))
        self.assertIn('No active project', str(caught.exception))

    def test_missing_file(self):
        command = self.command()
        with self.assertRaises(UsageError):
            command.run(['does_not_exist.py'], SimpleNamespace(spargs={}))

    def test_too_many_arguments(self):
        with self.assertRaises(UsageError):
            self.command().run(['a', 'b'], SimpleNamespace(spargs={}))


_SPIDER_FILES = itertools.count()  # a name of its own for every spider file a test makes


class TestWhenACrawlFails(unittest.TestCase):
    """A crawl that cannot start, or that raises on its way, ends the process
    with 1, so that what started it (a script, a container, the Web UI) can tell."""

    # nothing listens there: the one request of the spider is refused at once
    REFUSED = 'http://127.0.0.1:9/never'
    SOURCE = '''
        from aiofox.spider import Spider


        class NoDatabase:
            @classmethod
            def from_crawler(cls, crawler):
                return cls()

            def open_spider(self, spider):
                raise ConnectionError('the database cannot be reached')


        class NoScheduler:
            @classmethod
            def from_crawler(cls, crawler):
                raise ValueError('SHARD_ID is not set')


        class TheSpider(Spider):
            name = 'the_spider'
            start_urls = ['@@URL@@']
        @@BODY@@
        '''

    def run_spider(self, body=''):
        """The exit code of `aiofox runspider` on a spider whose class body is *body*."""
        # the body goes where the placeholder is, one level in from the class; a file
        # of its own per call, imported under a name of its own
        source = self.SOURCE.replace('@@URL@@', self.REFUSED).replace(
            '@@BODY@@', textwrap.indent(textwrap.dedent(body).strip('\n'), ' ' * 4).strip('\n'))
        name = f'the_spider_{next(_SPIDER_FILES)}'
        with tempfile.TemporaryDirectory() as tmpdir:
            path = os.path.join(tmpdir, f'{name}.py')
            with open(path, 'w', encoding='utf-8') as file:
                file.write(textwrap.dedent(source))
            command = runspider.Command()
            command.settings = Settings({'LOG_LEVEL': 'CRITICAL', 'RETRY_ENABLED': False})
            command.crawler_process = call_grace_instance('crawler_process', command.settings)
            with contextlib.redirect_stdout(io.StringIO()):
                command.run([path], SimpleNamespace(spargs={}))
            sys.modules.pop(name, None)
            return command.exitcode, command.crawler_process.bootstrap_failed

    def test_a_crawl_that_runs_ends_with_0(self):
        # its only request is refused: an error in the log, and a crawl that ends normally
        self.assertEqual(self.run_spider(), (0, False))

    def test_a_pipeline_that_cannot_open_makes_the_process_exit_with_1(self):
        body = "custom_settings = {'ITEM_PIPELINES': {__name__ + '.NoDatabase': 300}}"
        self.assertEqual(self.run_spider(body), (1, True))

    def test_a_scheduler_that_cannot_be_built_makes_the_process_exit_with_1(self):
        self.assertEqual(self.run_spider("custom_settings = {'SCHEDULER': __name__ + '.NoScheduler'}"), (1, True))

    def test_a_spider_with_nothing_to_start_from(self):
        self.assertEqual(self.run_spider('start_urls = []'), (1, True))


class TestCliLoggingOptions(unittest.TestCase):
    """-L / --logfile / --nolog take effect when the crawler process starts."""

    def setUp(self):
        # put the shared logger back the way the other tests expect it
        self.addCleanup(LogFormatter.get_logger, logger, settings=Settings({'LOG_LEVEL': 'CRITICAL'}))

    @staticmethod
    def options(**kwargs):
        options = dict(set=[], logfile=None, loglevel=None, nolog=False, pidfile=None,
                       spargs=[], output=None, overwrite_output=None, output_format=None)
        options.update(kwargs)
        return SimpleNamespace(**options)

    def start_process(self, **kwargs):
        command = run.Command()
        command.settings = Settings()
        command.process_options([], self.options(**kwargs))
        return call_grace_instance('crawler_process', command.settings)

    def test_logfile_logs_to_the_given_file(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            logfile = os.path.join(tmpdir, 'run.log')
            self.start_process(logfile=logfile, loglevel='CRITICAL')
            logger.critical('written to the log file')
            with open(logfile, encoding='utf-8') as f:
                self.assertIn('written to the log file', f.read())
            # release the file before the temporary directory goes away
            LogFormatter.get_logger(logger, settings=Settings({'LOG_LEVEL': 'CRITICAL'}))

    def test_loglevel_filters_the_console_output(self):
        output = io.StringIO()
        with patch('sys.stdout', new=output):
            self.start_process(loglevel='WARNING')
            logger.info('hidden at WARNING level')
            logger.warning('shown at WARNING level')
        self.assertNotIn('hidden', output.getvalue())
        self.assertIn('shown', output.getvalue())

    def test_nolog_silences_the_console(self):
        output = io.StringIO()
        with patch('sys.stdout', new=output):
            self.start_process(nolog=True)
            logger.critical('silenced')
        self.assertEqual(output.getvalue(), '')


class TestCommandsAreRegistered(unittest.TestCase):

    def test_new_and_run_are_available(self):
        from aiofox.cmdline import _get_commands_dict
        commands = _get_commands_dict(Settings(), inproject=False)
        self.assertIn('new', commands)
        self.assertIn('run', commands)
        self.assertIsInstance(commands['new'], startproject.Command)
        self.assertIsInstance(commands['run'], run.Command)


class TestCommandHelp(unittest.TestCase):
    """`aiofox <command> -h`, and the help that comes with a usage error."""

    def test_the_help_of_every_command_can_be_formatted(self):
        # loading the commands binds the `aiofox.commands.list` submodule to the name `list`
        # of the commands package: nothing defined there may rely on the built-in one
        from aiofox import commands as commands_package
        from aiofox.cmdline import _get_commands_dict
        from aiofox.commands import AiofoxHelpFormatter
        from aiofox.commands.list import Command as ListCommand
        self.assertIs(commands_package.list, sys.modules[ListCommand.__module__])
        for inproject in (False, True):
            for name, command in sorted(_get_commands_dict(Settings(), inproject=inproject).items()):
                with self.subTest(command=name, inproject=inproject):
                    parser = argparse.ArgumentParser(
                        formatter_class=AiofoxHelpFormatter, usage=f"aiofox {name} {command.syntax()}",
                        conflict_handler='resolve', description=command.long_desc())
                    command.settings = Settings()
                    command.add_options(parser)
                    self.assertIn(f"aiofox {name}", parser.format_help())

    def test_help_wrapped_after_a_colon_is_left_as_it_is(self):
        # a part ending in a colon is a heading only where argparse puts one. In the help of an
        # option it is text, and used to be titled and underlined as if it were a heading
        from aiofox.commands import AiofoxHelpFormatter
        parser = argparse.ArgumentParser(prog="aiofox demo", formatter_class=AiofoxHelpFormatter)
        parser.add_argument("-s", "--set", metavar="NAME=VALUE", help="set a setting")
        parser.add_argument("--interval", metavar="SEC",
                            help="seconds between two refreshes with --watch (default: 2)")
        # a terminal 78 columns wide: argparse wraps the help of --interval right after its colon
        with patch.dict(os.environ, {"COLUMNS": "78"}):
            lines = parser.format_help().splitlines()
        wrapped = "seconds between two refreshes with --watch (default:"
        at = next(index for index, line in enumerate(lines) if line.endswith(wrapped))
        self.assertEqual(lines[at + 1].strip(), "2)")
        self.assertEqual(lines[lines.index("Options") + 1], "=======")
        # the underlines of the two headings are the only lines of equal signs
        self.assertEqual([line for line in lines if line and set(line) == {"="}], ["=====", "======="])


if __name__ == '__main__':
    unittest.main()
