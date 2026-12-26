"""Cores and holders that speak over TCP on the loopback, where no Unix socket is allowed."""
import ctypes
import hashlib
import hmac
import json
import os
import platform
import socket
import stat
import struct
import subprocess
import time

from harness import BC, Bc, alive, cpu_s, linux_only, until

SERVER, CLIENT = b"herdr-local-tcp/1 server\0", b"herdr-local-tcp/1 client\0"
STATUS = b'{"id":1,"method":"server.status","params":{}}\n'


def record(path):
    """The port and the secret in the file at the place of a socket."""
    held = os.lstat(path)
    assert stat.S_ISREG(held.st_mode) and stat.S_IMODE(held.st_mode) == 0o600, oct(held.st_mode)
    with open(path) as f:
        word, port, secret = f.read().split()
    assert word == "hc-tcp1" and len(secret) == 64
    return int(port), bytes.fromhex(secret)


def stranger(port, said=b""):
    sock = socket.create_connection(("127.0.0.1", port), timeout=10)
    sock.sendall(said)
    return sock


def greeted(port, secret, nonce=bytes(16)):
    """A peer that has said hello, and the proof that it owes."""
    sock = stranger(port, b"HCT1" + nonce)
    answer = sock.recv(48, socket.MSG_WAITALL)
    both = nonce + answer[:16]
    assert answer[16:] == hmac.digest(secret, SERVER + both, hashlib.sha256)
    return sock, hmac.digest(secret, CLIENT + both, hashlib.sha256)


def ended(sock):
    """Nothing more comes on it, whether it was closed or reset."""
    try:
        return sock.recv(1) == b""
    except ConnectionResetError:
        return True


def connect_takes_and_gives_plain_files(bc):
    bc("server", "start")
    asked, said = f"{bc.root}/asked", f"{bc.root}/said"
    with open(asked, "wb") as f:
        f.write(STATUS)
    for source, target in ((asked, said), (asked, None), ("/dev/null", said), ("/dev/null", None)):
        with open(source, "rb") as i, open(said, "wb") as o:
            done = subprocess.run([bc.bin, "connect"], stdin=i, stdout=o if target else subprocess.PIPE, stderr=subprocess.PIPE, env=bc.env, timeout=20)
        text = open(said, "rb").read() if target else done.stdout
        assert (done.returncode, done.stderr) == (0, b""), (source, target, done)
        assert not text if source == "/dev/null" else json.loads(text)["id"] == 1, (source, target, text)


def connect_ends_with_its_reader(bc):
    bc("server", "start")
    with subprocess.Popen([bc.bin, "connect"], stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, env=bc.env) as p:
        try:
            p.stdin.write(STATUS)
            p.stdin.flush()
            assert json.loads(p.stdout.readline())["id"] == 1
            p.stdout.close()
            p.wait(10)
        finally:
            p.kill()


def a_line_without_end_is_refused(bc):
    bc("server", "start")
    long = 20 << 20
    for line in (b"x" * long, b'{"id":1,"method":"' + b"y" * long + b'"}\n' + STATUS):
        done = bc.bytes("connect", input=line)
        said = [json.loads(one) for one in done.stdout.splitlines()]
        assert (done.returncode, len(said)) == (0, 1), (done.returncode, said, done.stderr)
        assert said[0]["id"] is None and said[0]["error"]["data"]["kind"] == "invalid_request" and "16 MiB" in said[0]["error"]["message"], said


def output_never_fails_in_silence(bc):
    bc("run", "--bg", "--name", "box", "cat")
    with open("/dev/full", "wb") as full:
        for args in ("--help",), ("--version",), ("--licenses",), ("ls", "--help"), ("schema",), ("ls",), ("ls", "--table"), ("connect",), ("attach", "--observe", "box"), ("events",):
            done = subprocess.run([bc.bin, *args], input=STATUS, stdout=full, stderr=subprocess.PIPE, env=bc.env, timeout=20)
            assert done.returncode == 1 and b"<stdout>" in done.stderr, (args, done)
    for args in ("--licenses",), ("schema",), ("ls",), ("ls", "--table"), ("ls", "--help"):
        out, into = os.pipe()
        os.close(out)
        done = subprocess.run([bc.bin, *args], stdin=subprocess.DEVNULL, stdout=into, stderr=subprocess.PIPE, env=bc.env, timeout=20)
        os.close(into)
        assert (done.returncode, done.stderr) == (0, b""), (args, done)


def the_session_of_an_option_wins(bc):
    for name, more in ("other", {}), ("third", {"BC_SOCKET": f"{bc.root}/elsewhere/core.sock"}):
        env = {**bc.env, **more}
        done = subprocess.run([bc.bin, "connect", "--session", name], input=STATUS, capture_output=True, env=env, timeout=20)
        assert done.returncode == 0 and json.loads(done.stdout)["result"]["pid"], done
        own = {**bc.env, "BC_SESSION": name}
        assert json.loads(subprocess.run([bc.bin, "server", "stop"], capture_output=True, env=own, timeout=20).stdout)["stopped"], name
    assert not os.path.exists(f"{bc.run}/core.sock")


def lives_and_ends(a):
    core, holder = f"{a.run}/core.sock", f"{a.run}/holder.sock"
    a("run", "--bg", "--name", "box", "sh", "-c", "echo ready; exec cat")
    ports = record(core), record(holder)
    a.reads("box", "ready")
    status = a.json("server", "status")
    assert status["holder"]["pid"] == a.holder() and status["holder"]["current"], status
    said = a.bytes("connect", input=STATUS)
    assert said.returncode == 0 and json.loads(said.stdout)["id"] == 1, said
    a("server", "restart")
    assert record(core) != ports[0] and record(holder) == ports[1]
    a.reads("box", "ready")
    a.crash()
    a("send", "box", "after the crash")
    a.reads("box", "after the crash")
    a("server", "stop")
    until(lambda: not a.processes(), "every process to end")
    assert os.listdir(a.run) == ["core.lock"], os.listdir(a.run)


def terminals_live_over_tcp(a):
    a.env["BC_TRANSPORT"] = "tcp"
    lives_and_ends(a)


# A sandbox as some agents have it: socket(AF_UNIX) is refused, everything else goes on.
SOCKET = {"x86_64": 41, "aarch64": 198}.get(platform.machine())
ALLOW, REFUSE = 0x7FFF0000, 0x00050000 | 1
RULES = [(0x20, 0, 0, 0), (0x15, 0, 3, SOCKET), (0x20, 0, 0, 16), (0x15, 0, 1, socket.AF_UNIX),
         (0x06, 0, 0, REFUSE), (0x06, 0, 0, ALLOW)]


def no_unix_sockets():
    code = b"".join(struct.pack("<HBBI", *rule) for rule in RULES)
    kept = ctypes.create_string_buffer(code)
    program = ctypes.create_string_buffer(struct.pack("<HxxxxxxQ", len(RULES), ctypes.addressof(kept)))
    libc = ctypes.CDLL(None, use_errno=True)
    assert libc.prctl(38, 1, 0, 0, 0) == 0 and libc.prctl(22, 2, program, 0, 0) == 0, ctypes.get_errno()


@linux_only("it has no seccomp")
def a_sandbox_without_unix_sockets_is_no_hurdle(a):
    def inside(*args):
        done = subprocess.run([BC, *args], capture_output=True, text=True, timeout=20, env=a.env,
                              preexec_fn=no_unix_sockets)
        assert done.returncode == 0, (args, done.stdout, done.stderr)
        return done.stdout

    inside("run", "--bg", "--name", "box", "sh", "-c", "echo ready; exec cat")
    record(f"{a.run}/core.sock"), record(f"{a.run}/holder.sock")
    until(lambda: "ready" in inside("read", "box"), "the program")
    a.reads("box", "ready")


def strangers_on_the_port_learn_nothing_and_stop_nobody(a):
    """Every user of the computer can reach the port, and only the secret lets one in."""
    a.env["BC_TRANSPORT"] = "tcp"
    a("run", "--bg", "--name", "box", "cat")
    pids = a.core(), a.holder()
    doors = [record(f"{a.run}/{name}.sock") for name in ("core", "holder")]
    for port, secret in doors:
        silent = [stranger(port) for _ in range(33)]
        assert ended(silent[0]), "the oldest did not make room"
        for said in (STATUS + bytes(20), b"HCT2" + bytes(16)):
            assert ended(stranger(port, said))
        liar, proof = greeted(port, secret)
        liar.sendall(bytes(32))
        assert ended(liar)
        again, other = greeted(port, secret)
        again.sendall(proof)
        assert ended(again), "the proof of another greeting was good"
        a("send", "box", "still here")
        began = time.monotonic()
        assert all(map(ended, silent[1:])) and time.monotonic() - began < 4, "a silent one stayed"
    a.reads("box", "still here")
    # Whoever reads the file is let in, so one that others can read, or that has a second name elsewhere, is not used.
    path, second = f"{a.run}/core.sock", f"{a.root}/second"
    for spoil, mend in ((lambda: os.chmod(path, 0o644), lambda: os.chmod(path, 0o600)),
                        (lambda: os.link(path, second), lambda: os.remove(second))):
        spoil()
        said = a.bytes("ls")
        assert said.returncode == 5 and f"{path} is spoiled".encode() in said.stderr, said
        mend()
    slow, proof = greeted(*doors[0])
    for at in range(31):
        slow.sendall(proof[at:at + 1])
        time.sleep(0.01)
    slow.sendall(proof[31:] + STATUS)
    with slow.makefile("rb") as lines:
        assert lines.read(1) == b"O" and json.loads(lines.readline())["id"] == 1
    assert all(map(alive, pids)) and (a.core(), a.holder()) == pids
    spent = sum(map(cpu_s, pids))
    time.sleep(1)
    assert sum(map(cpu_s, pids)) - spent < 0.05, "an idle door takes time"


def nobody_can_take_the_place_of_a_core(a):
    """A port is free once its core has died, so another user may listen there: that one must hear no request."""
    a.env["BC_TRANSPORT"] = "tcp"
    a("run", "--bg", "--name", "box", "cat")
    port, _ = record(f"{a.run}/core.sock")
    pid = a.core()
    os.kill(pid, 9)
    until(lambda: not alive(pid), "the core to die")
    with socket.create_server(("127.0.0.1", port)) as trap:
        trap.settimeout(10)
        asks = subprocess.Popen([BC, "read", "box"], env=a.env, stdout=subprocess.DEVNULL, stderr=subprocess.PIPE)
        there, _ = trap.accept()
        there.settimeout(10)
        assert there.recv(20, socket.MSG_WAITALL)[:4] == b"HCT1"
        there.sendall(bytes(48))
        assert there.recv(100) == b"", "it spoke to an impostor"
        assert asks.wait(20) == 0, asks.stderr.read()
    assert record(f"{a.run}/core.sock")[0] != port


def a_spoiled_record_is_named(a):
    """The core behind it runs and holds the lock, so no other one may start until it has gone."""
    a.env["BC_TRANSPORT"] = "tcp"
    a("run", "--bg", "--name", "box", "cat")
    path, core = f"{a.run}/core.sock", a.core()
    os.truncate(path, 9)
    said = a.bytes("ls")
    why = json.loads(said.stderr)["error"]["message"]
    assert said.returncode == 5 and f"{path} is spoiled: kill that core" in why and alive(core), said
    os.kill(core, 9)
    until(lambda: not alive(core), "the core to die")
    a("send", "box", "still here")
    a.reads("box", "still here")
    # Another holder would take the place of this one, and its programs would be lost.
    path, holder = f"{a.run}/holder.sock", a.holder()
    os.chmod(path, 0o644)
    os.kill(a.core(), 9)
    said = a.bytes("ls")
    assert said.returncode == 5 and f"{path} is spoiled".encode() in said.stderr and alive(holder), said
    os.chmod(path, 0o600)
    a("send", "box", "and here")
    a.reads("box", "and here")
    assert a.holder() == holder


SCENARIOS = [
    connect_ends_with_its_reader, connect_takes_and_gives_plain_files,
    terminals_live_over_tcp, a_sandbox_without_unix_sockets_is_no_hurdle,
    strangers_on_the_port_learn_nothing_and_stop_nobody, nobody_can_take_the_place_of_a_core,
    a_spoiled_record_is_named, a_line_without_end_is_refused, output_never_fails_in_silence,
    the_session_of_an_option_wins,
]
