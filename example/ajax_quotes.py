"""Crawl the JSON API behind a site instead of its HTML pages.

quotes.toscrape.com publishes its quotes as JSON at
``/api/quotes?page=N``: the same data the HTML pages hold, with ``has_next``
and ``page`` telling where the next page is. The spider reads each answer
with ``response.json`` and follows the pagination from there, so nothing
depends on the markup. Requests go out with an ``Accept`` header asking for
JSON, as an API usually expects.

Run it with an export target (or without ``-o`` to only see the items in the log)::

    aiofox runspider example/ajax_quotes.py -o ajax_quotes.jsonl -L INFO
"""
from aiofox.http import Request
from aiofox.item import Field, Item
from aiofox.spider import Spider

API = 'https://quotes.toscrape.com/api/quotes'


class QuoteItem(Item):
    text = Field(py_type=str, required=True)
    author = Field(py_type=str, required=True)
    tags = Field(py_type=list, default=list)
    page = Field(py_type=int, required=True)


class AjaxQuotesSpider(Spider):
    name = 'ajax_quotes'
    # the memory scheduler wants the first requests listed here, even when
    # start_requests() below builds them itself (see the FAQ)
    start_urls = [f'{API}?page=1']

    async def start_requests(self):
        for url in self.start_urls:
            yield Request(url, headers={'Accept': 'application/json'}, callback=self.parse)

    async def parse(self, response):
        data = await response.json
        for quote in data['quotes']:
            yield QuoteItem(
                text=quote['text'],
                author=quote['author']['name'],
                tags=quote['tags'],
                page=data['page'],
            )
        if data.get('has_next'):
            yield Request(f"{API}?page={data['page'] + 1}", headers={'Accept': 'application/json'},
                          callback=self.parse)


if __name__ == '__main__':
    AjaxQuotesSpider().start()
