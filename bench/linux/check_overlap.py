"""Distinguishable FIFO replies across TCP splits, a rolling window and EOF."""
from collections import deque
import shutil
import socket

from harness import bulk, exchange, frame, key, ok, server, val

if not __debug__:
    raise RuntimeError("assertions required")


def check(path, width, depth):
    with server(path) as (a, b):
        for start in range(0, 8192, 256):
            exchange(a, b"".join(frame(b"SET", key(i), val(i))
                                  for i in range(start, start+256)), ok*256)
        pending = deque()
        s = a.socket
        s.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)

        def drain():
            expected = pending.popleft()
            actual = bytearray()
            while len(actual) < len(expected):
                part = s.recv(len(expected) - len(actual))
                assert part, (path, width, depth, len(actual), len(expected))
                actual.extend(part)
            assert actual == expected

        for batch in range(32):
            if len(pending) == depth:
                drain()
            commands = []
            replies = []
            for j in range(width):
                k = key(j)
                v = (batch*width+j).to_bytes(8, "little")
                commands.append(frame(b"SET", k, v))
                replies.append(ok)
                if j % 127 == 0:
                    commands.extend([frame(b"GET", k), frame(b"SET", k, b"x", b"NX"),
                                     frame(b"GET", k)])
                    replies.extend([bulk(v), b"$-1\r\n", bulk(v)])
            commands.append(frame(b"INCR", b"sequence"))
            replies.append(b":%d\r\n" % (batch+1))
            payload = b"".join(commands)
            split = (batch*1297 + 17) % len(payload)
            s.sendall(payload[:split])
            s.sendall(payload[split:])
            pending.append(b"".join(replies))
        s.shutdown(socket.SHUT_WR)
        while pending:
            drain()
        assert s.recv(1) == b""
        assert b("GET sequence") == b"32"
        exchange(b, b"".join(frame(b"GET", key(j)) for j in range(width)),
                 b"".join(bulk((31*width+j).to_bytes(8, "little")) for j in range(width)))
        print("ordered window passed", path, width, depth, flush=True)


for binary in (shutil.which("redis-server"), "./base", "./bcache"):
    for shape in [(256, 4), (1024, 2), (1024, 4)]:
        check(binary, *shape)
