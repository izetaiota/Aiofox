"""The pipelines that store items in MongoDB and MySQL: the buffering they
share, the documents they write, how the crawler builds them from settings,
and what the two stores ask of their database. Fake collections and
connections stand in for the servers; the real ones are asked in
``test_integration_services.py``."""
import asyncio
import datetime
import decimal
import hashlib
import importlib.util
import json
import os
import sqlite3
import sys
import tempfile
import threading
import unittest
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

from aiofox import call_grace_instance
from aiofox.crawler import Crawler
from aiofox.item import Field, Item
from aiofox.libs.pipelines import BufferedPipeline, MongoPipeline, MongoStore, MySQLPipeline, MySQLStore, document_of
from aiofox.libs.pipelines import mongo, mysql
from aiofox.middleware import ItemPipelineManager
from aiofox.settings import Settings
from aiofox.spider import Spider
from aiofox.utils.log import LogFormatter, logger

from test_crawl_e2e import _CrawlCase

PYMONGO = importlib.util.find_spec('pymongo') is not None
PYMYSQL = importlib.util.find_spec('pymysql') is not None
if PYMONGO:
    import pymongo
if PYMYSQL:
    import pymysql

MONGO = 'aiofox.libs.pipelines.MongoPipeline'
MYSQL = 'aiofox.libs.pipelines.MySQLPipeline'


def setUpModule():
    LogFormatter.get_logger(logger, settings=Settings({'LOG_LEVEL': 'CRITICAL'}))


class _Spider(Spider):
    name = 'demo_spider'

    async def parse(self, response):
        yield


class Page(Item):
    url = Field(py_type=str, required=True)
    title = Field(py_type=str)
    tags = Field(py_type=list, default=list)


# -- documents ---------------------------------------------------------------


class _Named:
    def __str__(self):
        return 'named'


class TestDocument(unittest.TestCase):

    def test_what_a_value_is_written_as(self):
        moment = datetime.datetime(2026, 12, 9, 15, 30, tzinfo=datetime.timezone.utc)
        document = document_of({
            'text': 'caf\xe9', 'int': 7, 'float': 1.5, 'yes': True, 'none': None, 'bytes': b'\x00\xff',
            'decimal': decimal.Decimal('12.50'), 'moment': moment, 'day': datetime.date(2026, 12, 9),
            'time': datetime.time(15, 30), 'set': {'b', 'a'}, 'tuple': (1, 2), 'nested': {'url': 'x'},
            'object': _Named(), 'nan': float('nan'), 1: 'one',
        })
        self.assertEqual(document, {
            'text': 'caf\xe9', 'int': 7, 'float': 1.5, 'yes': True, 'none': None, 'bytes': 'AP8=',
            'decimal': '12.50', 'moment': '2026-12-09T15:30:00+00:00', 'day': '2026-12-09',
            'time': '15:30:00', 'set': ['a', 'b'], 'tuple': [1, 2], 'nested': {'url': 'x'},
            'object': 'named', 'nan': 'nan', '1': 'one',
        })
        # JSON can say all of it, strictly
        json.dumps(document, allow_nan=False)

    def test_an_item_is_a_document(self):
        document = document_of(Page(url='http://example.com/a', title='A', tags=['x']))
        self.assertEqual(document, {'url': 'http://example.com/a', 'title': 'A', 'tags': ['x']})

    def test_a_lone_surrogate_becomes_the_replacement_character(self):
        # what json.loads makes of the escape a broken API sends: no encoding can hold it
        self.assertEqual(json.loads('"caf\\ud800"'), 'caf\ud800')
        self.assertEqual(document_of({'text': 'caf\ud800', 'more': ['x\udfffy'], 'fine': 'caf\xe9'}),
                         {'text': 'caf\ufffd', 'more': ['x\ufffdy'], 'fine': 'caf\xe9'})
        json.dumps(document_of({'text': 'caf\ud800'})).encode('utf-8')


# -- what the two pipelines share --------------------------------------------


class _Store:
    """A store as the pipelines need one, keeping what it was asked to write."""

    def __init__(self):
        self.batches = []
        self.opened = 0
        self.closed = 0
        self.fails = False  # writing raises: nothing of the batch can be counted on
        self.gives_up = 0  # documents of a batch the store refuses

    def open(self):
        self.opened += 1

    def write(self, documents):
        if self.fails:
            raise ConnectionError('the database is down')
        self.batches.append(list(documents))
        return min(self.gives_up, len(documents))

    def close(self):
        self.closed += 1


class _WillNeverTake(Exception):
    """What a database says when it will never take a batch as it is (one document more than it holds)."""


class _DownOnTheWay(Exception):
    """What it says when it fails while a batch is being written in parts."""


class _PickyStore(_Store):
    """A store whose database refuses a batch for good without saying which document
    is to blame (any batch holding one of ``poison``), and fails on the way for
    a batch that starts with one of ``stumbles``."""

    def __init__(self):
        super().__init__()
        self.poison = set()
        self.stumbles = set()
        self.tries = []  # the first document of every batch it was asked for

    def write(self, documents):
        self.tries.append(documents[0]['n'])
        if documents[0]['n'] in self.stumbles:
            raise _DownOnTheWay('the connection dropped')
        if any(document['n'] in self.poison for document in documents):
            raise _WillNeverTake('BSONObj size is invalid')
        return super().write(documents)

    def refuses(self, exc):
        return isinstance(exc, _WillNeverTake)


class _Stats:
    def __init__(self):
        self.values = {}

    def inc_value(self, key, count=1, start=0, spider=None):
        self.values[key] = self.values.get(key, start) + count

    def get_value(self, key, default=None, spider=None):
        return self.values.get(key, default)


class _Pipeline(BufferedPipeline):
    name = 'demo'


class TestBufferedPipeline(unittest.IsolatedAsyncioTestCase):

    def pipeline(self, store=None, **kwargs):
        store = _Store() if store is None else store
        stats = _Stats()
        pipeline = _Pipeline(store, stats=stats, **kwargs)
        pipeline.logger = MagicMock()
        return pipeline, store, stats

    async def feed(self, pipeline, count, start=0):
        for n in range(start, start + count):
            await pipeline.process_item({'n': n}, None)

    async def test_items_wait_for_a_full_batch(self):
        pipeline, store, stats = self.pipeline(batch_size=3, flush_interval=0)
        await pipeline.open_spider(None)
        await self.feed(pipeline, 2)
        self.assertEqual(store.batches, [])
        await self.feed(pipeline, 2, start=2)
        self.assertEqual(store.batches, [[{'n': 0}, {'n': 1}, {'n': 2}]])
        self.assertEqual(pipeline.buffer, [{'n': 3}])
        self.assertEqual(stats.get_value('demo_count'), 3)
        # what is left when the spider closes is written, then the store is closed
        await pipeline.close_spider(None)
        self.assertEqual(store.batches[1], [{'n': 3}])
        self.assertEqual((store.opened, store.closed), (1, 1))
        self.assertEqual(stats.get_value('demo_count'), 4)
        self.assertEqual(stats.get_value('demo_flush_count'), 2)

    async def test_what_waits_is_written_now_and_then(self):
        pipeline, store, stats = self.pipeline(batch_size=100, flush_interval=0.03)
        await pipeline.open_spider(None)
        await self.feed(pipeline, 2)
        await asyncio.sleep(0.12)
        self.assertEqual(store.batches, [[{'n': 0}, {'n': 1}]])
        await pipeline.close_spider(None)

    async def test_no_periodic_flush_without_an_interval(self):
        pipeline, store, _ = self.pipeline(batch_size=100, flush_interval=0)
        await pipeline.open_spider(None)
        await self.feed(pipeline, 2)
        await asyncio.sleep(0.06)
        self.assertEqual(store.batches, [])

    async def test_a_flush_on_a_timer_in_the_middle_of_writing_is_let_to_end(self):
        store = _Store()
        with_the_store, answered = threading.Event(), threading.Event()

        def write(documents):
            with_the_store.set()
            answered.wait(10)  # the database takes its time
            return _Store.write(store, documents)

        store.write = write
        pipeline, _, stats = self.pipeline(store=store, flush_interval=0.01)
        await pipeline.open_spider(None)
        await self.feed(pipeline, 2)  # fewer than a batch: the timer is what writes them
        while not with_the_store.is_set():
            await asyncio.sleep(0.005)
        # the spider closes while the store has the batch: closing waits for it
        closing = asyncio.create_task(pipeline.close_spider(None))
        await asyncio.sleep(0.05)
        self.assertFalse(closing.done())
        answered.set()
        await closing
        # written once, and counted: not lost between a cancelled flush and the last one
        self.assertEqual(store.batches, [[{'n': 0}, {'n': 1}]])
        self.assertEqual((stats.get_value('demo_count'), stats.get_value('demo_flush_count')), (2, 1))
        self.assertEqual(store.closed, 1)

    async def test_the_item_goes_on_to_the_next_pipeline(self):
        pipeline, _, _ = self.pipeline()
        item = {'n': 0}
        self.assertIs(await pipeline.process_item(item, None), item)
        # what is written is a document of its own: later changes to the item do not reach it
        item['n'] = 1
        self.assertEqual(pipeline.buffer, [{'n': 0}])

    async def test_a_batch_the_database_does_not_take_is_tried_again(self):
        pipeline, store, stats = self.pipeline(batch_size=2, flush_interval=0)
        await pipeline.open_spider(None)
        store.fails = True
        await self.feed(pipeline, 2)
        self.assertEqual(pipeline.buffer, [{'n': 0}, {'n': 1}])
        self.assertEqual(stats.get_value('demo_error_count'), 1)
        self.assertIsNone(stats.get_value('demo_count'))
        pipeline.logger.exception.assert_called_once()
        # nobody hammers a database that is down: nothing else arrived, nothing was tried again
        await asyncio.sleep(0.05)
        self.assertEqual(stats.get_value('demo_error_count'), 1)
        store.fails = False
        # the next item is enough for another try, with the kept batch in front
        await self.feed(pipeline, 1, start=2)
        self.assertEqual(store.batches, [[{'n': 0}, {'n': 1}, {'n': 2}]])
        self.assertEqual(pipeline.buffer, [])
        self.assertEqual(stats.get_value('demo_count'), 3)
        self.assertEqual(stats.get_value('demo_flush_count'), 1)

    async def test_what_the_store_gives_up_is_not_counted_as_written(self):
        pipeline, store, stats = self.pipeline(batch_size=2)
        store.gives_up = 1
        await pipeline.open_spider(None)
        await self.feed(pipeline, 2)
        self.assertEqual((stats.get_value('demo_count'), stats.get_value('demo_error_count')), (1, 1))
        self.assertEqual(pipeline.buffer, [])

    async def test_a_database_that_cannot_be_used_stops_the_crawl(self):
        store = _Store()
        store.open = MagicMock(side_effect=ConnectionError('no server there'))
        pipeline, _, stats = self.pipeline(store=store)
        with self.assertRaises(ConnectionError):
            await pipeline.open_spider(None)
        pipeline.logger.error.assert_called_once()
        self.assertIn('demo', pipeline.logger.error.call_args.kwargs['name'])
        self.assertIsNone(pipeline._task)
        # the close that follows is quiet: nothing was crawled, nothing is written
        await pipeline.close_spider(None)
        self.assertEqual((store.batches, store.closed), ([], 1))

    async def test_what_is_not_written_when_the_spider_closes_is_said(self):
        pipeline, store, _ = self.pipeline(batch_size=10)
        await pipeline.open_spider(None)
        store.fails = True
        await self.feed(pipeline, 2)
        await pipeline.close_spider(None)
        self.assertEqual(pipeline.logger.error.call_args.kwargs['count'], 2)
        self.assertEqual(store.closed, 1)

    def written(self, store):
        return [[document['n'] for document in batch] for batch in store.batches]

    def said(self, pipeline, words):
        """The log calls of the pipeline whose message is about *words*, as (message, what it says)."""
        return [(call.args[0], call.kwargs) for call in pipeline.logger.error.call_args_list if words in call.args[0]]

    async def test_a_batch_the_database_will_never_take_is_cut_in_two(self):
        store = _PickyStore()
        store.poison = {5}
        pipeline, _, stats = self.pipeline(store=store, batch_size=8, flush_interval=0)
        await pipeline.open_spider(None)
        await self.feed(pipeline, 8)  # the eighth item fills the batch
        # the whole batch, its halves, and theirs, until only the one to blame is left
        self.assertEqual((store.tries[:3], len(store.tries)), ([0, 0, 4], 7))
        self.assertEqual(self.written(store), [[0, 1, 2, 3], [4], [6, 7]])
        self.assertEqual((stats.get_value('demo_count'), stats.get_value('demo_error_count')), (7, 1))
        # said with the reason the database gave, then counted
        refused, = self.said(pipeline, 'will not take')
        self.assertEqual((refused[1]['count'], refused[1]['exc'].args), (1, ('BSONObj size is invalid',)))
        counted = [words for words in self.said(pipeline, 'were refused by') if 'lost' in words[1]]
        self.assertEqual(len(counted), 1, pipeline.logger.error.call_args_list)
        self.assertEqual(counted[0][1]['lost'], 1)
        self.assertEqual(pipeline.buffer, [])

    async def test_nothing_is_given_up_while_nothing_is_taken(self):
        store = _PickyStore()
        store.poison = {0, 1, 2, 3}
        pipeline, _, stats = self.pipeline(store=store, batch_size=4, flush_interval=0)
        await pipeline.open_spider(None)
        await self.feed(pipeline, 4)
        # the batch and every part of it refused: the database is what is wrong, the batch is kept
        self.assertEqual(len(store.tries), 7)  # 4, 2, 2, 1, 1, 1, 1: nobody keeps asking
        self.assertEqual(pipeline.buffer, [{'n': n} for n in range(4)])
        self.assertEqual((stats.get_value('demo_error_count'), stats.get_value('demo_count')), (1, None))
        self.assertEqual(self.said(pipeline, 'will not take'), [])
        pipeline.logger.exception.assert_called_once()

    async def test_the_bad_ones_are_given_up_once_a_neighbour_is_taken(self):
        store = _PickyStore()
        store.poison = {0, 1}
        pipeline, _, stats = self.pipeline(store=store, batch_size=4, flush_interval=0)
        await pipeline.open_spider(None)
        await self.feed(pipeline, 4)
        self.assertEqual(self.written(store), [[2, 3]])
        self.assertEqual((stats.get_value('demo_count'), stats.get_value('demo_error_count')), (2, 1))
        self.assertEqual(pipeline.buffer, [])
        # said once, for the two of them
        refused, = self.said(pipeline, 'will not take')
        self.assertEqual(refused[1]['count'], 2)

    async def test_a_failure_on_the_way_keeps_what_is_left_for_the_next_flush(self):
        store = _PickyStore()
        store.poison = {7}
        store.stumbles = {4}
        pipeline, _, stats = self.pipeline(store=store, batch_size=8, flush_interval=0)
        await pipeline.open_spider(None)
        await self.feed(pipeline, 8)
        # the first half is in; the one after it failed on the way: it waits, the one to blame still in it
        self.assertEqual(self.written(store), [[0, 1, 2, 3]])
        self.assertEqual([document['n'] for document in pipeline.buffer], [4, 5, 6, 7])
        self.assertEqual((stats.get_value('demo_count'), stats.get_value('demo_error_count')), (4, 1))
        pipeline.logger.exception.assert_called_once()
        self.assertEqual(self.said(pipeline, 'will not take'), [])
        store.stumbles.clear()
        await pipeline.flush(None)
        self.assertEqual(self.written(store), [[0, 1, 2, 3], [4, 5], [6]])
        self.assertEqual((stats.get_value('demo_count'), stats.get_value('demo_error_count')), (7, 2))
        self.assertEqual(pipeline.buffer, [])

    async def test_what_was_taken_before_a_failure_on_the_way_is_not_written_again(self):
        store = _PickyStore()
        store.poison = {5}
        store.stumbles = {6}
        pipeline, _, stats = self.pipeline(store=store, batch_size=8, flush_interval=0)
        await pipeline.open_spider(None)
        await self.feed(pipeline, 8)
        self.assertEqual(self.written(store), [[0, 1, 2, 3], [4]])
        self.assertEqual([document['n'] for document in pipeline.buffer], [6, 7])
        self.assertEqual((stats.get_value('demo_count'), stats.get_value('demo_error_count')), (5, 2))
        store.stumbles.clear()
        await pipeline.flush(None)
        self.assertEqual(self.written(store), [[0, 1, 2, 3], [4], [6, 7]])
        # the one given up is not among them any more; a flush is counted whatever it took to write
        self.assertEqual((stats.get_value('demo_count'), stats.get_value('demo_flush_count')), (7, 2))


# -- how the crawler builds them ---------------------------------------------


def built_pipelines(**settings):
    """The pipelines the item pipeline manager enables, as their base classes."""
    crawler = call_grace_instance(Crawler, _Spider, settings=Settings({
        'LOG_LEVEL': 'CRITICAL', 'ITEM_PIPELINES': {MONGO: 300, MYSQL: 400}, **settings}))
    manager = call_grace_instance(ItemPipelineManager, only_instance=True).from_crawler(crawler)
    return [(pipeline, pipeline.__class__.__bases__[0]) for pipeline in manager.middlewares]


MONGO_ON = {'MONGO_URI': 'mongodb://db.example.com:27017', 'MONGO_DATABASE': 'aiofox'}
MYSQL_ON = {'MYSQL_DB': 'aiofox'}


class TestHowTheCrawlerBuildsThem(unittest.TestCase):

    def test_stay_out_without_their_database(self):
        self.assertEqual(built_pipelines(), [])

    def test_enabled_by_their_settings(self):
        with patch.object(mongo, 'MongoStore') as mongo_store, patch.object(mysql, 'MySQLStore') as mysql_store:
            pipelines = built_pipelines(MONGO_UNIQUE_KEY='url', MONGO_BATCH_SIZE=7, MYSQL_PORT=3307,
                                        MYSQL_USER='u', MYSQL_PASSWORD='p', MYSQL_TABLE='pages',
                                        MYSQL_UNIQUE_KEY='url', MYSQL_FLUSH_INTERVAL=0,
                                        MYSQL_CONNECT_ARGS={'unix_socket': '/tmp/mysql.sock'},
                                        **MONGO_ON, **MYSQL_ON)
        self.assertEqual([cls.__name__ for _, cls in pipelines], ['MongoPipeline', 'MySQLPipeline'])
        mongo_store.assert_called_once_with('mongodb://db.example.com:27017', 'aiofox', 'demo_spider',
                                            unique_key='url')
        mysql_store.assert_called_once_with(
            '127.0.0.1', 3307, 'u', 'p', 'aiofox', 'pages', charset='utf8mb4', unique_key='url',
            connect_args={'unix_socket': '/tmp/mysql.sock'})
        (mongo_pipeline, _), (mysql_pipeline, _) = pipelines
        self.assertEqual((mongo_pipeline.batch_size, mongo_pipeline.flush_interval), (7, 5.0))
        self.assertEqual((mysql_pipeline.batch_size, mysql_pipeline.flush_interval), (100, 0.0))

    def test_half_a_database_is_not_enough(self):
        with patch.object(mongo, 'MongoStore') as mongo_store:
            self.assertEqual([cls.__name__ for _, cls in built_pipelines(MONGO_URI='mongodb://db:27017')], [])
            self.assertEqual([cls.__name__ for _, cls in built_pipelines(MONGO_DATABASE='aiofox')], [])
        mongo_store.assert_not_called()

    def test_a_missing_driver_is_not_skipped_quietly(self):
        # a registered pipeline that stays out would lose every item: the crawl has to fail instead
        with patch.dict(sys.modules, {'pymongo': None}):
            with self.assertRaises(ImportError) as caught:
                built_pipelines(**MONGO_ON)
        self.assertIn('pip install aiofox[mongodb]', str(caught.exception))
        with patch.dict(sys.modules, {'pymysql': None}):
            with self.assertRaises(ImportError) as caught:
                built_pipelines(**MYSQL_ON)
        self.assertIn('pip install aiofox[mysql]', str(caught.exception))


# -- MongoDB ------------------------------------------------------------------


@unittest.skipUnless(PYMONGO, 'pymongo is not installed')
class TestMongoStore(unittest.TestCase):

    def setUp(self):
        self.collection = SimpleNamespace(
            inserted=[], operations=[], indexes=[],
            insert_many=MagicMock(side_effect=lambda documents, ordered=True: self.collection.inserted.extend(documents)),
            bulk_write=MagicMock(side_effect=lambda operations, ordered=True: self.collection.operations.extend(operations)),
            create_index=MagicMock())
        self.client = MagicMock()
        self.client.__getitem__.side_effect = {'aiofox': {'pages': self.collection}}.__getitem__
        self.ping = self.client.admin.command

    def store(self, unique_key=None):
        with patch.object(pymongo, 'MongoClient', return_value=self.client):
            return MongoStore('mongodb://db.example.com:27017', 'aiofox', 'pages', unique_key=unique_key)

    def test_open_makes_sure_the_server_is_there(self):
        self.store().open()
        self.ping.assert_called_once_with('ping')
        self.collection.create_index.assert_not_called()

    def test_open_indexes_the_unique_key(self):
        self.store(unique_key='url').open()
        # only the documents that have the field: the others would all count as null under the index
        self.collection.create_index.assert_called_once_with(
            'url', unique=True, partialFilterExpression={'url': {'$gt': None}})

    def test_a_server_that_is_not_there(self):
        self.ping.side_effect = pymongo.errors.ServerSelectionTimeoutError('db.example.com:27017: timed out')
        with patch.object(pymongo, 'MongoClient', return_value=self.client):
            store = MongoStore('mongodb://db.example.com:27017', 'aiofox', 'pages')
        with self.assertRaises(ConnectionError) as caught:
            store.open()
        self.assertIn('MongoDB cannot be used', str(caught.exception))
        self.collection.create_index.assert_not_called()

    def test_documents_are_inserted(self):
        store = self.store()
        self.assertEqual(store.write([{'url': 'a'}, {'url': 'b'}]), 0)
        self.assertEqual(self.collection.inserted, [{'url': 'a'}, {'url': 'b'}])
        self.collection.insert_many.assert_called_once_with([{'url': 'a'}, {'url': 'b'}], ordered=False)

    def test_documents_are_stored_by_their_key(self):
        store = self.store(unique_key='url')
        store.write([{'url': 'a', 'n': 1}, {'n': 2}, {'url': None, 'n': 3}])
        first, second, third = self.collection.operations
        self.assertIsInstance(first, pymongo.ReplaceOne)
        self.assertEqual((first._filter, first._doc, first._upsert), ({'url': 'a'}, {'url': 'a', 'n': 1}, True))
        # nothing to tell the others by (no field, or none): each goes in as a document of its own
        for operation in (second, third):
            self.assertIsInstance(operation, pymongo.InsertOne)
        self.assertEqual((second._doc, third._doc), ({'n': 2}, {'url': None, 'n': 3}))

    def test_what_mongodb_refuses_is_given_up(self):
        store = self.store()
        refused = pymongo.errors.BulkWriteError({'writeErrors': [
            {'index': 1, 'errmsg': 'document is too big'}, {'index': 3, 'errmsg': 'document is too big'}]})
        self.collection.insert_many.side_effect = refused
        store.logger = MagicMock()
        self.assertEqual(store.write([{'n': n} for n in range(4)]), 2)
        # said with the reason MongoDB gave
        store.logger.error.assert_called_once()
        self.assertEqual(store.logger.error.call_args.kwargs['why'], 'document is too big')
        # nothing names the documents that failed: none can be counted on, the batch is tried again
        self.collection.insert_many.side_effect = pymongo.errors.BulkWriteError({'writeErrors': []})
        with self.assertRaises(pymongo.errors.BulkWriteError):
            store.write([{'n': 0}])

    def test_what_is_refused_by_key_is_given_up_too(self):
        store = self.store(unique_key='url')
        refused = pymongo.errors.BulkWriteError({'writeErrors': [{'index': 0, 'code': 121, 'errmsg': 'failed validation'}]})
        self.collection.bulk_write.side_effect = refused
        store.logger = MagicMock()
        self.assertEqual(store.write([{'url': 'a'}, {'url': 'b'}]), 1)

    def test_what_the_store_says_the_database_will_never_take(self):
        store = self.store()
        errors = pymongo.errors
        too_large = errors.OperationFailure('BSONObj size is invalid', 10334)
        for final in (too_large, errors.DocumentTooLarge('too large'), errors.InvalidDocument("key 'a.b' must not contain '.'")):
            self.assertTrue(store.refuses(final), final)
        for again in (errors.AutoReconnect('connection closed'), errors.ServerSelectionTimeoutError('timed out'),
                      errors.WTimeoutError('timed out', 50),
                      errors.BulkWriteError({'writeErrors': [], 'writeConcernErrors': [{'errmsg': 'timed out'}]}),
                      errors.OperationFailure('connection interrupted', 11600, {'errorLabels': ['NoWritesPerformed']}),
                      errors.OperationFailure('connection interrupted', 11600, {'errorLabels': ['RetryableWriteError']})):
            self.assertFalse(store.refuses(again), again)
        self.assertFalse(store.refuses(OSError('not the database at all')))

    def test_a_document_too_large_is_never_taken_and_no_document_is_named(self):
        # what MongoDB does with one document more than it holds: the batch as a whole is refused
        store = self.store()
        self.collection.insert_many.side_effect = pymongo.errors.OperationFailure('BSONObj size is invalid', 10334)
        with self.assertRaises(pymongo.errors.OperationFailure) as caught:
            store.write([{'n': 0}, {'big': 'more than 16 MB of it'}])
        self.assertTrue(store.refuses(caught.exception))

    def test_close(self):
        self.store().close()
        self.client.close.assert_called_once_with()


# -- MySQL --------------------------------------------------------------------


class _Cursor:
    def __init__(self, connection):
        self.connection = connection

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        pass

    def execute(self, sql, args=None):
        self.connection.log.append(('execute', ' '.join(sql.split()), args))

    def executemany(self, sql, rows):
        if self.connection.statement_fails_with is not None:
            raise self.connection.statement_fails_with
        self.connection.log.append(('executemany', ' '.join(sql.split()), list(rows)))


class _Connection:
    def __init__(self):
        self.log = []
        self.commits = 0
        self.rollbacks = 0
        self.closed = 0
        self.commit_fails_with = None
        self.statement_fails_with = None

    def cursor(self):
        return _Cursor(self)

    def commit(self):
        if self.commit_fails_with is not None:
            raise self.commit_fails_with
        self.commits += 1

    def rollback(self):
        self.rollbacks += 1

    def close(self):
        self.closed += 1


@unittest.skipUnless(PYMYSQL, 'pymysql is not installed')
class TestMySQLStore(unittest.TestCase):

    def setUp(self):
        self.connection = _Connection()
        patcher = patch.object(pymysql, 'connect', return_value=self.connection)
        self.connect = patcher.start()
        self.addCleanup(patcher.stop)

    def store(self, table='pages', unique_key=None, connect_args=None):
        return MySQLStore('db.example.com', 3307, 'u', 'p', 'aiofox', table, unique_key=unique_key,
                          connect_args=connect_args)

    def test_open_connects_and_creates_the_table(self):
        self.store().open()
        arguments = self.connect.call_args.kwargs
        self.assertEqual((arguments['host'], arguments['port'], arguments['database']), ('db.example.com', 3307, 'aiofox'))
        self.assertEqual((arguments['user'], arguments['password'], arguments['charset']), ('u', 'p', 'utf8mb4'))
        self.assertEqual((arguments['connect_timeout'], arguments['read_timeout'], arguments['write_timeout']), (5, 5, 5))
        self.assertFalse(arguments['autocommit'])
        (kind, sql, _), = [entry for entry in self.connection.log if entry[0] == 'execute']
        self.assertEqual(kind, 'execute')
        self.assertIn('CREATE TABLE IF NOT EXISTS `pages`', sql)
        self.assertIn('`data` JSON NOT NULL', sql)
        self.assertIn('UNIQUE KEY `pages_uniq` (`uniq_hash`)', sql)
        self.assertEqual(self.connection.commits, 1)

    def test_the_connection_takes_the_arguments_given(self):
        self.store(connect_args={'unix_socket': '/tmp/mysql.sock'}).open()
        self.assertEqual(self.connect.call_args.kwargs['unix_socket'], '/tmp/mysql.sock')

    def test_a_table_that_cannot_be_named(self):
        for table in ('pages; DROP TABLE users', 'pages\n', 'x' * 60, ''):
            with self.assertRaises(ValueError, msg=table):
                self.store(table=table)

    def test_a_table_that_cannot_be_created(self):
        self.connection.commit_fails_with = pymysql.err.OperationalError(1045, 'Access denied')
        with self.assertRaises(pymysql.err.OperationalError):
            self.store().open()
        # the connection is not left open behind the failure
        self.assertEqual(self.connection.closed, 1)

    def test_rows_are_inserted(self):
        store = self.store()
        store.open()
        self.connection.log.clear()
        commits = self.connection.commits  # open() already committed the table it made
        self.assertEqual(store.write([{'url': 'http://example.com/caf\xe9'}, {'n': 2}]), 0)
        (kind, sql, rows), = self.connection.log
        self.assertEqual(kind, 'executemany')
        self.assertEqual(sql, 'INSERT INTO `pages` (`data`) VALUES (%s)')
        self.assertEqual(rows, [('{"url": "http://example.com/caf\xe9"}',), ('{"n": 2}',)])
        self.assertEqual((self.connection.commits - commits, self.connection.rollbacks), (1, 0))

    def test_rows_are_stored_by_their_key(self):
        store = self.store(unique_key='url')
        store.open()
        self.connection.log.clear()
        long_key = 'http://example.com/' + 'x' * 300
        store.write([{'url': 'a', 'n': 1}, {'n': 2}, {'url': None, 'n': 3}, {'url': long_key}])
        (kind, sql, rows), = self.connection.log
        self.assertEqual(sql, 'INSERT INTO `pages` (`data`, `uniq`, `uniq_hash`) VALUES (%s, %s, %s) '
                              'ON DUPLICATE KEY UPDATE `data` = VALUES(`data`)')
        self.assertEqual(rows[0], ('{"url": "a", "n": 1}', 'a', hashlib.sha256(b'a').hexdigest()))
        # no key in the item, or none at all: nothing to match, the row goes in on its own
        self.assertEqual((rows[1], rows[2]), (('{"n": 2}', None, None), ('{"url": null, "n": 3}', None, None)))
        # a key too long for its column is cut there; the hash is of all of it
        self.assertEqual(rows[3][1:], (long_key[:255], hashlib.sha256(long_key.encode()).hexdigest()))

    def test_a_batch_that_fails_leaves_nothing_behind(self):
        store = self.store()
        store.open()
        self.connection.commit_fails_with = pymysql.err.ProgrammingError(1146, "Table 'pages' doesn't exist")
        with self.assertRaises(pymysql.err.ProgrammingError):
            store.write([{'n': 1}])
        self.assertEqual((self.connection.rollbacks, self.connect.call_count), (1, 1))
        # nothing was taken: the batch is the caller's to keep, not to be asked for again here
        self.assertEqual([entry[0] for entry in self.connection.log].count('executemany'), 1)

    def test_a_connection_the_server_closed_is_replaced_and_the_batch_tried_again(self):
        first, second = _Connection(), _Connection()
        self.connect.side_effect = [first, second]
        store = self.store()
        store.open()
        # what the server leaves after an idle night or a restart
        first.statement_fails_with = pymysql.err.OperationalError(2013, 'Lost connection to MySQL server during query')
        self.assertEqual(store.write([{'n': 0}]), 0)
        self.assertEqual(self.connect.call_count, 2)
        self.assertEqual([entry[2] for entry in second.log], [[('{"n": 0}',)]])
        self.assertEqual((first.rollbacks, first.closed, second.rollbacks), (1, 1, 0))
        self.assertIs(store._connection, second)

    def test_a_connection_that_is_gone_twice_gives_up(self):
        first, second = _Connection(), _Connection()
        self.connect.side_effect = [first, second]
        store = self.store()
        store.open()
        gone = pymysql.err.OperationalError(2006, 'MySQL server has gone away')
        first.statement_fails_with = second.statement_fails_with = gone
        with self.assertRaises(pymysql.err.OperationalError) as caught:
            store.write([{'big': 'more than one packet may carry'}])
        self.assertIs(caught.exception, gone)
        # once more on a new connection, and that is that
        self.assertEqual(self.connect.call_count, 2)

    def test_close(self):
        store = self.store()
        store.close()  # never opened: nothing to close
        store.open()
        store.close()
        self.assertEqual(self.connection.closed, 1)


# -- a crawl ------------------------------------------------------------------


class _Pages(Spider):
    name = 'db_pages'

    async def parse(self, response):
        yield {'url': response.url, 'status': response.status}


# the stores of the two pipelines below: the crawler loads a class of its own that
# inherits the pipeline, so from_crawler() cannot hand a store back on the class
_KEPT = _Store()
_UNUSABLE = _Store()
_UNUSABLE.open = MagicMock(side_effect=ConnectionError('no server there'))


class _ToAStoreThatKeeps(MongoPipeline):
    """A MongoPipeline whose store keeps what it is given instead of talking to a server."""

    @classmethod
    def from_crawler(cls, crawler):
        # no flush on a timer while the crawl runs: the batches are the batch size's doing
        return cls(_KEPT, stats=crawler.stats, batch_size=2, flush_interval=30)


class _ToAStoreThatCannotBeUsed(MySQLPipeline):
    @classmethod
    def from_crawler(cls, crawler):
        return cls(_UNUSABLE, stats=crawler.stats)


# -- a store of one's own -------------------------------------------------------


class _SQLiteStore:
    """A store the way doc/databases.md writes one: SQLite, one table, whole batches."""

    def __init__(self, path):
        # the pipeline calls a store from its worker threads, one call at a time
        self.connection = sqlite3.connect(path, check_same_thread=False)

    def open(self):
        with self.connection:
            self.connection.execute('CREATE TABLE IF NOT EXISTS items (id INTEGER PRIMARY KEY, data TEXT)')

    def write(self, documents):
        with self.connection:  # one transaction: the batch is stored whole or not at all
            self.connection.executemany('INSERT INTO items (data) VALUES (?)',
                                        [(json.dumps(document),) for document in documents])
        return 0

    def close(self):
        self.connection.close()


class _ToSQLite(BufferedPipeline):
    name = 'sqlite'

    @classmethod
    def from_crawler(cls, crawler):
        return cls(_SQLiteStore(_DATABASE), stats=crawler.stats, batch_size=2)


_DATABASE = os.path.join(tempfile.gettempdir(), f'aiofox_test_db_pipelines_{os.getpid()}.sqlite3')


class TestDbPipelinesEndToEnd(_CrawlCase):

    def setUp(self):
        super().setUp()
        _KEPT.__init__()
        self.remove_database()
        self.addCleanup(self.remove_database)

    def remove_database(self):
        for path in (_DATABASE, _DATABASE + '-journal'):
            if os.path.exists(path):
                os.remove(path)

    async def test_a_store_of_your_own(self):
        crawler, _ = await self.crawl(
            _Pages, [f'{self.base}/a', f'{self.base}/b', f'{self.base}/ok'],
            ITEM_PIPELINES={f'{__name__}._ToSQLite': 300})
        connection = sqlite3.connect(_DATABASE)
        with connection:
            urls = sorted(json.loads(data)['url'].rsplit('/', 1)[-1]
                          for (data,) in connection.execute('SELECT `data` FROM `items`'))
        connection.close()
        self.assertEqual(urls, ['a', 'b', 'ok'])
        self.assertEqual(crawler.stats.get_value('sqlite_count'), 3)
        self.assertEqual(crawler.stats.get_value('sqlite_flush_count'), 2)

    async def test_the_items_of_a_crawl_are_written_in_batches(self):
        crawler, _ = await self.crawl(
            _Pages, [f'{self.base}/a', f'{self.base}/b', f'{self.base}/ok'],
            ITEM_PIPELINES={f'{__name__}._ToAStoreThatKeeps': 300})
        documents = [document for batch in _KEPT.batches for document in batch]
        self.assertEqual(sorted(document['url'].rsplit('/', 1)[-1] for document in documents), ['a', 'b', 'ok'])
        self.assertTrue(all(document['status'] == 200 for document in documents))
        # two items make a batch; the third one is written when the spider closes
        self.assertEqual([len(batch) for batch in _KEPT.batches], [2, 1])
        self.assertEqual(crawler.stats.get_value('mongo_count'), 3)
        self.assertEqual(crawler.stats.get_value('mongo_flush_count'), 2)
        self.assertEqual(_KEPT.closed, 1)

    async def test_a_database_that_cannot_be_used_stops_the_crawl_before_a_page(self):
        crawler, _ = await self.crawl(
            _Pages, [f'{self.base}/a', f'{self.base}/b'],
            ITEM_PIPELINES={f'{__name__}._ToAStoreThatCannotBeUsed': 300})
        self.assertEqual((self.hits('/a'), self.hits('/b')), (0, 0))
        self.assertIsNone(crawler.stats.get_value('mysql_count'))


if __name__ == '__main__':
    unittest.main()
