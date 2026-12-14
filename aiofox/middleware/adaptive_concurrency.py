from __future__ import annotations

import time
from collections import deque
from typing import TYPE_CHECKING, Any, Self

if TYPE_CHECKING:
    from aiofox.crawler import Crawler
    from aiofox.http import Request, Response


class AdaptiveConcurrencyMiddleware:
    """
    Middleware that adjusts concurrency based on response times.

    This middleware monitors response times and adjusts the concurrency
    of the running downloader dynamically to maintain optimal performance.

    The new value is applied through ``Downloader.set_total_concurrency()``.
    It is never written back to ``Settings``: crawler settings are frozen
    before the engine is created, so a runtime ``settings.set()`` would raise
    ``TypeError`` and leave the downloader unchanged either way.
    """

    logger: Any

    def __init__(self, crawler: Crawler) -> None:
        self.crawler = crawler
        self.settings = crawler.settings
        self.enabled = self.settings.getbool('ADAPTIVE_CONCURRENCY_ENABLED', False)

        if not self.enabled:
            return

        # Configuration
        self.target_response_time = self.settings.getfloat('ADAPTIVE_CONCURRENCY_TARGET_RESPONSE_TIME', 1.0)
        self.min_concurrency = self.settings.getint('ADAPTIVE_CONCURRENCY_MIN_REQUESTS', 8)
        self.max_concurrency = self.settings.getint('ADAPTIVE_CONCURRENCY_MAX_REQUESTS', 32)
        self.window_size = self.settings.getint('ADAPTIVE_CONCURRENCY_WINDOW_SIZE', 20)
        self.adjustment_interval = self.settings.getint('ADAPTIVE_CONCURRENCY_ADJUSTMENT_INTERVAL', 10)

        # State
        self.response_times: deque[float] = deque(maxlen=self.window_size)
        self.last_adjustment_time = time.monotonic()
        self.current_concurrency = self.settings.getint('CONCURRENT_REQUESTS', 16)
        # The downloader does not exist while middlewares are being created. It
        # already read CONCURRENT_REQUESTS itself, so there is nothing to push yet.

    @classmethod
    def from_crawler(cls, crawler: Crawler) -> Self:
        return cls(crawler)

    @property
    def downloader(self) -> Any:
        """The live downloader, or ``None`` before the engine is created."""
        return getattr(getattr(self.crawler, 'engine', None), 'downloader', None)

    async def process_request(self, request: Request, spider: Any) -> None:
        if not self.enabled:
            return None

        # Store request start time
        request.meta['request_start_time'] = time.monotonic()
        return None

    async def process_response(self, request: Request, response: Response, spider: Any) -> Response:
        if not self.enabled or 'request_start_time' not in request.meta:
            return response

        # Calculate response time
        response_time = time.monotonic() - request.meta['request_start_time']
        self.response_times.append(response_time)

        # Adjust concurrency if needed
        current_time = time.monotonic()
        if (current_time - self.last_adjustment_time) >= self.adjustment_interval and len(self.response_times) >= self.window_size:
            self._adjust_concurrency()
            self.last_adjustment_time = current_time

        return response

    def _adjust_concurrency(self) -> None:
        """Adjust concurrency based on average response time"""
        avg_response_time = sum(self.response_times) / len(self.response_times)
        if avg_response_time <= 0:
            avg_response_time = 1e-6

        # Calculate adjustment factor
        adjustment_factor = self.target_response_time / avg_response_time

        # Apply adjustment with limits
        new_concurrency = int(self.current_concurrency * adjustment_factor)
        new_concurrency = max(self.min_concurrency, min(self.max_concurrency, new_concurrency))

        # Only update if there's a significant change
        if new_concurrency != self.current_concurrency:
            self._set_concurrency(new_concurrency, avg_response_time)

    def _set_concurrency(self, new_concurrency: int, avg_response_time: float) -> None:
        self.current_concurrency = new_concurrency
        downloader = self.downloader
        if downloader is not None:
            downloader.set_total_concurrency(new_concurrency)
        self.logger.info(
            f"Adjusted concurrency to {new_concurrency} (avg response time: {avg_response_time:.2f}s, "
            f"target: {self.target_response_time:.2f}s)"
        )
