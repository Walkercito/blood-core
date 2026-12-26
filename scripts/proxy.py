"""An HTTP proxy for one name, which only it knows, and one password: python3 proxy.py AT PORT NAME ADDRESS USER:PASSWORD"""
import base64, socket, sys, threading

at, port, name, address, secret = sys.argv[1], int(sys.argv[2]), *sys.argv[3:]
GRANT = b"Proxy-Authorization: Basic " + base64.b64encode(secret.encode())


def pump(a, b):
    try:
        while data := a.recv(65536):
            b.sendall(data)
    except OSError:
        pass
    a.close()
    b.close()


def serve(near):
    ask = b""
    while b"\r\n\r\n" not in ask:
        ask += near.recv(4096)
    lines = ask.split(b"\r\n")
    target = lines[0].split(b" ")[1].decode()
    if GRANT not in lines:
        print("refused", flush=True)
        near.sendall(b"HTTP/1.1 407 Proxy Authentication Required\r\n\r\n")
        near.close()
        return
    wanted, _, to = target.rpartition(":")
    print("asked for", target, flush=True)
    far = socket.create_connection((address if wanted == name else wanted, int(to)), 5)
    for one in near, far:
        one.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
    near.sendall(b"HTTP/1.1 200 OK\r\n\r\n")
    threading.Thread(target=pump, args=(near, far), daemon=True).start()
    pump(far, near)


door = socket.create_server((at, port))
while True:
    threading.Thread(target=serve, args=(door.accept()[0],), daemon=True).start()
