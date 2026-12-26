"""Outlives a runner of the harness, also a killed one, and ends what the runner left.

It reads folders, one a line, until the runner is gone and the pipe closes."""
import os
import shutil
import signal
import sys


MAC = sys.platform == "darwin"
if MAC:
    import mac


def proc(pid, name):
    """A file of a process, empty when it is gone or is not ours."""
    if MAC:
        return mac.proc(int(pid), name)
    try:
        with open(f"/proc/{pid}/{name}", errors="replace") as f:
            return f.read()
    except (FileNotFoundError, PermissionError, ProcessLookupError):
        return ""


def everything():
    """The numbers of all processes."""
    return mac.everything() if MAC else [int(name) for name in os.listdir("/proc") if name.isdigit()]


def opened(pid):
    """What each descriptor of a process is: a path, or a word such as `socket:`."""
    if MAC:
        return mac.opened(int(pid))
    return {fd: os.readlink(f"/proc/{pid}/fd/{fd}") for fd in os.listdir(f"/proc/{pid}/fd")}


def program(pid):
    return mac.program(int(pid)) if MAC else os.readlink(f"/proc/{pid}/exe")


def folder(pid):
    return mac.folder(int(pid)) if MAC else os.readlink(f"/proc/{pid}/cwd")


def inside(*roots):
    """The processes whose environment names one of these folders."""
    if MAC:
        return mac.inside(roots)
    return [pid for pid in everything() if (env := proc(pid, "environ")) and any(root in env for root in roots)]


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
