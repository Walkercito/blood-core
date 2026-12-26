"""What a person was typing, and what others type or stop meanwhile."""

import time

from e2e_viewers import program
from harness import DATA, until

RAW = r"""
import os, sys, tty
tty.setraw(0)
print("ready", flush=True)
while True: os.write(1, repr(os.read(0, 1)).encode())
"""


def typed(bc, view, channel, text):
    """Types `text` as a person, and returns when the program has it."""
    before = bc("read", "t").count("b'")
    view.push(channel, DATA, text)
    until(lambda: bc("read", "t").count("b'") >= before + len(text), "the person's keys")


def sent_after(bc, text):
    began = time.monotonic()
    bc("send", "t", text)
    return time.monotonic() - began


def begin(bc, draft_ms):
    bc.env.update(BC_QUIET_MS="300", BC_DRAFT_MS=str(draft_ms), BC_STARTED_MS="100")
    bc("run", "--bg", "--name", "t", *program(RAW))
    bc.reads("t", "ready")


def a_draft_outlives_a_restart(bc):
    begin(bc, 3000)
    view = bc.framed()
    typed(bc, view, view.attach("t"), b"draft")
    began = time.monotonic()
    time.sleep(1)
    bc("server", "restart")
    sent_after(bc, "x")
    held = time.monotonic() - began
    assert 2.7 < held < 3.9, f"the draft held a message for {held} s"
    view = bc.framed()
    typed(bc, view, view.attach("t"), b"zzz")
    bc("server", "restart")
    with open(f"{bc.state}/state.json") as f:
        assert "person" not in f.read(), "what a person types is on disk"
    view = bc.framed()
    typed(bc, view, view.attach("t"), b"\r")
    assert sent_after(bc, "y") < 1.5, "the draft was sent, but still held a message"


def keys_of_others_end_a_draft(bc):
    begin(bc, 6000)
    view = bc.framed()
    channel = view.attach("t")
    for key, ends in (("enter", True), ("ctrl+c", True), ("ctrl+u", True), ("a", False)):
        typed(bc, view, channel, b"draft")
        bc("keys", "t", key)
        typed(bc, view, channel, b"\x1b[A")
        held = sent_after(bc, "x")
        assert held < 2.5 if ends else held > 4, (key, held)


def a_shell_that_has_its_terminal_back_was_stopped(bc):
    """With a prompt and without one: nothing in the output says that the job is gone."""
    for name, prompt in (("loud", "$ "), ("silent", "")):
        c = bc.client()
        c.ok("terminal.run", argv=["sh", "-i"], name=name, env={"PS1": prompt, "ENV": "/dev/null"})
        bc("send", name, "sleep 100")
        until(lambda: (bc.json("get", name).get("foreground") or {}).get("name") == "sleep", "the job")
        assert bc.json("interrupt", name, "--timeout", "5") == {"key": "ctrl+c", "outcome": "stopped"}
        assert bc.json("interrupt", name, "--timeout", "0.2")["outcome"] == "unknown", "no job to stop"


SCENARIOS = [a_draft_outlives_a_restart, keys_of_others_end_a_draft, a_shell_that_has_its_terminal_back_was_stopped]
