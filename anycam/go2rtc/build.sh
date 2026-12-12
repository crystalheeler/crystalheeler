#!/bin/bash
# Builds AnyCam's patched go2rtc (linux/arm64 and linux/amd64) from the
# official v1.9.14 source plus the patches in go2rtc/patches/, with the same
# flags as upstream's release workflow (CGO_ENABLED=0, -ldflags "-s -w",
# -trimpath). Runs the patches' tests first. Usage (Linux or WSL):
#   go2rtc/build.sh [output-dir]
# The binaries' SHA-256 go into the Dockerfile (GO2RTC_SHA256_*).
set -euo pipefail

G2R_TAG=v1.9.14
G2R_COMMIT=b5948cfb25404cc5cb37b166ecaa2dca20b11d4b
GO_VER=go1.25.14
GO_SHA256=a21ae5633a269bcd7e90cf767e48225633795e99d831742cbf3397064fee7712  # linux-amd64 tarball

HERE="$(cd "$(dirname "$0")" && pwd)"
OUT="$(mkdir -p "${1:-$HERE/out}" && cd "${1:-$HERE/out}" && pwd)"
WORK="${TMPDIR:-/tmp}/anycam-go2rtc-build"
GOROOT_DIR="$HOME/.cache/anycam-go/$GO_VER"

if [ ! -x "$GOROOT_DIR/go/bin/go" ]; then
  mkdir -p "$GOROOT_DIR"
  curl -fsSL -o "$GOROOT_DIR/go.tgz" "https://go.dev/dl/$GO_VER.linux-amd64.tar.gz"
  echo "$GO_SHA256  $GOROOT_DIR/go.tgz" | sha256sum -c -
  tar -C "$GOROOT_DIR" -xzf "$GOROOT_DIR/go.tgz" && rm "$GOROOT_DIR/go.tgz"
fi
export PATH="$GOROOT_DIR/go/bin:$PATH" GOTOOLCHAIN=local
go version

rm -rf "$WORK" && git -c advice.detachedHead=false clone -q --depth 1 -b "$G2R_TAG" https://github.com/AlexxIT/go2rtc.git "$WORK"
cd "$WORK"
[ "$(git rev-parse HEAD)" = "$G2R_COMMIT" ] || { echo "tag $G2R_TAG moved" >&2; exit 1; }
for p in "$HERE"/patches/*.patch; do git apply --whitespace=nowarn "$p"; echo "applied $(basename "$p")"; done

# Upstream's own internal/streams/stream_test.go does not compile in v1.9.14,
# so it is set aside for the test run only.
mv internal/streams/stream_test.go /tmp/stream_test.go.skip
CGO_ENABLED=1 go test -race -count=1 ./pkg/mjpeg/ ./internal/streams/
go vet ./pkg/mjpeg/ ./internal/streams/
mv /tmp/stream_test.go.skip internal/streams/stream_test.go

for arch in arm64 amd64; do
  CGO_ENABLED=0 GOOS=linux GOARCH=$arch go build -ldflags "-s -w" -trimpath -o "$OUT/go2rtc_linux_$arch" .
done
cd "$OUT" && sha256sum go2rtc_linux_arm64 go2rtc_linux_amd64 | tee SHA256SUMS
