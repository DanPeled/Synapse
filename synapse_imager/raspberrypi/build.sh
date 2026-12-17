#!/usr/bin/env bash
# SPDX-FileCopyrightText: 2026 Dan Peled
#
# SPDX-License-Identifier: GPL-3.0-or-later
#
# Fast Raspberry Pi image build: customize an official Raspberry Pi OS Lite
# image (download + chroot provision + repack) instead of running pi-gen.

set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
IMAGER_DIR="$(cd "${SCRIPT_DIR}/.." && pwd)"
REPO_ROOT="$(cd "${IMAGER_DIR}/.." && pwd)"
# shellcheck source=../common/helpers.sh
source "${IMAGER_DIR}/common/helpers.sh"

usage() {
  cat <<'EOF'
Usage: build.sh [options]

Build a Raspberry Pi OS image with the Synapse runtime preinstalled by
customizing an official Raspberry Pi OS Lite image (fast path).

Environment:
  BASE_CACHE_DIR    Directory for cached compressed base images.
  BASE_IMAGE_URL    Override base image URL (.img.xz).
  SYNAPSE_WHEEL     Release wheel to install. Defaults to newest dist/*.whl.
  SYNAPSE_VERSION   Image version. Defaults to SYNAPSE_VERSION in source.
  OUT_DIR           Output directory. Defaults to <repo>/dist/images.
  RELEASE           Debian release codename. Defaults to bookworm.
  FIRST_USER_NAME   Default user. Defaults to pi.
  FIRST_USER_PASS   Default password. Defaults to synapse.
  TARGET_HOSTNAME   Default hostname. Defaults to synapse.
  IMAGE_NAME        Output image name.
EOF
}

case "${1:-}" in
  -h|--help) usage; exit 0 ;;
  "") ;;
  *) echo "Unknown option: $1" >&2; usage >&2; exit 2 ;;
esac

# Root privileges are needed for losetup/mount/chroot. Handle --help before
# re-executing so the help test (and local users without sudo) still works.
if [[ "${EUID}" -ne 0 ]]; then
  exec sudo -E bash "$0" "$@"
fi

RELEASE="${RELEASE:-bookworm}"
OUT_DIR="${OUT_DIR:-${REPO_ROOT}/dist/images}"
FIRST_USER_NAME="${FIRST_USER_NAME:-pi}"
FIRST_USER_PASS="${FIRST_USER_PASS:-synapse}"
TARGET_HOSTNAME="${TARGET_HOSTNAME:-synapse}"
WORK_DIR="${WORK_DIR:-${REPO_ROOT}/.image-build/raspberrypi-${RELEASE}}"
BASE_CACHE_DIR="${BASE_CACHE_DIR:-${WORK_DIR}/base-images}"
VERSION="${SYNAPSE_VERSION:-$(synapse_version "${REPO_ROOT}")}"
IMAGE_NAME="${IMAGE_NAME:-synapse-raspberrypi-${VERSION}-raspios-${RELEASE}-arm64}"
WHEEL="$(ensure_synapse_wheel "${REPO_ROOT}")"

mkdir -p "${WORK_DIR}" "${BASE_CACHE_DIR}" "${OUT_DIR}"

resolve_base_url() {
  if [[ -n "${BASE_IMAGE_URL:-}" ]]; then echo "${BASE_IMAGE_URL}"; return 0; fi
  python3 - "${RELEASE}" <<'PY'
import re, sys, urllib.request
release = sys.argv[1]
index = "https://downloads.raspberrypi.com/raspios_lite_arm64/images/"
html = urllib.request.urlopen(index, timeout=30).read().decode("utf-8", "ignore")
dirs = sorted(set(re.findall(r'href="(raspios_lite_arm64-\d{4}-\d{2}-\d{2}/)"', html)))
if not dirs:
    raise SystemExit(f"No raspberrypi image dirs found at {index}")
# Newest first; find one whose image name contains the release codename.
for d in reversed(dirs):
    sub = urllib.request.urlopen(index + d, timeout=30).read().decode("utf-8", "ignore")
    imgs = re.findall(r'href="([^"]*raspios-' + re.escape(release) + r'-arm64-lite\.img\.xz)"', sub, re.IGNORECASE)
    if imgs:
        print(index + d + sorted(set(imgs))[-1])
        raise SystemExit(0)
# fallback: newest arm64-lite image
for d in reversed(dirs):
    sub = urllib.request.urlopen(index + d, timeout=30).read().decode("utf-8", "ignore")
    imgs = re.findall(r'href="([^"]*arm64-lite\.img\.xz)"', sub, re.IGNORECASE)
    if imgs:
        print(index + d + sorted(set(imgs))[-1])
        raise SystemExit(0)
raise SystemExit(f"No Raspberry Pi OS lite arm64 image found for release={release}")
PY
}

BASE_URL="$(resolve_base_url)"
BASE_NAME="$(basename "${BASE_URL}")"
BASE_PATH="${BASE_CACHE_DIR}/${BASE_NAME}"

echo "Using base image: ${BASE_URL}"
if [[ ! -f "${BASE_PATH}" ]]; then
  curl -fL --retry 5 --retry-delay 5 -o "${BASE_PATH}.part" "${BASE_URL}"
  mv "${BASE_PATH}.part" "${BASE_PATH}"
fi

RAW_IMAGE="${WORK_DIR}/${IMAGE_NAME}.img"
rm -f "${RAW_IMAGE}"
case "${BASE_PATH}" in
  *.img.xz) xz -dc "${BASE_PATH}" > "${RAW_IMAGE}" ;;
  *.img) cp "${BASE_PATH}" "${RAW_IMAGE}" ;;
  *) echo "Unsupported image format: ${BASE_PATH}" >&2; exit 1 ;;
esac

truncate -s +2048M "${RAW_IMAGE}"

LOOPDEV=""
MOUNT_DIR="${WORK_DIR}/mnt"
cleanup() {
  set +e
  for m in "${MOUNT_DIR}/proc" "${MOUNT_DIR}/sys" "${MOUNT_DIR}/dev/pts" "${MOUNT_DIR}/dev" "${MOUNT_DIR}/boot/firmware" "${MOUNT_DIR}/boot" "${MOUNT_DIR}"; do
    if mountpoint -q "$m" 2>/dev/null; then umount "$m"; fi
  done
  if [[ -n "${LOOPDEV}" ]]; then losetup -d "${LOOPDEV}" >/dev/null 2>&1 || true; fi
}
trap cleanup EXIT

LOOPDEV="$(losetup --find --show -P "${RAW_IMAGE}")"
BOOT_PART="${LOOPDEV}p1"
ROOT_PART="${LOOPDEV}p2"
if command -v growpart >/dev/null 2>&1; then
  growpart "${LOOPDEV}" 2 || true
  losetup -d "${LOOPDEV}"
  LOOPDEV="$(losetup --find --show -P "${RAW_IMAGE}")"
  BOOT_PART="${LOOPDEV}p1"
  ROOT_PART="${LOOPDEV}p2"
fi
e2fsck -fy "${ROOT_PART}" || true
resize2fs "${ROOT_PART}" || true

mkdir -p "${MOUNT_DIR}"
mount "${ROOT_PART}" "${MOUNT_DIR}"
if [[ -d "${MOUNT_DIR}/boot/firmware" ]]; then
  mount "${BOOT_PART}" "${MOUNT_DIR}/boot/firmware"
else
  mkdir -p "${MOUNT_DIR}/boot"
  mount "${BOOT_PART}" "${MOUNT_DIR}/boot"
fi

# qemu for cross-arch (needed on x86 runners)
if [[ "$(uname -m)" != "aarch64" && "$(uname -m)" != "arm64" ]]; then
  QEMU_BIN="$(command -v qemu-aarch64-static || true)"
  if [[ -n "${QEMU_BIN}" ]]; then
    mkdir -p "${MOUNT_DIR}/usr/bin"
    cp "${QEMU_BIN}" "${MOUNT_DIR}/usr/bin/qemu-aarch64-static"
  fi
fi

# Write a real resolv.conf: the image may ship a symlink into /run, which is
# empty inside a chroot and breaks apt/pip DNS.
rm -f "${MOUNT_DIR}/etc/resolv.conf"
printf 'nameserver 1.1.1.1\nnameserver 8.8.8.8\n' > "${MOUNT_DIR}/etc/resolv.conf"
mount --bind /dev "${MOUNT_DIR}/dev"
mount --bind /dev/pts "${MOUNT_DIR}/dev/pts"
mount --bind /proc "${MOUNT_DIR}/proc"
mount --bind /sys "${MOUNT_DIR}/sys"

mkdir -p "${MOUNT_DIR}/opt/synapse-build/usb_gadget" "${MOUNT_DIR}/opt/synapse-build/sample_project"
install -m 0755 "${IMAGER_DIR}/common/provision.sh" "${MOUNT_DIR}/opt/synapse-build/provision.sh"
cp -a "${IMAGER_DIR}/common/usb_gadget/." "${MOUNT_DIR}/opt/synapse-build/usb_gadget/"
install -m 0644 "${WHEEL}" "${MOUNT_DIR}/opt/synapse-build/$(basename "${WHEEL}")"
cp -a "${IMAGER_DIR}/sample_project/." "${MOUNT_DIR}/opt/synapse-build/sample_project/"

# Configure boot for USB gadget (same as previous pi-gen stage).
CONFIG_TXT="${MOUNT_DIR}/boot/firmware/config.txt"
if [[ ! -f "${CONFIG_TXT}" ]]; then CONFIG_TXT="${MOUNT_DIR}/boot/config.txt"; fi
if [[ -f "${CONFIG_TXT}" ]]; then
  grep -q '^dtoverlay=dwc2' "${CONFIG_TXT}" || echo 'dtoverlay=dwc2,dr_mode=otg' >> "${CONFIG_TXT}"
fi
CMDLINE_TXT="${MOUNT_DIR}/boot/firmware/cmdline.txt"
if [[ ! -f "${CMDLINE_TXT}" ]]; then CMDLINE_TXT="${MOUNT_DIR}/boot/cmdline.txt"; fi
if [[ -f "${CMDLINE_TXT}" ]] && ! grep -q 'modules-load=dwc2,libcomposite' "${CMDLINE_TXT}"; then
  sed -i '1 s/$/ modules-load=dwc2,libcomposite/' "${CMDLINE_TXT}"
fi

# Prevent services from starting inside chroot.
if [[ -f "${MOUNT_DIR}/usr/sbin/policy-rc.d" ]]; then
  mv "${MOUNT_DIR}/usr/sbin/policy-rc.d" "${MOUNT_DIR}/usr/sbin/policy-rc.d.bak"
fi
printf '#!/bin/sh\nexit 101\n' > "${MOUNT_DIR}/usr/sbin/policy-rc.d"
chmod +x "${MOUNT_DIR}/usr/sbin/policy-rc.d"

chroot "${MOUNT_DIR}" /usr/bin/env FIRST_USER_NAME="${FIRST_USER_NAME}" FIRST_USER_PASS="${FIRST_USER_PASS}" TARGET_HOSTNAME="${TARGET_HOSTNAME}" bash -lc '
set -euo pipefail
export DEBIAN_FRONTEND=noninteractive
TARGET_USER="$FIRST_USER_NAME"
if ! id "$TARGET_USER" >/dev/null 2>&1; then
  useradd --create-home --shell /bin/bash "$TARGET_USER"
fi
echo "${TARGET_USER}:${FIRST_USER_PASS}" | chpasswd
usermod -aG sudo,video,plugdev,dialout,adm,audio,gpio,i2c,spi "$TARGET_USER" 2>/dev/null || usermod -aG sudo,video,plugdev,dialout "$TARGET_USER" || true
echo "$TARGET_HOSTNAME" > /etc/hostname
sed -i "s/127\.0\.1\.1.*/127.0.1.1\t${TARGET_HOSTNAME}/" /etc/hosts || echo "127.0.1.1\t${TARGET_HOSTNAME}" >> /etc/hosts
systemctl enable ssh 2>/dev/null || systemctl enable ssh.service 2>/dev/null || true
wheel="$(ls -1 /opt/synapse-build/synapsefrc-*.whl | head -n1)"
bash /opt/synapse-build/provision.sh \
  --user "$TARGET_USER" \
  --home "/home/${TARGET_USER}" \
  --wheel "$wheel" \
  --project /opt/synapse-build/sample_project \
  --clean-apt \
  --cleanup
'

rm -f "${MOUNT_DIR}/usr/sbin/policy-rc.d"
if [[ -f "${MOUNT_DIR}/usr/sbin/policy-rc.d.bak" ]]; then
  mv "${MOUNT_DIR}/usr/sbin/policy-rc.d.bak" "${MOUNT_DIR}/usr/sbin/policy-rc.d"
fi
rm -f "${MOUNT_DIR}/usr/bin/qemu-aarch64-static" || true
rm -rf "${MOUNT_DIR}/opt/synapse-build" || true

sync
for m in sys proc dev/pts dev boot/firmware boot ""; do
  p="${MOUNT_DIR}${m:+/$m}"
  if mountpoint -q "$p" 2>/dev/null; then umount "$p"; fi
done
losetup -d "${LOOPDEV}" || true
LOOPDEV=""

destination="${OUT_DIR}/${IMAGE_NAME}.img.xz"
xz -T0 -3 -c "${RAW_IMAGE}" > "${destination}"
sha256sum "${destination}" > "${destination}.sha256"
rm -f "${RAW_IMAGE}"

echo "Created ${destination}"
