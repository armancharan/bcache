"""Matched scalar registered GETs and paused-session negative control."""
import csv
import os
import random
import signal
import sys
import time

from handles import bind, ready, word
from harness import burst, key, lib, load, mapped, val

if not __debug__:
    raise RuntimeError("requires assertions")
os.environ["SPIN"] = "0"
lib.session_cost.restype = word
lib.miss_cost.restype = word
lib.check_boundary()
modes = lib.session_modes()
labels = ["base", "unsafe", "ns", "late", "vdso"][:modes]
all_hits = (1 << modes) - 1
names = [key(i) for i in range(256)]


def hits(handle, value):
    return lib.session_hits(word(handle), word(value), modes)


with mapped("cells") as (a, b):
    lib.enable(3)
    h = bind(names)[0]
    with burst(a, 1, 64):
        ready(h)
        assert lib.registered_write(h, 42)
        os.kill(a.pid, signal.SIGSTOP)
        try:
            assert os.WIFSTOPPED(os.waitpid(a.pid, os.WUNTRACED)[1])
            assert hits(h, 42) == all_hits
            time.sleep(0.55)
            assert hits(h, 42) == 2  # Only the unsafe control accepts.
        finally:
            os.kill(a.pid, signal.SIGCONT)
    assert b("GET key:00000000") == (42).to_bytes(8, "little")

n = 65536
rng = random.Random(939)
rows = csv.writer(sys.stdout, lineterminator="\n")
rows.writerow(["block", "mode", "count", "elapsed_ns"])
for block in range(25):
    indices = random.Random(600 + block).choices(range(256), k=n)
    values = (word * n)(*(int.from_bytes(val(i), "little") for i in indices))
    with mapped("cells") as (a, b):
        load(b.socket)
        lib.enable(3)
        handles = bind(names)
        assert all(handles)
        ids = (word * n)(*(handles[i] for i in indices))
        with burst(a, 1, 64):
            ready(handles[-1])
            for i, handle in enumerate(handles):
                assert lib.registered_write(handle, int.from_bytes(val(i), "little"))
            assert hits(h, 42) == 0
            for mode in rng.sample(range(modes), modes):
                elapsed = lib.session_cost(mode, n, ids, values)
                rows.writerow([block, labels[mode], n, elapsed])
            assert b("SET key:00000000 abcdefgh") == b"+OK"
            assert hits(handles[0], int.from_bytes(b"abcdefgh", "little")) == all_hits
            assert b("DEL key:00000000") == b":1"
            assert hits(handles[0], 0) == 0
            for late in random.Random(block).sample([0, 1], 2):
                elapsed = lib.miss_cost(late, word(handles[0]), n)
                rows.writerow([block, "miss-late" if late else "miss-base", n, elapsed])
            assert b("SET key:00000000 12345678 EX 60") == b"+OK"
            assert hits(handles[0], 0) == 0
