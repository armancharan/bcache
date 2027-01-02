#!/usr/bin/env bash
# From a trusted checkout with the measured commit in its history.
set -euo pipefail
revision=a54aa96fa2961efe47c3e11e443e86cc7eb5d88d
expected=2db6b1701499c6898828939e8ae7ec5e11b73f8783ab965f6b3153cc02edb8dd
[[ $(uname -sm) == "Linux x86_64" ]]
git cat-file -e "$revision^{commit}"
/usr/bin/clang-19 --version
ld.lld --version
tmp=$(mktemp -d)
tmp=$(realpath "$tmp")
trap 'rm -rf -- "$tmp"' EXIT
mkdir "$tmp"/{src,blood,package}
git archive "$revision" | tar -x -C "$tmp/src"
(
    cd "$tmp/blood"
    curl -fsSL --retry 3 https://github.com/anomalyco/blood/releases/download/v0.0.19/blood-0.0.19-linux-x86_64.tar.gz -o blood.tar.gz
    echo '1ed9c1a22f26a5de04901a0cd2ac4e5dc86fc74dc1151231d30cc01f88a1b9c8  blood.tar.gz' | sha256sum -c -
    tar xzf blood.tar.gz
)
# Match the source path embedded in Lua's __FILE__ strings.
cat > "$tmp/clang-19" <<'CC'
#!/bin/sh
exec /usr/bin/clang-19 -fuse-ld=lld "-ffile-prefix-map=$SOURCE_ROOT=/home/runner/work/bcache/bcache" "$@"
CC
chmod +x "$tmp/clang-19"
(
    cd "$tmp/src"
    export SOURCE_ROOT="$PWD" CC="$tmp/clang-19" BLOOD_CC="$tmp/clang-19" PATH="$tmp/blood:$PATH"
    blood check .
    blood --frozen build --release bcache.main -o bcache
    sha256sum bcache
    echo "$expected  bcache" | sha256sum -c -
    cp bcache LICENSE THIRD-PARTY-NOTICES.md "$tmp/package/"
    mkdir "$tmp/package/tls"
    cp tls/LICENSE "$tmp/package/tls/"
    sed -n '/^FROM debian:trixie-slim AS server/,$p' Dockerfile |
        sed 's|COPY --from=build /bcache |COPY bcache |' > "$tmp/package/Dockerfile"
)
docker build --iidfile "$tmp/id" --target trial "$tmp/package"
image=$(cat "$tmp/id")
docker run --rm --network none --read-only --cap-drop ALL --entrypoint sha256sum \
    "$image" /usr/local/bin/bcache | grep -Fx "$expected  /usr/local/bin/bcache"
sh "$tmp/src/examples/linux/recover.sh" "$image"
