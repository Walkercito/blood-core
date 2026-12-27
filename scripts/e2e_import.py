"""`bc import herdr` against a stand-in for the server of the app Herdr, which says what the real one says."""
import array
import json
import os
import pty
import re
import signal
import socket
import subprocess
import sys
import threading

from harness import alive, until

HOLDER = "--handoff-import"
FDS_PER_MESSAGE = 64
CORE_ID_BYTES = 16
COMMAND = f"""#!{sys.executable}
import json, os, signal, socket, sys
s = socket.socket(socket.AF_UNIX)
s.connect(os.path.dirname(os.path.abspath(__file__)) + "/herdr.sock")
s.sendall(json.dumps(sys.argv[1:]).encode() + b"\\n")
said = json.loads(s.makefile().readline())
sys.stderr.write(said["error"])
if said["last"]:
    os.kill(os.getppid(), signal.SIGKILL)
sys.exit(bool(said["error"]))
"""
LAST_WORDS = "trap 'echo last words; exit 7' WINCH; while :; do sleep 0.01; done"
COUNTER = "trap 'exit 7' TERM; n=0; while :; do n=$((n+1)); echo line $n; read -t 0.02 a && echo got $a; done"


class Herdr:
    """Its programs are children of this test, so for bc they are strangers, as those of the real one are. It names the last one
    first, because the real one has no order."""

    def __init__(self, bc, *panes, version=1, before="", last=False):
        """`before`: the word after which it goes away. `last`: the command of bc dies as soon as Herdr has let go."""
        self.bc, self.version, self.before, self.last = bc, version, before, last
        self.ptys, self.pids, self.asked = [], [], None
        for _, argv in panes:
            ours, theirs = pty.openpty()
            program = subprocess.Popen(["setsid", "--ctty", *argv], stdin=theirs, stdout=theirs, stderr=theirs, env=bc.env, cwd="/usr")
            os.close(theirs)
            threading.Thread(target=program.wait, daemon=True).start()
            self.ptys.append(ours)
            self.pids.append(program.pid)
        self.names = [name for name, _ in panes]
        self.folder = f"{bc.root}/herdr"
        os.makedirs(self.folder, exist_ok=True)
        with open(f"{self.folder}/herdr", "w") as f:
            f.write(COMMAND)
        os.chmod(f"{self.folder}/herdr", 0o700)
        bc.env["PATH"] = f"{self.folder}:{os.environ['PATH']}"
        self.door = self.listen("herdr.sock")
        threading.Thread(target=self.serve, daemon=True).start()

    def listen(self, name):
        path = f"{self.folder}/{name}"
        if os.path.exists(path):
            os.unlink(path)
        door = socket.socket(socket.AF_UNIX)
        door.bind(path)
        door.listen(1)
        door.settimeout(10)
        return door

    def serve(self):
        s = self.door.accept()[0]
        self.asked = json.loads(s.makefile().readline())
        try:
            self.hand_over(self.asked[self.asked.index("--import-exe") + 1])
            error = ""
        except (EOFError, OSError) as e:
            error = json.dumps({"id": "cli", "error": {"code": "handoff_failed", "message": str(e)}})
        s.sendall(json.dumps({"error": error, "last": self.last}).encode() + b"\n")

    def hand_over(self, program):
        door = self.listen("handoff.sock")
        env = {k: v for k, v in os.environ.items() if not k.startswith(("BC_", "XDG_"))}
        env["HOME"] = f"{self.bc.root}/elsewhere"
        self.next = subprocess.Popen([program, "server", HOLDER, f"{self.folder}/handoff.sock", "secret"], env=env, start_new_session=True,
                                     stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        with door.accept()[0] as s, s.makefile() as self.words:
            s.settimeout(10)
            self.hear("secret")
            s.sendall(json.dumps(self.manifest()).encode() + b"\n")
            self.hear("validated")
            for i in range(0, len(self.ptys), FDS_PER_MESSAGE):
                some = array.array("i", self.ptys[::-1][i:i + FDS_PER_MESSAGE])
                s.sendmsg([b"F"], [(socket.SOL_SOCKET, socket.SCM_RIGHTS, some)])
            self.hear("restored")
            self.hear("ready")
            s.sendall(b"committed\n")
            self.hear("owned")
        for fd in self.ptys:
            os.close(fd)

    def hear(self, word):
        said = self.words.readline().strip()
        if said != word:
            raise EOFError(f"{said!r} came for {word}")
        if word == self.before:
            raise EOFError("herdr thought better of it")

    def manifest(self):
        places = {str(i): {"cwd": "/usr", "label": name} for i, name in enumerate(self.names)}
        panes = [{"pane_id": i, "child_pid": pid, "rows": 24, "cols": 80, "cell_width_px": 8, "cell_height_px": 16,
                  "input_state": {"focus_reporting": False, "mouse_protocol_mode": "None", "mouse_protocol_encoding": "Default"},
                  "initial_history_ansi": f"history of {self.names[i]}\r\n"} for i, pid in enumerate(self.pids)]
        return {"version": self.version, "source_version": "0.9.5", "source_protocol": 1, "panes": panes[::-1],
                "snapshot": {"version": 3, "workspaces": [{"custom_name": "work", "tabs": [{"custom_name": None, "panes": places}]}]}}

def left(bc):
    return [x for x in os.listdir(bc.run) if x.startswith(("older.", "import."))]


def lines(text):
    return [int(n) for n in re.findall(r"^line (\d+)", text, re.M)]


def the_programs_of_herdr_go_on_here(bc):
    herdr = Herdr(bc, ("Count: lines", ["bash", "-c", COUNTER]), ("cat", ["cat"]))
    said = bc.json("import", "herdr", "--session", "two", "--json")
    assert herdr.asked[:4] == ["--session", "two", "server", "live-handoff"], herdr.asked
    assert [(t["address"], t["name"]) for t in said["terminals"]] == [("t1", "count-lines"), ("t2", "cat")], said
    one = bc.json("get", "count-lines")
    assert (one["pid"], one["cwd"], one["state"]) == (herdr.pids[0], "/usr", "live"), one
    assert one["labels"] == {"herdr.workspace": "work", "herdr.pane": "Count: lines"} and one["argv"][:2] == ["bash", "-c"], one
    assert "history of Count: lines" in bc("read", "t1", "--lines", "5000")
    bc("send", "cat", "hello")
    bc.reads("cat", "hello\nhello")
    bc("keys", "t1", "x", "enter")
    bc.reads("t1", "got x")

    bc.crash()
    bc("server", "restart")
    got = lines(bc("read", "t1", "--lines", "5000"))
    assert got == list(range(got[0], got[-1] + 1)), got
    again = bc.json("get", "count-lines")
    assert all(again[k] == one[k] for k in ("pid", "address", "labels", "argv", "cwd")), again

    bc("run", "--bg", "--name", "own", "cat")
    assert bc.json("get", "own")["address"] == "t3"
    os.kill(herdr.pids[0], signal.SIGTERM)
    until(lambda: bc.json("get", "t1")["state"] == "finished", "the end of a moved program")
    code = bc.json("get", "t1")["exit_code"]
    bc("kill", "cat")
    until(lambda: not alive(herdr.pids[1]), "the other to die")
    until(lambda: not left(bc) and herdr.next.poll() is not None, "the holder to go")
    if code is None and tuple(map(int, os.uname().release.split(".")[:2])) < (6, 15):
        return "the exit code, which only Linux 6.15 tells"
    assert code == 7, code


def herdr_keeps_its_programs_when_the_move_fails(bc):
    bc("server", "start")
    assert "nobody answers" in bc("call", "terminal.adopt", '{"pid":1}', code=5)
    assert "numbers are used" in bc("call", "terminal.reserve", '{"count":4294967295}', code=5)
    for trouble, why in (({"version": 2}, "a way that bc does not know"), ({"before": "ready"}, "herdr"), ({"before": "validated"}, "herdr")):
        herdr = Herdr(bc, ("a", ["cat"]), **trouble)
        said = bc.json("import", "herdr", "--json", code=5)["error"]
        assert "nothing moved" in said["message"] and why in said["message"], said
        assert alive(herdr.pids[0]) and os.get_blocking(herdr.ptys[0])
        os.write(herdr.ptys[0], b"still here\n")
        assert b"still here" in os.read(herdr.ptys[0], 100)
        os.close(herdr.ptys[0])
        until(lambda: not left(bc), "the socket of the holder to go")
    Herdr(bc)
    assert "no terminals" in bc("import", "herdr", code=3)
    assert not bc.json("ls", "--all")["terminals"]
    bc.env["PATH"] = f"{bc.root}/home/.local/bin"
    assert "no program herdr" in bc("import", "herdr", code=3)
    assert "import needs" in bc("import", "tmux", code=2)


def a_holder_that_nobody_knows_tells_the_core(bc):
    """The command dies between Herdr and the core. More terminals than one message carries come over, and one ends before the core
    hears of it."""
    herdr = Herdr(bc, *((f"p{i}", ["sleep", "1000"]) for i in range(FDS_PER_MESSAGE + 6)), ("brief", ["bash", "-c", LAST_WORDS]), last=True)
    bc.env["BC_HOLDER_GRACE_MS"] = "300"
    bc("import", "herdr", code=-signal.SIGKILL)
    until(lambda: len(bc.json("ls", "--all")["terminals"]) == len(herdr.pids), "the core to hear of them")
    assert bc.json("get", f"t{len(herdr.pids)}")["state"] == "finished"
    assert "last words" in bc("read", f"t{len(herdr.pids)}")
    assert [bc.json("get", f"p{i}")["pid"] for i in (0, 63, 64, 69)] == [herdr.pids[i] for i in (0, 63, 64, 69)]
    bc("server", "stop")
    until(lambda: not any(map(alive, herdr.pids)), "a stop to end them all")


def the_move_counts_when_herdr_fails_after_it(bc):
    herdr = Herdr(bc, ("cat", ["cat"]), before="owned")
    assert [t["name"] for t in bc.json("import", "herdr", "--json")["terminals"]] == ["cat"]
    assert bc.json("get", "cat")["pid"] == herdr.pids[0]


def another_machine_brings_no_programs(bc):
    bc("server", "start")
    line = bc.framed()
    line.ok("hello", framed=True, core={"id": "ab" * CORE_ID_BYTES, "name": "box"}, you="here")
    assert line.refused("terminal.reserve", count=1) == line.refused("terminal.adopt", pid=1) == "denied"


SCENARIOS = [the_programs_of_herdr_go_on_here, herdr_keeps_its_programs_when_the_move_fails, a_holder_that_nobody_knows_tells_the_core,
             the_move_counts_when_herdr_fails_after_it, another_machine_brings_no_programs]
