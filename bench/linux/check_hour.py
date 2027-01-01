"""Run a real session deadline, including a long idle interval.

Two disposable servers share a VM and a wall-clock deadline. Treat timing as
diagnostic. A key that is no longer visible can still occupy storage.
"""
from contextlib import ExitStack
import ctypes
import os
import shutil
import time

from harness import bulk, exchange, frame, ok, server
from shards import memory

if not __debug__:
    raise RuntimeError("assertions required")

count = 65536
interval = int(os.getenv("SESSION_SECONDS", "3600"))
assert 20 <= interval <= 86400
clock_id = ctypes.CDLL(None).clock_getcpuclockid
clock_id.argtypes = [ctypes.c_int, ctypes.POINTER(ctypes.c_int)]
clock_id.restype = ctypes.c_int


def now():
    return time.time_ns() // 1_000_000


def until(target):
    while (left := target-now()) > 0:
        time.sleep(min(60, left/1000))


def key(i):
    return b"session:%08d" % i


def value(i, refreshed=False):
    return (b"B" if refreshed else b"A")+i.to_bytes(4, "little")+bytes([i%256])*123


def batch(a, requests):
    pending, replies = [], []
    for wire, expected in requests:
        pending.append(wire)
        replies.append(expected)
        if len(pending) == 64:
            exchange(a, b"".join(pending), b"".join(replies))
            pending.clear()
            replies.clear()
    if pending:
        exchange(a, b"".join(pending), b"".join(replies))


def setup(a, deadline):
    stamp = str(deadline).encode()
    batch(a, ((frame(b"SET", key(i), value(i), b"NX", b"PXAT", stamp), ok)
              for i in range(count)))
    assert a("DBSIZE") == b":65536"
    # A failed conditional write must leave the original contents and TTL.
    exchange(a, frame(b"SET", key(1), b"wrong", b"NX"), b"$-1\r\n")
    assert a(("PEXPIRETIME", key(1).decode())) == b":"+stamp


def refresh(a, deadline):
    renewed = str(deadline+3600000).encode()
    batch(a, ((frame(b"SET", key(i), value(i, True), b"XX", b"PXAT", renewed), ok)
              for i in range(0, count, 8)))
    batch(a, ((frame(b"PERSIST", key(i)), b":1\r\n") for i in range(2, count, 8)))
    for i, expected in [(0, renewed), (1, str(deadline).encode()), (2, b"-1")]:
        assert a(("PEXPIRETIME", key(i).decode())) == b":"+expected


def check(peer, expired):
    def expected(i):
        if expired and i%8 not in (0, 2):
            return b"$-1\r\n"
        return bulk(value(i, i%8 == 0))

    batch(peer, ((frame(b"GET", key(i)), expected(i)) for i in range(count)))
    assert peer("DBSIZE") == (b":16384" if expired else b":65536")


def snapshot(label, phase, a, clock, deadline):
    rss, pss = memory(a.pid)
    cpu = time.clock_gettime_ns(clock)
    print("offset_us", label, phase, (time.time_ns()-time.monotonic_ns())//1000, flush=True)
    print("sample", label, phase, now()-deadline, rss, pss, cpu, flush=True)


def run():
    with ExitStack() as stack:
        entries = []
        for name, binary in (("bcache", os.environ["BIN"]),
                             ("redis", shutil.which("redis-server"))):
            a, b = stack.enter_context(server(binary))
            clock = ctypes.c_int()
            assert clock_id(a.pid, ctypes.byref(clock)) == 0
            entries.append((name, a, b, clock.value))
        deadline = now()+interval*1000
        print("deadline_ms", deadline, "seconds", interval, flush=True)
        for name, a, _, clock in entries:
            setup(a, deadline)
            snapshot(name, "start", a, clock, deadline)
        assert now() < deadline-interval*500
        until(deadline-interval*500)
        for name, a, _, clock in entries:
            snapshot(name, "idle", a, clock, deadline)
            refresh(a, deadline)
            snapshot(name, "refreshed", a, clock, deadline)
        until(deadline-5000)
        for name, a, b, clock in entries:
            snapshot(name, "before", a, clock, deadline)
            check(b, False)
        assert now() < deadline
        print("before_expiry", [(name, a(("PEXPIRETIME", key(1).decode())), a("TIME"))
                                for name, a, _, _ in entries], flush=True)
        until(deadline+5)
        failures = []
        for name, a, b, clock in entries:
            # Leave the other expiring keys entirely unobserved for now.
            start = now()-deadline
            got = b(("GET", key(1).decode()))
            print("edge_read", name, start, now()-deadline, repr(got[:20]), b("TIME"),
                  b(("PTTL", key(1).decode())), b(("PEXPIRETIME", key(1).decode())), flush=True)
            if got != b"$-1":
                failures.append(name)
                for delay in (10, 20, 50, 100, 200, 500):
                    until(deadline+delay)
                    if b(("GET", key(1).decode())) == b"$-1":
                        print("first_miss", name, now()-deadline, flush=True)
                        break
            assert b(("GET", key(0).decode())) == value(0, True)
            assert b(("GET", key(2).decode())) == value(2)
            snapshot(name, "edge", a, clock, deadline)
        for offset in (1, 10, 60):
            until(deadline+offset*1000)
            for name, a, b, clock in entries:
                snapshot(name, f"after{offset}", a, clock, deadline)
                print("dbsize", name, offset, a("DBSIZE").decode(), flush=True)
        for name, a, b, clock in entries:
            check(b, True)
            stats = dict(line.split(b":", 1) for line in a("INFO stats").splitlines() if b":" in line)
            assert int(stats[b"expired_keys"]) == 49152, stats[b"expired_keys"]
            print("verified", name, 49152, 16384, flush=True)


        assert not failures, failures


if __name__ == "__main__":
    run()
