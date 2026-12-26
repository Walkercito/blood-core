"""What bc reads and writes as its record: who may change it, what it holds, and what a disk that refuses hides."""
import contextlib
import json
import os
import signal
import stat
import subprocess

from e2e_resume import app, started
from harness import BC, MAC, alive, proc, until


def edited(bc, change):
    """The record, changed while no core runs."""
    path = f"{bc.state}/state.json"
    with open(path) as f:
        record = json.load(f)
    change(record)
    with open(path, "w") as f:
        json.dump(record, f)


def only(record):
    [one] = record["terminals"]
    return one


def what_a_lost_replacement_left_is_ended(bc):
    """The holder had taken the shell of a kept terminal but never told that it runs."""
    bc("run", "--bg", "--keep", "--name", "x", "sleep", "300")
    bc("server", "stop")
    scope = "0123456789abcdef0123456789abcdef"

    def claimed(record):
        one = only(record)
        one["scope"], one["info"]["pid"], one["info"]["reason"] = scope, None, "server_stop"

    edited(bc, claimed)
    left = subprocess.Popen(["sleep", "300"], env={**bc.env, "BC_SCOPE": scope}, start_new_session=True)
    try:
        bc("server", "start")
        assert left.wait(10) in (-signal.SIGHUP, -signal.SIGTERM)
        until(lambda: bc.json("get", "x")["pid"], "its new shell")
    finally:
        left.kill()
        left.wait()


def a_result_that_nobody_took_is_removed_at_the_start(bc):
    bc("run", "--name", "x", "echo", "finished")
    bc("server", "stop")
    names = [n for n in os.listdir(bc.state) if n.endswith((".text", ".gz"))]

    def marked(record):
        only(record)["info"]["rm"] = True

    edited(bc, marked)
    bc("server", "start")
    assert bc.json("wait", "x")["exit_code"] == 0, "it can be asked for some seconds more"
    until(lambda: '"finished"' not in bc.saved(), "the record to go")
    assert bc.json("get", "x", code=3)["error"]["kind"] == "not_found"
    until(lambda: not [n for n in names if os.path.exists(f"{bc.state}/{n}")], "its text to go")


def holds(folder, word):
    """The files under `folder` that contain `word`. One that goes meanwhile has nothing to show."""
    found = []
    for here, _, names in os.walk(folder):
        for path in (f"{here}/{n}" for n in names):
            with contextlib.suppress(FileNotFoundError):
                if stat.S_ISREG(os.lstat(path).st_mode):
                    with open(path, "rb") as f:
                        found += [path] * (word.encode() in f.read())
    return found


def no_file_has_the_values_of_a_run(bc):
    """They can be secrets. A new shell gets them while its core lives, and over a restart."""
    secret, big, seen = "word-that-nobody-saves", "x" * 100_000, f"{bc.root}/seen"
    os.makedirs(f"{bc.root}/look")
    os.makedirs(seen)
    shell = f"{bc.root}/look/sh"
    with open(shell, "w") as f:
        f.write(f"#!/bin/sh\ncp -r '{bc.state}' '{seen}/'$$\nexec /bin/sh \"$@\"\n")
    os.chmod(shell, 0o700)
    bc.env.update(BASE_WORD="old-secret", SHELL=shell)

    def private():
        for word in (secret, big, "old-secret"):
            assert holds(f"{bc.root}/state", word) + holds(f"{bc.root}/run", word) + holds(seen, word) == []
        assert secret not in proc(bc.core(), "environ") + proc(bc.core(), "cmdline") + proc(bc.holder(), "environ")
        assert MAC or os.stat(f"/proc/{bc.core()}/fd/0").st_size == 0
        assert secret not in str(bc.json("get", "x")) + str(bc.json("ls"))

    def renewed():
        """What comes back after the holder died has them. During an exec /proc shows a part, and a shell that starts cuts them in place."""
        old = bc.json("get", "x")["pid"]
        os.kill(bc.holder(), signal.SIGKILL)
        pid = until(lambda: (now := bc.json("get", "x")["pid"]) != old and now, "its new program")
        until(lambda: mine <= set(proc(pid, "environ").split("\0")), "its values")
        private()

    c = bc.client()
    c.ok("terminal.run", argv=app(bc, "x"), keep=True, name="x", env={"MY_WORD": secret, "BIG": big, "TERM": "vt100"})
    started(bc, "x", 1)
    until(lambda: '"wanted"' in bc.saved(), "its wish")
    private()
    mine = {f"MY_WORD={secret}", f"BIG={big}", "TERM=vt100"}
    renewed()
    started(bc, "x", 2)
    assert holds(seen, "app.py") and any("/resume-" in path for path in holds(seen, "app.py")), "no launch file was seen"
    for _ in range(2):
        bc("server", "restart")
        private()
    renewed()


def a_crash_and_a_stop_lose_the_values_of_a_run(bc):
    """The new shell has the environment of the core that starts it."""
    bc.env.update(BASE_WORD="old", SHELL="/bin/sh")
    for name, end in (("x", bc.crash), ("y", lambda: bc("server", "stop"))):
        bc.client().ok("terminal.run", argv=["sleep", "100"], keep=True, name=name, env={"MY_WORD": "asked"})
        old = bc.json("get", name)["pid"]
        end()
        bc.env["BASE_WORD"] = f"fresh-{name}"
        bc("server", "start")
        if alive(old):
            os.kill(bc.holder(), signal.SIGKILL)
        until(lambda: bc.json("get", name)["pid"] not in (None, old), "its shell")
        bc("send", name, "echo got:$BASE_WORD:$MY_WORD:")
        bc.reads(name, f"got:fresh-{name}::")


def links_in_the_state_folder_lead_nowhere(bc):
    """A link in the place of a record is replaced, not followed, and nothing stays beside it."""
    bc("run", "--bg", "--name", "x", "cat")
    other = f"{bc.root}/other"
    with open(other, "w") as f:
        f.write("keep this")
    os.chmod(other, 0o640)
    path = f"{bc.state}/state.json"
    for n, link in enumerate((os.link, os.symlink)):
        bc("label", "x", f"n={n}")
        assert f'"n":"{n}"' in bc.saved()
        os.unlink(path)
        link(other, path)
        bc("label", "x", f"m={n}")
        assert f'"m":"{n}"' in bc.saved()
        assert not [name for name in os.listdir(bc.state) if name.startswith(".state.json")]
        with open(other) as f:
            assert f.read() == "keep this"
        assert stat.S_IMODE(os.stat(other).st_mode) == 0o640
        now = os.lstat(path)
        assert stat.S_ISREG(now.st_mode) and stat.S_IMODE(now.st_mode) == 0o600, oct(now.st_mode)
    os.symlink(f"{bc.root}/nothing", f"{path}.new")
    bc("label", "x", "o=1")
    assert not os.path.exists(f"{bc.root}/nothing") and '"o":"1"' in bc.saved()
    half = f"{bc.state}/.state.json.blood-tmp-1-1"
    open(half, "w").close()
    bc("server", "restart")
    assert not os.path.exists(half)


def a_disk_that_refuses_hides_no_result(bc):
    bc("run", "--bg", "--name", "x", "sh", "-c", "trap '' INT; echo ready; exec cat")
    bc.reads("x", "ready")
    program, core, path = bc.json("get", "x")["pid"], bc.core(), f"{bc.state}/state.json"

    def blocked():
        os.unlink(path)
        os.mkdir(path)

    blocked()
    assert "it may already have completed" in bc("label", "x", "disk=failed", code=5)
    assert bc.json("get", "x")["labels"]["disk"] == "failed"
    bc("send", "x", "written while saves fail")
    bc("keys", "x", "enter")
    assert bc.json("wait", "x", "--timeout", "0.1", code=None)["reason"] == "timeout"
    assert bc.json("interrupt", "x", "--timeout", "0.1", code=None)["outcome"] == "unknown"
    bc.reads("x", "written while saves fail\nwritten while saves fail")
    os.rmdir(path)
    assert bc.json("label", "x", "disk=restored")["labels"]["disk"] == "restored"
    blocked()
    assert bc.json("server", "stop")["stopped"]
    until(lambda: not alive(program) and not alive(core), "both to end")
    os.rmdir(path)


def a_core_with_other_state_leaves_the_session_alone(bc):
    """The same socket, from a login with another state folder."""
    bc("run", "--bg", "--name", "x", "cat")
    core, program = bc.core(), bc.json("get", "x")["pid"]
    other = {**bc.env, "XDG_STATE_HOME": f"{bc.root}/other"}
    done = subprocess.run([BC, "core"], env=other, capture_output=True, text=True, timeout=10)
    assert done.returncode == 1 and "already runs" in done.stderr, done
    assert bc.core() == core
    now = bc.json("get", "x")
    assert (now["state"], now["pid"]) == ("live", program), now


def a_copied_disk_is_another_computer(bc):
    """Two computers with one id would take each other's terminals for their own."""
    bc("run", "--name", "x", "echo", "hello")
    c = bc.client()
    was = c.ok("hello")["core"]["id"]
    c.ok("doc.set", name="plan", value="x", version=0)
    path = f"{bc.state}/machines.json"

    def restarted(system):
        bc("server", "stop")
        with open(path) as f:
            record = json.load(f)
        here = record["system"]
        with open(path, "w") as f:
            json.dump({**record, "system": system}, f)
        bc("server", "start")
        with open(path) as f:
            assert json.load(f)["system"] == here
        return bc.client()

    with open("/etc/machine-id") as f:
        assert f.read().strip() in open(path).read()
    c = restarted("")
    assert c.ok("hello")["core"]["id"] == was and bc.json("get", "x"), "a record from before this number was kept"
    c = restarted("0123")
    now = c.ok("hello")["core"]["id"]
    assert now != was and len(now) == len(was)
    assert bc.json("get", "x", code=3)["error"]["kind"] == "not_found"
    assert c.ok("doc.get", name="plan")["value"] == "x"
    assert not os.listdir(f"{bc.state}/finished")
    with open(f"{bc.state}/core.log") as f:
        assert f.read().count("this disk is a copy") == 1
    bc("server", "restart")
    assert bc.client().ok("hello")["core"]["id"] == now


def a_sweep_follows_no_link(bc):
    bc("run", "--name", "x", "echo", "hello")
    bc("server", "stop")
    other = f"{bc.root}/other"
    os.makedirs(f"{other}/t99")
    os.symlink(other, f"{bc.state}/files")
    bc("server", "start")
    assert bc.json("get", "x")["state"] == "finished"
    assert os.listdir(other) == ["t99"]


def a_restart_that_began_goes_on(bc):
    """A client that does not read holds it up for a moment, in which others may ask for more."""
    bc("run", "--bg", "--name", "x", "sh", "-c", "seq 100000; exec cat")
    bc.reads("x", "100000")
    core, program, slow, c = bc.core(), bc.json("get", "x")["pid"], bc.client(), bc.client()
    for _ in range(20):
        slow.send("terminal.read", terminal="x", lines=100000)
    c.ok("terminal.get", terminal="x")
    c.ok("server.restart")
    assert c.refused("server.stop") == "unavailable"
    os.kill(core, signal.SIGTERM)
    until(lambda: not alive(core), "the old core to go")
    now = bc.json("get", "x")
    assert bc.core() != core and (now["state"], now["pid"]) == ("live", program), now


def a_session_name_is_a_plain_word(bc):
    bc("run", "--bg", "--name", "x", "cat")
    name = bc.env["BC_SESSION"]
    bc.env["BC_SESSION"] = f" {name} "
    assert bc.json("get", "x")["state"] == "live"
    before = sorted(os.listdir(os.path.dirname(bc.state)))
    for bad in ("a/b", "..", "a\nb", "a" * 200):
        bc.env["BC_SESSION"] = bad
        bc("ls", code=2)
    bc.env["BC_SESSION"] = name
    assert sorted(os.listdir(os.path.dirname(bc.state))) == before


SCENARIOS = [
    what_a_lost_replacement_left_is_ended, a_result_that_nobody_took_is_removed_at_the_start,
    no_file_has_the_values_of_a_run, a_crash_and_a_stop_lose_the_values_of_a_run,
    links_in_the_state_folder_lead_nowhere, a_disk_that_refuses_hides_no_result,
    a_core_with_other_state_leaves_the_session_alone, a_copied_disk_is_another_computer, a_sweep_follows_no_link,
    a_restart_that_began_goes_on, a_session_name_is_a_plain_word,
]
