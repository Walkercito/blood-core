"""Spaces: cores that reach each other without ssh. Each scenario has a network of its own that no other computer sees."""
import json
import os
import signal
import socket
import subprocess
import sys
import time

from e2e_disk import no_file_changes, own_clerks
from e2e_families import agent
from e2e_streams import far_ends_reach_here, free_port, ports_forward, programs_stream, started, streams
from e2e_viewers import Tty
from harness import BC, Bc, alive, learn, linux_only, until

NET = "ip link set lo up && ip link add d0 type dummy && ip addr add 10.9.0.1/24 dev d0 && ip link set d0 up"
NAMES = "mount -t tmpfs none /run && printf '127.0.0.1 localhost\\n10.9.0.1 relay.test\\n' > /run/hosts && mount --bind /run/hosts /etc/hosts"


CODES = {"usage": 2, "not_found": 3, "machine_unknown": 4, "unavailable": 5, "invalid_params": 6, "blocked": 9}


def refused(bc, *args, env=None):
    at = 2 if args[0] == "file" else 1
    done = subprocess.run([BC, *args[:at], "--json", *args[at:]], capture_output=True, text=True, timeout=20, env={**bc.env, **(env or {})})
    assert done.returncode, (args, done.stdout[-500:])
    why = json.loads(done.stderr)["error"]
    assert done.returncode == CODES.get(why["kind"], 1), (args, done.returncode, why)
    return why


def found(bc, name, own):
    key = f"{bc.root}/{name}.key"
    made = bc.json("space", "new", name, "--as", own, "--recovery-out", key)
    assert made["recovery_out"] == key and os.stat(key).st_mode & 0o777 == 0o600, made
    with open(key) as f:
        return key, f.read().strip()


def joins(host, guest, own, *rights):
    invite = host.bytes("space", "invite", *rights).stdout
    done = guest.bytes("space", "join", "--as", own, input=invite)
    assert done.returncode == 0, done
    assert json.loads(done.stdout)["state"] == "joined"
    until(lambda: member(host, own).get("state") == "connected", f"{own} to be connected")
    return json.loads(invite)["token"]


def member(bc, name):
    return next((m for m in bc.json("machine", "ls")["machines"] if m["name"] == name), {})


def listeners(*bcs):
    """Clients that hear every event from now on."""
    clients = [bc.client() for bc in bcs]
    for client in clients:
        client.ok("events.subscribe")
    return clients


def unheard(secrets, ears):
    """No event that `ears` got until now has a secret in it."""
    events = [told(client) for client in ears]
    assert all(events), "each core had something to tell"
    assert not [s for s in secrets if s in json.dumps(events)], events


def nowhere(secrets, *bcs):
    """No file of a core, and nothing that it says, has a secret in it."""
    for bc in bcs:
        for folder, _, files in os.walk(bc.root):
            for name in files:
                if name.endswith(".key") or not os.path.isfile(f"{folder}/{name}"):
                    continue
                with open(f"{folder}/{name}", "rb") as f:
                    data = f.read()
                for secret in secrets:
                    assert secret.encode() not in data, f"a secret is in {folder}/{name}"
        said = "".join(bc("space", what) for what in ("ls", "log")) + bc("space", "invite", "--list")
        assert not [s for s in secrets if s in said], said


def two_cores_work_together(one):
    with Bc() as two:
        assert refused(one, "space", "new", "home")["kind"] == "usage", "the key needs a place"
        assert refused(one, "space", "ls", "home")["kind"] == "unavailable"
        ears = listeners(one, two)
        key, secret = found(one, "home", "one")
        assert refused(one, "space", "new", "b", "--recovery-out", key)["kind"] == "conflict"
        assert refused(one, "space", "new", "home", "--recovery-out", f"{one.root}/b.key")["kind"] == "conflict"
        assert not os.path.exists(f"{one.root}/b.key"), "the key of a space that was refused stays"
        with open(key) as f:
            assert f.read().strip() == secret

        kept = one.json("space", "invite", "--ttl", "1h")
        assert [i["id"] for i in one.json("space", "invite", "--list")["invites"]] == [kept["id"]]
        one("space", "invite", "--cancel", kept["id"])
        assert one.json("space", "invite", "--list")["invites"] == []
        assert refused(two, "space", "join", "nonsense")["kind"] == "invalid_params"

        news = two.client()
        news.ok("events.subscribe")
        token = joins(one, two, "two", "--gets", "full", "--gives", "full")
        assert heard(news) == ["joined"]
        until(lambda: member(two, "one").get("state") == "connected", "one to be connected")
        assert one.json("space", "ls")["spaces"][0]["members"] == 2
        assert refused(two, "space", "join", token)["kind"] in ("denied", "conflict", "invalid_params"), "an invite is good once"

        two("run", "--bg", "--name", "cat", "cat")
        assert [t["address"] for t in one.json("ls", "--on", "two")["terminals"]] == ["two/t1"]
        one("send", "two/cat", "hello", "--force")
        until(lambda: "hello\nhello" in one("read", "two/cat"), "the echo")
        assert one("exec", "--on", "two", "echo", "from two").strip() == "from two"

        wait = subprocess.Popen([BC, "wait", "two/cat", "--json"], env=one.env, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
        view = Tty(one, "two/cat")
        view.shows(b"hello")
        one("space", "rights", "two", "--gives", "see")
        view.shows(b"taken away")
        assert "hello" in one("read", "two/cat"), "see lets one read"
        follow = one.client()
        assert [t["address"] for t in follow.ok("events.subscribe", on="two")["terminals"]] == ["two/t1"], "see lets one follow"
        assert follow.refused("events.subscribe", on="two", docs=["plan"]) == "denied", "see shows no documents"
        cure = "an admin can change it: bc space rights two --gives full"
        for call in (["send", "two/cat", "no", "--force"], ["keys", "two/cat", "x"], ["exec", "--on", "two", "true"], ["run", "--on", "two", "true"], ["kill", "two/cat"], ["file", "read", "--on", "two", "/etc/hostname"]):
            why = refused(one, *call)
            assert (why["kind"], why["hint"]) == ("denied", cure), (call, why)
        why = subprocess.run([BC, "stream", "--on", "two", "true"], env=one.env, capture_output=True, text=True, timeout=20).stderr
        assert cure in why, why
        assert wait.poll() is None, "a wait needs only see"
        two("kill", "cat")
        said = wait.communicate(timeout=10)
        assert json.loads(said[0])["ended"], said

        unheard([secret, token], ears)
        two.crash()
        two("server", "start")
        until(lambda: member(one, "two").get("state") == "connected", "two after its crash")
        # Just after the crash the old line can still look connected, and a try ends as lost.
        until(lambda: refused(one, "exec", "--on", "two", "true")["kind"] == "denied", "a restart to give no right back")
        one("space", "rights", "two", "--gives", "none")
        until(lambda: member(one, "two").get("state") == "inbound_only", "one to see that it may do nothing there")
        assert one.client().refused("events.subscribe", on="two") == "denied"
        assert refused(one, "read", "two/cat")["kind"] == "denied"
        one("space", "rights", "two", "--gives", "full")
        until(lambda: member(one, "two").get("state") == "connected", "two after its right came back")
        assert one("exec", "--on", "two", "echo", "again").strip() == "again"

        one("machine", "rename", "two", "box")
        until(lambda: member(one, "box").get("state") == "connected", "the member under its new name")
        assert one.json("ls", "--on", "box", "--all")["terminals"][0]["address"] == "box/t1"

        nowhere([secret, token], one, two)
        one("space", "revoke", "box")
        until(lambda: "key revoked" in str(two.json("space", "ls")["sync_error"]), "two to hear that it is out")
        assert "no longer" in member(one, "box")["why"]


def a_member_is_reached_right_after_a_restart(one):
    """The spaces open after the machines. A call that comes before that waits for the line."""
    with Bc() as two:
        found(one, "home", "one")
        joins(one, two, "two", "--gets", "full", "--gives", "full")
        until(lambda: member(one, "two").get("state") == "connected", "two to be connected")
        for _ in range(3):
            one("server", "restart")
            assert one.json("ls", "--on", "two")["terminals"] == []
            assert one("exec", "--on", "two", "echo", "there").strip() == "there"


def a_look_at_a_silent_member_ends_soon(one):
    """It says so and leaves the line alone, and the member answers again when it goes on."""
    with Bc() as two:
        found(one, "home", "one")
        joins(one, two, "two", "--gets", "full", "--gives", "full")
        until(lambda: member(one, "two").get("state") == "connected", "two to be connected")
        two("run", "--bg", "--name", "cat", "cat")
        with open(f"{two.root}/note", "w") as f:
            f.write("there")
        core = two.core()
        os.kill(core, signal.SIGSTOP)
        try:
            for call in (["read", "two/cat"], ["get", "two/cat"], ["file", "read", "--on", "two", f"{two.root}/note"]):
                began = time.monotonic()
                why = refused(one, *call)
                assert why["kind"] == "unavailable" and "does not answer now" in why["message"], (call, why)
                assert time.monotonic() - began < 9, (call, "took long")
            assert member(one, "two")["state"] == "connected", "a look costs the line"
        finally:
            os.kill(core, signal.SIGCONT)
        assert one("file", "read", "--on", "two", f"{two.root}/note") == "there"


def told(client):
    """The events that `client` got until now."""
    asked, news = client.send("server.status"), []
    while (said := client.read()).get("id") != asked:
        news.append(said)
    return news


def heard(client):
    """What the core told `client` about spaces until now."""
    return [n["params"]["data"]["what"] for n in told(client) if n["params"].get("type") == "network"]


def a_space_is_kept_blocked_left_and_recovered(one):
    with Bc() as two, Bc() as six:
        ears = listeners(one, two, six)
        key, secret = found(one, "home", "one")
        joins(one, two, "two", "--gives", "full", "--gets", "full")
        assert refused(one, "space", "invite", "--admin", "on")["kind"] == "invalid_params"
        assert refused(one, "space", "invite", "--gets", "none", "--gives", "none")["kind"] == "invalid_params"
        one("space", "rights", "two", "--admin", "on")
        two("run", "--bg", "--name", "cat", "cat")
        until(lambda: member(two, "one").get("state") == "connected", "one to be connected")

        job = subprocess.Popen([BC, "exec", "--on", "two", "sleep", "60"], env=one.env, stderr=subprocess.PIPE, text=True)
        until(lambda: subprocess.run(["pgrep", "-f", "^sleep 60$"], capture_output=True).stdout, "the program")
        assert two.json("machine", "block", "one")["blocked"]
        assert job.wait(10) == 1, "what a blocked member runs here ends"
        assert member(two, "one")["state"] == "blocked"
        assert refused(two, "exec", "--on", "one", "true")["kind"] in ("denied", "unavailable")
        assert not two.json("machine", "block", "one", "--off")["blocked"]
        until(lambda: member(one, "two").get("state") == "connected", "the line after the block")

        c = one.client()
        c.send("terminal.wait", terminal="two/cat", output="come", timeout=30)
        c.send("terminal.get", terminal="two/cat")
        assert c.read()["result"]["address"] == "two/t1"
        two("machine", "block", "one")
        until(lambda: member(one, "two").get("state") != "connected", "the line to be cut")
        two("send", "cat", "come", "--force")
        two("machine", "block", "one", "--off")
        assert c.read()["result"]["reason"] == "output", "a wait hears what came while its line was gone"

        c.send("terminal.wait", terminal="two/cat", output="never")
        c.send("terminal.get", terminal="two/cat")
        c.read()
        one("machine", "block", "two")
        assert "blocked here" in c.read()["error"]["message"], "nobody waits for a member that is blocked here"
        one("machine", "block", "two", "--off")
        until(lambda: member(one, "two").get("state") == "connected", "the line after the block")

        found(six, "work", "six")
        card = six.json("space", "link")["card"]
        assert one.json("space", "link", card, "--gets", "see")
        assert six.json("space", "link", one.json("space", "link")["card"], "--gets", "see")
        until(lambda: member(one, "six").get("state") == "connected", "the other space")
        assert one.json("ls", "--on", "six")["terminals"] == []
        assert refused(one, "exec", "--on", "six", "true")["kind"] == "denied"
        assert six.json("space", "link", one.json("space", "link")["card"], "--gets", "full")
        until(lambda: one.bytes("exec", "--on", "six", "true").returncode == 0, "the right to everything there")
        assert refused(six, "exec", "--on", "one", "true")["kind"] == "denied"
        for at, name, inbound, outbound in (one, "six", "full", "see"), (six, "one", "see", "full"):
            seen = member(at, name)
            assert (seen["inbound"], seen["outbound"], seen["admin"]) == (inbound, outbound, False), seen
        assert member(one, "two")["admin"], "an admin of the own space"
        one("space", "unlink", "work")
        until(lambda: member(one, "six").get("state") != "connected", "the end of the link")

        url = "A" * 64 + "@10.9.0.1:7"
        assert one.json("space", "relay")["relays"] == []
        assert refused(one, "space", "relay", "rm", url)["kind"] == "not_found"
        for bad in "no", "A" * 64 + "@127.0.0.1:7":
            assert refused(one, "space", "relay", "add", bad)["kind"] == "invalid_params"

        two("space", "revoke", "one")
        until(lambda: "key revoked" in str(one.json("space", "ls", "home")["sync_error"]), "one to hear that it is out")
        plan = one.bytes("space", "recover", "--key-file", key, "--json")
        assert plan.returncode == CODES["blocked"], plan
        shown = json.loads(plan.stdout)
        why = json.loads(plan.stderr)["error"]
        assert why["kind"] == "blocked" and shown["plan"] in why["hint"], why
        assert refused(one, "space", "recover", "--key-file", key, "--yes", "0" * 16)["kind"] == "conflict"
        assert one.json("space", "recover", "--key-file", key, "--yes", shown["plan"])
        until(lambda: member(two, "one").get("state") == "connected", "two to hear of the recovery")

        joins(one, six, "guest")
        assert six.json("space", "leave", "home")["left"]
        until(lambda: "no longer" in str(member(one, "guest")["why"]), "the guest to be gone")
        one("machine", "rm", "guest")
        assert member(one, "guest") == {}
        nowhere([secret], one, two, six)
        unheard([secret], ears)


def streams_go_through_a_space(one):
    with Bc() as two:
        found(one, "home", "one")
        joins(one, two, "box", "--gives", "full", "--gets", "full")
        programs_stream(one)
        with started(one, "stream", "--json", "--on", "box", "sh", "-c", "echo $$; sleep 600") as p:
            pid = int(p.stdout.readline())
            one("space", "rights", "box", "--gives", "talk")
            assert p.wait(10) == 1 and json.loads(p.stderr.read())["error"]["kind"] == "denied"
        until(lambda: not alive(pid), "the program to end with the right")
        for args in (("stream", "--on", "box", "true"), ("forward", "box", "80")):
            assert refused(one, *args)["kind"] == "denied"
        one("space", "rights", "box", "--gives", "full")
        until(lambda: streams(one, "true").returncode == 0, "the right to be back")
        until(lambda: member(one, "box")["state"] == "connected", "the line")
        with started(one, "forward", "box", f"{free_port()}:80") as p:
            assert p.stdout.readline()
            one("space", "rights", "box", "--gives", "talk")
            assert p.wait(10) == 1, "nothing listens for a machine that takes no streams"
        one("space", "rights", "box", "--gives", "full")
        until(lambda: streams(one, "true").returncode == 0, "the right to be back")
        far_ends_reach_here(one)
        ports_forward(one, lambda: two("machine", "block", "one"))


def a_relay_is_found_by_its_name(one):
    one.env["HTTPS_PROXY"] = "https://ann:sesame@proxy.test"
    one("server", "start")
    with Bc() as two:
        found(one, "home", "one")
        with open(f"{one.state}/core.log") as f:
            assert "HTTPS_PROXY" in f.read(), "a proxy that cannot be used is told"
        space = one.json("space", "ls")["network_id"]
        port = free_port()
        relay = ("relay", "--space", space, "--at", f"relay.test:{port}", "--dir", f"{one.root}/deep/relay")
        for bad in (("relay",), relay[:3], (*relay, "more"), ("relay", "--space", "x", *relay[3:]), (*relay[:4], "relay.test"), (*relay, "--rate", "fast")):
            assert one.bytes(*bad).returncode == CODES["usage"], bad
        with started(one, *relay) as p:
            url = json.loads(p.stdout.readline())["url"]
            assert url.endswith(f"@relay.test:{port}"), url
            assert b"already" in one.bytes(*relay).stderr, "one folder has one relay"
            one("space", "relay", "add", url)
            one("space", "relay", "add", "B" * 64 + "@localhost:7")
            until(lambda: "relay localhost:7 is not used" in open(f"{one.state}/core.log").read(), "the relay that is not used")
            joins(one, two, "two")
            until(lambda: os.path.exists(f"{one.root}/deep/relay/log"), "a member to come to the relay")
            assert os.stat(f"{one.root}/deep/relay").st_mode & 0o777 == 0o700
            p.terminate()
            assert p.wait(10) == 0, p.stderr.read()
        with started(one, *relay, "--rate", "1") as p:
            assert json.loads(p.stdout.readline())["url"] == url, "a relay keeps its key"
        nowhere(["sesame"], one, two)


def a_closed_port_asks_nobody_in_the_network(one):
    """With IPv6 off only on the loopback device, `::1` goes the way of every other address."""
    lost = "sysctl -qw net.ipv6.conf.lo.disable_ipv6=1 && ip addr add fd00::2/64 dev d0 nodad && ip route add default via fd00::1"
    subprocess.run(["sh", "-c", lost], check=True)
    assert "dev d0" in subprocess.run(["ip", "route", "get", "::1"], capture_output=True, text=True).stdout
    with Bc() as two:
        found(one, "home", "one")
        joins(one, two, "two", "--gives", "full", "--gets", "full")
        here = free_port()
        with started(one, "forward", "two", f"{here}:{free_port()}") as p:
            p.stdout.readline()
            began = time.monotonic()
            with socket.create_connection(("127.0.0.1", here), 10) as c:
                assert c.recv(1) == b"" and time.monotonic() - began < 2


def names_keep_apart(one):
    """Three machines that call themselves mac: the one of ssh has the name first, and each keeps its own."""
    def home(name):
        return one("exec", "--on", name, "sh", "-c", "echo $HOME").strip()

    def named():
        up = [m["name"] for m in one.json("machine", "ls")["machines"] if m["state"] == "connected"]
        return {name: home(name) for name in up}

    def back(expected, what):
        until(lambda: {m["name"] for m in one.json("machine", "ls")["machines"] if m["state"] == "connected"} == set(expected), what)
        assert named() == expected, what

    with Bc() as over, Bc() as two, Bc() as six:
        found(one, "home", "one")
        one.joins(over, "mac")
        expected = {"mac": over.env["HOME"]}
        found(one, "work", "one")
        for guest, space in ((two, "home"), (six, "work")):
            if guest is six:
                spare = one.json("space", "invite", "--space", "home")["token"]
                began = time.monotonic()
                said = guest.bytes("space", "join", "--as", "mac", input=spare.encode())
                why = json.loads(said.stderr)["error"]
                assert why["kind"] == "conflict" and "name taken" in why["message"], why
                assert why["hint"] == "join again with another name: bc space join --as <name>", why
                assert time.monotonic() - began < 10 and not guest.json("space", "ls")["joined"]
            invite = one.json("space", "invite", "--space", space, "--gets", "full", "--gives", "full")
            done = guest.bytes("space", "join", "--as", "mac", input=invite["token"].encode())
            assert done.returncode == 0, done
            until(lambda: len(named()) == len(expected) + 1, "one more mac")
            new = named().keys() - expected.keys()
            expected[new.pop()] = guest.env["HOME"]
        assert named() == expected and expected.keys() == {"mac", "mac.home", "mac.work"}, (named(), expected)

        for n, guest in enumerate((two, six)):
            here = next(name for name, at in expected.items() if at == guest.env["HOME"])
            until(lambda: member(guest, "one").get("state") == "connected", "one to be connected there")
            guest("run", "--bg", "--name", "parent", "sh", "-c", f"{BC} run --bg --on one --name kid{n} cat; exec cat")
            until(lambda: f"kid{n}" in one("ls"), "the kid")
            kid = next(t for t in one.json("ls")["terminals"] if t["name"] == f"kid{n}")
            assert kid["parent"] == f"{here}/t1", (here, kid)

        two.crash()
        two("server", "start")
        one("server", "restart")
        back(expected, "all three under the same names after a restart on both ends")
        one("machine", "rm", "mac")
        del expected["mac"]
        back(expected, "the members to stay when only the machine of ssh goes")
        assert refused(one, "machine", "rm", "mac")["kind"] == "machine_unknown"


def a_message_goes_on_to_a_member(two):
    """From a machine that came over ssh to a member of the space of the machine between."""
    with Bc() as one, Bc() as six:
        two.joins(one, "box")
        found(one, "home", "one")
        joins(one, six, "six", "--gets", "talk", "--gives", "full")
        me = two.client()
        asker, helper = agent(two, me, "asker"), agent(six, six.client(), "helper")
        me.send("terminal.send", terminal=f"box/six/{helper}", caller=asker, text="hello")
        home = next(m["id"] for m in one.json("machine", "ls")["machines"] if m["name"] != "six")
        six.reads(helper, f'<bc from="one/{home}/{asker}">hello</bc>')


def a_parent_waits_for_a_child_at_a_member(one):
    with Bc() as two:
        found(one, "home", "one")
        joins(one, two, "two", "--gets", "full", "--gives", "full")
        until(lambda: member(two, "one").get("state") == "connected", "the line")
        c = two.client()
        boss = agent(two, c, "boss")
        kid = c.ok("terminal.run", on="one", argv=["cat"], name="kid", caller=boss)
        assert kid["parent"] == boss, kid
        said = c.ok("terminal.wait", children="all", caller=boss, timeout=0.2)
        assert not said["ended"] and [k["terminal"] for k in said["children"]] == ["one/t1"], said
        one("kill", "kid")
        said = c.ok("terminal.wait", children="all", caller=boss, timeout=20)
        assert said["ended"] and said["children"][0]["reason"] != "running", said
        c.ok("terminal.run", on="one", argv=["sh", "-c", "exit 6"], name="short", caller=boss)
        two.reads("boss", "short exited (exit 6)")
        c.ok("terminal.run", on="one", argv=["cat"], name="heir", caller=boss)
        c.ok("terminal.run", on="one", argv=["cat"], name="free", caller=boss, outlive_parent=True)
        two("kill", "boss")
        until(lambda: one.json("get", "heir")["state"] != "live", "a child to end with its parent")
        assert one.json("get", "free")["state"] == "live"


def one_that_was_away_hears_of_a_revocation(one):
    with Bc() as two, Bc() as six:
        found(one, "home", "one")
        for guest, name in ((two, "two"), (six, "six")):
            joins(one, guest, name, "--gets", "full", "--gives", "full")
        until(lambda: member(two, "six").get("state") == "connected", "two and six to meet")
        assert two("exec", "--on", "six", "echo", "in").strip() == "in"
        for own in (("space", "revoke", "one"), ("space", "rights", "one", "--gives", "see")):
            assert (why := refused(two, *own))["kind"] == "denied", (own, why)
        six("server", "stop")
        one("space", "revoke", "two")
        until(lambda: "key revoked" in str(two.json("space", "ls")["sync_error"]), "two to hear that it is out")
        six("server", "start")
        until(lambda: member(six, "one").get("state") == "connected", "six to be back")
        until(lambda: "no longer" in str(member(six, "two").get("why")), "six to hear it from one")
        out = refused(two, "exec", "--on", "six", "true")
        assert out["kind"] == "unavailable" and "key revoked" in out["message"], out
        own = refused(one, "space", "revoke", "one")
        assert own["kind"] == "invalid_params", own
        assert one("exec", "--on", "six", "echo", "in").strip() == "in"


def a_waiting_invite_outlives_its_core(one):
    with Bc() as two:
        found(one, "home", "one")
        invite = one.json("space", "invite", "--gets", "full", "--gives", "full")
        one("server", "restart")
        one.crash()
        assert [i["id"] for i in one.json("space", "invite", "--list")["invites"]] == [invite["id"]]
        assert two.bytes("space", "join", "--as", "two", input=invite["token"].encode()).returncode == 0
        until(lambda: member(one, "two").get("state") == "connected", "two to be connected")
        assert one("exec", "--on", "two", "echo", "in").strip() == "in"


def a_used_invite_is_refused_at_once(one):
    """The key that took an invite gets in with it, also when the core died before the answer came. Any other is out."""
    with Bc() as two, Bc() as three:
        found(one, "home", "one")
        invite = one.bytes("space", "invite").stdout
        assert two.bytes("space", "join", "--as", "two", input=invite).returncode == 0
        begun = time.monotonic()
        late = three.bytes("space", "join", "--as", "three", input=invite)
        assert late.returncode == 1 and b"invite used" in late.stderr, late
        assert time.monotonic() - begun < 10, "a final refusal needs no more tries"
        assert three.json("space", "ls")["spaces"] == [], "a core that was not let in holds nothing"
        asked = three.client().ok("network.join", invite=json.loads(invite)["token"], own_name="three")
        until(lambda: three.json("space", "ls")["sync_state"] == "refused", "the join to be refused")
        state = three.json("space", "ls")
        assert state["sync_error"] == "invite_used" and state["spaces"][0]["state"] == "refused", (asked, state)

        two.crash()
        logs = [f"{at}/log" for at, _, names in os.walk(f"{two.state}/spaces") if "log" in names]
        assert len(logs) == 1, logs
        os.unlink(logs[0])
        again = two.bytes("space", "join", "--as", "two", input=invite)
        assert again.returncode == 0, again
        assert len(os.listdir(f"{two.state}/spaces")) == 1, "the folder of the first try is used again"
        names = [m["name"] for m in one.json("space", "ls")["members"]]
        assert sorted(names) == ["one", "two"], names


def a_relay_tells_a_member_that_it_is_out(one):
    """The two are never on at the same time after the revocation, so only the relay can say it."""
    with Bc() as two:
        found(one, "home", "one")
        space = one.json("space", "ls")["network_id"]
        with started(one, "relay", "--space", space, "--at", f"relay.test:{free_port()}", "--dir", f"{one.root}/relay") as p:
            one("space", "relay", "add", json.loads(p.stdout.readline())["url"])
            joins(one, two, "two")
            until(lambda: two.json("space", "relay")["relays"], "two to know the relay")
            two("server", "stop")
            log = f"{one.root}/relay/log"
            before = until(lambda: os.path.exists(log) and os.stat(log).st_size, "the log of the relay")
            one("space", "revoke", "two")
            until(lambda: os.stat(log).st_size > before, "the relay to hear of it")
            one("server", "stop")
            two("server", "start")
            until(lambda: "key revoked" in str(two.json("space", "ls")["sync_error"]), "two to hear that it is out")


def alone(scenario):
    def run(_):
        done = subprocess.run(["unshare", "-Urnm", "sh", "-c", f'{NET} && {NAMES} && exec python3 -B "$0" "$1" "$2"', __file__, BC, scenario.__name__],
                              capture_output=True, text=True, timeout=60)
        assert done.returncode == 0, done.stdout[-3000:] + done.stderr[-3000:]
    run.__name__ = scenario.__name__
    return run


def a_right_that_is_gone_ends_the_file_calls(one):
    with Bc() as two:
        found(one, "home", "one")
        joins(one, two, "two", "--gives", "full", "--gets", "full")
        until(lambda: member(two, "one").get("state") == "connected", "one to be connected")
        path = f"{one.root}/a"
        with open(path, "w") as f:
            f.write("old")
        client = two.client()
        with no_file_changes(one):
            client.send("file.write", on="one", path=path, data="")
            client.send("file.edit", on="one", path=path, edits=[{"old": "old", "new": "new"}])
            until(lambda: len(own_clerks(one)) == 2, "both to wait")
            one("space", "rights", "two", "--gets", "see")
            for _ in range(2):
                error = client.read()["error"]
                assert error["data"]["kind"] == "denied" and "the file is as it was" in error["message"], error
                assert "bc space rights two --gets full" in error["data"]["hint"], error
        until(lambda: not own_clerks(one), "both to end")
        with open(path) as f:
            assert f.read() == "old"


ALL = [two_cores_work_together, a_member_is_reached_right_after_a_restart, a_look_at_a_silent_member_ends_soon, streams_go_through_a_space, a_space_is_kept_blocked_left_and_recovered,
       a_relay_is_found_by_its_name, a_closed_port_asks_nobody_in_the_network,
       names_keep_apart, a_message_goes_on_to_a_member, a_parent_waits_for_a_child_at_a_member, one_that_was_away_hears_of_a_revocation,
       a_waiting_invite_outlives_its_core, a_used_invite_is_refused_at_once, a_relay_tells_a_member_that_it_is_out, a_right_that_is_gone_ends_the_file_calls]
SCENARIOS = [linux_only("it has no network namespaces")(alone(s)) for s in ALL]

if __name__ == "__main__":
    with Bc() as core:
        learn(core.json("schema"))
    with Bc() as core:
        next(s for s in ALL if s.__name__ == sys.argv[2])(core)
