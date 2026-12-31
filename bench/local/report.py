import math, statistics as st, json, sys

d = {}
for line in open(sys.argv[1]):
    g, s, m, r, h, w, c, t, l = json.loads(line)
    hits, wakes, cpu, lat, rate = d.setdefault((g, s, m), ([], [], [], [], []))
    hits.append(h)
    wakes.append(w)
    cpu.append(c)
    lat.extend(l)
    rate.append(len(l) * 1000 / t)
print("gap_us shape direct samples hits wakes cpu_pct p50_us p99_us Mops")
for k, (h, w, c, l, r) in d.items():
    print(
        *k,
        len(l),
        sum(h),
        sum(w),
        round(st.median(c), 4),
        *[
            round(x / 1000, 3)
            for x in (
                [st.median(l), sorted(l)[math.ceil(0.99 * len(l)) - 1]] if l else [0, 0]
            )
        ],
        round(st.median(r), 3),
    )
