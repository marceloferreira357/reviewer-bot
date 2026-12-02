"""Shared JSON state for the fake executables, with a portable file lock
(parallel reviews run several fakes at once)."""

import contextlib
import json
import os
import time


@contextlib.contextmanager
def locked_state(path):
    lock = path + ".lock"
    for _ in range(2000):
        try:
            fd = os.open(lock, os.O_CREAT | os.O_EXCL | os.O_WRONLY)
            break
        except FileExistsError:
            time.sleep(0.005)
    else:
        raise RuntimeError("fake state lock timeout")
    try:
        with open(path, encoding="utf-8") as f:
            state = json.load(f)
        yield state
        with open(path, "w", encoding="utf-8") as f:
            json.dump(state, f)
    finally:
        os.close(fd)
        os.unlink(lock)
