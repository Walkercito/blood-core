"""What /proc says on Linux, from libproc and sysctl of a Mac. Only what the scenarios ask for."""
import ctypes
import os
import struct

LIBC = ctypes.CDLL(None, use_errno=True)
CTL_KERN, KERN_PROCARGS2 = 1, 49
PROC_PIDLISTFDS, PROC_PIDTBSDINFO, PROC_PIDTASKINFO, PROC_PIDVNODEPATHINFO = 1, 3, 4, 9
PROC_PIDFDVNODEPATHINFO = 2
PROC_PIDCOALITIONINFO = 20
CS_DARWIN_USER_TEMP_DIR = 65537
RUSAGE_INFO_V4 = 4
FOOTPRINT, PEAK = 7, 28
KINDS = {1: "file:", 2: "socket:", 5: "kqueue:", 6: "pipe:"}
ZOMBIE = 5


def info(pid, flavor, size, arg=0):
    """Empty when the process is gone or is not ours."""
    room = ctypes.create_string_buffer(size)
    got = LIBC.proc_pidinfo(pid, flavor, ctypes.c_uint64(arg), room, size)
    return room.raw[:max(got, 0)]


def everything():
    room = (ctypes.c_int * 20000)()
    return [pid for pid in room[:LIBC.proc_listallpids(room, ctypes.sizeof(room))] if pid > 0]


def words(pid):
    """The arguments and the environment. The system hides the environment of its own programs."""
    room = ctypes.create_string_buffer(1024**2)
    size = ctypes.c_size_t(len(room))
    if LIBC.sysctl((ctypes.c_int * 3)(CTL_KERN, KERN_PROCARGS2, pid), 3, room, ctypes.byref(size), None, ctypes.c_size_t(0)) or size.value < 4:
        return [], []
    raw = room.raw[:size.value]
    count = struct.unpack_from("i", raw)[0]
    rest = raw[raw.index(b"\0", 4):].lstrip(b"\0").split(b"\0")
    after = rest[count:]
    return rest[:count], after[:after.index(b"")] if b"" in after else after


def joined(parts):
    return "".join(part.decode(errors="replace") + "\0" for part in parts)


def state(pid):
    """Whether it is a zombie, its parent and its name; nothing when it is gone."""
    raw = info(pid, PROC_PIDTBSDINFO, 136, 1)
    if len(raw) < 136:
        return None
    said = struct.unpack_from("5I", raw)
    return said[1] == ZOMBIE, said[4], raw[48:64].split(b"\0")[0].decode(errors="replace")


def proc(pid, name):
    if name in ("cmdline", "environ"):
        return joined(words(pid)[name == "environ"])
    said = state(pid)
    if said is None:
        return ""
    if name == "comm":
        return said[2]
    assert name == "stat", f"a Mac has no {name} of a process"
    return f"{pid} ({said[2]}) {'Z' if said[0] else 'S'} {said[1]}"


def inside(roots):
    """Those whose environment names a folder, and all that they started: it may be a program that hides it."""
    parents = {pid: said[1] for pid in everything() if (said := state(pid)) and not said[0]}
    found = {pid for pid in parents if any(root in joined(words(pid)[1]) for root in roots)}
    while more := {pid for pid, parent in parents.items() if parent in found} - found:
        found |= more
    return sorted(found)


def opened(pid):
    raw = info(pid, PROC_PIDLISTFDS, 8 * 4096)
    found = {}
    for fd, kind in struct.iter_unpack("iI", raw):
        found[str(fd)] = KINDS.get(kind, "other:")
        room = ctypes.create_string_buffer(1200)
        if kind == 1 and LIBC.proc_pidfdinfo(pid, fd, PROC_PIDFDVNODEPATHINFO, room, 1200) > 176:
            found[str(fd)] = room.raw[176:].split(b"\0")[0].decode()
    return found


def program(pid):
    room = ctypes.create_string_buffer(4096)
    LIBC.proc_pidpath(pid, room, len(room))
    return room.value.decode()


def folder(pid):
    return info(pid, PROC_PIDVNODEPATHINFO, 2352)[152:1176].split(b"\0")[0].decode()


def coalition(pid):
    return struct.unpack_from("Q", info(pid, PROC_PIDCOALITIONINFO, 40))[0]


def own_temp():
    return os.confstr(CS_DARWIN_USER_TEMP_DIR)


def cpu_s(pid):
    """The kernel counts in ticks of its own clock."""
    base = (ctypes.c_uint32 * 2)()
    LIBC.mach_timebase_info(base)
    user, system = struct.unpack_from("2Q", info(pid, PROC_PIDTASKINFO, 96), 16)
    return (user + system) * base[0] / base[1] / 1e9


def switches(pid):
    return struct.unpack_from("12i", info(pid, PROC_PIDTASKINFO, 96), 48)[8]


def memory(pid, peak):
    """Its footprint: a Mac leaves pages that were given back in the resident size."""
    room = ctypes.create_string_buffer(512)
    assert LIBC.proc_pid_rusage(pid, RUSAGE_INFO_V4, room) == 0, os.strerror(ctypes.get_errno())
    return struct.unpack_from("Q", room, 16 + 8 * (PEAK if peak else FOOTPRINT))[0]
