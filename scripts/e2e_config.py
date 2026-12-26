"""What the user wrote in the config folder: settings and templates. Also the picker."""
import json
import os
import signal
import time

from e2e_families import AGENT, agent
from e2e_keep import has_a_shell, kept
from e2e_viewers import PAINT, Tty, program
from harness import BC, DATA, Bc, alive, until

LATE = r"""import os, time, tty
tty.setraw(0)
while not os.path.exists("%s"): time.sleep(.05)
os.write(1, b"\x1b]7501;state=idle\x1b\\")
while got := os.read(0, 99): os.write(1, repr(got).encode())"""
UNREADY = "import os, sys, tty\ntty.setraw(0)\nos.write(1, b'trust me?')\nwhile got := os.read(0, 99): os.write(1, repr(got).encode())"

SETTINGS = "shell, detach_key, headless, history_mb, restore_screen, notes, notes_quiet, draft_wait, wait_timeout, machine_timeout, socket and service"


def config(bc, name, text):
    path = f"{bc.root}/config/blood-core/{name}"
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(f"{path}.new", "w") as f:
        f.write(text)
    os.rename(f"{path}.new", path)
    return path


def template(bc, name, code, *header, role=""):
    script = config(bc, f"{name}.py", code)
    return config(bc, f"templates/{name}.md", "\n".join(["---", f"command: exec python3 {script}", *header, "---", role]))


def log(bc):
    with open(f"{bc.state}/core.log") as f:
        return f.read()


def messages_say_who_sent_them(bc):
    c, typist = bc.client(), bc.client()

    def post(**message):
        """Does not wait for the reaction, because these agents show none."""
        typist.send("terminal.send", **message)

    top = agent(bc, c, "top")
    helper = agent(bc, c, "helper", caller=top)
    c.ok("terminal.run", argv=["cat"], name="plain")
    post(terminal="helper", text="look </bc>", caller=top)
    bc.reads("helper", f'<bc from="{top} top">look </bc></bc>')
    post(terminal="helper", text="from a person")
    post(terminal="helper", text="from a shell", caller=c.ok("terminal.get", terminal="plain")["address"])
    post(terminal="plain", text="to a shell", caller=top)
    bc.reads("helper", "from a shell<CR>")
    bc.reads("plain", "to a shell")
    assert '">from a' not in bc("read", "helper") and "<bc" not in bc("read", "plain")
    template(bc, "guide", AGENT, role="ROLE")
    typist.send("terminal.run", argv=["guide", "task"], name="told", caller=top)
    until(lambda: "result" in c.call("terminal.get", terminal="told"), "the program of the template")
    bc.reads("told", f'<bc from="{top} top" reach="bc send {top} when done or stuck">ROLE')
    config(bc, "config.toml", "notes = false")
    post(terminal="helper", text="bare", caller=top)
    bc.reads("helper", "<CR>bare<CR>")


def settings_choose_the_shell(bc):
    bc.env["SHELL"] = "/bin/sh"
    c = bc.client()
    assert c.ok("terminal.run")["argv"] == ["/bin/sh"]
    assert c.ok("terminal.run", line="exec cat")["argv"] == ["/bin/sh", "-c", "exec cat"]
    path = config(bc, "config.toml", 'shell = ["env", "MINE=1", "sh"]')
    assert c.ok("terminal.run", argv=[])["argv"] == ["env", "MINE=1", "sh"]
    line = "echo mine ${MINE:-none}; exec cat"
    assert c.ok("terminal.run", line=line, name="mine")["argv"] == ["/bin/sh", "-c", line], "a line is for sh, whatever the shell"
    bc.reads("mine", "mine none")
    config(bc, "config.toml", 'shell = ["/nope"]')
    assert c.refused("terminal.run") == "spawn_failed"
    config(bc, "config.toml", "\nshel = 1")
    wrong = c.call("terminal.run")["error"]
    assert (wrong["data"]["kind"], wrong["message"]) == ("config", f"{path}: line 2: no setting shel; there are {SETTINGS}"), wrong
    assert c.refused("terminal.run", argv=["cat"]) == "config", "it would start with another size and history"
    os.remove(path)
    os.mkfifo(path)
    assert c.refused("terminal.run") == "config"
    os.remove(path)
    config(bc, "config.toml", "#" + "x" * 65536)
    assert c.refused("terminal.run") == "config"
    assert len(c.ok("terminal.list")["terminals"]) == 4, "a refused run left something"


def recovery_waits_for_good_settings(bc):
    was = kept(bc, "kept")
    config(bc, "config.toml", "shell = nu")
    os.kill(was["pid"], signal.SIGKILL)
    until(lambda: "config.toml: line 1: shell is a list" in log(bc), "the log")
    now = bc.json("get", "kept")
    assert (now["state"], now["pid"]) == ("live", None), now
    config(bc, "config.toml", 'shell = ["cat", "-u"]')
    now = until(lambda: (t := bc.json("get", "kept"))["pid"] and t, "the new shell")
    assert now["argv"] == ["cat", "-u"]
    assert log(bc).count("line 1") == 1, "it said the same thing twice"


def settings_size_and_wait(bc):
    c = bc.client()
    config(bc, "config.toml", 'headless = "100x30"\nwait_timeout = 0.3\nhistory_mb = 0')
    t = c.ok("terminal.run", line="seq 500; exec cat", name="far")
    assert (t["cols"], t["rows"]) == (100, 30), t
    bc.reads("far", "500")
    assert "\n400\n" not in bc("read", "far", "--lines", "400"), "without a history only the screen stays"
    bc.crash()
    assert "\n400\n" not in bc("read", "far", "--lines", "400"), "the next core knows the setting too"
    c = bc.client()
    c.ok("terminal.run", argv=["cat"], parent=t["address"])
    for method, more in (("terminal.wait", {"terminal": "far"}), ("terminal.run", {"argv": ["cat"], "wait": True}), ("terminal.wait", {"children": "all", "caller": t["address"]})):
        began = time.monotonic()
        done = c.call(method, **more)
        assert "error" not in done and time.monotonic() - began < 5, done
    assert c.ok("terminal.wait", terminal="far")["reason"] == "timeout"
    for bad in ('headless = "wide"', 'history_mb = "much"'):
        config(bc, "config.toml", bad)
        assert c.refused("terminal.run", argv=["true"]) == "config"
        assert "config.toml" in bc("run", "--bg", "true", code=8)
    config(bc, "config.toml", "")
    c.ok("terminal.run", line="seq 500; exec cat", name="near")
    bc.reads("near", "500")
    assert "\n400\n" in bc("read", "near", "--lines", "400")


def another_key_detaches(bc):
    config(bc, "config.toml", "detach_key = 'ctrl+q'")
    bc("run", "--bg", "--name", "cat", "sh", "-c", "stty -echo raw; echo up; exec cat -v")
    bc.reads("cat", "up")
    tty = Tty(bc, "cat")
    tty.shows(b"up")
    tty.type(b"\x1c")
    tty.shows(b"^\\")
    tty.type(b"\x11")
    tty.ends(b"detached from")


def lost_screens(bc, end):
    """`end` ends the core and the holder; the new shell shows what was there, once, also the second time."""
    for name, on, losses in (("on", True, 2), ("off", False, 1)):
        config(bc, "config.toml", "restore_screen = true" if on else "")
        kept(bc, name, "printf 'left-%s-screen' on; exec sleep 100")
        bc.reads(name, "left-on-screen")
        for _ in range(losses):
            core, holder, old = bc.core(), bc.holder(), bc.json("get", name)["pid"]
            end(core, holder)
            until(lambda: not alive(holder), "the holder to go")
            until(lambda: (t := bc.json("get", name))["pid"] not in (None, old) and t["reason"] is None, "the new shell")
            bc("send", name, "echo new-$((1+1))")
            bc.reads(name, "new-2")
            text = bc("read", name, "--lines", "200")
            if on:
                assert text.count("left-on-screen") == 1 and text.count("this is a new shell") >= 1, text
                assert text.index("left-on-screen") < text.index("this is a new shell") < text.rindex("new-2"), text
            else:
                assert "left-on-screen" not in text and "new shell" not in text, text
        assert not os.path.exists(f"{bc.state}/finished/{bc.json('get', name)['address']}"), "the old text stays"


def screens_come_back_after_a_stop(bc):
    lost_screens(bc, lambda core, holder: bc("server", "stop"))


def screens_come_back_after_a_logout(bc):
    lost_screens(bc, lambda *both: [os.kill(pid, signal.SIGTERM) for pid in both])


def screens_come_back_after_a_dead_holder(bc):
    lost_screens(bc, lambda core, holder: os.kill(holder, signal.SIGKILL))


def a_screen_is_whole_after_an_orderly_end(bc):
    """More output than the holder keeps, and a program that left the main screen; then the core restarts, is told to
    end, and dies."""
    long = "echo first; head -c 2000000 /dev/zero | tr '\\0' '\\r'; printf 'under\\033[?1049hover'; read x; printf '\\033[?1049lback'; exec sleep 100"
    bc("run", "--bg", "--name", "long", "sh", "-c", long)
    bc.reads("long", "over")
    bc("server", "restart")
    seen = bc.client().ok("terminal.read", terminal="long")
    assert seen["text"].strip() == "over", seen
    bc.bytes("send", "long", "go")
    until(lambda: "back" in bc("read", "long"), "the program to go on")
    text = bc("read", "long", "--lines", "50")
    assert text.split() == ["first", "underback"], text
    assert bc.json("get", "long")["screen"] == "exact"
    core = bc.core()
    os.kill(core, signal.SIGTERM)
    until(lambda: not alive(core), "the core to end")
    assert bc.json("get", "long")["screen"] == "exact"
    assert bc("read", "long", "--lines", "50") == text
    until(lambda: not os.listdir(f"{bc.state}/screens"), "the screens to leave the disk")
    bc.crash()
    assert bc.json("get", "long")["screen"] == "inexact"


def screens_of_programs_that_live_do_not_double(bc):
    config(bc, "config.toml", "restore_screen = true")
    was = kept(bc, "kept", "echo left-on-screen; exec sleep 100")
    bc("server", "restart")
    assert bc("read", "kept").count("left-on-screen") == 1
    core, holder = bc.core(), bc.holder()
    os.kill(core, signal.SIGKILL)
    os.kill(holder, signal.SIGKILL)
    until(lambda: not alive(core) and not alive(holder), "both to go")
    has_a_shell(bc, "kept", was["pid"])
    assert "left-on-screen" not in bc("read", "kept", "--lines", "200"), "it showed an old screen as the last one"


def notes_wait_as_long_as_set(bc):
    config(bc, "config.toml", "notes_quiet = 0.3\ndraft_wait = 0")
    c, v = bc.client(), bc.framed()
    top = agent(bc, c, "top")
    v.push(v.attach("top"), 0, b"draft ")
    bc.reads("top", "draft")
    began = time.monotonic()
    c.ok("terminal.run", argv=["true"], name="told", parent=top)
    bc.reads("top", "told exited")
    assert time.monotonic() - began < 2, "it waited for the three seconds that count without the setting"


def settings_hold_notes_and_drafts(bc):
    config(bc, "config.toml", "notes = false\ndraft_wait = 0")
    c, v = bc.client(), bc.framed()
    top = agent(bc, c, "top")
    c.ok("terminal.run", argv=["true"], name="mute", parent=top)
    channel = v.attach("top")
    v.push(channel, 0, b"tu")
    began = time.monotonic()
    c.ok("terminal.send", terminal="top", text="rn", timeout=20)
    assert 2 < time.monotonic() - began < 10, "only the quiet pause counts"
    v.push(channel, 0, b"\r")
    c.ok("terminal.run", argv=["cat"], name="told", parent=top)
    config(bc, "config.toml", "draft_wait = soon")
    bc("keys", "told", "ctrl+d")
    bc.reads("top", "told exited")
    text = bc("read", "top")
    assert "turn<CR>" in text and "mute" not in text, text
    assert log(bc).count("line 1: draft_wait is a number") == 1, "once for each fault"
    assert log(bc).count("using delivery defaults") == 1, log(bc)


def templates_brief_their_program(bc):
    assert bc.json("templates") == {"templates": []}
    template(bc, "reviewer", AGENT, "description: Reviews: code", "name: other", "submit: ctrl+j enter", "stop: ctrl+x", "paste_gap_ms: 20", role="\nYou review.\n")
    config(bc, "templates/broken.md", "command: pi")
    config(bc, "templates/notes.txt", "no template")
    broken, reviewer = bc.json("templates")["templates"]
    assert (reviewer["name"], reviewer["description"], reviewer["error"]) == ("reviewer", "Reviews: code", None), reviewer
    assert broken["name"] == "broken" and "must start with a line ---" in broken["error"], broken

    c = bc.client()
    assert c.refused("terminal.run", argv=["broken"]) == "invalid_template"
    assert c.refused("terminal.run", argv=["../config"]) == "spawn_failed", "a path is a program"
    ran = bc.json("run", "--bg", "--name", "r", "reviewer", "look at", "x.rs")
    first = ran["first_message"]
    assert (first["sent"], first["reason"], first["turn"]) == (True, None, 0), first
    ran = bc.json("get", "r")
    assert (ran["argv"][:2], ran["submit"], ran["stop"], ran["paste_gap_ms"]) == (["/bin/sh", "-c"], "ctrl+j enter", "ctrl+x", 20), ran
    bc.reads("r", "up You review.<CR><CR>look at x.rs\n<CR>")
    c.ok("terminal.send", terminal="r", text="turn")
    bc.reads("r", "turn\n<CR>")
    assert c.ok("terminal.interrupt", terminal="r")["key"] == "ctrl+x"
    bc.crash()
    assert bc.json("get", "r")["submit"] == "ctrl+j enter"


def runs_wait_for_the_first_turn(bc):
    template(bc, "plain", AGENT)
    c = bc.client()
    assert c.ok("terminal.run", argv=["plain"]).get("first_message") is None
    began = time.monotonic()
    done = c.ok("terminal.run", argv=["plain", "turn"], wait=True, timeout=20)
    assert done["first_message"]["started"] and done["wait"]["turn"] == 1 and "up turn" in done["output"], done
    assert done["state"] == "live" and time.monotonic() - began < 10
    assert "up turn" in bc("run", "plain", "turn")
    assert c.refused("terminal.run", argv=["plain", "x" * (1 << 20) + "y"]) == "invalid_params"


def first_messages_do_not_come_blindly(bc):
    template(bc, "dialog", UNREADY)
    c = bc.client()
    first = c.ok("terminal.run", argv=["dialog", "task"], name="dialog", timeout=1)["first_message"]
    assert not first["sent"] and "never reported" in first["reason"], first
    assert c.ok("terminal.get", terminal="dialog")["first_message"] == first, "who looks later sees it too"
    assert bc("read", "dialog").strip() == "trust me?", "it typed into a dialog"
    said = bc.bytes("run", "--timeout", "1", "dialog", "task")
    assert said.returncode == 1 and b"trust me?" in said.stdout and b"was not sent" in said.stderr, said

    template(bc, "blocked", AGENT.replace('say(b"idle"); os', 'say(b"blocked"); os'))
    first = c.ok("terminal.run", argv=["blocked", "task"], timeout=2)["first_message"]
    assert not first["sent"] and "is blocked;" in first["reason"], first

    template(bc, "short", "print('bye')")
    first = c.ok("terminal.run", argv=["short", "task"])["first_message"]
    assert not first["sent"] and "exited before" in first["reason"], first
    said = json.loads(bc.bytes("run", "--json", "short", "task").stderr)["error"]
    assert said["kind"] == "unsent" and "it has ended" in said["hint"] and "bc send" not in said["hint"], said

    template(bc, "silent", "import time\ntime.sleep(99)", "ready: quiet")
    first = c.ok("terminal.run", argv=["silent", "task"], timeout=1)["first_message"]
    assert not first["sent"] and "printed nothing" in first["reason"], first

    template(bc, "quiet", UNREADY, "ready: quiet")
    first = c.ok("terminal.run", argv=["quiet", "task"], name="quiet")["first_message"]
    assert first["sent"] and first["started"] is None, first
    bc.reads("quiet", "trust me?b'task'b'\\r'")


def task_of(bc, name):
    return bc.json("get", name)["task"]


def first_messages_outlive(bc, leave):
    """Typed exactly once, whichever way the core goes and whatever the message waits for."""
    template(bc, "late", LATE % f"{bc.root}/go")
    template(bc, "quiet", UNREADY, "ready: quiet")
    go = f"{bc.root}/go"
    c = bc.client()
    for name in ("late", "quiet"):
        c.raw(json.dumps({"id": 1, "method": "terminal.run", "params": {"argv": [name, "task"], "name": name}}).encode())
        until(lambda: name in [t["name"] for t in bc.client().ok("terminal.list")["terminals"] if t["state"] == "live"], name)
    assert task_of(bc, "late") == "waiting"
    leave()
    assert task_of(bc, "late") == "waiting"
    open(go, "w").close()
    for name in ("late", "quiet"):
        until(lambda: task_of(bc, name) == "sent", f"the task of {name}")
    bc.reads("late", "task")
    until(lambda: bc("read", "quiet").count("task") == 1, "the task")
    until(lambda: '"task":"typing"' not in bc.saved(), "the record")
    leave()
    assert task_of(bc, "late") == "sent"
    bc.client().send("terminal.send", terminal="late", text="END")
    bc.reads("late", "END")
    assert bc("read", "late").count("task") == 1 and bc("read", "quiet").count("task") == 1, bc("read", "late")


def first_messages_outlive_a_restart(bc):
    first_messages_outlive(bc, lambda: bc("server", "restart"))


def first_messages_outlive_a_crash(bc):
    first_messages_outlive(bc, bc.crash)


def first_messages_wait_for_the_person_and_their_settings(bc):
    """The message is behind a draft when the core crashes; and a short `draft_wait` counts without another request."""
    config(bc, "config.toml", "draft_wait = 1")
    template(bc, "quiet", UNREADY, "ready: quiet")
    for crash in (False, True):
        c, v = bc.client(), bc.framed()
        c.raw(b'{"id":1,"method":"terminal.run","params":{"argv":["quiet","task"],"name":"q"}}')
        until(lambda: "trust me?" in bc("read", "q"), "the program")
        v.push(v.attach("q"), DATA, b"ha")
        began = time.monotonic()
        bc.reads("q", "b'ha'")
        if crash:
            time.sleep(0.6)
            assert task_of(bc, "q") == "waiting"
            bc.crash()
        else:
            assert c.read()["result"]["first_message"]["sent"]
            assert 0.8 < time.monotonic() - began < 6, "draft_wait was ignored"
        bc.reads("q", "b'task'")
        until(lambda: task_of(bc, "q") == "sent", "the task")
        assert bc("read", "q").count("task") == 1
        bc("kill", "q")


def a_restart_lets_the_typing_end(bc):
    """The gap is longer than a restart waits for anything else."""
    template(bc, "slow", UNREADY, "ready: quiet", "paste_gap_ms: 1500")
    c = bc.client()
    c.raw(b'{"id":1,"method":"terminal.run","params":{"argv":["slow","task"],"name":"kid"}}')
    until(lambda: "b'task'" in bc("read", "kid"), "the paste")
    assert task_of(bc, "kid") == "typing"
    core = bc.core()
    bc("server", "restart")
    assert bc.core() != core and task_of(bc, "kid") == "sent"
    bc.reads("kid", "b'task'b'\\r'")


def lost_first_messages_are_reported(bc):
    """A core that dies while it types cannot know what arrived, so nobody types it again and the parent hears of it."""
    template(bc, "slow", UNREADY, "ready: quiet", "paste_gap_ms: 2000")
    c = bc.client()
    agent(bc, c, "boss")
    c.raw(b'{"id":1,"method":"terminal.run","params":{"argv":["slow","task"],"name":"kid","caller":"t1"}}')
    until(lambda: "b'task'" in bc("read", "kid"), "the paste")
    bc.crash()
    assert task_of(bc, "kid") == "unknown"
    bc.reads("boss", "did not get its task (unknown)")
    assert bc("read", "kid").count("task") == 1 and "\\r" not in bc("read", "kid")

    template(bc, "deaf", "import time; time.sleep(60)")
    c = bc.client()
    assert not c.ok("terminal.run", argv=["deaf", "task"], name="deaf", timeout=1, caller="t1")["first_message"]["sent"]
    assert task_of(bc, "deaf") == "unsent" and "deaf" not in bc("read", "boss"), "the caller knew it already"


def a_person_picks_a_terminal(bc):
    one = Tty(bc, command=[])
    one.shows(b"a shell here")
    one.type(b"\x1b")
    one.ends(b"nothing picked", code=130)
    bc("run", "--bg", "--name", "first", "--cwd", "/", "cat")
    hostile = f"{bc.root}/x\x1b]2;y\x07z"
    os.mkdir(hostile)
    bc("run", "--bg", "--name", "second", "--cwd", hostile, "sh", "-c", "echo second here; exec cat")
    bc.reads("second", "second here")

    one = Tty(bc, command=["attach"])
    one.shows(b"which terminal?")
    one.shows(b"first")
    one.shows(b"2/2")
    assert b"\x1b]2" not in one.seen and b"new" not in one.seen
    one.seen = b""
    one.type(b"sec")
    one.shows(b"1/2")
    one.shows(b"sec\xe2\x96\x8f\x20")
    assert b"first" not in one.seen[one.seen.rindex(b"\x1b[H\x1b[2J"):]
    one.seen = b""
    one.type(b"\rtyped at once\r")
    one.shows(b"typed at once\r\ntyped at once")
    assert b"which terminal?" not in one.seen
    one.type(b"\x1c")
    one.ends(b"detached from t2")

    for key in (b"\x1b", b"\x03"):
        one = Tty(bc, command=["kill"])
        one.shows(b"2/2")
        one.type(key)
        one.ends(b"nothing picked", code=130)
    one = Tty(bc, command=["kill"])
    one.shows(b"2/2")
    one.run.send_signal(signal.SIGTERM)
    one.ends(b"nothing picked", code=130)
    assert len(bc.json("ls")["terminals"]) == 2, "nothing was killed"

    one = Tty(bc, command=["kill"])
    one.shows(b"  2/2")
    one.type(b"\t\t")
    one.shows(b"name  2/2")
    one.type(b"\x1b[")
    one.type(b"B\x1b[A\r")
    one.ends(b'"killed"')
    assert bc.json("get", "first")["state"] == "finished", "the first by name"
    one = Tty(bc, command=["rm"], cols=30, rows=8)
    one.shows(b"1/1")
    one.shows("…".encode())
    one.size(100, 8)
    one.shows(b"  cat  ")
    one.type(b"\r")
    one.ends(b"\x1b[?1049l")
    assert "first" not in bc("ls", "--all")

    config(bc, "config.toml", "shell = ['sh', '-c', 'echo a new one; exec cat']")
    one = Tty(bc, command=[])
    one.shows(b"2/2")
    one.type(b"\n")
    for letter in "typed while it opens":
        one.type(letter.encode())
        time.sleep(0.005)
    one.type(b"\r")
    one.shows(b"a new one")
    until(lambda: bc("read", "t3").count("typed while it opens") == 2, "what a person typed meanwhile")
    one.type(b"\x1c")
    one.ends(b"detached from t3")
    assert "which terminal" in bc("get", code=7)


def children_fold_in_the_menu(bc):
    bc("run", "--bg", "--name", "top", "cat")
    for name in ("one", "two", "three", "four"):
        bc("run", "--bg", "--name", name, "--parent", "top", "cat")
    one = Tty(bc, command=["get"])
    one.shows("└─ 2 more".encode())
    assert b"5/5" in one.seen
    one.type(b"\x0e\x0e\x0e\r")
    one.shows(b"one")
    one.shows(b"two")
    one.type(b"four")
    one.shows(b"2/5")
    one.type(b"\x1b[B\r")
    one.shows(b"name: four")
    assert one.run.wait(20) == 0


def a_person_starts_a_shell_on_a_machine(bc):
    with Bc() as other:
        bc.joins(other, "rohan")
        config(other, "config.toml", "shell = ['sh', '-c', 'echo over there; exec cat']")
        one = Tty(bc, command=[])
        one.shows(b"new on rohan")
        one.type(b"on rohan")
        one.shows(b"1/2")
        one.type(b"\r")
        one.shows(b"over there")
        one.type(b"\x1c")
        one.ends(b"detached from rohan/t1")
        assert [t["address"] for t in other.json("ls")["terminals"]] == ["t1"]


def viewers_get_the_colors_of_a_program(bc):
    bc("run", "--bg", "--name", "red", "sh", "-c", r"printf '\033]4;1;rgb:12/34/56;200;#abcdef\033\\\033]10;#010203\007\033]11;rgb:ff/00/80\033\\ready'; exec cat")
    bc.reads("red", "ready")
    v = bc.framed()
    seen = v.shows(v.attach("red"), b"ready")
    for color in (b"4;1;rgb:12/34/56", b"4;200;rgb:ab/cd/ef", b"10;rgb:01/02/03", b"11;rgb:ff/00/80", b"112"):
        assert b"\x1b]" + color + b"\x07" in seen, (color, seen[:400])
    assert seen.startswith(PAINT) and seen.index(b"\x1b]104\x07") < seen.index(b"\x1b]4;1")
    bc.crash()
    v = bc.framed()
    assert b"4;1;rgb:12/34/56" in v.shows(v.attach("red"), b"ready"), "lost with the core"


def news_that_notes_are_not_wanted_for_stays_untold(bc):
    """Also after a crash: the end of a child, while its parent asked something, is in the record until it is told."""
    c = bc.client()
    top = agent(bc, c, "top")
    c.ok("terminal.send", terminal="top", text="ask")
    until(lambda: c.ok("terminal.get", terminal="top")["status"]["state"] == "blocked", "the parent to ask")
    c.ok("terminal.run", argv=["sh", "-c", "exit 5"], name="kid", caller=top)
    unheard = lambda: '"unheard":true' in open(f"{bc.state}/state.json").read()
    until(lambda: c.ok("terminal.get", terminal="kid")["state"] == "finished" and unheard(), "the end to be on disk")
    config(bc, "config.toml", "notes = false")
    until(lambda: bc("ls") and not unheard(), "the news to be dropped on disk too", 5)
    bc.crash()
    config(bc, "config.toml", "notes = true")
    c = bc.client()
    c.ok("terminal.send", terminal="top", text="rest", force=True)
    bc.reads("top", "rest<CR>")
    c.ok("terminal.run", argv=["sh", "-c", "exit 6"], name="next", caller=top)
    bc.reads("top", "next exited (exit 6)")
    assert "kid" not in bc("read", "top", "--lines", "100")


SCENARIOS = [
    news_that_notes_are_not_wanted_for_stays_untold,
    messages_say_who_sent_them, settings_size_and_wait, another_key_detaches, screens_come_back_after_a_stop, screens_come_back_after_a_logout, screens_come_back_after_a_dead_holder, screens_of_programs_that_live_do_not_double, a_screen_is_whole_after_an_orderly_end, settings_choose_the_shell, recovery_waits_for_good_settings, settings_hold_notes_and_drafts, notes_wait_as_long_as_set, templates_brief_their_program, runs_wait_for_the_first_turn,
    first_messages_do_not_come_blindly, first_messages_outlive_a_restart, first_messages_outlive_a_crash, first_messages_wait_for_the_person_and_their_settings,
    a_restart_lets_the_typing_end, lost_first_messages_are_reported, a_person_picks_a_terminal,
    children_fold_in_the_menu,
    a_person_starts_a_shell_on_a_machine, viewers_get_the_colors_of_a_program,
]
