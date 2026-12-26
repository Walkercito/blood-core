"""A line to a real holder that spoils answers: python3 crooked.py <bc> <socket> <socket of the holder> <kind>...


The first frame of the first kind (`shared/holder_proto.blood`) arrives as one that no core can take, so the core has to
connect again. Then the next kind is waited for, and at the end everything passes.

A core looks at the program of who listens, and gives new programs only to a holder of its own build. So the process that
listens becomes an idle holder of <bc>, and its child does the work."""
import os
import socket
import struct
import sys
import threading

BROKEN = struct.pack("<IBI", 1, 103, 0xffffffff)


def pump(source, to):
    while data := source.recv(65536):
        to.sendall(data)
    to.shutdown(socket.SHUT_WR)


def spoil(holder, core, kinds):
    source = holder.makefile("rb")
    while head := source.read(9):
        body = source.read(struct.unpack_from("<I", head, 5)[0])
        if kinds and head[4] == kinds[0]:
            kinds.pop(0)
            print(body.decode(), flush=True)
            core.sendall(BROKEN)
            while data := source.read1(65536):
                core.sendall(data)
            break
        core.sendall(head + body)
    core.shutdown(socket.SHUT_WR)


def quietly(run, *args):
    try:
        run(*args)
    except OSError:
        pass


def main():
    bc, path, behind = sys.argv[1:4]
    door = socket.socket(socket.AF_UNIX)
    door.bind(path + ".new")
    door.listen()
    os.rename(path + ".new", path)
    if os.fork():
        os.execve(bc, [bc, "holder", behind + ".idle", behind + ".none"], {"BC_HOLDER_GRACE_MS": "60000"})
    kinds = [int(kind) for kind in sys.argv[4:]]
    while True:
        core = door.accept()[0]
        holder = socket.socket(socket.AF_UNIX)
        if holder.connect_ex(behind):
            core.close()
            continue
        for job in (pump, core, holder), (spoil, holder, core, kinds):
            threading.Thread(target=quietly, args=job, daemon=True).start()


main()
