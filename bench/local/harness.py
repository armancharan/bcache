"""Private loopback server with an inherited mapping and wake pipe."""

import socket, subprocess as sp, tempfile, time, os, contextlib
from pathlib import Path


def read(f):
    l = f.readline()
    if not l:
        raise EOFError
    if l[:1] == b"$" and l[1:2] != b"-":
        return f.read(int(l[1:]) + 2)[:-2]
    if l[:1] == b"*" and l[1:2] != b"-":
        return [read(f) for _ in range(int(l[1:]))]
    return l.strip()


def conn(port):
    s = socket.create_connection(("127.0.0.1", port), timeout=3)
    f = s.makefile("rb")

    def run(c):
        a = c.split() if type(c) == str else c
        s.sendall(
            (
                "*%d\r\n" % len(a) + "".join("$%d\r\n%s\r\n" % (len(x), x) for x in a)
            ).encode("latin1")
        )
        return read(f)

    run.socket = s
    run.port = port
    return run


@contextlib.contextmanager
def server(binary="bcache", folder=None, extra=[], fd=None, notify=None):
    with tempfile.TemporaryDirectory() as td, socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        port = sock.getsockname()[1]
        sock.close()
        p = sp.Popen(
            [
                os.path.abspath(binary),
                "--bind",
                "127.0.0.1",
                "--port",
                str(port),
                "--save",
                "",
            ]
            + extra,
            cwd=folder or td,
            pass_fds=tuple(i for i in (fd, notify) if i != None),
            env=dict(
                os.environ,
                **({"BC_TRIAL_FD": str(fd)} if fd != None else {}),
                **({"BC_NOTIFY_FD": str(notify)} if notify != None else {}),
            ),
            stdout=sp.DEVNULL,
            stderr=sp.PIPE,
        )
        try:
            for _ in range(150):
                if p.poll() != None:
                    raise Exception(p.stderr.read()[-300:])
                try:
                    a = conn(port)
                    break
                except OSError:
                    time.sleep(0.01)
            # Redis can accept TCP during AOF replay. Only LOADING is transient.
            reply = a("PING")
            for _ in range(150):
                if not reply.startswith(b"-LOADING "):
                    break
                time.sleep(0.01)
                reply = a("PING")
            assert reply == b"+PONG", reply
            a.pid = p.pid
            yield a, conn(port)
        finally:
            p.terminate()
            p.wait(timeout=4)
            if p.returncode:
                print(
                    p.returncode, p.stderr.read()[-350:], file=__import__("sys").stderr
                )


import sys, random, json, statistics as st, gc


def frame(*parts):
    return b"*%d\r\n" % len(parts) + b"".join(
        b"$%d\r\n" % len(x) + x + b"\r\n" for x in parts
    )


def key(i):
    return b"key:%08d" % i


def bulk(v):
    return b"$%d\r\n" % len(v) + v + b"\r\n"


ok = b"+OK\r\n"


def val(i):
    return b"%08x" % i


def load(s):
    for start in range(0, 16384, 256):
        s.sendall(
            b"".join(frame(b"SET", key(i), val(i)) for i in range(start, start + 256))
        )
        assert s.recv(1280, socket.MSG_WAITALL) == ok * 256


import ctypes as ct, concurrent.futures as cf

lib = ct.CDLL(str(Path(__file__).with_name("client.dylib").resolve()))


def usage(a):
    data = (ct.c_uint64 * 3)()
    assert lib.usage(a.pid, data) == 0
    return list(data)


def exchange(a, data, reply):
    a = getattr(a, "normal", a)
    a.socket.sendall(data)
    # Timeout sockets can return a short read even with MSG_WAITALL.
    received = bytearray()
    while len(received) < len(reply):
        part = a.socket.recv(len(reply) - len(received), socket.MSG_WAITALL)
        if not part:
            raise EOFError("incomplete reply")
        received.extend(part)
    assert received == reply


@contextlib.contextmanager
def mapped(writable=False):
    rd, wr = os.pipe()
    try:
        for fd in (rd, wr):
            os.set_blocking(fd, False)
        with start_with_pipe(rd, wr, writable) as pair:
            yield pair
    finally:
        os.close(rd)
        os.close(wr)


def choose(wr, name):
    assert name in ("pipe", "socket")
    lib.transport(wr, int(name == "pipe"))


@contextlib.contextmanager
def start_with_pipe(rd, wr, writable=False):
    with tempfile.TemporaryFile() as f, tempfile.TemporaryDirectory() as td:
        if writable == "writer":
            assert lib.attach_writer(f.fileno()) == 344464
        elif writable == "pool":
            assert lib.attach_pool(f.fileno()) == 209296
        elif writable == "cells":
            assert lib.attach_cells(f.fileno()) == 78224
        elif writable and os.getenv("BANK_MARK"):
            assert (
                lib.attach_double(
                    f.fileno(),
                    int(os.environ["BANK_MARK"]),
                    int(os.getenv("BANK_WAIT", "0")),
                )
                == 360600
            )
        elif writable:
            assert lib.attach_log(f.fileno()) == 344200
        else:
            assert lib.attach(f.fileno()) == 327808
        try:
            path = td + "/ctrl"
            with server(
                os.getenv("BIN", "bcache"),
                fd=f.fileno(),
                notify=rd,
                extra=["--unixsocket", path],
            ) as (tcp, other):
                with socket.socket(socket.AF_UNIX) as u:
                    u.connect(path)
                    u.sendall(frame(b"CLIENT", b"ID"))
                    with u.makefile("rb") as uf:
                        uid = int(read(uf)[1:])

                    class Link:
                        def __call__(self, cmd):
                            return other(cmd)

                    link = Link()
                    link.normal = tcp
                    link.socket = u
                    link.owner = uid
                    link.pid = tcp.pid
                    a = tcp if os.getenv("TCP") else link
                    if a is tcp:
                        a.owner = int(a("CLIENT ID")[1:])
                    a.socket.setblocking(True)
                    a.socket.setsockopt(
                        socket.SOL_SOCKET,
                        socket.SO_RCVTIMEO,
                        __import__("struct").pack("ll", 2, 0),
                    )
                    lib.config(a.socket.fileno(), int(os.getenv("SPIN", "-2")))
                    a.writer = wr
                    choose(wr, os.getenv("METHOD", "pipe"))
                    yield a, other
        finally:
            lib.detach()


@contextlib.contextmanager
def burst(a, n, cap):
    lib.begin_run(n, cap, ct.c_uint64(a.owner))
    a.socket.sendall(b"PING\r\n")
    try:
        yield
    finally:
        lib.end_run()
        assert not lib.failed()
        assert a.socket.recv(7, socket.MSG_WAITALL) == b"+PONG\r\n"
