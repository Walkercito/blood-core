"""What a run says when the holder does not answer, and what becomes of its program."""
import contextlib
import json
import os
import shutil
import signal
import struct
import time
from concurrent.futures import ThreadPoolExecutor

from e2e_disk import own_clerks
from e2e_resume import begin
from e2e_viewers import Tty
from harness import BC, RESIZE, Bc, alive, until

SOON = 8


@contextlib.contextmanager
def silent(bc, *more):
    """A holder that hangs for as long as this lasts."""
    bc.env["BC_SPAWN_MS"] = "200"
    bc("server", "start")
    for name in ("first", *more):
        bc("run", "--bg", "--name", name, "sleep", "100")
    holder = bc.holder()
    os.kill(holder, signal.SIGSTOP)
    try:
        yield
    finally:
        os.kill(holder, signal.SIGCONT)


def late(bc, name, *how):
    """Runs a program that writes its process id. The run fails, because the holder is silent."""
    path = f"{bc.root}/{name}.pid"
    why = bc.json("run", "--bg", "--name", name, *how, "sh", "-c", f"echo $$ > {path}; sleep 300", code=1)["error"]
    assert (why["kind"], why["message"]) == ("spawn_failed", "the holder did not answer"), why
    assert "bc server status" in why["hint"] and "installed" not in why["hint"], why
    assert bc.json("server", "status")["holder"]["pid"] == bc.holder(), "the hint leads to the pid"
    return path


def ends(path):
    """The program may die before it writes its id."""
    time.sleep(0.5)
    if os.path.exists(path) and open(path).read():
        pid = int(open(path).read())
        until(lambda: not alive(pid), "the late program to be ended")


def a_program_that_starts_after_its_run_gave_up_is_ended(bc):
    with silent(bc):
        path = late(bc, "x")
        assert bc.json("get", "x", code=3)["error"]["kind"] == "not_found"
        why = bc.json("run", "--name", "y", "--timeout", "30", "true", code=1)["error"]
        assert why["kind"] == "spawn_failed", why
    ends(path)
    assert [t["name"] for t in bc.json("ls")["terminals"]] == ["first"]
    assert bc.client().ok("server.status")["holder"]["terminals"] == 1


def a_kept_terminal_waits_for_a_silent_holder(bc):
    with silent(bc):
        seen = bc.client()
        seen.ok("events.subscribe")
        late(bc, "x", "--keep")
        t = bc.json("get", "x")
        assert (t["state"], t["pid"], t["reason"]) == ("live", None, "spawn_pending"), t
        c = bc.framed()
        for method, more in {"send": {"text": "a"}, "keys": {"keys": ["enter"]}, "interrupt": {},
                             "attach": {"cols": 80, "rows": 24}}.items():
            assert c.refused(f"terminal.{method}", terminal="x", **more) == "unavailable", method
    t = until(lambda: (t := bc.json("get", "x"))["pid"] and t, "the late program")
    assert t["reason"] is None and alive(t["pid"]), t
    kinds = []
    while "created" not in kinds:
        told = seen.read().get("params", {})
        if told.get("terminal") == t["address"]: kinds.append(told["type"])
    assert "restarted" not in kinds and "removed" not in kinds, kinds


def a_late_failure_of_a_kept_terminal_counts(bc):
    with silent(bc):
        for name in ("on", "off"):
            bc("run", "--bg", "--keep", "--name", name, "/no/such/program", code=1)
        bc("keep", "off", "--off")
    gone = until(lambda: (t := bc.json("get", "off"))["state"] == "finished" and t, "the end of the one not kept")
    assert (gone["reason"], gone["keep"]) == ("holder_lost", False), gone
    assert until(lambda: (t := bc.json("get", "on"))["pid"] and t, "its shell")["keep"]


def a_kill_reaches_a_program_that_starts_late(bc):
    with silent(bc):
        path = late(bc, "x", "--keep")
        bc.client().send("terminal.kill", terminal="x")
        until(lambda: '"killed":true' in bc.saved().replace(" ", ""), "the wish")
    t = until(lambda: (t := bc.json("get", "x"))["state"] == "finished" and t, "the end")
    assert t["reason"] == "killed", t
    ends(path)


def soon(bc, *args, code=0):
    began = time.monotonic()
    said = bc(*args, code=code)
    assert time.monotonic() - began < SOON, args
    return said


def killed_later(bc, name):
    why = soon(bc, "kill", name, code=5)
    assert "the holder does not answer" in why and "the kill is saved and happens when it does" in why, why
    assert "bc server status" in why, why


def leaves(bc, key, *command):
    one = Tty(bc, command=command)
    time.sleep(1)
    assert one.run.poll() is None, command
    one.type(key)
    one.run.wait(SOON)


def no_command_waits_for_ever_for_a_silent_holder(bc):
    with Bc() as far:
        with silent(far), silent(bc, "other", "still"):
            bc.joins(far, "box")
            late(bc, "x", "--keep")
            c = bc.framed()
            c.ok("file.read", path=os.path.abspath(__file__), limit=1)
            channel = c.attach("other")
            c.push(channel, RESIZE, struct.pack("<HH", 90, 20))
            assert c.ok("terminal.get", terminal="other")["state"] == "live"
            with ThreadPoolExecutor() as pool:
                jobs = [pool.submit(killed_later, bc, name) for name in ("first", "x", "box/first")]
                jobs += [pool.submit(soon, bc, *args, code=code) for code, *args in (
                    (0, "send", "other", "a"), (0, "send", "other", "a", "--wait", "--timeout", "1"), (0, "keys", "other", "enter"),
                    (0, "interrupt", "other", "--timeout", "1"), (0, "read", "other"), (0, "wait", "other", "--timeout", "1"),
                    (1, "run", "true"), (1, "run", "--bg", "true"), (0, "exec", "true"), (0, "ls"), (0, "server", "status"),
                )]
                jobs += [pool.submit(leaves, bc, *how) for how in (
                    (b"\x03", "wait", "other"), (b"\x1c", "attach", "other"),
                )]
                for job in jobs: job.result()
            assert own_clerks(bc), "one that waits for work holds nothing up"
            mine = shutil.copy(BC, f"{bc.root}/mine")
            bc.bin = mine
            soon(bc, "update", "--from", BC)
            bc.bin = BC
            assert "the holder does not answer the core" in soon(bc, "server", "restart", code=5)
        until(lambda: bc.bytes("ls").returncode == 0, "the holder to answer the new core")
        for core, name in ((bc, "first"), (bc, "x"), (far, "first")):
            t = until(lambda: (t := core.json("get", name))["state"] == "finished" and t, "the kill")
            assert t["reason"] == "killed", t
        assert until(lambda: (t := bc.json("get", "other"))["state"] == "finished" and t, "the interrupt")["signal"] == signal.SIGINT
    still = bc.json("get", "still")
    assert still["state"] == "live" and alive(still["pid"]), still


def a_kill_that_nobody_took_says_so(bc):
    with silent(bc):
        os.chmod(bc.state, 0o500)
        try:
            why = soon(bc, "kill", "first", code=5)
            assert "the disk has not taken the kill yet" in why and "is saved" not in why, why
        finally:
            os.chmod(bc.state, 0o700)
    until(lambda: bc.json("get", "first")["reason"] == "killed", "the kill")


@contextlib.contextmanager
def one_step(bc):
    """What happens meanwhile reaches the core at once, together with a stop."""
    c, core = bc.client(), bc.core()
    c.ok("file.read", path=os.path.abspath(__file__), limit=1)
    os.kill(core, signal.SIGSTOP)
    try:
        yield c
        c.send("server.stop")
    finally:
        os.kill(core, signal.SIGCONT)
    until(lambda: not alive(core), "the stop", SOON)


def a_stop_saves_what_just_changed(bc):
    """The stop comes with the change, and one that waits for work is there."""
    asks = begin(bc, "asks")["pid"]
    token = saved(bc, "asks")["resume"]["token"]
    bc("server", "restart")
    with one_step(bc):
        os.chmod(bc.state, 0o750)
        os.kill(asks, signal.SIGUSR1)
        until(lambda: "clear=1" in open(f"{bc.root}/asks.log.sent").read(), "the report")
    assert token not in bc.saved()
    bc("run", "--bg", "--keep", "--name", "hangs", "sleep", "100")
    bc("server", "restart")
    holder = bc.holder()
    with one_step(bc) as c:
        os.kill(holder, signal.SIGSTOP)
        c.send("terminal.kill", terminal="hangs")
    assert not alive(holder) and saved(bc, "hangs")["info"]["reason"] == "killed"
    assert saved(bc, "asks")["info"]["state"] == "live"


def saved(bc, name):
    return next(t for t in json.loads(bc.saved())["terminals"] if t["info"].get("name") == name)


SCENARIOS = [
    a_stop_saves_what_just_changed,
    a_kill_that_nobody_took_says_so,
    no_command_waits_for_ever_for_a_silent_holder,
    a_program_that_starts_after_its_run_gave_up_is_ended, a_kept_terminal_waits_for_a_silent_holder,
    a_late_failure_of_a_kept_terminal_counts, a_kill_reaches_a_program_that_starts_late,
]
