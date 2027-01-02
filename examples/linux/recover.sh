#!/bin/sh
# Exercise a fresh, isolated data volume. No host ports or existing data.
set -eu
image=${1:-bcache:trial}
volume=$(docker volume create)
cid=
cleanup() {
    if [ -n "$cid" ]; then docker rm -f "$cid" >/dev/null; fi
    docker volume rm "$volume" >/dev/null
}
trap cleanup EXIT
trap 'exit 1' HUP INT TERM

cli() {
    docker exec "$cid" redis-cli -e --raw -p 16380 "$@"
}
expect() {
    expected=$1
    shift
    got=$(cli "$@")
    if [ "$got" != "$expected" ]; then
        echo "$1 expected <$expected>, got <$got>" >&2
        exit 1
    fi
}
launch() {
    cid=$(docker run -d --network none --read-only --cap-drop ALL \
        --security-opt no-new-privileges --mount "type=volume,src=$volume,dst=/data" \
        "$image" --bind 127.0.0.1 --port 16380 --dir /data --save "" \
        --appendonly yes --appendfsync always)
    tries=0
    until [ "$(cli PING 2>/dev/null)" = PONG ]; do
        tries=$((tries+1))
        if [ "$tries" -ge 50 ]; then docker logs "$cid" >&2; exit 1; fi
        sleep .1
    done
    [ "$(docker exec "$cid" id -u)" = 10001 ]
}
launch
expect OK SET session:live first EX 3600
expect first SET session:live second XX GET EX 3600
deadline=$(cli PEXPIRETIME session:live)
[ "$deadline" -gt 0 ]
expect OK SET session:short gone PX 1500
expect 1 EXISTS session:short
expect OK SET session:revoked secret
expect 1 DEL session:revoked
docker stop -t 20 "$cid" >/dev/null
[ "$(docker inspect -f '{{.State.ExitCode}}' "$cid")" = 0 ]
docker rm "$cid" >/dev/null
cid=
sleep 2
launch
expect second GET session:live
expect "$deadline" PEXPIRETIME session:live
expect 0 EXISTS session:short session:revoked
expect 1 DBSIZE
echo "Graceful replacement preserved the update and deadline. Expired and deleted keys stayed absent."
expect OK SET session:committed durable
docker kill --signal KILL "$cid" >/dev/null
[ "$(docker inspect -f '{{.State.ExitCode}}' "$cid")" = 137 ]
docker rm "$cid" >/dev/null
cid=
launch
expect durable GET session:committed
expect second GET session:live
expect "$deadline" PEXPIRETIME session:live
expect 0 EXISTS session:short session:revoked
expect 2 DBSIZE
echo "Recovered acknowledged data after SIGKILL with appendfsync always."
