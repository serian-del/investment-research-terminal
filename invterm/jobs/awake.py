"""Keep the Mac from dozing off in the middle of a job.

The daily job takes about four minutes of work, but a Mac that goes to sleep part-way stops it until the next wake,
so the evening wrap arrives hours late and a half-finished job can hold the database. `caffeinate` (part of macOS)
holds off idle sleep while the job runs. It cannot stop the sleep that comes from closing the lid.
"""
from __future__ import annotations

import os
import platform
import subprocess
from contextlib import contextmanager
from typing import Iterator

CAFFEINATE = "/usr/bin/caffeinate"


@contextmanager
def keep_awake() -> Iterator[None]:
    proc = None
    if platform.system() == "Darwin" and os.path.exists(CAFFEINATE):
        try:  # -i: no idle sleep; -w: ends by itself if this process dies
            proc = subprocess.Popen([CAFFEINATE, "-i", "-w", str(os.getpid())], stdin=subprocess.DEVNULL,
                                    stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        except OSError:
            proc = None
    try:
        yield
    finally:
        if proc is not None:
            proc.terminate()
            proc.wait(timeout=5)
