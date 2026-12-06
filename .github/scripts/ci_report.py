"""What the run page says about a test run, for whoever cannot open its log.

    python .github/scripts/ci_report.py test-output.log

Reads the log of ``python -m tests.run_tests`` and prints GitHub workflow commands: an
error annotation per failed or errored test, with where it was raised and the exception,
and one for a suite that came to no summary. Annotations can be read through the API
without signing in; the log and the artifact cannot. When ``GITHUB_STEP_SUMMARY`` is set,
a short summary goes to the top of the run page. The exit status is always 0: the tests
decided.
"""
from __future__ import annotations

import os
import re
import sys

FAILING = re.compile(r'^(FAIL|ERROR): (\S+) \(([\w.]+)\)(.*)$')
SEPARATOR = re.compile(r'^[-=]{20,}$')
RAN = re.compile(r'^Ran (\d+) tests? in ([\d.]+)s$')
VERDICT = re.compile(r'^(OK(?: \(.*\))?|FAILED \(.*\))$')
FRAME = re.compile(r'^  File "(.+)", line (\d+)')
TRACEBACK = 'Traceback (most recent call last)'
CRASH = 30        # lines of a log that are shown when the suite came to no summary
LIMIT = 3500      # characters per annotation message, once escaped: GitHub cuts what is longer
KEEP_END = 600    # of those, the characters kept at the end of a message that is too long


def failures(lines: list[str]) -> list[tuple[str, list[str]]]:
    """``(test, traceback)`` for every failure and error the log reports, in order."""
    found: list[tuple[str, list[str]]] = []
    test: str | None = None
    trace: list[str] = []

    def closed() -> list[str]:
        while trace and not trace[-1].strip():
            trace.pop()
        return trace

    under_header = False
    for line in lines:
        hit = FAILING.match(line)
        if hit:
            if test is not None:
                found.append((test, closed()))
            # "FAIL: <test> (<module.Class.test>)", then what a subtest adds
            test = f'{hit.group(1)}: {hit.group(3)}{hit.group(4).rstrip()}'
            trace, under_header = [], False
        elif test is not None:
            if SEPARATOR.match(line):
                # the line under the header opens the traceback, the next one closes it
                if under_header:
                    found.append((test, closed()))
                    test = None
                under_header = True
            else:
                trace.append(line)
    if test is not None:
        found.append((test, closed()))
    return found


def explanation(trace: list[str]) -> tuple[str, str]:
    """(where the last traceback was raised, its exception with the whole message)."""
    start = 0
    for index, line in enumerate(trace):
        if line.startswith(TRACEBACK):
            start = index + 1
    index = start
    # the frames and their source lines are indented, the exception is not
    while index < len(trace) and (not trace[index].strip() or trace[index][0].isspace()):
        index += 1
    message = '\n'.join(line.rstrip() for line in trace[index:] if line.strip())
    frame = ''
    for line in reversed(trace[start:index]):
        hit = FRAME.match(line)
        if hit:
            frame = f'{hit.group(1)}:{hit.group(2)}'
            break
    return frame, message


def shown(message: str) -> str:
    """The message as a workflow command reads it; too long a one keeps its beginning and its end."""
    lines = [line.replace('%', '%25').replace('\r', '%0D') for line in message.split('\n')]
    if sum(len(line) + 3 for line in lines) <= LIMIT:
        return '%0A'.join(lines)
    head: list[str] = []
    used = 0
    for line in lines:
        if used + len(line) + 3 > LIMIT - KEEP_END:
            break
        head.append(line)
        used += len(line) + 3
    if not head:
        head.append(lines[0][:LIMIT - KEEP_END - 10])
    tail: list[str] = []
    used = 0
    for line in reversed(lines):
        if used + len(line) + 3 > KEEP_END:
            break
        tail.insert(0, line)
        used += len(line) + 3
    return '%0A'.join(head + ['...'] + tail)


def annotation(message: str, title: str, frame: str = '') -> str:
    """A workflow command; GitHub shows it as an annotation of the run."""
    properties = []
    workspace = os.environ.get('GITHUB_WORKSPACE', '').replace('\\', '/').rstrip('/')
    where = frame.replace('\\', '/')
    if workspace and where.startswith(workspace + '/'):
        path, line = where[len(workspace) + 1:].rsplit(':', 1)
        properties.append(f'file={path},line={line}')
    # commas separate the properties, and a title must not bring any
    properties.append(f'title={title.replace(",", ";")}')
    return f'::error {",".join(properties)}::{shown(message)}'


def outcome(lines: list[str]) -> tuple[str | None, re.Match[str] | None]:
    """(the verdict line, the "Ran N tests" line), or (None, None) when the suite came to none."""
    verdict: str | None = None
    ran: re.Match[str] | None = None
    for line in lines:
        hit = VERDICT.match(line)
        if hit:
            verdict = hit.group(1)
        hit = RAN.match(line)
        if hit:
            ran = hit
    return verdict, ran


def report(lines: list[str]) -> tuple[str, list[str]]:
    """(the summary in Markdown, the annotations) for the log of a test run."""
    verdict, ran = outcome(lines)
    found = failures(lines)
    said = [explanation(trace) for _, trace in found]
    if verdict is None:
        return ('The test suite came to no summary: it did not start, or stopped on the way.',
                [annotation('\n'.join(line.rstrip() for line in lines[-CRASH:]), 'The suite came to no summary')]
                + [annotation(message, test, frame) for (test, _), (frame, message) in zip(found, said)])
    summary = [f'### Tests: {verdict} (Python {sys.version.split()[0]})',
               f'Ran {ran.group(1) if ran else "?"} tests in {ran.group(2) if ran else "?"} s.']
    annotations = []
    for (test, _), (frame, message) in zip(found, said):
        first = message.splitlines()[0].replace('`', "'") if message else '(no exception)'
        summary.append(f'- `{test}`: `{first}`')
        annotations.append(annotation(message or '(no exception)', test, frame))
    return '\n'.join(summary), annotations


def main(argv: list[str]) -> int:
    if len(argv) != 2:
        print(__doc__.strip())
        return 2
    try:
        with open(argv[1], encoding='utf-8', errors='replace') as log:
            lines = log.read().replace('\r\n', '\n').splitlines()
    except OSError as exc:
        summary = f'The test log {argv[1]} is not there: {exc}'
        annotations = [annotation(str(exc), 'No test log')]
    else:
        summary, annotations = report(lines)
    for command in annotations:
        print(command)
    target = os.environ.get('GITHUB_STEP_SUMMARY')
    if target:
        with open(target, 'a', encoding='utf-8') as page:
            page.write(summary + '\n')
    print(summary)
    return 0


if __name__ == '__main__':
    sys.exit(main(sys.argv))
