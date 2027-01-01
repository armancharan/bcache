"""One exposed loopback endpoint. Only the test harness accesses worker ports."""
from contextlib import contextmanager, ExitStack
import ctypes as ct
import os
from pathlib import Path
import random
import socket
import subprocess
import time

from harness import bulk, frame, ok
from ordered import calls, cpu, layout, measure
from shards import exchange, memory, workers

if not __debug__:
    raise RuntimeError("assertions required")

cpus = layout()
keys = [b"key:%012d" % i for i in range(65536)]
clients = 50


def owner(key, count):
    h = 2166136261
    for x in key:
        h = ((h ^ x)*16777619) & 0xffffffff
    return (h ^ (h >> 16)) % count


def connect(port):
    s = socket.create_connection(("127.0.0.1", port), 10)
    s.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
    return s


@contextmanager
def endpoint(name, count, window, router="./endpoint"):
    with workers(name, count) as entries, ExitStack() as stack:
        for j, (pid, _, _) in enumerate(entries):
            os.sched_setaffinity(pid, {cpus[j]})
        if not window:
            assert count == 1
            yield entries[0][1], entries, None
            return
        listener = socket.socket()
        listener.bind(("127.0.0.1", 0))
        listener.listen(64)
        streams = [connect(port) for _, port, _ in entries]
        for s in streams:
            s.setblocking(True)
        fds = [listener.fileno()] + [s.fileno() for s in streams]
        port = listener.getsockname()[1]
        proc = subprocess.Popen([router, str(fds[0]), str(window),
                                 *map(str, fds[1:])], pass_fds=fds)
        stack.callback(proc.wait, 5)
        stack.callback(proc.terminate)
        os.sched_setaffinity(proc.pid, {cpus[-2]})
        listener.close()
        for s in streams:
            s.close()
        with connect(port) as s:
            exchange(s, frame(b"PING"), b"+PONG\r\n")
        yield port, entries, proc


def trace(block, depth, ex):
    rng = random.Random(4661+block)
    cycle, rounds = (16, 128) if depth == 256 else (256, 512)
    ttl = (b"EX", b"3600") if ex else ()
    values = [b"_"*128]*len(keys)
    seed = [frame(b"SET", k, v, *ttl) for k, v in zip(keys, values)]
    buf = bytearray()
    for _ in range(cycle):
        for i in range(clients):
            for _ in range(depth):
                j = rng.randrange(i, len(keys), clients)
                values[j] = rng.randbytes(128)
                buf.extend(frame(b"SET", keys[j], values[j], *ttl))
    size = depth*len(seed[0])
    assert len(buf) == size*clients*cycle and rounds % cycle == 0
    return seed, values, bytes(buf), size, cycle, rounds


def run(name, count, window, depth, ex, data, router, *, launch=endpoint, clock=cpu):
    seed, values, buf, size, cycle, rounds = data
    with launch(name, count, window, router) as (port, entries, gateway), ExitStack() as stack:
        control = stack.enter_context(connect(port))
        for i in range(0, len(keys), 256):
            exchange(control, b"".join(seed[i:i+256]), ok*256)
        fds = (ct.c_int * clients)()
        for i in range(clients):
            s = stack.enter_context(connect(port))
            exchange(s, frame(b"PING"), b"+PONG\r\n")
            fds[i] = s.fileno()
        lat = (ct.c_uint64 * (clients*rounds))()
        mid = (ct.c_uint * clients)()
        procs = entries + ([(gateway.pid, port, None)] if gateway else [])
        start = clock(procs)
        tick = time.thread_time_ns()
        elapsed = measure(fds, buf, size, cycle, rounds, lat, mid, 0, clients, depth, 0)
        client = time.thread_time_ns()-tick
        used = [a-b for a, b in zip(clock(procs), start)]
        assert elapsed and all(lat) and sum(mid) == clients*rounds//2
        rss, pss = map(sum, zip(*(memory(pid) for pid, _, _ in procs)))
        n = clients*rounds*depth
        assert sum(calls(s) for _, _, s in entries) == n+len(keys)
        # Full independent placement and value check after timing, then
        # check a sample through the public endpoint as a normal client.
        parts = [[] for _ in entries]
        for i, k in enumerate(keys):
            parts[owner(k, count)].append(i)
        for j, (_, _, s) in enumerate(entries):
            exchange(s, frame(b"DBSIZE"), b":%d\r\n" % len(parts[j]))
            for off in range(0, len(parts[j]), 128):
                idx = parts[j][off:off+128]
                exchange(s, b"".join(frame(b"GET", keys[q]) for q in idx),
                         b"".join(bulk(values[q]) for q in idx))
            with s.makefile("rb") as f:
                for q in parts[j][::4096]:
                    s.sendall(frame(b"TTL", keys[q]))
                    ttl = f.readline()
                    assert ttl.startswith(b":")
                    assert 0 < int(ttl[1:]) <= 3600 if ex else int(ttl[1:]) == -1
        for q in range(0, len(keys), 1024):
            exchange(control, frame(b"GET", keys[q]), bulk(values[q]))
        return (n, elapsed, sorted(lat)[len(lat)*99//100], sum(used[:count]),
                max(used[:count]), used[-1] if gateway else 0, client, rss, pss)


if __name__ == "__main__":
    print("placement", cpus, flush=True)
    os.sched_setaffinity(0, {cpus[-1]})
    for block in range(int(os.getenv("BLOCKS", "5"))):
        rng = random.Random(6189+block)
        for depth, ex in rng.sample([(256, 0), (256, 1), (1, 0)], 3):
            data = trace(block, depth, ex)
            modes = [(1, 0), (1, 8), (2, 1), (2, 8), (2, 64)]
            if len(cpus) >= 6:
                modes.append((4, 8))
            variants = [(w, n, "./endpoint") for w, n in modes]
            if os.getenv("COMPARE") == "1":
                variants = [(1, 0, "./endpoint"), (1, 64, "./endpoint"),
                            (2, 8, "./endpoint"), (2, 64, "./endpoint"),
                            (2, 64, "./scalar")]
                if len(cpus) >= 6:
                    variants.append((4, 64, "./endpoint"))
            for count, window, router in rng.sample(variants, len(variants)):
                for name in rng.sample(["bcache", "redis"], 2):
                    print(router[2:], block, name, count, window, depth, ex,
                          *run(name, count, window, depth, ex, data, router), flush=True)
