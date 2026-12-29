"""`bc import hc` against a stand-in for herdr-core: a core that must go, and holders that speak version 1 of its protocol."""
import fcntl
import json
import os
import pty
import select
import signal
import socket
import struct
import subprocess
import sys
import threading

from e2e_import import COUNTER, left, lines
from harness import alive, until

HELLO, INPUT, RESIZE, SIGNAL, RELEASE, GOODBYE, DRAIN = 1, 3, 4, 5, 6, 7, 9
WELCOME, TAIL, OUTPUT, EXITED = 101, 102, 103, 106
CORE = """
import fcntl, json, signal, socket, sys
lock, path, deaf, status, listed = sys.argv[1:]
held = open(lock, "w")
fcntl.flock(held, fcntl.LOCK_EX)
if deaf:
    signal.signal(signal.SIGTERM, signal.SIG_IGN)
door = socket.socket(socket.AF_UNIX)
door.bind(path)
door.listen()
print("up", flush=True)
answers = {"server.status": json.loads(status), "terminal.list": json.loads(listed)}
while True:
    with door.accept()[0] as s:
        for line in s.makefile():
            asked = json.loads(line)
            s.sendall(json.dumps({"jsonrpc": "2.0", "id": asked["id"], "result": answers[asked["method"]]}).encode() + b"\\n")
"""
ONE_TURN = r"printf '\033]7501;state=working\033\\'; echo busy; sleep 0.1; printf '\033]7501;state=done\033\\'; echo ready; "
SECRET = "0123456789abcdef0123456789abcdef"


def record(address, name, argv, **more):
    """A terminal in `terminals.json`, with fields of `hc` that bc does not know."""
    return {"address": address, "name": name, "argv": argv, "cwd": "/usr", "labels": {}, "parent": None, "die_with_parent": False,
            "notify": True, "keep": False, "rm": False, "template": None, "state": "live", "reason": None, "pid": None, "rows": 24, "cols": 80,
            "title": "", "status": None, "records": {}, "status_ms": None, "reported": False, "turn": 0, "identity": "ghostty 1.3.2-dev",
            "created_ms": 1700000000000, "program_started_ms": 1700000000000, "sized": True, "news": 0, "seen": 0, "noted": 0, "submit": None,
            "stop": None, "paste_gap_ms": None, "resume": None, "scope": "1-2", "restart_env": {"A": "b"}, "holder": "x", **more}


class Holder:
    """Runs programs, and shows what it runs to whoever says HELLO last."""

    def __init__(self, bc, path, programs, core, version=1, cut=0):
        """`cut`: how much of the output of each program it no longer has."""
        self.path, self.core, self.version, self.cut = path, core, version, cut
        self.ptys, self.programs, self.printed, self.sizes, self.exits = {}, {}, {}, {}, {}
        self.line, self.draining, self.early = None, False, False
        for id, argv in programs.items():
            ours, theirs = pty.openpty()
            self.programs[id] = subprocess.Popen(["setsid", "--ctty", *argv], stdin=theirs, stdout=theirs, stderr=theirs, env=bc.env, cwd="/usr")
            os.close(theirs)
            self.ptys[id], self.printed[id], self.sizes[id] = ours, b"", []
        self.door = socket.socket(socket.AF_UNIX)
        self.door.bind(path)
        self.door.listen()
        self.over = threading.Event()
        threading.Thread(target=self.serve, daemon=True).start()

    def pid(self, id):
        return self.programs[id].pid

    def say(self, kind, id=0, payload=b""):
        if self.line:
            self.line.sendall(struct.pack("<BII", kind, id, len(payload)) + payload)

    def serve(self):
        try:
            while not self.over.is_set() and (self.ptys or self.exits or not self.draining):
                self.step()
        finally:
            for one in (self.door, self.line):
                if one:
                    one.close()
            for fd in self.ptys.values():
                os.close(fd)
            if os.path.exists(self.path):
                os.unlink(self.path)

    def step(self):
        ready = select.select([self.door, *([self.line] if self.line else []), *self.ptys.values()], [], [], 0.02)[0]
        for id in [id for id, fd in self.ptys.items() if fd in ready]:
            try:
                text = os.read(self.ptys[id], 65536)
            except OSError:
                text = b""
            if text:
                self.printed[id] += text
                self.say(OUTPUT, id, text)
            else:
                code = self.programs[id].wait()
                os.close(self.ptys.pop(id))
                self.exits[id] = {"code": code if code >= 0 else None, "signal": -code if code < 0 else None}
                self.say(EXITED, id, json.dumps(self.exits[id]).encode())
        if self.door in ready:
            self.meet()
        elif self.line in ready:
            self.obey()

    def frame(self):
        head = self.line.recv(9, socket.MSG_WAITALL)
        if not head:
            return None
        kind, id, size = struct.unpack("<BII", head)
        return kind, id, self.line.recv(size, socket.MSG_WAITALL) if size else b""

    def meet(self):
        self.line = self.door.accept()[0]
        self.early |= self.core.poll() is None
        assert self.frame()[0] == HELLO
        has = sorted({**self.ptys, **self.exits})
        held = [{"id": id, "pid": self.pid(id), "cols": 80, "rows": 24, "exit": self.exits.get(id), "raw_offset": self.cut,
                 "saved_offset": self.cut + len(self.printed[id])} for id in has]
        self.say(WELCOME, payload=json.dumps({"version": self.version, "instance": "i", "pid": os.getpid(), "build": "b", "draining": False,
                                              "previous": "handover", "terminals": held}).encode())
        for id in has:
            self.say(TAIL, id, self.printed[id])

    def obey(self):
        said = self.frame()
        if not said:
            self.line.close()
            self.line = None
            return
        kind, id, payload = said
        if kind == INPUT:
            os.write(self.ptys[id], payload)
        elif kind == RESIZE:
            size = json.loads(payload)
            self.sizes[id].append((size["cols"], size["rows"]))
        elif kind == SIGNAL and id in self.ptys:
            os.killpg(self.pid(id), json.loads(payload)["signal"])
        elif kind == RELEASE:
            self.exits.pop(id, None)
            if id in self.ptys:
                os.close(self.ptys.pop(id))
        elif kind == DRAIN:
            self.draining = True
        elif kind == GOODBYE:
            for one in self.programs.values():
                one.kill()
            self.over.set()


class Hc:
    """`programs`: the records of the live terminals by their numbers. `answers`: what the core says of some that it did not save."""

    def __init__(self, bc, programs, release="0.1.23", answers=(), holders=1, **trouble):
        self.bc, self.state = bc, f"{bc.root}/state/herdr-core/default"
        run = f"{bc.root}/run/herdr-core"
        os.makedirs(self.state, exist_ok=True)
        os.makedirs(run, exist_ok=True)
        ended = record("t1", "gone", ["true"], state="finished", reason="exited", exit_code=0)
        self.save({"terminals": {"1": ended, **{str(id): one for id, one in programs.items()}}, "holder": "x", "next_id": 99, "later": [1, "é"]})
        old = bool(answers)
        listed = {"terminals": [{**programs[id], **more} for id, more in answers], "hidden_finished": 0}
        status = {"version": release, "pid": 1, "holders": [{"pid": 1, "instance": "x", "current": True, "terminals": 1}]}
        self.core = subprocess.Popen([sys.executable, "-c", CORE, f"{self.state}/core.lock", f"{run}/default.sock", "deaf" if old else "",
                                      json.dumps(status), json.dumps(listed)], env=bc.env, stdout=subprocess.PIPE, text=True)
        assert self.core.stdout.readline() == "up\n"
        names = ["default.holder.sock", "default.holder.0a1b.sock"][-holders:]
        ids = list(programs)
        self.holders = [Holder(bc, f"{run}/{name}", {id: programs[id]["argv"] for id in ids[i::holders]}, self.core, **trouble)
                        for i, name in enumerate(names)]

    def __enter__(self):
        return self

    def __exit__(self, *_):
        self.core.kill()
        for one in self.holders:
            one.over.set()
        for one in self.holders:
            until(lambda: not os.path.exists(one.path), "a holder to end")
            for program in one.programs.values():
                program.kill()

    def save(self, all):
        with open(f"{self.state}/terminals.json", "w") as f:
            json.dump(all, f)

    def saved(self):
        with open(f"{self.state}/terminals.json") as f:
            return json.load(f)

    def is_free(self):
        """Whether a core of hc could run now."""
        with open(f"{self.state}/core.lock", "w") as f:
            try:
                fcntl.flock(f, fcntl.LOCK_EX | fcntl.LOCK_NB)
                return True
            except BlockingIOError:
                return False


def bridges(bc):
    return [pid for pid in bc.processes() if b"\0hc-bridge\0" in open(f"/proc/{pid}/cmdline", "rb").read()]


def the_programs_of_hc_go_on_here(bc):
    """An address that hc wrote in base 30 becomes a number, a child follows its parent, and a turn counts once. A program that ended
    in the moment of the move has its end here."""
    programs = {
        2: record("t2", "boss", ["bash", "-c", ONE_TURN + COUNTER], labels={"a": "b"}, turn=1, status={"state": "done", "title": ""}, keep=True,
                  resume={"token": SECRET, "user": "1", "root": None, "words": {}, "launch": None, "rearmed": False}),
        20: record("t1b", "kid", ["cat"], parent="t2", labels={"c": "d"}),
        21: record("t1c", "brief", ["bash", "-c", "echo last words; exit 7"]),
        22: record("t1d", "known to have ended", ["sleep", "1000"], state="finished"),
    }
    with Hc(bc, programs) as hc:
        holder = hc.holders[0]
        until(lambda: holder.exits and b"line 5" in holder.printed[2], "the programs of hc")
        said = bc.json("import", "hc", "--json")
        assert not holder.early and hc.core.wait() == -signal.SIGTERM, hc.core.returncode
        assert [(t["address"], t["name"], t["state"]) for t in said["terminals"]] == [
            ("t2", "boss", "live"), ("t20", "kid", "live"), ("t21", "brief", "finished")], said
        one, kid = bc.json("get", "boss"), bc.json("get", "kid")
        assert (one["pid"], one["cwd"], one["turn"], one["status"]["state"], one["labels"]) == (holder.pid(2), "/usr", 1, "done", {"a": "b"}), one
        assert one["keep"] and one["created_ms"] == 1700000000000 and kid["parent"] == "t2" and kid["labels"] == {"c": "d", "hc.address": "t1b"}, kid
        assert bc.json("get", "brief")["exit_code"] == 7 and "last words" in bc("read", "brief")
        until(lambda: 22 not in holder.ptys, "a program that hc had finished with to be let go")
        bc("send", "kid", "hello")
        bc.reads("kid", "hello\nhello")
        bc.framed().attach("kid", cols=100, rows=30)
        until(lambda: (100, 30) in holder.sizes[20], "a size to arrive")

        was = hc.saved()
        assert was["later"] == [1, "é"] and was["terminals"]["1"]["scope"] == "1-2" and set(was["terminals"]) == {"1", "2", "20", "21", "22"}, was
        assert all((t["keep"], t["resume"], t["scope"], t["state"]) == (False, None, None, "live") for id, t in was["terminals"].items() if id in ("2", "20"))
        assert not hc.is_free() and "has taken the programs of this hc already" in bc("import", "hc", code=1)

        bc.crash()
        bc("server", "restart")
        got = lines(bc("read", "boss", "--lines", "5000"))
        assert got == list(range(1, got[-1] + 1)), got
        assert all(bc.json("get", "boss")[k] == one[k] for k in ("pid", "address", "labels", "argv", "cwd", "turn"))
        bc("kill", "boss")
        bc("kill", "kid")
        until(lambda: not alive(holder.pid(2)) and not alive(holder.pid(20)), "both to die")
        until(lambda: holder.draining and not left(bc) and not bridges(bc) and hc.is_free(), "the bridge to go")


def hc_keeps_its_programs_when_the_move_fails(bc):
    assert "no terminals" in bc("import", "hc", code=3) and not os.path.exists(f"{bc.root}/state/herdr-core")
    with Hc(bc, {2: record("t2", "a", ["cat"])}, version=2) as hc:
        before = hc.saved()
        said = bc.json("import", "hc", "--json", code=5)["error"]
        assert "nothing moved" in said["message"] and "version 2" in said["message"], said
        assert alive(hc.holders[0].pid(2)) and not hc.holders[0].draining and hc.saved() == before
        until(lambda: not left(bc) and hc.is_free(), "the bridge to go")
        assert "no terminals" in bc("import", "hc", "--session", "another", code=3)
    assert not bc.json("ls", "--all")["terminals"]


def an_older_hc_is_asked_before_it_is_ended(bc):
    """It cannot save its last words, so they come from its answers. A stop of bc ends the programs as it ends its own."""
    late = {"status": {"state": "waiting", "msg": "a question"}, "turn": 4, "title": "late"}
    programs = {2: record("t2", "a", ["cat"], turn=3), 3: record("t3", "b", ["cat"], title="kept")}
    with Hc(bc, programs, release="0.1.14", answers=[(2, late)]) as hc:
        bc("run", "--bg", "--name", "a", "cat")
        said = bc.json("import", "hc", "--json")
        assert hc.core.wait() == -signal.SIGKILL and [t["address"] for t in said["terminals"]] == ["t3", "t4"], said
        one = bc.json("get", "t3")
        assert (one["status"], one["turn"], one["title"], one["name"]) == (late["status"], 4, "late", None), one
        assert one["labels"] == {"hc.address": "t2"} and bc.json("get", "b")["title"] == "kept"
        bc("server", "stop")
        until(lambda: not any(alive(hc.holders[0].pid(id)) for id in programs), "a stop to end them all")
        until(lambda: not os.path.exists(hc.holders[0].path) and not bridges(bc) and hc.is_free(), "hc and the bridge to go")
        assert {t["reason"] for t in bc.json("ls", "--all")["terminals"]} == {"server_stop"}


def two_holders_of_hc_are_one_here(bc):
    """After an update hc has one for each version. A program whose first output is gone draws itself again, and the end of a holder takes
    only its own programs."""
    programs = {2: record("t2", "old", ["cat"]), 3: record("t3", "new", ["cat"])}
    with Hc(bc, programs, holders=2, cut=5) as hc:
        first, second = hc.holders
        bc("import", "hc")
        assert len(bridges(bc)) == 1
        for one, id in ((first, 2), (second, 3)):
            until(lambda: len(one.sizes[id]) >= 2, "a new size and the old one")
            assert one.sizes[id][0] != (80, 24) and one.sizes[id][1] == (80, 24), one.sizes
        first.over.set()
        until(lambda: bc.json("get", "old")["state"] == "finished", "the end of what the lost holder ran")
        bc("send", "new", "hello")
        bc.reads("new", "hello\nhello")


SCENARIOS = [the_programs_of_hc_go_on_here, hc_keeps_its_programs_when_the_move_fails, an_older_hc_is_asked_before_it_is_ended,
             two_holders_of_hc_are_one_here]
