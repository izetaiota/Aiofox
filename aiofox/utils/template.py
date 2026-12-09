"""Helper functions for working with templates"""
from __future__ import annotations

import os
import re
import string
from os.path import join
from shutil import ignore_patterns, copy2, copystat
from stat import S_IWUSR as OWNER_WRITE_PERMISSION
from typing import Any

IGNORED_IN_TEMPLATES = ignore_patterns('*.pyc', '__pycache__', '.svn')


def copy_tree(src: str, dst: str) -> None:
    """Copy the template directory *src* to *dst*, which may exist already.

    The original ``shutil.copytree`` always creates the directory, which does
    not suit a project created where a directory is already (Scrapy's
    ``_copytree``, https://github.com/scrapy/scrapy/pull/2005).
    """
    names = os.listdir(src)
    ignored_names = IGNORED_IN_TEMPLATES(src, names)

    if not os.path.exists(dst):
        os.makedirs(dst)

    for name in names:
        if name in ignored_names:
            continue
        srcname = join(src, name)
        dstname = join(dst, name)
        if os.path.isdir(srcname):
            copy_tree(srcname, dstname)
        else:
            copy2(srcname, dstname)
            _make_writable(dstname)

    copystat(src, dst)
    _make_writable(dst)


def _make_writable(path: str) -> None:
    current_permissions = os.stat(path).st_mode
    os.chmod(path, current_permissions | OWNER_WRITE_PERMISSION)


def render_templatefile(path: str, **kwargs: Any) -> None:
    with open(path, 'rb') as fp:
        raw = fp.read().decode('utf8')

    content = string.Template(raw).substitute(**kwargs)

    render_path = path[:-len('.tmpl')] if path.endswith('.tmpl') else path

    if path.endswith('.tmpl'):
        os.rename(path, render_path)

    with open(render_path, 'wb') as fp:
        fp.write(content.encode('utf8'))


CAMELCASE_INVALID_CHARS = re.compile(r'[^a-zA-Z\d]')


def string_camelcase(string: str) -> str:
    """ Convert a word  to its CamelCase version and remove invalid chars

    >>> string_camelcase('lost-pound')
    'LostPound'

    >>> string_camelcase('missing_images')
    'MissingImages'

    """
    return CAMELCASE_INVALID_CHARS.sub('', string.title())
