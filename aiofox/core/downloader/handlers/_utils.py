"""What the HTTP download handlers compute the same way."""
from __future__ import annotations

import random
import ssl

from typing import Any

from anti_header import Headers
from anti_useragent.utils.cipers import generate_cipher


def request_headers(request: Any) -> Any:
    """The headers of *request* as the HTTP libraries take them: a plain dict."""
    headers = request.headers
    if isinstance(headers, Headers):
        return headers.to_unicode_dict()
    return headers


def cipher_context(logger: Any) -> ssl.SSLContext | None:
    """A default TLS context with one of the random cipher suites of anti_useragent.

    ``None`` (the library's own default) when the suite cannot be installed;
    the failure is logged.
    """
    try:
        context = ssl.create_default_context()
        context.set_ciphers(generate_cipher())
        return context
    except Exception as exc:
        logger.warning(f"Error configuring the TLS cipher suite: {exc!r}")
        return None


def cipher_index(enabled: bool, count: int) -> int:
    """Which client to use: ``-1`` for the one without a cipher suite, else one at random."""
    return random.randrange(count) if enabled else -1
