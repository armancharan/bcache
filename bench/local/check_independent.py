"""Hold back a reply to catch accidental pipelining or skipped validation."""

import socket
from concurrent.futures import ThreadPoolExecutor

from independent import Boundary, lib, word

if not __debug__:
    raise RuntimeError("requires assertions")


def check(corrupt):
    client, peer = socket.socketpair()
    with client, peer, ThreadPoolExecutor(1) as pool:
        times = (word * 5)()
        job = pool.submit(
            lib.independent_trial,
            client.fileno(),
            2,
            (Boundary * 2)(Boundary(1, 1), Boundary(2, 2)),
            b"AB",
            b"XY",
            word(lib.independent_now()),
            word(0),
            True,
            times,
        )
        try:
            peer.settimeout(2)
            assert peer.recv(2) == b"A"
            peer.settimeout(0.01)
            try:
                peer.recv(1)
            except TimeoutError:
                pass
            else:
                raise AssertionError("expected the client to wait for the reply")
            peer.settimeout(2)
            peer.sendall(b"Z" if corrupt else b"X")
            if not corrupt:
                assert peer.recv(1) == b"B"
                peer.sendall(b"Y")
            assert job.result(timeout=2) == (-3 if corrupt else 0)
            assert corrupt or times[0] >= 9_000_000
        finally:
            peer.close()


check(False)
check(True)
