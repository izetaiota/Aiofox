"""One shard of a crawl shared through Redis: run one node per shard, each given its number.

A crawl in shards keeps one queue per shard in Redis (``<QUEUE_KEY>:<shard>``),
and each node takes requests out of the queue of its own shard only. Every
request any node finds goes to the queue of its shard, found from the request
alone, so a page found by any node is fetched by exactly one. The duplicate
filter is shared as well (``RedisDupeFilter``).

With ``REDIS_URI`` pointing at a Redis of yours, start one node per shard, each
in a terminal of its own::

    SHARD_ID=0 REDIS_URI=redis://127.0.0.1:6379/0 aiofox runspider example/redis_shards/quotes_shard.py -L INFO
    SHARD_ID=1 REDIS_URI=redis://127.0.0.1:6379/0 aiofox runspider example/redis_shards/quotes_shard.py -L INFO
    SHARD_ID=2 REDIS_URI=redis://127.0.0.1:6379/0 aiofox runspider example/redis_shards/quotes_shard.py -L INFO

Every node starts from the same page, which goes into the queues once for
the whole crawl: a node that starts while another is alive leaves it to the
node that took it first. While they run, ``aiofox nodes`` shows what each
node is doing (``NODE_STATUS_ENABLED``)::

    aiofox nodes sharded_quotes -s REDIS_URI=redis://127.0.0.1:6379/0

The environment variables above are read here, for a spider that runs alone;
``-s SHARD_ID=1 -s REDIS_URI=...`` on the command line works the same, and the
command line wins over what a spider sets.

The nodes stop by themselves once no shard has work left. To keep them waiting
for what ``feeder.py`` brings later, start them with ``-s SPIDER_IDLE=True``.

``SHARD_BY`` is ``request`` here because the site is one host: by ``domain``
(the default) a whole host is always the same node's, which is what keeps a
site's concurrency and delay in one place.
"""
import os

from aiofox.item import Field, Item
from aiofox.spider import Spider

REDIS_URI = os.environ.get('REDIS_URI', 'redis://127.0.0.1:6379/0')


class QuoteItem(Item):
    text = Field(py_type=str, required=True)
    author = Field(py_type=str, required=True)
    tags = Field(py_type=list, default=list)


class AuthorItem(Item):
    name = Field(py_type=str, required=True)
    born = Field(py_type=str)
    about = Field(py_type=str)


class QuotesShardSpider(Spider):
    name = 'sharded_quotes'
    start_urls = ['https://quotes.toscrape.com/page/1/']
    custom_settings = {
        'SCHEDULER': 'aiofox.core.scheduler.redis.ShardedRedisScheduler',
        'SHARD_COUNT': int(os.environ.get('SHARD_COUNT', 3)),
        # each node is given its own shard: the scheduler says so when it is missing
        'SHARD_ID': int(os.environ.get('SHARD_ID', -1)),
        'SHARD_BY': 'request',
        'REDIS_URI': REDIS_URI,
        'QUEUE_KEY': '%(spider)s:requests',
        # one duplicate filter for every node: a page found twice is fetched once
        'DUPEFILTER_CLASS': 'aiofox.dupefilters.RedisDupeFilter',
        'DUPEFILTER_KEY': '%(spider)s:dupefilter',
        # pages asked for are forgotten after an hour, so that the demo can be run again
        'DUPEFILTER_TIMEOUT': 3600,
        # each node says how it is doing in Redis: `aiofox nodes` shows it
        'NODE_STATUS_ENABLED': True,
        # stop when no shard has work left; True keeps a node waiting for more
        'SPIDER_IDLE': False,
    }

    async def parse(self, response):
        """A page of quotes."""
        for quote in response.css('div.quote'):
            yield QuoteItem(
                text=quote.css('span.text::text').get(),
                author=quote.css('small.author::text').get(),
                tags=quote.css('a.tag::text').getall(),
            )
            # scheduled through the shard queues: another node's shard may be the one to fetch it
            yield response.follow(quote.css('small.author + a::attr(href)').get(), callback=self.parse_author)
        next_page = response.css('li.next a::attr(href)').get()
        if next_page is not None:
            yield response.follow(next_page, self.parse)

    async def parse_author(self, response):
        yield AuthorItem(
            name=response.css('h3.author-title::text').get().strip(),
            born=response.css('span.author-born-date::text').get(),
            about=response.xpath('normalize-space(//div[@class="author-description"])').get(),
        )


if __name__ == '__main__':
    QuotesShardSpider().start()
