"""Parents and children: who ends with whom, who waits for whom, and who hears of whom. Also what a send waits for."""
import os
import signal
import subprocess
import sys

from e2e_viewers import program
from harness import BC, until

AGENT = r"""
import os, sys, time, tty
tty.setraw(0)
if "paste" in sys.argv: os.write(1, b"\x1b[?2004h")
def say(state): os.write(1, b"\x1b]7501;state=" + state + b"\x1b\\")
say(b"idle"); os.write(1, b"up ")
line = b""
while got := os.read(0, 4096):
    os.write(1, got.replace(b"\r", b"<CR>").replace(b"\n", b"\r\n"))
    line += got
    if not line.endswith(b"\r"): continue
    got, line = line.replace(b"\x1b[200~", b"").replace(b"\x1b[201~", b"").strip(), b""
    if got == b"work": say(b"working")
    if got == b"rest": say(b"idle")
    if got == b"turn" or got.endswith(b">turn</bc>"): say(b"working"); say(b"idle")
    if got == b"ask": say(b"blocked:kind=permission")
    if got == b"die": os._exit(3)
"""


def agent(bc, c, name, extra=(), **more):
    address = c.ok("terminal.run", argv=[*program(AGENT), *extra], name=name, **more)["address"]
    until(lambda: c.ok("terminal.get", terminal=name)["status"], f"{name} to report")
    return address


def state(c, name):
    return c.ok("terminal.get", terminal=name)["state"]


def children_end_with_their_parent(bc):
    c = bc.client()
    top = c.ok("terminal.run", argv=["sh", "-c", f"{BC} run --bg --name kid cat; exec cat"], name="top")["address"]
    until(lambda: "result" in c.call("terminal.get", terminal="kid"), "the child to start")
    kid = c.ok("terminal.get", terminal="kid")
    assert kid["parent"] == top and kid["die_with_parent"]
    c.ok("terminal.run", argv=["cat"], name="grandkid", parent="kid")
    free = c.ok("terminal.run", argv=["cat"], name="free", caller=top, outlive_parent=True)
    assert free["parent"] == top and not free["die_with_parent"]
    alone = c.ok("terminal.run", argv=["cat"], name="alone", caller=top, no_parent=True)
    assert alone["parent"] is None and not alone["die_with_parent"]
    assert c.ok("terminal.run", argv=["cat"], name="stranger", caller="t99")["parent"] is None
    assert c.refused("terminal.run", argv=["cat"], parent="t99") == "not_found"
    assert c.refused("terminal.run", argv=["cat"], parent="kid", no_parent=True) == "invalid_params"

    c.ok("terminal.kill", terminal="top")
    until(lambda: state(c, "grandkid") == "finished", "the grandchild to end")
    assert c.ok("terminal.get", terminal="kid")["reason"] == "killed"
    assert [state(c, n) for n in ("free", "alone", "stranger")] == ["live"] * 3
    assert c.refused("terminal.run", argv=["cat"], parent="top") == "finished"


def orphans_end_after_a_crash(bc):
    """The parent ends while no core runs, so nobody told the child."""
    c = bc.client()
    top = c.ok("terminal.run", argv=["cat"], name="top")
    c.ok("terminal.run", argv=["cat"], name="kid", parent="top")
    until(lambda: '"kid"' in bc.saved(), "the child to be saved")
    c.close()
    bc.crash()
    os.kill(top["pid"], 9)
    c = bc.client()
    until(lambda: state(c, "kid") == "finished", "the orphan to end")


def parents_wait_for_children(bc):
    c = bc.client()
    top = agent(bc, c, "top")
    assert c.ok("terminal.wait", children="any", caller=top)["children"] == []
    for name in ("a", "b"):
        agent(bc, c, name, caller=top)
        c.ok("terminal.send", terminal=name, text="work")
    said = c.ok("terminal.wait", children="all", caller=top, timeout=0)
    assert not said["ended"] and said["reason"] == "timeout" and [k["reason"] for k in said["children"]] == ["running"] * 2, said
    assert c.ok("terminal.wait", children="any", caller=top, timeout=0) == said, "nobody has news, so all that work"
    gone = c.ok("terminal.run", argv=["true"], caller=top, wait=True)["address"]
    after = c.ok("terminal.wait", children="all", caller=top, timeout=0)
    assert after["reason"] == "timeout" and [k["reason"] for k in after["children"]] == ["running", "running", "exit"], after
    assert c.ok("terminal.wait", children="any", caller=top, timeout=0) == said, "one that ended before works no more"
    c.ok("terminal.rm", terminal=gone)

    waiter = bc.client()
    waiter.send("terminal.wait", children="any", caller=top)
    c.ok("terminal.send", terminal="b", text="ask")
    said = waiter.read()["result"]
    assert said["terminal"] == top and said["ended"] and said["reason"] == "children", said
    assert [(k["terminal"], k["status"], k["reason"]) for k in said["children"]] == [("t3", "blocked", "status")], said

    waiter.send("terminal.wait", children="any", caller=top)
    c.ok("terminal.send", terminal="a", text="die")
    said = waiter.read()["result"]["children"]
    assert [(k["terminal"], k["exit_code"], k["reason"]) for k in said] == [("t2", 3, "exit")], "b is no news any more"
    everyone = c.ok("terminal.wait", children="all", terminal="top")
    assert [k["terminal"] for k in everyone["children"]] == ["t2", "t3"] and everyone["ended"]
    assert c.refused("terminal.wait", children="any") == "needs_target"
    assert c.refused("terminal.wait", children="some", caller=top) == "invalid_params"
    assert c.refused("terminal.wait", children="any", caller=top, output="x") == "invalid_params"
    assert bc.json("wait", "--children", "all", "top")["ended"]


def parents_hear_of_children(bc):
    c = bc.client()
    top = agent(bc, c, "top")
    agent(bc, c, "quiet", caller=top, no_notify=True)
    agent(bc, c, "seen", caller=top)
    agent(bc, c, "asker", caller=top)
    c.ok("terminal.send", terminal="quiet", text="die")
    until(lambda: state(c, "quiet") == "finished", "the quiet one to end")
    c.send("terminal.wait", terminal="seen", caller=top)
    c.send("terminal.kill", terminal="seen", caller=top)
    c.read(), c.read()
    c.ok("terminal.send", terminal="asker", text="ask")
    bc.reads("top", "<bc>t4 asker is blocked (permission). See: bc read t4</bc><CR>")

    c.ok("terminal.send", terminal="top", text="ask")
    c.ok("terminal.run", argv=["sh", "-c", r"printf 'one\n\ntwo\033[31m\n'; exit 5"], name="plain", caller=top)
    until(lambda: state(c, "plain") == "finished", "the plain one to end")
    assert "plain" not in bc("read", "top", "--lines", "100"), "a note answered the question that the parent asks"
    c.ok("terminal.send", terminal="top", text="rest", force=True)
    bc.reads("top", "Read: bc read t5</bc><CR>")
    text = bc("read", "top", "--lines", "100").replace("\n", "")
    assert "<bc>t5 plain exited (exit 5). Read: bc read t5</bc><CR>" in text, text
    assert "quiet" not in text and "seen" not in text and text.count("asker") == 1, text


def gone(c, terminal):
    return c.call("terminal.get", terminal=terminal).get("error", {}).get("data", {}).get("kind") == "not_found"


def finished_ones_can_go(bc):
    assert bc("run", "--rm", "sh", "-c", "echo out; exit 5", code=5) == "out\n[bc] t1 exited (exit 5)\n"
    c = bc.client()
    assert gone(c, "t1") and c.ok("terminal.list", all=True)["terminals"] == []
    assert c.ok("terminal.run", argv=["sleep", "0.2"], rm=True, name="plain")["rm"]
    until(lambda: gone(c, "plain"), "it to go")

    top = agent(bc, c, "top")
    c.ok("terminal.run", argv=["cat"], rm=True, name="waited", caller=top)
    w = bc.client()
    w.send("terminal.wait", terminal=top, children="all", caller=top, timeout=20)
    assert c.ok("terminal.run", argv=["sh", "-c", "exit 4"], rm=True, name="first", caller=top)["address"] == "t5"
    until(lambda: state(c, "first") == "finished", "the first to end")
    c.ok("terminal.kill", terminal="waited")
    ends = {k["terminal"]: k for k in w.read()["result"]["children"]}
    assert ends["t5"]["exit_code"] == 4 and ends["t4"]["reason"] == "exit", ends
    until(lambda: gone(c, "first") and gone(c, "waited"), "both to go")

    c.ok("terminal.run", argv=["sh", "-c", "exit 6"], rm=True, name="noted", caller=top)
    bc.reads("top", "noted exited (exit 6). It is removed.</bc><CR>")
    until(lambda: gone(c, "noted"), "it to go after the note")

    ends = c.ok("terminal.run", argv=["cat"], rm=True, name="alone")["pid"]
    until(lambda: '"alone"' in bc.saved(), "it to be saved")
    c.close()
    bc.crash()
    os.kill(ends, signal.SIGKILL)
    c = bc.client()
    until(lambda: gone(c, "alone"), "it to go when the next core hears of its end")

    for n in range(10):
        steps = f"{BC} run --bg --rm --no-notify --name b{n} sh -c 'echo out; exit 7' && {BC} wait b{n}"
        done = subprocess.run(["sh", "-c", steps], capture_output=True, text=True, timeout=20, env=bc.env)
        assert '"exit_code":7' in done.stdout, done
        assert "out" in bc("read", f"b{n}"), "the output was given to nobody yet"
    until(lambda: gone(c, "b9"), "it to go although nobody asks", 7)


def a_look_is_no_news(bc):
    c = bc.client()
    top = agent(bc, c, "top")
    agent(bc, c, "seen", caller=top)
    c.ok("terminal.send", terminal="top", text="ask")
    c.ok("terminal.send", terminal="seen", text="die")
    until(lambda: state(c, "seen") == "finished", "it to end")
    assert bc.json("get", "seen")["exit_code"] == 3
    c.ok("terminal.get", terminal="seen", caller=top)
    c.ok("terminal.send", terminal="top", text="rest", force=True)
    c.ok("terminal.run", argv=["false"], name="later", caller=top)
    bc.reads("top", "later exited (exit 1)")
    assert "seen" not in bc("read", "top", "--lines", "100")


def lists_filter_by_labels(bc):
    for name, *labels in (("one", "a=1"), ("two", "a=1", "b=2"), ("three", "a=2")):
        bc("run", "--bg", "--name", name, *[x for text in labels for x in ("--label", text)], "cat")
    names = lambda *how: {t["name"] for t in bc.json("ls", *how)["terminals"]}
    assert names("--label", "a=1") == {"one", "two"} and names("--label", "a=1", "--label", "b=2") == {"two"}
    assert names("--label", "c=1") == set() and len(names()) == 3
    bc("kill", "one")
    listed = bc.json("ls", "--label", "a=1")
    assert [t["name"] for t in listed["terminals"]] == ["two"] and listed["hidden_finished"] == 1
    assert names("--all", "--label", "a=1") == {"one", "two"}


def a_message_ends_a_wait(bc):
    """The agent that waits reads its input only when its call is over, so it must not wait on past a message."""
    c, waiter = bc.client(), bc.client()
    top = agent(bc, c, "top")
    kid = agent(bc, c, "kid", caller=top)
    for name in ("top", "kid"):
        c.ok("terminal.send", terminal=name, text="work")
        until(lambda: c.ok("terminal.get", terminal=name)["status"]["state"] == "working", f"{name} to work")

    def told(caller, **wait):
        waiter.send("terminal.wait", caller=top, **wait)
        c.ok("terminal.send", terminal="top", text="hello", **caller)
        said = waiter.read()["result"]
        assert not said["ended"] and said["reason"] == "message", said
        return said
    assert told({}, terminal="kid")["from"] is None
    assert told({"caller": kid}, terminal="kid")["from"] == kid
    assert told({"caller": kid}, terminal="kid", output="never")["from"] == kid
    said = told({"caller": kid}, children="all")
    assert said["from"] == kid and [(k["terminal"], k["reason"]) for k in said["children"]] == [(kid, "running")], said
    said = told({"caller": kid}, children="any")
    assert said["from"] == kid and said["children"] == [], said

    c.ok("terminal.send", terminal="top", text="before", caller=kid)
    assert c.ok("terminal.wait", terminal="kid", caller=top)["reason"] == "message", "it came before the wait"
    assert c.ok("terminal.wait", terminal="kid", caller=top, timeout=0)["reason"] == "timeout", "one message ends one wait"
    c.ok("terminal.send", terminal="top", text="rest")
    until(lambda: c.ok("terminal.get", terminal="top")["status"]["state"] == "idle", "top to rest")
    waiter.send("terminal.send", terminal="top", text="idle", caller=kid)
    bc.reads("top", "idle</bc>")
    assert c.ok("terminal.wait", terminal="kid", caller=top, timeout=0)["reason"] == "timeout", "an idle agent has read it"

    # The end of the turn in which the child wrote to its parent is no news, so it needs another turn.
    states = {"work": "working", "rest": "idle"}
    for name, text in (("top", "work"), ("kid", "rest"), ("kid", "work"), ("kid", "rest")):
        c.ok("terminal.send", terminal=name, text=text)
        until(lambda: c.ok("terminal.get", terminal=name)["status"]["state"] == states[text], f"{name} to {text}")
    c.ok("terminal.send", terminal="top", text="hello")
    said = c.ok("terminal.wait", children="any", caller=top)
    assert (said["reason"], said["from"], [k["terminal"] for k in said["children"]]) == ("children", None, [kid]), said
    c.ok("terminal.send", terminal="top", text="no news", caller=kid)
    said = c.ok("terminal.wait", children="any", caller=top)
    assert (said["reason"], said["from"], said["children"]) == ("message", kid, []), said


def output_presses_no_keys(bc):
    """Children print commands. A parent that knows pastes gets them inside one; any other gets no output."""
    c = bc.client()
    for name in ("plain", "paste"):
        top = agent(bc, c, name, extra=[name])
        c.ok("terminal.send", terminal=name, text="ask")
        until(lambda: c.ok("terminal.get", terminal=name)["status"]["state"] == "blocked", "the question")
        for n in "ab":
            c.ok("terminal.run", argv=["sh", "-c", "printf 'rm one\\nrm two\\n'"], name=f"{name}-{n}", caller=top)
            until(lambda: state(c, f"{name}-{n}") == "finished", "the child to end")
        c.ok("terminal.send", terminal=name, text="rest", force=True)
        bc.reads(name, "</bc><CR>")
    text = bc("read", "plain", "--lines", "100").replace("\n", "").split("rest<CR>")[1]
    assert text.strip() == "<bc>t2 plain-a exited (exit 0). Read: bc read t2</bc> <bc>t3 plain-b exited (exit 0). Read: bc read t3</bc><CR>", text
    text = bc("read", "paste", "--lines", "100").split("rest")[1]
    assert text.count("rm one") == text.count("rm two") == 2 and text.count("<CR>") == 2, text


def sends_wait_for_the_person(bc):
    c, v = bc.client(), bc.framed()
    agent(bc, c, "agent")
    channel = v.attach("agent")
    v.push(channel, 0, b"half a dr")
    v.shows(channel, b"half a dr")
    assert c.refused("terminal.send", terminal="agent", text="first", timeout=0) == "timeout"
    gone = bc.client()
    gone.send("terminal.send", terminal="agent", text="never")
    gone.send("terminal.keys", terminal="agent", keys=["z"])
    gone.ok("server.status")
    gone.close()
    assert bc.client().refused("terminal.send", terminal="agent", text="late", timeout=0.3) == "timeout"
    c.send("terminal.send", terminal="agent", text="turn")
    v.push(channel, 0, b"aft\r")
    v.shows(channel, b"turn")
    assert c.read()["result"]["ok"]
    text = bc("read", "agent")
    assert "half a draft<CR>turn<CR>" in text and "first" not in text and "late" not in text, text
    v.push(channel, 0, b"more")
    v.shows(channel, b"more")
    assert c.refused("terminal.send", terminal="agent", text="now", force=True, timeout=0) == "timeout", "force is for questions"


def sends_tell_what_came_of_them(bc):
    c, late = bc.client(), bc.client()
    agent(bc, c, "agent")
    agent(bc, late, "deaf")
    late.send("terminal.send", terminal="deaf", text="nothing", wait=True, caller="t1")
    assert c.refused("terminal.send", terminal="agent", text="no", **{"if": "working"}) == "status_mismatch"
    assert c.refused("terminal.send", terminal="agent", text="no", **{"if": "blocked"}) == "invalid_params"
    said = c.ok("terminal.send", terminal="agent", text="turn", wait=True, **{"if": "idle"})
    assert said["started"] and said["status"] == "idle" and said["turn"] == 0, said
    assert said["wait"]["ended"] and said["wait"]["turn"] == 1 and said["wait"]["status"] == "idle", said
    said = c.ok("terminal.send", terminal="agent", text="work", wait=True, timeout=1)
    assert said["started"] and said["wait"]["reason"] == "timeout" and not said["wait"]["ended"], said
    assert bc.json("send", "agent", "more", "--if", "working")["started"]
    assert c.ok("terminal.send", terminal="agent", text="die", wait=True)["wait"]["exit_code"] == 3
    said = late.read()["result"]
    assert said["started"] is False and said["wait"]["reason"] == "not_started", said
    assert c.ok("terminal.wait", terminal="deaf")["reason"] == "status"
    assert c.ok("terminal.wait", terminal="deaf", caller="t1", timeout=0)["reason"] == "timeout", "idle is the word from before the message"
    late.send("terminal.wait", terminal="deaf", caller="t1")
    c.ok("terminal.send", terminal="deaf", text="turn")
    said = late.read()["result"]
    assert (said["reason"], said["turn"]) == ("status", 1), said


def a_status_ends_at_the_prompt(bc):
    """An agent that was killed inside a shell said nothing more, but the shell has its terminal back."""
    c = bc.client()
    c.ok("terminal.run", argv=["sh", "-i"], name="sh")
    with open(f"{bc.root}/agent.py", "w") as f:
        f.write(AGENT)
    c.ok("terminal.send", terminal="sh", text=f"{sys.executable} {bc.root}/agent.py")
    until(lambda: c.ok("terminal.get", terminal="sh")["status"], "the agent to report")
    c.ok("terminal.send", terminal="sh", text="work")
    until(lambda: (c.ok("terminal.get", terminal="sh")["foreground"] or {}).get("name", "").startswith("python"), "the agent to be seen")
    os.kill(c.ok("terminal.get", terminal="sh")["foreground"]["pid"], signal.SIGKILL)
    said = c.ok("terminal.wait", terminal="sh", timeout=5)
    assert (said["reason"], said["turn"], said["status"]) == ("status", 1, None), said
    assert c.ok("terminal.get", terminal="sh")["state"] == "live"



def a_note_has_the_last_lines_that_say_something(bc):
    """A program that does not know pastes would take each line as a command, so it hears only of the end."""
    c = bc.client()
    prints = ["sh", "-c", "for i in $(seq 25); do echo line$i; echo; done"]
    for name, extra in (("knows", ("paste",)), ("plain", ())):
        top = agent(bc, c, name, extra=extra)
        c.ok("terminal.run", argv=prints, name=f"for-{name}", parent=top)
        bc.reads(name, f"for-{name} exited (exit 0)")
    until(lambda: "line25" in bc("read", "knows", "--lines", "200"), "the last lines")
    text = bc("read", "knows", "--lines", "200")
    assert "Last lines:" in text and "line6" in text and "line5" not in text, text
    assert "line" not in bc("read", "plain", "--lines", "200").replace("--lines", "")


SCENARIOS = [a_note_has_the_last_lines_that_say_something, 
    children_end_with_their_parent, orphans_end_after_a_crash, parents_wait_for_children, parents_hear_of_children, finished_ones_can_go, a_look_is_no_news, lists_filter_by_labels, a_message_ends_a_wait, output_presses_no_keys,
    sends_wait_for_the_person, sends_tell_what_came_of_them, a_status_ends_at_the_prompt,
]
