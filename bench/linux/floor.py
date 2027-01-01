"""Transport controls. Only the real servers in service.py execute SET."""
from array import array
from concurrent.futures import ThreadPoolExecutor
from contextlib import ExitStack
import ctypes as ct
import os
import random
import socket
import time

from service import (clients, cycle, depth, driver, keys, length, measure,
                     peer, prepare, rounds, working)

replay = driver.replay_set
replay.restype = ct.c_int
replay.argtypes = [ct.POINTER(ct.c_int), ct.c_uint, ct.c_uint, ct.c_uint,
                   ct.c_uint, ct.c_char_p, ct.c_uint, ct.c_uint, ct.c_uint,
                   ct.POINTER(ct.c_uint16), ct.c_char_p, ct.c_char_p]


def run(mode, args, rows):
    seed, size, data, values = args
    sample = seed[0]
    key = sample.index(keys[0])
    value = sample.index(b"_"*length)
    assert len(sample)*depth == size and len(rows) == clients*cycle*depth
    assert rows.itemsize == 2 and len(keys) == 65536
    indices = (ct.c_uint16 * len(rows)).from_buffer(rows)
    store = ct.create_string_buffer(b"_"*(len(keys)*length))
    buf = ct.create_string_buffer(size*clients)
    src = (ct.c_int * clients)()
    dst = (ct.c_int * clients)()
    lat = (ct.c_uint64 * (clients*rounds))()
    mid = (ct.c_uint * clients)()

    def respond():
        os.sched_setaffinity(0, {peer})
        start = time.thread_time_ns()
        rc = replay(dst, size, cycle, rounds, mode, sample, key, value,
                    length, indices, store, buf)
        return rc, time.thread_time_ns()-start

    with ExitStack() as stack:
        listener = stack.enter_context(socket.socket())
        listener.bind(("127.0.0.1", 0))
        listener.listen()
        for i in range(clients):
            client = stack.enter_context(socket.create_connection(listener.getsockname(), 5))
            server = stack.enter_context(listener.accept()[0])
            for s in client, server:
                s.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
            src[i], dst[i] = client.fileno(), server.fileno()
        with ThreadPoolExecutor(1) as pool:
            job = pool.submit(respond)
            start = time.thread_time_ns()
            elapsed = measure(src, data, size, cycle, rounds, lat, mid)
            client_cpu = time.thread_time_ns()-start
            rc, cpu = job.result()
        assert rc == 0 and elapsed and all(lat) and sum(mid) == clients*rounds//2
        if mode >= 2:
            assert store.raw[:-1] == b"".join(values)
        return clients*depth*rounds, elapsed, cpu, client_cpu, sorted(lat)[len(lat)*99//100]


modes = [2, 3, 4] if os.getenv("CLOCK_GROUPS") == "1" else [0, 1, 2, 3]
for block in range(int(os.getenv("BLOCKS", "5"))):
    rng = random.Random(3167+block)
    for expiry in rng.sample([False, True], 2):
        rows = array("H")
        args = prepare(block, expiry, rows)
        for mode in rng.sample(modes, len(modes)):
            print("floor", block, working, length, int(expiry), mode,
                  *run(mode, args, rows), flush=True)
