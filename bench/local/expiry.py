"""Probe the first post-deadline scalar GET with the server suspended."""
import csv
import ctypes as ct
import os
import random
import signal
import sys

from handles import bind, ready, word
from harness import burst, key, lib, mapped

if not __debug__:
    raise RuntimeError("requires assertions")
os.environ["SPIN"] = "0"
lib.expiry_cost.restype = lib.first_late.restype = word
n = 65536
names = [key(i) for i in range(256)]
kinds = 3 if sys.platform == "linux" else 2
rng = random.Random(907)
rows = csv.writer(sys.stdout, lineterminator="\n")
rows.writerow(["block", "held", "probe_lag_ns", "flag_hit", "clock_hit", "timer_hit",
               "count", "clock_ns", "flag_ns", "timer_ns"])
for block in range(16):
    held = int(block % 4 == 0)
    indices = random.Random(600 + block).choices(range(256), k=n)
    values = (word * n)(*(i + 1 for i in indices))
    with mapped("cells") as (a, b):
        lib.enable(3)
        handles = bind(names)
        assert all(handles)
        ids = (word * n)(*(handles[i] for i in indices))
        with burst(a, 1, 64):
            ready(handles[-1])
            for i, h in enumerate(handles):
                assert lib.registered_write(h, i + 1)
            elapsed = [None] * 3
            accepted = ct.c_int()
            lib.arm_expiry(held)
            try:
                for kind in rng.sample(range(kinds), kinds):
                    elapsed[kind] = lib.expiry_cost(kind, ids, values, n)
                os.kill(a.pid, signal.SIGSTOP)
                try:
                    assert os.WIFSTOPPED(os.waitpid(a.pid, os.WUNTRACED)[1])
                    lag = lib.first_late(word(handles[0]), word(1), ct.byref(accepted))
                finally:
                    os.kill(a.pid, signal.SIGCONT)
            finally:
                lib.finish_expiry(held)
            assert lag != (1 << 64) - 1
            hits = [(accepted.value >> i) & 1 if i < kinds else None for i in range(3)]
            rows.writerow([block, held, lag, *hits, n, *elapsed])
            sys.stdout.flush()
            assert not any(hits[1:]) and (not held or hits[0])
        assert b("GET key:00000000") == (1).to_bytes(8, "little")
