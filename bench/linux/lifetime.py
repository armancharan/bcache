"""Linux server-owned mirror. Run in an isolated checkout on private loopback."""
from concurrent.futures import ThreadPoolExecutor
import contextlib
import ctypes as ct
import os
import random
import signal
import tempfile
import time

from handles import bind, ready, word
from harness import burst, exchange, frame, key, lib, mapped, server, usage, val

if not __debug__:
    raise RuntimeError("requires assertions")
os.environ["SPIN"] = "0"
lib.lifetime_cost.restype = word
lib.lifetime_read.argtypes = [word, ct.POINTER(word)]
binary = os.getenv("BIN", "./bcache")
names = [key(i) for i in range(256)]


def read(handle):
    value = word()
    if lib.lifetime_read(handle, ct.byref(value)):
        return bytes(value)


def enable(a):
    exchange(a, b"PING\r\n", b"+PONG\r\n")


@contextlib.contextmanager
def session():
    with tempfile.TemporaryFile() as f:
        size = lib.lifetime_attach(f.fileno())
        assert size > 0
        try:
            handles = bind(names)
            assert all(handles) and read(handles[0]) is None
            with server(binary, fd=f.fileno()) as (a, b):
                enable(a)
                assert not lib.lifetime_bind(a.pid + 1)
                assert lib.lifetime_bind(a.pid), "owner mismatch"
                yield a, b, handles, f
        finally:
            lib.detach()


def check():
    with session() as (a, b, ids, f):
        h = ids[0]
        assert read(h) is None
        assert b("SET key:00000000 abcdefgh") == b"+OK"
        assert read(h) == b"abcdefgh"
        assert not lib.registered_write(h, 42)
        os.kill(a.pid, signal.SIGSTOP)
        try:
            assert os.WIFSTOPPED(os.waitpid(a.pid, os.WUNTRACED)[1])
            time.sleep(0.65)
            assert read(h) == b"abcdefgh"
        finally:
            os.kill(a.pid, signal.SIGCONT)
        assert b("SET key:00000000 12345678") == b"+OK"
        assert read(h) == b"12345678"
        assert b("DEL key:00000000") == b":1" and read(h) is None
        assert b("SET key:00000000 12345678 PX 60") == b"+OK"
        assert read(h) is None
        time.sleep(0.10)
        assert b("GET key:00000000") == b"$-1" and read(h) is None
        enable(a)
        assert b("SET key:00000000 livekey0") == b"+OK"
        assert read(h) == b"livekey0"
        before = usage(a)[0]
        time.sleep(1.05)
        print("idle-main-ns", usage(a)[0] - before, flush=True)
        assert read(h) == b"livekey0"
        child = os.fork()
        if not child:
            os._exit(0 if read(h) == b"livekey0" else 1)
        assert os.waitpid(child, 0)[1] == 0
        # A reader dying mid-session must not hold a lock or strand the cache.
        child = os.fork()
        if not child:
            if read(h) != b"livekey0":
                os._exit(1)
            os.kill(os.getpid(), signal.SIGKILL)
        assert os.waitpid(child, 0)[1] == signal.SIGKILL
        assert read(h) == b"livekey0"
        race(b, h)
        os.kill(a.pid, signal.SIGKILL)
        os.waitid(os.P_PID, a.pid, os.WEXITED | os.WNOWAIT)
        assert read(h) is None and lib.lifetime_dead()
        with server(binary, fd=f.fileno()) as (other, _):
            enable(other)
            assert other("SET key:00000000 recycled") == b"+OK"
            assert lib.lifetime_dead() and read(h) is None
    assert read(h) is None
    with session() as (a, b, ids, _):
        assert b("GET key:00000000") == b"$-1"
        assert b("SET key:00000000 reborn00") == b"+OK"
        assert read(h) is None and read(ids[0]) == b"reborn00"
    print("owner death, stale mapping, restart and TTL passed", flush=True)


def race(b, h):
    def encoded(i):
        return i.to_bytes(4, "little") + (0xFFFFFFFF - i).to_bytes(4, "little")

    def store(i):
        exchange(b, frame(b"SET", names[0], encoded(i)), b"+OK\r\n")

    published = 0
    store(0)

    def observe():
        last = reads = 0
        while last < 2048 and reads < 2000000:
            low = published
            got = read(h)
            assert got is not None
            i = int.from_bytes(got[:4], "little")
            assert max(last, low) <= i <= 2048 and got == encoded(i)
            last = i
            reads += 1
        assert last == 2048
        return reads

    with ThreadPoolExecutor(1) as pool:
        job = pool.submit(observe)
        for i in range(1, 2049):
            store(i)
            published = i
            assert read(h) == encoded(i)
        print("concurrent reads", job.result(), flush=True)
    exchange(b, frame(b"SET", names[0], b"x" * 4097), b"+OK\r\n")
    assert read(h) is None
    store(2049)
    assert read(h) == encoded(2049)
    exchange(b, frame(b"SET", names[0], val(5)) + frame(b"DEL", names[0]),
             b"+OK\r\n:1\r\n")
    assert read(h) is None
    enable(b)
    store(2050)
    assert read(h) == encoded(2050)


@contextlib.contextmanager
def baseline():
    with mapped("cells") as (a, b):
        lib.enable(3)
        handles = bind(names)
        with burst(a, 1, 64):
            ready(handles[-1])
            yield a, b, handles, None


def bench():
    n = 65536
    rng = random.Random(107)
    for block in range(25):
        indices = random.Random(600 + block).choices(range(256), k=n)
        values = (word * n)(*(int.from_bytes(val(i), "little") for i in indices))
        for owned in rng.sample([0, 1], 2):
            ctx = session if owned else baseline
            with ctx() as (_, b, handles, _):
                ids = (word * n)(*(handles[i] for i in indices))
                for i, name in enumerate(names):
                    exchange(b, frame(b"SET", name, val(i)), b"+OK\r\n")
                elapsed = lib.lifetime_cost(owned, ids, values, n)
                print("sample", block, owned, n, elapsed, flush=True)


if __name__ == "__main__":
    check()
    bench()
