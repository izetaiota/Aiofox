from __future__ import annotations

import os
from typing import TYPE_CHECKING, Any

from aiofox.utils.tools import referer_str

if TYPE_CHECKING:
    from aiofox.crawler import Crawler
    from aiofox.http import Request, Response
    from aiofox.spider import Spider


SCRAPEDMSG = "Scraped from {src}" + os.linesep + "{item}"
DROPPEDMSG = "Dropped: {exception}" + os.linesep + "{item}"
CRAWLEDMSG = "Crawled ({status}) {request}{request_flags} (referer: {referer}){response_flags}"
ITEMERRORMSG = "Error processing {item}"
SPIDERERRORMSG = "Spider error processing {request} (referer: {referer})"
DOWNLOADERRORMSG_SHORT = "Error downloading {request}"
DOWNLOADERRORMSG_LONG = "Error downloading {request}: {errmsg}"


class LogFormatter:

    def crawled(self, request: Request, response: Response, spider: Spider) -> dict[str, Any]:
        request_flags = f' {str(request.flags)}' if request.flags else ''
        response_flags = f' {str(response.flags)}' if response.flags else ''
        return {
            'level': "DEBUG",
            'msg': CRAWLEDMSG,
            'args': {
                'status': response.status,
                'request': request,
                'request_flags': request_flags,
                'referer': referer_str(request),
                'response_flags': response_flags,
                # backward compatibility with Aiofox logformatter below 1.4 version
                'flags': response_flags
            }
        }

    def scraped(self, item: Any, response: Response | None, spider: Spider) -> dict[str, Any]:
        """Logs a message when an item is scraped by a spider."""
        src = response
        return {
            'level': "DEBUG",
            'msg': SCRAPEDMSG,
            'args': {
                'src': src,
                'item': item,
            }
        }

    def dropped(self, item: Any, exception: BaseException, response: Response | None,
                spider: Spider) -> dict[str, Any]:
        """Logs a message when an item is dropped while it is passing through the item pipeline."""
        return {
            'level': "WARNING",
            'msg': DROPPEDMSG,
            'args': {
                'exception': exception,
                'item': item,
            }
        }

    def item_error(self, item: Any, exception: BaseException, response: Response | None,
                   spider: Spider) -> dict[str, Any]:
        """Logs a message when an item causes an error while it is passing
        through the item pipeline.

        .. versionadded:: 2.0
        """
        return {
            'level': "ERROR",
            'msg': ITEMERRORMSG,
            'args': {
                'item': item,
            }
        }

    def spider_error(self, failure: BaseException, request: Request, response: Response | None,
                     spider: Spider) -> dict[str, Any]:
        """Logs an error message from a spider.

        .. versionadded:: 2.0
        """
        return {
            'level': "ERROR",
            'msg': SPIDERERRORMSG,
            'args': {
                'request': request,
                'referer': referer_str(request),
            }
        }

    def download_error(self, failure: BaseException, request: Request, spider: Spider,
                       errmsg: str | None = None) -> dict[str, Any]:
        """Logs a download error message from a spider (typically coming from
        the engine).

        .. versionadded:: 2.0
        """
        args: dict[str, Any] = {'request': request}
        if errmsg:
            msg = DOWNLOADERRORMSG_LONG
            args['errmsg'] = errmsg
        else:
            msg = DOWNLOADERRORMSG_SHORT
        return {
            'level': "ERROR",
            'msg': msg,
            'args': args,
        }

    @classmethod
    def from_crawler(cls, crawler: Crawler) -> LogFormatter:
        return cls()
