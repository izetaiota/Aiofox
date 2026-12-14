"""What the pipelines that store items in a database share: the buffering,
the periodic flush, and what becomes of a batch the database does not take.

See ``doc/databases.md``.
"""
from __future__ import annotations

import asyncio
import base64
import datetime
import decimal
import fractions
import math
import re
from collections.abc import Mapping
from typing import TYPE_CHECKING, Any

from aiofox.utils.log import logger as _module_logger

if TYPE_CHECKING:
    from aiofox.spider import Spider

# datetime is a subclass of date: the two are told apart by the order here
_TEXT_TYPES = (datetime.datetime, datetime.date, datetime.time)
# a lone surrogate is not text (it comes out of the JSON a broken API sends):
# no encoding can hold it, it becomes U+FFFD
_LONE_SURROGATE = re.compile('[\ud800-\udfff]')


def document_of(item: Any) -> dict[str, Any]:
    """*item* as the document a database is given: a dict whose values are
    text, numbers, booleans, ``None``, lists and nested documents.

    A date or a time becomes its ISO 8601 text, a :class:`~decimal.Decimal`
    and a fraction their text, bytes their base64 text, a set a list sorted by
    its text. Anything else is written as ``str()`` gives it. A number that is
    not finite (NaN, infinity) becomes its text too: JSON has no way to say it.
    A lone surrogate in a string becomes U+FFFD.
    """
    return {str(name): value_of(value) for name, value in dict(item).items()}


def value_of(value: Any) -> Any:
    """One value the way :func:`document_of` writes it."""
    if value is None or isinstance(value, (bool, int)):
        return value
    if isinstance(value, str):
        return _LONE_SURROGATE.sub('\ufffd', value) if _LONE_SURROGATE.search(value) else value
    if isinstance(value, float):
        return value if math.isfinite(value) else str(value)
    if isinstance(value, (decimal.Decimal, fractions.Fraction)):
        return str(value)
    if isinstance(value, _TEXT_TYPES):
        return value.isoformat()
    if isinstance(value, (bytes, bytearray, memoryview)):
        return base64.b64encode(bytes(value)).decode('ascii')
    if isinstance(value, Mapping):
        return {str(name): value_of(inner) for name, inner in value.items()}
    if isinstance(value, (list, tuple)):
        return [value_of(inner) for inner in value]
    if isinstance(value, (set, frozenset)):
        return [value_of(inner) for inner in sorted(value, key=str)]
    return str(value)


class BufferedPipeline:
    """An item pipeline that writes to a database in batches.

    Items are held back until ``batch_size`` of them arrived, then written in
    one go; what is waiting is written every ``flush_interval`` seconds, and
    when the spider closes. A batch the database does not take is counted
    (``<name>_error_count``) and kept for the next flush: a database that is
    down for a moment costs a delay, not the items. What is still not written
    when the spider closes is said in the log.

    A subclass gives the store and the ``name`` its stats are counted under
    (``<name>_count``: the items written; ``<name>_flush_count``). The store
    has ``open()``, ``write(documents)`` and ``close()``, all synchronous:
    they run in a worker thread. ``write`` stores the batch whole or raises
    (nothing can be counted on then, and the batch is written again next
    time); it returns how many documents the database refused for good, by
    name: those are given up. ``open()`` raising means the database cannot be
    used: the crawl does not start.

    A store may add ``refuses(exc)``, saying whether an error raised by
    ``write`` means the database will never take that batch as it is without
    naming the document to blame (one document more than it holds, a batch
    more than one command may carry). Such a batch is written in two halves,
    and those again, until a half is taken: what is still refused next to a
    half that was taken is given up, and when neither half is the batch is
    not to blame and the error stands. On any other error the rest is left
    for the next flush.
    """

    name = 'store'
    # injected on the class by the aiofox.inject.object_ref metaclass
    logger: Any

    def __init__(self, store: Any, stats: Any = None, batch_size: int = 100,
                 flush_interval: float = 5.0, max_buffer_size: int = 0) -> None:
        self.store = store
        self.stats = stats
        self.batch_size = max(1, int(batch_size))
        self.flush_interval = max(0.0, float(flush_interval))
        self.max_buffer_size = max(0, int(max_buffer_size)) or max(self.batch_size * 100, 10000)
        self.logger = getattr(self, 'logger', None) or _module_logger
        self.buffer: list[dict[str, Any]] = []
        # one flush at a time: the batch is taken out of the buffer under it
        self._flushing = asyncio.Lock()
        # set when the spider closes: the flush on a timer ends after the one it is in
        self._stop = asyncio.Event()
        self._task: asyncio.Task[None] | None = None

    async def process_item(self, item: Any, spider: Spider) -> Any:
        self.buffer.append(document_of(item))
        if len(self.buffer) >= self.batch_size:
            await self.flush(spider)
        if len(self.buffer) > self.max_buffer_size:
            overflow = len(self.buffer) - self.max_buffer_size
            del self.buffer[:overflow]
            self._count(f'{self.name}_error_count', overflow)
            self.logger.error(
                "Buffer full ({limit}) in {name}; dropped {dropped} oldest item(s)",
                **{'limit': self.max_buffer_size, 'name': self.name, 'dropped': overflow},
                extra={'spider': spider},
            )
        return item

    async def open_spider(self, spider: Spider) -> None:
        # before anything is crawled: a database that cannot be used stops the crawl here
        try:
            await asyncio.to_thread(self.store.open)
        except Exception as exc:
            self.logger.error("The {name} pipeline cannot use its database: {exc}",
                              **{'name': self.name, 'exc': exc}, extra={'spider': spider})
            raise
        if self.flush_interval:
            self._task = asyncio.create_task(self._keep_flushing(spider))

    async def close_spider(self, spider: Spider) -> None:
        if self._task is not None:
            # not cancelled: a write the timer's flush is in the middle of is let to end, and counted
            self._stop.set()
            await asyncio.gather(self._task, return_exceptions=True)
        await self.flush(spider)
        if self.buffer:
            self.logger.error("{count} item(s) were not written to {name}",
                              **{'count': len(self.buffer), 'name': self.name},
                              extra={'spider': spider})
        await asyncio.to_thread(self.store.close)

    async def flush(self, spider: Spider) -> None:
        """Write what is waiting, in one batch."""
        async with self._flushing:
            if not self.buffer:
                return
            batch, self.buffer = self.buffer, []
            try:
                given_up, waiting = await self._write(batch, spider)
            except Exception:
                # back in front of what arrived meanwhile: the next flush tries again
                self.buffer[:0] = batch
                self._count(f'{self.name}_error_count')
                self.logger.exception("Could not write {count} item(s) to {name}; they are kept for the next try",
                                      **{'count': len(batch), 'name': self.name},
                                      extra={'spider': spider})
                return
            # in front of what arrived meanwhile: the next flush tries these first
            self.buffer[:0] = waiting
            written = len(batch) - len(waiting) - given_up
            if written or given_up:
                self._count(f'{self.name}_flush_count')
            self._count(f'{self.name}_count', written)
            if waiting:
                self._count(f'{self.name}_error_count')
            if given_up:
                self._count(f'{self.name}_error_count')
                self.logger.error("{lost} item(s) were refused by {name}; they are given up",
                                  **{'lost': given_up, 'name': self.name}, extra={'spider': spider})

    async def _write(self, batch: list[dict[str, Any]], spider: Spider) -> tuple[int, list[dict[str, Any]]]:
        """Give *batch* to the store: return how many documents were given up
        and which ones are still to be written. Raising means none was."""
        try:
            return int(await asyncio.to_thread(self.store.write, batch) or 0), []
        except Exception as exc:
            if len(batch) < 2 or not self._refuses(exc):
                raise
        middle = len(batch) // 2
        parts = (batch[:middle], batch[middle:])
        # per half: (given up, still waiting), or the error that stopped it
        outcomes: list[Any] = []
        for part in parts:
            try:
                outcomes.append(await self._write(part, spider))
            except Exception as exc:
                outcomes.append(exc)
                # the database failed on the way: nothing more is asked of it now
                if not self._refuses(exc):
                    break
            else:
                if outcomes[-1][1]:
                    break
        errors = [outcome for outcome in outcomes if isinstance(outcome, Exception)]
        if len(errors) == len(outcomes):
            # neither half was taken: the batch is not to blame, or nobody can tell
            raise next((error for error in errors if not self._refuses(error)), errors[0])
        given_up, waiting = 0, []
        for index, (part, outcome) in enumerate(zip(parts, outcomes)):
            stopped = False
            if isinstance(outcome, Exception):
                if self._refuses(outcome):
                    # next to a half that was taken: these are what the database will not have
                    given_up += len(part)
                    self.logger.error("The database will not take {count} item(s) of {name}: {exc}",
                                      **{'count': len(part), 'name': self.name, 'exc': outcome},
                                      extra={'spider': spider})
                else:
                    waiting.extend(part)
                    stopped = True
                    try:
                        raise outcome
                    except Exception:
                        self.logger.exception(
                            "Could not write {count} item(s) to {name}; they are kept for the next try",
                            **{'count': len(part), 'name': self.name}, extra={'spider': spider})
            else:
                given_up += outcome[0]
                waiting.extend(outcome[1])
                stopped = bool(outcome[1])
            if stopped:
                # the halves after it were not tried
                waiting.extend(document for later in parts[index + 1:] for document in later)
                break
        return given_up, waiting

    def _refuses(self, exc: Exception) -> bool:
        """Whether the store says the database will never take the batch as it is."""
        refuses = getattr(self.store, 'refuses', None)
        return bool(refuses(exc)) if callable(refuses) else False

    async def _keep_flushing(self, spider: Spider) -> None:
        while True:
            try:
                await asyncio.wait_for(self._stop.wait(), self.flush_interval)
            except TimeoutError:
                await self.flush(spider)
            else:
                return

    def _count(self, key: str, count: int = 1) -> None:
        if self.stats is not None and count:
            self.stats.inc_value(key, count=count, spider=None)
