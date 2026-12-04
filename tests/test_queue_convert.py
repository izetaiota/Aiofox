"""Requests keep what they carry when they go through a scheduler queue."""
import unittest

from aiofox import call_grace_instance
from aiofox.http import FormRequest, JsonRequest, Request
from aiofox.queue.compat import COMPAT_TYPE
from aiofox.queue.convert import request_from_dict, request_to_dict
from aiofox.spider import Spider
from aiofox.utils.tools import to_bytes


class _Spider(Spider):
    name = 'convert'

    def parse(self, response):
        return response

    def errback(self, failure):
        return failure


SPIDER = call_grace_instance(_Spider, name='convert', start_urls=[])


def roundtrip(request, serializer='pickle'):
    """*request* as the queue hands it back to the engine."""
    compat = COMPAT_TYPE[serializer]
    return request_from_dict(compat.loads(compat.dumps(request_to_dict(request, SPIDER))), SPIDER)


class TestRequestRoundTrip(unittest.TestCase):

    def test_a_post_body_survives(self):
        # used to be dropped: every request but the Form and JSON ones came back
        # without it (a JSON queue keeps a bytes body as text, sent the same way)
        request = Request('http://example.com/submit', method='POST', body=b'a=1&b=2', callback=SPIDER.parse)
        for serializer in ('pickle', 'json'):
            with self.subTest(serializer=serializer):
                restored = roundtrip(request, serializer)
                self.assertEqual(restored.method, 'POST')
                self.assertEqual(to_bytes(restored.body), b'a=1&b=2')
                self.assertEqual(restored.url, 'http://example.com/submit')

    def test_what_a_request_carries(self):
        request = Request('http://example.com/page?x=1', callback=SPIDER.parse, errback=SPIDER.errback,
                          headers={'X-A': '1'}, cookies={'sid': 'abc'}, meta={'page': 2},
                          priority=7, dont_filter=True, flags=['flag'], cb_kwargs={'row': 3})
        for serializer in ('pickle', 'json'):
            with self.subTest(serializer=serializer):
                restored = roundtrip(request, serializer)
                self.assertEqual(restored.url, request.url)
                self.assertEqual(restored.callback, SPIDER.parse)
                self.assertEqual(restored.errback, SPIDER.errback)
                self.assertEqual(restored.meta, {'page': 2})
                self.assertEqual(restored.cookies, {'sid': 'abc'})
                self.assertEqual(restored.cb_kwargs, {'row': 3})
                for attribute in ('priority', 'dont_filter', 'flags'):
                    self.assertEqual(getattr(restored, attribute), getattr(request, attribute), attribute)
                self.assertEqual(restored.headers.getlist('X-A'), [b'1'])

    def test_form_and_json_requests(self):
        form = call_grace_instance(FormRequest, url='http://example.com/form',
                                   formdata={'user': 'aiofox'}, callback=SPIDER.parse)
        for serializer in ('pickle', 'json'):
            with self.subTest(serializer=serializer):
                self.assertEqual(roundtrip(form, serializer).body, {'user': 'aiofox'})
        payload = {'page': [1, 2], 'size': 10}
        request = call_grace_instance(JsonRequest, url='http://example.com/api', jsondata=payload,
                                      callback=SPIDER.parse)
        for serializer in ('pickle', 'json'):
            with self.subTest(serializer=serializer):
                self.assertEqual(roundtrip(request, serializer).json, payload)


if __name__ == '__main__':
    unittest.main()
