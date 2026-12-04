"""User agent rotation (setting ``USER_AGENT``)."""
from __future__ import annotations

from aiofox.exceptions import NotConfigured
from aiofox.libs.downloadermiddlewares._utils import headers_of, resolve_value
from aiofox.utils.headers import has_header, set_header
from aiofox.utils.log import logger as _module_logger


class UserAgentMiddleware:
    """Set the ``User-Agent`` header of the requests that do not have one.

    ``USER_AGENT`` is a string (the same user agent everywhere), a list (one is
    picked per download slot and kept for the whole crawl), or a callable
    ``f(request, spider)`` returning the user agent. The ``anti_useragent``
    package, a dependency of Aiofox, is a convenient source of lists::

        USER_AGENT = [UserAgent()['chrome'], UserAgent()['firefox']]
    """

    def __init__(self, user_agent=None):
        if not user_agent:
            raise NotConfigured
        self.user_agent = user_agent
        self.logger = getattr(self, 'logger', None) or _module_logger
        # download slot -> the user agent picked for it
        self._picked = {}

    @classmethod
    def from_crawler(cls, crawler):
        return cls(crawler.settings.get('USER_AGENT'))

    async def process_request(self, request, spider):
        headers = headers_of(request)
        if has_header(headers, 'User-Agent'):
            return
        user_agent = await resolve_value(self.user_agent, request, spider, self._picked)
        set_header(headers, 'User-Agent', user_agent)
