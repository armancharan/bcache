#!/usr/bin/env bash
# Run from x86.sh inside its isolated build directory.
set -euo pipefail
redis-server --version | grep 'v=8.12.2 '
"$CC_PATH" -O3 -Wall -Werror -shared -fPIC bench/linux/point.c -o point.so
PYTHONPATH=bench/local timeout 240 python3 bench/linux/point.py
"$CC_PATH" -O3 -Wall -Werror -pthread bench/linux/clients.c -o clients
ln -s "$BIN" bcache
for n in 64 256; do
    CLIENTS=$n BLOCKS=5 ROUNDS=$((65536/n)) MODES="0 redis" \
        python3 bench/linux/run.py > mixed.jsonl
    python3 bench/linux/run.py --summary < mixed.jsonl
done
if [[ ${PLACEMENT_TRIAL:-0} == 1 ]]; then
    for placement in default same separate; do
        echo "Control $placement"
        PLACEMENT=$placement BLOCKS=5 POINT_COUNT=16384 PYTHONPATH=bench/local \
            timeout 180 python3 bench/linux/point.py
    done
fi
