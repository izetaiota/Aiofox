"""
Helper functions for serializing (and deserializing) requests.
"""
from __future__ import annotations

import inspect
import json

from typing import TYPE_CHECKING, Any, Callable

from aiofox import call_grace_instance
from aiofox.http import Request
from aiofox.utils.tools import to_unicode
from aiofox.inject import load_object
from anti_header import Headers

if TYPE_CHECKING:
    from aiofox.spider import Spider


def request_to_dict(request: Request, spider: Spider | None = None) -> dict[str, Any]:
    """Convert Request object to a dict.

    If a spider is given, it will try to find out the name of the spider method
    used in the callback and store that as the callback.
    """
    cb: Any = request.callback
    if callable(cb):
        cb = _find_method(spider, cb)
    eb: Any = request.errback
    if callable(eb):
        eb = _find_method(spider, eb)
    d = {
        'url': to_unicode(request.url),  # urls should be safe (safe_string_url)
        'callback': cb,
        'errback': eb,
        'method': request.method,
        'headers': dict(request.headers),
        'body': request.body,
        'json': request.json,
        'cookies': request.cookies,
        'meta': request.meta,
        '_encoding': request._encoding,
        'priority': request.priority,
        'dont_filter': request.dont_filter,
        'flags': request.flags,
        'cb_kwargs': request.cb_kwargs,
    }
    _body = getattr(request, "body")
    _json = getattr(request, "json")
    if (_body is not None and isinstance(_body, dict)) or (_json is not None and isinstance(_json, (dict, list))):
        req_cls = request.__class__
        if req_cls.__name__ == 'Inner' and req_cls.__module__ == 'aiofox.inject':
            req_cls = req_cls.__bases__[0]
        d['_class'] = req_cls.__module__ + '.' + req_cls.__name__
    return d


def request_from_dict(d: dict[str, Any], spider: Spider | None = None) -> Any:
    """Create Request object from a dict.

    If a spider is given, it will try to resolve the callbacks looking at the
    spider for methods with the same name.
    """
    cb = d.get('callback', 'parse')
    if cb and spider:
        cb = _get_method(spider, cb)
    eb = d.get('errback')
    if eb and spider:
        eb = _get_method(spider, eb)
    request_cls = load_object(d['_class']) if '_class' in d else Request
    if not (isinstance(request_cls, type) and issubclass(request_cls, Request)):
        raise ValueError(f"Invalid request class {d.get('_class')!r}: must be a subclass of Request")

    # the payload is stored as the request held it: whatever the class, a plain
    # Request with a POST body included (a JSON queue keeps a bytes body as
    # text, which the handlers send the same way); the form and JSON request
    # classes take their object back where the JSON queue made a string of it
    _json, _body = d.get('json'), d.get('body')
    name = request_cls.__name__
    if name == 'FormRequest' and isinstance(_body, str):
        _body = json.loads(_body)
    elif name == 'JsonRequest' and isinstance(_json, str):
        _json = json.loads(_json)

    return call_grace_instance(
            request_cls,
            url=to_unicode(d['url']),
            callback=cb,
            errback=eb,
            method=d.get('method', 'GET'),
            headers=Headers(d.get('headers', {})),
            body=_body,
            json=_json,
            cookies=d.get('cookies'),
            meta=d.get('meta'),
            encoding=d.get('_encoding', 'utf-8'),
            priority=d.get('priority', 0),
            dont_filter=d.get('dont_filter', True),
            flags=d.get('flags'),
            cb_kwargs=d.get('cb_kwargs'),
    )


def _find_method(obj: Any, func: Callable[..., Any]) -> str:
    # Only instance methods contain ``__func__``
    if obj and hasattr(func, '__func__'):
        members = inspect.getmembers(obj, predicate=inspect.ismethod)
        for name, obj_func in members:
            # We need to use __func__ to access the original
            # function object because instance method objects
            # are generated each time attribute is retrieved from
            # instance.
            #
            # Reference: The standard type hierarchy
            # https://docs.python.org/3/reference/datamodel.html
            if obj_func.__func__ is func.__func__:
                return name
    raise ValueError(f"Function {func} is not an instance method in: {obj}")


def _get_method(obj: Any, name: str) -> Any:
    name = str(name)
    try:
        return getattr(obj, name)
    except AttributeError:
        raise ValueError(f"Method {name!r} not found in: {obj}")
