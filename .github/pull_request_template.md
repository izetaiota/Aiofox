**What does this change do?**

One or two sentences that a reader of the changelog would understand.

**How was it verified?**

What you ran, and what you saw. For a change in behaviour, the test that fails without it.

- [ ] `python -W default -m tests.run_tests` passes; new test classes are registered in `tests/run_tests.py`
- [ ] `ruff check .` and `python -m mypy` report nothing
- [ ] The guides in `doc/` describe the behaviour that actually ships
- [ ] Anything changed under `web/` was rebuilt (`pnpm build` there) and `aiofox/libs/webui/static/` was committed with it — a new `aiofox/VERSION` too, the build reads it

**Anything a reader should know?**

Breaking changes, new settings, new optional dependencies.
