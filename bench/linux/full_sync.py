"""Interrupt a full sync at a known record boundary on Linux.

PYTHONPATH=bench/local BCACHE=./bcache REDIS_SERVER=$(which redis-server) \
    python3 bench/linux/full_sync.py
"""

import os
import signal
import socket
import tempfile
import threading
import time
from contextlib import contextmanager
from unittest.mock import patch

from harness import bulk, conn, exchange, frame, read, server

if not __debug__:
    raise RuntimeError("requires assertions")

ID = b"a" * 40
NIL = b"$-1"
OLD = [b"intact", NIL, NIL]
NEW = [NIL, b"1", b"2"]


def transfer(native):
    header = b"+FULLRESYNC " + ID + b" 7\r\n"
    magic = b"REDIS0011"
    eof = b"\xff" + bytes(8)
    if native:
        prefix = header + b"$18\r\n" + magic + eof + frame(b"SET", b"a", b"1")
        return prefix, frame(b"SET", b"b", b"2") + frame(b"REPLCONF", b"BCACHE", ID, b"7")
    return (header + b"$30\r\n" + magic + b"\xfe\x00\x00\x01a\x011",
            b"\x00\x01b\x012" + eof)


@contextmanager
def upstream(payload, gate=None, rejected=False, heartbeat=None):
    # Both engines initiate PSYNC. Only Redis sends an initial PING.
    done = threading.Event()
    sent = threading.Event()
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        sock.listen()
        sock.settimeout(10)

        def respond():
            with sock.accept()[0] as c, c.makefile("rb") as f:
                c.settimeout(8)
                while True:
                    command = read(f)[0].lower()
                    if command == b"psync":
                        break
                    c.sendall(b"+PONG\r\n" if command == b"ping" else b"+OK\r\n")
                if gate is not None:
                    assert gate.wait(8)
                c.sendall(payload)
                if heartbeat is not None:
                    heartbeat.append(read(f))
                if rejected:
                    # A rejected history must disconnect, even with no more data arriving.
                    try:
                        while c.recv(1024):
                            pass
                    except ConnectionResetError:
                        pass
                sent.set()
                done.wait(12)

        thread = threading.Thread(target=respond, daemon=True)
        thread.start()
        try:
            yield sock.getsockname()[1], sent
        finally:
            done.set()
            thread.join(12)


def until(check):
    for _ in range(500):
        if check():
            return
        time.sleep(.01)
    raise AssertionError("replication state did not converge")


@contextmanager
def follow(c, payload, rejected=False):
    with upstream(payload, rejected=rejected) as (port, sent):
        assert c(f"REPLICAOF 127.0.0.1 {port}") == b"+OK"
        assert sent.wait(10)
        yield


def trial(binary, native, mode, retry, reference=False):
    print(binary, "walk" if native else "RDB", mode, "retry" if retry else "cut", flush=True)
    first, last = transfer(native)
    opts = ["--appendonly", "yes", "--appendfsync", "always"] if mode == "aof" else []
    with tempfile.TemporaryDirectory() as folder:
        env = {"BC_SAVE": folder + "/log", "BC_SYNC": "always"} if mode == "log" else {}
        with patch.dict(os.environ, env), server(binary, folder=folder, extra=opts) as (c, _):
            assert c("SET old intact") == b"+OK"
            with follow(c, first):
                if reference:
                    until(lambda: b"master_sync_in_progress:1" in c("INFO replication"))
                    assert c("MGET old a b") == OLD
                else:
                    until(lambda: c("GET a").startswith(b"-LOADING"))
                    assert c("REPLICAOF NO ONE").startswith(b"-LOADING")
            until(lambda: b"master_sync_in_progress:0" in c("INFO replication"))
            if reference:
                assert c("REPLICAOF NO ONE") == b"+OK"
                assert c("MGET old a b") == OLD
            else:
                for command in ("REPLICAOF NO ONE", "SLAVEOF NO ONE", "GET a", "SAVE"):
                    assert c(command).startswith(b"-LOADING"), command
                assert c("ROLE")[0] == b"slave"
                peer = conn(c.port)
                assert peer(["PSYNC", ID.decode(), "8", "FAILOVER"]).startswith(b"-")
                peer.socket.close()
                assert c("ROLE")[0] == b"slave"
                if retry:
                    with follow(c, b"+CONTINUE\r\n", rejected=True):
                        assert c("REPLICAOF NO ONE").startswith(b"-LOADING")
                    bad = (frame(b"REPLCONF", b"BCACHE", b"wrong-id", b"7")
                           if native else last[:-1] + b"\x01")
                    with follow(c, first + bad, rejected=True):
                        assert c("REPLICAOF NO ONE").startswith(b"-LOADING")
                    with follow(c, first + last):
                        until(lambda: b"master_link_status:up" in c("INFO replication"))
                        assert c("MGET old a b") == NEW
                        assert c("REPLICAOF NO ONE") == b"+OK"
                        assert c("ROLE")[0] == b"master"
                if mode != "none":
                    os.kill(c.pid, signal.SIGKILL)
        if mode != "none" and not reference:
            with patch.dict(os.environ, env), server(binary, folder=folder, extra=opts) as (c, _):
                assert c("MGET old a b") == (NEW if retry else OLD)


def string_recovery(binary, redis):
    # Redis can store the same logical string raw, as an integer or compressed.
    # Check the absolute expiry and binary payload after replay in both engines.
    values = [(b"", b""), (b"integer", b"-32768"), (b"literal", b"0007"),
              (b"key\x00\r\n", bytes(range(256))), (b"large", b"abcd\xff" * 262144)]
    deadline = str(int(time.time() * 1000) + 600000).encode()
    opts = ["--appendonly", "yes", "--appendfsync", "everysec"]
    primary = ["--repl-diskless-sync", "no", "--repl-diskless-sync-delay", "0"]

    def check(c):
        assert c("SELECT 0") == b"+OK"
        assert c("GET integer") == b"other"
        assert c("SELECT 3") == b"+OK"
        for k, v in values:
            exchange(c, frame(b"GET", k), bulk(v))
        assert c("PEXPIRETIME large") == b":" + deadline
        assert c("PTTL literal") == b":-1"

    with tempfile.TemporaryDirectory() as folder, server(redis, extra=primary) as (a, _):
        assert a("SET integer other") == b"+OK"
        assert a("SELECT 3") == b"+OK"
        for k, v in values:
            exchange(a, frame(b"SET", k, v), b"+OK\r\n")
        exchange(a, frame(b"PEXPIREAT", b"large", deadline), b":1\r\n")
        with server(binary, folder=folder, extra=opts) as (b, _):
            assert b("SELECT 3") == b"+OK"
            assert b("LPUSH literal stale") == b":1"
            assert b(f"REPLICAOF 127.0.0.1 {a.port}") == b"+OK"
            until(lambda: b"master_link_status:up" in b("INFO replication"))
            check(b)
            os.kill(b.pid, signal.SIGKILL)
        for engine in (binary, redis):
            with server(engine, folder=folder, extra=opts) as (c, _):
                check(c)


def acknowledgements(binary):
    with server(binary) as (c, _):
        first, last = transfer(False)
        with follow(c, first.replace(b" 7\r\n", b" 4000000\r\n") + last):
            until(lambda: b"master_link_status:up" in c("INFO replication"))
            assert c("REPLICAOF NO ONE") == b"+OK"
        seen = []
        with upstream(transfer(True)[0], heartbeat=seen) as (port, sent):
            assert c(f"REPLICAOF 127.0.0.1 {port}") == b"+OK"
            assert sent.wait(10)
            assert seen == [[b"REPLCONF", b"ACK", b"-1"]], seen

    with server(binary) as (c, _), socket.create_connection(
            ("127.0.0.1", c.port), timeout=3) as peer, peer.makefile("rb") as f:
        peer.sendall(frame(b"REPLCONF", b"listening-port", b"12345", b"capa", b"bcache"))
        assert read(f) == b"+OK"
        peer.sendall(frame(b"PSYNC", b"?", b"-1"))
        assert read(f).startswith(b"+FULLRESYNC")
        assert f.readline() == b"$18\r\n"
        assert len(f.read(18)) == 18
        while True:
            record = read(f)
            if record[:2] == [b"REPLCONF", b"BCACHE"]:
                break
        for value in (b"-1", b"4000000"):
            peer.sendall(frame(b"REPLCONF", b"ACK", value))
        assert c("WAIT 1 50") == b":0"
        assert c("ROLE")[2] == []
        assert b"not online" in c("FAILOVER TO 127.0.0.1 12345")
        peer.sendall(frame(b"REPLCONF", b"ACK", record[-1]))
        until(lambda: len(c("ROLE")[2]) == 1)


def cluster_cut(binary):
    with tempfile.TemporaryDirectory() as folder, socket.socket() as reserve:
        reserve.bind(("127.0.0.1", 0))
        bus = reserve.getsockname()[1]
        reserve.close()
        gate = threading.Event()
        with upstream(transfer(True)[0], gate) as (port, sent):
            leader = "a" * 40
            with open(folder + "/nodes", "w") as nodes:
                nodes.write(f"{'b'*40} 127.0.0.1:1@2 myself,slave {leader} 0 0 0 connected\n"
                            f"{leader} 127.0.0.1:{port}@4 master - 0 0 1 connected 0-16383\n"
                            "vars currentEpoch 1 lastVoteEpoch 0\n")
            env = {"BC_CLUSTER_PROTECTED": "no", "BC_CLUSTER": folder + "/nodes", "BC_CLUSTER_PORT": str(bus)}
            with patch.dict(os.environ, env), server(binary, folder=folder) as (c, _):
                gate.set()
                assert sent.wait(8)
                until(lambda: b"master_sync_in_progress:1" in c("INFO replication"))
                for command in ("CLUSTER FAILOVER TAKEOVER", "CLUSTER FAILOVER FORCE",
                                "CLUSTER RESET HARD"):
                    assert c(command).startswith(b"-LOADING"), command
                assert c("ROLE")[0] == b"slave"
                assert b"myself,slave" in c("CLUSTER NODES")


if __name__ == "__main__":
    for mode in ("none", "aof"):
        trial(os.environ["REDIS_SERVER"], False, mode, False, reference=True)
    for native in (False, True):
        for mode in ("none", "aof", "log"):
            for retry in (False, True):
                trial(os.environ["BCACHE"], native, mode, retry)
    string_recovery(os.environ["BCACHE"], os.environ["REDIS_SERVER"])
    acknowledgements(os.environ["BCACHE"])
    cluster_cut(os.environ["BCACHE"])
    print("full sync integrity OK")
