"""Viewers: the framed wire, and `bc attach` on a real pty."""
import fcntl
import json
import os
import pty
import select
import signal
import struct
import subprocess
import sys
import termios
import time

from harness import BC, Bc, CLOSE, DATA, PATIENCE, RESIZE, Client, memory_mb, until

FIRST_CREDIT = 262144  # what a viewer may be sent before it gives credit
QUESTION = b"\x1b[16t\x1b[c"  # how the viewer's question about the display ends
PAINT = b"\x18"  # the first byte of every repaint: from here on the terminal is raw
# A handler would run late: Python forgets a signal that comes right before a read blocks, until the read ends.
ECHO = """
import os, signal, sys, threading
def size(): os.write(1, b"size %d %d\\n" % os.get_terminal_size())
def sizes():
    while signal.sigwait([signal.SIGWINCH]): size()
signal.pthread_sigmask(signal.SIG_BLOCK, [signal.SIGWINCH]); size()
threading.Thread(target=sizes, daemon=True).start()
for line in sys.stdin: print("got", line.strip(), flush=True)
"""
ASKS = r"""
import os, tty
tty.setraw(0)
def upto(end):
    got = b""
    while not got.endswith(end): got += os.read(0, 1)
    return got
os.write(1, b"hello"); upto(b"g"); os.write(1, b"\x1b[6n"); got = upto(b"R")
os.write(1, b"asked"); got += upto(b"x"); os.write(1, repr(got).encode()); upto(b"q")
"""


def program(code):
    return [sys.executable, "-c", code]


class Tty:
    """`bc attach`, or another command, on its own pty, which says what `looks` holds when it is asked."""

    def __init__(self, bc, *args, cols=100, rows=30, command=("attach",), looks=b""):
        self.master, self.slave = pty.openpty()
        self.looks, self.answered = looks, 0
        self.size(cols, rows)
        self.before = termios.tcgetattr(self.slave)
        self.seen = b""
        self.run = subprocess.Popen(["setsid", "--ctty", BC, *command, *args], stdin=self.slave, stdout=self.slave, stderr=self.slave, env=bc.env)

    def size(self, cols, rows, wide=0, high=0):
        fcntl.ioctl(self.slave, termios.TIOCSWINSZ, struct.pack("HHHH", rows, cols, wide, high))

    def type(self, data):
        os.write(self.master, data)

    def shows(self, text):
        end = time.monotonic() + PATIENCE
        while text not in self.seen:
            assert time.monotonic() < end, (text, self.seen[-300:])
            if select.select([self.master], [], [], 0.1)[0]:
                self.seen += os.read(self.master, 65536)
                while self.seen.count(QUESTION) > self.answered:
                    self.answered += 1
                    self.type(self.looks + b"\x1b[?62;22c")

    def ends(self, text, code=0):
        self.shows(text)
        assert self.run.wait(PATIENCE) == code
        assert termios.tcgetattr(self.slave) == self.before, "the terminal was left raw"
        assert b"\x1b[?1049l" in self.seen and b"25h" in self.seen
        os.close(self.master)
        os.close(self.slave)


def attach_types_resizes_and_detaches(bc):
    bc("run", "--bg", "--name", "echo", *program(ECHO))
    bc.reads("echo", "size 200 120")
    one = Tty(bc, "echo")
    one.shows(b"size 100 30")
    one.type(b"hello\r")
    one.shows(b"got hello")
    one.size(90, 20)
    one.shows(b"size 90 20")
    one.type(b"last\r\x1c")
    one.ends(b"detached from t1")
    bc.reads("echo", "got last")
    seen = bc.json("get", "echo")
    assert (seen["state"], seen["cols"], seen["rows"]) == ("live", 90, 20), seen

    for stop in (signal.SIGTERM, signal.SIGHUP, signal.SIGINT):
        one = Tty(bc, "echo")
        one.shows(b"got last")
        one.run.send_signal(stop)
        one.ends(b"detached from t1")

    looks = Tty(bc, "echo", "--observe", cols=50, rows=10)
    looks.shows(b"got last")
    one = Tty(bc, "echo", cols=70, rows=15)
    one.shows(b"size 70 15")
    looks.type(b"not this\r")
    one.type(b"but this\r")
    looks.shows(b"got but this")
    assert b"not this" not in looks.seen
    one.type(b"\x04")
    one.ends(b"t1 ended: exited with 0")
    looks.ends(b"t1 ended: exited with 0")
    why = bc.json("attach", "echo", code=2)["error"]
    assert why["message"] == "attach needs a terminal" and "bc attach <t> --observe" in why["hint"], why


def attach_shows_as_much_history_as_asked(bc):
    bc("run", "--bg", "--name", "n", "sh", "-c", "seq 1001 1500; exec cat")
    bc.reads("n", "1500")
    for asked, first, not_yet in (((), b"1472", b"1471\r"), (("--history", "50"), b"1422", b"1421\r"), (("--history", "99999"), b"1001", b"1000\r")):
        one = Tty(bc, "n", *asked)
        one.shows(b"1500")
        one.type(b"\x1c")
        one.ends(b"\x1b[?1049l")
        assert first in one.seen and not_yet not in one.seen, (asked, one.seen[:200])
    for bad in ("-1", "x", "1.5"):
        assert bc.bytes("attach", "n", "--history", bad).returncode == 2, bad


def observe_needs_no_terminal(a):
    def watch(name, stdout=subprocess.PIPE):
        return subprocess.Popen([a.bin, "attach", name, "--observe"], stdin=subprocess.DEVNULL, stdout=stdout, stderr=subprocess.PIPE, env=a.env)

    a("run", "--bg", "--output", "first", "--name", "many", "sh", "-c", "echo first; read x; seq 200000; echo last $x; exit 3")
    seen = f"{a.root}/seen"
    with open(seen, "wb") as f:
        pipe, file = watch("many"), watch("many", f)
        until(lambda: b"first" in open(seen, "rb").read(), "the screen in the file")
        assert b"first" in os.read(pipe.stdout.fileno(), 65536)
        a("send", "many", "word")
        said = pipe.communicate(timeout=PATIENCE)
        for one, text, err in ((pipe, *said), (file, None, file.communicate(timeout=PATIENCE)[1])):
            text = open(seen, "rb").read() if text is None else text
            assert (one.returncode, err) == (0, b"t1 ended: exited with 3\n"), (one.returncode, err)
            assert b"199999" in text and b"last word" in text, text[-300:]
    with Bc() as b:
        a.joins(b, "box")
        b("run", "--bg", "--output", "there", "--name", "quiet", "sh", "-c", "echo there; exec cat")
        for ends in ("signal", "reader"):
            one = watch("box/quiet")
            assert b"there" in os.read(one.stdout.fileno(), 65536)
            if ends == "signal":
                one.terminate()
            else:
                one.stdout.close()
            assert one.wait(PATIENCE) == 0 and one.stderr.read() == b"", ends


def costly_output_reaches_whoever_looks(a):
    """Its core draws it in turns. A look from another machine takes that for no silence, and an observer gets the last of it before the end."""
    with Bc() as b:
        a.joins(b, "box")
        with open(f"{b.root}/costly", "wb") as f:
            f.write(b"a\x1b[65535b" * 16000 + b"\x1b[H\x1b[2Jthe last line")
        pour = f"echo ready; read go; cat {b.root}/costly; exit 3"
        b("run", "--bg", "--output", "ready", "--name", "costly", "sh", "-c", pour)
        seen = [subprocess.Popen([one.bin, "attach", name, "--observe"], stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.PIPE, env=one.env)
                for one, name in ((b, "costly"), (a, "box/costly"))]
        for one in seen:
            assert b"ready" in os.read(one.stdout.fileno(), 65536)
        followers = [(b.client(), "costly"), (a.client(), "box/costly")]
        for one, name in followers:
            one.ok("events.subscribe", terminal=name)
        b("send", "costly", "go")
        looks = 0
        while b.json("get", "costly")["state"] == "live":
            began = time.monotonic()
            a("read", "box/costly")
            assert time.monotonic() - began < 3, "a look waits for all of the output"
            looks += 1
        assert looks > 2, "the output was drawn at once, so this shows nothing"
        for one in seen:
            text, err = one.communicate(timeout=PATIENCE)
            assert one.returncode == 0 and b"the last line" in text and b"exited with 3" in err, (one.returncode, text[-200:], err)
        for one, name in followers:
            fronts = []
            while (event := one.read()["params"]).get("type") != "finished":
                fronts += [event["data"]] if event.get("type") == "foreground" else []
            assert fronts and fronts[-1] is None, (name, "a program that is gone is still in front", fronts)


def attach_ends_with_the_core(bc):
    bc("run", "--bg", "--name", "cat", "cat")
    one = Tty(bc, "cat")
    one.shows(PAINT)
    one.type(b"here\r")
    one.shows(b"here\r\nhere")
    bc.crash()
    one.ends(b"the core stopped while this ran; t1 may still run", code=5)
    one = Tty(bc, "cat")
    one.shows(b"here\r\nhere")
    core = bc.core()
    os.kill(core, signal.SIGSTOP)
    one.type(b"\x1c")
    one.ends(b"detached")
    os.kill(core, signal.SIGCONT)


def slow_viewer_delays_nobody(bc):
    """The program waits for the quick viewer after each part. So that one is never far behind, also on a busy computer,
    and has to get every byte."""
    parts, last = 24, 80000
    each = f"for i in $(seq {parts}); do read x; seq 1 {last}; done"
    bc("run", "--bg", "--name", "flood", "sh", "-c", f"stty -echo; echo READY; {each}; read x; echo THE-END; exec cat")
    slow, quick = bc.framed(), bc.framed()
    stuck, seen = slow.attach("flood"), quick.attach("flood")
    core = bc.core()
    before = memory_mb(core)
    quick.shows(seen, b"READY")
    want = b"".join(b"%d\r\n" % n for n in range(1, last + 1))
    for part in range(parts):
        quick.push(seen, DATA, b"\n")
        got = quick.shows(seen, b"\r\n%d\r\n" % last)
        assert got == want, (part, len(got), len(want))
    quick.push(seen, DATA, b"\n")
    quick.shows(seen, b"THE-END")
    assert memory_mb(core) - before < 40, (before, memory_mb(core))
    assert slow.ok("server.status")["pid"] == core
    got = slow.shows(stuck, b"THE-END")
    assert len(got) < 1_000_000, len(got)
    assert b"\x18" in got, "no repaint"
    slow.push(stuck, DATA, b"typed\n")
    slow.shows(stuck, b"typed")


def queries_are_answered_once(bc):
    bc("run", "--bg", "--name", "asks", *program(ASKS))
    one, two = bc.framed(), bc.framed()
    a, b = one.attach("asks"), two.attach("asks")
    one.shows(a, b"hello")
    two.shows(b, b"hello")
    one.push(a, DATA, b"g")
    seen = one.shows(a, b"asked")
    two.push(b, DATA, b"x")
    seen += one.shows(a, b"'")
    until(lambda: "b'" in bc("read", "asks"), "the answers")
    assert r"b'\x1b[1;6Rx'" in bc("read", "asks"), bc("read", "asks")
    assert b"\x1b[6n" not in seen


def frames_follow_the_protocol(bc):
    c = bc.client()
    c.ok("terminal.run", argv=program(ECHO), name="echo")
    assert c.refused("terminal.attach", terminal="echo", cols=80, rows=24) == "needs_framed"
    v = bc.framed()
    assert v.hello["framed"] and "resize_notifications" in v.hello["features"]
    for bad in ({"cols": 4097}, {"rows": 70000}, {"caller": "t1"}, {"terminal": "nope"}):
        said = v.call("terminal.attach", **{"terminal": "echo", "cols": 80, "rows": 24, **bad})
        assert "error" in said, bad
    watch = v.ok("terminal.attach", terminal="echo", cols=200, rows=60, observe=True, resize_notifications=True)
    record = c.ok("terminal.get", terminal="echo")
    assert watch["terminal"] == record, (watch, record)
    looks = watch["channel"]
    assert v.read(looks) == (RESIZE, struct.pack("<HH", 200, 120))
    v.shows(looks, b"size 200 120")
    acts = v.attach("echo", 61, 17)
    kind, payload = v.read(looks)
    assert (kind, payload) == (RESIZE, struct.pack("<HH", 61, 17))
    assert v.read(looks)[1].startswith(b"\x18")
    v.shows(acts, b"size 61 17")
    v.push(looks, DATA, b"ignored\n")
    v.push(acts, RESIZE, struct.pack("<HH", 62, 18))
    v.shows(acts, b"size 62 18")
    v.push(looks, CLOSE)
    while (last := v.read(looks))[0] != CLOSE:
        pass
    assert last == (CLOSE, b"")
    v.push(looks, DATA, b"late\n")
    v.push(77, DATA, b"unknown")
    v.push(acts, DATA, b"\x04")
    while (last := v.read(acts))[0] != CLOSE:
        assert b"ignored" not in last[1]
    assert json.loads(last[1]) == {"reason": "exited", "exit_code": 0, "signal": None, "message": None}
    assert v.refused("terminal.attach", terminal="echo", cols=80, rows=24) == "finished"

    for bad in (struct.pack("<IBI", 0, DATA, 1 << 30), struct.pack("<IBI", 9, 1, 0), struct.pack("<IBI", 0, 7, 0), struct.pack("<IBI", 77, 9, 0)):
        lost = bc.framed()
        lost.sock.sendall(bad)
        assert lost.sock.recv(1) == b"", bad
    again = Client(f"{bc.run}/core.sock")
    assert again.ok("server.status")


def a_viewer_that_keeps_up_is_never_out_of_credit(bc):
    pieces, last = 20, 6000
    bc("run", "--bg", "--name", "long", "sh", "-c", f"stty -echo; echo READY; for i in $(seq {pieces}); do read x; seq 1 {last}; echo end $i.; done; exec cat")
    bc.reads("long", "READY")
    v = Tty(bc, "long")
    v.shows(b"READY")
    for i in range(1, pieces + 1):
        v.type(b"\r")
        v.shows(f"end {i}.".encode())
    assert len(v.seen) > 2 * FIRST_CREDIT, len(v.seen)
    v.type(b"\x1c")
    v.ends(b"detached from t1")


def attached_program_that_ends_shows_its_last_words(bc):
    v = bc.framed()
    for i in range(10):
        v.ok("terminal.run", argv=["sh", "-c", f"read x; seq 1 20000; echo bye {i}"], name=f"n{i}")
        channel = v.attach(f"n{i}")
        v.push(channel, DATA, b"\n")
        v.shows(channel, f"bye {i}".encode())
        while v.read(channel)[0] != CLOSE:
            pass


AUTOMATIC_INPUT = 6
IMAGE = b"\x1b_Gi=31,s=1,v=1,a=q,t=d,f=24;AAAA\x1b\\"
IMAGE_OK = b"\x1b_Gi=31;OK\x1b\\"
# Asks about an image and then for the kind of terminal, once for each file `probeN`, and logs what comes back.
PROBE = r"""
import os, sys, threading, time, tty
tty.setraw(0)
def log():
    with open(sys.argv[1], "ab", 0) as out:
        while got := os.read(0, 4096): out.write(got)
threading.Thread(target=log, daemon=True).start()
os.write(1, b"ready")
for n in range(9):
    while not os.path.exists(f"{sys.argv[1]}{n}"): time.sleep(0.01)
    os.write(1, b"\x1b_Gi=31,s=1,v=1,a=q,t=d,f=24;AAAA\x1b\\\x1b[c")
"""


class Probe:
    def __init__(self, bc, wait_ms):
        bc.env["BC_IMAGE_ANSWER_MS"] = str(wait_ms)
        self.log = f"{bc.root}/probe"
        self.asked = 0
        bc("run", "--bg", "--name", "probe", *program(PROBE), self.log)
        until(lambda: "ready" in bc("read", "probe"), "the program")

    def ask(self, *viewers):
        open(f"{self.log}{self.asked}", "w").close()
        self.asked += 1
        for conn, channel in viewers:
            conn.shows(channel, IMAGE)

    def got(self):
        with open(self.log, "rb") as log:
            return log.read()

    def gets(self, end):
        until(lambda: self.got().endswith(end), f"{end} at the end of {self.got()}")
        return self.got()


def kind_of(probe):
    """How the core says what kind of terminal it is, asked while nobody looks."""
    probe.ask()
    return probe.gets(b"c")


def viewers_answer_about_images(bc):
    probe = Probe(bc, 60000)
    kind = kind_of(probe)
    assert kind.startswith(b"\x1b[?") and b"_G" not in kind, kind
    one, two = bc.framed(), bc.framed()
    a, b = one.attach("probe", cols=100), two.attach("probe")
    size = bc.json("get", "probe")["cols"]
    probe.ask((one, a), (two, b))
    one.push(a, AUTOMATIC_INPUT, IMAGE_OK)
    first = kind + IMAGE_OK + kind
    assert probe.gets(first) == first
    probe.ask((one, a), (two, b))
    for byte in IMAGE_OK:
        two.push(b, AUTOMATIC_INPUT, bytes([byte]))
    two.push(b, AUTOMATIC_INPUT, b"late")
    assert probe.gets(b"late") == first + b"late"
    one.push(a, DATA, IMAGE_OK)
    second = first + b"late" + IMAGE_OK + kind
    assert probe.gets(second) == second
    two.push(b, DATA, IMAGE_OK)
    two.ok("terminal.get", terminal="probe")
    assert bc.json("get", "probe")["cols"] == size, "an answer took the size"
    probe.ask((one, a), (two, b))
    two.push(b, AUTOMATIC_INPUT, IMAGE_OK[:4])
    two.push(b, CLOSE)
    two.ok("terminal.get", terminal="probe")
    one.push(a, AUTOMATIC_INPUT, IMAGE_OK)
    assert probe.gets(second + IMAGE_OK + kind) == second + IMAGE_OK + kind


def answers_wait_only_for_viewers_that_can_answer(bc):
    probe = Probe(bc, 60000)
    kind = kind_of(probe)
    passive = bc.framed()
    passive.attach("probe", observe=True)
    for n, leaves in enumerate([lambda c, ch: c.push(ch, CLOSE), lambda c, ch: c.close()]):
        viewer = bc.framed()
        channel = viewer.attach("probe")
        probe.ask((viewer, channel))
        assert probe.got() == kind * (n + 1)
        leaves(viewer, channel)
        assert probe.gets(kind * (n + 2)) == kind * (n + 2)


def a_viewer_without_images_delays_little(bc):
    probe = Probe(bc, 100)
    kind = kind_of(probe)
    viewer = bc.framed()
    channel = viewer.attach("probe")
    start = time.monotonic()
    probe.ask((viewer, channel))
    assert probe.gets(kind * 2) == kind * 2
    assert time.monotonic() - start < 2


def a_core_starts_after_a_program_asked_about_an_image(bc):
    asks = "import time; print('\\x1b[c' + %r + '\\x1b]2;asked\\7here', flush=True); time.sleep(600)"
    bc("run", "--bg", "--name", "asks", *program(asks % IMAGE.decode()))
    until(lambda: '"asked"' in bc.saved(), "the record of what it printed")
    bc.crash()
    assert "here" in bc("read", "asks")


SCENARIOS = [
    attach_shows_as_much_history_as_asked,
    observe_needs_no_terminal,
    costly_output_reaches_whoever_looks,
    attach_types_resizes_and_detaches, attach_ends_with_the_core, slow_viewer_delays_nobody,
    queries_are_answered_once, frames_follow_the_protocol, a_viewer_that_keeps_up_is_never_out_of_credit, attached_program_that_ends_shows_its_last_words,
    viewers_answer_about_images, answers_wait_only_for_viewers_that_can_answer, a_viewer_without_images_delays_little,
    a_core_starts_after_a_program_asked_about_an_image
]
