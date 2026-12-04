"""Automatic HTTP-to-browser routing (setting ``AUTO_BROWSER_ENABLED``).

Requests go through the plain HTTP handler by default. This middleware sends
a request to the browser when what came back shows that the page needs
JavaScript, so a spider does not have to know in advance which pages render
client-side.
"""
from __future__ import annotations

import inspect
import re
from typing import TYPE_CHECKING, Any, Self

from aiofox.exceptions import NotConfigured
from aiofox.utils.headers import get_header
from aiofox.utils.log import logger as _module_logger

if TYPE_CHECKING:
    from aiofox.crawler import Crawler
    from aiofox.http import Request, Response


class HybridRoutingMiddleware:
    """Fetch again in the browser the responses that need JavaScript.

    A response is routed when any of these says so:

    - its URL matches one of the ``AUTO_BROWSER_URL_PATTERNS`` (regular expressions);
    - its status code is in ``AUTO_BROWSER_STATUS_CODES``;
    - none of the ``AUTO_BROWSER_MISSING_SELECTORS`` (CSS selectors) is found in
      its body, i.e. the page is missing all the expected markup;
    - the spider's ``needs_browser(response)`` hook returns true (it may be a
      coroutine function).

    The browser request carries ``meta["auto_routed"]`` (the rule that routed
    it) and is never routed again. Only plain HTTP responses are examined, and
    a response served from the HTTP cache is left alone.
    """

    def __init__(self, url_patterns: Any = (), status_codes: Any = (),
                 missing_selectors: Any = (), stats: Any = None) -> None:
        self.url_patterns = [re.compile(pattern) for pattern in url_patterns]
        self.status_codes = {int(code) for code in status_codes}
        self.missing_selectors = list(missing_selectors)
        self.stats = stats
        self.logger = getattr(self, 'logger', None) or _module_logger

    @classmethod
    def from_crawler(cls, crawler: Crawler) -> Self:
        if not crawler.settings.getbool('AUTO_BROWSER_ENABLED'):
            raise NotConfigured
        return cls(
            url_patterns=crawler.settings.getlist('AUTO_BROWSER_URL_PATTERNS'),
            status_codes=crawler.settings.getlist('AUTO_BROWSER_STATUS_CODES'),
            missing_selectors=crawler.settings.getlist('AUTO_BROWSER_MISSING_SELECTORS'),
            stats=getattr(crawler, 'stats', None),
        )

    async def process_response(self, request: Request, response: Response, spider: Any) -> Response | Request:
        if request.meta.get('playwright', False) or request.meta.get('auto_routed'):
            return response
        if 'cached' in response.flags:
            return response
        reason = await self._needs_browser(request, response, spider)
        if reason is None:
            return response
        if self.stats:
            self.stats.inc_value('hybrid/routed')
            self.stats.inc_value(f'hybrid/routed/{reason}')
        self.logger.debug("Fetching {request} in the browser: {reason}",
                          **{'request': request, 'reason': reason}, extra={'spider': spider})
        # dont_filter: the plain HTTP request has the same fingerprint and was seen already
        return request.replace(
            meta={**request.meta, 'playwright': True, 'auto_routed': reason},
            dont_filter=True,
        )

    async def _needs_browser(self, request: Request, response: Response, spider: Any) -> str | None:
        """The rule that wants *response* fetched in the browser, or ``None``."""
        for pattern in self.url_patterns:
            if pattern.search(response.url):
                return 'url_pattern'
        if response.status in self.status_codes:
            return 'status_code'
        if self.missing_selectors and not self._has_expected_markup(response):
            return 'missing_selectors'
        hook = getattr(spider, 'needs_browser', None)
        if callable(hook):
            verdict = hook(response)
            if inspect.isawaitable(verdict):
                verdict = await verdict
            if verdict:
                return 'spider'
        return None

    def _has_expected_markup(self, response: Response) -> bool:
        """Whether at least one of the expected selectors is in the response.

        Only HTML is examined: for anything else (an API's JSON, a file), and
        for a body that cannot be parsed, the answer is "leave it alone".
        """
        content_type = get_header(response.headers, 'Content-Type', '').lower()
        if content_type and 'html' not in content_type:
            return True
        css = getattr(response, 'css', None)
        if not callable(css):
            return True
        try:
            return any(css(selector) for selector in self.missing_selectors)
        except Exception:
            return True
