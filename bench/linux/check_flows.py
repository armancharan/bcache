"""Application-level TCP checks using redis-py 6.4.0. Disposable servers only."""
from concurrent.futures import ThreadPoolExecutor
from contextlib import ExitStack
import os
import shutil
from threading import Barrier
import time

import redis
from redis.backoff import NoBackoff
from redis.retry import Retry

from harness import server

if not __debug__:
    raise RuntimeError("assertions required")


def wait_until_expired(r, key):
    start = time.monotonic()
    while r.exists(key):
        if time.monotonic()-start > 5:
            raise TimeoutError(key)
        time.sleep(.005)
    assert r.pttl(key) == -2


def sessions(a, b):
    key = b"session:\0\xff"
    initial = b"\x00\x01hello\r\n"*19
    refresh = initial[::-1]
    assert a.set(key, initial, nx=True, px=30000)
    deadline = b.pexpiretime(key)
    assert deadline > 0
    assert b.set(key, b"loser", nx=True, ex=3600) is None
    assert a.pexpiretime(key) == deadline
    assert a.get(key) == initial
    assert a.set(key, refresh, xx=True, get=True, keepttl=True) == initial
    assert b.pexpiretime(key) == deadline
    assert b.getex(key, ex=3600) == refresh
    assert deadline < a.pexpiretime(key)
    assert a.getdel(key) == refresh and b.getdel(key) is None
    assert b.set(key, initial, xx=True, ex=30) is None
    assert a.set(key, refresh, nx=True, px=75)
    wait_until_expired(b, key)
    assert a.getex(key, ex=300) is None
    assert a.set(key, initial, nx=True, ex=60)
    assert b.getdel(key) == initial


def watched(a, b):
    key = b"version"
    assert a.set(key, b"v1", ex=60)
    with a.pipeline() as tx:
        tx.watch(key)
        assert tx.get(key) == b"v1"
        assert b.set(key, b"v2", xx=True, keepttl=True)
        tx.multi()
        tx.set(key, b"stale")
        tx.set("side-effect", b"bad")
        try:
            tx.execute()
        except redis.WatchError:
            pass
        else:
            raise AssertionError("stale transaction committed")
        assert b.mget(key, "side-effect") == [b"v2", None]
        tx.watch(key)
        assert b.set(key, b"no", nx=True) is None
        tx.multi()
        tx.set(key, b"v3", keepttl=True)
        assert tx.execute() == [True]
    assert b.get(key) == b"v3" and b.pttl(key) > 0
    assert b.delete(key) == 1


def profile(a, b):
    key = b"profile:\x00"
    fields = {b"name": b"abc", b"visits": b"4", b"payload": bytes(range(256))}
    assert a.hset(key, mapping=fields) == 3
    assert b.hgetall(key) == fields
    assert a.hsetnx(key, "name", "changed") == 0
    assert b.hincrby(key, "visits", -2) == 2
    assert a.hmget(key, "name", "visits", "x", "name") == [b"abc", b"2", None, b"abc"]
    assert a.hexpire(key, 300, "name", "missing", nx=True) == [1, -2]
    assert b.hexpire(key, 100, "name", nx=True) == [0]
    assert b.hset(key, "name", b"updated") == 0
    assert a.httl(key, "name", "missing") == [-1, -2]
    assert a.set("a", b"\x00")
    assert a.set("b", b"")
    assert b.mget("a", key, "b", "missing", "a") == [b"\x00", None, b"", None, b"\x00"]
    # A wrong-type error occupies one reply. Later commands must still run.
    for transaction in (False, True):
        with b.pipeline(transaction=transaction) as pipe:
            pipe.get("a").get(key).hincrby(key, "visits", 1).get("b")
            result = pipe.execute(raise_on_error=False)
            assert result[0] == b"\x00" and result[3] == b""
            assert isinstance(result[1], redis.ResponseError) and "WRONGTYPE" in str(result[1])
            assert result[2] == 3+int(transaction)
    assert a.hget(key, "visits") == b"4"
    assert b.delete(key, "a", "b") == 3


def limiter(a, b):
    key = b"requests:customer"
    clients, rounds = 12, 128
    ready = Barrier(clients)

    def work(_):
        observations = []
        ready.wait(timeout=15)
        for _ in range(rounds):
            with a.pipeline(transaction=True) as tx:
                tx.incr(key).expire(key, 3600, nx=True).get(key).pexpiretime(key)
                number, installed, stored, deadline = tx.execute()
            assert number == int(stored)
            assert installed == (number == 1)
            observations.append((number, deadline))
        return observations

    with ThreadPoolExecutor(max_workers=clients) as pool:
        rows = [row for chunk in pool.map(work, range(clients)) for row in chunk]
    assert sorted(n for n, _ in rows) == list(range(1, clients*rounds+1))
    assert {end for _, end in rows} == {b.pexpiretime(key)}
    assert b.pttl(key) > 0 and int(b.get(key)) == len(rows)
    assert b.pexpire(key, 75)
    wait_until_expired(a, key)
    assert b.incr(key) == 1 and a.pttl(key) == -1
    assert a.delete(key) == 1


def run(binary, protocol):
    with server(binary) as (control, _), ExitStack() as stack:
        def connect():
            r = redis.Redis(host="127.0.0.1", port=control.port, protocol=protocol,
                            socket_timeout=5, socket_connect_timeout=5,
                            retry=Retry(NoBackoff(), 0))
            stack.callback(r.close)
            assert r.ping()
            return r

        a, b = connect(), connect()
        for flow in (sessions, watched, profile, limiter):
            flow(a, b)
            assert a.dbsize() == b.dbsize() == 0
            print(binary, protocol, flow.__name__, "ok", flush=True)


if __name__ == "__main__":
    print("redis-py", redis.__version__, flush=True)
    for protocol in (2, 3):
        for binary in (shutil.which("redis-server"), os.environ["BIN"]):
            run(binary, protocol)
