"""What bc does with too much, with nonsense and after a crash."""
import json
import os
import signal
import socket
import sys
import threading
import time

from harness import Client, cpu_s, descriptors, limit_descriptors, linux_only, memory_mb, switches, until

MB = 1024 * 1024
SAVE_GAP_S = 0.5


def oversized_run_is_refused(bc):
    """The request fits in a line, but the frame for the holder adds the environment to it."""
    c, core = bc.client(), bc.core()
    big = "x" * (16 * MB - 200)
    assert c.refused("terminal.run", argv=["echo", big]) == "invalid_params"
    assert c.refused("terminal.run", argv=["echo"], env={"BIG": big}) == "invalid_params"
    assert c.ok("terminal.list", all=True)["terminals"] == []
    assert bc.core() == core


def refused_requests_change_nothing(bc):
    c = bc.client()
    for bad in ({"wait": "yes"}, {"caller": 3}, {"timeout": "soon"}):
        assert c.refused("terminal.run", argv=["sleep", "60"], **bad) == "invalid_params", bad
    assert c.refused("terminal.run", argv=["sleep", "60"], timeout=-1) == "invalid_params"
    assert c.ok("terminal.list", all=True)["terminals"] == []
    assert c.ok("terminal.run", argv=["cat"], name="cat")["address"] == "t1"
    assert c.refused("terminal.send", terminal="cat", text="wrong", wait="yes") == "invalid_params"
    assert c.refused("terminal.send", terminal="cat", text="wrong", wait=True, timeout=-1) == "invalid_params"
    c.ok("terminal.send", terminal="cat", text="right")
    bc.reads("cat", "right\nright")
    assert "wrong" not in bc("read", "cat")


def finished_terminals_go_in_time(bc):
    """Nothing but the clock wakes the core for it. A live parent sees the end of its child first, however late."""
    bc.env["BC_RETAIN_MS"] = "300"
    bc("server", "start")
    c = bc.client()
    parent = c.ok("terminal.run", argv=["cat"])["address"]
    child = c.ok("terminal.run", argv=["true"], parent=parent)["address"]
    alone = c.ok("terminal.run", argv=["true"])["address"]

    def known():
        return {one["info"]["address"] for one in json.loads(bc.saved())["terminals"]}

    until(lambda: alone in known(), "the record")
    until(lambda: alone not in known(), "the record to go without a request")
    time.sleep(0.5)
    assert known() == {parent, child}, "the parent has not seen the end of its child"
    assert c.ok("terminal.wait", terminal=child, caller=parent)["reason"] == "exit"
    until(lambda: known() == {parent}, "the child to go after its parent saw it")
    assert not os.path.exists(f"{bc.state}/texts/{child}")
    idle = cpu_s(bc.core())
    time.sleep(1)
    assert cpu_s(bc.core()) - idle < 0.05, "the core has nothing to do"


def status_survives_a_crash(bc):
    """The report is older than the output the holder keeps, so only the record can know it."""
    bc("run", "--bg", "--name", "ask", "sh", "-c", r"""
        printf '\033]7501;state=working\033\\\033]2;first\033\\'
        read x
        printf '\033]7501;state=blocked\033\\\033]2;second\033\\'
        while [ ! -e "$1" ]; do sleep 0.02; done
        yes filler | head -c 3000000
        echo ready
        read y""", "sh", f"{bc.root}/gate")
    until(lambda: '"state":"working"' in bc.saved(), "the first status to be saved")
    bc("send", "ask", "go")
    until(lambda: '"state":"blocked"' in bc.saved(), "the second status to be saved")
    open(f"{bc.root}/gate", "w").close()
    bc.reads("ask", "ready")
    until(lambda: json.loads(bc.saved())["terminals"][0]["seen"] > 3000000 * 8 // 7 - 1048576,
          "the record to follow the output, or a new core cannot know that no report was in it")
    before = bc.json("get", "ask")
    bc.crash()
    after = bc.json("get", "ask")
    for fact in ("status", "title", "turn", "reported"):
        assert after[fact] == before[fact], (fact, before, after)
    assert after["title"] == "second"
    assert "blocked" in bc("send", "ask", "x", code=9)


def title_loop_does_not_write_each_time(bc):
    bc("run", "--bg", "--name", "loop", "sh", "-c", r"""
        i=0; while [ $i -lt 20000 ]; do printf '\033]2;title %s\033\\' $i; i=$((i+1)); [ $((i % 100)) = 0 ] && sleep 0.01; done
        exec sleep 60""")
    began, writes = time.monotonic(), set()
    path = f"{bc.state}/state.json"

    def last_title():
        writes.add(os.stat(path).st_mtime_ns)
        return "title 19999" in bc.saved()

    until(last_title, "the last title to be saved")
    most = (time.monotonic() - began) / SAVE_GAP_S + 3
    assert len(writes) <= most, (len(writes), most)


def damaged_lines_do_nothing(bc):
    c = bc.client()
    c.ok("terminal.run", argv=["cat"], name="cat")
    kill = b'{"id":1,"method":"terminal.kill","params":{"terminal":"cat"}'
    for line in (kill, kill + b"} trailing", kill + b"}{}", kill + b',"x":' + b"[" * 500 + b"]" * 500 + b"}", b"[" + kill + b"}]", b"3", b"",
                 kill + b',"x":"\xff"}', kill.replace(b'"id":1', b'"id":{}') + b"}", kill[:-1].replace(b'{"terminal"', b'["terminal"')):
        c.raw(line)
        assert c.read()["error"]["code"] in (-32700, -32600, -32602), line[:80]
    assert c.ok("terminal.get", terminal="cat")["state"] == "live"


def reader_that_stops_costs_little(bc):
    c, other = bc.client(), bc.client()
    c.ok("terminal.run", argv=["cat"], name="cat")
    c.ok("terminal.label", terminal="cat", labels={"big": "x" * 100000})
    core = bc.core()
    before = memory_mb(core)
    asked = 1000
    c.sock.sendall(b"".join(b'{"id":%d,"method":"terminal.get","params":{"terminal":"cat"}}\n' % i for i in range(asked)))
    other.ok("server.status")
    grown = memory_mb(core) - before
    assert grown < 40, grown
    c.sock.shutdown(socket.SHUT_WR)
    for i in range(asked):
        assert c.read()["id"] == i
    assert c.lines.readline() == b""


def records_stay_loadable(bc):
    c = bc.client()
    big = "x" * 5 * MB
    for i in range(8):
        c.ok("terminal.run", argv=["true"], name=f"old{i}", wait=True)
        c.ok("terminal.label", terminal=f"old{i}", labels={"big": big})
    names = {t["name"] for t in c.ok("terminal.list", all=True)["terminals"]}
    assert "old7" in names and "old0" not in names, names
    for i in range(8):
        c.ok("terminal.run", argv=["sleep", "60"], name=f"live{i}")
    said = [c.call("terminal.label", terminal=f"live{i}", labels={"big": big}) for i in range(8)]
    assert "result" in said[0] and said[-1]["error"]["data"]["kind"] == "unavailable"
    before = {t["address"] for t in c.ok("terminal.list", all=True)["terminals"]}
    bc.crash()
    after = {t["address"] for t in bc.json("ls", "--all")["terminals"]}
    assert after == before


@linux_only("nobody sets the limits of another process there")
def no_descriptors_left(bc):
    first = bc.client()
    core, holder = bc.core(), bc.holder()
    settled = descriptors(core)
    limit_descriptors(core, settled + 2)
    crowd = [Client(f"{bc.run}/core.sock") for _ in range(6)]
    until(lambda: descriptors(core) >= settled + 1, "the core to fill up")
    limit_descriptors(holder, descriptors(holder))
    stranger = socket.socket(socket.AF_UNIX)
    stranger.connect(f"{bc.run}/holder.sock")
    first.ok("server.status")
    before = cpu_s(core), cpu_s(holder)
    time.sleep(1)
    spent = cpu_s(core) - before[0], cpu_s(holder) - before[1]
    assert max(spent) < 0.2, spent
    first.ok("server.status")
    stranger.close()
    for one in crowd[:5]:
        one.close()
    assert crowd[5].ok("server.status")["pid"] == core


def finished_terminals_are_bounded(bc):
    c = bc.client()
    core, holder = bc.core(), bc.holder()
    for first in range(0, 520, 40):
        size = {"size": {"rows": 24, "cols": 80}} if first == 480 else {}
        for i in range(first, first + 40):
            c.send("terminal.run", argv=["seq", "-f", f"run {i} line %g", "2000"], wait=True, **size)
        for i in range(40):
            assert c.read()["result"]["exit_code"] == 0
    kept = lambda: [t["address"] for t in c.ok("terminal.list", all=True)["terminals"]]
    until(lambda: len(kept()) == 500, "the save that drops the oldest terminals")
    assert "t520" in kept()
    until(lambda: len(os.listdir(f"{bc.state}/finished")) == 500, "the texts of dropped terminals to go")
    until(lambda: memory_mb(core) < 30, "the memory of the finished screens to go back")
    assert memory_mb(holder) < 50
    texts = {t: bc("read", t, "--lines", "5000") for t in ("t480", "t520")}
    for t, text in texts.items():
        run = f"run {int(t[1:]) - 1} line"
        assert text.startswith(f"{run} 1\n") and f"{run} 2000" in text, text[:80]
    bc.crash()
    assert {t: bc("read", t, "--lines", "5000") for t in texts} == texts
    assert bc("read", "t480").strip().startswith("run 479 line 188")
    assert bc("read", "t520").strip().startswith("run 519 line 197")


def many_busy_terminals_do_not_all_get_their_history_at_once(bc):
    c, core = bc.client(), bc.core()
    print_slowly = "i=0; while [ $i -lt 30 ]; do seq 500; i=$((i+1)); sleep 0.05; done"
    for _ in range(40):
        c.send("terminal.run", argv=["sh", "-c", print_slowly], wait=True)
    for _ in range(40):
        assert c.read()["result"]["exit_code"] == 0
    peak = memory_mb(core, "VmHWM")
    assert peak < 140, peak
    assert bc("read", "t40", "--lines", "501").split()[-501:] == ["500"] + [str(n) for n in range(1, 501)]


def a_restart_draws_no_screens_at_once(bc):
    lines = [str(line) for line in range(1, 2001)]
    for n in range(40):
        bc("run", "--bg", "--name", f"n{n}", "--", "sh", "-c", "seq 2000; exec sleep 60")
        until(lambda: bc("read", f"n{n}", "--lines", "3000").split() == lines, "the lines")
    bc("server", "restart")
    assert bc("read", "n7", "--lines", "3000").split() == lines
    until(lambda: memory_mb(bc.core()) < 20, "the new core to rest")
    peak = memory_mb(bc.core(), "VmHWM")
    assert peak < 40, peak
    assert bc("read", "n39", "--lines", "3000").split() == lines


def silent_terminals_cost_little(bc):
    c, core, holder = bc.client(), bc.core(), bc.holder()
    before = memory_mb(core), memory_mb(holder)
    for _ in range(40):
        c.ok("terminal.run", argv=["sleep", "60"])
    grown = memory_mb(core) - before[0], memory_mb(holder) - before[1]
    assert max(grown) < 8, grown


def silent_terminals_cost_little_after_long_outputs(bc):
    c = bc.client()
    for _ in range(4):
        for _ in range(40):
            c.send("terminal.run", argv=["seq", "2000"], wait=True)
        for _ in range(40):
            assert c.read()["result"]["exit_code"] == 0
    for _ in range(40):
        c.ok("terminal.run", argv=["sleep", "60"])
    until(lambda: memory_mb(bc.core()) < 20, "the screens to take only what they show")


def output_nobody_looks_at_costs_little(bc):
    c = bc.client()
    os.mkdir(done := f"{bc.root}/done")
    for n in range(40):
        c.ok("terminal.run", name=f"n{n}", argv=["sh", "-c", f"seq 2000; mkdir {done}/{n}; exec sleep 60"])
    until(lambda: len(os.listdir(done)) == 40, "the outputs")
    time.sleep(0.5)
    assert memory_mb(bc.core()) < 20
    lines = [f"{line}" for line in range(1, 2001)]
    for n in range(40):
        assert c.ok("terminal.read", terminal=f"n{n}", lines=10000)["text"].split() == lines
    until(lambda: memory_mb(bc.core()) < 20, "the memory after the reads")
    for n in range(40):
        viewer = bc.framed()
        viewer.shows(viewer.attach(f"n{n}"), b"2000")
        viewer.close()
    until(lambda: memory_mb(bc.core()) < 20, "the memory after the viewers")
    for n in range(40):
        assert c.ok("terminal.read", terminal=f"n{n}", lines=10000)["text"].split() == lines


def finished_terminals_are_no_work(bc):
    c = bc.client()
    for _ in range(100):
        c.send("terminal.run", argv=["seq", "2000"], wait=True)
    for _ in range(100):
        assert c.read()["result"]["exit_code"] == 0
    sleeps = lambda: switches(bc.core())
    before = sleeps()
    time.sleep(1.5)
    assert sleeps() - before < 50, sleeps() - before


UNSEEN = r"""
import os, tty
tty.setraw(0)
def told(end):
    got = b""
    while not got.endswith(end): got += os.read(0, 1)
    os.write(1, b"\x1b]2;%s\x07" % got.replace(b"\x1b", b"").replace(b"\n", b"^"))
lines = b"".join(b"line %d\r\n" % n for n in range(900))
os.write(1, lines + b"here\x1b[6n"); told(b"R")
os.read(0, 1); os.write(1, b"\x1b[?2004h" + lines + b"last"); told(b"201~")
os.read(0, 1); os.write(1, lines + b"over")
os.read(0, 1)
"""


def output_nobody_looks_at_counts_at_once(bc):
    """It is drawn only when somebody looks. Answers, titles, waits and pastes do not wait for that, and it is not lost."""
    c, w = bc.client(), bc.client()
    rows = c.ok("terminal.run", argv=[sys.executable, "-c", UNSEEN], name="p")["rows"]

    def title(text):
        until(lambda: c.ok("terminal.get", terminal="p")["title"] == text, f"the title {text}")

    def brings(last, method, **params):
        w.send("terminal.wait", terminal="p", output=last)
        c.ok("server.status")
        c.ok(method, terminal="p", **params)
        assert w.read()["result"]["reason"] == "output"

    title(f"[{rows};5R")
    brings("last", "terminal.keys", keys=["x"])
    brings("over", "terminal.send", text="a\nb")
    title("[200~a^b[201~")
    bc.crash()
    bc("server", "restart")
    c = bc.client()
    said = c.ok("terminal.read", terminal="p", lines=10000)
    lines = [f"line {n}" for n in range(900)]
    assert said["complete"] and said["text"].split("\n") == [*lines, "here" + lines[0], *lines[1:], "last" + lines[0], *lines[1:], "over"]


def a_holder_keeps_nothing_of_long_outputs(bc):
    c, holder = bc.client(), bc.holder()
    for _ in range(3):
        for _ in range(40):
            c.send("terminal.run", argv=["seq", "60000"], wait=True)
        for _ in range(40):
            assert c.read()["result"]["exit_code"] == 0
    until(lambda: memory_mb(holder) < 12, "the memory of the outputs to go back")


def a_large_put_leaves_no_memory_behind(bc):
    path = f"{bc.root}/large"
    with open(path, "w") as f:
        f.write("0123456789abcde\n" * (8 << 16))
    bc("run", "--bg", "--name", "p", "sleep", "1000")
    for _ in range(5):
        bc("put", "p", path)
    until(lambda: memory_mb(bc.core()) < 20, "the memory of the requests to go back")


def sends_do_not_mix(bc):
    c = bc.client()
    c.ok("terminal.run", argv=["cat"], name="cat")
    for text in ("one", "two", "three"):
        c.send("terminal.send", terminal="cat", text=text)
    for _ in range(3):
        assert c.read()["result"] == {"ok": True}
    bc.reads("cat", "one\none\ntwo\ntwo\nthree\nthree")


def half_closed_client_gets_its_answer(bc):
    c = bc.client()
    c.ok("terminal.run", argv=["sh", "-c", "read x; exit 7"], name="p")
    c.send("terminal.wait", terminal="p")
    c.sock.shutdown(socket.SHUT_WR)
    bc.client().ok("terminal.send", terminal="p", text="go")
    assert c.read()["result"]["exit_code"] == 7
    assert c.lines.readline() == b"", "the core closes it afterwards"


def bad_params_are_usage_errors(bc):
    c = bc.client()
    c.ok("terminal.run", argv=["cat"], name="cat")
    assert c.refused("terminal.wait", terminal="cat", timeout=-0.5) == "invalid_params"
    c.raw(b'{"id":2,"method":"terminal.wait","params":{"terminal":"cat","timeout":1e999}}')
    assert "error" in c.read()
    c.next = 2
    for method in ("get", "read", "wait", "kill", "rm"):
        assert c.refused(f"terminal.{method}") == "invalid_params", method
    assert c.refused("terminal.get", terminal="t99") == "not_found"


def damaged_state_is_repaired(bc):
    bc("run", "true")
    bc("run", "--bg", "--name", "cat", "cat")
    bc("server", "status")
    until(lambda: '"finished"' in bc.saved(), "the state")
    path = f"{bc.state}/state.json"
    bc.crash()
    state = json.loads(bc.saved())
    state["next"] = 1
    state["terminals"].append(state["terminals"][0])
    with open(path, "w") as f:
        json.dump(state, f)
    assert [t["address"] for t in bc.json("ls", "--all")["terminals"]] == ["t1", "t2"]
    assert bc.json("run", "--bg", "true")["address"] == "t3"


def input_nobody_reads_is_refused(bc):
    c, core = bc.client(), bc.core()
    c.ok("terminal.run", argv=["sh", "-c", "stty raw -echo; echo ready; exec sleep 60"], name="deaf")
    bc.reads("deaf", "ready")
    said = [c.call("terminal.send", terminal="deaf", text="x" * MB) for _ in range(20)]
    assert "result" in said[0] and said[-1]["error"]["data"]["kind"] == "busy"
    assert c.ok("terminal.get", terminal="deaf")["state"] == "live"
    assert bc.core() == core


def a_core_that_hangs_does_not_fill_the_holder(bc):
    bc("run", "--bg", "--name", "quiet", "cat")
    core, holder, program = bc.core(), bc.holder(), bc.json("get", "quiet")["pid"]
    os.kill(core, signal.SIGSTOP)
    try:
        before = memory_mb(holder)
        os.kill(core, signal.SIGCONT)
        for n in range(4):
            bc("run", "--bg", "--name", f"flood{n}", "sh", "-c", "yes 'a line that fills the memory'")
        os.kill(core, signal.SIGSTOP)
        time.sleep(1.5)
        used = cpu_s(holder)
        time.sleep(0.5)
        assert memory_mb(holder) - before < 40, (before, memory_mb(holder))
        assert cpu_s(holder) - used < 0.1, "it reads what nobody takes"
    finally:
        os.kill(core, signal.SIGCONT)
    for n in range(4):
        assert bc.json("kill", f"flood{n}")["state"] == "finished"
    bc("send", "quiet", "still here")
    bc.reads("quiet", "still here\nstill here")
    assert bc.json("get", "quiet")["pid"] == program


def no_output_holds_the_core_up(bc):
    """A letter and an order to repeat it 65535 times: few bytes and much work, now and in the replay of the next core."""
    def longest_answer(rounds=5):
        worst = 0
        for _ in range(rounds):
            began = time.monotonic()
            bc("ls")
            worst = max(worst, time.monotonic() - began)
        return worst

    with open(f"{bc.root}/costly", "wb") as f:
        f.write(b"a\x1b[65535b" * 40_000)
    bc("run", "--bg", "--name", "other", "cat")
    bc("run", "--bg", "--name", "costly", "sh", "-c", f"cat {bc.root}/costly; exec sleep 60")
    assert (took := longest_answer()) < 1, took
    core = bc.core()
    time.sleep(1)
    assert memory_mb(core) < 100, memory_mb(core)
    bc("send", "other", "still here")
    bc.reads("other", "still here\nstill here")
    bc.crash()
    assert (took := longest_answer()) < 2, took
    bc("send", "other", "and here")
    bc.reads("other", "and here\nand here")
    began = time.monotonic()
    assert bc.json("kill", "costly")["reason"] == "killed"
    assert time.monotonic() - began < 4


def costly_sequences_leave_time_for_a_whole_talk(bc):
    """On the largest screen each new line at its top costs many milliseconds. Ten questions of a client do not wait for ten of them."""
    c = bc.client()
    pour = "echo ready; read go; i=0; while [ $i -lt 1000 ]; do printf '\\033[H\\033[L'; i=$((i+1)); done; exec sleep 60"
    c.ok("terminal.run", argv=["sh", "-c", pour], name="costly", size={"rows": 4096, "cols": 4096})
    bc.reads("costly", "ready")
    bc("send", "costly", "go")
    talks = []
    for _ in range(9):
        began = time.monotonic()
        for _ in range(10):
            c.ok("terminal.list")
        talks.append(time.monotonic() - began)
    assert sorted(talks)[4] < 0.05, talks


def the_end_of_costly_output_is_drawn(bc):
    """The program ends long before its output is drawn. Its end is told after the last of it."""
    with open(f"{bc.root}/costly", "wb") as f:
        f.write(b"a\x1b[65535b" * 500 + b"\x1b[H\x1b[2Jthe last line")
    bc("run", "--bg", "--name", "costly", "cat", f"{bc.root}/costly")
    assert bc.json("wait", "costly", "--timeout", "15")["exit_code"] == 0
    assert "the last line" in bc("read", "costly")


def many_waits_do_not_hold_the_core_up(bc):
    """Each of 32 connections waits for as many answers as it may, and then asks for as many again."""
    bc("run", "--bg", "--name", "mine", "cat")
    c = bc.client()
    socks = []
    for _ in range(32):
        s = socket.socket(socket.AF_UNIX)
        s.connect(f"{bc.run}/core.sock")
        socks.append(s)
    for first in (0, 1024):
        asks = b"".join(
            json.dumps({"jsonrpc": "2.0", "id": first + n, "method": "terminal.wait", "params": {"terminal": "mine", "output": "never"}}).encode() + b"\n"
            for n in range(1024)
        )
        pours = [threading.Thread(target=s.sendall, args=(asks,)) for s in socks]
        for one in pours:
            one.start()
        worst, end = 0, time.monotonic() + 1
        while time.monotonic() < end or any(one.is_alive() for one in pours):
            began = time.monotonic()
            c.ok("terminal.get", terminal="mine")
            worst = max(worst, time.monotonic() - began)
        assert worst < 0.7, worst
    for s in socks:
        s.settimeout(5)
        assert b"already waits for 1024 answers" in s.recv(4096)
        s.close()


SCENARIOS = [
    many_waits_do_not_hold_the_core_up,
    no_output_holds_the_core_up, the_end_of_costly_output_is_drawn,
    costly_sequences_leave_time_for_a_whole_talk,
    finished_terminals_go_in_time, a_core_that_hangs_does_not_fill_the_holder,
    oversized_run_is_refused, refused_requests_change_nothing, status_survives_a_crash, title_loop_does_not_write_each_time,
    damaged_lines_do_nothing, reader_that_stops_costs_little, records_stay_loadable, no_descriptors_left,
    finished_terminals_are_bounded, many_busy_terminals_do_not_all_get_their_history_at_once, a_restart_draws_no_screens_at_once,
    silent_terminals_cost_little,
    silent_terminals_cost_little_after_long_outputs,
    output_nobody_looks_at_costs_little, finished_terminals_are_no_work, output_nobody_looks_at_counts_at_once,
    a_holder_keeps_nothing_of_long_outputs, a_large_put_leaves_no_memory_behind, sends_do_not_mix,
    half_closed_client_gets_its_answer, bad_params_are_usage_errors,
    damaged_state_is_repaired, input_nobody_reads_is_refused,
]
