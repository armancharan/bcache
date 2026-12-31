"""Compare grant handoff strategies on isolated Linux loopback."""
import os
import random
import signal
from time import monotonic_ns as now

from lifetime_set import (bulk, check, data, exchange, frame, grant, lib, names,
                          put, race, read, session, value, word)

all_gets = b"".join(frame(b"GET", name) for name in names)
size = frame(b"DBSIZE"), b":256\r\n"


def verify(client, expected):
    exchange(client, all_gets, b"".join(map(bulk, expected)))


def recovery():
    with session() as (a, b, handles, _):
        grant(a, True)
        child = os.fork()
        if not child:
            for i, h in enumerate(handles):
                if put(1, h, value(i)) != 1:
                    os._exit(1)
            os.kill(os.getpid(), signal.SIGKILL)
        assert os.waitpid(child, 0)[1] == signal.SIGKILL
        exchange(b, frame(b"SET", names[-1], b"override"), b"+OK\r\n")
        assert not put(1, handles[100], value(500))
        grant(a, True)
        expected = list(map(data, range(255))) + [b"override"]
        assert list(map(read, handles)) == expected
        exchange(b, frame(b"GET", names[100]), bulk(expected[100]))
        verify(b, expected)
        grant(a, True)
        for i, h in enumerate(handles):
            assert put(1, h, value(i + 512)) == 1
        exchange(b, frame(b"GET", names[-1]), bulk(data(767)))
        os.kill(a.pid, signal.SIGKILL)
        os.waitid(os.P_PID, a.pid, os.WEXITED | os.WNOWAIT)
        assert lib.lifetime_dead() and not any(map(read, handles))
        assert not put(1, handles[1], value(99))
    with session() as (a, b, fresh, _):
        grant(a, True)
        assert not put(1, handles[1], value(99))
        exchange(b, frame(b"DBSIZE"), b":0\r\n")
    print("handoff recovery passed", flush=True)


def bench(blocks=31):
    rng = random.Random(47)
    n = 65536
    values = (word * n)(*map(value, range(n)))
    for block in range(blocks):
        order = rng.choices(range(256), k=n)
        last = dict(zip(order, range(n)))
        assert len(last) == 256
        expected = (word * n)(*(value(last[i]) for i in order))
        for mode in rng.sample(["full", "small", "default"], 3):
            os.environ["BC_DRAIN_TRIAL"] = mode
            with session() as (a, b, handles, _):
                ids = (word * n)(*(handles[i] for i in order))
                grant(a, True)
                write = lib.write_cost(2, ids, values, n)
                read_ns = lib.lifetime_cost(1, ids, expected, n)
                exchange(b, *size)
                verify(b, [data(last[i]) for i in range(256)])
                print("native_loop", block, mode, write, read_ns)
                for case in ("insert_get", "update_get", "insert_set",
                             "update_set", "clean", "plain"):
                    if case.startswith("insert"):
                        assert b("FLUSHDB") == b"+OK"
                    if case != "plain":
                        grant(a, True)
                    if case not in ("clean", "plain"):
                        start = 100000 * (block + 1) + 1000 * len(case)
                        # Distinct bytes even between adjacent cases.
                        start += 500 if case.endswith("set") else 0
                        final = [data(start + i) for i in range(256)]
                        batch = (word * 256)(*(value(start+i) for i in range(256)))
                        lib.write_cost(2, (word * 256)(*handles), batch, 256)
                    if case.endswith("set"):
                        final[-1] = b"override"
                        first = frame(b"SET", names[-1], final[-1]), b"+OK\r\n"
                    else:
                        first = frame(b"GET", names[-1]), bulk(final[-1])
                    second = frame(b"GET", names[250]), bulk(final[250])
                    t0 = now()
                    exchange(b, *first)
                    t1 = now()
                    exchange(b, *second)
                    t2 = now()
                    exchange(b, *size)
                    t3 = now()
                    verify(b, final)
                    print("handoff", block, mode, case, t1-t0, t2-t1, t3-t2,
                          t3-t0, flush=True)


if __name__ == "__main__":
    recovery()
    for hint in (0, 1):
        check(hint)
        race(hint)
    bench()
