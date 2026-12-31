from harness import *


def call(args, expected):
    req = frame(*args) if isinstance(args, tuple) else args
    lat = (ct.c_uint64 * 1)()
    rc = lib.shared(0, 1, 1, req, len(req), expected, len(expected), lat)
    assert rc == 0, (args, rc)


with mapped() as (a, b):
    with burst(a, 1, 64):
        call((b"GET", b"absent"), b"$-1\r\n")
        assert b("SET big " + "x" * 121) == b"+OK"
        call((b"GET", b"big"), b"")
        assert b("GET big") == b"x" * 121
        call((b"SET", b"test", b"abc"), ok)
        assert b("PEXPIRE test 5") == b":1"
        time.sleep(0.02)
        call((b"GET", b"test"), b"$-1\r\n")
        for k in [b"", b"\x00a\r\nb", b"key"]:
            for v in [b"", b"123", b"\xff\n\r\x00", b"v" * 70]:
                call((b"SET", k, v), ok)
                call((b"GET", k), bulk(v))
        call(frame(b"SET", b"bad", b"val") + frame(b"GET", b"bad"), b"")
        call(frame(b"DEL", b"key"), b"")
        assert b("GET bad") == b"$-1"
        assert b("GET key") == b"v" * 70
        assert b("SET aux from-socket") == b"+OK"
        call((b"GET", b"aux"), bulk(b"from-socket"))
        assert b("RPUSH list one") == b":1"
        call(
            (b"GET", b"list"),
            b"-WRONGTYPE Operation against a key holding the wrong kind of value\r\n",
        )
        call((b"SET", b"list", b"changed"), ok)
        assert b("GET list") == b"changed"
        call((b"GET", b"list"), bulk(b"changed"))
    print(
        "mixed TCP and mapped reads, binary data, rejected frames, type and miss checks passed"
    )
    start = time.monotonic()
    with burst(a, 1, 64):
        call((b"GET", b"list"), bulk(b"changed"))
        times = []
        for _ in range(200):
            t = time.perf_counter_ns()
            assert b("PING") == b"+PONG"
            times.append(time.perf_counter_ns() - t)
        call((b"GET", b"list"), bulk(b"changed"))
    print(
        "200 concurrent TCP pings, median/p99 us",
        st.median(times) / 1000,
        sorted(times)[197] / 1000,
    )
    assert time.monotonic() - start < 0.5
    lib.config(a.socket.fileno(), -1)
    with burst(a, 1, 64):
        call((b"GET", b"list"), bulk(b"changed"))
        import select

        # The session must release the control connection before end_run is called.
        assert select.select([a.socket], [], [], 1.2)[0]
        assert a.socket.recv(7, socket.MSG_PEEK) == b"+PONG\r\n"
        assert b("PING") == b"+PONG"
    assert a("PING") == b"+PONG"
    print("expired session returned to ordinary service")
