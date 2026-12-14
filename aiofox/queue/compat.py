from __future__ import annotations

import pickle
import json

from typing import Any

from aiofox.utils.tools import dumps_compact, to_unicode


def _request_byte2str(obj: dict[str, Any]) -> dict[str, Any]:
    """The request as JSON keeps it: the body as text, the headers as text.

    A producer outside a crawl may give the request as a mapping that holds
    the ``url`` alone: what it leaves out is left out here too.
    """
    _encoding = obj.get('_encoding', 'utf-8')
    body = obj.get('body')
    if isinstance(body, bytes):
        body = body.decode(_encoding)
    elif isinstance(body, dict):
        body = dumps_compact(body)
    _headers = {}
    for k, v in (obj.get('headers') or {}).items():
        if isinstance(k, bytes) or isinstance(v, bytes) or (
            isinstance(v, (list, tuple)) and any(isinstance(item, bytes) for item in v)
        ):
            val = b','.join(v) if isinstance(v, (list, tuple)) else v
            _headers[to_unicode(k, encoding=_encoding)] = to_unicode(val, encoding=_encoding)
        else:
            _headers[k] = v
    obj.update({
        'body': body,
        'headers': _headers
    })
    return obj


class PickleCompat:

    @staticmethod
    def loads(s: bytes) -> dict:
        return pickle.loads(s)

    @staticmethod
    def dumps(obj: Any) -> bytes:
        return pickle.dumps(obj, protocol=-1)


class JsonCompat:

    @staticmethod
    def loads(s: bytes) -> dict:
        return json.loads(s)

    @staticmethod
    def dumps(obj: Any) -> str:
        return json.dumps(_request_byte2str(obj))


COMPAT_TYPE = {
    "pickle": PickleCompat,
    "json": JsonCompat
}

__all__ = [
    "COMPAT_TYPE",
]
