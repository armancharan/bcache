"""Compare a previous server and this build on synchronous TCP SET then local GET."""

from harness import *
import struct

prior = sys.argv[1]
blocks = int(os.getenv("BLOCKS", 8))
spins = list(map(int, os.getenv("WAITS", "0").split()))
order = random.Random(507)


def cpu():
    data = (ct.c_uint64 * 3)()
    assert lib.usage(os.getpid(), data) == 0
    return data[0]


# A negative gap pauses after the TCP acknowledgment, before the local read.
for gap, n in [(0, 1024), (1000, 64), (-1000, 64)]:
    for r in range(blocks):
        ids = random.Random(100 + r).choices(range(256), k=n)
        writes = b"".join(
            frame(b"SET", key(i), val(j + 100000)) for j, i in enumerate(ids)
        )
        reads = b"".join(frame(b"GET", key(i)) for i in ids)
        ans = b"".join(bulk(val(j + 100000)) for j in range(n))
        modes = [("prior", 0)] + [("new", x) for x in spins]
        order.shuffle(modes)
        for name, spin in modes:
            os.environ["BIN"] = prior if name == "prior" else "bcache"
            with mapped() as (a, b):
                load(b.socket)
                lib.enable(1)
                b.socket.setblocking(True)
                b.socket.setsockopt(
                    socket.SOL_SOCKET, socket.SO_RCVTIMEO, struct.pack("ll", 2, 0)
                )
                ts = (ct.c_uint64 * (n * 2))()
                with burst(a, 1, 64):
                    deadline = time.monotonic() + 0.1
                    while not lib.sleeping():
                        assert time.monotonic() < deadline
                    server_cpu = usage(a)[0]
                    client_cpu = cpu()
                    start = time.monotonic_ns()
                    hits = lib.write_read(
                        b.socket.fileno(),
                        n,
                        writes,
                        len(writes) // n,
                        reads,
                        len(reads) // n,
                        ans,
                        len(ans) // n,
                        gap,
                        spin * 1000,
                        ts,
                    )
                    dt = time.monotonic_ns() - start
                    client_cpu = cpu() - client_cpu
                    server_cpu = usage(a)[0] - server_cpu
                    wakes = lib.wake_count()
                assert hits == (n if name == "new" else 0), (name, hits)
                assert lib.commands() == n - hits
                last = {i: val(j + 100000) for j, i in enumerate(ids)}
                exchange(
                    b,
                    b"".join(frame(b"GET", key(i)) for i in last),
                    b"".join(bulk(v) for v in last.values()),
                )
                print(
                    json.dumps(
                        [
                            gap,
                            r,
                            name,
                            spin,
                            hits,
                            wakes,
                            dt,
                            client_cpu,
                            server_cpu,
                            list(ts),
                        ]
                    ),
                    flush=True,
                )
