"""What the browser does in a page once it is loaded.

``meta["playwright_page_action"]`` makes the handler interact with the page
before reading its content. It is either a callable taking the Playwright page
(a coroutine function, or a function returning an awaitable) or steps declared
as data, run in order::

    [
        {"fill": ["#keywords", "aiofox"]},
        {"press": "Enter"},
        {"wait_for": ".result"},
        {"scroll": 800},
        {"wait": 500},
    ]

A single step may be given without the list. The actions share the time
budget of the request with the navigation (``PLAYWRIGHT_PAGE_TIMEOUT`` or
``meta["playwright_timeout"]``): what is left of it when a step starts is all
the step may take.
"""
from __future__ import annotations

import asyncio
import inspect
import time

from collections.abc import Awaitable, Callable
from typing import Any

from aiofox import exceptions as aiofox_exceptions


def remaining_ms(deadline: float) -> int:
    """The time left before *deadline*, in milliseconds and never less than one."""
    return max(1, int((deadline - time.monotonic()) * 1000))


async def within_budget(awaitable: Any, deadline: float) -> Any:
    """Await *awaitable*, giving up once the time budget is spent."""
    seconds = deadline - time.monotonic()
    if seconds <= 0:
        close = getattr(awaitable, 'close', None)
        if callable(close):
            close()
        raise aiofox_exceptions.TimeoutError(
            'the time budget of the request is spent')
    try:
        return await asyncio.wait_for(awaitable, timeout=seconds)
    except asyncio.TimeoutError:
        raise aiofox_exceptions.TimeoutError(
            'the page did not react within the time budget of the request') from None


async def _click(page: Any, selector: str, deadline: float) -> None:
    await page.click(selector, timeout=remaining_ms(deadline))


async def _fill(page: Any, arg: Any, deadline: float) -> None:
    try:
        selector, value = arg
    except (TypeError, ValueError):
        raise ValueError(f'"fill" takes [selector, value], got {arg!r}') from None
    await page.fill(selector, value, timeout=remaining_ms(deadline))


async def _press(page: Any, key: str, deadline: float) -> None:
    await page.keyboard.press(key)


# run in the page after a wheel event: resolves once the scroll position
# stopped moving (for a few frames at least, a smooth scroll takes longer)
_SCROLL_SETTLED = '''new Promise(resolve => {
    let last = window.scrollX + ':' + window.scrollY, still = 0, frames = 0;
    const tick = () => {
        const now = window.scrollX + ':' + window.scrollY;
        still = now === last ? still + 1 : 0;
        last = now;
        frames += 1;
        if (frames >= 3 && still >= 3) resolve();
        else requestAnimationFrame(tick);
    };
    tick();
})'''


async def _scroll(page: Any, pixels: int | float, deadline: float) -> None:
    # a real wheel event: lazy-loading pages react to it as they do to a user.
    # The browser applies it a few frames after the call returned, so the step
    # waits for the scroll to settle before the next one (or the screenshot) runs
    await page.mouse.wheel(0, int(pixels))
    await within_budget(page.evaluate(_SCROLL_SETTLED), deadline)


async def _wait_for(page: Any, selector: str, deadline: float) -> None:
    await page.wait_for_selector(selector, timeout=remaining_ms(deadline))


async def _wait(page: Any, milliseconds: int | float, deadline: float) -> None:
    await page.wait_for_timeout(min(int(milliseconds), remaining_ms(deadline)))


_STEPS: dict[str, Callable[[Any, Any, float], Awaitable[None]]] = {
    'click': _click,
    'fill': _fill,
    'press': _press,
    'scroll': _scroll,
    'wait_for': _wait_for,
    'wait': _wait,
}


async def run_page_actions(page: Any, actions: Callable[[Any], Any] | dict[str, Any] | list[dict[str, Any]],
                           deadline: float) -> None:
    """Run *actions* in *page*; see the module docstring for what they may be."""
    if callable(actions):
        result = actions(page)
        if inspect.isawaitable(result):
            await within_budget(result, deadline)
        return
    if isinstance(actions, dict):
        actions = [actions]
    for step in actions:
        if not isinstance(step, dict) or len(step) != 1:
            raise ValueError(f'a page action is a dict with one instruction, got {step!r}')
        name, arg = next(iter(step.items()))
        if name not in _STEPS:
            raise ValueError(
                f'unknown page action {name!r}; expected one of: {", ".join(_STEPS)}')
        await _STEPS[name](page, arg, deadline)
