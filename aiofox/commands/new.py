from aiofox.commands.startproject import Command as StartProjectCommand


class Command(StartProjectCommand):

    def short_desc(self):
        return "Create new project (shortcut for startproject)"
