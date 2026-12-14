"""Pool of reusable Playwright browser contexts.

One browser instance is shared by the whole crawl. Anonymous requests are
served from a pool of ``BrowserContext`` objects that are reused instead of
being created per request; requests carrying ``meta["session_id"]`` get a
dedicated context that keeps its cookies and storage for the whole crawl.

Playwright is imported lazily, so this module is safe to import (and the rest
of Aiofox keeps working) when the optional dependency is not installed.
"""
from __future__ import annotations

import asyncio
import inspect
import time
from collections import deque
from collections.abc import Sequence
from pathlib import Path
from typing import TYPE_CHECKING, Any

from aiofox.exceptions import NotConfigured

if TYPE_CHECKING:
    from aiofox.settings import Settings

INSTALL_HINT = (
    "Playwright is not installed. Install it with 'pip install aiofox[playwright]' "
    "and download a browser with 'playwright install chromium'."
)
BROWSER_HINT = (
    "Playwright has no browser binary installed. Download one with "
    "'playwright install chromium' (or match PLAYWRIGHT_BROWSER_TYPE)."
)


def _launch_hint(exc: BaseException) -> str | None:
    """The user-facing hint for a launch failure, or ``None`` if it is something else."""
    message = str(exc)
    if "Executable doesn't exist" in message or "executable doesn't exist" in message:
        return BROWSER_HINT
    return None


async def _close_quietly(obj: Any) -> None:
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
    __slots__ = ('context', 'uses', 'last_used', 'in_use', 'one_off')

    def __init__(self, context: Any, one_off: bool = False) -> None:
        self.context = context
        self.uses = 0
        self.last_used = time.monotonic()
        self.in_use = True
        self.one_off = one_off


def _context_kwargs(settings: Settings) -> dict[str, Any]:
    """The ``Browser.new_context()`` arguments assembled from the settings.

    ``PLAYWRIGHT_USER_AGENT``, ``PLAYWRIGHT_VIEWPORT``, ``PLAYWRIGHT_LOCALE``
    and ``PLAYWRIGHT_TIMEZONE_ID`` cover the usual fingerprint options;
    ``PLAYWRIGHT_EXTRA_CONTEXT_ARGS`` is a dict of any other argument.
    """
    kwargs = {}
    for setting, name in (('PLAYWRIGHT_USER_AGENT', 'user_agent'),
                          ('PLAYWRIGHT_LOCALE', 'locale'),
                          ('PLAYWRIGHT_TIMEZONE_ID', 'timezone_id')):
        if settings.get(setting):
            kwargs[name] = settings[setting]
    if settings.get('PLAYWRIGHT_VIEWPORT'):
        kwargs['viewport'] = settings.getdict('PLAYWRIGHT_VIEWPORT')
    kwargs.update(settings.getdict('PLAYWRIGHT_EXTRA_CONTEXT_ARGS'))
    return kwargs


def _script(entry: str) -> str:
    """The JavaScript of one ``PLAYWRIGHT_INIT_SCRIPTS`` entry: the entry itself,
    or the contents of the ``.js`` file it names."""
    entry = entry.strip()
    if entry.endswith('.js'):
        return Path(entry).read_text(encoding='utf-8')
    return entry


class BrowserPool:
    """Owns the Playwright browser and the pool of reusable contexts.

    ``max_contexts`` bounds the number of anonymous contexts alive at once;
    a pooled context is recycled once it served ``context_max_uses`` pages or
    stayed unused for ``context_idle_timeout`` seconds. Session contexts are
    not recycled: recycling them would drop the session.

    ``context_kwargs`` are passed to every ``Browser.new_context()`` call:
    the browser fingerprint (user agent, viewport, locale, time zone...).
    ``init_scripts`` are run in every context before the scripts of the pages
    it loads (``PLAYWRIGHT_INIT_SCRIPTS``).
    """

    def __init__(self, *, browser_type: str = 'chromium', headless: bool = True,
                 launch_args: Sequence[str] = (), max_contexts: int = 8,
                 context_max_uses: int = 50, context_idle_timeout: float = 60.0,
                 context_kwargs: dict[str, Any] | None = None, logger: Any = None,
                 init_scripts: Sequence[str] = ()) -> None:
        self.browser_type = browser_type
        self.headless = headless
        self.launch_args = list(launch_args or [])
        self.max_contexts = max(1, int(max_contexts))
        self.context_max_uses = max(1, int(context_max_uses))
        self.context_idle_timeout = max(0.0, float(context_idle_timeout))
        self.context_kwargs = dict(context_kwargs or {})
        self.init_scripts = [_script(entry) for entry in init_scripts]
        self.logger = logger

        self._playwright: Any = None
        self._browser: Any = None
        self._launch_lock = asyncio.Lock()
        self._cond = asyncio.Condition()
        self._free: deque[_ContextRecord] = deque()     # idle pooled contexts, most recently used last
        self._records: dict[Any, _ContextRecord] = {}       # BrowserContext -> _ContextRecord, anonymous contexts
        self._pending = 0                                   # anonymous contexts currently being created
        self._sessions: dict[str, Any] = {}      # session_id -> BrowserContext
        self._session_options: dict[str, dict[str, Any]] = {}   # session_id -> the context arguments a session was created with
        self._session_locks: dict[str, asyncio.Lock] = {}
        self._wakeup_tasks: set[asyncio.Task[None]] = set()
        self._reaper: asyncio.Task[None] | None = None
        self._closed = False

    @classmethod
    def from_settings(cls, settings: Settings, logger: Any = None) -> BrowserPool:
        return cls(
            browser_type=settings.get('PLAYWRIGHT_BROWSER_TYPE'),
            headless=settings.getbool('PLAYWRIGHT_HEADLESS'),
            launch_args=settings.getlist('PLAYWRIGHT_LAUNCH_ARGS'),
            max_contexts=settings.getint('PLAYWRIGHT_MAX_CONTEXTS'),
            context_max_uses=settings.getint('PLAYWRIGHT_CONTEXT_MAX_USES'),
            context_idle_timeout=settings.getfloat('PLAYWRIGHT_CONTEXT_IDLE_TIMEOUT'),
            context_kwargs=_context_kwargs(settings),
            logger=logger,
            init_scripts=settings.getlist('PLAYWRIGHT_INIT_SCRIPTS'),
        )

    # -- browser lifecycle ---------------------------------------------------

    @property
    def connected(self) -> bool:
        return self._browser is not None and self._is_connected(self._browser)

    @staticmethod
    def _is_connected(browser: Any) -> bool:
        is_connected = getattr(browser, 'is_connected', None)
        return bool(is_connected()) if callable(is_connected) else True

    async def start(self) -> Any:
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

    def _forget_browser(self) -> None:
        """Called when the browser disconnected: every context is gone with it."""
        self._browser = None
        self._records.clear()
        self._free.clear()
        self._sessions.clear()
        self._session_options.clear()
        # waiters must wake up to relaunch instead of waiting for a release that
        # will never come; the lock can only be taken from a coroutine
        try:
            loop = asyncio.get_running_loop()
        except RuntimeError:
            return
        task = loop.create_task(self._wakeup())
        self._wakeup_tasks.add(task)
        task.add_done_callback(self._wakeup_tasks.discard)

    async def _wakeup(self) -> None:
        async with self._cond:
            self._cond.notify_all()

    async def restart(self) -> None:
        """Tear the browser down; the next :meth:`acquire` launches a fresh one."""
        async with self._launch_lock:
            await self._teardown()

    async def close(self) -> None:
        self._closed = True
        async with self._launch_lock:
            await self._teardown()
            await self._stop_driver()

    async def _teardown(self) -> None:
        if self._reaper is not None:
            self._reaper.cancel()
            self._reaper = None
        async with self._cond:
            contexts = list(self._records) + list(self._sessions.values())
            self._records.clear()
            self._free.clear()
            self._sessions.clear()
            self._session_options.clear()
            self._cond.notify_all()
        for context in contexts:
            await _close_quietly(context)
        browser, self._browser = self._browser, None
        if browser is not None and self._is_connected(browser):
            await _close_quietly(browser)

    async def _stop_driver(self) -> None:
        playwright, self._playwright = self._playwright, None
        if playwright is not None:
            # stop() shuts the driver process down; failing to call it leaks that process
            try:
                await playwright.stop()
            except Exception:
                pass

    # -- contexts -------------------------------------------------------------

    async def acquire(self, session_id: str | None = None, context_kwargs: dict[str, Any] | None = None,
                      one_off: bool = False) -> Any:
        """Return a context for the next page.

        With a ``session_id`` the context is dedicated to that session and
        kept until the pool is closed; ``context_kwargs`` (a proxy, above all)
        only apply when that context is created, which :meth:`context_options`
        tells. Without one, an idle pooled context is reused, or a new one
        created while the pool is below ``max_contexts``. With ``one_off``
        the request gets a context of its own instead, closed by
        :meth:`release`: nothing of it may leak to the next request.
        """
        if self._closed:
            raise RuntimeError('BrowserPool is closed')
        if session_id is not None:
            context = self._sessions.get(session_id)
            if context is None:
                lock = self._session_locks.setdefault(session_id, asyncio.Lock())
                async with lock:
                    if self._closed:
                        raise RuntimeError('BrowserPool is closed')
                    context = self._sessions.get(session_id)
                    if context is None:
                        context = await self._new_context(context_kwargs)
                        self._sessions[session_id] = context
                        self._session_options[session_id] = dict(context_kwargs or {})
            return context

        while True:
            to_close: list[Any] = []
            reused: Any = None
            reserved = False
            async with self._cond:
                while True:
                    if self._closed:
                        raise RuntimeError('BrowserPool is closed')
                    if not one_off:
                        while self._free:
                            record = self._free.pop()
                            if record.uses < self.context_max_uses:
                                record.in_use = True
                                reused = record.context
                                break
                            # worn out: replace it instead of reusing it
                            self._records.pop(record.context, None)
                            to_close.append(record.context)
                        if reused is not None:
                            break
                    elif self._free and len(self._records) + self._pending >= self.max_contexts:
                        # a context of its own needs room: an idle pooled one gives
                        # way, it is only kept around to be reused
                        record = self._free.popleft()
                        self._records.pop(record.context, None)
                        to_close.append(record.context)
                    if len(self._records) + self._pending < self.max_contexts:
                        self._pending += 1
                        reserved = True
                        break
                    if to_close:
                        break
                    await self._cond.wait()
            for dead in to_close:
                await _close_quietly(dead)
            if reused is not None:
                return reused
            if not reserved:
                continue
            try:
                context = await self._new_context(context_kwargs)
            except BaseException:
                async with self._cond:
                    self._pending -= 1
                    self._cond.notify()
                raise
            async with self._cond:
                self._pending -= 1
                if self._closed:
                    self._cond.notify_all()
                    close_later = True
                else:
                    self._records[context] = _ContextRecord(context, one_off=one_off)
                    close_later = False
            if close_later:
                await _close_quietly(context)
                raise RuntimeError('BrowserPool is closed')
            return context

    def context_options(self, session_id: str) -> dict[str, Any] | None:
        """The ``context_kwargs`` a session context was created with, or ``None``."""
        return self._session_options.get(session_id)

    async def release(self, context: Any, session_id: str | None = None) -> None:
        """Give *context* back after a page was served successfully."""
        if session_id is not None:
            return
        async with self._cond:
            record = self._records.get(context)
            if record is None:
                return
            record.uses += 1
            record.last_used = time.monotonic()
            worn_out = record.one_off or record.uses >= self.context_max_uses
            if worn_out:
                # worn out, or a context of its own that nobody else may reuse
                del self._records[context]
                self._cond.notify()
        if worn_out:
            await _close_quietly(context)
            return

        clear_cookies = getattr(context, 'clear_cookies', None)
        if callable(clear_cookies):
            try:
                result = clear_cookies()
                if inspect.isawaitable(result):
                    await result
            except asyncio.CancelledError:
                await self.discard(context, session_id)
                raise
            except Exception:
                await self.discard(context, session_id)
                return

        async with self._cond:
            record = self._records.get(context)
            if record is None or self._closed:
                return
            record.in_use = False
            self._free.append(record)
            self._cond.notify()

    async def discard(self, context: Any, session_id: str | None = None) -> None:
        """Close *context* and stop handing it out (used after a page failure)."""
        async with self._cond:
            record = self._records.pop(context, None)
            if record is not None and record in self._free:
                self._free.remove(record)
            if session_id is not None and self._sessions.get(session_id) is context:
                del self._sessions[session_id]
                self._session_options.pop(session_id, None)
            self._cond.notify()
        await _close_quietly(context)

    async def reap_idle(self) -> int:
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

    async def _reap_loop(self) -> None:
        interval = max(1.0, min(self.context_idle_timeout / 2.0, 15.0))
        while True:
            await asyncio.sleep(interval)
            await self.reap_idle()

    async def _new_context(self, context_kwargs: dict[str, Any] | None = None) -> Any:
        browser = await self.start()
        context = await browser.new_context(**{**self.context_kwargs, **(context_kwargs or {})})
        try:
            add_init_script = getattr(context, 'add_init_script', None)
            if self.init_scripts:
                if not callable(add_init_script):
                    raise NotConfigured(
                        'PLAYWRIGHT_INIT_SCRIPTS needs a browser context with add_init_script(), '
                        'which this Playwright does not have')
                for script in self.init_scripts:
                    await add_init_script(script)
        except BaseException:
            await _close_quietly(context)
            raise
        return context

    def stats(self) -> dict[str, bool | int]:
        """Snapshot of the pool state, for logging and tests."""
        return {
            'connected': self.connected,
            'pooled': len(self._records),
            'idle': len(self._free),
            'one_off': sum(1 for record in self._records.values() if record.one_off),
            'sessions': len(self._sessions),
        }
