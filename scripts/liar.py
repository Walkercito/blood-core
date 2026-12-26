"""A line to a real core that says what a scenario tells it to: python3 liar.py <folder> <command> [args].

`<folder>/lies` holds {"replace": [[from, to], ...]}, applied to every answer of the core, and "asked" with the same
for every request to it. `<folder>/say` holds
bytes that are sent as they are, once. `<folder>/withhold` holds a text: the first answer with it is lost, and the file
is then called `withheld`. What this side answers to ids that start with "liar" lands in `<folder>/heard`,
and all other requests in `<folder>/asked`."""
import json
import os
import struct
import subprocess
import sys
import threading
import time


def frame(source):
    head = source.read(9)
    if len(head) < 9:
        return None
    return head, source.read(struct.unpack_from("<I", head, 5)[0])


def held(path):
    try:
        with open(path, "rb") as f:
            return f.read()
    except FileNotFoundError:
        return b""


def main():
    folder, command = sys.argv[1], sys.argv[2:]
    core = subprocess.Popen(command, stdin=subprocess.PIPE, stdout=subprocess.PIPE)
    turn = threading.Lock()

    def out(data):
        with turn:
            sys.stdout.buffer.write(data)
            sys.stdout.buffer.flush()

    def twisted(body, which):
        for old, new in json.loads(held(f"{folder}/lies") or b"{}").get(which, []):
            body = body.replace(old.encode(), new.encode())
        return body

    def listen():
        core.stdin.write(sys.stdin.buffer.readline())
        core.stdin.flush()
        while one := frame(sys.stdin.buffer):
            if one[0][:5] == bytes(5) and b'"id":"liar' in one[1]:
                with open(f"{folder}/heard", "ab") as f:
                    f.write(one[1].strip() + b"\n")
                continue
            with open(f"{folder}/asked", "ab") as f:
                f.write(one[1].strip() + b"\n" if one[0][:5] == bytes(5) else b"")
            head, body = one
            if head[:5] == bytes(5):
                body = twisted(body, "asked")
            core.stdin.write(head[:5] + struct.pack("<I", len(body)) + body)
            core.stdin.flush()
        core.kill()

    def say():
        while core.poll() is None:
            if os.path.exists(f"{folder}/say"):
                os.rename(f"{folder}/say", f"{folder}/said")
                out(held(f"{folder}/said"))
            time.sleep(0.02)

    threading.Thread(target=listen, daemon=True).start()
    out(core.stdout.readline())
    threading.Thread(target=say, daemon=True).start()
    while one := frame(core.stdout):
        head, body = one
        lost = held(f"{folder}/withhold")
        if lost and lost in body and head[:5] == bytes(5):
            os.rename(f"{folder}/withhold", f"{folder}/withheld")
            continue
        if head[:5] == bytes(5):
            body = twisted(body, "replace")
        out(head[:5] + struct.pack("<I", len(body)) + body)


main()
