# 2.6.6 (build plan F3, F4): the base image is set here, not in build.yaml.
# The Supervisor warns that build.yaml is deprecated ("Move build parameters
# into the Dockerfile directly"), and without build.yaml it passes no
# BUILD_FROM, so the default below is what builds. Home Assistant publishes
# its base images as multi-arch since 2026.03.1; this tag's index lists
# linux/amd64 and linux/arm64 (checked on ghcr.io, 2026-09-30), and the
# Supervisor builds with --platform, so each system gets its own. BUILD_ARCH
# is still passed by the Supervisor.
ARG BUILD_FROM=ghcr.io/home-assistant/base-debian:bookworm
FROM $BUILD_FROM
ARG BUILD_ARCH

# 2.6.0-rc2.0: pinned-version build with ffmpeg sourced from
# archive.raspberrypi.com so we get the v4l2-request HEVC patches that
# light up Pi 4 / Pi 5 rpivid hardware decode. Everything else stays
# from Debian Bookworm. apt-pinning enforces the split: only ffmpeg
# and its libav siblings come from rpios; every other package
# (including transitive deps) comes from Debian.
#
# === Pinned versions (the contract this Dockerfile enforces) ===
#
# Debian Bookworm packages:
#   python3=3.11.2-1+b1
#   python3-pip=23.0.1+dfsg-1+deb12u1
#   nmap=7.93+dfsg1-1
#   net-tools=2.10-0.1+deb12u2
#   iproute2=6.1.0-3
#
# Raspberry Pi OS packages (aarch64 only):
#   ffmpeg — intentionally NOT version-pinned as of 2.6.2. See the long
#   comment above the install step for why, and do not re-pin it.
#   (libavcodec59, libavformat59, libavfilter8, libavdevice59,
#    libavutil57, libswscale6, libswresample4, libpostproc56 follow
#    ffmpeg's own Depends, and the step-1 apt preferences hold them to
#    the same Raspberry Pi Foundation origin)
#
# PyPI packages:
#   aiohttp==3.13.5
#   cryptography==48.0.0
#   asyncssh==2.23.1, typing_extensions==4.16.0 (3.6.0: SFTP upload; 2.23.1 is
#   the newest asyncssh that accepts cryptography 48.0.0, 2.24.x needs 48.0.1)
#   onnxruntime==1.32.0, numpy==2.4.6 (5.0.0, C45: object recognition; pip adds
#   flatbuffers, packaging and protobuf for onnxruntime)
#
# If any of these versions has rotated out of its source repo by the
# time this Dockerfile is built, apt or pip will fail loudly and we
# bump to the new current version in a follow-up rc. That's the
# pinning contract: known versions, fail-loud on drift.
#
# === aarch64 / amd64 split ===
#
# aarch64 builds add archive.raspberrypi.com as a secondary apt source
# and use apt-pinning to source ffmpeg + libav* from there. amd64
# builds skip the rpios source entirely and use Debian's own ffmpeg —
# there's no rpivid hardware on x86 to drive, so the v4l2-request
# patches are irrelevant. Net effect: amd64 image stays small and
# Debian-pure; aarch64 image gains one external source pinned to
# specific package versions.

# Step 1: on aarch64, register archive.raspberrypi.com as a secondary
# apt source with its signing key trusted, plus apt-preferences pinning
# that allows ONLY ffmpeg + libav* to be installed from it. Every
# other package on the system (including any deps that happen to also
# exist in rpios) comes from Debian via Pin-Priority.
RUN if [ "${BUILD_ARCH}" = "aarch64" ]; then \
        echo "==> aarch64 build: registering archive.raspberrypi.com as pinned secondary apt source for ffmpeg" \
        && apt-get update \
        && apt-get install -y --no-install-recommends \
            ca-certificates curl gnupg \
        && curl -fsSL https://archive.raspberrypi.com/debian/raspberrypi.gpg.key \
            | gpg --dearmor -o /usr/share/keyrings/raspberrypi-archive-keyring.gpg \
        && echo "deb [signed-by=/usr/share/keyrings/raspberrypi-archive-keyring.gpg] http://archive.raspberrypi.com/debian/ bookworm main" \
            > /etc/apt/sources.list.d/raspi.list \
        && printf 'Package: *\nPin: release o=Raspberry Pi Foundation\nPin-Priority: 1\n\nPackage: ffmpeg libavcodec* libavformat* libavfilter* libavdevice* libavutil* libswscale* libswresample* libpostproc*\nPin: release o=Raspberry Pi Foundation\nPin-Priority: 990\n' \
            > /etc/apt/preferences.d/00-raspi-ffmpeg \
        && apt-get update ; \
    else \
        echo "==> ${BUILD_ARCH} build: using Debian-only sources (no rpivid hardware on this arch)" ; \
    fi

# Step 2: install the dependency set.
#
# 2.6.0-rc2.3 — pin lock-in. Versions for ffmpeg and python3-pip
# captured from the 2.6.0-rc2.1 discovery build log on CrystalHeeler's Pi 4
# (Pi-with-rpivid system). All 8 dependency pins now strict; if any
# rotates out by build time, apt or pip fails loudly and we bump in
# a follow-up rc. No more no-version-constraint installs.
#
# 2.6.2 — ffmpeg is now the single exception to the rule above. This is
# deliberate. Do not restore an exact ffmpeg pin.
#
# An exact ffmpeg pin cannot hold. Debian and the Raspberry Pi archive
# both keep only the current version of any package, so each point
# release deletes the version we pinned to. 2.6.1 could not build at
# all: apt reported
#     E: Version '8:5.1.8-0+deb12u1+rpt1' for 'ffmpeg' was not found
# because upstream had replaced it with 8:5.1.9-0+deb12u1+rpt1. The
# amd64 pin had rotated the same way, 7:5.1.8 to 7:5.1.9, and would
# have failed on the next amd64 build.
#
# ffmpeg is still constrained, by source rather than by version. The
# apt preferences file written in step 1 gives ffmpeg and every
# libav* / libsw* / libpostproc* sibling Pin-Priority 990 against
# o=Raspberry Pi Foundation, while everything else from that origin
# sits at 1. On aarch64 that forces the rpios build, because 990 beats
# Debian's default of 500, and the rpios build is the one carrying the
# Pi patches this addon needs for rpivid. On amd64 the rpios source is
# never registered, so ffmpeg resolves to Debian. Version floats within
# the bookworm suite, which bounds it to the 5.1.x series.
#
# The installed version is echoed below so every build log records
# exactly which ffmpeg that build received.
#
# Every other package here keeps its exact pin.
#
# 2.6.6: Pillow decodes camera JPEGs for pixel-comparison motion detection
# (camera_discovery.py, _motion_thumb). The standard library cannot decode
# JPEG. PyPI publishes Pillow 12.3.0 wheels for CPython 3.11 on
# manylinux_2_28 aarch64 and x86_64; Debian bookworm's glibc is 2.36.
RUN apt-get update \
    && apt-get install -y --no-install-recommends \
        python3=3.11.2-1+b1 \
        python3-pip=23.0.1+dfsg-1 \
        nmap=7.93+dfsg1-1 \
        net-tools=2.10-0.1+deb12u2 \
        iproute2=6.1.0-3 \
        ffmpeg \
    && echo "==> ffmpeg resolved to:" && dpkg-query -W ffmpeg \
    && pip3 install --break-system-packages --no-cache-dir \
        aiohttp==3.13.5 \
        cryptography==48.0.0 \
        Pillow==12.3.0 \
        asyncssh==2.23.1 \
        typing_extensions==4.16.0 \
        onnxruntime==1.32.0 \
        numpy==2.4.6 \
    && apt-get clean && rm -rf /var/lib/apt/lists/*

# Step 3 (2.6.3): go2rtc, for Enhanced View live playback (Tier 2).
#
# Exact version, verified by SHA-256. Unlike the apt archives behind the
# ffmpeg entry above, GitHub release assets are immutable, so an exact pin
# does not rot here.
#
# 4.7.0: AnyCam ships the official go2rtc v1.11.0 again. It has both fixes
# 4.6.2 (B113) carried as patches (the MJPEG mid-frame join, upstream commit
# 2e5b5b6, and the streams map lock, 5b3a7ef), so AnyCam's own build ended.
# The digests below are the ones GitHub lists for the release assets.
#
# www/video-rtc.js is vendored from the same upstream tag and must move with
# it: the browser player and this binary speak one WebSocket protocol.
#
# sha256sum -c fails the build on any mismatch rather than ship an
# unverified binary into an addon that runs with full_access. Running
# `go2rtc -version` afterwards also proves the binary executes on this
# architecture, so a wrong-arch download fails here and not at runtime.
ARG GO2RTC_VERSION=v1.11.0
ARG GO2RTC_SHA256_ARM64=876cb62cd9140e8bb21db02b4539d44aed5b565bc24996cb94f8b9e87ea035f0
ARG GO2RTC_SHA256_AMD64=1929e3f41bbb9dae76e0180a25271f019c66e291aef316e225fd044fbb51686c
RUN case "${BUILD_ARCH}" in \
        aarch64) GO2RTC_ARCH=arm64; GO2RTC_SHA256="${GO2RTC_SHA256_ARM64}" ;; \
        amd64)   GO2RTC_ARCH=amd64; GO2RTC_SHA256="${GO2RTC_SHA256_AMD64}" ;; \
        *) echo "go2rtc: no build for arch ${BUILD_ARCH}" >&2; exit 1 ;; \
    esac \
    && curl -fsSL -o /usr/local/bin/go2rtc \
        "https://github.com/AlexxIT/go2rtc/releases/download/${GO2RTC_VERSION}/go2rtc_linux_${GO2RTC_ARCH}" \
    && echo "${GO2RTC_SHA256}  /usr/local/bin/go2rtc" | sha256sum -c - \
    && chmod 0755 /usr/local/bin/go2rtc \
    && echo "==> go2rtc installed:" && /usr/local/bin/go2rtc -version

# Step 4 (5.0.0, C45): the object recognition model, YOLOv9 Small.
#
# The MIT-licensed model of MultimediaTechLab/YOLO (their v9-s weights),
# exported to ONNX at 448 x 448 by AnyCam. Not the GPL-3.0 or AGPL-3.0 copies
# of YOLOv9. The file is a release asset of AnyCam's own repository, fetched
# once at build time and checked like go2rtc above.
ARG YOLO_MODEL_SHA256=bd3b45039108455e3c5f1871a734bc5d1cb485f3c4593e3e22ba269c40f5681a
RUN mkdir -p /models \
    && curl -fsSL -o /models/yolov9s_448.onnx \
        "https://github.com/crystalheeler/anycam/releases/download/model-yolov9s-448/yolov9s_448.onnx" \
    && echo "${YOLO_MODEL_SHA256}  /models/yolov9s_448.onnx" | sha256sum -c -
COPY www/yolov9-LICENSE.txt /models/

COPY run.sh /
COPY camera_discovery.py /
# 3.0.0-rc1.0: the add-on is several files (anycam_modules.py lists them;
# the release gate fails if one is missing here).
COPY camera_db.py page_script.py /
COPY anycam_brand.py anycam_credentials.py anycam_focus.py /
COPY anycam_go2rtc.py anycam_host.py anycam_motion.py /
COPY anycam_page.py anycam_probe.py anycam_scan.py /
COPY anycam_snap.py anycam_storage.py anycam_mjpeg.py anycam_zones.py /
COPY anycam_upload.py anycam_gate.py anycam_backup.py anycam_objects.py /
COPY anycam_net.py anycam_disk.py anycam_ha.py anycam_feed.py /
COPY anycam_labels.py anycam_label_worker.py /
# 4.4.0 (D10, D11): the Home Assistant integration AnyCam copies into custom_components
COPY ha_integration/anycam /ha_integration/anycam
# 3.8.2 (B65): go2rtc runs the connection gate as its ffmpeg program.
RUN chmod 755 /anycam_gate.py
COPY www/video-rtc.js /www/video-rtc.js
# 4.2.0 (B92): hls.js 1.5.7 from npm (Apache-2.0), served by the add-on, not a public site.
COPY www/hls.min.js www/hls-js-LICENSE.txt /www/

RUN chmod +x /run.sh

CMD ["/run.sh"]
