"""Two real cores on two computers: scripts/apart.py BC FOLDER direct|relay|proxy|deaf|mute, where BC runs in the network that HOST names"""
import contextlib
import itertools
import json
import os
import socket
import statistics
import subprocess
import sys
import threading
import time
import types

from e2e_space import found, joins, member
from e2e_streams import Echo, all_of, free_port, started
from e2e_viewers import Tty
from harness import BC, Bc, until

HERE, HOW = sys.argv[2:]
ONE_WAY = {"deaf": "in", "mute": "out"}
PROXY = "http://ann:open%2Fsesame@203.0.113.10:3128"


def inside(net, call):
    """What `call` opens in another network keeps to that network, also after this thread is back."""
    with open("/proc/self/ns/net") as own, open(f"/run/netns/{net}") as there:
        os.setns(there.fileno())
        try:
            return call()
        finally:
            os.setns(own.fileno())


def nft(net, rules):
    subprocess.run(["ip", "netns", "exec", net, "nft", rules], check=True)


@contextlib.contextmanager
def cut_off(net, *ways):
    hooks = {"in": "input priority 0; }; add rule inet cut in iifname", "out": "output priority 0; }; add rule inet cut out oifname"}
    nft(net, "add table inet cut" + "".join(f"; add chain inet cut {w} {{ type filter hook {hooks[w]} eth0 drop" for w in ways))
    try:
        yield
    finally:
        nft(net, "delete table inet cut")


def typing(view, seconds, keys=itertools.count()):
    """How long a key takes to come back from the program on the other machine."""
    took, end = [], time.monotonic() + seconds
    while time.monotonic() < end:
        key = b"%05d" % next(keys)
        began = time.monotonic()
        view.type(key)
        view.shows(key)
        took.append((time.monotonic() - began) * 1000)
        time.sleep(0.02)
    took.sort()
    return f"{statistics.median(took):.1f}/{took[len(took) * 9 // 10]:.0f}/{took[-1]:.0f} ms", took[-1]


def fails(kind, done, *words):
    said = json.loads(done.stderr.splitlines()[-1])["error"]
    assert said["kind"] == kind and all(w in said["message"] for w in words), said


def works(a, b):
    b("run", "--on", "a", "--bg", "--name", "sh", "sh")
    b("send", "a/sh", "echo th$((1))s way")
    until(lambda: "th1s way" in a("read", "sh"), "the text on the other machine")
    b("run", "--on", "a", "--bg", "--name", "cat", "sh", "-c", "stty raw -echo; echo up; cat")
    b.reads("a/cat", "up")


def load(b, port, over):
    """Sends until it is over, takes all of it back, and gives the megabytes per second of one direction."""
    sent, piece = 0, bytes(1 << 20)
    began = time.monotonic()

    def pours(c):
        nonlocal sent
        while not over.is_set():
            c.sendall(piece)
            sent += len(piece)
        c.shutdown(socket.SHUT_WR)

    with inside("b", lambda: socket.create_connection(("127.0.0.1", port), 10)) as c:
        c.settimeout(20)
        sender = threading.Thread(target=pours, args=(c,))
        sender.start()
        got = 0
        while more := c.recv(1 << 20):
            got += len(more)
        sender.join()
    assert got == sent, (got, sent)
    return got / 1e6 / (time.monotonic() - began)


class Mirror(Echo):
    def serve(self, conn):
        with conn:
            while more := conn.recv(1 << 20):
                conn.sendall(more)


def forwards(b):
    there, port = inside("a", Mirror), inside("b", free_port)
    view = Tty(b, "a/cat")
    view.shows(b"up")
    quiet, _ = typing(view, 1)
    with started(b, "forward", "a", f"{port}:{there.port}") as p:
        p.stdout.readline()
        speed, over = [], threading.Event()
        pours = threading.Thread(target=lambda: speed.append(load(b, port, over)))
        pours.start()
        time.sleep(0.5)
        try:
            busy, worst = typing(view, 4)
        finally:
            over.set()
            pours.join()
        said = f"{speed[0]:.0f} MB/s each way through a forward; a key takes {quiet} (median/90 %/worst), beside the forward {busy}"
        assert worst < 500, said
        return said


def cuts(a, b):
    """Section 6 of the plan, with a network that says nothing."""
    slow = f"echo x >>{a.root}/once; sleep 60"
    there, port = inside("a", Echo), inside("b", free_port)
    runs = [subprocess.Popen([BC, *words], env=b.env, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
            for words in (("exec", "--on", "a", "sh", "-c", slow), ("wait", "a/sh", "--output", "back again", "--timeout", "60"))]
    until(lambda: os.path.exists(f"{a.root}/once"), "the program to run")
    with started(b, "forward", "a", f"{port}:{there.port}") as p:
        p.stdout.readline()
        with inside("b", lambda: socket.create_connection(("127.0.0.1", port), 10)) as c, cut_off("b", "in", "out"):
            c.settimeout(40)
            began = time.monotonic()
            until(lambda: member(b, "a")["state"] != "connected", "the line to be seen as gone", 45)
            seen = time.monotonic() - began
            fails("unavailable", b.bytes("exec", "--on", "a", "touch", f"{a.root}/never"), "nothing was sent")
            assert c.recv(1) == b"", "the connection here ends"
        assert p.wait(5) == 1, p.stderr.read()
    out, err = runs[0].communicate(timeout=10)
    assert runs[0].returncode == 1 and json.loads(err)["error"]["kind"] == "lost", err
    until(lambda: member(b, "a")["state"] == "connected", "the two to meet again", 60)
    a("send", "sh", "echo back again")
    out, err = runs[1].communicate(timeout=20)
    assert runs[1].returncode == 0, (out, err)
    with open(f"{a.root}/once") as f:
        assert f.read() == "x\n", "a program is never started twice"
    assert not os.path.exists(f"{a.root}/never")
    return f"a cut is seen after {seen:.0f} s"


def one_way(a, b, way):
    """The one that hears nothing gives up 30 to 40 s after the last packet, the other as long after that."""
    seen, began = {}, time.monotonic()

    def both_saw():
        for name, one, other in (("a", a, "b"), ("b", b, "a")):
            if name not in seen and member(one, other)["state"] != "connected":
                seen[name] = time.monotonic() - began
        return len(seen) == 2

    with cut_off("b", way):
        while not both_saw():
            assert time.monotonic() < began + 85, f"after 85 s only {seen} saw it"
            time.sleep(0.1)
    until(lambda: member(a, "b")["state"] == member(b, "a")["state"] == "connected", "the two to meet again", 60)
    return f"with only the packets {'to' if way == 'in' else 'from'} b lost, a sees it after {seen['a']:.0f} s and b after {seen['b']:.0f} s"


def main():
    with Bc() as a, Bc() as b:
        a.env["HOST"], b.env["HOST"] = "a", "b"
        if HOW == "proxy":
            b.env["HTTPS_PROXY"] = PROXY
        for one in a, b:
            one("server", "start")
        found(a, "work", "a")
        space = a.json("space", "ls")["network_id"]
        port = 443 if HOW == "proxy" else 7000
        public = types.SimpleNamespace(env={**a.env, "HOST": "pub"})
        with started(public, "relay", "--space", space, "--at", f"relay.test:{port}", "--dir", f"{HERE}/relay") as relay:
            a("space", "relay", "add", json.loads(relay.stdout.readline())["url"])
            began = time.monotonic()
            joins(a, b, "b", "--gets", "full")
            said = [f"joined in {time.monotonic() - began:.1f} s"]
            if HOW in ONE_WAY:
                said.append(one_way(a, b, ONE_WAY[HOW]))
            else:
                works(a, b)
                said.append(forwards(b))
            if HOW == "relay":
                said.append(cuts(a, b))
            relay.terminate()
            assert relay.wait(10) == 0
    print("; ".join(said))


main()
