"""Paired scan and first-touch Linux handoff. One trusted writer."""
import os
import random
from time import monotonic_ns as now

from lifetime_drain import recovery, verify
from lifetime_set import (bulk, check, data, exchange, frame, grant, lib, names,
                          race, session, value, word)


def bench():
    rng = random.Random(577)
    n = 65536
    values = (word * n)(*map(value, range(n)))
    for block in range(31):
        order = rng.choices(range(256), k=n)
        last = dict(zip(order, range(n)))
        expected = (word * n)(*(value(last[i]) for i in order))
        keys = [255] + rng.sample(range(255), 255)
        cases = rng.sample([0, 1, 16, 256], 4)
        for sparse in rng.sample([0, 1], 2):
            if sparse:
                os.environ.pop("BC_SCAN_CONTROL", None)
            else:
                os.environ["BC_SCAN_CONTROL"] = "1"
            with session() as (a, b, handles, _):
                ids = (word * n)(*(handles[i] for i in order))
                grant(a, True)
                write = lib.write_cost(2, ids, values, n)
                get = lib.lifetime_cost(1, ids, expected, n)
                final = [data(last[i]) for i in range(256)]
                verify(b, final)
                print("loops", block, sparse, n, write, get)
                for k in cases:
                    batch = (word * k)(*(handles[i] for i in keys[:k]))
                    vals = (word * k)(*(value(100000+k+i) for i in keys[:k]))
                    for i in keys[:k]:
                        final[i] = data(100000+k+i)
                    request = frame(b"GET", names[-1]), bulk(final[-1])
                    start = now()
                    grant(a, True)
                    ready = now()
                    first = lib.write_cost(2, batch, vals, k)
                    sent = now()
                    exchange(b, *request)
                    end = now()
                    verify(b, final)
                    print("cycle", block, sparse, k, ready-start, first,
                          end-sent, end-start, flush=True)


if __name__ == "__main__":
    os.environ.pop("BC_SCAN_CONTROL", None)
    recovery()
    for hint in (0, 1):
        check(hint)
        race(hint)
    bench()
