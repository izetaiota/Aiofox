from __future__ import annotations

from aiofox.commands.startproject import Command as StartProjectCommand


class Command(StartProjectCommand):

    def short_desc(self) -> str:
        return "Create new project (shortcut for startproject)"
