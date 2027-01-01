#!/usr/bin/env bash
# Run the committed revision on a trusted native Linux x86-64 machine.
set -euo pipefail
cd "$(git rev-parse --show-toplevel)"
[[ $(uname -sm) == 'Linux x86_64' ]] || { echo "requires Linux x86-64" >&2; exit 1; }
grep -qw cx16 /proc/cpuinfo || { echo "requires CMPXCHG16B" >&2; exit 1; }
CC_PATH=$(command -v "${CC:-clang}")
export CC_PATH
command -v blood >/dev/null
git rev-parse HEAD
uname -srmo
lscpu
"$CC_PATH" --version
work=$(mktemp -d)
trap 'rm -rf -- "$work"' EXIT
mkdir "$work/src"
git archive HEAD | tar xf - -C "$work/src"
cd "$work/src"
git apply bench/linux/local-arm64.patch
cat > "$work/cc" <<'WRAP'
#!/bin/sh
exec "$CC_PATH" -mcx16 "$@"
WRAP
chmod +x "$work/cc"
export BLOOD_CC="$work/cc" BIN=./cells
blood check .
blood --frozen build --release bcache.main -o "$BIN"
# Reject unexpected out-of-line 16-byte operations in the server.
nm "$BIN" > "$work/symbols"
if grep -q ' U __atomic_.*_16' "$work/symbols"; then
    echo "unexpected out-of-line server atomics" >&2
    exit 1
fi
cc=("$CC_PATH" -O3 -Wall -mcx16 -I.)
# Compare one change at a time against the dispatched read control.
variant=${VARIANT:-guess}
[[ $variant == guess || $variant == inline ]] || exit 2
for mode in dispatch "$variant"; do
    flags=()
    if [[ $mode != inline ]]; then flags=(-DBC_DISPATCH_LOAD -latomic); fi
    if [[ $mode == guess ]]; then flags+=(-DBC_SET_GUESS); fi
    "${cc[@]}" -pthread bench/linux/check_cells.c "${flags[@]}" -o "$work/check"
    "$work/check"
    "${cc[@]}" -shared -fPIC bench/local/client.c "${flags[@]}" -o "$work/$mode.so"
    cp "$work/$mode.so" bench/local/client.dylib
    echo "Checking $mode"
    for test in handles binary pipeline oversize values idle; do
        python3 "bench/local/check_$test.py"
    done
done
# Alternate order within matched pairs. Each process loads a fresh client.
for ((i=0; i<${PAIRS:-6}; ++i)); do
    order=(dispatch "$variant")
    if (( i % 2 )); then order=("$variant" dispatch); fi
    for mode in "${order[@]}"; do
        cp "$work/$mode.so" bench/local/client.dylib
        SEED=$((844+i)) BLOCKS=2 WORK="get set pair" COUNT=65536 \
            python3 bench/local/handles.py >> "$work/$mode.jsonl"
    done
done
for mode in dispatch "$variant"; do
    echo "Timing $mode"
    python3 bench/local/handles.py report < "$work/$mode.jsonl"
    cat "$work/$mode.jsonl"
done
if [[ ${COMPARE_REDIS:-0} == 1 ]]; then bash bench/linux/compare.sh; fi
