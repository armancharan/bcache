"""Exercise process death with an intact filesystem. Use only disposable servers."""
from contextlib import ExitStack, contextmanager
import os
from pathlib import Path
import random
import shutil
import signal
import socket
import subprocess
import tempfile
import time

import redis
from redis.backoff import NoBackoff
from redis.retry import Retry

if not __debug__:
    raise RuntimeError("assertions required")


def now():
    return time.time_ns() // 1_000_000


def until(deadline):
    while (left := deadline-now()) > 0:
        time.sleep(min(30, left/1000))


@contextmanager
def launch(binary, folder, mode):
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        port = sock.getsockname()[1]
    args = [str(Path(binary).resolve()), "--bind", "127.0.0.1", "--port", str(port),
            "--save", "", "--dir", folder]
    if mode != "rdb":
        args += ["--appendonly", "yes", "--appendfsync", mode,
                 "--auto-aof-rewrite-percentage", "0"]
    with tempfile.TemporaryFile() as log, subprocess.Popen(
            args, cwd=folder, stdout=log, stderr=log) as proc, redis.Redis(
            host="127.0.0.1", port=port, socket_timeout=8, retry=Retry(NoBackoff(), 0),
            max_connections=1) as r:
        try:
            stop = time.monotonic()+20
            while proc.poll() is None and time.monotonic() < stop:
                try:
                    if r.ping():
                        break
                except (redis.ConnectionError, redis.exceptions.BusyLoadingError):
                    time.sleep(.02)
            else:
                raise TimeoutError(binary, mode)
            assert r.info("server")["process_id"] == proc.pid
            r.conn_id = r.client_id()
            yield proc, r
        except BaseException:
            log.seek(0)
            print(log.read()[-800:], flush=True)
            raise
        finally:
            if proc.poll() is None:
                proc.kill()
            proc.wait(timeout=5)


def barrier(r, mode):
    assert r.client_id() == r.conn_id
    if mode == "rdb":
        assert r.save()
    elif mode == "everysec":
        # Fence writes from this same connection.
        assert r.execute_command("WAITAOF", 1, 0, 6000) == [1, 0]


def rewrite(r):
    assert r.bgrewriteaof()
    stop = time.monotonic()+20
    while time.monotonic() < stop:
        state = r.info("persistence")
        if not state["aof_rewrite_in_progress"] and not state["aof_rewrite_scheduled"]:
            assert state["aof_last_bgrewrite_status"] == "ok"
            return
        time.sleep(.01)
    raise TimeoutError("rewrite")


def seed(r, values, deadline):
    for off in range(0, len(values), 256):
        p = r.pipeline(transaction=False)
        for i in range(off, off+256):
            p.set(f"k:{i}", values[i], nx=True, pxat=deadline if i % 4 else None)
        assert p.execute() == [True]*256


def changes(r, gen, deadline, values):
    p = r.pipeline()
    p.incr("commits")
    p.hset("profile", mapping={b"rev": gen, b"blob": values[gen % len(values)]})
    p.set("receipt", gen)
    p.set("live", values[0], pxat=deadline)
    assert p.execute() == [gen, 2 if gen == 1 else 0, True, True]


def validate(r, gen, deadline, values, expired):
    assert r.get("receipt") == r.get("commits") == str(gen).encode()
    assert r.hgetall("profile") == {b"rev": str(gen).encode(),
                                    b"blob": values[gen % len(values)]}
    assert r.get("live") == values[0] and r.pexpiretime("live") == deadline
    for off in range(0, len(values), 256):
        indices = range(off, off+256)
        keys = [f"k:{i}" for i in indices]
        expected = [None if expired and i % 4 == 1 else values[i] for i in indices]
        assert r.mget(keys) == expected, (off, expired)
        p = r.pipeline(transaction=False)
        for key in keys:
            p.pexpiretime(key)
        assert p.execute() == [(-1, -2 if expired else deadline-7200000,
                                deadline, -1)[i % 4] for i in indices], (off, expired)


def cycle(seconds, index, modes):
    rng = random.Random(index+1977)
    values = [rng.randbytes(rng.choice((8, 128, 384, 1024))) for _ in range(4096)]
    with ExitStack() as dirs:
        runs = [(name, path, mode, dirs.enter_context(tempfile.TemporaryDirectory()))
                for mode in modes for name, path in (("bcache", os.environ["BIN"]),
                                                     ("redis", shutil.which("redis-server")))]
        with ExitStack() as instances:
            live = [(name, mode, *instances.enter_context(launch(path, folder, mode)))
                    for name, path, mode, folder in runs]
            edge = now()+seconds*1000
            future = edge+7200000
            for name, mode, proc, r in live:
                seed(r, values, edge)
                if mode != "rdb":
                    rewrite(r)
                for off in range(0, len(values), 256):
                    p = r.pipeline(transaction=False)
                    for i in range(off, off+256, 4):
                        p.pexpireat(f"k:{i+2}", future)
                        p.persist(f"k:{i+3}")
                    assert p.execute() == [True]*128
            gen = 0
            while True:
                gen += 1
                for name, mode, proc, r in live:
                    changes(r, gen, future, values)
                if now() >= edge-15000:
                    break
                until(min(now()+10000, edge-15000))
            for name, mode, proc, r in live:
                validate(r, gen, future, values, False)
                barrier(r, mode)
                if mode == "rdb":
                    assert r.set("post-snapshot", "discard")
                    assert r.get("post-snapshot") == b"discard"
                proc.kill()
                assert proc.wait(timeout=5) == -signal.SIGKILL
                assert now() < edge
                print("killed", index, name, mode, gen, now()-edge, flush=True)
        until(edge+50)
        for name, path, mode, folder in runs:
            with launch(path, folder, mode) as (_, r):
                validate(r, gen, future, values, True)
                assert not r.exists("post-snapshot")
                assert r.dbsize() == 3076
                assert r.incr("commits") == gen+1
                print("verified", index, name, mode, gen, now()-edge, flush=True)


if __name__ == "__main__":
    for index, duration in enumerate(os.getenv("DURATIONS", "30").split(",")):
        cycle(int(duration), index, ("always", "everysec", "rdb"))
