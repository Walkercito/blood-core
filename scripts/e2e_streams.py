"""Programs and ports of another machine: `bc stream` and `bc forward`, over a line of ssh and over a space."""
import concurrent.futures
import contextlib
import json
import os
import signal
import socket
import struct
import subprocess
import threading
import time

from e2e_far import cut
from e2e_viewers import Tty
from harness import BC, DATA, Bc, alive, until


def streams(bc, *args, **more):
    return bc.bytes("stream", "--on", "box", *args, **more)


@contextlib.contextmanager
def started(bc, *args, **pipes):
    """Ends the program too: a check that failed must not wait for it."""
    with subprocess.Popen([BC, *args], env=bc.env, **{"stdin": subprocess.PIPE, "stdout": subprocess.PIPE, "stderr": subprocess.PIPE, **pipes}) as p:
        try:
            yield p
        finally:
            p.kill()


@contextlib.contextmanager
def viewer(a):
    """What a person does beside the streams, on the same line: gives a check that a key still comes there and back."""
    a("run", "--bg", "--on", "box", "--name", "beside", "sh", "-c", "echo ready; exec cat")
    view = Tty(a, "box/beside")
    view.shows(b"ready")

    def types(word):
        view.type(word + b"\r")
        view.shows(word + b"\r\n" + word)

    types(b"alone")
    try:
        yield types
        view.type(b"\x1c")
        assert view.run.wait(10) == 0
    finally:
        view.run.kill()
    a("kill", "box/beside")
    a("rm", "box/beside")


def cut_in_a_frame(a):
    """A caller that dies while it says something leaves no program there, and what it said in part goes nowhere."""
    client = a.client()
    client.ok("stream.open", on="box", kind="exec", argv=["sh", "-c", "echo $$; cat; sleep 600"])
    channel, kind, size = struct.unpack("<IBI", client.lines.read(9))
    pid = int(client.lines.read(size))
    assert kind == DATA and alive(pid)
    client.sock.sendall(struct.pack("<IBI", channel, DATA, 7) + b"partia")
    client.close()
    until(lambda: not alive(pid), "the program of a caller that has gone to end")


def programs_stream(a):
    data = os.urandom(200_000)
    done = streams(a, "sh", "-c", "cat; echo err >&2; exit 42", input=data)
    assert (done.returncode, done.stdout == data, done.stderr) == (42, True, b"err\n"), (done.returncode, len(done.stdout), done.stderr[-300:])
    done = streams(a, "--cwd", "/", "--", "sh", "-c", 'printf "%s %s" "$PWD" "$1"', "sh", "--literal $value")
    assert (done.returncode, done.stdout) == (0, b"/ --literal $value"), done
    done = streams(a, "head -c 1; exit 17", input=bytes(2_000_000))
    assert (done.returncode, len(done.stdout)) == (17, 1), done
    assert streams(a, "no-such-program").returncode == 1
    with started(a, "stream", "--on", "box", "sh", "-c", "kill -TERM $$") as p:
        assert p.wait(10) == 143, "a program that ends does not wait for our stdin"
    with started(a, "stream", "--on", "box", "yes") as p:
        assert p.stdout.read(4) == b"y\ny\n"
        assert streams(a, "echo", "beside").stdout == b"beside\n", "a stream that nobody reads stops nobody"
        with viewer(a) as types:
            types(b"stalled")
        p.stdout.close()
        assert p.wait(10) == 141
    with open("/dev/full", "wb") as full:
        done = subprocess.run([a.bin, "stream", "--on", "box", "echo", "x"], stdin=subprocess.DEVNULL, stdout=full, stderr=subprocess.PIPE, env=a.env, timeout=20)
        assert done.returncode == 1 and b"<stdout>" in done.stderr, done
    for how, code in ((signal.SIGINT, 130), (signal.SIGKILL, -9)):
        with started(a, "stream", "--on", "box", "sh", "-c", "sleep 600 & echo $! $$; wait") as p:
            pids = [int(n) for n in p.stdout.readline().split()]
            assert all(alive(pid) for pid in pids)
            p.send_signal(how)
            assert p.wait(10) == code
        until(lambda: not any(alive(pid) for pid in pids), "the whole group there to end")
    cut_in_a_frame(a)


class Echo:
    """A server on 127.0.0.1 that answers with all it got once the caller has said all."""

    def __init__(self):
        self.door = socket.create_server(("127.0.0.1", 0), backlog=64)
        self.port = self.door.getsockname()[1]
        self.taken = 0
        threading.Thread(target=self.run, daemon=True).start()

    def run(self):
        while True:
            try:
                conn = self.door.accept()[0]
            except OSError:
                return
            self.taken += 1
            threading.Thread(target=self.serve, args=(conn,), daemon=True).start()

    def serve(self, conn):
        with conn:
            got = b""
            while more := conn.recv(65536):
                got += more
            conn.sendall(got)


def free_port():
    with socket.create_server(("127.0.0.1", 0)) as s:
        return s.getsockname()[1]


def listens(port):
    try:
        socket.create_connection(("127.0.0.1", port), 1).close()
        return True
    except OSError:
        return False


def all_of(conn):
    got = b""
    while more := conn.recv(65536):
        got += more
    return got


class Says:
    """A server on 127.0.0.1 that ends each connection itself: it gets a word, and does with the connection what `answer` does."""

    def __init__(self, answer):
        self.door = socket.create_server(("127.0.0.1", 0), backlog=64)
        self.port = self.door.getsockname()[1]
        self.answer = answer
        threading.Thread(target=self.run, daemon=True).start()

    def run(self):
        while True:
            conn = self.door.accept()[0]
            threading.Thread(target=self.serve, args=(conn,), daemon=True).start()

    def serve(self, conn):
        with conn:
            assert conn.recv(1) == b"?"
            self.answer(conn)


@contextlib.contextmanager
def forwarded(a, port):
    """Gives what asks the port there with one byte, and does not say that it is all."""
    here = port
    while here == port: here = free_port()
    with started(a, "forward", "box", f"{here}:{port}") as p:
        p.stdout.readline()

        def ask():
            conn = socket.create_connection(("127.0.0.1", here), 10)
            conn.sendall(b"?")
            return conn

        ask.said = lambda: (p.kill(), p.stderr.read())[1]
        yield ask


def far_ends_reach_here(a):
    """A server that closes ends the connection here, with all that it said before, and the place is free again."""
    data = os.urandom(3_000_000)
    with forwarded(a, Says(lambda conn: conn.sendall(data)).port) as ask, ask() as c:
        assert all_of(c) == data, "all comes before the end"

    def once(_):
        with ask() as c:
            return all_of(c)

    with forwarded(a, Says(lambda conn: conn.sendall(b"bye")).port) as ask:
        assert all(once(n) == b"bye" for n in range(1000))
        with concurrent.futures.ThreadPoolExecutor(32) as many:
            assert all(got == b"bye" for got in many.map(once, range(320)))
        assert b"too many" not in ask.said()

    came = []

    def ends_first(conn):
        conn.sendall(b"go on")
        conn.shutdown(socket.SHUT_WR)
        time.sleep(0.2)
        came.append(all_of(conn))

    with forwarded(a, Says(ends_first).port) as ask, ask() as c:
        assert all_of(c) == b"go on"
        c.sendall(data)
        c.close()
        until(lambda: came, "the server to have all")
        assert came == [data], "the other way goes on after the end of the first"

    def cuts(conn):
        conn.sendall(b"part")
        until(lambda: not came, "the word to arrive")
        conn.setsockopt(socket.SOL_SOCKET, socket.SO_LINGER, struct.pack("ii", 1, 0))

    with forwarded(a, Says(cuts).port) as ask, ask() as c:
        assert c.recv(4) == b"part"
        came.clear()
        assert c.recv(1) == b""
        text = ask.said()
        assert b"was cut" in text, text

    with forwarded(a, free_port()) as ask:
        for _ in range(40):
            with ask() as c:
                assert ends(c)
        text = ask.said()
        assert text.count(b"nothing answers on port") == 1, text


def ends(conn):
    """Whether the connection is over. What was sent into a port that refuses makes that a reset."""
    try:
        return conn.recv(1) == b""
    except ConnectionResetError:
        return True


def ports_forward(a, ends):
    for bad in ("0", "1:0", "65536", ":80", "1:2:3", "localhost:80", "+1"):
        done = a.bytes("forward", "box", bad)
        assert done.returncode == 2 and b"1-65535" in done.stderr, (bad, done)
    there, here = Echo(), free_port()
    assert a.bytes("forward", "box", f"{there.port}:80").returncode == 5, "the port here is taken"
    with started(a, "forward", "box", f"{here}:{there.port}") as p:
        assert json.loads(p.stdout.readline()) == {"local": f"127.0.0.1:{here}", "remote": f"box:{there.port}"}
        assert f"127.0.0.1:{here}".encode() in p.stderr.readline()
        data = os.urandom(3_000_000)
        with socket.create_connection(("127.0.0.1", here), 10) as c:
            c.sendall(data)
            c.shutdown(socket.SHUT_WR)
            assert all_of(c) == data
        before = there.taken
        open_ones = [socket.create_connection(("127.0.0.1", here), 10) for _ in range(32)]
        until(lambda: there.taken == before + 32, "all 32 to arrive: one more stream before that takes the place of one")
        assert refused_one(a)
        assert a.bytes("exec", "--on", "box", "echo", "beside").stdout == b"beside\n"
        with viewer(a) as types:
            types(b"full")
        with socket.create_connection(("127.0.0.1", here), 10) as c:
            assert c.recv(1) == b""
        assert b"too many connections" in p.stderr.readline()
        for n, c in enumerate(open_ones):
            c.sendall(b"%d" % n)
            c.shutdown(socket.SHUT_WR)
        for n, c in enumerate(open_ones):
            assert all_of(c) == b"%d" % n
            c.close()
        there.door.shutdown(socket.SHUT_RDWR)
        there.door.close()
        with socket.create_connection(("127.0.0.1", here), 10) as c:
            assert c.recv(1) == b"", "a port there that refuses closes the connection here"
        assert p.poll() is None, "and forward goes on"
        ends()
        why = p.stderr.read()
        assert p.wait(15) == 1 and b"start bc forward again" in why, why
        assert not listens(here)


def refused_one(a):
    done = streams(a, "true")
    return done.returncode == 5 and b"32 streams" in done.stderr


def streams_go_over_ssh(a):
    with Bc() as b:
        a.joins(b, "box")
        programs_stream(a)
        with started(a, "stream", "--json", "--on", "box", "sh", "-c", "echo $$; sleep 600") as p:
            pid = int(p.stdout.readline())
            cut(b)
            assert p.wait(15) == 1
            assert json.loads(p.stderr.read())["error"]["kind"] == "lost"
        until(lambda: not alive(pid), "the program to end with its line")
        until(lambda: a.json("machine", "ls")["machines"][0]["state"] == "connected", "the line to come back")
        for method, params in (("stream.check", {"on": "box"}), ("stream.open", {"on": "box", "kind": "exec", "argv": ["true"]})):
            assert a.framed().refused(method, **params) == "denied", "a connection with channels has no place for a stream"
        client = a.client()
        assert client.refused("stream.open", on="box", kind="exec", argv=["true"], session="expired") == "unavailable"
        far_ends_reach_here(a)
        ports_forward(a, lambda: a("machine", "rm", "box"))


def a_stream_goes_to_another_machine(bc):
    own = socket.gethostname()
    for call in (("stream", "--on", own, "cat"), ("forward", own, "80")):
        done = bc.bytes(*call, input=b"")
        assert done.returncode == 6 and b"is this machine, and a stream goes to another one" in done.stderr, done


SCENARIOS = [streams_go_over_ssh, a_stream_goes_to_another_machine]
