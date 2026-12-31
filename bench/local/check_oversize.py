"""A TCP packet boundary must not decide whether a registered key recovers."""

import ctypes as ct
import os
import socket
import sys

from values import bulk, burst, exchange, frame, lib, mapped, ok, ready, register

if sys.flags.optimize:
    raise RuntimeError("requires assertions")
os.environ["SPIN"] = "0"


def local(handle):
    buf = ct.create_string_buffer(4096)
    n = lib.registered_bytes(handle, buf, len(buf))
    return None if n < 0 else buf.raw[:n]


def check(size, split):
    key = b"binary\x00key"
    peer = b"other"
    old = b"previous"
    new = b"new\x00\r\n!!"
    value = (b"\x00\xff\r\n" * (size // 4 + 1))[:size]
    cmd = frame(b"SET", key, value)
    with mapped("pool") as (a, b):
        b.socket.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
        lib.enable(3)
        h, other = register(key), register(peer)
        with burst(a, 1, 64):
            ready(other)
            exchange(b, frame(b"SET", peer, old), ok)
            exchange(b, frame(b"SET", key, old), ok)
            assert local(h) == local(other) == old
            if split:
                b.socket.sendall(cmd[:split])
                # A round trip on another socket gives the server a turn.
                exchange(a.normal, frame(b"GET", peer), bulk(old))
                assert local(h) == old and local(other) == old, (size, split, "prefix")
            exchange(b, cmd[split:], ok)
            assert local(h) is None and local(other) == old, (size, split, "retire")
            exchange(b, frame(b"GET", key), bulk(value))
            assert local(h) is None
            refill = frame(b"SET", key, new)
            if split < 0:
                b.socket.sendall(refill[:-3])
                exchange(a.normal, frame(b"GET", peer), bulk(old))
                assert local(h) is None and local(other) == old
                refill = refill[-3:]
            exchange(b, refill, ok)
            assert local(h) == new and local(other) == old, (size, split, "refill")
            exchange(b, frame(b"GET", key), bulk(new))


for size in (65000, 4097, 131072):
    for split in (1, 10, 16, 25, 32, 1024, -2, -1, 0):
        check(size, split)
print("oversize retirement, retained peers and immediate refill passed")
