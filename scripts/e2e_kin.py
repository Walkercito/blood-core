"""Parents and children on different machines."""
import concurrent.futures
import contextlib
import json
import os
import signal
import struct
import threading
import time

from e2e_config import config
from e2e_families import AGENT, agent, gone
from e2e_far import Liar, cut
from e2e_machines import add, becomes, machine, script
from e2e_schema import valid
from e2e_viewers import Tty, program
from harness import DATA, Bc, until


def kid(c, name, parent, *argv, **more):
    """Starts an agent, or `argv`, on the machine "box" as a child of a terminal here."""
    address = c.ok("terminal.run", on="box", argv=[*argv] or program(AGENT), name=name, caller=parent, **more)["address"]
    until(lambda: argv or c.ok("terminal.get", terminal=address)["status"], f"{name} to report")
    return address


def finished(c, address):
    until(lambda: c.ok("terminal.get", terminal=address)["state"] == "finished", f"{address} to end")


def screen(bc, terminal):
    return bc("read", terminal, "--lines", "200").replace("\n", "")


class Gate:
    """A line from `a` to `b` that stays cut until it is opened."""

    def __init__(self, a, b):
        self.a, self.b, self.shut = a, b, f"{a.root}/shut"
        add(a, "box", script(a, "gate.sh", f'test -e {self.shut} && exit 1; exec {b.via()} "$1"'))
        becomes(a, "box", "connected")

    def close(self):
        open(self.shut, "w").close()
        cut(self.b)
        becomes(self.a, "box", "unreachable")

    def open(self):
        os.remove(self.shut)
        self.a("machine", "connect", "box")
        becomes(self.a, "box", "connected")


def notes_cross_machines(a):
    with Bc() as b:
        a.joins(b, "box")
        c = a.client()
        top = agent(a, c, "top", extra=("paste",))
        asker = kid(c, "asker", top)
        assert c.ok("terminal.get", terminal=asker)["parent"] == top
        c.ok("terminal.send", terminal=asker, text="ask")
        a.reads("top", f"{asker} asker is blocked (permission)")
        c.ok("terminal.run", on="box", argv=["sh", "-c", r"printf 'one\n\033[31mtwo\n'; exit 5"], name="plain", caller=top)
        a.reads("top", "plain exited (exit 5)")
        assert "two" in screen(a, "top")

        seen = kid(c, "seen", top)
        c.ok("terminal.kill", terminal=seen, caller=top)
        c.ok("terminal.wait", terminal=seen, caller=top)
        quiet = kid(c, "quiet", top, "false", no_notify=True)
        finished(c, quiet)
        kid(c, "last", top, "sh", "-c", "exit 6")
        a.reads("top", "last exited (exit 6)")
        text = screen(a, "top")
        assert "quiet" not in text and "seen" not in text and text.count("asker is") == text.count("plain exited") == 1, text


def far_ones_can_go(a):
    """The result stays until the core of the parent has it, and the parent its note."""
    with Bc() as b:
        a.joins(b, "box")
        c, d = a.client(), b.client()
        assert a("run", "--on", "box", "--rm", "sh", "-c", "echo out; exit 5", code=5) == "out\n[bc] box/t1 exited (exit 5)\n"
        until(lambda: gone(d, "t1"), "it to go")
        top = agent(a, c, "top")
        c.ok("terminal.send", terminal=top, text="ask")
        d.ok("terminal.run", argv=["cat"], name="marked", labels={"a": "1"})
        d.ok("terminal.run", argv=["cat"], name="plain")
        far = lambda: [t["name"] for t in c.ok("terminal.list", on="box", labels={"a": "1"})["terminals"]]
        assert far() == ["marked"], far()
        for name in ("marked", "plain"):
            d.ok("terminal.kill", terminal=name)
            d.ok("terminal.rm", terminal=name)
        kid(c, "noted", top, "sh", "-c", "exit 6", rm=True)
        until(lambda: gone(d, "noted"), "it to go there", 20)
        c.ok("terminal.send", terminal=top, text="rest", force=True)
        a.reads("top", "noted exited (exit 6). It is removed.")
        until(lambda: gone(c, "box/noted"), "it to go here")
        assert len(c.ok("terminal.list", all=True)["terminals"]) == 1


def notes_wait_for_a_cut_line(a):
    """The child ends while no line is up, and the core of the parent crashes twice on the way."""
    with Bc() as b:
        gate = Gate(a, b)
        c, far = a.client(), b.client()
        top = agent(a, c, "top", extra=("paste",))
        kid(c, "late", top, "sh", "-c", "read x; echo bye; exit 4")
        gate.close()
        far.ok("terminal.send", terminal="late", text="go")
        finished(far, "late")
        assert "late exited" not in screen(a, "top")
        c.close()
        a.crash()
        gate.open()
        a.reads("top", "late exited (exit 4)")
        assert "bye" in screen(a, "top")
        a.crash()
        becomes(a, "box", "connected")
        c = a.client()
        kid(c, "last", top, "sh", "-c", "exit 6")
        a.reads("top", "last exited (exit 6)")
        assert screen(a, "top").count("late exited") == 1


def parents_wait_across_machines(a):
    with Bc() as b:
        gate = Gate(a, b)
        c, waiter = a.client(), a.client()
        top = agent(a, c, "top")
        near = agent(a, c, "near", caller=top)
        far = kid(c, "far", top)
        for one in (near, far):
            c.ok("terminal.send", terminal=one, text="work")
        until(lambda: c.ok("terminal.get", terminal=far)["status"]["state"] == "working", "the far child to work")
        said = c.ok("terminal.wait", children="all", caller=top, timeout=0)
        assert [(k["terminal"], k["reason"]) for k in said["children"]] == [(near, "running"), (far, "running")], said
        assert c.ok("terminal.wait", children="any", caller=top, timeout=0) == said, "nobody has news, so all that work"
        waiter.send("terminal.wait", children="any", caller=top)
        c.ok("terminal.send", terminal=far, text="ask")
        said = waiter.read()["result"]
        assert [(k["terminal"], k["status"]) for k in said["children"]] == [(far, "blocked")], said

        c.ok("terminal.send", terminal=far, text="work", force=True)
        until(lambda: c.ok("terminal.get", terminal=far)["status"]["state"] == "working", "the far child to work")
        c.ok("terminal.send", terminal="top", text="work")
        until(lambda: c.ok("terminal.get", terminal="top")["status"]["state"] == "working", "the parent to work")
        waiter.send("terminal.wait", terminal=far, caller=top)
        until(lambda: b.client().ok("server.status"), "the other core to answer")
        c.ok("terminal.send", terminal="top", text="hello", caller=near)
        said = waiter.read()["result"]
        assert (said["terminal"], said["ended"], said["reason"], said["from"]) == (far, False, "message", near), said
        c.ok("terminal.send", terminal="top", text="rest")
        until(lambda: c.ok("terminal.get", terminal="top")["status"]["state"] == "idle", "the parent to rest")

        waiter.send("terminal.wait", children="all", caller=top)
        gate.close()
        c.ok("terminal.send", terminal=near, text="die")
        b.client().ok("terminal.send", terminal="far", text="die")
        finished(c, near)
        gate.open()
        said = waiter.read()["result"]
        assert said["ended"] and [k["exit_code"] for k in said["children"]] == [3, 3], said
        assert "exited" not in screen(a, "top"), "the wait told it already"


def far_children_end_with_their_parent(a):
    with Bc() as b:
        gate = Gate(a, b)
        c, far = a.client(), b.client()
        for name, down in (("one", False), ("two", True)):
            top = agent(a, c, name)
            kid(c, f"{name}-kid", top)
            kid(c, f"{name}-free", top, outlive_parent=True)
            if down:
                gate.close()
            c.ok("terminal.kill", terminal=top)
            if down:
                finished(c, top)
                assert far.ok("terminal.get", terminal="two-kid")["state"] == "live"
                gate.open()
            finished(far, f"{name}-kid")
            assert far.ok("terminal.get", terminal=f"{name}-free")["state"] == "live"


def children_reach_their_far_parent(a):
    with Bc() as b:
        a.joins(b, "box")
        c, far = a.client(), b.client()
        top = agent(a, c, "top")
        other = agent(a, c, "other")
        me = kid(c, "kid", top).split("/")[1]
        up = far.ok("terminal.get", terminal=me)["parent"]
        assert up.endswith(f"/{top}"), up
        assert far.ok("terminal.send", terminal=up, text="turn", caller=me)["ok"]
        a.reads("top", "turn")
        assert "up" in far.ok("terminal.read", terminal=up, caller=me)["text"]
        assert far.refused("terminal.send", terminal=up.replace(top, other), text="x", caller=me) == "denied"
        assert far.refused("terminal.kill", terminal=up, caller=me) == "denied"

        home = a.json("server", "status")["core"]["id"]
        said = far.ok("terminal.get", terminal=f"{home}/{top}", caller=me)
        assert said == far.ok("terminal.get", terminal=up, caller=me) and said["state"] == "live", "the id of a core names it too"
        assert c.ok("terminal.get", terminal=f"{home}/{top}")["address"] == top, "it does so for the core itself"
        there = far.ok("terminal.run", argv=["cat"])["address"]
        assert c.ok("terminal.run", on="box", argv=["true"], caller=other, parent=there)["parent"] == f"box/{there}"
        assert c.ok("terminal.run", on="box", argv=["true"], caller=other, no_parent=True)["parent"] is None
        for who in (top, other): c.refused("terminal.run", on="box", argv=["/no/such/program"], caller=who)
        assert far.refused("terminal.get", terminal=f"{home}/{other}") == "denied", "nothing there is its child"
        assert far.ok("terminal.get", terminal=f"{home}/{top}")["state"] == "live", "its child still runs"

        a("machine", "rename", "box", "crate")
        becomes(a, "crate", "connected")
        assert c.ok("terminal.get", terminal=f"crate/{me}")["parent"] == top
        far.ok("terminal.send", terminal=me, text="ask")
        a.reads("top", f"crate/{me} kid is blocked")

        far.ok("terminal.send", terminal=me, text="work", force=True)
        until(lambda: far.ok("terminal.get", terminal=me)["status"]["state"] == "working", "the child to work")
        c.ok("terminal.send", terminal=f"crate/{me}", text="hello", caller=top)
        b.reads("kid", "hello")
        b("machine", "rename", up.split("/")[0], "mbp")
        assert far.ok("terminal.get", terminal=me)["parent"] == f"mbp/{top}"
        said = far.ok("terminal.wait", children="any", caller=me, timeout=1)
        assert said["from"] == f"mbp/{top}", said


def far_cores_have_few_rights(a):
    with Bc() as b:
        liar = Liar(a, b)
        becomes(a, "box", "connected")
        c = a.client()
        top = agent(a, c, "top")
        secret = agent(a, c, "secret")
        wrong = [
            ("terminal.read", {"terminal": top}),
            ("terminal.read", {"terminal": secret}),
        ]
        rights = [
            ("terminal.run", {"argv": ["id"]}), ("terminal.exec", {"argv": ["id"]}), ("terminal.kill", {"terminal": top}),
            ("terminal.list", {}), ("machine.list", {}), ("events.subscribe", {}), ("doc.get", {"key": "x"}),
            ("terminal.keys", {"terminal": top, "keys": ["enter"]}), ("file.read", {"path": "/etc/hostname"}),
            ("terminal.read", {"terminal": secret}), ("terminal.read", {"terminal": "secret"}), ("terminal.read", {"terminal": f"box/{top}"}),
            ("terminal.read", {"terminal": top, "on": "box"}), ("terminal.send", {"terminal": top, "text": "x", "force": True}),
            ("terminal.wait", {"terminal": top, "children": "all"}), ("no.such", {}), ("hello", {}),
        ]
        asks = lambda calls, at: [{"jsonrpc": "2.0", "id": f"liar{at + i}", "method": m, "params": p} for i, (m, p) in enumerate(calls)]
        liar.says(*asks(wrong, 0))
        assert all("error" in one for one in liar.hears(len(wrong))), "it reads a terminal that started nothing there"
        kid(c, "kid", top)
        liar.says(*asks(rights, 100))
        heard = liar.hears(len(wrong) + len(rights))[len(wrong):]
        assert not [one for one in heard if "error" not in one], [one for one in heard if "error" not in one]
        liar.says(*asks([("terminal.read", {"terminal": "top"}), ("terminal.send", {"terminal": top, "text": "work", "caller": secret})], 200))
        assert all("result" in one for one in liar.hears(len(wrong) + len(rights) + 2)[-2:])
        a.reads("top", "work")
        assert c.ok("terminal.list")["terminals"], "the core goes on"


def rights(liar, *terminals):
    """Which of `terminals` the other machine may read now."""
    at = len(liar.lines("heard"))
    liar.says(*[{"jsonrpc": "2.0", "id": f"liar{at + i}", "method": "terminal.read", "params": {"terminal": t}} for i, t in enumerate(terminals)])
    return [t for t, one in zip(terminals, liar.hears(at + len(terminals))[at:]) if "result" in one]


def rights_end_with_the_work(a):
    with Bc() as b:
        liar = Liar(a, b)
        becomes(a, "box", "connected")
        c = a.client()
        top, other = agent(a, c, "top"), agent(a, c, "other")
        one, two = kid(c, "one", top), kid(c, "two", top)
        kid(c, "three", other)
        c.ok("terminal.kill", terminal=one)
        finished(c, one)
        c.ok("terminal.rm", terminal=one)
        assert rights(liar, top, other) == [top, other], "one child is left"
        c.ok("terminal.kill", terminal=two)
        finished(c, two)
        assert rights(liar, top) == [top], "its result is still there"
        c.ok("terminal.rm", terminal=two)
        until(lambda: rights(liar, top, "top", other) == [other], "the right to end")
        assert c.refused("terminal.run", on="box", argv=["/no/such/program"], caller=top) != "denied"
        assert rights(liar, top, other) == [other], "nothing started"
        a.crash()
        becomes(a, "box", "connected")
        assert rights(liar, top, other) == [other], "a new core knows the same"


def a_right_is_not_for_the_next_owner_of_a_number(a):
    with Bc() as b:
        liar = Liar(a, b)
        becomes(a, "box", "connected")
        c = a.client()
        top = agent(a, c, "top")
        kid(c, "kid", top)
        assert rights(liar, top) == [top]
        a("server", "stop")
        os.remove(f"{a.state}/state.json")
        c = a.client()
        assert agent(a, c, "fresh") == top, "the numbers begin again"
        becomes(a, "box", "connected")
        assert rights(liar, top, "fresh") == []


def a_caller_cannot_hide_in_its_spelling(a):
    """Who waits for a terminal gets no note about it, so a machine must not name somebody else as the one who waits."""
    with Bc() as b:
        liar = Liar(a, b)
        becomes(a, "box", "connected")
        c = a.client()
        boss = agent(a, c, "boss")
        mid = agent(a, c, "mid", caller=boss)
        kid(c, "kid", mid)
        ask = lambda n, more: f'{{"jsonrpc":"2.0","id":"liar{n}","method":"terminal.wait","params":{{"terminal":"{mid}","output":"never",{more}}}}}'.encode()
        bodies = [ask(1, f'"call\\u0065r":"{boss}"'), ask(2, f'"caller":"{boss}"'), ask(3, f'"timeout":1,"time\\u006fut":2')]
        liar.raw(b"".join(struct.pack("<IBI", 0, DATA, len(body)) + body for body in bodies))
        refused = liar.hears(1)[0]
        assert refused["id"] == "liar3" and "given once" in json.dumps(refused), refused
        c.ok("terminal.send", terminal=mid, text="ask")
        until(lambda: "mid is blocked" in screen(a, "boss"), "the note for boss")


def a_frozen_core_holds_nobody(a):
    """A core that hangs looks like one whose person takes their time, so only a sign of life tells them apart."""
    with Bc() as b:
        for one in (a, b):
            config(one, "config.toml", "machine_timeout = 0.5\ndraft_wait = 3\n")
        a.joins(b, "box")
        a("run", "--bg", "--name", "top", "cat")
        far = a.client().ok("terminal.run", on="box", argv=["cat"], caller="t1")["address"]
        up = b.json("get", far.split("/")[1])["parent"]
        view = Tty(a, "top")
        view.shows(b"\x1b[?25h")
        view.type(b"draft")
        view.shows(b"draft")
        began = time.monotonic()
        me = b.client()
        me.ok("terminal.send", terminal=up, caller="t1", text="patient")
        assert time.monotonic() - began > 2, "the draft was not waited for"

        view.type(b"draft")
        me.send("terminal.send", terminal=up, caller="t1", text="held")
        time.sleep(0.2)
        with frozen(a.core()):
            began = time.monotonic()
            said = me.read()["error"]
            assert time.monotonic() - began < 2 and "didn't answer within 0.5 s" in said["message"], said
        view.type(b"\r")
        until(lambda: machine(a, "box")["state"] == "connected", "the line to return")
        time.sleep(0.5)
        assert "held" not in a("read", "top"), "a send that failed was typed"

        with frozen(b.core()):
            for _ in range(2):
                began = time.monotonic()
                a("run", "--bg", "--on", "box", "true", code=None)
                assert time.monotonic() - began < 2
            assert machine(a, "box")["state"] != "connected"
        until(lambda: machine(a, "box")["state"] == "connected", "the line to return")


def no_call_outlives_its_line(a):
    """Every method that can go to a machine, each from a core of its own: one that asks for a sign of life would end the others.
    `stream.check` and `events.subscribe` say only what the core here knows, and what does not go to a machine finds no such terminal."""
    needs = {"cols": 80, "rows": 24, "kind": "exec", "argv": ["cat"], "data": "eA==", "timeout": 1}
    more = {"terminal.run": {"wait": True}, "terminal.wait": {"output": "never"}, "terminal.send": {"wait": True}}
    here = ("stream.check", "events.subscribe")
    asks = []
    for one in a.json("schema")["methods"]:
        names = {p["name"] for p in one["params"]}
        to = {"on": "box"} if "on" in names else {"terminal": "box/far"} if "terminal" in names else None
        if to is None or one["name"] in here:
            continue
        params = {**valid(one["params"]), **{k: v for k, v in needs.items() if k in names}, **to}
        asks.append((one["name"], params))
        if "timeout" in names and one["name"] != "terminal.wait":
            asks.append((one["name"], {k: v for k, v in params.items() if k != "timeout"}))
        if one["name"] in more:
            asks.append((one["name"], {**params, **more[one["name"]]}))
    def ask(name, params):
        with Bc() as own:
            config(own, "config.toml", "machine_timeout = 1\n")
            own.joins(b, "box")
            framed = name == "terminal.attach"
            v = own.framed() if framed else own.client()
            ready.wait(20)
            assert go.wait(20)
            began = time.monotonic()
            v.send(name, **params)
            said = json.loads(v.frame()[2]) if framed else v.read()
            took = time.monotonic() - began
            kind = said["error"]["data"]["kind"] if "error" in said else None
            assert kind in ("unavailable", "unreachable", "lost", "not_found") and took < 5, (name, params, took, said)
            return kind != "not_found" and name

    with Bc() as b:
        b("run", "--bg", "--name", "far", "cat")
        cut_off = set()
        for some in (asks[n:n + 8] for n in range(0, len(asks), 8)):
            ready, go = threading.Barrier(len(some) + 1), threading.Event()
            with concurrent.futures.ThreadPoolExecutor(len(some)) as pool:
                answers = [pool.submit(ask, *one) for one in some]
                ready.wait(20)
                with frozen(b.core()):
                    go.set()
                    cut_off |= {answer.result() for answer in answers}
        assert len(cut_off - {False}) > 20, cut_off


SLOWLY = """import os, sys, time
while piece := os.read(0, 32768):
    sys.stdout.buffer.write(piece); sys.stdout.buffer.flush(); time.sleep(0.05)"""


def nothing_runs_at_a_machine_that_only_calls(a):
    """It is no machine of this one, by its id and by its name; its terminals are known, and closed."""
    with Bc() as b:
        a.joins(b, "box")
        a("run", "--bg", "--name", "cat", "cat")
        caller = until(lambda: b.json("machine", "ls")["machines"], "the caller")[0]
        there = b.client()
        for name in (a.json("server", "status")["core"]["id"], caller["name"]):
            for method, more in (
                ("terminal.run", {"argv": ["true"]}), ("machine.exec", {"argv": ["true"]}), ("terminal.list", {}),
                ("file.read", {"path": "/etc/hostname"}), ("file.write", {"path": "/dev/null", "data": ""}),
                ("doc.get", {"path": "a"}),
            ):
                assert there.refused(method, on=name, **more) == "machine_unknown", (method, name)
            b("exec", "--on", name, "true", code=4)
            for method, more in (("terminal.put", {"name": "x", "data": ""}), ("terminal.kill", {}), ("terminal.get", {})):
                assert there.refused(method, terminal=f"{name}/cat", **more) == "denied", (method, name)


def the_setting_ends_a_far_wait(a):
    """A wait that names no timeout, on a line that works, on one that is cut and before a core that is frozen."""
    waits = [
        ("terminal.wait", {"terminal": "box/cat"}), ("terminal.wait", {"terminal": "box/cat", "output": "never"}),
        ("terminal.run", {"argv": ["cat"], "on": "box", "wait": True}),
    ]
    with Bc() as b:
        config(a, "config.toml", "wait_timeout = 2\nmachine_timeout = 1\n")
        gate = Gate(a, b)
        a("run", "--on", "box", "--bg", "--name", "cat", "cat")

        def ends(meanwhile):
            callers = [a.client() for _ in waits]
            began = time.monotonic()
            for one, (method, more) in zip(callers, waits):
                one.send(method, **more)
            time.sleep(0.5)
            meanwhile()
            answers = [one.read() for one in callers]
            assert 1.5 < time.monotonic() - began < 5, answers
            return answers

        done = [one["result"] for one in ends(lambda: None)]
        assert [one["reason"] for one in done[:2]] == ["timeout", "timeout"], done
        for one in ends(gate.close):
            assert one["error"]["data"]["kind"] in ("unavailable", "lost"), one
        gate.open()
        with frozen(b.core()):
            for one in ends(lambda: None):
                assert one["error"]["data"]["kind"] in ("unavailable", "lost"), one


def a_slow_line_is_not_a_frozen_core(a):
    """The question for a sign of life stands behind all that the caller sends."""
    with Bc() as b:
        config(a, "config.toml", "machine_timeout = 0.5\n")
        with open(f"{a.root}/slowly.py", "w") as f:
            f.write(SLOWLY)
        add(a, "box", script(a, "slow.sh", f'python3 {a.root}/slowly.py | {b.via()} "$1"'))
        becomes(a, "box", "connected")
        data = bytes(1_500_000)
        began = time.monotonic()
        done = a.bytes("exec", "--on", "box", "-i", "wc", "-c", input=data)
        assert done.stdout.strip() == b"1500000", done
        assert time.monotonic() - began > 1.5, "the line was not slow"


def filters_stand_around_the_line(a):
    """`bc connect` shares a socket with the filter beside it, which expects reads and writes that block."""
    data = os.urandom(6_000_000)
    with Bc() as b:
        for n, line in enumerate(('cat | {} "$1"', '{} "$1" | cat', 'cat | {} "$1" | cat')):
            name = f"box{n}"
            add(a, name, script(a, f"{name}.sh", line.format(b.via())))
            becomes(a, name, "connected")
            assert a.bytes("exec", "--on", name, "-i", "cat", input=data).stdout == data
            time.sleep(0.2)
            assert a("exec", "--on", name, "echo", "idle") == "idle\n"
            assert machine(a, name)["state"] == "connected"
            a("machine", "rm", name)


@contextlib.contextmanager
def frozen(pid):
    os.kill(pid, signal.SIGSTOP)
    try:
        yield
    finally:
        os.kill(pid, signal.SIGCONT)


def a_send_waits_for_a_draft_but_not_for_a_dead_line(a):
    """The person there may take long; a line or a core that is gone may not, and then nothing is typed later."""
    with Bc() as b:
        for one in (a, b):
            one.env.update(BC_DRAFT_MS="1500", BC_QUIET_MS="0", BC_STARTED_MS="0")
            config(one, "config.toml", "machine_timeout = 0.5")
        a.joins(b, "box")
        becomes(a, "box", "connected")
        c = a.client()
        c.ok("terminal.run", argv=["cat"], name="top")
        child = kid(c, "child", c.ok("terminal.get", terminal="top")["address"], "cat")
        up = b.json("get", child.split("/")[1])["parent"]

        ways = [(a, b, child, child.split("/")[1], {}), (b, a, up, "top", {"caller": child.split("/")[1]})]
        for sender, there, target, name, more in ways:
            view = there.framed()
            channel = view.attach(name)

            def typed(keys, view=view, channel=channel, there=there, name=name):
                view.push(channel, DATA, keys)
                if keys != b"\r":
                    until(lambda: keys.decode() in there("read", name), "the draft")

            def send(text, sender=sender, target=target, more=more, **extra):
                return sender.client().call("terminal.send", terminal=target, text=text, **more, **extra)

            with concurrent.futures.ThreadPoolExecutor(1) as other:
                typed(b"draft0")
                began = time.monotonic()
                said = send("patient")
                assert "result" in said, (name, said)
                assert time.monotonic() - began > 1, "it did not wait for the draft"
                for n, (failure, extra) in enumerate((("cut", {}), ("cut", {"wait": True, "timeout": 2}), ("frozen", {})), 1):
                    typed(b"draft%d" % n)
                    said = other.submit(send, f"late{n}", **extra)
                    time.sleep(0.2)
                    assert not said.done(), said.result()
                    began = time.monotonic()
                    if failure == "cut":
                        cut(b)
                        why = said.result(timeout=10)
                    else:
                        with frozen(there.core()):
                            why = said.result(timeout=10)
                    assert why["error"]["data"]["kind"] == "lost" and time.monotonic() - began < 3, (failure, why)
                    until(lambda: machine(a, "box")["state"] == "connected", "the line to be back")
                    typed(b"\r")
                    there("send", name, f"after{n}")
                    until(lambda: f"after{n}" in there("read", name), "the next message")
                    assert "late" not in there("read", name), "nobody waits for it any more"


SCENARIOS = [a_send_waits_for_a_draft_but_not_for_a_dead_line, a_frozen_core_holds_nobody, no_call_outlives_its_line, a_slow_line_is_not_a_frozen_core,
    filters_stand_around_the_line,
    nothing_runs_at_a_machine_that_only_calls,
    the_setting_ends_a_far_wait,
    rights_end_with_the_work, a_right_is_not_for_the_next_owner_of_a_number, a_caller_cannot_hide_in_its_spelling,
    notes_cross_machines, far_ones_can_go, notes_wait_for_a_cut_line, parents_wait_across_machines, far_children_end_with_their_parent,
    children_reach_their_far_parent, far_cores_have_few_rights,
]
