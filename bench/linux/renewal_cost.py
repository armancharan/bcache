"""Focused loopback comparison. List local binaries in order after the script name."""
import os
import random
import shutil
import sys

from cache_mix import check, prepare

if not __debug__:
    raise RuntimeError("assertions required")
paths = {name: "./" + name for name in sys.argv[1:]}
if not paths or len(paths) != len(sys.argv)-1 or "redis" in paths:
    raise ValueError("supply distinct bcache binary names")
paths["redis"] = shutil.which("redis-server")
for block in range(int(os.getenv("BLOCKS", "9"))):
    # Use the exact seeded workload, including the other commands that can
    # precede the target batch. Check every response and final state.
    data = prepare(block, 128, True)
    order = list(paths)
    random.Random(9631 + block).shuffle(order)
    for name in order:
        rows = list(check(paths[name], *data, True, cpu=True))
        for row in rows:
            print("renewal", block, name, *row, flush=True)
