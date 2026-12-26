"""Files for terminals: pieces on slow, stalled and lost lines, and what stays on the disk."""
import contextlib
import os
import re
import signal
import time

from e2e_config import config
from e2e_far import Liar, b64
from e2e_machines import add, becomes, line_of, script
from harness import Bc, alive, until

TRANSFER = "0123456789abcdef"

# About 80 KB in a second. Its process id tells a scenario what to stop.
SLOWLY = """import os, sys, time
open(sys.argv[1], "w").write(str(os.getpid()))
while piece := os.read(0, 4096):
    sys.stdout.buffer.write(piece); sys.stdout.buffer.flush(); time.sleep(0.05)"""


def slow(a, b):
    with open(f"{a.root}/slowly.py", "w") as f:
        f.write(SLOWLY)
    add(a, "box", script(a, "slow.sh", f'python3 {a.root}/slowly.py {a.root}/pid | {b.via()} "$1"'))
    becomes(a, "box", "connected")
    a("run", "--on", "box", "--bg", "--name", "cat", "cat")


def files(b):
    """The folder of the terminal `cat`, the parts in it and the whole files."""
    folder = f"{b.state}/files/t1"
    names = os.listdir(folder) if os.path.isdir(folder) else []
    return folder, [n for n in names if n.startswith(".")], sorted(n for n in names if not n.startswith("."))


@contextlib.contextmanager
def stopped(a):
    with open(f"{a.root}/pid") as f:
        pid = int(f.read())
    os.kill(pid, signal.SIGSTOP)
    try:
        yield
    finally:
        with contextlib.suppress(ProcessLookupError):
            os.kill(pid, signal.SIGCONT)


def puts_share_a_slow_line(a):
    with Bc() as b:
        slow(a, b)
        large, small, other = os.urandom(200_000), os.urandom(9_000), a.client()
        first, second = a.client(), a.client()
        first.send("terminal.put", terminal="box/cat", name="large", data=b64(large))
        until(lambda: files(b)[1], "the large file to begin")
        second.send("terminal.put", terminal="box/cat", name="small", data=b64(small))
        slowest = 0
        while files(b)[2] != ["large", "small"]:
            began = time.monotonic()
            other.ok("terminal.get", terminal="box/cat")
            slowest = max(slowest, time.monotonic() - began)
            assert files(b)[2] != ["large"], "the small file waited for all of the large one"
        assert slowest < 1.5, f"another call waited {slowest:.1f} s"
        for one, data in ((first, large), (second, small)):
            with open(one.read()["result"]["path"], "rb") as f:
                assert f.read() == data
        assert not files(b)[1]


def a_put_without_its_caller_leaves_nothing(a):
    with Bc() as b:
        slow(a, b)
        gone = a.client()
        gone.send("terminal.put", terminal="box/cat", name="gone", data=b64(bytes(400_000)))
        until(lambda: files(b)[1], "it to begin")
        gone.close()
        until(lambda: not files(b)[1], "its part to go")
        a.client().ok("terminal.put", terminal="box/cat", name="next", data=b64(b"next"))
        assert files(b)[1:] == ([], ["next"])


def a_stalled_piece_ends_the_puts_behind_it(a):
    """A piece that comes late frees the line. One that never comes costs the line, and the next line works."""
    with Bc() as b:
        config(a, "config.toml", "machine_timeout = 1\n")
        slow(a, b)
        data = b64(bytes(400_000))

        def stall():
            callers = [a.client(), a.client()]
            for n, one in enumerate(callers):
                one.send("terminal.put", terminal="box/cat", name=f"n{n}", data=data)
            until(lambda: len(files(b)[1]) == 2, "both to begin")
            return callers

        def told(callers):
            for one in callers:
                error = one.read()["error"]
                assert error["data"]["kind"] == "unavailable" and "piece within 1 s" in error["message"], error
            began = time.monotonic()
            assert a.client().refused("terminal.put", terminal="box/cat", name="x", data="eA==") == "unavailable"
            assert time.monotonic() - began < 0.5, "a new put waited behind the late piece"

        line, callers = line_of(b), stall()
        with stopped(a):
            told(callers)
        until(lambda: not files(b)[1], "both parts to go")
        a.client().ok("terminal.put", terminal="box/cat", name="late", data=b64(b"late"))
        assert line_of(b) == line, "an answer that was only late cost the line"
        callers = stall()
        with stopped(a):
            told(callers)
            until(lambda: not any(map(alive, line)), "the line to be given up")
        becomes(a, "box", "connected")
        a.client().ok("terminal.put", terminal="box/cat", name="new", data=b64(b"new"))
        until(lambda: files(b)[1:] == ([], ["late", "new"]), "nothing else to stay")


def a_small_file_goes_in_one_call(a):
    with Bc() as b:
        add(a, "box", script(a, "heard.sh", f'tee {a.root}/sent | {b.via()} "$1"'))
        becomes(a, "box", "connected")
        a("run", "--on", "box", "--bg", "--name", "cat", "cat")

        def calls(size):
            with open(f"{a.root}/sent", "rb") as f:
                f.seek(0, os.SEEK_END)
                data = os.urandom(size)
                with open(a.client().ok("terminal.put", terminal="box/cat", name="x", data=b64(data))["path"], "rb") as there:
                    assert there.read() == data
                return re.findall(rb'"method":"(terminal\.put\w*)"', f.read())

        assert calls(65535) == calls(0) == calls(4098) == [b"terminal.put"]
        steps = calls(65536)
        assert steps[0] == b"terminal.put_begin" and steps[-1] == b"terminal.put_finish", steps
        assert len(steps) > 3 and set(steps[1:-1]) == {b"terminal.put_chunk"}, steps
        assert a.client().refused("terminal.put", terminal="box/cat", name="x", data="?") == "invalid_params"
        assert not files(b)[1]


def a_slow_line_holds_up_other_calls_once(a):
    """The first file shows that the line is slow. From then on the same size goes in pieces, with other calls between."""
    with Bc() as b:
        slow(a, b)
        for name, in_parts in (("first", False), ("second", True)):
            one, parts = a.client(), False
            one.send("terminal.put", terminal="box/cat", name=name, data=b64(bytes(65535)))
            while name not in files(b)[2]:
                parts = parts or bool(files(b)[1])
                time.sleep(0.01)
            assert one.read()["result"]["bytes"] == 65535
            assert parts == in_parts, f"the {name} file: in parts {parts}"


def an_answer_that_never_comes_ends_only_its_put(a):
    """A small file has one answer to lose, and a file in pieces has one for each piece."""
    with Bc() as b:
        config(a, "config.toml", "machine_timeout = 1\n")
        box = Liar(a, b)
        becomes(a, "box", "connected")
        a("run", "--on", "box", "--bg", "--name", "cat", "cat")
        for size, answer, kind in ((14, b'"path":', "lost"), (70_000, b'"result":{"bytes":', "unavailable")):
            box.put("withhold", answer)
            one, began = a.client(), time.monotonic()
            one.send("terminal.put", terminal="box/cat", name="lost", data=b64(bytes(size)))
            until(lambda: os.path.exists(f"{box.d}/withheld"), "the answer to be lost")
            assert a.client().ok("terminal.get", terminal="box/cat")["name"] == "cat"
            error = one.read()["error"]
            assert error["data"]["kind"] == kind and "box" in error["message"], error
            assert 0.9 < time.monotonic() - began < 4, "the put did not end in time"
            os.remove(f"{box.d}/withheld")
            becomes(a, "box", "connected")
            again = until(lambda: a.client().call("terminal.put", terminal="box/cat", name="next", data=b64(b"next")).get("result"), "the next put")
            assert again["bytes"] == 4
        until(lambda: not files(b)[1], "the part to go")


def a_put_waits_for_room(a):
    with Bc() as b:
        a.joins(b, "box")
        patient = bytes(70_000)
        a("run", "--on", "box", "--bg", "--name", "cat", "cat")
        full, one = b.client(), a.client()
        for n in range(16):
            full.ok("terminal.put_begin", transfer=f"{n:016x}", terminal="cat", name="x", bytes=1)
        one.send("terminal.put", terminal="box/cat", name="patient", data=b64(patient))
        time.sleep(0.4)
        assert files(b)[2] == []
        full.ok("terminal.put_abort", transfer=f"{3:016x}")
        assert one.read()["result"]["bytes"] == 70_000 and len(files(b)[1]) == 15
        full.close()
        until(lambda: files(b)[1:] == ([], ["patient"]), "the parts of the other to go")


def parts_stay_private_and_go_away(a):
    a("run", "--bg", "--name", "cat", "cat")
    me = a.client()
    begin = dict(transfer=TRANSFER, terminal="cat", name="x", bytes=4)

    def part():
        folder, parts, _ = files(a)
        assert len(parts) == 1, parts
        return f"{folder}/{parts[0]}"

    me.ok("terminal.put_begin", **begin)
    assert os.stat(part()).st_mode & 0o777 == 0o600
    me.ok("terminal.put_chunk", transfer=TRANSFER, offset=0, data=b64(b"ab"))
    me.ok("terminal.put_abort", transfer=TRANSFER)
    me.ok("terminal.put_begin", **begin)
    assert me.refused("terminal.put_chunk", transfer=TRANSFER, offset=2, data=b64(b"cd")) == "invalid_params", "a piece of the put before it"
    me.ok("terminal.put_chunk", transfer=TRANSFER, offset=0, data=b64(b"good"))
    with open(me.ok("terminal.put_finish", transfer=TRANSFER)["path"]) as f:
        assert f.read() == "good"
    me.ok("terminal.put_begin", **begin)
    victim = f"{a.root}/victim"
    with open(victim, "w") as f:
        f.write("mine")
    link = part()
    os.remove(link)
    os.symlink(victim, link)
    assert me.refused("terminal.put_chunk", transfer=TRANSFER, offset=0, data=b64(b"evil")) == "io"
    assert open(victim).read() == "mine" and files(a)[1:] == ([], ["x"])
    me.ok("terminal.put_begin", **begin)
    a.crash()
    a("server", "start")
    until(lambda: files(a)[1:] == ([], ["x"]), "the next core to remove the part")


SCENARIOS = [
    puts_share_a_slow_line, a_put_without_its_caller_leaves_nothing, a_stalled_piece_ends_the_puts_behind_it,
    a_small_file_goes_in_one_call, a_slow_line_holds_up_other_calls_once, an_answer_that_never_comes_ends_only_its_put,
    a_put_waits_for_room, parts_stay_private_and_go_away,
]
