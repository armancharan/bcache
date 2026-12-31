"""Run the seven README commands with fresh loopback servers."""

import csv, os, socket, subprocess as sp, sys, tempfile, time
from pathlib import Path

commands = "set,get,incr,lpush,sadd,hset,zadd"


def measure(name, depth, requests):
    binary = "redis-server" if name == "redis" else str(Path(name).resolve())
    with tempfile.TemporaryDirectory() as tmp, socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        port = str(sock.getsockname()[1])
        sock.close()
        p = sp.Popen(
            [binary, "--port", port, "--bind", "127.0.0.1", "--save", ""],
            cwd=tmp,
            env=dict(os.environ, BC_RING="3"),
            stdout=sp.DEVNULL,
        )
        try:
            for _ in range(200):
                try:
                    with socket.create_connection(
                        ("127.0.0.1", int(port)), timeout=2
                    ) as c:
                        c.sendall(b"PING\r\n")
                        assert c.recv(7, socket.MSG_WAITALL) == b"+PONG\r\n"
                    break
                except ConnectionRefusedError:
                    time.sleep(0.01)
            else:
                raise RuntimeError("startup")
            out = sp.check_output(
                [
                    "redis-benchmark",
                    "-p",
                    port,
                    "-c",
                    "50",
                    "-d",
                    "3",
                    "--csv",
                    "-t",
                    commands,
                    "-n",
                    str(requests),
                    "-P",
                    str(depth),
                ],
                text=True,
                timeout=150,
                stderr=sp.STDOUT,
            )
            rows = list(csv.reader(out.splitlines()))
            if len(rows) != 8 or [r[0].lower() for r in rows[1:]] != commands.split(
                ","
            ):
                raise RuntimeError(out[:600])
            return [
                (r[0], float(r[1]), float(r[rows[0].index("p99_latency_ms")]))
                for r in rows[1:]
            ]
        finally:
            if p.poll() is None:
                p.terminate()
            if p.wait(timeout=4) not in (0, -15):
                raise RuntimeError(p.returncode)


if __name__ == "__main__":
    if not __debug__:
        raise RuntimeError("enable assertions")
    servers = sys.argv[1:]
    writer = csv.writer(sys.stdout, lineterminator="\n")
    writer.writerow(["block", "server", "depth", "command", "requests_per_s", "p99_ms"])
    for block in range(5):
        order = servers[block % len(servers) :] + servers[: block % len(servers)]
        for name in order:
            for depth, n in [(1, 100000), (16, 1000000)]:
                for row in measure(name, depth, n):
                    writer.writerow([block, name, depth, *row])
                sys.stdout.flush()
