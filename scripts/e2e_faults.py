"""What bc keeps and says when the core dies, the disk refuses, or a peer stops reading."""
import json
import os
import signal
import socket
import subprocess
import termios
import time

from e2e_viewers import PAINT, Tty, program
from harness import BC, CLOSE, DATA, PATIENCE, Bc, Client, alive, memory_mb, proc, until

MB = 1024 * 1024
MAX_U64 = 2**64 - 1
SAY = r"printf '\033]7501;state=%s\033\\' "
RAW_ECHO = """
import os, tty
tty.setraw(0); os.write(1, b"raw")
while got := os.read(0, 100): os.write(1, got.hex().encode() + b".")
"""


def any_number_of_lines_is_fine(bc):
    c = bc.client()
    c.ok("terminal.run", name="many", argv=["sh", "-c", "seq 1 100; exec sleep 60"], size={"rows": 24, "cols": 80})
    bc.reads("many", "100")
    for lines, first in ((3, "75"), (MAX_U64, "1"), (MAX_U64 - 1, "1"), (2**63, "1")):
        assert c.ok("terminal.read", terminal="many", lines=lines)["text"].split()[0] == first, lines
    bc("kill", "many")
    assert c.ok("terminal.read", terminal="many", lines=3)["text"].split()[0] == "75"
    assert c.ok("terminal.read", terminal="many", lines=MAX_U64)["text"].split()[0] == "1"


def status_is_saved_at_once(bc):
    bc("run", "--bg", "--name", "ask", "sh", "-c", SAY + "idle; read x; " + SAY + "blocked; exec sleep 60")
    until(lambda: '"state":"idle"' in bc.saved(), "the first status to be saved")
    time.sleep(0.6)  # the pause after which a save no longer waits
    c = bc.client()
    c.ok("terminal.send", terminal="ask", text="go")
    while c.ok("terminal.get", terminal="ask")["status"]["state"] != "blocked":
        pass
    seen = time.monotonic()
    until(lambda: '"state":"blocked"' in bc.saved(), "the word on the disk")
    assert time.monotonic() - seen < 0.3, "it waited like any other change"


def a_short_turn_survives_a_crash(bc):
    burst = SAY + "idle; sleep 0.2; " + "".join(SAY + s + "; " for s in ("working", "done", "idle"))
    bc("run", "--bg", "--name", "x", "sh", "-c", burst + "exec sleep 60")
    core, holder = bc.core(), bc.holder()
    c = bc.client()
    until(lambda: c.ok("terminal.get", terminal="x")["turn"] == 1, "the turn")
    for pid in (core, holder):
        os.kill(pid, signal.SIGKILL)
    until(lambda: not alive(core), "the core to go")
    assert bc.json("get", "x")["turn"] == 1


def the_first_word_survives_a_crash(bc):
    """It comes right after the save of the start."""
    bc("run", "--bg", "--name", "x", "sh", "-c", SAY + "working; exec sleep 60")
    core, holder = bc.core(), bc.holder()
    until(lambda: bc.json("get", "x")["status"], "the word")
    for pid in (core, holder):
        os.kill(pid, signal.SIGKILL)
    until(lambda: not alive(core), "the core to go")
    after = bc.json("get", "x")
    assert (after["reason"], after["status"], after["turn"]) == ("stopped_by_restart", None, 1), after


def a_word_keeps_its_time_over_a_crash(bc):
    """Right after two others. A report has only the fields that the program gave."""
    burst = "".join(SAY + s + "; " for s in ("working", "idle", "working:progress=40"))
    bc("run", "--bg", "--name", "x", "sh", "-c", burst + "exec sleep 60")
    until(lambda: (bc.json("get", "x")["status"] or {}).get("progress") == 40, "the last word")
    before = bc.json("get", "x")
    time.sleep(0.3)
    bc.crash()
    after = bc.json("get", "x")
    assert before["status"] == after["status"] == {"state": "working", "progress": 40}, after
    assert before["status_ms"] == after["status_ms"], (before, after)


def a_sent_first_message_survives_a_crash(bc):
    """A program that was done with its start is not done with the message."""
    bc.env["BC_STARTED_MS"] = "100"
    os.makedirs(f"{bc.env['XDG_CONFIG_HOME']}/blood-core/templates")
    with open(f"{bc.env['XDG_CONFIG_HOME']}/blood-core/templates/worker.md", "w") as f:
        f.write(f"---\ncommand: sh -c 'stty -echo; {SAY.replace(chr(39), chr(34))}done; read x; exec sleep 60'\n---\n")
    parent = bc.json("run", "--bg", "sleep", "60")["address"]
    sent = bc.json("run", "--bg", "--parent", parent, "--name", "x", "worker", "first task")
    assert sent["first_message"]["sent"], sent
    bc.crash()
    assert bc.json("get", "x")["task"] == "sent"
    assert bc.json("wait", parent, "--children", "all", "--timeout", "0.1", code=None)["reason"] == "timeout"


def lost_report_is_unknown(bc):
    """The program becomes blocked and says a lot while no core runs, so nobody saw the report."""
    os.makedirs(f"{bc.root}/work")
    names = ("ask", "mute")
    for name in names:
        body = f"until [ -e {bc.root}/work/go ]; do sleep 0.02; done; "
        rest = f"yes | head -c 1500000; touch {bc.root}/work/{name}; read x; echo got $x; exec sleep 60"
        script = SAY + "idle; " + body + SAY + "blocked; " + rest.replace("echo", SAY + "working; echo") if name == "ask" else body + rest
        bc("run", "--bg", "--name", name, "sh", "-c", script)
    until(lambda: '"state":"idle"' in bc.saved(), "the status to be saved")
    bc.crash()
    open(f"{bc.root}/work/go", "w").close()
    until(lambda: all(os.path.exists(f"{bc.root}/work/{name}") for name in names), "the output to be written")
    assert bc.json("get", "ask")["status"]["state"] == "unknown"
    assert "may be lost" in bc("send", "ask", "x", code=9)
    assert bc.json("wait", "ask", "--timeout", "0")["reason"] == "timeout"
    assert bc.json("get", "mute")["status"] is None
    bc("send", "mute", "x")
    bc.reads("mute", "got x")
    bc("send", "ask", "y", "--force")
    bc.reads("ask", "got y")


def size_is_the_holders(bc):
    bc("run", "--bg", "--name", "sh", "sh")
    v = bc.framed()
    v.shows(v.attach("sh", 123, 45), PAINT)
    bc.crash()
    v.close()
    seen = bc.json("get", "sh")
    assert (seen["cols"], seen["rows"]) == (123, 45), seen
    bc("send", "sh", "stty size")
    bc.reads("sh", "45 123")


def state_that_cannot_be_saved(bc):
    bc("run", "--bg", "--name", "one", "cat")
    core, running, shown = bc.core(), len(bc.processes()), "typed\ntyped"
    bc("send", "one", "typed")
    bc.reads("one", shown)
    os.chmod(bc.state, 0o500)
    try:
        assert "it may already have completed" in bc("label", "one", "a=b", code=5)
        assert bc.json("get", "one")["labels"] == {"a": "b"}
        assert "cannot save" in bc("run", "--bg", "--name", "two", "cat", code=5)
        time.sleep(1.2)  # longer than the pause between two tries
        assert bc.core() == core and len(bc.processes()) == running
        assert [t["name"] for t in bc.json("ls", "--all")["terminals"]] == ["one"]
        with open(f"{bc.state}/core.log") as log:
            assert log.read().count("cannot save") == 1
        ended = bc.bytes("kill", "one")
        assert json.loads(ended.stdout)["unsaved"] and b"the disk refused the record" in ended.stderr, ended
        bc.reads("one", shown)
    finally:
        os.chmod(bc.state, 0o700)
    until(lambda: '"a":"b"' in bc.saved(), "the label to be saved")
    bc("run", "--bg", "--name", "two", "cat")
    assert not bc.json("kill", "two")["unsaved"]
    bc.crash()
    bc.reads("one", shown)


def a_far_disk_that_refuses_is_told_here(a):
    with Bc() as b:
        a.joins(b, "box")
        a("run", "--bg", "--on", "box", "--name", "one", "cat")
        os.chmod(b.state, 0o500)
        try:
            ended = a.bytes("kill", "box/one")
            assert json.loads(ended.stdout)["unsaved"] and b"the disk refused the record" in ended.stderr, ended
        finally:
            os.chmod(b.state, 0o700)


def every_stream_gets_one_close(bc):
    c, v = bc.client(), bc.framed()
    c.ok("terminal.run", argv=["true"], name="gone", wait=True)
    v.send("terminal.run", argv=["/no/such"], name="bad")
    v.send("terminal.attach", terminal="bad", cols=80, rows=24)
    channel = None
    closes = []
    while not closes:
        to, kind, payload = v.frame()
        if to == 0:
            channel = json.loads(payload).get("result", {}).get("channel", channel)
        elif kind == CLOSE:
            closes.append((to, json.loads(payload)["reason"]))
    assert closes == [(channel, "spawn_failed")], closes
    v.next += 1
    v.push(0, DATA, json.dumps({"id": v.next, "method": "server.status"}).encode())
    while (frame := v.frame())[0] != 0 or json.loads(frame[2])["id"] != v.next:
        assert frame[1] != CLOSE, "a second close"


def late_answers_count_for_the_limit(bc):
    bc("run", "--bg", "--name", "deaf", "sh", "-c", "trap '' HUP TERM; while :; do sleep 60; done")
    c, core = bc.client(), bc.core()
    c.ok("terminal.label", terminal="deaf", labels={"k": "x" * 3000000})
    before = memory_mb(core)
    bad = Client(f"{bc.run}/core.sock")
    for _ in range(200):
        bad.send("terminal.kill", terminal="deaf")
    peak = before
    while c.ok("terminal.get", terminal="deaf")["state"] == "live":
        peak = max(peak, memory_mb(core))
        time.sleep(0.02)
    peak = max(peak, memory_mb(core))
    assert peak < before + 100, (before, peak)


def only_the_size_mode_is_kept_back(bc):
    bc("run", "--bg", "--name", "alt", "sh", "-c", r"read x; printf 'main\033[?1049;2048hOTHER'; read x; printf '\033[?2048;1049lback'; exec sleep 60")
    v = bc.framed()
    ch = v.attach("alt")
    v.shows(ch, PAINT)
    bc("send", "alt", "go")
    shown = v.shows(ch, b"OTHER")
    assert b"\x1b[?1049h" in shown and b"2048" not in shown, shown
    bc("send", "alt", "go")
    shown = v.shows(ch, b"back")
    assert b"1049l" in shown, shown


def pasted_detach_key_is_text(bc):
    bc("run", "--bg", "--name", "raw", *program(RAW_ECHO))
    bc.reads("raw", "raw")
    one = Tty(bc, "raw")
    one.shows(b"raw")
    one.type(b"\x1b[200~a\x1cb\x1b[201~")
    one.shows(b"611c62")
    one.type(b"\x1c")
    one.ends(b"detached from t1")


def stalled_terminal_can_be_left(bc):
    """Nobody reads the terminal that attach writes to."""
    bc("run", "--bg", "--name", "yes", "yes")
    ends = []
    for leave in (lambda one: one.run.terminate(), lambda one: one.type(b"\x1c")):
        one = Tty(bc, "yes")
        one.shows(b"y\r\ny")
        time.sleep(0.5)  # the terminal fills up
        leave(one)
        ends.append(one)
    for one in ends:
        assert one.run.wait(4) == 0
        assert termios.tcgetattr(one.slave) == one.before
        os.close(one.master)
        os.close(one.slave)


def stop_without_a_core(bc):
    bc("run", "--bg", "--name", "one", "cat")
    bc.crash()
    bc("server", "stop")
    until(lambda: not bc.processes(), "every process to end")
    assert '"reason":"server_stop"' in bc.saved()
    assert json.loads(bc("server", "stop")) == {"stopped": False} and not bc.processes()


def stop_waits_for_the_programs(bc):
    """While a stop ends the programs, nothing new starts, and the answer comes when all are gone."""
    deaf = "trap '' HUP TERM; echo > {}; while :; do sleep 0.1; done"
    polite = f"trap 'echo closed > {bc.root}/polite; exit 3' HUP; echo > {bc.root}/one; while :; do sleep 0.02; done"
    bc("run", "--bg", "--name", "polite", "sh", "-c", polite)
    bc("run", "--bg", "--name", "deaf", "sh", "-c", deaf.format(f"{bc.root}/two"))
    bc("run", "--bg", "--name", "kept", "--keep", "sh", "-c", deaf.format(f"{bc.root}/three"))
    until(lambda: all(os.path.exists(f"{bc.root}/{n}") for n in ("one", "two", "three")), "the programs to run")
    first, second, other, waits, runs = (bc.client() for _ in range(5))
    waits.send("terminal.wait", terminal="deaf")
    runs.send("machine.exec", line="sleep 60")
    until(lambda: [pid for pid in bc.processes() if proc(pid, "cmdline") == "sleep\x0060\0"], "the exec to run")
    began = time.monotonic()
    first.send("server.stop")
    assert "stopped" in runs.read()["error"]["message"]
    stream = {"on": "box", "kind": "exec", "argv": ["true"]}
    for method, params in (("terminal.run", {"argv": ["true"]}), ("machine.exec", {"argv": ["true"]}), ("stream.open", stream), ("server.restart", {})):
        assert other.refused(method, **params) == "unavailable", method
    second.send("server.stop")
    assert other.ok("server.status")["live"] >= 2, "it still answers"
    waited = waits.read()
    assert waited["result"]["ended"] and waited["result"]["signal"] == 9, waited
    assert first.read()["result"]["stopped"] and second.read()["result"]["stopped"]
    assert 1 <= time.monotonic() - began < 3
    until(lambda: not bc.processes(), "all are gone")
    bc("server", "start")
    ends = {n: bc.json("get", n) for n in ("polite", "deaf", "kept")}
    assert (ends["polite"]["reason"], ends["polite"]["exit_code"]) == ("server_stop", 3), ends
    assert os.path.exists(f"{bc.root}/polite"), "it had time to close"
    assert (ends["deaf"]["reason"], ends["deaf"]["signal"]) == ("server_stop", 9), ends
    until(lambda: bc.json("get", "kept")["pid"], "the kept one has a shell")


def stop_waits_for_what_an_exec_left(bc):
    line = f"setsid sh -c \"trap '' HUP TERM; echo \\$\\$ > {bc.root}/deaf; while :; do sleep 0.1; done\" & sleep 60"
    caller = bc.client()
    caller.send("machine.exec", argv=["sh", "-c", line])
    until(lambda: os.path.exists(f"{bc.root}/deaf") and os.path.getsize(f"{bc.root}/deaf"), "the program to run")
    with open(f"{bc.root}/deaf") as f:
        pid = int(f.read())
    caller.close()
    bc("server", "stop")
    assert not alive(pid)


def huge_environment_says_so(bc):
    said = bc.client().call("terminal.run", argv=["true"], env={"BIG": "x" * (3 * MB)})
    assert "too long" in said["error"]["message"], said


def dead_core_is_named(bc):
    """A core that dies with a request unread resets the connection."""
    bc("server", "start")
    bc("server", "stop")
    def asked(dying):
        """The next connection with a request; a command also looks if there is a new core."""
        while True:
            seat, _ = dying.accept()
            if seat.recv(1, socket.MSG_PEEK):
                return seat
            seat.close()

    with socket.socket(socket.AF_UNIX) as dying:
        dying.bind(f"{bc.run}/core.sock")
        dying.listen()
        asks = subprocess.Popen([BC, "ls"], env=bc.env, stderr=subprocess.PIPE, text=True)
        dying.settimeout(PATIENCE)
        for _ in range(2):
            asked(dying).close()
        assert asks.wait(PATIENCE) == 5 and json.loads(asks.stderr.read())["error"]["message"] == "the core restarted while this ran"
        for safe, *args in (
            (False, "run", "--json", "--bg", "true"), (False, "exec", "--json", "true"), (False, "send", "--json", "t1", "x"), (False, "server", "stop", "--json"),
            (False, "wait", "--json", "t1", "--output", "x"), (True, "wait", "--json", "t1"), (True, "get", "--json", "t1"),
        ):
            asks = subprocess.Popen([BC, *args], env=bc.env, stderr=subprocess.PIPE, stdin=subprocess.DEVNULL, text=True)
            for _ in range(2 if args[0] in ("get", "wait") else 1):
                seat = asked(dying)
                while not seat.recv(1 << 16).endswith(b"\n"):
                    pass
                seat.close()
            assert asks.wait(PATIENCE) == (5 if safe else 1)
            said = json.loads(asks.stderr.read())["error"]
            assert said["kind"] == ("unavailable" if safe else "lost") and said["hint"], (args, said)
            assert ("it may have happened" in said["message"]) == (not safe and args[0] != "wait"), (args, said)
    os.unlink(f"{bc.run}/core.sock")


def a_look_is_repeated_once(bc):
    """What only looks is asked again when the core goes away before it answers; what may have happened is not."""
    bc("run", "--bg", "--name", "cat", "sh", "-c", "echo here; exec cat")
    until(lambda: "here" in bc("read", "cat"), "the text")
    os.rename(f"{bc.run}/core.sock", f"{bc.run}/real.sock")
    with socket.socket(socket.AF_UNIX) as dying:
        dying.bind(f"{bc.run}/core.sock")
        dying.listen()
        dying.settimeout(PATIENCE)
        for args in (["ls"], ["get", "cat"], ["read", "cat"], ["file", "read", __file__], ["server", "status"], ["machine", "ls"], ["call", "terminal.list"], ["--json"], ["attach"]):
            asks = subprocess.Popen([BC, *args], env=bc.env, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
            seat, _ = dying.accept()
            assert seat.recv(1), args
            os.rename(f"{bc.run}/core.sock", f"{bc.run}/dying.sock")
            os.link(f"{bc.run}/real.sock", f"{bc.run}/core.sock")
            seat.close()
            said, why = asks.communicate(timeout=PATIENCE)
            if args == ["attach"]:
                assert json.loads(why)["error"]["kind"] == "needs_target", why
            else:
                assert asks.returncode == 0 and said, (args, why)
            os.unlink(f"{bc.run}/core.sock")
            os.rename(f"{bc.run}/dying.sock", f"{bc.run}/core.sock")
    os.rename(f"{bc.run}/real.sock", f"{bc.run}/core.sock")


SCENARIOS = [
    a_short_turn_survives_a_crash, the_first_word_survives_a_crash, a_word_keeps_its_time_over_a_crash, a_sent_first_message_survives_a_crash,
    any_number_of_lines_is_fine, status_is_saved_at_once, lost_report_is_unknown, size_is_the_holders, state_that_cannot_be_saved, a_far_disk_that_refuses_is_told_here,
    every_stream_gets_one_close, late_answers_count_for_the_limit, only_the_size_mode_is_kept_back, pasted_detach_key_is_text,
    stalled_terminal_can_be_left, stop_without_a_core, stop_waits_for_the_programs, stop_waits_for_what_an_exec_left, huge_environment_says_so, dead_core_is_named, a_look_is_repeated_once,
]
