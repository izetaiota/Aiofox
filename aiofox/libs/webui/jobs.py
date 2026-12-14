"""The jobs of the Web UI: the crawls it starts or takes in, what each of them writes, and
how they end.

A job is one directory under ``WEB_JOBS_DIR`` (see :mod:`aiofox.libs.webui.files`). The
UI starts a crawl as ``python -m aiofox run`` in the project directory and waits for its
process; a crawl started anywhere else reports into a directory of its own, which the UI
takes in. The UI reads the directories back for its pages, half a second behind a crawl
and never in its way.
"""

from __future__ import annotations

import asyncio
import codecs
import ctypes
import dataclasses
import json
import os
import re
import shutil
import signal
import subprocess
import sys
import time
from collections import deque
from collections.abc import Coroutine, Mapping
from ctypes import wintypes
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Any

from aiofox.libs.webui import files
from aiofox.libs.webui.files import (
    EXTERNAL_SOURCE, ITEMS_FILE, JOB_FILE, LOG_FILE, STATUS_FILE, STOP_FILE, UI_SOURCE,
)

RUNNING = 'running'
FINISHED = 'finished'
FAILED = 'failed'
STOPPED = 'stopped'
ENDED = (FINISHED, FAILED, STOPPED)

LOG_LINES = 2000  # log lines of a running job held in memory, for the pages that come back for more
LOG_TAIL = 500  # log lines a page holds
ITEMS = 200  # items held in memory (the crawl keeps as many, see WEB_REPORT_ITEMS)
POLL_INTERVAL = 0.5  # seconds between two looks at what the running jobs wrote
CHUNK = 1 << 20  # bytes read of a file per look, so that a huge log cannot hold up the others
TAIL_BYTES = 256 * 1024  # bytes of the end of a file that are read for a job that is over
SPIDER_CACHE_SECONDS = 5.0  # how long the list of the spiders stands
ESCALATE_GRACE = 5.0  # seconds a crawl gets to end after each way of insisting
ZOMBIE_GRACE = 30.0  # seconds a closed crawl's process may linger before its job counts as over
SCAN_INTERVAL = 2.0  # seconds between two looks through the directory for crawls that started elsewhere

LOG_LEVELS = ('DEBUG', 'INFO', 'WARNING', 'ERROR', 'CRITICAL')
COLOR_CODE = re.compile(r'\x1b\[[0-9;?]*[A-Za-z]')  # what colors a terminal; a log has no use for it
COUNTS = ('pages', 'items', 'item_dropped', 'failed')

if sys.platform == 'win32':
    _kernel32 = ctypes.WinDLL('kernel32', use_last_error=True)
    _open_process = _kernel32.OpenProcess
    _open_process.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
    _open_process.restype = wintypes.HANDLE
    _wait_for_process = _kernel32.WaitForSingleObject
    _wait_for_process.argtypes = [wintypes.HANDLE, wintypes.DWORD]
    _wait_for_process.restype = wintypes.DWORD
    _close_handle = _kernel32.CloseHandle
    _close_handle.argtypes = [wintypes.HANDLE]
    _close_handle.restype = wintypes.BOOL
    SYNCHRONIZE = 0x00100000
    WAIT_TIMEOUT = 0x00000102


def pid_alive(pid: int) -> bool:
    """Whether a process with that id runs at the moment (ids are used again, so this is a hint)."""
    if pid <= 0:
        return False
    if sys.platform == 'win32':
        # os.kill(pid, 0) is no option here: it opens the process with every right, and that
        # fails for a process that runs under another account
        handle = _open_process(SYNCHRONIZE, False, pid)
        if not handle:
            return False
        try:
            return _wait_for_process(handle, 0) == WAIT_TIMEOUT
        finally:
            _close_handle(handle)
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    except OSError:
        return False
    return True


class JobError(Exception):
    """A request about a job that cannot be carried out."""


class JobNotFound(JobError):
    def __init__(self, job_id: str) -> None:
        super().__init__(f'no such job: {job_id}')


class JobNotRunning(JobError):
    def __init__(self, job_id: str) -> None:
        super().__init__(f'the job is not running: {job_id}')


class JobStillRunning(JobError):
    def __init__(self, job_id: str) -> None:
        super().__init__(f'the job is still running: {job_id}')


@dataclass
class Job:
    """How a job was started and how it stands; ``job.json`` holds it."""

    id: str
    spider: str
    source: str
    started: str
    state: str = RUNNING
    pid: int | None = None
    ended: str | None = None
    exit_code: int | None = None
    args: dict[str, str] = field(default_factory=dict)
    settings: dict[str, str] = field(default_factory=dict)
    loglevel: str | None = None
    command: list[str] = field(default_factory=list)  # as shown to the user: aiofox run ...
    argv: list[str] = field(default_factory=list)  # the command line of a crawl started elsewhere, as its interpreter got it
    cwd: str | None = None
    counts: dict[str, Any] | None = None  # its last numbers, kept once it is over

    def to_dict(self) -> dict[str, Any]:
        return dataclasses.asdict(self)

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> Job:
        """The job a ``job.json`` describes, with its defaults where the file is missing something."""
        get = data.get
        state = get('state')
        counts = get('counts')
        job = cls(
            id=str(get('id', '')),
            spider=str(get('spider', '')),
            source=UI_SOURCE if get('source') == UI_SOURCE else EXTERNAL_SOURCE,
            started=str(get('started', '')),
            state=state if state in ENDED else RUNNING,
            pid=get('pid') if isinstance(get('pid'), int) else None,
            ended=str(get('ended')) if get('ended') else None,
            exit_code=get('exit_code') if isinstance(get('exit_code'), int) else None,
            loglevel=str(get('loglevel')) if get('loglevel') else None,
            cwd=str(get('cwd')) if get('cwd') else None,
            counts=dict(counts) if isinstance(counts, dict) else None,
        )
        for name in ('args', 'settings'):
            value = get(name)
            setattr(job, name, dict(value) if isinstance(value, dict) else {})
        for name in ('command', 'argv'):
            value = get(name)
            setattr(job, name, [str(item) for item in value] if isinstance(value, list) else [])
        return job


_NAME = re.compile(r'[A-Za-z_][A-Za-z0-9_.-]*')


def _pairs(name: str, values: Any) -> dict[str, str]:
    """``-a`` and ``-s`` values as the command line takes them: a name and its value as text."""
    if values is None:
        return {}
    if not isinstance(values, Mapping):
        raise ValueError(f'{name} must be an object of names and values')
    pairs: dict[str, str] = {}
    for key, value in values.items():
        if not isinstance(key, str) or not _NAME.fullmatch(key):
            raise ValueError(f'{name} has a bad name: {key!r}')
        if value is not None:
            pairs[key] = str(value)
    return pairs


class _Reader:
    """Reads a file forward from where it stopped last time, however big it grows."""

    def __init__(self) -> None:
        self.reset()

    def reset(self) -> None:
        self.offset = 0
        self.tail = ''
        self.decoder = codecs.getincrementaldecoder('utf-8')('replace')

    def seek_end(self, path: Path) -> None:
        self.reset()
        try:
            self.offset = path.stat().st_size
        except OSError:
            self.offset = 0

    def read(self, path: Path, limit: int) -> tuple[list[str], bool]:
        """The lines added to the file since last time; the flag says the file was written anew."""
        try:
            with open(path, 'rb') as handle:
                size = os.fstat(handle.fileno()).st_size
                rewritten = size < self.offset
                if rewritten:
                    self.reset()
                if size == self.offset:
                    return [], False
                handle.seek(self.offset)
                chunk = handle.read(limit)
        except OSError:
            return [], False
        self.offset += len(chunk)
        *lines, self.tail = (self.tail + self.decoder.decode(chunk)).split('\n')
        return [COLOR_CODE.sub('', line).rstrip('\r') for line in lines], rewritten

    def read_all(self, path: Path) -> list[str]:
        """Everything the file holds by now, as lines; reading goes on from its end."""
        lines: list[str] = []
        while part := self.read(path, CHUNK)[0]:
            lines.extend(part)
        return lines


def _tail_lines(path: Path) -> str:
    """The end of a text file, cut at a line break."""
    try:
        with open(path, 'rb') as handle:
            size = os.fstat(handle.fileno()).st_size
            if size > TAIL_BYTES:
                handle.seek(size - TAIL_BYTES)
                handle.readline()  # the line that was cut in the middle
            return handle.read().decode('utf-8', 'replace')
    except OSError:
        return ''


def _count_lines(path: Path) -> int:
    count = 0
    try:
        with open(path, 'rb') as handle:
            while chunk := handle.read(CHUNK):
                count += chunk.count(b'\n')
    except OSError:
        return 0
    return count


def _load_items(lines: list[str]) -> list[dict[str, Any]]:
    items = []
    for line in lines:
        try:
            item = json.loads(line)
        except ValueError:
            continue  # not an item: the line was not written by the reporter
        if isinstance(item, dict):
            items.append(item)
    return items


def _local_date(stamp: str) -> str | None:
    """The day a job's timestamp fell on, as days are counted where the UI runs."""
    try:
        return datetime.fromisoformat(stamp).astimezone().date().isoformat()
    except ValueError:
        return None


class JobLive:
    """What a job wrote lately, in memory: the pages and the streams read this, not the disk."""

    def __init__(self) -> None:
        self._log = _Reader()
        self._items = _Reader()
        self.lines: deque[str] = deque(maxlen=LOG_LINES)
        self.items: deque[dict[str, Any]] = deque(maxlen=ITEMS)
        self.line_count = 0  # lines of the log read so far
        self.item_count = 0  # items read so far
        self.status: dict[str, Any] | None = None  # the latest snapshot
        self.readers: set[asyncio.Queue[None]] = set()  # woken whenever something new arrives

    def subscribe(self) -> asyncio.Queue[None]:
        queue: asyncio.Queue[None] = asyncio.Queue(maxsize=1)
        self.readers.add(queue)
        return queue

    def unsubscribe(self, queue: asyncio.Queue[None]) -> None:
        self.readers.discard(queue)

    def wake(self) -> None:
        for queue in self.readers:
            if queue.empty():
                queue.put_nowait(None)

    def poll(self, directory: Path) -> bool:
        """Read what the job added since last time; say whether there is something new."""
        changed = False
        lines, _ = self._log.read(directory / LOG_FILE, CHUNK)
        if lines:
            self.lines.extend(lines)
            self.line_count += len(lines)
            changed = True
        lines, rewritten = self._items.read(directory / ITEMS_FILE, CHUNK)
        if rewritten:
            # the crawl keeps the latest items by writing their file anew from them (see the
            # reporter): those keep their numbers here, and only what the file adds is news
            self._items.reset()
            fresh = _load_items(self._items.read_all(directory / ITEMS_FILE))
            old = list(self.items)
            kept = 0  # how many of the file's items were read before it was written anew
            for size in range(min(len(old), len(fresh)), 0, -1):
                if old[-size:] == fresh[:size]:
                    kept = size
                    break
            self.items = deque(fresh, maxlen=ITEMS)
            new = fresh[kept:]
            self.item_count += len(new)
            changed = changed or bool(new)
        else:
            items = _load_items(lines)
            if items:
                self.items.extend(items)
                self.item_count += len(items)
                changed = True
        status = files.read_json(directory / STATUS_FILE)
        if status is not None and status != self.status:
            self.status = status
            changed = True
        return changed

    def seek_end(self, directory: Path) -> None:
        """Stand at the end of what a job that is over wrote, keeping only its last lines and items."""
        for reader, name in ((self._log, LOG_FILE), (self._items, ITEMS_FILE)):
            path = directory / name
            reader.seek_end(path)
            lines = COLOR_CODE.sub('', _tail_lines(path)).splitlines()
            if name == LOG_FILE:
                self.lines.extend(lines[-LOG_TAIL:])
                self.line_count = _count_lines(path)
            else:
                items = _load_items(lines)
                self.items.extend(items[-ITEMS:])
                self.item_count = _count_lines(path)
        self.poll(directory)

    def trim(self) -> None:
        """Keep the tail only: the job is over, and nobody reads its log in pieces any more."""
        if len(self.lines) > LOG_TAIL:
            self.lines = deque(list(self.lines)[-LOG_TAIL:], maxlen=LOG_LINES)

    def lines_after(self, first: int) -> tuple[int, int, list[str]]:
        """The log lines from ``first`` on that are still held: their first number (later than
        asked for, should the lines asked for be gone), how many were read, and the lines."""
        return self._after(self.lines, self.line_count, first)

    def items_after(self, first: int) -> tuple[int, int, list[dict[str, Any]]]:
        return self._after(self.items, self.item_count, first)

    @staticmethod
    def _after(held: deque, count: int, first: int) -> tuple[int, int, list[Any]]:
        oldest = count - len(held)
        first = min(max(first, oldest), count)
        return first, count, list(held)[first - oldest:]


class JobManager:
    """Starts crawls, follows what they write, and remembers how they ended."""

    def __init__(
        self,
        directory: Path,
        project: Path,
        *,
        keep: int = 100,
        stop_timeout: float = 10.0,
        poll_interval: float = POLL_INTERVAL,
        python: str = sys.executable,
        env: Mapping[str, str] | None = None,
    ) -> None:
        self.directory = directory
        self.project = project
        self.keep = keep
        self.stop_timeout = stop_timeout
        self.poll_interval = poll_interval
        self.python = python
        self.env = dict(os.environ if env is None else env)
        self.jobs: dict[str, Job] = {}
        self.live: dict[str, JobLive] = {}
        self.processes: dict[str, asyncio.subprocess.Process] = {}  # those the UI started
        self.stopping: set[str] = set()  # asked to stop, not over yet
        self.closed_at: dict[str, float] = {}  # when a closed crawl was first seen to be over
        self.scanned = time.monotonic()  # when the directory was last looked through for new jobs
        self.starting: set[str] = set()  # jobs being started: a look through the directory leaves them to start()
        self.tasks: set[asyncio.Task[None]] = set()
        self.spider_cache: tuple[float, tuple[tuple[str, ...], str | None]] | None = None
        self.spider_task: asyncio.Task[tuple[tuple[str, ...], str | None]] | None = None

    # -- following -------------------------------------------------------------------

    async def watch(self) -> None:
        """Look after the jobs until cancelled; ``load`` goes first."""
        while True:
            self.tick()
            if time.monotonic() - self.scanned >= SCAN_INTERVAL:
                self.scan()
            await asyncio.sleep(self.poll_interval)

    def load(self) -> None:
        """Take in the directories that are there: the crawls still running are followed again."""
        self.jobs.clear()
        self.live.clear()
        self.closed_at.clear()
        for path in sorted(self.directory.glob(f'*/{JOB_FILE}')):
            job = self._read_job(path)
            if job is None:
                continue
            self.jobs[job.id] = job
            if job.state == RUNNING and self._over(job):
                self._settle(job, None)
        self._prune()
        self.scanned = time.monotonic()

    def scan(self) -> list[Job]:
        """Take in the crawls that started elsewhere since the directory was last looked through:
        one that reports here makes a directory of its own and says what it is in its ``job.json``.
        Say which jobs were taken in."""
        self.scanned = time.monotonic()
        taken: list[Job] = []
        for path in sorted(self.directory.glob(f'*/{JOB_FILE}')):
            job_id = path.parent.name
            if job_id in self.jobs or job_id in self.starting:
                continue
            job = self._read_job(path)
            if job is None:
                continue  # no job, or not written to the end yet: it may well be there next time
            self.jobs[job_id] = job
            taken.append(job)
            if job.state == RUNNING and self._over(job):
                self._settle(job, None)  # over before it was ever seen: nothing more will be said of it
        if taken:
            self._prune()
        return taken

    @staticmethod
    def _read_job(path: Path) -> Job | None:
        """The job a directory's ``job.json`` describes; ``None`` if it is no job of this directory."""
        data = files.read_json(path)
        if not isinstance(data, dict) or data.get('id') != path.parent.name or not data.get('spider'):
            return None
        return Job.from_dict(data)

    def tick(self) -> None:
        """One look at the running jobs: what they wrote, and whether any is over."""
        settled = False
        for job in list(self.jobs.values()):
            if job.state != RUNNING:
                continue
            live = self.follow(job)
            if live.poll(self.directory / job.id):
                live.wake()
            if job.id not in self.processes and self._over(job):
                self._settle(job, None)
                settled = True
        if settled:
            self._prune()

    def follow(self, job: Job) -> JobLive:
        """The job's lines, items and snapshot, read from its directory now if this is the first time."""
        live = self.live.get(job.id)
        if live is None:
            live = self.live[job.id] = JobLive()
            if job.state in ENDED:
                live.seek_end(self.directory / job.id)
            else:
                live.poll(self.directory / job.id)
        return live

    def _over(self, job: Job) -> bool:
        """Of a crawl the UI does not wait for: whether it is over, as its files and its process say."""
        live = self.live.get(job.id)
        status = live.status if live is not None else None
        if status is None:
            data = files.read_json(self.directory / job.id / STATUS_FILE)
            status = data if isinstance(data, dict) else None
        pid = (status or {}).get('pid') or job.pid
        if pid is None:
            return True  # nothing will say any more of it
        try:
            alive = pid_alive(int(pid))
        except (TypeError, ValueError):
            alive = False
        if not alive:
            return True
        if (status or {}).get('state') != 'closed':
            return False
        # closed, and its process has not gone yet: it may be one that was not waited for
        seen = self.closed_at.setdefault(job.id, time.monotonic())
        return time.monotonic() - seen > ZOMBIE_GRACE

    def _settle(self, job: Job, exit_code: int | None) -> None:
        """Write down how a job ended, going by what was asked of it, its exit code and its snapshot."""
        status = self.status(job)
        reason = status.get('reason')
        if job.id in self.stopping:
            job.state = STOPPED
        elif exit_code not in (None, 0):
            job.state = FAILED
        elif reason == 'finished':
            job.state = FINISHED
        elif reason == 'shutdown':
            job.state = STOPPED
        else:
            job.state = FAILED
        job.exit_code = exit_code
        # when the crawl said it was over, which is also what stands for a job found over later
        updated = status.get('updated')
        job.ended = updated if isinstance(updated, str) and updated else files.now()
        summary = status.get('summary') or {}
        job.counts = {key: summary.get(key, 0) for key in COUNTS}
        self.stopping.discard(job.id)
        self.closed_at.pop(job.id, None)
        self._save(job)
        try:
            (self.directory / job.id / STOP_FILE).unlink(missing_ok=True)
        except OSError:
            pass
        live = self.live.get(job.id)
        if live is not None:
            live.trim()

    # -- starting, stopping ----------------------------------------------------------

    async def start(
        self,
        spider: str,
        args: Mapping[str, Any] | None = None,
        settings: Mapping[str, Any] | None = None,
        loglevel: str | None = None,
    ) -> Job:
        """Run a spider as the command line would, in a process of its own that reports into a new job."""
        if not spider or not _NAME.fullmatch(spider):
            raise ValueError(f'bad spider name: {spider!r}')
        pairs_args = _pairs('args', args)
        pairs_settings = _pairs('settings', settings)
        if loglevel is not None:
            loglevel = loglevel.upper()  # the command line knows its levels by their upper-case names only
            if loglevel not in LOG_LEVELS:
                raise ValueError(f'bad log level: {loglevel!r}')
        job_id = files.new_job_id(spider)
        directory = self.directory / job_id
        job = Job(id=job_id, spider=spider, source=UI_SOURCE, started=files.now(), args=pairs_args,
                  settings=pairs_settings, loglevel=loglevel, cwd=str(self.project))
        argv = [self.python, '-m', 'aiofox', 'run', spider]
        job.command = ['aiofox', 'run', spider]
        for option, pairs in (('-a', pairs_args), ('-s', pairs_settings)):
            for key, value in pairs.items():
                argv += [option, f'{key}={value}']
                job.command += [option, f'{key}={value}']
        for key, value in (('WEB_REPORT_DIR', str(self.directory)), ('WEB_REPORT_ID', job_id),
                           ('WEB_REPORT_LOG', '0')):
            argv += ['-s', f'{key}={value}']  # not shown: the job directory is this UI's business
        if loglevel:
            argv += ['-L', loglevel]
            job.command += ['-L', loglevel]
        self.starting.add(job_id)  # a look through the directory meanwhile leaves this one to start()
        try:
            try:
                directory.mkdir(parents=True)
                self._save(job)
            except OSError as exc:
                raise JobError(f'the job directory cannot be written: {exc}') from exc
            with open(directory / LOG_FILE, 'ab') as log:
                options: dict[str, Any] = {'start_new_session': True}
                if sys.platform == 'win32':
                    # a group of its own: Ctrl+C in the console of the UI is not meant for the crawls
                    options = {'creationflags': subprocess.CREATE_NEW_PROCESS_GROUP}
                # the log goes straight into the file: the crawl goes on writing it should the UI end
                try:
                    process = await asyncio.create_subprocess_exec(
                        *argv, cwd=self.project, stdin=asyncio.subprocess.DEVNULL, stdout=log,
                        stderr=asyncio.subprocess.STDOUT, env=self._child_env(), **options)
                except OSError as exc:
                    self.jobs[job_id] = job
                    self._settle(job, None)
                    raise JobError(f'the crawl could not start: {exc}') from exc
        finally:
            self.starting.discard(job_id)
        job.pid = process.pid
        self.jobs[job_id] = job
        self.processes[job_id] = process
        self.live[job_id] = JobLive()
        self._save(job)
        self._spawn(self._wait(job, process))
        return job

    def _child_env(self) -> dict[str, str]:
        env = dict(self.env)
        env['PYTHONIOENCODING'] = 'utf-8'  # its log is a file here, whatever the console takes
        env['PYTHONUNBUFFERED'] = '1'  # and the file is read while it is written
        env['NO_COLOR'] = '1'  # a file takes no colors, whatever TERM says (as loguru reads it on Windows)
        return env

    async def _wait(self, job: Job, process: asyncio.subprocess.Process) -> None:
        exit_code = await process.wait()
        self.processes.pop(job.id, None)
        live = self.follow(job)
        live.poll(self.directory / job.id)
        self._settle(job, exit_code)
        self._prune()
        live.wake()

    def _spawn(self, coroutine: Coroutine[Any, Any, None]) -> None:
        task = asyncio.create_task(coroutine)
        self.tasks.add(task)
        task.add_done_callback(self.tasks.discard)

    async def stop(self, job_id: str) -> Job:
        """End a crawl as Ctrl+C does: it sees the stop file within half a second and closes its spider."""
        job = self.get(job_id)
        if job.state != RUNNING:
            raise JobNotRunning(job_id)
        if job.id not in self.stopping:
            try:
                (self.directory / job_id / STOP_FILE).touch()
            except OSError as exc:
                raise JobError(f'cannot write the stop file: {exc}') from exc
            self.stopping.add(job_id)
            process = self.processes.get(job_id)
            # one started elsewhere is not this UI's to signal: the stop file is all there is to it
            if process is not None:
                self._spawn(self._escalate(job_id, process))
        return job

    async def _escalate(self, job_id: str, process: asyncio.subprocess.Process) -> None:
        """A crawl that does not end on the stop file in time is interrupted, then terminated, then killed."""
        await asyncio.sleep(self.stop_timeout)
        if process.returncode is not None or job_id not in self.stopping:
            return
        for insist in (self._interrupt, self._terminate, self._kill):
            try:
                insist(process)
            except (ProcessLookupError, OSError):
                return
            try:
                await asyncio.wait_for(process.wait(), ESCALATE_GRACE)
                return
            except TimeoutError:
                continue

    @staticmethod
    def _interrupt(process: asyncio.subprocess.Process) -> None:
        if sys.platform == 'win32':  # the Ctrl-Break of the group of its own, which is Ctrl+C to a crawl
            process.send_signal(signal.CTRL_BREAK_EVENT)
        else:
            process.send_signal(signal.SIGINT)

    @staticmethod
    def _terminate(process: asyncio.subprocess.Process) -> None:
        process.terminate()

    @staticmethod
    def _kill(process: asyncio.subprocess.Process) -> None:
        process.kill()

    async def rerun(self, job_id: str) -> Job:
        """Run a job again, as it was run."""
        job = self.get(job_id)
        if job.source != UI_SOURCE:
            raise JobError('only a job started from here can be run again')
        return await self.start(job.spider, job.args, job.settings, job.loglevel)

    def delete(self, job_id: str) -> None:
        """Remove a job that is over, with its directory."""
        job = self.get(job_id)
        if job.state == RUNNING:
            raise JobStillRunning(job_id)
        shutil.rmtree(self.directory / job_id, ignore_errors=True)
        self.jobs.pop(job_id, None)
        self.live.pop(job_id, None)
        self.closed_at.pop(job_id, None)

    def clear(self) -> int:
        """Remove the jobs that are over; say how many."""
        ended = [job.id for job in self.jobs.values() if job.state != RUNNING]
        for job_id in ended:
            self.delete(job_id)
        return len(ended)

    def _prune(self) -> None:
        ended = sorted((job for job in self.jobs.values() if job.state != RUNNING),
                       key=lambda job: job.ended or job.started, reverse=True)
        for job in ended[max(self.keep, 0):]:
            self.delete(job.id)

    # -- what the pages show ---------------------------------------------------------

    def get(self, job_id: str) -> Job:
        try:
            return self.jobs[job_id]
        except KeyError:
            raise JobNotFound(job_id) from None

    def find(self, state: str | None = None, spider: str | None = None) -> list[Job]:
        """The jobs, the latest first."""
        jobs = [job for job in self.jobs.values()
                if (state is None or job.state == state) and (spider is None or job.spider == spider)]
        return sorted(jobs, key=lambda job: (job.started, job.id), reverse=True)

    def overview(self) -> dict[str, Any]:
        """What the first page shows of the jobs: how many run, how many ended today and how,
        and what today's crawls got."""
        today = datetime.now().astimezone().date().isoformat()
        overview: dict[str, Any] = {'running': 0, 'today': dict.fromkeys(ENDED, 0),
                                    'pages_today': 0, 'items_today': 0}
        for job in self.jobs.values():
            if job.state == RUNNING:
                overview['running'] += 1
                continue
            if _local_date(job.ended or job.started) != today:
                continue
            overview['today'][job.state] += 1
            counts = self.summary(job)['counts']
            overview['pages_today'] += counts.get('pages', 0)
            overview['items_today'] += counts.get('items', 0)
        return overview

    def status(self, job: Job) -> dict[str, Any]:
        """The job's latest snapshot: from memory while it is followed, from its file otherwise."""
        live = self.live.get(job.id)
        if live is not None and live.status is not None:
            return live.status
        data = files.read_json(self.directory / job.id / STATUS_FILE)
        return data if isinstance(data, dict) else {}

    def summary(self, job: Job) -> dict[str, Any]:
        """The job with its latest numbers, as the list shows it."""
        data = job.to_dict()
        live = self.live.get(job.id)
        status = (live.status if live is not None else None) or self.status(job)
        snapshot = status.get('summary')
        data['counts'] = {key: snapshot.get(key, 0) for key in COUNTS} if snapshot else (job.counts or {})
        data['log_counts'] = status.get('log', {})
        data['reason'] = status.get('reason')
        data['updated'] = status.get('updated')
        return data

    def detail(self, job_id: str) -> dict[str, Any]:
        """All there is to say of a job: its numbers, its latest stats and items, and the end of its log."""
        job = self.get(job_id)
        live = self.follow(job)
        data = self.summary(job)
        data['directory'] = str(self.directory / job.id)
        data['stats'] = (live.status or {}).get('stats', {})
        first, total, lines = live.lines_after(max(0, live.line_count - LOG_TAIL))
        data['log'] = {'first': first, 'total': total, 'lines': lines}
        _, data['item_total'], data['items'] = live.items_after(max(0, live.item_count - ITEMS))
        return data

    def log_page(self, job_id: str, before: int | None = None, limit: int = LOG_TAIL) -> dict[str, Any]:
        """A part of the job's log: the lines before ``before``, or the last ones."""
        live = self.follow(self.get(job_id))
        limit = max(1, min(limit, LOG_LINES))
        end = live.line_count if before is None else min(before, live.line_count)
        first, total, lines = live.lines_after(max(0, end - limit))
        return {'first': first, 'total': total, 'lines': lines[:max(0, end - first)]}

    async def spiders(self) -> tuple[tuple[str, ...], str | None]:
        """The spiders the project defines, as ``aiofox list`` names them; and what went wrong, if so."""
        if self.spider_cache is not None and time.monotonic() - self.spider_cache[0] < SPIDER_CACHE_SECONDS:
            return self.spider_cache[1]
        task = self.spider_task
        if task is None:
            task = self.spider_task = asyncio.create_task(self._list_spiders())
        return await asyncio.shield(task)

    async def _list_spiders(self) -> tuple[tuple[str, ...], str | None]:
        result: tuple[tuple[str, ...], str | None]
        try:
            try:
                process = await asyncio.create_subprocess_exec(
                    self.python, '-m', 'aiofox', 'list', cwd=self.project, env=self._child_env(),
                    stdin=asyncio.subprocess.DEVNULL, stdout=asyncio.subprocess.PIPE,
                    stderr=asyncio.subprocess.PIPE)
            except OSError as exc:
                result = ((), f'aiofox list could not start: {exc}')
            else:
                try:
                    out, err = await asyncio.wait_for(process.communicate(), 60.0)
                except TimeoutError:
                    process.kill()
                    await process.wait()
                    result = ((), 'aiofox list did not answer in time')
                else:
                    if process.returncode == 0:
                        result = (tuple(sorted(out.decode('utf-8', 'replace').split())), None)
                    else:
                        result = ((), err.decode('utf-8', 'replace').strip()[-2000:] or 'aiofox list failed')
        finally:
            self.spider_task = None
        self.spider_cache = (time.monotonic(), result)
        return result

    def _save(self, job: Job) -> None:
        files.write_json(self.directory / job.id / JOB_FILE, job.to_dict())

    async def close(self) -> None:
        """Stop looking after the jobs; the crawls themselves go on running."""
        for task in list(self.tasks):
            task.cancel()
        if self.tasks:
            await asyncio.gather(*self.tasks, return_exceptions=True)
