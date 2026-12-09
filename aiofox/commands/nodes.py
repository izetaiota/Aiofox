"""``aiofox nodes``: the nodes of a crawl and what each of them has done, as the
``NodeStatus`` extension writes them to Redis."""
from __future__ import annotations

import json
import time

from datetime import datetime
from typing import TYPE_CHECKING, Any

from redis.exceptions import RedisError

from aiofox.commands import AiofoxCommand
from aiofox.exceptions import UsageError
from aiofox.libs.extensions.nodestatus import RUNNING, read_nodes
from aiofox.queue.redis import create_sync_redis_client

if TYPE_CHECKING:
    import argparse

HIDE_CURSOR, SHOW_CURSOR = '\x1b[?25l', '\x1b[?25h'
CLEAR_SCREEN = '\x1b[2J\x1b[H'
# (field of a node, title of its column, on which side it is written)
COLUMNS = (('node', 'NODE', '<'), ('shard', 'SHARD', '>'), ('status', 'STATUS', '<'),
           ('pages', 'PAGES', '>'), ('items', 'ITEMS', '>'), ('failed', 'FAILED', '>'),
           ('elapsed', 'ELAPSED', '>'), ('started', 'STARTED', '<'))


def duration(seconds: int) -> str:
    """A number of seconds as ``MM:SS``, or ``H:MM:SS`` from an hour on."""
    hours, rest = divmod(int(seconds), 3600)
    minutes, seconds = divmod(rest, 60)
    return f'{hours}:{minutes:02d}:{seconds:02d}' if hours else f'{minutes:02d}:{seconds:02d}'


def clock(timestamp: str) -> str:
    """A time as the nodes write it (ISO 8601, UTC), at the hour of this machine."""
    if not timestamp:
        return '-'
    try:
        return datetime.fromisoformat(timestamp).astimezone().strftime('%H:%M:%S')
    except ValueError:
        return timestamp


def cells_of(node: dict[str, Any]) -> list[str]:
    """What the row of *node* says, a cell per column."""
    return [node.get('node', '?'), '-' if node.get('shard') is None else str(node['shard']),
            node.get('status', '?'), *(str(node.get(field) or 0) for field in ('pages', 'items', 'failed')),
            duration(node.get('elapsed') or 0), clock(node.get('started') or '')]


def table_of(groups: list[tuple[str, list[dict[str, Any]]]]) -> list[str]:
    """The nodes of each spider as a table, with a line of totals; a line per
    spider that has none."""
    lines: list[str] = []
    for spider, nodes in groups:
        lines.append(f'{spider}: {len(nodes)} node(s), '
                     f'{sum(node.get("status") == RUNNING for node in nodes)} running')
        if not nodes:
            continue
        rows = [cells_of(node) for node in nodes]
        rows.append(['total', '', '', *(str(sum(node.get(field) or 0 for node in nodes))
                                        for field in ('pages', 'items', 'failed')), '', ''])
        widths = [max(len(row[column]) for row in rows + [[title] * len(COLUMNS)])
                  for column, (_, title, _) in enumerate(COLUMNS)]

        def line(cells: list[str]) -> str:
            return '  '.join(cell.rjust(widths[column]) if side == '>' else cell.ljust(widths[column])
                             for column, (cell, (_, _, side)) in enumerate(zip(cells, COLUMNS))).rstrip()

        lines.append(line([title for _, title, _ in COLUMNS]))
        lines.extend(line(row) for row in rows)
    return lines


def json_of(groups: list[tuple[str, list[dict[str, Any]]]]) -> str:
    """The nodes as a JSON list, the spider each belongs to in every object."""
    return json.dumps([{**node, 'spider': spider} for spider, nodes in groups for node in nodes],
                      indent=2, ensure_ascii=False)


class Command(AiofoxCommand):

    requires_project = False
    requires_process = False

    def syntax(self) -> str:
        return "[spider] [options]"

    def short_desc(self) -> str:
        return "Show the nodes of a crawl and what each of them has done"

    def long_desc(self) -> str:
        return ("Print, from Redis, the nodes that report how they are doing (the NodeStatus "
                "extension, NODE_STATUS_ENABLED): the host, the shard, the status, the pages, the "
                "items and the failed requests of each node, and the totals. Name a spider to see "
                "its nodes alone; without a name, every spider that has nodes is shown. A running "
                "node disappears from the list by itself once it stops reporting; a finished one is "
                "kept for NODE_STATUS_TTL seconds.")

    def add_options(self, parser: argparse.ArgumentParser) -> None:
        AiofoxCommand.add_options(self, parser)
        parser.add_argument("--watch", action="store_true",
                            help="refresh the table until interrupted")
        parser.add_argument("--interval", metavar="SEC", type=float, default=2.0,
                            help="seconds between two refreshes with --watch (default: 2)")
        parser.add_argument("--json", dest="as_json", action="store_true",
                            help="print the nodes as JSON, once")

    def run(self, args: list[str], opts: argparse.Namespace) -> None:
        if len(args) > 1:
            raise UsageError("The nodes command takes at most one spider name")
        assert self.settings is not None
        spider = args[0] if args else None
        template = self.settings['NODE_STATUS_KEY']
        try:
            server = create_sync_redis_client(self.settings.get('REDIS_URI') or self.settings.get('REDIS_TCP'))
        except (RedisError, ValueError) as exc:  # nothing answers, or the address is not one
            self._unreachable(exc)
            return
        try:
            if opts.watch and not opts.as_json:
                self.watch(server, template, spider, opts.interval)
            else:
                self.show(server, template, spider, opts.as_json)
        finally:
            server.close()

    def _unreachable(self, exc: Exception) -> None:
        print(f"Could not read the nodes from Redis: {exc}")
        self.exitcode = 1

    def show(self, server: Any, template: str, spider: str | None, as_json: bool = False) -> None:
        """Print the nodes once, as a table or as JSON."""
        try:
            groups = read_nodes(server, template, spider)
        except RedisError as exc:
            self._unreachable(exc)
            return
        if as_json:
            print(json_of(groups))
            return
        if not any(nodes for _, nodes in groups):
            print(f"No node of the spider {spider} reports in Redis." if spider
                  else "No node reports in Redis (a crawl reports with NODE_STATUS_ENABLED = True).")
            return
        for line in table_of(groups):
            print(line)

    def watch(self, server: Any, template: str, spider: str | None, interval: float) -> None:
        """Print the table again and again, on a cleared screen, until interrupted."""
        print(HIDE_CURSOR, end='', flush=True)
        try:
            while True:
                print(CLEAR_SCREEN, end='')
                self.show(server, template, spider)
                print(f"Every {interval:g} s; Ctrl+C to stop.", flush=True)
                time.sleep(interval)
        except KeyboardInterrupt:
            pass
        finally:
            print(SHOW_CURSOR, end='')
