"""The work that the profile of scripts/build.sh is made from: scripts/profile.py BC. Every core here ends in order, because
a process that is killed leaves no profile, or a cut one."""
import os
import time
from concurrent.futures import ThreadPoolExecutor

import e2e_space
from e2e_viewers import Tty
from harness import Bc

LINES = "seq -f 'line number %g'"
COSTLY = b"a\x1b[65535b\x1b[999L\x1b[999@\x1b[999P\x1b[2J"
SCREEN = "".join(f"\x1b[{row};1H\x1b[3{row % 8};1m row {row} \x1b[0m\x1b[48;5;{row}m caf\u00e9 \u4f60\u597d \x1b[K" for row in range(1, 31)).encode()


def commands(bc):
    bc("run", "--bg", "--name", "cat", "sh", "-c", f"{LINES} 5000; exec cat")
    for i in range(40):
        bc("run", "true")
        bc("exec", "true")
        for words in (["ls"], ["get", "cat"], ["read", "cat", "--lines", "50"], ["read", "cat", "--lines", "2500"], ["server", "status"], ["--help"], ["--version"]):
            bc(*words)
        bc("label", "cat", f"k=v{i}")
        bc("send", "cat", f"word{i}")
        bc("run", "--bg", "--name", f"o{i}", "sh", "-c", "sleep 0.05; echo HERE; exec sleep 60")
        bc("wait", f"o{i}", "--output", "HERE", "--timeout", "10")
        bc("kill", f"o{i}")
        bc("wait", f"o{i}", "--timeout", "10")
        bc("rm", f"o{i}")


def starts(bc):
    for _ in range(25):
        bc("run", "true")
        bc("server", "stop")


def files(bc, *on):
    line = b"    let value = some_text(of_a_program, 12345)\n"
    for size in (0, 50, 40_000):
        path = f"{bc.root}/f{size}"
        for _ in range(15):
            assert bc.bytes("file", "write", *on, path, input=line * size + b"here is the old one\n").returncode == 0
            bc("file", "edit", *on, path, "--old", "the old one", "--new", "the new one")
            assert bc.bytes("file", "read", *on, path).stdout.endswith(b"the new one\n")


def many(bc, *words, count=40):
    with ThreadPoolExecutor(count) as pool:
        list(pool.map(lambda i: bc(*(w.format(i) for w in words)), range(count)))


def floods(bc):
    for _ in range(6):
        many(bc, "run", "seq", "-f", "a line of a run %g", "2000")
    bc("run", "seq", "1000000")
    bc("run", "--bg", "--name", "cat", "cat")
    many(bc, "run", "--bg", "--name", "b{}", "sh", "-c", "while :; do seq 100; sleep 0.05; done")
    for _ in range(15):
        bc("run", "true")
        bc("ls")
        bc("read", "b7", "--lines", "50")
    time.sleep(2)


def drawing(bc):
    """Lines, whole screens of colors and wide letters, and the sequences that cost most, with and without a viewer."""
    for name, data, times in (("screens", SCREEN, 3000), ("costly", COSTLY, 200)):
        with open(f"{bc.root}/{name}", "wb") as f:
            f.write(data * times)
    pour = f"stty -echo; while read x; do cat {bc.root}/screens; {LINES} 300000; cat {bc.root}/costly; echo THE-END; done"
    bc("run", "--bg", "--name", "pour", "sh", "-c", pour)
    for _ in range(3):
        view = Tty(bc, "pour")
        view.type(b"\r")
        view.shows(b"THE-END")
        view.size(90, 25)
        view.type(b"\x1c")
        view.ends(b"detached")
    bc("run", "--bg", "--name", "cat", "cat")
    view = Tty(bc, "cat")
    for i in range(1500):
        view.type(b"abcdefgh"[i % 8 : i % 8 + 1])
        time.sleep(0.002)
    view.type(b"\r")
    view.shows(b"efgh")
    view.type(b"\x1c")
    view.ends(b"detached")


def restarts(bc):
    many(bc, "run", "--bg", "--name", "n{}", "sh", "-c", f"{LINES} 2000; exec sleep 600")
    for _ in range(4):
        for i in range(0, 40, 4):
            bc.reads(f"n{i}", "line number 2000")
        bc("server", "restart")
        bc("ls")


def over_a_line(bc):
    with Bc() as far:
        bc.joins(far, "box")
        bc("run", "--on", "box", "--bg", "--name", "cat", "sh", "-c", f"{LINES} 5000; exec cat")
        for _ in range(20):
            bc("run", "--on", "box", "true")
            bc("exec", "--on", "box", "true")
            bc("read", "box/cat", "--lines", "50")
        files(bc, "--on", "box")


def spaces(_):
    for scenario in e2e_space.SCENARIOS:
        if scenario.__name__ in ("two_cores_work_together", "streams_go_through_a_space", "names_keep_apart"):
            scenario(_)


for work in (commands, starts, files, floods, drawing, restarts, over_a_line, spaces):
    began = time.monotonic()
    with Bc() as core:
        work(core)
    print(f"{work.__name__}: {time.monotonic() - began:.1f} s", flush=True)
