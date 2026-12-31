"""Independent TCP workers. Fixed routing for the lifetime of each trial."""

import binascii
import contextlib
import json
import os
import shutil
import socket
import subprocess
import sys
import tempfile
import time
from pathlib import Path

if not __debug__:
    raise RuntimeError("requires assertions")
servers = {
    "bcache": os.path.abspath(os.getenv("BCACHE", "./bcache")),
    "redis": shutil.which("redis-server"),
}


def route(key, count):
    # Plain keys without hash tags, in contiguous ranges of Redis slots.
    return (binascii.crc_hqx(key, 0) % 16384) * count // 16384


def exchange(sock, data, expected):
    sock.sendall(data)
    out = bytearray()
    while len(out) < len(expected):
        chunk = sock.recv(len(expected) - len(out))
        if not chunk:
            raise EOFError("incomplete reply")
        out.extend(chunk)
    assert out == expected, (out[:60], expected[:60])


@contextlib.contextmanager
def workers(name, count):
    with contextlib.ExitStack() as stack:
        entries = []
        for _ in range(count):
            root = stack.enter_context(tempfile.TemporaryDirectory())
            with socket.socket() as sock:
                sock.bind(("127.0.0.1", 0))
                port = sock.getsockname()[1]
            proc = subprocess.Popen(
                [
                    servers[name],
                    "--bind",
                    "127.0.0.1",
                    "--port",
                    str(port),
                    "--save",
                    "",
                    "--appendonly",
                    "no",
                ],
                cwd=root,
                stdout=subprocess.DEVNULL,
            )
            stack.callback(proc.wait, 5)
            stack.callback(proc.terminate)
            for _ in range(300):
                if proc.poll() is not None:
                    raise RuntimeError("worker exited")
                try:
                    sock = socket.create_connection(("127.0.0.1", port), timeout=10)
                except ConnectionRefusedError:
                    time.sleep(0.01)
                else:
                    break
            else:
                raise TimeoutError("worker startup")
            stack.enter_context(sock)
            exchange(sock, b"PING\r\n", b"+PONG\r\n")
            entries.append((proc.pid, port, sock))
        yield entries


def memory(pid):
    if sys.platform == "darwin":
        from harness import ct, lib

        info = (ct.c_uint64 * 3)()
        assert lib.usage(pid, info) == 0
        return info[2], info[1]
    fields = {
        l.split()[0]: int(l.split()[1]) * 1024
        for l in Path(f"/proc/{pid}/smaps_rollup").read_text().splitlines()[1:]
        if l.startswith(("Rss:", "Pss:"))
    }
    return fields["Rss:"], fields["Pss:"]


def footprint(entries):
    time.sleep(0.25)
    return list(map(sum, zip(*(memory(pid) for pid, _, _ in entries))))


def load(entries, n, width):
    value = b"v" * width
    pending = [[] for _ in entries]
    counts = [0] * len(entries)

    def flush(j):
        if pending[j]:
            exchange(entries[j][2], b"".join(pending[j]), b"+OK\r\n" * len(pending[j]))
            pending[j].clear()

    for i in range(n):
        key = b"key:%012d" % i
        j = route(key, len(entries))
        counts[j] += 1
        pending[j].append(
            b"*3\r\n$3\r\nSET\r\n$16\r\n"
            + key
            + b"\r\n$%d\r\n" % width
            + value
            + b"\r\n"
        )
        if len(pending[j]) == 128:
            flush(j)
    for j, (_, _, s) in enumerate(entries):
        flush(j)
        exchange(s, b"DBSIZE\r\n", b":%d\r\n" % counts[j])
    for i in (0, n // 2, n - 1):
        key = b"key:%012d" % i
        exchange(
            entries[route(key, len(entries))][2],
            b"GET " + key + b"\r\n",
            b"$%d\r\n" % width + value + b"\r\n",
        )


def memory_cases():
    for name, path in servers.items():
        print("binary", name, Path(path).stat().st_size, flush=True)
    for block in range(int(os.getenv("BLOCKS", "3"))):
        for count, n, width in [
            (1, 32768, 100),
            (1, 32768, 1000),
            (1, 1000000, 3),
            (4, 32768, 100),
            (4, 1000000, 3),
        ]:
            for name in list(servers) if block % 2 == 0 else list(reversed(servers)):
                with workers(name, count) as entries:
                    empty = footprint(entries)
                    load(entries, n, width)
                    print(
                        "memory",
                        json.dumps(
                            [block, name, count, n, width, *empty, *footprint(entries)]
                        ),
                        flush=True,
                    )


if __name__ == "__main__":
    memory_cases()
