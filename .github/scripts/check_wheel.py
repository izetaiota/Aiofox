"""Does the wheel carry the built Web UI as the repository has it? (``.github/workflows/ci.yml``
asks this of the wheel it builds.)

    python .github/scripts/check_wheel.py dist/aiofox-x.y.z-py3-none-any.whl

The pages are built apart (``pnpm build`` in ``web/``) and committed under
``aiofox/libs/webui/static``. Every file there has to be in the wheel with the same bytes: a
change to the packaging can drop them without any test noticing, and ``aiofox web`` would
answer that the pages are not built.
"""
from __future__ import annotations

import sys
import zipfile
from pathlib import Path

BUILT = Path(__file__).resolve().parent.parent.parent / 'aiofox' / 'libs' / 'webui' / 'static'
PREFIX = 'aiofox/libs/webui/static/'
SAID = 20  # files named on the run page when there are many


def built_files(built: Path | None = None) -> list[Path]:
    """The files of the front end as the repository has them."""
    return sorted(path for path in (BUILT if built is None else built).rglob('*') if path.is_file())


def differing(wheel: Path, built: Path | None = None) -> list[str]:
    """One line per file under ``built`` that is not in ``wheel`` as the repository has it."""
    built = BUILT if built is None else built
    lines: list[str] = []
    with zipfile.ZipFile(wheel) as archive:
        members = set(archive.namelist())
        for path in built_files(built):
            name = PREFIX + path.relative_to(built).as_posix()
            if name not in members:
                lines.append(f'{name} is not in the wheel')
            elif archive.read(name) != path.read_bytes():
                lines.append(f'{name} is not what the repository has')
    return lines


def main(argv: list[str]) -> int:
    if len(argv) != 2:
        print(__doc__.strip())
        return 2
    built = built_files()
    if not built:
        problems = [f'there is no built front end under {PREFIX}']
    else:
        try:
            problems = differing(Path(argv[1]))
        except (OSError, zipfile.BadZipFile) as exc:
            problems = [f'{argv[1]} cannot be read: {exc}']
    for line in problems[:SAID]:
        print(f'::error::{line}')
    if problems:
        print(f'{len(problems)} problem(s) with the built front end in {argv[1]}, see above')
        return 1
    print(f'the wheel carries all {len(built)} files of the built front end')
    return 0


if __name__ == '__main__':
    sys.exit(main(sys.argv))
