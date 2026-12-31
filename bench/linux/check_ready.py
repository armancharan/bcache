"""Check Linux readiness, backpressure and slot reuse against a private server."""

import os
import socket
import subprocess
import tempfile
import time
from contextlib import ExitStack
from pathlib import Path

if not __debug__:
    raise RuntimeError("requires assertions")


def free_port():
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def ping(c):
    c.sendall(b"PING\r\n")
    assert c.recv(7, socket.MSG_WAITALL) == b"+PONG\r\n"


def run(binary, epoll):
    with ExitStack() as stack:
        root = stack.enter_context(tempfile.TemporaryDirectory())
        port = free_port()
        p = subprocess.Popen(
            [
                os.path.abspath(binary),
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
            env=dict(os.environ, BC_CLIENTS="66"),
            stdout=subprocess.DEVNULL,
        )
        stack.callback(p.wait)
        stack.callback(p.terminate)

        def connect():
            return socket.create_connection(("127.0.0.1", port), timeout=5)

        def check():
            assert p.poll() is None
            fds = Path(f"/proc/{p.pid}/fd")
            assert any("eventpoll" in os.readlink(fd) for fd in fds.iterdir()) == epoll

        for _ in range(200):
            try:
                control = stack.enter_context(connect())
                break
            except ConnectionRefusedError:
                time.sleep(0.01)
        else:
            raise RuntimeError("startup failed")
        ping(control)
        check()
        # Delayed replies must rearm writable interest and drain in order.
        with connect() as slow:
            slow.setsockopt(socket.SOL_SOCKET, socket.SO_RCVBUF, 65536)
            value = b"v" * 60000
            control.sendall(b"SET k " + value + b"\r\n")
            assert control.recv(5, socket.MSG_WAITALL) == b"+OK\r\n"
            slow.sendall(b"GET k\r\n" * 120 + b"ECHO end\r\n")
            slow.shutdown(socket.SHUT_WR)
            time.sleep(0.05)
            ping(control)
            want = (b"$60000\r\n" + value + b"\r\n") * 120 + b"$3\r\nend\r\n"
            with slow.makefile("rb") as stream:
                assert stream.read(len(want)) == want
                assert not stream.read(1)
        # Reuse descriptors, including after protocol errors.
        for i in range(200):
            with connect() as c:
                c.sendall(b"PI")
                ping(control)
                c.sendall(b"NG\r\n*x\r\n")
                with c.makefile("rb") as stream:
                    assert stream.readline() == b"+PONG\r\n"
                    assert stream.readline().startswith(b"-ERR Protocol error")
        peers = [stack.enter_context(connect()) for _ in range(65)]
        for c in peers:
            ping(c)
        for c in peers:
            c.sendall(b"PING\r\n")
        for c in peers:
            assert c.recv(7, socket.MSG_WAITALL) == b"+PONG\r\n"
        a, b = stack.enter_context(connect()), stack.enter_context(connect())
        for c in (a, b):
            c.sendall(b"PING\r\n")
        time.sleep(0.02)
        peers.pop().close()
        assert a.recv(7, socket.MSG_WAITALL) == b"+PONG\r\n"
        assert b.recv(256).startswith(b"-ERR max number")
        # A full server must finish multiple refusal batches without new I/O.
        wave = [stack.enter_context(connect()) for _ in range(32)]
        for c in wave:
            c.sendall(b"PING\r\n")
        for c in wave:
            assert c.recv(256).startswith(b"-ERR max number")
        ping(a)
        a.close()
        ping(control)
        check()
        # Replace the listener while old sockets stay live.
        port = free_port()
        control.sendall(f"CONFIG SET port {port}\r\n".encode())
        assert control.recv(5, socket.MSG_WAITALL) == b"+OK\r\n"
        with connect() as c:
            ping(c)
        ping(control)
        check()
        print(binary, "passed")


run(os.getenv("BCACHE", "./bcache"), os.getenv("EPOLL", "1") == "1")
