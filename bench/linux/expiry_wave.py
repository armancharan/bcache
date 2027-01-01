"""Measure expiry across a quiet period and a refill over Linux loopback TCP."""
import ctypes
import os
from pathlib import Path
import random
import shutil
import time

from harness import server

if not __debug__:
    raise RuntimeError("assertions required")


def rss(pid):
    rows = Path(f"/proc/{pid}/smaps_rollup").read_text().splitlines()
    return next(int(r.split()[1])*1024 for r in rows if r.startswith("Rss:"))


def process_clock(pid):
    clock = ctypes.c_int()
    assert ctypes.CDLL(None).clock_getcpuclockid(pid, ctypes.byref(clock)) == 0
    return lambda: time.clock_gettime_ns(clock.value)


def stats(c):
    return dict(row.split(b":", 1) for row in c("INFO stats").splitlines() if b":" in row)


def fill(c, count, prefix, deadline):
    suffix = b""
    if deadline:
        suffix = b"$4\r\nPXAT\r\n$%d\r\n%d\r\n" % (len(str(deadline)), deadline)
    value = b"v"*256
    header = b"*5" if deadline else b"*3"
    for start in range(0, count, 512):
        data = b"".join(header+b"\r\n$3\r\nSET\r\n$13\r\n%s:%09d\r\n$256\r\n%s\r\n%s" % (prefix, i, value, suffix)
                        for i in range(start, start+512))
        c.socket.sendall(data)
        reply = bytearray()
        while len(reply) < 5*512:
            chunk = c.socket.recv(5*512-len(reply))
            assert chunk
            reply.extend(chunk)
        assert reply == b"+OK\r\n"*512


def run(name, binary, count, seed, busy, cpus):
    os.sched_setaffinity(0, {cpus[-1]})
    with server(binary) as (s, c):
        os.sched_setaffinity(0, {cpus[0]})
        c.socket.settimeout(10)
        assert c("SET keep alive") == b"+OK"
        deadline = time.time_ns()//1000000+3000
        fill(c, count, b"old", deadline)
        assert c("GET old:000000000") == b"v"*256
        before = rss(s.pid)
        delay = deadline/1000-time.time()
        assert delay > .2, delay
        time.sleep(delay-.1)
        cpu = process_clock(s.pid)
        tick = cpu()
        samples = []
        if busy:
            until = time.monotonic()+2.1
            while time.monotonic() < until:
                start = time.monotonic_ns()
                assert c("GET keep") == b"alive"
                samples.append(time.monotonic_ns()-start)
                time.sleep(.001)
        else:
            time.sleep(2.1)
        cost = cpu()-tick
        assert not busy or len(samples) >= 100
        after = rss(s.pid)
        assert c("GET old:000000000") == b"$-1"
        fill(c, count, b"new", 0)
        refill = rss(s.pid)
        # INFO can trigger reclamation. Only ask after measuring the refill.
        assert c("GET keep") == b"alive"
        assert c("GET new:000000000") == b"v"*256
        started = time.monotonic_ns()
        info = stats(c)
        stall = time.monotonic_ns()-started
        cleared = int(info[b"expired_keys"])
        assert 0 <= cleared <= count and int(info[b"evicted_keys"]) == 0
        # Check the complete replacement population and every expired key.
        for i in range(0, count, 128):
            for tag, expected in (("old", b"$-1"), ("new", b"v"*256)):
                assert c(["MGET"]+[f"{tag}:{j:09d}" for j in range(i, i+128)]) == [expected]*128
        assert c("DBSIZE") == b":%d" % (count+1)
        idle = cpu()
        time.sleep(2)
        idle = cpu()-idle
        assert int(stats(c)[b"expired_keys"]) == count
        samples.sort()
        print("wave", seed, count, int(busy), name, cleared, before, after, refill,
              cost, 1000000000, len(samples),
              samples[len(samples)*99//100] if samples else 0, max(samples, default=0), stall, idle, flush=True)


if __name__ == "__main__":
    names = os.getenv("BUILDS", "bcache redis").split()
    count = int(os.getenv("COUNT", "131072"))
    assert 512 <= count <= 262144 and count % 512 == 0
    cpus = sorted(os.sched_getaffinity(0))
    assert len(cpus) >= 2
    blocks = int(os.getenv("BLOCKS", "3"))
    assert blocks > 0 and names
    for seed in range(blocks):
        rng = random.Random(seed+9183)
        for busy in rng.sample([True, False], 2):
            for name in rng.sample(names, len(names)):
                run(name, shutil.which("redis-server") if name == "redis" else "./"+name,
                    count, seed, busy, cpus)
