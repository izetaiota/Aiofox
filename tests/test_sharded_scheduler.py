"""Shards: which queue of a crawl split in shards a request belongs to, and the
scheduler that serves one of them, on an in-memory Redis. The queue moves the
requests it hands out to per-worker in-flight sets and gives them back through
Lua scripts, so these tests need ``fakeredis[lua]`` (extra ``dev``); they are
skipped when it is not installed.
"""
import asyncio
import importlib.util
import os
import subprocess
import sys
import time
import unittest
from pathlib import Path
from unittest.mock import AsyncMock, patch

from aiofox import call_grace_instance
from aiofox.crawler import Crawler
from aiofox.core.scheduler import Scheduler
from aiofox.core.scheduler.redis import ShardedRedisScheduler
from aiofox.dupefilters import RedisDupeFilter, request_fingerprint
from aiofox.exceptions import UsageError
from aiofox.http import Request
from aiofox.queue.redis._queue_async import PriorityQueue
from aiofox.queue.shards import SHARD_BY, shard_key, shard_of, shard_queue_key
from aiofox.settings import Settings
from aiofox.spider import Spider
from aiofox.utils.log import LogFormatter, logger

from test_crawl_e2e import _CrawlCase

ROOT = Path(__file__).resolve().parent.parent


def setUpModule():
    LogFormatter.get_logger(logger, settings=Settings({'LOG_LEVEL': 'CRITICAL'}))


FAKE_REDIS = (importlib.util.find_spec('fakeredis') is not None
              and importlib.util.find_spec('lupa') is not None)
if FAKE_REDIS:
    from fakeredis import FakeServer
    from fakeredis.aioredis import FakeRedis

# where the client of a crawl's queues is made, and the one of its Redis dupefilter
REQUESTS = 'aiofox.core.scheduler.redis.create_redis_client', 'aiofox.queue.redis.create_redis_client'


class _Spider(Spider):
    name = 'shards'

    async def parse(self, response):
        yield


class _Stats:
    def __init__(self):
        self.values = {}

    def inc_value(self, key, count=1, start=0, spider=None):
        self.values[key] = self.values.setdefault(key, start) + count


class _Slot:
    def __init__(self, inprogress=()):
        self.inprogress = set(inprogress)
        self.close_reason = 'shutdown'

    def remove_request(self, request):
        self.inprogress.discard(request)


async def kill(queue):
    """Make *queue*'s worker look dead to the others: its heartbeat expired."""
    last_seen = time.time() - queue.worker_ttl - 1
    await queue.server.zadd(queue.workers_key, {queue.worker_id: last_seen})


def urls(requests):
    return [request.url for request in requests]


class TestWhichShardARequestBelongsTo(unittest.TestCase):

    def test_one_shard_is_no_split_at_all(self):
        self.assertEqual(shard_of(Request('http://example.com/'), 1), 0)
        self.assertEqual(shard_queue_key('quotes:requests', 0, 1), 'quotes:requests')
        self.assertEqual(shard_queue_key('quotes:requests', 2, 3), 'quotes:requests:2')

    def test_one_host_stays_in_one_shard(self):
        for count in (2, 3, 7):
            shards = {shard_of(Request(f'http://example.com/page/{n}'), count) for n in range(50)}
            self.assertEqual(len(shards), 1, count)
            self.assertLess(shards.pop(), count)

    def test_hosts_are_spread_over_the_shards(self):
        count = 5
        shards = {shard_of(Request(f'http://host-{n}.example/'), count) for n in range(300)}
        self.assertEqual(shards, set(range(count)))

    def test_the_host_decides_not_the_port_or_the_case(self):
        shards = {shard_of(request, 4) for request in (
            Request('http://EXAMPLE.com/a'), Request('http://example.com:8080/b'), Request('https://example.com/c'))}
        self.assertEqual(len(shards), 1)

    def test_the_download_slot_decides_when_the_request_names_one(self):
        request = Request('http://example.com/', meta={'download_slot': 'api'})
        self.assertEqual(shard_key(request), 'api')
        self.assertEqual(shard_key(Request('http://example.com/')), 'example.com')
        self.assertEqual(shard_key({'url': 'http://example.com/', 'meta': {'download_slot': 'api'}}), 'api')

    def test_by_request_the_fingerprint_decides(self):
        get, post = Request('http://example.com/a'), Request('http://example.com/a', method='POST')
        self.assertEqual(shard_key(get, 'request'), request_fingerprint(get))
        self.assertNotEqual(shard_key(get, 'request'), shard_key(post, 'request'))
        # one host, spread all the same
        shards = {shard_of(Request(f'http://example.com/page/{n}'), 3, 'request') for n in range(60)}
        self.assertEqual(shards, {0, 1, 2})

    def test_a_mapping_gives_the_shard_of_the_request_it_becomes(self):
        mapping = {'url': 'http://example.com/a', 'method': 'POST', 'json': {'q': 1}, 'meta': {'page': 2}}
        request = Request('http://example.com/a', method='POST', json={'q': 1}, meta={'page': 2})
        for by in SHARD_BY:
            self.assertEqual(shard_of(mapping, 7, by), shard_of(request, 7, by), by)
        self.assertEqual(shard_key({'url': 'http://example.com/a'}), 'example.com')
        self.assertEqual(shard_key({'url': 'http://example.com/a'}, 'request'),
                         request_fingerprint(Request('http://example.com/a')))

    def test_what_is_not_a_choice(self):
        self.assertEqual(SHARD_BY, ('domain', 'request'))
        with self.assertRaises(ValueError) as caught:
            shard_of(Request('http://example.com/'), 3, 'url')
        self.assertIn("SHARD_BY must be one of 'domain', 'request', not 'url'", str(caught.exception))

    def test_the_shard_is_the_same_in_another_process(self):
        # Python's hash() differs from one process to the next: the shard must not
        here = [shard_of(Request(f'http://host-{n}.example/', method='POST', body=b'x'), 8, 'request')
                for n in range(20)]
        for seed in ('1', '2', '3'):
            with self.subTest(pythonhashseed=seed):
                code = ('from aiofox.http import Request; from aiofox.queue.shards import shard_of; '
                        'print([shard_of(Request(f"http://host-{n}.example/", method="POST", body=b"x"), 8, "request") '
                        'for n in range(20)])')
                found = subprocess.run([sys.executable, '-c', code], cwd=ROOT, capture_output=True, text=True,
                                       encoding='utf-8', errors='replace',
                                       env=dict(os.environ, PYTHONHASHSEED=seed, PYTHONWARNINGS='ignore'), timeout=120)
                self.assertEqual(found.returncode, 0, found.stderr[-400:])
                self.assertEqual(found.stdout.strip(), str(here))

    def test_the_base_scheduler_keeps_its_own_queue_for_everything(self):
        class _Queue:
            pass

        scheduler = Scheduler(_Queue(), _Spider(name='shards', start_urls=[]), None)
        request = Request('http://example.com/')
        self.assertIs(scheduler.queue_for(request), scheduler.queue)


@unittest.skipUnless(FAKE_REDIS, 'fakeredis[lua] is not installed')
class _ShardsCase(unittest.IsolatedAsyncioTestCase):
    """One in-memory Redis per test; every client opened on it is closed after."""

    KEY = 'sp:requests'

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

    def nodes(self, count=2, by='request', dupefilter=None, worker_ttl=30):
        """One scheduler per shard, on the same Redis and the same duplicate filter."""
        spider = call_grace_instance(_Spider, name='shards', start_urls=[])
        if dupefilter is None:
            dupefilter = RedisDupeFilter(self.client(), f'{self.KEY}:dupefilter')
        found = []
        for shard in range(count):
            client = self.client()
            queues = [PriorityQueue(server=client, spider=spider, serializer='json', worker_ttl=worker_ttl,
                                    key=shard_queue_key(self.KEY, number, count))
                      for number in range(count)]
            found.append(ShardedRedisScheduler(queues, shard, spider=spider, stats=_Stats(),
                                               dupefilter=dupefilter, key=self.KEY, by=by))
        return found

    def in_shard(self, shard, count=2, by='request', skip=0):
        """A request that belongs to shard *shard*: the (*skip* + 1)-th one there is."""
        for n in range(1000):
            request = Request(f'http://example.com/page/{n}', priority=n)
            if shard_of(request, count, by) == shard:
                if not skip:
                    return request
                skip -= 1
        raise AssertionError('no request found for the shard')

    async def opens(self, node, *requests):
        """Open the scheduler of a node the way the engine does, with *requests* as start requests."""
        async def start_requests():
            for request in requests:
                yield request

        await node.open(start_requests())

    @staticmethod
    def finished():
        slot = _Slot()
        slot.close_reason = 'finished'
        return slot

    def crawler(self, **settings):
        return call_grace_instance(Crawler, _Spider, settings=Settings({
            'LOG_LEVEL': 'CRITICAL', 'SCHEDULER': 'aiofox.core.scheduler.redis.ShardedRedisScheduler', **settings}))

    async def built(self, **settings):
        """The crawler, and the scheduler its settings make, on this test's Redis."""
        crawler = self.crawler(**settings)
        client = self.client()
        with patch(REQUESTS[0], return_value=client):
            await crawler.DI.inject_runner()
            return crawler, crawler.load('scheduler')

    async def said_wrong(self, **settings):
        with self.assertRaises(UsageError) as caught:
            await self.built(**settings)
        return str(caught.exception)


@unittest.skipUnless(FAKE_REDIS, 'fakeredis[lua] is not installed')
class TestTheShardedScheduler(_ShardsCase):

    async def test_each_node_takes_requests_out_of_its_own_shard(self):
        first, second = self.nodes()
        requests = [Request(f'http://example.com/page/{n}') for n in range(40)]
        for request in requests:
            self.assertTrue(await first.enqueue_request(request))
        # every request went to the queue of its shard, whichever node found it
        own = [request for request in requests if shard_of(request, 2, 'request') == 0]
        self.assertTrue(own and len(own) < len(requests))  # the spread is not all on one side
        self.assertEqual(await first.queue.qsize(), len(own))
        self.assertEqual(await second.queue.qsize(), len(requests) - len(own))
        self.assertCountEqual(urls(await first.async_next_request(count=100)), urls(own))
        self.assertEqual(await first.async_next_request(count=100), [])

    async def test_a_node_puts_what_it_finds_into_the_queue_of_its_shard(self):
        first, second = self.nodes()
        elsewhere = self.in_shard(1)
        self.assertTrue(await first.enqueue_request(elsewhere))
        self.assertEqual(await first.async_next_request(count=10), [])  # not this node's to take
        taken, = await second.async_next_request(count=10)
        self.assertEqual(taken.url, elsewhere.url)
        # the queue the node finds for it is the other node's own, by its key in Redis
        self.assertEqual(first.queue_for(elsewhere).key, second.queue.key)

    async def test_a_host_is_always_the_same_shard(self):
        count = 3
        nodes = self.nodes(count=count, by='domain')
        for n in range(30):
            await nodes[0].enqueue_request(Request(f'http://one.example/{n}'))
            await nodes[0].enqueue_request(Request(f'http://two.example/{n}'))
        sizes = [await node.queue.qsize() for node in nodes]
        self.assertEqual(sizes[shard_of(Request('http://one.example/'), count)], 30)
        self.assertEqual(sizes[shard_of(Request('http://two.example/'), count)], 30)
        self.assertEqual(sum(sizes), 60)

    async def test_the_nodes_share_the_fingerprints(self):
        dupefilter = RedisDupeFilter(self.client(), f'{self.KEY}:dupefilter')
        first, second = self.nodes(dupefilter=dupefilter)
        request = self.in_shard(0)
        self.assertTrue(await first.enqueue_request(request))
        self.assertFalse(await second.enqueue_request(Request(request.url)))
        self.assertEqual(second.stats.values['dupefilter/filtered'], 1)

    async def test_what_a_dead_node_left_in_flight_goes_back_to_its_own_shard(self):
        first, second = self.nodes()
        lost = self.in_shard(1)
        await second.enqueue_request(lost)
        self.assertEqual(urls(await second.async_next_request(count=1)), [lost.url])
        await kill(second.queue)  # the node of shard 1 dies with the request in flight

        # the node of shard 0 finds it, and it goes back where it belongs
        await first.recover(force=True)
        self.assertEqual(first.stats.values['scheduler/inflight/recovered'], 1)
        self.assertEqual(await first.queue.qsize(), 0)
        self.assertEqual(await second.queue.qsize(), 1)
        self.assertEqual(await first.async_next_request(count=1), [])
        self.assertEqual(urls(await second.async_next_request(count=1)), [lost.url])

    async def test_a_node_waits_for_a_shard_that_a_live_node_serves(self):
        first, second = self.nodes()
        await first.recover(force=True)
        await second.recover(force=True)  # both are known to be alive
        self.assertFalse(await first.has_pending_requests())

        request = self.in_shard(1)
        await first.enqueue_request(request)  # found by node 0, waiting in the queue of shard 1
        self.assertTrue(await first.has_pending_requests())
        taken, = await second.async_next_request(count=1)
        self.assertTrue(await first.has_pending_requests())  # taken by a live node: it may schedule more
        await second.release(taken)
        self.assertFalse(await first.has_pending_requests())

    async def test_a_shard_nobody_serves_holds_nobody_up(self):
        first, second = self.nodes()
        await first.enqueue_request(self.in_shard(1))
        # no node ever registered on shard 1: its queue waits for the next start
        self.assertFalse(await first.has_pending_requests())
        self.assertEqual(await second.queue.qsize(), 1)

        # nor does one whose node died with requests in flight: they go back to its queue and stay
        await first.enqueue_request(self.in_shard(1, skip=1))
        self.assertEqual(len(await second.async_next_request(count=10)), 2)
        await kill(second.queue)
        self.assertFalse(await first.has_pending_requests())
        self.assertEqual(await second.queue.qsize(), 2)
        self.assertEqual(await first.queue.qsize(), 0)

    async def test_a_live_node_with_nothing_to_do_holds_nobody_up(self):
        first, second = self.nodes()
        await second.recover(force=True)
        self.assertEqual(await second.queue.live_workers_size(), 1)
        self.assertFalse(await first.has_pending_requests())

    async def test_what_this_node_has_in_flight_does_not_keep_it_waiting(self):
        first, second = self.nodes()
        request = self.in_shard(0)
        await first.enqueue_request(request)
        await first.async_next_request(count=1)
        # its own requests are nobody else's business (the plain scheduler says the same)
        self.assertFalse(await first.has_pending_requests())

    async def test_close_puts_what_is_unfinished_back_into_its_shard(self):
        first, second = self.nodes()
        request = self.in_shard(0)
        await first.enqueue_request(request)
        taken, = await first.async_next_request(count=1)
        await first.close(_Slot(inprogress=[taken]))
        self.assertEqual(await first.queue.qsize(), 1)
        self.assertEqual(await first.queue.inflight_size(), 0)
        self.assertEqual(await first.queue.live_workers_size(), 0)  # a clean shutdown leaves the worker set
        self.assertEqual(await second.queue.qsize(), 0)

    async def test_the_recover_pass_runs_on_every_shard_at_most_once_per_interval(self):
        first, second = self.nodes()
        for queue in first.queues:  # every shard of the crawl, seen from this node
            queue.recover = AsyncMock(return_value=1)
        await first.recover()
        await first.recover()
        for queue in first.queues:
            queue.recover.assert_awaited_once_with(600)
        await first.recover(force=True)
        self.assertEqual(first.stats.values['scheduler/inflight/recovered'], 4)  # 2 shards, 2 passes

    async def test_a_redis_outage_does_not_take_the_node_down(self):
        first, second = self.nodes()
        for node in (first, second):
            node.queue.heartbeat = AsyncMock(side_effect=ConnectionError('redis is down'))
        await first.recover()
        await first.has_pending_requests()

    async def test_built_from_settings(self):
        _, scheduler = await self.built(SHARD_COUNT=3, SHARD_ID=2, SHARD_BY='request')
        self.assertIsInstance(scheduler, ShardedRedisScheduler)
        self.assertEqual((scheduler.shard, len(scheduler.queues), scheduler.shard_by), (2, 3, 'request'))
        # <QUEUE_KEY>:<shard>, with the spider's name in QUEUE_KEY
        self.assertEqual([queue.key for queue in scheduler.queues],
                         ['shards:requests:0', 'shards:requests:1', 'shards:requests:2'])
        self.assertIs(scheduler.queue, scheduler.queues[2])
        # one client for every queue of the crawl
        self.assertTrue(all(queue.server is scheduler.queue.server for queue in scheduler.queues))

    async def test_one_shard_is_the_plain_crawl(self):
        _, scheduler = await self.built()
        self.assertEqual(scheduler.queue.key, 'shards:requests')
        self.assertEqual(len(scheduler.queues), 1)
        self.assertIs(scheduler.queue_for(Request('http://example.com/')), scheduler.queue)

    async def test_what_is_set_wrong_is_said(self):
        self.assertIn('SHARD_ID is not set', await self.said_wrong(SHARD_COUNT=3))
        self.assertIn('SHARD_ID must be from 0 to 2, not 3', await self.said_wrong(SHARD_COUNT=3, SHARD_ID=3))
        self.assertIn('SHARD_ID must be from 0 to 2, not -1', await self.said_wrong(SHARD_COUNT=3, SHARD_ID=-1))
        self.assertIn("SHARD_ID must be a number from 0 to 2, not 'two'", await self.said_wrong(SHARD_COUNT=3, SHARD_ID='two'))
        self.assertIn('SHARD_COUNT must be at least 1, not 0', await self.said_wrong(SHARD_COUNT=0, SHARD_ID=0))
        self.assertIn("SHARD_BY must be one of 'domain', 'request', not 'url'",
                      await self.said_wrong(SHARD_COUNT=2, SHARD_ID=0, SHARD_BY='url'))

    async def test_a_memory_dupefilter_is_warned_about(self):
        lines = []
        handler = logger.add(lines.append, format='{message}')
        try:
            await self.built(SHARD_COUNT=2, SHARD_ID=0)
        finally:
            logger.remove(handler)
        self.assertTrue(any('memory dupefilter is not shared' in line for line in lines), lines)
        # the shared one is what a crawl in shards wants: nothing is said of it
        lines = []
        handler = logger.add(lines.append, format='{message}')
        try:
            await self.built(SHARD_COUNT=2, SHARD_ID=0, DUPEFILTER_CLASS='aiofox.dupefilters.RedisDupeFilter')
        finally:
            logger.remove(handler)
        self.assertFalse([line for line in lines if 'memory dupefilter is not shared' in line], lines)

    async def test_the_nodes_take_the_start_requests_once_for_the_whole_crawl(self):
        nodes = self.nodes(3)
        start = Request('http://example.com/start/', dont_filter=True)
        await self.opens(nodes[0], start)
        # it waits in the queue of its shard, for the node that serves it
        serving = shard_of(start, 3, 'request')
        self.assertEqual(await nodes[serving].queue.qsize(), 1)

        lines = []
        handler = logger.add(lines.append, format='{message}')
        try:
            for node in nodes[1:]:
                await self.opens(node, Request(start.url, dont_filter=True))
        finally:
            logger.remove(handler)
        self.assertEqual(await nodes[serving].queue.qsize(), 1)
        self.assertEqual([node.stats.values['scheduler/start_requests/skipped'] for node in nodes[1:]], [1, 1])
        self.assertTrue(any('Left 1 start request(s) of shards to the worker that took them first' in line
                            for line in lines), lines)
        # one note of what was taken, under the crawl's key, for all the shards
        self.assertEqual({queue.starts_key for node in nodes for queue in node.queues}, {f'{self.KEY}:starts'})

        # the crawl is over when the last node of the last shard leaves
        reader = self.client()
        for node in nodes[:2]:
            await node.close(self.finished())
        self.assertTrue(await reader.exists(f'{self.KEY}:starts'))
        await nodes[2].close(self.finished())
        self.assertFalse(await reader.exists(f'{self.KEY}:starts'))


# -- a crawl on two shards, through the engine -----------------------------------


class _ShardSpider(Spider):
    """Follows the links of a page of the test site and makes an item of each page."""

    name = 'shards_e2e'
    custom_settings = {
        'SCHEDULER': 'aiofox.core.scheduler.redis.ShardedRedisScheduler',
        'SHARD_COUNT': 2,
        'DUPEFILTER_CLASS': 'aiofox.dupefilters.RedisDupeFilter',
    }

    async def parse(self, response):
        yield {'url': response.url}
        for href in response.css('a::attr(href)').getall():
            yield response.follow(href, self.parse)


@unittest.skipUnless(FAKE_REDIS, 'fakeredis[lua] is not installed')
class TestACrawlOnShards(_CrawlCase):
    """Two shards of one crawl in a single process, on the local test site."""

    def setUp(self):
        if not FAKE_REDIS:
            self.skipTest('fakeredis[lua] is not installed')
        super().setUp()
        self.redis = FakeServer()
        self.clients = []

    async def asyncTearDown(self):
        # the test site is shut down by the inherited tearDown
        for client in self.clients:
            await client.aclose()

    async def on_shards(self, by='request', shards=(0, 1)):
        """Crawl `/job` with one node per shard; returns their crawlers."""
        def client(*args, **kwargs):
            found = FakeRedis(server=self.redis)
            self.clients.append(found)
            return found

        settings = {'SHARD_BY': by, 'REDIS_WORKER_TTL': 30}
        process = call_grace_instance("crawler_process", Settings({
            'LOG_LEVEL': 'ERROR', 'RETRY_BACKOFF_BASE': 0, **_ShardSpider.custom_settings, **settings}))
        crawlers = [process.create_crawler(_ShardSpider, start_urls=[f'{self.base}/job'],
                                           settings=Settings({**settings, 'SHARD_ID': shard}))
                    for shard in shards]
        for crawler in crawlers:
            process.crawl(crawler)
        with patch(REQUESTS[0], side_effect=client), patch(REQUESTS[1], side_effect=client):
            await asyncio.wait_for(process.run(), timeout=90)
        return crawlers

    async def test_each_page_is_fetched_once_whatever_node_finds_it(self):
        first, second = await self.on_shards()
        # the start page is asked for once, by whichever shard it belongs to
        self.assertEqual(self.hits('/job'), 1)
        for n in range(1, 13):
            self.assertEqual(self.hits(f'/job/{n}'), 1, n)
        # the 13 pages over the two shards, by fingerprint (the port of the test site is in it)
        expected = [0, 0]
        for path in ['/job'] + [f'/job/{n}' for n in range(1, 13)]:
            expected[shard_of(Request(self.base + path), 2, 'request')] += 1
        pages = [crawler.stats.get_value('response_received_count') or 0 for crawler in (first, second)]
        self.assertEqual(pages, expected)
        items = [crawler.stats.get_value('item_scraped_count') or 0 for crawler in (first, second)]
        self.assertEqual(items, expected)
        self.assertEqual(sum(pages), 13)

    async def test_a_node_that_starts_later_leaves_the_start_page_to_the_first(self):
        """The way nodes start outside a test: one after the other, the first has the start page
        in hand when the second comes. On a real Redis, with three nodes, the start page of the
        example used to be fetched once more per node that came late."""
        def client(*args, **kwargs):
            found = FakeRedis(server=self.redis)
            self.clients.append(found)
            return found

        # the node that serves the shard of the start page starts first: the page is asked for at once
        job = f'{self.base}/job'
        first_shard = shard_of(Request(job), 2, 'request')
        settings = {'SHARD_BY': 'request', 'REDIS_WORKER_TTL': 30}
        process = call_grace_instance("crawler_process", Settings({
            'LOG_LEVEL': 'ERROR', 'RETRY_BACKOFF_BASE': 0, **_ShardSpider.custom_settings, **settings}))
        nodes = {shard: process.create_crawler(_ShardSpider, start_urls=[job],
                                               settings=Settings({**settings, 'SHARD_ID': shard}))
                 for shard in (first_shard, 1 - first_shard)}
        with patch(REQUESTS[0], side_effect=client), patch(REQUESTS[1], side_effect=client):
            process.crawl(nodes[first_shard])
            running = asyncio.create_task(process.run())
            for _ in range(200):  # as long as ten seconds
                if self.hits('/job'):
                    break
                await asyncio.sleep(0.05)
            self.assertEqual(self.hits('/job'), 1)
            process.active_crawler(nodes[1 - first_shard])
            await asyncio.wait_for(running, timeout=90)

        self.assertEqual(self.hits('/job'), 1)
        for n in range(1, 13):
            self.assertEqual(self.hits(f'/job/{n}'), 1, n)
        pages = [crawler.stats.get_value('response_received_count') or 0 for crawler in nodes.values()]
        self.assertEqual(sum(pages), 13)
        self.assertEqual(nodes[1 - first_shard].stats.get_value('scheduler/start_requests/skipped'), 1)

    async def test_a_shard_by_domain_puts_a_whole_host_on_one_node(self):
        first, second = await self.on_shards(by='domain')
        pages = sorted(crawler.stats.get_value('response_received_count') or 0 for crawler in (first, second))
        self.assertEqual(pages, [0, 13])  # the test site is one host: one node does everything
        self.assertEqual(self.hits('/job'), 1)


if __name__ == '__main__':
    unittest.main()
