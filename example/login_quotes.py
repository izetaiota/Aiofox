"""Log in through a form that carries a CSRF token, then crawl as that user.

quotes.toscrape.com has a demo login at /login (every user name and password
will do): a form with a hidden ``csrf_token`` whose value changes with every
page. This spider fetches the form, reads the token out of it and posts the
form back with ``FormRequest``. The session cookie the site answers with is
then sent with every request that follows, which is what ``COOKIES_ENABLED``
does (it is off by default: without it each request goes out without cookies,
and the site would treat the next page as a visitor's).

Run it with an export target (or without ``-o`` to only see the items in the log)::

    aiofox runspider example/login_quotes.py -o login_quotes.jsonl -L INFO
"""
from aiofox.http import FormRequest
from aiofox.item import Field, Item
from aiofox.spider import Spider

LOGIN = 'https://quotes.toscrape.com/login'


class QuoteItem(Item):
    text = Field(py_type=str, required=True)
    author = Field(py_type=str, required=True)
    tags = Field(py_type=list, default=list)
    # the pages after the login show a logout link where a visitor's show a login one
    logged_in = Field(py_type=bool, required=True)


class LoginQuotesSpider(Spider):
    name = 'login_quotes'
    start_urls = [LOGIN]
    custom_settings = {
        # the session cookie the login sets must come back with every request after it
        'COOKIES_ENABLED': True,
    }

    async def parse(self, response):
        """The login form: post it back, filled in."""
        yield FormRequest(
            LOGIN,
            formdata={
                'csrf_token': response.css('input[name="csrf_token"]::attr(value)').get(),
                'username': 'aiofox',
                'password': 'anything: the demo site takes every password',
            },
            callback=self.after_login,
        )

    async def after_login(self, response):
        """What the site sends a user who just logged in: the first page of quotes."""
        if not response.css('a[href="/logout"]'):
            # the form came back instead of a page: the site refused the login
            self.logger.warning('The login did not take: {url}', url=response.url)
            return
        async for output in self.parse_quotes(response):
            yield output

    async def parse_quotes(self, response):
        logged_in = bool(response.css('a[href="/logout"]'))
        for quote in response.css('div.quote'):
            yield QuoteItem(
                text=quote.css('span.text::text').get(),
                author=quote.css('small.author::text').get(),
                tags=quote.css('a.tag::text').getall(),
                logged_in=logged_in,
            )
        next_page = response.css('li.next a::attr(href)').get()
        if next_page is not None:
            yield response.follow(next_page, callback=self.parse_quotes)


if __name__ == '__main__':
    LoginQuotesSpider().start()
