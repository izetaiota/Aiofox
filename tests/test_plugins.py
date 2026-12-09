"""Plugins: what a plugin may store and what it may not; how a crawl gets the
middlewares, pipelines and settings of the plugins it names in ``PLUGINS``; and
the two commands that go with them, ``aiofox plugins`` and ``aiofox newplugin``
(with the plugin package it creates, on a real crawl)."""
import contextlib
import importlib.util
import io
import os
import py_compile
import shutil
import sys
import tempfile
import unittest
from os.path import join
from types import SimpleNamespace
from unittest.mock import patch

from aiofox import call_grace_instance
from aiofox import plugins as plugin_api
from aiofox.commands import newplugin, plugins
from aiofox.crawler import Crawler
from aiofox.exceptions import UsageError
from aiofox.plugins import ADDON, additions_of, apply_plugins, describe, kept_below, plugin_of
from aiofox.settings import SETTINGS_PRIORITIES, BaseSettings, Settings
from aiofox.spider import Spider
from aiofox.utils.common import build_component_list
from aiofox.utils.log import logger

from test_crawl_e2e import _CrawlCase

HERE = __name__
PLUGIN = f'{HERE}.DemoPlugin'
MIDDLEWARE = f'{HERE}.MarkingMiddleware'
PIPELINE = f'{HERE}.KeepingPipeline'
REDIRECT = 'aiofox.libs.downloadermiddlewares.redirect.RedirectMiddleware'
LOGSTATS = 'aiofox.libs.extensions.logstats.LogStats'
# what the middleware and the pipeline below see of a crawl
SEEN = {'requests': [], 'items': []}


# -- a plugin, its middleware and its pipeline ---------------------------------


class DemoPlugin:
    """A plugin the way doc/plugins.md writes one."""

    @classmethod
    def add_or_modify_settings(cls, settings):
        settings.set('DEMO_ENABLED', False, priority='addon')
        settings.set('DEMO_TIMES', 3)  # no priority given: it stays below the project's all the same
        settings['DOWNLOADER_MIDDLEWARES_BASE'].set(MIDDLEWARE, 600, priority='addon')
        settings['ITEM_PIPELINES_BASE'].set(PIPELINE, 300, priority='addon')


class BossyPlugin:
    """One that asks for the highest priorities there are."""

    @classmethod
    def add_or_modify_settings(cls, settings):
        settings.set('DEMO_TIMES', 100, priority='cmdline')
        settings['DOWNLOADER_MIDDLEWARES_BASE'].set(MIDDLEWARE, 999, priority='spider')


class FullPlugin:
    """One that switches a built-in middleware off and moves an extension."""

    @classmethod
    def add_or_modify_settings(cls, settings):
        settings['DOWNLOADER_MIDDLEWARES_BASE'].set(MIDDLEWARE, 600, priority='addon')
        settings['DOWNLOADER_MIDDLEWARES_BASE'].set(REDIRECT, None, priority='addon')
        settings['ITEM_PIPELINES_BASE'].set(PIPELINE, 300, priority='addon')
        settings['EXTENSIONS_BASE'].set(LOGSTATS, 10, priority='addon')
        settings.set('DEMO_TIMES', 3, priority='addon')


class MarkingMiddleware:
    def __init__(self, times):
        self.times = times

    @classmethod
    def from_crawler(cls, crawler):
        return cls(crawler.settings.getint('DEMO_TIMES'))

    def process_request(self, request, spider):
        request.headers['X-Demo'] = '1'
        SEEN['requests'].append((request.url, self.times))


class KeepingPipeline:
    def process_item(self, item, spider):
        SEEN['items'].append(item)
        return item


class NotAPlugin:
    pass


class _Spider(Spider):
    name = 'demo_spider'

    async def parse(self, response):
        yield


def crawler_with(**settings):
    return call_grace_instance(Crawler, _Spider, settings=Settings({'LOG_LEVEL': 'CRITICAL', **settings}))


def added(paths):
    """The components of the list that are not Aiofox's own."""
    return [path for path in paths if not path.startswith('aiofox.')]


def middlewares_of(crawler):
    return build_component_list(crawler.settings.getwithbase('DOWNLOADER_MIDDLEWARES'))


def pipelines_of(crawler):
    return build_component_list(crawler.settings.getwithbase('ITEM_PIPELINES'))


# -- what a plugin may store ---------------------------------------------------


class TestWhatAPluginMayStore(unittest.TestCase):

    def test_the_project_keeps_the_upper_hand_whatever_the_plugin_asks_for(self):
        # what the project, the spider and the command line gave before any plugin ran
        settings = Settings({'DEMO_TIMES': 9, 'DEMO_HEADER': 'project'})
        with kept_below(settings, ADDON):
            settings.set('DEMO_TIMES', 3)  # project by default: kept below the project
            settings.set('DEMO_HEADER', 'plugin', priority='cmdline')
            settings['DEMO_BRACKET'] = True
            settings.update({'DEMO_UPDATED': 1}, priority='spider')
            settings.setdict({'DEMO_DICT': 2}, 'cmdline')
            settings.set('DEMO_NEW', 'new', priority='cmdline')
        self.assertEqual((settings['DEMO_TIMES'], settings['DEMO_HEADER']), (9, 'project'))
        self.assertEqual(settings.getpriority('DEMO_TIMES'), SETTINGS_PRIORITIES['project'])
        for name in ('DEMO_BRACKET', 'DEMO_UPDATED', 'DEMO_DICT', 'DEMO_NEW'):
            self.assertEqual(settings.getpriority(name), ADDON, name)

    def test_the_settings_objects_it_holds_are_kept_below_too(self):
        settings = Settings()
        settings['DOWNLOADER_MIDDLEWARES_BASE'].set('aiofox.Foo', 5, priority='project')
        with kept_below(settings, ADDON):
            settings['DOWNLOADER_MIDDLEWARES_BASE'].set('aiofox.Foo', 1, priority='cmdline')
            settings['DOWNLOADER_MIDDLEWARES_BASE'].set('aiofox.Bar', 2, priority='project')
        base = settings['DOWNLOADER_MIDDLEWARES_BASE']
        # the project's own entry stays; the plugin's is in, below it
        self.assertEqual((base['aiofox.Foo'], base['aiofox.Bar']), (5, 2))
        self.assertEqual((base.getpriority('aiofox.Foo'), base.getpriority('aiofox.Bar')),
                         (SETTINGS_PRIORITIES['project'], ADDON))

    def test_a_settings_object_given_as_a_value_is_kept_below(self):
        settings = Settings()
        with kept_below(settings, ADDON):
            settings.set('ITEM_PIPELINES_BASE', BaseSettings({'aiofox.Foo': 300}, priority='cmdline'))
        self.assertEqual(settings['ITEM_PIPELINES_BASE'].getpriority('aiofox.Foo'), ADDON)
        self.assertEqual(settings.getpriority('ITEM_PIPELINES_BASE'), ADDON)

    def test_a_settings_object_stored_in_the_meantime_is_kept_below(self):
        settings = Settings()
        with kept_below(settings, ADDON):
            # a plain dict in the place of a settings object: a new settings object is made of it
            settings.set('ITEM_PIPELINES_BASE', {'aiofox.Foo': 300})
            settings['ITEM_PIPELINES_BASE'].set('aiofox.Bar', 200, priority='cmdline')
        self.assertEqual(settings['ITEM_PIPELINES_BASE'].getpriority('aiofox.Bar'), ADDON)

    def test_a_plugin_does_not_delete_what_the_project_gave(self):
        settings = Settings({'DEMO_TIMES': 9})
        with kept_below(settings, ADDON):
            settings.delete('DEMO_TIMES')
        self.assertEqual(settings['DEMO_TIMES'], 9)

    def test_the_settings_are_as_they_were_once_it_is_over(self):
        settings = Settings()
        nested = settings['DOWNLOADER_MIDDLEWARES_BASE']
        with self.assertRaises(RuntimeError):
            with kept_below(settings, ADDON):
                settings.set('DEMO_TIMES', 3)
                raise RuntimeError('a plugin that fails on the way')
        for target in (settings, nested):
            self.assertNotIn('set', vars(target))
            self.assertNotIn('delete', vars(target))
        settings.set('DEMO_TIMES', 7, priority='project')
        self.assertEqual(settings.getpriority('DEMO_TIMES'), SETTINGS_PRIORITIES['project'])


# -- a crawl that names a plugin -----------------------------------------------


class TestPluginsOnACrawl(unittest.TestCase):

    def test_a_plugin_only_acts_when_the_project_names_it(self):
        off = crawler_with()
        self.assertEqual((added(middlewares_of(off)), added(pipelines_of(off))), ([], []))
        self.assertIsNone(off.settings['DEMO_TIMES'])
        on = crawler_with(PLUGINS={PLUGIN: 0})
        self.assertEqual(added(middlewares_of(on)), [MIDDLEWARE])
        self.assertEqual(added(pipelines_of(on)), [PIPELINE])
        self.assertEqual((on.settings['DEMO_TIMES'], on.settings.getpriority('DEMO_TIMES')), (3, ADDON))
        self.assertEqual(on.settings['DEMO_ENABLED'], False)

    def test_the_project_the_spider_and_the_command_line_win(self):
        settings = Settings({'DEMO_TIMES': 9, 'PLUGINS': {PLUGIN: 0}})
        settings.set('DEMO_ENABLED', True, priority='cmdline')
        crawler = call_grace_instance(Crawler, _Spider, settings=settings)
        self.assertEqual((crawler.settings['DEMO_TIMES'], crawler.settings['DEMO_ENABLED']), (9, True))

        class _Picky(_Spider):
            custom_settings = {'DEMO_TIMES': 7}

        picked = call_grace_instance(Crawler, _Picky, settings=Settings({'LOG_LEVEL': 'CRITICAL', 'PLUGINS': {PLUGIN: 0}}))
        self.assertEqual(picked.settings['DEMO_TIMES'], 7)

    def test_a_plugin_that_asks_for_more_gets_no_more(self):
        crawler = crawler_with(PLUGINS={f'{HERE}.BossyPlugin': 0})
        base = crawler.settings['DOWNLOADER_MIDDLEWARES_BASE']
        self.assertEqual((base[MIDDLEWARE], base.getpriority(MIDDLEWARE)), (999, ADDON))
        self.assertEqual((crawler.settings['DEMO_TIMES'], crawler.settings.getpriority('DEMO_TIMES')), (100, ADDON))

    def test_the_project_switches_a_component_of_the_plugin_off(self):
        crawler = crawler_with(PLUGINS={PLUGIN: 0}, DOWNLOADER_MIDDLEWARES={MIDDLEWARE: None})
        self.assertEqual(added(middlewares_of(crawler)), [])
        self.assertEqual(added(pipelines_of(crawler)), [PIPELINE])
        # it may also give the component an order of its own
        crawler = crawler_with(PLUGINS={PLUGIN: 0}, DOWNLOADER_MIDDLEWARES_BASE={MIDDLEWARE: 5})
        self.assertEqual(crawler.settings.getwithbase('DOWNLOADER_MIDDLEWARES')[MIDDLEWARE], 5)

    def test_plugins_act_in_the_order_they_are_named(self):
        crawler = crawler_with(PLUGINS={PLUGIN: 0, f'{HERE}.BossyPlugin': 0})
        self.assertEqual(crawler.settings['DEMO_TIMES'], 100)
        crawler = crawler_with(PLUGINS={f'{HERE}.BossyPlugin': 0, PLUGIN: 0})
        self.assertEqual(crawler.settings['DEMO_TIMES'], 3)

    def test_what_is_not_a_plugin_is_said_to_be_one(self):
        with self.assertRaises(TypeError) as caught:
            crawler_with(PLUGINS={f'{HERE}.NotAPlugin': 0})
        self.assertEqual(str(caught.exception),
                         f'{HERE}.NotAPlugin is not a plugin: a plugin is a class with add_or_modify_settings(settings)')

    def test_a_class_that_is_not_there(self):
        with self.assertRaises(ModuleNotFoundError):
            crawler_with(PLUGINS={'tests.no_such_module.Plugin': 0})

    def test_the_log_names_the_plugins_that_are_on(self):
        lines = []
        handler = logger.add(lines.append, format='{message}')
        try:
            crawler_with(PLUGINS={PLUGIN: 0}, LOG_LEVEL='INFO')
        finally:
            logger.remove(handler)
        self.assertTrue(any('Enabled plugins' in line and 'DemoPlugin' in line for line in lines), lines)

    def test_what_a_plugin_adds(self):
        self.assertEqual(additions_of(PLUGIN).downloader_middlewares, [(MIDDLEWARE, 600)])
        self.assertEqual(additions_of(PLUGIN).item_pipelines, [(PIPELINE, 300)])
        self.assertEqual(additions_of(PLUGIN).settings, {'DEMO_ENABLED': False, 'DEMO_TIMES': 3})
        self.assertEqual(describe(additions_of(f'{HERE}.FullPlugin')), [
            f'downloader middlewares  {REDIRECT} (off)',
            f'downloader middlewares  {MIDDLEWARE} (600)',
            f'item pipelines  {PIPELINE} (300)',
            f'extensions  {LOGSTATS} (10)',
            'settings  DEMO_TIMES = 3',
        ])

    def test_applying_and_finding(self):
        settings = Settings({'PLUGINS': {PLUGIN: 0}})
        self.assertEqual(apply_plugins(settings), [DemoPlugin])
        self.assertEqual(settings['DEMO_TIMES'], 3)
        self.assertIs(plugin_of(PLUGIN), DemoPlugin)
        with self.assertRaises(TypeError):
            plugin_of(f'{HERE}.NotAPlugin')

    def test_the_commands_are_there(self):
        from aiofox.cmdline import _get_commands_dict
        commands = _get_commands_dict(Settings(), inproject=False)
        self.assertIsInstance(commands['plugins'], plugins.Command)
        self.assertIsInstance(commands['newplugin'], newplugin.Command)
        self.assertEqual(commands['plugins'].syntax(), '[options]')
        self.assertEqual(commands['newplugin'].syntax(), '<name> [project_dir]')


# -- `aiofox plugins` -----------------------------------------------------------


def entry_point(name, value, package='aiofox-demo', version='0.1.0'):
    return SimpleNamespace(name=name, value=value, dist=SimpleNamespace(name=package, version=version))


def listing(settings=None, inproject=False, installed=()):
    """What `aiofox plugins` prints with these entry points, inside a project or not."""
    command = plugins.Command()
    command.settings = settings if settings is not None else Settings()
    out = io.StringIO()
    with patch.object(plugin_api, 'entry_points', return_value=list(installed)), \
            patch.object(plugins, 'inside_project', return_value=inproject), \
            contextlib.redirect_stdout(out):
        command.run([], None)
    return out.getvalue(), command.exitcode


class TestThePluginsCommand(unittest.TestCase):

    def test_nothing_installed(self):
        said, exitcode = listing()
        self.assertEqual(exitcode, 0)
        self.assertIn('No plugin is installed', said)
        self.assertIn('Run it inside a project', said)

    def test_what_is_installed_and_what_it_adds(self):
        said, exitcode = listing(installed=[
            entry_point('later', 'tests_later:Plugin', 'aiofox-later', '2.0'),
            entry_point('demo', PLUGIN, 'aiofox-demo', '0.1.0')])
        # sorted by name; the one that cannot be loaded is said so, and makes the exit code
        self.assertEqual(said.splitlines(), [
            'Installed plugins:',
            'demo (aiofox-demo 0.1.0)  not enabled',
            f'    downloader middlewares  {MIDDLEWARE} (600)',
            f'    item pipelines  {PIPELINE} (300)',
            '    settings  DEMO_ENABLED = False, DEMO_TIMES = 3',
            'later (aiofox-later 2.0)  not enabled',
            '    could not be loaded: ModuleNotFoundError("No module named \'tests_later\'")',
            '',
            'Run it inside a project to see which plugins it enables.',
        ])
        self.assertEqual(exitcode, 1)

    def test_one_the_project_turns_on(self):
        said, exitcode = listing(Settings({'PLUGINS': {PLUGIN: 0}}), inproject=True,
                                 installed=[entry_point('demo', f'{PLUGIN}'.replace('.', ':'))])
        self.assertEqual(exitcode, 0)
        self.assertIn('demo (aiofox-demo 0.1.0)  enabled', said)
        self.assertNotIn('Run it inside a project', said)

    def test_one_the_project_names_whose_package_declares_nothing(self):
        said, exitcode = listing(Settings({'PLUGINS': {PLUGIN: 0}}), inproject=True)
        self.assertEqual(exitcode, 0)
        self.assertIn(f'{PLUGIN}  enabled (no entry point: no package declares it)', said)
        self.assertIn(f'    downloader middlewares  {MIDDLEWARE} (600)', said)

    def test_it_takes_no_argument(self):
        command = plugins.Command()
        command.settings = Settings()
        with self.assertRaises(UsageError):
            command.run(['demo'], None)


# -- `aiofox newplugin` ---------------------------------------------------------


def new_plugin(case, name, *where):
    """Run `aiofox newplugin <name> [dir]` and return (what it printed, its exit code)."""
    command = newplugin.Command()
    command.settings = Settings({'LOG_ENABLED': False})
    out = io.StringIO()
    with contextlib.redirect_stdout(out):
        command.run([name, *where], None)
    return out.getvalue(), command.exitcode


def make_plugin(case, name):
    """A plugin package `aiofox newplugin` made, importable until the test is
    over. Returns the package directory."""
    root = tempfile.mkdtemp(prefix=f'aiofox_newplugin_{name}_')
    package_dir = join(root, 'plugin')
    said, exitcode = new_plugin(case, name, package_dir)
    assert exitcode == 0, said
    source = join(package_dir, 'src')
    package = f'aiofox_{name}'

    def forget():
        sys.path.remove(source)
        for loaded in [loaded for loaded in sys.modules if loaded.split('.')[0] == package]:
            del sys.modules[loaded]
        shutil.rmtree(root, True)

    sys.path.insert(0, source)
    case.addCleanup(forget)
    return package_dir


class TestTheNewPluginCommand(unittest.TestCase):

    def setUp(self):
        self.root = tempfile.mkdtemp(prefix='aiofox_newplugin_')
        self.addCleanup(shutil.rmtree, self.root, True)

    def files(self, directory):
        return sorted(os.path.relpath(join(where, name), directory).replace(os.sep, '\\')
                      for where, _, names in os.walk(directory) for name in names)

    def test_it_makes_a_plugin_package(self):
        directory = join(self.root, 'plugin')
        said, exitcode = new_plugin(self, 'demo', directory)
        self.assertEqual(exitcode, 0)
        self.assertIn('"aiofox_demo.Plugin": 0', said)
        self.assertEqual(self.files(directory), [
            '.gitignore', 'README.md', 'pyproject.toml',
            'src\\aiofox_demo\\__init__.py', 'src\\aiofox_demo\\middlewares.py', 'src\\aiofox_demo\\pipelines.py',
            'tests\\test_plugin.py',
        ])
        for name in self.files(directory):
            with open(join(directory, name.replace('\\', os.sep)), encoding='utf-8') as file:
                text = file.read()
            self.assertNotIn('.tmpl', name)
            # nothing is left for the template engine to fill in
            self.assertFalse([line for line in text.splitlines() if '$' in line], name)
            if name.endswith('.py'):
                py_compile.compile(join(directory, name.replace('\\', os.sep)), doraise=True)
        with open(join(directory, 'pyproject.toml'), encoding='utf-8') as file:
            pyproject = file.read()
        for line in ('name = "aiofox-demo"', '[project.entry-points."aiofox.plugins"]', 'demo = "aiofox_demo:Plugin"'):
            self.assertIn(line, pyproject)
        with open(join(directory, 'src', 'aiofox_demo', 'middlewares.py'), encoding='utf-8') as file:
            self.assertIn("request.headers.setdefault('X-Demo', self.header)", file.read())

    def test_the_directory_is_named_after_the_plugin_unless_given(self):
        working = join(self.root, 'working')
        os.mkdir(working)
        # back to where the test was when it is over: the temporary directory goes
        # right after, and a process whose working directory is gone cannot even
        # ask for it (on Linux)
        self.addCleanup(os.chdir, os.getcwd())
        os.chdir(working)
        said, exitcode = new_plugin(self, 'demo2')
        self.assertEqual(exitcode, 0)
        self.assertTrue(os.path.exists(join(working, 'aiofox-demo2', 'pyproject.toml')))

    def test_a_name_that_cannot_be_a_module(self):
        for name in ('Demo', '2demo', 'demo-x', ''):
            with self.subTest(name=name):
                said, exitcode = new_plugin(self, name, join(self.root, 'bad'))
                self.assertEqual(exitcode, 1)
                self.assertIn('Plugin names must begin with a lower-case letter', said)
        self.assertEqual(os.listdir(self.root), [])

    def test_it_will_not_write_over_a_package(self):
        directory = join(self.root, 'plugin')
        os.mkdir(directory)
        with open(join(directory, 'pyproject.toml'), 'w') as file:
            file.write('')
        said, exitcode = new_plugin(self, 'demo', directory)
        self.assertEqual((exitcode, 'pyproject.toml already exists' in said), (1, True))

    def test_a_module_that_already_exists(self):
        with patch.object(newplugin, 'find_spec', return_value=object()):
            said, exitcode = new_plugin(self, 'demo', join(self.root, 'plugin'))
        self.assertEqual((exitcode, "Module 'aiofox_demo' already exists" in said), (1, True))
        self.assertFalse(os.path.exists(join(self.root, 'plugin')))

    def test_the_name_is_wanted(self):
        command = newplugin.Command()
        command.settings = Settings()
        for args in ([], ['demo', 'here', 'there']):
            with self.subTest(args=args), self.assertRaises(UsageError):
                command.run(args, None)

    def test_the_plugin_it_makes_adds_what_the_template_says(self):
        make_plugin(self, 'demo')
        additions = additions_of('aiofox_demo.Plugin')
        self.assertEqual(additions.downloader_middlewares, [('aiofox_demo.middlewares.DemoMiddleware', 600)])
        self.assertEqual(additions.item_pipelines, [('aiofox_demo.pipelines.DemoPipeline', 300)])
        self.assertEqual(additions.settings, {'DEMO_HEADER': '1', 'DEMO_KEEP': 100})
        crawler = crawler_with(PLUGINS={'aiofox_demo.Plugin': 0}, DEMO_KEEP=5)
        self.assertEqual((crawler.settings['DEMO_KEEP'], crawler.settings['DEMO_HEADER']), (5, '1'))
        self.assertEqual(added(middlewares_of(crawler)), ['aiofox_demo.middlewares.DemoMiddleware'])

    def test_the_test_it_comes_with_passes(self):
        directory = make_plugin(self, 'demo2')
        spec = importlib.util.spec_from_file_location('the_test_of_the_new_plugin', join(directory, 'tests', 'test_plugin.py'))
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        result = unittest.TextTestRunner(stream=io.StringIO()).run(unittest.defaultTestLoader.loadTestsFromModule(module))
        self.assertEqual((result.testsRun, result.wasSuccessful()), (2, True))
        self.assertEqual(result.errors + result.failures, [])


# -- a crawl -------------------------------------------------------------------


class _Echo(Spider):
    """Makes an item of the headers the test site echoes back."""

    name = 'plugin_echo'

    async def parse(self, response):
        yield await response.json


class TestPluginsEndToEnd(_CrawlCase):

    def setUp(self):
        super().setUp()
        SEEN['requests'].clear()
        SEEN['items'].clear()

    async def test_the_middleware_and_the_pipeline_of_a_plugin_run(self):
        crawler, _ = await self.crawl(_Echo, [f'{self.base}/echo'], PLUGINS={PLUGIN: 0})
        # the middleware marked the request, and read the plugin's setting through the crawler
        self.assertEqual([(url.rsplit('/', 1)[-1], times) for url, times in SEEN['requests']], [('echo', 3)])
        # the item is what the site echoed: the header is there
        self.assertEqual([item.get('x-demo') for item in SEEN['items']], ['1'])
        self.assertEqual((crawler.settings['DEMO_TIMES'], crawler.settings['DEMO_ENABLED']), (3, False))

    async def test_what_the_project_gives_wins_on_a_crawl(self):
        await self.crawl(_Echo, [f'{self.base}/echo'], PLUGINS={PLUGIN: 0}, DEMO_TIMES=8)
        self.assertEqual([times for _, times in SEEN['requests']], [8])

    async def test_the_plugin_a_new_package_makes_works_on_a_crawl(self):
        make_plugin(self, 'demo')
        crawler, _ = await self.crawl(_Echo, [f'{self.base}/echo'], PLUGINS={'aiofox_demo.Plugin': 0})
        pipeline, = [item_pipeline for item_pipeline in crawler.engine.scraper.itemproc.middlewares
                     if hasattr(item_pipeline, 'recent')]
        # its middleware added the header the site echoed, its pipeline kept the item made of it
        self.assertEqual([item.get('x-demo') for item in pipeline.recent], ['1'])


if __name__ == '__main__':
    unittest.main()
