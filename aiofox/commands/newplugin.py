"""``aiofox newplugin``: a plugin package from the plugin template."""
from __future__ import annotations

import os
import re

from importlib.util import find_spec
from os.path import abspath, exists, join
from typing import TYPE_CHECKING

import aiofox
from aiofox.commands import AiofoxCommand
from aiofox.exceptions import UsageError
from aiofox.utils.template import copy_tree, render_templatefile, string_camelcase

if TYPE_CHECKING:
    import argparse


# a plugin is named like a module; its package is aiofox_<name>
NAME = re.compile(r'[a-z][a-z0-9_]*')
# where the package is in the template; it is renamed after the plugin
PACKAGE_DIRECTORY = ('src', 'aiofox_plugin')


class Command(AiofoxCommand):

    requires_project = False
    requires_process = False
    default_settings = {'LOG_ENABLED': False}

    def syntax(self) -> str:
        return "<name> [project_dir]"

    def short_desc(self) -> str:
        return "Create a new Aiofox plugin package"

    def long_desc(self) -> str:
        return ("Create a plugin package aiofox_<name> in <project_dir> (aiofox-<name> by default) from "
                "the plugin template: a pip-installable package with a plugin class, a downloader "
                "middleware, an item pipeline, a test and a README. The name starts with a lower-case "
                "letter and is made of lower-case letters, digits and underscores.")

    def run(self, args: list[str], opts: argparse.Namespace) -> None:
        if len(args) not in (1, 2):
            raise UsageError()

        name = args[0]
        project_dir = args[1] if len(args) == 2 else f'aiofox-{name}'
        package = f'aiofox_{name}'

        if not NAME.fullmatch(name):
            self.exitcode = 1
            print('Error: Plugin names must begin with a lower-case letter and contain'
                  ' only\nlower-case letters, numbers and underscores')
            return
        if exists(join(project_dir, 'pyproject.toml')):
            self.exitcode = 1
            print(f'Error: pyproject.toml already exists in {abspath(project_dir)}')
            return
        if find_spec(package) is not None:
            self.exitcode = 1
            print(f'Error: Module {package!r} already exists')
            return

        target = abspath(project_dir)
        copy_tree(self.templates_dir, target)
        for directory, _, files in os.walk(target):
            for filename in sorted(files):
                if filename.endswith('.tmpl'):
                    render_templatefile(
                        join(directory, filename), name=name, package=package,
                        Name=string_camelcase(name), NAME=name.upper())
        os.rename(join(target, *PACKAGE_DIRECTORY), join(target, PACKAGE_DIRECTORY[0], package))
        print(f"New Aiofox plugin '{name}', using template directory '{self.templates_dir}', created in:")
        print(f"    {target}\n")
        print("Install it where Aiofox is (pip install -e .), then name it in a project's settings.py:")
        print(f'    PLUGINS = {{"{package}.Plugin": 0}}')

    @property
    def templates_dir(self) -> str:
        return join(
            self.settings['TEMPLATES_DIR'] or join(aiofox.__path__[0], 'templates'),
            'plugin'
        )
