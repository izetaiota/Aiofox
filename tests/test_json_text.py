"""The ``json`` module of a process that started a crawl, and the JSON text a crawl writes.

``CrawlerProcess.start()`` used to replace ``json.loads`` and ``json.dumps`` with ujson's, for the
rest of the process: ``json.load()`` and a ``json.loads(s, object_hook=...)`` then raised
``TypeError``, and a text that was not JSON raised ``ujson.JSONDecodeError``, which ``except
json.JSONDecodeError`` does not catch.

The text that leaves a crawl as it is written (an exported line, the body of a request, the
payload a fingerprint is made of) is compact: that is what the crawls started from the command
line always wrote, and what is fixed here now that nothing replaces ``json`` any more.
"""
import asyncio
import hashlib
import io
import json
import unittest
from unittest.mock import patch

from aiofox import call_grace_instance
from aiofox.dupefilters import request_fingerprint
from aiofox.exporters import CsvItemExporter, JsonLinesItemExporter
from aiofox.http.request.form import FormRequest
from aiofox.http.request.json import JsonRequest
from aiofox.http.response.text import TextResponse
from aiofox.queue.compat import JsonCompat
from aiofox.settings import Settings
from aiofox.spider import Spider
from aiofox.utils.tools import dumps_compact

from test_crawl_e2e import _CrawlCase

AIOHTTP = 'aiofox.core.downloader.handlers.aiohttp.AioHttpDownloadHandler'


def fingerprint_of(method, url, payload=b''):
    """The fingerprint as ``request_fingerprint`` describes it: the method, the URL, the payload."""
    return hashlib.sha1(method.encode() + b'\x00' + url.encode() + b'\x00' + payload).hexdigest()


class TestTheJsonModule(unittest.TestCase):

    def test_start_leaves_the_json_module_alone(self):
        # the way the run commands start their crawls (there is none to run here); the signal
        # handlers of the process the tests run in are left alone
        with patch('aiofox.crawler.install_shutdown_handlers'):
            process = call_grace_instance('crawler_process', Settings({'LOG_LEVEL': 'CRITICAL'}))
        process.start()
        self.assertEqual(json.__name__, 'json')
        self.assertEqual(json.dumps({'a': 1, 'b': 2}), '{"a": 1, "b": 2}')
        self.assertEqual(json.load(io.StringIO('{"a": 1}')), {'a': 1})
        self.assertEqual(json.loads('{"a": 1}', object_hook=dict), {'a': 1})
        # a page that is not JSON raises the error every ``except`` clause names
        with self.assertRaises(json.JSONDecodeError):
            json.loads('{')
        with self.assertRaises(json.JSONDecodeError):
            asyncio.run(TextResponse('http://example.com/', body=b'<html>').json)


class TestTheTextACrawlWrites(unittest.TestCase):

    def test_a_json_lines_file_is_compact_and_keeps_slashes_and_other_letters(self):
        out = io.BytesIO()
        JsonLinesItemExporter(out).export_item({'url': 'https://example.com/a/b', 'title': '中文', 'tags': ['x', 'y']})
        self.assertEqual(out.getvalue(), b'{"url":"https://example.com/a/b","title":"\xe4\xb8\xad\xe6\x96\x87","tags":["x","y"]}\n')

    def test_a_json_lines_file_laid_out_with_an_indent(self):
        out = io.BytesIO()
        JsonLinesItemExporter(out, indent=2).export_item({'a': 1, 'b': [2, 3]})
        self.assertEqual(out.getvalue(), b'{\n  "a": 1,\n  "b": [\n    2,\n    3\n  ]\n}\n')

    def test_a_list_in_a_csv_cell(self):
        out = io.BytesIO()
        exporter = CsvItemExporter(out)
        exporter.export_item({'name': 'a', 'tags': [1, 2]})
        exporter.finish_exporting()
        # quoted as any cell with a comma in it
        self.assertEqual(out.getvalue(), b'name,tags\na,"[1,2]"\n')

    def test_a_fingerprint_is_made_of_compact_json(self):
        # the keys in order and nothing between the parts: what is hashed is fixed here
        request = JsonRequest('http://example.com/p?a=1', jsondata={'b': [1, 2], 'a': 'http://example.com/x'})
        self.assertEqual(request_fingerprint(request),
                         fingerprint_of('POST', 'http://example.com/p?a=1', b'{"a":"http://example.com/x","b":[1,2]}'))
        form = FormRequest('http://example.com/p', formdata={'b': '2', 'a': '1'})
        self.assertEqual(request_fingerprint(form), fingerprint_of('POST', 'http://example.com/p', b'{"a":"1","b":"2"}'))

    def test_a_body_kept_as_text_in_the_json_queue(self):
        request = {'url': 'http://example.com/', 'method': 'POST', 'body': {'a': 1, 'b': [2]}, 'headers': {}}
        kept = json.loads(JsonCompat.dumps(request))
        self.assertEqual(kept['body'], '{"a":1,"b":[2]}')

    def test_dumps_compact_takes_what_its_caller_asks_for(self):
        self.assertEqual(dumps_compact({'a': 1, 'b': [1, 2]}), '{"a":1,"b":[1,2]}')
        self.assertEqual(dumps_compact({'a': 1}, separators=(', ', ': ')), '{"a": 1}')
        self.assertEqual(dumps_compact({'a': 1}, indent=2), '{\n  "a": 1\n}')
        self.assertEqual(dumps_compact({'a': '中文'}, ensure_ascii=False), '{"a":"中文"}')


class _JsonPostSpider(Spider):
    """POSTs one JSON body; the test looks at what the server received."""

    name = 'json_post'
    custom_settings = {'SPIDER_IDLE': False}

    async def start_requests(self):
        yield JsonRequest(f'{self.start_urls[0]}/ok', jsondata={'a': 1, 'u': 'http://example.com/x'})

    async def parse(self, response):
        yield


class TestJsonBodiesEndToEnd(_CrawlCase):

    async def test_the_aiohttp_handler_sends_a_compact_body(self):
        self.server.bodies.clear()
        await self.crawl(_JsonPostSpider, [self.base], DOWNLOAD_HANDLER=AIOHTTP, RETRY_ENABLED=False)
        self.assertEqual(self.server.bodies, [b'{"a":1,"u":"http://example.com/x"}'])
