from __future__ import annotations

from typing import TYPE_CHECKING

from aiofox.commands import AiofoxCommand
from aiofox.commands.genspider import DEFAULT_START_URL, Command

if TYPE_CHECKING:
    import argparse


class OCommand(Command):

    def short_desc(self) -> str:
        return "Generate new spider in xxx.py using pre-defined templates"

    def long_desc(self) -> str:
        return ("Generate a new standalone spider file in the current directory from a "
                "template. The optional domain is where the spider starts, e.g. "
                "`aiofox onespider quotes quotes.toscrape.com` gives "
                f"start_urls = ['https://quotes.toscrape.com/']; without it the spider "
                f"starts at {DEFAULT_START_URL}.")

    def add_options(self, parser: argparse.ArgumentParser) -> None:
        AiofoxCommand.add_options(self, parser)
        parser.add_argument("-l", "--list", dest="list", action="store_true",
                            help="List available templates")
        parser.add_argument("-d", "--dump", dest="dump", metavar="TEMPLATE",
                            help="Dump template to standard output")
        parser.add_argument("-t", "--template", dest="template", default="crawl",
                            help="Uses a custom template.")
        parser.add_argument("--force", dest="force", action="store_true",
                            help="If the spider already exists, overwrite it with the template")