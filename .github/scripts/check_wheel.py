"""Does the wheel carry what the repository has under ``aiofox/libs/webui/static`` (the built Web
UI) and under ``aiofox/templates``? (``.github/workflows/ci.yml`` asks this of the wheel it builds.)

    python .github/scripts/check_wheel.py dist/aiofox-x.y.z-py3-none-any.whl

The pages are built apart (``pnpm build`` in ``web/``) and committed under
``aiofox/libs/webui/static``. Every file there has to be in the wheel with the same bytes: a
change to the packaging can drop them without any test noticing, and ``aiofox web`` would
answer that the pages are not built. The same goes for the templates that ``aiofox startproject``
and ``aiofox newplugin`` copy: a template missing from the wheel is only found once someone
runs the command.
"""
from __future__ import annotations

import sys
import zipfile
from pathlib import Path

PACKAGE = Path(__file__).resolve().parent.parent.parent / 'aiofox'
BUILT = PACKAGE / 'libs' / 'webui' / 'static'
PREFIX = 'aiofox/libs/webui/static/'
TEMPLATES = PACKAGE / 'templates'
TEMPLATE_PREFIX = 'aiofox/templates/'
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
        except (OSError, zipfile.BadZipFile) as exc:
            problems = [f'{argv[1]} cannot be read: {exc}']
    for line in problems[:SAID]:
        print(f'::error::{line}')
    if problems:
        print(f'{len(problems)} problem(s) with the files of the repository in {argv[1]}, see above')
        return 1
    print(f'the wheel carries all {len(files_of(BUILT))} files of the built front end '
          f'and all {len(files_of(TEMPLATES))} template files')
    return 0


if __name__ == '__main__':
    sys.exit(main(sys.argv))
