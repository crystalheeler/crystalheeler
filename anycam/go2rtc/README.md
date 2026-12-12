# AnyCam's go2rtc build

AnyCam runs go2rtc for Enhanced View and the live cards. Since 4.6.2 (B113)
it ships its own build of the official go2rtc v1.9.14 (commit b5948cf) with
two crash fixes. Nothing else is changed.

| Patch | Fixes |
|---|---|
| `patches/0001-mjpeg-RTPDepay-drop-fragments-until-frame-start.patch` | `panic: slice bounds out of range [:132]` in `pkg/mjpeg/rtp.go`. A viewer that joins an RTSP MJPEG (RFC 2435) stream mid-frame could get a short last fragment first; go2rtc read 128 bytes of quantization tables from it and the whole process exited, stopping every live view. The fix drops fragments until a frame's first fragment (offset 0) arrives and checks lengths before reading. Upstream: AlexxIT/go2rtc#2846. |
| `patches/0002-streams-lock-streams-map-in-API-handlers.patch` | `fatal error: concurrent map read and map write` in `internal/streams/api.go`. GET `/api/streams` read the streams map without its lock while PUTs wrote it, which crashed go2rtc right after a restart when the add-on registers its streams again. |

Each patch adds a Go test that fails (panics or reports a data race) without it.

## Rebuild and check

On Linux or WSL with git, curl and gcc:

    go2rtc/build.sh [output-dir]

The script downloads Go 1.25.14 (checksum-verified), clones v1.9.14, checks
the commit, applies the patches, runs `go test -race` and `go vet` on the
changed packages and builds `go2rtc_linux_arm64` and `go2rtc_linux_amd64`
with upstream's release flags (`CGO_ENABLED=0`, `-ldflags "-s -w"`,
`-trimpath`). It prints their SHA-256; `SHA256SUMS` here holds the values
the Dockerfile pins. The binaries are assets of this repository's
`go2rtc-1.9.14-anycam.1` release. `go2rtc -version` reports
`1.9.14+dev.b5948cf.dirty`: go2rtc's own marker for a modified tree.
