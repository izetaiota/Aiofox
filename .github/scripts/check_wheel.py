"""Does the wheel carry what the repository has under ``aiofox/libs/webui/static`` (the built Web
UI) and under ``aiofox/templates``, and were the pages built for the wheel's version?
(``.github/workflows/ci.yml`` asks this of the wheel it builds.)

    python .github/scripts/check_wheel.py dist/aiofox-x.y.z-py3-none-any.whl

The pages are built apart (``pnpm build`` in ``web/``) and committed under
``aiofox/libs/webui/static``. Every file there has to be in the wheel with the same bytes: a
change to the packaging can drop them without any test noticing, and ``aiofox web`` would
answer that the pages are not built. The same goes for the templates that ``aiofox startproject``
and ``aiofox newplugin`` copy: a template missing from the wheel is only found once someone
runs the command.

The front end's build reads ``aiofox/VERSION`` and compiles the version into its scripts, so a
new version number makes the committed pages out of date as surely as a change under ``web/``.
The version a script of the pages names has to be the wheel's own: a release that changes the
version without a rebuild is otherwise only caught by the ``web`` job of the pipeline.
"""
from __future__ import annotations

import re
import sys
import zipfile
from pathlib import Path

PACKAGE = Path(__file__).resolve().parent.parent.parent / 'aiofox'
BUILT = PACKAGE / 'libs' / 'webui' / 'static'
PREFIX = 'aiofox/libs/webui/static/'
TEMPLATES = PACKAGE / 'templates'
TEMPLATE_PREFIX = 'aiofox/templates/'
VERSION_MEMBER = 'aiofox/VERSION'
# the front end keeps the version as CURRENT_VERSION of its storage configuration
VERSION_IN_SCRIPT = re.compile(r'CURRENT_VERSION"?\s*[=:,]\s*"([^"]+)"')
SAID = 20  # files named on the run page when there are many


def trees() -> tuple[tuple[Path, str], ...]:
    """(directory in the repository, where it is in the wheel) for each directory vouched for."""
    return ((BUILT, PREFIX), (TEMPLATES, TEMPLATE_PREFIX))


def files_of(built: Path) -> list[Path]:
    """The files under *built* as the repository has them (a bytecode cache is made by whoever
    imports from there; it is not part of the repository)."""
    return sorted(path for path in built.rglob('*') if path.is_file() and '__pycache__' not in path.parts)


def differing(wheel: Path, built: Path, prefix: str = PREFIX) -> list[str]:
    """One line per file under *built* that is not in *wheel* as the repository has it."""
    lines: list[str] = []
    with zipfile.ZipFile(wheel) as archive:
        members = set(archive.namelist())
        for path in files_of(built):
            name = prefix + path.relative_to(built).as_posix()
            if name not in members:
                lines.append(f'{name} is not in the wheel')
            elif archive.read(name) != path.read_bytes():
                lines.append(f'{name} is not what the repository has')
    return lines


def versions(wheel: Path) -> tuple[str | None, dict[str, str]]:
    """The package's version in *wheel* (None when the wheel has none) and the version each script
    of the built front end in it names (script under the front end -> version)."""
    with zipfile.ZipFile(wheel) as archive:
        members = archive.namelist()
        package = archive.read(VERSION_MEMBER).decode().strip() if VERSION_MEMBER in members else None
        scripts: dict[str, str] = {}
        for name in members:
            if name.startswith(PREFIX) and name.endswith('.js'):
                text = archive.read(name).decode('utf-8', errors='replace')
                match = VERSION_IN_SCRIPT.search(text)
                if match:
                    scripts[name[len(PREFIX):]] = match.group(1)
    return package, scripts


def stale(package: str | None, scripts: dict[str, str]) -> list[str]:
    """What is wrong with a wheel of version *package* whose scripts name *scripts*: nothing when
    every script that names a version names the package's."""
    if package is None:
        return [f'{VERSION_MEMBER} is not in the wheel']
    if not scripts:
        return ['no script of the built front end names the version it was built with: it is not the '
                'built front end, or its build no longer writes CURRENT_VERSION into the scripts']
    return [f'the built front end was built for version {version} ({script}), the package is {package}: '
            f'run pnpm build in web/ and commit aiofox/libs/webui/static'
            for script, version in scripts.items() if version != package]


def main(argv: list[str]) -> int:
    if len(argv) != 2:
        print(__doc__.strip())
        return 2
    trees_ = trees()
    empty = [f'there are no files under {prefix}' for built, prefix in trees_ if not files_of(built)]
    if empty:
        problems = empty
    else:
        try:
            wheel = Path(argv[1])
            problems = [line for built, prefix in trees_ for line in differing(wheel, built, prefix)]
            package, scripts = versions(wheel)
            problems += stale(package, scripts)
        except (OSError, zipfile.BadZipFile) as exc:
            problems = [f'{argv[1]} cannot be read: {exc}']
    for line in problems[:SAID]:
        print(f'::error::{line}')
    if problems:
        print(f'{len(problems)} problem(s) with the files of the repository in {argv[1]}, see above')
        return 1
    print(f'the wheel carries all {len(files_of(BUILT))} files of the built front end, built for version '
          f'{package}, and all {len(files_of(TEMPLATES))} template files')
    return 0


if __name__ == '__main__':
    sys.exit(main(sys.argv))
