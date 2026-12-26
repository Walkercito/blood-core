"""Machines: cores on this computer that reach each other through `--via`, and through an own ssh server."""
import contextlib
import getpass
import json
import os
import signal
import socket
import subprocess
import threading
import time

from e2e_config import config
from e2e_update import left_behind
from e2e_viewers import Tty
from guard import proc
from harness import Bc, cpu_s, until


def script(bc, name, text):
    """A `--via` command of our own; the remote line is its last argument."""
    path = config(bc, name, "#!/bin/sh\n" + text)
    os.chmod(path, 0o755)
    return path


def add(bc, name, via, *more, code=0):
    return bc("machine", "add", "--name", name, "--session", "e2e", "--via", via, *more, code=code)


def machine(bc, name):
    return next(m for m in bc.json("machine", "ls", "--json")["machines"] if m["name"] == name)


def names(bc):
    return [m["name"] for m in bc.json("machine", "ls", "--json")["machines"]]


def becomes(bc, name, state):
    until(lambda: machine(bc, name)["state"] == state, f"{name} to be {state}")


def line_of(bc):
    """The processes that carry lines to this core."""
    def carries(p):
        return proc(p, "cmdline").split("\0")[1:2] == ["connect"] and f"HOME={bc.env['HOME']}" in proc(p, "environ").split("\0")
    return [p for p in bc.processes() if carries(p)]


@contextlib.contextmanager
def sshd(a, b):
    """An own ssh server on 127.0.0.1 whose logins land in the computer of `b`. Nothing of ~/.ssh is read, and
    the program ssh of `a` knows only the temporary keys. The key of the user has the passphrase "open"."""
    d = f"{a.root}/ssh"
    os.makedirs(f"{d}/bin", mode=0o700)
    for name, phrase in (("host", ""), ("user", "open")):
        subprocess.run(["ssh-keygen", "-q", "-t", "ed25519", "-N", phrase, "-f", f"{d}/{name}"], check=True)
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        port = s.getsockname()[1]
    lines = [f"ListenAddress 127.0.0.1:{port}", f"ListenAddress [::1]:{port}", f"HostKey {d}/host", f"AuthorizedKeysFile {d}/user.pub", "PidFile none", "UsePAM no",
             "StrictModes no", "PasswordAuthentication no", "KbdInteractiveAuthentication no",
             f'ForceCommand {b.via()} "$SSH_ORIGINAL_COMMAND"']
    with open(f"{d}/sshd_config", "w") as f:
        f.write("\n".join(lines) + "\n")
    with open(f"{d}/host.pub") as f, open(f"{d}/known", "w") as known:
        known.write(f"[127.0.0.1]:{port},[::1]:{port} {f.read()}")
    with open(f"{d}/ssh_config", "w") as f:
        f.write(f"IdentityFile {d}/user\nIdentitiesOnly yes\nIdentityAgent none\nUserKnownHostsFile {d}/known\nGlobalKnownHostsFile none\n"
                f"Host lab\n  HostName 127.0.0.1\n  Port {port}\n")
    with open(f"{d}/bin/ssh", "w") as f:
        f.write(f'#!/bin/sh\nexec /usr/bin/ssh -F {d}/ssh_config "$@"\n')
    os.chmod(f"{d}/bin/ssh", 0o755)
    a.env["PATH"] = f"{d}/bin:{a.env['PATH']}"
    a("server", "start")
    with open(f"{d}/log", "w") as log:
        server = subprocess.Popen(["/usr/sbin/sshd", "-D", "-e", "-f", f"{d}/sshd_config"], stderr=log)
    try:
        until(lambda: socket.socket().connect_ex(("127.0.0.1", port)) == 0, "sshd to listen")
        yield port, f"{d}/user"
    finally:
        server.terminate()
        server.wait(10)


def ssh_logs_in_once_and_is_shared(a):
    with Bc() as b, sshd(a, b) as (port, key):
        target = f"{getpass.getuser()}@127.0.0.1:{port}"
        said = a("machine", "add", target, "--name", "box", "--session", "e2e", code=1)
        assert "in a terminal" in said and names(a) == [], said
        a.client().ok("machine.add", target=target, name="box", session="e2e")
        becomes(a, "box", "needs_login")
        one = Tty(a, "login", "box", command=("machine",))
        one.shows(b"passphrase")
        one.type(b"open\n")
        one.shows(b'"connected"')
        assert one.run.wait(20) == 0
        assert a("machine", "add", "lab", "--session", "e2e", code=1)
        a("machine", "rm", "box")
        until(lambda: not any(b"ssh" in open(f"/proc/{p}/cmdline", "rb").read() for p in a.processes()), "the shared login to end")


def has_ipv6():
    with socket.socket(socket.AF_INET6) as s:
        try:
            s.bind(("::1", 0))
        except OSError:
            return False
    return True


def ssh_with_a_key_needs_no_person(a):
    six = has_ipv6()
    with Bc() as b, sshd(a, b) as (port, key):
        subprocess.run(["ssh-keygen", "-q", "-p", "-P", "open", "-N", "", "-f", key], check=True, capture_output=True)
        for target in (f"[::1]:{port}", f"{getpass.getuser()}@[::1]:{port}") if six else ():
            made = a.json("machine", "add", target, "--session", "e2e")
            assert (made["target"], made["state"]) == (target, "connected"), made
            assert a("exec", "--on", made["name"], "echo", "six") == "six\n"
            a("machine", "rm", made["name"])
        made = a.json("machine", "add", "lab", "--session", "e2e")
        assert (made["name"], made["target"], made["via"], made["state"]) == ("lab", "lab", False, "connected"), made
        with open(key, "w") as f:
            f.write("gone")
        os.kill(line_of(b)[0], signal.SIGKILL)
        until(lambda: machine(a, "lab")["state"] == "needs_login", "the login to be missing")
    return None if six else "the two targets at ::1, this computer has no IPv6"


def an_address_that_does_not_answer_is_told_soon(bc):
    ssh = script(bc, "ssh", 'exec /usr/bin/ssh -F /dev/null "$@"\n')
    bc.env["PATH"] = f"{os.path.dirname(ssh)}:{bc.env['PATH']}"
    with socket.create_server(("127.0.0.1", 0)) as mute:
        target = f"127.0.0.1:{mute.getsockname()[1]}"
        began = time.monotonic()
        told = subprocess.run([bc.bin, "machine", "add", target], env=bc.env, capture_output=True, text=True)
        assert time.monotonic() - began < 8 and told.returncode == 1, told
    assert f"cannot reach {target}: " in told.stderr and "timed out" in told.stderr, told.stderr
    assert "check the address and the port" in told.stderr, told.stderr


def machines_are_added_renamed_and_forgotten(a):
    with Bc() as b, Bc() as c:
        first = a.joins(b, "box")
        assert (first["state"], first["name"], first["why"]) == ("connected", "box", None), first
        with open(f"{a.state}/machines.json") as f:
            assert json.load(f)["machines"][0]["name"] == "box"
        assert "exists" in add(a, "box", c.via(), code=1)
        for bad in ("t3", "Box", "-x", "a/b", "", "x" * 33, "a b"):
            assert "name" in add(a, bad, c.via(), code=6), bad
        twin = json.loads(add(a, "twin", b.via(), code=1))["error"]
        assert twin["kind"] == "already_added" and "twin says that it is the same bc as box" in twin["message"], twin
        assert names(a) == ["box"]
        assert a.joins(c, "lab")["state"] == "connected"
        assert a.json("machine", "rename", "box", "desk")["name"] == "desk"
        assert "unknown machine box" in a("machine", "connect", "box", code=4)
        a.crash()
        becomes(a, "desk", "connected")
        becomes(a, "lab", "connected")
        assert a.json("machine", "rm", "desk") == {"removed": "desk"}
        assert [m["name"] for m in a.json("machine", "ls", "--json")["machines"]] == ["lab"]
        until(lambda: not line_of(b), "the line to close")
        assert "bc-" not in a("server", "status")


def an_id_replaces_no_machine(a):
    """An id is no secret. Only a person can say that a machine of this core has a new way to it."""
    with Bc() as b, Bc() as other:
        b.joins(a, "home")
        known = until(lambda: a.json("machine", "ls")["machines"], "the caller to be known")[0]["name"]
        c = b.client()
        kid = c.ok("terminal.run", on="home", argv=["cat"], name="kid", caller=c.ok("terminal.run", argv=["cat"])["address"])["address"]
        until(lambda: a.json("get", "kid")["parent"].startswith(f"{known}/"), "the parent")
        other("server", "start")
        other("server", "stop")
        with open(f"{b.state}/machines.json") as f:
            stolen = json.load(f)["id"]
        with open(f"{other.state}/machines.json") as f:
            kept = json.load(f)
        with open(f"{other.state}/machines.json", "w") as f:
            json.dump({**kept, "id": stolen}, f)
        said = add(a, "evil", other.via(), code=1)
        assert f"same bc as {known}" in said and f"--name {known}" in said, said
        assert [(m["name"], m["state"]) for m in a.json("machine", "ls")["machines"]] == [(known, "connected")]
        assert b.json("get", kid)["state"] == "live" and a.json("get", "kid")["parent"].startswith(f"{known}/")
        assert a.joins(b, known)["state"] == "connected", "the person said the name"
        assert a.json("get", "kid")["state"] == "live"


def two_cores_that_add_each_other_are_one_machine_each(a):
    """The core that calls gives back what it got on its own line, so its entry becomes the machine that a person added."""
    with Bc() as b, Bc() as other:
        b.joins(a, "home")
        caller = until(lambda: a.json("machine", "ls")["machines"], "the caller to be known")[0]["name"]
        c = b.client()
        c.ok("terminal.run", on="home", argv=["cat"], name="kid", caller=c.ok("terminal.run", argv=["cat"], name="boss")["address"])
        until(lambda: a.json("get", "kid")["parent"].startswith(f"{caller}/"), "the parent")
        said = add(a, caller, other.via(), code=1)
        assert f"another bc calls this one as {caller}" in said, said
        until(lambda: machine(a, caller)["state"] == "connected", "the caller to be back")
        assert not machine(a, caller)["target"]
        before = machine(b, "home")["since_ms"]
        a.joins(b, "desk")
        assert len(b.json("ls")["terminals"]) == 2 and machine(b, "home")["since_ms"] == before, "the line of the other core goes on"
        only, = a.json("machine", "ls")["machines"]
        assert (only["name"], only["state"]) == ("desk", "connected"), only
        assert a.json("get", "kid")["parent"].startswith("desk/")
        until(lambda: c.ok("terminal.get", terminal="home/t1")["parent"] == "t1", "the child to be known by the new name")
        for one, far in ((a, "desk/"), (b, "home/")):
            names = sorted((t["address"].startswith(far), t["name"]) for t in until(lambda: len(one.json("ls")["terminals"]) == 2 and one.json("ls"), "both terminals")["terminals"])
            assert names == ([(False, "kid"), (True, "boss")] if one is a else [(False, "boss"), (True, "kid")]), names


def the_own_name_is_this_machine(a):
    c = a.client()
    a("run", "--bg", "--name", "echo", "cat")
    mine = c.ok("server.status")["core"]
    for own in (mine["id"], mine["name"]):
        assert a.json("get", f"{own}/echo")["address"] == a.json("get", f"{own}/t1")["address"] == "t1"
        a("send", f"{own}/echo", f"hello {own[:4]}")
        a.reads(f"{own}/t1", f"hello {own[:4]}")
        assert a("wait", f"{own}/t1", "--timeout", "0.1", code=None) == a("wait", "t1", "--timeout", "0.1", code=None)
        assert a("exec", "--on", own, "echo", "here") == "here\n"
        a("get", f"{own}/{own}/echo", code=3)
    assert "unknown machine" in a("get", "elsewhere/t1", code=4)
    with Bc() as b:
        b("run", "--bg", "--name", "theirs", "cat")
        a.joins(b, mine["name"])
        assert a.json("get", f"{mine['name']}/theirs")["name"] == "theirs", "a machine with the name of this one goes first"
        assert a.json("get", f"{mine['id']}/echo")["name"] == "echo"


def a_relative_folder_starts_in_the_home_of_the_machine(a):
    with Bc() as b:
        app = f"{b.env['HOME']}/app"
        os.makedirs(app)
        with open(f"{app}/note", "w") as f:
            f.write("found")
        b.joins(a, "home")
        a.joins(b, "box")
        assert app in a("run", "--on", "box", "--cwd", "app", "sh", "-c", "echo $PWD")
        assert a("exec", "--on", "box", "--cwd", "app", "pwd") == f"{app}\n"
        assert a.client().ok("file.read", on="box", cwd="app", path="note")["text"] == "found"


ASKS = """while :; do case $1 in -O) exit 0;; -S|-o|-p) shift 2;; --) shift; break;; -*) shift;; *) break;; esac; done
shift
if [ "$*" = exit ]; then
  printf "Verification code: "; read -r code; [ "$code" = 123456 ] || exit 255; touch %(ok)s; exit 0
fi
[ -e %(ok)s ] || { echo "Permission denied (keyboard-interactive)." >&2; exit 255; }
exec %(via)s "$*"
"""


def a_code_is_typed_where_the_machine_is_added(a):
    with Bc() as b:
        folder = f"{a.root}/fake"
        os.makedirs(folder)
        with open(f"{folder}/ssh", "w") as f:
            f.write("#!/bin/sh\n" + ASKS % {"ok": f"{a.root}/ok", "via": b.via()})
        os.chmod(f"{folder}/ssh", 0o755)
        a.env["PATH"] = f"{folder}:{a.env['PATH']}"
        a("server", "start")
        assert "needs_login" in a("machine", "add", "otp", "--session", "e2e", code=1) and names(a) == []
        one = Tty(a, "add", "otp", "--session", "e2e", command=("machine",))
        one.shows(b"Verification code:")
        one.type(b"123456\n")
        one.shows(b'"connected"')
        assert one.run.wait(20) == 0
        assert [(m["name"], m["state"]) for m in a.json("machine", "ls")["machines"]] == [("otp", "connected")]
        os.remove(f"{a.root}/ok")
        b("server", "stop")
        until(lambda: machine(a, "otp")["state"] == "needs_login", "the login to be needed")
        one = Tty(a, "login", "otp", command=("machine",))
        one.shows(b"Verification code:")
        one.type(b"123456\n")
        one.shows(b'"connected"')
        assert one.run.wait(20) == 0 and machine(a, "otp")["state"] == "connected"


def the_version_is_the_one_that_answered_last(a):
    with Bc() as b:
        now = a.joins(b, "box")["version"]
        a("server", "stop")
        path = f"{a.state}/machines.json"
        with open(path) as f:
            kept = json.load(f)
        kept["machines"][0]["version"] = "0.0.1"
        with open(path, "w") as f:
            json.dump(kept, f)
        until(lambda: machine(a, "box")["version"] == now, "the version to be new")


def who_reads_documents_hears_of_a_gap(a):
    with Bc() as b:
        a.joins(b, "box")
        news = a.client()
        news.ok("events.subscribe", docs=["app"])
        a.client().ok("doc.set", on="box", name="app", value="before", version=0)
        while news.read().get("params", {}).get("type") != "doc":
            pass
        os.kill(line_of(b)[0], signal.SIGKILL)
        while (said := news.read())["method"] != "missed":
            pass
        assert said["params"]["terminals"] == []


def targets_are_never_options(a):
    a("server", "start")
    for bad in ("-oProxyCommand=touch x", "-x", "user@-host", "a b", "ssh://-x", "ssh://-oX=y@h", "user@", ""):
        assert json.loads(a("machine", "add", bad, "--name", "m", code=None))["error"], bad
    assert a.json("machine", "ls", "--json")["machines"] == []
    assert "--name" in a("machine", "add", "--via", "sh -c", code=None)
    assert "session" in add(a, "m", "sh -c", "--session", "a;b", code=6)
    for bad in ("", "Box", "t7", "-x"):
        assert "bad name" in a("machine", "add", "127.0.0.1:1", f"--name={bad}", code=6), bad


def what_is_not_bc_is_named(a):
    with Bc() as b:
        assert "no route to you" in add(a, "dead", script(a, "dead", "echo no route to you >&2; exit 255"), code=1)
        assert "not a bc core" in add(a, "odd", script(a, "odd", "echo '{\"jsonrpc\":\"2.0\",\"id\":1,\"result\":{\"name\":\"x\"}}'; exec sleep 30"), code=1)
        assert add(a, "flood", script(a, "flood", "exec yes"), code=1)
        os.unlink(f"{b.env['HOME']}/.local/bin/bc")
        said = add(a, "bare", f"env PATH=/usr/bin:/bin {b.via()}", code=1)
        assert "bc_missing" in said and "--install" in said, said
        said = add(a, "evil", script(a, "evil", "printf '\\033]0;x\\007\\033[2Jbad\\n' >&2; exit 1"), code=1)
        assert "bad" in said and "\033" not in said, repr(said)
        noisy = script(a, "noisy", f"echo Welcome; echo '{{}}'; printf '\\033[31mhi\\n'; exec {b.via()} \"$1\"")
        os.symlink(os.path.abspath(a.env["HOME"] + "/.local/bin/bc"), f"{b.env['HOME']}/.local/bin/bc")
        made = json.loads(add(a, "noisy", noisy))
        assert (made["target"], made["via"], made["state"]) == (noisy, True, "connected"), made


@contextlib.contextmanager
def late(bc, method, ready):
    """A socket before the one of the core, that keeps the lines with `method` back until `ready`; gives the environment for it."""
    os.makedirs(f"{bc.root}/late", mode=0o700)
    path = f"{bc.root}/late/core.sock"

    def pump(source, sink, wait):
        with contextlib.suppress(OSError):
            for line in source.makefile("rb"):
                if wait and method.encode() in line:
                    ready()
                sink.sendall(line)
            sink.shutdown(socket.SHUT_WR)

    def serve():
        with contextlib.suppress(OSError):
            while True:
                near, far = door.accept()[0], socket.socket(socket.AF_UNIX)
                far.connect(f"{bc.run}/core.sock")
                for ends in ((near, far, True), (far, near, False)):
                    threading.Thread(target=pump, args=ends, daemon=True).start()

    with socket.socket(socket.AF_UNIX) as door:
        door.bind(path)
        door.listen()
        threading.Thread(target=serve, daemon=True).start()
        yield bc.env | {"BC_SOCKET": path}


def a_machine_that_is_added_is_dialed_once(a):
    """The question what came of the dial comes here only when the line is dead, and it must not dial again."""
    a("server", "start")
    calls = f"{a.root}/calls"
    refuses = script(a, "refuses", f"echo call >> {calls}; echo 'sh: bc: not found' >&2; exit 127")
    with late(a, "machine.connect", lambda: until(lambda: machine(a, "off")["state"] == "bc_missing", "the line to fail")) as env:
        done = subprocess.run([a.bin, "machine", "add", "--name", "off", "--via", refuses], env=env, capture_output=True, text=True)
    assert json.loads(done.stderr)["error"]["kind"] == "bc_missing", done
    with open(calls) as f:
        assert f.read() == "call\n"
    a.client().ok("machine.add", name="off", via=refuses)
    becomes(a, "off", "bc_missing")
    assert a("machine", "connect", "off", code=None)
    with open(calls) as f:
        assert f.read() == "call\n" * 3, "a person that asks for it gets a new try"


def a_failed_add_leaves_only_what_was_there(a):
    """A name typed wrong must not stay as a machine that is dialed for good; one that a program keeps does."""
    a("server", "start")
    own = json.loads(add(a, "own", a.via(), code=6))["error"]
    assert own["kind"] == "invalid_params" and "does not call itself" in own["message"], own
    dead = script(a, "dead", "echo no route >&2; exit 255")
    failed = json.loads(add(a, "dead", dead, code=1))["error"]
    assert failed["kind"] == "unreachable" and "bc machine" not in failed["hint"], failed
    assert names(a) == []
    a.client().ok("machine.add", name="dead", via=dead, session="e2e")
    becomes(a, "dead", "unreachable")
    assert "no route" in add(a, "dead", dead, code=1) and names(a) == ["dead"]


def who_leaves_an_add_leaves_no_machine(a):
    """Until the machine has answered, it is there only for the command that adds it. The API keeps what it is not told to forget."""
    slow = script(a, "slow", "exec cat > /dev/null")
    a.client().ok("machine.add", name="kept", via=script(a, "off", "exec cat > /dev/null"))

    def saved():
        with open(f"{a.state}/machines.json") as f:
            return [m["name"] for m in json.load(f)["machines"]]
    until(lambda: saved() == ["kept"], "the machine to be saved")
    with Bc() as b:
        os.unlink(f"{b.env['HOME']}/.local/bin/bc")
        bare = f"env PATH=/usr/bin:/bin {b.via()}"
        for via, state, leave in ((slow, "connecting", b"\x03"), (bare, "bc_missing", b"\x03"), (slow, "connecting", None)):
            one = Tty(a, "add", "--name", "new", "--via", via, command=("machine",))
            until(lambda: "new" in names(a), "the machine to be tried")
            becomes(a, "new", state)
            if state == "bc_missing":
                one.shows(b"[Y/n]")
            one.type(leave) if leave else one.run.kill()
            one.run.wait(10)
            until(lambda: names(a) == ["kept"], "the machine to be forgotten")
    with subprocess.Popen([a.bin, "machine", "add", "--name", "new", "--via", slow], stdout=subprocess.DEVNULL, stderr=subprocess.PIPE, text=True, env=a.env) as run:
        until(lambda: "new" in names(a), "the machine to be tried")
        a.crash()
        said = run.communicate(timeout=20)[1]
    assert "the core stopped while this ran" in said, said
    assert names(a) == saved() == ["kept"]


def who_leaves_an_add_leaves_a_caller_as_it_was(a):
    with Bc() as b:
        b.joins(a, "home")
        caller, = until(lambda: names(a), "the caller to be known")
        was = {**machine(a, caller), "since_ms": 0}
        one = Tty(a, "add", "--name", caller, "--via", script(a, "slow", "exec cat > /dev/null"), command=("machine",))
        until(lambda: machine(a, caller)["target"], "the way to be tried")
        one.type(b"\x03")
        one.run.wait(10)
        until(lambda: {**machine(a, caller), "since_ms": 0} == was, "the caller to be back without the way")
        a.joins(b, caller)
        a.crash()
        becomes(a, caller, "connected")


def a_missing_bc_is_offered_where_the_machine_is_added(a):
    with Bc() as b:
        there = f"{b.env['HOME']}/.local/bin/bc"
        os.unlink(there)
        ask = ("add", "--name", "bare", "--session", "e2e", "--via", f"env PATH=/usr/bin:/bin {b.via()}")
        one = Tty(a, *ask, command=("machine",))
        one.shows(b"[Y/n]")
        a("machine", "rm", "bare")
        one.type(b"n\n")
        one.shows(b"repeat it with --install")
        assert one.run.wait(10) == 1 and b"unknown machine" not in one.seen, "the first error is the answer"
        for answer, code in ((b"n\n", 1), (b"\x04", 1), (b"\n", 0)):
            one = Tty(a, *ask, command=("machine",))
            one.shows(b"[Y/n]")
            one.type(answer)
            assert one.run.wait(60) == code, answer
            assert (os.path.exists(there), names(a)) == ((False, []) if code else (True, ["bare"])), answer


def a_line_comes_back(a):
    with Bc() as b:
        a.joins(b, "box")
        for pid in line_of(b):
            os.kill(pid, signal.SIGKILL)
        until(lambda: line_of(b) and machine(a, "box")["state"] == "connected", "the line to return")
        b.crash()
        until(lambda: line_of(b) and machine(a, "box")["state"] == "connected", "the line to return")
        b("server", "restart")
        until(lambda: line_of(b) and machine(a, "box")["state"] == "connected", "the line to return")


def a_silent_line_is_given_up(a):
    config(a, "config.toml", "machine_timeout = 1\n")
    began = time.monotonic()
    assert "didn't answer within 1 s" in add(a, "mute", script(a, "mute", "exec sleep 60"), code=1)
    assert time.monotonic() - began < 5


def a_line_costs_nothing(a):
    with Bc() as b:
        a.joins(b, "box")
        spent = cpu_s(a.core()) + cpu_s(b.core())
        time.sleep(2)
        assert cpu_s(a.core()) + cpu_s(b.core()) - spent < 0.02


def a_copy_is_checked_before_the_swap(a):
    with Bc() as b:
        home = f"{b.env['HOME']}/.local/bin"
        os.unlink(f"{home}/bc")
        left_behind(home)
        mine = f".bc.{os.getpid()}"
        bare = f"env PATH=/usr/bin:/bin {b.via()}"
        assert json.loads(add(a, "box", bare, "--install"))["state"] == "connected"
        assert not os.path.islink(f"{home}/bc") and sorted(os.listdir(home)) == [mine, "bc"]
        left_behind(home)
        b("run", "--bg", "--name", "cat", "cat")
        core = b.core()
        assert a.json("machine", "update", "box")["state"] == "connected"
        assert b.core() != core and b.json("get", "cat")["state"] == "live"
        assert sorted(os.listdir(home)) == [mine, "bc"]
        os.unlink(f"{home}/{mine}")
        a("machine", "rm", "box")

        short = script(a, "short", f"case $1 in *head*) head -c 1000 | {bare} \"$1\";; *) exec {bare} \"$1\";; esac")
        add(a, "cut", short)
        said = a("machine", "update", "cut", code=1)
        assert "nothing was changed" in said, said
        other = script(a, "other", f"case $1 in uname*) echo Plan9 mips;; *) exec {bare} \"$1\";; esac")
        a("machine", "rm", "cut")
        add(a, "alien", other)
        assert "Plan9 mips" in a("machine", "update", "alien", code=1)
        assert os.listdir(home) == ["bc"] and b.json("get", "cat")["state"] == "live"


SCENARIOS = [ssh_logs_in_once_and_is_shared, ssh_with_a_key_needs_no_person, an_address_that_does_not_answer_is_told_soon, machines_are_added_renamed_and_forgotten, an_id_replaces_no_machine, two_cores_that_add_each_other_are_one_machine_each, the_own_name_is_this_machine,
             a_relative_folder_starts_in_the_home_of_the_machine, a_code_is_typed_where_the_machine_is_added, the_version_is_the_one_that_answered_last, who_reads_documents_hears_of_a_gap, targets_are_never_options, what_is_not_bc_is_named, a_machine_that_is_added_is_dialed_once, a_failed_add_leaves_only_what_was_there, who_leaves_an_add_leaves_no_machine, who_leaves_an_add_leaves_a_caller_as_it_was, a_missing_bc_is_offered_where_the_machine_is_added, a_line_comes_back,
             a_silent_line_is_given_up, a_line_costs_nothing, a_copy_is_checked_before_the_swap]
