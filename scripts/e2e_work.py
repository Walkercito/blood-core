"""Work without a terminal: exec, files, and files put beside a terminal."""
import base64
import json
import os
import shutil
import signal
import stat
import subprocess
import threading
import time

import harness
from e2e_config import config
from harness import Bc, alive, cpu_s, memory_mb, proc, until

MB = 1 << 20


def b64(data):
    return base64.b64encode(data).decode()


def exec_is_exact(bc):
    done = bc.bytes("exec", "sh", "-c", r"printf 'a\0\377\n\r'; printf 'e\0' >&2; exit 7")
    assert (done.stdout, done.stderr, done.returncode) == (b"a\0\xff\n\r", b"e\0", 7), done
    assert bc.bytes("exec", "kill -TERM $$").returncode == 128 + 15
    assert bc.bytes("exec", "-i", "cat", input=b"\0in\xff" * 300000).stdout == b"\0in\xff" * 300000
    assert bc.bytes("exec", "cat").stdout == b"", "without input it reads nothing"
    assert bc.bytes("exec", "--env", "WHO=me", "echo $WHO; pwd", cwd=bc.root).stdout == f"me\n{bc.root}\n".encode()
    assert bc.bytes("exec", "--cwd", "/", "pwd").stdout == b"/\n"
    assert bc.bytes("exec", "printf", "%s", "a b;$HOME").stdout == b"a b;$HOME", "words are not a line"
    late = bc.bytes("exec", "--timeout", "1", "echo first; sleep 60")
    assert late.returncode == 124 and late.stdout == b"first\n" and b"stopped" in late.stderr, late
    raw = bc.json("exec", "--json", "echo hi")
    assert (raw["code"], raw["stdout"], raw["truncated"], raw["timed_out"]) == (0, b64(b"hi\n"), False, False), raw
    assert bc.bytes("exec", "true", "--json").stdout == b"", "options after the command belong to it"


def exec_refuses(bc):
    c = bc.client()
    assert c.refused("machine.exec") == "invalid_params"
    assert c.refused("machine.exec", argv=["true"], line="true") == "invalid_params"
    assert c.refused("machine.exec", argv=["a\0b"]) == "invalid_params"
    assert c.refused("machine.exec", argv=["true"], env={"A=B": "1"}) == "invalid_params"
    assert c.refused("machine.exec", argv=["true"], cwd="/dev/null") == "spawn_failed"
    assert c.refused("machine.exec", argv=["true"], cwd="/no/such") == "spawn_failed"
    assert c.refused("machine.exec", argv=["true"], input="%%%") == "invalid_params"
    for wrong in (0, -1, 601, 1e300):
        assert c.refused("machine.exec", argv=["true"], timeout=wrong) == "invalid_params", wrong
    assert c.refused("machine.exec", argv=["true"], on="other") == "machine_unknown"
    assert c.refused("terminal.list", on="other") == "machine_unknown"
    assert c.refused("machine.exec", argv=["/no/such/program"]) == "spawn_failed"
    assert c.ok("machine.exec", argv=["true"])["code"] == 0


def a_start_names_the_folder_that_stops_it(a):
    """Every way to start a program, here and on another machine, and a template."""
    closed, file, gone = (f"{a.root}/{name}" for name in ("closed", "file", "gone"))
    os.mkdir(closed, 0)
    open(file, "w").close()
    config(a, "templates/lost.md", f"---\ncommand: true\n---\n")
    with Bc() as b:
        a.joins(b, "box")
        for folder, why in ((gone, "No such file or directory"), (file, "Not a directory"), (closed, "Permission denied")):
            for how in (["run"], ["run", "--bg"], ["exec"], ["run", "--on", "box"], ["exec", "--on", "box"]):
                said = a.json(*how, "--cwd", folder, "true", code=1)["error"]
                assert said["kind"] == "spawn_failed" and f"in the folder {folder}: {why}" in said["message"], (how, said)
                assert said["hint"].startswith("check the folder"), said
            said = a.bytes("stream", "--on", "box", "--cwd", folder, "true")
            assert f"in the folder {folder}: {why}".encode() in said.stderr, said
        said = a.json("run", "--cwd", gone, "lost", code=1)["error"]
        assert f"in the folder {gone}: No such" in said["message"], said
        said = a.json("run", "--cwd", "/", "/no/such", code=1)["error"]
        assert "folder" not in said["message"] and "installed" in said["hint"], said


def exec_leaves_nothing(bc):
    """A program in the group, one with its own session, and one whose parent is gone and which has its own session too."""
    line = "sleep 611 & setsid sleep 612 & (setsid setsid sh -c 'sleep 613; :' &) ; echo $PWD; exec sleep 614"
    def family():
        return sorted(name for pid in bc.processes() if (name := proc(pid, "cmdline").replace("\0", " ").strip()).startswith("sleep 61"))
    everyone = [f"sleep {n}" for n in (611, 612, 613, 614)]
    ends = {
        "crash": lambda caller: bc.crash(),
        "restart": lambda caller: bc("server", "restart"),
        "caller": lambda caller: caller.close(),
        "guard": lambda caller: None,
    }
    for why, end in ends.items():
        caller = bc.client()
        caller.send("machine.exec", argv=["sh", "-c", line], timeout=60 if why != "guard" else 0.7)
        until(lambda: family() == everyone, f"{why}: the programs run")
        end(caller)
        until(lambda: family() == [], f"{why}: they are gone")
    until(lambda: not [pid for pid in bc.processes() if "bc\0guard\0" in proc(pid, "cmdline")], "the guards are gone")
    assert bc("exec", f"setsid sh -c 'echo > {bc.root}/apart; exec sleep 615' & sleep 616 & until [ -e {bc.root}/apart ]; do sleep 0.01; done; echo done") == "done\n"
    assert family() == [], "a program that ended by itself takes along what it put into another session"
    copy = shutil.copy(harness.BC, f"{bc.root}/another-bc")
    for program in (harness.BC, copy):
        assert bc("exec", "--env", "BC_SESSION=other", f"{program} run --bg sleep 617 >/dev/null; echo done") == "done\n"
        time.sleep(1.2)
        assert family() == ["sleep 617"], "a core of another session that a command started goes on"
        bc.env["BC_SESSION"] = "other"
        assert bc("exec", "echo ${BC_RUNTIME-none}") == "none\n"
        assert bc("run", "sh", "-c", "echo ${BC_RUNTIME-none}").strip() == "none"
        bc("server", "restart")
        assert bc("exec", "--env", "BC_RUNTIME=1", "echo ${BC_RUNTIME-none}") == "none\n"
        bc("server", "stop")
        bc.env["BC_SESSION"] = "e2e"
        until(lambda: family() == [], "that core ends")


def who_starts_the_core_does_not_choose_the_signals_of_programs(bc):
    subprocess.run(["env", "--ignore-signal=HUP,INT,CHLD", bc.bin, "ls"], env=bc.env, check=True, capture_output=True, timeout=harness.PATIENCE)
    assert "HUP" in ignored(bc.core()) and "HUP" in ignored(bc.holder()), "the core and the holder go on ignoring it, as nohup wants"
    asks = ["sh", "-c", "grep SigIgn /proc/self/status; exit 3"]
    assert int(bc("exec", *asks, code=3).split()[1], 16) == 0
    bc("run", "--name", "x", "--", *asks[:2], asks[2].replace("exit", "sleep 0.1; exit"), code=None)
    until(lambda: bc.json("get", "x").get("exit_code") == 3, "the exit code of a terminal")
    assert int(bc("read", "x").split()[1], 16) == 0


def ignored(pid):
    mask = int(next(line for line in proc(pid, "status").splitlines() if line.startswith("SigIgn")).split()[1], 16)
    return {one.name.removeprefix("SIG") for one in signal.Signals if mask >> one - 1 & 1}


def what_exec_leaves_has_time_to_close(bc):
    def left(signals, name, then="exit"):
        return f"setsid sh -c 'trap \"echo closed > {bc.root}/{name}; {then}\" {signals}; echo > {bc.root}/{name}-runs; while :; do sleep 0.02; done' & until [ -e {bc.root}/{name}-runs ]; do sleep 0.01; done; echo done"
    def said(name):
        with open(f"{bc.root}/{name}") as f:
            return f.read()
    began = time.monotonic()
    assert bc("exec", left("HUP", "hup")) == "done\n"
    assert os.path.exists(f"{bc.root}/hup"), f"ended before it closed, after {time.monotonic() - began:.3f} s"
    assert said("hup") == "closed\n"
    assert time.monotonic() - began < 0.45, "it waits no longer than what is left needs"
    assert bc("exec", "trap '' HUP; " + left("TERM", "term")) == "done\n" and said("term") == "closed\n"
    began = time.monotonic()
    answer = bc.client().ok("machine.exec", line=left("HUP TERM", "deaf", ":"), timeout=0.8)
    assert 1 <= time.monotonic() - began < 2, "one that stays is ended"
    assert answer["code"] == 0 and not answer["timed_out"], "the program itself was in time"
    caller = bc.client()
    caller.send("machine.exec", line=left("TERM", "gone").replace("setsid", "trap '' HUP; setsid") + "; sleep 60")
    until(lambda: os.path.exists(f"{bc.root}/gone-runs"), "the program runs")
    caller.close()
    until(lambda: os.path.exists(f"{bc.root}/gone") and said("gone") == "closed\n", "it closes when its caller leaves")
    until(lambda: set(bc.processes()) == {bc.core(), bc.holder()}, "all are gone")


def a_killed_guard_takes_its_program_along(bc):
    c = bc.client()
    c.send("machine.exec", argv=["sh", "-c", "sleep 621 & exec sleep 622"])
    def running(start):
        return [pid for pid in bc.processes() if proc(pid, "cmdline").startswith(start)]
    until(lambda: len(running("sleep\0")) == 2, "the programs to run")
    guards = [pid for pid in bc.processes() if "bc\0guard\0" in proc(pid, "cmdline")]
    assert len(guards) == 1, guards
    os.kill(guards[0], signal.SIGKILL)
    said = c.read()["result"]
    assert said["signal"] == 9 and said["code"] is None, said
    until(lambda: not running("sleep\0"), "the programs to end")


def exec_is_bounded(bc):
    c, other = bc.client(), bc.client()
    core = bc.core()
    asked = c.send("machine.exec", argv=["yes"], timeout=1.5)
    slowest = 0
    for _ in range(50):
        began = time.monotonic()
        other.ok("server.status")
        slowest = max(slowest, time.monotonic() - began)
    said = c.read()
    assert said["id"] == asked
    result = said["result"]
    assert result["timed_out"] and result["truncated"] and len(base64.b64decode(result["stdout"])) == 8 * MB
    assert slowest < 1, slowest
    both = c.ok("machine.exec", line="head -c 2000000 /dev/zero >&2; echo out")
    assert both["truncated"] and len(base64.b64decode(both["stderr"])) == MB and base64.b64decode(both["stdout"]) == b"out\n"
    used = cpu_s(core)
    time.sleep(0.5)
    assert cpu_s(core) - used < 0.1 and memory_mb(core) < 120


def exec_ends_with_its_caller(bc):
    c, other = bc.client(), bc.client()
    busy = [other.send("machine.exec", argv=["sleep", "300"]) for _ in range(17)]
    said = other.read()
    assert said["id"] == busy[-1] and said["error"]["data"]["kind"] == "unavailable", said
    other.close()
    until(lambda: "result" in c.call("machine.exec", argv=["true"]), "room for another program")
    c.send("machine.exec", line=f"sleep 300 & echo $! $$ > {bc.root}/pids; wait")
    pids = until(lambda: os.path.exists(f"{bc.root}/pids") and open(f"{bc.root}/pids").read().split(), "both programs")
    c.close()
    until(lambda: not any(alive(int(pid)) for pid in pids), "the programs to end")
    left = bc.client().ok("machine.exec", line="sleep 300 & echo $!")
    until(lambda: not alive(int(base64.b64decode(left["stdout"]))), "what it left behind to end")


def files_are_read_by_line(bc):
    path = f"{bc.root}/lines"
    with open(path, "w", newline="") as f:
        f.write("one\ntwo\r\nthrée")
    c = bc.client()
    assert c.ok("file.read", path=path) == {"text": "one\ntwo\r\nthrée", "first": 1, "last": 3, "lines": 3}
    assert c.ok("file.read", path=path, offset=2, limit=1) == {"text": "two\r\n", "first": 2, "last": 2, "lines": 3}
    assert c.ok("file.read", path=path, limit=0) == {"text": "", "first": 1, "last": 0, "lines": 3}
    assert c.ok("file.read", path="lines", cwd=bc.root, offset=3)["text"] == "thrée"
    assert c.refused("file.read", path=path, offset=4) == "invalid_params"
    assert c.refused("file.read", path=path, offset=0) == "invalid_params"
    assert bc.bytes("file", "read", "lines", cwd=bc.root).stdout == "one\ntwo\r\nthrée".encode()
    part = bc.bytes("file", "read", path, "--offset", "2", "--limit", "1")
    assert (part.stdout, part.stderr) == (b"two\r\n", b"[bc] lines 2-2 of 3\n")
    assert bc.bytes("file", "read", path).stderr == bc.bytes("--json", "file", "read", path, "--limit", "1").stderr == b""
    open(path, "w").close()
    assert c.ok("file.read", path=path) == {"text": "", "first": 1, "last": 0, "lines": 0}
    line = "x" * 1023 + "\n"
    with open(path, "w") as f:
        f.write(line * 9000)
    cut = c.ok("file.read", path=path)
    assert (cut["last"], cut["lines"], len(cut["text"])) == (8192, 9000, 8 * MB)
    with open(path, "w") as f:
        f.write("y" * (8 * MB + 1))
    assert c.refused("file.read", path=path) == "invalid_params", "one line over the limit"


def strange_files_do_no_harm(bc):
    c = bc.client()
    core = bc.core()
    os.mkfifo(f"{bc.root}/fifo")
    with open(f"{bc.root}/huge", "wb") as f:
        f.truncate(1 << 36)
    with open(f"{bc.root}/binary", "wb") as f:
        f.write(b"\xff\xfe")
    os.symlink("loop", f"{bc.root}/loop")
    for strange in ("fifo", "huge", "."):
        for method, more in (("file.read", {}), ("file.edit", {"edits": [{"old": "a", "new": "b"}]})):
            assert c.refused(method, path=strange, cwd=bc.root, **more) == "invalid_params", (method, strange)
    for strange in ("fifo", "."):
        assert c.refused("file.write", path=strange, cwd=bc.root, data="") == "invalid_params", strange
    for device in ("/dev/zero", "/dev/tty", "/dev/null"):
        assert c.refused("file.read", path=device) == "invalid_params", device
        assert c.refused("file.write", path=device, data="") == "invalid_params", device
    assert c.refused("file.read", path=f"{bc.root}/binary") == "not_text"
    assert c.refused("file.edit", path=f"{bc.root}/binary", edits=[{"old": "a", "new": "b"}]) == "not_text"
    assert c.refused("file.read", path=f"{bc.root}/none") == "not_found"
    assert c.refused("file.edit", path=f"{bc.root}/none", edits=[{"old": "a", "new": "b"}]) == "not_found"
    assert c.refused("file.read", path=f"{bc.root}/loop") == "io"
    assert c.refused("file.write", path=f"{bc.root}/loop", data="") == "io"
    assert c.refused("file.read", path="") == "invalid_params"
    assert c.refused("file.read", path="a\0b") == "invalid_params"
    assert c.refused("file.read", path="x", cwd=f"{bc.root}/binary") in ("invalid_params", "not_found")
    assert stat.S_ISFIFO(os.stat(f"{bc.root}/fifo").st_mode) and memory_mb(core) < 60


def files_are_swapped_whole(bc):
    c = bc.client()
    done = c.ok("file.write", path="new/deep/file", cwd=bc.root, data=b64(b"\0one"))
    path = f"{bc.root}/new/deep/file"
    assert done == {"path": path, "bytes": 4} and open(path, "rb").read() == b"\0one"
    os.chmod(path, 0o4757)
    inode = os.stat(path).st_ino
    os.symlink(path, f"{bc.root}/link")
    c.ok("file.write", path=f"{bc.root}/link", data=b64(b"two"))
    after = os.stat(path)
    assert os.path.islink(f"{bc.root}/link") and open(path).read() == "two"
    assert stat.S_IMODE(after.st_mode) == 0o4757 and after.st_ino != inode, oct(after.st_mode)
    os.symlink("absent", f"{bc.root}/dangling")
    c.ok("file.write", path=f"{bc.root}/dangling", data=b64(b"three"))
    assert os.path.islink(f"{bc.root}/dangling") and open(f"{bc.root}/absent").read() == "three"
    assert c.refused("file.write", path=path, data="%") == "invalid_params"
    assert c.refused("file.write", path=path, data=b64(bytes(8 * MB + 1))) == "invalid_params"
    assert c.refused("file.write", path=f"{path}/below", data="") in ("io", "not_found")
    os.mkdir(f"{bc.root}/closed", 0o500)
    if os.getuid():
        assert c.refused("file.write", path=f"{bc.root}/closed/file", data="") == "io"
    assert open(path).read() == "two" and os.listdir(f"{bc.root}/new/deep") == ["file"], "nothing is left behind"
    assert bc.bytes("file", "write", "big", input=b"z" * (8 * MB), cwd=bc.root).returncode == 0
    assert os.path.getsize(f"{bc.root}/big") == 8 * MB
    with open(f"{bc.root}/large", "wb") as f:
        f.write(b"z" * (8 * MB + 1))
    bc("run", "--bg", "--name", "cat", "cat")
    for args in (["file", "write", "--json", "big"], ["exec", "--json", "-i", "cat"], ["put", "--json", "cat", f"{bc.root}/large"]):
        said = bc.bytes(*args, input=b"z" * (8 * MB + 1), cwd=bc.root)
        why = json.loads(said.stderr)["error"]
        assert said.returncode == 6 and why["kind"] == "invalid_params" and "8 MiB" in why["message"] and "rights" not in why["hint"], (args, why)
    seen = set()
    stop = threading.Event()

    def watch():
        while not stop.is_set():
            with open(f"{bc.root}/big", "rb") as f:
                seen.add(bytes(set(f.read())))

    reader = threading.Thread(target=watch)
    reader.start()
    for letter in b"abcdefgh":
        c.ok("file.write", path=f"{bc.root}/big", data=b64(bytes([letter]) * MB))
    stop.set()
    reader.join()
    assert all(len(letters) == 1 for letters in seen), seen


def edits_need_one_match(bc):
    path = f"{bc.root}/text"

    def write(text):
        with open(path, "w") as f:
            f.write(text)

    write("alpha beta beta gamma")
    c = bc.client()

    def edit(*pairs):
        return c.call("file.edit", path=path, edits=[{"old": old, "new": new} for old, new in pairs])

    for kind, pairs in {
        "invalid_params": [[], [("", "x")], [("alpha", "a"), ("", "x")], [("a", "b")] * 129],
        "edit_failed": [[("delta", "x")], [("beta", "x")], [("alpha b", "x"), ("a beta", "y")], [("alpha", "x"), ("delta", "y")]],
    }.items():
        for pair in pairs:
            assert edit(*pair)["error"]["data"]["kind"] == kind, pair
    write("aaa")
    assert "in the file 2 times" in edit(("aa", "b"))["error"]["message"], "matches may overlap"
    write("alpha beta beta gamma")
    assert edit(("gamma", "alpha"), ("alpha", "gamma"))["result"]["bytes"] == 21
    assert open(path).read() == "gamma beta beta alpha"
    bc("file", "edit", "--old", "gamma beta", "--new", "é", "--old", " alpha", "--new", "", path)
    assert open(path).read() == "é beta"
    bc("file", "edit", "--old", "é", path, code=2)
    bc("file", "read", "--old", "é", path, code=2)
    bc("file", code=2)


def one_handle_is_one_transfer(bc):
    """A transfer that was given up has nothing on disk that a late piece could reach, and what is not whole is hidden."""
    c = bc.client()
    one, two = (c.ok("terminal.run", argv=["cat"])["address"] for _ in range(2))
    handle = "ab" * 16

    def begin(terminal, name):
        return c.call("terminal.put_begin", terminal=terminal, name=name, bytes=6, transfer=handle)

    def files():
        return [name for _, _, names in os.walk(f"{bc.state}/files") for name in names]

    c.send("terminal.put_begin", terminal=one, name="old", bytes=6, transfer=handle)
    c.send("terminal.put_begin", terminal=two, name="new", bytes=6, transfer=handle)
    said = [c.read(), c.read()]
    assert "result" in said[0] and said[1]["error"]["data"]["kind"] == "invalid_params", said
    c.ok("terminal.put_chunk", transfer=handle, offset=0, data=b64(b"old"))
    c.ok("terminal.put_abort", transfer=handle)
    assert files() == []
    assert "result" in begin(two, "new")
    assert c.ok("terminal.put_chunk", transfer=handle, offset=0, data=b64(b"new"))["bytes"] == 3
    assert all(name.startswith(".bc-put-") for name in files()), "a file is there only when it is whole"
    c.ok("terminal.put_chunk", transfer=handle, offset=3, data=b64(b"est"))
    path = c.ok("terminal.put_finish", transfer=handle)["path"]
    assert open(path, "rb").read() == b"newest" and files() == ["new"], (path, files())
    assert f"/{two}/" in path, path
    assert "result" in begin(one, "late")
    c.ok("terminal.put_chunk", transfer=handle, offset=0, data=b64(b"abc"))
    assert c.refused("terminal.put_chunk", transfer=handle, offset=0, data=b64(b"abc")) == "invalid_params", "a piece twice"
    assert c.refused("terminal.put_finish", transfer=handle) == "invalid_params" and files() == ["new"], "half a file"


def a_relative_folder_is_the_callers(bc):
    os.mkdir(f"{bc.root}/w")
    os.symlink("a", f"{bc.root}/w/link")
    assert bc.bytes("file", "write", "--cwd", "w", "link", input=b"one\n", cwd=bc.root).returncode == 0
    assert open(f"{bc.root}/w/a").read() == "one\n" and os.path.islink(f"{bc.root}/w/link")
    for args in (["file", "read", "--cwd", "w", "a"], ["exec", "--cwd", "w", "cat", "a"], ["exec", "--cwd", "./w/.", "cat", "a"]):
        assert bc.bytes(*args, cwd=bc.root).stdout == b"one\n", args
    said = bc.bytes("run", "--bg", "--json", "--cwd", "w", "cat", cwd=bc.root).stdout
    assert os.path.realpath(json.loads(said)["cwd"]) == os.path.realpath(f"{bc.root}/w"), said


def put_lands_beside_the_terminal(bc):
    first = bc.json("run", "--bg", "--name", "one", "cat")["address"]
    c = bc.client()
    folder = f"{bc.state}/files/{first}"
    for name, lands in {
        "shot.png": "shot.png", "/x/y/shot.png": "shot-2.png", "c:\\d\\shot.png": "shot-3.png", "../..": "file", "": "file-2",
        ".hidden": "hidden", "-rf": "rf", "a b;$c": "a_b__c", "é": "_",
    }.items():
        done = c.ok("terminal.put", terminal="one", name=name, data=b64(name.encode()))
        assert done == {"path": f"{folder}/{lands}", "bytes": len(name.encode())}, (name, done)
        assert open(done["path"], "rb").read() == name.encode()
    assert stat.S_IMODE(os.stat(folder).st_mode) == 0o700 and stat.S_IMODE(os.stat(f"{folder}/shot.png").st_mode) == 0o600
    os.symlink(f"{bc.root}/elsewhere", f"{folder}/trap")
    assert c.ok("terminal.put", terminal="one", name="trap", data="")["path"].endswith("trap-2")
    assert not os.path.exists(f"{bc.root}/elsewhere")
    with open(f"{bc.root}/note.txt", "w") as f:
        f.write("text")
    assert bc.bytes("put", "one", "note.txt", cwd=bc.root).stdout.decode() == f"{folder}/note.txt\n"
    assert c.refused("terminal.put", terminal="none", name="a", data="") == "not_found"
    assert c.refused("terminal.put", terminal="one", name="a", data="%") == "invalid_params"
    assert c.refused("terminal.put", terminal="one", name="a" * 201, data="") == "invalid_params"
    os.makedirs(f"{bc.state}/files/t999")
    bc.crash()
    bc("ls")
    assert os.listdir(f"{bc.state}/files") == [first], "only folders of known terminals stay"
    bc("kill", "one")
    c = bc.client()
    assert c.refused("terminal.put", terminal=first, name="a", data="") == "finished"
    bc("rm", first)
    until(lambda: not os.path.exists(folder), "the files to go with the terminal")


SCENARIOS = [
    a_start_names_the_folder_that_stops_it,
    one_handle_is_one_transfer, a_relative_folder_is_the_callers,
    exec_is_exact, exec_refuses, exec_leaves_nothing, who_starts_the_core_does_not_choose_the_signals_of_programs, what_exec_leaves_has_time_to_close, a_killed_guard_takes_its_program_along, exec_is_bounded, exec_ends_with_its_caller, files_are_read_by_line, strange_files_do_no_harm,
    files_are_swapped_whole, edits_need_one_match, put_lands_beside_the_terminal,
]
