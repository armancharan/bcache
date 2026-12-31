"""Exercise direct binary commits through independent server readback."""

from binary import *

if sys.flags.optimize:
    raise RuntimeError("requires assertions")
os.environ["SPIN"] = "0"


def put(h, v):
    return lib.registered_set_bytes(h, v, len(v))


def local(h):
    buf = ct.create_string_buffer(4096)
    n = lib.registered_bytes(h, buf, len(buf))
    return buf[:n] if n >= 0 else None


def check(b, names, values):
    b.socket.sendall(b"".join(frame(b"GET", k) for k in names))
    with b.socket.makefile("rb") as replies:
        for i, v in enumerate(values):
            want = bulk(v)
            assert replies.read(len(want)) == want, i


rng = random.Random(1843)
with mapped("writer") as (a, b):
    lib.enable(3)
    names = [key(i) for i in range(256)]
    ids = bind(names)
    h = ids[0]
    with burst(a, 1, 64):
        ready(ids[-1])
        for n in [
            0,
            1,
            8,
            9,
            15,
            16,
            17,
            63,
            64,
            65,
            127,
            128,
            129,
            511,
            512,
            513,
            999,
            1000,
            1024,
            4095,
            4096,
        ]:
            v = rng.randbytes(n)
            assert put(h, v) and local(h) == v, n
        assert not put(h, bytes(4097)) and local(h) == v
        assert not put(h + 256, b"invalid")
        exchange(b, frame(b"GET", names[0]), bulk(v))
        assert local(h) == v
        exchange(b, frame(b"SET", names[0], b"newer"), ok)
        assert local(h) == b"newer"
    assert not put(h, b"expired")
    print("boundaries, overwrite and expired session passed", flush=True)
    # A TCP GET closes the grant. Race local reads against background
    # migration from staging to the server pool across many handoffs.
    for size in (512, 4096) * 50:
        count = 131072 // size
        values = [rng.randbytes(size) for _ in range(count)]
        with burst(a, 1, 64):
            ready(ids[-1])
            for i, v in enumerate(values):
                assert put(ids[i], v), i
            for j in range(1024):
                i = rng.randrange(count)
                v = rng.randbytes(size)
                assert put(ids[i], v) and local(ids[i]) == v, j
                values[i] = v
            assert lib.wake_count() == 0
            exchange(b, frame(b"GET", names[count - 1]), bulk(values[-1]))
            for i, v in enumerate(values):
                assert local(ids[i]) == v, i
        check(b, names[:count], values)
    print("100 multi-buffer drains and concurrent readbacks passed", flush=True)
    # Pull records out of registration order. A later barrier must never
    # replay a superseded image or discard a still-pending neighbour.
    observer = conn(b.port)
    for barrier in ("pipeline", "renew", "partial", "close"):
        values = [rng.randbytes([0, 8, 31, 512, 1025][i % 5]) for i in range(256)]
        with burst(a, 1, 64):
            ready(ids[-1])
            for handle, v in zip(ids, values):
                assert put(handle, v)
            exchange(b, frame(b"GET", b"absent"), b"$-1\r\n")
            for i in (254, 1, 100, 133, 254):
                values[i] = rng.randbytes(75 + i)
                exchange(b, frame(b"SET", names[i], values[i]), ok)
                exchange(observer, frame(b"GET", names[i]), bulk(values[i]))
                assert local(ids[i]) == values[i]
            assert local(ids[19]) == values[19]
            assert not put(ids[19], b"closed")
            if barrier == "pipeline":
                exchange(
                    b,
                    frame(b"GET", names[19]) + frame(b"GET", names[200]),
                    bulk(values[19]) + bulk(values[200]),
                )
            elif barrier == "renew":
                lib.renew_bytes(h)
                ready(ids[-1])
                values[19] = b"renewed"
                assert put(ids[19], values[19])
            elif barrier == "partial":
                cmd = frame(b"GET", names[19])
                b.socket.sendall(cmd[:-3])
                exchange(observer, frame(b"GET", names[42]), bulk(values[42]))
                exchange(b, cmd[-3:], bulk(values[19]))
        check(b, names, values)
    print(
        "two observers, repeated overwrite, pipeline, renewal, partial and close passed"
    )
    # Exhaust every page with the server stopped. A rejected replacement
    # must leave the published bytes untouched. A fresh grant reclaims them.
    import signal

    with burst(a, 1, 64):
        ready(ids[-1])
        try:
            os.kill(a.pid, signal.SIGSTOP)
            assert os.WIFSTOPPED(os.waitpid(a.pid, os.WUNTRACED)[1])
            values = [rng.randbytes(4096) for _ in range(33)]
            for i, v in enumerate(values):
                assert put(ids[i], v)
            assert not put(ids[0], b"no more space")
            assert local(ids[0]) == values[0]
            assert not put(ids[33], b"x")
            assert put(ids[1], b"12345678")
            values[1] = b"12345678"
            values[0] = rng.randbytes(4096)
            assert put(ids[0], values[0])
            assert lib.wake_count() == 0
        finally:
            os.kill(a.pid, signal.SIGCONT)
        lib.renew_bytes(h)
        ready(ids[-1])
        assert put(h, b"reused")
        values[0] = b"reused"
    check(b, names[:33], values)
    print("stopped server, capacity refusal and fresh grant passed")
    with burst(a, 1, 64):
        ready(ids[-1])
        for j in range(120):
            i = j % len(ids)
            v = rng.randbytes(100 + j)
            assert put(ids[i], v)
            exchange(b, frame(b"GET", names[i]), bulk(v))
            assert not put(ids[i], b"revoked")
            lib.renew_bytes(ids[i])
            ready(ids[-1])
        assert put(h, b"last")
        exchange(
            b,
            frame(b"GET", names[0]) + frame(b"DEL", names[0]),
            bulk(b"last") + b":1\r\n",
        )
        assert local(h) is None
        assert b("SET expiry v PX 5000") == b"+OK"
        assert not put(h, b"forbidden")
        assert b("FLUSHDB") == b"+OK"
    print("repeated TCP revocation, pipeline and TTL passed")
    # Every successful read must belong to one complete version. There
    # are deliberately many replacements at the same length and address.
    import concurrent.futures as cf

    def race():
        hits = 0
        buf = ct.create_string_buffer(4096)
        for _ in range(7000):
            n = lib.registered_bytes(h, buf, len(buf))
            if n < 0:
                continue
            v = buf[:n]
            assert n in (129, 512, 4096) and v == v[:1] * n and v[0] != 255
            hits += 1
        return hits

    with cf.ThreadPoolExecutor(2) as executor, burst(a, 1, 64):
        ready(ids[-1])
        assert put(h, b"a" * 512)
        jobs = [executor.submit(race) for _ in range(2)]
        for i in range(5000):
            v = bytes([i % 255]) * [129, 4096, 4096, 512][i % 4]
            assert put(h, v) and put(ids[1], b"\xff" * 4096)
        counts = [j.result() for j in jobs]
        assert min(counts) > 0
        assert local(h) == v
        before = usage(a)[0]
        time.sleep(0.1)
        print("concurrent complete reads", counts, "idle CPU ns", usage(a)[0] - before)
    exchange(b, frame(b"GET", names[0]), bulk(v))
with mapped("writer") as (a, b):
    lib.enable(3)
    k = b"\0\r\n" + bytes(29)
    z = register(b"")
    h2 = register(k)
    assert not put(h, b"stale id")
    lib.begin_run(1, 64, word(a.owner))
    a.socket.sendall(b"PING\r\n")
    ready(h2)
    child = os.fork()
    if not child:
        os._exit(0 if put(z, b"") and put(h2, b"\x00\xff" * 2048) else 1)
    assert os.waitpid(child, 0)[1] == 0
    a.socket.shutdown(socket.SHUT_RDWR)
    check(b, [b"", k], [b"", b"\x00\xff" * 2048])
    print("producer exit, binary key, empty key and value passed")
