"""Against real servers, when the environment says where they are.

Nothing here has an address of its own, so nothing here reaches a server that
was not meant for these tests: a class skips itself unless its variable is set
(as it never is on CI).

- ``TEST_REDIS_URI``, for example ``redis://127.0.0.1:26379/0``: the HTTP cache kept in Redis, and a
  crawl in two shards.
- ``TEST_MONGO_URI``, for example ``mongodb://127.0.0.1:27018``: the MongoDB pipeline.
- ``TEST_MYSQL_HOST``, with ``TEST_MYSQL_PORT``, ``TEST_MYSQL_USER``, ``TEST_MYSQL_PASSWORD`` and
  ``TEST_MYSQL_DB`` (which default to 3306, ``root``, ``''`` and ``aiofox``): the MySQL pipeline.

The servers are asked for what a crawl asks of them, a document of 17 MB
included. What a test writes goes under a name of its own (a key prefix, a
database, a table) and is removed when it is over.
"""
import asyncio
import json
import os
import unittest
from unittest.mock import MagicMock

from aiofox import call_grace_instance
from aiofox.http import Request
from aiofox.libs.pipelines import MongoPipeline, MongoStore, MySQLPipeline, MySQLStore
from aiofox.queue.shards import shard_of
from aiofox.settings import Settings
from aiofox.utils.log import LogFormatter, logger

from test_crawl_e2e import _CrawlCase
from test_db_pipelines import _Pages, _Stats
from test_middlewares_e2e import _Recording
from test_sharded_scheduler import _ShardSpider

REDIS_URI = os.environ.get('TEST_REDIS_URI')
MONGO_URI = os.environ.get('TEST_MONGO_URI')
MYSQL = {'host': os.environ['TEST_MYSQL_HOST'],
         'port': int(os.environ.get('TEST_MYSQL_PORT') or 3306),
         'user': os.environ.get('TEST_MYSQL_USER') or 'root',
         'password': os.environ.get('TEST_MYSQL_PASSWORD') or '',
         'database': os.environ.get('TEST_MYSQL_DB') or 'aiofox'} if os.environ.get('TEST_MYSQL_HOST') else None
# more than MongoDB holds in one document (16 MB): MySQL takes it (64 MB by default)
TOO_BIG = 'x' * (17 * 1024 * 1024)


def setUpModule():
    # what the pipelines say of a database that refuses is part of what is checked
    LogFormatter.get_logger(logger, settings=Settings({'LOG_LEVEL': 'ERROR'}))


def sorted_by_text(documents):
    return sorted(documents, key=lambda document: json.dumps(document, sort_keys=True, default=str))


def without_id(document):
    """The document as it was stored, without the ``_id`` MongoDB gives it."""
    return {key: value for key, value in document.items() if key != '_id'}


def own_name(prefix):
    """A name for what a test writes, its own: the tests do not see each other's."""
    return f'{prefix}_{os.getpid()}_{next(_numbers)}'


_numbers = iter(range(1000))


# -- Redis --------------------------------------------------------------------


@unittest.skipUnless(REDIS_URI, 'TEST_REDIS_URI is not set')
class TestTheCacheOnAServer(_CrawlCase):
    """Two crawls of the same pages, the second served by a real Redis."""

    def setUp(self):
        super().setUp()
        import redis
        self.redis = redis.Redis.from_url(REDIS_URI)
        self.prefix = own_name('itest')
        self.addCleanup(lambda: self.redis.delete(*self.redis.keys(f'{self.prefix}:*')))

    async def test_the_second_crawl_is_served_from_redis(self):
        settings = {'HTTPCACHE_ENABLED': True, 'HTTPCACHE_STORAGE': 'aiofox.libs.httpcache.RedisCacheStorage',
                    'REDIS_URI': REDIS_URI, 'HTTPCACHE_KEY': f'{self.prefix}:httpcache',
                    'HTTPCACHE_EXPIRATION_SECS': 300}
        await self.crawl(_Recording, [f'{self.base}/ok', f'{self.base}/flaky'], **settings)
        second, _ = await self.crawl(_Recording, [f'{self.base}/ok', f'{self.base}/flaky'], **settings)
        # /flaky answered 503 twice before its 200; nothing was downloaded a second time
        self.assertEqual((self.hits('/ok'), self.hits('/flaky')), (1, 3))
        self.assertEqual(second.stats.get_value('httpcache/hit'), 2)
        self.assertIsNone(second.stats.get_value('httpcache/error'))
        for response in second.spider.received:
            self.assertIn('cached', response.flags)
        keys = sorted(self.redis.keys(f'{self.prefix}:httpcache:*'))
        # the page and the final answer of /flaky, each kept for the expiration time
        self.assertEqual(len(keys), 2)
        self.assertTrue(all(0 < self.redis.ttl(key) <= 300 for key in keys))
        self.assertTrue(all(self.redis.get(key).endswith(b'</body></html>') for key in keys))


@unittest.skipUnless(REDIS_URI, 'TEST_REDIS_URI is not set')
class TestACrawlInShardsOnAServer(_CrawlCase):
    """Two nodes of one crawl, each serving its shard, on a real Redis."""

    def setUp(self):
        super().setUp()
        import redis
        self.redis = redis.Redis.from_url(REDIS_URI)
        self.prefix = own_name('shards')
        self.addCleanup(lambda: self.redis.delete(*self.redis.keys(f'{self.prefix}*')))

    async def test_each_page_is_fetched_once_by_whichever_node_serves_its_shard(self):
        settings = {'REDIS_URI': REDIS_URI, 'QUEUE_KEY': f'{self.prefix}:%(spider)s:requests',
                    'DUPEFILTER_KEY': f'{self.prefix}:%(spider)s:dupefilter', 'SHARD_BY': 'request'}
        process = call_grace_instance("crawler_process", Settings({
            'LOG_LEVEL': 'ERROR', 'RETRY_BACKOFF_BASE': 0, **_ShardSpider.custom_settings, **settings}))
        crawlers = [process.create_crawler(_ShardSpider, start_urls=[f'{self.base}/job'],
                                           settings=Settings({**settings, 'SHARD_ID': shard}))
                    for shard in (0, 1)]
        for crawler in crawlers:
            process.crawl(crawler)
        await asyncio.wait_for(process.run(), timeout=90)

        self.assertEqual(self.hits('/job'), 1)
        for n in range(1, 13):
            self.assertEqual(self.hits(f'/job/{n}'), 1, n)
        pages = [crawler.stats.get_value('response_received_count') or 0 for crawler in crawlers]
        self.assertEqual(sum(pages), 13)
        # a crawl that ended cleanly leaves nothing behind but the fingerprints
        keys = sorted(key.decode() for key in self.redis.keys(f'{self.prefix}*'))
        self.assertTrue(keys and all(':dupefilter' in key for key in keys), keys)

    async def test_a_node_that_starts_later_does_not_ask_for_the_start_page_again(self):
        """The way nodes start outside a test: one after the other. Before the start requests
        were taken once per crawl, the node that came late put the start page into the queue a
        second time and it was fetched again (seen on a real Redis with the example)."""
        settings = {'REDIS_URI': REDIS_URI, 'QUEUE_KEY': f'{self.prefix}:%(spider)s:requests',
                    'DUPEFILTER_KEY': f'{self.prefix}:%(spider)s:dupefilter', 'SHARD_BY': 'request'}
        # the node that serves the shard of the start page starts first: the page is asked for at once
        job = f'{self.base}/job'
        first_shard = shard_of(Request(job), 2, 'request')
        process = call_grace_instance("crawler_process", Settings({
            'LOG_LEVEL': 'ERROR', 'RETRY_BACKOFF_BASE': 0, **_ShardSpider.custom_settings, **settings}))
        nodes = {shard: process.create_crawler(_ShardSpider, start_urls=[job],
                                               settings=Settings({**settings, 'SHARD_ID': shard}))
                 for shard in (first_shard, 1 - first_shard)}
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
        # over and served by nobody: the next crawl may ask for the start page again
        keys = sorted(key.decode() for key in self.redis.keys(f'{self.prefix}*'))
        self.assertTrue(keys and all(':dupefilter' in key for key in keys), keys)


# -- MongoDB ------------------------------------------------------------------


@unittest.skipUnless(MONGO_URI, 'TEST_MONGO_URI is not set')
class TestTheMongoPipelineOnAServer(unittest.IsolatedAsyncioTestCase):

    def setUp(self):
        import pymongo
        self.client = pymongo.MongoClient(MONGO_URI, serverSelectionTimeoutMS=5000)
        self.database = own_name('aiofox_itest')
        self.collection = self.client[self.database]['pages']
        self.addCleanup(self.client.close)
        self.addCleanup(self.client.drop_database, self.database)

    def stored(self):
        """The documents of the collection, without the ``_id`` MongoDB gives them."""
        return sorted_by_text(without_id(document) for document in self.collection.find())

    def pipeline(self, unique_key=None, batch_size=100):
        """A pipeline on this server, the way the crawler would build it."""
        store = MongoStore(MONGO_URI, self.database, 'pages', unique_key=unique_key)
        self.addCleanup(store.close)
        stats = _Stats()
        return MongoPipeline(store, stats=stats, batch_size=batch_size, flush_interval=0), stats

    async def test_documents_are_stored_and_read_back(self):
        pipeline, stats = self.pipeline()
        documents = [{'url': 'http://example.com/caf\xe9', 'tags': ['a', 'b'], 'n': 1},
                     {'url': 'http://example.com/b', 'at': '2026-12-09T15:30:00+00:00'}]
        await pipeline.open_spider(None)
        await pipeline.flush(None)
        # the driver gives each document an _id of its own on the way
        self.assertEqual(pipeline.store.write(documents), 0)
        self.assertEqual(self.stored(), sorted_by_text(map(without_id, documents)))
        self.assertEqual(stats.get_value('mongo_count'), None)

    async def test_documents_are_known_by_their_key(self):
        pipeline, _ = self.pipeline(unique_key='url')
        await pipeline.open_spider(None)
        for document in [{'url': 'a', 'n': 1}, {'n': 0}]:
            await pipeline.process_item(document, None)
        await pipeline.flush(None)
        for document in [{'url': 'a', 'n': 2}, {'url': 'b', 'n': 1}, {'n': 1}]:
            await pipeline.process_item(document, None)
        await pipeline.close_spider(None)
        # one document per value of the key, the later one winning; the others are their own documents
        self.assertEqual(self.stored(), sorted_by_text([{'url': 'a', 'n': 2}, {'url': 'b', 'n': 1},
                                                        {'n': 0}, {'n': 1}]))
        indexes = [index for index in self.collection.index_information().values() if index.get('unique')]
        self.assertEqual([(index['key'], index['partialFilterExpression']) for index in indexes],
                         [([('url', 1)], {'url': {'$gt': None}})])

    async def test_a_document_mongodb_cannot_hold_costs_the_others_nothing(self):
        pipeline, stats = self.pipeline()
        await pipeline.open_spider(None)
        for n in range(4):
            await pipeline.process_item({'n': n}, None)
        await pipeline.process_item({'big': TOO_BIG}, None)
        for n in range(4, 8):
            await pipeline.process_item({'n': n}, None)
        await pipeline.close_spider(None)
        # MongoDB refuses the batch as a whole without saying why: cut in two, the others go in
        self.assertEqual([document['n'] for document in self.stored()], list(range(8)))
        self.assertEqual((stats.get_value('mongo_count'), stats.get_value('mongo_error_count')), (8, 1))
        self.assertEqual(pipeline.buffer, [])

    async def test_a_collection_that_cannot_be_written_to_costs_the_items_and_says_why(self):
        # a view where the collection should be: MongoDB refuses every document, naming each
        self.client[self.database].command({'create': 'pages', 'viewOn': 'nowhere', 'pipeline': []})
        pipeline, stats = self.pipeline()
        pipeline.store.logger = MagicMock()
        await pipeline.open_spider(None)
        for n in range(4):
            await pipeline.process_item({'n': n}, None)
        await pipeline.close_spider(None)
        self.assertEqual(self.stored(), [])
        self.assertIsNone(stats.get_value('mongo_count'))
        self.assertEqual(stats.get_value('mongo_error_count'), 1)
        self.assertEqual(pipeline.buffer, [])
        # said by the document or by the half: four of them either way
        said = pipeline.store.logger.error.call_args_list
        self.assertEqual(sum(call.kwargs['lost'] for call in said), 4, said)
        self.assertTrue(all('is a view, not a collection' in call.kwargs['why'] for call in said), said)


# -- MySQL --------------------------------------------------------------------


@unittest.skipUnless(MYSQL, 'TEST_MYSQL_HOST is not set')
class TestTheMySQLPipelineOnAServer(unittest.IsolatedAsyncioTestCase):

    def setUp(self):
        import pymysql
        self.table = 'itest_pages'
        self.connection = pymysql.connect(**MYSQL, charset='utf8mb4', autocommit=True)
        self.addCleanup(self.connection.close)
        self.addCleanup(self.answer, f'DROP TABLE IF EXISTS `{self.table}`')

    def answer(self, sql):
        with self.connection.cursor() as cursor:
            cursor.execute(sql)
            return cursor.fetchall()

    def rows(self):
        """The rows of the table: (the item, its key, the hash of its key)."""
        return [(json.loads(data), uniq, uniq_hash) for data, uniq, uniq_hash in self.answer(
            f'SELECT `data`, `uniq`, `uniq_hash` FROM `{self.table}` ORDER BY `id`')]

    def pipeline(self, unique_key=None):
        """A pipeline on this server, the way the crawler would build it."""
        store = MySQLStore(MYSQL['host'], MYSQL['port'], MYSQL['user'], MYSQL['password'], MYSQL['database'],
                           self.table, unique_key=unique_key)
        self.addCleanup(store.close)
        stats = _Stats()
        return MySQLPipeline(store, stats=stats, flush_interval=0), stats

    async def test_rows_are_stored_and_read_back(self):
        pipeline, _ = self.pipeline()
        documents = [{'url': 'http://example.com/caf\xe9', 'tags': ['a', 'b'], 'n': 1},
                     {'url': 'http://example.com/b', 'at': '2026-12-09T15:30:00+00:00'}]
        await pipeline.open_spider(None)
        self.assertEqual(pipeline.store.write(documents), 0)
        # the table was made as the store needs it, the items are its JSON documents
        self.assertEqual([row[0] for row in self.rows()], documents)
        self.assertEqual([(row[1], row[2]) for row in self.rows()], [(None, None)] * 2)

    async def test_rows_are_known_by_their_key(self):
        pipeline, _ = self.pipeline(unique_key='url')
        await pipeline.open_spider(None)
        for document in [{'url': 'a', 'n': 1}, {'n': 0}]:
            await pipeline.process_item(document, None)
        await pipeline.flush(None)
        for document in [{'url': 'a', 'n': 2}, {'url': 'b', 'n': 1}, {'n': 1}]:
            await pipeline.process_item(document, None)
        await pipeline.close_spider(None)
        # one row per value of the key, the later one winning; the others are rows of their own
        self.assertEqual([row[0] for row in self.rows()],
                         [{'url': 'a', 'n': 2}, {'n': 0}, {'url': 'b', 'n': 1}, {'n': 1}])
        self.assertEqual([row[1] for row in self.rows()], ['a', None, 'b', None])
        self.assertEqual(len(self.rows()[0][2]), 64)

    async def test_a_large_batch_is_taken_whole(self):
        pipeline, stats = self.pipeline()
        await pipeline.open_spider(None)
        for n in range(60):
            await pipeline.process_item({'n': n, 'text': 'y' * 200 * 1024}, None)
        await pipeline.close_spider(None)
        # 12 MB in one batch: PyMySQL cuts the statement itself, the transaction is still one
        self.assertEqual([row[0]['n'] for row in self.rows()], list(range(60)))
        self.assertEqual(stats.get_value('mysql_flush_count'), 1)

    async def test_a_large_row_goes_in_like_any_other(self):
        # MySQL takes a row up to max_allowed_packet (64 MB by default): more than MongoDB holds
        pipeline, stats = self.pipeline()
        await pipeline.open_spider(None)
        for n in range(2):
            await pipeline.process_item({'n': n}, None)
        await pipeline.process_item({'big': TOO_BIG}, None)
        await pipeline.close_spider(None)
        self.assertEqual([sorted(row[0]) for row in self.rows()], [['n'], ['n'], ['big']])
        self.assertEqual(stats.get_value('mysql_count'), 3)
        self.assertIsNone(stats.get_value('mysql_error_count'))

    async def test_a_connection_the_server_closed_is_replaced(self):
        pipeline, stats = self.pipeline()
        await pipeline.open_spider(None)
        # what is there after a long idle time or a server restart: a connection the server let go
        self.answer(f'KILL {pipeline.store._connection.thread_id()}')
        for n in range(3):
            await pipeline.process_item({'n': n}, None)
        await pipeline.close_spider(None)
        self.assertEqual([row[0]['n'] for row in self.rows()], [0, 1, 2])
        self.assertEqual(stats.get_value('mysql_count'), 3)
        self.assertIsNone(stats.get_value('mysql_error_count'))


# -- a crawl ------------------------------------------------------------------


def answer(connection, sql):
    """What the server answers to *sql*."""
    with connection.cursor() as cursor:
        cursor.execute(sql)
        return cursor.fetchall()


class TestTheDatabasePipelinesOnACrawl(_CrawlCase):
    """Crawls of three pages, stored by the real pipelines."""

    def setUp(self):
        super().setUp()
        self.name = own_name('aiofox_itest')

    @unittest.skipUnless(MONGO_URI, 'TEST_MONGO_URI is not set')
    async def test_a_crawl_ends_up_in_mongodb(self):
        import pymongo
        client = pymongo.MongoClient(MONGO_URI, serverSelectionTimeoutMS=5000)
        self.addCleanup(client.close)
        self.addCleanup(client.drop_database, self.name)
        crawler, _ = await self.crawl(
            _Pages, [f'{self.base}/a', f'{self.base}/b', f'{self.base}/ok'],
            ITEM_PIPELINES={'aiofox.libs.pipelines.MongoPipeline': 300},
            MONGO_URI=MONGO_URI, MONGO_DATABASE=self.name, MONGO_UNIQUE_KEY='url', MONGO_FLUSH_INTERVAL=60)
        collection = client[self.name]['db_pages']
        urls = sorted(document['url'].rsplit('/', 1)[-1] for document in collection.find())
        self.assertEqual(urls, ['a', 'b', 'ok'])
        self.assertEqual(crawler.stats.get_value('mongo_count'), 3)
        self.assertIsNone(crawler.stats.get_value('mongo_error_count'))

    @unittest.skipUnless(MYSQL, 'TEST_MYSQL_HOST is not set')
    async def test_a_crawl_ends_up_in_mysql(self):
        import pymysql
        connection = pymysql.connect(**MYSQL, charset='utf8mb4', autocommit=True)
        self.addCleanup(connection.close)
        self.addCleanup(answer, connection, 'DROP TABLE IF EXISTS `db_pages`')
        crawler, _ = await self.crawl(
            _Pages, [f'{self.base}/a', f'{self.base}/b', f'{self.base}/ok'],
            ITEM_PIPELINES={'aiofox.libs.pipelines.MySQLPipeline': 300},
            MYSQL_HOST=MYSQL['host'], MYSQL_PORT=MYSQL['port'], MYSQL_USER=MYSQL['user'],
            MYSQL_PASSWORD=MYSQL['password'], MYSQL_DB=MYSQL['database'], MYSQL_UNIQUE_KEY='url',
            MYSQL_FLUSH_INTERVAL=60)
        rows = answer(connection, 'SELECT `data`, `uniq` FROM `db_pages` ORDER BY `uniq`')
        self.assertEqual([uniq for _, uniq in rows], [f'{self.base}/a', f'{self.base}/b', f'{self.base}/ok'])
        self.assertEqual([json.loads(data)['status'] for data, _ in rows], [200, 200, 200])
        self.assertEqual(crawler.stats.get_value('mysql_count'), 3)
        self.assertIsNone(crawler.stats.get_value('mysql_error_count'))


if __name__ == '__main__':
    unittest.main()
