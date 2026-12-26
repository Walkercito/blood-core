"""What programs learn about the terminal of the person, and what viewers learn about sizes."""
import json
import struct

from e2e_viewers import QUESTION, Tty, program
from harness import CLOSE, DATA, RESIZE, Bc, until

FOCUS, FACTS, AUTOMATIC_INPUT, SIZE_CONTROL = 4, 5, 6, 7
DARK = {"fg": "#c0C0c0", "bg": "#1e1e2e", "cursor": "#ff0000", "cell": [9, 18]}
LOOKS = r"""
import os, tty
tty.setraw(0)
def ask(what, end):
    os.write(1, what); got = b""
    while not got.endswith(end): got += os.read(0, 1)
    os.write(1, repr(got).encode() + b"\r\n")
def look():
    for n in (b"10", b"11", b"12"): ask(b"\x1b]" + n + b";?\x1b\\", b"\\")
    ask(b"\x1b[14t", b"t"); ask(b"\x1b[16t", b"t")
look()
ask(b"\x1b[?2048h", b"t")
while True:
    got = os.read(0, 99)
    if got == b"?": look()
    else: os.write(1, b"<" + repr(got).encode() + b">\r\n")
"""

RAW = r"""
import os, tty
tty.setraw(0)
os.write(1, b"ready")
while True: os.write(1, b"<" + repr(os.read(0, 99)).encode() + b">")
"""


def mark(cols, rows, leads):
    return SIZE_CONTROL, struct.pack("<HHB", cols, rows, leads)


def upto_mark(v, channel):
    """The next mark, and what came before it."""
    seen = b""
    while (frame := v.read(channel))[0] == DATA:
        seen += frame[1]
    return frame, seen


def programs_learn_the_display(bc):
    c = bc.client()
    for bad in ({"fg": "red"}, {"bg": "#12345g"}, {"cell": [0, 9]}, {"cell": [9]}, {"cell": [9, 9000]}):
        assert c.refused("terminal.run", argv=["cat"], display=bad) == "invalid_params", bad
    c.ok("terminal.run", argv=program(LOOKS), name="looks", size={"rows": 30, "cols": 100}, display=DARK)
    has = lambda *texts: until(lambda: all(t in bc("read", "looks", "--lines", "100") for t in texts), texts)
    has("]10;rgb:c0c0/c0c0/c0c0", "]11;rgb:1e1e/1e1e/2e2e", "]12;rgb:ffff/0000/0000", "[4;540;900t", "[6;18;9t")
    assert "[48;" not in bc("read", "looks"), "who tells the size is known when a viewer comes"

    v = bc.framed()
    assert {"size_control", "automatic_input"} <= set(v.hello["features"])
    first = v.attach("looks", 80, 24, size_control=True, display={"bg": "#ffffff", "cell": [10, 20]})
    has("[48;24;80;480;800t")
    v.push(first, FACTS, json.dumps({"cell": [5, 10]}).encode())
    has("[48;24;80;240;400t")
    v.push(first, DATA, b"?")
    has("]11;rgb:ffff/ffff/ffff", "[4;240;400t", "[6;10;5t")
    until(lambda: '"cell":[5,10]' in bc.saved(), "the saved display")
    bc.crash()
    until(lambda: bc.json("get", "looks")["state"] == "live", "the new core")
    bc("keys", "looks", "?")
    until(lambda: bc("read", "looks", "--lines", "200").count("[6;10;5t") == 2, "the same answers after a crash")

    lost = bc.framed()
    channel = lost.attach("looks", 80, 24)
    lost.push(channel, FACTS, b'{"bg":"blue"}')
    try:
        while lost.frame():
            pass
    except (AssertionError, ConnectionError):
        return
    raise AssertionError("a wrong display was taken")


def attach_tells_the_display(bc):
    bc("run", "--bg", "--name", "looks", *program(LOOKS.replace("look()\nask", "os.write(1, b'ready'); os.read(0, 1); look()\nask", 1)))
    bc.reads("looks", "ready")
    a = Tty(bc, "looks", looks=b"\x1b]10;rgb:11/22/33\x07k\x1b]11;rgb:ffff/8080/0000\x1b\\\x1b[6;18;9t")
    a.shows(b"]11;rgb:ffff/8080/0000")
    a.shows(b"[4;540;900t")
    a.shows(b"[48;30;100;540;900t")
    a.looks = b"\x1b]11;rgb:0/0/0\x07"
    a.seen, a.answered = b"", 0
    a.type(b"\x1b[Iabc")
    a.shows(b"<b'abc'>")
    a.shows(QUESTION)
    until(lambda: '"bg":"#000000"' in bc.saved(), "the new theme")
    a.type(b"?")
    a.shows(b"]11;rgb:0000/0000/0000")
    a.shows(b"[6;18;9t")
    a.size(100, 30, 1000, 600)
    a.shows(b"[48;30;100;600;1000t")
    a.type(b"\x1b")
    a.shows(b"<b'\\x1b'>")
    a.type(b"\x1c")
    a.ends(b"detached from t1")


def focus_reaches_who_wants_it(bc):
    wants = RAW.replace('b"ready"', r'b"\x1b[?1004hready"')
    for name, code in (("wants", wants), ("not", RAW)):
        bc("run", "--bg", "--name", name, *program(code))
        bc.reads(name, "ready")
        a = Tty(bc, name)
        a.shows(b"ready")
        a.type(b"\x1b[I")
        a.type(b"x")
        a.shows(b"x'>")
        assert (b"[I" in a.seen.split(b"ready")[-1]) == (name == "wants"), a.seen
        assert b"\x1b[?1004l" not in a.seen, a.seen
        a.type(b"\x1c")
        a.ends(b"detached from")


def sizes_come_in_order(bc, where="looks", cores=None):
    c = (cores or bc).client()
    c.ok("terminal.run", argv=program(RAW), name="looks")
    until(lambda: "ready" in c.ok("terminal.read", terminal="looks")["text"], "the program")
    v = bc.framed()
    looker = v.call("terminal.attach", terminal=where, cols=50, rows=20, observe=True, size_control=True)["result"]
    assert looker["size_control"] and looker["automatic_input"], looker
    looker = looker["channel"]
    assert v.read(looker) == mark(200, 120, 0)
    one = v.attach(where, 100, 30, size_control=True)
    assert v.read(one) == mark(100, 30, 1) and v.read(one)[1].startswith(b"\x18")
    assert upto_mark(v, looker)[0] == mark(100, 30, 0)

    two = v.attach(where, 100, 30, size_control=True, resumed=True)
    assert v.read(two) == mark(100, 30, 0)
    v.push(two, AUTOMATIC_INPUT, b"auto")
    v.shows(one, b"<b'auto'>")
    v.push(two, FOCUS, b"\x01")
    assert upto_mark(v, two)[0] == mark(100, 30, 1) and upto_mark(v, one)[0] == mark(100, 30, 0)
    v.push(one, RESIZE, struct.pack("<HH", 90, 25))
    assert upto_mark(v, two)[0] == mark(90, 25, 0)
    assert upto_mark(v, one)[0] == mark(90, 25, 1)
    v.push(two, FOCUS, b"\x00")
    v.push(two, DATA, b"typed")
    assert upto_mark(v, one)[0] == mark(100, 30, 0) and upto_mark(v, two)[0] == mark(100, 30, 1)


def size(c, terminal):
    now = c.ok("terminal.get", terminal=terminal)
    return now["cols"], now["rows"]


def quiet(v, *channels):
    """Nothing came for these viewers: the second answer would come after it."""
    v.call("terminal.list")
    v.call("terminal.list")
    assert not [one for one in channels if v.streams.get(one)], v.streams


def a_resize_repaints_nobody(bc):
    c = bc.client()
    c.ok("terminal.run", argv=["sh", "-c", "stty -echo; printf ready; exec sleep 100"], name="still")
    until(lambda: "ready" in c.ok("terminal.read", terminal="still")["text"], "the program")
    v = bc.framed()
    plain = v.attach("still", 40, 10, observe=True)
    v.shows(plain, b"ready")
    one = v.attach("still", 100, 30, size_control=True, resumed=True)
    assert v.read(one) == mark(100, 30, 1), "nobody chose a size before"
    v.shows(one, b"ready")
    two = v.attach("still", 45, 15, size_control=True, resumed=True)
    assert v.read(two) == mark(100, 30, 0)
    v.shows(two, b"ready")
    v.push(two, FACTS, b'{"size":{"cols":90,"rows":20}}')
    quiet(v, plain, one, two)
    assert size(c, "still") == (100, 30), "only the leader sets the size"
    v.push(one, FACTS, b'{"size":{"cols":90,"rows":20}}')
    assert v.read(one) == mark(90, 20, 1) and v.read(two) == mark(90, 20, 0)
    v.push(two, FOCUS, b"\x01")
    assert v.read(two) == mark(90, 20, 1) and v.read(one) == mark(90, 20, 0)
    v.push(one, FACTS, b'{"size":{"cols":105,"rows":28}}')
    v.push(one, FACTS, b'{"size":{"cols":0,"rows":0}}')
    v.push(two, RESIZE, bytes(4))
    quiet(v, plain, one, two)
    v.push(one, DATA, b"x")
    assert v.read(one) == mark(105, 28, 1) and v.read(two) == mark(105, 28, 0)
    quiet(v, plain, one, two)
    assert size(c, "still") == (105, 28)


def a_chosen_size_stays(bc):
    c = bc.client()
    ready = ["sh", "-c", "printf ready; exec sleep 100"]
    c.ok("terminal.run", argv=ready, name="given", size={"cols": 200, "rows": 120})
    for name in ("claimed", "free", "empty"):
        c.ok("terminal.run", argv=ready, name=name)
    v = bc.framed()
    first = v.attach("claimed", 200, 120, size_control=True)
    assert v.read(first) == mark(200, 120, 1)
    for passive in (True, False):
        nothing = v.attach("empty", 0, 0, size_control=True, resumed=passive)
        assert v.read(nothing) == mark(200, 120, int(not passive)), "a viewer without a size changes none"
        v.push(nothing, CLOSE)
    bc("server", "restart")
    v = bc.framed()
    for name, leads in (("given", 0), ("claimed", 0), ("free", 1), ("empty", 1)):
        one = v.attach(name, 140, 45, size_control=True, resumed=True)
        assert v.read(one) == (mark(140, 45, 1) if leads else mark(200, 120, 0)), name


def told(bc, name, count):
    """What the program got in its input, when it is this many reports."""
    until(lambda: bc("read", name, "--lines", "200").count("<b'") >= count, "%d reports" % count)
    return "".join(part.split("'>")[0] for part in bc("read", name, "--lines", "200").replace("\n", "").split("<b'")[1:])


def programs_hear_of_their_size_once(bc):
    c = bc.client()
    c.ok("terminal.run", argv=program(RAW.replace('b"ready"', r'b"\x1b[?2048hready"')), name="sized")
    until(lambda: "ready" in c.ok("terminal.read", terminal="sized")["text"], "the program")
    v = bc.framed()
    one = v.attach("sized", 80, 24, size_control=True, display={"cell": [9, 18]})
    want = r"\x1b[48;24;80;432;720t"
    assert told(bc, "sized", 1) == want
    two = v.attach("sized", 80, 24, size_control=True, display={"cell": [7, 14]})
    want += r"\x1b[48;24;80;336;560t"
    assert told(bc, "sized", 2) == want
    v.push(two, AUTOMATIC_INPUT, b"\x1b[48;1;1;1;1t")
    v.push(two, RESIZE, struct.pack("<HH", 90, 20))
    want += r"\x1b[48;20;90;280;630t"
    assert told(bc, "sized", 3) == want
    v.push(two, FACTS, b'{"cell":[8,16]}')
    want += r"\x1b[48;20;90;320;720t"
    assert told(bc, "sized", 4) == want
    v.push(one, CLOSE)
    v.push(two, CLOSE)
    old = v.attach("sized", 100, 30)
    v.push(old, RESIZE, struct.pack("<HH", 90, 20))
    v.push(old, AUTOMATIC_INPUT, b"\x1b[48;20;90;1;2t")
    want += r"\x1b[48;20;90;1;2t"
    assert told(bc, "sized", 5) == want, "the terminal of an old viewer tells it"


def programs_hear_of_new_colors(bc):
    c = bc.client()
    c.ok("terminal.run", argv=program(RAW.replace('b"ready"', r'b"\x1b[?2031hready"')), name="colors")
    until(lambda: "ready" in c.ok("terminal.read", terminal="colors")["text"], "the program")
    v = bc.framed()
    one = v.attach("colors", 100, 30, display={"fg": "#eeeeee", "bg": "#000000"})
    dark, light = r"\x1b[?997;1n", r"\x1b[?997;2n"
    assert told(bc, "colors", 1) == dark
    v.push(one, FACTS, b'{"fg":"#010203","bg":"#ffffff"}')
    assert told(bc, "colors", 2) == dark + light
    v.push(one, FACTS, b'{"bg":"#ffffff"}')
    v.push(one, FACTS, b"{}")
    v.push(one, FACTS, b'{"bg":"#000000"}')
    assert told(bc, "colors", 3) == dark + light + dark
    v.attach("colors", 100, 30, display={"fg": "#abcdef"})
    assert told(bc, "colors", 4) == dark + light + dark * 2
    v.push(one, FOCUS, b"\x01")
    assert told(bc, "colors", 5) == dark + light + dark * 3, "each viewer brings its own colors only"


def late_and_cut_keys_are_understood(bc):
    c = bc.client()
    c.ok("terminal.run", argv=program(RAW), name="raw")
    bc.reads("raw", "ready")
    one = Tty(bc, "raw")
    one.shows(b"ready")
    one.type(b"\x1b]11;rgb:1111/22")
    one.type(b"22/3333\x1b\\\x1b[?62;22cabc")
    one.shows(b"<b'abc'>")
    assert "rgb" not in bc("read", "raw"), bc("read", "raw")
    one.type(b"\x1b[92;")
    one.type(b"5u")
    one.ends(b"detached from t1")


def sizes_come_in_order_over_a_line(a):
    with Bc() as b:
        a.joins(b, "box")
        sizes_come_in_order(a, "box/looks", b)


def a_viewer_without_a_size_looks_over_a_line(a):
    with Bc() as b:
        a.joins(b, "box")
        b("run", "--bg", "--name", "looks", "cat")
        c, v = b.client(), a.framed()
        grid = size(c, "looks")
        got = v.ok("terminal.attach", terminal="box/looks", cols=0, rows=0)
        assert (got["terminal"]["address"], got["terminal"]["name"]) == ("box/t1", "looks"), got
        v.push(got["channel"], RESIZE, struct.pack("<HH", 0, 0))
        v.push(got["channel"], DATA, b"still here\n")
        v.shows(got["channel"], b"still here\r\nstill here")
        assert size(c, "looks") == grid
        v.push(got["channel"], RESIZE, struct.pack("<HH", 70, 20))
        until(lambda: size(c, "looks") != grid, "the size of the viewer")


SCENARIOS = [programs_learn_the_display, attach_tells_the_display, focus_reaches_who_wants_it, sizes_come_in_order, sizes_come_in_order_over_a_line, a_viewer_without_a_size_looks_over_a_line, a_resize_repaints_nobody, a_chosen_size_stays, programs_hear_of_their_size_once, programs_hear_of_new_colors, late_and_cut_keys_are_understood]
