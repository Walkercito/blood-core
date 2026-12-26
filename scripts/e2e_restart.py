"""What the programs of the next core start with."""
import json
import os
import socket
import subprocess
import time

from e2e_config import config
from harness import Bc, alive, proc, until


def variables(bc, name, *names):
    """These variables as a new program sees them."""
    show = " ".join(f'"{n}=${{{n}-none}}"' for n in names)
    bc("run", "--bg", "--name", name, "--", "sh", "-c", f"printf '%s\\n' {show}; echo end; cat")
    bc.reads(name, "end")
    said = dict(line.split("=", 1) for line in bc("read", name).split("\n") if "=" in line)
    bc("kill", name)
    return [said[n] for n in names]


def other_shell(bc, **more):
    env = {**bc.env, **more}
    old, bc.env = bc.env, env
    return old


def restart_keeps_the_environment(bc):
    """Whoever asks for the restart: only `--fresh` brings the environment of that shell."""
    bc.env["FLAVOR"] = "first"
    bc("server", "start")
    old = other_shell(bc, FLAVOR="second", BC_TERMINAL_ID="t9", SSH_TTY="/dev/pts/9")
    bc("server", "restart")
    assert variables(bc, "kept", "FLAVOR") == ["first"]
    pid = bc.core()
    bc("server", "restart", "--fresh")
    assert bc.core() != pid
    assert variables(bc, "fresh", "FLAVOR", "SSH_TTY", "TERM", "BC_TERMINAL_ID") == ["second", "none", "xterm-256color", bc.json("get", "fresh")["address"]]
    assert "FLAVOR=second" in bc("exec", "--", "env") and "BC_TERMINAL_ID" not in bc("exec", "--", "env")
    bc.env = old
    bc.crash()
    bc("server", "start")
    assert variables(bc, "crashed", "FLAVOR") == ["first"], "after a crash the next one that starts it counts"


def restart_takes_an_environment(bc):
    c = bc.client()
    pid = bc.core()
    path = bc.env["PATH"]
    for bad in ({}, {"PATH": ""}, {"PATH": path, "A=B": "x"}, {"PATH": path, "": "x"}, {"PATH": path, "A": "x\0y"}):
        assert c.refused("server.restart", environment=bad) == "invalid_params", bad
    assert bc.core() == pid and c.ok("server.status")["pid"] == pid
    c.ok("server.restart", environment={"PATH": path, "FLAVOR": "asked", "BC_SESSION": "elsewhere", "XDG_RUNTIME_DIR": "/nowhere"})
    until(lambda: not alive(pid), "the old core to go")
    until(lambda: '"pid"' in bc("server", "status", code=None), "the next core, without a command that starts one")
    assert variables(bc, "asked", "FLAVOR", "BC_SESSION", "XDG_RUNTIME_DIR", "HOME") == ["asked", bc.env.get("BC_SESSION", "none"), bc.env["XDG_RUNTIME_DIR"], bc.env["HOME"]]


def dead_displays_are_left_out(bc):
    """A program that finds a display tries it."""
    live, number = f"{bc.root}/wayland-live", 40000 + os.getpid() % 25000
    with socket.socket(socket.AF_UNIX) as server:
        server.bind(live)
        server.listen(1)
        bc.env |= {"DISPLAY": f":{number}", "XAUTHORITY": "/x", "WAYLAND_DISPLAY": live}
        bc("server", "start")
        assert variables(bc, "one", "DISPLAY", "XAUTHORITY", "WAYLAND_DISPLAY") == ["none", "none", live]
    assert variables(bc, "two", "WAYLAND_DISPLAY") == ["none"], "its socket file is still there"
    os.remove(live)
    assert variables(bc, "three", "WAYLAND_DISPLAY") == ["none"]
    with socket.socket(socket.AF_UNIX) as server:
        server.bind(f"\0/tmp/.X11-unix/X{number}")
        server.listen(1)
        assert variables(bc, "four", "DISPLAY", "XAUTHORITY") == [f":{number}", "/x"]
    bc.env["DISPLAY"] = "there.example:10.0"
    bc("server", "restart", "--fresh")
    assert variables(bc, "five", "DISPLAY") == ["there.example:10.0"], "nobody can tell from here"


def a_display_that_is_there_is_kept(bc):
    """A busy one holds nothing up, and one whose starter has gone lives on in the process that has its socket."""
    path = f"{bc.root}/wayland-busy"
    bc.env["WAYLAND_DISPLAY"] = path
    server, waiting = socket.socket(socket.AF_UNIX), []
    server.bind(path)
    server.listen(0)
    try:
        while True:
            waiting.append(socket.socket(socket.AF_UNIX))
            waiting[-1].setblocking(False)
            waiting[-1].connect(path)
    except BlockingIOError:
        pass
    began = time.monotonic()
    assert variables(bc, "busy", "WAYLAND_DISPLAY") == [path]
    assert time.monotonic() - began < 5
    for one in waiting:
        one.close()
    heir = subprocess.Popen(["sleep", "100"], pass_fds=[server.fileno()])
    server.close()
    try:
        assert variables(bc, "heir", "WAYLAND_DISPLAY") == [path]
    finally:
        heir.kill()
        heir.wait()
    assert variables(bc, "nobody", "WAYLAND_DISPLAY") == ["none"]


def programs_know_their_own_terminal(bc):
    """Not the one that started the core; and a folder that is a link keeps its name."""
    names = ("TERM", "COLORTERM", "TERM_PROGRAM", "TERM_PROGRAM_VERSION")
    bc.env.update(dict.fromkeys(names, "outer"), PWD="/outer")
    bc("server", "start")
    os.mkdir(f"{bc.root}/real")
    os.symlink("real", f"{bc.root}/link")
    ours = ["xterm-256color", "truecolor", "ghostty", "1.3.2-dev"]
    assert variables(bc, "one", *names) == ours
    bc.client().ok("terminal.run", argv=["sh", "-c", "echo $TERM $COLORTERM; env | grep ^PWD=; cat"], name="two", cwd=f"{bc.root}/link", env={"TERM": "dumb"})
    bc.reads("two", f"dumb truecolor\nPWD={bc.root}/link")
    said = bc("exec", "--cwd", f"{bc.root}/real", "--", "env")
    assert "outer" not in said and f"\nPWD={bc.root}/real\n" in f"\n{said}", said


ASKS_VERSION = r"""stty raw -echo min 0 time 50; printf '\033[>q'; reply=$(dd bs=256 count=1 2>/dev/null); stty sane
[ "$reply" = "$(printf '\033P>|%s%s\033\\' "$TERM_PROGRAM" "${TERM_PROGRAM_VERSION:+ $TERM_PROGRAM_VERSION}")" ] && echo same || echo other
echo "version=${TERM_PROGRAM_VERSION-none}"; cat"""


def the_terminal_says_the_name_that_the_program_knows(bc):
    """Its answer, its environment and `identity` agree, also after a restart."""
    c = bc.client()
    cases = {
        "ours": ({}, "1.3.2-dev", "ghostty 1.3.2-dev"),
        "client": ({"TERM_PROGRAM": "client"}, "none", "client"),
        "custom": ({"TERM_PROGRAM_VERSION": "custom"}, "custom", "ghostty custom"),
    }
    for name, (env, version, whole) in cases.items():
        c.ok("terminal.run", argv=["sh", "-c", ASKS_VERSION], name=name, env=env, keep=True)
        bc.reads(name, f"same\nversion={version}")
        assert c.ok("terminal.get", terminal=name)["identity"] == whole
    bc("server", "restart")
    c = bc.client()
    for name, (_, _, whole) in cases.items():
        assert c.ok("terminal.get", terminal=name)["identity"] == whole


def a_read_says_when_output_is_missing(bc):
    """Only when output was dropped and the read reaches that far: by a full history, or by the holder at a crash."""
    config(bc, "config.toml", "history_mb = 30")
    c = bc.client()

    def runs(name, line):
        bc("run", "--bg", "--name", name, "--keep", "--", "sh", "-c", line + "; echo end; exec cat")
        bc.reads(name, "end")

    def complete(name, lines=0):
        return c.ok("terminal.read", terminal=name, lines=lines)["complete"]

    runs("small", "echo hello")
    # 1.8 MB, more than a holder keeps, in 9000 rows of 200 columns, fewer than the history holds.
    runs("wide", "seq -f %0600g 1 3000")
    runs("long", "seq 1 20000")
    runs("cleared", r"seq 1 20000; printf '\033[H\033[2J\033[3J'")

    def overflowed():
        assert complete("long", 10) and complete("long"), "nothing is missing near the end"
        assert not complete("long", 30000), "the first lines are gone"

    assert complete("small", 1000) and complete("wide", 20000) and complete("cleared", 1000)
    overflowed()
    bc("server", "restart")
    c = bc.client()
    assert complete("small") and complete("small", 1000)
    assert bc("read", "small").split() == ["hello", "end"], "no note about missing output"
    assert complete("wide", 20000) and bc("read", "wide", "--lines", "20000").count("\n") > 3000, "a restart loses nothing"
    bc.crash()
    c = bc.client()
    assert complete("wide") and complete("wide", 50) and not complete("wide", 20000)
    bc("kill", "small")
    bc("kill", "long")
    for name in ("small", "long"):
        until(lambda: c.ok("terminal.get", terminal=name)["state"] != "live", "its end")
    assert complete("small", 1000)
    overflowed()


def a_restart_in_order_keeps_every_screen(bc):
    """Of a terminal that nobody looked at, of quiet ones whose cells are packed, of output since the last look, and of
    more output than a holder has."""
    config(bc, "config.toml", "history_mb = 30")
    full = r"printf '\033[?2004h\033[?1049h\033[2;4Hfull\r\nend'; read x; printf '\033[?1049l'; echo $x | cat -v"
    lines = {"unread": "seq 1 50; echo end", "late": "seq 1 2000; echo end", "alt": f"seq 1 2000; {full}", "wide": "seq -f %0600g 1 3000; echo end"}
    for name, line in lines.items():
        bc("run", "--bg", "--name", name, "--", "sh", "-c", f"{line}; exec cat")
    seen = {}
    for name in ("late", "alt", "wide"):
        bc.reads(name, "end")
        seen[name] = bc("read", name, "--lines", "20000").split()
    bc("send", "late", "more")
    seen |= {"unread": [*map(str, range(1, 51)), "end"], "late": [*seen["late"], "more", "more"]}
    # Longer than a terminal waits before it rests: nothing outside shows that it does.
    bc("server", "restart")
    c = bc.client()
    for name in lines:
        assert bc("read", name, "--lines", "20000").split() == seen[name], name
        assert c.ok("terminal.get", terminal=name)["screen"] == "exact", name
    bc("send", "alt", "hello")
    bc.reads("alt", "^[[200~hello^[[201~")
    said = c.ok("terminal.read", terminal="alt", lines=20000)
    assert said["complete"] and said["text"].split()[:2000] == [*map(str, range(1, 2001))]


def a_wrong_environment_restarts_nothing(bc):
    c = bc.client()
    core = bc.json("server", "status")["pid"]
    for env in ({}, {"FOO": "no PATH"}, {"PATH": "/bin", "BAD=KEY": "x"}, {"PATH": "/bin", "BAD": "a\0b"}):
        assert c.refused("server.restart", environment=env) == "invalid_params", env
    assert bc.json("server", "status")["pid"] == core


def a_fresh_restart_from_inside_warns(bc):
    """The shell of a terminal of bc carries what bc gave it, so it is not the clean environment that one expects."""
    bc("server", "start")
    warning = "in a terminal outside bc"

    def said(*options):
        done = bc.bytes("server", "restart", *options)
        assert done.returncode == 0, done
        return done.stderr.decode()

    assert warning not in said("--fresh")
    bc.env["BC_TERMINAL_ID"] = "t99"
    assert warning in said("--fresh") and warning not in said()


def names_that_begin_with_an_equals_sign_do_no_harm(bc):
    """Programs from other systems leave such names, and a core that is started by hand inherits them."""
    bc.env |= {"=C:": "/drive-c", "=:": "/drive-other", "OF_THE_CORE": "kept"}
    os.makedirs(bc.run, mode=0o700)
    first = subprocess.Popen([bc.bin, "core", f"{bc.run}/core.sock"], env=bc.env)
    until(lambda: first.poll() is not None or os.path.exists(f"{bc.run}/core.sock"), "the core to listen or to end")
    assert b"=C:=/drive-c" in open(f"/proc/{first.pid}/environ", "rb").read()
    assert bc("exec", "--", "sh", "-c", "echo $OF_THE_CORE") == "kept\n"
    bc("server", "restart")
    assert first.wait(10) == 0
    assert bc("exec", "--", "sh", "-c", "echo $OF_THE_CORE") == "kept\n"


def waits(bc, *args):
    """A `bc wait` whose request is with the core."""
    wait = subprocess.Popen([bc.bin, "wait", *args], env=bc.env, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
    until(lambda: "unix_stream" in proc(wait.pid, "wchan"), "the wait to be asked")
    return wait


def ended(wait):
    out, why = wait.communicate(timeout=30)
    assert wait.returncode == 0, why
    return json.loads(out)


def a_wait_goes_on_over_restarts(bc):
    """A text counts from the first wait on, also in two parts, and the time runs from there too."""
    bc("run", "--bg", "--name", "says", "--", "sh", "-c", "stty -echo; echo OLD; echo ready; while read -r l; do printf %s \"$l\"; done")
    bc("run", "--bg", "--name", "idle", "cat")
    bc.reads("says", "ready")
    began = time.monotonic()
    whole = waits(bc, "says", "--output", "THE-END", "--timeout", "60")
    old = waits(bc, "says", "--output", "OLD", "--timeout", "6")
    exits = waits(bc, "says", "--timeout", "60")
    idle = waits(bc, "idle", "--timeout", "6")
    bc("send", "says", "THE")
    bc.reads("says", "THE")
    bc("server", "restart")
    until(lambda: "unix_stream" in proc(whole.pid, "wchan"), "the wait to be asked again")
    asked = time.monotonic()
    bc("send", "says", "-E")
    bc.reads("says", "THE-E")
    until(lambda: time.monotonic() - asked > 1.1, "the core to live long enough to count as steady")
    bc("server", "restart")
    bc("send", "says", "ND")
    assert ended(whole)["reason"] == "output"
    for late in (old, idle):
        assert ended(late)["reason"] == "timeout"
        assert 5.5 < time.monotonic() - began < 9
    bc("kill", "says")
    assert ended(exits)["reason"] == "exit"


def a_far_wait_goes_on_over_restarts(a):
    """Of the core here and of the one there."""
    with Bc() as b:
        a.joins(b, "box")
        b("run", "--bg", "--name", "says", "cat")
        text = waits(a, "box/says", "--output", "THE-END", "--timeout", "60")
        exits = waits(a, "box/says", "--timeout", "60")
        for core in (a, b):
            core("server", "restart")
            until(lambda: a.json("machine", "ls")["machines"][0]["state"] == "connected", "the line to come back")
            until(lambda: all("unix_stream" in proc(one.pid, "wchan") for one in (text, exits)), "the waits to be asked again")
        b("send", "says", "THE-END")
        assert ended(text)["reason"] == "output"
        b("kill", "says")
        assert ended(exits)["reason"] == "exit"


def a_wait_misses_no_text_of_a_restart(bc):
    bc("run", "--bg", "--name", "says", "--", "sh", "-c", "read -r l; i=0; while [ $i -lt 40000 ]; do i=$((i+1)); echo \"<$i>\"; done; exec cat")
    all = [waits(bc, "says", "--output", f"<{n}>", "--timeout", "60") for n in range(1000, 40001, 3000)]
    bc("send", "says", "go")
    bc("server", "restart")
    for one in all:
        assert ended(one)["reason"] == "output"


def a_wait_that_is_lost_says_what_to_do(bc):
    bc("run", "--bg", "--name", "says", "cat")
    lost = waits(bc, "says", "--output", "never", "--timeout", "60")
    idle = waits(bc, "says", "--timeout", "4")
    bc.crash()
    _, why = lost.communicate(timeout=30)
    said = json.loads(why)["error"]
    assert lost.returncode == 1 and said["kind"] == "lost" and "the text may have come meanwhile" in said["message"], said
    assert "it may have happened" not in said["message"] and "bc read t1" in said["hint"], said
    assert ended(idle)["reason"] == "timeout"


SCENARIOS = [a_wait_goes_on_over_restarts, a_far_wait_goes_on_over_restarts, a_wait_misses_no_text_of_a_restart, a_wait_that_is_lost_says_what_to_do, a_wrong_environment_restarts_nothing, a_fresh_restart_from_inside_warns, restart_keeps_the_environment, restart_takes_an_environment, dead_displays_are_left_out, a_display_that_is_there_is_kept, programs_know_their_own_terminal, the_terminal_says_the_name_that_the_program_knows, a_read_says_when_output_is_missing, a_restart_in_order_keeps_every_screen, names_that_begin_with_an_equals_sign_do_no_harm]
