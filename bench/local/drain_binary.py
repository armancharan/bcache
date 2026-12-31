"""Time single competing TCP requests and the eventual full barrier, in order."""

from binary import *


def blocking(peer):
    peer.socket.setblocking(True)
    for direction in (socket.SO_SNDTIMEO, socket.SO_RCVTIMEO):
        peer.socket.setsockopt(socket.SOL_SOCKET, direction, struct.pack("ll", 2, 0))


def measure(mode, names, data):
    with mapped("writer") as (a, b):
        lib.enable(3)
        ids = bind(names)
        blocking(b)
        # Prepopulate the ordinary keyspace and warm this connection.
        seed = data if mode == "clean" else [bytes(len(v)) for v in data]
        exchange(
            b,
            b"".join(frame(b"SET", k, v) for k, v in zip(names, seed)),
            ok * len(names),
        )
        for _ in range(10):
            exchange(b, frame(b"GET", names[-1]), bulk(seed[-1]))
        values = data.copy()
        first = frame(b"GET", names[-1]), bulk(values[-1])
        if mode == "miss":
            first = frame(b"GET", b"unregistered"), b"$-1\r\n"
        elif mode == "set":
            values[-1] = b"new\x00value"
            first = frame(b"SET", names[-1], values[-1]), b"+OK\r\n"
        # Send one request per connection before collecting any replies.
        group = [(b, *first)]
        if mode == "eight":
            assert len(names) >= 8
            for i in range(2, 9):
                peer = conn(b.port)
                blocking(peer)
                cmd = frame(b"GET", names[-i])
                exchange(peer, cmd, bulk(seed[-i]))
                group.append((peer, cmd, bulk(values[-i])))
        probes = [
            (frame(b"GET", names[0]), bulk(values[0])),
            (frame(b"DBSIZE"), b":%d\r\n" % len(ids)),
        ]
        with burst(a, 1, 64):
            ready(ids[-1])
            for h, v in zip(ids, [] if mode == "clean" else data):
                assert lib.registered_set_bytes(h, v, len(v))
            times = [time.perf_counter_ns()]
            if mode == "eight":
                for peer, cmd, _ in group:
                    peer.socket.sendall(cmd)
                for peer, _, want in group:
                    assert peer.socket.recv(len(want), socket.MSG_WAITALL) == want
            else:
                exchange(b, *first)
            times.append(time.perf_counter_ns())
            for cmd, expected in probes:
                exchange(b, cmd, expected)
                times.append(time.perf_counter_ns())
        b.socket.sendall(b"".join(frame(b"GET", k) for k in names))
        with b.socket.makefile("rb") as f:
            for v in values:
                want = bulk(v)
                assert f.read(len(want)) == want
        return [(y - x) / 1000 for x, y in zip(times, times[1:])] + [
            (times[-1] - times[0]) / 1000
        ]


def main():
    if sys.flags.optimize:
        raise RuntimeError("requires assertions")
    if sys.argv[1:] == ["report"]:
        rows = defaultdict(list)
        for line in sys.stdin:
            size, mode, build, _, *times = line.split()
            rows[size, mode, build].append(list(map(float, times)))
        print(
            "bytes first build blocks first_us second_GET_us DBSIZE_us total_us first_p95_us"
        )
        for key_, blocks in sorted(rows.items()):
            first = sorted(b[0] for b in blocks)
            print(
                *key_,
                len(blocks),
                *(round(st.median(x), 2) for x in zip(*blocks)),
                round(first[math.ceil(0.95 * len(first)) - 1], 2),
            )
        return
    os.environ["SPIN"] = "0"
    rng = random.Random(8743)
    builds = {"base": os.environ["PRIOR"], "new": os.getenv("BIN", "bcache")}
    if os.getenv("MID"):
        builds["mid"] = os.environ["MID"]
    cases = [
        (size, mode)
        for size in os.getenv("SIZES", "512").split()
        for mode in os.getenv("MODES", "get miss set clean eight").split()
    ]
    for r in range(int(os.getenv("BLOCKS", 30))):
        for size, mode in rng.sample(cases, len(cases)):
            data = dataset(size, rng)
            names = [key(i) for i in range(len(data))]
            for build in rng.sample(list(builds), len(builds)):
                os.environ["BIN"] = builds[build]
                print(size, mode, build, r, *measure(mode, names, data), flush=True)


if __name__ == "__main__":
    main()
