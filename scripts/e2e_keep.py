"""Kept terminals, a core that is replaced, the program in the foreground, and reports of several workers."""
import json
import os
import signal
import time
from concurrent.futures import ThreadPoolExecutor

from e2e_viewers import program
from harness import CLOSE, BC, alive, cpu_s, until

SAY = r"printf '\033]7501;state=%s\033\\' "


def kept(bc, name, then="exec cat"):
    """A kept terminal whose command counts its runs, goes to a folder, and does `then`."""
    bc.env["SHELL"] = "/bin/sh"
    os.makedirs(f"{bc.root}/work/{name}", exist_ok=True)
    bc("run", "--bg", "--keep", "--name", name, "sh", "-c", f"echo ran >> {bc.root}/{name}; cd {bc.root}/work/{name}; echo here; {then}")
    until(lambda: folder(bc, name) == f"{bc.root}/work/{name}", "the folder to be seen")
    return bc.json("get", name)


def folder(bc, name):
    return (bc.json("get", name)["foreground"] or {}).get("cwd")


def runs(bc, name):
    with open(f"{bc.root}/{name}") as f:
        return f.read().count("ran")


def kinds(client, until_, name=None):
    """The events up to the one of a type, for one terminal or all."""
    seen = []
    while not seen or seen[-1]["type"] != until_:
        said = client.read()["params"]
        if name in (None, said["terminal"]):
            seen.append(said)
    return seen


def has_a_shell(bc, name, gone):
    """The core may not know yet that the program `gone` ended."""
    now = until(lambda: (t := bc.json("get", name))["pid"] not in (None, gone) and t["reason"] is None and t, "the new shell")
    assert now["state"] == "live" and now["argv"] == ["/bin/sh"], now
    assert now["cwd"] == f"{bc.root}/work/{name}", now
    bc("send", name, "echo in $PWD $BC_TERMINAL_ID")
    bc.reads(name, f"in {bc.root}/work/{name} {now['address']}")
    assert runs(bc, name) == 1, "the command ran again"
    return now


def lost_programs_get_a_shell(bc):
    """The holder dies and takes all programs with it."""
    was = kept(bc, "kept")
    bc("run", "--bg", "--name", "plain", "cat")
    c = bc.client()
    os.kill(bc.holder(), signal.SIGKILL)
    until(lambda: bc.json("get", "plain")["reason"] == "holder_lost", "the end")
    lost = c.ok("terminal.get", terminal="kept")
    assert (lost["state"], lost["reason"], lost["pid"]) == ("live", "holder_lost", None), lost
    has_a_shell(bc, "kept", was["pid"])


def killed_programs_get_a_shell(bc):
    was = kept(bc, "kept")
    c, events, v = bc.client(), bc.client(), bc.framed()
    events.ok("events.subscribe", terminal="kept")
    channel = v.attach("kept")
    waiter = bc.client()
    waiter.send("terminal.wait", terminal="kept")
    os.kill(was["pid"], signal.SIGKILL)
    seen = kinds(events, "lost")
    assert seen[-1]["data"] == {"reason": "signaled", "exit_code": None, "signal": 9, "finished_ms": None}, seen
    assert waiter.read()["result"]["signal"] == 9
    while (said := v.read(channel))[0] != CLOSE:
        pass
    assert b"signaled" in said[1], said
    for method, more in (("send", {"text": "x"}), ("keys", {"keys": ["a"]}), ("interrupt", {})):
        assert c.refused(f"terminal.{method}", terminal="kept", **more) == "unavailable"
    assert v.refused("terminal.attach", terminal="kept", rows=24, cols=80) == "unavailable"
    assert "here" in bc("read", "kept")
    again = kinds(events, "restarted")
    assert "finished" not in [e["type"] for e in seen + again]
    assert again[-1]["data"]["pid"] not in (None, was["pid"]), again
    has_a_shell(bc, "kept", was["pid"])


def recovery_survives_the_core(bc):
    """Two cores go while a kept terminal waits for its shell."""
    was = kept(bc, "kept")
    os.kill(was["pid"], signal.SIGKILL)
    until(lambda: bc.json("get", "kept")["reason"], "the loss")
    bc.crash()
    bc("server", "start")
    bc("server", "restart")
    has_a_shell(bc, "kept", was["pid"])


def kept_terminals_can_end(bc):
    kept(bc, "exits", "read x; exit 0")
    bc("send", "exits", "")
    assert bc.json("wait", "exits")["exit_code"] == 0
    assert bc.json("get", "exits")["state"] == "finished"

    assert bc.json("kill", kept(bc, "killed")["address"])["reason"] == "killed"
    down = kept(bc, "down")
    os.kill(down["pid"], signal.SIGKILL)
    until(lambda: bc.json("get", "down")["reason"], "the loss")
    ended = bc.json("kill", "down")
    assert (ended["state"], ended["reason"]) == ("finished", "killed"), ended

    freed = kept(bc, "freed")
    c = bc.client()
    c.ok("events.subscribe", terminal="freed")
    assert bc.json("keep", "freed", "--off")["keep"] is False
    assert kinds(c, "keep")[-1]["data"] == {"keep": False}
    os.kill(freed["pid"], signal.SIGKILL)
    until(lambda: bc.json("get", "freed")["state"] == "finished", "the end")
    assert bc.json("get", "freed")["reason"] == "exited"
    time.sleep(1.8)  # longer than the first pause: nothing may start now
    assert [runs(bc, n) for n in ("exits", "killed", "down", "freed")] == [1] * 4
    assert all(bc.json("get", n)["state"] == "finished" for n in ("exits", "killed", "down", "freed"))


def shell_that_dies_waits_longer(bc):
    shell = f"{bc.root}/shell"
    with open(shell, "w") as f:
        f.write(f"#!/bin/sh\necho shell >> {bc.root}/shells\nkill -9 $$\n")
    os.chmod(shell, 0o700)
    bc.env["SHELL"] = shell
    c = bc.client()
    c.ok("events.subscribe")
    bc("run", "--bg", "--keep", "sh", "-c", "kill -9 $$")
    kinds(c, "lost")
    at = [time.monotonic()]
    for _ in range(2):
        kinds(c, "restarted")
        kinds(c, "lost")
        at.append(time.monotonic())
    assert at[1] - at[0] > 1.4 and at[2] - at[1] > 2.9, at
    with open(f"{bc.root}/shells") as f:
        assert len(f.readlines()) == 2


def pauses_go_on_after_a_restart(bc):
    bc.env["SHELL"] = "/bin/false-shell"
    c = bc.client()
    c.ok("events.subscribe")
    bc("run", "--bg", "--keep", "--name", "kept", "sh", "-c", "kill -9 $$")
    for _ in range(2):
        kinds(c, "lost")
    bc("server", "restart")
    c = bc.client()
    c.ok("events.subscribe")
    began = time.monotonic()
    kinds(c, "lost")
    assert time.monotonic() - began > 2.5, "the pause began anew"


def kills_survive_the_core(bc):
    """The core goes between a kill and its end: once in good order, once before the holder heard of it."""
    c = bc.client()
    bc.env["SHELL"] = "/bin/sh"
    c.ok("terminal.run", argv=["sh", "-c", "trap 'echo hup' HUP; echo deaf; while :; do sleep 0.1; done"], name="deaf")
    bc.reads("deaf", "deaf")
    was, holder = kept(bc, "kept"), bc.holder()
    c.send("terminal.kill", terminal="deaf")
    bc.reads("deaf", "hup")
    bc("server", "restart")
    until(lambda: bc.json("get", "deaf")["state"] == "finished", "the deaf one to end")
    assert bc.json("get", "deaf")["reason"] == "killed"

    c, core = bc.client(), bc.core()
    os.kill(holder, signal.SIGSTOP)
    try:
        c.send("terminal.kill", terminal="kept")
        assert c.ok("server.status")["live"] == 1, "the kill was not taken first"
        os.kill(core, signal.SIGKILL)
        until(lambda: not alive(core), "the core to die")
        os.kill(was["pid"], signal.SIGKILL)
    finally:
        os.kill(holder, signal.SIGCONT)
    until(lambda: bc.json("get", "kept")["state"] == "finished", "the kept one to end")
    now = bc.json("get", "kept")
    assert now["reason"] == "killed" and runs(bc, "kept") == 1, now


def two_restarts_at_once(bc):
    kept(bc, "kept")
    with ThreadPoolExecutor() as pool:
        for _ in range(3):
            assert all(json.loads(said)["pid"] for said in pool.map(lambda _: bc("server", "restart"), range(3)))
    now = bc.json("get", "kept")
    assert now["state"] == "live" and now["reason"] is None and runs(bc, "kept") == 1, now


def stop_keeps_the_kept(bc):
    was = kept(bc, "kept")
    bc("run", "--bg", "--name", "plain", "cat")
    bc("server", "stop")
    until(lambda: not alive(was["pid"]), "the program to end")
    bc("server", "start")
    assert bc.json("get", "plain")["reason"] == "server_stop"
    has_a_shell(bc, "kept", was["pid"])


def restart_keeps_the_programs(bc):
    kept(bc, "kept")
    bc("run", "--bg", "--name", "cat", "cat")
    bc("send", "cat", "before")
    bc.reads("cat", "before\nbefore")
    pids = [bc.json("get", n)["pid"] for n in ("kept", "cat")]
    old, holder, v = bc.core(), bc.holder(), bc.framed()
    v.attach("cat")
    bc("server", "restart")
    assert bc.core() != old and bc.holder() == holder and not alive(old)
    while v.sock.recv(65536):
        pass
    again = bc.framed()
    assert b"before" in again.shows(again.attach("cat"), b"before")
    bc("send", "cat", "after")
    bc.reads("cat", "after\nafter")
    assert [bc.json("get", n)["pid"] for n in ("kept", "cat")] == pids and runs(bc, "kept") == 1


def foreground_is_seen(bc):
    c, events = bc.client(), bc.client()
    c.ok("terminal.run", argv=["bash", "--norc", "--noprofile", "-i"], name="shell", cwd="/")
    events.ok("events.subscribe", terminal="shell")
    c.ok("terminal.send", terminal="shell", text="cd /usr && sleep 60")
    until(lambda: (c.ok("terminal.get", terminal="shell")["foreground"] or {}).get("name") == "sleep", "sleep to be seen")
    now = c.ok("terminal.get", terminal="shell")["foreground"]
    assert now["argv"] == ["sleep", "60"] and now["cwd"] == "/usr", now
    assert kinds(events, "foreground")[-1]["data"]["name"] in ("bash", "sleep")
    core, holder = bc.core(), bc.holder()
    before = cpu_s(core) + cpu_s(holder)
    time.sleep(2)  # the time over which an idle core must do nothing
    assert cpu_s(core) + cpu_s(holder) - before <= 0.01
    c.ok("terminal.interrupt", terminal="shell", timeout=0)
    until(lambda: c.ok("terminal.get", terminal="shell")["foreground"]["name"] == "bash", "the shell to be back")


def a_silent_change_in_front_is_seen(bc):
    """Neither the record nor the events need output to show another program and folder."""
    c, gate = bc.client(), f"{bc.root}/go"
    c.ok("terminal.run", name="mute", argv=["sh", "-c", f"while [ ! -e {gate} ]; do sleep 0.02; done; cd /; exec sleep 100"])
    follower = bc.client()
    follower.ok("events.subscribe", terminal="mute")
    time.sleep(1)
    open(gate, "w").close()
    front = {"name": "sleep", "argv": ["sleep", "100"], "cwd": "/"}
    with ThreadPoolExecutor(1) as one:
        told = one.submit(lambda: next(e for e in iter(lambda: follower.read()["params"], None) if e.get("type") == "foreground" and front.items() <= e["data"].items()))
        try:
            told.result(timeout=4)
        finally:
            follower.close()

    os.remove(gate)
    c.ok("terminal.run", name="alone", argv=["sh", "-c", f"while [ ! -e {gate} ]; do sleep 0.02; done; cd /; exec sleep 100"])
    time.sleep(1)
    open(gate, "w").close()
    until(lambda: folder(bc, "alone") == "/", "the folder on the record, without output and followers")

    os.remove(gate)
    c.ok("terminal.run", name="awaited", argv=["sh", "-c", f"while [ ! -e {gate} ]; do sleep 0.02; done; cd /; exec sleep 100"])
    waiter = bc.client()
    waiter.send("terminal.wait", terminal="awaited", output="never")
    time.sleep(1)
    open(gate, "w").close()
    until(lambda: any(one.get("folder") == "/" and '"awaited"' in json.dumps(one) for one in json.loads(bc.saved())["terminals"]), "a look for who waits")
    waiter.close()

    os.remove(gate)
    c.ok("terminal.run", name="new", argv=["sh", "-c", f"while [ ! -e {gate} ]; do sleep 0.02; done; cd /; exec sleep 100"])
    time.sleep(1.5)
    open(gate, "w").close()
    time.sleep(1.1)  # the pause between two looks
    found = bc.client().ok("events.subscribe", terminal="new")["terminals"]
    assert found[0]["foreground"]["cwd"] == "/", found


def a_lost_child_ends_the_wait_of_its_parent(bc):
    config = f"{bc.env['XDG_CONFIG_HOME']}/blood-core"
    c = bc.client()
    top = c.ok("terminal.run", argv=["sleep", "100"], name="top")["address"]
    kid = c.ok("terminal.run", argv=["sleep", "100"], name="kid", keep=True, parent=top)["address"]
    os.makedirs(config, exist_ok=True)
    with open(f"{config}/config.toml", "w") as f:
        f.write("shell = 7\n")
    os.kill(bc.json("get", kid)["pid"], signal.SIGTERM)
    until(lambda: bc.json("get", kid)["reason"], "the loss")
    for which in ("any", "all"):
        said = c.ok("terminal.wait", terminal=top, caller=top, children=which, timeout=0.1)
        assert said["ended"] and [(one["terminal"], one["reason"]) for one in said["children"]] == [(kid, "exit")], (which, said)
    for call in (lambda: c.call("terminal.send", terminal=kid, text="x"), lambda: c.call("terminal.keys", terminal=kid, keys=["enter"])):
        why = call()["error"]
        assert why["data"]["kind"] == "unavailable" and "lost, waiting for its new shell" in why["message"], why


def one_blocked_worker_blocks_the_terminal(bc):
    """Several workers in one program report under their own ids."""
    reports = ["working:id=build", "blocked:id=ask:kind=permission", "idle:id=ask", "idle"]
    bc("run", "--bg", "--name", "team", "bash", "-c", "".join(SAY + f"'{r}'; read x; " for r in reports) + "exec sleep 60")
    c = bc.client()

    def record(count):
        return until(lambda: len((t := c.ok("terminal.get", terminal="team"))["records"]) == count and t, f"{count} records")

    assert record(1)["status"] is None
    c.ok("terminal.send", terminal="team", text="")
    now = record(2)
    assert now["status"] is None and now["records"]["ask"] | {"state": "blocked", "kind": "permission"} == now["records"]["ask"], now
    said = c.ok("terminal.wait", terminal="team")
    assert said["ended"] and said["status"] == "blocked", said
    assert c.refused("terminal.send", terminal="team", text="") == "blocked"
    since = now["status_ms"]
    c.ok("terminal.send", terminal="team", text="", force=True)
    now = until(lambda: (t := c.ok("terminal.get", terminal="team"))["records"]["ask"]["state"] == "idle" and t, "the answer to count")
    assert now["status_ms"] >= since and not now["turn"], now


JOBS = """
import os, signal, sys, time
folder, how = sys.argv[1:]

def told(name):
    with open(f"{folder}/{name}.new", "w") as f:
        f.write(str(os.getpid()))
    os.rename(f"{folder}/{name}.new", f"{folder}/{name}")

def job(name, on_hangup, front):
    ready, go = os.pipe()
    middle = os.fork()
    if middle == 0:
        if os.fork():
            os._exit(0)
        os.setpgid(0, 0)
        signal.signal(signal.SIGHUP, on_hangup)
        if front:
            signal.signal(signal.SIGTTOU, signal.SIG_IGN)
            os.tcsetpgrp(0, os.getpgrp())
        told(name)
        os.write(go, b"x")
        while True:
            time.sleep(0.01)
    os.waitpid(middle, 0)
    os.read(ready, 1)

def stops(*_):
    signal.signal(signal.SIGHUP, signal.SIG_IGN)
    os.kill(os.getpid(), signal.SIGSTOP)
    os._exit(0)

job("back", signal.SIG_IGN, False)
job("front", stops if how == "stops" else signal.SIG_IGN, True)
signal.signal(signal.SIGTTOU, signal.SIG_IGN)

def leaves(*_):
    os.tcsetpgrp(0, os.getpgrp())
    time.sleep(0.1)
    if how == "stops":
        os._exit(0)

signal.signal(signal.SIGHUP, leaves)
told("shell")
while True:
    time.sleep(0.01)
"""


def jobs(bc, how):
    """A shell with a job in the background, which ignores the hangup, and one in the foreground."""
    folder = f"{bc.root}/{how}"
    os.mkdir(folder)
    bc("run", "--bg", "--name", how, "python3", "-c", JOBS, folder, how)
    def pid(name):
        with open(f"{folder}/{name}") as f:
            return int(f.read())
    until(lambda: os.path.exists(f"{folder}/shell"), "the jobs to run")
    return pid("shell"), pid("front"), pid("back")


def kill_wakes_a_job_that_stopped(bc):
    """Its shell takes the terminal back while the job stops: nobody else would wake it."""
    shell, front, back = jobs(bc, "stops")
    bc("kill", "stops")
    until(lambda: not alive(front), "the job to end")
    assert not alive(shell) and alive(back)
    os.kill(back, signal.SIGKILL)


def kill_insists_only_on_the_foreground(bc):
    """A shell that stays is ended, but not a job of it that ignored the hangup and has left the foreground."""
    shell, front, back = jobs(bc, "stays")
    bc("kill", "stays")
    now = bc.json("get", "stays")
    assert now["reason"] == "killed" and not alive(shell), now
    assert alive(front) and alive(back)
    for pid in (front, back):
        os.kill(pid, signal.SIGKILL)


def an_end_hangs_up_on_the_rest(bc):
    """What stays behind in the terminal gets a hangup. What ignores it goes on."""
    ignores = f"sh -c 'trap \"\" HUP; echo $$ > {bc.root}/ignores; exec sleep 300'"
    bc("run", "--bg", "--name", "ends", "sh", "-c", f"{ignores} & sleep 301 & echo $! > {bc.root}/hears; until [ -s {bc.root}/ignores ]; do sleep 0.01; done")
    until(lambda: bc.json("get", "ends")["state"] == "finished", "the end")
    with open(f"{bc.root}/hears") as one, open(f"{bc.root}/ignores") as other:
        hears, ignores = int(one.read()), int(other.read())
    until(lambda: not alive(hears), "the job to hear it")
    assert alive(ignores)
    os.kill(ignores, signal.SIGKILL)


SCENARIOS = [
    kill_wakes_a_job_that_stopped, kill_insists_only_on_the_foreground, an_end_hangs_up_on_the_rest,
    lost_programs_get_a_shell, killed_programs_get_a_shell, recovery_survives_the_core, kept_terminals_can_end, shell_that_dies_waits_longer, stop_keeps_the_kept,
    pauses_go_on_after_a_restart, kills_survive_the_core, two_restarts_at_once,
    restart_keeps_the_programs, foreground_is_seen, a_silent_change_in_front_is_seen, a_lost_child_ends_the_wait_of_its_parent, one_blocked_worker_blocks_the_terminal,
]
