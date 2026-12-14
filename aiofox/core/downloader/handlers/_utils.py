"""What the HTTP download handlers compute the same way."""
from __future__ import annotations

import random
import ssl

from typing import Any
from urllib.parse import urlsplit, urlunsplit

from anti_header import Headers
from anti_useragent.utils.cipers import generate_cipher


def redact_proxy(proxy: Any) -> str:
    """Return a log-safe string representation of *proxy* with credentials masked."""
    if isinstance(proxy, dict):
        return str({scheme: redact_proxy(url) for scheme, url in proxy.items()})
    text = str(proxy or '')
    if not text:
        return ''
    try:
        parts = urlsplit(text)
    except ValueError:
        return '***'
    if parts.username is None and parts.password is None:
        return text
    host = parts.hostname or ''
    if ':' in host and not host.startswith('['):
        host = f'[{host}]'
    port = f':{parts.port}' if parts.port is not None else ''
    return urlunsplit((parts.scheme, f'***@{host}{port}', parts.path, parts.query, parts.fragment))


def request_headers(request: Any) -> Any:
    """The headers of *request* as the HTTP libraries take them: a plain dict."""
    headers = request.headers
    if isinstance(headers, Headers):
        return headers.to_unicode_dict()
    return headers


def cipher_context(logger: Any, verify: bool = True) -> ssl.SSLContext | None:
    """A default TLS context with one of the random cipher suites of anti_useragent.

    ``None`` (the library's own default) when the suite cannot be installed;
    the failure is logged.
    """
    try:
        context = ssl.create_default_context()
        if not verify:
            context.check_hostname = False
            context.verify_mode = ssl.CERT_NONE
        context.set_ciphers(generate_cipher())
        return context
    except Exception as exc:
        logger.warning(f"Error configuring the TLS cipher suite: {exc!r}")
        return None


def cipher_index(enabled: bool, count: int) -> int:
    """Which client to use: ``-1`` for the one without a cipher suite, else one at random."""
    return random.randrange(count) if enabled else -1
