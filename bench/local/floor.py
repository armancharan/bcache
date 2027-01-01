"""Cost per ready eight-byte read in a live registered session."""
import ctypes as ct
import csv
import os
import random
import sys

from handles import bind, ready, word
from harness import burst, key, lib, load, mapped, val

if not __debug__:
    raise RuntimeError("requires assertions")
lib.read_cost.restype = word
lib.registered_read_many.argtypes = [ct.POINTER(word), ct.POINTER(word), ct.c_uint]
os.environ["SPIN"] = "0"
names = [key(i) for i in range(256)]
n = 65536
out = (word * 256)()
rng = random.Random(736)
rows = csv.writer(sys.stdout, lineterminator="\n")
rows.writerow(["block", "width", "count", "elapsed_ns"])
old = 0
for block in range(15):
    indices = random.Random(600 + block).choices(range(256), k=n)
    values = (word * n)(*(int.from_bytes(val(i), "little") for i in indices))
    with mapped("cells") as (a, b):
        load(b.socket)
        lib.enable(3)
        handles = bind(names)
        assert all(handles)
        ids = (word * n)(*(handles[i] for i in indices))
        assert not lib.registered_read_many(ids, out, 1)
        with burst(a, 1, 64):
            ready(handles[-1])
            assert not lib.registered_read_many(ids, out, 0)
            assert not lib.registered_read_many(ids, out, 257)
            assert not lib.registered_read_many((word * 2)(ids[0], old), out, 2)
            old = ids[0]
            for i, h in enumerate(handles):
                assert lib.registered_write(h, int.from_bytes(val(i), "little"))
            for width in rng.sample([-2, -1, 0, 1, 4, 16, 64, 256], 8):
                elapsed = lib.read_cost(width, ids, values, n)
                rows.writerow([block, width, n, elapsed])
        assert not lib.registered_read_many(ids, out, 1)
        assert b(["GET", names[-1].decode()]) == val(255)
