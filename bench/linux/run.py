"""Linux-only bcache TCP experiment. Run from the build directory."""

import array, collections, json, os, random, socket, statistics, subprocess, sys, time
from pathlib import Path


def sample(mode, clients, n, idle):
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        port = sock.getsockname()[1]
    kind, _, width = mode.partition("/")
    env = dict(os.environ, BC_RING=kind, BC_WIDTH=width or "512")
    binary = {"redis": "redis-server", "base": "./base"}.get(mode, "./bcache")
    p = subprocess.Popen(
        [
            binary,
            "--bind",
            "127.0.0.1",
            "--port",
            str(port),
            "--save",
            "",
        ],
        env=env,
        stdout=subprocess.DEVNULL,
    )
    proc = Path("/proc") / str(p.pid)

    def cpu():
        return int((proc / "schedstat").read_text().split()[0])

    try:
        for _ in range(200):
            try:
                conn = socket.create_connection(("127.0.0.1", port), 1)
                break
            except OSError:
                time.sleep(0.01)
        else:
            raise RuntimeError("startup failed")
        with conn:
            before = cpu()
            data = array.array(
                "Q",
                subprocess.check_output(["./clients", str(port), str(clients), str(n)]),
            )
            used = cpu() - before
            assert len(data) == clients * (n + 2)
            elapsed = max(data[n + 1 :: n + 2]) - min(data[n :: n + 2])
            times = [v for i, v in enumerate(data) if i % (n + 2) < n]
            sleeping = None
            if idle:
                time.sleep(0.15)
                start = cpu()
                time.sleep(1)
                sleeping = cpu() - start
            rings = sum("io_uring" in os.readlink(x) for x in (proc / "fd").iterdir())
            if mode != "redis":
                assert bool(rings) == (kind not in ("base", "0")), (mode, rings)
            return [clients, mode, elapsed, used, sleeping, times]
    finally:
        if p.poll() is None:
            p.terminate()
        if p.wait(timeout=4) not in (0, -15):
            raise RuntimeError(p.returncode)


def quantile(x, d):
    return round(sorted(x)[-1 - len(x) // d] / 1000)


def report():
    groups = collections.defaultdict(list)
    for line in sys.stdin:
        c, m, e, u, i, x = json.loads(line)
        groups[c, m, i is not None].append(
            (
                len(x) * 1e6 / e,
                u / len(x),
                i or 0,
                quantile(x, 100),
                quantile(x, 1000),
                x,
            )
        )
    print(
        "clients mode blocks kops cpu_ns max_idle_ns median99 median999 pooled99_us pooled999_us"
    )
    for (c, m, idle), rows in sorted(groups.items()):
        k, u, i, a, b, x = zip(*rows)
        all_times = [t for v in x for t in v]
        med = statistics.median
        print(
            c,
            m,
            len(rows),
            round(med(k), 1),
            round(med(u)),
            max(i) if idle else "-",
            med(a),
            med(b),
            quantile(all_times, 100),
            quantile(all_times, 1000),
        )


if __name__ == "__main__":
    if not __debug__:
        raise RuntimeError("Enable Python assertions")
    if "--summary" in sys.argv:
        report()
    else:
        rng = random.Random(int(os.getenv("SEED", 712)))
        modes = os.getenv("MODES", "base 0 1 2 3 7").split()
        for _ in range(int(os.getenv("BLOCKS", 5))):
            for m in rng.sample(modes, len(modes)):
                print(
                    json.dumps(
                        sample(
                            m,
                            int(os.getenv("CLIENTS", 256)),
                            int(os.getenv("ROUNDS", 192)),
                            os.getenv("IDLE") == "1",
                        )
                    ),
                    flush=True,
                )
