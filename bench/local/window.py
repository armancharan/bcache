"""Fixed concurrency, changing only how many ready operations share a TCP lane."""

from drain_binary import *


class Boundary(ct.Structure):
    _fields_ = [("end", ct.c_uint), ("reply", ct.c_uint)]


def trace(worker, mode, count, seed):
    rng = random.Random(131 * seed + worker)
    names = [key(1000 + worker * 32 + j) for j in range(32)]
    values = [rng.randbytes(8) for _ in names]
    init = b"".join(frame(b"SET", k, v) for k, v in zip(names, values))
    cmds, expected = bytearray(), bytearray()
    bounds = (Boundary * count)()
    for j in range(count):
        i = j % 32
        if mode == "set" or (mode == "mix" and rng.getrandbits(1)):
            values[i] = rng.randbytes(8)
            cmds.extend(frame(b"SET", names[i], values[i]))
            expected.extend(ok)
        else:
            cmds.extend(frame(b"GET", names[i]))
            expected.extend(bulk(values[i]))
        bounds[j] = Boundary(len(cmds), len(expected))
    return init, names, values, bounds, bytes(cmds), bytes(expected)


def trial(traces, depth, data):
    threads = len(traces)
    with mapped("writer") as (a, b):
        lib.enable(3)
        ids = bind([key(i) for i in range(len(data))])
        peers = []
        args = []
        for init, names, values, bounds, cmds, expected in traces:
            exchange(b, init, ok * len(names))
            group = [conn(b.port) for _ in range(32 // depth)]
            peers.extend(group)
            for p in group:
                blocking(p)
                exchange(p, frame(b"PING"), b"+PONG\r\n")
            fds = (ct.c_int * len(group))(*(p.socket.fileno() for p in group))
            args.append(
                (
                    threads,
                    fds,
                    depth,
                    len(bounds),
                    bounds,
                    cmds,
                    expected,
                    (word * (len(bounds) + 2))(),
                )
            )
        lib.busy_reset()
        with cf.ThreadPoolExecutor(threads) as pool, burst(a, 1, 64):
            ready(ids[-1])
            for h, v in zip(ids, data):
                assert lib.registered_set_bytes(h, v, len(v))
            cpu = usage(a)[0]
            jobs = [pool.submit(lib.window_trial, *arg) for arg in args]
            for job in jobs:
                assert job.result() == 0, job.result()
            cpu = usage(a)[0] - cpu
            elapsed = max(arg[-1][-1] for arg in args) - min(
                arg[-1][-2] for arg in args
            )
            buf = ct.create_string_buffer(4096)
            hits = 0
            for h, v in zip(ids, data):
                n = lib.registered_bytes(h, buf, len(buf))
                if n >= 0:
                    assert buf[:n] == v
                    hits += 1
        for _, names, values, *_ in traces:
            exchange(
                b,
                b"".join(frame(b"GET", k) for k in names),
                b"".join(map(bulk, values)),
            )
        b.socket.sendall(b"".join(frame(b"GET", key(i)) for i in range(len(data))))
        with b.socket.makefile("rb") as f:
            for v in data:
                want = bulk(v)
                assert f.read(len(want)) == want
        return elapsed, cpu, hits, [x for arg in args for x in arg[-1][:-2]]


def report():
    rows = defaultdict(list)
    for line in sys.stdin:
        mode, build, depth, r, *stats = json.loads(line)
        rows[mode, build, depth].append(stats)
    print(
        "mode build depth blocks Mops/s CPU_ns/op hits/block p50_us p99_us p999_us median_block_p99_us"
    )
    for k, blocks in sorted(rows.items()):
        elapsed, cpu, hits, times = zip(*blocks)
        n = len(times[0])
        lat = sorted(x for block in times for x in block)
        print(
            *k,
            len(blocks),
            round(n * 1000 / st.median(elapsed), 3),
            round(st.median(cpu) / n),
            round(st.mean(hits), 1),
            *(
                round(lat[math.ceil(p * len(lat)) - 1] / 1000, 1)
                for p in (0.5, 0.99, 0.999)
            ),
            round(
                st.median(sorted(t)[math.ceil(0.99 * n) - 1] for t in times) / 1000, 1
            ),
        )


def main():
    os.environ["SPIN"] = "0"
    rng = random.Random(714)
    current = os.getenv("BIN", "bcache")
    depths = list(map(int, os.getenv("DEPTHS", "1 4 8 16 32").split()))
    assert all(d in (1, 2, 4, 8, 16, 32) for d in depths)
    for r in range(int(os.getenv("BLOCKS", 12))):
        data = dataset("512", rng)
        for mode in os.getenv("MODES", "mix").split():
            assert mode in ("get", "set", "mix")
            traces = [
                trace(i, mode, int(os.getenv("COUNT", 1024)), r) for i in range(8)
            ]
            cases = [("new", d) for d in depths]
            if "PRIOR" in os.environ:
                cases.extend(("base", d) for d in sorted({min(depths), max(depths)}))
            for build, depth in rng.sample(cases, len(cases)):
                os.environ["BIN"] = current if build == "new" else os.environ["PRIOR"]
                print(
                    json.dumps([mode, build, depth, r, *trial(traces, depth, data)]),
                    flush=True,
                )


if __name__ == "__main__":
    if sys.flags.optimize:
        raise RuntimeError
    if sys.argv[1:] == ["report"]:
        report()
    else:
        main()
