#!/usr/bin/env bash
# SPDX-FileCopyrightText: 2026 Dan Peled
#
# SPDX-License-Identifier: GPL-3.0-or-later
#
# Fast Armbian image build: customize an official prebuilt Armbian image
# (download + chroot provision + repack) instead of compiling from source.

set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
IMAGER_DIR="$(cd "${SCRIPT_DIR}/.." && pwd)"
REPO_ROOT="$(cd "${IMAGER_DIR}/.." && pwd)"
# shellcheck source=../common/helpers.sh
source "${IMAGER_DIR}/common/helpers.sh"

usage() {
  cat <<'EOF'
Usage: build.sh [options]

Build an Armbian image with the Synapse runtime preinstalled by customizing
an official prebuilt Armbian image.

Environment:
  BOARD             Armbian target board name. Defaults to orangepi5.
  BASE_IMAGE_BOARD  Board directory on dl.armbian.com. Defaults to BOARD.
  BRANCH            Armbian kernel branch. Defaults to current.
  RELEASE           Debian release. Defaults to trixie.
  BASE_CACHE_DIR    Directory for cached compressed base images.
  BASE_IMAGE_URL    Override base image URL (.img.xz or .img).
  SYNAPSE_WHEEL     Release wheel to install. Defaults to newest dist/*.whl.
  SYNAPSE_VERSION   Image version. Defaults to SYNAPSE_VERSION in source.
  OUT_DIR           Output directory. Defaults to <repo>/dist/images.
  TARGET_USER       Runtime user. Defaults to synapse.
  TARGET_PASSWORD   Runtime user password. Defaults to synapse.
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

BOARD="${BOARD:-orangepi5}"
BASE_IMAGE_BOARD="${BASE_IMAGE_BOARD:-${BOARD}}"
BRANCH="${BRANCH:-current}"
RELEASE="${RELEASE:-trixie}"
OUT_DIR="${OUT_DIR:-${REPO_ROOT}/dist/images}"
TARGET_USER="${TARGET_USER:-synapse}"
TARGET_PASSWORD="${TARGET_PASSWORD:-synapse}"
WORK_DIR="${WORK_DIR:-${REPO_ROOT}/.image-build/armbian-${BOARD}}"
BASE_CACHE_DIR="${BASE_CACHE_DIR:-${WORK_DIR}/base-images}"
VERSION="${SYNAPSE_VERSION:-$(synapse_version "${REPO_ROOT}")}"
IMAGE_NAME="${IMAGE_NAME:-synapse-${BOARD}-${VERSION}-armbian-${RELEASE}}"
WHEEL="$(ensure_synapse_wheel "${REPO_ROOT}")"

mkdir -p "${WORK_DIR}" "${BASE_CACHE_DIR}" "${OUT_DIR}"

resolve_base_url() {
  if [[ -n "${BASE_IMAGE_URL:-}" ]]; then echo "${BASE_IMAGE_URL}"; return 0; fi
  python3 - "${BASE_IMAGE_BOARD}" "${RELEASE}" "${BRANCH}" <<'PY'
import html, re, sys, urllib.error, urllib.request
base_board, release, branch = sys.argv[1:4]
# Some boards (e.g. Orange Pi 5 Max) have no standalone archive directory.
# Use the closest prebuilt RK3588 board when the exact board is not published.
board_dirs = [base_board]
if base_board.endswith("-max"):
    board_dirs.append(base_board[:-4] + "-ultra")
for board in board_dirs:
    url = f"https://dl.armbian.com/{board}/archive/"
    try:
        text = urllib.request.urlopen(url, timeout=30).read().decode("utf-8", "ignore")
    except urllib.error.HTTPError:
        continue
    for suffix in ("minimal", "desktop"):
        pattern = (
            rf'Armbian_[^"<> ]+_{re.escape(board)}_{re.escape(release)}_'
            rf'{re.escape(branch)}_[^"<> ]*_{suffix}\.img\.xz'
        )
        matches = set(re.findall(pattern, text, re.IGNORECASE))
        if matches:
            name = sorted(matches, key=lambda n: tuple(int(x) for x in re.findall(r"\d+", n)), reverse=True)[0]
            print(f"https://dl.armbian.com/{board}/archive/{html.unescape(name)}")
            raise SystemExit(0)
raise SystemExit(
    f"No Armbian image found for board={base_board} release={release} "
    f"branch={branch} (tried: {', '.join(board_dirs)})"
)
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

# The prebuilt minimal rootfs is small, but Synapse's apt packages and wheels
# need several extra gigabytes. The added space is sparse until written and
# compresses back down in the final xz image.
truncate -s +6144M "${RAW_IMAGE}"

LOOPDEV=""
MOUNT_DIR="${WORK_DIR}/mnt"
cleanup() {
  set +e
  for m in "${MOUNT_DIR}/proc" "${MOUNT_DIR}/sys" "${MOUNT_DIR}/dev/pts" "${MOUNT_DIR}/dev" "${MOUNT_DIR}/boot" "${MOUNT_DIR}"; do
    if mountpoint -q "$m" 2>/dev/null; then umount "$m"; fi
  done
  if [[ -n "${LOOPDEV}" ]]; then losetup -d "${LOOPDEV}" >/dev/null 2>&1 || true; fi
}
trap cleanup EXIT

LOOPDEV="$(losetup --find --show -P "${RAW_IMAGE}")"
ROOT_PART="${LOOPDEV}p1"
if command -v growpart >/dev/null 2>&1; then
  growpart "${LOOPDEV}" 1 || true
  losetup -d "${LOOPDEV}"
  LOOPDEV="$(losetup --find --show -P "${RAW_IMAGE}")"
  ROOT_PART="${LOOPDEV}p1"
fi
e2fsck -fy "${ROOT_PART}" || true
resize2fs "${ROOT_PART}" || true

mkdir -p "${MOUNT_DIR}"
mount "${ROOT_PART}" "${MOUNT_DIR}"

# qemu for cross-arch (not needed on native arm64 runners)
if [[ "$(uname -m)" != "aarch64" && "$(uname -m)" != "arm64" ]]; then
  QEMU_BIN="$(command -v qemu-aarch64-static || true)"
  if [[ -n "${QEMU_BIN}" ]]; then
    mkdir -p "${MOUNT_DIR}/usr/bin"
    cp "${QEMU_BIN}" "${MOUNT_DIR}/usr/bin/qemu-aarch64-static"
  fi
fi

# Prebuilt images often ship resolv.conf as a symlink into /run, which is
# empty in a chroot. Write a real file so apt/pip can resolve mirrors.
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

if [[ -f "${MOUNT_DIR}/usr/sbin/policy-rc.d" ]]; then
  mv "${MOUNT_DIR}/usr/sbin/policy-rc.d" "${MOUNT_DIR}/usr/sbin/policy-rc.d.bak"
fi
printf '#!/bin/sh\nexit 101\n' > "${MOUNT_DIR}/usr/sbin/policy-rc.d"
chmod +x "${MOUNT_DIR}/usr/sbin/policy-rc.d"

chroot "${MOUNT_DIR}" /usr/bin/env TARGET_USER="${TARGET_USER}" TARGET_PASSWORD="${TARGET_PASSWORD}" bash -lc '
set -euo pipefail
export DEBIAN_FRONTEND=noninteractive
getent group sudo >/dev/null 2>&1 || groupadd sudo
# Prebuilt Armbian trixie ships Python 3.13, but the release wheel pins a
# NumPy version with wheels only through cp311. Provision with a managed
# Python 3.11 so pip uses prebuilt wheels instead of compiling from source.
if ! command -v curl >/dev/null 2>&1; then
  apt-get update
  apt-get install -y curl ca-certificates
fi
export UV_PYTHON_INSTALL_DIR=/opt/synapse-python
curl -LsSf https://astral.sh/uv/install.sh | UV_INSTALL_DIR=/opt/synapse-uv sh
/opt/synapse-uv/uv python install 3.11
PYTHON_BIN="$(/opt/synapse-uv/uv python find 3.11)"
export SYNAPSE_PYTHON="${PYTHON_BIN}"
if ! id "$TARGET_USER" >/dev/null 2>&1; then
  useradd --create-home --shell /bin/bash "$TARGET_USER"
fi
echo "${TARGET_USER}:${TARGET_PASSWORD}" | chpasswd
usermod -aG sudo,video,plugdev,dialout "$TARGET_USER" || true
# The installer connects over SSH with a password, so keep password auth.
systemctl enable ssh >/dev/null 2>&1 || true
if [[ -f /etc/ssh/sshd_config ]]; then
  sed -i -E "s/^#?PasswordAuthentication.*/PasswordAuthentication yes/" /etc/ssh/sshd_config
  sed -i -E "s/^#?PermitRootLogin.*/PermitRootLogin no/" /etc/ssh/sshd_config
fi
# Skip the Armbian first-login root password prompt and lock the root account.
rm -f /root/.not_logged_in_yet
passwd -l root >/dev/null 2>&1 || true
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
for m in sys proc dev/pts dev boot ""; do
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
