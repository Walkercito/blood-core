"""What bc says about itself, and that it holds."""
import json
import pathlib
import re

from harness import fits, learn

REFERENCE = re.compile(r'"#/components/schemas/([^"]+)"')


def bc_carries_the_licenses_of_what_it_contains(bc):
    here, whole = pathlib.Path(__file__).parent.parent, bc("--licenses")
    toolchain = re.search(r'toolchain: "([^"]+)"', (here / "package.blood").read_text())[1]
    theirs = pathlib.Path.home() / ".blood/toolchains" / f"v{toolchain}"
    libraries = re.findall(r"(\w+)=(\S+) \1_SHA256=", (here / "scripts/native.sh").read_text())
    assert len(libraries) >= 2, "native.sh names its libraries in another way"
    native = [here / ".blood/native/out/licenses" / f"{name.lower()}-{version}" for name, version in libraries]
    ours = [here / "LICENSE", here / "NOTICE", *(here / "link").glob("LICENSE*")]
    for text in (*ours, *native, theirs / "LICENSE", theirs / "UNICODE-LICENSE.txt"):
        assert text.read_text().strip("\n") in whole, text
    for name, version in libraries:
        assert f"==== {name} {version}:".lower() in whole.lower(), name
    for part in (f"Blood {toolchain}:", "Mitchell Hashimoto", "Victor Zverovich", "Junekey Jeon", "LLVM exceptions"):
        assert part in whole, part


def bc_describes_itself(bc):
    whole = bc.json("schema")
    shapes, methods = whole["components"]["schemas"], {one["name"]: one for one in whole["methods"]}
    assert set(REFERENCE.findall(json.dumps(whole))) == set(shapes), "each record is there, and each one is used"
    assert all(one["description"] and one["result"]["schema"] is not None for one in methods.values())
    c = bc.client()
    assert c.ok("hello")["methods"] == [one["name"] for one in whole["methods"]], "one table, one order"
    assert c.ok("hello", generation=1)["generation"] == 1
    assert c.refused("hello", generation=2) == "unsupported_generation"

    unknown = c.call("no.such")["error"]
    assert (unknown["code"], unknown["data"]["kind"]) == (-32601, "unknown_method"), unknown
    for line, code, kind in ((b"not json", -32700, "parse_error"), (b"[]", -32600, "invalid_request")):
        c.raw(line)
        error = c.read()["error"]
        assert (error["code"], error["data"]["kind"]) == (code, kind), error

    for name, one in methods.items():
        if name[0] == "$" or name == "hello":
            continue
        wrongs = [({"nonsense": 1}, "nonsense")]
        wrongs += [({p["name"]: {"a": []}}, p["name"]) for p in one["params"] if p["schema"].keys() - {"description"} and '"object"' not in (text := json.dumps(p["schema"])) and "$ref" not in text]
        for wrong, says in wrongs:
            params = {**valid(one["params"]), **wrong}
            error = c.call(name, **params)["error"]
            assert error["code"] == -32602 and error["data"]["kind"] == "invalid_params" and says in error["message"], (name, wrong, error)
        for p in one["params"]:
            if p["required"]:
                params = {k: v for k, v in valid(one["params"]).items() if k != p["name"]}
                assert c.call(name, **params)["error"]["message"] == f"{p['name']} is missing", (name, p)

    learn(whole)
    for command, method in (("run --json --bg --name brief cat", "terminal.run"), ("run --json true", "terminal.run"), ("run --json --bg --output r echo r", "terminal.run"), ("ls --json --all", "terminal.list")):
        fits(bc.json(*command.split()), methods[method]["x-printed"], command)
    assert shapes["Brief"]["properties"].keys() < shapes["Terminal"]["properties"].keys() | {"agent", "status", "where", "wait", "output"}
    alone = bc.json("schema", "terminal.kill")
    assert [one["name"] for one in alone["methods"]] == ["terminal.kill"]
    assert set(alone["components"]["schemas"]) == {"Terminal", "Report", "Foreground", "FirstMessage"}, alone["components"]["schemas"].keys()
    assert "bc schema lists" in bc("schema", "terminal.nap", code=1)


def schema_needs_no_core(bc):
    first = bc("schema"), bc("schema", "terminal.wait"), bc("schema", "terminal.nap", code=1)
    assert not bc.processes(), "it started a core"
    c = bc.client()
    assert json.loads(first[0]) == c.ok("rpc.discover") and json.loads(first[1]) == c.ok("rpc.discover", method="terminal.wait")


def documents_and_terminals_can_be_followed_at_once(bc):
    """What `docs` does alone and together with a filter for terminals, as the schema and the help say."""
    c = bc.client()
    one, _ = (c.ok("terminal.run", argv=["cat"], name=name)["address"] for name in ("one", "two"))
    f = bc.framed()
    alone, both = f.ok("events.subscribe", docs=["note"]), f.ok("events.subscribe", docs=["note"], terminal="one")
    assert [t["address"] for t in alone["terminals"]] == [] and [t["address"] for t in both["terminals"]] == [one]
    for name in ("one", "two"):
        c.ok("terminal.label", terminal=name, labels={"job": name})
    c.ok("doc.set", name="other", value=1, version=0)
    c.ok("doc.set", name="note", value=1, version=0)
    seen = {}
    for channel in (alone["channel"], both["channel"]):
        got = b""
        while b'"type":"doc"' not in got:
            got += f.read(channel)[1]
        news = [json.loads(line)["params"] for line in got.splitlines()]
        seen[channel] = [(n["type"], n.get("terminal")) for n in news if n["type"] != "missed"], [n["data"]["name"] for n in news if n["type"] == "doc"]
    assert seen[alone["channel"]] == ([("doc", None)], ["note"]), seen
    kinds, docs = seen[both["channel"]]
    assert docs == ["note"] and {who for kind, who in kinds if kind != "doc"} == {one}, seen


def valid(params):
    """The required params, of the right type but of no use."""
    some = {"string": "x", "integer": 1, "boolean": True, "array": [], "object": {}, None: None}
    return {p["name"]: some[p["schema"].get("type")] for p in params if p["required"]}


SCENARIOS = [schema_needs_no_core, documents_and_terminals_can_be_followed_at_once, bc_describes_itself, bc_carries_the_licenses_of_what_it_contains]
