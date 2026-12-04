"""Turn the exceptions of the HTTP libraries into Aiofox's download errors.

Without this, only the failures of the default handler were reported in terms
the rest of Aiofox understands: the retry middleware gave up on errors it did
not recognize, and errbacks saw library types that differed per handler.
"""
from __future__ import annotations

import asyncio

from typing import TYPE_CHECKING, Any, NoReturn

from aiofox import exceptions as aiofox_exceptions

if TYPE_CHECKING:
    from aiofox.http import Request

# by name: the HTTP libraries are optional dependencies, their classes are not imported here
_TIMEOUT_NAMES = frozenset({
    'Timeout', 'TimeoutException', 'ReadTimeout', 'ConnectTimeout', 'WriteTimeout',
    'PoolTimeout', 'ConnectTimeoutError', 'ReadTimeoutError', 'WriteTimeoutError',
    'ConnectionTimeoutError', 'SocketTimeoutError', 'ServerTimeoutError',
    'OperationTimeout',
})
_CONNECTION_NAMES = frozenset({
    'ConnectionError', 'RequestError', 'TransportError', 'NetworkError', 'ConnectError',
    'ReadError', 'WriteError', 'CloseError', 'ClientConnectionError', 'ClientConnectorError',
    'ClientOSError', 'ClientSSLError', 'ClientConnectorSSLError', 'ClientConnectorCertificateError',
    'ProxyError', 'SSLError',
})


def translate_exception(exc: BaseException) -> Exception:
    """Return the Aiofox download error matching *exc*.

    Timeouts give :class:`~aiofox.exceptions.TimeoutError`, network failures
    :class:`~aiofox.exceptions.ConnectionError`, anything else
    :class:`~aiofox.exceptions.DownloadError`. The original exception is kept
    as the ``__cause__`` of the error raised by ``raise_download_error``.
    """
    if isinstance(exc, aiofox_exceptions.DownloadError):
        return exc
    message = str(exc) or type(exc).__name__
    mro_names = {cls.__name__ for cls in type(exc).__mro__}
    if isinstance(exc, asyncio.TimeoutError) or mro_names & _TIMEOUT_NAMES:
        return aiofox_exceptions.TimeoutError(message)
    # an OSError here is the socket itself failing (connection reset, refused, DNS, ...)
    if mro_names & _CONNECTION_NAMES or isinstance(exc, (ConnectionError, OSError)):
        return aiofox_exceptions.ConnectionError(message)
    return aiofox_exceptions.DownloadError(f"Unexpected error: {exc}")


def raise_download_error(exc: BaseException, request: Request, logger: Any) -> NoReturn:
    """Log *exc* and raise it as an Aiofox download error (see ``translate_exception``).

    Timeouts and network failures are worth a warning, the rest an error.
    """
    url = getattr(request, 'url', request)
    error = translate_exception(exc)
    if isinstance(error, aiofox_exceptions.TimeoutError):
        logger.warning(f"Request to {url} timed out: {str(exc)}")
        raise aiofox_exceptions.TimeoutError(f"Request to {url} timed out") from exc
    if isinstance(error, aiofox_exceptions.ConnectionError):
        logger.warning(f"Request to {url} failed: {str(exc)}")
        raise aiofox_exceptions.ConnectionError(f"Request to {url} failed: {str(exc)}") from exc
    logger.error(f"Unexpected error when downloading {url}: {str(exc)}")
    raise error from exc
