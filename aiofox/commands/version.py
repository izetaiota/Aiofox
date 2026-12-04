from __future__ import annotations

from typing import TYPE_CHECKING

import aiofox
from aiofox.commands import AiofoxCommand

if TYPE_CHECKING:
    import argparse


class Command(AiofoxCommand):

    default_settings = {'LOG_ENABLED': False,
                        'SPIDER_LOADER_WARN_ONLY': True}
    requires_process = False

    def syntax(self) -> str:
        return "[-v]"

    def short_desc(self) -> str:
        return "Print aiofox version"

    def add_options(self, parser: argparse.ArgumentParser) -> None:
        AiofoxCommand.add_options(self, parser)
        parser.add_argument("--verbose", "-v", dest="verbose", action="store_true",
                            help="also display twisted/python/platform info (useful for bug reports)")

    def run(self, args: list[str], opts: argparse.Namespace) -> None:
        # if opts.verbose:
        #     versions = aiofox_components_versions()
        #     width = max(len(n) for (n, _) in versions)
        #     for name, version in versions:
        #         print(f"{name:<{width}} : {version}")
        # else:
        print(f"AIOFOX {aiofox.__version__}")
