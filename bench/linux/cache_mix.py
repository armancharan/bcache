"""Paired loopback cache sample with total server RSS and validated replies."""
import ctypes as ct
from concurrent.futures import ThreadPoolExecutor
import os
from pathlib import Path
import random
import shutil
import socket
import struct

from harness import bulk, exchange, frame, key, ok, server

if not __debug__:
    raise RuntimeError("assertions required")
lib = ct.CDLL("./overlap.so")
lib.trace.restype = ct.c_uint64
cpus = sorted(os.sched_getaffinity(0))


def siblings(cpu):
    return Path(f"/sys/devices/system/cpu/cpu{cpu}/topology/thread_siblings_list").read_text()


peer = next(c for c in cpus if siblings(c) != siblings(cpus[0]))
os.sched_setaffinity(0, {cpus[0]})
print("placement", cpus[0], peer, flush=True)
size = 65536
names = [key(i) for i in range(size)]
gets = [frame(b"GET", k) for k in names]
trial = os.getenv("CACHE_TRIAL", "keys")
if trial not in ("keys", "renew", "short", "compat"):
    raise ValueError("expected keys, renew, short or compat")
modes = {"base" if trial == "keys" else "prior": "./base",
         trial: "./keys" if trial == "keys" else "./bcache",
         "redis": shutil.which("redis-server")}


def rss(pid):
    return int(Path(f"/proc/{pid}/smaps_rollup").read_text().split("Rss:")[1].split()[0])


def prepare(block, length, expiry):
    rng = random.Random(1701 + block)
    ttl = (b"EX", b"3600") if expiry else ()
    state = [rng.randbytes(length) for _ in names]
    seed = [frame(b"SET", k, v, *ttl) for k, v in zip(names, state)]
    cases = [("get", 1), ("set", 1), ("get", 16), ("set", 16), ("mixed", 16), ("set", 256)]
    traces = []
    for cmd, width in rng.sample(cases, len(cases)):
        count = 8192 if width == 1 else size
        req, rep = [], []
        for j in range(count):
            i = rng.randrange(size)
            if cmd == "get" or (cmd == "mixed" and j % 8 != 7):
                req.append(gets[i])
                rep.append(bulk(state[i]))
            else:
                state[i] = rng.randbytes(length)
                req.append(frame(b"SET", names[i], state[i], *ttl))
                rep.append(ok)
        traces.append((cmd, width, count//width, b"".join(req), b"".join(rep)))
    return seed, traces, state


def check(binary, seed, traces, state, expiry, *, cpu=False):
    with server(binary) as (a, b):
        os.sched_setaffinity(a.pid, {peer})
        a.socket.setblocking(True)
        a.socket.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
        for opt in (socket.SO_RCVTIMEO, socket.SO_SNDTIMEO):
            a.socket.setsockopt(socket.SOL_SOCKET, opt, struct.pack("ll", 5, 0))
        for off in range(0, size, 256):
            exchange(a, b"".join(seed[off:off+256]), ok*256)
        assert b("DBSIZE") == b":65536"
        for cmd, width, n, req, rep in traces:
            assert len(req) % n == len(rep) % n == 0
            lat = (ct.c_uint64 * n)()
            if cpu:
                stats = Path(f"/proc/{a.pid}/schedstat")
                before = int(stats.read_text().split()[0])
            elapsed = lib.trace(a.socket.fileno(), n, req, len(req)//n, rep, len(rep)//n, lat)
            if cpu:
                runtime = int(stats.read_text().split()[0]) - before
                assert runtime > 0
            assert elapsed and all(lat), (binary, cmd, width)
            sample = cmd, width, n*width, elapsed, sorted(lat)[n*99//100], rss(a.pid)
            yield (*sample, runtime) if cpu else sample
        for off in range(0, size, 128):
            exchange(b, b"".join(gets[off:off+128]), b"".join(map(bulk, state[off:off+128])))
        for k in names[::4096]:
            remaining = int(b(("TTL", k.decode()))[1:])
            assert (0 < remaining <= 3600) if expiry else remaining == -1


def replay(traces):
    # A reference for TCP costs only. The worker already knows every reply.
    responder = ct.CDLL("./point.so")
    with socket.socket() as listener, ThreadPoolExecutor(
        1, initializer=lambda: os.sched_setaffinity(0, {peer})
    ) as pool:
        listener.bind(("127.0.0.1", 0))
        listener.listen()
        with socket.create_connection(listener.getsockname()) as client, listener.accept()[0] as sock:
            for conn in (client, sock):
                conn.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
                for opt in (socket.SO_RCVTIMEO, socket.SO_SNDTIMEO):
                    conn.setsockopt(socket.SOL_SOCKET, opt, struct.pack("ll", 5, 0))
            for cmd, width, n, req, rep in traces:
                send, receive = len(req)//n, len(rep)//n
                assert send*n == len(req) and receive*n == len(rep)
                assert send <= 65536 and receive <= 8192
                lat = (ct.c_uint64 * n)()
                job = pool.submit(responder.replay, sock.fileno(), n, send, rep, receive)
                elapsed = lib.trace(client.fileno(), n, req, send, rep, receive, lat)
                assert elapsed and all(lat) and job.result() == 0
                yield cmd, width, n*width, elapsed, sorted(lat)[n*99//100]


if __name__ == "__main__":
    if os.getenv("CACHE_REPLAY") == "1":
        modes = {"candidate": "./bcache", "redis": modes["redis"], "replay": None}


    for block in range(int(os.getenv("BLOCKS", "5"))):
        rng = random.Random(921 + block)
        for length, expiry in rng.sample([(8, False), (128, False), (128, True)], 3):
            data = prepare(block, length, expiry)
            for mode in rng.sample(list(modes), len(modes)):
                if mode == "replay":
                    for row in replay(data[1]):
                        print("transport", block, length, int(expiry), *row, flush=True)
                    continue
                for row in list(check(modes[mode], *data, expiry)):
                    print("cache", block, mode, length, int(expiry), *row, flush=True)
            del data
