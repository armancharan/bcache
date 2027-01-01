"""Cost to publish known updates and observe the last one from a TCP peer."""
import os
import random
import shutil
from time import monotonic_ns as now

from harness import server
from lifetime_subset import (acquire, bulk, data, exchange, frame, lib, names,
                             session, value, verify, word)

rng = random.Random(739)
binary = os.environ["BIN"]
redis = shutil.which("redis-server")
assert redis
for block in range(21):
    order = rng.sample(range(256), 256)
    sizes = rng.sample([1, 16, 256], 3)
    for mode in rng.sample(["redis", "tcp", "direct"], 3):
        with (session() if mode == "direct" else
              server(redis if mode == "redis" else binary)) as ctx:
            a, b = ctx[:2]
            final = list(map(data, range(256)))
            exchange(a, b"".join(frame(b"SET", k, v) for k, v in zip(names, final)),
                     b"+OK\r\n" * 256)
            verify(b, final)
            for n in sizes:
                keys = order[:n]
                if mode == "direct":
                    ids = (word * n)(*(ctx[2][i] for i in keys))
                times = []
                for rep in range(22):
                    base = 100000*n + rep*256
                    for i in keys:
                        final[i] = data(base + i)
                    if mode == "direct":
                        vals = (word * n)(*(value(base+i) for i in keys))
                    else:
                        payload = b"".join(frame(b"SET", names[i], final[i]) for i in keys)
                        replies = b"+OK\r\n" * n
                    get = frame(b"GET", names[keys[-1]]), bulk(final[keys[-1]])
                    start = now()
                    if mode == "direct":
                        acquire(a, ids if n < 256 else None)
                        lib.write_cost(2, ids, vals, n)
                    else:
                        exchange(a, payload, replies)
                    exchange(b, *get)
                    end = now()
                    if rep >= 2:
                        times.append(end-start)
                verify(b, final)
                print("publish", block, mode, n, *times, flush=True)
