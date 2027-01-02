#!/bin/sh
# Run on a disposable Linux runner as an unprivileged user.
set -eu
test "$(id -u)" -ne 0
: "${BIN:?}" "${PYTHONPATH:?}"
command -v redis-server
mkdir evidence
sha256sum "$BIN" > evidence/binary
for us in 250 0; do
    sudo unshare --net sh -eu -c '
        ip link set dev lo up
        if [ "$1" -gt 0 ]; then
            tc qdisc add dev lo root netem delay "${1}us" limit 8192
        fi
        tc -j qdisc show dev lo
        tc qdisc show dev lo
        setpriv --reuid="$2" --regid="$3" --clear-groups --no-new-privs \
            env PATH="$4" PYTHONPATH="$5" BIN="$6" SEED=2900 BLOCKS=7 SIZES=1048576 \
            python3 bench/linux/sessions.py
        tc -s qdisc show dev lo
    ' sh "$us" "$(id -u)" "$(id -g)" "$PATH" "$PYTHONPATH" "$BIN" >"evidence/delay-$us"
    cat "evidence/delay-$us"
    if [ "$us" -gt 0 ]; then
        test "$(grep -Ec 'netem .*delay (249|250)([.]0+)?us' "evidence/delay-$us")" -eq 2
        grep -Eq 'Sent [1-9][0-9]+ bytes .*dropped 0,' "evidence/delay-$us"
    fi
done
sha256sum -c evidence/binary
