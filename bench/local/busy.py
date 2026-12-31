"""One outstanding request per TCP connection during a closed writer grant."""

from drain_binary import *


lib.busy_observe.restype = word


def measure_busy(count, mode, data):
    with mapped("writer") as (a, b):
        lib.enable(3)
        names = [key(i) for i in range(len(data))]
        ids = bind(names)
        blocking(b)
        peers = [conn(b.port) for _ in range(count)]
        for p in peers:
            blocking(p)
        exchange(
            b,
            b"".join(
                frame(b"SET", name, bytes(len(v))) for name, v in zip(names, data)
            ),
            ok * len(data),
        )
        threads = int(os.getenv("THREADS", "8"))
        assert 0 < threads <= count and count % threads == 0 and count // threads <= 64
        width = count // threads
        ops = []
        final = []
        for j in range(threads):
            k = b"tcp:%08d" % j
            v = b"v%07d" % j
            writing = mode == "set" or (mode == "mix" and j % 2)
            final.append((frame(b"GET", k), bulk(v)))
            write = (frame(b"SET", k, v), ok)
            seed = (frame(b"SET", k, b"initial"), ok) if writing else write
            fds = (ct.c_int * width)()
            for i, p in enumerate(peers[j * width : (j + 1) * width]):
                exchange(p, *seed)
                fds[i] = p.socket.fileno()
            cmd, want = write if writing else (frame(b"GET", k), bulk(v))
            ops.append((fds, cmd, want, (word * 131)()))
        barrier = frame(b"DBSIZE")
        size = b":%d\r\n" % (len(data) + threads)
        staged = (ct.c_int * 4)()
        lib.busy_reset()
        with cf.ThreadPoolExecutor(threads) as pool, burst(a, 1, 64):
            ready(ids[-1])
            for h, v in zip(ids, data):
                assert lib.registered_set_bytes(h, v, len(v))
            assert lib.staged_count() == len(data)
            jobs = [
                pool.submit(
                    lib.busy_trial,
                    threads,
                    fds,
                    width,
                    cmd,
                    len(cmd),
                    want,
                    len(want),
                    lat,
                    staged if j == 0 else None,
                    barrier,
                    len(barrier),
                    b.socket.fileno(),
                )
                for j, (fds, cmd, want, lat) in enumerate(ops)
            ]
            received = lib.busy_observe(b.socket.fileno(), size, len(size))
            for job in jobs:
                assert job.result() == 0, job.result()
            delay = received - ops[0][3][130]
            assert delay > 0
            elapsed = max(received, max(x[3][129] for x in ops)) - min(
                x[3][128] for x in ops
            )
            lat = [t for _, _, _, times in ops for t in times[:128]]
        for cmd, want in final:
            exchange(b, cmd, want)
        b.socket.sendall(b"".join(frame(b"GET", k) for k in names))
        with b.socket.makefile("rb") as f:
            for v in data:
                want = bulk(v)
                assert f.read(len(want)) == want
        return [list(staged), delay, elapsed, lat]


def report():
    rows = defaultdict(list)
    for line in sys.stdin:
        mode, build, r, *stats = json.loads(line)
        rows[mode, build].append(stats)
    print("mode build blocks staged1 4 8 16 empty16 barrier_us total_us p50_us p99_us")
    for k, vs in sorted(rows.items()):
        staged, delay, total, samples = zip(*vs)
        lat = sorted(t for group in samples for t in group)
        print(
            *k,
            len(vs),
            *(st.median(x) for x in zip(*staged)),
            sum(x[-1] == 0 for x in staged),
            *(round(st.median(x) / 1000, 1) for x in (delay, total)),
            *(round(lat[math.ceil(len(lat) * p) - 1] / 1000, 1) for p in (0.5, 0.99)),
        )


def main():
    os.environ["SPIN"] = "0"
    rng = random.Random(1682)
    builds = ["base", "new"]
    count = int(os.getenv("CLIENTS", 256))
    current = os.getenv("BIN", "bcache")

    for r in range(int(os.getenv("BLOCKS", 40))):
        data = dataset(os.getenv("SIZE", "512"), rng)
        for mode in os.getenv("MODES", "get mix").split():
            assert mode in ("get", "set", "mix")
            for build in rng.sample(builds, len(builds)):
                os.environ["BIN"] = os.environ["PRIOR"] if build == "base" else current
                print(
                    json.dumps([mode, build, r, *measure_busy(count, mode, data)]),
                    flush=True,
                )


if __name__ == "__main__":
    if sys.flags.optimize:
        raise RuntimeError
    if sys.argv[1:] == ["report"]:
        report()
    else:
        main()
