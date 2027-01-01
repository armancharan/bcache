"""Non-timed TCP checks for the multi-key and pipeline lookup changes."""
import os
import random
import shutil
import socket

from harness import bulk, exchange, frame, key, ok, read, server

if not __debug__:
    raise RuntimeError("requires assertions")


def check(binary, proto):
    rng = random.Random(681)
    with server(binary) as (a, b):
        a.socket.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
        if proto == 3:
            # Consume HELLO's map using the declared number of key/value pairs.
            b.socket.sendall(frame(b"HELLO", b"3"))
            stream = b.socket.makefile("rb")
            header = stream.readline()
            assert header.startswith(b"%")
            for _ in range(2 * int(header[1:])):
                read(stream)
        null = b"_\r\n" if proto == 3 else b"$-1\r\n"
        state = {}
        for block in range(150):
            n = rng.choice([31, 32, 33, 64, 65, 257])
            # Cross table growth boundaries and revisit absent and live keys.
            ids = [block*53+j if j%3 else rng.randrange(8192) for j in range(n)]
            ids[-1] = ids[0]
            pairs = []
            for j, i in enumerate(ids):
                name = key(i)
                if block % 7 == 0 and j == 12:
                    name = b"\0\r\n"
                value = rng.randbytes(rng.randrange(120) if block%5 == 0 else 8)
                state[name] = value
                pairs.extend([name, value])
            cmd = frame(b"MSET", *pairs)
            cut = rng.randrange(1, len(cmd))
            a.socket.sendall(cmd[:cut])
            exchange(a, cmd[cut:], ok)
            names = pairs[::2] + [key(rng.randrange(8192)) for _ in range(32)]
            reply = b"".join(bulk(state[k]) if k in state else null for k in names)
            exchange(b, frame(b"MGET", *names), b"*%d\r\n" % len(names) + reply)
            exchange(b, b"".join(frame(b"GET", k) for k in names), reply)
        exchange(a, frame(b"DBSIZE"), b":%d\r\n" % len(state))
        exchange(a, frame(b"WATCH", key(1)), ok)
        exchange(b, frame(b"MSET", *([key(1), b"replaced"] * 32)), ok)
        exchange(a, frame(b"MULTI") + frame(b"GET", key(1)) + frame(b"EXEC"),
                 ok + b"+QUEUED\r\n*-1\r\n")
        print("bulk growth, duplicates, binary data, WATCH passed", binary, proto)


for binary in [shutil.which("redis-server"), os.getenv("BIN", "./bcache")]:
    for proto in (2, 3):
        check(binary, proto)
