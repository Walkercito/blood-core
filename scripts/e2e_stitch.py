"""Reads the history of full-screen programs, which only the program has: it is scrolled up with the wheel and back."""
import re
import sys
import threading
import time

from e2e_kin import finished
from e2e_machines import becomes
from harness import DATA, Bc, until

# A transcript in the alternate screen above a status row. Its words: "lines=N" of it, "blank=N" rows like a picture with
# "below=N" lines after it, "slow=MS" for each step of the wheel, "clock=MS" between repaints, "state=S" that it reports,
# "header" pinned while it is scrolled up, "bar" for scrolling at the right, "loading" before each frame, "sync"
# around it, "titles" all the time, "deaf" to the wheel, "mouseless", "grows=N" by a line at each Nth step, "still" status row.
PAGER = r"""
import os, re, select, sys, time, tty
words = dict(w.partition("=")[::2] for w in sys.argv[1:])
number = lambda name, other=0: int(words.get(name, other))
text = [f"line {i:03}" for i in range(1, number("lines", 50) + 1)]
at = len(text) - number("below", len(text) // 2)
text[at:at] = [""] * number("blank")
(cols, rows), up, wheels, keys, drawn, waiting = os.get_terminal_size(), 0, 0, "", 0, b""
say = lambda s: os.write(1, s.encode())
def draw():
    global drawn
    drawn, view = time.monotonic(), rows - 1
    top = max(0, len(text) - view - up)
    page = text[top:top + view]
    if "header" in words and up and top: page[0] = "== pinned =="
    if "bar" in words:
        thumb = top * (view - 3) // max(1, len(text) - view)
        page = [row.ljust(cols - 1) + ("┃" if thumb <= i < thumb + 3 else "│") for i, row in enumerate(page)]
    if "loading" in words:
        say("\x1b[H\x1b[2Jloading..."); time.sleep(0.03)
    status = "status" if "still" in words else f"status wheels={wheels} keys={keys}" + (f" {drawn:.2f}" if "clock" in words else "")
    frame = "\x1b[H\x1b[2J" + "\r\n".join(page) + f"\x1b[{rows};1H{status}"
    say(f"\x1b[?2026h{frame}\x1b[?2026l" if "sync" in words else frame)
tty.setraw(0)
say("\x1b[?1049h" + ("" if "mouseless" in words else "\x1b[?1000;1006h"))
say(f"\x1b]7501;state={words.get('state', 'idle')}\x1b\\")
draw()
while True:
    if "titles" in words: say(f"\x1b]2;{time.time()}\x07")
    if "clock" in words and time.monotonic() - drawn > number("clock") / 1000: draw()
    if not select.select([0], [], [], 0.004)[0]: continue
    waiting += os.read(0, 1024)
    while waiting:
        wheel = re.match(rb"\x1b\[<(64|65);\d+;\d+M", waiting)
        if wheel:
            waiting = waiting[wheel.end():]
            wheels += 1
            if "grows" in words and wheels % number("grows") == 0: text.append(f"line {len(text) + 1:03}")
            if "deaf" not in words: up = min(max(0, up + (1 if wheel[1] == b"64" else -1)), max(0, len(text) - rows + 1))
            time.sleep(number("slow") / 1000)
        elif waiting[:1] == b"\x1b" and b"M" not in waiting: break
        else:
            key, waiting = chr(waiting[0]), waiting[1:]
            if key == "q": sys.exit()
            keys += key
        draw()
"""
SIZE = {"rows": 12, "cols": 40}
WHEEL_UP = b"\x1b[<64;5;5M"


def pager(c, *words, size=SIZE, **more):
    name = "p" + re.sub(r"\W", "", "".join(words))
    address = c.ok("terminal.run", argv=[sys.executable, "-c", PAGER, *words], name=name, size=size, **more)["address"]
    until(lambda: "status" in shown(c, address), f"{name} to draw")
    return address


def shown(c, address):
    return c.ok("terminal.read", terminal=address)["text"]


def numbers(text):
    return [int(n) for n in re.findall(r"^line (\d+)", text, re.M)]


def wheels(c, address):
    return int(re.search(r"wheels=(\d+)", shown(c, address))[1])


def back(c, address, last=50):
    until(lambda: numbers(shown(c, address))[-1:] == [last], f"line {last} at the bottom again")


def answer(c, address, lines=200):
    """How the text was read, whether it is complete, why not, and the numbers of its lines."""
    r = c.ok("terminal.read", terminal=address, lines=lines)
    return r["how"], r["complete"], r.get("why"), numbers(r["text"])


class Reading(threading.Thread):
    """A read on a connection of its own, while the scenario does something else."""

    def __init__(self, bc, address):
        super().__init__()
        self.client, self.address, self.got = bc.client(), address, None
        self.start()

    def run(self):
        self.got = answer(self.client, self.address)

    def result(self):
        self.join(20)
        assert self.got, "the read does not end"
        return self.got


def together(bc, *addresses):
    """The answers of all of them, read at the same time."""
    return [r.result() for r in [Reading(bc, address) for address in addresses]]


def upto(n):
    return list(range(1, n + 1))


def a_program_is_scrolled_for_its_history(bc):
    c = bc.client()
    t = pager(c, "lines=50")
    assert 1 not in numbers(shown(c, t))
    assert answer(c, t, 1)[:3] == ("stitched", True, None)
    assert answer(c, t) == ("stitched", True, None, upto(50)), "a short read before it is not enough for a long one"
    back(c, t)
    before = wheels(c, t)
    assert answer(c, t) == ("stitched", True, None, upto(50)) and wheels(c, t) == before, "it was scrolled twice"
    c.ok("terminal.keys", terminal=t, keys=["q"])
    finished(c, t)
    assert answer(c, t)[1] is False, "the history went with the program"


def decorations_are_not_text(bc):
    c = bc.client()
    t = pager(c, "lines=40", "header", "bar", "loading", "sync")
    r = c.ok("terminal.read", terminal=t, lines=200)
    assert (r["how"], r["complete"], numbers(r["text"])) == ("stitched", True, upto(40)), r
    assert r["text"].count("pinned") <= 1 and "loading" not in r["text"], r
    back(c, t, 40)


def blank_rows_are_a_gap(bc):
    c = bc.client()
    t = pager(c, "lines=40", "blank=30")
    near = pager(c, "lines=20", "blank=30", "loading")
    under = pager(c, "lines=20", "blank=30", "below=0", "bar", "still")
    assert together(bc, t, near, under) == [("stitched", False, "gap", upto(n)) for n in (40, 20, 20)]
    back(c, t, 40)
    assert answer(c, t, 5)[:3] == ("stitched", True, None), "nothing is missing below the picture"
    assert "blank rows" in bc("read", t, "--lines", "200").splitlines()[-1]


def slow_programs_are_read_and_put_back(bc):
    c = bc.client()
    slow, slower = pager(c, "lines=16", "slow=60"), pager(c, "lines=14", "slow=200")
    whole, (how, complete, why, got) = together(bc, slow, slower)
    assert whole == ("stitched", True, None, upto(16))
    back(c, slow, 16)
    assert got == upto(14) if complete else why or how == "screen", (how, complete, why, got)
    back(c, slower, 14)


def busy_programs_are_not_scrolled(bc):
    c = bc.client()
    for state in ("blocked", "error", "working"):
        t = pager(c, "lines=50", f"state={state}", "clock=300")
        began = time.monotonic()
        assert answer(c, t)[:3] == ("screen", False, state)
        assert time.monotonic() - began < 1
        assert f"[bc] only its screen: it is {state}" in bc("read", t, "--lines", "30")
        assert wheels(c, t) == 0, "a read sent input"


def a_program_that_does_not_scroll_is_incomplete(bc):
    c = bc.client()
    t = pager(c, "mouseless")
    assert answer(c, t)[:3] == ("screen", False, None) and wheels(c, t) == 0
    deaf, titles = pager(c, "deaf"), pager(c, "titles")
    began = time.monotonic()
    unmoved, (how, complete, why, got) = together(bc, deaf, titles)
    assert unmoved[1:3] == (False, "unmoved")
    assert got == upto(50) if complete else 50 in got, (how, why, got)
    assert time.monotonic() - began < 10
    back(c, titles)
    assert "did not scroll" in bc("read", deaf, "--lines", "200")


def a_program_that_prints_all_the_time_is_read_soon(bc):
    c = bc.client()
    fast, slow = pager(c, "lines=50", "clock=100"), pager(c, "lines=50", "clock=700")
    began = time.monotonic()
    answers = together(bc, fast, slow)
    took = time.monotonic() - began
    assert all(a == ("stitched", True, None, upto(50)) for a in answers), answers
    assert took < 10, took
    back(c, fast)
    back(c, slow)


def a_program_that_grows_is_never_called_complete_with_a_hole(bc):
    c = bc.client()
    t = pager(c, "grows=5")
    how, complete, why, got = answer(c, t)
    assert got == list(range(got[0], got[-1] + 1)) and (got[0] == 1 or not complete), (how, complete, why, got)
    until(lambda: (n := numbers(shown(c, t))) and n[-1] == 50 + wheels(c, t) // 5, "the newest line at the bottom again")


def a_view_that_a_person_scrolled_stays(bc):
    c = bc.client()
    for notches in (6, 1):
        t = pager(c, f"lines={50 + notches}")
        v = bc.framed()
        channel = v.attach(t, 40, 12)
        v.shows(channel, b"line 0%d" % (50 + notches))
        v.push(channel, DATA, WHEEL_UP * notches)
        back(c, t)
        began = time.monotonic()
        assert answer(c, t)[:2] == ("screen", False)
        assert time.monotonic() - began < 4
        back(c, t)
        v.close()


def viewers_see_nothing_and_a_key_wins(bc):
    c = bc.client()
    t = pager(c, "lines=50", "slow=20")
    v = bc.framed()
    channel = v.attach(t, 40, 12)
    v.shows(channel, b"line 050")
    assert answer(c, t) == ("stitched", True, None, upto(50))
    v.push(channel, DATA, b"z")
    seen = v.shows(channel, b"keys=z")
    assert b"line 050" in seen and b"line 001" not in seen, "the viewer saw the scrolling"

    reading = Reading(bc, t)
    until(lambda: numbers(shown(c, t))[-1:] < [49], "it to be scrolled")
    began = time.monotonic()
    v.push(channel, DATA, b"y")
    seen = v.shows(channel, b"keys=zy")
    assert time.monotonic() - began < 2, "the key waited"
    assert b"line 050" in seen, "the key came before the view was back"
    assert reading.result()[:2] == ("screen", False)


def input_and_restarts_wait_for_the_view(bc):
    c = bc.client()
    t = pager(c, "lines=50", "slow=20")
    reading = Reading(bc, t)
    until(lambda: numbers(shown(c, t))[-1:] < [49], "it to be scrolled")
    c.ok("terminal.keys", terminal=t, keys=["k"])
    assert reading.result()[1:] == (True, None, upto(50)), "keys of an agent wait for the read"
    until(lambda: "keys=k" in shown(c, t), "the key")
    c.ok("terminal.keys", terminal=t, keys=["j"])
    until(lambda: "keys=kj" in shown(c, t), "the second key")
    reading = Reading(bc, t)
    until(lambda: numbers(shown(c, t))[-1:] < [49], "it to be scrolled again")
    bc("server", "restart")
    reading.join(20)
    back(bc.client(), t)


def it_works_over_a_line(a):
    with Bc() as b:
        a.joins(b, "box")
        c = a.client()
        t = pager(c, "lines=50", on="box")
        assert answer(c, t) == ("stitched", True, None, upto(50))
        t = pager(c, "deaf", on="box")
        assert answer(c, t)[1:3] == (False, "unmoved")
        becomes(a, "box", "connected")


SCENARIOS = [
    a_program_is_scrolled_for_its_history, decorations_are_not_text, blank_rows_are_a_gap, slow_programs_are_read_and_put_back,
    busy_programs_are_not_scrolled, a_program_that_does_not_scroll_is_incomplete, a_program_that_prints_all_the_time_is_read_soon,
    a_program_that_grows_is_never_called_complete_with_a_hole,
    a_view_that_a_person_scrolled_stays, viewers_see_nothing_and_a_key_wins, input_and_restarts_wait_for_the_view, it_works_over_a_line,
]
