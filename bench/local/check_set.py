"""Verify the grant, committed prefix and ordinary command boundaries."""

from harness import *

os.environ["SPIN"] = "0"
buf = ct.create_string_buffer(120)


def queued(p, expected):
    n = lib.one(p, len(p), buf)
    assert n == len(expected) and buf.raw[:n] == expected, (n, buf.raw[:n], expected)


def put(k, v):
    p = frame(b"SET", k, v)
    if lib.direct_set(p, len(p)):
        return 1
    queued(p, ok)
    return 0


def check(k, v):
    p = frame(b"GET", k)
    n = lib.probe(p, len(p), buf)
    if not n:
        queued(p, bulk(v))
    else:
        assert buf.raw[:n] == bulk(v), (buf.raw[:n], v)


def park(grant=True):
    end = time.monotonic() + 0.1
    while not lib.sleeping() or (grant and not lib.grant_open()):
        assert time.monotonic() < end


# Lose the producer and the control socket without end_run. The server owns
# its mapping and must still drain the acknowledged prefix before TCP GET.
with mapped(True) as (a, b):
    lib.enable(2)
    lib.begin_run(1, 64, ct.c_uint64(a.owner))
    a.socket.sendall(b"PING\r\n")
    park()
    wire = frame(b"SET", b"abandoned", b"ok")
    child = os.fork()
    if not child:
        os._exit(0 if lib.direct_set(wire, len(wire)) else 1)
    assert os.waitpid(child, 0)[1] == 0
    a.socket.shutdown(socket.SHUT_RDWR)
    assert b("GET abandoned") == b"ok"

with mapped(True) as (a, b):
    lib.enable(2)
    with burst(a, 1, 64):
        park()
        assert put(b"expiry", b"before")
        time.sleep(0.55)
        late = frame(b"SET", b"expiry", b"late")
        assert not lib.direct_set(late, len(late))
    assert b("GET expiry") == b"before"
    print("lost producer and session expiry passed")

with mapped(True) as (a, b):
    lib.enable(2)
    with burst(a, 1, 64):
        park()
        for p in (
            b"",
            frame(b"GET", b"x"),
            frame(b"SET", b"x", b"a", b"NX"),
            frame(b"SET", b"x", b"a") * 2,
            frame(b"SET", b"x", b"! " * 60),
        ):
            assert not lib.direct_set(p, len(p))
        keys = [b"", b"a\0\r\n", b"count"]
        for k in keys:
            assert put(k, b"1")
            check(k, b"1")
        assert b("INCR count") == b":2"
        check(b"count", b"2")
        for k in keys[:2]:
            exchange(b, frame(b"GET", k), bulk(b"1"))
        for j in range(500):
            v = val(j)
            put(b"x", v)
            check(b"x", v)
        assert b("GET x") == v
        put(b"x", b"large" * 15)
        check(b"x", b"large" * 15)
        assert b("SET x tcp") == b"+OK"
        check(b"x", b"tcp")
        put(b"x", b"last")
        assert b("DEL x") == b":1"
        assert b("GET x") == b"$-1"
        put(b"x", b"gone")
        assert b("FLUSHDB") == b"+OK"
        assert b("GET x") == b"$-1"
        assert b("SET expires 1 EX 60") == b"+OK"
        queued(frame(b"GET", b"expires"), bulk(b"1"))
        park(False)
        assert not put(b"expires", b"2")
        assert b("TTL expires") == b":-1"
    with burst(a, 1, 64):
        park()
        assert put(b"close", b"committed")
    assert b("GET close") == b"committed"
    with cf.ThreadPoolExecutor(3) as pool:
        p = frame(b"GET", b"race")
        with burst(a, 1, 64):
            park()
            put(b"race", b"a" * 32)
            jobs = [pool.submit(lib.race, p, len(p), 200000) for _ in range(3)]
            direct = 0
            for j in range(5000):
                v = bytes([j % 256]) * 32
                direct += put(b"race", v)
                check(b"race", v)
                if j % 79 == 0:
                    exchange(b, p, bulk(v))
                    exchange(b, frame(b"SET", b"race", b"z" * 32), ok)
                    check(b"race", b"z" * 32)
            assert direct > 0
            counts = [job.result() for job in jobs]
            assert min(counts) > 0, counts
            print("direct commits", direct, "concurrent intact reads", sum(counts))
    print(
        "framing, binary keys, rollover, large values, TCP ordering, TTL and close passed"
    )
    for _ in range(5):
        with burst(a, 1, 64):
            park()
            assert put(b"idle", b"1")
            before = usage(a)[0]
            start = time.monotonic_ns()
            time.sleep(0.25)
            print(
                "idle CPU %",
                100 * (usage(a)[0] - before) / (time.monotonic_ns() - start),
            )
            assert lib.wake_count() == 0
        assert b("GET idle") == b"1"

# Every TCP read starts after the observed lower bound was acknowledged.
# A concurrent SET may advance it, but a stale reply cannot satisfy it.
with mapped(True) as (a, b), cf.ThreadPoolExecutor(1) as pool:
    lib.enable(2)
    with burst(a, 1, 64):
        park()
        assert put(b"serial", val(0))
        published = 0

        def observe():
            last = 0
            for _ in range(500):
                lower = published
                seen = int(b("GET serial"), 16)
                assert max(lower, last) <= seen <= 6000, (lower, last, seen)
                last = seen
            return last

        job = pool.submit(observe)
        for j in range(1, 6001):
            put(b"serial", val(j))
            published = j
        print("concurrent TCP high water mark", job.result())
        assert b("GET serial") == val(6000)

with mapped(True) as (a, b):
    lib.enable(2)
    keys = {}
    for j in range(4097):
        k = key(j)
        h = lib.index_for(k, len(k))
        if h in keys:
            other = keys[h]
            break
        keys[h] = k
    with burst(a, 1, 64):
        park()
        assert put(k, b"old")
        assert put(other, b"other")
        check(k, b"old")
        check(other, b"other")
        assert put(k, b"new")
        check(other, b"other")
        exchange(
            b, frame(b"GET", k) + frame(b"GET", other), bulk(b"new") + bulk(b"other")
        )
    print("same bucket keys remained distinct")

if os.getenv("BANK_MARK"):
    import signal

    # Freeze only our test child. A slow consumer must never let a producer
    # overwrite an acknowledged record or hide a newer value in bank two.
    with mapped(True) as (a, b):
        lib.enable(2)
        with burst(a, 1, 64):
            park()
            try:
                os.kill(a.pid, signal.SIGSTOP)
                assert os.WIFSTOPPED(os.waitpid(a.pid, os.WUNTRACED)[1])
                for j in range(256):
                    p = frame(b"SET", key(j % 255), val(j))
                    assert lib.direct_set(p, len(p))
                p = frame(b"SET", key(1), b"rejected")
                assert not lib.direct_set(p, len(p))
                for j in range(255):
                    p = frame(b"GET", key(j))
                    n = lib.probe(p, len(p), buf)
                    assert n and buf.raw[:n] == bulk(val(j or 255))
            finally:
                os.kill(a.pid, signal.SIGCONT)
            exchange(
                b,
                b"".join(frame(b"GET", key(i)) for i in range(255)),
                b"".join(bulk(val(i or 255)) for i in range(255)),
            )
        print("full banks, exact values, refusal and resume passed")

    with mapped(True) as (a, b):
        lib.enable(2)
        with burst(a, 1, 64):
            park()
            for j in range(2048):
                put(b"burst", val(j))
            park()
            before = usage(a)[0]
            start = time.monotonic_ns()
            time.sleep(0.2)
            print(
                "post-stream idle CPU %",
                100 * (usage(a)[0] - before) / (time.monotonic_ns() - start),
            )
            assert b("GET burst") == val(2047)

    # Two lost grants, separated by a successful commit, should suppress
    # proactive wakes until the next session.
    with mapped(True) as (a, b):
        lib.enable(2)
        with burst(a, 1, 64):
            for _ in range(2):
                park()
                assert put(b"hot", b"1")
                assert b("GET hot") == b"1"
                assert not put(b"hot", b"2")
            assert lib.backed_off()
            park()
            before = lib.wake_count()
            for i in range(128):
                assert put(b"hot", val(i))
            assert lib.wake_count() == before
            assert b("GET hot") == val(127)
        with burst(a, 1, 64):
            park()
            assert not lib.backed_off()
        print("interruption backoff and reset passed")
