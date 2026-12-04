"""One worker on a queue shared through Redis: run it in as many processes as you like.

Every worker takes requests out of the same Redis queue and scrapes them as
any spider does. Which worker takes which request is decided by Redis: a
request is handed out once, and a worker that dies leaves its requests behind
for the others to take back. The duplicate filter is shared as well
(``RedisDupeFilter``): the author of a quote is on many pages, and the page
that describes that author is asked for once, by whichever worker got there
first.

``feeder.py`` puts the first requests into the queue. With ``REDIS_URI``
pointing at a Redis of yours, start two or three workers, each in a terminal
of its own::

    REDIS_URI=redis://127.0.0.1:6379/0 aiofox runspider example/redis_workers/quotes_worker.py -L INFO

then feed them::

    REDIS_URI=redis://127.0.0.1:6379/0 python example/redis_workers/feeder.py

The workers stop by themselves once the queue is empty and nothing is in
flight anywhere. Leave ``SPIDER_IDLE`` out to keep them waiting for whatever
the feeder brings later.
"""
import os

from aiofox.item import Field, Item
from aiofox.spider import Spider

REDIS_URI = os.environ.get('REDIS_URI', 'redis://127.0.0.1:6379/0')


class QuoteItem(Item):
    text = Field(py_type=str, required=True)
    author = Field(py_type=str, required=True)
    tags = Field(py_type=list, default=list)
    page = Field(py_type=int)


class AuthorItem(Item):
    name = Field(py_type=str, required=True)
    born = Field(py_type=str)
    about = Field(py_type=str)


class QuotesWorkerSpider(Spider):
    name = 'quotes'
    # nothing starts from here: the requests come from the feeder, through the queue
    start_urls = []
    custom_settings = {
        'SCHEDULER': 'aiofox.core.scheduler.redis.RedisScheduler',
        'REDIS_URI': REDIS_URI,
        'QUEUE_KEY': '%(spider)s:requests',
        # one duplicate filter for every worker
        'DUPEFILTER_CLASS': 'aiofox.dupefilters.RedisDupeFilter',
        'DUPEFILTER_KEY': '%(spider)s:dupefilter',
        # pages asked for are forgotten after an hour, so that the demo can be run again
        'DUPEFILTER_TIMEOUT': 3600,
        # stop when the queue is empty; True keeps a worker waiting for more
        'SPIDER_IDLE': False,
    }

    async def parse(self, response):
        """A page of quotes, as the feeder asked for it."""
        for quote in response.css('div.quote'):
            yield QuoteItem(
                text=quote.css('span.text::text').get(),
                author=quote.css('small.author::text').get(),
                tags=quote.css('a.tag::text').getall(),
                page=response.meta.get('page'),
            )
            # scheduled through the shared queue: another worker may be the one to fetch it
            yield response.follow(quote.css('small.author + a::attr(href)').get(), callback=self.parse_author)

    async def parse_author(self, response):
        yield AuthorItem(
            name=response.css('h3.author-title::text').get().strip(),
            born=response.css('span.author-born-date::text').get(),
            about=response.xpath('normalize-space(//div[@class="author-description"])').get(),
        )


if __name__ == '__main__':
    QuotesWorkerSpider().start()
