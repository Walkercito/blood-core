"""An isolated bc for one scenario: its own sockets, state and programs, removed at the end."""
import json
import os
import resource
import signal
import socket
import struct
import subprocess
import sys
import tempfile
import time

from guard import MAC, inside, opened, proc

BC = os.path.abspath(sys.argv[1] if len(sys.argv) > 1 else "bc")
PATIENCE = 20
DATA, CREDIT, CLOSE, RESIZE = range(4)
if MAC:
    import mac
GUARD = subprocess.Popen([sys.executable, "-B", f"{os.path.dirname(os.path.abspath(__file__))}/guard.py"],
                         stdin=subprocess.PIPE, stdout=subprocess.DEVNULL, start_new_session=True)


def until(probe, what="the condition", patience=PATIENCE):
    """The first true answer of probe, which must come in time."""
    end = time.monotonic() + patience
    while not (said := probe()):
        assert time.monotonic() < end, f"timed out waiting for {what}"
        time.sleep(0.01)
    return said


SCHEMA = {}


def learn(document):
    """Checks every later answer against what bc says about itself."""
    SCHEMA.update(document["components"]["schemas"])
    SCHEMA["errors"] = document["x-errors"]
    SCHEMA["methods"] = {one["name"]: one["result"]["schema"] for one in document["methods"]}


def fits(value, shape, where):
    """Fails where a value is not of its schema, also for a field that the schema does not name."""
    if "$ref" in shape:
        return fits(value, SCHEMA[shape["$ref"].rsplit("/", 1)[1]], where)
    if "allOf" in shape:
        whole = {key: one for key, one in shape.items() if key != "allOf"}
        for one in shape["allOf"]:
            part = SCHEMA[one["$ref"].rsplit("/", 1)[1]]
            whole["properties"] = {**part["properties"], **whole["properties"]}
            whole["required"] = [*part["required"], *whole["required"]]
        return fits(value, whole, where)
    if "anyOf" in shape:
        whys = []
        for one in shape["anyOf"]:
            try:
                return fits(value, one, where)
            except AssertionError as why:
                whys.append(str(why))
        raise AssertionError("; ".join(whys))
    kinds = {"object": dict, "array": list, "string": str, "boolean": bool, "integer": int, "number": (int, float), "null": type(None)}
    kind = shape.get("type")
    assert kind is None or isinstance(value, kinds[kind]) and (kind == "boolean" or not isinstance(value, bool)), f"{where} is {value!r}, not {kind}"
    assert not (kind == "integer" and value < shape.get("minimum", value)), f"{where} is {value}"
    if kind == "array":
        for at, one in enumerate(value):
            fits(one, shape["items"], f"{where}[{at}]")
    if kind == "object" and ("properties" in shape or "additionalProperties" in shape):
        known = shape.get("properties", {})
        assert not (gone := set(shape.get("required", [])) - set(value)), f"{where} has no {gone}"
        for name, one in value.items():
            assert name in known or "additionalProperties" in shape, f"{where}.{name} is in no schema"
            fits(one, known.get(name) or shape.get("additionalProperties", {}), f"{where}.{name}")


class Client:
    """One connection that speaks lines."""

    def __init__(self, path):
        self.sock = socket.socket(socket.AF_UNIX)
        self.sock.settimeout(PATIENCE)
        self.sock.connect(path)
        self.lines = self.sock.makefile("rb")
        self.next = 0

    def send(self, method, /, **params):
        self.next += 1
        self.raw(json.dumps({"id": self.next, "method": method, "params": params}).encode())
        return self.next

    def raw(self, line):
        self.sock.sendall(line + b"\n")

    def read(self):
        line = self.lines.readline()
        assert line, "the core closed the connection"
        return json.loads(line)

    def call(self, method, /, **params):
        asked = self.send(method, **params)
        said = self.read()
        assert said["id"] == asked, said
        return said

    def ok(self, method, /, **params):
        said = self.call(method, **params)
        assert "result" in said, said
        if SCHEMA:
            fits(said["result"], SCHEMA["methods"][method], method)
        return said["result"]

    def refused(self, method, /, **params):
        """The kind of refusal, or the code when the request was not valid."""
        error = self.call(method, **params)["error"]
        if not error["data"]:
            return error["code"]
        assert error["data"]["kind"] in SCHEMA.get("errors", [error["data"]["kind"]]) and error["data"]["hint"], error
        return error["data"]["kind"]

    def close(self):
        self.lines.close()
        self.sock.close()


class Framed:
    """One connection that speaks frames. Streams get credit for what `read` took, unless told otherwise."""

    def __init__(self, path):
        self.sock = socket.socket(socket.AF_UNIX)
        self.sock.settimeout(PATIENCE)
        self.sock.connect(path)
        self.sock.sendall(b'{"id":0,"method":"hello","params":{"framed":true}}\n')
        line = b""
        while not line.endswith(b"\n"):
            line += self.take(1)
        self.hello = json.loads(line)["result"]
        self.next = 0
        self.streams = {}

    def take(self, n):
        got = b""
        while len(got) < n:
            part = self.sock.recv(n - len(got))
            assert part, "the core closed the connection"
            got += part
        return got

    def push(self, channel, kind, payload=b""):
        self.sock.sendall(struct.pack("<IBI", channel, kind, len(payload)) + payload)

    def frame(self):
        channel, kind, size = struct.unpack("<IBI", self.take(9))
        return channel, kind, self.take(size)

    def send(self, method, /, **params):
        self.next += 1
        self.push(0, DATA, json.dumps({"id": self.next, "method": method, "params": params}).encode())

    def call(self, method, /, **params):
        """Keeps the frames of streams that come before the answer."""
        self.send(method, **params)
        while True:
            channel, kind, payload = self.frame()
            if channel == 0:
                said = json.loads(payload)
                assert said["id"] == self.next, said
                return said
            self.streams.setdefault(channel, []).append((kind, payload))

    def ok(self, method, /, **params):
        said = self.call(method, **params)
        assert "result" in said, said
        if SCHEMA:
            fits(said["result"], SCHEMA["methods"][method], method)
        return said["result"]

    def refused(self, method, /, **params):
        return self.call(method, **params)["error"]["data"]["kind"]

    def attach(self, terminal, cols=80, rows=24, **more):
        return self.ok("terminal.attach", terminal=terminal, cols=cols, rows=rows, **more)["channel"]

    def credit(self, channel, n):
        self.push(channel, CREDIT, struct.pack("<I", n))

    def read(self, channel):
        """The next frame of one stream, as (kind, payload)."""
        while not self.streams.get(channel):
            to, kind, payload = self.frame()
            self.streams.setdefault(to, []).append((kind, payload))
        kind, payload = self.streams[channel].pop(0)
        if kind == DATA:
            self.credit(channel, len(payload))
        return kind, payload

    def shows(self, channel, text):
        """Everything up to and with the frame in which `text` is complete."""
        seen = bytearray()
        new = 0
        while seen.find(text, max(0, new - len(text))) < 0:
            new = len(seen)
            kind, payload = self.read(channel)
            assert kind != CLOSE, (payload, seen[-300:])
            seen += payload if kind == DATA else b""
        return bytes(seen)

    def close(self):
        self.sock.close()


class Bc:
    def __init__(self):
        self.bin = BC
        self.dir = tempfile.TemporaryDirectory(prefix="bc-", dir="/tmp")
        self.root = os.path.realpath(self.dir.name)
        os.write(GUARD.stdin.fileno(), f"{self.root}\n".encode())
        self.run = f"{self.root}/run/blood-core/e2e"
        self.state = f"{self.root}/state/blood-core/e2e"
        self.env = {**os.environ, "XDG_RUNTIME_DIR": f"{self.root}/run", "XDG_STATE_HOME": f"{self.root}/state",
                    "XDG_CONFIG_HOME": f"{self.root}/config", "BC_SESSION": "e2e", "HOME": f"{self.root}/home",
                    "BC_SETTLE_MS": "0", "BC_TEST_ISOLATED": "1"}
        os.makedirs(f"{self.root}/home/.local/bin")
        os.symlink(BC, f"{self.root}/home/.local/bin/bc")
        for name in ("BC_TERMINAL_ID", "BC_TERMINAL_SOCKET"):
            self.env.pop(name, None)

    def __enter__(self):
        return self

    def __exit__(self, *_):
        try:
            self("server", "stop", code=None)
            until(lambda: not self.processes(), "every process to end", patience=5)
        finally:
            for pid in self.processes():
                os.kill(pid, signal.SIGKILL)
            self.dir.cleanup()

    def via(self):
        """A command that runs a shell line as if it had logged in to the computer of this one."""
        own = ["XDG_RUNTIME_DIR", "XDG_STATE_HOME", "XDG_CONFIG_HOME", "HOME", "BC_SETTLE_MS", "BC_TEST_ISOLATED"]
        return " ".join(["env", *(f"{k}={self.env[k]}" for k in own), "sh -c"])

    def joins(self, other, name, *more):
        """Adds `other` as a machine of this one."""
        return self.json("machine", "add", "--name", name, "--session", "e2e", "--via", other.via(), *more)

    def __call__(self, *args, code=0):
        done = subprocess.run([self.bin, *args], capture_output=True, text=True, timeout=PATIENCE, env=self.env)
        assert code is None or done.returncode == code, (args, done.returncode, done.stdout[-300:], done.stderr)
        return done.stdout or done.stderr

    def bytes(self, *args, input=b"", cwd=None):
        """What a command wrote, unchanged, with its exit code."""
        return subprocess.run([self.bin, *args], capture_output=True, input=input, timeout=PATIENCE, env=self.env, cwd=cwd)

    def json(self, *args, code=0):
        return json.loads(self(*args, code=code))

    def client(self):
        self("server", "start")
        return Client(f"{self.run}/core.sock")

    def framed(self):
        self("server", "start")
        return Framed(f"{self.run}/core.sock")

    def reads(self, name, text):
        until(lambda: text in self("read", name), f"{text!r} on {name}")

    def processes(self):
        """Everything that runs in this session, programs too: they inherit its environment."""
        return inside(self.root)

    def core(self):
        return self.json("server", "status")["pid"]

    def holder(self):
        return next(pid for pid in self.processes() if f"{BC}\0holder\0" in proc(pid, "cmdline"))

    def crash(self):
        """Kills the core and waits until its lock is free; the next command starts another."""
        pid = self.core()
        os.kill(pid, signal.SIGKILL)
        until(lambda: not alive(pid), "the core to die")

    def lose(self):
        """Kills the core and the holder, and the programs with them, as a computer that goes down does."""
        both = self.core(), self.holder()
        for pid in both:
            os.kill(pid, signal.SIGKILL)
        until(lambda: not any(map(alive, both)), "both to die")

    def saved(self):
        with open(f"{self.state}/state.json") as f:
            return f.read()


def linux_only(why):
    """For a scenario that a Mac has no way to run."""
    def mark(scenario):
        def told(_):
            return f"all of it, because {why}"
        told.__name__ = scenario.__name__
        return told if MAC else scenario
    return mark


def ignored(pid):
    """The signals that a process ignores."""
    said = subprocess.run(["ps", "-o", "ignored=", "-p", str(pid)], capture_output=True, text=True, check=True).stdout
    return {one.name.removeprefix("SIG") for one in signal.Signals if int(said, 16) >> one - 1 & 1}


def asked(pid):
    """Whether a command waits for the answer of its core."""
    if not MAC:
        return "unix_stream" in proc(pid, "wchan")
    before = mac.switches(pid)
    time.sleep(0.3)
    return "socket:" in opened(pid).values() and mac.switches(pid) == before


def alive(pid):
    stat = proc(pid, "stat")
    return bool(stat) and stat.rsplit(")", 1)[1].split()[0] != "Z"


def cpu_s(pid):
    if MAC:
        return mac.cpu_s(pid)
    fields = proc(pid, "stat").rsplit(")", 1)[1].split()
    return (int(fields[11]) + int(fields[12])) / os.sysconf("SC_CLK_TCK")


def memory_mb(pid, field="VmRSS"):
    if MAC:
        return mac.memory(pid, field == "VmHWM") // 1024**2
    return next(int(line.split()[1]) // 1024 for line in proc(pid, "status").splitlines() if line.startswith(field))


def switches(pid):
    """How often it went to sleep."""
    if MAC:
        return mac.switches(pid)
    return next(int(line.split()[1]) for line in proc(pid, "status").splitlines() if line.startswith("voluntary"))


def descriptors(pid):
    return len(opened(pid))


def limit_descriptors(pid, soft):
    hard = resource.prlimit(pid, resource.RLIMIT_NOFILE)[1]
    resource.prlimit(pid, resource.RLIMIT_NOFILE, (soft, hard))
