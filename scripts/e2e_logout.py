"""What happens to programs when the last login of their user ends. Every systemd here is a false one."""
import getpass
import json
import os

from e2e_config import log
from harness import Bc, linux_only, until

ME = getpass.getuser()

TOOLS = {
    "loginctl": """echo "$*" >>"$root/calls"
while [ -e "$root/wait" ]; do sleep 0.01; done
[ -e "$root/allow" ] && : >"$root/var/lib/systemd/linger/$4" """,
    "id": "echo ${LOGIN_NAME-ann}",
    "cat": 'case $1 in /proc/self/cgroup) echo "0::/user.slice/$PLACE" ;; *) exec /usr/bin/cat "$@" ;; esac',
    "busctl": """for last; do :; done
case $last in
UserStopDelayUSec) echo "t $(/usr/bin/cat "$root/delay")" ;;
KillUserProcesses) echo "b true" ;;
KillExcludeUsers) echo 'as 1 "root"' ;;
KillOnlyUsers) echo "as 0" ;;
Environment) echo asked >>"$root/asked"; while [ -e "$root/slow" ]; do sleep 0.01; done; exec /usr/bin/cat "$root/environment" ;;
esac""",
}


def systemd(bc, *marks, delay="10000000"):
    """Gives `bc` a false systemd, and the runtime folder that a login has there."""
    root, home = f"{bc.root}/sys", f"{bc.root}/sys/run/user/{os.getuid()}"
    for folder in (f"{home}/systemd/private", f"{root}/bin", f"{root}/var/lib/systemd/linger"):
        os.makedirs(folder)
    os.chmod(home, 0o700)
    for tool, text in TOOLS.items():
        with open(f"{root}/bin/{tool}", "w") as f:
            f.write(f"#!/bin/sh\nroot={root}\n{text}\n")
        os.chmod(f"{root}/bin/{tool}", 0o755)
    for name, text in [("delay", delay), *((mark, "") for mark in marks)]:
        with open(f"{root}/{name}", "w") as f:
            f.write(text)
    bc.env = {**bc.env, "BC_TEST_ISOLATED": root, "XDG_RUNTIME_DIR": home}
    bc.run = f"{home}/blood-core/e2e"
    return root


def calls(root):
    with open(f"{root}/calls") as f:
        return f.read().splitlines()


def outlives(record):
    return record.get("keeps_running_after_logout"), record.get("logout_linger_user")


def a_core_asks_once_to_outlive_the_logout(bc):
    root = systemd(bc, "allow", "wait")
    c = bc.client()
    assert outlives(c.ok("hello")) == (None, ME)
    c.ok("events.subscribe")
    os.remove(f"{root}/wait")
    beat = until(lambda: (m := c.read()).get("method") == "heartbeat" and m["params"], "the news")
    assert outlives(beat) == (True, ME), beat
    assert outlives(bc.json("server", "status")) == (True, ME)
    assert f"turned on lingering for {ME}" in log(bc)
    bc("server", "restart")
    assert outlives(bc.client().ok("hello")) == (True, ME)
    assert calls(root) == [f"--no-ask-password enable-linger -- {ME}"], "it asks only as long as the user does not linger"


def a_core_says_what_a_logout_ends(bc):
    systemd(bc)
    bc("server", "start")
    until(lambda: outlives(bc.json("server", "status")) == (False, ME), "the answer of systemd")
    assert f"sudo loginctl enable-linger -- {ME}" in log(bc)
    with Bc() as other:
        systemd(other, delay="18446744073709551615")
        other("server", "start")
        until(lambda: "enable-linger" in log(other), "the refusal")
        for _ in range(3):
            assert outlives(other.json("server", "status")) == (None, ME), "nobody proved that they end"


def no_systemd_no_word_about_logout(bc):
    """Another runtime folder than the one of the login is apart from the account on purpose."""
    assert outlives(bc.client().ok("hello")) == (None, None)
    with Bc() as other:
        root, own = systemd(other, "allow"), f"{other.root}/run"
        other.env["XDG_RUNTIME_DIR"], other.run = own, f"{own}/blood-core/e2e"
        assert outlives(other.client().ok("hello")) == (None, None)
        assert not os.path.exists(f"{root}/calls")


def machines_say_what_a_logout_ends(a):
    def joined(name, *marks, **env):
        with Bc() as b:
            systemd(b, *marks)
            b.env.update(env)
            b("server", "start")
            done = a.bytes("machine", "add", "--name", name, "--session", "e2e", "--via", b.via())
            assert done.returncode == 0 and json.loads(done.stdout)["state"] == "connected", done
            now, = (m for m in a.json("machine", "ls")["machines"] if m["name"] == name)
            return done.stderr.decode(), outlives(now)

    said, now = joined("one")
    assert "programs on one end when your last login there ends" in said and f"sudo loginctl enable-linger -- {ME}" in said, said
    assert now == (False, ME), now
    said, now = joined("two", "allow", PLACE="session-4.scope")
    assert "end with the login that started bc" in said and "systemd-run --user --scope bc server start" in said, said
    assert now == (True, ME), now
    assert joined("three", "allow", PLACE="session-4.scope", LOGIN_NAME="root")[0] == "", "root is left out there"
    assert joined("four", "allow", PLACE="docker")[0] == ""


SCENARIOS = [linux_only("it has no systemd")(one) for one in (a_core_asks_once_to_outlive_the_logout, a_core_says_what_a_logout_ends, no_systemd_no_word_about_logout, machines_say_what_a_logout_ends)]
