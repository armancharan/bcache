"""Hold back reads, finish a MULTI without EXEC, then verify every response."""
import os
from pathlib import Path
import socket
import sys
import time

from harness import bulk, frame, server

if not __debug__:
    raise RuntimeError("assertions required")


def rss(pid):
    return int(Path(f"/proc/{pid}/smaps_rollup").read_text().split("Rss:")[1].split()[0])


def check(binary, unread):
    value = b"x" * 7990
    large = "v" * 20000
    with server(binary, extra=["--maxmemory", "4mb"]) as (peer, reader):
        assert peer(["SET", "r", value.decode()]) == b"+OK"
        with socket.socket() as slow:
            slow.settimeout(5)
            slow.setsockopt(socket.SOL_SOCKET, socket.SO_RCVBUF, 4096)
            slow.connect(("127.0.0.1", peer.port))
            slow.sendall(frame(b"GET", b"r") * unread + frame(b"MULTI") +
                         frame(b"SET", b"q", large.encode()) * 100)
            time.sleep(0.1)
            for i in range(25000):
                reply = peer(["SET", "f" + str(i), "v" * 200])
                if reply.startswith(b"-OOM"):
                    break
                assert reply == b"+OK"
            else:
                raise AssertionError("memory limit never reached")
            before = rss(peer.pid)
            slow.shutdown(socket.SHUT_WR)
            time.sleep(0.1)
            accepted = peer(["SET", "g", large])
            assert accepted == b"+OK" or accepted.startswith(b"-OOM")
            after = rss(peer.pid)
            with slow.makefile("rb") as stream:
                for _ in range(unread):
                    assert stream.read(len(bulk(value))) == bulk(value)
                assert stream.readline() == b"+OK\r\n"
                queued = [stream.readline() for _ in range(100)]
                assert all(r == b"+QUEUED\r\n" or r.startswith(b"-OOM") for r in queued)
                assert stream.read(1) == b""
            assert reader("GET q") == b"$-1"
            assert reader("GET g") == (large.encode() if accepted == b"+OK" else b"$-1")
            print(binary, unread, i, before, after, queued.count(b"+QUEUED\r\n"),
                  accepted[:4].decode(), flush=True)
            return accepted == b"+OK"


if __name__ == "__main__":
    binary = os.getenv("BIN", "./bcache")
    results = [check(binary, n) for n in (120, 150, 180)]
    if not all(results):
        sys.exit("peer still out of memory after half-close")
