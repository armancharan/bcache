"""Verify publication, exact-length copies, retention and concurrent reuse."""

from values import *

if sys.flags.optimize:
    raise RuntimeError("requires assertions")
os.environ["SPIN"] = "0"


def read_value(h, cap=4096):
    buf = ct.create_string_buffer(cap + 8)
    ct.memset(buf, 0xFF, len(buf))
    n = lib.registered_bytes(h, buf, cap)
    assert buf.raw[cap:] == b"\xff" * 8
    return buf.raw[:n] if n >= 0 else None


with mapped("pool") as (a, b):
    lib.enable(3)
    k = b"binary\0key"
    h = register(k)
    other = register(b"other")
    rng = random.Random(135)
    with burst(a, 1, 64):
        ready(other)
        for n in [
            0,
            1,
            7,
            8,
            9,
            31,
            32,
            63,
            64,
            65,
            66,
            71,
            72,
            73,
            127,
            128,
            129,
            255,
            257,
            1000,
            4095,
            4096,
            4097,
            65000,
            8,
            0,
        ]:
            v = rng.randbytes(n)
            exchange(b, frame(b"SET", k, v), ok)
            expected = v if n <= 4096 else None
            assert read_value(h) == expected, n
            assert read_value(h, n) == expected, n
            if n:
                assert read_value(h, n - 1) is None
            exchange(b, frame(b"GET", k), bulk(v))
            assert read_value(h) == expected
        exchange(b, frame(b"DEL", k), b":1\r\n")
        assert read_value(h) is None
        # Both a mailbox SET and a direct eight-byte overwrite must retire
        # any external reference without losing the newer inline value on drain.
        out = ct.create_string_buffer(120)
        p = frame(b"SET", k, b"q" * 64)
        assert lib.one(p, len(p), out) == 5 and out.raw[:5] == ok
        ready(h)
        assert read_value(h) == b"q" * 64
        assert lib.registered_write(h, 0xDEADBEEF)
        val8 = (0xDEADBEEF).to_bytes(8, "little")
        assert read_value(h) == val8
        exchange(b, frame(b"GET", k), bulk(val8))
        exchange(b, frame(b"SET", k, b"a" * 80), ok)
        assert not lib.registered_read(h, ct.byref(word()))
        exchange(b, frame(b"GET", k) + frame(b"SET", k, b"new"), bulk(b"a" * 80) + ok)
        assert read_value(h) is None
        # The pipeline retires its SET target. Renew before a standalone refill.
        p = frame(b"GET", b"unused")
        assert lib.one(p, len(p), out) == 5 and out.raw[:5] == b"$-1\r\n"
        ready(h)
        exchange(b, frame(b"GET", k), bulk(b"new"))
        assert read_value(h) == b"new"
        assert b("SET other expires PX 5000") == b"+OK"
        assert read_value(other) is None and read_value(h) is None
        assert b("FLUSHDB") == b"+OK"
    print("empty to oversize, capacity, local/TCP overwrites, pipeline, TTL passed")
    with burst(a, 1, 64):
        ready(other)
        big = b"z" * 4096
        exchange(b, frame(b"SET", k, b"keep"), ok)
        exchange(b, frame(b"SET", b"other", big), ok)
        for _ in range(64):
            exchange(b, frame(b"GET", b"other"), bulk(big))
        assert read_value(h) == b"keep"
        for _ in range(33):
            exchange(b, frame(b"SET", b"other", big), ok)
        assert read_value(h) == b"keep"
        exchange(b, frame(b"GET", k), bulk(b"keep"))
        assert read_value(h) == b"keep"
        assert b("FLUSHDB") == b"+OK"
        assert read_value(h) is None
    print("hot TCP reads and writes, retention, flush passed")
    with cf.ThreadPoolExecutor(2) as executor, burst(a, 1, 64):
        ready(other)

        def race():
            hits = 0
            buf = ct.create_string_buffer(4096)
            for _ in range(18000):
                n = lib.registered_bytes(h, buf, 4096)
                if n < 0:
                    continue
                data = buf.raw[:n]
                assert (
                    n in (127, 1023, 4096) and data == data[:1] * n and data[0] != 255
                )
                hits += 1
            return hits

        exchange(b, frame(b"SET", k, b"a" * 127), ok)
        jobs = [executor.submit(race) for _ in range(2)]
        for j in range(1200):
            v = bytes([j % 255]) * [127, 1023, 4096, 4096][j % 4]
            exchange(b, frame(b"SET", k, v), ok)
            assert read_value(h) == v
            exchange(b, frame(b"SET", b"other", b"\xff" * 4096), ok)
        counts = [job.result() for job in jobs]
        assert min(counts) > 0
        print("concurrent complete reads", counts)
        before = usage(a)[0]
        time.sleep(0.1)
        print("idle CPU ns", usage(a)[0] - before)
    assert read_value(h) is None

# No individual hole exceeds 16 bytes before replacing the final record.
# Packing must move overlapping binary records without losing any of them.
with mapped("pool") as (a, b):
    lib.enable(3)
    names = [key(i) for i in range(256)]
    ids = bind(names)
    values = [rng.randbytes(512) for _ in names]
    with burst(a, 1, 64):
        ready(ids[-1])

        def put(i, v):
            exchange(b, frame(b"SET", names[i], v), ok)
            values[i] = v

        def verify_all():
            for i, v in enumerate(values):
                assert read_value(ids[i]) == v, i

        for i, v in enumerate(values):
            put(i, v)
        verify_all()
        for i in range(255):
            put(i, values[i][:496])
        put(255, rng.randbytes(4096))
        verify_all()
        # Too large in aggregate. Retire just the changed key. Repeated
        # misses must not evict its neighbours or return the old value.
        put(0, rng.randbytes(4096))
        for _ in range(3):
            assert read_value(ids[0]) is None
            exchange(b, frame(b"GET", names[0]), bulk(values[0]))
        assert read_value(ids[0]) is None
        for i in range(1, 256):
            assert read_value(ids[i]) == values[i]
        # Empty strings and inline values return space to the pool.
        put(255, b"")
        exchange(b, frame(b"GET", names[0]), bulk(values[0]))
        verify_all()
        put(0, b"12345678")
        put(255, rng.randbytes(4096))
        verify_all()
        # Random changes keep the aligned live set within the pool.
        for step in range(1000):
            i = rng.randrange(256)
            remaining = 131072 - sum(
                (len(v) + 15) & ~15
                for j, v in enumerate(values)
                if j != i and len(v) != 8
            )
            put(i, rng.randbytes(rng.randrange(min(4096, remaining) + 1)))
            assert read_value(ids[i]) == values[i]
            if step % 100 == 0:
                verify_all()
        verify_all()
    print("fragmentation, saturation, refill, random resize passed")
    # Several direct writes can retire interleaved spans in a single drain.
    # Check both the survivors and re-admission up to exact capacity.
    out = ct.create_string_buffer(120)
    for step in (2, 1):
        with burst(a, 1, 64):
            ready(ids[-1])
            for i in reversed(range(256)):
                put(i, rng.randbytes(512))
            p = frame(b"GET", b"unused")
            assert lib.one(p, len(p), out) == 5 and out.raw[:5] == b"$-1\r\n"
            ready(ids[-1])
            for i in range(0, 256, step):
                assert lib.registered_write(ids[i], i)
                values[i] = i.to_bytes(8, "little")
            exchange(b, frame(b"GET", names[0]), bulk(values[0]))
            verify_all()
            for i in range(0, 256, step):
                exchange(b, frame(b"GET", names[i]), bulk(values[i]))
                put(i, rng.randbytes(512))
            verify_all()
    print("partial and full direct write drains, exact refill passed")
