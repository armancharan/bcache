"""One outstanding bulk operation, identical verified traces for every server."""
import ctypes as ct
from concurrent.futures import ThreadPoolExecutor
import os
import random
import shutil
import socket
from pathlib import Path

from harness import bulk, exchange, frame, key, ok, server, val

if not __debug__:
    raise RuntimeError("requires assertions")
lib = ct.CDLL("./point.so")
placement = os.getenv("BULK_CPUS")
if placement:
    client_cpu, server_cpu = map(int, placement.split(","))
    assert client_cpu != server_cpu
    assert {client_cpu, server_cpu} <= os.sched_getaffinity(0)
    os.sched_setaffinity(0, {client_cpu})
servers = {"base": "./base", "candidate": "./bcache", "redis": shutil.which("redis-server")}
set_trial = os.getenv("SET_TRIAL")
if set_trial:
    servers["replay"] = None
    if os.getenv("SET_COMPARE"):
        servers["prefix"] = "./prefix"
elif os.getenv("BULK_FLOOR"):
    servers = {"redis": servers["redis"], "replay": None}
size = int(os.getenv("KEYSPACE", "262144"))
assert size >= 1024 and size % 256 == 0
names = list(map(key, range(size)))
keys = list(map(bulk, names))
initial = [bulk(val(i)) for i in range(size)]
get = b"*2\r\n$3\r\nGET\r\n"
put = b"*3\r\n$3\r\nSET\r\n"


def cpu(pid):
    return int(Path(f"/proc/{pid}/schedstat").read_text().split()[0])


def verify(a):
    # A previous absent probe is stale after insertion, even within one group.
    for n in (31, 32, 33, 63, 64, 65, 1024):
        ks = [key(size + j % 19) for j in range(n)]
        vs = [val(j) for j in range(n)]
        if n == 65:
            ks[35] = b"binary\0"
            vs[4] = b""
        last = dict(zip(ks, vs))
        cmd = frame(b"MSET", *(part for pair in zip(ks, vs) for part in pair))
        a.socket.sendall(cmd[:-1])
        exchange(a, cmd[-1:], ok)
        exchange(a, frame(b"MGET", *ks), b"*%d\r\n" % n + b"".join(bulk(last[k]) for k in ks))
        exchange(a, frame(b"DEL", *last), b":%d\r\n" % len(last))
    exchange(a, frame(b"LPUSH", b"list", b"x"), b":1\r\n")
    exchange(a, frame(b"SET", b"ttl", b"x", b"PX", b"60000"), ok)
    exchange(a, frame(b"MSET", b"list", b"a", b"ttl", b"b"), ok)
    exchange(a, frame(b"PTTL", b"ttl"), b":-1\r\n")
    exchange(a, frame(b"MSETNX", b"new", b"x", b"list", b"y"), b":0\r\n")
    exchange(a, frame(b"MGET", b"list", b"ttl", b"new"), b"*3\r\n"+bulk(b"a")+bulk(b"b")+b"$-1\r\n")
    exchange(a, frame(b"DEL", b"list", b"ttl"), b":2\r\n")
    # A later frame may change type, length or key after speculative lookup.
    pipe = [frame(b"GET", names[0])] * 32
    reply = [initial[0]] * 32
    pipe[17], reply[17] = frame(b"SET", b"x", b"1"), ok
    pipe[18], reply[18] = frame(b"GET", b"x"), bulk(b"1")
    exchange(a, b"".join(pipe), b"".join(reply))
    exchange(a, frame(b"DEL", b"x"), b":1\r\n")


def traces(block):
    rng = random.Random(525 + block)
    state = initial.copy()
    cases = [(op, w, d) for w, d in [(32, size), (256, size), (1024, size), (256, 256)]
             for op in ("mget", "mset", "get", "set")]
    if set_trial:
        cases = [case for case in cases if case[0] == "set"]
        cases.append(("set", 256, 1))
    for op, w, domain in rng.sample(cases, len(cases)):
        count = max(256, 65536 // w)
        req, rep, touched = [], [], set()
        for j in range(count+16):
            ids = rng.choices(range(domain), k=w)
            if op in ("mset", "set"):
                touched.update(ids)
                parts = []
                for i in ids:
                    state[i] = bulk(val(rng.getrandbits(32)))
                    parts.append(keys[i] + state[i])
                if op == "mset":
                    req.append(b"*%d\r\n$4\r\nMSET\r\n" % (2*w+1) + b"".join(parts))
                    rep.append(ok)
                else:
                    req.append(b"".join(put+p for p in parts))
                    rep.append(ok*w)
            else:
                data = b"".join(state[i] for i in ids)
                if op == "mget":
                    req.append(b"*%d\r\n$4\r\nMGET\r\n" % (w+1) + b"".join(keys[i] for i in ids))
                    rep.append(b"*%d\r\n" % w + data)
                else:
                    req.append(b"".join(get+keys[i] for i in ids))
                    rep.append(data)
        checks = []
        changed = sorted(touched)
        for off in range(0, len(changed), 256):
            batch = changed[off:off+256]
            checks.append((b"".join(get+keys[i] for i in batch), b"".join(state[i] for i in batch)))
        yield (op, w, domain, count, b"".join(req), b"".join(rep), checks)

    if set_trial:
        # Disjoint shapes after the primary runs. Sixteen warmups cover
        # the complete 1024-key working set before timed overwrites.
        w, count = 256, 256
        for op in ("wide", "mixed", "insert"):
            req, final = [], {}
            domain = (count+16)*w if op == "insert" else 1024
            order = list(range(domain))
            rng.shuffle(order)
            for j in range((count+16)*w):
                i = order[j % domain] + (size if op == "insert" else 0)
                length = 8 if op == "insert" or (op == "mixed" and j%2) else 64
                final[i] = bulk(rng.randbytes(length))
                req.append(put + bulk(key(i)) + final[i])
            checks = []
            changed = sorted(final)
            for off in range(0, len(changed), 256):
                batch = changed[off:off+256]
                checks.append((b"".join(get+bulk(key(i)) for i in batch), b"".join(final[i] for i in batch)))
            yield (op, w, domain, count, b"".join(req), ok*w*(count+16), checks)


def place_peer():
    if placement:
        os.sched_setaffinity(0, {server_cpu})


def replay(block, cases):
    # An optimistic transport reference. No parsing, storage or scheduling
    # via the server event loop. The responding thread already knows every byte.
    with socket.socket() as listener, ThreadPoolExecutor(1, initializer=place_peer) as pool:
        listener.bind(("127.0.0.1", 0))
        listener.listen()
        with socket.create_connection(listener.getsockname()) as client, listener.accept()[0] as peer:
            for sock in (client, peer):
                sock.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
            for op, w, domain, count, req, rep, _ in cases:
                width, reply = len(req)//(count+16), len(rep)//(count+16)
                assert width <= 65536 and reply <= 16384
                ns = (ct.c_uint64 * (count+16))()
                pending = pool.submit(lib.replay, peer.fileno(), count+16, width, rep, reply)
                try:
                    assert lib.point(client.fileno(), count+16, req, width, rep, reply, ns) == 0
                except BaseException:
                    client.close()
                    raise
                assert pending.result() == 0
                samples = ns[16:]
                print("bulk", block, "replay", op, w, domain, count, sum(samples)/count,
                      sorted(samples)[count*99//100], 0, flush=True)


for block in range(int(os.getenv("BLOCKS", "7"))):
    cases = list(traces(block))
    modes = list(servers)
    random.Random(109 + block).shuffle(modes)
    for mode in modes:
        if mode == "replay":
            replay(block, cases)
            continue
        with server(servers[mode]) as (a, b):
            if placement:
                os.sched_setaffinity(a.pid, {server_cpu})
                assert os.sched_getaffinity(a.pid) == {server_cpu}
            s = a.socket
            s.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
            for start in range(0, size, 256):
                exchange(a, b"".join(put+keys[i]+initial[i] for i in range(start, start+256)), ok*256)
            verify(a)
            s.settimeout(5)
            for op, w, domain, count, req, rep, checks in cases:
                width, reply = len(req)//(count+16), len(rep)//(count+16)
                for j in range(16):
                    exchange(a, req[j*width:(j+1)*width], rep[j*reply:(j+1)*reply])
                ns = (ct.c_uint64 * count)()
                requests, expected = req[16*width:], rep[16*reply:]
                s.setblocking(True)
                before = cpu(a.pid)
                assert lib.point(s.fileno(), count, requests, width, expected, reply, ns) == 0, (mode, op, w)
                used = cpu(a.pid)-before
                s.settimeout(5)
                for payload, result in checks:
                    exchange(b, payload, result)
                print("bulk", block, mode, op, w, domain, count, sum(ns)/count,
                      sorted(ns)[count*99//100], used/(w*count), flush=True)
    del cases
