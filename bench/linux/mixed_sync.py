"""Trace mixed TCP requests against real syncs. See mixed_sync.md."""

import os
import random
import struct
import subprocess
import sys
import tempfile
from unittest.mock import patch

from power_cut import AOF, server, exchange, frame
from sync_floor import overlap, pct


def decode(c, d, writers):
    lat = [[], []]
    pos = 0
    for i in range(50):
        n = struct.unpack_from("I", d, pos)[0]
        pos += 4
        if i < writers:
            assert c("GET key:%08d" % i) == b"%064x" % n
        lat[int(i < writers)].extend(
            struct.iter_unpack("QQ", memoryview(d)[pos : pos + n * 16])
        )
        pos += n * 16
    assert pos == len(d)
    return lat


def run(root, binary, writers, shared):
    clean = dict(os.environ)
    with tempfile.TemporaryFile(dir="/dev/shm") as f, tempfile.TemporaryDirectory(
        dir=root
    ) as td:
        f.truncate(8 + 65536 * 24)
        with patch.dict(
            os.environ, FLOOR_FD=str(f.fileno()), LD_PRELOAD=os.path.abspath("floor.so")
        ), server(
            binary,
            folder=td,
            fd=f.fileno(),
            extra=AOF
            + ["--appendfsync", "always", "--no-appendfsync-on-rewrite", "no"],
        ) as (
            c,
            _,
        ):
            exchange(
                c,
                b"".join(frame(b"SET", b"key:%08d" % i, b"0" * 64) for i in range(50)),
                b"+OK\r\n" * 50,
            )
            assert c("WAITAOF 1 0 5000") == [b":1", b":0"]
            d = subprocess.check_output(
                ["./disk-client", str(c.port), str(writers), str(shared)], env=clean
            )
            lat = decode(c, d, writers)
            assert c("WAITAOF 1 0 5000") == [b":1", b":0"]
        (count,) = struct.unpack("Q", f.read(8))
        spans = sorted(struct.iter_unpack("QQQ", f.read(count * 24)))
    start = min(min(x)[0] for x in lat)
    end = max(max(b for a, b in x) for x in lat)
    spans = [s for s in spans if start <= s[0] <= end]
    ends = [s[2] for s in spans]
    assert spans and all(c <= s[0] for c, s in zip(ends, spans[1:]))
    raw = sorted(b - a for a, b, c in spans)
    for op, v in zip(["get", "set"], lat):
        v.sort(key=lambda x: x[1] - x[0])
        slow = v[int((len(v) - 1) * 0.999) :]
        share = sum(overlap(a, b, spans, ends) for a, b in slow) / sum(
            b - a for a, b in slow
        )
        yield (
            op,
            len(v),
            round(len(v) * 1e9 / (end - start), 1),
            *[
                round((b - a) / 1000, 2)
                for a, b in (v[int((len(v) - 1) * q)] for q in (0.5, 0.99, 0.999))
            ],
            len(spans),
            *[pct(raw, q) for q in (0.5, 0.99, 0.999, 1)],
            round(share, 4),
        )


def main(root, mode, block):
    if any(k in os.environ for k in ("FLOOR_DELAY", "FLOOR_SPIKE", "LD_PRELOAD")):
        raise RuntimeError("Run without injected delays or preloads")
    assert mode in ("native", "private", "immediate") and block >= 0
    builds = {
        "base": "./base",
        "copy": "./base",
        "target": "./bcache",
        "redis": os.environ["REDIS_SERVER"],
    }
    for writers, shared in [(10, 1), (10, 0), (25, 0)]:
        order = random.Random(117 * block + writers + shared).sample(
            list(builds), len(builds)
        )
        for name in order:
            for row in run(root, builds[name], writers, shared):
                print("sample", mode, block, name, writers, shared, *row, flush=True)


if __name__ == "__main__":
    main(sys.argv[1], sys.argv[2], int(sys.argv[3]))
