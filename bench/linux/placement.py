"""Match the TCP point driver against a precomputed reply loop."""

import os
import socket
from contextlib import contextmanager
from pathlib import Path

from harness import server


def place(label):
    allowed = sorted(os.sched_getaffinity(0))
    if label == "default":
        return None
    cpu = allowed[0]
    if label == "same":
        target = cpu
    elif label == "separate":

        def siblings(c):
            return Path(
                f"/sys/devices/system/cpu/cpu{c}/topology/thread_siblings_list"
            ).read_text()

        target = next(c for c in allowed if siblings(cpu) != siblings(c))
    else:
        raise ValueError(label)
    print("placement", label, "client", cpu, "server", target, flush=True)
    os.sched_setaffinity(0, {cpu})
    return target


@contextmanager
def instance(binary, cpu, lib, count, width, expected):
    if binary:
        with server(binary) as (a, b):
            if cpu is not None:
                os.sched_setaffinity(a.pid, {cpu})
            yield a, b, a.socket
        return
    with socket.socket() as listener:
        listener.bind(("127.0.0.1", 0))
        listener.listen()
        with (
            socket.create_connection(listener.getsockname()) as s,
            listener.accept()[0] as peer,
        ):
            peer.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
            rd, wr = os.pipe()
            pid = os.fork()
            if pid == 0:
                try:
                    os.close(rd)
                    s.close()
                    if cpu is not None:
                        os.sched_setaffinity(0, {cpu})
                    os.write(wr, b".")
                    rc = lib.replay(
                        peer.fileno(), count, width, expected, len(expected) // count
                    )
                    os._exit(int(rc != 0))
                finally:
                    os._exit(2)
            os.close(wr)
            peer.close()
            try:
                with os.fdopen(rd, "rb") as ready:
                    assert ready.read(1) == b"."
                yield None, None, s
            finally:
                s.close()
                assert os.waitpid(pid, 0)[1] == 0
