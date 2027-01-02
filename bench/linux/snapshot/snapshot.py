"""Offline Redis snapshot rehearsal. Fresh loopback processes and scratch copies only."""
from contextlib import contextmanager
from hashlib import sha256, shake_256
import os
from pathlib import Path
import shutil
import socket
import subprocess
from tempfile import TemporaryDirectory
from time import monotonic, time_ns, sleep

import redis
from redis.backoff import NoBackoff
from redis.retry import Retry

if not __debug__:
    raise RuntimeError("assertions required")

COUNT = 1048576
BATCH = 1024
REDIS = shutil.which("redis-server")
CANDIDATE = str(Path(os.environ["BIN"]).resolve())


def digest(path):
    with open(path, "rb") as f:
        return sha256(f.read()).hexdigest()


@contextmanager
def running(binary, folder):
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        port = s.getsockname()[1]
    client = redis.Redis(host="127.0.0.1", port=port, socket_timeout=60,
                         retry=Retry(NoBackoff(), 0))
    with open(folder / "server.log", "ab") as log:
        start = monotonic()
        proc = subprocess.Popen([binary, "--bind", "127.0.0.1", "--port", str(port),
                                 "--save", "", "--dbfilename", "dump.rdb"],
                                cwd=folder, stdout=log, stderr=log)
        try:
            while True:
                if proc.poll() is not None or monotonic() - start > 60:
                    raise RuntimeError("startup failed")
                try:
                    if client.ping():
                        break
                except (redis.BusyLoadingError, redis.ConnectionError):
                    sleep(.005)
            elapsed = monotonic() - start
            status = Path(f"/proc/{proc.pid}/status").read_text().splitlines()
            peak, = [int(row.split()[1]) for row in status if row.startswith("VmHWM:")]
            rss = Path(f"/proc/{proc.pid}/smaps_rollup").read_text().splitlines()
            kb, = [int(row.split()[1]) for row in rss if row.startswith("Rss:")]
            print("ready", Path(binary).name, round(elapsed * 1000, 2), kb, peak, flush=True)
            yield client
        except BaseException:
            print((folder / "server.log").read_bytes()[-500:], flush=True)
            raise
        finally:
            client.close()
            if proc.poll() is None:
                proc.terminate()
            try:
                proc.wait(15)
            except subprocess.TimeoutExpired:
                proc.kill()
                proc.wait()
                raise


def record(i, changed, deadline):
    rotated = changed and i % 8 == 0
    key = f"session:{i:08d}:{int(rotated):08d}".encode()
    value = shake_256(key).digest(128)
    return key, value, deadline + i + int(rotated) * 60000


def write(client, changed, deadline):
    for start in range(0, COUNT, BATCH):
        with client.pipeline(transaction=False) as p:
            for i in range(start, start + BATCH, 8 if changed else 1):
                if changed:
                    p.delete(record(i, False, deadline)[0])
                k, v, t = record(i, changed, deadline)
                p.set(k, v, nx=True, pxat=t)
            expected = [1, True] * (BATCH // 8) if changed else [True] * BATCH
            assert p.execute() == expected
    assert client.dbsize() == COUNT


def verify(client, changed, deadline):
    assert client.dbsize() == COUNT
    for start in range(0, COUNT, BATCH):
        expected = []
        with client.pipeline(transaction=False) as p:
            for i in range(start, start + BATCH):
                k, v, t = record(i, changed, deadline)
                p.get(k).pexpiretime(k)
                expected.extend((v, t))
                if changed and i % 8 == 0:
                    p.get(record(i, False, deadline)[0])
                    expected.append(None)
            assert p.execute() == expected, start
    assert client.dbsize() == COUNT
    print("verified", COUNT, "rotated", COUNT // 8 if changed else 0, flush=True)


def trial():
    deadline = time_ns() // 1000000 + 7200000
    print("inputs", COUNT, deadline, digest(CANDIDATE), digest(REDIS), flush=True)
    with TemporaryDirectory() as tmp:
        root = Path(tmp)
        initial = root / "dump.rdb"
        with running(REDIS, root) as client:
            write(client, False, deadline)
            assert client.save()
        original = digest(initial)
        print("source", original, initial.stat().st_size, flush=True)
        for binary in (REDIS, CANDIDATE, CANDIDATE, REDIS):
            with TemporaryDirectory(dir=root) as copy:
                folder = Path(copy)
                path = folder / "dump.rdb"
                shutil.copyfile(initial, path)
                assert digest(path) == original
                with running(binary, folder) as client:
                    verify(client, False, deadline)
                    write(client, True, deadline)
                    assert client.save()
                saved = digest(path)
                assert saved != original
                print("saved", saved, path.stat().st_size, flush=True)
                with running(REDIS, folder) as client:
                    verify(client, True, deadline)
                assert digest(initial) == original
        print("round trips complete", flush=True)


if __name__ == "__main__":
    trial()
