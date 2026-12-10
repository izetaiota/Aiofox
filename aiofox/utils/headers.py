"""Header access that works with every container Aiofox deals with.

Request headers may be a plain ``dict`` or ``anti_header.Headers``. Response
headers are whatever the download handler's library produced: a multi-value
mapping (httpx, aiohttp), a case-insensitive ``dict`` (requests), or a plain
``dict`` with byte keys (Playwright, the HTTP cache). The helpers below read
and write all of them the same way, names being matched regardless of case.
"""
from __future__ import annotations

from typing import Any


def _to_str(value: Any) -> str:
    if isinstance(value, (bytes, bytearray)):
        return bytes(value).decode('utf-8', 'replace')
    return str(value)


def _name_of(key: Any) -> str:
    """The name of a header key, whatever its type and case."""
    return _to_str(key).lower()


def _uses_bytes_keys(headers: Any) -> bool:
    """Whether a plain dict stores its keys as bytes."""
    for key in headers.keys():
        return isinstance(key, (bytes, bytearray))
    return False


def get_all(headers: Any, name: Any) -> list:
    """Return every value of the header *name*, as strings.

    Repeated headers (``Set-Cookie`` above all) come back as separate items
    when the container keeps them apart.
    """
    if headers is None:
        return []
    name = _to_str(name)
    getlist = getattr(headers, 'getlist', None)  # anti_header.Headers
    if callable(getlist):
        return [_to_str(value) for value in getlist(name)]
    getall = getattr(headers, 'getall', None)  # aiohttp
    if callable(getall):
        try:
            values = getall(name)
        except KeyError:
            values = []
        return [_to_str(value) for value in values]
    get_list = getattr(headers, 'get_list', None)  # httpx
    if callable(get_list):
        return [_to_str(value) for value in get_list(name)]
    # a plain dict, or requests' CaseInsensitiveDict: whoever built it joined the
    # repeated headers into one value; the name is matched whatever its case
    items = getattr(headers, 'items', None)
    if items is None:
        return []
    values = []
    for key, value in items():
        if _name_of(key) == name.lower():
            values.extend(value if isinstance(value, (list, tuple)) else [value])
    return [_to_str(value) for value in values]


def get_header(headers: Any, name: Any, default: Any = None) -> Any:
    """Return the (last) value of the header *name*, as a string, or *default*."""
    values = get_all(headers, name)
    return values[-1] if values else default


def has_header(headers: Any, name: Any) -> bool:
    """Whether *headers* defines the header *name*, whatever its case."""
    name = _name_of(name)
    return any(_name_of(key) == name for key in headers.keys())


def names(headers: Any) -> list[str]:
    """The names of the headers of *headers*, lower-cased, whatever the type and case of their keys."""
    return [_name_of(key) for key in headers.keys()]


def set_header(headers: Any, name: Any, value: Any) -> None:
    """Set the header *name* to *value*, in place.

    A ``Headers`` keeps its own conventions (byte keys, list values); a plain
    dict follows the type of the keys it already holds.
    """
    setlist = getattr(headers, 'setlist', None)
    if callable(setlist):
        setlist(name, [value])
        return
    if _uses_bytes_keys(headers):
        key = str(name).encode()
        if isinstance(value, str):
            value = value.encode()
        headers[key] = value
    else:
        headers[str(name)] = value


def delete_header(headers: Any, name: Any) -> None:
    """Remove the header *name* from *headers*, in place."""
    name = _name_of(name)
    for key in [key for key in headers.keys() if _name_of(key) == name]:
        del headers[key]


def plain_headers(headers: Any) -> dict[bytes, bytes]:
    """*headers* as a plain ``dict`` of bytes, whatever library produced it.

    Repeated headers are joined with a comma, as they are on the wire.
    """
    return {
        _to_str(name).encode('utf-8'): ', '.join(get_all(headers, name)).encode('utf-8')
        for name in headers.keys()
    }
