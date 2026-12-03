"""Pool of reusable Playwright browser contexts.

One browser instance is shared by the whole crawl. Anonymous requests are
served from a pool of ``BrowserContext`` objects that are reused instead of
being created per request; requests carrying ``meta["session_id"]`` get a
dedicated context that keeps its cookies and storage for the whole crawl.

Playwright is imported lazily, so this module is safe to import (and the rest
of Aiofox keeps working) when the optional dependency is not installed.
"""
import asyncio
import inspect
import time
from collections import deque

from aiofox.exceptions import NotConfigured

INSTALL_HINT = (
    "Playwright is not installed. Install it with 'pip install aiofox[playwright]' "
    "and download a browser with 'playwright install chromium'."
)
BROWSER_HINT = (
    "Playwright has no browser binary installed. Download one with "
    "'playwright install chromium' (or match PLAYWRIGHT_BROWSER_TYPE)."
)


def _launch_hint(exc):
    """The user-facing hint for a launch failure, or ``None`` if it is something else."""
    message = str(exc)
    if "Executable doesn't exist" in message or "executable doesn't exist" in message:
        return BROWSER_HINT
    return None


async def _close_quietly(obj):
    """Close *obj* ignoring the errors raised by an already dead browser."""
    if obj is None:
        return
    close = getattr(obj, 'close', None)
    if not callable(close):
        return
    try:
        result = close()
        if inspect.isawaitable(result):
            await result
    except Exception:
        pass


class _ContextRecord:
    __slots__ = ('context', 'uses', 'last_used', 'in_use')

    def __init__(self, context):
        self.context = context
        self.uses = 0
        self.last_used = time.monotonic()
        self.in_use = True


class BrowserPool:
    """Owns the Playwright browser and the pool of reusable contexts.

    ``max_contexts`` bounds the number of pooled (anonymous) contexts kept
    alive; a pooled context is recycled once it served ``context_max_uses``
    pages or stayed unused for ``context_idle_timeout`` seconds. Session
    contexts are not recycled: recycling them would drop the session.
    """

    def __init__(self, *, browser_type='chromium', headless=True, launch_args=(),
                 max_contexts=8, context_max_uses=50, context_idle_timeout=60.0,
                 context_kwargs=None, logger=None):
        self.browser_type = browser_type
        self.headless = headless
        self.launch_args = list(launch_args or [])
        self.max_contexts = max(1, int(max_contexts))
        self.context_max_uses = max(1, int(context_max_uses))
        self.context_idle_timeout = max(0.0, float(context_idle_timeout))
        self.context_kwargs = dict(context_kwargs or {})
        self.logger = logger

        self._playwright = None
        self._browser = None
        self._launch_lock = asyncio.Lock()
        self._cond = asyncio.Condition()
        self._free = deque()     # idle pooled contexts, most recently used last
        self._records = {}       # BrowserContext -> _ContextRecord, pooled contexts only
        self._sessions = {}      # session_id -> BrowserContext
        self._reaper = None
        self._closed = False

    @classmethod
    def from_settings(cls, settings, logger=None):
        return cls(
            browser_type=settings.get('PLAYWRIGHT_BROWSER_TYPE'),
            headless=settings.getbool('PLAYWRIGHT_HEADLESS'),
            launch_args=settings.getlist('PLAYWRIGHT_LAUNCH_ARGS'),
            max_contexts=settings.getint('PLAYWRIGHT_MAX_CONTEXTS'),
            context_max_uses=settings.getint('PLAYWRIGHT_CONTEXT_MAX_USES'),
            context_idle_timeout=settings.getfloat('PLAYWRIGHT_CONTEXT_IDLE_TIMEOUT'),
            logger=logger,
        )

    # -- browser lifecycle ---------------------------------------------------

    @property
    def connected(self):
        return self._browser is not None and self._is_connected(self._browser)

    @staticmethod
    def _is_connected(browser):
        is_connected = getattr(browser, 'is_connected', None)
        return bool(is_connected()) if callable(is_connected) else True

    async def start(self):
        """Return the running browser, launching it (again) if necessary."""
        if self._closed:
            raise RuntimeError('BrowserPool is closed')
        if self.connected:
            return self._browser
        async with self._launch_lock:
            if self.connected:
                return self._browser
            try:
                from playwright.async_api import async_playwright
            except ImportError as exc:
                raise NotConfigured(INSTALL_HINT) from exc

            if self._playwright is None:
                self._playwright = await async_playwright().start()
            try:
                launcher = getattr(self._playwright, self.browser_type)
                browser = await launcher.launch(headless=self.headless, args=self.launch_args)
            except Exception as exc:
                # the driver may be gone as well; start over from scratch next time
                await self._stop_driver()
                hint = _launch_hint(exc)
                if hint is not None:
                    # the package is there but 'playwright install' was never run
                    raise NotConfigured(hint) from exc
                raise
            self._browser = browser
            on = getattr(browser, 'on', None)
            if callable(on):
                on('disconnected', lambda _browser: self._forget_browser())
            if self._reaper is None:
                self._reaper = asyncio.create_task(self._reap_loop())
            return browser

    def _forget_browser(self):
        """Called when the browser disconnected: every context is gone with it."""
        self._browser = None
        self._records.clear()
        self._free.clear()
        self._sessions.clear()
        # waiters must wake up to relaunch instead of waiting for a release that
        # will never come; the lock can only be taken from a coroutine
        try:
            loop = asyncio.get_running_loop()
        except RuntimeError:
            return
        loop.create_task(self._wakeup())

    async def _wakeup(self):
        async with self._cond:
            self._cond.notify_all()

    async def restart(self):
        """Tear the browser down; the next :meth:`acquire` launches a fresh one."""
        async with self._launch_lock:
            await self._teardown()

    async def close(self):
        self._closed = True
        async with self._launch_lock:
            await self._teardown()
            await self._stop_driver()

    async def _teardown(self):
        if self._reaper is not None:
            self._reaper.cancel()
            self._reaper = None
        async with self._cond:
            contexts = list(self._records) + list(self._sessions.values())
            self._records.clear()
            self._free.clear()
            self._sessions.clear()
            self._cond.notify_all()
        for context in contexts:
            await _close_quietly(context)
        browser, self._browser = self._browser, None
        if browser is not None and self._is_connected(browser):
            await _close_quietly(browser)

    async def _stop_driver(self):
        playwright, self._playwright = self._playwright, None
        if playwright is not None:
            # stop() shuts the driver process down; failing to call it leaks that process
            try:
                await playwright.stop()
            except Exception:
                pass

    # -- contexts -------------------------------------------------------------

    async def acquire(self, session_id=None):
        """Return a context for the next page.

        With a ``session_id`` the context is dedicated to that session and
        kept until the pool is closed. Without one, an idle pooled context is
        reused, or a new one created while the pool is below ``max_contexts``.
        """
        if self._closed:
            raise RuntimeError('BrowserPool is closed')
        if session_id is not None:
            context = self._sessions.get(session_id)
            if context is None:
                context = await self._new_context()
                self._sessions[session_id] = context
            return context

        async with self._cond:
            while True:
                if self._closed:
                    raise RuntimeError('BrowserPool is closed')
                while self._free:
                    record = self._free.pop()
                    if record.uses < self.context_max_uses:
                        record.in_use = True
                        return record.context
                    # worn out: replace it instead of reusing it
                    self._records.pop(record.context, None)
                    await _close_quietly(record.context)
                if len(self._records) < self.max_contexts:
                    context = await self._new_context()
                    self._records[context] = _ContextRecord(context)
                    return context
                await self._cond.wait()

    async def release(self, context, session_id=None):
        """Give *context* back after a page was served successfully."""
        if session_id is not None:
            return
        async with self._cond:
            record = self._records.get(context)
            if record is None:
                return
            record.uses += 1
            record.last_used = time.monotonic()
            record.in_use = False
            if record.uses >= self.context_max_uses:
                del self._records[context]
                worn_out = True
            else:
                self._free.append(record)
                worn_out = False
            self._cond.notify()
        if worn_out:
            await _close_quietly(context)

    async def discard(self, context, session_id=None):
        """Close *context* and stop handing it out (used after a page failure)."""
        async with self._cond:
            record = self._records.pop(context, None)
            if record is not None and record in self._free:
                self._free.remove(record)
            if session_id is not None and self._sessions.get(session_id) is context:
                del self._sessions[session_id]
            self._cond.notify()
        await _close_quietly(context)

    async def reap_idle(self):
        """Recycle pooled contexts that stayed unused for ``context_idle_timeout``."""
        now = time.monotonic()
        async with self._cond:
            stale = [record for record in self._free
                     if now - record.last_used >= self.context_idle_timeout]
            for record in stale:
                self._free.remove(record)
                self._records.pop(record.context, None)
        for record in stale:
            await _close_quietly(record.context)
        return len(stale)

    async def _reap_loop(self):
        interval = max(1.0, min(self.context_idle_timeout / 2.0, 15.0))
        while True:
            await asyncio.sleep(interval)
            await self.reap_idle()

    async def _new_context(self):
        browser = await self.start()
        return await browser.new_context(**self.context_kwargs)

    def stats(self):
        """Snapshot of the pool state, for logging and tests."""
        return {
            'connected': self.connected,
            'pooled': len(self._records),
            'idle': len(self._free),
            'sessions': len(self._sessions),
        }
