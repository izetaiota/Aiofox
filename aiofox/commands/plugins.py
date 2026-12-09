"""``aiofox plugins``: the plugins installed, what each of them adds, and which
of them the project at hand turns on."""
from __future__ import annotations

from typing import TYPE_CHECKING

from aiofox.commands import AiofoxCommand
from aiofox.exceptions import UsageError
from aiofox.plugins import GROUP, additions_of, describe, installed_plugins
from aiofox.utils.common import inside_project

if TYPE_CHECKING:
    import argparse


class Command(AiofoxCommand):

    requires_project = False
    requires_process = False

    def syntax(self) -> str:
        return "[options]"

    def short_desc(self) -> str:
        return "List the installed plugins and what they add"

    def long_desc(self) -> str:
        return (f"Print every installed plugin (a package with an entry point in the group {GROUP!r}) "
                "with what it adds: middlewares, item pipelines, extensions and settings. "
                "Inside a project, each line also says whether the project turns the plugin on "
                "(its class is in PLUGINS); a plugin named in PLUGINS without an entry point "
                "is listed as well.")

    def run(self, args: list[str], opts: argparse.Namespace) -> None:
        if args:
            raise UsageError("The plugins command takes no argument")
        assert self.settings is not None
        inproject = inside_project()
        enabled = tuple(self.settings.getdict('PLUGINS') or {}) if inproject else ()
        lines = []
        installed = installed_plugins()
        for plugin in installed:
            where = f"{plugin.package} {plugin.version}" if plugin.package else 'version unknown'
            lines.append(f"{plugin.name} ({where})  " + ('enabled' if plugin.path in enabled else 'not enabled'))
            lines.extend(self._says(plugin.path))
        # turned on by the project though its package declares no entry point
        for path in enabled:
            if path not in {plugin.path for plugin in installed}:
                lines.append(f"{path}  enabled (no entry point: no package declares it)")
                lines.extend(self._says(path))
        if lines:
            print("Installed plugins:")
            for line in lines:
                print(line)
        else:
            print("No plugin is installed (aiofox newplugin <name> creates one).")
        if not inproject:
            print("\nRun it inside a project to see which plugins it enables.")

    def _says(self, path: str) -> list[str]:
        """What the plugin at *path* adds, as lines; or why it could not be asked."""
        try:
            return ['    ' + line for line in describe(additions_of(path))]
        except Exception as exc:
            self.exitcode = 1
            return [f'    could not be loaded: {exc!r}']
