"""Check that only a closed grant drains without further client traffic."""

from binary import *

if sys.flags.optimize:
    raise RuntimeError("requires assertions")
os.environ["SPIN"] = "0"
rng = random.Random(216)
with mapped("writer") as (a, b):
    lib.enable(3)
    names = [key(i) for i in range(256)]
    ids = bind(names)
    for size in (64, 512):
        values = [rng.randbytes(size) for _ in ids]
        with burst(a, 1, 64):
            ready(ids[-1])
            for h, v in zip(ids, values):
                assert lib.registered_set_bytes(h, v, len(v))
            time.sleep(0.005)
            assert lib.staged_count() == len(ids) and lib.ready8(ids[-1])
            exchange(b, frame(b"GET", names[-1]), bulk(values[-1]))
            # No more socket traffic until the snapshot migrates and the
            # server has had time to return to its blocking wait.
            time.sleep(0.005)
            remaining = lib.staged_count()
            assert remaining == 0, remaining
            before = usage(a)[0]
            time.sleep(0.2)
            cpu = usage(a)[0] - before
            print(size, "bytes, idle CPU ns over 200 ms", cpu)
            assert cpu < 2_000_000, cpu
            buf = ct.create_string_buffer(size)
            for h, v in zip(ids, values):
                assert lib.registered_bytes(h, buf, size) == size and buf.raw == v
        b.socket.sendall(b"".join(frame(b"GET", k) for k in names))
        with b.socket.makefile("rb") as replies:
            for v in values:
                expected = bulk(v)
                assert replies.read(len(expected)) == expected
