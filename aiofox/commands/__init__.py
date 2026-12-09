from __future__ import annotations

import os
import argparse
from collections.abc import Iterable
from typing import Any, Dict, TYPE_CHECKING


from aiofox.utils.common import arglist_to_dict
from aiofox.exceptions import UsageError
from aiofox.libs.extensions.feedexport import (
    feed_format_from_file_uri, normalize_feed_format)

if TYPE_CHECKING:
    from aiofox.crawler import Crawler
    from aiofox.settings import Settings


class AiofoxCommand:

    requires_project = False
    crawler_process: Any = None
    requires_process = True

    # default settings to be used for this command instead of global defaults
    default_settings: Dict[str, Any] = {}

    exitcode = 0

    def __init__(self) -> None:
        self.settings: Any = None  # set in aiofox.cmdline

    def set_crawler(self, crawler: Crawler) -> None:
        if hasattr(self, '_crawler'):
            raise RuntimeError("crawler already set")
        self._crawler = crawler

    def syntax(self) -> str:
        """
        Command syntax (preferably one-line). Do not include command name.
        """
        return ""

    def short_desc(self) -> str:
        """
        A short description of the command
        """
        return ""

    def long_desc(self) -> str:
        """A long description of the command. Return short description when not
        available. It cannot contain newlines since contents will be formatted
        by optparser which removes newlines and wraps text.
        """
        return self.short_desc()

    def help(self) -> str:
        """An extensive help for the command. It will be shown when using the
        "help" command. It can contain newlines since no post-formatting will
        be applied to its contents.
        """
        return self.long_desc()

    def add_options(self, parser: argparse.ArgumentParser) -> None:
        """
        Populate option parse with options available for this command
        """
        group = parser.add_argument_group(title='Global Options')
        group.add_argument("--logfile", metavar="FILE",
                           help="also write logs to FILE")
        group.add_argument("-L", "--loglevel", metavar="LEVEL", default=None,
                           help=f"log level (default: {self.settings['LOG_LEVEL']})")
        group.add_argument("--nolog", action="store_true",
                           help="disable logging completely")
        group.add_argument("--profile", metavar="FILE", default=None,
                           help="write python cProfile stats to FILE")
        group.add_argument("--pidfile", metavar="FILE",
                           help="write process ID to FILE")
        group.add_argument("-s", "--set", action="append", default=[], metavar="NAME=VALUE",
                           help="set/override setting (may be repeated)")

    def process_options(self, args: list[str], opts: argparse.Namespace) -> None:
        try:
            self.settings.setdict(arglist_to_dict(opts.set),
                                  priority='cmdline')
        except ValueError:
            raise UsageError("Invalid -s value, use -s NAME=VALUE", print_help=False)

        if opts.logfile:
            self.settings.set('LOG_ENABLED', True, priority='cmdline')
            self.settings.set('LOG_FILE', True, priority='cmdline')
            self.settings.set('LOG_FILENAME', opts.logfile, priority='cmdline')

        if opts.loglevel:
            self.settings.set('LOG_ENABLED', True, priority='cmdline')
            self.settings.set('LOG_LEVEL', opts.loglevel, priority='cmdline')

        if opts.nolog:
            self.settings.set('LOG_ENABLED', False, priority='cmdline')

        if opts.pidfile:
            with open(opts.pidfile, "w") as f:
                f.write(str(os.getpid()) + os.linesep)

    def run(self, args: list[str], opts: argparse.Namespace) -> None:
        """
        Entry point for running commands
        """
        raise NotImplementedError


class BaseRunSpiderCommand(AiofoxCommand):
    """
    Common class used to share functionality between the crawl, parse and runspider commands
    """
    def add_options(self, parser: argparse.ArgumentParser) -> None:
        AiofoxCommand.add_options(self, parser)
        parser.add_argument("-a", dest="spargs", action="append", default=[], metavar="NAME=VALUE",
                            help="set spider argument (may be repeated)")
        parser.add_argument("-o", "--output", metavar="FILE", action="append",
                            help="append scraped items to the end of FILE (use - for stdout)")
        parser.add_argument("-O", "--overwrite-output", metavar="FILE", action="append",
                            help="dump scraped items into FILE, overwriting any existing file")
        parser.add_argument("-t", "--output-format", metavar="FORMAT",
                            help="format to use for dumping items")

    def process_options(self, args: list[str], opts: argparse.Namespace) -> None:
        AiofoxCommand.process_options(self, args, opts)
        try:
            opts.spargs = arglist_to_dict(opts.spargs)
        except ValueError:
            raise UsageError("Invalid -a value, use -a NAME=VALUE", print_help=False)
        self._update_feeds(opts, self.settings)

    def _update_feeds(self, opts: argparse.Namespace, settings: Settings) -> None:
        """Turn -o / -O / -t into FEEDS entries, merged with the feeds already configured."""
        # tuples, not lists: the `aiofox.commands.list` submodule is bound to the name `list`
        # of this package once it is imported, which hides the built-in of the same name
        outputs = tuple(getattr(opts, 'output', None) or ())
        overwrites = tuple(getattr(opts, 'overwrite_output', None) or ())
        output_format = getattr(opts, 'output_format', None)

        if output_format and not (outputs or overwrites):
            raise UsageError('Cannot use -t/--output-format without -o or -O.')
        if output_format:
            output_format = normalize_feed_format(output_format)
        if len(set(outputs + overwrites)) != len(outputs + overwrites):
            raise UsageError('No duplicate output/overwrite values are allowed.')
        files = outputs + overwrites
        if '-' in files and len(files) > 1:
            raise UsageError('Only one output can be set to stdout ("-").')

        feeds = settings.getdict('FEEDS')
        for fname, overwrite in ([(o, False) for o in outputs]
                                 + [(o, True) for o in overwrites]):
            feed_format = output_format
            if not feed_format:
                if fname == '-':
                    raise UsageError(
                        'The output format must be given with -t when writing to stdout ("-").')
                feed_format = feed_format_from_file_uri(fname)
                if not feed_format:
                    raise UsageError(
                        f"Unrecognized output format for '{fname}'; specify it with -t/--output-format.")
            feeds[fname] = {**feeds.get(fname, {}), 'format': feed_format, 'overwrite': overwrite}
        settings.set('FEEDS', feeds, priority='cmdline')


class AiofoxHelpFormatter(argparse.HelpFormatter):
    """
    Help Formatter for aiofox command line help messages.
    """
    def __init__(self, prog: str, indent_increment: int = 2,
                 max_help_position: int = 24, width: int | None = None) -> None:
        super().__init__(prog, indent_increment=indent_increment,
                         max_help_position=max_help_position, width=width)

    def _join_parts(self, part_strings: Iterable[str]) -> str:
        # a copy of the sequence, it gets the titles and underlines inserted; not written
        # `list(...)`: once the commands were loaded, the name `list` of this module is
        # the `aiofox.commands.list` submodule
        parts = self.format_part_strings([*part_strings])
        return super()._join_parts(parts)

    def format_part_strings(self, part_strings: list[str]) -> list[str]:
        """
        Underline and title case command line help message headers.
        """
        if part_strings and part_strings[0].startswith("usage: "):
            part_strings[0] = "Usage\n=====\n  " + part_strings[0][len('usage: '):]
        # argparse hands a section in as `['\n', its heading, its items, '\n']`: only there is a part
        # ending in a colon a heading. Anywhere else it is text, such as the help of an option
        # that wraps right after one
        if len(part_strings) == 4 and part_strings[0] == '\n' and part_strings[3] == '\n':
            heading = part_strings[1]
            if heading.endswith(':\n'):
                char = '-' if "Global Options" in heading else '='
                part_strings[1] = heading[:-2].title()
                part_strings.insert(2, "\n" + char * len(part_strings[1]) + "\n")
        return part_strings
