"""The process that writes the records: what a disk that hangs may delay, and what it may not."""
import base64
import contextlib
import fcntl
import json
import os
import resource
import signal
import struct
import subprocess
import time

from e2e_config import config, log
from e2e_runs import steps
from harness import alive, BC, memory_mb, proc, until

SAVE_GAP_S = 0.5


def writers(bc):
    """It has no environment that tells its session: its state folder does."""
    found = []
    for pid in filter(str.isdigit, os.listdir("/proc")):
        if proc(pid, "cmdline") != "bc\0write\0":
            continue
        with contextlib.suppress(OSError):
            if any(os.readlink(f"/proc/{pid}/fd/{fd}").startswith(bc.state) for fd in os.listdir(f"/proc/{pid}/fd")):
                found.append(int(pid))
    return found


@contextlib.contextmanager
def hangs(bc):
    """The disk takes nothing until the end of the block."""
    [pid] = writers(bc)
    os.kill(pid, signal.SIGSTOP)
    try:
        yield pid
    finally:
        with contextlib.suppress(ProcessLookupError):
            os.kill(pid, signal.SIGCONT)


def the_writer_comes_with_the_first_save(bc):
    c = bc.client()
    c.ok("terminal.list")
    assert writers(bc) == [], "nothing was to be saved yet"
    c.ok("terminal.run", argv=["cat"], name="one")
    [first] = writers(bc)
    assert proc(first, "environ") == "", proc(first, "environ")
    held = {fd: os.readlink(f"/proc/{first}/fd/{fd}") for fd in os.listdir(f"/proc/{first}/fd")}
    assert held.pop("0").startswith("socket:"), held
    assert held.pop("1") == held.pop("2") == f"{bc.state}/core.log", held
    locks = sorted(v for v in held.values() if not v.startswith("anon_inode:"))
    assert locks == sorted([f"{bc.run}/core.lock", f"{bc.state}/owner.lock"]), held
    os.kill(first, signal.SIGKILL)
    until(lambda: not alive(first), "the writer to go")
    c.ok("terminal.label", terminal="one", labels={"a": "b"})
    assert '"a":"b"' in bc.saved()
    [second] = writers(bc)
    assert second != first
    os.kill(second, signal.SIGSTOP)
    asked = c.send("terminal.label", terminal="one", labels={"a": "c"})
    time.sleep(0.1)
    os.kill(second, signal.SIGKILL)
    said = c.read()
    assert said["id"] == asked and "the process that writes ended" in said["error"]["message"], said
    until(lambda: '"a":"c"' in bc.saved(), "the next writer to do it")


def a_hanging_disk_stops_only_the_records(bc):
    c, other = bc.client(), bc.client()
    c.ok("terminal.run", argv=["cat"], name="one")
    before = len(bc.processes())
    with hangs(bc) as writer:
        c.send("terminal.label", terminal="one", labels={"a": "b"})
        c.send("terminal.run", argv=["sleep", "77"], name="two")
        began = time.monotonic()
        other.ok("terminal.send", terminal="one", text="typed")
        bc.reads("one", "typed")
        assert time.monotonic() - began < 2, "the loop waited for the disk"
        for _ in range(2):
            error = c.read()["error"]
            assert error["data"]["kind"] == "unavailable" and "the disk takes too long" in error["message"], error
        assert 9 < time.monotonic() - began < 12
        assert writers(bc) == [writer], "a second one writes beside the first"
        assert len(bc.processes()) == before, "a program without a record"
    until(lambda: '"a":"b"' in bc.saved(), "the label to be saved")
    c.ok("terminal.label", terminal="one", labels={"a": "c"})
    assert '"a":"c"' in bc.saved() and writers(bc) == [writer]


def a_first_message_has_no_end_before_its_program_starts(bc):
    bc.env["BC_READY_MS"] = "300"
    steps(bc, "mute", "exec cat")
    bc.client().ok("terminal.run", argv=["cat"], name="one")
    with hangs(bc):
        asks = subprocess.Popen([BC, "run", "--bg", "--json", "mute", "task"], env=bc.env, stdout=subprocess.PIPE, text=True)
        time.sleep(1)
        assert asks.poll() is None
    first = json.loads(asks.communicate(timeout=5)[0])["first_message"]
    assert not first["sent"] and "never reported" in first["reason"], first


def a_title_during_a_save_waits_for_the_next(bc):
    """Titles are saved at most this often. One that comes while another is on its way to the disk has to wait too."""
    c = bc.client()
    c.ok("terminal.run", argv=["sh", "-c", r"while read x; do printf '\033]2;%s\033\\' $x; done"], name="one")

    def told(title):
        c.ok("terminal.send", terminal="one", text=title)
        until(lambda: c.ok("terminal.get", terminal="one")["title"] == title, "the title")

    told("first")
    until(lambda: '"title":"first"' in bc.saved(), "the first title to be saved")
    time.sleep(3 * SAVE_GAP_S)
    with hangs(bc):
        began = time.time()
        told("second")
        told("third")
    until(lambda: '"title":"third"' in bc.saved(), "the last title to be saved")
    took = os.stat(f"{bc.state}/state.json").st_mtime - began
    assert took > 0.9 * SAVE_GAP_S, took


def the_last_save_outlives_its_writer(bc):
    """A logout, or the stop of a unit, signals all processes in any order. What is not saved is in the log."""
    config(bc, "config.toml", "restore_screen = true")
    bc("run", "--keep", "--bg", "--name", "one", "sh", "-c", "while read x; do echo got-$x; done")
    kill, term = signal.SIGKILL, signal.SIGTERM
    for word, plan in {
        "first": [("writer", term), ("core", term)],
        "second": [("core", term), ("writer", term)],
        "third": [("writer", kill), ("core", term)],
    }.items():
        bc("send", "one", word)
        bc.reads("one", f"got-{word}")
        c = bc.client()
        c.ok("terminal.label", terminal="one", labels={"a": word})
        who = {"core": bc.core(), "writer": writers(bc)[0]}
        bc("send", "one", f"{word}-last")
        bc.reads("one", f"got-{word}-last")
        for name, sig in plan:
            os.kill(who[name], sig)
        until(lambda: not alive(who["core"]) and not writers(bc), "both to end")
        files = [os.path.join(at, name) for at, _, names in os.walk(bc.state) for name in names if name != "core.log"]
        assert any(f"got-{word}-last" in open(file, errors="replace").read() for file in files), (word, log(bc))
        assert "save" not in log(bc), log(bc)
    bc("get", "one")
    [writer] = writers(bc) or [0]
    core = bc.core()
    if writer:
        os.kill(writer, kill)
    resource.prlimit(core, resource.RLIMIT_NOFILE, (3, 3))
    os.kill(core, term)
    until(lambda: not alive(core), "the core to end")
    assert "bc: cannot save the records: " in log(bc), log(bc)


def a_killed_core_leaves_a_write_that_ends(bc):
    """The next core reads nothing before it is done, and says what it waits for."""
    c = bc.client()
    c.ok("terminal.run", argv=["cat"], name="one")
    core = bc.core()
    with hangs(bc) as writer:
        c.send("terminal.label", terminal="one", labels={"a": "b"})
        time.sleep(0.2)
        os.kill(core, signal.SIGKILL)
        until(lambda: not alive(core), "the core to die")
        asks = subprocess.Popen([BC, "get", "one", "--json"], env=bc.env, stdout=subprocess.PIPE, text=True)
        until(lambda: "another core still has the records" in log(bc), "the reason")
        assert asks.poll() is None and '"a":"b"' not in bc.saved()
    out, _ = asks.communicate(timeout=10)
    assert json.loads(out)["labels"] == {"a": "b"}, out
    until(lambda: not alive(writer), "the old writer to go")


def a_machine_is_dialed_when_it_is_saved(bc):
    """The one who adds it waits for the disk. A dial that fails meanwhile would start again before the answer."""
    bc("run", "--bg", "cat")
    calls = f"{bc.root}/calls"
    c = bc.client()
    with hangs(bc):
        asked = c.send("machine.add", via=f"echo call >> {calls}; exit 255 #", name="off")
        time.sleep(0.4)
        assert not os.path.exists(calls), "a dial before the record"
    assert c.read()["id"] == asked
    assert c.ok("machine.connect", machine="off", dial=False)["state"] == "unreachable"
    with open(calls) as f:
        assert f.read() == "call\n"


def a_restart_waits_for_the_disk(bc):
    c = bc.client()
    c.ok("terminal.run", argv=["cat"], name="one")
    core = bc.core()
    with hangs(bc) as writer:
        c.send("terminal.label", terminal="one", labels={"a": "b"})
        time.sleep(0.2)
        asks = subprocess.Popen([BC, "server", "restart"], env=bc.env, stdout=subprocess.DEVNULL)
        time.sleep(1.5)
        assert alive(core), "it left before its last write"
    assert asks.wait(timeout=10) == 0
    assert bc.json("get", "one")["labels"] == {"a": "b"} and bc.core() != core
    assert not alive(writer) and len(writers(bc)) <= 1


def a_stop_does_not_wait_for_the_disk_for_ever(bc):
    c = bc.client()
    c.ok("terminal.run", argv=["sleep", "78"], name="one")
    with hangs(bc) as writer:
        began = time.monotonic()
        bc("server", "stop")
        assert time.monotonic() - began < 12
        until(lambda: not bc.processes(), "the programs to end")
    until(lambda: not alive(writer), "the writer to end")
    assert bc.json("get", "one")["reason"] == "server_stop"


def a_stop_of_a_core_without_news_writes_nothing(bc):
    path = f"{bc.state}/state.json"
    bc("server", "start")
    bc("server", "stop")
    assert not os.path.exists(path)
    bc("run", "--name", "old", "--", "echo", "words")
    bc("server", "stop")
    before = os.stat(path).st_ino
    bc("server", "start")
    bc("server", "stop")
    assert os.stat(path).st_ino == before
    assert "words" in bc("read", "old")
    bc("run", "--keep", "--bg", "--name", "one", "sleep", "78")
    bc("server", "stop")
    assert '"one"' in bc.saved()


def a_log_that_takes_nothing_stops_no_core(bc):
    os.makedirs(bc.state)
    os.symlink("/dev/full", f"{bc.state}/core.log")
    bc("run", "--bg", "--name", "one", "cat")
    os.chmod(bc.state, 0o500)
    try:
        assert "cannot save" in bc("label", "one", "a=b", code=5)
    finally:
        os.chmod(bc.state, 0o700)
    until(lambda: '"a":"b"' in bc.saved(), "the label to be saved")


def a_cut_record_is_set_aside(bc):
    path = f"{bc.state}/state.json"
    for turn, text in enumerate(("", '{"next":7,"termin')):
        bc("server", "start")
        bc("server", "stop")
        with open(path, "w") as f:
            f.write(text)
        bc("run", "--bg", "--name", "one", "cat")
        with open(f"{path}.bad{'' if turn == 0 else 2}") as f:
            assert f.read() == text
        assert '"one"' in bc.saved()


@contextlib.contextmanager
def no_file_changes(bc):
    """Every write and edit of a file hangs until the end of the block, as on a network disk that is gone."""
    with open(f"{bc.run}/core.lock", "r+b") as f:
        everything = struct.pack("hhqqi4x", fcntl.F_WRLCK, os.SEEK_SET, 0, 0, 0)
        fcntl.fcntl(f, fcntl.F_OFD_SETLK, everything)
        yield


def clerks():
    return [int(p) for p in filter(str.isdigit, os.listdir("/proc")) if proc(p, "cmdline").startswith("bc\0files\0")]


def own_clerks(bc):
    return [p for p in clerks() if path_of(p, bc)]


def one_process_does_the_files(bc):
    a, b = bc.client(), bc.client()
    path, large = f"{bc.root}/a", f"{bc.root}/large"
    with open(large, "w") as f:
        f.write("one" + "x" * 8_000_000)
    a.ok("file.write", path=path, data=base64.b64encode(b"one\ntwo").decode())
    first = own_clerks(bc)
    assert len(first) == 1, first
    assert b.ok("file.read", path=path)["text"] == "one\ntwo"
    assert b.refused("file.read", path=f"{bc.root}/none") == "not_found"
    b.ok("file.edit", path=path, edits=[{"old": "one", "new": "1"}])
    b.sock.sendall(json.dumps({"id": "a b", "method": "file.read", "params": {"path": path}}, indent=0).replace("\n", "").encode() + b"\n")
    answer = b.read()
    assert (answer["id"], answer["result"]["text"]) == ("a b", "1\ntwo"), answer
    assert own_clerks(bc) == first
    small = memory_mb(first[0])
    a.ok("file.edit", path=large, edits=[{"old": "one", "new": "1"}])
    assert len(a.ok("file.read", path=large)["text"]) == 8_000_001
    assert own_clerks(bc) == first
    until(lambda: memory_mb(first[0]) < small + 2, "the memory of a large file to go back")
    os.kill(first[0], signal.SIGKILL)
    until(lambda: not own_clerks(bc), "the killed one to be gone")
    assert a.ok("file.read", path=path)["text"] == "1\ntwo"


def one_that_waits_for_work_holds_nothing(bc):
    c = bc.client()
    folder = f"{bc.root}/folder"
    os.mkdir(folder)
    data = base64.b64encode(b"text").decode()
    c.ok("file.write", path="a", cwd=folder, data=data)
    c.ok("file.edit", path="a", cwd=folder, edits=[{"old": "text", "new": "more"}])
    assert c.ok("file.read", path="a", cwd=folder)["text"] == "more"
    assert c.refused("file.read", path=folder) and c.refused("file.edit", path=f"{folder}/a", edits=[{"old": "none", "new": ""}])
    [pid] = own_clerks(bc)
    held = [os.readlink(f"/proc/{pid}/fd/{n}") for n in os.listdir(f"/proc/{pid}/fd")]
    assert os.readlink(f"/proc/{pid}/cwd") == "/", held
    assert not [one for one in held if one.startswith("/") and not one.endswith("/core.log")], held


def one_that_waits_for_work_holds_no_stop_up(bc):
    """A restart that waits for something gives up after 1 s."""
    for how in ("restart", "restart", "crash", "stop"):
        bc.client().ok("file.read", path=os.path.abspath(__file__), limit=1)
        [pid] = own_clerks(bc)
        began = time.monotonic()
        if how == "crash":
            bc.crash()
        else:
            bc("server", how)
        assert time.monotonic() - began < 0.9, how
        until(lambda: not alive(pid), "the one without work to end")


def a_slow_file_does_not_hold_the_next_up(bc):
    """The one process that waits for work gets the slow file, and the next request does not wait behind it."""
    c, other = bc.client(), bc.client()
    path, pipe = f"{bc.root}/a", f"{bc.root}/pipe"
    with open(path, "w") as f:
        f.write("old")
    os.mkfifo(pipe)
    c.ok("file.read", path=path)
    c.send("file.read", path=pipe)
    began = time.monotonic()
    assert other.ok("file.read", path=path)["text"] == "old" and time.monotonic() - began < 2
    assert "error" in c.read() and time.monotonic() - began < 2
    with no_file_changes(bc):
        [idle] = own_clerks(bc)
        c.send("file.write", path=path, data="")
        for _ in range(3):
            assert other.ok("file.read", path=path)["text"] == "old"
        assert idle in own_clerks(bc) and len(own_clerks(bc)) == 2, own_clerks(bc)
        assert time.monotonic() - began < 4
    assert "result" in c.read()
    assert other.ok("file.read", path=path)["text"] == ""
    until(lambda: len(own_clerks(bc)) == 1, "one of the two to end")


def a_hanging_file_stops_nothing_else(bc):
    c, other = bc.client(), bc.client()
    c.sock.settimeout(40)
    c.ok("terminal.run", argv=["cat"], name="one")
    path = f"{bc.root}/a"
    with open(path, "w") as f:
        f.write("old")
    new = base64.b64encode(b"new").decode()
    with no_file_changes(bc):
        began = time.monotonic()
        asked = [c.send("file.write", path=path, data=new) for _ in range(15)]
        asked.append(c.send("file.edit", path=path, edits=[{"old": "old", "new": "new"}]))
        c.send("file.read", path=path)
        assert c.read()["error"]["data"]["kind"] == "busy", "one client may not take them all"
        busy = own_clerks(bc)
        assert other.ok("file.read", path=path)["text"] == "old"
        idle = set(own_clerks(bc)) - set(busy)
        assert len(idle) == 1, (idle, busy)
        other.ok("terminal.label", terminal="one", labels={"a": "b"})
        assert '"a":"b"' in bc.saved() and time.monotonic() - began < 3
        for _ in asked:
            error = c.read()["error"]
            assert error["data"]["kind"] == "unavailable" and "may already have changed" in error["message"], error
        assert 29 < time.monotonic() - began < 33
        until(lambda: not set(own_clerks(bc)) & set(busy), "those that hang to end")
        time.sleep(1)
        assert set(own_clerks(bc)) == idle, "the one without work stays"
    assert c.ok("file.read", path=path)["text"] == "old", "a write after its answer"
    c.ok("file.write", path=path, data=new)
    assert c.ok("file.read", path=path)["text"] == "new"


def edits_at_once_are_all_kept(bc):
    os.symlink(f"{bc.root}/a", f"{bc.root}/link")
    words = [f"<{n}>" for n in range(12)]
    with open(f"{bc.root}/a", "w") as f:
        f.write(" ".join(words))
    clients = [bc.client() for _ in words]
    for n, c in enumerate(clients):
        c.send("file.edit", path=f"{bc.root}/{'link' if n % 2 else 'a'}", edits=[{"old": words[n], "new": f"[{n}]"}])
    for c in clients:
        assert "result" in c.read()
    with open(f"{bc.root}/a") as f:
        assert f.read() == " ".join(f"[{n}]" for n in range(12))
    assert os.path.islink(f"{bc.root}/link")


def a_restart_leaves_no_file_to_change(bc):
    c = bc.client()
    c.ok("terminal.list")
    path = f"{bc.root}/a"
    with no_file_changes(bc):
        c.send("file.write", path=path, data="")
        until(lambda: own_clerks(bc), "the process that writes")
        began = time.monotonic()
        bc("server", "restart")
        assert time.monotonic() - began < 5
        until(lambda: not own_clerks(bc), "it to end")
    assert not os.path.exists(path)


def clients_that_left_do_not_take_all_files(bc):
    other = bc.client()
    path = f"{bc.root}/a"
    with open(path, "w") as f:
        f.write("old")
    with no_file_changes(bc):
        for _ in range(3):
            c = bc.client()
            for _ in range(16):
                c.send("file.write", path=path, data="")
            until(lambda: len(own_clerks(bc)) >= 16, "the first ones to wait")
            c.sock.close()
            time.sleep(0.2)
        assert other.ok("file.read", path=path)["text"] == "old"
        assert len(own_clerks(bc)) < 24, own_clerks(bc)


def begins_a_long_write(bc, c, folder):
    """Stops the process that writes in the middle of it, and says which one it is."""
    long = base64.b64encode(b"x" * 5_000_000).decode()
    for _ in range(20):
        c.ok("file.write", path=f"{folder}/a", data="")
        [pid] = own_clerks(bc)
        c.send("file.write", path=f"{folder}/a", data=long)
        while len(os.listdir(folder)) == 1 and not os.path.getsize(f"{folder}/a"):
            pass
        os.kill(pid, signal.SIGSTOP)
        time.sleep(0.01)
        if len(os.listdir(folder)) > 1:
            return pid
        os.kill(pid, signal.SIGCONT)
        assert "result" in c.read()
    raise AssertionError("no write was slow enough")


def a_killed_process_costs_the_files_nothing(bc):
    c = bc.client()
    folder = f"{bc.root}/folder"
    os.mkdir(folder)
    c.ok("file.write", path=f"{folder}/a", data="")
    for _ in range(5):
        [pid] = own_clerks(bc)
        os.kill(pid, signal.SIGTERM)
        time.sleep(0.02)
        assert alive(pid), "only its core ends it"
        os.kill(pid, signal.SIGKILL)
        assert c.ok("file.read", path=f"{folder}/a")["text"] == ""
        until(lambda: not alive(pid), "the killed one to go")
    pid = begins_a_long_write(bc, c, folder)
    os.kill(pid, signal.SIGKILL)
    error = c.read()["error"]
    assert error["data"]["kind"] == "unavailable" and "may already have changed" in error["message"], error
    until(lambda: os.listdir(folder) == ["a"], "what it left to be removed")
    assert os.path.getsize(f"{folder}/a") == 0


def a_write_that_began_outlives_its_core(bc):
    c = bc.client()
    folder = f"{bc.root}/folder"
    os.mkdir(folder)
    pid = begins_a_long_write(bc, c, folder)
    bc("server", "restart")
    os.kill(pid, signal.SIGCONT)
    until(lambda: not alive(pid), "it to end")
    assert os.listdir(folder) == ["a"] and os.path.getsize(f"{folder}/a") == 5_000_000


def path_of(pid, bc):
    return f"{bc.run}/core.lock" in proc(pid, "cmdline")


SCENARIOS = [
    one_process_does_the_files, one_that_waits_for_work_holds_nothing, one_that_waits_for_work_holds_no_stop_up, a_slow_file_does_not_hold_the_next_up, a_hanging_file_stops_nothing_else, edits_at_once_are_all_kept, a_restart_leaves_no_file_to_change,
    clients_that_left_do_not_take_all_files, a_killed_process_costs_the_files_nothing, a_write_that_began_outlives_its_core,
    the_writer_comes_with_the_first_save, a_hanging_disk_stops_only_the_records,
    a_title_during_a_save_waits_for_the_next,
    the_last_save_outlives_its_writer, a_killed_core_leaves_a_write_that_ends,
    a_machine_is_dialed_when_it_is_saved, a_restart_waits_for_the_disk, a_stop_does_not_wait_for_the_disk_for_ever, a_stop_of_a_core_without_news_writes_nothing, a_log_that_takes_nothing_stops_no_core,
    a_cut_record_is_set_aside, a_first_message_has_no_end_before_its_program_starts,
]
