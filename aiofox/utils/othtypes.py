from __future__ import annotations

import collections
import weakref

from collections.abc import Iterable, Mapping
from typing import Any, Union
from urllib.parse import urlparse, ParseResult
from weakref import WeakKeyDictionary

from aiofox.http import Request, Response


_urlparse_cache: "WeakKeyDictionary[Union[Request, Response], ParseResult]" = WeakKeyDictionary()


def urlparse_cached(request_or_response: Union[Request, Response]) -> ParseResult:
    """Return urlparse.urlparse caching the result, where the argument can be a
    Request or Response object
    """
    if request_or_response not in _urlparse_cache:
        _urlparse_cache[request_or_response] = urlparse(request_or_response.url)
    return _urlparse_cache[request_or_response]


class CaselessDict(dict[str, Any]):

    __slots__ = ()

    def __init__(self, seq: Iterable[tuple[str, Any]] | Mapping[str, Any] | None = None) -> None:
        super().__init__()
        if seq:
            self.update(seq)

    def __getitem__(self, key: str) -> Any:
        return dict.__getitem__(self, self.normkey(key))

    def __setitem__(self, key: str, value: Any) -> None:
        dict.__setitem__(self, self.normkey(key), self.normvalue(value))

    def __delitem__(self, key: str) -> None:
        dict.__delitem__(self, self.normkey(key))

    def __contains__(self, key: Any) -> bool:
        return dict.__contains__(self, self.normkey(key))
    has_key = __contains__

    def __copy__(self) -> CaselessDict:
        return self.__class__(self)
    copy = __copy__

    def normkey(self, key: str) -> str:
        """Method to normalize dictionary key access"""
        return key.lower()

    def normvalue(self, value: Any) -> Any:
        """Method to normalize values prior to be set"""
        return value

    def get(self, key: str, def_val: Any = None) -> Any:
        return dict.get(self, self.normkey(key), self.normvalue(def_val))

    def setdefault(self, key: str, def_val: Any = None) -> Any:
        return dict.setdefault(self, self.normkey(key), self.normvalue(def_val))

    def update(self, seq: Iterable[tuple[str, Any]] | Mapping[str, Any]) -> None:  # type: ignore[override]
        seq = seq.items() if isinstance(seq, Mapping) else seq
        iseq = ((self.normkey(k), self.normvalue(v)) for k, v in seq)
        super().update(iseq)

    @classmethod
    def fromkeys(cls, keys: Iterable[Any], value: Any = None) -> dict[Any, Any]:
        return cls((k, value) for k in keys)

    def pop(self, key: str, *args: Any) -> Any:
        return dict.pop(self, self.normkey(key), *args)


class LocalCache(collections.OrderedDict[Any, Any]):
    """Dictionary with a finite number of keys.

    Older items expires first.
    """

    def __init__(self, limit: int | None = None) -> None:
        super().__init__()
        self.limit = limit

    def __setitem__(self, key: Any, value: Any) -> None:
        if self.limit:
            while len(self) >= self.limit:
                self.popitem(last=False)
        super().__setitem__(key, value)


class LocalWeakReferencedCache(weakref.WeakKeyDictionary[Any, Any]):
    """
    A weakref.WeakKeyDictionary implementation that uses LocalCache as its
    underlying data structure, making it ordered and capable of being size-limited.

    Useful for memoization, while avoiding keeping received
    arguments in memory only because of the cached references.

    Note: like LocalCache and unlike weakref.WeakKeyDictionary,
    it cannot be instantiated with an initial dictionary.
    """

    def __init__(self, limit: int | None = None) -> None:
        super().__init__()
        self.data = LocalCache(limit=limit)

    def __setitem__(self, key: Any, value: Any) -> None:
        try:
            super().__setitem__(key, value)
        except TypeError:
            pass  # key is not weak-referenceable, skip caching

    def __getitem__(self, key: Any) -> Any:
        try:
            return super().__getitem__(key)
        except (TypeError, KeyError):
            return None  # key is either not weak-referenceable or not cached


class SequenceExclude:
    """Object to test if an item is NOT within some sequence."""

    def __init__(self, seq: Iterable[Any]) -> None:
        self.seq = seq

    def __contains__(self, item: Any) -> bool:
        return item not in self.seq


dnscache = LocalCache(10000)
