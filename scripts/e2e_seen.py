"""Behaviour that only the test suite of herdr-core showed before."""
import contextlib
import json
import os
import re
import shutil
import signal
import subprocess
import sys

from e2e_config import config
from e2e_machines import add, becomes, machine
from e2e_resume import begin, resume
from harness import BC, Bc, alive, until

WELCOME, SPAWNED = 101, 104


def wishes_leave_the_disk_when_others_may_read_them(bc):
    """Nothing else changes after the folder is opened, so only this can ask for the save."""
    begin(bc, "a")
    kept = lambda: [one.get("resume") for one in json.loads(bc.saved())["terminals"]]
    assert kept()[0]["token"] in bc.saved()
    c = bc.client()
    os.chmod(bc.state, 0o750)
    c.ok("terminal.send", terminal="a", text="clear")
    until(lambda: kept() == [None], "the record without the wish")
    os.chmod(bc.state, 0o700)
    assert resume(bc, "a") == "[]"


def the_name_of_a_caller_is_taken_until_a_person_changes_it(a):
    """A core that calls this one has a name here that its terminals carry as parents."""
    with Bc() as b, Bc() as other:
        b.joins(a, "home")
        caller = until(lambda: a.json("machine", "ls")["machines"], "the caller to be known")[0]["name"]
        c = b.client()
        c.ok("terminal.run", on="home", argv=["cat"], name="kid", caller=c.ok("terminal.run", argv=["cat"], name="boss")["address"])
        parent = lambda: a.json("get", "kid")["parent"]
        until(lambda: parent() == f"{caller}/t1", "the parent")
        before = machine(b, "home")["since_ms"]
        assert json.loads(add(a, caller, other.via(), "--json", code=1))["error"]["kind"] == "name_taken"
        assert machine(a, caller)["state"] == "connected" and not machine(a, caller)["target"]
        add(a, caller, "exit 1", code=None)
        becomes(a, caller, "connected")
        assert machine(b, "home")["since_ms"] == before, "neither trial touched the line of the caller"
        a.joins(b, "desk")
        assert parent() == "desk/t1"
        a("machine", "rename", "desk", caller)
        assert parent() == f"{caller}/t1"
        a("machine", "rm", caller)


@contextlib.contextmanager
def crooked(bc, *kinds):
    """The next core speaks to its holder through a line that spoils the first answer of each of these kinds, in this order."""
    path, behind = f"{bc.run}/holder.sock", f"{bc.root}/holder.sock"
    os.rename(path, behind)
    args = [sys.executable, "-B", f"{os.path.dirname(os.path.abspath(__file__))}/crooked.py", bc.bin, path, behind, *map(str, kinds)]
    line = subprocess.Popen(args, stdout=subprocess.PIPE, start_new_session=True)
    try:
        until(lambda: os.path.exists(path), "the line")
        bc("server", "restart")
        until(lambda: bc.json("server", "status")["uptime_ms"] > 1000, "the time after which a holder is asked again")
        yield lambda: json.loads(line.stdout.readline())
    finally:
        os.killpg(line.pid, signal.SIGKILL)
        line.wait()
        line.stdout.close()


def a_run_outlives_a_broken_line_to_the_holder(bc):
    """The answer to the start is lost with the line. The holder still has the program, so it is found there."""
    bc("run", "--bg", "--name", "before", "cat")
    with crooked(bc, SPAWNED) as spoiled:
        core, events = bc.core(), bc.client()
        events.ok("events.subscribe")
        ran = bc.json("run", "--bg", "--name", "x", "--json", "cat")
        pid = spoiled()["pid"]
        assert bc.json("get", "x")["pid"] == pid and alive(pid), ran
        told = events.read()["params"]
        assert (told["type"], told["terminal"]) == ("created", ran["address"]), told
        for name in ("before", "x"):
            bc("send", name, f"to {name}")
            bc.reads(name, f"to {name}")
        assert bc.core() == core, "the core did not have to start again"
        bc("server", "stop")
        until(lambda: not alive(pid), "the end of the program")


def a_kept_shell_outlives_a_broken_line_to_the_holder(bc):
    first = bc.json("run", "--bg", "--keep", "--name", "x", "--json", "sleep", "100")
    with crooked(bc, SPAWNED) as spoiled:
        events = bc.client()
        events.ok("events.subscribe")
        os.kill(bc.json("get", "x")["pid"], signal.SIGTERM)
        pid = spoiled()["pid"]
        now = until(lambda: (t := bc.json("get", "x"))["pid"] == pid and t, "the new shell")
        assert (now["state"], now["reason"], now["signal"]) == ("live", None, None) and alive(pid), now
        told = [events.read()["params"] for _ in range(2)]
        assert [(one["type"], one["terminal"]) for one in told] == [("lost", first["address"]), ("restarted", first["address"])], told
        assert told[1]["data"]["pid"] == pid, told
        bc("server", "stop")
        until(lambda: not alive(pid), "the end of the shell")


def a_line_that_breaks_twice_ends_the_core_and_no_program(bc):
    """What is wrong does not go away, so this core gives up. A stop still ends all, also the program nobody was told of."""
    bc("run", "--bg", "--name", "before", "cat")
    with crooked(bc, SPAWNED, WELCOME) as spoiled:
        core, before = bc.core(), bc.json("get", "before")["pid"]
        assert json.loads(bc("run", "--bg", "--name", "x", "--json", "cat", code=1))["error"]["kind"] == "lost"
        pid = spoiled()["pid"]
        assert not alive(core) and alive(pid) and alive(before)
        assert [bc.json("get", name)["pid"] for name in ("before", "x")] == [before, pid]
        bc("server", "stop")
        until(lambda: not alive(pid) and not alive(before), "the end of the programs")


def a_restart_loses_and_repeats_no_output(bc):
    """The core changes while one program prints numbers and another one floods."""
    lines = 24000
    config(bc, "config.toml", "history_mb = 100")
    bc("run", "--bg", "--name", "flood", "yes")
    count = f"stty -opost; awk 'BEGIN {{for (i = 0; i < {lines}; i++) {{printf \"%08d\\r\\n\", i; if (i % 100 == 0) {{fflush(); system(\"sleep 0.01\")}}}}}}'; exec cat"
    bc("run", "--bg", "--name", "count", "sh", "-c", count)
    shown = lambda: [int(n) for n in re.findall(r"^\d{8}$", bc("read", "count", "--lines", str(lines + 100)), re.M)]
    seen = []
    for _ in range(3):
        more = until(lambda: len(now := shown()) > len(seen) and now, "more numbers")
        assert more[-1] < lines - 1, "each restart comes while it still prints"
        seen = more
        bc("server", "restart")
    until(lambda: (now := shown()) and now[-1] == lines - 1, "the last number")
    now = shown()
    assert now == list(range(lines)), (len(now), [(a, b) for a, b in zip(now, now[1:]) if b != a + 1][:9], now[:1])


def update_by_a_link_keeps_the_link_and_the_environment(bc):
    """The file behind the link is replaced, and nothing of the environment of the updater gets into the core."""
    home = f"{bc.root}/linked"
    os.mkdir(home)
    real, link = shutil.copy(BC, f"{home}/blood-core"), f"{home}/bc"
    os.symlink("blood-core", link)
    before = os.stat(real).st_ino

    def by_link(*args, **more):
        done = subprocess.run([link, *args], env={**bc.env, "MINE": "first", **more}, capture_output=True, text=True, timeout=30, stdin=subprocess.DEVNULL)
        assert done.returncode == 0, done
        return done.stdout

    show = 'echo "${NO_COLOR-unset} $MINE ${ONLY-unset}"'
    by_link("server", "start")
    try:
        by_link("run", "--bg", "--name", "cat", "cat")
        said = json.loads(by_link("update", "--from", BC, NO_COLOR="1", MINE="updater", ONLY="leaked"))
        assert said["restarted"] and said["path"] == real, said
        assert os.readlink(link) == "blood-core" and os.stat(real).st_ino != before
        assert sorted(os.listdir(home)) == ["bc", "blood-core"], "nothing is left behind"
        by_link("send", "cat", "still here")
        bc.reads("cat", "still here\nstill here")
        assert by_link("run", "sh", "-c", show).split("\n")[0].strip() == "unset first unset"
        own = bc.client().ok("terminal.run", argv=["sh", "-c", show], env={"NO_COLOR": "1", "MINE": "own"})["address"]
        bc.reads(own, "1 own unset")
    finally:
        by_link("server", "stop")


def the_documents_name_commands_that_exist(bc):
    """Each `bc …` in the documents, and each of its own options, is in the help of that command."""
    top = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..")
    skill = bc("--skill")
    texts = {name: open(f"{top}/{name}").read() for name in ("README.md", "docs/spaces.md", "docs/differences.md", "skills/blood-core/SKILL.md")}
    wrong = [(name, line, why) for name, text in {**texts, "bc --skill": skill}.items() for line in examples(text) if (why := unknown(bc, line))]
    assert not wrong, wrong
    assert unknown(bc, "nonsense x") and unknown(bc, "run --nonsense x") and not unknown(bc, "run x --nonsense")


def examples(text):
    blocks = "".join(re.findall(r"^```.*?\n(.*?)^```", text, re.M | re.S)) + "\n".join(re.findall(r"^  +\S.*", text, re.M))
    for line in re.findall(r"`(?:\./)?bc ([^`\n]+)`", text) + re.findall(r"^ *(?:\./)?bc (.+)$", blocks, re.M):
        yield re.split("[#;]", line)[0].strip()


def unknown(bc, line):
    words = line.split()
    if not re.fullmatch(r"-?-?[a-z]+", words[0]) or words[0] in ("--licenses", "--skill", "--version", "--help"):
        return None
    done = bc.bytes("help", words[0])
    if done.returncode:
        return f"no command {words[0]}"
    for word in words[1:]:
        if words[0] in ("run", "exec", "stream") and not word.startswith("-"):
            break
        option = re.match(r"--[a-z-]+", word)
        if option and option[0] not in done.stdout.decode() and option[0] != "--json":
            return f"{words[0]} has no {option[0]}"
    return None


def a_stream_starts_in_a_folder_of_the_machine(a):
    with Bc() as b:
        os.makedirs(f"{b.env['HOME']}/app")
        a.joins(b, "box")
        said = a.bytes("stream", "--on", "box", "--cwd", "app", "pwd")
        assert (said.returncode, said.stdout) == (0, f"{b.env['HOME']}/app\n".encode()), said


def a_start_that_fails_can_be_repeated(bc):
    """No file keeps the environment, so who starts the core then gives it."""
    bc.env["FLAVOR"] = "first"
    bc("server", "start")
    bc("run", "--bg", "--name", "kept", "cat")
    until(lambda: '"name":"kept"' in bc.saved(), "the record")
    bc.crash()
    os.chmod(f"{bc.state}/state.json", 0)
    try:
        bc("server", "start", code=5)
    finally:
        os.chmod(f"{bc.state}/state.json", 0o600)
    bc.env["FLAVOR"] = "second"
    bc("server", "start")
    assert bc.json("get", "kept")["state"] == "live", "the program outlives the start that failed"
    assert bc("exec", "echo $FLAVOR") == "second\n"


SCENARIOS = [a_line_that_breaks_twice_ends_the_core_and_no_program, wishes_leave_the_disk_when_others_may_read_them, the_name_of_a_caller_is_taken_until_a_person_changes_it,
             a_run_outlives_a_broken_line_to_the_holder, a_kept_shell_outlives_a_broken_line_to_the_holder,
             a_restart_loses_and_repeats_no_output, update_by_a_link_keeps_the_link_and_the_environment, the_documents_name_commands_that_exist, a_stream_starts_in_a_folder_of_the_machine, a_start_that_fails_can_be_repeated]
