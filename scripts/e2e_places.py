"""One core for the records of a session, whatever the shell that asks thinks of its place."""
import fcntl
import json
import os
import shutil
import signal
import subprocess
import time

import harness
from e2e_config import config, log
from e2e_disk import hangs
from e2e_two_holders import both, own_copy, states, status, update
from harness import BC, alive, until


def go(env, *args, code=0, bc=BC):
    """What a command says with `env`: its answer, or its error."""
    done = subprocess.run([bc, *args], env=env, capture_output=True, text=True, timeout=harness.PATIENCE)
    assert done.returncode == code, (args, done)
    return json.loads(done.stdout) if code == 0 else json.loads(done.stderr)["error"]


def core_says(env, code):
    """Why a core that is started by hand ends at once. It writes text, as for its log."""
    done = subprocess.run([BC, "core"], env=env, capture_output=True, text=True, timeout=harness.PATIENCE)
    assert done.returncode == code, done
    return done.stderr


def cat_of(env, bc=BC):
    go(env, "run", "--bg", "--name", "cat", "cat", bc=bc)
    return go(env, "get", "cat", bc=bc)


def elsewhere(bc, name="other"):
    """The environment of a shell with the same records and another runtime folder."""
    os.makedirs(f"{bc.root}/{name}", mode=0o700, exist_ok=True)
    return {**bc.env, "XDG_RUNTIME_DIR": f"{bc.root}/{name}"}


def is_refused(bc, env, *args):
    said = go(env, *args, code=5)
    assert said["kind"] == "unavailable" and f"{bc.run}/core.sock" in said["message"], said
    assert f"{env['XDG_RUNTIME_DIR']}/blood-core/e2e/core.sock" in said["message"], said
    assert f"BC_SOCKET={bc.run}/core.sock" in said["hint"], said


def a_shell_that_looks_elsewhere_starts_no_second_core(bc):
    cat = cat_of(bc.env)
    before, core, records = bc.processes(), bc.core(), bc.saved()
    other = elsewhere(bc)
    for args in (["ls"], ["run", "--bg", "true"], ["server", "start"], ["server", "status"], ["server", "restart"],
                 ["server", "restart", "--fresh"], ["server", "stop"]):
        began = time.monotonic()
        is_refused(bc, other, *args)
        assert time.monotonic() - began < 2, args
    assert f"listens at {bc.run}/core.sock" in core_says(other, 5)
    assert sorted(bc.processes()) == sorted(before) and bc.core() == core and bc.saved() == records
    assert bc.json("get", "cat")["pid"] == cat["pid"] and alive(cat["pid"])
    there = {**other, "BC_SOCKET": f"{bc.run}/core.sock"}
    assert [t["name"] for t in go(there, "ls")["terminals"]] == ["cat"], "the hint helps"


def two_places_that_start_at_once_get_one_core(bc):
    for turn in range(4):
        shells = [elsewhere(bc, f"r{turn}{n}") for n in range(4)]
        asked = [subprocess.Popen([BC, "server", "start"], env=env, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True) for env in shells]
        ends = [(one.communicate(timeout=harness.PATIENCE), one.returncode) for one in asked]
        won = [env for env, (_, code) in zip(shells, ends) if code == 0]
        assert len(won) == 1, ends
        place = f"{won[0]['XDG_RUNTIME_DIR']}/blood-core/e2e/core.sock"
        for (_, err), code in ends:
            if code:
                said = json.loads(err)["error"]
                assert code == 5 and f"listens at {place}" in said["message"], said
        until(lambda: len(bc.processes()) == 2, "one core and one holder")
        go(won[0], "server", "stop")
        until(lambda: not bc.processes(), "every process to end")


def a_stop_is_not_undone_by_a_core_that_lost_the_start(bc):
    """Many clients start one each. Those that lost still wait for the records, and get them after the stop."""
    for _ in range(6):
        asked = [subprocess.Popen([BC, "server", "status"], env=bc.env, stdout=subprocess.DEVNULL) for _ in range(6)]
        assert [one.wait(harness.PATIENCE) for one in asked] == [0] * 6
        bc("server", "stop")
        until(lambda: not bc.processes(), "every core to end", 3)


def the_place_of_a_killed_core_stays_with_its_programs(bc):
    cat = cat_of(bc.env)
    other = elsewhere(bc)
    bc.crash()
    is_refused(bc, other, "ls")
    assert f"listens at {bc.run}/core.sock" in core_says(other, 5)
    seen = bc.json("get", "cat")
    assert (seen["state"], seen["pid"]) == ("live", cat["pid"]), seen
    holder = bc.holder()
    bc.crash()
    os.kill(holder, signal.SIGKILL)
    until(lambda: not bc.processes(), "every process to end")
    assert [t["state"] for t in go(other, "ls", "--all")["terminals"]] == ["finished"], "nothing is left there"
    said = go(bc.env, "ls", code=5)
    assert f"listens at {bc.root}/other/" in said["message"], said
    go(other, "server", "stop")


def is_taken(lock):
    try:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        return True
    except BlockingIOError:
        return False


def a_core_waits_for_the_records_of_the_one_before(bc):
    """A slow disk can hold up the last write of a core that no longer answers."""
    cat = cat_of(bc.env)
    bc.crash()
    for name, reason in ("owner.lock", "another core still has the records"), ("core.lock", "the core before still writes its records"):
        with open(f"{bc.state if name == 'owner.lock' else bc.run}/{name}", "a") as lock:
            until(lambda: is_taken(lock), "the writer of the killed core to end")
            asks = subprocess.Popen([BC, "get", "cat", "--json"], env=bc.env, stdout=subprocess.PIPE, text=True)
            until(lambda: reason in log(bc), "the reason")
            assert asks.poll() is None
        said = json.loads(asks.communicate(timeout=10)[0])
        assert (said["state"], said["pid"]) == ("live", cat["pid"]), said
        bc.crash()


def a_restart_leaves_no_gap_for_another_place(bc):
    home = f"{bc.root}/bin"
    os.mkdir(home)
    mine, new = shutil.copy(BC, f"{home}/bc"), shutil.copy(BC, f"{bc.root}/new")
    cat = cat_of(bc.env, mine)
    other = elsewhere(bc)
    asks = ["server", "restart"], ["server", "restart", "--fresh"], ["update", "--from", new], ["server", "restart"]
    for args in asks:
        busy = subprocess.Popen([mine, *args], env=bc.env, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
        while busy.poll() is None:
            is_refused(bc, other, "ls")
        assert busy.returncode == 0, (args, busy.communicate())
        busy.communicate()
        is_refused(bc, other, "ls")
        seen = go(bc.env, "get", "cat", bc=mine)
        assert (seen["state"], seen["pid"]) == ("live", cat["pid"]), (args, seen)
    until(lambda: len([p for p in bc.processes() if p != cat["pid"]]) == 2, "one core and one holder")


def a_core_with_other_records_leaves_the_socket_alone(bc):
    cat = cat_of(bc.env)
    core, holder = bc.core(), bc.holder()
    other = {**bc.env, "XDG_STATE_HOME": f"{bc.root}/records"}
    assert f"already runs or starts at {bc.run}/core.sock" in core_says(other, 1)
    assert (bc.core(), bc.holder()) == (core, holder)
    bc.crash()
    assert f"keeps its records in {bc.state}" in core_says(other, 1)
    seen = bc.json("get", "cat")
    assert (seen["state"], seen["pid"], bc.holder()) == ("live", cat["pid"], holder), seen
    assert not os.path.exists(f"{bc.root}/records/blood-core/e2e/owner.lock") or \
        os.path.getsize(f"{bc.root}/records/blood-core/e2e/owner.lock") == 0, "it never listened"


def the_socket_can_live_elsewhere(bc):
    usual, first, second = f"{bc.run}/core.sock", f"{bc.root}/a/b/core.sock", f"{bc.root}/mine.sock"
    env = {**bc.env, "BC_SOCKET": first}
    cat = cat_of(env)
    assert os.path.exists(first) and os.path.exists(f"{bc.root}/a/b/holder.sock") and not os.path.exists(usual)
    assert os.stat(f"{bc.root}/a/b").st_mode & 0o777 == 0o700
    assert f"listens at {first}" in go(bc.env, "ls", code=5)["message"]
    config(bc, "config.toml", f'socket = "{second}"\n')
    go(env, "server", "restart")
    assert go(env, "get", "cat")["pid"] == cat["pid"], "a new setting does not move a core that runs"
    assert f"listens at {first}" in go(bc.env, "ls", code=5)["message"]
    go(env, "server", "stop")
    until(lambda: not bc.processes(), "every process to end")
    bc.json("run", "--bg", "true")
    assert os.path.exists(second) and os.path.exists(f"{bc.root}/mine.holder.sock") and not os.path.exists(usual)
    config(bc, "config.toml", f'socket = "{second}"\nnotes = maybe\n')
    assert go(bc.env, "ls", code=5)["kind"] == "unavailable", "a broken file does not start a second core"
    config(bc, "config.toml", f'socket = "{second}"\n')

    deep = f"{bc.root}/".ljust(94, "d")
    for bad, why in [("here.sock", "whole path"), (f"{bc.root}/{'x' * 100}/core.sock", "too long"), (f"{deep}/core.sock", "too long")]:
        said = go({**bc.env, "BC_SOCKET": bad}, "ls", code=2)
        assert said["kind"] == "usage" and why in said["message"], said
    os.mkdir(f"{bc.root}/open")
    os.chmod(f"{bc.root}/open", 0o777)
    said = go({**bc.env, "BC_SOCKET": f"{bc.root}/open/core.sock"}, "ls", code=2)
    assert "others could" in said["message"], said


def a_holder_brings_its_core_back_to_the_same_place(bc):
    """Also a holder that a core started, and whatever the settings say by then."""
    bc.env["BC_HOLDER_GRACE_MS"] = "200"
    first = f"{bc.root}/a/core.sock"
    config(bc, "config.toml", f'socket = "{first}"\n')
    there = {**bc.env, "BC_SOCKET": first}
    cat = cat_of(bc.env)
    config(bc, "config.toml", f'socket = "{bc.root}/b/core.sock"\n')

    def core_dies():
        os.kill(go(there, "server", "status")["pid"], signal.SIGKILL)
        starts = log(bc).count("starting one")
        until(lambda: log(bc).count("starting one") > starts, "the holder to start a core")

    core_dies()
    assert go(there, "get", "cat")["pid"] == cat["pid"]
    holder = go(there, "server", "status")["holder"]["pid"]
    os.kill(holder, signal.SIGKILL)
    until(lambda: not alive(cat["pid"]), "the program to go with its holder")
    go(there, "run", "--bg", "--name", "two", "cat")
    pid = go(there, "get", "two")["pid"]
    core_dies()
    assert go(there, "get", "two")["pid"] == pid
    assert not os.path.exists(f"{bc.root}/b") and not os.path.exists(f"{bc.run}/core.sock")
    bc.env["BC_SOCKET"] = first


def a_write_that_goes_on_keeps_other_places_away(bc):
    """The process that writes outlives its core, so it holds the records too."""
    cat = cat_of(bc.env)
    other = elsewhere(bc)
    with hangs(bc) as writer:
        bc.client().send("terminal.label", terminal="cat", labels={"a": "b"})
        time.sleep(0.2)
        for pid in (bc.core(), bc.holder()):
            os.kill(pid, signal.SIGKILL)
        until(lambda: not alive(cat["pid"]), "the program to go with its holder")
        asks = subprocess.Popen([BC, "server", "start"], env=other, stdout=subprocess.DEVNULL)
        until(lambda: "another core still has the records" in log(bc), "the reason")
        assert asks.poll() is None and '"a":"b"' not in bc.saved()
    assert asks.wait(timeout=harness.PATIENCE) == 0
    assert go(other, "get", "cat")["labels"] == {"a": "b"}
    until(lambda: not alive(writer), "the old writer to go")
    bc.env.update(other)


def an_update_makes_room_beside_the_socket(bc):
    os.mkdir(f"{bc.root}/u", 0o700)
    bc.env["BC_SOCKET"] = f"{bc.root}/u/mine.sock"
    old, new = both(bc)
    assert [x for x in os.listdir(f"{bc.root}/u") if ".older." in x] == [f"mine.older.{old['pid']}.sock"]
    for signum in (signal.SIGTERM, signal.SIGKILL):
        core = status(bc)["pid"]
        os.kill(core, signum)
        until(lambda: not alive(core), "the core to go")
        assert states(bc, "x", "y") == ["live", "live"]
        assert {h["pid"] for h in status(bc)["holders"]} == {old["pid"], new["pid"]}


def an_update_where_no_name_fits_keeps_the_holder(bc):
    """A socket that nobody can reach any more would lose the programs behind it."""
    folder = f"{bc.root}/".ljust(91, "u")
    bc.env["BC_SOCKET"] = f"{folder}/core.sock"
    own_copy(bc)
    bc("run", "--bg", "--name", "x", "cat")
    old = status(bc)["holder"]["pid"]
    for more in (b"\0", b"\0\0"):
        update(bc, more)
        assert states(bc, "x") == ["live"] and [h["pid"] for h in status(bc)["holders"]] == [old]
    bc("send", "x", "hello")
    bc.reads("x", "hello\nhello")


def long_session_names(bc):
    for size, code in (40, 0), (41, 2), (70, 2):
        env = {**bc.env, "BC_SESSION": "a" * size}
        said = go(env, "server", "start", code=code)
        if code:
            assert said["kind"] == "usage" and "too long" in said["message"] and "a" * size not in said["message"], said
        else:
            go(env, "server", "stop")
    said = go({**bc.env, "BC_SESSION": "a/b"}, "ls", code=2)
    assert "a/b is not a name" in said["message"], said


SCENARIOS = [
    a_shell_that_looks_elsewhere_starts_no_second_core, two_places_that_start_at_once_get_one_core,
    a_stop_is_not_undone_by_a_core_that_lost_the_start, the_place_of_a_killed_core_stays_with_its_programs, a_core_waits_for_the_records_of_the_one_before, a_restart_leaves_no_gap_for_another_place,
    a_core_with_other_records_leaves_the_socket_alone, the_socket_can_live_elsewhere, long_session_names,
    a_holder_brings_its_core_back_to_the_same_place, a_write_that_goes_on_keeps_other_places_away,
    an_update_makes_room_beside_the_socket, an_update_where_no_name_fits_keeps_the_holder,
]
