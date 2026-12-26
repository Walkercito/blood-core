"""Outlives a runner of the harness, also a killed one, and ends what the runner left.

It reads folders, one a line, until the runner is gone and the pipe closes."""
import os
import shutil
import signal
import sys


def proc(pid, name):
    """A file of a process, empty when it is gone or is not ours."""
    try:
        with open(f"/proc/{pid}/{name}", errors="replace") as f:
            return f.read()
    except (FileNotFoundError, PermissionError, ProcessLookupError):
        return ""


def inside(*roots):
    """The processes whose environment names one of these folders."""
    pids = map(int, filter(str.isdigit, os.listdir("/proc")))
    return [pid for pid in pids if (env := proc(pid, "environ")) and any(root in env for root in roots)]


def end(roots):
    """All folders together: a core of one starts a core of another when it dials it."""
    while left := inside(*roots):
        for pid in left:
            try:
                os.kill(pid, signal.SIGKILL)
            except ProcessLookupError:
                pass
    for root in roots:
        shutil.rmtree(root, ignore_errors=True)


if __name__ == "__main__":
    for how in (signal.SIGTERM, signal.SIGINT, signal.SIGHUP):
        signal.signal(how, signal.SIG_IGN)
    end(sys.stdin.read().split())
