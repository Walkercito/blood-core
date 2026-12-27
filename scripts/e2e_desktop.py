"""The graphical session that a new program gets. A false `busctl` says which one it is."""
import os
import signal
import time

from e2e_keep import has_a_shell, kept
from e2e_logout import systemd
from e2e_restart import variables
from harness import Bc, linux_only, until

NAMES = "SSH_AUTH_SOCK", "XDG_CURRENT_DESKTOP", "OTHER", "INVOCATION_ID"


def session(root, *pairs):
    with open(f"{root}/new", "w") as f:
        f.write(f"as {len(pairs)} " + " ".join(f'"{one}"' for one in pairs))
    os.rename(f"{root}/new", f"{root}/environment")


def asked(root):
    try:
        with open(f"{root}/asked") as f:
            return len(f.readlines())
    except FileNotFoundError:
        return 0


def desk(bc):
    root = systemd(bc)
    bc.env = {**bc.env, "SHELL": "/bin/sh", "SSH_AUTH_SOCK": "/old", "XDG_CURRENT_DESKTOP": "old", "OTHER": "core", "INVOCATION_ID": "1"}
    bc("server", "start")
    return root


def a_program_gets_the_session_of_now(bc):
    root = desk(bc)
    assert asked(root) == 0, "nobody asks before a program starts"
    session(root, "SSH_AUTH_SOCK=/new", "OTHER=systemd")
    assert variables(bc, "seen", *NAMES) == ["/new", "old", "core", "none"]
    show = 'echo "$SSH_AUTH_SOCK $XDG_CURRENT_DESKTOP $OTHER ${INVOCATION_ID-none}"'
    assert bc("exec", "--", "sh", "-c", show) == "/new old core none\n"
    assert bc("exec", "--env", "SSH_AUTH_SOCK=/mine", "--", "sh", "-c", show) == "/mine old core none\n", "the request goes first"
    session(root, "SSH_AUTH_SOCK=/third", "XDG_CURRENT_DESKTOP=third")
    until(lambda: bc("exec", "--", "sh", "-c", show) == "/third third core none\n", "the next session")
    session(root, "SSH_AUTH_SOCK=/bad")
    with open(f"{root}/environment", "a") as f:
        f.write(" more")
    time.sleep(1.1)
    assert bc("exec", "--", "sh", "-c", show) == "/third third core none\n", "a bad answer changes nothing"
    before = asked(root)
    for _ in range(5):
        bc("exec", "--", "true")
    assert asked(root) <= before + 1, "a burst shares one answer"


def a_kept_terminal_gets_the_session_of_now(bc):
    root = desk(bc)
    session(root, "SSH_AUTH_SOCK=/new")
    first = kept(bc, "k")
    session(root, "SSH_AUTH_SOCK=/next")
    os.kill(first["pid"], signal.SIGKILL)
    has_a_shell(bc, "k", first["pid"])
    bc("send", "k", 'echo "<$SSH_AUTH_SOCK>"')
    bc.reads("k", "</next>")


def a_silent_systemd_holds_only_the_start(bc):
    root = desk(bc)
    session(root, "SSH_AUTH_SOCK=/new")
    open(f"{root}/slow", "w").close()
    c, gone = bc.client(), bc.client()
    c.ok("hello")
    gone.ok("hello")
    gone.send("terminal.run", argv=["cat"], name="left", cwd=bc.root)
    first = c.send("terminal.run", argv=["cat"], name="late", cwd=bc.root)
    taken = c.send("terminal.run", argv=["cat"], name="taken", cwd=bc.root)
    until(lambda: asked(root) == 1, "the question")
    began = time.monotonic()
    assert bc.json("ls")["terminals"] == [], "others get their answer"
    assert time.monotonic() - began < 0.5
    gone.close()
    c.send("$/cancelRequest", id=taken)
    said = until(lambda: (m := c.read()).get("id") == first and m, "the start after 1 s")
    assert said["result"]["name"] == "late", said
    assert [t["name"] for t in bc.json("ls")["terminals"]] == ["late"], "nothing starts for one that left or took it back"


def a_stop_answers_a_start_that_waits(bc):
    for word in ("stop", "restart"):
        with Bc() as other:
            root = desk(other)
            open(f"{root}/slow", "w").close()
            c = other.client()
            c.ok("hello")
            asked_for = c.send("terminal.run", argv=["cat"], cwd=other.root)
            until(lambda: asked(root) == 1, "the question")
            other("server", word)
            said = c.read()
            assert said["id"] == asked_for and said["error"]["data"]["kind"] == "unavailable", said


SCENARIOS = [linux_only("it has no systemd")(one) for one in (a_program_gets_the_session_of_now, a_kept_terminal_gets_the_session_of_now, a_silent_systemd_holds_only_the_start,
    a_stop_answers_a_start_that_waits)]
