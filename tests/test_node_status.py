"""What a node says of itself in Redis (the ``NodeStatus`` extension), what is
read back of it, and ``aiofox nodes``, on an in-memory Redis (``fakeredis``;
skipped when it is not installed)."""
import asyncio
import contextlib
import importlib.util
import io
import json
import os
import socket
import unittest
from datetime import datetime
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

from redis.exceptions import ConnectionError as RedisConnectionError

from aiofox import call_grace_instance
from aiofox.commands import nodes
from aiofox.crawler import Crawler
from aiofox.exceptions import UsageError
from aiofox.libs.extensions.nodestatus import RUNNING, NodeStatus, bases_in, nodes_in, read_nodes
from aiofox.settings import Settings
from aiofox.spider import Spider

from test_crawl_e2e import _CrawlCase

FAKE_REDIS = importlib.util.find_spec('fakeredis') is not None
if FAKE_REDIS:
    from fakeredis import FakeServer
    from fakeredis import FakeRedis as SyncFakeRedis
    from fakeredis.aioredis import FakeRedis


def setUpModule():
    if FAKE_REDIS:
        # fakeredis reads its command table the first time a server is made, through json.load();
        # a crawl that ran earlier in this process replaced json.loads with ujson's, which takes
        # none of what json.load() passes
        with patch('json.load', lambda fp: json.JSONDecoder().decode(fp.read())):
            FakeServer()

CLIENT = 'aiofox.libs.extensions.nodestatus.create_redis_client'
TEMPLATE = '%(spider)s:nodes:'
SPIDER = SimpleNamespace(name='node_test')
URI = 'redis://127.0.0.1:6379/0'


class _Stats:
    def __init__(self, **values):
        self.values = values

    def get_stats(self):
        return dict(self.values)


async def fields_of(server, key):
    """The hash *key* as text."""
    return {name.decode(): value.decode() for name, value in (await server.hgetall(key)).items()}


class _Spider(Spider):
    name = 'node_test'

    async def parse(self, response):
        yield


@unittest.skipUnless(FAKE_REDIS, 'fakeredis is not installed')
class TestWhatANodeSaysOfItself(unittest.IsolatedAsyncioTestCase):
    """One in-memory Redis per test; every client opened on it is closed after."""

    def setUp(self):
        self.server = FakeServer()
        self.clients = []

    async def asyncTearDown(self):
        for client in self.clients:
            await client.aclose()

    def client(self):
        client = FakeRedis(server=self.server)
        self.clients.append(client)
        return client

    def node(self, **kwargs):
        return NodeStatus(self.client(), 'node_test:nodes:', node_id='host:4123:ab12cd34', **kwargs)

    async def test_while_it_runs_it_reports_every_interval(self):
        stats = _Stats(**{'response_received_count': 412, 'item_scraped_count': 800,
                          'downloader/exception_count': 5, 'httperror/ignore/404': 2})
        node = self.node(stats=stats, shard=2, interval=0.03)
        posted = []
        report = node.post

        async def counting(spider, status, live_for):
            posted.append((status, live_for))
            return await report(spider, status, live_for)

        node.post = counting
        node.spider_opened(SPIDER)
        await asyncio.sleep(0.1)
        node.task.cancel()

        self.assertGreater(len(posted), 1)
        self.assertEqual(set(posted), {(RUNNING, 3 * node.interval)})
        fields = await fields_of(node.server, node.key)
        self.assertEqual((fields['status'], fields['pages'], fields['items'], fields['failed']),
                         ('running', '412', '800', '3'))  # what the HTTP error filter dropped is no failure
        self.assertEqual((fields['node'], fields['host'], fields['shard'], fields['pid']),
                         ('host:4123:ab12cd34', socket.gethostname(), '2', str(os.getpid())))
        started, updated = (datetime.fromisoformat(fields[name]) for name in ('started', 'updated'))
        self.assertLessEqual(started, updated)
        self.assertEqual(fields['elapsed'], '0')
        # it lives, and is made to live on with every report
        await asyncio.sleep(0.05)
        self.assertGreater(await node.server.ttl(node.key), 0)

    async def test_a_report_lives_what_it_is_given_rounded_up_to_seconds(self):
        server = MagicMock()
        server.hset, server.expire = AsyncMock(), AsyncMock()
        node = NodeStatus(server, 'node_test:nodes:', node_id='n', stats=_Stats(), interval=0.03)
        node.spider_opened(SPIDER)
        node.task.cancel()  # the reports are asked for by hand here
        self.assertTrue(await node.post(SPIDER, RUNNING, live_for=0.09))  # three intervals of 0.03 s
        self.assertTrue(await node.post(SPIDER, 'finished', live_for=3600.0))
        self.assertEqual([call.args for call in server.expire.await_args_list], [(node.key, 1), (node.key, 3600)])

    async def test_a_node_that_stops_reporting_disappears_by_itself(self):
        node = self.node(interval=0.05)
        node.spider_opened(SPIDER)
        await asyncio.sleep(0.02)
        self.assertEqual(await node.server.exists(node.key), 1)
        node.task.cancel()  # it crashes: no report follows, not a last one either
        await asyncio.sleep(1.3)
        self.assertEqual(await node.server.exists(node.key), 0)

    async def test_a_finished_node_says_how_it_ended_and_stays(self):
        node = self.node(stats=_Stats(item_scraped_count=7), interval=30, ttl=3600)
        reader = self.client()
        node.spider_opened(SPIDER)
        await asyncio.sleep(0.02)
        await node.spider_closed(SPIDER, 'finished')

        self.assertIsNone(node.task)
        fields = await fields_of(reader, node.key)
        self.assertEqual((fields['status'], fields['items']), ('finished', '7'))
        self.assertTrue(0 < await reader.ttl(node.key) <= 3600)  # kept for NODE_STATUS_TTL seconds
        await asyncio.sleep(1.1)
        # nothing is written any more: the time left is not put back
        self.assertLessEqual(await reader.ttl(node.key), 3600 - 1)

    async def test_when_redis_cannot_be_reached_it_is_a_warning_not_a_failure(self):
        server = MagicMock()
        server.hset = AsyncMock(side_effect=RedisConnectionError('redis is down'))
        server.expire = AsyncMock()
        server.aclose = AsyncMock()
        node = NodeStatus(server, 'node_test:nodes:', node_id='n', stats=_Stats(), interval=30)
        node.logger = MagicMock()
        node.spider_opened(SPIDER)
        await asyncio.sleep(0.01)  # the report of a running node fails
        await node.spider_closed(SPIDER, 'shutdown')  # and so does the last one

        node.logger.warning.assert_called_once()  # one warning per outage
        self.assertIn('Could not write the node status to Redis', node.logger.warning.call_args.args[0])
        self.assertEqual(str(node.logger.warning.call_args.kwargs['exc']), 'redis is down')
        server.aclose.assert_awaited_once()

    async def crawler_with(self, **settings):
        """A crawler whose components were made, with the extension's client made on this test's Redis."""
        with patch(CLIENT, return_value=self.client()) as made:
            crawler = call_grace_instance(Crawler, _Spider, settings=Settings({'LOG_LEVEL': 'CRITICAL', **settings}))
            await crawler.DI.inject_runner()
        return crawler, made

    def statuses_of(self, crawler):
        return [middleware for middleware in crawler.load('extension').middlewares
                if isinstance(middleware, NodeStatus)]

    async def test_off_unless_a_crawl_turns_it_on(self):
        for settings in ({}, {'NODE_STATUS_ENABLED': False}, {'NODE_STATUS_ENABLED': True, 'NODE_STATUS_INTERVAL': 0}):
            with self.subTest(settings=settings):
                crawler, made = await self.crawler_with(**settings)
                self.assertEqual(self.statuses_of(crawler), [])
                made.assert_not_called()

    async def test_built_from_the_settings_of_the_crawl(self):
        crawler, made = await self.crawler_with(
            NODE_STATUS_ENABLED=True, NODE_STATUS_INTERVAL=0.5, NODE_STATUS_TTL=60, SHARD_ID=1, REDIS_URI=URI)
        node, = self.statuses_of(crawler)
        self.assertEqual((node.base, node.interval, node.ttl, node.shard), ('node_test:nodes:', 0.5, 60.0, 1))
        self.assertEqual(node.key, f'node_test:nodes:{node.node_id}')
        self.assertIs(node.stats, crawler.stats)
        made.assert_called_once_with(URI)


@unittest.skipUnless(FAKE_REDIS, 'fakeredis is not installed')
class TestWhatIsReadOfThem(unittest.TestCase):
    """What `aiofox nodes` reads, from the synchronous side of Redis."""

    def setUp(self):
        self.server = FakeServer()
        self.redis = SyncFakeRedis(server=self.server)
        self.addCleanup(self.redis.close)

    def write(self, key, **fields):
        self.redis.hset(key, mapping=fields)

    def test_every_spider_that_has_nodes(self):
        self.write('quotes:nodes:host-b:2:bbbb', node='host-b:2:bbbb', status='finished', pages='398',
                   items='780', failed='1', shard='1', elapsed='312', pid='2', host='host-b')
        self.write('quotes:nodes:host-a:1:aaaa', node='host-a:1:aaaa', status='running', pages='412',
                   items='800', failed='3', shard='0', elapsed='312', pid='1', host='host-a')
        self.write('other:nodes:host-c:3:cccc', node='host-c:3:cccc', status='running', pages='1', shard='')
        self.redis.hset('quotes:requests:0', 'not', 'a node')  # a queue is no node

        found = read_nodes(self.redis, TEMPLATE)
        self.assertEqual([spider for spider, _ in found], ['other', 'quotes'])
        first, second = found[1][1]  # by node id
        self.assertEqual((first['node'], first['status'], first['shard']), ('host-a:1:aaaa', 'running', 0))
        # numbers come back as numbers
        self.assertEqual((first['pages'], first['items'], first['failed'], first['elapsed'], first['pid']),
                         (412, 800, 3, 312, 1))
        self.assertEqual((first['host'], second['status'], second['shard']), ('host-a', 'finished', 1))
        self.assertEqual(found[0][1][0]['shard'], None)  # a crawl that is not in shards
        self.assertEqual(bases_in(self.redis, TEMPLATE), ['other:nodes:', 'quotes:nodes:'])

    def test_the_nodes_of_one_spider(self):
        self.write('quotes:nodes:host-a:1:aaaa', node='host-a:1:aaaa', status='running', shard='')
        self.write('other:nodes:host-c:3:cccc', node='host-c:3:cccc', status='running', shard='')
        self.assertEqual([spider for spider, _ in read_nodes(self.redis, TEMPLATE, 'quotes')], ['quotes'])
        self.assertEqual(len(read_nodes(self.redis, TEMPLATE, 'quotes')[0][1]), 1)
        self.assertEqual(read_nodes(self.redis, TEMPLATE, 'nobody'), [('nobody', [])])
        self.assertEqual(nodes_in(self.redis, 'nobody:nodes:'), [])

    def test_text_and_bytes_are_read_the_same(self):
        self.write('quotes:nodes:host-a:1:aaaa', node='host-a:1:aaaa', status='running', pages='3', shard='')
        decoding = SyncFakeRedis(server=self.server, decode_responses=True)
        self.addCleanup(decoding.close)
        self.assertEqual(read_nodes(decoding, TEMPLATE, 'quotes'), read_nodes(self.redis, TEMPLATE, 'quotes'))
        self.assertEqual(read_nodes(decoding, TEMPLATE, 'quotes')[0][1][0]['pages'], 3)

    def test_a_key_without_the_spider_s_name(self):
        self.write('mynodes:host-a:1:aaaa', node='host-a:1:aaaa', status='running', shard='2')
        found = read_nodes(self.redis, 'mynodes:')
        self.assertEqual([(spider, [node['node'] for node in found_nodes]) for spider, found_nodes in found],
                         [('mynodes:', ['host-a:1:aaaa'])])
        self.assertEqual(read_nodes(self.redis, 'just-a-key'), [('just-a-key', [])])

    def test_an_empty_hash_is_not_a_node(self):
        # it expired between the scan and the read
        self.redis.hset('quotes:nodes:host-a:1:aaaa', 'node', 'host-a:1:aaaa')
        self.redis.hdel('quotes:nodes:host-a:1:aaaa', 'node')
        self.assertEqual(read_nodes(self.redis, TEMPLATE, 'quotes'), [('quotes', [])])


@unittest.skipUnless(FAKE_REDIS, 'fakeredis is not installed')
class TestTheNodesCommand(unittest.TestCase):

    # the two nodes the tests find in Redis (test_the_table says what is printed of them)
    HOST_A = dict(node='host-a:1:aaaa', status='running', pages='412', items='800', failed='3', shard='0',
                  elapsed='312', pid='1', host='host-a', started='2026-12-09T10:40:01+00:00')
    HOST_B = dict(node='host-b:2:bbbb', status='finished', pages='398', items='780', failed='1', shard='1',
                  elapsed='312', pid='2', host='host-b', started='2026-12-09T10:40:02+00:00')

    def setUp(self):
        self.server = FakeServer()

    def report(self, key, **fields):
        redis = SyncFakeRedis(server=self.server)
        redis.hset(key, mapping=fields)
        redis.close()

    def two_nodes(self):
        self.report('quotes:nodes:host-a:1:aaaa', **self.HOST_A)
        self.report('quotes:nodes:host-b:2:bbbb', **self.HOST_B)

    def listing(self, *args, **options):
        """What `aiofox nodes` prints with these nodes in Redis: (output, exit
        code, the patched client maker, how many times it waited)."""
        command = nodes.Command()
        command.settings = Settings(options.pop('settings', {'REDIS_URI': URI}))
        opts = SimpleNamespace(watch=options.pop('watch', False), interval=options.pop('interval', 2.0),
                               as_json=options.pop('as_json', False))
        client = options.pop('client', None)
        if client is None:
            redis = SyncFakeRedis(server=self.server)
            self.addCleanup(redis.close)
            client = lambda *args, **kwargs: redis  # noqa: E731
        out = io.StringIO()
        with patch.object(nodes, 'create_sync_redis_client', side_effect=client) as made, \
                patch.object(nodes.time, 'sleep', side_effect=options.pop('sleep', None)) as waited, \
                contextlib.redirect_stdout(out):
            command.run(list(args), opts)
        return out.getvalue(), command.exitcode, made, waited.call_count

    @staticmethod
    def squeezed(output):
        return [' '.join(line.split()) for line in output.splitlines()]

    @staticmethod
    def local_clock(timestamp):
        return datetime.fromisoformat(timestamp).astimezone().strftime('%H:%M:%S')

    def test_the_table(self):
        self.two_nodes()
        said, exitcode, made, _ = self.listing()
        self.assertEqual((exitcode, made.call_args.args), (0, (URI,)))
        self.assertEqual(self.squeezed(said), [
            'quotes: 2 node(s), 1 running',
            'NODE SHARD STATUS PAGES ITEMS FAILED ELAPSED STARTED',
            f'host-a:1:aaaa 0 running 412 800 3 05:12 {self.local_clock(self.HOST_A["started"])}',
            f'host-b:2:bbbb 1 finished 398 780 1 05:12 {self.local_clock(self.HOST_B["started"])}',
            'total 810 1580 4',
        ])
        # the columns line up: a number ends where its title ends, a name starts where its title starts
        lines = [(said.splitlines()[1], [title for _, title, _ in nodes.COLUMNS]),
                 (said.splitlines()[2], nodes.cells_of(self.HOST_A)),
                 (said.splitlines()[3], nodes.cells_of(self.HOST_B))]
        starts = []
        for line, cells in lines:
            found, at = [], 0
            for cell in cells:
                found.append(line.index(cell, at))
                at = found[-1] + len(cell)
            starts.append(found)
        for column, (_, _, side) in enumerate(nodes.COLUMNS):
            edges = {starts[n][column] + (len(cells[column]) if side == '>' else 0)
                     for n, (_, cells) in enumerate(lines)}
            self.assertEqual(len(edges), 1, (column, edges))

    def test_a_node_that_lacks_a_field_still_gets_its_row(self):
        self.report('quotes:nodes:host-a:1:aaaa', node='host-a:1:aaaa', status='running')
        said, exitcode, _, _ = self.listing()
        self.assertEqual((exitcode, self.squeezed(said)[1:3]),
                         (0, ['NODE SHARD STATUS PAGES ITEMS FAILED ELAPSED STARTED',
                              'host-a:1:aaaa - running 0 0 0 00:00 -']))

    def test_as_json(self):
        self.two_nodes()
        said, exitcode, _, _ = self.listing(as_json=True)
        found = json.loads(said)
        self.assertEqual(exitcode, 0)
        self.assertEqual([(node['spider'], node['node'], node['shard'], node['pages']) for node in found],
                         [('quotes', 'host-a:1:aaaa', 0, 412), ('quotes', 'host-b:2:bbbb', 1, 398)])
        self.assertEqual((found[0]['status'], found[0]['failed'], found[0]['items']), ('running', 3, 800))

    def test_json_once_even_when_asked_to_watch(self):
        self.two_nodes()
        said, _, _, waits = self.listing(as_json=True, watch=True)
        self.assertEqual(len(json.loads(said)), 2)
        self.assertEqual(waits, 0)

    def test_one_spider_only(self):
        self.two_nodes()
        self.report('other:nodes:host-c:3:cccc', node='host-c:3:cccc', status='running', pages='1', shard='')
        said, _, _, _ = self.listing('quotes')
        self.assertEqual(self.squeezed(said)[0], 'quotes: 2 node(s), 1 running')
        self.assertNotIn('other', said)
        said, _, _, _ = self.listing()
        self.assertEqual([line for line in self.squeezed(said) if 'node(s)' in line],
                         ['other: 1 node(s), 1 running', 'quotes: 2 node(s), 1 running'])

    def test_nothing_reports(self):
        said, exitcode, _, _ = self.listing()
        self.assertEqual((said, exitcode),
                         ('No node reports in Redis (a crawl reports with NODE_STATUS_ENABLED = True).\n', 0))
        said, exitcode, _, _ = self.listing('quotes')
        self.assertEqual((said, exitcode), ('No node of the spider quotes reports in Redis.\n', 0))
        said, exitcode, _, _ = self.listing(as_json=True)
        self.assertEqual((said, exitcode), ('[]\n', 0))

    def test_redis_cannot_be_reached(self):
        # nothing answers when the client is made...
        def down(*args, **kwargs):
            raise RedisConnectionError('redis is down')

        said, exitcode, _, _ = self.listing(client=down)
        self.assertEqual((said, exitcode), ('Could not read the nodes from Redis: redis is down\n', 1))
        # ...or when it is asked
        said, exitcode, _, _ = self.listing(client=MagicMock(return_value=MagicMock(
            scan_iter=MagicMock(side_effect=RedisConnectionError('redis is down')), close=MagicMock())))
        self.assertEqual((said, exitcode), ('Could not read the nodes from Redis: redis is down\n', 1))

    def test_an_address_that_is_no_redis_address(self):
        def bad_address(*args, **kwargs):
            raise ValueError('Redis URL must specify one of the following schemes (redis):')

        said, exitcode, _, _ = self.listing(settings={'REDIS_URI': 'http://example.com'}, client=bad_address)
        self.assertEqual((said, exitcode),
                         ('Could not read the nodes from Redis: Redis URL must specify one of the following '
                          'schemes (redis):\n', 1))

    def test_watch(self):
        self.two_nodes()
        said, exitcode, _, waits = self.listing(watch=True, interval=0.5, sleep=[None, None, KeyboardInterrupt])
        self.assertTrue(said.startswith(nodes.HIDE_CURSOR + nodes.CLEAR_SCREEN))
        self.assertTrue(said.endswith(nodes.SHOW_CURSOR))
        self.assertEqual(said.count(nodes.CLEAR_SCREEN), 3)  # printed, printed again, once more
        self.assertEqual(said.count('quotes: 2 node(s), 1 running'), 3)
        self.assertIn('Every 0.5 s; Ctrl+C to stop.', said)
        self.assertEqual((exitcode, waits), (0, 3))

    def test_the_connection_comes_from_the_settings(self):
        self.two_nodes()
        _, _, made, _ = self.listing(settings={'REDIS_TCP': {'host': 'redis.example.com', 'port': 6380}})
        made.assert_called_once_with({'host': 'redis.example.com', 'port': 6380})
        _, _, made, _ = self.listing(settings={})  # nothing set: the client's own defaults (127.0.0.1:6379)
        made.assert_called_once_with(None)

    def test_at_most_one_spider_name(self):
        command = nodes.Command()
        command.settings = Settings()
        with self.assertRaises(UsageError) as caught:
            command.run(['quotes', 'other'], SimpleNamespace(watch=False, interval=2.0, as_json=False))
        self.assertEqual(str(caught.exception), 'The nodes command takes at most one spider name')

    def test_the_command_is_there(self):
        from aiofox.cmdline import _get_commands_dict
        command = _get_commands_dict(Settings(), inproject=False)['nodes']
        self.assertIsInstance(command, nodes.Command)
        self.assertEqual((command.syntax(), command.short_desc()),
                         ('[spider] [options]', 'Show the nodes of a crawl and what each of them has done'))

    def test_how_long_and_when(self):
        self.assertEqual((nodes.duration(312), nodes.duration(3723), nodes.duration(0)), ('05:12', '1:02:03', '00:00'))
        self.assertEqual((nodes.clock(''), nodes.clock('yesterday')), ('-', 'yesterday'))
        self.assertEqual(nodes.clock('2026-12-09T10:40:01+00:00'), self.local_clock('2026-12-09T10:40:01+00:00'))


class _Reporting(Spider):
    """One page, one item."""

    name = 'node_e2e'

    async def parse(self, response):
        yield {'url': response.url}


@unittest.skipUnless(FAKE_REDIS, 'fakeredis is not installed')
class TestNodesOnACrawl(_CrawlCase):

    async def test_a_crawl_that_reports_itself_is_listed_once_it_is_over(self):
        redis = FakeServer()
        clients = []

        def client(*args, **kwargs):
            found = FakeRedis(server=redis)
            clients.append(found)
            return found

        with patch(CLIENT, side_effect=client):
            crawler, _ = await self.crawl(_Reporting, [f'{self.base}/a'], NODE_STATUS_ENABLED=True,
                                          NODE_STATUS_INTERVAL=0.2, NODE_STATUS_TTL=60)
        for found in clients:
            await found.aclose()
        reader = SyncFakeRedis(server=redis)
        self.addCleanup(reader.close)

        spiders = read_nodes(reader, TEMPLATE)
        self.assertEqual([spider for spider, _ in spiders], ['node_e2e'])
        node, = spiders[0][1]
        self.assertEqual((node['status'], node['pages'], node['items'], node['failed'], node['shard']),
                         ('finished', 1, 1, 0, None))
        self.assertEqual((node['host'], node['pid']), (socket.gethostname(), os.getpid()))
        started = datetime.fromisoformat(node['started'])
        self.assertLess(abs((started - crawler.stats.get_value('start_time')).total_seconds()), 2)
        self.assertTrue(0 < reader.ttl(f"node_e2e:nodes:{node['node']}") <= 60)
        # and the same through the command
        command = nodes.Command()
        command.settings = Settings({'REDIS_URI': URI})
        with patch.object(nodes, 'create_sync_redis_client', return_value=reader), \
                contextlib.redirect_stdout(io.StringIO()) as said:
            command.run(['node_e2e'], SimpleNamespace(watch=False, interval=2.0, as_json=True))
        self.assertEqual([(found['spider'], found['status']) for found in json.loads(said.getvalue())],
                         [('node_e2e', 'finished')])


if __name__ == '__main__':
    unittest.main()
