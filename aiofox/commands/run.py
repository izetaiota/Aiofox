from __future__ import annotations

import os

from typing import TYPE_CHECKING

from aiofox.commands import BaseRunSpiderCommand
from aiofox.commands.runspider import _import_file, iter_spider_classes
from aiofox.exceptions import UsageError
from aiofox.inject import DependencyInjection

if TYPE_CHECKING:
    import argparse


class Command(BaseRunSpiderCommand):
    """Run a spider without naming the exact command for it.

    ``aiofox run spider.py`` behaves like ``runspider``; ``aiofox run name``
    like ``crawl``; and inside a project ``aiofox run`` alone picks the
    project's spider when it defines exactly one.
    """

    requires_project = False

    def syntax(self) -> str:
        return "[options] [ <spider_file> | <spider> ]"

    def short_desc(self) -> str:
        return "Run a standalone spider file, or a project spider"

    def long_desc(self) -> str:
        return ("Run the spider defined in the given file (like runspider), or the named "
                "project spider (like crawl). Inside a project and without arguments, run "
                "the project's spider when it defines exactly one.")

    def run(self, args: list[str], opts: argparse.Namespace) -> None:
        if len(args) > 1:
            raise UsageError()
        target = args[0] if args else None

        if target is not None and target.endswith(('.py', '.pyw')):
            self._run_file(target, opts)
        else:
            self._run_project_spider(target, opts)

        self.crawler_process.start()

        if self.crawler_process.bootstrap_failed:
            self.exitcode = 1

    def _run_file(self, filename: str, opts: argparse.Namespace) -> None:
        if not os.path.exists(filename):
            raise UsageError(f"File not found: {filename}\n")
        try:
            module = _import_file(filename)
        except (ImportError, ValueError) as e:
            raise UsageError(f"Unable to load {filename!r}: {e}\n")
        spclasses = list(iter_spider_classes(module))
        if not spclasses:
            raise UsageError(f"No spider found in file: {filename}\n")
        self.crawler_process.crawl(spclasses.pop(), **opts.spargs)

    def _run_project_spider(self, name: str | None, opts: argparse.Namespace) -> None:
        module = self.settings.get('NEWSPIDER_MODULE')
        if not module:
            raise UsageError(
                "No active project: run this from a project directory, "
                "or pass a spider file (aiofox run spider.py)")
        path = './' + module
        spiders = DependencyInjection.load_all_spider(path)
        if not spiders:
            raise UsageError(f"No spider found in module {module!r}")

        if name is not None:
            if name not in spiders:
                raise UsageError(f"Spider not found: {name}")
            spidercls = spiders[name]
        elif len(spiders) == 1:
            spidercls = next(iter(spiders.values()))
        else:
            raise UsageError(
                "The project defines several spiders, name the one to run "
                f"(aiofox run <spider>): {', '.join(sorted(spiders))}")
        self.crawler_process.crawl(spidercls, **opts.spargs)
