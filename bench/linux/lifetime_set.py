"""One producer, server-owned mapping, single eight-byte SETs."""
import ctypes as ct
import os
import random
import signal
import time
from concurrent.futures import ThreadPoolExecutor

from handles import bind, ready, word
from harness import bulk, burst, exchange, frame, lib, mapped
from lifetime import enable, names, read, session

if not __debug__:
    raise RuntimeError("requires assertions")
lib.write_cost.restype = word
lib.lifetime_put.argtypes = [ct.c_int, word, word]
put = lib.lifetime_put


def grant(a, hint):
    assert lib.request_grant()
    enable(a)
    if hint:
        assert lib.prime_grant()


def value(i):
    return (i << 32) | (0xFFFFFFFF - i)


def data(i):
    return value(i).to_bytes(8, "little")


def check(hint):
    with session() as (a, b, ids, _):
        h = ids[0]
        assert not put(hint, h, value(0))
        grant(a, hint)
        assert not put(hint, 0, 1)
        assert put(hint, h, value(1)) == 1 and read(h) == data(1)
        assert b("GET key:00000000") == data(1)
        assert put(hint, h, value(2)) == 0
        grant(a, hint)
        assert put(hint, h, value(3)) == 1
        assert b("SET key:00000000 newerTCP") == b"+OK"
        assert not put(hint, h, value(4)) and read(h) == b"newerTCP"
        # Repeat the previous value across a revoke/regrant. An old hint
        # must still lose because the grant generation changed.
        grant(a, True)
        assert put(1, h, value(5)) == 1
        assert b("GET key:00000000") == data(5)
        grant(a, False)
        assert not put(1, h, value(6)) and read(h) == data(5)
        assert b("SET key:00000000 12345678 PX 50") == b"+OK"
        enable(a)
        assert not put(hint, h, value(7)) and read(h) is None
        time.sleep(0.08)
        assert b("GET key:00000000") == b"$-1"
        grant(a, hint)
        child = os.fork()
        if not child:
            if put(hint, h, value(8)) != 1:
                os._exit(1)
            os.kill(os.getpid(), signal.SIGKILL)
        assert os.waitpid(child, 0)[1] == signal.SIGKILL
        assert read(h) == data(8)
        assert b("GET key:00000000") == data(8)
        grant(a, hint)
        assert put(hint, h, value(9)) == 1
        os.kill(a.pid, signal.SIGKILL)
        os.waitid(os.P_PID, a.pid, os.WEXITED | os.WNOWAIT)
        assert lib.lifetime_dead() and read(h) is None
        assert not put(hint, h, value(10))
    with session() as (a, b, ids, _):
        grant(a, hint)
        assert not put(hint, h, value(11))
        assert b("GET key:00000000") == b"$-1"
    print("lifecycle passed", hint, flush=True)


def race(hint):
    with session() as (a, b, ids, _), ThreadPoolExecutor(1) as pool:
        h = ids[0]
        # Each competing GET closes the grant. Exactly the committed
        # prefix must be visible, including the last racing SET.
        committed = 0
        for turn in range(100):
            grant(a, hint)
            committed += 1
            assert put(hint, h, value(committed)) == 1
            future = pool.submit(b, "GET key:00000000")
            for _ in range(50000):
                result = put(hint, h, value(committed + 1))
                if not result:
                    break
                assert result == 1
                committed += 1
                assert read(h) == data(committed)
            assert future.result(timeout=2) == data(committed)
            assert not put(hint, h, value(committed + 1))
        print("race passed", hint, committed, flush=True)


def bench():
    # Time grant acquisition through the first TCP GET separately from
    # the native loop. Check all final values outside both intervals.
    rng = random.Random(531)
    for n in (1, 256, 65536):
        for block in range(21):
            indices = random.Random(600 + block).choices(range(256), k=n)
            values = (word * n)(*(value(i) for i in range(n)))
            final = dict(zip(indices, range(n)))
            first = frame(b"GET", names[indices[-1]])
            reply = bulk(data(n - 1))
            requests = b"".join(frame(b"GET", names[i]) for i in final)
            answers = b"".join(bulk(data(j)) for j in final.values())
            for mode in rng.sample([0, 1, 2], 3):
                with session() if mode else mapped("cells") as ctx:
                    a, b = ctx[:2]
                    if mode:
                        handles = ctx[2]
                    else:
                        lib.enable(3)
                        handles = bind(names)
                    ids = (word * n)(*(handles[i] for i in indices))
                    if mode == 1 and n == 65536:
                        print("scratch", block, lib.write_cost(3, ids, values, n))
                    start = time.monotonic_ns()
                    if mode:
                        grant(a, mode == 2)
                        loop = lib.write_cost(mode, ids, values, n)
                        before = time.monotonic_ns()
                        exchange(b, first, reply)
                        end = time.monotonic_ns()
                    else:
                        with burst(a, 1, 64):
                            ready(handles[-1])
                            loop = lib.write_cost(mode, ids, values, n)
                            before = time.monotonic_ns()
                            exchange(b, first, reply)
                            end = time.monotonic_ns()
                    exchange(b, requests, answers)
                    print("trial", n, block, mode, loop, end - before, end - start,
                          flush=True)


if __name__ == "__main__":
    for hint in (0, 1):
        check(hint)
        race(hint)
    bench()
