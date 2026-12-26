"""What bc does when its holder dies, hangs or loses its core."""
import os
import shutil
import signal
import subprocess
import time

from guard import everything, proc, program
from harness import BC, alive, linux_only, until

DEAF = """
import os, signal, time
if os.fork() == 0:
    os.setsid()
    for s in (signal.SIGHUP, signal.SIGTERM, signal.SIGINT):
        signal.signal(s, signal.SIG_IGN)
    open("%s", "w").write(str(os.getpid()))
time.sleep(100)
"""


def deaf(bc, name):
    """A program with a child that left its terminal and ends only by force. Gives the process id of the child."""
    path = f"{bc.root}/{name}.pid"
    bc("run", "--bg", "--name", name, "python3", "-c", DEAF % path)
    return int(until(lambda: os.path.exists(path) and open(path).read(), "the child"))


def log(bc):
    with open(f"{bc.state}/core.log") as f:
        return f.read()


def stat(pid):
    """Its state and its parent first. A process that has gone has neither."""
    return proc(pid, "stat").rpartition(")")[2].split() or ["", ""]


def the_core_stays_when_its_holder_is_lost(bc):
    bc.env["MINE"] = "first"
    bc("server", "start")
    del bc.env["MINE"]
    child = deaf(bc, "x")
    c, core, holder = bc.client(), bc.core(), bc.holder()
    os.kill(holder, signal.SIGKILL)
    lost = until(lambda: (t := bc.json("get", "x"))["state"] == "finished" and t, "the end of x")
    assert (lost["reason"], lost["exit_code"], lost["signal"]) == ("holder_lost", None, None), lost
    until(lambda: not alive(child), "the child to be ended")
    status = c.ok("server.status")
    assert (status["pid"], status["holder"], status["holders"]) == (core, None, []), status
    said = [x for x in log(bc).splitlines() if f"holder pid={holder} " in x]
    assert len(said) == 1 and said[0].endswith("EOF, live terminals lost=1, unexpected"), said
    bc("run", "--bg", "--name", "y", "sh", "-c", "echo is $MINE; exec sleep 60")
    bc.reads("y", "is first")
    now = c.ok("server.status")
    assert now["pid"] == core and now["holder"]["pid"] not in (None, holder) and now["holder"]["terminals"] == 1, now
    bc.crash()
    assert bc.json("get", "y")["state"] == "live"


def a_stop_ends_what_a_lost_holder_left(bc):
    child, holder = deaf(bc, "x"), bc.holder()
    os.kill(holder, signal.SIGKILL)
    bc("server", "stop")
    assert not alive(child), "the stop came back first"


def a_stop_gets_past_a_holder_that_hangs(bc):
    child, holder = deaf(bc, "x"), bc.holder()
    os.kill(holder, signal.SIGSTOP)
    began = time.monotonic()
    bc("server", "stop")
    assert time.monotonic() - began < 7
    assert not alive(child) and not alive(holder)
    assert bc.json("get", "x")["reason"] == "server_stop"


def the_next_core_ends_what_both_left(bc):
    child, core, holder = deaf(bc, "x"), bc.core(), bc.holder()
    until(lambda: '"scope"' in bc.saved(), "the record")
    os.kill(core, signal.SIGKILL)
    os.kill(holder, signal.SIGKILL)
    until(lambda: not alive(core) and not alive(holder), "both to go")
    assert bc.json("get", "x")["reason"] == "stopped_by_restart"
    until(lambda: not alive(child), "the child to be ended")
    until(lambda: '"leftovers":[]' in bc.saved(), "the record of that")
    assert f"holder pid={holder} instance={holder}-" in log(bc) and "stopped_by_restart, live terminals lost=1" in log(bc)


def a_kill_counts_more_than_a_lost_holder(bc):
    bc("run", "--bg", "--keep", "--name", "x", "sleep", "100")
    c, holder = bc.client(), bc.holder()
    os.kill(holder, signal.SIGSTOP)
    c.send("terminal.kill", terminal="x")
    assert bc.client().ok("server.status")["live"] == 1
    os.kill(holder, signal.SIGKILL)
    assert c.read()["result"]["reason"] == "killed"


def a_holder_that_says_nothing_yet_loses_no_program(bc):
    """The next core cannot know what still runs, so it lets nobody in and gives up nothing."""
    bc("run", "--bg", "--name", "x", "cat")
    core, holder, program = bc.core(), bc.holder(), bc.json("get", "x")["pid"]
    os.kill(holder, signal.SIGSTOP)
    try:
        os.kill(core, signal.SIGKILL)
        until(lambda: not alive(core), "the core to go")
        began = time.monotonic()
        said = bc("get", "x", code=5)
        assert time.monotonic() - began < 15 and "the holder does not answer" in said, said
        assert bc.json("server", "status")["live"] == 1
        assert alive(program)
    finally:
        os.kill(holder, signal.SIGCONT)
    now = bc.json("get", "x")
    assert (now["state"], now["pid"], bc.holder()) == ("live", program, holder), now


def a_stop_ends_a_holder_that_says_nothing_yet(bc):
    child, core, holder, program = deaf(bc, "x"), bc.core(), bc.holder(), bc.json("get", "x")["pid"]
    until(lambda: '"scope"' in bc.saved(), "the record")
    os.kill(holder, signal.SIGSTOP)
    os.kill(core, signal.SIGKILL)
    until(lambda: not alive(core), "the core to go")
    bc("get", "x", code=5)
    c = bc.client()
    c.sock.settimeout(40)
    assert c.ok("server.stop") == {"stopped": True}
    assert not alive(holder) and not alive(program) and not alive(child)
    assert bc.json("get", "x")["state"] == "finished"


def a_stop_ends_what_both_left(bc):
    bc("run", "--bg", "--name", "x", "sh", "-c", "trap '' HUP; exec sleep 300")
    program = bc.json("get", "x")["pid"]
    until(lambda: '"scope":"' in bc.saved(), "the record")
    for pid in (bc.core(), bc.holder()):
        os.kill(pid, signal.SIGSTOP)
    for pid in bc.processes():
        if pid != program:
            os.kill(pid, signal.SIGKILL)
    until(lambda: bc.processes() == [program], "both to go")
    assert bc.json("server", "stop") == {"stopped": True}
    assert not alive(program)
    record = bc.saved()
    assert bc.json("server", "stop") == {"stopped": False} and bc.saved() == record and not bc.processes()


def the_holder_brings_back_its_core(bc):
    bc.env["BC_HOLDER_GRACE_MS"] = "200"
    bc("server", "start")
    bc("run", "--bg", "--name", "x", "cat")
    holder = bc.holder()
    for _ in range(2):
        core = bc.core()
        os.kill(core, signal.SIGKILL)
        until(lambda: not alive(core), "the core to go")
        until(lambda: os.path.exists(f"{bc.run}/core.sock") and "starting one" in log(bc), "the start")
        new = until(lambda: next((p for p in bc.processes() if proc(p, "cmdline") == f"{BC}\0core\0{bc.run}/core.sock\0"), None), "a core")
        assert new != core and bc.core() == new
    assert log(bc).count("starting one") == 2, log(bc)
    kids = [p for p in everything() if stat(p)[1] == str(holder)]
    until(lambda: not [p for p in kids if stat(p)[0] == "Z"], "no zombie")
    bc("send", "x", "hello")
    bc.reads("x", "hello\nhello")


def a_core_comes_back_from_the_file_that_took_its_place(bc):
    """An update may move the running file away and keep it: that old one must not run again."""
    bc.env["BC_HOLDER_GRACE_MS"] = "200"
    bc.bin = f"{bc.root}/bc"
    shutil.copy(BC, bc.bin)
    core = bc.core()
    for name in ("moved", "replaced"):
        if name == "moved":
            os.rename(bc.bin, f"{bc.root}/retired")
        shutil.copy(BC, f"{bc.bin}.new")
        os.rename(f"{bc.bin}.new", bc.bin)
        bc("run", "--bg", "--name", name, "cat")
        assert bc.core() == core
        os.kill(core, signal.SIGKILL)
        until(lambda: not alive(core), "the core to go")
        core = until(lambda: next((p for p in bc.processes() if proc(p, "cmdline").endswith(f"\0core\0{bc.run}/core.sock\0")), None), "a core")
        assert program(core) == os.path.realpath(bc.bin)
        until(lambda: bc.json("get", name)["state"] == "live", "the program")


def a_holder_without_programs_goes(bc):
    bc.env["BC_HOLDER_GRACE_MS"] = "200"
    bc("server", "start")
    core, holder = bc.core(), bc.holder()
    os.kill(core, signal.SIGKILL)
    until(lambda: not alive(holder), "the holder to go")
    assert not os.path.exists(f"{bc.run}/holder.sock") and "starting one" not in log(bc)
    bc("run", "true")
    bc("server", "stop")
    assert not [n for n in os.listdir(bc.run) if n.endswith(".sock")]


def a_holder_of_another_place_starts_no_core(bc):
    """One started by hand, as the tests do: it must leave the session alone."""
    bc("server", "start")
    bc("server", "stop")
    held = subprocess.Popen([BC, "holder", f"{bc.root}/own.sock"], env={**bc.env, "BC_HOLDER_GRACE_MS": "50"})
    try:
        until(lambda: os.path.exists(f"{bc.root}/own.sock"), "the socket")
        time.sleep(0.5)
        assert held.poll() is None and not os.path.exists(f"{bc.run}/core.sock")
    finally:
        held.kill()
        held.wait()


@linux_only("it does not tell the limits of another process")
def many_files_may_be_open(bc):
    low = subprocess.run(["sh", "-c", f"ulimit -Sn 256; exec {BC} server start"], env=bc.env, capture_output=True)
    assert low.returncode == 0, low
    for pid in (bc.core(), bc.holder()):
        line = next(x for x in proc(pid, "limits").splitlines() if x.startswith("Max open files"))
        soft, hard = (int(n) for n in line.split()[3:5])
        assert soft == min(hard, 8192), line


SCENARIOS = [
    the_core_stays_when_its_holder_is_lost, a_stop_ends_what_a_lost_holder_left, a_stop_gets_past_a_holder_that_hangs,
    the_next_core_ends_what_both_left, a_kill_counts_more_than_a_lost_holder, a_holder_that_says_nothing_yet_loses_no_program, a_stop_ends_a_holder_that_says_nothing_yet, a_stop_ends_what_both_left, the_holder_brings_back_its_core, a_core_comes_back_from_the_file_that_took_its_place,
    a_holder_without_programs_goes, a_holder_of_another_place_starts_no_core, many_files_may_be_open,
]
