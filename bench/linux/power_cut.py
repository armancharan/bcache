"""Replay durable projections of Linux AOF publications in isolated directories.

PYTHONPATH=bench/local BCACHE=./bcache REDIS_SERVER=$(which redis-server) \
    python3 bench/linux/power_cut.py

Models loss of unsynced data and names, plus early persistence of a manifest
rename. It does not model torn sectors, reordered device flushes or firmware.
"""
import os
import select
import signal
import socket
import subprocess
import tempfile
from pathlib import Path
from unittest.mock import patch

from full_sync import NIL, server, transfer, until
from harness import bulk, conn, exchange, frame, read

MANIFEST = "appendonly.aof.manifest"
AOF = ["--appendonly", "yes", "--auto-aof-rewrite-percentage", "0"]
EXPECTED = [b"one", b"two", b"three"]


def events(root):
    return (root / "events").read_text().splitlines()


def projections(root):
    files, names = {}, {}
    parent = False
    for step, line in enumerate(events(root), 1):
        kind, *args = line.split()
        if kind == "F":
            files[args[0]] = (root / args[1]).read_bytes()
        elif kind == "D":
            names = {name: ino for ino, name in (pair.split(":", 1) for pair in args)}
        elif kind == "P":
            parent = True
        elif kind == "R":
            # A manifest rename could reach storage before the next directory
            # barrier, with only the previously synced segment names available.
            early = dict(names, **{MANIFEST: args[0]})
            yield step, "early", parent, image(early, files)
        else:
            raise AssertionError(line)
        yield step, "synced", parent, image(names, files)


def image(names, files):
    # New, empty segments need no data blocks. Ignore unreferenced scratch files.
    return {name: files.get(ino, b"") for name, ino in names.items()
            if name.startswith("appendonly.aof.")}


def replay(binary, state):
    with tempfile.TemporaryDirectory() as dest:
        folder = Path(dest) / "appendonlydir"
        folder.mkdir()
        for name, data in state.items():
            (folder / name).write_bytes(data)
        with server(binary, folder=dest, extra=AOF) as (c, _):
            return c("MGET a b c")


def complete(c):
    info = c("INFO persistence")
    return (b"aof_rewrite_in_progress:0" in info and
            b"aof_rewrite_scheduled:0" in info and b"aof_last_bgrewrite_status:ok" in info)


def write(c, mode):
    assert c("SET a one") == b"+OK"
    assert c("MULTI") == b"+OK"
    assert c("SET b two") == b"+QUEUED"
    assert c("SET c three") == b"+QUEUED"
    assert c("EXEC") == [b"+OK", b"+OK"]
    if mode == "everysec":
        assert c("WAITAOF 1 0 5000") == [b":1", b":0"]


def cuts(binary, mode, stub, required):
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        live = root / "live"
        live.mkdir()
        with patch.dict(os.environ, LD_PRELOAD=str(stub)), \
                server(binary, folder=live, extra=AOF + ["--appendfsync", mode]) as (c, _):
            write(c, mode)
            ack = len(events(root))
            if mode != "no":
                assert c("BGREWRITEAOF").startswith(b"+")
                until(lambda: complete(c))
            os.kill(c.pid, signal.SIGKILL)
        states = list(projections(root))
        durable = next(x for x in states if x[0] == ack and x[1] == "synced")
        if mode == "no":
            # Negative control. A normal reply alone need not imply durability.
            got = replay(binary, durable[3])
            print(binary, mode, "last synced image", got, flush=True)
            if required:
                assert got == [NIL] * 3
            return
        # Separate first-directory durability from the preexisting-directory case.
        if not durable[2]:
            # A lost directory entry yields an empty startup in this model.
            with server(binary, extra=AOF) as (fresh, _):
                assert fresh("MGET a b c") == [NIL] * 3
        assert any(k == "early" and i > ack for i, k, _, _ in states)
        checked, unsafe = set(), 0
        for i, kind, _, data in states:
            if i < ack:
                continue
            if MANIFEST not in data:
                unsafe += 1
                continue
            refs = [row.split()[1].decode() for row in data[MANIFEST].splitlines()
                    if b" type h" not in row]
            if not refs or any(name not in data for name in refs):
                unsafe += 1
                continue
            # An incomplete EXEC after the confirmed transaction must not
            # erase the confirmed prefix or apply its queued overwrite.
            if i == ack and kind == "synced":
                torn = data.copy()
                torn[refs[-1]] += frame(b"MULTI") + frame(b"SET", b"a", b"lost") + b"*1\r\n$4\r\nEX"
                assert replay(binary, torn) == EXPECTED
            identity = tuple(sorted(data.items()))
            if identity not in checked:
                assert replay(binary, data) == EXPECTED, (binary, mode, i, kind)
                checked.add(identity)
        print(binary, mode, "parent synced", durable[2], "restarted images", len(checked),
              "missing references", unsafe, flush=True)
        if required:
            assert durable[2] and not unsafe and len(checked) >= 3


def replacement(binary, stub):
    """Cut immediately before/after installing a staged replica log."""
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        live = root / "live"
        live.mkdir()
        with patch.dict(os.environ, LD_PRELOAD=str(stub)), \
                server(binary, folder=live, extra=AOF + ["--appendfsync", "always"]) as (c, _):
            write(c, "always")
            start = len(events(root))
            with socket.socket() as listener:
                listener.bind(("127.0.0.1", 0))
                listener.listen()
                listener.settimeout(5)
                assert c(f"REPLICAOF 127.0.0.1 {listener.getsockname()[1]}") == b"+OK"
                with listener.accept()[0] as peer, peer.makefile("rb") as stream:
                    peer.settimeout(5)
                    while read(stream)[0].lower() != b"psync":
                        peer.sendall(b"+OK\r\n")
                    prefix, last = transfer(False)
                    peer.sendall(prefix)
                    until(lambda: c("GET a").startswith(b"-LOADING"))
                    peer.sendall(last)
                    while True:
                        ack = read(stream)
                        if ack:
                            break
                    assert ack == [b"REPLCONF", b"ACK", b"7", b"FACK", b"7"]
                    end = len(events(root))
                    os.kill(c.pid, signal.SIGKILL)
        seen = set()
        for i, kind, parent, data in projections(root):
            if i < start or i > end:
                continue
            assert parent
            current = replay(binary, data)
            assert current in (EXPECTED, [b"1", b"2", NIL]), (i, kind, current)
            seen.add(tuple(current))
            if i == end and kind == "synced":
                assert current == [b"1", b"2", NIL]
        assert len(seen) == 2 and events(root)[end-1].startswith("D ")
        print("staged AOF replacement through FACK OK", flush=True)


def export_error(binary, stub):
    # A failed one-off export must not take down a memory-only primary.
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        live = root / "live"
        live.mkdir()
        with patch.dict(os.environ, LD_PRELOAD=str(stub)), server(binary, folder=live) as (c, _):
            write(c, "always")
            (root / "after").touch()
            assert c("BGREWRITEAOF").startswith(b"+")
            until(lambda: "E" in events(root))
            assert b"aof_last_bgrewrite_status:err" in c("INFO persistence")
            assert c("MGET a b c") == EXPECTED
            (root / "inject").unlink()
            assert c("BGREWRITEAOF").startswith(b"+")
            until(lambda: complete(c))
        with server(binary, folder=live, extra=AOF) as (c, _):
            assert c("MGET a b c") == EXPECTED
        print("memory-only export failure and retry OK", flush=True)


def error(binary, stub, when):
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        live = root / "live"
        live.mkdir()
        with patch.dict(os.environ, LD_PRELOAD=str(stub)), \
                server(binary, folder=live, extra=AOF + ["--appendfsync", "always"]) as (c, _):
            write(c, "always")
            old = (live / "appendonlydir" / MANIFEST).read_bytes()
            (root / when).touch()
            try:
                reply = c("BGREWRITEAOF")
            except (EOFError, ConnectionResetError):
                reply = None
            assert "E" in events(root)
            if when == "after":
                assert reply is None
            else:
                assert reply.startswith(b"-")
                assert (live / "appendonlydir" / MANIFEST).read_bytes() == old
                assert c("GET a") == b"one"
                os.kill(c.pid, signal.SIGKILL)
        # Both the visible and previous manifests must still be usable.
        folder = live / "appendonlydir"
        data = {p.name: p.read_bytes() for p in folder.iterdir() if p.is_file()}
        assert replay(binary, data) == EXPECTED
        data[MANIFEST] = old
        assert replay(binary, data) == EXPECTED
        print("directory failure", when, "OK", flush=True)


def group_commit(binary, stub, fail):
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        live = root / "live"
        live.mkdir()
        captured, parked = root / "captured", root / "parked"
        with patch.dict(os.environ, LD_PRELOAD=str(stub)), server(
                binary, folder=live, extra=AOF + ["--appendfsync", "always"]) as (a, b):
            assert b("PING") == b"+PONG"
            start = len(events(root))
            (root / ("fail-data" if fail else "pause")).touch()
            (root / "snapshot").touch()
            try:
                a.socket.sendall(frame(b"SET", b"a", b"one"))
                until(captured.exists)
                b.socket.sendall(frame(b"SET", b"b", b"two") + frame(b"GET", b"a"))
                captured.unlink()
                if fail:
                    for client in (a, b):
                        try:
                            assert client.socket.recv(1) == b""
                        except ConnectionResetError:
                            pass
                    assert events(root)[start:] == ["X"]
                    print("group sync failure withheld both replies OK", flush=True)
                    return
                until(parked.exists)
                assert not select.select([a.socket, b.socket], [], [], .03)[0]
                assert len(events(root)) == start + 1
                image = list(projections(root))[-1][-1]
            finally:
                captured.unlink(missing_ok=True)
                parked.unlink(missing_ok=True)
            exchange(a, b"", b"+OK\r\n")
            exchange(b, b"", b"+OK\r\n" + bulk(b"one"))
            assert len(events(root)) == start + 1
        assert replay(binary, image) == [b"one", b"two", NIL]
        print("two readiness snapshots, one sync, ordered replies and replay OK", flush=True)


def mixed_commit(binary, stub, fail, two):
    """Pause before the syscall. Only an independent GET may finish early."""
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        live = root / "live"
        live.mkdir()
        captured, parked = root / "captured", root / "before-sync"
        key = b"k\0\r\n"
        other = key + b"x"
        with patch.dict(os.environ, LD_PRELOAD=str(stub)), server(
                binary, folder=live, extra=AOF + ["--appendfsync", "always"]) as (writer, reader):
            same, mixed = conn(writer.port), conn(writer.port)
            seed = frame(b"SET", key, b"old") + frame(b"SET", other, b"safe")
            exchange(writer, seed, b"+OK\r\n" * 2)
            for c in (reader, same, mixed):
                assert c("PING") == b"+PONG"
            (root / "hold-sync").touch()
            (root / "snapshot").touch()
            try:
                writer.socket.sendall(frame(b"SET", key, b"new"))
                until(captured.exists)
                reader.socket.sendall(frame(b"GET", other))
                same.socket.sendall(frame(b"GET", key))
                tail = frame(b"SET", b"mixed", b"1") if two else frame(b"GET", key)
                mixed.socket.sendall(frame(b"GET", other) + tail)
                captured.unlink()
                until(parked.exists)
                held = [writer, same, mixed]
                if two:
                    assert select.select([reader.socket], [], [], 1)[0]
                    exchange(reader, b"", bulk(b"safe"))
                else:
                    held.append(reader)
                assert not select.select([c.socket for c in held], [], [], .03)[0]
                if fail:
                    (root / "fail-data").touch()
            finally:
                captured.unlink(missing_ok=True)
                parked.unlink(missing_ok=True)
            if fail:
                for c in held:
                    try:
                        assert c.socket.recv(1) == b""
                    except ConnectionResetError:
                        pass
                assert events(root)[-1] == "X"
            else:
                exchange(writer, b"", b"+OK\r\n")
                exchange(same, b"", bulk(b"new"))
                exchange(mixed, b"", bulk(b"safe") + (b"+OK\r\n" if two else bulk(b"new")))
                if not two:
                    exchange(reader, b"", bulk(b"safe"))
                assert writer("WAITAOF 1 0 5000") == [b":1", b":0"]
        print("mixed sync failure", fail, "second writer", two, "OK", flush=True)


def everysec_offsets(binary):
    """Count binary SETs once, including across policy changes and DB framing."""
    with server(binary, extra=AOF + ["--appendfsync", "everysec"]) as (c, _):
        key = b"k\0" * 64
        value = frame(b"SELECT", b"9") + b"\0\r\n" * 64
        assert c("SET anchor 1") == b"+OK"
        for i, policy in enumerate(("everysec", "always", "everysec")):
            assert c("CONFIG SET appendfsync " + policy) == b"+OK"
            batch = frame(b"SET", key, value) + frame(b"SET", b"", b"")
            batch += frame(b"SET", key, b"bad", b"NX") + frame(b"DEL", b"anchor")
            batch += frame(b"SELECT", str(i + 1).encode()) + frame(b"SET", b"anchor", b"1")
            exchange(c, batch, b"+OK\r\n+OK\r\n$-1\r\n:1\r\n+OK\r\n+OK\r\n")
            assert c("ROLE")[1] == b":" + str(1 + 4 * (i + 1)).encode()
            assert c("WAITAOF 1 0 5000") == [b":1", b":0"]
        assert c("SELECT 0") == b"+OK"
        exchange(c, frame(b"GET", key), bulk(value))
        print("mixed everysec offsets and policy changes OK", flush=True)


def always_pipeline(binary, stub, fail):
    """Hold the sync result and check both reply release and the actual log."""
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        live = root / "live"
        live.mkdir()
        parked = root / "parked"
        keys = [b"k\0%04d" % i for i in range(1536)]
        values = [b"\r\n*2\r\n$3\r\nGET\r\n" + k for k in keys]
        seed = b"".join(frame(b"SET", k, b"x" * len(v)) for k, v in zip(keys, values))
        writes = [frame(b"SET", k, v) for k, v in zip(keys, values)]
        writes += [frame(b"SET", keys[0], v) for v in values[-12:]]
        values[0] = values[-1]
        batch = b"".join(writes)
        with patch.dict(os.environ, LD_PRELOAD=str(stub)), server(
                binary, folder=live, extra=AOF + ["--appendfsync", "always"]) as (c, _):
            assert c("SELECT 2") == b"+OK"
            exchange(c, seed, b"+OK\r\n" * len(keys))
            if fail:
                (root / "fail-data").touch()
                c.socket.sendall(batch[:4096])
                try:
                    assert c.socket.recv(1) == b""
                except ConnectionResetError:
                    pass
                assert "X" in events(root)
                print("always failed sync withheld replies OK", flush=True)
                return
            (root / "pause").touch()
            try:
                # The last command is intentionally incomplete.
                c.socket.sendall(batch[:-1])
                until(parked.exists)
                assert not select.select([c.socket], [], [], .04)[0]
            finally:
                parked.unlink(missing_ok=True)
            exchange(c, b"", b"+OK\r\n" * (len(writes) - 1))
            assert not select.select([c.socket], [], [], .02)[0]
            tail = frame(b"GET", keys[0]) + frame(b"SET", keys[0], b"no", b"NX")
            tail += frame(b"set", b"lower", b"case") + frame(b"SET", b"after", b"ok")
            exchange(c, batch[-1:] + tail, b"+OK\r\n" + bulk(values[0]) + b"$-1\r\n+OK\r\n+OK\r\n")
            # SELECT and a rejected NX do not advance the command offset.
            assert c("ROLE")[1] == b":" + str(len(keys) + len(writes) + 2).encode()
            state = list(projections(root))[-1][-1]
            expected = seed + batch + frame(b"SET", b"lower", b"case") + frame(b"SET", b"after", b"ok")
            assert any(data.endswith(expected) for data in state.values())
        for reader in {binary, os.getenv("REDIS_SERVER", binary)}:
            with tempfile.TemporaryDirectory() as dest:
                folder = Path(dest) / "appendonlydir"
                folder.mkdir()
                for name, data in state.items():
                    (folder / name).write_bytes(data)
                with server(reader, folder=dest, extra=AOF) as (c, _):
                    assert c("DBSIZE") == b":0"
                    assert c("SELECT 2") == b"+OK"
                    assert c("DBSIZE") == b":1538"
                    assert c("MGET lower after") == [b"case", b"ok"]
                    exchange(c, b"".join(frame(b"GET", k) for k in keys),
                             b"".join(bulk(v) for v in values))
        print("always pipeline sync, exact log and replay OK", flush=True)


def overlap(binary, stub, fail):
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        live = root / "live"
        live.mkdir()
        parked = root / "parked"
        with patch.dict(os.environ, LD_PRELOAD=str(stub)), server(
                binary, folder=live, extra=AOF + ["--appendfsync", "everysec"]) as (a, b):
            (root / "pause").touch()
            try:
                assert a("SET a one") == b"+OK"
                a.socket.sendall(frame(b"WAITAOF", b"1", b"0", b"5000"))
                until(parked.exists)
                assert b"aof_pending_bio_fsync:1" in b("INFO persistence")
                assert b("GET a") == b"one"
                assert b("SET b two") == b"+OK"
                assert b("WAITAOF 1 0 30") == [b":0", b":0"]
                first = list(projections(root))[-1][-1]
                if fail:
                    (root / "fail-data").touch()
            finally:
                parked.unlink(missing_ok=True)
            with a.socket.makefile("rb") as replies:
                assert read(replies) == [b":1", b":0"]
            if fail:
                assert b("WAITAOF 1 0 1000") == [b":0", b":0"]
                assert "X" in events(root)
                assert b"aof_last_write_status:err" in b("INFO persistence")
                assert b("SET c refused").startswith(b"-MISCONF")
            else:
                assert b("WAITAOF 1 0 5000") == [b":1", b":0"]
                last = list(projections(root))[-1][-1]
        assert replay(binary, first) == [b"one", NIL, NIL]
        if not fail:
            assert replay(binary, last) == [b"one", b"two", NIL]
        print("overlapping sync, second sync failure", fail, "OK", flush=True)


if __name__ == "__main__":
    with tempfile.TemporaryDirectory() as tmp:
        so = Path(tmp) / "trace.so"
        subprocess.run([os.getenv("CC", "cc"), "-shared", "-fPIC", "-Wall", "-Werror",
                        Path(__file__).with_suffix(".c"), "-o", so], check=True)
        candidate = os.environ["BCACHE"]
        for name in ("BASE", "REDIS_SERVER", "BCACHE"):
            if name in os.environ:
                for policy in ("always", "everysec", "no"):
                    cuts(os.environ[name], policy, so, name == "BCACHE")
        for fail in (False, True):
            group_commit(candidate, so, fail)
            for two in (True, False):
                mixed_commit(candidate, so, fail, two)
            always_pipeline(candidate, so, fail)
            overlap(candidate, so, fail)
        everysec_offsets(candidate)
        replacement(candidate, so)
        export_error(candidate, so)
        for phase in ("inject", "after"):
            error(candidate, so, phase)
