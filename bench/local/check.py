from harness import *

out = ct.create_string_buffer(120)


def hit(k, v):
    req = frame(b"GET", k)
    n = lib.probe(req, len(req), out)
    assert (out.raw[:n] if n else None) == v, (k, v, out.raw[:n])


def call(args, res):
    req = frame(*args)
    n = lib.one(req, len(req), out)
    assert n == len(res) and out.raw[:n] == res, (args, n, out.raw[:n])


with mapped() as (a, b):
    lib.enable(1)
    with burst(a, 1, 64):
        for k in (b"", b"k", b"abc\x00\r\n"):
            call((b"SET", k, b"old"), ok)
            hit(k, bulk(b"old"))
            call((b"SET", k, b"new"), ok)
            hit(k, bulk(b"new"))
            call((b"SET", k, b"x" * 60), ok)
            hit(k, None)
            call((b"GET", k), bulk(b"x" * 60))
            hit(k, None)
        # Publication also works on a vacant line without a previous GET.
        exchange(b, frame(b"SET", b"cold", b"a\x00b\r\n"), ok)
        hit(b"cold", bulk(b"a\x00b\r\n"))
        exchange(b, frame(b"SET", b"cold", b"ignored", b"NX"), b"$-1\r\n")
        hit(b"cold", None)
        call((b"GET", b"cold"), bulk(b"a\x00b\r\n"))
        k = b"x"
        call((b"SET", k, b"first"), ok)
        hit(k, bulk(b"first"))
        assert b("SET x second") == b"+OK"
        hit(k, bulk(b"second"))
        call((b"GET", k), bulk(b"second"))
        hit(k, bulk(b"second"))
        assert b("DEL x") == b":1"
        hit(k, None)
        call((b"GET", k), b"$-1\r\n")
        hit(k, None)
        call((b"SET", k, b"expire"), ok)
        assert b("PEXPIRE x 30") == b":1"
        hit(k, None)
        call((b"GET", k), bulk(b"expire"))
        hit(k, None)
        time.sleep(0.04)
        call((b"GET", k), b"$-1\r\n")
        call((b"SET", k, b"new"), ok)
        hit(k, bulk(b"new"))
        assert b("FLUSHDB") == b"+OK"
        hit(k, None)
    print("write-through, binary keys, oversize, TCP SET/DEL, TTL, FLUSHDB passed")
    with burst(a, 1, 64):
        seen = {}
        for i in range(4097):
            slot = lib.index_for(key(i), 12)
            if slot in seen:
                break
            seen[slot] = key(i)
        x, y = seen[slot], key(i)
        assert x != y
        call((b"SET", x, b"alpha"), ok)
        hit(y, None)
        call((b"SET", y, b"beta"), ok)
        hit(x, bulk(b"alpha"))
        hit(y, bulk(b"beta"))
        call((b"GET", x), bulk(b"alpha"))
        hit(x, bulk(b"alpha"))
        call((b"SET", x, b"z" * 60), ok)
        hit(x, None)
        call((b"SET", y, b"changed"), ok)
        hit(y, bulk(b"changed"))
        call((b"SET", x, b"alpha"), ok)
        hit(y, bulk(b"changed"))
        z = next(
            key(j)
            for j in range(i + 1, i + 100000)
            if lib.index_for(key(j), 12) // 2 == slot // 2
        )
        call((b"SET", z, b"gamma"), ok)
        hit(z, bulk(b"gamma"))
        hit(x, None)
        hit(y, bulk(b"changed"))
        call((b"GET", x), bulk(b"alpha"))
        hit(x, bulk(b"alpha"))
        req = frame(b"GET", x) + frame(b"GET", y)
        assert not lib.probe(req, len(req), out)
    hit(x, None)
    with burst(a, 1, 64):
        hit(x, None)
        call((b"GET", x), bulk(b"alpha"))
        hit(x, bulk(b"alpha"))
        time.sleep(0.53)
        hit(x, None)
    # x, y and z map to the same two-way set.
    with burst(a, 1, 64):
        call((b"SET", x, b"10"), ok)
        call((b"SET", y, b"20"), ok)
        exchange(b, frame(b"SET", z, b"30"), ok)
        hit(z, None)  # A TCP fill must not evict either colliding key.
        hit(x, bulk(b"10"))
        hit(y, bulk(b"20"))
        exchange(b, frame(b"SET", x, b"99"), ok)
        hit(x, bulk(b"99"))
        hit(y, bulk(b"20"))
        call((b"GET", x), bulk(b"99"))
        exchange(b, frame(b"INCR", y), b":21\r\n")
        hit(y, None)
        hit(x, bulk(b"99"))
        call((b"GET", y), bulk(b"21"))
        exchange(b, frame(b"DEL", x), b":1\r\n")
        hit(x, None)
        hit(y, bulk(b"21"))
        call((b"GET", x), b"$-1\r\n")
        for target in (b"", b"a\x00\r\nb"):
            call((b"SET", target, b"before"), ok)
            hit(target, bulk(b"before"))
            exchange(b, frame(b"SET", target, b"after"), ok)
            hit(target, bulk(b"after"))
            call((b"GET", target), bulk(b"after"))
        # The value exceeds a mailbox, but the short key still needs eviction.
        hit(target, bulk(b"after"))
        exchange(b, frame(b"SET", y, b"x" * 1024), ok)
        hit(y, None)
        hit(target, bulk(b"after"))
        exchange(b, frame(b"GET", y), bulk(b"x" * 1024))
        call((b"SET", y, b"21"), ok)
        exchange(b, frame(b"MSET", x, b"1", y, b"2"), ok)
        hit(y, None)
        hit(target, None)
    print("isolated TCP writes, exact key collisions and MSET fallback passed")
    print("collision, malformed request, new session and expired session passed")
    with burst(a, 1, 64):
        call((b"SET", b"counter", b"1"), ok)
        hit(b"counter", bulk(b"1"))
        assert b("INCR counter") == b":2"
        hit(b"counter", None)
        call((b"GET", b"counter"), bulk(b"2"))
        hit(b"counter", bulk(b"2"))
        assert b("PING") == b"+PONG"
        hit(b"counter", bulk(b"2"))
        assert b("GET counter") == b"2"
        hit(b"counter", bulk(b"2"))
        # A read-only prefix cannot mask a write in the same read.
        exchange(
            b,
            frame(b"GET", b"counter") + frame(b"SET", b"counter", b"3"),
            bulk(b"2") + ok,
        )
        hit(b"counter", None)
        call((b"GET", b"counter"), bulk(b"3"))
        hit(b"counter", bulk(b"3"))
        # The final bulk argument is itself a complete GET frame.
        # A resumed SET must invalidate even when that payload looks safe.
        payload = frame(b"GET", b"counter")
        wire = frame(b"SET", b"counter", payload)
        b.socket.sendall(wire[: -len(payload) - 2])
        time.sleep(0.005)
        call((b"GET", b"counter"), bulk(b"3"))
        exchange(b, wire[-len(payload) - 2 :], ok)
        # TCP can coalesce the sends or the server may reassemble the frame.
        # A direct response must contain the new bytes, never the old value.
        req = frame(b"GET", b"counter")
        n = lib.probe(req, len(req), out)
        assert n == 0 or out.raw[:n] == bulk(payload)
        exchange(b, req, bulk(payload))
        call((b"GET", b"counter"), bulk(payload))
    print("standalone PING and GET retained, INCR, pipelined and split SET checked")
    with cf.ThreadPoolExecutor(3) as pool:
        req = frame(b"GET", b"race")
        hits = 0
        for r in range(4):
            with burst(a, 1, 64):
                call((b"SET", b"race", b"a" * 32), ok)
                jobs = [pool.submit(lib.race, req, len(req), 300000) for _ in range(3)]
                for i in range(2000):
                    v = bytes([i % 256]) * 32
                    call((b"SET", b"race", v), ok)
                    hit(b"race", bulk(v))
                for job in jobs:
                    count = job.result()
                    assert count > 0, count
                    hits += count
        print("8000 acknowledged updates, concurrent complete reads", hits)
        # Race direct readers with TCP changes. Check each acknowledged
        # mutation before performing an authoritative read of the affected line.
        hits = 0
        for r in range(8):
            with burst(a, 1, 64):
                call((b"SET", b"safe", b"keep"), ok)
                call((b"SET", b"race", b"a" * 32), ok)
                jobs = [pool.submit(lib.race, req, len(req), 300000) for _ in range(3)]
                for i in range(128):
                    v = bytes([i]) * 32
                    exchange(b, frame(b"SET", b"race", v), ok)
                    hit(b"race", bulk(v))
                    hit(b"safe", bulk(b"keep"))
                    call((b"GET", b"race"), bulk(v))
                    hit(b"race", bulk(v))
                for job in jobs:
                    count = job.result()
                    assert count > 0, count
                    hits += count
        print("1024 acknowledged TCP overwrites, concurrent complete reads", hits)
