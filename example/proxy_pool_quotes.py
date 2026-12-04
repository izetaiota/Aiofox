"""Every request goes out through a proxy of a pool; a page the site refuses gets another one.

The pool is the built-in ``ProxyPoolMiddleware``: it hands a proxy of
``PROXY_LIST`` to every request and swaps it at once when the connection
fails through it. ``BanDetectionMiddleware`` sits on top of it here: a page
that shows the site refused the request (a 403, a 429) puts the proxy it came
through aside and is asked for again through another one.

Put your own proxies in ``PROXY_LIST``, two at the least so that a refused
one can be swapped. They are written ``host:port`` (an HTTP proxy, as
``PROXY_SCHEME`` says), ``user:pass@host:port``, or with their scheme in full
(``socks5://host:port``). Run it with an export target (or without ``-o`` to
only see the items in the log)::

    aiofox runspider example/proxy_pool_quotes.py -o proxy_quotes.jsonl -L INFO

The proxies can be given on the command line instead, as a comma-separated
list::

    aiofox runspider example/proxy_pool_quotes.py -s PROXY_LIST=127.0.0.1:7890,127.0.0.1:7891

Logs and stats name a proxy ``host:port``: the user name and the password in
its address are never shown.
"""
from aiofox.item import Field, Item
from aiofox.spider import Spider


class QuoteItem(Item):
    text = Field(py_type=str, required=True)
    author = Field(py_type=str, required=True)
    tags = Field(py_type=list, default=list)
    # the proxy the page came through, as "host:port"
    via = Field(py_type=str, required=True)


class ProxyPoolQuotesSpider(Spider):
    name = 'proxy_pool_quotes'
    start_urls = ['https://quotes.toscrape.com/']
    custom_settings = {
        'PROXY_POOL_ENABLED': True,
        'PROXY_LIST': ['127.0.0.1:7890', '127.0.0.1:7891'],
        'BAN_DETECTION_ENABLED': True,
        # the site refused the page: leave its proxy aside for PROXY_BAN_TIME
        # seconds, and ask for the page again through another one
        'BAN_ACTION': 'proxy',
    }

    async def parse(self, response):
        if response.ban_reason:
            # asked for again as many times as BAN_MAX_DIVERT allows, and refused every time
            self.logger.warning('Refused through every proxy tried ({reason}): {url}',
                                reason=response.ban_reason, url=response.url)
            return
        proxy = self.crawler.proxy_pool.get(response.meta.get('proxy'))
        for quote in response.css('div.quote'):
            yield QuoteItem(
                text=quote.css('span.text::text').get(),
                author=quote.css('small.author::text').get(),
                tags=quote.css('a.tag::text').getall(),
                via=proxy.label if proxy is not None else 'no proxy',
            )
        next_page = response.css('li.next a::attr(href)').get()
        if next_page is not None:
            yield response.follow(next_page, callback=self.parse)

    def closed(self, reason):
        """How each proxy did, as the crawl counted it."""
        stats = self.crawler.stats.get_stats()
        for key, value in sorted(stats.items()):
            for outcome in ('success', 'failure'):
                prefix = f'proxy/{outcome}/'
                if key.startswith(prefix):
                    self.logger.info('{count} request(s) {outcome} through {proxy}',
                                     count=value, outcome=outcome, proxy=key[len(prefix):])


if __name__ == '__main__':
    ProxyPoolQuotesSpider().start()
