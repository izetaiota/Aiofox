"""The Web UI: its pages, and the API they talk to.

``create_app`` builds an aiohttp application around a :class:`~aiofox.libs.webui.jobs.JobManager`.
What the pages ask for is under ``/api`` and answered in one envelope, ``{code, msg, data}``,
as the front end expects; ``/`` and every other path that is not a file is the front end
itself, served from ``static`` next to this module.
"""

from __future__ import annotations

import asyncio
import functools
import json
import platform
import re
from collections.abc import AsyncIterator, Awaitable, Callable, Mapping
from contextlib import suppress
from pathlib import Path
from typing import TYPE_CHECKING, Any
from urllib.parse import urlsplit

from aiohttp import web

import aiofox
from aiofox.libs.webui import files
from aiofox.libs.webui.files import ITEMS_FILE
from aiofox.libs.webui.auth import COOKIE, DEFAULT_USERNAME, Auth, is_loopback
from aiofox.libs.webui.jobs import (
    ENDED, ITEMS, LOG_FILE, LOG_TAIL, Job, JobError, JobLive, JobManager, JobNotFound,
)

if TYPE_CHECKING:
    from aiofox.settings import Settings

STATIC_DIR = Path(__file__).with_name('static')  # the built front end
SSE_PING = 15.0  # seconds between two words on an event stream that has nothing to say
MAX_PAGE = 200  # rows a page of the list holds at most
PUBLIC = {('GET', '/api/auth/status'), ('POST', '/api/auth/login')}  # asked before a login
SAFE_METHODS = frozenset(('GET', 'HEAD', 'OPTIONS'))
UNSAFE_NAME = re.compile(r'[^A-Za-z0-9._-]')

SECURITY_HEADERS = {
    'X-Content-Type-Options': 'nosniff',
    'X-Frame-Options': 'DENY',
    'Referrer-Policy': 'same-origin',
    'Content-Security-Policy': "; ".join((
        "default-src 'self'",
        "script-src 'self'",
        "style-src 'self' 'unsafe-inline'",
        "img-src 'self' data: blob:",
        "font-src 'self' data:",
        "connect-src 'self'",
        "frame-ancestors 'none'",
        "base-uri 'self'",
        "form-action 'self'",
    )),
}

NOT_BUILT = """Aiofox Web UI

The pages are not built in this copy of aiofox; the API under /api/ works all the same.

They come with the package from PyPI. In a checkout of the repository their sources are
under web/ instead: build them with Node.js 20.19 or later and pnpm, then load this again.

    cd web
    pnpm install
    pnpm build

界面尚未构建。从仓库安装的 aiofox 需要先在 web/ 目录执行 pnpm install 和 pnpm build；/api/ 下的接口不受影响。
"""

AUTH: web.AppKey[Auth] = web.AppKey('auth', Auth)
MANAGER: web.AppKey[JobManager] = web.AppKey('manager', JobManager)
INFO: web.AppKey[Any] = web.AppKey('info', dict)  # about this UI: versions, paths, when it started

Handler = Callable[[web.Request], Awaitable[web.StreamResponse]]


class ApiError(Exception):
    """What the API refuses a request with: a status and a message for the envelope."""

    def __init__(self, status: int, message: str) -> None:
        super().__init__(message)
        self.status = status
        self.message = message


def _dumps(data: Any) -> str:
    return json.dumps(data, ensure_ascii=False, default=files.jsonable)


def ok(data: Any) -> web.Response:
    return web.json_response({'code': 200, 'msg': 'ok', 'data': data}, dumps=_dumps)


def fail(status: int, message: str) -> web.Response:
    return web.json_response({'code': status, 'msg': message, 'data': None}, status=status, dumps=_dumps)


def api(handler: Handler) -> Handler:
    """A route of the API: what it refuses about a job is answered in the envelope, with a fitting status."""
    @functools.wraps(handler)
    async def refused(request: web.Request) -> web.StreamResponse:
        try:
            return await handler(request)
        except JobNotFound as exc:
            raise ApiError(404, str(exc)) from None
        except JobError as exc:
            raise ApiError(409, str(exc)) from None
    return refused


def _token(request: web.Request) -> str | None:
    """The login a request carries: in its header, or in its cookie where no header can go."""
    token = request.headers.get('Authorization', '')
    if token[:7].lower() == 'bearer ':
        token = token[7:]
    return token.strip() or request.cookies.get(COOKIE)


def _from_another_site(request: web.Request) -> bool:
    """Whether a page of another site sent the request. A page of this one names its own
    origin, and what is not a browser names none."""
    origin = request.headers.get('Origin')
    if not origin:
        return False
    if origin.rstrip('/') == f'{request.scheme}://{request.headers.get("Host", "")}':
        return False
    # except a development server on this machine while only this machine can reach the UI
    return not (request.app[INFO]['local'] and is_loopback(urlsplit(origin).hostname or ''))


@web.middleware
async def guard(request: web.Request, handler: Handler) -> web.StreamResponse:
    """Every request passes here: the API is for logins from this site only, and nothing is framed."""
    app = request.app
    api_path = request.path.startswith('/api/')
    try:
        if api_path:
            if ((request.method, request.path) not in PUBLIC
                    and not app[AUTH].accepts(_token(request))):
                raise ApiError(401, 'not logged in')
            if request.method not in SAFE_METHODS and _from_another_site(request):
                raise ApiError(403, 'a page of another site may not use this API')
        response = await handler(request)
    except ApiError as exc:
        if not api_path:
            raise
        response = fail(exc.status, exc.message)
    except web.HTTPException as exc:
        if not api_path or exc.status < 400:
            raise
        response = fail(exc.status, exc.reason or f'HTTP {exc.status}')
    if api_path:
        response.headers['Cache-Control'] = 'no-store'
    response.headers.update(SECURITY_HEADERS)
    return response


async def _body(request: web.Request) -> dict[str, Any]:
    """The JSON object a request carries."""
    try:
        data = await request.json()
    except ValueError:
        data = None
    if not isinstance(data, dict):
        raise ApiError(400, 'the body must be a JSON object')
    return data


def _number(query: Mapping[str, str], name: str, default: int, high: int) -> int:
    try:
        value = int(query.get(name, default))
    except ValueError:
        raise ApiError(400, f'{name} must be a whole number') from None
    return max(1, min(high, value))


def _job_id(request: web.Request) -> str:
    return request.match_info['job_id']


def _same_directory(one: Path, other: Path) -> bool:
    """Whether two paths name one directory, a relative one being taken from where the UI runs."""
    try:
        return one.resolve() == other.resolve()
    except OSError:  # a path that cannot be looked at is compared as written
        return one == other


def _stopping(request: web.Request, job_id: str) -> bool:
    return job_id in request.app[MANAGER].stopping


# -- the account -------------------------------------------------------------------


async def auth_status(request: web.Request) -> web.StreamResponse:
    # defaultLogin: the account is still aiofox / aiofox, which the login page may then show
    auth = request.app[AUTH]
    return ok({'authRequired': auth.required, 'defaultLogin': auth.is_default})


async def login(request: web.Request) -> web.StreamResponse:
    body = await _body(request)
    token = await request.app[AUTH].login(
        str(body.get('userName', '')),
        str(body.get('password', '')),
        client=request.remote or '',
    )
    if token is None:
        raise ApiError(400, 'wrong username or password')
    response = ok({'token': token, 'refreshToken': token})
    # for the event stream of a page, which cannot carry the header
    response.set_cookie(COOKIE, token, httponly=True, samesite='Strict',
                        secure=(request.scheme == 'https'))
    return response


async def logout(request: web.Request) -> web.StreamResponse:
    request.app[AUTH].forget(_token(request))
    response = ok(None)
    response.del_cookie(COOKIE)
    return response


async def user_info(request: web.Request) -> web.StreamResponse:
    """What the front end asks of a logged-in user; there is one account, with every right."""
    return ok({'userName': request.app[AUTH].username, 'email': '', 'roles': ['R_SUPER'], 'buttons': [],
               'userId': 1, 'avatar': ''})


async def system_info(request: web.Request) -> web.StreamResponse:
    manager = request.app[MANAGER]
    return ok({**request.app[INFO], 'project': str(manager.project), 'jobs_dir': str(manager.directory)})


# -- the spiders and the jobs ------------------------------------------------------


async def spiders(request: web.Request) -> web.StreamResponse:
    names, error = await request.app[MANAGER].spiders()
    return ok({'spiders': names, 'error': error})


async def list_jobs(request: web.Request) -> web.StreamResponse:
    """A page of the jobs, the latest first: ``current`` and ``size`` say which."""
    manager = request.app[MANAGER]
    query = request.rel_url.query
    current, size = _number(query, 'current', 1, 1_000_000), _number(query, 'size', 20, MAX_PAGE)
    jobs = manager.find(query.get('state') or None, query.get('spider') or None)
    page = jobs[(current - 1) * size: current * size]
    return ok({'records': [_summary(manager, job) for job in page], 'current': current,
               'size': size, 'total': len(jobs)})


def _summary(manager: JobManager, job: Job) -> dict[str, Any]:
    data = manager.summary(job)
    data['stopping'] = job.id in manager.stopping
    return data


async def start_job(request: web.Request) -> web.StreamResponse:
    manager = request.app[MANAGER]
    body = await _body(request)
    try:
        job = await manager.start(str(body.get('spider') or ''), body.get('args'), body.get('settings'),
                                  body.get('loglevel') or None)
    except ValueError as exc:
        raise ApiError(400, str(exc)) from None
    return ok(_summary(manager, job))


async def clear_jobs(request: web.Request) -> web.StreamResponse:
    return ok({'deleted': request.app[MANAGER].clear()})


async def jobs_overview(request: web.Request) -> web.StreamResponse:
    """What the first page shows of all the jobs; it comes before the routes of one job."""
    return ok(request.app[MANAGER].overview())


async def job_detail(request: web.Request) -> web.StreamResponse:
    manager = request.app[MANAGER]
    data = manager.detail(_job_id(request))
    data['stopping'] = _stopping(request, data['id'])
    return ok(data)


async def delete_job(request: web.Request) -> web.StreamResponse:
    manager = request.app[MANAGER]
    job_id = _job_id(request)
    manager.delete(job_id)
    return ok({'deleted': job_id})


async def stop_job(request: web.Request) -> web.StreamResponse:
    manager = request.app[MANAGER]
    job = await manager.stop(_job_id(request))
    return ok(_summary(manager, job))


async def rerun_job(request: web.Request) -> web.StreamResponse:
    manager = request.app[MANAGER]
    job = await manager.rerun(_job_id(request))
    return ok(_summary(manager, job))


async def job_log(request: web.Request) -> web.StreamResponse:
    """The lines of a job's log: the last ``limit`` ones, or those before the line ``before``."""
    query = request.rel_url.query
    try:
        before = None if not query.get('before') else int(query['before'])
        limit = _number(query, 'limit', LOG_TAIL, LOG_TAIL * 4)
    except ValueError:
        raise ApiError(400, 'before and limit must be whole numbers') from None
    return ok(request.app[MANAGER].log_page(_job_id(request), before, limit))


async def log_download(request: web.Request) -> web.StreamResponse:
    return await _download(request, LOG_FILE, f'{request.match_info["job_id"]}.log', 'text/plain')


async def items_download(request: web.Request) -> web.StreamResponse:
    return await _download(request, ITEMS_FILE, f'{request.match_info["job_id"]}.jsonl', 'application/x-ndjson')


async def _download(request: web.Request, name: str, filename: str, kind: str) -> web.StreamResponse:
    job_id = _job_id(request)
    request.app[MANAGER].get(job_id)
    path = request.app[MANAGER].directory / job_id / name
    if not path.is_file():
        raise ApiError(404, f'the job has no {name}')
    return web.FileResponse(path, headers={
        'Content-Type': f'{kind}; charset=utf-8',
        'Content-Disposition': f'attachment; filename="{UNSAFE_NAME.sub("", filename)}"',
    })


async def job_events(request: web.Request) -> web.StreamResponse:
    """What a job writes, as it writes it: an event stream of log lines, items, its snapshot, its state."""
    manager = request.app[MANAGER]
    job = manager.get(_job_id(request))
    live = manager.follow(job)
    queue = live.subscribe()
    response = web.StreamResponse(headers={'Content-Type': 'text/event-stream', 'Cache-Control': 'no-cache',
                                           'X-Accel-Buffering': 'no'})
    try:
        await response.prepare(request)
        log_from, items_from = await _first_events(response, live, job, job.id in manager.stopping)
        seen_status, seen_state = live.status, (job.state, job.id in manager.stopping)
        while True:
            try:
                await asyncio.wait_for(queue.get(), SSE_PING)
            except TimeoutError:
                await response.write(b': keep-alive\n\n')  # a comment: it only keeps the line open
                continue
            log_from = await _log_event(response, live, log_from)
            items_from = await _items_event(response, live, items_from)
            if live.status is not seen_status:
                seen_status = live.status
                await _event(response, 'status', seen_status or {})
            state = (job.state, job.id in manager.stopping)
            if state != seen_state:
                seen_state = state
                await _event(response, 'state', {'state': job.state, 'stopping': state[1]})
                if job.state in ENDED:
                    return response  # over: the page need not come back for more
    except ConnectionError:
        pass  # the page went away
    finally:
        live.unsubscribe(queue)
    return response


async def _first_events(response: web.StreamResponse, live: JobLive, job: Job, stopping: bool) -> tuple[int, int]:
    """Where the job stands when a page starts listening; say where to read on from."""
    log_from = await _log_event(response, live, max(0, live.line_count - LOG_TAIL))
    items_from = await _items_event(response, live, max(0, live.item_count - ITEMS))
    await _event(response, 'status', live.status or {})
    await _event(response, 'state', {'state': job.state, 'stopping': stopping})
    return log_from, items_from


async def _log_event(response: web.StreamResponse, live: JobLive, first: int) -> int:
    """Send the log lines from ``first`` on; say which line comes next."""
    first, total, lines = live.lines_after(first)
    if lines:
        await _event(response, 'log', {'first': first, 'total': total, 'lines': lines})
    return first + len(lines)


async def _items_event(response: web.StreamResponse, live: JobLive, first: int) -> int:
    first, total, items = live.items_after(first)
    if items:
        await _event(response, 'items', {'first': first, 'total': total, 'items': items})
    return first + len(items)


async def _event(response: web.StreamResponse, name: str, data: Any) -> None:
    await response.write(f'event: {name}\ndata: {_dumps(data)}\n\n'.encode('utf-8'))


# -- the pages ---------------------------------------------------------------------


async def front(request: web.Request) -> web.StreamResponse:
    """A file of the front end, or its page for whatever else was asked for (it routes by itself)."""
    if request.method not in ('GET', 'HEAD'):
        raise web.HTTPMethodNotAllowed(request.method, ['GET', 'HEAD'])
    tail = request.match_info.get('tail', '')
    path = (STATIC_DIR / tail).resolve()
    if tail and path.is_relative_to(STATIC_DIR.resolve()) and path.is_file():
        response: web.StreamResponse = web.FileResponse(path)
        response.headers['Cache-Control'] = ('public, max-age=31536000, immutable' if tail.startswith('assets/')
                                             else 'public, max-age=3600')
        return response
    return await index(request)


async def index(request: web.Request) -> web.StreamResponse:
    page = STATIC_DIR / 'index.html'
    if not page.is_file():
        return web.Response(text=NOT_BUILT, content_type='text/plain',
                            headers={'Cache-Control': 'no-cache'})  # the pages may be built any time
    return web.FileResponse(page, headers={'Cache-Control': 'no-cache'})


async def api_not_found(request: web.Request) -> web.StreamResponse:
    raise ApiError(404, f'no such API: {request.method} {request.path}')


async def _watch(app: web.Application) -> AsyncIterator[None]:
    task = asyncio.create_task(app[MANAGER].watch())
    yield
    task.cancel()
    with suppress(asyncio.CancelledError):
        await task
    await app[MANAGER].close()


def create_app(settings: Settings, project: Path, host: str | None = None) -> web.Application:
    """The Web UI of one project: ``settings`` are the project's, ``project`` is its root, and
    ``host`` is the address it is to listen on where that is not what the settings say."""
    host = str(host or settings.get('WEB_HOST') or '127.0.0.1')
    auth = Auth(str(settings.get('WEB_USERNAME') or DEFAULT_USERNAME),
                str(settings.get('WEB_PASSWORD') or ''))
    if not is_loopback(host) and (not auth.required or auth.is_default):
        raise ValueError("WEB_PASSWORD must be set, and not be the default, to listen on an address "
                         "other machines can reach")
    directory = Path(str(settings.get('WEB_JOBS_DIR') or '.aiofox/jobs'))
    if not directory.is_absolute():
        directory = project / directory
    directory.mkdir(parents=True, exist_ok=True)
    report_dir = str(settings.get('WEB_REPORT_DIR') or '')
    app = web.Application(middlewares=[guard])
    app[AUTH] = auth
    app[MANAGER] = JobManager(directory, project, keep=settings.getint('WEB_KEEP_JOBS', 100),
                              stop_timeout=settings.getfloat('WEB_STOP_TIMEOUT', 10.0))
    app[MANAGER].load()
    app[INFO] = {
        'version': aiofox.__version__,
        'python': platform.python_version(),
        'platform': platform.platform(),
        'bot_name': str(settings.get('BOT_NAME') or ''),
        'report_dir': report_dir,
        # whether a crawl started elsewhere, which takes WEB_REPORT_DIR from where it runs, is seen here
        'reports_here': bool(report_dir) and _same_directory(project / report_dir, directory),
        'auth_required': auth.required,
        'local': is_loopback(host),
        'started': files.now(),
    }
    routes: list[tuple[str, str, Handler]] = [
        ('GET', '/api/auth/status', auth_status),
        ('POST', '/api/auth/login', login),
        ('POST', '/api/auth/logout', logout),
        ('GET', '/api/user/info', user_info),
        ('GET', '/api/system/info', system_info),
        ('GET', '/api/spiders', spiders),
        ('GET', '/api/jobs', list_jobs),
        ('POST', '/api/jobs', start_job),
        ('DELETE', '/api/jobs', clear_jobs),
        ('GET', '/api/jobs/summary', jobs_overview),
        ('GET', '/api/jobs/{job_id}', job_detail),
        ('DELETE', '/api/jobs/{job_id}', delete_job),
        ('POST', '/api/jobs/{job_id}/stop', stop_job),
        ('POST', '/api/jobs/{job_id}/rerun', rerun_job),
        ('GET', '/api/jobs/{job_id}/log', job_log),
        ('GET', '/api/jobs/{job_id}/log/download', log_download),
        ('GET', '/api/jobs/{job_id}/items/download', items_download),
        ('GET', '/api/jobs/{job_id}/events', job_events),
    ]
    for method, path, handler in routes:
        handler = api(handler)
        app.router.add_route(method, path, handler)
    app.router.add_route('*', '/api/{tail:.*}', api_not_found)
    app.router.add_route('*', '/{tail:.*}', front)
    app.cleanup_ctx.append(_watch)
    return app
