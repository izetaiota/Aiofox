from __future__ import annotations

import os
import shutil
import string

from importlib import import_module
from os.path import join, dirname, abspath, exists, splitext
from typing import TYPE_CHECKING, cast
from urllib.parse import urlparse

import aiofox
from aiofox.commands import AiofoxCommand
from aiofox.utils.template import render_templatefile, string_camelcase
from aiofox.exceptions import UsageError

if TYPE_CHECKING:
    import argparse

# where a generated spider starts when no domain is given on the command line
DEFAULT_START_URL = 'https://example.com/'


def sanitize_module_name(module_name: str) -> str:
    """Sanitize the given module name, by replacing dashes and points
    with underscores and prefixing it with a letter if it doesn't start
    with one
    """
    module_name = module_name.replace('-', '_').replace('.', '_')
    if module_name[0] not in string.ascii_letters:
        module_name = "a" + module_name
    return module_name


def start_url(target: str) -> str:
    """The URL a generated spider starts from, for the *target* given on the
    command line: a domain (``https://`` is assumed, and a bare domain gets
    its root path) or a full URL.
    """
    target = target.strip()
    if '://' not in target:
        target = f'https://{target}'
    if not urlparse(target).path:
        target += '/'
    return target


class Command(AiofoxCommand):

    requires_project = False
    default_settings = {'LOG_ENABLED': False}
    requires_process = False

    def syntax(self) -> str:
        return "[options] <name> [domain]"

    def short_desc(self) -> str:
        return "Generate new spider in project using pre-defined templates"

    def long_desc(self) -> str:
        return ("Generate a new spider in the current project from a template. The optional "
                "domain is where the spider starts, e.g. `aiofox genspider quotes "
                "quotes.toscrape.com` gives start_urls = ['https://quotes.toscrape.com/']; "
                f"without it the spider starts at {DEFAULT_START_URL}.")

    def add_options(self, parser: argparse.ArgumentParser) -> None:
        AiofoxCommand.add_options(self, parser)
        parser.add_argument("-l", "--list", dest="list", action="store_true",
                            help="List available templates")
        parser.add_argument("-d", "--dump", dest="dump", metavar="TEMPLATE",
                            help="Dump template to standard output")
        parser.add_argument("-t", "--template", dest="template", default="basic",
                            help="Uses a custom template.")
        parser.add_argument("--force", dest="force", action="store_true",
                            help="If the spider already exists, overwrite it with the template")

    def run(self, args: list[str], opts: argparse.Namespace) -> None:
        if opts.list:
            self._list_templates()
            return
        if opts.dump:
            template_file = self._find_template(opts.dump)
            if template_file:
                with open(template_file, "r") as f:
                    print(f.read())
            return
        if not args:
            raise UsageError()
        if len(args) > 2:
            raise UsageError("aiofox genspider takes a spider name and, optionally, the domain "
                             "it should start from", print_help=False)

        name = args[0]
        module = sanitize_module_name(name)

        if self.settings.get('BOT_NAME') == module:
            print("Cannot create a spider with the same name as your project")
            return

        if not opts.force and self._spider_exists(name):
            return

        template_file = self._find_template(opts.template)
        if template_file:
            url = start_url(args[1]) if len(args) > 1 else DEFAULT_START_URL
            self._genspider(module, name, opts.template, template_file, url)

    def _genspider(self, module: str, name: str, template_name: str, template_file: str,
                   url: str) -> None:
        """Generate the spider module, based on the given template"""
        capitalized_module = ''.join(s.capitalize() for s in module.split('_'))
        tvars = {
            'project_name': self.settings.get('BOT_NAME'),
            'ProjectName': string_camelcase(self.settings.get('BOT_NAME')),
            'module': module,
            'name': name,
            'classname': f'{capitalized_module}Spider',
            'url': url,
        }
        if self.settings.get('NEWSPIDER_MODULE'):
            spiders_module = import_module(self.settings['NEWSPIDER_MODULE'])
            # an imported (non-namespace) module always has __file__ set; the
            # cast is a runtime no-op and keeps the same TypeError if it were None
            spiders_dir = abspath(dirname(cast(str, spiders_module.__file__)))
        else:
            spiders_module = None
            spiders_dir = "."
        spider_file = f"{join(spiders_dir, module)}.py"
        shutil.copyfile(template_file, spider_file)
        render_templatefile(spider_file, **tvars)
        print(f"Created spider {name!r} using template {template_name!r} ",
              end=('' if spiders_module else '\n'))
        if spiders_module:
            print(f"in module:\n  {spiders_module.__name__}.{module}")

    def _find_template(self, template: str) -> str | None:
        template_file = join(self.templates_dir, f'{template}.tmpl')
        if exists(template_file):
            return template_file
        print(f"Unable to find template: {template}\n")
        print('Use "aiofox genspider --list" to see all available templates.')
        return None

    def _list_templates(self) -> None:
        print("Available templates:")
        for filename in sorted(os.listdir(self.templates_dir)):
            if filename.endswith('.tmpl'):
                print(f"  {splitext(filename)[0]}")

    def _spider_exists(self, name: str) -> bool:
        if not self.settings.get('NEWSPIDER_MODULE'):
            # if run as a standalone command and file with same filename already exists
            if exists(name + ".py"):
                print(f"{abspath(name + '.py')} already exists")
                return True
            return False

        # a file with the same name exists in the target directory
        spiders_module = import_module(self.settings['NEWSPIDER_MODULE'])
        # see the comment in _genspider: __file__ is always set on an imported module
        spiders_dir = dirname(cast(str, spiders_module.__file__))
        spiders_dir_abs = abspath(spiders_dir)
        if exists(join(spiders_dir_abs, name + ".py")):
            print(f"{join(spiders_dir_abs, (name + '.py'))} already exists")
            return True

        return False

    @property
    def templates_dir(self) -> str:
        return join(
            self.settings['TEMPLATES_DIR'] or join(aiofox.__path__[0], 'templates'),
            'spiders'
        )
