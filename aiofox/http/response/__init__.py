from __future__ import annotations

from typing import Any, Callable, Generator
from urllib.parse import urljoin

from aiofox.http.request import Request
from aiofox.http.request.form import FormRequest
from aiofox import call_grace_instance
from aiofox.utils.tools import obsolete_setter


class Response:

    #: when the response was stored: set on a response read back from the HTTP
    #: cache (``aiofox.libs.httpcache``), ``None`` on every other response
    cached_at: float | None = None

    #: why the response counts as banned (``status_403``, ``pattern``,
    #: ``selector`` or ``spider``): set by ``BanDetectionMiddleware``, ``None``
    #: on every other response
    ban_reason: str | None = None

    def __init__(self, url: str, status: int = 200, headers: Any = None, body: bytes = b'', flags: Any = None, request: Any = None, certificate: Any = None, _response: Any = None) -> None:
        self.headers = headers or {}
        self.status = int(status)
        self._set_body(body)
        self._set_url(url)
        self.request = request
        self.flags = [] if flags is None else list(flags)
        self.certificate = certificate
        self._response = _response

    @property
    def cb_kwargs(self) -> dict[str, Any]:
        try:
            return self.request.cb_kwargs
        except AttributeError:
            raise AttributeError(
                "Response.cb_kwargs not available, this response "
                "is not tied to any request"
            )

    @property
    def meta(self) -> dict[str, Any]:
        try:
            return self.request.meta
        except AttributeError:
            raise AttributeError(
                "Response.meta not available, this response "
                "is not tied to any request"
            )

    def _get_url(self) -> str:
        return self._url

    def _set_url(self, url: str) -> None:
        if isinstance(url, str):
            self._url = url
        else:
            raise TypeError('%s url must be str, got %s:' %
                            (type(self).__name__, type(url).__name__))

    url = property(_get_url, obsolete_setter(_set_url, 'url'))

    def _get_body(self) -> bytes:
        return self._body

    def _set_body(self, body: bytes | None) -> None:
        if body is None:
            self._body = b''
        elif not isinstance(body, bytes):
            raise TypeError(
                "Response body must be bytes. "
                "If you want to pass unicode body use TextResponse "
                "or HtmlResponse.")
        else:
            self._body = body

    body = property(_get_body, obsolete_setter(_set_body, 'body'))

    def __str__(self) -> str:
        return "<%d %s>" % (self.status, self.url)

    __repr__ = __str__

    def copy(self) -> Response:
        """Return a copy of this Response"""
        return self.replace()

    def replace(self, *args: Any, **kwargs: Any) -> Response:
        """Create a new Response with the same attributes except for those
        given new values.
        """
        for x in ['url', 'status', 'headers', 'body', 'request', 'flags', 'certificate']:
            kwargs.setdefault(x, getattr(self, x))
        cls = kwargs.pop('cls', self.__class__)
        return cls(*args, **kwargs)

    def urljoin(self, url: str) -> str:
        """Join this Response's url with a possible relative url to form an
        absolute interpretation of the latter."""
        return urljoin(self.url, url)

    @property
    def text(self) -> str:
        """For subclasses of TextResponse, this will return the body
        as str
        """
        raise AttributeError("Response content isn't text")

    def css(self, *a: Any, **kw: Any) -> Any:
        """Shortcut method implemented only by responses whose content
        is text (subclasses of TextResponse).
        """
        # raise NotSupported("Response content isn't text")
        raise NotImplementedError

    def xpath(self, *a: Any, **kw: Any) -> Any:
        """Shortcut method implemented only by responses whose content
        is text (subclasses of TextResponse).
        """
        # raise NotSupported("Response content isn't text")
        raise NotImplementedError

    def follow(self, url: Any, callback: Callable[..., Any] | None = None, method: str = 'GET', formdata: Any = None, headers: Any = None, body: Any = None,
               cookies: Any = None, meta: Any = None, encoding: str | None = 'utf-8', priority: int = 0,
               dont_filter: bool = False, errback: Callable[..., Any] | None = None, cb_kwargs: dict[str, Any] | None = None, flags: Any = None, **kwargs: Any) -> Request:

        url = self.urljoin(url)
        method_request = Request
        if method == "POST":
            method_request = FormRequest
            kwargs['formdata'] = formdata

        return call_grace_instance(
               method_request,
               url=url,
               callback=callback,
               method=method,
               headers=headers,
               body=body,
               cookies=cookies,
               meta=meta,
               encoding=encoding,
               priority=priority,
               dont_filter=dont_filter,
               errback=errback,
               cb_kwargs=cb_kwargs,
               flags=flags,
               **kwargs
           )

    def follow_all(self, urls: Any, callback: Callable[..., Any] | None = None, method: str = 'GET', headers: Any = None, body: Any = None,
                   cookies: Any = None, meta: Any = None, encoding: str | None = 'utf-8', priority: int = 0,
                   dont_filter: bool = False, errback: Callable[..., Any] | None = None, cb_kwargs: dict[str, Any] | None = None, flags: Any = None) -> Generator:
        if not hasattr(urls, '__iter__'):
            raise TypeError("'urls' argument must be an iterable")
        return (
            self.follow(
                url=url,
                callback=callback,
                method=method,
                headers=headers,
                body=body,
                cookies=cookies,
                meta=meta,
                encoding=encoding,
                priority=priority,
                dont_filter=dont_filter,
                errback=errback,
                cb_kwargs=cb_kwargs,
                flags=flags,
            )
            for url in urls
        )
