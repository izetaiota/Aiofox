from __future__ import annotations

import re
import string
from importlib.util import find_spec
from os.path import join, exists, abspath
from typing import TYPE_CHECKING

import aiofox
from aiofox.commands import AiofoxCommand
from aiofox.utils.template import copy_tree, render_templatefile, string_camelcase
from aiofox.exceptions import UsageError

if TYPE_CHECKING:
    import argparse


TEMPLATES_TO_RENDER = (
    ('aiofox.cfg',),
    ('settings.py.tmpl',),
    ('pipelines.py.tmpl',),
    ('middlewares.py.tmpl',),
    ('start.py.tmpl',),
)


class Command(AiofoxCommand):

    requires_project = False
    default_settings = {'LOG_ENABLED': False,
                        'SPIDER_LOADER_WARN_ONLY': True}
    requires_process = False

    def syntax(self) -> str:
        return "<project_name> [project_dir]"

    def short_desc(self) -> str:
        return "Create new project"

    def _is_valid_name(self, project_name: str) -> bool:
        def _module_exists(module_name: str) -> bool:
            spec = find_spec(module_name)
            return spec is not None and spec.loader is not None

        if not re.search(r'^[_a-zA-Z]\w*$', project_name):
            print('Error: Project names must begin with a letter and contain'
                  ' only\nletters, numbers and underscores')
        elif _module_exists(project_name):
            print(f'Error: Module {project_name!r} already exists')
        else:
            return True
        return False

    def _copytree(self, src: str, dst: str) -> None:
        copy_tree(src, dst)

    def run(self, args: list[str], opts: argparse.Namespace) -> None:
        if len(args) not in (1, 2):
            raise UsageError()

        project_name = args[0]
        project_dir = args[0]

        if len(args) == 2:
            project_dir = args[1]

        if exists(join(project_dir, 'aiofox.cfg')):
            self.exitcode = 1
            print(f'Error: aiofox.cfg already exists in {abspath(project_dir)}')
            return

        if not self._is_valid_name(project_name):
            self.exitcode = 1
            return

        self._copytree(self.templates_dir, abspath(project_dir))
        # move(join(project_dir, 'module'), join(project_dir, project_name))
        for paths in TEMPLATES_TO_RENDER:
            path = join(*paths)
            tplfile = join(project_dir, string.Template(path).substitute(project_name=project_name))
            render_templatefile(tplfile, project_name=project_name, ProjectName=string_camelcase(project_name))
        print(f"New Aiofox project '{project_name}', using template directory "
              f"'{self.templates_dir}', created in:")
        print(f"    {abspath(project_dir)}\n")
        print("You can start your first spider with:")
        print(f"    cd {project_dir}")
        print("    aiofox genspider/onespider example")

    @property
    def templates_dir(self) -> str:
        return join(
            self.settings['TEMPLATES_DIR'] or join(aiofox.__path__[0], 'templates'),
            'project'
        )
