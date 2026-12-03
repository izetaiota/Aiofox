"""Duplicate request filters.

A dupefilter decides whether a request was already scheduled. The scheduler
calls :meth:`BaseDupeFilter.request_seen` for every request whose
``dont_filter`` attribute is false, and drops the request when it returns
``True``.
"""
import hashlib
import json

from w3lib.url import canonicalize_url

from aiofox.utils.log import logger
from aiofox.utils.tools import to_bytes


def _payload_bytes(request) -> bytes:
    """Serialize the request payload so that equal payloads give equal bytes."""
    json_payload = getattr(request, 'json', None)
    if json_payload is not None:
        return to_bytes(json.dumps(json_payload, sort_keys=True, default=str))
    body = getattr(request, 'body', None)
    if body is None:
        return b''
    if isinstance(body, bytes):
        return body
    if isinstance(body, str):
        return to_bytes(body)
    # FormRequest keeps its form data as a dict
    return to_bytes(json.dumps(body, sort_keys=True, default=str))


def request_fingerprint(request) -> str:
    """Return a stable fingerprint for *request*.

    The fingerprint covers the HTTP method, the canonicalized URL (query
    parameters sorted, fragment removed) and the payload (``json`` or
    ``body``). Headers and cookies are deliberately excluded, so two requests
    are duplicates only when they would produce the same HTTP request.
    """
    fp = hashlib.sha1()
    fp.update(to_bytes(request.method))
    fp.update(b'\x00')
    fp.update(to_bytes(canonicalize_url(request.url)))
    fp.update(b'\x00')
    fp.update(_payload_bytes(request))
    return fp.hexdigest()


class BaseDupeFilter:

    @classmethod
    def from_crawler(cls, crawler):
        return cls()

    def request_seen(self, request) -> bool:
        """Return ``True`` if *request* was seen before."""
        raise NotImplementedError(
            '{} request_seen method must define'.format(self.__class__.__name__))

    def open(self):
        pass

    def close(self, reason):
        pass

    def log(self, request, spider):
        """Log that *request* was filtered out as a duplicate."""


class MemoryDupeFilter(BaseDupeFilter):
    """Dupefilter that keeps request fingerprints in an in-process set."""

    def __init__(self, debug=False, logcount=60):
        self.fingerprints = set()
        self.debug = debug
        self.logcount = logcount
        self.logged = 0

    @classmethod
    def from_crawler(cls, crawler):
        return cls(
            debug=crawler.settings.getbool('DUPEFILTER_DEBUG'),
            logcount=crawler.settings.getint('DUPEFILTER_LOGCOUNT'),
        )

    def request_seen(self, request):
        fp = request_fingerprint(request)
        if fp in self.fingerprints:
            return True
        self.fingerprints.add(fp)
        return False

    def open(self):
        pass

    def close(self, reason):
        self.fingerprints.clear()

    def log(self, request, spider):
        if self.debug:
            logger.debug("Filtered duplicate request: {request}",
                         **{'request': request}, extra={'spider': spider})
            return
        if self.logged < self.logcount:
            self.logged += 1
            if self.logged == self.logcount:
                logger.debug("Filtered duplicate request: {request}"
                             " - no more duplicates will be shown (see DUPEFILTER_DEBUG)",
                             **{'request': request}, extra={'spider': spider})
            else:
                logger.debug("Filtered duplicate request: {request}",
                             **{'request': request}, extra={'spider': spider})
