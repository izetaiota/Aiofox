"""Crawl state kept in a directory (setting ``JOBDIR``).

The in-memory scheduler uses :class:`JobDir` to write its queued requests and
the request fingerprints it has seen to one pickled file, and to read them
back when the crawl is started again. See ``aiofox.core.scheduler.memory``.
"""
from __future__ import annotations

import os
import pickle
import tempfile
from contextlib import suppress
from pathlib import Path
from typing import Any

from aiofox.utils.log import logger

STATE_FILENAME = 'crawl_state.pickle'


class JobDir:
    """Read and write the crawl state stored in one directory.

    The state is a single pickled file. It is written to a temporary file
    first and then renamed over the previous one, so a crash in the middle of
    a save leaves the previous snapshot intact.
    """

    def __init__(self, path: str) -> None:
        self.path = Path(path)
        self.state_file = self.path / STATE_FILENAME

    @property
    def exists(self) -> bool:
        return self.state_file.exists()

    def load(self) -> dict[str, Any] | None:
        """Return the saved state, or ``None`` when there is nothing to resume.

        A state file that cannot be read (truncated, written by another
        version of the project) is ignored: the crawl then starts over.
        """
        if not self.state_file.exists():
            return None
        try:
            with open(self.state_file, 'rb') as f:
                state = pickle.load(f)
        except (OSError, pickle.PickleError, EOFError, AttributeError, ImportError, IndexError,
                MemoryError) as exc:  # a truncated pickle may claim an absurd length
            logger.warning("Ignoring the unreadable crawl state in {path}: {exc}",
                           **{'path': str(self.state_file), 'exc': exc})
            return None
        return state if isinstance(state, dict) else None

    def save(self, state: dict[str, Any]) -> None:
        """Replace the saved state with *state*."""
        self.path.mkdir(parents=True, exist_ok=True)
        fd, tmp_path = tempfile.mkstemp(dir=self.path, prefix='crawl_state.', suffix='.tmp')
        try:
            with os.fdopen(fd, 'wb') as f:
                pickle.dump(state, f, protocol=pickle.HIGHEST_PROTOCOL)
                f.flush()
                os.fsync(f.fileno())
            os.replace(tmp_path, self.state_file)
        except BaseException:
            with suppress(OSError):
                os.remove(tmp_path)
            raise

    def clear(self) -> None:
        """Forget the saved state."""
        with suppress(OSError):
            self.state_file.unlink()
