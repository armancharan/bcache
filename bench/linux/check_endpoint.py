"""Public-socket checks for the disposable endpoint, including worker loss."""
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
import os
import signal
import socket
import threading
import time

from endpoint import connect, endpoint, keys, owner
from harness import bulk, frame, ok
from shards import exchange

if not __debug__:
    raise RuntimeError("assertions required")

a, b = [next(k for k in keys if owner(k, 2) == i) for i in range(2)]
pair = frame(b"MGET", a, b)
null = b"$-1\r\n"
queued = b"+QUEUED\r\n"


def check(name):
    with endpoint(name, 2, 8) as (port, entries, proc), closing(connect(port)) as s:
        binary = b"\0x\r\n"*128
        for v in [b"", b"1", b"abcdefghij", binary]:
            exchange(s, frame(b"SET", a, v)+frame(b"GET", a), ok+bulk(v))
        k = b"\0\r\nbinary"
        exchange(s, frame(b"SET", k, binary)+frame(b"GET", k), ok+bulk(binary))
        exchange(s, frame(b"MSET", a, b"x", b, b"y", a, b"z")+pair,
                 ok+b"*2\r\n"+bulk(b"z")+bulk(b"y"))
        with connect(port) as other:
            tx = frame(b"MULTI")+frame(b"SET", a, b"1")+frame(b"GET", a)+frame(b"SET", b, b"1")
            exchange(s, tx, ok+queued*3)
            exchange(other, pair, b"*2\r\n"+bulk(b"z")+bulk(b"y"))
            exchange(s, frame(b"EXEC")+pair, b"*3\r\n"+ok+bulk(b"1")+ok+b"*2\r\n"+bulk(b"1")*2)
            exchange(s, tx+frame(b"DISCARD"), ok+queued*3+ok)
            # A prefix and the first complete pair of a fragmented MSET
            # cannot change either key until the last byte arrives.
            wire = frame(b"MSET", a, b"0", b, b"0")
            s.sendall(wire[:-1])
            exchange(other, pair, b"*2\r\n"+bulk(b"1")*2)
            exchange(s, wire[-1:], ok)
            exchange(s, frame(b"MULTI")+frame(b"SET", a, b"1")+frame(b"BAD")+frame(b"EXEC"),
                     ok+queued+b"-ERR unsupported operation in benchmark\r\n"
                     b"-EXECABORT Transaction discarded because of previous errors.\r\n")
            exchange(other, pair, b"*2\r\n"+bulk(b"0")*2)
        # Equal widths need not mean equal operations or deadlines.
        for at in (1, 31, 32, 63, 255):
            cmds = [frame(b"SET", a, b"\x00\r\n", b"EX", b"3600")]*256
            cmds[at] = frame(b"SET", b, b"abc", b"PX", b"5000")
            exchange(s, b"".join(cmds)+pair, ok*256+b"*2\r\n"+bulk(b"\x00\r\n")+bulk(b"abc"))
            with connect(entries[owner(b, 2)][1]) as admin, admin.makefile("rb") as stream:
                admin.sendall(frame(b"PTTL", b))
                assert 0 < int(stream.readline()[1:]) <= 5000
        exchange(s, frame(b"MSET", a, b"0", b, b"0"), ok)
        barrier = threading.Barrier(2, timeout=5)

        def observe():
            with connect(port) as r, r.makefile("rb") as stream:
                barrier.wait()
                for _ in range(256):
                    r.sendall(pair)
                    assert stream.readline() == b"*2\r\n"
                    assert stream.readline() == b"$1\r\n"
                    v = stream.readline()
                    assert v in [b"0\r\n", b"1\r\n"]
                    assert stream.readline() == b"$1\r\n" and stream.readline() == v

        with ThreadPoolExecutor(1) as pool:
            job = pool.submit(observe)
            barrier.wait()
            for i in range(256):
                v = str(i % 2).encode()
                if i % 4 < 2:
                    exchange(s, frame(b"MSET", a, v, b, v), ok)
                else:
                    exchange(s, frame(b"MULTI")+frame(b"SET", b, v)+frame(b"SET", a, v)+frame(b"EXEC"),
                             ok+queued*2+b"*2\r\n"+ok*2)
            job.result()
        exchange(s, frame(b"SET", a, b"v", b"PX", b"50"), ok)
        time.sleep(0.10)
        exchange(s, pair, b"*2\r\n"+null+bulk(b"1"))
        exchange(s, frame(b"SET", a, binary), ok)
        with connect(port) as r:
            r.sendall(frame(b"GET", a)*400)
            r.shutdown(socket.SHUT_WR)
            with r.makefile("rb") as stream:
                assert stream.read() == bulk(binary)*400
        # A failed cross-worker operation must not yield a success or
        # leave the gateway serving the surviving worker.
        os.kill(entries[1][0], signal.SIGKILL)
        os.waitid(os.P_PID, entries[1][0], os.WEXITED | os.WNOWAIT)
        s.sendall(frame(b"MSET", a, b"2", b, b"2"))
        assert proc.wait(timeout=6) == 2
        assert s.recv(1) == b""
        print("endpoint checks passed", name, flush=True)


for server in ("bcache", "redis"):
    check(server)
