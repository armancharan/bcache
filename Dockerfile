FROM debian:trixie-slim AS build
RUN apt-get update && apt-get install -y --no-install-recommends \
    ca-certificates clang-19 curl gcc libc6-dev && rm -rf /var/lib/apt/lists/*
WORKDIR /opt/blood
RUN set -eu; \
    case "$(dpkg --print-architecture)" in \
      amd64) cpu=x86_64; digest=1ed9c1a22f26a5de04901a0cd2ac4e5dc86fc74dc1151231d30cc01f88a1b9c8 ;; \
      arm64) cpu=arm64; digest=248d179c4d42c238a05ab8508b5de2c9ee32782290532274e8056393e46d1e90 ;; \
      *) echo "Expected Linux amd64 or arm64" >&2; exit 1 ;; \
    esac; \
    curl -fsSL --retry 3 "https://github.com/anomalyco/blood/releases/download/v0.0.19/blood-0.0.19-linux-$cpu.tar.gz" -o /tmp/blood.tgz; \
    echo "$digest  /tmp/blood.tgz" | sha256sum -c -; \
    tar xzf /tmp/blood.tgz
ENV BLOOD_CC=clang-19 PATH="/opt/blood:${PATH}"
WORKDIR /src
COPY . .
RUN blood check . && blood --frozen build --release bcache.main -o /bcache

FROM debian:trixie-slim AS server
COPY --from=build /bcache /usr/local/bin/bcache
COPY LICENSE THIRD-PARTY-NOTICES.md /usr/share/doc/bcache/
COPY tls/LICENSE /usr/share/doc/bcache/tls-LICENSE
RUN mkdir -p /data && chown 10001:10001 /data
USER 10001:10001
WORKDIR /data
ENTRYPOINT ["/usr/local/bin/bcache"]

# The local evaluation image also provides a client for docker exec.
FROM server AS trial
USER root
RUN apt-get update && apt-get install -y --no-install-recommends redis-tools \
    && rm -rf /var/lib/apt/lists/*
USER 10001:10001
