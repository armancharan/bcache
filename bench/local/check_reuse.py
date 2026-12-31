"""Reuse connections while short replies are still in flight (macOS lab only)."""

import os
import signal
import socket
import struct

from independent import bulk, exchange, frame, server

if not __debug__:
    raise RuntimeError("requires assertions")

for mode in ("116", "1132"):
    os.environ["BC_WRITER"] = mode
    with server("bcache-barrier") as (a, b):
        for wave in range(12):
            peers = [
                socket.create_connection(("127.0.0.1", b.port), timeout=3)
                for _ in range(96)
            ]
            # Ensure the server has accepted the entire wave. Hold our
            # disposable server so enough sockets are readable in one turn.
            for peer in peers:
                peer.sendall(frame(b"PING"))
                with peer.makefile("rb") as reader:
                    assert reader.readline() == b"+PONG\r\n"
            try:
                os.kill(a.pid, signal.SIGSTOP)
                for i, peer in enumerate(peers):
                    peer.sendall(frame(b"ECHO", struct.pack(">II", wave, i)))
            finally:
                os.kill(a.pid, signal.SIGCONT)
            for i, s in enumerate(peers):
                if i % 3 == 0:
                    s.setsockopt(
                        socket.SOL_SOCKET, socket.SO_LINGER, struct.pack("ii", 1, 0)
                    )
                    s.close()
                elif i % 3 == 1:
                    s.shutdown(socket.SHUT_WR)
            for i, peer in enumerate(peers):
                if i % 3:
                    expected = bulk(struct.pack(">II", wave, i))
                    with peer.makefile("rb") as reader:
                        assert reader.read(len(expected)) == expected
                        if i % 3 == 1:
                            assert reader.read(1) == b""
                    peer.close()
            exchange(b, frame(b"PING"), b"+PONG\r\n")
