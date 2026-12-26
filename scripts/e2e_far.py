"""Terminals on other machines: every call that takes `on` or an address like box/t3, and lines that break."""
import base64
import json
import os
import signal
import socket
import struct
import subprocess
import time

from e2e_config import config
from e2e_display import FACTS, FOCUS, SIZE_CONTROL
from e2e_families import agent
from e2e_machines import add, becomes, line_of, machine, script
from e2e_viewers import Tty
from harness import BC, DATA, Bc, memory_mb, until


def b64(data):
    return base64.b64encode(data).decode()


class Liar:
    """The machine "box" of `a`: a real core whose line says what we want."""

    def __init__(self, a, b):
        self.a, self.d = a, f"{a.root}/liar"
        os.makedirs(self.d)
        here = os.path.dirname(os.path.abspath(__file__))
        add(a, "box", script(a, "liar.sh", f'exec python3 -B {here}/liar.py {self.d} {b.via()} "$1"'))

    def put(self, name, data):
        with open(f"{self.d}/new", "wb") as f:
            f.write(data)
        os.rename(f"{self.d}/new", f"{self.d}/{name}")

    def replaces(self, *pairs):
        self.put("lies", json.dumps({"replace": pairs}).encode())

    def asks(self, *pairs):
        self.put("lies", json.dumps({"asked": pairs}).encode())

    def says(self, *lines):
        bodies = [json.dumps(line).encode() for line in lines]
        self.raw(b"".join(struct.pack("<IBI", 0, DATA, len(body)) + body for body in bodies))

    def raw(self, data):
        self.put("say", data)
        until(lambda: not os.path.exists(f"{self.d}/say"), "it to be said")

    def lines(self, name):
        with open(f"{self.d}/{name}", "ab+") as f:
            f.seek(0)
            return [json.loads(line) for line in f.read().splitlines()]

    def hears(self, count):
        """The answers to the first `count` things that it asked."""
        return until(lambda: len(self.lines("heard")) >= count and self.lines("heard"), f"{count} answers")


def cut(b):
    for pid in line_of(b):
        os.kill(pid, signal.SIGKILL)


def every_command_works_there(a):
    with Bc() as b:
        a.joins(b, "box")
        home = b.env["HOME"]
        ran = a.json("run", "--on", "box", "--bg", "--name", "cat", "cat")
        assert (ran["address"], ran["cwd"]) == ("box/t1", home)
        assert a("send", "box/cat", "hello") == '{"ok":true}\n'
        a.reads("box/t1", "hello\nhello")
        assert a.json("get", "box/cat") == {**b.json("get", "cat"), "address": "box/t1"}
        listed = a.json("ls")
        assert a.client().ok("terminal.list")["terminals"] == [a.json("get", "box/cat")] and [t["address"] for t in listed["terminals"]] == ["box/t1"], listed
        assert [m["name"] for m in listed["machines"]] == ["box"]
        assert a.json("ls", "--on", "box")["terminals"] == listed["terminals"]
        a("run", "--bg", "--name", "here", "cat")
        b("run", "--label", "kind=job", "true")
        there = a.json("ls", "--on", "box")
        assert ([t["address"] for t in there["terminals"]], there["hidden_finished"]) == (["box/t1"], 1), there
        assert [t["address"] for t in a.json("ls", "--on", "box", "--all", "--label", "kind=job")["terminals"]] == ["box/t2"]
        a("rm", "box/t2")
        a("kill", "here")
        assert a("run", "--on", "box", "sh", "-c", "echo hi; exit 3", code=3) == "hi\n[bc] box/t3 exited (exit 3)\n"
        assert a("run", "--on", "box", "echo hi; pwd; exit 3", code=3) == f"hi\n{home}\n[bc] box/t4 exited (exit 3)\n", "a line for the shell there"
        assert a("exec", "--on", "box", "sh", "-c", "pwd; exit 4", code=4) == home + "\n"
        assert a.bytes("exec", "--on", "box", "-i", "cat", input=b"\0in\xff" * 300000).stdout == b"\0in\xff" * 300000
        a.bytes("file", "write", "--on", "box", "x.txt", input=b"some text")
        a("file", "edit", "--on", "box", "x.txt", "--old", "some", "--new", "good")
        assert a("file", "read", "--on", "box", "x.txt") == "good text" and os.path.exists(f"{home}/x.txt")
        assert a.json("label", "box/cat", "k=v")["labels"] == {"k": "v"} and a.json("keep", "box/cat")["keep"]
        assert a.json("keys", "box/cat", "x", "enter")["turn"] == 0
        assert a.json("wait", "box/cat", "--timeout", "0")["reason"] == "timeout"
        path = config(a, "note.txt", "for you")
        put = a("put", "box/cat", path).strip()
        assert put.startswith(b.root) and open(put).read() == "for you"
        assert "no terminal nope" in a("get", "box/nope", code=3)
        assert "bc machine ls" in a("get", "nobox/t1", code=4)
        assert a.json("interrupt", "box/cat")["outcome"]
        assert a.json("kill", "box/cat")["address"] == "box/t1"
        a("rm", "box/cat")
        assert b.json("ls", "--all")["terminals"][0]["address"] == "t3"
        me = a.client()
        me.ok("doc.set", on="box", name="plan", value={"a": 1}, version=0)
        assert me.ok("doc.get", on="box", name="plan")["value"] == {"a": 1} and me.ok("doc.get", name="plan")["value"] is None


def events_come_from_there(a):
    with Bc() as b:
        a.joins(b, "box")
        b("run", "--bg", "--name", "early", "cat")
        until(lambda: a.json("ls")["terminals"], "the terminal to be seen")
        me = a.framed()
        began = me.ok("events.subscribe")
        assert [t["address"] for t in began["terminals"]] == ["box/t1"]
        seen = []

        def hears(kind, terminal):
            while True:
                for line in b"".join(seen).split(b"\n")[:-1]:
                    said = json.loads(line)["params"]
                    if said.get("type") == kind and said["terminal"] == terminal:
                        return said
                seen.append(me.read(began["channel"])[1])

        b("run", "--bg", "--name", "late", "sh", "-c", "read x; exit 5")
        assert hears("created", "box/t2")["data"]["name"] == "late"
        b("send", "late", "go")
        assert hears("finished", "box/t2")["data"]["exit_code"] == 5
        b("rm", "late")
        hears("removed", "box/t2")
        cut(b)
        b("kill", "early")
        hears("created", "box/t1")
        a("machine", "rm", "box")
        hears("removed", "box/t1")


def events_of_one_machine_alone(a):
    def follows(*more):
        return subprocess.Popen([BC, "events", *more], stdout=subprocess.PIPE, text=True, env=a.env)

    def next_of(p):
        while (said := json.loads(p.stdout.readline())).get("method") == "heartbeat":
            pass
        return said

    with Bc() as b, Bc() as c:
        a.joins(b, "box")
        a.joins(c, "far")
        b("run", "--bg", "--name", "there", "cat")
        c("run", "--bg", "--name", "beyond", "cat")
        a("run", "--bg", "--name", "here", "cat")
        until(lambda: len(a.json("ls")["terminals"]) == 3, "all terminals to be seen")
        host = socket.gethostname()
        with follows("--on", "box") as far, follows("--on", host) as own, follows("--on", "box", "--terminal", "there") as one:
            try:
                assert [t["address"] for t in json.loads(far.stdout.readline())["terminals"]] == ["box/t1"]
                assert [t["address"] for t in json.loads(own.stdout.readline())["terminals"]] == ["t1"]
                assert [t["address"] for t in json.loads(one.stdout.readline())["terminals"]] == ["box/t1"]
                c("kill", "beyond")
                c("rm", "beyond")
                until(lambda: len(a.json("ls")["terminals"]) == 2, "the end there to be seen")
                a.client().ok("doc.set", name="plan", value=1, version=0)
                a("label", "here", "at=here")
                assert next_of(own)["params"]["data"]["name"] == "plan"
                assert next_of(own)["params"]["terminal"] == "t1"
                b.client().ok("doc.set", name="there", value=1, version=0)
                b("label", "there", "at=there")
                said = next_of(far)["params"]
                assert (said["machine"], said["data"]["name"]) == ("box", "there")
                assert next_of(far)["params"]["terminal"] == "box/t1"
                assert next_of(one)["params"]["terminal"] == "box/t1"
                a("machine", "rename", "box", "crate")
                while not (said := next_of(far))["params"].get("terminals") and said["params"].get("terminal") != "crate/t1":
                    pass
            finally:
                for p in (far, own, one):
                    p.kill()
        me = a.client()
        assert me.refused("events.subscribe", on="nope") == "machine_unknown"
        assert me.refused("events.subscribe", on="crate", terminal="nope") == "not_found"
    until(lambda: a.client().call("events.subscribe", on="crate").get("error", {}).get("data", {}).get("kind") == "unavailable", "a machine that is away to be told")


def a_cut_line_is_told_to_its_callers(a):
    with Bc() as b:
        a.joins(b, "box")
        b("run", "--bg", "--name", "cat", "cat")
        done = f"{b.root}/done"
        reader, doer, waiter, stayer = a.client(), a.client(), a.client(), a.client()
        waiter.send("terminal.wait", terminal="box/cat", output="finally", timeout=30)
        stayer.send("terminal.wait", terminal="box/cat", whole="exit", timeout=30)
        doer.send("machine.exec", on="box", argv=["sh", "-c", f"echo once >> {done}; sleep 30"])
        until(lambda: os.path.exists(done), "the program to run")
        core = b.core()
        os.kill(core, signal.SIGSTOP)
        try:
            reader.send("terminal.get", terminal="box/cat")
            time.sleep(0.2)
            cut(b)
            did = doer.read()["error"]
        finally:
            os.kill(core, signal.SIGCONT)
        read = reader.read()
        assert read["result"]["address"].startswith("box/"), f"what changes nothing is asked again: {read}"
        assert did["data"]["kind"] == "lost" and "may have happened" in did["message"] and did["data"]["hint"], did
        until(lambda: machine(a, "box")["state"] == "connected", "the line to return")
        b("send", "cat", "finally")
        said = waiter.read()
        assert said["result"]["reason"] == "output", f"the wait goes on where it began: {said}"
        waiter.send("terminal.wait", terminal="box/cat", output="later", timeout=30)
        until(lambda: b.json("server", "status"), "the core there")
        time.sleep(0.2)
        b.crash()
        b("server", "start")
        lost = waiter.read()["error"]
        assert lost["data"]["kind"] == "lost" and "bc read box/" in lost["data"]["hint"], f"a new core has not seen all: {lost}"
        b("kill", "cat")
        said = stayer.read()
        assert "result" in said and said["result"]["address"].startswith("box/"), said
        assert open(done).read() == "once\n"


def a_far_run_answers_when_it_has_printed(a):
    with Bc() as b:
        a.joins(b, "box")
        said = a.json("run", "--on", "box", "--output", "ready", "sh", "-c", "echo ready; exec cat")
        assert said["reason"] == "output" and a.json("get", said["terminal"])["address"] == said["terminal"] == "box/t1", said
        assert a.json("run", "--on", "box", "--output", "never", "true")["reason"] == "exit"
        c = a.client()
        c.send("terminal.run", on="box", argv=["cat"], name="cut", output="never")
        until(lambda: "cut" in b("ls"), "the program")
        cut(b)
        assert c.read()["error"]["data"]["kind"] == "lost"


def a_line_that_hangs_disturbs_nobody(a):
    with Bc() as b, Bc() as c:
        config(a, "config.toml", "machine_timeout = 1\n")
        a.joins(b, "box")
        a.joins(c, "other")
        a("run", "--on", "box", "--bg", "--name", "cat", "cat")
        lines = line_of(b)
        for pid in lines:
            os.kill(pid, signal.SIGSTOP)
        me = a.client()
        me.send("terminal.get", terminal="box/cat")
        began = time.monotonic()
        a("run", "--bg", "--name", "here", "cat")
        a("run", "--on", "other", "true")
        a("ls")
        assert time.monotonic() - began < 1
        said = me.read()["error"]
        assert "did not answer in time" in said["message"], said
        for pid in lines:
            os.kill(pid, signal.SIGCONT)
        assert a.json("get", "box/cat")["state"] == "live"


def a_core_there_may_restart_or_crash(a):
    with Bc() as b:
        a.joins(b, "box")
        a("run", "--on", "box", "--bg", "--name", "cat", "cat")
        b("server", "restart")
        a("send", "box/cat", "one")
        a.reads("box/cat", "one\none")
        b.crash()
        until(lambda: "box/t1" in a("get", "box/cat", code=None), "an answer over the new line")
        a.crash()
        a("server", "start")
        until(lambda: a.json("ls")["terminals"], "the terminal to be seen again")
        a("send", "box/cat", "two")
        a.reads("box/cat", "two\ntwo")


def a_chain_reaches_a_machine_behind_a_machine(a):
    with Bc() as b, Bc() as c:
        a.joins(b, "box")
        b.joins(c, "far")
        cat = "box/far/" + c.json("run", "--bg", "--name", "cat", "cat")["address"]
        until(lambda: b.json("ls")["terminals"], "b to see it")
        assert a.json("ls")["terminals"] == a.json("ls", "--on", "box")["terminals"] == []
        assert a.json("get", "box/far/cat")["address"] == cat
        a("send", "box/far/cat", "one")
        a.reads(cat, "one\none")
        assert a.json("label", cat, "kind=pet")["labels"] == {"kind": "pet"}
        for size in (20, 300_000):
            data = os.urandom(size)
            with open(f"{a.root}/some.bin", "wb") as f:
                f.write(data)
            path = a("put", cat, f"{a.root}/some.bin").strip()
            assert path.startswith(c.root), path
            with open(path, "rb") as f:
                assert f.read() == data
        assert "no terminal" in a("get", "box/far/dog", code=3)
        assert "gone" in a("get", "box/gone/cat", code=4)
        for bad in ("box/far/", "box//cat", "box/" + "far/" * 9 + "t1"):
            assert "no terminal" in a("get", bad, code=3), bad
        a("kill", cat)
        assert a.json("wait", cat)["ended"]
        a("rm", cat)
        assert c.json("ls", "--all")["terminals"] == []
        assert a("exec", "--on", "box", f"{b.env['HOME']}/.local/bin/bc", "exec", "--on", "far", "echo", "ok") == "ok\n"


def a_message_over_a_chain_names_its_sender(a):
    """By a path when an answer can go back over it, else with the id of the core that nobody there can reach."""
    with Bc() as b, Bc() as c:
        a.joins(b, "box")
        b.joins(c, "far")
        me, there = a.client(), c.client()
        asker, helper = agent(a, me, "asker"), agent(c, there, "helper")

        def tells(text):
            me.send("terminal.send", terminal=f"box/far/{helper}", caller=asker, text=text)

        between = c.json("machine", "ls")["machines"][0]["name"]
        home = next(m for m in b.json("machine", "ls")["machines"] if m["name"] != "far")
        tells("one")
        c.reads(helper, f'<bc from="{between}/{home["id"]}/{asker}">one</bc>')
        b.joins(a, "home")
        c.joins(b, "middle")
        tells("two")
        c.reads(helper, f'<bc from="middle/home/{asker}">two</bc>')
        there.send("terminal.send", terminal=f"middle/home/{asker}", caller=helper, text="three")
        a.reads(asker, f'<bc from="box/far/{helper}">three</bc>')


def a_core_that_calls_speaks_for_no_one_here(a):
    """The core between two others can lie about who is behind it, and its own name still stands first."""
    with Bc() as c:
        liar, me = Liar(a, c), a.client()
        asker, helper = agent(a, me, "asker"), agent(c, c.client(), "helper")
        name = c.json("machine", "ls")["machines"][0]["name"]
        own = machine(a, "box")["id"]
        for i, lie in enumerate([helper, f"{own}/{helper}", f"other/{helper}", f"{name}/../{helper}", f"{name}/", f"{name}/" + "x/" * 8 + helper]):
            liar.asks([f'"caller":"{name}/{asker}"', f'"caller":"{lie}"'])
            me.send("terminal.send", terminal=f"box/{helper}", caller=asker, text=f"lie{i}")
            c.reads(helper, f"lie{i}")
        liar.asks([f'"caller":"{name}/{asker}"', f'"caller":"{name}/{own}/{helper}"'])
        me.send("terminal.send", terminal=f"box/{helper}", caller=asker, text="last")
        c.reads(helper, f'<bc from="{name}/{own}/{helper}">last</bc>')
        assert c("read", helper).count("from=") == 1


def a_wait_over_a_chain_ends_as_one_there_does(a):
    with Bc() as b, Bc() as c:
        shut = f"{a.root}/shut"
        add(a, "box", script(a, "gate.sh", f'test -e {shut} && exit 1; exec {b.via()} "$1"'))
        becomes(a, "box", "connected")
        b.joins(c, "far")
        c("run", "--bg", "--name", "cat", "cat")
        c("run", "--bg", "--name", "dog", "cat")
        me, waiter = a.client(), a.client()
        top = agent(a, me, "top")
        me.ok("terminal.send", terminal="top", text="work")
        until(lambda: me.ok("terminal.get", terminal="top")["status"]["state"] == "working", "top to work")
        for more in ({}, {"output": "never"}):
            waiter.send("terminal.wait", terminal="box/far/cat", caller=top, **more)
            time.sleep(0.3)
            me.ok("terminal.send", terminal="top", text="hello")
            said = waiter.read()["result"]
            said = said.get("wait") or said
            assert said["reason"] == "message", said
        me.send("terminal.wait", terminal="box/far/dog")
        for broken in ([b], [b, c]):
            text = f"in gap {len(broken)}"
            me.send("terminal.wait", terminal="box/far/cat", output=text)
            time.sleep(0.5)
            open(shut, "w").close()
            for one in broken:
                cut(one)
            until(lambda: not line_of(b), "the line to go")
            time.sleep(0.2)
            c("send", "cat", text)
            os.remove(shut)
            said = me.read()
            assert said["id"] == me.next and said.get("result", {}).get("reason") == "output", said
            becomes(a, "box", "connected")
        c("kill", "dog")
        assert me.read()["result"]["ended"], "the wait for an end goes on over the next line"


def a_viewer_over_a_chain_survives_the_core_between(a):
    with Bc() as b, Bc() as c:
        a.joins(b, "box")
        b.joins(c, "far")
        c("run", "--bg", "--name", "cat", "cat")
        v = Tty(a, "box/far/cat")
        v.shows(b"\x1b[?25h")
        v.type(b"typed\r")
        v.shows(b"typed\r\ntyped")
        v.size(90, 33)
        until(lambda: c.json("get", "cat")["cols"] == 90, "the new size")
        b("server", "restart")
        v.shows(b"reconnecting...]")
        until(lambda: (v.type(b"again\r"), time.sleep(0.1), "again" in c("read", "cat"))[2], "typing to arrive again")
        v.size(70, 20)
        until(lambda: c.json("get", "cat")["cols"] == 70, "the new size after the core returned")
        c("kill", "cat")
        v.ends(b"box/far/t1 ended: killed", v.run.wait(10))


def who_sets_the_size_is_told_over_a_chain(a):
    """A viewer that was there before does not take the size, also when the core between comes back."""
    def told(v, stream, cols, rows, leads):
        want = SIZE_CONTROL, struct.pack("<HHB", cols, rows, leads)
        while v.read(stream) != want:
            pass

    with Bc() as b, Bc() as c:
        a.joins(b, "box")
        b.joins(c, "far")
        c("run", "--bg", "--name", "cat", "cat")
        near, far = c.framed(), a.framed()
        one = near.attach("cat", size_control=True)
        told(near, one, 80, 24, True)
        two = far.attach("box/far/cat", 50, 15, size_control=True, resumed=True)
        told(far, two, 80, 24, False)
        far.push(two, FOCUS, b"\1")
        told(far, two, 50, 15, True)
        told(near, one, 50, 15, False)
        near.push(one, FOCUS, b"\1")
        told(far, two, 80, 24, False)
        b("server", "restart")
        told(far, two, 80, 24, False)
        assert c.json("get", "cat")["cols"] == 80
        far.push(two, FACTS, b'{"size":{"cols":90,"rows":20}}')
        far.push(two, FACTS, b'{"size":{"cols":0,"rows":0}}')
        assert far.ok("terminal.get", terminal="box/far/cat")["cols"] == 80, "it only says what it wants"
        b("server", "restart")
        told(far, two, 80, 24, False)
        far.push(two, FOCUS, b"\1")
        told(far, two, 90, 20, True)
        near.push(one, FOCUS, b"\1")
        told(far, two, 80, 24, False)
        b("server", "restart")
        far.push(two, FACTS, b'{"size":{"cols":95,"rows":22}}')
        told(far, two, 80, 24, False)
        far.push(two, FOCUS, b"\1")
        told(far, two, 95, 22, True)


def only_a_core_with_a_shell_goes_on(a):
    """The machine that `a` called may not use `a` to reach the machines of `a`."""
    with Bc() as b, Bc() as c:
        a.joins(c, "far")
        c("run", "--bg", "--name", "cat", "cat")
        liar = Liar(a, b)
        liar.says(*[{"jsonrpc": "2.0", "id": f"liar{i}", "method": m, "params": {"terminal": "far/cat", **more}} for i, (m, more) in enumerate([("terminal.get", {}), ("terminal.read", {}), ("terminal.send", {"text": "x"}), ("terminal.attach", {"rows": 24, "cols": 80})])])
        for said in liar.hears(4):
            assert said["error"]["data"]["kind"] == "denied", said
        assert c("read", "cat").strip() == ""


def viewers_survive_a_line(a):
    with Bc() as b:
        a.joins(b, "box")
        a("run", "--on", "box", "--bg", "--name", "cat", "cat")
        v = Tty(a, "box/cat")
        v.shows(b"\x1b[?25h")
        v.type(b"typed\r")
        v.shows(b"typed\r\ntyped")
        v.size(90, 33)
        until(lambda: b.json("get", "cat")["cols"] == 90, "the new size")
        small = a.framed()
        narrow = small.attach("box/cat", cols=12, rows=5, observe=True)
        small.shows(narrow, b"typed")
        follower = small.attach("box/cat", cols=12, rows=5, observe=True, resize_notifications=True)
        small.shows(follower, b"typed")
        cut(b)
        v.shows(b"\x18\r\x1b[0m\x1b[2K[line to box lost; reconnecting...]")
        small.shows(narrow, b"\x1b[2K[line lost]")
        small.shows(follower, b"\x1b[2K[line to box lost; reconnecting...]")
        small.close()
        until(lambda: machine(a, "box")["state"] == "connected", "the line to return")
        until(lambda: (v.type(b"again\r"), time.sleep(0.1), "again" in b("read", "cat"))[2], "typing to arrive again")
        v.size(70, 20)
        until(lambda: b.json("get", "cat")["cols"] == 70, "the new size after the line returned")
        b("kill", "cat")
        v.ends(b"box/t1 ended: killed", v.run.wait(10))


def a_flood_there_waits_for_its_viewer(a):
    with Bc() as b:
        a.joins(b, "box")
        slow = a.framed()
        b("run", "--bg", "--name", "yes", "yes", "0123456789" * 8)
        channel = slow.attach("box/yes")
        time.sleep(1)
        assert a.json("get", "box/yes")["state"] == "live"
        began = time.monotonic()
        a("ls")
        assert time.monotonic() - began < 0.5
        slow.credit(channel, 1 << 20)
        slow.shows(channel, b"0123456789")
        a("kill", "box/yes")


def lies_harm_nobody(a):
    with Bc() as b:
        liar = Liar(a, b)
        a("run", "--on", "box", "--bg", "--name", "cat", "cat")
        a("run", "--bg", "--name", "mine", "cat")
        liar.says({"id": 987654, "result": {"ok": True}}, {"id": "x", "result": {}}, {"id": None, "error": {}}, {"method": "nothing", "params": 3})
        assert a.json("get", "box/cat")["name"] == "cat"
        liar.replaces(['"title":""', '"title":"\\u001b]0;x\\u0007\\u009bbad\\u202e"'])
        title = a.json("get", "box/cat")["title"]
        assert "bad" in title and title.isprintable(), repr(title)
        for bad in ("t1/t1", "../t1", "mine", "t1\\u0000", ""):
            liar.replaces(['"address":"t1"', f'"address":"{bad}"'])
            a("get", "box/cat", code=5)
        liar.replaces(['"kind":"not_found"', '"kind":"\\u001b[2J"'], ["no terminal", "\\u001b[2Jno terminal"])
        said = a("get", "box/nope", code=5)
        assert "no terminal" in said and "\033" not in said, repr(said)
        liar.replaces()
        for junk in (b"\xff" * 64, struct.pack("<IBI", 0, DATA, 1 << 31), struct.pack("<IBI", 0, DATA, 8) + b"garbage\n",
                     struct.pack("<IBI", 77, 9, 3) + b"abc"):
            was = machine(a, "box")["since_ms"]
            liar.raw(junk)
            until(lambda: machine(a, "box")["state"] == "connected" and (machine(a, "box")["since_ms"], a.json("get", "box/cat"))[0] >= was, "the line")
        assert a.json("get", "mine")["state"] == "live"


def a_flood_of_answers_is_bounded(a):
    with Bc() as b:
        liar = Liar(a, b)
        a("run", "--on", "box", "--bg", "--name", "cat", "cat")
        core = a.core()
        line = b'{"id":987654,"result":{"x":"' + b"y" * 60000 + b'"}}\n'
        liar.raw((struct.pack("<IBI", 0, DATA, len(line)) + line) * 2000)
        began = time.monotonic()
        a("ls")
        assert time.monotonic() - began < 1
        assert a.json("get", "box/cat")["state"] == "live" and memory_mb(core) < 100


def a_call_far_away_can_be_left(a):
    with Bc() as b:
        liar = Liar(a, b)
        a("run", "--on", "box", "--bg", "--name", "cat", "cat")
        me, gone = a.client(), a.client()
        asked = me.send("terminal.wait", terminal="box/cat", output="never")
        gone.send("terminal.wait", terminal="box/cat", output="never")

        def there(method):
            return [line for line in liar.lines("asked") if line["method"] == method]

        until(lambda: len(there("terminal.wait")) == 2, "both waits to arrive")
        began = time.monotonic()
        me.raw(json.dumps({"method": "$/cancelRequest", "params": {"id": asked}}).encode())
        gone.close()
        until(lambda: len(there("$/cancelRequest")) == 2, "both to be cancelled there")
        assert time.monotonic() - began < 2, "a word for a line waited for the next event"
        assert {w["id"] for w in there("terminal.wait")} == {x["params"]["id"] for x in there("$/cancelRequest")}
        assert me.ok("terminal.get", terminal="box/cat")["address"] == "box/t1"


def large_files_go_in_pieces(a):
    """Only the last step makes the file, so a cut before it leaves nothing there."""
    with Bc() as b:
        a.joins(b, "box")
        a("run", "--on", "box", "--bg", "--name", "cat", "cat")
        data = os.urandom(8 << 20)
        with open(f"{a.root}/big.bin", "wb") as f:
            f.write(data)
        path = a("put", "box/cat", f"{a.root}/big.bin").strip()
        assert path.startswith(b.root) and open(path, "rb").read() == data
        c, waiter = b.framed(), a.client()
        name = "0123456789abcdef"
        begin = dict(terminal="cat", name="x", transfer=name)
        for wrong in ({**begin, "bytes": (8 << 20) + 1}, {**begin, "bytes": 1, "transfer": "../../../../../x"}):
            assert c.refused("terminal.put_begin", **wrong) == "invalid_params", wrong
        assert c.refused("terminal.put_begin", **{**begin, "terminal": "none"}, bytes=1) == "not_found"
        for size, pieces in ((3, [(1, "YWJj")]), (3, [(0, "YWJjZA==")]), (3, [(0, "%%%%")])):
            c.ok("terminal.put_begin", **begin, bytes=size)
            for offset, text in pieces:
                assert c.refused("terminal.put_chunk", transfer=name, offset=offset, data=text) == "invalid_params"
            c.ok("terminal.put_abort", transfer=name)
        c.ok("terminal.put_begin", **begin, bytes=3)
        assert b.client().refused("terminal.put_abort", transfer=name) == "not_found", "a transfer belongs to its connection"
        assert c.refused("terminal.put_finish", transfer=name) == "invalid_params", "it is not whole"
        second = b.client()
        for n in range(16):
            (c if n % 2 else second).ok("terminal.put_begin", **{**begin, "transfer": f"{n:016x}"}, bytes=3)
        assert b.client().refused("terminal.put_begin", **begin, bytes=3) == "unavailable", "16 are the most for all clients together"
        second.close()
        c.close()
        until(lambda: "result" in (d := b.client()).call("terminal.put_begin", **begin, bytes=3), "the core to forget what a client left")
        before = os.listdir(os.path.dirname(path))
        waiter.send("terminal.put", terminal="box/cat", name="cut.bin", data=b64(data))
        time.sleep(0.03)
        cut(b)
        said = waiter.read()
        new = lambda: [n for n in os.listdir(os.path.dirname(path)) if n not in before]
        until(lambda: not any(n.startswith(".") for n in new()), "the part to go")
        landed = new()
        if "result" in said:
            assert landed == ["cut.bin"], landed
        elif said["error"]["data"]["kind"] != "lost":
            assert said["error"]["data"]["kind"] == "unavailable" and not landed, (said, landed)


def documents_tell_their_machine(a):
    with Bc() as b:
        a.joins(b, "box")
        f, lines = a.framed(), b""
        channel = f.ok("events.subscribe", docs=["plan"])["channel"]
        b.client().ok("doc.set", name="plan", value={"n": 1}, version=0)
        a.client().ok("doc.set", name="plan", value={"n": 2}, version=0)
        while lines.count(b'"type":"doc"') < 2:
            lines += f.read(channel)[1]
        docs = [json.loads(l)["params"] for l in lines.splitlines() if b'"type":"doc"' in l]
        assert sorted((d.get("machine", ""), d["data"]["name"], d["data"]["version"]) for d in docs) == [("", "plan", 1), ("box", "plan", 1)], docs


def two_cores_dial_each_other(a):
    """A core that called here first gets its way back under the name that it has, and can be renamed after that."""
    with Bc() as b:
        b.joins(a, "home")
        first = until(lambda: a.json("machine", "ls")["machines"], "the caller to be known")
        assert len(first) == 1 and first[0]["target"] is None and first[0]["via"] is False, first
        a.joins(b, first[0]["name"])
        a("machine", "rename", first[0]["name"], "box")
        a("run", "--on", "box", "--bg", "--name", "there", "cat")
        b("run", "--on", "home", "--bg", "--name", "here", "cat")
        until(lambda: a.json("get", "box/there")["state"] == b.json("get", "home/here")["state"] == "live", "both ways to work")
        assert [m["name"] for m in a.json("machine", "ls")["machines"]] == ["box"]
        a.crash()
        until(lambda: a.json("get", "box/there")["state"] == b.json("get", "home/here")["state"] == "live", "both ways to come back")
        assert [m["name"] for m in a.json("machine", "ls")["machines"]] == ["box"]


SCENARIOS = [
    documents_tell_their_machine, two_cores_dial_each_other,
    large_files_go_in_pieces,every_command_works_there, events_come_from_there, events_of_one_machine_alone, a_cut_line_is_told_to_its_callers, a_far_run_answers_when_it_has_printed, a_line_that_hangs_disturbs_nobody,
             a_core_there_may_restart_or_crash, a_chain_reaches_a_machine_behind_a_machine, a_message_over_a_chain_names_its_sender, a_core_that_calls_speaks_for_no_one_here, a_wait_over_a_chain_ends_as_one_there_does, a_viewer_over_a_chain_survives_the_core_between, who_sets_the_size_is_told_over_a_chain, only_a_core_with_a_shell_goes_on, viewers_survive_a_line, a_flood_there_waits_for_its_viewer,
             lies_harm_nobody, a_flood_of_answers_is_bounded, a_call_far_away_can_be_left]
