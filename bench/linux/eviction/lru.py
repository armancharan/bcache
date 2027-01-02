"""Request the same objects and refill every miss under allkeys-lru."""
from pathlib import Path
from random import Random
from tempfile import TemporaryDirectory
import snapshot as s
from lru_report import JOBS

COUNT = 262144
WIDTH = 128
HOT = COUNT // 8
KEYS = [f"session:{i:08d}:00000000".encode() for i in range(COUNT)]
VALUES = [s.shake_256(key).digest(128) for key in KEYS]


def stats(client):
    pid = int(client.info("server")["process_id"])
    rss, = [int(line.split()[1]) for line in Path(f"/proc/{pid}/smaps_rollup").read_text().splitlines()
            if line.startswith("Rss:")]
    info = client.info("memory")
    return client.dbsize(), client.info("stats")["evicted_keys"], info["used_memory"], rss


def trial(binary, mib, seed):
    with TemporaryDirectory() as tmp, s.running(binary, Path(tmp)) as c:
        name = Path(binary).name
        print("start", name, mib, seed, flush=True)
        assert c.config_set("maxmemory-policy", "allkeys-lru")
        assert c.config_set("maxmemory", mib * 2**20)
        assert int(c.config_get("maxmemory")["maxmemory"]) == mib * 2**20
        assert c.config_get("maxmemory-policy")["maxmemory-policy"] == "allkeys-lru"
        def fill(ids):
            if ids:
                p = c.pipeline(transaction=False)
                for i in ids:
                    p.set(KEYS[i], VALUES[i])
                assert p.execute() == [True] * len(ids)
        order = list(range(COUNT))
        rng = Random(seed)
        rng.shuffle(order)
        for j in range(0, COUNT, WIDTH):
            fill(order[j:j+WIDTH])
        inserted = COUNT
        print("loaded", name, mib, seed, *stats(c), flush=True)
        for phase in range(4):
            missed = hot_missed = 0
            for _ in range(COUNT // WIDTH):
                ids = rng.sample(range(HOT), 102) + rng.sample(range(HOT, COUNT), 26)
                rng.shuffle(ids)
                p = c.pipeline(transaction=False)
                for i in ids:
                    p.get(KEYS[i])
                replies = p.execute()
                assert len(replies) == WIDTH
                absent = []
                for i, value in zip(ids, replies):
                    if value is None:
                        absent.append(i)
                        hot_missed += i < HOT
                    else:
                        assert value == VALUES[i]
                fill(absent)
                missed += len(absent)
            inserted += missed
            state = stats(c)
            print("lru", name, mib, seed, phase, missed, hot_missed, *state, flush=True)
            assert state[0] + state[1] == inserted, (state, inserted)


if __name__ == "__main__":
    import argparse
    parser = argparse.ArgumentParser()
    parser.add_argument("job", choices=JOBS)
    seeds, budgets, subset = JOBS[parser.parse_args().job]
    for seed in seeds:
        for mib in Random(seed).sample(budgets, len(budgets))[subset]:
            for binary in ([s.REDIS, s.CANDIDATE] if seed % 2 else [s.CANDIDATE, s.REDIS]):
                trial(binary, mib, seed)
