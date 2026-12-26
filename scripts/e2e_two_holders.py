"""What becomes of the holder when another build of bc takes the place of the one that runs."""
import os
import shutil
import signal
import socket

from harness import BC, alive, memory_mb, until


def own_copy(bc):
    """From here on this session runs its own copy of bc."""
    bc.bin = f"{bc.root}/bc"
    shutil.copy(BC, bc.bin)


def update(bc, more=b"\0"):
    """Puts a build in the place of that copy, as an update does, and restarts the core."""
    shutil.copy(BC, f"{bc.bin}.new")
    with open(f"{bc.bin}.new", "ab") as f:
        f.write(more)
    os.rename(f"{bc.bin}.new", bc.bin)
    bc("server", "restart")


def status(bc):
    return bc.json("server", "status")


def aside(bc):
    return [x for x in os.listdir(bc.run) if x.startswith("older.")]


def states(bc, *names):
    return [bc.json("get", x)["state"] for x in names]


def both(bc):
    """A session with x under the holder of the old build and y under the one of the new. Gives both holders."""
    own_copy(bc)
    bc("run", "--bg", "--name", "x", "sh", "-c", "while read a; do echo got $a; test $a = flood && exec yes; done")
    old = status(bc)["holder"]
    update(bc)
    bc("run", "--bg", "--name", "y", "sh", "-c", "echo up; exec sleep 100")
    new = status(bc)["holder"]
    assert new["pid"] != old["pid"]
    return old, new


def log(bc):
    with open(f"{bc.state}/core.log") as f:
        return [x for x in f.read().splitlines() if x.startswith("bc: holder pid=")]


def new_programs_go_to_a_holder_of_the_new_build(bc):
    old, new = both(bc)
    said = status(bc)
    assert [(h["pid"], h["current"], h["terminals"]) for h in said["holders"]] == [(new["pid"], True, 1), (old["pid"], False, 1)], said
    bc("send", "x", "one\n")
    bc.reads("x", "got one")
    assert not log(bc), log(bc)
    bc.crash()
    assert states(bc, "x", "y") == ["live", "live"]
    bc("send", "x", "two\n")
    bc.reads("x", "got two")
    bc("kill", "x")
    until(lambda: not alive(old["pid"]), "the old holder to go")
    line = f"bc: holder pid={old['pid']} instance={old['instance']}: EOF, live terminals lost=0, expected drain"
    until(lambda: log(bc) == [line], "the line about it")
    assert [h["pid"] for h in status(bc)["holders"]] == [new["pid"]] and not aside(bc)
    assert states(bc, "y") == ["live"]


def a_holder_without_programs_makes_room_at_once(bc):
    own_copy(bc)
    bc("run", "true")
    old = status(bc)["holder"]["pid"]
    update(bc, b"")
    assert status(bc)["holder"]["pid"] == old, "a copy of the same build is no update"
    bc("rm", "t1")
    update(bc)
    until(lambda: not alive(old), "the old holder to go")
    assert len(status(bc)["holders"]) == 1 and not aside(bc)


def a_lost_old_holder_takes_only_its_programs(bc):
    old, new = both(bc)
    os.kill(old["pid"], signal.SIGKILL)
    lost = until(lambda: (t := bc.json("get", "x"))["state"] == "finished" and t, "the end of x")
    assert lost["reason"] == "holder_lost" and states(bc, "y") == ["live"]
    assert len(log(bc)) == 1 and log(bc)[0].endswith("EOF, live terminals lost=1, unexpected"), log(bc)


def a_lost_new_holder_takes_only_its_programs(bc):
    old, new = both(bc)
    os.kill(new["pid"], signal.SIGKILL)
    until(lambda: states(bc, "y") == ["finished"], "the end of y")
    bc("send", "x", "three\n")
    bc.reads("x", "got three")
    bc("run", "--bg", "--name", "z", "sleep", "100")
    said = status(bc)
    assert len(said["holders"]) == 2 and said["holder"]["pid"] not in (old["pid"], new["pid"]), said


def a_kept_terminal_moves_to_the_new_holder(bc):
    own_copy(bc)
    bc("run", "--bg", "--keep", "--name", "k", "sh", "-c", "read a; kill -9 $$")
    old = status(bc)["holder"]["pid"]
    update(bc)
    bc("send", "k", "x\n", code=None)
    until(lambda: not alive(old), "the old holder to go")
    until(lambda: (t := bc.json("get", "k"))["state"] == "live" and t["pid"], "the new shell")
    assert status(bc)["holder"]["terminals"] == 1


def a_stop_ends_the_programs_of_every_holder(bc):
    for whole in (True, False):
        bc.env.pop("BC_HOLDER_GRACE_MS", None)
        if whole:
            old, new = both(bc)
        else:
            shutil.copy(BC, bc.bin)
            bc.env["BC_HOLDER_GRACE_MS"] = "20000"
            bc("server", "start")
            bc("rm", "--all", code=None)
            bc("run", "--bg", "--name", "z", "sleep", "100")
            old = status(bc)["holder"]
            update(bc)
            new, core = status(bc)["holder"], bc.core()
            os.kill(new["pid"], signal.SIGSTOP)
            os.kill(core, signal.SIGKILL)
            until(lambda: not alive(core), "the core to die")
            os.kill(new["pid"], signal.SIGKILL)
        bc("server", "stop")
        until(lambda: not bc.processes(), "everything to end", patience=2)
        assert not aside(bc), aside(bc)


def a_socket_that_nobody_serves_is_removed(bc):
    bc("run", "true")
    bc.crash()
    with socket.socket(socket.AF_UNIX) as left:
        left.bind(f"{bc.run}/older.1.sock")
    assert len(status(bc)["holders"]) == 1 and not aside(bc)


def an_old_holder_waits_while_the_new_one_is_silent(bc):
    """The core cannot use what the old one says before the new one has spoken, so it must not gather it."""
    old, new = both(bc)
    bc("send", "x", "flood\n")
    os.kill(new["pid"], signal.SIGSTOP)
    try:
        core = bc.core()
        os.kill(core, signal.SIGKILL)
        until(lambda: not alive(core), "the core to go")
        assert "the holder does not answer" in bc("get", "x", code=5)
        assert memory_mb(bc.core()) < 60, memory_mb(bc.core())
    finally:
        os.kill(new["pid"], signal.SIGCONT)
    until(lambda: status(bc)["live"] == 2, "both programs")
    assert states(bc, "x", "y") == ["live", "live"]


SCENARIOS = [
    new_programs_go_to_a_holder_of_the_new_build, a_holder_without_programs_makes_room_at_once,
    a_lost_old_holder_takes_only_its_programs, a_lost_new_holder_takes_only_its_programs,
    a_kept_terminal_moves_to_the_new_holder, a_stop_ends_the_programs_of_every_holder,
    a_socket_that_nobody_serves_is_removed, an_old_holder_waits_while_the_new_one_is_silent,
]
