"""Repeated resizes and replacement at a fixed logical cache size.
Run with bench/local on PYTHONPATH. Use only private disposable servers.
"""
import ctypes as ct
import os
from pathlib import Path
import random
import shutil
import time

from harness import bulk, exchange, frame, ok, server
from shards import memory

if not __debug__:
    raise RuntimeError("assertions required")

count = 32768
steps = int(os.getenv("CYCLES", "8"))
assert steps >= 2
sizes = (48, 64, 80, 112, 128, 160, 512, 1024)
deleted = b":1\r\n"
missing = b"$-1\r\n"
clock_id = ct.CDLL(None).clock_getcpuclockid
clock_id.argtypes = [ct.c_int, ct.POINTER(ct.c_int)]
clock_id.restype = ct.c_int


def name(i, generation):
    return b"user:%05d:%05d" % (i, generation)


def payload(i, gen, size):
    assert size >= 8
    return i.to_bytes(4, "little")+gen.to_bytes(4, "little")+bytes([(i+gen)%256])*(size-8)


def batches(wires, width=64):
    send, expect = [], []
    for q, r in wires:
        send.append(q)
        expect.append(r)
        if len(send) == width:
            yield b"".join(send), b"".join(expect), len(send)
            send.clear()
            expect.clear()
    if send:
        yield b"".join(send), b"".join(expect), len(send)


def check(peer, state, absent):
    # Independent full readback on a second connection. Keep the response
    # burst bounded even during the allocation spike.
    for q, r, _ in batches(((frame(b"GET", k), bulk(v)) for k, v in state), 16):
        exchange(peer, q, r)
    for q, r, _ in batches(((frame(b"GET", k), missing) for k in absent)):
        exchange(peer, q, r)
    assert peer("DBSIZE") == b":%d" % count
    for i in range(0, count, 1023):
        ttl = int(peer(("PTTL", state[i][0].decode()))[1:])
        assert 0 < ttl <= 3600000 if i%2 else ttl == -1


def updates(state, order, cycle, scenario, phase, absent):
    for i in order:
        old, _ = state[i]
        if phase == "turn" and (i//8+cycle)%8 == 0:
            yield frame(b"DEL", old), deleted
            absent.append(old)
            key = name(i, cycle)
        else:
            key = old
        if phase == "inflate":
            size = 4080+(i%3)  # 4096 total bytes falls on the page boundary.
        elif phase == "settle":
            size = 64
        else:
            size = sizes[(i+(cycle if scenario == "resize" else 0)) % len(sizes)]
        v = payload(i, cycle, size)
        state[i] = key, v
        ttl = ((b"PX", b"3600000") if cycle%2 else (b"EX", b"3600")) if i%2 else ()
        yield frame(b"SET", key, v, *ttl), ok


def purge(client, peer, pid, state, label, block, scenario, clock):
    # The server handles a PING behind PURGE on the same connection.
    # Include the observed stall rather than timing a later idle command.
    for attempt in (1, 2):
        before = memory(pid)
        first = time.clock_gettime_ns(clock.value)
        start = time.monotonic_ns()
        exchange(client, frame(b"MEMORY", b"PURGE")+frame(b"PING"), ok+b"+PONG\r\n")
        elapsed = time.monotonic_ns()-start
        cpu = time.clock_gettime_ns(clock.value)-first
        after = memory(pid)
        print("purge", block, scenario, label, attempt, *before, *after,
              elapsed, cpu, flush=True)
    check(peer, state, [])


def run(binary, label, block, scenario):
    rng = random.Random(49121+block)
    state = [(name(i, 0), b"") for i in range(count)]
    order = list(range(count))
    with server(binary) as (client, peer):
        clock = ct.c_int()
        assert clock_id(client.pid, ct.byref(clock)) == 0
        phases = ["fill"]+["turn"]*steps+["inflate", "settle", "regrow"]
        for cycle, phase in enumerate(phases):
            rng.shuffle(order)
            absent = []
            requests = list(batches(updates(state, order, cycle, scenario, phase, absent), 32))
            before = time.clock_gettime_ns(clock.value)
            for q, r, _ in requests:
                exchange(client, q, r)
            used = time.clock_gettime_ns(clock.value)-before
            commands = sum(n for _, _, n in requests)
            del requests
            assert commands == count + (count//8 if phase == "turn" else 0)
            assert len(absent) == commands-count
            check(peer, state, absent)
            if phase == "settle":
                time.sleep(1)
            rss, pss = memory(client.pid)
            peak = int(Path(f"/proc/{client.pid}/status").read_text().split("VmHWM:")[1].split()[0])*1024
            logical = sum(len(k)+len(v) for k, v in state)
            assert used > 0 and rss >= pss > 0
            print("churn", block, scenario, label, cycle, phase, count, logical,
                  commands, used, rss, pss, peak, flush=True)
            if phase == "settle":
                purge(client, peer, client.pid, state, label, block, scenario, clock)


if __name__ == "__main__":
    modes = {"bcache": os.environ["BIN"], "redis": shutil.which("redis-server")}
    if "CANDIDATE" in os.environ:
        modes["candidate"] = os.environ["CANDIDATE"]
    for block in range(int(os.getenv("BLOCKS", "5"))):
        rng = random.Random(7108+block)
        for scenario in rng.sample(["stable","resize"], 2):
            for label in rng.sample(list(modes), len(modes)):
                run(modes[label], label, block, scenario)
