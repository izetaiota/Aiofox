# Contributing to Aiofox

Thanks for your interest. This page is about changing Aiofox itself. Using it is covered by the [README](README.md) and by the guides in [`doc/`](doc/README_ZH.md), which are written in Chinese; [`doc/README_EN.md`](doc/README_EN.md) is the English index.

## Before you write code

- **Read the [roadmap](ROADMAP.md).** It lists what is planned, and the design tradeoffs every change should respect: HTTP first, with the browser as an on-demand helper; detection hooks and diversions for anti-blocking, but no built-in captcha solver or Cloudflare bypass; stability over features; do not copy another framework's ecosystem wholesale.
- **Search the [issues](https://github.com/izetaiota/Aiofox/issues).** When a bug or an idea is not there yet, open one. For a bug: the smallest spider and settings that show it, the whole traceback, and what you expected. For a feature: the problem you are trying to solve.
- For anything larger than a fix, open the issue first, so that the approach can be discussed before code is written.

## Setting up

```shell
git clone https://github.com/izetaiota/Aiofox.git
cd Aiofox
python -m venv .venv
source .venv/bin/activate            # Windows Git Bash: source .venv/Scripts/activate
pip install -e ".[dev]"
```

Python 3.12 or later. The optional extras in [`pyproject.toml`](pyproject.toml) add what only some parts need: `playwright` for the browser (then `playwright install chromium`), `images` for thumbnails and size filters, and so on.

## Running the checks

Run all of them before you open a pull request. CI runs the same ones on Ubuntu, with Python 3.12 and 3.13.

| Check | Command | What it looks at |
|---|---|---|
| Tests | `python -W default -m tests.run_tests` | every test class registered in `tests/run_tests.py`; a quarter of an hour, most of it in end-to-end crawls against a local HTTP server |
| One module | `python -W default -m unittest tests/test_downloader_slots.py` | the tests of one file (given as a path: the test modules import each other by name) |
| Lint | `ruff check .` | syntax errors and pyflakes findings; formatting is not enforced |
| Types | `python -m mypy` | the whole package, and it must find nothing |
| Byte-compilation | `python -W error::SyntaxWarning -m compileall -q aiofox example tests setup.py` | no syntax warning anywhere |

A test that needs what is not installed skips itself: the real browser (Playwright and Chromium), `fakeredis`, Pillow. A test that needs a real Redis, MongoDB or MySQL server only runs when an environment variable says where that server is.

### Writing tests

1. An async test goes into a `unittest.IsolatedAsyncioTestCase`.
2. Settings in tests are real `Settings({...})` objects, not dicts with attributes glued on.
3. Register every new test class in `TEST_CASES` in `tests/run_tests.py`. Only what is listed there runs, in that order, and the end-to-end crawls come last (each of them waits for the engine's five-second idle heartbeat).
4. For a change in behaviour, add the test that fails without it.
5. Every function in `aiofox/` says what it takes and what it returns; a test checks.
6. A module of the package starts with `from __future__ import annotations`, as its neighbours do; the tests do not use it.
7. Python 3.12 style: `datetime.now(timezone.utc)`, `inspect.iscoroutinefunction`, no Python 2 leftovers (`class X(object):`, `super(Cls, self)`, `from __future__ import division`).
8. The standard library's `json` module is used as it is: nothing replaces or wraps its functions. JSON text that leaves a crawl as it is written — an exported line, the body of a request, the payload a fingerprint is made of — goes through `dumps_compact()` in `aiofox/utils/tools.py`, so that it stays compact whatever the defaults of `json` (`tests/test_json_text.py` holds on to both).
9. A new file inside the package that is not a `.py` file goes into `MANIFEST.in` and into `[tool.setuptools.package-data]` of `pyproject.toml`.
10. Anything changed under `web/` is rebuilt there (`pnpm build`), and the result under `aiofox/libs/webui/static/` is committed with it. The build reads `aiofox/VERSION` (`web/vite.config.ts`), so a new version number counts as a change under `web/`: `.github/scripts/check_wheel.py` and `tests/test_check_wheel.py` fail on pages built for another version.
11. Keep the licence notices in `LICENSE`: the MIT licence, this project's copyright and the one of `aioscpy`, the project Aiofox forked from.

## Writing documentation

The guides in `doc/` describe what ships: nothing planned, no setting that does not exist. A change in behaviour updates the guide that covers it, `CHANGELOG.md` (Chinese, under `[Unreleased]`) and, when it delivers a planned item, `ROADMAP.md`. A new setting also becomes a row in `doc/settings.md` and a commented line in `aiofox/templates/project/settings.py.tmpl`. Keep the document lists in `doc/README_ZH.md` and `doc/README_EN.md` current.

Comments and docstrings in `aiofox/`, `tests/` and `.github/scripts/` are English. The comments of the Web UI source under `web/` and of the project templates are Chinese.

## Pull requests

- One logical change per pull request, with a title that says what it does.
- The description follows the [template](.github/pull_request_template.md): what the change does, how it was verified, and anything a reader should know, such as breaking changes, new settings or new optional dependencies.
- One logical change per commit, with a one-line subject in the imperative ("add …", "fix …").
- Keep the diff about the change: no reformatting of code that was not touched.

## Releases

Version numbers, tags and PyPI uploads are made by the maintainers.

## Licence

By contributing, you agree that your contributions are licensed under the project's [MIT Licence](LICENSE).
