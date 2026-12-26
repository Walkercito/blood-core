"""Two real cores in a space whose admin is a third process: scripts/cores.py BC LAB FOLDER"""
import os
import subprocess
import sys

import harness
from harness import alive, until

LAB, HERE = sys.argv[2:]


class Hub:
    """The admin of the space: the program of the proofs, which takes orders."""

    def __init__(self):
        self.log = f"{HERE}/hub.log"
        self.lab = subprocess.Popen([LAB, "found", f"{HERE}/hub", "127.0.0.1:0", "work", "hub"], stdin=subprocess.PIPE, stdout=open(self.log, "w"))
        until(lambda: "\nup " in self.said(), "the hub")

    def said(self):
        with open(self.log) as f:
            return f.read()

    def tells(self, order, answer):
        had = len(self.said())
        self.lab.stdin.write(f"{order}\n".encode())
        self.lab.stdin.flush()
        until(lambda: answer in self.said()[had:], f"{answer!r} to {order!r}")
        return self.said()[had:].split(answer, 1)[1].split("\n")[0].strip()

    def takes_in(self, bc, name):
        """Joins for a core that does not run yet, and leaves the space in its folder."""
        folder = f"{bc.state}/spaces/work"
        os.makedirs(os.path.dirname(bc.state), exist_ok=True)
        os.mkdir(bc.state, 0o700)
        os.mkdir(os.path.dirname(folder), 0o700)
        invite = self.tells("invite", "invite ")
        log = f"{HERE}/{name}.log"
        with open(log, "w") as out:
            one = subprocess.Popen([LAB, "join", folder, "127.0.0.1:0", invite, name], stdin=subprocess.PIPE, stdout=out)
        until(lambda: "news ready" in open(log).read(), f"{name} to be a member")
        one.communicate(b"quit\n", timeout=10)
        port = next(line.split()[1] for line in open(log) if line.startswith("up "))
        with open(f"{folder}/bind", "w") as f:
            f.write(f"127.0.0.1:{port}\n")


def state(bc, name):
    return {m["name"]: m["state"] for m in bc.json("machine", "ls")["machines"]}.get(name)


def main():
    with harness.Bc() as a, harness.Bc() as b:
        hub = Hub()
        hub.takes_in(a, "a")
        hub.takes_in(b, "b")
        a("server", "start")
        b("server", "start")
        until(lambda: state(b, "a") == "connected" and state(a, "b") == "connected", "the two to meet")

        assert b("exec", "--on", "a", "sh", "-c", "echo $XDG_STATE_HOME; exit 4", code=4) == a.env["XDG_STATE_HOME"] + "\n"
        data = os.urandom(3000000)
        assert b.bytes("exec", "--on", "a", "-i", "cat", input=data).stdout == data

        b("run", "--on", "a", "--bg", "--name", "sh", "sh")
        slow = "echo $$ >pid; mv pid began; sleep 40; touch ended"
        runs = subprocess.Popen([harness.BC, "exec", "--on", "a", "--cwd", a.root, "sh", "-c", slow], env=b.env, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True)
        until(lambda: os.path.exists(f"{a.root}/began"), "the program to run")
        pid = int(open(f"{a.root}/began").read())
        hub.tells("rights b see full", "done rights")
        said = runs.communicate(timeout=10)[0]
        assert runs.returncode != 0 and "taken away" in said, (runs.returncode, said)
        until(lambda: not alive(pid), "the program to end")
        assert not os.path.exists(f"{a.root}/ended")
        for words in [("exec", "--on", "a", "touch", f"{a.root}/late"), ("send", "a/sh", "--force", f"touch {a.root}/late")]:
            said = b(*words, code=None)
            assert "an admin can change it" in said, (words, said)
        assert "a/t1" in b("ls", "--on", "a"), "who may see still sees"
        assert a("exec", "--on", "b", "echo", "back") == "back\n", "the other direction has its own right"

        hub.tells("rights b full full", "done rights")
        until(lambda: b("exec", "--on", "a", "echo", "again", code=None) == "again\n", "the right to come back")
        a.crash()
        a("server", "start")
        until(lambda: b("exec", "--on", "a", "echo", "still", code=None) == "still\n", "the line after a crash of the core")
        assert not os.path.exists(f"{a.root}/late")
        hub.lab.communicate(b"quit\n", timeout=10)
        assert b("exec", "--on", "a", "echo", "alone") == "alone\n", "the two do not need the admin"
    print("a program over the space gives its bytes and its code; it ends with the right to it; both find each other after a crash")


main()
