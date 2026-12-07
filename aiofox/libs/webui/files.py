"""The files a job is made of: what the crawl that reports writes and the UI that reads agree on.

A job is one directory. ``job.json`` says what the job is, ``status.json`` how it is going,
``items.jsonl`` and ``log.txt`` what it produced, and ``STOP`` (written by the UI) ends it.
"""
from __future__ import annotations

import json
import os
import re
import tempfile
import time
import uuid
from collections.abc import Callable
from contextlib import suppress
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, TextIO

JOB_FILE = 'job.json'  # what the job is: its spider, when it started, how it was started
STATUS_FILE = 'status.json'  # the latest snapshot of the crawl, replaced as a whole
ITEMS_FILE = 'items.jsonl'  # the latest items, one JSON document per line
LOG_FILE = 'log.txt'  # what the crawl wrote to its output, or its log
STOP_FILE = 'STOP'  # laid into the directory by the UI: the crawl ends as it does on Ctrl+C

UI_SOURCE = 'ui'  # a job the Web UI started
EXTERNAL_SOURCE = 'external'  # a crawl started anywhere else, that reports to the same directory


def new_job_id(spider: str) -> str:
    """A name for the directory of a crawl: when it started, which spider, and enough
    randomness for two crawls of one spider that start in the same second."""
    safe = re.sub(r'[^0-9A-Za-z_-]+', '_', spider).strip('_')[:40] or 'spider'
    return f'{time.strftime("%Y%m%d-%H%M%S")}-{safe}-{uuid.uuid4().hex[:4]}'


def now() -> str:
    """The moment, the way the job files carry it: UTC, to the millisecond."""
    return datetime.now(timezone.utc).isoformat(timespec='milliseconds')


def jsonable(value: Any) -> Any:
    """What JSON makes of a value it cannot carry as it is: stats hold times, and items
    whatever the spider put in them."""
    if isinstance(value, datetime):
        return value.isoformat()
    if isinstance(value, os.PathLike):
        return os.fspath(value)
    if isinstance(value, (set, frozenset, tuple)):
        return [jsonable(item) for item in value]
    if isinstance(value, bytes):
        return value.decode('utf-8', 'replace')
    return str(value)


def replace_file(path: Path, write: Callable[[TextIO], None]) -> None:
    """Write ``path`` through a temporary file in the same directory, so that a reader
    never sees it half written."""
    fd, tmp_path = tempfile.mkstemp(dir=path.parent, prefix=path.name + '.', suffix='.tmp')
    try:
        with os.fdopen(fd, 'w', encoding='utf-8') as f:
            write(f)
            f.flush()
            os.fsync(f.fileno())
        os.replace(tmp_path, path)
    except BaseException:
        with suppress(OSError):
            os.remove(tmp_path)
        raise


def write_json(path: Path, data: Any) -> None:
    replace_file(path, lambda f: json.dump(data, f, ensure_ascii=False, indent=2, default=jsonable))


def read_json(path: Path) -> Any:
    """What ``write_json`` left in ``path``; ``None`` when there is no such file (yet) or
    it cannot be read."""
    try:
        with open(path, encoding='utf-8') as f:
            return json.load(f)
    except (OSError, ValueError):
        return None
