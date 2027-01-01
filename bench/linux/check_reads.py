"""Exercise response boundaries and mixed-type reads through redis-py."""
import os
import random
import shutil
import time

import redis
from harness import server

if not __debug__:
    raise RuntimeError("assertions required")


def check(r):
    rng = random.Random(42)
    keys = [i.to_bytes(2, "little")+rng.randbytes(i % 17) for i in range(12200)]
    lengths = (0, 9, 10, 99, 100, 999, 1000, 9999, 10000)
    values = {k: rng.randbytes(lengths[i % len(lengths)] if i < 64 else 23)
              for i, k in enumerate(keys)}
    fields = {keys[i]: values[keys[i]] for i in range(32)}
    assert r.hset("hash", mapping=fields) == len(fields)
    assert r.hmget("hash", list(fields)) == list(fields.values())
    for i in range(0, len(keys), 200):
        p = r.pipeline(transaction=False)
        for k in keys[i:i+200]:
            p.set(k, values[k], ex=3600)
        assert p.execute() == [True]*200
        sample = rng.sample(keys[:i+200], 36)
        sample[1:4] = [b"missing", b"hash", sample[0]]
        for n in (7, 8, 9, 16, 31, 32, 33, 36):
            assert r.mget(sample[:n]) == [values.get(k) for k in sample[:n]]
    # Equal-width runs may include an intervening write, a wrong type or
    # a lazy removal that moves the row at the end of the table.
    assert r.select(1)
    for length in (1, 7, 8, 9, 15, 16, 17, 64):
        names = [bytes([i])*length for i in range(40)]
        assert r.mset(dict(zip(names, names)))
        assert r.delete(names[1]) == 1
        assert r.hset(names[1], "field", "value") == 1
        assert r.pexpire(names[0], 5)
        time.sleep(.015)
        for n in (7, 8, 9, 15, 16, 31, 32, 33):
            p = r.pipeline(transaction=False)
            for name in names[:n]:
                p.get(name)
            answers = p.execute(raise_on_error=False)
            assert answers[0] is None and isinstance(answers[1], redis.ResponseError)
            assert answers[2:] == names[2:n]
            p = r.pipeline(transaction=False)
            for name in names[2:7]:
                p.get(name)
            p.set(names[0], names[3])
            for name in (names[0], names[3], names[0]):
                p.get(name)
            assert p.execute() == names[2:7]+[True]+[names[3]]*3
            assert r.delete(names[0]) == 1
    assert r.select(0)
    for k in fields:
        assert r.get(k) == fields[k]
    assert r.delete(*keys[64::2]) == len(keys[64::2])
    for k in keys[64::2]:
        del values[k]
    assert r.set("gone", "x", px=20)
    time.sleep(0.04)
    for i in range(200):
        sample = [b"gone", keys[i], b"hash", b"gone", keys[i]]+rng.sample(keys, 20)
        assert r.mget(sample) == [values.get(k) for k in sample]


for binary in [shutil.which("redis-server"), *os.getenv("BUILDS", "bcache").split()]:
    for protocol in (2, 3):
        with server(binary) as (a, _), redis.Redis(port=a.port, protocol=protocol,
                                                   socket_timeout=5) as r:
            check(r)
            print("checked", binary, protocol, flush=True)
