import copy
import io
import json
import os
import pickle
import tempfile
import unittest
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

from aiofox.commands import crawl as crawl_command
from aiofox.exceptions import ItemValidationError, NotConfigured, UsageError
from aiofox.exporters import CsvItemExporter, JsonLinesItemExporter
from aiofox.item import Field, Item
from aiofox.libs.extensions.feedexport import (
    FeedExporter, feed_format_from_file_uri, normalize_feed_format)
from aiofox.settings import Settings


class QuoteItem(Item):
    url = Field(py_type=str, required=True)
    text = Field(py_type=str)
    tags = Field(py_type=list, default=list)


class TestItem(unittest.TestCase):

    def test_declares_fields_and_defaults(self):
        item = QuoteItem(url='http://example.com')
        self.assertEqual(item, {'url': 'http://example.com', 'tags': []})
        self.assertEqual(set(QuoteItem.fields), {'url', 'text', 'tags'})
        self.assertIsInstance(item, dict)

    def test_undeclared_field_raises_key_error(self):
        item = QuoteItem()
        with self.assertRaises(KeyError):
            item['nope'] = 1
        with self.assertRaises(KeyError):
            QuoteItem(nope=1)
        with self.assertRaises(KeyError):
            QuoteItem({'nope': 1})

    def test_wrong_type_raises_type_error(self):
        item = QuoteItem()
        with self.assertRaises(TypeError):
            item['url'] = 123
        item['url'] = None  # None is allowed until validate() is called
        self.assertIsNone(item['url'])

    def test_validate_reports_missing_and_wrong_values(self):
        item = QuoteItem()
        item['text'] = None
        with self.assertRaises(ItemValidationError) as caught:
            item.validate()
        self.assertIn('url: required', str(caught.exception))

        good = QuoteItem(url='http://example.com', text='q', tags=['a'])
        good.validate()
        dict.__setitem__(good, 'sneaky', 1)  # bypass __setitem__ like dict methods can
        with self.assertRaises(ItemValidationError) as caught:
            good.validate()
        self.assertIn('sneaky: not a declared field', str(caught.exception))

    def test_update_and_setdefault_are_validated(self):
        item = QuoteItem(url='http://example.com')
        item.update({'text': 'q'})
        self.assertEqual(item['text'], 'q')
        self.assertEqual(item.setdefault('text', 'other'), 'q')
        with self.assertRaises(TypeError):
            item.update(tags='not-a-list')

    def test_fields_are_inherited_and_overridden(self):
        class Base(Item):
            a = Field(py_type=int, default=1)

        class Child(Base):
            b = Field(py_type=str)

        self.assertEqual(set(Child.fields), {'a', 'b'})
        self.assertEqual(Child(b='x'), {'a': 1, 'b': 'x'})

    def test_survives_pickle_and_copy(self):
        item = QuoteItem(url='http://example.com', tags=['t'])
        clone = pickle.loads(pickle.dumps(item))
        self.assertEqual(clone, item)
        self.assertIsInstance(clone, QuoteItem)
        self.assertEqual(clone['tags'], ['t'])
        self.assertIsNot(clone['tags'], item['tags'])

        duplicate = copy.deepcopy(item)
        self.assertEqual(duplicate, item)
        self.assertIsInstance(duplicate, QuoteItem)

    def test_default_values_are_not_shared_between_items(self):
        first, second = QuoteItem(), QuoteItem()
        self.assertEqual(first['tags'], [])
        first['tags'].append('x')
        self.assertEqual(second['tags'], [])

        class Static(Item):
            payload = Field(py_type=dict, default={'a': [1]})

        one, other = Static(), Static()
        one['payload']['a'].append(2)
        self.assertEqual(other['payload'], {'a': [1]})

    def test_from_dict(self):
        item = QuoteItem.from_dict({'url': 'http://example.com', 'text': 'q'})
        self.assertEqual(item['url'], 'http://example.com')
        with self.assertRaises(KeyError):  # declared fields only, like the constructor
            QuoteItem.from_dict({'unknown': 1})

    def test_field_attribute_keeps_the_declaration(self):
        # values are read with the item syntax; the class attribute is the Field
        self.assertIsInstance(QuoteItem.tags, Field)
        self.assertEqual(QuoteItem(tags=['x'])['tags'], ['x'])


class TestExporters(unittest.TestCase):

    def setUp(self):
        self.tmpdir = tempfile.mkdtemp()

    def path(self, name):
        return os.path.join(self.tmpdir, name)

    def test_json_lines_exporter(self):
        with open(self.path('items.jsonl'), 'wb') as f:
            exporter = JsonLinesItemExporter(f)
            exporter.export_item({'a': 1, 'b': '中文'})
            exporter.export_item(QuoteItem(url='http://example.com'))
        with open(self.path('items.jsonl'), encoding='utf-8') as f:
            lines = f.read().splitlines()
        self.assertEqual(json.loads(lines[0]), {'a': 1, 'b': '中文'})
        self.assertEqual(json.loads(lines[1]), {'url': 'http://example.com', 'tags': []})
        self.assertIn('中文', lines[0])  # UTF-8, not escaped

    def test_json_lines_field_selection(self):
        out = io.BytesIO()
        exporter = JsonLinesItemExporter(out, fields=['b'])
        exporter.export_item({'a': 1, 'b': 2})
        self.assertEqual(json.loads(out.getvalue()), {'b': 2})

    def test_csv_exporter_writes_header_once(self):
        path = self.path('items.csv')
        with open(path, 'wb') as f:
            exporter = CsvItemExporter(f)
            exporter.export_item({'name': 'a', 'tags': [1, 2], 'missing': None})
            exporter.export_item({'name': 'b', 'tags': [], 'extra': 'ignored'})
            exporter.finish_exporting()
        with open(path, encoding='utf-8', newline='') as f:
            # a list is written as JSON in its cell, compact as everything a crawl exports; the comma gets it quoted
            self.assertEqual(f.read().splitlines(), ['name,tags,missing', 'a,"[1,2]",', 'b,[],'])

        # appending to the same file does not repeat the header
        with open(path, 'ab') as f:
            exporter = CsvItemExporter(f)
            exporter.export_item({'name': 'c', 'tags': [], 'missing': ''})
            exporter.finish_exporting()
        with open(path, encoding='utf-8', newline='') as f:
            self.assertEqual(len(f.read().splitlines()), 4)

    def test_csv_exporter_with_declared_fields(self):
        out = io.BytesIO()
        exporter = CsvItemExporter(out, fields=['url', 'text'])
        exporter.export_item({'url': 'http://example.com', 'text': 'q', 'other': 1})
        exporter.finish_exporting()
        self.assertEqual(out.getvalue(), b'url,text\nhttp://example.com,q\n')


class _Stats:
    def __init__(self):
        self.values = {}

    def inc_value(self, key, count=1, start=0, spider=None):
        self.values[key] = self.values.setdefault(key, start) + count


def make_exporter(feeds, **settings):
    settings['FEEDS'] = feeds
    crawler = SimpleNamespace(settings=Settings(settings), stats=_Stats())
    exporter = FeedExporter(crawler)
    exporter.logger = MagicMock()
    return exporter


class _Spider:
    name = 'quotes'


class TestFeedExporter(unittest.TestCase):

    def setUp(self):
        self.tmpdir = tempfile.mkdtemp()
        self.spider = _Spider()

    def path(self, name):
        return os.path.join(self.tmpdir, name)

    def test_formats(self):
        self.assertEqual(normalize_feed_format('JSON'), 'jsonlines')
        self.assertEqual(normalize_feed_format('ndjson'), 'jsonlines')
        self.assertEqual(normalize_feed_format('csv'), 'csv')
        self.assertEqual(feed_format_from_file_uri('out.jsonl'), 'jsonlines')
        self.assertEqual(feed_format_from_file_uri('out.items.CSV'), 'csv')
        self.assertIsNone(feed_format_from_file_uri('out.txt'))
        with self.assertRaises(UsageError):
            normalize_feed_format('xml')

    def test_exports_items_to_files(self):
        jsonl, csv = self.path('items.jsonl'), self.path('items.csv')
        exporter = make_exporter({
            jsonl: {'format': 'jsonlines'},
            csv: {'format': 'csv', 'fields': ['url', 'text']},
        })
        exporter.open_spider(self.spider)
        item = QuoteItem(url='http://example.com/1', text='first')
        exporter.item_scraped(item, self.spider)
        exporter.item_scraped(QuoteItem(url='http://example.com/2'), self.spider)
        exporter.close_spider(self.spider, 'finished')

        with open(jsonl, encoding='utf-8') as f:
            self.assertEqual([json.loads(line)['url'] for line in f], [
                'http://example.com/1', 'http://example.com/2'])
        with open(csv, encoding='utf-8') as f:
            self.assertEqual(f.read().splitlines(), ['url,text', 'http://example.com/1,first',
                                                     'http://example.com/2,'])
        self.assertEqual(exporter.stats.values[f'feedexport/success_count/{jsonl}'], 2)

    def test_format_is_inferred_from_the_extension(self):
        jsonl = self.path('items.json')
        exporter = make_exporter({jsonl: {}})
        exporter.open_spider(self.spider)
        exporter.item_scraped({'a': 1}, self.spider)
        exporter.close_spider(self.spider, 'finished')
        with open(jsonl, encoding='utf-8') as f:
            self.assertEqual(json.loads(f.read()), {'a': 1})

    def test_unknown_format_and_uri_are_usage_errors(self):
        with self.assertRaises(UsageError):
            make_exporter({'items.txt': {}}).open_spider(self.spider)
        with self.assertRaises(UsageError):
            make_exporter({'items.txt': {'format': 'xml'}}).open_spider(self.spider)
        with self.assertRaises(UsageError):
            make_exporter({'s3://bucket/items.jsonl': {'format': 'jsonlines'}}).open_spider(self.spider)

    def test_overwrite_and_append(self):
        path = self.path('items.jsonl')
        with open(path, 'w', encoding='utf-8') as f:
            f.write('{"old": 1}\n')
        exporter = make_exporter({path: {'format': 'jsonlines'}})
        exporter.open_spider(self.spider)
        exporter.item_scraped({'n': 2}, self.spider)
        exporter.close_spider(self.spider, 'finished')
        with open(path, encoding='utf-8') as f:
            self.assertEqual(len(f.read().splitlines()), 2)

        exporter = make_exporter({path: {'format': 'jsonlines', 'overwrite': True}})
        exporter.open_spider(self.spider)
        exporter.item_scraped({'n': 3}, self.spider)
        exporter.close_spider(self.spider, 'finished')
        with open(path, encoding='utf-8') as f:
            self.assertEqual([json.loads(line)['n'] for line in f], [3])

    def test_store_empty_false_does_not_create_a_file(self):
        path = self.path('empty.jsonl')
        exporter = make_exporter({path: {'format': 'jsonlines', 'store_empty': False}})
        exporter.open_spider(self.spider)
        exporter.close_spider(self.spider, 'finished')
        self.assertFalse(os.path.exists(path))

    def test_spider_name_and_time_placeholders(self):
        exporter = make_exporter({self.path('%(name)s-%(time)s.jsonl'): {'format': 'jsonlines'}})
        exporter.open_spider(self.spider)
        exporter.close_spider(self.spider, 'finished')
        files = [name for name in os.listdir(self.tmpdir) if name.startswith('quotes-')]
        self.assertEqual(len(files), 1)

    def test_stdout_feed(self):
        exporter = make_exporter({'-': {'format': 'jsonlines'}})
        with patch('sys.stdout', new=SimpleNamespace(buffer=io.BytesIO())) as stdout:
            exporter.open_spider(self.spider)
            exporter.item_scraped({'a': 1}, self.spider)
            exporter.close_spider(self.spider, 'finished')
            self.assertEqual(stdout.buffer.getvalue(), b'{"a":1}\n')

    def test_disabled_raises_not_configured(self):
        crawler = SimpleNamespace(settings=Settings({'FEED_ENABLED': False}), stats=_Stats(),
                                  signals=MagicMock())
        with self.assertRaises(NotConfigured):
            FeedExporter.from_crawler(crawler)

    def test_from_crawler_connects_the_signals(self):
        crawler = SimpleNamespace(settings=Settings({}), stats=_Stats(), signals=MagicMock())
        FeedExporter.from_crawler(crawler)
        signals_connected = [call.kwargs['signal'] for call in crawler.signals.connect.call_args_list]
        self.assertEqual(len(signals_connected), 3)


class _FeedOptions:
    def __init__(self, output=None, overwrite_output=None, output_format=None):
        self.output = output
        self.overwrite_output = overwrite_output
        self.output_format = output_format


class TestCliFeedOptions(unittest.TestCase):
    """-o / -O / -t on `aiofox crawl` and `aiofox runspider`."""

    def update(self, opts, **settings):
        command = crawl_command.Command()
        command.settings = Settings(settings)
        command._update_feeds(opts, command.settings)
        return command.settings.getdict('FEEDS')

    def test_output_format_is_inferred(self):
        feeds = self.update(_FeedOptions(output=['items.jsonl', 'items.csv']))
        self.assertEqual(feeds, {
            'items.jsonl': {'format': 'jsonlines', 'overwrite': False},
            'items.csv': {'format': 'csv', 'overwrite': False},
        })

    def test_overwrite_output_and_t(self):
        feeds = self.update(_FeedOptions(overwrite_output=['items.out'], output_format='json'))
        self.assertEqual(feeds, {'items.out': {'format': 'jsonlines', 'overwrite': True}})

    def test_stdout_needs_a_format(self):
        with self.assertRaises(UsageError):
            self.update(_FeedOptions(output=['-']))
        feeds = self.update(_FeedOptions(output=['-'], output_format='csv'))
        self.assertEqual(feeds['-'], {'format': 'csv', 'overwrite': False})

    def test_merges_with_feeds_from_settings(self):
        feeds = self.update(_FeedOptions(output=['b.jsonl']),
                            FEEDS={'a.jsonl': {'format': 'jsonlines'}})
        self.assertEqual(set(feeds), {'a.jsonl', 'b.jsonl'})

    def test_rejected_combinations(self):
        with self.assertRaises(UsageError):
            self.update(_FeedOptions(output_format='csv'))  # -t without any output
        with self.assertRaises(UsageError):
            self.update(_FeedOptions(output=['x.out'], output_format='xml'))
        with self.assertRaises(UsageError):
            self.update(_FeedOptions(output=['same.jsonl'], overwrite_output=['same.jsonl']))
        with self.assertRaises(UsageError):
            self.update(_FeedOptions(output=['items.out']))  # unknown extension, no -t


class TestPipelineIntegration(unittest.IsolatedAsyncioTestCase):
    """The pipeline manager validates Items before they reach the pipelines."""

    async def test_invalid_item_never_reaches_the_pipeline(self):
        from aiofox.middleware.itempipeline import ItemPipelineManager

        manager = ItemPipelineManager(middlewares=[])
        with self.assertRaises(ItemValidationError):
            await manager.process_item(QuoteItem(), SimpleNamespace(name='s'))

    async def test_plain_dicts_are_not_validated(self):
        from aiofox.middleware.itempipeline import ItemPipelineManager

        seen = []

        class Pipe:
            async def process_item(self, item, spider):
                seen.append(item)
                return item

        manager = ItemPipelineManager(middlewares=[Pipe()])
        await manager.process_item({'anything': 1}, SimpleNamespace(name='s'))
        self.assertEqual(seen, [{'anything': 1}])


if __name__ == '__main__':
    unittest.main()
