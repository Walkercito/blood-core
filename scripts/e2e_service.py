"""The core and the holder as services of a systemd. A false `systemd-run` starts them, and keeps the real one out."""
import json
import os
import subprocess
import sys

from e2e_config import config, log
from e2e_logout import systemd
from e2e_restart import variables
from harness import MAC, linux_only, proc, until

if MAC:
    import mac

RUN = f"""#!{sys.executable}
import json, os, re, shutil, subprocess, sys
root = ROOT
if os.path.exists(f"{{root}}/refuses"): sys.exit("Failed to connect to bus")
words = sys.argv[1:]
with open(f"{{root}}/units", "a") as f: f.write(json.dumps(words) + "\\n")
if "--service-type=oneshot" in words:
    open(f"{{root}}/between", "w").close()
    sys.exit()
at = words.index("--")
given = dict(w.removeprefix("--property=").removeprefix("--").split("=", 1) for w in words[:at] if "=" in w)
folder = os.path.join(os.environ["XDG_RUNTIME_DIR"], given["RuntimeDirectory"])
rights = [os.stat(p).st_mode & 0o777 for p in (folder, given["EnvironmentFile"])]
if rights != [0o700, 0o600]: sys.exit(f"open to others: {{rights}}")
env = {{"BC_SOCKET": "/elsewhere", "SSH_TTY": "/dev/pts/0", "PATH": "/usr/bin"}}
with open(given["EnvironmentFile"]) as f:
    for name, value in re.findall(r'(\\w+)="((?:[^"\\\\]|\\\\.)*)"\\n', f.read(), re.S):
        env[name] = re.sub(r"\\\\(.)", r"\\1", value, flags=re.S)
for name in given["UnsetEnvironment"].split(): env.pop(name, None)
env["INVOCATION_ID"] = "1"
argv = [w.replace("$$", "$") for w in words[at + 1:]]
if os.path.exists(f"{{root}}/dies"): argv = ["/bin/false"]
source = given.get("StandardInput", "file:/dev/null").removeprefix("file:")
started, starts = os.pipe()
if os.fork():
    os.close(starts)
    sys.exit(os.read(started, 1) != b"1")
os.setsid()
with open(source) as stdin, open(given["StandardError"].removeprefix("append:"), "a") as err:
    child = subprocess.Popen(argv, env=env, cwd="/", stdin=stdin, stdout=subprocess.DEVNULL, stderr=err, start_new_session=True)
os.write(starts, b"1")
os.closerange(0, 10)
child.wait()
shutil.rmtree(folder, ignore_errors=True)
"""
CONTROL = """#!/bin/sh
root=ROOT
[ "$*" = "--user start bc-shutdown.service" ] && [ -e "$root/between" ]
"""
SECRET = 'a "b" $HOME \\ `c`\nd'


def manager(bc, *marks, wanted=True):
    root = systemd(bc, *marks)
    for tool, text in ("systemd-run", RUN.replace("ROOT", repr(root), 1)), ("systemctl", CONTROL.replace("ROOT", root, 1)):
        with open(f"{root}/bin/{tool}", "w") as f:
            f.write(text)
        os.chmod(f"{root}/bin/{tool}", 0o755)
    if wanted:
        config(bc, "config.toml", "service = true\n")
    bc.env = {**bc.env, "SHELL": "/bin/sh", "SECRET": SECRET}
    return root


def units(root):
    try:
        with open(f"{root}/units") as f:
            return [json.loads(line) for line in f]
    except FileNotFoundError:
        return []


def folders(bc):
    home = bc.env["XDG_RUNTIME_DIR"]
    return sorted(f"{home}/{name}" for name in os.listdir(home) if name.startswith("bc-"))


def what(unit):
    return next(w for w in unit if w.startswith("--unit=")).removeprefix("--unit=").rsplit("-", 1)[0]


def a_core_can_be_a_service(bc):
    root = manager(bc)
    bc("server", "start")
    between, core, holder = units(root)
    assert "--unit=bc-shutdown.service" in between and "--property=RemainAfterExit=yes" in between
    assert (what(holder), what(core)) == ("bc-holder", "bc-core")
    assert "--property=Before=bc-shutdown.service" in holder and "--property=After=bc-shutdown.service" in core
    assert "--property=KillMode=process" in holder and "--property=KillMode=process" in core
    assert not any("$HOME" in word or "SECRET" in word for unit in units(root) for word in unit), "a command line is public"
    assert len(folders(bc)) == 2 and not any(os.listdir(folder) for folder in folders(bc)), "the environment does not stay"
    assert variables(bc, "seen", "SSH_TTY", "INVOCATION_ID", "BC_SOCKET") == ["none"] * 3
    assert bc("exec", "--", "sh", "-c", 'printf %s "$SECRET"') == SECRET
    bc("server", "stop")
    until(lambda: not folders(bc), "the services to end")


def a_service_hands_over_to_a_service(bc):
    root = manager(bc)
    bc.client().ok("terminal.run", argv=["cat"], keep=True, name="a", env={"MINE": "1"})
    before = bc.core()
    bc("server", "restart")
    assert bc.core() != before
    assert [what(unit) for unit in units(root)][1:] == ["bc-core", "bc-holder", "bc-core"]
    assert any(w.startswith("--property=StandardInput=file:") for w in units(root)[-1])
    until(lambda: len(folders(bc)) == 2, "the old core to end")
    assert not any(os.listdir(folder) for folder in folders(bc)), "what a core leaves does not stay"
    os.kill(bc.json("get", "a")["pid"], 9)
    until(lambda: "sh" in proc(bc.json("get", "a").get("pid", 0), "comm"), "the shell")
    bc("send", "a", 'echo "mine=$MINE"')
    bc.reads("a", "mine=1")


def a_service_listens_where_it_was_told(bc):
    root = manager(bc)
    os.mkdir(f"{bc.root}/own", 0o700)
    core = f"{bc.root}/own/core.sock"
    bc.env = {**bc.env, "BC_SOCKET": core, "BC_TRANSPORT": "tcp"}
    bc("server", "start")
    try:
        assert os.path.isfile(core), "a loopback record is at the path"
        holder, = [unit for unit in units(root) if what(unit) == "bc-holder"]
        assert holder[-3] == "holder" and holder[-2].startswith(f"{bc.root}/own/") and holder[-1] == core, holder[-3:]
        bc("server", "restart")
        assert os.path.isfile(core) and [what(unit) for unit in units(root)][-1] == "bc-core"
        assert units(root)[-1][-2:] == ["core", core]
        assert bc("exec", "--", "printenv", "BC_TRANSPORT").strip() == "tcp"
    finally:
        bc("server", "stop")
    until(lambda: not folders(bc), "the services to end")


def without_systemd_it_starts_anyway(bc):
    root = manager(bc, "refuses")
    bc("server", "start")
    assert "systemd did not start the core, so it starts without: systemd-run failed: Failed to connect to bus" in log(bc)
    assert not units(root) and not folders(bc)
    before = bc.core()
    os.remove(f"{root}/refuses")
    bc("server", "restart")
    assert bc.core() != before and [what(unit) for unit in units(root)][1:] == ["bc-core"]


def a_service_that_ends_at_once_is_said(bc):
    manager(bc, "dies")
    said = bc("server", "start", code=5)
    assert "did not start" in said, said
    assert not folders(bc)


def nobody_gets_a_service_unasked(bc):
    root = manager(bc, wanted=False)
    bc("server", "start")
    bc("server", "restart")
    assert not units(root) and not folders(bc)


def a_core_is_apart_from_the_app_that_asked(bc):
    """macOS ends an app with its coalition, which only a job of launchd leaves."""
    line = f"umask 027; ulimit -n 300; exec {bc.bin} server start"
    subprocess.run(["sh", "-c", line], env=bc.env, check=True, capture_output=True, timeout=20)
    assert bc("exec", "--", "sh", "-c", "umask; ulimit -n") == "0027\n300\n", "a program has the bounds of the one who asked"
    if MAC:
        assert "launchd" not in log(bc), log(bc)
        assert mac.coalition(bc.core()) != mac.coalition(os.getpid())
        assert mac.coalition(bc.holder()) != mac.coalition(os.getpid())
        assert not [name for name in os.listdir(mac.own_temp()) if name.startswith("bc-start-")]


SCENARIOS = [
    a_core_is_apart_from_the_app_that_asked, *map(linux_only("it has no systemd"), (
    a_service_listens_where_it_was_told,
    a_core_can_be_a_service, a_service_hands_over_to_a_service, without_systemd_it_starts_anyway,
    a_service_that_ends_at_once_is_said, nobody_gets_a_service_unasked,
    )),
]
