"""One spider, two transports: plain HTTP for static pages, a browser for JS pages.

quotes.toscrape.com publishes the same quotes twice: as ready-made HTML and,
under /js/, as data that a script turns into markup in the browser. This
spider crawls both listings at once. Every request picks its downloader with
``meta["playwright"]``: only the JS pages are rendered by Playwright, while
the static listing and the author pages go through the HTTP downloader.

Prerequisites::

    pip install "aiofox[playwright]" && playwright install chromium

Run it with an export target (or without ``-o`` to only see the items in the log)::

    aiofox runspider example/hybrid_quotes.py -o quotes.jsonl -L INFO
"""
from aiofox.http import Request
from aiofox.item import Field, Item
from aiofox.spider import Spider


class QuoteItem(Item):
    type = Field(py_type=str, default='quote')
    text = Field(py_type=str, required=True)
    author = Field(py_type=str, required=True)
    tags = Field(py_type=list, default=list)
    source = Field(py_type=str, required=True)  # 'html' or 'js'


class AuthorItem(Item):
    type = Field(py_type=str, default='author')
    name = Field(py_type=str, required=True)
    born = Field(py_type=str)
    bio = Field(py_type=str)


class HybridQuotesSpider(Spider):
    name = 'hybrid_quotes'
    static_url = 'https://quotes.toscrape.com/'
    js_url = 'https://quotes.toscrape.com/js/'
    # the memory scheduler requires start_urls even when start_requests() is overridden
    start_urls = [static_url, js_url]
    custom_settings = {
        # how many pages the browser renders at the same time, across the whole crawl
        'PLAYWRIGHT_MAX_PAGES': 2,
    }

    async def start_requests(self):
        yield Request(self.static_url, dont_filter=True)
        yield Request(self.js_url, dont_filter=True, callback=self.parse_js,
                      meta={'playwright': True})

    async def parse(self, response):
        for item in self.quotes(response, 'html'):
            yield item
        for href in response.css('a[href^="/author/"]::attr(href)').getall():
            # author pages are static as well: plain HTTP, fetched once thanks to the scheduler's filter
            yield response.follow(href, callback=self.parse_author)
        for request in self.next_page(response, self.parse):
            yield request

    async def parse_js(self, response):
        # the browser has run the page script, so the selectors see real markup
        for item in self.quotes(response, 'js'):
            yield item
        for request in self.next_page(response, self.parse_js, playwright=True):
            yield request

    async def parse_author(self, response):
        yield AuthorItem(
            name=response.css('h3.author-title::text').get(),
            born=response.css('span.author-born-date::text').get(),
            bio=' '.join(response.css('div.author-description::text').getall()).strip(),
        )

    @staticmethod
    def quotes(response, source):
        for quote in response.css('div.quote'):
            yield QuoteItem(
                text=quote.css('span.text::text').get(),
                author=quote.css('small.author::text').get(),
                tags=quote.css('a.tag::text').getall(),
                source=source,
            )

    @staticmethod
    def next_page(response, callback, playwright=False):
        next_page = response.css('li.next a::attr(href)').get()
        if next_page is not None:
            meta = {'playwright': True} if playwright else None
            yield response.follow(next_page, callback=callback, meta=meta)


if __name__ == '__main__':
    HybridQuotesSpider().start()
