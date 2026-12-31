"""Linux, private loopback. Compile probe.c with cc -O3 -o probe first."""

import array
import json
import os
import random
import socket
import statistics
import subprocess
import time
from bisect import bisect_right
from contextlib import ExitStack
from pathlib import Path

cpus = sorted(os.sched_getaffinity(0))
count = int(os.getenv("COUNT", "12000"))
host = "127.0.0.1"


def launch(stack, cpu, *args, env=None):
    p = subprocess.Popen(
        ["taskset", "-c", str(cpu), *args], stdout=subprocess.DEVNULL, env=env
    )
    stack.callback(p.wait)
    stack.callback(p.terminate)
    return p


def trial(binary, idle, load):
    with ExitStack() as stack:
        with socket.socket() as listener:
            listener.bind((host, 0))
            port = listener.getsockname()[1]
        p = launch(
            stack,
            cpus[0],
            binary,
            "--bind",
            host,
            "--port",
            str(port),
            "--save",
            "",
            "--appendonly",
            "no",
            env=dict(os.environ, BC_CLIENTS=str(idle + 2)) if load == "burst" else None,
        )

        def connect():
            return stack.enter_context(
                socket.create_connection((host, port), timeout=5)
            )

        for _ in range(100):
            try:
                setup = connect()
                break
            except ConnectionRefusedError:
                time.sleep(0.01)
        else:
            raise RuntimeError("startup failed")
        setup.sendall(b"SET k ready\r\n")
        assert setup.recv(5, socket.MSG_WAITALL) == b"+OK\r\n"
        for _ in range(idle):
            sock = connect()
            sock.sendall(b"PING\r\n")
            assert sock.recv(7, socket.MSG_WAITALL) == b"+PONG\r\n"
        if load not in ("quiet", "local", "burst"):
            launch(
                stack,
                cpus[{"server": 0, "client": 1, "other": 2}[load]],
                "sh",
                "-c",
                "while :; do :; done",
            )
        time.sleep(0.03)
        stat = Path(f"/proc/{p.pid}/schedstat")

        def counters():
            return list(map(int, stat.read_text().split()))

        def uses_epoll():
            return any(
                "eventpoll" in os.readlink(fd) for fd in (stat.parent / "fd").iterdir()
            )

        epoll = uses_epoll()
        before = counters()
        command = [
            "taskset",
            "-c",
            str(cpus[0 if load == "local" else 1]),
            "./probe",
            str(port),
            str(count),
        ]
        starts = []
        if load == "burst":
            with subprocess.Popen(
                [*command, "signal"], stdout=subprocess.PIPE
            ) as child:
                try:
                    assert child.stdout.read(1) == b"R"
                    for _ in range(4):
                        starts.append(time.monotonic_ns())
                        with ExitStack() as wave:
                            waiters = [
                                wave.enter_context(
                                    socket.create_connection((host, port), timeout=3)
                                )
                                for _ in range(320)
                            ]
                            for c in waiters:
                                with c.makefile("rb") as f:
                                    assert f.readline().startswith(
                                        b"-ERR max number of clients"
                                    )
                        time.sleep(0.06)
                    finished = time.monotonic_ns()
                    data = child.communicate(timeout=60)[0]
                    assert child.returncode == 0
                finally:
                    if child.poll() is None:
                        child.kill()
        else:
            data = subprocess.check_output(command, timeout=60)
        cpu, delay, slices = [a - b for a, b in zip(counters(), before)]
        assert uses_epoll() == epoll, "backend changed during trial"
        values = array.array("Q", data)
        assert len(values) == 5 * count
        rows = sorted(zip(*[values[i::5] for i in range(5)]))
        phases = {}
        if starts:
            assert values[-1] > finished, "increase COUNT to cover every wave"
            windows = {"arrival": [], "between": [], "expiry": []}
            for row in rows:
                i = bisect_right(starts, row[4]) - 1
                if i < 0:
                    continue
                age = row[4] - starts[i]
                if age < 450_000_000:
                    key = (
                        "arrival"
                        if age < 50_000_000
                        else "between"
                        if age < 380_000_000
                        else "expiry"
                    )
                    windows[key].append(row)
            for name, window in windows.items():
                n = len(window)
                tip = window[(999 * n - 1) // 1000]
                phases[name] = [
                    n,
                    window[(99 * n - 1) // 100][0],
                    tip[0],
                    tip[2] if tip[2] <= tip[0] else None,
                ]
        invalid = sum(r[2] > r[0] for r in rows)
        tail = rows[-max(1, count // 1000) :]
        valid = all(r[2] <= r[0] for r in tail)
        return {
            **phases,
            "invalid_timestamps": invalid,
            "server": binary,
            "epoll": epoll,
            "idle": idle,
            "load": load,
            "count": count,
            "p50": rows[count // 2][0],
            "p99": rows[(count * 99 - 1) // 100][0],
            "p999": rows[(count * 999 - 1) // 1000][0],
            "cpu": cpu / (count + 500),
            "sched_wait": delay / (count + 500),
            "slices": slices,
            "tail_mean": statistics.mean(r[0] for r in tail),
            "tail_send": statistics.mean(r[1] for r in tail),
            "tail_pre": statistics.mean(r[2] for r in tail) if valid else None,
            "tail_post": statistics.mean(r[0] - r[2] for r in tail) if valid else None,
            "tail_cpu": statistics.mean(r[3] for r in tail),
        }


if __name__ == "__main__":
    if not __debug__:
        raise RuntimeError("requires assertions")
    rng = random.Random(132)
    for block in range(int(os.getenv("BLOCKS", "3"))):
        cases = [
            (s, int(i), l)
            for s in os.getenv("SERVERS", "./bcache redis-server").split()
            for i in os.getenv("IDLE", "0 128 1024").split()
            for l in os.getenv("LOAD", "quiet").split()
        ]
        rng.shuffle(cases)
        for case in cases:
            print(json.dumps(dict(block=block, **trial(*case))), flush=True)
