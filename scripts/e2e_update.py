"""A new program in the place of the old one, starts that fail, and what bc leaves on the disk and the screen."""
import base64
import fcntl
import json
import os
import shutil
import stat
import subprocess
import sys
import time

from e2e_config import config
from e2e_viewers import Tty
from guard import program as program_of
from harness import BC, PATIENCE, descriptors, until

INSTALL = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "install.sh")
HOSTILE = "/no\x1b]0;PWN\x07\x1b[2J\u009b31m\u202e"


def run(bc, program, *args, code=0, umask=-1):
    done = subprocess.run([program, *args], env=bc.env, capture_output=True, text=True, timeout=PATIENCE * 4, umask=umask, stdin=subprocess.DEVNULL)
    assert done.returncode == code, (args, done)
    return done.stderr if code else done.stdout


def script(path, text):
    with open(path, "w") as out:
        out.write(f"#!/bin/sh\n{text}\n")
    os.chmod(path, 0o755)
    return path


def left_behind(home):
    """What updates leave that were ended: two files of one that is gone, and one of a process that runs."""
    dead = subprocess.Popen(["true"])
    dead.wait()
    left = [f"{home}/.bc.{dead.pid}", f"{home}/.bc.{dead.pid}.old", f"{home}/.bc.{os.getpid()}"]
    for path in left:
        open(path, "w").close()
    return left


def update_keeps_programs(bc):
    home = f"{bc.root}/bin"
    os.mkdir(home)
    mine, new = shutil.copy(BC, f"{home}/bc"), shutil.copy(BC, f"{bc.root}/new")
    try:
        for left in left_behind(home):
            assert os.path.exists(left)
        busy = os.open(home, os.O_RDONLY)
        fcntl.flock(busy, fcntl.LOCK_EX)
        said = json.loads(run(bc, mine, "update", "--json", "--from", new, code=1))["error"]
        assert said["kind"] == "busy" and len(os.listdir(home)) == 4, said
        os.close(busy)
        assert json.loads(run(bc, mine, "update", "--from", new))["restarted"] is False
        assert sorted(os.listdir(home)) == [f".bc.{os.getpid()}", "bc"], "what a dead update left goes, and the copy of one that runs stays"
        os.unlink(f"{home}/.bc.{os.getpid()}")
        run(bc, mine, "run", "--bg", "--name", "cat", "cat")
        core = json.loads(run(bc, mine, "server", "status", "--json"))["pid"]
        program = json.loads(run(bc, mine, "get", "cat", "--json"))["pid"]
        before = os.stat(mine).st_ino

        said = json.loads(run(bc, mine, "update", "--from", new))
        assert said["restarted"] and said["path"] == mine and said["was"] == said["now"] and said["now"] in run(bc, mine, "--version"), said
        assert os.stat(mine).st_ino != before
        now = json.loads(run(bc, mine, "server", "status"))["pid"]
        assert now != core and now == said["pid"] and program_of(now) == os.path.realpath(mine)
        assert json.loads(run(bc, mine, "get", "cat", "--json"))["pid"] == program
        before = os.stat(mine).st_ino

        assert "does not look for releases" in run(bc, mine, "update", code=5)
        os.unlink(f"{bc.env['HOME']}/.local/bin/bc")
        assert "refusing to replace it in place" in run(bc, mine, "update", "--from", mine, code=1)
        assert "/nope: " in run(bc, mine, "update", "--from", "/nope", code=1)
        assert "not a bc" in run(bc, mine, "update", "--from", "/usr/bin/true", code=1)
        broken = script(f"{bc.root}/broken", '[ "$1" = --version ] && echo "blood-core 99" && exit; echo "bc: born broken" >&2; exit 1')
        failed = json.loads(run(bc, mine, "update", "--json", "--from", broken, code=1))["error"]
        assert failed["kind"] == "install_failed" and "born broken; the old bc is back" in failed["message"], failed
        assert os.stat(mine).st_ino == before and os.listdir(home) == ["bc"]
        old = script(f"{bc.root}/old", 'echo "blood-core 0.0.9"')
        assert "older than this" in run(bc, mine, "update", "--from", old, code=1)
        assert "not 9.0.0 or later" in run(bc, mine, "update", "--from", new, "--version", "9.0.0", code=6)
        assert "did not answer" in run(bc, mine, "update", "--from", old, "--force", code=1) and os.stat(mine).st_ino == before
        assert json.loads(run(bc, mine, "update", "--version", "0.0.1"))["restarted"] is False
        assert "does not look for releases" in run(bc, mine, "update", "--version", "9.0.0", code=5)
        assert "three numbers" in run(bc, mine, "update", "--version", "new", code=2)
        run(bc, mine, "send", "cat", "still here")
        bc.reads("cat", "still here\nstill here")
        assert json.loads(run(bc, mine, "get", "cat", "--json"))["pid"] == program
    finally:
        run(bc, mine, "server", "stop")


def the_install_script_installs_and_updates(bc):
    """It takes only a file with the published hash, and leaves alone a program that is not bc."""
    place, usual, files = f"{bc.env['HOME']}/.local/bin", f"{bc.env['HOME']}/.local/bin/bc", f"{bc.root}/latest/download"
    os.makedirs(files)
    here = os.uname()
    system, arch = {"Linux": "linux", "Darwin": "macos"}[here.sysname], {"aarch64": "arm64"}.get(here.machine, here.machine)
    subprocess.run(["tar", "-czf", f"{files}/bc-{system}-{arch}.tar.gz", "-C", os.path.dirname(BC), os.path.basename(BC)], check=True)
    sums = subprocess.run("shasum -a 256 *.tar.gz", shell=True, cwd=files, capture_output=True, text=True, check=True).stdout

    def install(sums, code=0):
        with open(f"{files}/SHA256SUMS", "w") as out:
            out.write(sums)
        done = subprocess.run(["sh", INSTALL], env={**bc.env, "BC_RELEASES_URL": f"file://{bc.root}"}, capture_output=True, text=True, timeout=PATIENCE * 4)
        assert done.returncode == code and not [f for f in os.listdir(place) if f.startswith(".bc-install")], done
        return done.stdout + done.stderr

    version = run(bc, BC, "--version").strip()
    os.unlink(usual)
    assert "is damaged" in install(sums.replace(sums[:8], "00000000"), 1) and not os.path.exists(usual)
    assert f"{version} is at {usual}" in install(sums)
    assert run(bc, usual, "--version").strip() == version
    assert "is already at" in install(sums)
    script(usual, "echo calculator")
    assert "another program is at" in install(sums, 1)
    script(usual, f'[ "$1" = --version ] && echo "blood-core 0.0.1" && exit; echo "$@" >{bc.root}/asked')
    assert f"was blood-core 0.0.1 and is {version}" in install(sums)
    with open(f"{bc.root}/asked") as asked:
        assert asked.read().startswith(f"update --from {place}/.bc-install."), "bc changes itself, so that its terminals stay"


def a_new_bc_installs_itself(bc):
    """Started as its own source, it takes the place of the bc that runs, then of the installed one, and never its own."""
    for folder in ("new", "custom"):
        os.mkdir(f"{bc.root}/{folder}")
    new, custom = shutil.copy(BC, f"{bc.root}/new/bc"), shutil.copy(BC, f"{bc.root}/custom/bc")
    usual = f"{bc.env['HOME']}/.local/bin/bc"
    os.unlink(usual)
    script(usual, "echo calculator")
    source = os.stat(new).st_ino
    refused = json.loads(run(bc, new, "update", "--json", "--from", new, code=1))["error"]
    assert refused["kind"] == "refused" and "refusing to replace it in place" in refused["message"], refused
    try:
        run(bc, custom, "run", "--bg", "--name", "cat", "cat")
        core, program = json.loads(run(bc, custom, "server", "status"))["pid"], json.loads(run(bc, custom, "get", "cat"))["pid"]
        before = os.stat(custom).st_ino
        said = json.loads(run(bc, new, "update", "--from", new))
        assert said["path"] == custom and said["restarted"] and said["pid"] != core, said
        assert os.stat(custom).st_ino != before and program_of(said['pid']) == os.path.realpath(custom)
        assert json.loads(run(bc, custom, "get", "cat"))["pid"] == program
        with open(usual) as kept:
            assert "calculator" in kept.read(), "another program with this name stays"
    finally:
        run(bc, custom, "server", "stop")
    os.unlink(usual)
    shutil.copy(BC, usual)
    said = json.loads(run(bc, new, "update", "--from", new))
    assert (said["path"], said["restarted"], said["pid"]) == (usual, False, None), said
    assert os.stat(new).st_ino == source and not bc.processes()


STRANGER = r"""
import os, socket, subprocess, sys, threading
if sys.argv[1] == "--version": print("blood-core 99"); sys.exit()
if sys.argv[1] != "core": sys.exit(1)
door = "HOLDER"
os.rename(door, door + ".real")
listener = socket.socket(socket.AF_UNIX)
listener.bind(door)
listener.listen()
place = os.stat(door).st_ino
core = subprocess.Popen(["BC", "core"])
near = listener.accept()[0]
far = socket.socket(socket.AF_UNIX)
far.connect(door + ".real")
def carry(a, b, old, new):
    while got := a.recv(1 << 20): b.sendall(got.replace(old, new, 1))
threading.Thread(target=carry, args=(near, far, b"", b""), daemon=True).start()
threading.Thread(target=carry, args=(far, near, b'"version":2', b'"version":9'), daemon=True).start()
code = core.wait()
assert os.stat(door).st_ino == place
os.rename(door + ".real", door)
sys.exit(code)
"""


def update_goes_back_when_the_holder_is_foreign(bc):
    """The new core here is a true one, which hears from its holder that it has another version. The place of
    the session must be as it was: a holder that the new core left there could not talk to the old bc. Only then does the
    stranger put the old one back."""
    home = f"{bc.root}/bin"
    os.mkdir(home)
    mine = shutil.copy(BC, f"{home}/bc")
    text = STRANGER.replace("HOLDER", f"{bc.run}/holder.sock").replace("BC", BC)
    new = f"{bc.root}/new"
    with open(new, "w") as f:
        f.write(f"#!{sys.executable}\n{text}")
    os.chmod(new, 0o755)
    try:
        run(bc, mine, "run", "--bg", "--name", "cat", "cat")
        program, before = json.loads(run(bc, mine, "get", "cat"))["pid"], os.stat(mine).st_ino
        failed = json.loads(run(bc, mine, "update", "--json", "--from", new, code=1))["error"]
        assert failed["kind"] == "install_failed" and "another version of bc" in failed["message"] and "the old bc is back" in failed["message"], failed
        assert os.stat(mine).st_ino == before and os.listdir(home) == ["bc"]
        run(bc, mine, "send", "cat", "still here")
        bc.reads("cat", "still here\nstill here")
        assert json.loads(run(bc, mine, "get", "cat"))["pid"] == program
    finally:
        run(bc, mine, "server", "stop")


def a_program_around_bc_sees_its_core_end(bc):
    """The core that answers is a child of what was started, which is no reason to end that."""
    os.mkdir(f"{bc.root}/bin")
    mine, ended = shutil.copy(BC, f"{bc.root}/bin/bc"), f"{bc.root}/ended"
    around = script(f"{bc.root}/around", f"""[ "$1" = --version ] && echo "blood-core 99" && exit
[ "$1" = core ] || exec {BC} "$@"
mkdir {bc.root}/first 2>/dev/null && exit 1
{BC} core; echo $? >{ended}""")
    run(bc, mine, "server", "start")
    run(bc, mine, "update", "--from", around)
    assert not os.path.exists(ended)
    run(bc, mine, "server", "stop")
    until(lambda: os.path.exists(ended), "the program around bc to see the end")


def update_finds_other_sessions(bc):
    """An old program goes on in every session until its core starts again; one from another place is not ours."""
    home = f"{bc.root}/bin"
    os.mkdir(home)
    mine, new = shutil.copy(BC, f"{home}/bc"), shutil.copy(BC, f"{bc.root}/new")
    started = [(mine, "one"), (mine, "two"), (BC, "foreign"), (mine, bc.env["BC_SESSION"])]

    def at(session, program, *args, code=0):
        done = subprocess.run([program, *args], env={**bc.env, "BC_SESSION": session}, capture_output=True, text=True, timeout=PATIENCE * 4)
        assert done.returncode == code, (session, args, done)
        return done

    def pid(session, program):
        return json.loads(at(session, program, "server", "status").stdout)["pid"]

    try:
        for program, session in started:
            at(session, program, "server", "start")
        at("one", mine, "run", "--bg", "--name", "cat", "cat")
        cat, before = json.loads(at("one", mine, "get", "cat").stdout)["pid"], {name: pid(name, program) for program, name in started}
        done = at(bc.env["BC_SESSION"], mine, "update", "--from", new)
        others = sorted(json.loads(done.stdout)["others"], key=lambda o: o["session"])
        assert [(o["session"], o["restarted"], o["next"]) for o in others] == [
            (name, False, f"BC_SESSION={name} bc server restart") for name in ("one", "two")], others
        assert "session one still runs an old program" in done.stderr, done.stderr
        assert pid("one", mine) == before["one"]
        done = json.loads(at(bc.env["BC_SESSION"], mine, "update", "--all-sessions").stdout)
        assert not done["restarted"] and sorted((o["session"], o["restarted"]) for o in done["others"]) == [("one", True), ("two", True)], done
        for name in ("one", "two"):
            assert program_of(pid(name, mine)) == os.path.realpath(mine)
        assert json.loads(at("one", mine, "get", "cat").stdout)["pid"] == cat and pid("foreign", BC) == before["foreign"]
        assert json.loads(at(bc.env["BC_SESSION"], mine, "update", "--all-sessions").stdout)["others"] == []
        os.replace(shutil.copy(BC, f"{bc.root}/newer"), mine)
        own = bc.env["BC_SESSION"]
        old = pid(own, mine)
        done = json.loads(at(own, mine, "update").stdout)
        assert done["restarted"] and len(done["others"]) == 2, "this bc is up to date, its core was not"
        now = pid(own, mine)
        assert now != old and program_of(now) == os.path.realpath(mine)
        assert not json.loads(at(own, mine, "update", "--version", done["now"]).stdout)["restarted"] and pid(own, mine) == now
    finally:
        for program, session in started:
            subprocess.run([program, "server", "stop"], env={**bc.env, "BC_SESSION": session}, capture_output=True, timeout=PATIENCE * 4)


def failed_start_says_why(bc):
    bc("run", "true")
    bc("server", "stop")
    os.chmod(f"{bc.state}/state.json", 0)
    try:
        said = bc("ls", code=5)
        assert "the core did not start: " in said and "state.json" in said and f"its log is {bc.state}/core.log" in said, said
        assert not bc.processes(), "a start that fails leaves nothing"
    finally:
        os.chmod(f"{bc.state}/state.json", 0o600)
    bc("ls")
    bc("server", "stop")
    files = [f"{bc.state}/{name}" for name in ("owner.lock", "core.log")]
    with open(files[1], "a") as f:
        f.write("bc: an old line, which is no reason today\n")
    for path in files:
        os.chmod(path, 0o400)
    os.chmod(bc.state, 0o500)
    try:
        for call in (["ls"], ["server", "restart"]):
            said = bc.json(*call, code=5)["error"]["message"]
            assert said == f"the core did not start: cannot write in its folder: {files[1]}: Permission denied", said
    finally:
        os.chmod(bc.state, 0o700)
        for path in files:
            os.chmod(path, 0o600)
    bc("ls")


def files_are_private(bc):
    """Without a runtime folder everything is in the state folder, which others can often enter."""
    del bc.env["XDG_RUNTIME_DIR"]
    bc.run = bc.state
    os.makedirs(bc.state)
    for folder in (bc.state, os.path.dirname(bc.state)):
        os.chmod(folder, 0o777)
    with open(f"{bc.state}/core.log", "w"):
        os.chmod(f"{bc.state}/core.log", 0o666)
    run(bc, BC, "run", "echo", "secret", umask=0)
    c = bc.client()
    c.ok("doc.set", name="plan", value="x", version=0)
    c.close()
    run(bc, BC, "run", "--bg", "--name", "cat", "cat", umask=0)
    bc("put", "cat", __file__)
    seen = 0
    for folder, folders, files in os.walk(os.path.dirname(bc.state)):
        for path in [folder, *(os.path.join(folder, name) for name in files)]:
            mode = os.lstat(path).st_mode
            assert stat.S_IMODE(mode) & 0o077 == 0, (path, oct(mode))
            seen += 1
    assert seen > 6, seen


def broken_files_are_all_kept(bc):
    for turn in ("first", "second", "third"):
        bc("server", "start")
        bc("server", "stop")
        with open(f"{bc.state}/docs.json", "w") as out:
            out.write(turn)
    bc("server", "start")
    kept = [open(f"{bc.state}/docs.json.bad{n}").read() for n in ("", "2", "3")]
    assert kept == ["first", "second", "third"], kept


def output_cannot_steer_a_terminal(bc):
    folder = f"{bc.root}/config/blood-core/templates"
    os.makedirs(folder)
    with open(f"{folder}/bad.md", "w") as out:
        out.write("---\ncommand: true\ndescription: a\u009b31mb\u202e\n---\nrole\n")
    bc("run", "--bg", "--name", "cat", "--label", "k=a\u009b31m\u202e", "cat")
    said = [bc("file", "read", HOSTILE, code=3), bc(HOSTILE, code=2), bc("get", HOSTILE, code=4), bc("get", HOSTILE, "--json", code=4),
            bc("templates"), bc("ls"), bc("get", "cat", "--json")]
    for text in said:
        assert not [ch for ch in text if ch != "\n" and (ord(ch) < 32 or 127 <= ord(ch) < 160 or ch == "\u202e")], repr(text)
    assert json.loads(said[-1])["labels"]["k"] == "a\u009b31m\u202e", "an agent still gets the exact text"
    assert "is a folder" in run(bc, BC, "file", "write", bc.root, code=6)


def exit_codes_say_what_went_wrong(bc):
    table = bc("help").split("Exit codes: ")[1].split("\n\n")[0]
    def gives(code, kind, *args):
        said = json.loads(bc(*args, code=code))["error"]
        assert said["kind"] == kind and f"{code} {kind}" in table.replace("\n", " "), (args, said)

    gives(7, "needs_target", "get")
    ask = r"printf '\033]7501;state=blocked\033\\'; exec cat"
    bc("run", "--bg", "--name", "ask", "sh", "-c", ask)
    until(lambda: (bc.json("get", "ask")["status"] or {}).get("state") == "blocked", "the question")
    assert "(ask)" in bc("get", code=7), "the candidates"
    gives(3, "not_found", "get", "t99")
    gives(4, "machine_unknown", "get", "nobox/t1")
    gives(6, "invalid_params", "keys", "ask", "no-such-key")
    gives(9, "blocked", "send", "ask", "x")
    gives(9, "blocked", "send", "ask", "x", "--if", "idle")
    gives(10, "status_mismatch", "send", "ask", "x", "--if", "idle", "--force")
    bc("kill", "ask")
    gives(11, "finished", "send", "ask", "x")
    assert "5 unavailable" in table.replace("\n", " ")


def errors_are_for_agents_too(bc):
    lost = json.loads(bc("get", "t99", "--json", code=3))["error"]
    assert lost["kind"] == "not_found" and lost["message"] and lost["hint"], lost
    wrong = json.loads(bc("--json", "ls", "--nonsense", code=2))["error"]
    assert wrong["kind"] == "usage" and "--nonsense" in wrong["message"], wrong
    assert json.loads(bc("get", "t99", code=3))["error"] == lost, "a program reads the error, asked for or not"
    out = bc("run", "sh", "-c", "exit 3", "--json", code=3)
    assert not out.startswith("{"), "an option after the program belongs to the program"
    assert bc("help") == bc("--help")
    named = {word for line in bc("help").splitlines() if line.startswith("  ") and line[2] != " " for word in line.split()[:1]}
    assert {"run", "schema", "update", "connect", "machine", "server", "events", "exec"} <= named


def every_command_explains_itself(bc):
    words = {word for line in bc("help").split("\n\n")[1].splitlines() if line.startswith("  ") and line[2] != " " for word in line.split()[0].strip(",").split("|")}
    for word in sorted(word for word in words if word.isalpha()):
        said = bc(word, "--help")
        assert word in said and said == bc("help", word) and "bc help shows" in said, (word, said)
    assert "no command nonsense" in bc("nonsense", "--help", code=2)
    assert "--help" in bc("run", "echo", "--help"), "an option of the program belongs to the program"
    assert not bc("run", "-h").startswith("bc: ") and bc("--version") == bc("-V")
    assert "--fresh is for restart" in bc("server", "start", "--fresh", code=2)
    assert bc("help").endswith("\nAgent? Run: bc --skill\n") and "bc send <t> <TEXT>" in bc("send", "t1", code=2)
    assert "bc run --bg" in bc("--skill") and "$BC_TERMINAL_ID" in bc("--skill")


def words_that_are_not_text_are_refused(bc):
    """The core would get other bytes than the ones that were typed."""
    for words in (["run", "echo", b"\xe2\x94"], ["send", "t1", b"\xff"], ["--json", "send", "t1", b"\xff"]):
        said = bc.bytes(*words)
        assert said.returncode == 2 and not said.stdout, said
        wrong = json.loads(said.stderr)["error"]
        assert wrong["kind"] == "usage" and "UTF-8" in wrong["message"], wrong
    assert bc.json("ls", "--all")["terminals"] == [], "nothing started"


def the_skill_to_install_is_valid(bc):
    with open(os.path.join(os.path.dirname(__file__), "../skills/blood-core/SKILL.md")) as f:
        first, name, about, last, *body = f.read().splitlines()
    assert (first, name, last) == ("---", "name: blood-core", "---")
    about = json.loads(about.removeprefix("description: "))
    assert 0 < len(about) < 1024 and "bc --skill" in "\n".join(body)


def people_get_a_table(bc):
    assert bc("ls", "--table") == "no live terminals\n"
    bc("run", "--bg", "--name", "top", "--cwd", "/tmp", "cat")
    bc("run", "--bg", "--name", "below", "--parent", "top", "--label", "where=here", "cat")
    bc("run", "sh", "-c", "exit 3", code=3)
    lines = [line.split() for line in bc("ls", "--table").splitlines()]
    assert lines == [["NAME", "AGENT", "WHERE", "STATUS"], ["t1", "top", "cat", "tmp", "running"], ["t2", "below", "cat", "here", "running"], ["1", "finished", "hidden", "(--all)"]], lines
    assert "\n  t2" in bc("ls", "--table") and "exit 3" in bc("ls", "--all", "--table")
    assert len(json.loads(bc("ls"))["terminals"]) == 2, "a pipe gets JSON"
    narrow = Tty(bc, command=["ls"], cols=26)
    narrow.shows(b"running\r\n1 finished")
    lines = narrow.seen.decode().splitlines()
    assert "WHERE" not in lines[0] and all(line.endswith("running") for line in lines[1:3]), lines
    one = Tty(bc, "below", command=["get"])
    one.shows(b"labels: where=here\r\n")
    assert b"t2 live, running (turn 0)\r\n  name: below\r\n  parent: t1\r\n  command: cat\r\n" in one.seen, one.seen
    assert bc.json("get", "below")["name"] == json.loads(bc("get", "below"))["name"] == "below"


def json_goes_before_or_after_the_command(bc):
    """What a program sees: JSON where it asks for it, an error with its kind, and a way on when it asks nothing."""
    made = json.loads(bc("--json", "run", "--bg", "--name", "cat", "cat"))
    assert made["name"] == "cat", made
    assert json.loads(bc("--json", "get", "cat"))["address"] == json.loads(bc("get", "cat", "--json"))["address"] == made["address"]
    assert json.loads(bc("--json", "file", "read", "/etc/hostname")) and json.loads(bc("--json", "machine", "ls"))["machines"] == []
    assert bc("--json", "run", "echo", "--json").count("--json"), "the second one belongs to the program"
    for seen in (json.loads(bc()), json.loads(bc("--json"))):
        assert [t["name"] for t in seen["terminals"]] == ["cat"] and "bc read <t>" in seen["commands"], seen
    for args, code, kind in ((["--json", "get", "t99"], 3, "not_found"), (["nonsense"], 2, "usage"), (["--json", "--nonsense"], 2, "usage"), (["send", "cat"], 2, "usage")):
        done = bc.bytes(*args)
        why = json.loads(done.stderr)["error"]
        assert done.returncode == code and not done.stdout and why["kind"] == kind and why["message"] and isinstance(why["hint"], str), (args, done)


def timeouts_take_a_fraction(bc):
    bc("run", "--bg", "--name", "cat", "cat")
    began = time.monotonic()
    bc("wait", "cat", "--output", "never", "--timeout", "0.3", code=None)
    assert 0.3 <= time.monotonic() - began < 5
    for bad in ("1.", ".5", "1.2.3", "-1", "x", "1e3", ""):
        bc("wait", "cat", "--timeout", bad, code=2)
    bc("read", "cat", "--lines", "1.5", code=2)


def status_names_core_and_holder(bc):
    """It starts a core, and names the processes that a person can look for."""
    first = bc.json("server", "status")
    assert first["core"]["id"] and first["core"]["name"] and first["installed_by"] is None, first
    bc("run", "--bg", "cat")
    now = bc.json("server", "status")
    holder = now["holder"]
    assert holder["pid"] == bc.holder() and holder["current"] and holder["terminals"] == 1 and now["holders"] == [holder], now
    again = json.loads(bc("server", "restart"))
    assert again["pid"] != now["pid"] and again["holder"] == holder, "a restart keeps the holder"
    assert json.loads(bc("server", "stop")) == {"stopped": True} and json.loads(bc("server", "stop")) == {"stopped": False}
    assert not bc.processes(), "nothing starts only to be stopped"
    assert json.loads(bc("server", "restart"))["holder"]["instance"] != holder["instance"]


def status_knows_who_updates_it(bc):
    """A package manager updates its own bc; and the same program in another file is still the current one."""
    for folder, name in (("Cellar/bc/1", "homebrew"), ("nix/store/x-bc", "nix"), ("mise/installs/bc", "mise")):
        os.makedirs(f"{bc.root}/{folder}")
        mine = f"{bc.root}/{folder}/bc"
        shutil.copy(BC, mine)
        bc("server", "stop")
        said = json.loads(run(bc, mine, "server", "restart"))
        assert said["installed_by"] == name and said["holder"]["current"], said
        refused = json.loads(run(bc, mine, "update", "--json", "--from", BC, code=1))["error"]
        assert refused["kind"] == "refused" and refused["message"] == f"{mine} belongs to {name}", refused
    if os.getuid():
        os.makedirs(f"{bc.root}/shut")
        shutil.copy(BC, f"{bc.root}/shut/bc")
        bc("server", "stop")
        os.chmod(f"{bc.root}/shut", 0o555)
        try:
            said = json.loads(run(bc, f"{bc.root}/shut/bc", "server", "restart"))
            refused = json.loads(run(bc, f"{bc.root}/shut/bc", "update", "--json", "--from", BC, code=1))["error"]
        finally:
            os.chmod(f"{bc.root}/shut", 0o755)
        assert said["installed_by"] == "system package manager", said
        assert refused["kind"] == "refused" and refused["message"] == f"{bc.root}/shut isn't writable by you", refused


def a_cut_off_command_says_that_the_core_restarted(bc):
    bc("run", "--bg", "--name", "cat", "cat")
    core = bc.core()
    before = descriptors(core)
    waits = subprocess.Popen([BC, "exec", "sleep", "60"], env=bc.env, stderr=subprocess.PIPE, stdout=subprocess.DEVNULL, text=True)
    until(lambda: descriptors(core) > before, "the command to connect")
    bc("get", "cat")
    bc("server", "restart")
    assert waits.wait(PATIENCE) == 1
    why = json.loads(waits.stderr.read())["error"]
    assert why["kind"] == "lost" and "restarted" in why["message"], why


def another_session_has_no_caller(bc):
    """An address means nothing to the core of another session."""
    bc("run", "--bg", "--name", "sh", "sh")
    other = {**bc.env, "BC_SESSION": "other"}
    try:
        first = subprocess.run([BC, "run", "--json", "--bg", "cat"], env=other, capture_output=True, text=True, timeout=PATIENCE)
        assert json.loads(first.stdout)["address"] == bc.json("get", "sh")["address"], first
        for session, name, parent in (("e2e", "near", bc.json("get", "sh")["address"]), ("other", "far", None)):
            line = f"BC_SESSION={session} {BC} run --bg --name {name} cat"
            bc("send", "sh", line)
            env = other if session == "other" else bc.env
            def made():
                said = subprocess.run([BC, "get", name, "--json"], env=env, capture_output=True, text=True, timeout=PATIENCE)
                return json.loads(said.stdout) if said.returncode == 0 else None
            assert until(made, f"the terminal {name}")["parent"] == parent
    finally:
        subprocess.run([BC, "server", "stop"], env=other, capture_output=True, timeout=PATIENCE)


def kinds_name_the_problem(bc):
    """A name in use, a live terminal, and a transfer that goes wrong."""
    bc("run", "--bg", "--name", "cat", "cat")
    c = bc.client()
    assert c.refused("terminal.run", argv=["cat"], name="cat") == "name_taken"
    assert c.refused("terminal.rm", terminal="cat") == "live"
    assert c.refused("terminal.put_abort", transfer="../x") == "invalid_params"
    begin = lambda id: c.ok("terminal.put_begin", terminal="cat", name="f", bytes=6, transfer=id)
    piece = lambda id, at, text: dict(transfer=id, offset=at, data=base64.b64encode(text).decode())
    one, two = "a" * 16, "b" * 16
    begin(one)
    assert c.refused("terminal.put_chunk", **piece(one, 3, b"abc")) == "invalid_params"
    assert c.refused("terminal.put_chunk", **piece(one, 0, b"abcdefg")) == "invalid_params"
    assert c.ok("terminal.put_chunk", **piece(one, 0, b"abc"))["bytes"] == 3, "a wrong piece does not end the transfer"
    begin(two)
    c.ok("terminal.kill", terminal="cat")
    assert c.refused("terminal.put_chunk", **piece(two, 0, b"abc")) == "finished"
    assert c.refused("terminal.put_chunk", **piece(two, 0, b"abc")) == "not_found"
    here = c.ok("server.status")["core"]["name"]
    me, first = bc.json("server", "status")["core"], bc.json("run", "--bg", "--name", "first", "cat")["address"]
    for mine in (here, me["name"], me["id"]):
        assert bc.json("get", f"{mine}/{first}")["address"] == bc.json("get", f"{mine}/first")["address"] == first
    bc("send", f"{here}/first", "by the own name")
    bc.reads(f"{here}/{first}", "by the own name")
    assert "no terminal" in bc("get", f"{here}/t99", code=3) and "no terminal" in bc("get", f"{here}/a/b", code=3)
    asks = r"printf '\033]7501;state=blocked:kind=permission\007'; exec cat"
    bc("run", "--bg", "--name", "asks", asks)
    until(lambda: bc.json("get", "asks")["status"], "the question")
    assert "blocked (permission)" in bc("send", "asks", "y", code=9)
    config(bc, "config.toml", 'detach_key = "alt+x"')
    assert "detach_key" in bc("attach", "asks", code=8), "wrong settings are named before the missing terminal"


def one_string_is_a_line_for_the_shell(bc):
    assert bc("run", "echo one; exit 3", code=3) == "one\n[bc] t1 exited (exit 3)\n"
    assert bc("run", "--cwd", "/usr", "pwd && echo $0") == "/usr\n/bin/sh\n"
    made = bc.json("run", "--bg", "--name", "line", "echo ready | cat; exec cat")
    bc.reads("line", "ready")
    assert made["agent"] == "sh" and bc.json("get", "line")["argv"] == ["/bin/sh", "-c", "echo ready | cat; exec cat"]
    assert bc("run", "echo", "a  b; c") == "a  b; c\n", "two words are a program and its argument"
    bc("run", "true")
    assert bc.client().refused("terminal.run", argv=["true"], line="true") == "invalid_params"


def names_and_labels_are_checked(bc):
    for name in ("a/b", "t9", "t1234567890123", "", "A", "a b", "-a", "a" * 33):
        assert json.loads(bc("--json", "run", "--bg", "--name", name, "cat", code=6))["error"]["kind"] == "invalid_params", name
    bc("run", "--bg", "--name", "worker", "--label", "keep=1", "--label", "none=", "cat")
    assert bc.json("get", "worker")["labels"] == {"keep": "1"}, "an empty value is no label"
    assert "t1" in bc("run", "--bg", "--name", "worker", "cat", code=1)
    bc("kill", "worker")
    until(lambda: bc.json("get", "t1")["state"] == "finished", "the end of the first one")
    assert bc.json("run", "--bg", "--name", "worker", "cat")["address"] == "t2", "a finished one does not hold its name"
    assert [t["name"] for t in bc.json("ls", "--all")["terminals"]] == ["worker", "worker"]


def programs_get_the_main_facts(bc):
    made = bc.json("run", "--bg", "--label", "where=lab / main", "--cwd", "/", "sleep", "100")
    assert made == {"address": "t1", "state": "live", "turn": 0, "cwd": "/", "agent": "sleep", "where": "lab / main"}, made
    bc("run", "sh", "-c", "exit 0")
    for said in (bc("ls", "--all"), bc("--json", "ls", "--all"), bc("ls", "--all", "--json")):
        listed = json.loads(said)
        assert listed["terminals"] == [made, {"address": "t2", "state": "finished", "turn": 0, "exit_code": 0, "reason": "exited", "cwd": os.getcwd(), "agent": "sh"}], listed
        assert "machines" not in listed and listed["hidden_finished"] == 0
    ran = bc.json("run", "--json", "echo", "hi")
    assert (ran["address"], ran["output"], ran["exit_code"]) == ("t3", "hi", 0) and "argv" not in ran, ran
    for words in (("--json", "ls", "--table"), ("ls", "--table", "--json")):
        assert json.loads(bc(*words, code=2))["error"]["kind"] == "usage"
    c = bc.client()
    for record in (c.ok("terminal.get", terminal="t1"), c.ok("terminal.list")["terminals"][0], c.ok("events.subscribe")["terminals"][0]):
        assert "argv" in record and "created_ms" in record and "news" not in record, record


SCENARIOS = [
    the_skill_to_install_is_valid, words_that_are_not_text_are_refused,
    one_string_is_a_line_for_the_shell, names_and_labels_are_checked, programs_get_the_main_facts,
    json_goes_before_or_after_the_command, timeouts_take_a_fraction, status_names_core_and_holder, status_knows_who_updates_it,
    a_cut_off_command_says_that_the_core_restarted, another_session_has_no_caller, kinds_name_the_problem,
    update_keeps_programs, the_install_script_installs_and_updates, a_new_bc_installs_itself, update_goes_back_when_the_holder_is_foreign, a_program_around_bc_sees_its_core_end, update_finds_other_sessions, every_command_explains_itself, people_get_a_table, failed_start_says_why, files_are_private, broken_files_are_all_kept, output_cannot_steer_a_terminal,
    errors_are_for_agents_too,
    exit_codes_say_what_went_wrong,
]
