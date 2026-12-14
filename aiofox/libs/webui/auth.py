"""Who may use the Web UI: one username and password, ``aiofox`` / ``aiofox`` unless the project
says otherwise in ``WEB_USERNAME`` / ``WEB_PASSWORD``. Where no password is set (this machine
alone can reach the UI), nobody is asked.

A login is a token, kept in memory for as long as the UI runs and no longer than ``TTL``.
It goes with every request in the ``Authorization`` header, or in a cookie where no header
can be sent (the event stream of a page); the cookie is ``HttpOnly``, so that no script of
the page reads it.
"""

from __future__ import annotations

import asyncio
import hmac
import ipaddress
import secrets
import time
from collections import OrderedDict

COOKIE = 'aiofox_web'  # the token, for the request that cannot carry a header
TTL = 12 * 3600.0  # seconds a login lasts
DELAY = 0.5  # seconds a wrong login takes, so that guessing stays slow
MAX_TOKENS = 1000  # maximum active login tokens kept in memory
MAX_FAILURES = 5  # consecutive wrong logins from one client before cooldown
LOCKOUT_SECONDS = 60.0  # cooldown window after MAX_FAILURES wrong logins
DEFAULT_USERNAME = 'aiofox'  # the account of every aiofox, until the project sets its own
DEFAULT_PASSWORD = 'aiofox'


def is_loopback(host: str) -> bool:
    """Whether the address can only be reached from this machine."""
    try:
        return ipaddress.ip_address(host.split('%')[0]).is_loopback
    except ValueError:
        return host.lower() == 'localhost'


class Auth:
    """The one account of the UI, and the logins it accepted."""

    def __init__(self, username: str, password: str, ttl: float = TTL,
                 max_tokens: int = MAX_TOKENS) -> None:
        self.username = username
        self.password = password
        self.ttl = ttl
        self.max_tokens = max(1, int(max_tokens))
        self.tokens: OrderedDict[str, float] = OrderedDict()  # token -> when it runs out
        self._failures: dict[str, tuple[int, float]] = {}
        self._failure_lock = asyncio.Lock()

    @property
    def required(self) -> bool:
        """Whether a password is asked for."""
        return bool(self.password)

    @property
    def is_default(self) -> bool:
        """Whether the account is the one every aiofox starts with: that password is no secret,
        and the pages may say so. It is only ever reached from this machine (see ``aiofox web``)."""
        return self.required and self.username == DEFAULT_USERNAME and self.password == DEFAULT_PASSWORD

    async def login(self, username: str, password: str, client: str = '') -> str | None:
        """A token for a login; ``None`` for a wrong username or password, after a pause.

        Where no password is set (this machine alone can reach the UI) every login is
        a right one: the token then only tells the page's requests apart."""
        key = client or 'default'
        now = time.monotonic()
        failed_entry = self._failures.get(key)
        if failed_entry is not None:
            count, until = failed_entry
            if until <= now:
                self._failures.pop(key, None)
            elif count >= MAX_FAILURES:
                await asyncio.sleep(DELAY)
                return None

        right = (not self.password
                 or (hmac.compare_digest(username.encode(), self.username.encode())
                     and hmac.compare_digest(password.encode(), self.password.encode())))
        if not right:
            async with self._failure_lock:
                self._forget_expired_failures(time.monotonic())
                prev_count, prev_until = self._failures.get(key, (0, 0.0))
                now = time.monotonic()
                if prev_until <= now:
                    prev_count = 0
                self._failures[key] = (prev_count + 1, now + LOCKOUT_SECONDS)
                await asyncio.sleep(DELAY)
            return None
        self._failures.pop(key, None)
        self.forget_expired()
        while len(self.tokens) >= self.max_tokens:
            self.tokens.popitem(last=False)
        token = secrets.token_urlsafe(32)
        self.tokens[token] = time.monotonic() + self.ttl
        return token

    def _forget_expired_failures(self, now: float) -> None:
        for key, (_, until) in list(self._failures.items()):
            if until <= now:
                del self._failures[key]

    def accepts(self, token: str | None) -> bool:
        """Whether a token is one of the logins that last."""
        self.forget_expired()
        return bool(token) and token in self.tokens

    def forget(self, token: str | None) -> None:
        self.tokens.pop(token or '', None)

    def forget_expired(self) -> None:
        now = time.monotonic()
        for token, until in list(self.tokens.items()):
            if until <= now:
                del self.tokens[token]
