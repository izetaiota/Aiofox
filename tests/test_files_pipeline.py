"""Unit tests for the files and images pipelines, with a fake downloader.

``download_func`` stands in for ``engine.download`` and answers from a table,
so no engine, network or spider is needed."""
import asyncio
import hashlib
import io
import os
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from aiofox.exceptions import NotConfigured
from aiofox.http import Request, TextResponse
from aiofox.item import Field, Item
from aiofox.libs.pipelines import FilesPipeline, FileException, ImageException, ImagesPipeline
from aiofox.settings import Settings

try:
    from PIL import Image
except ImportError:  # pragma: no cover - the extra is optional
    Image = None

SPIDER = SimpleNamespace(name='media')
PDF = b'%PDF-1.4 the content of a small file'
NOT_AN_IMAGE = b'<html><body>this is not an image</body></html>'
WEBP = b'RIFF\x24\x00\x00\x00WEBPVP8 ' + bytes(24)


def sha1(data):
    return hashlib.sha1(data).hexdigest()


def response(url, body, content_type=None, status=200):
    headers = {b'Content-Type': [content_type.encode()]} if content_type else {}
    return TextResponse(url, status=status, headers=headers, body=body)


def png_image(width, height, mode='RGB'):
    """A real PNG of *width* x *height* pixels."""
    image = Image.new(mode, (width, height), (200, 30, 30, 120) if mode == 'RGBA' else (200, 30, 30))
    data = io.BytesIO()
    image.save(data, 'PNG')
    return data.getvalue()


class FakeDownloader:
    """Answers each URL with the response (or the exception) it was given."""

    def __init__(self, responses, delay=0):
        self.responses = responses
        self.delay = delay
        self.calls = []
        self.in_flight = 0
        self.max_in_flight = 0

    async def __call__(self, request, spider):
        self.calls.append(request.url)
        self.in_flight += 1
        self.max_in_flight = max(self.max_in_flight, self.in_flight)
        try:
            await asyncio.sleep(self.delay)
            result = self.responses[request.url]
            if isinstance(result, Exception):
                raise result
            return result
        finally:
            self.in_flight -= 1


class Stats:
    def __init__(self):
        self.values = {}

    def inc_value(self, key, count=1, start=0, spider=None):
        self.values[key] = self.values.get(key, start) + count

    def get_value(self, key, default=None, spider=None):
        return self.values.get(key, default)


class FileItem(Item):
    name = Field(py_type=str)
    file_urls = Field(py_type=list, default=list)
    files = Field(py_type=list, default=list)


class ImageItem(Item):
    name = Field(py_type=str)
    image_urls = Field(py_type=list, default=list)
    images = Field(py_type=list, default=list)


class UrlOnlyItem(Item):
    name = Field(py_type=str)
    file_urls = Field(py_type=list, default=list)


class _PipelineCase(unittest.IsolatedAsyncioTestCase):

    def make(self, pipeline_cls=FilesPipeline, responses=None, delay=0, **settings):
        """A pipeline over a temporary store, downloading through a fake engine."""
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        store_setting = pipeline_cls.store_setting
        settings = {store_setting: self.tmp.name, 'CONCURRENT_MEDIA_REQUESTS': 2, **settings}
        self.stats = Stats()
        self.downloads = FakeDownloader(responses or {}, delay)
        self.crawler = SimpleNamespace(settings=Settings(settings), stats=self.stats,
                                       engine=SimpleNamespace(download=self.downloads))
        self.pipeline = pipeline_cls.from_crawler(self.crawler)
        return self.pipeline

    def content_of(self, record):
        with open(os.path.join(self.tmp.name, record['path']), 'rb') as f:
            return f.read()

    def files_in_store(self):
        return sorted(str(path.relative_to(self.tmp.name)).replace(os.sep, '/')
                      for path in Path(self.tmp.name).rglob('*') if path.is_file())


class TestFilesPipeline(_PipelineCase):

    async def test_each_file_is_stored_under_a_hash_of_its_content(self):
        url = 'http://example.com/a.pdf'
        self.make(responses={url: response(url, PDF, 'application/pdf')})
        item = await self.pipeline.process_item(FileItem(name='a', file_urls=[url]), SPIDER)

        checksum = sha1(PDF)
        self.assertEqual(item['files'], [{'url': url, 'path': f'{checksum[:2]}/{checksum[2:4:]}/{checksum}.pdf',
                                          'checksum': checksum, 'status': 'downloaded'}])
        self.assertEqual(self.content_of(item['files'][0]), PDF)
        self.assertEqual(self.downloads.calls, [url])
        self.assertEqual(item['name'], 'a')  # the rest of the item is untouched

    async def test_the_extension_follows_the_url_when_the_type_says_nothing(self):
        binary = 'http://example.com/download/file.bin'
        plain = 'http://example.com/no-extension'
        typed = 'http://example.com/looks-like-an-image'
        self.make(responses={
            binary: response(binary, b'\x00\x01', 'application/octet-stream'),
            plain: response(plain, b'\x00\x02'),
            typed: response(typed, b'<html/>', 'text/html; charset=utf-8'),
        })
        item = await self.pipeline.process_item(
            FileItem(file_urls=[binary, plain, typed]), SPIDER)
        paths = [record['path'] for record in item['files']]
        self.assertTrue(paths[0].endswith(sha1(b'\x00\x01') + '.bin'), paths[0])
        self.assertTrue(paths[1].endswith(sha1(b'\x00\x02')), paths[1])
        self.assertTrue(paths[2].endswith('.html'), paths[2])  # the type wins over the URL

    async def test_a_url_listed_twice_in_one_item_is_downloaded_once(self):
        url = 'http://example.com/a.pdf'
        self.make(responses={url: response(url, PDF, 'application/pdf')})
        item = await self.pipeline.process_item(FileItem(file_urls=[url, url]), SPIDER)
        self.assertEqual(len(item['files']), 1)
        self.assertEqual(self.downloads.calls, [url])
        self.assertEqual(self.stats.get_value('file_dupe_count'), 1)
        self.assertEqual(self.stats.get_value('file_count'), 1)

    async def test_a_url_downloaded_for_one_item_is_not_downloaded_again(self):
        url = 'http://example.com/a.pdf'
        self.make(responses={url: response(url, PDF, 'application/pdf')})
        first = await self.pipeline.process_item(FileItem(name='first', file_urls=[url]), SPIDER)
        second = await self.pipeline.process_item(FileItem(name='second', file_urls=[url]), SPIDER)

        self.assertEqual(self.downloads.calls, [url])
        self.assertEqual(first['files'][0]['status'], 'downloaded')
        self.assertEqual(second['files'][0]['status'], 'uptodate')
        self.assertEqual(first['files'][0]['path'], second['files'][0]['path'])
        # each item has its own record
        self.assertIsNot(first['files'][0], second['files'][0])
        self.assertEqual(self.stats.get_value('file_downloaded_count'), 1)
        self.assertEqual(self.stats.get_value('file_uptodate_count'), 1)

    async def test_items_asking_at_the_same_time_share_one_download(self):
        url = 'http://example.com/a.pdf'
        self.make(responses={url: response(url, PDF, 'application/pdf')}, delay=0.05)
        first, second, third = await asyncio.gather(*(
            self.pipeline.process_item(FileItem(file_urls=[url]), SPIDER) for _ in range(3)))
        self.assertEqual(self.downloads.calls, [url])
        self.assertEqual([item['files'][0]['status'] for item in (first, second, third)],
                         ['downloaded'] * 3)

    async def test_giving_up_on_an_item_does_not_cancel_the_download_of_another(self):
        url = 'http://example.com/slow.pdf'
        self.make(responses={url: response(url, PDF, 'application/pdf')}, delay=0.2)
        impatient = asyncio.create_task(self.pipeline.process_item(FileItem(file_urls=[url]), SPIDER))
        patient = asyncio.create_task(self.pipeline.process_item(FileItem(file_urls=[url]), SPIDER))
        await asyncio.sleep(0.05)
        impatient.cancel()
        with self.assertRaises(asyncio.CancelledError):
            await impatient

        item = await asyncio.wait_for(patient, 5)
        self.assertEqual(item['files'][0]['status'], 'downloaded')

    async def test_the_same_content_at_two_urls_is_stored_once(self):
        here, there = 'http://example.com/here.pdf', 'http://mirror.example.com/there.pdf'
        self.make(responses={here: response(here, PDF, 'application/pdf'),
                             there: response(there, PDF, 'application/pdf')})
        item = await self.pipeline.process_item(FileItem(file_urls=[here, there]), SPIDER)
        here_record, there_record = item['files']
        self.assertEqual(here_record['status'], 'downloaded')
        self.assertEqual(there_record['status'], 'uptodate')
        self.assertEqual(here_record['path'], there_record['path'])
        self.assertEqual(len(self.files_in_store()), 1)

    async def test_a_failed_download_is_reported_and_the_item_goes_on(self):
        good, bad = 'http://example.com/good.pdf', 'http://example.com/missing.pdf'
        self.make(responses={good: response(good, PDF, 'application/pdf'),
                             bad: response(bad, b'not found', status=404)})
        item = await self.pipeline.process_item(FileItem(file_urls=[bad, good]), SPIDER)

        self.assertEqual([record['url'] for record in item['files']], [good])
        self.assertEqual(self.stats.get_value('file_error_count'), 1)
        self.assertEqual(self.stats.get_value('file_count'), 2)  # one record, one failure
        self.assertEqual(len(self.files_in_store()), 1)

    async def test_failures_reach_item_completed_with_the_successes(self):
        good, bad, broken = ('http://example.com/good.pdf', 'http://example.com/missing.pdf',
                             'http://example.com/down.pdf')
        seen = []

        class Recording(FilesPipeline):
            def item_completed(self, results, item, spider):
                seen.extend(results)
                return item

        self.make(pipeline_cls=Recording, responses={
            good: response(good, PDF, 'application/pdf'),
            bad: response(bad, b'not found', status=404),
            broken: ConnectionError('refused'),
        })
        await self.pipeline.process_item(FileItem(file_urls=[bad, good, broken]), SPIDER)

        (refused, ok_bad), (record, ok_good), (error, ok_broken) = seen
        self.assertEqual((ok_bad, ok_good, ok_broken), (False, True, False))
        self.assertIsInstance(refused, FileException)
        self.assertIn('404', str(refused))
        self.assertEqual(record['url'], good)
        self.assertIsInstance(error, ConnectionError)

    async def test_nothing_is_stored_for_an_error_status(self):
        for status in (301, 403, 500):
            with self.subTest(status=status):
                url = f'http://example.com/{status}'
                self.make(responses={url: response(url, PDF, 'application/pdf', status)})
                item = await self.pipeline.process_item(FileItem(file_urls=[url]), SPIDER)
                self.assertEqual(item['files'], [])
                self.assertEqual(self.files_in_store(), [])

    async def test_an_item_whose_field_is_not_declared_is_reported(self):
        url = 'http://example.com/a.pdf'
        self.make(responses={url: response(url, PDF, 'application/pdf')})
        with self.assertRaises(KeyError) as caught:
            await self.pipeline.process_item(UrlOnlyItem(file_urls=[url]), SPIDER)
        self.assertIn('files = Field(py_type=list)', str(caught.exception))

        # a plain dict needs no declaration
        item = await self.pipeline.process_item({'file_urls': [url]}, SPIDER)
        self.assertEqual(item['files'][0]['url'], url)

    async def test_items_without_files_are_left_alone(self):
        self.make()
        item = UrlOnlyItem(name='no files')
        self.assertIs(await self.pipeline.process_item(item, SPIDER), item)
        self.assertEqual(dict(item), {'name': 'no files', 'file_urls': []})
        self.assertEqual(self.stats.values, {})

    async def test_downloads_in_flight_are_limited(self):
        responses = {}
        urls = [f'http://example.com/{n}.pdf' for n in range(6)]
        for url in urls:
            responses[url] = response(url, url.encode(), 'application/pdf')
        self.make(responses=responses, delay=0.05)
        await asyncio.gather(*(self.pipeline.process_item(FileItem(file_urls=[url]), SPIDER)
                               for url in urls))
        self.assertEqual(self.downloads.max_in_flight, 2)  # CONCURRENT_MEDIA_REQUESTS

    async def test_a_file_that_lost_its_content_on_disk_is_downloaded_again(self):
        url = 'http://example.com/a.pdf'
        self.make(responses={url: response(url, PDF, 'application/pdf')})
        (record,) = (await self.pipeline.process_item(FileItem(file_urls=[url]), SPIDER))['files']
        os.remove(os.path.join(self.tmp.name, record['path']))
        (again,) = (await self.pipeline.process_item(FileItem(file_urls=[url]), SPIDER))['files']
        self.assertEqual(again['status'], 'downloaded')
        self.assertEqual(self.downloads.calls, [url, url])

    async def test_the_hooks_decide_what_and_where(self):
        url = 'http://example.com/a.pdf'

        class Custom(FilesPipeline):
            def get_media_requests(self, item, spider):
                return [Request(item['file_urls'][0], headers={'Referer': 'http://example.com/'})]

            def file_path(self, request, response=None, item=None):
                return f'{item["name"]}/{sha1(response.body)}'

            def media_downloaded(self, result, request, response, item=None):
                result['size'] = len(response.body)
                return result

        self.make(pipeline_cls=Custom, responses={url: response(url, PDF, 'application/pdf')})
        item = await self.pipeline.process_item(FileItem(name='docs', file_urls=[url]), SPIDER)
        self.assertEqual(item['files'][0]['path'], f'docs/{sha1(PDF)}')
        self.assertEqual(item['files'][0]['size'], len(PDF))
        self.assertEqual(self.downloads.calls, [url])

    async def test_the_urls_and_result_fields_follow_the_settings(self):
        url = 'http://example.com/a.pdf'
        self.make(responses={url: response(url, PDF, 'application/pdf')},
                  FILES_URLS_FIELD='attachments', FILES_RESULT_FIELD='stored')
        item = await self.pipeline.process_item({'attachments': [url], 'stored': []}, SPIDER)
        self.assertEqual(item['stored'][0]['url'], url)
        self.assertNotIn('files', item)

    async def test_close_spider_cancels_the_downloads_in_flight(self):
        url = 'http://example.com/slow.pdf'
        self.make(responses={url: response(url, PDF, 'application/pdf')}, delay=30)
        waiting = asyncio.create_task(self.pipeline.process_item(FileItem(file_urls=[url]), SPIDER))
        await asyncio.sleep(0.05)
        await self.pipeline.close_spider(SPIDER)
        with self.assertRaises(asyncio.CancelledError):
            await asyncio.wait_for(waiting, 5)


class TestPipelineConstruction(_PipelineCase):

    def test_a_store_is_required(self):
        crawler = SimpleNamespace(settings=Settings(), stats=Stats())
        with self.assertRaises(NotConfigured) as caught:
            FilesPipeline.from_crawler(crawler)
        self.assertIn('FILES_STORE', str(caught.exception))
        with self.assertRaises(NotConfigured) as caught:
            ImagesPipeline.from_crawler(crawler)
        self.assertIn('IMAGES_STORE', str(caught.exception))

    async def test_the_engine_is_reached_when_no_download_function_is_given(self):
        # the engine does not exist while the pipelines are built: it is looked up when needed
        url = 'http://example.com/a.pdf'
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        downloads = FakeDownloader({url: response(url, PDF, 'application/pdf')})
        crawler = SimpleNamespace(settings=Settings({'FILES_STORE': self.tmp.name}),
                                  engine=SimpleNamespace(download=downloads))
        pipeline = FilesPipeline.from_crawler(crawler)
        self.assertIsNone(pipeline.download_func)
        item = await pipeline.process_item(FileItem(file_urls=[url]), SPIDER)
        self.assertEqual(downloads.calls, [url])
        self.assertEqual(item['files'][0]['status'], 'downloaded')
        self.assertEqual(repr(pipeline), f'<FilesPipeline: {self.tmp.name}>')

    def test_without_a_crawler_the_defaults_apply(self):
        pipeline = FilesPipeline('files')
        self.assertEqual((pipeline.urls_field, pipeline.result_field, pipeline.store),
                         ('file_urls', 'files', Path('files')))


@unittest.skipUnless(Image is not None, 'Pillow is not installed (pip install aiofox[images])')
class TestImagesPipeline(_PipelineCase):

    def setUp(self):
        self.small = png_image(400, 300, 'RGBA')
        self.tiny = png_image(10, 10)
        self.large = png_image(1200, 900)

    async def test_only_what_is_an_image_is_kept(self):
        photo, page = 'http://example.com/photo.png', 'http://example.com/page.png'
        self.make(pipeline_cls=ImagesPipeline, responses={
            photo: response(photo, self.small, 'image/png'),
            page: response(page, NOT_AN_IMAGE, 'image/png'),
        })
        item = await self.pipeline.process_item(ImageItem(image_urls=[page, photo]), SPIDER)

        (record,) = item['images']
        self.assertEqual(record['url'], photo)
        self.assertTrue(record['path'].endswith(f'{sha1(self.small)}.png'))
        self.assertNotIn('thumbnails', record)
        self.assertEqual(self.stats.get_value('image_error_count'), 1)
        self.assertEqual(self.files_in_store(), [record['path']])  # nothing else was written

    async def test_the_magic_numbers_decide(self):
        responses = {}
        urls = {}
        for name, content, ok in (('a', b'\xff\xd8\xff\xe0' + bytes(30), True),
                                  ('b', b'GIF89a' + bytes(30), True),
                                  ('c', b'BM' + bytes(30), True),
                                  ('d', WEBP, True),
                                  ('e', b'\x89PNG\r\n' + bytes(30), False),   # a truncated magic
                                  ('f', b'%PDF-1.7' + bytes(30), False)):
            url = f'http://example.com/{name}'
            responses[url] = response(url, content, 'application/octet-stream')
            urls[name] = url
        self.make(pipeline_cls=ImagesPipeline, responses=responses)
        item = await self.pipeline.process_item(ImageItem(image_urls=list(urls.values())), SPIDER)
        kept = {record['url'] for record in item['images']}
        self.assertEqual(kept, {urls[name] for name in 'abcd'})
        self.assertEqual(self.stats.get_value('image_error_count'), 2)

    async def test_an_image_without_a_type_and_extension_is_stored_as_jpg(self):
        url = 'http://example.com/photo'
        self.make(pipeline_cls=ImagesPipeline, responses={url: response(url, self.large)})
        (record,) = (await self.pipeline.process_item(ImageItem(image_urls=[url]), SPIDER))['images']
        self.assertTrue(record['path'].endswith(f'{sha1(self.large)}.jpg'))

    async def test_small_images_are_refused_and_thumbnails_written(self):
        big, small = 'http://example.com/big.png', 'http://example.com/small.png'
        self.make(pipeline_cls=ImagesPipeline, responses={
            big: response(big, self.small, 'image/png'),      # 400x300, with transparency
            small: response(small, self.tiny, 'image/png'),   # 10x10
        }, IMAGES_THUMBS={'small': (50, 50), 'wide': (200, 10)}, IMAGES_MIN_WIDTH=100)
        item = await self.pipeline.process_item(ImageItem(image_urls=[small, big]), SPIDER)

        (record,) = item['images']
        self.assertEqual(record['url'], big)
        checksum = sha1(self.small)
        self.assertEqual(record['thumbnails'], {
            'small': f'thumbs/small/{checksum[:2]}/{checksum[2:4:]}/{checksum}.jpg',
            'wide': f'thumbs/wide/{checksum[:2]}/{checksum[2:4:]}/{checksum}.jpg',
        })
        for name, size in (('small', (50, 38)), ('wide', (13, 10))):
            with Image.open(os.path.join(self.tmp.name, record['thumbnails'][name])) as thumb:
                self.assertEqual(thumb.size, size, name)  # never enlarged
                self.assertEqual(thumb.mode, 'RGB')
        self.assertEqual(sorted(self.files_in_store()),
                         sorted([record['path'], *record['thumbnails'].values()]))
        self.assertEqual(self.stats.get_value('image_error_count'), 1)
        self.assertEqual(self.stats.get_value('image_count'), 2)

    async def test_a_file_pillow_cannot_read_is_refused(self):
        url = 'http://example.com/broken.png'
        content = b'\x89PNG\r\n\x1a\n' + bytes(50)
        self.make(pipeline_cls=ImagesPipeline, responses={url: response(url, content)},
                  IMAGES_MIN_WIDTH=10)
        item = await self.pipeline.process_item(ImageItem(image_urls=[url]), SPIDER)
        self.assertEqual(item['images'], [])
        self.assertEqual(self.stats.get_value('image_error_count'), 1)

    async def test_without_pillow_only_the_magic_numbers_are_checked(self):
        url = 'http://example.com/tiny.png'
        self.make(pipeline_cls=ImagesPipeline, responses={url: response(url, self.tiny)},
                  IMAGES_THUMBS={'small': (50, 50)}, IMAGES_MIN_WIDTH=100)
        with patch('aiofox.libs.pipelines.images.Image', None):
            item = await self.pipeline.process_item(ImageItem(image_urls=[url]), SPIDER)
        (record,) = item['images']
        self.assertEqual(record['status'], 'downloaded')  # not filtered, no thumbnail
        self.assertNotIn('thumbnails', record)
        self.assertEqual(self.files_in_store(), [record['path']])


if __name__ == '__main__':
    unittest.main()
