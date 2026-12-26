"""The environment of a core that something starts: the login shell, or the caller."""
import fcntl
import json
import os
import pwd
import signal
import subprocess
import time

import harness
from e2e_config import log
from e2e_restart import other_shell, variables
from harness import proc, until

SYSTEM_PATH = "/usr/local/sbin:/usr/local/bin:/usr/sbin:/usr/bin:/sbin:/bin"


def profile(bc, name, text):
    with open(f"{bc.root}/home/{name}", "w") as f:
        f.write(text)


def stop(bc):
    """Ends the core, the holder and their programs, so that the next command starts a core."""
    bc("server", "stop", code=None)
    until(lambda: not bc.processes(), "every process to end")


def a_command_starts_a_core_as_a_login_does(bc):
    bc.env = {**bc.env, "PATH": f"/caller/only:{bc.env['PATH']}", "CALLER": "1", "SSH_TTY": "/dev/far",
              "SSH_CONNECTION": "a 1 b 2", "SSH_CLIENT": "a 1 2", "OSC7577_TOKEN": "f" * 32}
    for shell, file in [("/bin/bash", ".bash_profile"), ("/bin/zsh", ".zprofile"), ("/bin/sh", ".profile")]:
        profile(bc, file, "echo hello; echo oops >&2; printf 'x=1\\0y=2\\0'\n"
                          'export PATH="/own/bin:$PATH" FROM_LOGIN="two words" SAW="$SSH_TTY" XDG_STATE_HOME=/elsewhere\n'
                          "NOT_EXPORTED=1\n")
        bc.env["SHELL"] = shell
        path, login, saw, *absent = variables(bc, "seen", "PATH", "FROM_LOGIN", "SAW", "CALLER", "NOT_EXPORTED", "SSH_TTY",
                                              "SSH_CONNECTION", "SSH_CLIENT", "BC_LOGIN", "x")
        assert (login, saw) == ("two words", "/dev/far"), (shell, login, saw)
        assert absent == ["none"] * 7, (shell, absent)
        folders = path.split(":")
        assert folders[0] == "/own/bin" and len(folders) == len(set(folders)), (shell, path)
        assert folders.index("/caller/only") > folders.index("/usr/bin"), (shell, path)
        for pid in (bc.core(), bc.holder()):
            assert "f" * 32 not in proc(pid, "environ"), (shell, "the token is in a server")
        assert "login shell" not in log(bc), log(bc)
        stop(bc)


def a_login_knows_who_the_user_is(bc):
    for name in ("USER", "LOGNAME", "SHELL"):
        bc.env.pop(name, None)
    me = pwd.getpwuid(os.getuid())
    assert variables(bc, "seen", "USER", "LOGNAME", "SHELL") == [me.pw_name, me.pw_name, me.pw_shell]


def who_starts_a_core_on_purpose_gives_the_environment(bc):
    profile(bc, ".profile", "export FROM_LOGIN=1\n")
    bc.env = {**bc.env, "SHELL": "/bin/sh", "CALLER": "1"}
    bc("server", "start")
    assert variables(bc, "seen", "CALLER", "FROM_LOGIN") == ["1", "none"]
    stop(bc)
    assert variables(bc, "seen", "CALLER", "FROM_LOGIN") == ["none", "1"]
    profile(bc, ".profile", "export FROM_LOGIN=2\n")
    bc("server", "restart")
    assert variables(bc, "seen", "CALLER", "FROM_LOGIN") == ["none", "1"], "a plain restart keeps the environment"
    bc("server", "restart", "--fresh")
    assert variables(bc, "seen", "CALLER", "FROM_LOGIN") == ["1", "none"]
    old = other_shell(bc, CALLER="2")
    bc("server", "restart")
    assert variables(bc, "seen", "CALLER") == ["1"]
    bc.env = old
    bc.crash()
    assert variables(bc, "seen", "CALLER", "FROM_LOGIN") == ["none", "2"], "after a loss a command starts it"
    stop(bc)
    bc("server", "restart", "--fresh")
    assert variables(bc, "seen", "CALLER", "FROM_LOGIN") == ["1", "none"], "without a core it is a start"


def a_start_over_ssh_reads_the_startup_files(bc):
    """sshd starts a command without a login, so its shell lacks what a login sets."""
    profile(bc, ".profile", "export FROM_LOGIN=1 BOTH=login XDG_CONFIG_HOME=/nowhere\n")
    names = "CALLER", "FROM_LOGIN", "BOTH", "SSH_CONNECTION"
    bc.env = {**bc.env, "SHELL": "/bin/sh", "CALLER": "1", "BOTH": "caller", "SSH_CONNECTION": "a 1 b 2"}
    bc("server", "start")
    assert variables(bc, "seen", *names) == ["1", "1", "login", "none"]
    stop(bc)
    profile(bc, ".profile", "exit 3\n")
    bc("server", "start")
    assert variables(bc, "seen", *names) == ["1", "none", "caller", "none"], "a bad profile does not stop it"
    stop(bc)
    profile(bc, ".profile", "export FROM_LOGIN=1\n")
    bc.env = {**bc.env, "BC_SCOPE": "x"}
    bc("server", "start")
    assert variables(bc, "seen", *names) == ["1", "none", "caller", "none"], "a program of a core has its environment"


def a_login_has_a_folder_for_temporary_files(bc):
    bc.env = {**bc.env, "SHELL": "/bin/sh", "TMPDIR": "/caller"}
    assert variables(bc, "seen", "TMPDIR") == ["/tmp"], "the folder of one caller is not for all programs"
    stop(bc)
    profile(bc, ".profile", "export TMPDIR=/own\n")
    assert variables(bc, "seen", "TMPDIR") == ["/own"]


def a_fresh_restart_that_another_start_overtakes_keeps_its_word(bc):
    """The lock is what a core takes first. One that holds it brings its own environment, which nobody asked for. Without
    an answer the lock belongs to a core that still writes, and the next one waits longer than its caller."""
    def cores():
        return [p for p in bc.processes() if proc(p, "cmdline").split("\0")[1:2] == ["core"]]

    bc.env = {**bc.env, "SHELL": "/bin/sh", "CALLER": "old"}
    bc("server", "start")
    stop(bc)
    with open(f"{bc.state}/owner.lock") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        said = json.loads(bc("--json", "server", "restart", "--fresh", code=5))["error"]
        assert said["kind"] == "unavailable" and "still has the records" in said["message"] and said["hint"], said
        waits, = cores()
        os.kill(waits, signal.SIGKILL)
        until(lambda: not bc.processes(), "the core that waits to go")
        late = subprocess.Popen([harness.BC, "server", "restart", "--fresh"], env={**bc.env, "CALLER": "new"}, stdout=subprocess.DEVNULL)
        until(lambda: cores(), "the start that finds the lock")
        slow, = cores()
        for pid in (slow, late.pid):
            os.kill(pid, signal.SIGSTOP)
        fcntl.flock(lock, fcntl.LOCK_UN)
    bc("server", "start")
    for pid in (slow, late.pid):
        os.kill(pid, signal.SIGCONT)
    assert late.wait(harness.PATIENCE) == 0
    assert variables(bc, "seen", "CALLER") == ["new"]


def entries_without_a_name_do_not_stop_a_core(bc):
    """Some systems and tools leave entries such as `=C:=/there` in an environment."""
    bc.env = {**bc.env, "SHELL": "/bin/sh", "CALLER": "1"}

    def odd(*args):
        done = subprocess.run(["env", "=C:=/there", harness.BC, *args], env=bc.env, capture_output=True, text=True, timeout=harness.PATIENCE)
        assert done.returncode == 0, (args, done)

    for args in (["server", "start"], ["server", "restart"], ["server", "restart", "--fresh"], ["run", "true"]):
        odd(*args)
        assert variables(bc, "seen", "CALLER") == ["1"], args
    stop(bc)
    odd("run", "true")


def a_bad_profile_does_not_stop_a_core(bc):
    bc.env["SHELL"] = "/bin/sh"
    cases = [("setsid sleep 61 & sleep 61", "it took longer than 5 s"), ("echo s3cret >&2; exit 3", "it ended with status 3"),
             ("head -c 2000000 /dev/zero", "it printed more than 1048576 bytes"), ("kill -9 $$", "it was ended by signal 9"),
             ("exit 0", "it did not get as far as to show it")]
    for text, why in cases:
        profile(bc, ".profile", f"export FROM_LOGIN=1\n{text}\n")
        began = time.monotonic()
        path, login = variables(bc, "seen", "PATH", "FROM_LOGIN")
        assert time.monotonic() - began < 8, (text, "the start took too long")
        assert login == "none" and path.startswith(SYSTEM_PATH), (text, path, login)
        said = log(bc)
        assert f"bc: note: the login shell /bin/sh gave no environment: {why}\n" in said, (text, said)
        assert "s3cret" not in said, "what a profile prints is not for the log"
        assert set(bc.processes()) == {bc.core(), bc.holder()}, (text, "the profile left a process")
        stop(bc)
        os.remove(f"{bc.state}/core.log")
    bc.env["SHELL"] = "/no/such/shell"
    assert variables(bc, "seen", "FROM_LOGIN") == ["none"]
    assert "/no/such/shell gave no environment: it cannot be run: " in log(bc), log(bc)


def a_profile_that_prints_too_much_goes_no_further(bc):
    bc.env["SHELL"] = "/bin/sh"
    went_on = f"{bc.root}/home/went-on"
    for turn in range(12):
        profile(bc, ".profile", f"head -c 4000000 /dev/zero{' >&2' * (turn % 2)}\n: >'{went_on}'\n")
        bc("run", "true")
        stop(bc)
        assert not os.path.exists(went_on), (turn, "the shell ran the next line")


def a_profile_leaves_no_child(bc):
    bc.env["SHELL"] = "/bin/sh"
    profile(bc, ".profile", "sleep 61 &\nexport FROM_LOGIN=1\n")
    began = time.monotonic()
    assert variables(bc, "seen", "FROM_LOGIN") == ["1"]
    assert time.monotonic() - began < 4, "the start waited for a child of the profile"
    assert set(bc.processes()) == {bc.core(), bc.holder()}


def a_profile_that_runs_bc_does_not_start_a_core(bc):
    """It would wait for the core that waits for the profile."""
    profile(bc, ".profile", f'"{harness.BC}" ls >"$HOME/said" 2>&1; echo "$?" >>"$HOME/said"; export FROM_LOGIN=1\n')
    bc.env["SHELL"] = "/bin/sh"
    assert variables(bc, "seen", "FROM_LOGIN") == ["1"]
    with open(f"{bc.root}/home/said") as f:
        said = f.read()
    assert "login environment capture" in said and "BC_LOGIN" in said and said.split()[-1] != "0", said
    assert "login shell" not in log(bc), log(bc)


def an_old_capture_mark_does_not_stop_a_start(bc):
    """A daemon that a startup file left gives the mark to all that it starts."""
    profile(bc, ".profile", "export FROM_LOGIN=1\n")
    bc.env = {**bc.env, "SHELL": "/bin/sh", "BC_LOGIN": "/stale"}
    bc("server", "start")
    assert variables(bc, "seen", "BC_LOGIN", "FROM_LOGIN") == ["none", "none"]
    stop(bc)
    assert variables(bc, "seen", "BC_LOGIN", "FROM_LOGIN") == ["none", "1"]
    assert bc("exec", "printf %s ${BC_LOGIN-none}") == "none", "exec hands the mark of its caller on"


def variables_that_are_not_text_are_left_out_with_a_line(bc):
    profile(bc, ".profile", "export ODD=$(printf 'secret\\377') FROM_LOGIN=1\n")
    bc.env["SHELL"] = "/bin/sh"
    assert variables(bc, "seen", "FROM_LOGIN", "ODD") == ["1", "none"]
    assert "ODD" in log(bc) and "secret" not in log(bc), log(bc)
    stop(bc)
    bc.env["OTHER"] = "secret\udcff"
    bc("server", "start")
    assert "OTHER" in log(bc) and "secret" not in log(bc), log(bc)


SCENARIOS = [
    an_old_capture_mark_does_not_stop_a_start,
    a_profile_that_runs_bc_does_not_start_a_core,
    variables_that_are_not_text_are_left_out_with_a_line,
    a_command_starts_a_core_as_a_login_does, a_login_knows_who_the_user_is, who_starts_a_core_on_purpose_gives_the_environment,
    a_start_over_ssh_reads_the_startup_files, a_login_has_a_folder_for_temporary_files,
    a_bad_profile_does_not_stop_a_core, a_profile_that_prints_too_much_goes_no_further, a_profile_leaves_no_child, entries_without_a_name_do_not_stop_a_core,
    a_fresh_restart_that_another_start_overtakes_keeps_its_word,
]
