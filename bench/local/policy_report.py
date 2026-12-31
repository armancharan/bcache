import json, sys, statistics as st

rows = list(map(json.loads, open(sys.argv[1])))
print("workload mode median_Mops runs_Mops")
for name in sorted(set(r[1] for r in rows)) + ["all"]:
    for mode in ["off", "on", "auto"]:
        rates = []
        for rep in range(6):
            group = [
                r
                for r in rows
                if r[0] == rep and r[3] == mode and name in [r[1], "all"]
            ]
            assert group
            rates.append(sum(r[5] for r in group) * 1000 / sum(r[7] for r in group))
        print(name, mode, round(st.median(rates), 3), [round(x, 2) for x in rates])
