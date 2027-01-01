"""Check ordering at the 128-write boundary and atomic visibility over TCP."""
from concurrent.futures import ThreadPoolExecutor
import os
import shutil
from threading import Barrier

from harness import bulk, exchange, frame, ok, server

if not __debug__:
    raise RuntimeError("assertions required")


def check(binary):
    keys = [b"key:%012d" % i for i in range(8192)]
    left, right = keys[1], keys[-2]
    pair = frame(b"MGET", left, right)
    queued = b"+QUEUED\r\n"
    with server(binary) as (s, other):
        for ttl in ((), (b"EX", b"3600")):
            for i in range(0, len(keys), 256):
                exchange(s, b"".join(frame(b"SET", k, bytes(128), *ttl)
                                      for k in keys[i:i+256]), ok*256)
            for index in (31, 63, 95, 126, 127, 128, 129, 191, 255):
                expected = {}
                wire, replies = [], []
                for i in range(384):
                    key = (left, right, keys[(i*97) % 4096])[i % 3]
                    value = bytes([i % 256, index, 0, 13, 10])*25+b"end"
                    if i == index:
                        # Must see the most recent earlier write, never a later one.
                        wire.append(frame(b"GET", left))
                        replies.append(bulk(expected[left]))
                    elif i == index+1:
                        wire.append(frame(b"SET", right, value, b"NX"))
                        replies.append(b"$-1\r\n")
                    else:
                        wire.append(frame(b"SET", key, value, *ttl))
                        expected[key] = value
                        replies.append(ok)
                exchange(s, b"".join(wire), b"".join(replies))
                exchange(other, b"".join(frame(b"GET", k) for k in expected),
                         b"".join(map(bulk, expected.values())))
            for k in (left, right):
                remaining = int(other(("TTL", k.decode()))[1:])
                assert 0 < remaining <= 3600 if ttl else remaining == -1

        # The first half of a fragmented MSET cannot become visible.
        change = frame(b"MSET", left, b"1", right, b"1")
        exchange(s, frame(b"MSET", left, b"0", right, b"0"), ok)
        s.socket.sendall(change[:-1])
        exchange(other, pair, b"*2\r\n"+bulk(b"0")*2)
        exchange(s, change[-1:], ok)
        barrier = Barrier(2, timeout=10)

        def observe():
            barrier.wait()
            with other.socket.makefile("rb") as f:
                for _ in range(512):
                    other.socket.sendall(pair)
                    assert f.readline() == b"*2\r\n"
                    assert f.readline() == b"$1\r\n"
                    v = f.readline()
                    assert v in (b"0\r\n", b"1\r\n")
                    assert f.readline() == b"$1\r\n" and f.readline() == v

        prefix = b"".join(frame(b"SET", k, bytes(128), b"EX", b"3600")
                          for k in keys[1024:1280])
        with ThreadPoolExecutor(1) as pool:
            job = pool.submit(observe)
            barrier.wait()
            for i in range(256):
                v = str(i % 2).encode()
                if i % 4 < 2:
                    exchange(s, prefix+frame(b"MSET", left, v, right, v), ok*257)
                else:
                    tx = (frame(b"MULTI")+frame(b"SET", right, v)+frame(b"GET", right)
                          +frame(b"SET", left, v)+frame(b"EXEC"))
                    exchange(s, prefix+tx, ok*257+queued*3+b"*3\r\n"+ok+bulk(v)+ok)
            job.result()
    print("in-process checks passed", binary, flush=True)


for path in (shutil.which("redis-server"), "./base", os.getenv("BIN", "./pages")):
    check(path)
