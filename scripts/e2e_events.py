"""Keys, interrupt, events and waiting for output."""
import json
import subprocess
import time

from e2e_viewers import program
from harness import BC, DATA, until

KEYS = r"""
import os, sys, tty
tty.setraw(0)
os.write(1, b"\x1b[?1hready ")
while True: os.write(1, repr(os.read(0, 100)).encode())
"""
REPORTS = r"""
import os, sys, tty
tty.setraw(0)
def say(state): os.write(1, b"\x1b]7501;state=" + state + b"\x1b\\")
say(b"working"); os.write(1, b"busy")
while True:
    if os.read(0, 1) == b"\x1b" and sys.argv[1] == "obeys": say(b"idle")
"""
DEAF = "import signal, time; signal.signal(signal.SIGINT, signal.SIG_IGN); print('deaf', flush=True); time.sleep(60)"
TITLES = r"""
import sys
input()
for i in range(20000): sys.stdout.write(f"\x1b]2;{'title ' * 20}{i}\x07")
print("done", flush=True); input()
"""


def keys_and_interrupt(bc):
    bc("run", "--bg", "--name", "keys", *program(KEYS))
    bc.reads("keys", "ready")
    assert bc.json("keys", "keys", "ctrl+x", "UP", "a", "esc", "enter")["turn"] == 0
    bc.reads("keys", r"b'\r'")
    shown = bc("read", "keys").replace("\n", "")
    assert shown.replace("'b'", "") == r"ready b'\x18\x1bOAa\x1b\r'", shown
    c = bc.client()
    assert c.refused("terminal.keys", terminal="keys", keys=["a", "nokey"]) == "invalid_params"
    assert c.refused("terminal.keys", terminal="keys", keys=["a", "f35"]) == "invalid_params"
    assert c.refused("terminal.keys", terminal="keys", keys=[]) == "invalid_params"
    assert bc("read", "keys").replace("\n", "") == shown

    bc("run", "--bg", "--name", "sleep", "sleep", "60")
    assert bc.json("interrupt", "sleep") == {"key": "ctrl+c", "outcome": "exited"}
    assert "finished" in bc("interrupt", "sleep", code=11)
    bc("run", "--bg", "--name", "deaf", *program(DEAF))
    bc.reads("deaf", "deaf")
    assert c.ok("terminal.interrupt", terminal="deaf", timeout=0.2)["outcome"] == "unknown"
    for name, outcome in (("obeys", "stopped"), ("ignores", "still_working")):
        bc("run", "--bg", "--name", name, *program(REPORTS), name)
        bc.reads(name, "busy")
        said = c.ok("terminal.interrupt", terminal=name, timeout=5 if name == "obeys" else 0.2)
        assert said == {"key": "esc", "outcome": outcome}, said


def only_an_escape_holds_the_next_key_up(bc):
    """An Escape and the key right behind it would be that key with Alt."""
    c = bc.client()
    c.ok("terminal.run", argv=["cat"], name="cat")

    def took(*keys):
        began = time.monotonic()
        for key in keys:
            c.ok("terminal.keys", terminal="cat", keys=[key])
        return time.monotonic() - began

    assert min(took(*"abcdefgh") for _ in range(3)) < 0.8
    assert took("esc", "a") >= 0.14


def events_tell_what_happened(bc):
    c, all_, some = bc.client(), bc.client(), bc.client()
    c.ok("terminal.run", argv=["cat"], name="old")
    first = all_.ok("events.subscribe")
    assert first["channel"] is None and [t["address"] for t in first["terminals"]] == ["t1"]
    assert some.ok("events.subscribe", labels={"team": "a"})["terminals"] == []
    assert some.refused("events.subscribe", terminal="nope") == "not_found"

    c.ok("terminal.run", argv=["sh", "-c", r"printf '\033]7501;state=working\033\\\033]2;hi\007'; exit 3"], name="new", wait=True)
    c.ok("terminal.label", terminal="old", labels={"team": "a"})
    c.ok("terminal.label", terminal="old", labels={"team": ""})
    c.ok("terminal.rm", terminal="new")
    seen = []
    while not seen or seen[-1]["type"] != "removed":
        said = all_.read()
        assert said["method"] == "event", said
        seen.append(said["params"])
    assert [e["seq"] for e in seen] == list(range(first["seq"] + 1, first["seq"] + 1 + len(seen)))
    kinds = [e["type"] for e in seen]
    assert kinds == ["created", "status", "title", "turn", "status", "finished", "labels", "labels", "removed"], kinds
    assert seen[0]["data"]["name"] == "new" and seen[1]["data"]["status"]["state"] == "working" and seen[4]["data"]["status"] is None
    assert seen[5]["data"]["exit_code"] == 3 and seen[2]["data"] == {"title": "hi"}
    known, gone = some.read()["params"], some.read()["params"]
    assert known["data"]["record"]["address"] == "t1" and gone["data"] == {"labels": {}}, (known, gone)

    follow = subprocess.Popen([BC, "events", "--terminal", "old"], stdout=subprocess.PIPE, env=bc.env)
    assert json.loads(follow.stdout.readline())["terminals"][0]["name"] == "old"
    c.ok("terminal.label", terminal="old", labels={"a": "b"})
    assert json.loads(follow.stdout.readline())["params"]["data"]["labels"] == {"a": "b"}
    follow.kill()
    follow.wait()


def slow_subscriber_gets_a_new_snapshot(bc):
    bc.env["BC_HEARTBEAT_MS"] = "200"
    c, v = bc.client(), bc.framed()
    c.ok("terminal.run", argv=program(TITLES), name="titles")
    channel = v.ok("events.subscribe")["channel"]
    c.ok("terminal.send", terminal="titles", text="")
    bc.reads("titles", "done")
    def title_of(line):
        params = line["params"]
        return (params["terminals"][0] if line["method"] == "missed" else params.get("data") or {}).get("title") or ""

    text, lines = b"", []
    while not lines or lines[-1]["method"] != "heartbeat" or not any(title_of(line).endswith(" 19999") for line in lines):
        kind, payload = v.read(channel)
        assert kind == DATA
        text += payload
        lines = [json.loads(line) for line in text.splitlines()] if text.endswith(b"\n") else []
        assert len(text) < 1_000_000, "it got all of them"
    told = [line for line in lines if title_of(line)]
    ahead = {line["params"]["seq"] - int(title_of(line).split()[-1]) for line in told if title_of(line) != "titles"}
    assert len(ahead) == 1, "a snapshot of another moment"
    missed = [(before, now) for before, now in zip(lines, lines[1:]) if now["method"] == "missed"]
    assert missed and all(now["params"]["seq"] > before["params"]["seq"] + 1 for before, now in missed)
    assert title_of(told[-1]).endswith(" 19999"), "the newest title is not the last word"
    seq = lines[-1]["params"]["seq"]
    assert seq == told[-1]["params"]["seq"], lines[-1]
    c.ok("terminal.label", terminal="titles", labels={"a": "b"})
    while (after := json.loads(v.read(channel)[1]))["method"] == "heartbeat":
        pass
    assert after["params"]["seq"] == seq + 1


def wait_for_output(bc):
    c, w = bc.client(), bc.client()
    c.ok("terminal.run", argv=["sh", "-c", r"stty -echo; echo two three; read x; printf 'two \033[1mth'; read x; echo ree; read x"], name="says")
    bc.reads("says", "two three")
    w.send("terminal.wait", terminal="says", output="two three", timeout=10)
    asked = w.next
    assert w.ok("server.status")
    v = bc.framed()
    channel = v.attach("says")
    v.push(channel, DATA, b"\n")
    v.shows(channel, b"\x1b[1mth")
    assert w.ok("server.status")
    v.push(channel, DATA, b"\n")
    said = w.read()
    assert said["id"] == asked and said["result"]["reason"] == "output", said
    w.send("terminal.wait", terminal="says", output="never")
    assert w.next and w.sock
    until(lambda: bc("read", "says").count("three") >= 1, "the output")
    v.push(channel, DATA, b"\n")
    assert w.read()["result"]["reason"] == "exit"
    assert c.refused("terminal.wait", terminal="says", output="") == "invalid_params"
    bc("run", "--bg", "--name", "later", "sh", "-c", "read x; echo now; exec cat")
    assert bc.json("wait", "later", "--output", "now", "--timeout", "0")["reason"] == "timeout"


def a_run_misses_nothing_of_its_output(bc):
    """`run --output` waits from the first byte, so a program that prints at once is not too fast for it."""
    for n in range(20):
        said = bc.json("run", "--output", "ready", "--name", f"web{n}", "sh", "-c", "echo ready; exec cat")
        assert said["reason"] == "output" and bc.json("get", said["terminal"])["name"] == f"web{n}", said
        bc("kill", f"web{n}")
    said = bc.json("run", "--output", "never", "sh", "-c", "exit 3")
    assert (said["reason"], said["exit_code"]) == ("exit", 3), said
    assert bc.json("run", "--output", "never", "--timeout", "1", "--name", "slow", "cat")["reason"] == "timeout"
    assert bc.json("get", "slow")["state"] == "live"
    c = bc.client()
    count = len(c.ok("terminal.list", all=True)["terminals"])
    for wrong in ({"output": ""}, {"output": "x", "wait": True}, {"output": "x" * (1 << 20) + "x"}):
        assert c.refused("terminal.run", argv=["cat"], **wrong) == "invalid_params"
    assert c.refused("terminal.run", argv=["/nope"], output="x") == "spawn_failed"
    assert len([t for t in c.ok("terminal.list", all=True)["terminals"] if t["state"] == "live"]) == 1 and count == len(c.ok("terminal.list", all=True)["terminals"])


SCENARIOS = [keys_and_interrupt, only_an_escape_holds_the_next_key_up, events_tell_what_happened, slow_subscriber_gets_a_new_snapshot, wait_for_output, a_run_misses_nothing_of_its_output]
