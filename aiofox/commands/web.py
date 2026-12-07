"""``aiofox web``: the Web UI of a project (inside a project only)."""
from __future__ import annotations

from pathlib import Path
from typing import TYPE_CHECKING, Any

from aiofox.commands import AiofoxCommand
from aiofox.exceptions import UsageError
from aiofox.utils.common import closest_aiofox_cfg

if TYPE_CHECKING:
    import argparse


class Command(AiofoxCommand):

    requires_project = True
    requires_process = False

    def syntax(self) -> str:
        return "[options]"

    def short_desc(self) -> str:
        return "Open the Web UI: run spiders, watch and stop crawls"

    def long_desc(self) -> str:
        return ("Serve the Web UI of the project and open a browser for it. A crawl started "
                "from it runs in a process of its own and goes on running when the UI ends; "
                "the UI takes such crawls up again on its next start.")

    def add_options(self, parser: argparse.ArgumentParser) -> None:
        AiofoxCommand.add_options(self, parser)
        parser.add_argument("--host", metavar="ADDRESS", default=None,
                            help="address to listen on (default: WEB_HOST)")
        parser.add_argument("--port", metavar="PORT", type=int, default=None,
                            help="port to listen on, 0 to have one picked (default: WEB_PORT)")
        parser.add_argument("--no-browser", dest="open_browser", action="store_false", default=None,
                            help="do not open a browser for the UI")

    def run(self, args: list[str], opts: argparse.Namespace) -> None:
        # only this command serves pages: the others should not pay for importing them
        from aiofox.libs.webui.app import create_app
        from aiofox.libs.webui.auth import DEFAULT_PASSWORD, is_loopback
        from aiofox.libs.webui.server import serve

        if args:
            raise UsageError("The web command takes no argument")
        settings: Any = self.settings
        host = opts.host or str(settings.get('WEB_HOST') or '127.0.0.1')
        port = opts.port if opts.port is not None else settings.getint('WEB_PORT')
        # the default password is in the manual: it keeps nobody out who is not on this machine
        if not is_loopback(host) and str(settings.get('WEB_PASSWORD') or '') in ('', DEFAULT_PASSWORD):
            raise UsageError("WEB_PASSWORD must be set, and not be the default, to listen on an address "
                             "other machines can reach")
        if opts.open_browser is None:
            opts.open_browser = settings.getbool('WEB_OPEN_BROWSER')
        project = Path(closest_aiofox_cfg() or '.').resolve().parent
        serve(create_app(settings, project, host), host, port, opts.open_browser)  # said of itself as it listens
