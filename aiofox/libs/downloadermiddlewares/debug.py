"""Every request and response in the log, in detail (setting ``VERBOSE_LOGGING``).

The lines go to the DEBUG level: ``aiofox runspider … -L DEBUG`` shows them.
``VERBOSE_LOGGING_MAX_BODY`` bounds how many characters of each body are logged.
"""
from __future__ import annotations

from typing import Any

from aiofox.exceptions import NotConfigured
from aiofox.http import Request
from aiofox.http.response import Response
from aiofox.utils.headers import plain_headers
from aiofox.utils.log import logger as _module_logger


def body_preview(body: Any, limit: int) -> str:
    """*body* as text, cut down to *limit* characters."""
    if not body:
        return ''
    if isinstance(body, (bytes, bytearray)):
        text = bytes(body).decode('utf-8', 'replace')
    else:
        text = str(body)  # a form body is a dict, a JSON body about anything
    if len(text) > limit:
        return f'{text[:limit]}… ({len(text) - limit} more characters)'
    return text


def headers_preview(headers: Any) -> str:
    """*headers* on one line each, as ``Name: value``."""
    plain = plain_headers(headers)
    return '\n'.join(f'{name.decode("utf-8", "replace")}: {value.decode("utf-8", "replace")}'
                     for name, value in plain.items())


class VerboseLoggingMiddleware:
    """Log the headers and the (truncated) body of every request and response."""

    def __init__(self, max_body: int = 2048) -> None:
        self.max_body = max(1, int(max_body))
        self.logger = getattr(self, 'logger', None) or _module_logger

    @classmethod
    def from_crawler(cls, crawler: Any) -> VerboseLoggingMiddleware:
        if not crawler.settings.getbool('VERBOSE_LOGGING'):
            raise NotConfigured
        return cls(crawler.settings.getint('VERBOSE_LOGGING_MAX_BODY'))

    async def process_request(self, request: Request, spider: Any) -> None:
        self.logger.debug(
            "(verbose) Request <{method} {url}>\nHeaders:\n{headers}\nBody: {body}",
            **{'method': request.method, 'url': request.url,
               'headers': headers_preview(request.headers) or '(none)',
               'body': body_preview(request.body, self.max_body) or '(empty)'},
            extra={'spider': spider})

    async def process_response(self, request: Request, response: Response, spider: Any) -> Response:
        self.logger.debug(
            "(verbose) Response <{status} {url}> to <{method} {request_url}>\nHeaders:\n{headers}\n"
            "Body: {body}",
            **{'status': response.status, 'url': response.url,
               'method': request.method, 'request_url': request.url,
               'headers': headers_preview(response.headers) or '(none)',
               'body': body_preview(response.body, self.max_body) or '(empty)'},
            extra={'spider': spider})
        return response
