"""Documents that clients share, and the events about them."""
import json
import os

MB = 1 << 20


def docs_have_versions(bc):
    c = bc.client()
    assert c.ok("doc.get", name="plan") == {"value": None, "version": 0}
    assert c.ok("doc.set", name="plan", value={"a": [1, "x y"]}, version=0) == {"version": 1}
    assert c.ok("doc.get", name="plan") == {"value": {"a": [1, "x y"]}, "version": 1}
    stale = c.call("doc.set", name="plan", value=2, version=0)["error"]
    assert stale["data"]["kind"] == "conflict" and "version 1" in stale["message"], stale
    assert c.ok("doc.set", name="plan", value=None, version=1) == {"version": 2}
    assert c.ok("doc.get", name="plan") == {"value": None, "version": 2}, "a deleted one keeps its version"

    big = "x" * (MB - 2)
    assert c.ok("doc.set", name="big", value=big, version=0) == {"version": 1}
    assert c.refused("doc.set", name="big", value=big + "x", version=1) == "invalid_params"
    for name in ("", "A", "a/b", "a" * 33, "a\n", "t1", ".a", "-a"):
        assert c.refused("doc.get", name=name) == "invalid_params", name
        assert c.refused("doc.set", name=name, value=1, version=0) == "invalid_params", name
    for wrong in ({}, {"value": 1}, {"version": 0}, {"value": 1, "version": -1}, {"value": 1, "version": "0"}):
        assert "error" in c.call("doc.set", name="new", **wrong), wrong
    assert c.ok("doc.get", name="new")["version"] == 0
    assert c.ok("doc.get", name="app.v2")["version"] == 0

    f = bc.framed()
    f.push(0, 0, b'{"id":1,"method":"doc.set","params":{"name":"lines","version":0,"value":{\n "a" : "\\" \\\\" ,\r\n\t"n":12345678901234567890}}}')
    f.frame()
    c.send("doc.get", name="lines")
    assert c.read()["result"]["value"] == {"a": '" \\', "n": 12345678901234567890}, "one line, and every digit"


def docs_survive_a_crash(bc):
    c = bc.client()
    c.ok("doc.set", name="kept", value=[1], version=0)
    bc.crash()
    assert bc.client().ok("doc.get", name="kept") == {"value": [1], "version": 1}

    path = f"{bc.state}/docs.json"
    for aside, broken in (("bad", '{"kept":'), ("bad2", '{"kept":{"version":1,"value":"}"}}'), ("bad3", "[]")):
        bc("server", "stop")
        with open(path, "w") as f:
            f.write(broken)
        assert bc.client().ok("doc.get", name="kept") == {"value": None, "version": 0}
        assert open(f"{path}.{aside}").read() == broken
    folder = os.stat(bc.state).st_mode
    c = bc.client()
    c.ok("doc.set", name="kept", value=1, version=0)
    os.chmod(bc.state, 0o500)
    try:
        assert c.refused("doc.set", name="kept", value=2, version=1) == "internal"
        assert c.ok("doc.get", name="kept") == {"value": 1, "version": 1}, "what is not saved did not happen"
    finally:
        os.chmod(bc.state, folder)


def doc_events_go_to_who_wants_them(bc):
    c = bc.client()
    t = c.ok("terminal.run", argv=["cat"], name="cat")["address"]
    wants = {
        "all": {}, "docs": {"docs": ["plan", "app-*"]}, "term": {"terminal": t}, "both": {"docs": ["plan"], "terminal": t},
    }
    subs = {}
    for name, filter in wants.items():
        subs[name] = bc.client()
        listed = subs[name].ok("events.subscribe", **filter)["terminals"]
        assert len(listed) == (0 if name == "docs" else 1), (name, listed)
    for name in ("plan", "app-1", "other"):
        c.ok("doc.set", name=name, value=1, version=0)
    c.ok("terminal.label", terminal=t, labels={"end": "1"})
    c.ok("doc.set", name="plan", value=2, version=1)

    def heard(sub, last):
        got = []
        while not got or got[-1] != last:
            p = sub.read()["params"]
            assert ("terminal" in p) == (p.get("type") != "doc"), p
            got.append((p["data"]["name"], p["data"]["version"]) if p["type"] == "doc" else p["type"])
        return [g for g in got if isinstance(g, tuple) or g == "labels"]

    end = ("plan", 2)
    assert heard(subs["all"], end) == [("plan", 1), ("app-1", 1), ("other", 1), "labels", end]
    assert heard(subs["docs"], end) == [("plan", 1), ("app-1", 1), end]
    assert heard(subs["both"], end) == [("plan", 1), "labels", end]
    assert heard(subs["term"], "labels") == ["labels"]


SCENARIOS = [docs_have_versions, docs_survive_a_crash, doc_events_go_to_who_wants_them]
