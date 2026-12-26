"""Programs that ask to be started again after their terminal was lost (OSC 7577)."""
import json
import os
import shlex
import signal
import stat
import subprocess
import sys
import time

import harness
from e2e_config import config, log
from e2e_machines import script
from harness import alive, proc, until

APP = r'''
import base64, hashlib, json, os, signal, sys, time
log, how, *rest = sys.argv[1:]
token = os.environ.get("OSC7577_TOKEN", "")
enc = lambda s: base64.b64encode(s.encode("utf-8", "surrogateescape")).decode()
again = [sys.executable, "-B", *sys.argv]

def say(rest, mac=None, pid=os.getpid()):
    body = f"pid={pid}:time={int(time.time())}:{rest}"
    mac = mac or hashlib.sha256(f"{body}:{token}".encode()).hexdigest()
    with open(log + ".sent", "a") as f:
        f.write(f"{body}:mac={mac}\n")
    os.write(1, f"\033]7577;{body}:mac={mac}\033\\".encode())

def wish(argv, cwd=None):
    say("argv=" + ",".join(map(enc, argv)) + (f":cwd={enc(cwd)}" if cwd else ""))

signal.signal(signal.SIGUSR1, lambda *_: say("clear=1"))
if how == "stay":
    signal.signal(signal.SIGHUP, signal.SIG_IGN)
me = {"argv": rest, "cwd": os.getcwd(), "pid": os.getpid(), "parent": os.getppid(), "token": token,
      "path": os.environ["PATH"], "ignored": [l.split()[1] for l in open("/proc/self/status") if l.startswith("SigIgn")][0]}
if how == "elsewhere":
    wish(again, rest[0])
elif how == "missing":
    wish([rest[0]])
elif how == "newline":
    wish(again)
    wish([*again, "line\nbreak"])
elif how == "secret":
    wish([*again, "word-that-" + "nobody-sees"], os.path.dirname(log))
else:
    wish(again)
print("app is up", flush=True)
with open(log, "a") as f:
    f.write(json.dumps(me) + "\n")
while True:
    try:
        word = sys.stdin.readline().split()
    except OSError:
        time.sleep(60)
        continue
    if not word:
        if how == "stay":
            time.sleep(60)
        break
    if word[0] == "exit":
        sys.exit(int(word[1]))
    if word[0] == "clear":
        say("clear=1")
    if word[0] == "bad":
        say("argv=%%%")
    if word[0] == "wrong":
        say("clear=1", mac="0" * 64)
    if word[0] == "stranger":
        say("argv=" + enc("/bin/false"), pid=int(word[1]))
    print("did", word[0], flush=True)
'''
ODD = ["two words", "a'\"b", "$(echo unexpected)", "", "-n", "--first", "; exit 3", "*", "ñ"]


def app(bc, name, how="ask", *rest):
    """The command of a program that asks to be started again, and the file that has a line for each start."""
    path = f"{bc.root}/app.py"
    with open(path, "w") as f:
        f.write(APP)
    return [sys.executable, "-B", path, f"{bc.root}/{name}.log", how, *rest]


def starts(bc, name):
    try:
        with open(f"{bc.root}/{name}.log") as f:
            return [json.loads(line) for line in f if line.endswith("\n")]
    except FileNotFoundError:
        return []


def started(bc, name, n):
    return until(lambda: len(s := starts(bc, name)) >= n and s, f"start {n} of {name}")[n - 1]


def begin(bc, name, how="ask", *rest, keep=True, cwd=None):
    """The program as the first one of its terminal. The shell needs no startup file: without one, zsh asks questions."""
    bc.env["SHELL"] = "/bin/sh"
    bc("run", "--bg", *(["--keep"] if keep else []), "--name", name, *(["--cwd", cwd] if cwd else []), *app(bc, name, how, *rest))
    now = started(bc, name, 1)
    until(lambda: how == "newline" or '"argv"' in resume(bc, name), "the report to be kept")
    return now


def resume(bc, name):
    """What the core keeps on disk about the wishes of a terminal, as text."""
    address = bc.json("get", name)["address"]
    for one in json.loads(bc.saved())["terminals"]:
        if one["info"]["address"] == address:
            return json.dumps([w for w in (one.get("resume") or {}).get("words", []) if w.get("wanted")])
    return ""


def lose(bc):
    """The computer goes down, and all terminals with it."""
    bc.lose()
    bc("server", "start")


def is_shell(bc, name, folder=None, old=None):
    """A shell that answers, and no program of ours in it."""
    until(lambda: (t := bc.json("get", name))["pid"] not in (None, old) and t["reason"] is None, "the new shell")
    bc("send", name, "echo shell in $PWD")
    bc.reads(name, f"shell in {folder or ''}")


def programs_start_again_in_their_shell(bc):
    """Behind each shell: its startup files first, then the exact words in the same folder, then the shell again."""
    shells = {"bash": ".bashrc", "zsh": ".zshrc", "sh": ".shrc"}
    bc.env["ENV"] = f"{bc.root}/home/.shrc"
    config(bc, "config.toml", "restore_screen = true")
    for shell, file in shells.items():
        with open(f"{bc.root}/home/{file}", "w") as f:
            f.write(f"PATH=/from/{shell}:$PATH; PS1='$ '\n")
    with open(f"{bc.root}/home/.zshenv", "w") as f:
        f.write("skip_global_compinit=1\n")  # The zsh of Ubuntu asks a question where others may write to its folders.
    for shell in shells:
        os.makedirs(f"{bc.root}/work/{shell} dir")
        bc.env["SHELL"] = f"/bin/{shell}"
        bc("server", "stop", code=None)
        bc("server", "start")
        bc("run", "--bg", "--keep", "--name", shell, "--cwd", f"{bc.root}/work/{shell} dir", f"/bin/{shell}", "-i")
        script = f"{bc.root}/{shell}.start"
        with open(script, "w") as f:
            f.write(shlex.join(app(bc, shell, "ask", *ODD)))
        bc("send", shell, f". {shlex.quote(script)}")
        first = started(bc, shell, 1)
        assert first["argv"] == ODD, first
        until(lambda: '"argv"' in resume(bc, shell), "the report to be kept")
        os.kill(bc.holder(), signal.SIGKILL)
        second = started(bc, shell, 2)
        assert second["argv"] == ODD and second["cwd"] == f"{bc.root}/work/{shell} dir", second
        assert second["path"].startswith(f"/from/{shell}:"), second
        assert first["token"] != second["token"] and len(second["token"]) == 32, "the token did not change"
        assert first["ignored"] == second["ignored"], (first, second)
        bc.reads(shell, "starting it again")
        bc.reads(shell, "app is up")
        assert bc.json("get", shell)["argv"][0] == f"/bin/{shell}"
        bc("send", shell, "exit 4")
        is_shell(bc, shell, f"{bc.root}/work/{shell} dir")
        assert len(starts(bc, shell)) == 2, "the program ran again"
        bc("kill", shell)
    assert not [n for n in os.listdir(bc.state) if n.startswith("resume-")]


def first_programs_start_again(bc):
    """The program that is its terminal takes the place of the shell: its end is the end of the terminal."""
    begin(bc, "a", "ask", "x y")
    bc("server", "stop")
    bc("server", "start")
    now = started(bc, "a", 2)
    assert now["argv"] == ["x y"] and bc.json("get", "a")["pid"] == now["pid"], now
    until(lambda: '"argv"' in resume(bc, "a"), "the report of the second start")
    bc("send", "a", "exit 6")
    until(lambda: bc.json("get", "a")["state"] == "finished", "the end of the terminal")
    assert bc.json("get", "a")["exit_code"] == 6
    time.sleep(1)
    assert len(starts(bc, "a")) == 2


def signals_decide_about_the_first_program(bc):
    """TERM and HUP come from a system that ends. Any other signal is the end of this program."""
    for name, number, again in [("term", signal.SIGTERM, True), ("hup", signal.SIGHUP, True), ("kill", signal.SIGKILL, False)]:
        now = begin(bc, name)
        os.kill(now["pid"], number)
        if again:
            started(bc, name, 2)
        else:
            is_shell(bc, name, old=now["pid"])
            assert len(starts(bc, name)) == 1


def a_report_starts_nothing(bc):
    """What ends by itself, is killed or is not kept stays ended, whatever was asked for."""
    begin(bc, "ends")
    begin(bc, "killed")
    begin(bc, "loose", keep=False)
    bc("send", "ends", "exit 0")
    bc("kill", "killed")
    until(lambda: bc.json("get", "ends")["state"] == "finished", "the end")
    assert "argv" not in resume(bc, "ends") and "argv" not in resume(bc, "killed")
    lose(bc)
    assert bc.json("get", "loose")["reason"] == "stopped_by_restart"
    time.sleep(2.5)
    assert [len(starts(bc, n)) for n in ("ends", "killed", "loose")] == [1, 1, 1]


def reports_must_be_genuine(bc):
    """A wrong mac is nothing, a right one with a bad body takes the wish back, old output says nothing new."""
    begin(bc, "a")
    kept = resume(bc, "a")
    bc("send", "a", "wrong")
    bc.reads("a", "did wrong")
    bc("send", "a", f"stranger {os.getpid()}")
    bc.reads("a", "did stranger")
    time.sleep(0.8)
    assert resume(bc, "a") == kept
    bc("send", "a", "bad")
    until(lambda: "argv" not in resume(bc, "a"), "the wish to be dropped")

    begin(bc, "b")
    bc("send", "b", "clear")
    until(lambda: "argv" not in resume(bc, "b"), "the wish to be taken back")
    bc.crash()
    bc.reads("b", "did clear")
    time.sleep(0.8)
    assert "argv" not in resume(bc, "b"), "the replay asked again"

    begin(bc, "newline", "newline")
    bc("run", "--bg", "--keep", "--name", "c", "sh")
    with open(f"{bc.root}/b.log.sent") as f:
        old = f.readline().strip()
    bc("send", "c", f"printf '\\033]7577;{old}\\033\\\\'; echo sent")
    bc.reads("c", "sent")
    lose(bc)
    is_shell(bc, "c")
    is_shell(bc, "b")
    is_shell(bc, "newline")
    assert [len(starts(bc, n)) for n in ("a", "b", "newline")] == [1, 1, 1]


def a_wish_survives_the_core(bc):
    """A core that crashed knows it again, and one that is told of a clear while it is away hears it later."""
    begin(bc, "a")
    begin(bc, "b")
    first = starts(bc, "a")[0]
    bc.crash()
    os.kill(starts(bc, "b")[0]["pid"], signal.SIGUSR1)
    until(lambda: "clear=1" in open(f"{bc.root}/b.log.sent").read(), "the clear")
    bc("server", "start")
    until(lambda: "argv" not in resume(bc, "b"), "the clear to be heard")
    assert '"argv"' in resume(bc, "a")
    bc("server", "restart")
    assert starts(bc, "a") == [first] and proc(first["pid"], "stat"), "the program was disturbed"
    lose(bc)
    assert started(bc, "a", 2)["argv"] == []
    is_shell(bc, "b")
    assert len(starts(bc, "b")) == 1


def a_living_owner_is_not_started_twice(bc):
    """What the lost holder left is ended first, and then starts again. One that hides from that goes on alone."""
    bc.env["SHELL"] = "/bin/sh"
    seen = begin(bc, "seen", "stay")
    bc("run", "--bg", "--keep", "--name", "a", "env", "-u", "BC_SCOPE", *app(bc, "a", "stay"))
    now = started(bc, "a", 1)
    until(lambda: '"argv"' in resume(bc, "a"), "the report to be kept")
    lose(bc)
    try:
        started(bc, "seen", 2)
        is_shell(bc, "a")
        assert not alive(seen["pid"]) and alive(now["pid"]) and len(starts(bc, "a")) == 1
    finally:
        os.kill(now["pid"], signal.SIGKILL)


def rapid_losses_end_in_a_shell(bc):
    """A program that was started again and is lost at once may be the reason of the loss."""
    begin(bc, "a")
    lose(bc)
    started(bc, "a", 2)
    until(lambda: '"argv"' in resume(bc, "a"), "the report of the second start")
    lose(bc)
    is_shell(bc, "a")
    assert len(starts(bc, "a")) == 2


def what_cannot_start_leaves_a_shell(bc):
    """A program that is gone gives one line, and a folder that is gone a plain shell."""
    begin(bc, "gone", "missing", f"{bc.root}/no such program")
    os.makedirs(f"{bc.root}/there")
    begin(bc, "moved", "elsewhere", f"{bc.root}/there")
    os.rmdir(f"{bc.root}/there")
    lose(bc)
    is_shell(bc, "gone")
    is_shell(bc, "moved")
    assert bc("read", "gone").count("bc: could not resume the program") == 1
    assert "could not" not in bc("read", "moved")


def wishes_are_private(bc):
    """No answer, event or log has the token, the words or the folder, and only this user can read the files."""
    now = begin(bc, "a", "secret")
    with open(f"{bc.root}/a.log.sent") as f:
        hidden = [now["token"], "nobody-sees", '"resume"', "ancestors", f.read().split(":mac=")[1].strip()]
    bc("send", "a", "wrong")
    bc.reads("a", "did wrong")
    c = bc.client()
    shown = [bc(*words, code=None) for words in [
        ("get", "a", "--json"), ("ls", "--json", "--all"), ("ls",), ("server", "status", "--json"), ("read", "a", "--json"),
        ("get", "nope"), ("events", "--timeout", "1"),
    ]]
    for params in [{"terminal": "a", "resume": True}, {"terminal": "a", "token": now["token"][:4]}]:
        shown.append(json.dumps(c.call("terminal.get", **params)))
    for text in [*shown, log(bc)]:
        for word in hidden:
            assert word not in text, (word, text[-300:])
    assert now["token"] in bc.saved() and "nobody" not in str(bc.json("get", "a"))
    assert stat.S_IMODE(os.stat(f"{bc.state}/state.json").st_mode) == 0o600

    left = f"{bc.state}/resume-1-{'a' * 32}.json"
    with open(left, "w") as f:
        f.write("{}")
    lose(bc)
    assert not os.path.exists(left), "an abandoned launch file is still there"
    started(bc, "a", 2)
    until(lambda: not [n for n in os.listdir(bc.state) if n.startswith("resume-")], "the launch file to go")
    for word in hidden:
        assert word not in log(bc), word
    launch = f"/x/resume-1-{'a' * 32}.json"
    bc("run", "--bg", "--name", "words", "sh", "-c", "echo up; read x", "sh", launch)
    seen = until(lambda: bc.json("get", "words")["foreground"], "the look at the foreground")
    assert seen["argv"][-1] == "(private)", seen


def wishes_stay_on_their_machine(bc):
    """All bytes that a machine gives to another are kept here: no token, word or folder is in them, before and after the
    program is started again."""
    with harness.Bc() as far:
        now = begin(far, "a", "secret")
        with open(f"{far.root}/a.log.sent") as f:
            sent = f.read()
        hidden = [now["token"], "nobody-sees", "ancestors", "rearmed", "resume-", "7577;", sent.split(":mac=")[1].strip(),
                  sent.split(":argv=")[1].split(":")[0]]
        wire = f"{bc.root}/wire"
        bc("machine", "add", "--name", "box", "--session", "e2e", "--via", script(bc, "tee", f'{far.via()} "$1" | tee -a {wire}\n'))
        c = bc.client()

        def look():
            for words in [("get", "box/a", "--json"), ("ls", "--json", "--all"), ("read", "box/a", "--json"), ("events", "--timeout", "1")]:
                bc(*words, code=None)
            for method in ["terminal.get", "terminal.read", "terminal.label", "terminal.keep"]:
                c.call(method, terminal="box/a")
            c.call("terminal.list", on="box")

        look()
        lose(far)
        started(far, "a", 2)
        until(lambda: '"pid"' in bc("get", "box/a", "--json", code=None), "the line to come back")
        look()
        with open(wire, "rb") as f:
            told = f.read().decode(errors="replace")
        assert "app is up" in told, "the copy of the wire holds nothing"
        for word in hidden:
            assert word not in told, (word, told[max(0, told.find(word) - 200):][:400])


def wishes_stay_on_their_machine(bc):
    """All bytes that a machine gives to another are kept here: no token, word or folder is in them, before and after the
    program is started again."""
    with harness.Bc() as far:
        now = begin(far, "a", "secret")
        with open(f"{far.root}/a.log.sent") as f:
            sent = f.read()
        hidden = [now["token"], "nobody-sees", "ancestors", "rearmed", "resume-", "7577;", sent.split(":mac=")[1].strip(),
                  sent.split(":argv=")[1].split(":")[0]]
        wire = f"{bc.root}/wire"
        bc("machine", "add", "--name", "box", "--session", "e2e", "--via", script(bc, "tee", f'{far.via()} "$1" | tee -a {wire}\n'))
        c = bc.client()

        def look():
            for words in [("get", "box/a", "--json"), ("ls", "--json", "--all"), ("read", "box/a", "--json"), ("events", "--timeout", "1")]:
                bc(*words, code=None)
            for method in ["terminal.get", "terminal.read", "terminal.label", "terminal.keep"]:
                c.call(method, terminal="box/a")
            c.call("terminal.list", on="box")

        look()
        lose(far)
        started(far, "a", 2)
        until(lambda: '"pid"' in bc("get", "box/a", "--json", code=None), "the line to come back")
        look()
        with open(wire, "rb") as f:
            told = f.read().decode(errors="replace")
        assert "app is up" in told, "the copy of the wire holds nothing"
        for word in hidden:
            assert word not in told, (word, told[max(0, told.find(word) - 200):][:400])


def an_open_folder_turns_it_off(bc):
    """Others could have read or changed what is kept, so nothing starts and the log says it once."""
    begin(bc, "a")
    c = bc.client()
    os.chmod(bc.state, 0o755)
    c.ok("terminal.send", terminal="a", text="clear")
    until(lambda: "OSC 7577" in log(bc), "the line in the log")
    c.ok("terminal.run", argv=["sh", "-c", "echo token=[$OSC7577_TOKEN]; exec cat"], name="b")
    until(lambda: "token=[]" in json.dumps(c.ok("terminal.read", terminal="b")), "a program without a token")
    assert log(bc).count("OSC 7577") == 1
    lose(bc)
    is_shell(bc, "a")
    assert len(starts(bc, "a")) == 1


def lines(bc, text="is not started again"):
    return [line for line in log(bc).splitlines() if text in line]


def what_ended_quietly_stays_ended(bc):
    """No output and no key tells of the end, also not of one while no core ran. Only a lost terminal starts a program."""
    for how in ("killed", "away"):
        bc.env["SHELL"] = "/bin/sh"
        bc("run", "--bg", "--keep", "--name", how, "/bin/sh", "-i")
        bc("send", how, shlex.join(app(bc, how, "stay")) + " &")
        pid = started(bc, how, 1)["pid"]
        until(lambda: '"argv"' in resume(bc, how), "the report to be kept")
        if how == "away":
            core = bc.core()
            os.kill(core, signal.SIGSTOP)
            os.kill(pid, signal.SIGKILL)
            os.kill(core, signal.SIGKILL)
            until(lambda: not alive(core), "the core to go")
            bc("server", "start")
        else:
            os.kill(pid, signal.SIGKILL)
        until(lambda: '"argv"' not in resume(bc, how), f"the wish of {how} to go", 8)
    lose(bc)
    for how in ("killed", "away"):
        is_shell(bc, how)
        assert len(starts(bc, how)) == 1, how


def closing_the_folder_hides_nothing(bc):
    """A command closes a folder that was open. The core still learns of it, alive or not yet started."""
    begin(bc, "a")
    os.chmod(bc.state, 0o755)
    bc("ls")
    assert stat.S_IMODE(os.stat(bc.state).st_mode) == 0o700
    lose(bc)
    is_shell(bc, "a")
    assert len(starts(bc, "a")) == 1 and len(lines(bc)) + len(lines(bc, "OSC 7577")) >= 1, log(bc)
    begin(bc, "b")
    bc.lose()
    with open(f"{bc.state}/resume-9-{'0' * 32}.json", "w") as f:
        f.write("{}")
    os.chmod(bc.state, 0o777)
    before = log(bc).count("others could use")
    bc("ls")
    is_shell(bc, "b")
    assert len(starts(bc, "b")) == 1 and log(bc).count("others could use") == before + 1, log(bc)
    assert not [n for n in os.listdir(bc.state) if n.startswith("resume-")], "a launch file was left"
    begin(bc, "c")
    lose(bc)
    started(bc, "c", 2)


def a_state_that_others_could_write_is_set_aside(bc):
    path = f"{bc.state}/state.json"
    for how, why in (("open", "was open to others"), ("link", "is a link"), ("folder", "is not a file")):
        begin(bc, how)
        bc.lose()
        if how == "open":
            os.chmod(path, 0o644)
        else:
            os.rename(path, f"{bc.root}/moved-{how}")
            os.symlink(f"{bc.root}/moved-{how}", path) if how == "link" else os.mkdir(path)
        bc("server", "start")
        assert why in log(bc) and bc.json("ls", "--all")["terminals"] == [], (how, log(bc))
        assert not [n for n in os.listdir(bc.state) if n.startswith("resume-")]
        assert len(starts(bc, how)) == 1, how


def a_start_that_was_cut_off_is_not_repeated(bc):
    """The record says that a core began to start it, and no holder knows of it: it may have run."""
    begin(bc, "a")
    bc.lose()
    path = f"{bc.state}/state.json"
    with open(path) as f:
        saved = json.load(f)
    saved["terminals"][0]["resume"].update(launch=f"resume-1-{'0' * 32}.json", root=None)
    with open(path, "w") as f:
        json.dump(saved, f)
    bc("server", "start")
    is_shell(bc, "a")
    assert len(starts(bc, "a")) == 1 and len(lines(bc)) == 1, log(bc)
    assert not [n for n in os.listdir(bc.state) if n.startswith("resume-")]


def a_start_that_cannot_be_recorded_does_not_happen(bc):
    """A core that dies after it would find the old wish, and start the program once more."""
    begin(bc, "a")
    old = bc.json("get", "a")["pid"]
    path = f"{bc.state}/state.json"
    os.remove(path)
    os.makedirs(f"{path}/in the way")
    os.kill(starts(bc, "a")[0]["pid"], signal.SIGTERM)
    is_shell(bc, "a", old=old)
    assert len(starts(bc, "a")) == 1 and len(lines(bc)) == 1, log(bc)
    os.rmdir(f"{path}/in the way")
    os.rmdir(path)
    until(lambda: not [n for n in os.listdir(bc.state) if n.startswith("resume-")], "the launch file to go")
    assert len(starts(bc, "a")) == 1


def tokens_stay_in_their_terminal(bc):
    """The token of the terminal that a core was started from reaches nothing of that core."""
    bc.env["OSC7577_TOKEN"] = "f" * 32
    say = ["sh", "-c", "echo token=[$OSC7577_TOKEN]"]
    seen = {bc("run", *say).split("token=")[1].strip() for _ in range(2)}
    assert len(seen) == 2 and all(len(t) == 34 and "f" * 32 not in t for t in seen), seen
    c = bc.client()
    c.ok("terminal.run", argv=say[:2] + [say[2] + "; exec cat"], name="own", env={"OSC7577_TOKEN": "e" * 32})
    until(lambda: "token=[" in json.dumps(c.ok("terminal.read", terminal="own")), "its token")
    assert "e" * 32 not in json.dumps(c.ok("terminal.read", terminal="own")), "a caller chose the token"
    assert bc("exec", *say).strip() == "token=[]"
    assert bc("exec", "--env", f"OSC7577_TOKEN={'d' * 32}", *say).strip() == "token=[]"
    for how in ([], ["--fresh"]):
        bc("server", "restart", *how)
        for pid in (bc.core(), bc.holder()):
            assert "OSC7577_TOKEN" not in proc(pid, "environ"), (how, pid)


DEEP = r'''
import base64, hashlib, os, sys, time
def wish(word):
    body = f"pid={os.getpid()}:time={int(time.time())}:argv=" + base64.b64encode(word.encode()).decode()
    mac = hashlib.sha256(f"{body}:{os.environ['OSC7577_TOKEN']}".encode()).hexdigest()
    os.write(1, f"\033]7577;{body}:mac={mac}\033\\".encode())
said, tell = os.pipe()
depth = 0
while depth < 129 and not (child := os.fork()):
    depth += 1
if depth == 129:
    wish("too deep")
    os.write(tell, b".")
    time.sleep(60)
if depth == 128:
    os.read(said, 1)
    wish("deep enough")
os.waitpid(child, 0)
'''


def far_descendants_and_large_files_are_refused(bc):
    """A program has at most 128 ancestors in its terminal, and a launch file 128 KiB, one reader and no other writer."""
    bc("run", "--bg", "--keep", "--name", "a", sys.executable, "-c", DEEP)
    until(lambda: "deep enough" in resume(bc, "a"), "the wish of the program that is just near enough")
    assert "too deep" not in resume(bc, "a")

    limit, path = 128 * 1024, f"{bc.state}/resume-1-{'a' * 32}.json"

    def start(size, mode=0o600):
        launch = json.dumps({"argv": ["/bin/echo", "started"], "cwd": bc.root, "shell": []})
        with open(path, "w") as f:
            f.write(launch.ljust(size))
        os.chmod(path, mode)
        out = [subprocess.run([harness.BC, "__resume", path], env=bc.env, capture_output=True, text=True, timeout=10) for _ in range(2)]
        assert not [n for n in os.listdir(bc.state) if n.startswith("resume-")]
        assert "could not resume" in out[1].stderr and not out[1].stdout, "it was taken twice"
        return out[0].stdout

    assert start(limit) == "started\n"
    assert start(limit + 1) == "" and start(0, 0o622) == ""


SCENARIOS = [
    programs_start_again_in_their_shell, first_programs_start_again, signals_decide_about_the_first_program, a_report_starts_nothing,
    reports_must_be_genuine, a_wish_survives_the_core, a_living_owner_is_not_started_twice, rapid_losses_end_in_a_shell,
    what_cannot_start_leaves_a_shell, wishes_are_private, wishes_stay_on_their_machine, an_open_folder_turns_it_off, what_ended_quietly_stays_ended,
    closing_the_folder_hides_nothing,
    a_state_that_others_could_write_is_set_aside,
    a_start_that_was_cut_off_is_not_repeated,
    a_start_that_cannot_be_recorded_does_not_happen,
    tokens_stay_in_their_terminal,
    far_descendants_and_large_files_are_refused,
]
