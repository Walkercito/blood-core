"""What a waited run says, when the first task of a child is over, and which turn a wait after an own send means."""
import json
import signal
import subprocess
import time

from e2e_config import config
from e2e_families import agent, gone
from e2e_viewers import Tty
from harness import BC, Bc, until

STEPS = r"""stty -echo
say() { printf '\033]7501;state=%%s\033\\' "$1"; }
gate() { until [ -e %s/$1 ]; do sleep 0.02; done; }
"""


def steps(bc, name, text):
    """A template whose program goes through `text`; `say` reports a state and `gate` waits for `open_gate`."""
    script = config(bc, f"{name}.sh", STEPS % bc.root + text)
    return config(bc, f"templates/{name}.md", f"---\ncommand: exec sh {script}\n---\n")


def open_gate(bc, name):
    open(f"{bc.root}/{name}", "w").close()


def word(c, name):
    return (c.ok("terminal.get", terminal=name).get("status") or {}).get("state")


def children(c, parent, which, timeout=0.2):
    got = c.ok("terminal.wait", children=which, caller=parent, timeout=timeout)
    return got["reason"], [(one["terminal"], one["ended"]) for one in got["children"]]


def runs_say_how_they_ended(bc):
    steps(bc, "asks", "say working; echo done that; say idle; exec sleep 100")
    assert bc("run", "--timeout", "10", "asks") == "done that\n[bc] t1 is idle: bc send t1 <text>\n"
    assert bc("run", "--timeout", "0.3", "sh", "-c", "echo on; exec sleep 100", code=124) == "on\n[bc] still running as t2: bc wait t2, bc read t2\n"
    assert bc.json("get", "t2")["state"] == "live"
    assert bc("run", "true") == ""
    assert bc("run", "kill -9 $$", code=128 + signal.SIGKILL) == "[bc] t4 ended by signal 9\n"
    steps(bc, "stuck", "say working; say blocked; exec sleep 100")
    assert "[bc] t5 is blocked: " in bc("run", "--timeout", "10", "stuck", code=None)
    done = bc.json("--json", "run", "sh", "-c", "echo out; exit 4", code=4)
    assert (done["address"], done["output"].strip(), done["wait"]["exit_code"]) == ("t6", "out", 4), done


def waited_runs_leave_nothing(bc):
    c = bc.client()
    top = agent(bc, c, "top")
    env = {**bc.env, "BC_TERMINAL_ID": top, "BC_TERMINAL_SOCKET": f"{bc.run}/core.sock"}
    done = subprocess.run([BC, "run", "--rm", "echo out; exit 7"], capture_output=True, text=True, timeout=20, env=env)
    assert (done.returncode, done.stdout) == (7, "out\n[bc] t2 exited (exit 7)\n"), done
    until(lambda: gone(c, "t2"), "the finished one to go")
    subprocess.run([BC, "run", "--bg", "exit 5"], check=True, capture_output=True, timeout=20, env=env)
    bc.reads("top", "t3 exited")
    assert "t2" not in bc("read", "top"), "a note about what the parent has seen"

    bc("run", "--bg", "--name", "old", "cat")
    bc("kill", "old")
    until(lambda: c.ok("terminal.get", terminal="old")["state"] == "finished", "the end")
    bc("server", "stop")
    state = json.loads(bc.saved())
    for t in state["terminals"]:
        if t["info"]["name"] == "old":
            t["info"]["rm"] = True
    with open(f"{bc.state}/state.json", "w") as f:
        json.dump(state, f)
    assert "old" not in [t.get("name") for t in bc.json("ls", "--all")["terminals"]]


def output_of_runs_is_bounded(bc):
    pagers = "echo $PAGER $GIT_PAGER $GH_PAGER"
    assert bc("run", pagers) == "cat cat cat\n"
    c = bc.client()
    assert c.ok("terminal.run", line=pagers, wait=True, env={"PAGER": "most"})["output"].strip() == "most cat cat"
    c.ok("terminal.run", line=f"{pagers}; echo end; exec cat", name="free")
    bc.reads("free", "end")
    assert "cat" not in bc("read", "free"), "a person reads this one, with their own pager"
    said = bc("run", "i=0; while [ $i -lt 1000 ]; do i=$((i+1)); printf '%0180d\n' $i; done")
    assert said.startswith("[bc] earlier output cut: bc read t4") and len(said) < 60000, said[:80]
    assert said.endswith("01000\n"), said[-40:]


def first_tasks_are_over_once_done(bc):
    steps(bc, "worker", "say idle; read -r l; gate work; say working; say idle; exec cat")
    steps(bc, "quick", "say idle; read -r l; gate quick; say done; say idle; exec cat")
    steps(bc, "again", "say done; read -r l; printf '\\033]7501;state=working:id=part\\033\\\\'; printf '\\033]7501;state=clear:id=part\\033\\\\'; gate again; say done; exec cat")
    c = bc.client()
    top = c.ok("terminal.run", argv=["cat"], name="top")["address"]
    kids = [c.ok("terminal.run", argv=[name, "the task"], name=name, parent=top)["address"] for name in ("worker", "quick", "again")]
    for name in ("worker", "quick", "again"):
        until(lambda: c.ok("terminal.get", terminal=name)["task"] == "sent", f"the task of {name}")
    assert children(c, top, "all") == ("timeout", [(kid, False) for kid in kids]), "idle before the task is not its end"
    assert children(c, top, "any")[0] == "timeout"
    bc("server", "restart")
    c = bc.client()
    assert children(c, top, "any")[0] == "timeout", "not after a restart either"
    open_gate(bc, "quick")
    assert children(c, top, "any", 10) == ("children", [(kids[1], True)])
    assert c.ok("terminal.get", terminal="quick")["turn"] == 0, "it never said that it works"
    until(lambda: [(t["info"]["task"], t["unheard"]) for t in json.loads(bc.saved())["terminals"]][2] == ("done", False), "the record")
    bc.crash()
    open_gate(bc, "again")
    c = bc.client()
    got = children(c, top, "any", 10)
    assert got == ("children", [(kids[2], True)]), got
    open_gate(bc, "work")
    assert children(c, top, "all", 10) == ("children", [(kid, True) for kid in kids])
    assert children(c, top, "any") == ("children", []), "nothing new"
    assert children(c, top, "all") == ("children", [(kid, True) for kid in kids]), "all still lists them"


def a_wait_means_the_turn_of_the_own_message(bc):
    """The program works again at once, so only its turn says that the message was dealt with."""
    text = "say idle; read -r l; say working; gate {0}; say done; say working; exec sleep 100"
    for name in ("script", "kept", "far"):
        steps(bc, name, text.format(name))
        bc("run", "--bg", "--name", name, name)
    c = bc.client()
    for name in ("script", "kept", "far"):
        until(lambda: word(c, name) == "idle", name)
    for name in ("script", "kept"):
        bc("send", name, "task")
        assert bc.json("--json", "wait", name, "--timeout", "0.05", code=None)["reason"] == "timeout"
    bc("server", "restart")
    c = bc.client()
    for name in ("script", "kept"):
        open_gate(bc, name)
        until(lambda: c.ok("terminal.get", terminal=name)["turn"] == 1 and word(c, name) == "working", "more work")
        assert c.ok("terminal.wait", terminal=name, timeout=0.05)["ended"] is False, "nobody else asked for that turn"
        said = bc.json("--json", "wait", name, "--timeout", "5")
        assert (said["ended"], said["turn"], said["status"]) == (True, 1, "working"), said
        assert bc.json("--json", "wait", name, "--timeout", "0.05", code=None)["ended"] is False, "told once"

    with Bc() as a:
        a.joins(bc, "box")
        a("send", "box/far", "task")
        open_gate(bc, "far")
        until(lambda: c.ok("terminal.get", terminal="far")["turn"] == 1 and word(c, "far") == "working", "more work")
        assert a.json("--json", "wait", "box/far", "--timeout", "5")["ended"], "over a line"


def a_send_waits_until_the_first_output_settles(bc):
    """A program that still draws its start may not read yet, or may ask something. Keys go to it at once."""
    del bc.env["BC_SETTLE_MS"]
    c = bc.client()
    began = time.monotonic()
    c.ok("terminal.run", line="stty -echo; for i in 1 2 3 4 5; do printf .; sleep 0.2; done; exec cat", name="slow")
    c.ok("terminal.run", line="stty -echo; while :; do printf .; sleep 0.1; done", name="busy")
    c.ok("terminal.keys", terminal="busy", keys=["x"])
    assert time.monotonic() - began < 1
    c.ok("terminal.send", terminal="slow", text="hello")
    assert 1.6 < time.monotonic() - began < 5
    bc.reads("slow", "hello")
    said = bc("send", "busy", "hello", code=5)
    assert "still starting" in said and "nothing was typed" in said, said
    until(lambda: time.monotonic() - began > 10.2, "an age at which it has started")
    c.ok("terminal.send", terminal="busy", text="hello")


def a_short_question_ends_a_wait(bc):
    steps(bc, "asks", "say working; gate a; say blocked:kind=permission; say working; gate b; exit 4")
    bc("run", "--bg", "--name", "asks", "asks")
    c, waits = bc.client(), bc.client()
    until(lambda: word(c, "asks") == "working", "its work")
    waits.raw(b'{"id":1,"method":"terminal.wait","params":{"terminal":"asks","timeout":20}}')
    waits.raw(b'{"id":2,"method":"hello","params":{}}')
    assert waits.read()["id"] == 2
    open_gate(bc, "a")
    got = waits.read()["result"]
    assert (got["reason"], got["status"], got["turn"]) == ("status", "blocked", 1), got
    waits.raw(b'{"id":3,"method":"terminal.wait","params":{"terminal":"asks","timeout":20}}')
    waits.raw(b'{"id":4,"method":"hello","params":{}}')
    assert waits.read()["id"] == 4
    open_gate(bc, "b")
    got = waits.read()["result"]
    assert (got["reason"], got["exit_code"]) == ("exit", 4), "its status goes too, but it did not rest"


def a_dialog_at_the_start_keeps_the_first_message(bc):
    """It comes from a part, before the program says anything itself."""
    steps(bc, "trust", "say blocked:kind=permission:id=dialog; exec cat")
    c = bc.client()
    top = c.ok("terminal.run", argv=["cat"], name="top")["address"]
    first = c.ok("terminal.run", argv=["trust", "task"], name="kid", caller=top)["first_message"]
    assert not first["sent"] and "is blocked (permission)" in first["reason"], first
    assert "task" not in bc("read", "kid")
    seen = c.ok("terminal.get", terminal="kid")
    assert seen.get("status") is None and seen["records"]["dialog"]["state"] == "blocked" and seen["first_message"] == first, seen
    assert c.ok("terminal.wait", terminal="kid", timeout=5)["status"] == "blocked"
    kids = c.ok("terminal.wait", children="all", caller=top, timeout=5)["children"]
    assert [(kid["terminal"], kid["status"]) for kid in kids] == [("t2", "blocked")], kids
    assert "is blocked (permission)" in bc("send", "kid", "x", code=9)
    bc("server", "restart")
    assert bc.json("get", "kid")["first_message"] == first


def a_first_message_waits_as_long_as_the_user_says(bc):
    bc.env["BC_READY_MS"] = "300"
    steps(bc, "mute", "exec cat")
    first = bc.json("run", "--bg", "mute", "task")["first_message"]
    assert not first["sent"] and "never reported" in first["reason"], first


def options_may_stand_behind_a_task(bc):
    """Only behind the task of a template: what a program is given stays its own."""
    steps(bc, "reviewer", 'say idle; read -r task; echo "$task"; say working; say idle; exec sleep 100')
    made = bc.json("run", "--bg", "--name", "early", "--label", "a=b", "reviewer", "review x", "--name", "r1", "--label=k=v", "--no-notify", "--cwd", "/usr", "--odd")
    assert (made["name"], made["first_message"]["sent"], made["cwd"]) == ("r1", True, "/usr"), made
    seen = bc.json("get", "r1")
    assert seen["labels"] == {"a": "b", "k": "v"} and seen["notify"] is False, seen
    bc.reads("r1", "review x --odd")
    assert "--name" not in bc("read", "r1")
    assert "--name needs a value" in bc("run", "--bg", "reviewer", "review x", "--name", code=2)
    assert "--no-parent" in bc("run", "--bg", "--no-parent", "reviewer", "review x", "--parent", "t1", code=2)
    assert len(bc.json("ls")["terminals"]) == 1, "a wrong line starts nothing"
    bc("run", "--bg", "--name", "plain", "sh", "-c", "echo args:$*; exec sleep 100", "sh", "--name", "x")
    bc.reads("plain", "args:--name x")
    person = Tty(bc, "--bg", "reviewer", "review y", "--name", "r2", "--json", command=["run"])
    person.shows(b'"address":"t3"')


SCENARIOS = [
    runs_say_how_they_ended,
    waited_runs_leave_nothing,
    output_of_runs_is_bounded,
    first_tasks_are_over_once_done,
    a_wait_means_the_turn_of_the_own_message,
    a_send_waits_until_the_first_output_settles,
    a_short_question_ends_a_wait,
    a_dialog_at_the_start_keeps_the_first_message,
    a_first_message_waits_as_long_as_the_user_says,
    options_may_stand_behind_a_task,
]
