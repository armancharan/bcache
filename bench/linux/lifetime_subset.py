"""Compare unrestricted and declared write sets using the same client."""
import os
import random
import signal
from time import monotonic_ns as now

from lifetime import enable
from lifetime_drain import verify
from lifetime_set import (bulk, data, exchange, frame, grant, lib, names, put,
                          read, session, value, word)


def acquire(a, group):
    if group is None:
        grant(a, True)
    else:
        assert lib.request_subset(group, len(group))
        enable(a)
        assert lib.prime_subset(group, len(group))


def check_subset():
    with session() as (a, b, ids, _):
        group = (word * 2)(ids[63], ids[255])
        assert not lib.request_subset((word * 1)(0), 1)
        grant(a, True)
        assert put(1, ids[64], value(1)) == 1
        acquire(a, group)
        assert not put(1, ids[64], value(2))
        assert not put(0, ids[64], value(2))
        assert read(ids[64]) == data(1)
        # Stage the next request while this grant is active. The server
        # must still close its private copy of the original subset.
        assert lib.request_subset((word * 1)(ids[64]), 1)
        child = os.fork()
        if not child:
            if put(1, ids[255], value(3)) != 1:
                os._exit(1)
            os.kill(os.getpid(), signal.SIGKILL)
        assert os.waitpid(child, 0)[1] == signal.SIGKILL
        assert b("GET key:00000255") == data(3)
        enable(a)
        assert not put(1, ids[63], value(4))
        assert put(0, ids[64], value(5)) == 1
        assert b("GET key:00000064") == data(5)
        acquire(a, group)
        assert put(1, ids[63], value(6)) == 1
        os.kill(a.pid, signal.SIGKILL)
        os.waitid(os.P_PID, a.pid, os.WEXITED | os.WNOWAIT)
        assert lib.lifetime_dead() and read(ids[63]) is None
        assert not put(1, ids[63], value(7))
    with session() as (a, b, ids, _):
        assert not lib.request_subset(group, len(group))
        assert b("DBSIZE") == b":0"
    print("subset isolation, staged mask, producer and server deaths passed")


def bench():
    rng = random.Random(77)
    n = 65536
    values = (word * n)(*map(value, range(n)))
    for block in range(31):
        keys = [255] + rng.sample(range(255), 255)
        cases = rng.sample([0, 1, 16, 256], 4)
        order = rng.choices(keys[:16], k=n)
        last = dict(zip(order, range(n)))
        expected = (word * n)(*(value(last[i]) for i in order))
        for limited in rng.sample([0, 1], 2):
            with session() as (a, b, handles, _):
                ids = (word * n)(*(handles[i] for i in order))
                batch = (word * 256)(*handles)
                grant(a, True)
                lib.write_cost(2, batch, values, 256)
                final = list(map(data, range(256)))
                verify(b, final)
                hot = (word * 16)(*(handles[i] for i in keys[:16]))
                acquire(a, hot if limited else None)
                write = lib.write_cost(2, ids, values, n)
                get = lib.lifetime_cost(1, ids, expected, n)
                for i in last:
                    final[i] = data(last[i])
                verify(b, final)
                print("loops", block, limited, n, write, get)
                for k in cases:
                    group = (word * max(k, 1))(*(handles[i] for i in keys[:max(k, 1)]))
                    vals = (word * k)(*(value(100000+k+i) for i in keys[:k]))
                    for i in keys[:k]:
                        final[i] = data(100000+k+i)
                    request = frame(b"GET", names[-1]), bulk(final[-1])
                    start = now()
                    acquire(a, group if limited else None)
                    ready = now()
                    first = lib.write_cost(2, group, vals, k)
                    sent = now()
                    exchange(b, *request)
                    end = now()
                    verify(b, final)
                    print("cycle", block, limited, k, ready-start, first,
                          end-sent, end-start, flush=True)


if __name__ == "__main__":
    check_subset()
    bench()
