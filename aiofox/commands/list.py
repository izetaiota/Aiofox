"""``aiofox list``: the spiders a project defines (inside a project only)."""
from __future__ import annotations

from typing import Any

from aiofox.commands import AiofoxCommand
from aiofox.exceptions import UsageError
from aiofox.inject import DependencyInjection


class Command(AiofoxCommand):

    requires_project = True
    requires_process = False

    def syntax(self) -> str:
        return "[options]"

    def short_desc(self) -> str:
        return "List the spiders of the project"

    def long_desc(self) -> str:
        return "Print the name of every spider the project defines, one per line, sorted."

    def run(self, args: list[str], opts: Any) -> None:
        if args:
            raise UsageError("The list command takes no argument")
        assert self.settings is not None
        module = self.settings.get('NEWSPIDER_MODULE')
        if not module:
            raise UsageError("No active project: run this command from a project directory")
        spiders = DependencyInjection.load_all_spider('./' + module)
        for name in sorted(spiders):
            print(name)
