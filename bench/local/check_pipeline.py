"""Check direct reads across grouped TCP commands and grant renewal."""

from binary import *

if sys.flags.optimize:
    raise RuntimeError("requires assertions")
os.environ["SPIN"] = "0"


def local(h):
    buf = ct.create_string_buffer(4096)
    n = lib.registered_bytes(h, buf, len(buf))
    return None if n < 0 else buf[:n]


with mapped("writer") as (a, b):
    lib.enable(3)
    x, y, z = b"", b"b\0\r\n", b"spare"
    hx, hy, hz = [register(k) for k in (x, y, z)]
    initial = b"v" * 512
    special = b"\0\r\n" + frame(b"DEL", z)
    get = lambda k: frame(b"GET", k)
    put = lambda k, v: frame(b"SET", k, v)
    for case in ("mixed", "partial", "other", "bad"):
        with burst(a, 1, 64):
            ready(hz)
            for h in (hx, hy, hz):
                assert lib.registered_set_bytes(h, initial, len(initial))
            if case == "mixed":
                exchange(
                    b,
                    get(x)
                    + put(y, special)
                    + get(y)
                    + put(x, b"")
                    + put(y, b"last")
                    + get(x),
                    bulk(initial) + ok + bulk(special) + ok + ok + bulk(b""),
                )
                assert local(hz) == initial
                assert local(hx) in (None, b"") and local(hy) in (None, b"last")
                assert not lib.registered_set_bytes(hz, b"late", 4)
                exchange(b, get(y), bulk(b"last"))
                assert local(hy) == b"last"
                lib.renew_bytes(hz)
                ready(hz)
                assert lib.registered_set_bytes(hx, special, len(special))
                exchange(b, get(x) + get(z), bulk(special) + bulk(initial))
                assert local(hz) == initial and local(hx) == special
            elif case == "partial":
                cmd = put(y, special)
                exchange(b, get(x) + cmd[:-3], bulk(initial))
                assert local(hz) is None
                exchange(b, cmd[-3:] + get(y), ok + bulk(special))
            elif case == "other":
                exchange(b, put(y, special) + frame(b"DEL", z), ok + b":1\r\n")
                assert local(hz) is None and local(hx) is None
            else:
                peer = conn(b.port)
                peer.socket.sendall(get(x) + b"*2\r\n!bad\r\n")
                with peer.socket.makefile("rb") as f:
                    assert read(f) == initial
                    assert read(f).startswith(b"-ERR")
                assert local(hz) is None
    print("mixed pipeline, renewal, partial, unsupported and malformed suffix passed")

    # An unrelated registered read must keep working while another key
    # alternates between versions. A touched key can miss, never be stale
    # after acknowledgement. Keep the producer idle until it has a new grant.
    with cf.ThreadPoolExecutor(1) as workers, burst(a, 1, 64):
        ready(hz)
        for h in (hy, hz):
            assert lib.registered_set_bytes(h, initial, len(initial))

        def stream():
            for j in range(256):
                v = j.to_bytes(8, "little")
                exchange(b, (put(y, v) + get(y)) * 16, (ok + bulk(v)) * 16)
                assert local(hy) in (None, v)

        job = workers.submit(stream)
        samples = 0
        deadline = time.monotonic() + 0.4
        while not job.done() and time.monotonic() < deadline:
            assert local(hz) == initial
            samples += 1
        job.result()
        assert samples and local(hz) == initial
        lib.renew_bytes(hz)
        ready(hz)
        assert lib.registered_set_bytes(hz, special, len(special))
    exchange(b, get(z) + get(y), bulk(special) + bulk((255).to_bytes(8, "little")))
    print("concurrent retained reads", samples, "and renewed SET passed")
