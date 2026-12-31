"""Single-producer handles, competing readers and boundaries with normal RESP."""

from handles import *
import signal

if sys.flags.optimize:
    raise RuntimeError("requires assertions")
os.environ["SPIN"] = "0"


def write(h, v):
    assert len(v) == 8
    return lib.registered_write(h, int.from_bytes(v, "little"))


def read8(h):
    v = word()
    if lib.registered_read(h, ct.byref(v)):
        return v.value.to_bytes(8, "little")


def check_group(h, expected):
    # A late miss must reject even a valid prefix. Never use partial output.
    out = (word * 2)()
    assert not lib.registered_read_many((word * 2)(h, 0), out, 2)
    ok = lib.registered_read_many((word * 2)(h, h), out, 2)
    assert bool(ok) == (expected is not None)
    if ok:
        assert bytes(out) == expected * 2


def queued(req, expected):
    out = ct.create_string_buffer(120)
    n = lib.one(req, len(req), out)
    assert n == len(expected) and out.raw[:n] == expected, (n, out.raw[:n], expected)


with mapped("cells") as (a, b):
    lib.enable(3)
    ids = bind([b"abc", b"def", b"abc"])
    assert ids[0] == ids[2] and ids[1] != ids[0]
    assert register(b"def") == ids[1]
    # An acknowledged update survives loss of the producer and control
    # connection as long as the server and its volatile mapping remain live.
    lib.begin_run(1, 64, word(a.owner))
    a.socket.sendall(b"PING\r\n")
    ready(ids[1])
    child = os.fork()
    if not child:
        os._exit(0 if write(ids[0], b"survives") else 1)
    assert os.waitpid(child, 0)[1] == 0
    a.socket.shutdown(socket.SHUT_RDWR)
    assert b("GET abc") == b"survives"
    print("batch duplicates and producer loss passed")

with mapped("cells") as (a, b):
    lib.enable(3)
    names = [b"", b"binary\0\r\n", b"X" * 32, b"counter"]
    assert not register(b"x" * 33)
    seen = {}
    for i in range(4097):
        k = key(i)
        idx = lib.index_for(k, len(k))
        if idx in seen:
            names.extend([seen[idx], k])
            break
        seen[idx] = k
    names.extend(key(5000 + i) for i in range(256 - len(names)))
    ids = [register(k) for k in names]
    assert len(set(ids)) == 256 and all(ids)
    assert register(names[1]) == ids[1] and not register(b"extra")
    h = ids[3]
    assert not write(h, b"10000000")
    with burst(a, 1, 64):
        ready(ids[-1])
        assert not register(b"late") and not write(0, val(0))
        try:
            os.kill(a.pid, signal.SIGSTOP)
            assert os.WIFSTOPPED(os.waitpid(a.pid, os.WUNTRACED)[1])
            for j in range(2048):
                i = j % 256
                assert write(ids[i], val(j)) and read8(ids[i]) == val(j)
            assert write(ids[1], b"\x00\xff\r\n1234")
            assert lib.wake_count() == 0
        finally:
            os.kill(a.pid, signal.SIGCONT)
        expected = [val(1792 + i) for i in range(256)]
        expected[1] = b"\x00\xff\r\n1234"
        for k, v in zip(names, expected):
            exchange(b, frame(b"GET", k), bulk(v))
        assert not write(h, b"10000000")
        queued(frame(b"GET", b"counter"), bulk(expected[3]))
        ready(h)
        assert write(h, b"10000000")
        assert b("INCR counter") == b":10000001"
        assert read8(h) is None
        queued(frame(b"GET", b"counter"), bulk(b"10000001"))
        ready(h)
        assert read8(h) == b"10000001"
        assert b("SET counter 20000000") == b"+OK" and read8(h) == b"20000000"
        check_group(h, b"20000000")
        assert b("DEL counter") == b":1" and read8(h) is None
        check_group(h, None)
        assert b("SET counter 30000000") == b"+OK" and read8(h) == b"30000000"
        assert b("SET counter short") == b"+OK" and read8(h) is None
        check_group(h, None)
        assert b("SET counter 40000000 EX 60") == b"+OK" and read8(h) is None
        check_group(h, None)
        queued(frame(b"GET", b"counter"), bulk(b"40000000"))
        assert not write(h, b"50000000") and read8(h) is None
        assert b("FLUSHDB") == b"+OK"
        queued(frame(b"GET", b"counter"), b"$-1\r\n")
        ready(h)
        assert read8(h) is None and write(h, b"60000000")
        exchange(
            b,
            frame(b"GET", b"counter") + frame(b"DEL", b"counter"),
            bulk(b"60000000") + b":1\r\n",
        )
        assert read8(h) is None
    with burst(a, 1, 64):
        ready(h)
        assert write(h, b"70000000")
        before = usage(a)[0]
        time.sleep(0.25)
        print("idle server CPU ns", usage(a)[0] - before)
        time.sleep(0.30)
        assert not write(h, b"80000000") and read8(h) is None
        check_group(h, None)
    assert b("GET counter") == b"70000000"
    print(
        "all slots, collisions, binary, stopped server, TTL, delete/recreate, pipeline and expiry passed"
    )
    stale = ids[0]

with mapped("cells") as (a, b), cf.ThreadPoolExecutor(3) as pool:
    lib.enable(3)
    h = register(b"race")
    assert h != stale
    with burst(a, 1, 64):
        ready(h)
        assert not write(stale, val(7)) and read8(stale) is None
        check_group(stale, None)
        assert write(h, val(0))
        published = 0

        def observe(tcp):
            last = 0
            hits = 0
            for _ in range(500 if tcp else 5000):
                low = published
                v = b("GET race") if tcp else read8(h)
                if v is None:
                    continue
                j = int(v, 16)
                assert max(last, low) <= j <= 6000 and val(j) == v, (v, low, last)
                hits += 1
                last = j
            return hits

        jobs = [pool.submit(observe, t) for t in (True, False, False)]
        for j in range(1, 6001):
            if not write(h, val(j)):
                queued(frame(b"SET", b"race", val(j)), ok)
            published = j
        counts = [job.result() for job in jobs]
        assert min(counts) > 0
    assert b("GET race") == val(6000)
    print("stale mapping rejected, concurrent TCP and local reads", counts)
