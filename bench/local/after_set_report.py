import math, json, sys, statistics as st

d = {}
for line in open(sys.argv[1]):
    gap, r, name, spin, h, w, t, c, s, l = json.loads(line)
    a = d.setdefault((gap, name, spin), [[], [], [], [], [], [], [], []])
    sets, gets = l[::2], l[1::2]
    for dest, x in zip(
        a,
        [
            sets,
            gets,
            [x + y for x, y in zip(sets, gets)],
            [h],
            [w],
            [c / len(sets)],
            [s / len(sets)],
            [sorted(sets)[math.ceil(len(sets) * 0.99) - 1]],
        ],
    ):
        dest.extend(x)
print(
    "gap build wait n hits wakes SET50 SET99 GET50 GET99 pair50 pair99 clientCPU serverCPU medianBlockSET99 (us)"
)
for key, (x, y, z, h, w, c, s, b) in sorted(d.items()):

    def lat(a):
        return [st.median(a), sorted(a)[math.ceil(len(a) * 0.99) - 1]]

    print(
        *key,
        len(x),
        sum(h),
        sum(w),
        *[
            round(k / 1000, 3)
            for k in lat(x)
            + lat(y)
            + lat(z)
            + [st.median(c), st.median(s), st.median(b)]
        ],
    )
