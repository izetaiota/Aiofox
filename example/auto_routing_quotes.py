"""Pages go to the browser only when they turn out to need it.

quotes.toscrape.com publishes the same quotes twice: as ready-made HTML and,
under /js/, as data that a script turns into markup in the browser. This
spider makes no difference between them. Every page is first requested over
plain HTTP; ``AUTO_BROWSER_MISSING_SELECTORS`` sends it to the browser when
the quotes are missing from what came back. Each page rendered this way is
also captured in a whole-page screenshot, under ``screenshots/``.

Prerequisites::

    pip install "aiofox[playwright]" && playwright install chromium

Run it with an export target (or without ``-o`` to only see the items in the log)::

    aiofox runspider example/auto_routing_quotes.py -o auto_quotes.jsonl -L INFO
"""
from aiofox.http import Request
from aiofox.item import Field, Item
from aiofox.spider import Spider


class QuoteItem(Item):
    text = Field(py_type=str, required=True)
    author = Field(py_type=str, required=True)
    tags = Field(py_type=list, default=list)
    rendered_by = Field(py_type=str, required=True)  # 'http' or 'browser'


class AutoRoutingQuotesSpider(Spider):
    name = 'auto_routing_quotes'
    # the HTML listing and the JS one, paginated the same way
    start_urls = ['https://quotes.toscrape.com/', 'https://quotes.toscrape.com/js/']
    custom_settings = {
        'AUTO_BROWSER_ENABLED': True,
        # a page of quotes that has no quote in its source needs the browser
        'AUTO_BROWSER_MISSING_SELECTORS': ['div.quote'],
        # how many pages the browser renders at the same time
        'PLAYWRIGHT_MAX_PAGES': 2,
    }

    async def start_requests(self):
        for url in self.start_urls:
            yield Request(url, meta=self.page_meta())

    async def parse(self, response):
        # author pages hold no quote: the rule would send every one of them to
        # the browser, so this spider sticks to the listings
        for quote in response.css('div.quote'):
            yield QuoteItem(
                text=quote.css('span.text::text').get(),
                author=quote.css('small.author::text').get(),
                tags=quote.css('a.tag::text').getall(),
                rendered_by='browser' if response.meta.get('auto_routed') else 'http',
            )
        next_page = response.css('li.next a::attr(href)').get()
        if next_page is not None:
            yield response.follow(next_page, meta=self.page_meta())

    @staticmethod
    def page_meta():
        """What every listing request asks for.

        Only the browser acts on it: plain HTTP responses simply ignore these
        keys, and the request the routing middleware builds keeps them.
        """
        return {
            'playwright_screenshot_path': 'screenshots',  # a directory: one file per URL
            'playwright_screenshot': {'full_page': True},  # the options of Page.screenshot()
        }


if __name__ == '__main__':
    AutoRoutingQuotesSpider().start()
