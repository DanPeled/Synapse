# Synapse Linux image builder

Build a flashable ARM64 Synapse appliance from the **latest stable, supported
Armbian Debian CLI minimal image** for each board. The base image is resolved at
build time from [Armbian's published inventory](https://raw.githubusercontent.com/armbian/armbian.github.io/data/data/armbian-images.json).
Development/nightly builds, desktop images, Ubuntu, application bundles and
alternate UFS sector layouts are excluded. Missing Debian minimal images fail
explicitly; there is no automatic fallback. A newer Armbian release is preferred
before Armbian's recommendation chooses the kernel branch within that release.

| Target | Hardware | Armbian image set |
| --- | --- | --- |
| `raspberrypi` | Pi 4, Pi 5, CM4, CM5 | shared `rpi4b` base |
| `radxa-dragon-q6a` | Radxa Dragon Q6A | `radxa-dragon-q6a`, ordinary 512-byte-sector image |
| `radxa-dragon-q8b` | Radxa Dragon Q8B | `radxa-dragon-q8b`, ordinary 512-byte-sector image |
| `orangepi5` | Orange Pi 5 | `orangepi5` |
| `orangepi5-plus` | Orange Pi 5 Plus | `orangepi5-plus` |
| `rock-5b` | Radxa ROCK 5B | `rock-5b` |
| `rock-5c` | Radxa ROCK 5C | `rock-5c` (vendor kernel) |
| `cubie-a5e` | Radxa Cubie A5E | `radxa-cubie-a5e`, community (csc) mainline `current` build opted in via `allow_community` |

Boards with no recommended (`conf`) image may set `allow_community: true` in
`boards.json` to accept Armbian's **community (`csc`)** minimal build instead.
Community images are still resolved only from Armbian's official inventory and
endpoints (GitHub `armbian/community` releases plus `cache.armbian.com`
checksum/signature sidecars) and are still SHA256- and GPG-verified against the
pinned Armbian signing keys; `ci`/`nightly` repositories and non-Debian or
non-minimal variants are never accepted.

See [hardware and networking](HARDWARE.md) for `synapse.local:3000`, USB-C Ethernet,
carrier requirements and the enabled SPI, GPIO, PWM and UART pins. Header I2C is
not enabled by Synapse. Legacy Pi CLI aliases still resolve to `raspberrypi`.

The initial official inventory check found stable Debian Trixie minimal images
for all five originally requested boards: Armbian 26.8.1 for Pi 4/5, Q6A and Orange Pi 5, and 26.8.2 for
Orange Pi 5 Plus. These versions are observations, not build pins. Releases
marked `trunk` are not stable releases even when their version number is higher.

## Build using GitHub Actions

Run **Synapse Linux images** with `workflow_dispatch`, selecting one board or
`all`.
Pushes changing the builder on `main` or `codex/synapse-images-usb` also build
eight images covering the board families above. Pull requests run checks without privileged image builds.
The workflow builds the current checkout's Python wheel and static UI once,
downloads the ARM64 wheels into a wheelhouse on a native ARM64 runner, and
builds the private CPython 3.12 once (cached until its source, build scripts or
Debian release change). It then modifies each distinct board image in parallel
on native ARM64 Ubuntu runners. Every board currently resolves to Debian trixie
arm64, so one interpreter is shared; an image refuses it if its Debian release
or architecture differs. Base images are cached by their official URL, and
their SHA256 and signature are still checked on every use.
Pi 4, Pi 5, CM4 and CM5 share the generically named `raspberrypi` artifact.
Armbian still identifies its shared base as `rpi4b`. The builder checks for all
four models' firmware trees; carrier-specific boot and camera validation remain necessary. Each
`.img.xz` is uploaded unzipped, as its own artifact, so the download can be given
straight to Raspberry Pi Imager, Etcher or `xz -dc | dd`. Its name identifies the
build: `synapse-<version>-<target>-<YYYYMMDD>-<commit>-armbian-<release>.img.xz`,
with the UTC build date and the builder's short commit (`-dirty` is appended to
the commit for a build from uncommitted changes). The `.sha256` and
`.json` files are in a separate `synapse-<board>-metadata` artifact. A zipped
image must never be flashed as-is: flashing tools unwrap only one layer, write
compressed data, and the board's bootloader then finds no partition table.
On `v*` tags every board is built and the images are attached to the GitHub release.

## Build locally

Use a native ARM64 Linux host with root/sudo, functioning loop devices and mount
capabilities, at least 8 GB RAM, and approximately 25 GB free disk for one image.
Do not run this modifier inside an unprivileged container. Native x86 and macOS
image modification are not supported. The platform-independent wheel can be
built on x86 Linux.

Host tools: Python 3.12 with `build`, Bun 1.4.5, `git`,
`sudo`, `parted`, `gdisk`, `fdisk`, `e2fsprogs`, `dosfstools`, `util-linux`, `udev`, `xz-utils`, `gnupg`.
The host's `python3` must support `hashlib.file_digest` (Python 3.11 or later).
The modifier detects the ext4 root filesystem instead of assuming a partition
number. It refuses images whose root is not the final partition.

```sh
python3.12 -m venv .venv
.venv/bin/python synapse_imager/payload/tls_policy.py bootstrap
.venv/bin/python -m pip install build
SYNAPSE_BUILD_PYTHON="$PWD/.venv/bin/python" bash synapse_imager/build-wheel.sh

# Inspect the current upstream selection without downloading an image.
python3 -m synapse_imager.build resolve --board orangepi5-plus

# Supply the exact wheel filename produced above. Use a fresh work directory.
# --python-tarball and --wheelhouse are optional; without them the image
# compiles CPython itself and pip downloads from PyPI inside the chroot.
python3 -m synapse_imager.build build --board orangepi5-plus \
  --wheel dist/synapse-imager/synapsefrc-2027.0.0a1-py3-none-any.whl \
  --python-tarball dist/synapse-python.tar.xz \
  --wheelhouse dist/wheelhouse \
  --work-dir /var/tmp/synapse-orangepi5-plus --output-dir dist/images

# Build the shared CPython once yourself (used by --python-tarball):
sudo bash synapse_imager/build-python.sh --board raspberrypi \
  --work-dir /var/tmp/synapse-python-build --output dist/synapse-python.tar.xz
```

Stop any Next.js development server before building the wheel. The UI build
uses the same `.next` directory. The builder refuses existing output files and
existing payload directories rather than mixing two runs. Each work directory
has an exclusive lock. The compressed upstream download is verified before use;
it is never modified. Scratch images and loop mounts are cleaned up on failure.
If the kernel refuses cleanup, the modifier preserves the working directory and
reports the loop device for recovery rather than deleting a mounted tree.

## Runtime and deployment

The image installs the current checkout's wheel, its static UI, native RobotPy
and OpenCV dependencies, SSH, mDNS and the `synapse-runtime.service` service.
No network downloads are required to start Synapse on first boot. Debian's
system Python is preserved. A checksum-pinned official CPython 3.12 release is
installed into `/opt/synapse-python` because the runtime's NumPy 1.26.4 pin
does not support Trixie's default Python 3.13. CI builds it once with
`build-python.sh` and unpacks the tarball into every image; a local build
without `--python-tarball` compiles it inside the image instead. Both paths use
`payload/build_cpython.sh`, which omits the test suite, the static libpython,
debug symbols and -O bytecode. The C toolchain is never installed for a prebuilt
interpreter. After a local compile, only the packages the build added are purged:
the Armbian base, explicitly installed packages and every Debian library that
the interpreter or the Python packages link against are kept, and a cleanup that
would remove anything else stops the build. Update `sources.json` when
qualifying a newer Python 3.12 security release.

Every network link is optional, so `systemd-networkd-wait-online` is capped at
20 seconds: a boot without Ethernet or DHCP no longer delays the runtime by the
default two minutes.

When Armbian schedules root filesystem expansion, the image waits for it
before generating SSH host keys or starting the vision runtime. The runtime
can start even if SSH host-key generation fails.

The application runs as `synapse`, with project files in
`/home/synapse/Synapse` and a virtual environment at `/home/synapse/.venv`.
These paths match the current installer, which preserves the image-owned service
when deploying with the `synapse` account. The initial project has no cameras
and team number zero. Set the team and camera configuration before robot use.
The default hostname is `synapse`, and the runtime serves its static UI at
`http://synapse.local:3000`. It also uses TCP 8765
for its WebSocket, TCP 8080 for its file server and UDP device discovery; consult
the runtime configuration before placing the device on a restricted network.

The image ships **known default credentials**, `root`/`root` and
`synapse`/`synapse`, like the roboRIO and other FRC coprocessor images, so no
keyboard or display is needed: Armbian's interactive first-login wizard and its
root console autologin are removed. SSH accepts both accounts. A coprocessor is
meant for a robot network, a team's workshop LAN or a direct cable, not the
Internet; change the passwords with `passwd` if it will be reachable from a
network you do not control. No SSH host key or machine ID is shipped: each
flashed card generates its own on first boot. The locale (`C.UTF-8`) and
timezone (UTC) are preset, so no setup prompt appears.

The device clock is UTC and is a placeholder, not the real time: a robot or
workshop network has no time source, so nothing sets it, and most boards have
no battery-backed clock fitted. `fake-hwclock` only resumes the last saved time
after a reboot. Armbian's `systemd-timesyncd` corrects it only if the device can
reach an Internet NTP server. Use a development installation that includes
this builder's image-service detection. Older clients try to recreate the service
and require administrator privileges. The service account is not a general sudo
administrator. Limited sudo permissions cover the runtime's
hostname, hosts-file, IP-address, reboot and service-restart operations.
The root-owned static-IP helper manages one Netplan file and restores it
if applying a change fails. DHCP and link-local addressing stay enabled.
Use `python -m synapse_installer deploy <device>` for ordinary project deployment;
`install` and `sync` are unnecessary for the preinstalled runtime. Additional
project dependencies still need to be installed into its virtual environment.

```sh
systemctl status synapse-runtime.service
journalctl -b -u synapse-runtime.service
sudo systemctl restart synapse-runtime.service
```

The builder retains Armbian's kernel, device trees, firmware, boot partitions,
UUID/PARTUUID references and first-boot filesystem expansion. It grows the final
root partition during the build for compile/install headroom, then shrinks only
that last partition back to its content plus a 256 MiB margin before compressing
(partition starts and UUIDs never move, so 8 GB SD cards/eMMC suffice and
flashing stays fast; Armbian's first boot still expands to the full card). MBR
tables stay MBR; only GPT images have their backup header moved. After the
shrink, free blocks are discarded with `fstrim` so deleted build files do not
bloat the compressed image. It does not flash
SPI, alter EEPROM/UEFI firmware, apply PhotonVision-specific optimizations, force
CPU affinity or install NPU SDKs. On Raspberry Pi, Armbian's boot-time bootloader
EEPROM updater (`rpi-eeprom-update.service`) is masked, so a device never
flashes its own EEPROM unattended; update it deliberately with
`sudo rpi-eeprom-update -a` or Raspberry Pi Imager.

Wi-Fi and Bluetooth are soft-blocked at boot on every board, because FRC robots
may carry no wireless device besides the robot radio. Drivers and firmware stay
installed: `sudo rfkill unblock wifi` (or `bluetooth`) turns a radio back on
until the next boot, and deleting `/etc/udev/rules.d/61-synapse-radios-off.rules`
stops the block at boot. `systemd-rfkill` is masked so a radio never comes back
on by itself after a reboot. On the Pi 4 and CM4, Bluetooth is also switched off
in `/boot/firmware/config.txt` (`dtoverlay=disable-bt`) because it shares the
header UART, so unblocking it has no effect there. All of this lives on the
flashed card: another OS on the same board uses its radios normally.

Root stays ext4 with Armbian's RAM logging and boot-time filesystem repair; it is
not read-only, so abrupt robot power-offs are recovered at the next boot.
Board-specific UART/PWM provisioning frees the Raspberry Pi Bluetooth UART and
analogue-audio PWM resources; see the hardware notes.
Q6A boot media and UFS conversion still require the board vendor's instructions.
Do not attach multiple clones with identical partition identifiers at once.

## Certificate security

See [the eMudhra response](SECURITY.md) for the current official tool versions,
trust-store policy, checks and remaining validation limits. Builds audit Python,
pip, Certifi and Bun trust, refresh installed image TLS packages through signed
distro repositories, and reject the two affected CA trust paths. Existing images
need to be rebuilt and reflashed.

## Verification and provenance

The builder verifies the upstream SHA256 and detached OpenPGP signature over
the compressed image before decompression. Signatures must validate against a
pinned, documented Armbian primary-key fingerprint in an isolated GnuPG keyring.
Missing, invalid, expired, revoked or unapproved signatures stop the build.
See [trust anchors](keys/README.md) for the key sources and fingerprints.

External mirrors are accepted only under HTTPS URL prefixes published by
[Armbian's mirror registry](https://dl.armbian.com/mirrors), fetched over HTTPS
for each preparation. Unlisted hosts and paths, HTTP downgrades, URL credentials
and path traversal are rejected. If the redirector's selected mirror is
unreachable, another registered HTTPS mirror is tried. Network policy still
applies; no proxy restrictions are bypassed. A mirror cannot authenticate a
modified image merely by supplying a matching checksum: the signature is also
required. This authenticates the base against Armbian's pinned key, not the
modified Synapse output or the security of every upstream component.

The wheel, the CPython archive and every wheelhouse wheel are checked again in
the target root against hashes recorded in the provenance. Debian apt retains
its signed repository verification. Python packages are binary-only and come
from official PyPI with TLS verification, either directly or through the
wheelhouse downloaded from it.

Each output has a checksum and provenance JSON recording the selected base URL,
Armbian/kernel release, base hash, signature URL/hash and signer fingerprints,
mirror-registry URL, wheel version/hash, CPython commit/hash, builder
commit and dirty status. The image retains that input metadata and installed
Debian/Python package inventories in `/usr/share/synapse-image`. Base resolution
and transitive apt/PyPI dependencies intentionally follow upstream updates;
these are traceable builds, not byte-for-byte reproducible builds.

```sh
.venv/bin/python -m pytest synapse_imager/tests -q
shellcheck synapse_imager/*.sh synapse_imager/payload/*.sh synapse_imager/payload/synapse-firstboot \
  synapse_imager/payload/synapse-usb-ethernet synapse_imager/payload/synapse-pwm-permissions
```

Chroot validation checks native imports, AprilTag dictionary support, packaged
UI assets, dependency consistency, enabled services and unit validity. It also
starts the default project as `synapse` and checks the dashboard, WebSocket
handshake and file-server HTTP endpoint before stopping the test process. It
cannot prove that an
image boots, USB/CSI cameras work, thermal limits are safe or storage expands on
real hardware. Before releasing a board image, boot it on that board and check
the default logins, unique SSH keys/machine ID, DHCP/mDNS, the runtime UI, an actual USB
camera, NetworkTables, deployment/restart, reboot and full storage expansion.
CSI support and hardware acceleration are not implied by an ARM64 image build.

## Official sources used

- [Synapse installation](https://danpeled.gitbook.io/synapse/getting-started/installing-software)
  and [custom hardware requirements](https://danpeled.gitbook.io/synapse/getting-started/hardware-selection/deploying-on-custom-hardware).
  Their [official documentation source](https://github.com/DanPeled/Synapse/tree/docs/docs/getting-started)
  was used where the website was unavailable. The current repository's dependency
  declarations take precedence over the older Python range in those pages.
- Armbian board pages: [Pi 4](https://armbian.com/boards/rpi4b),
  [Pi 5](https://armbian.com/boards/raspberrypi5),
  [Q6A](https://armbian.com/boards/radxa-dragon-q6a),
  [Q8B](https://armbian.com/boards/radxa-dragon-q8b),
  [Orange Pi 5](https://armbian.com/boards/orangepi5),
  [Orange Pi 5 Plus](https://armbian.com/boards/orangepi5-plus),
  [ROCK 5B](https://armbian.com/boards/rock-5b),
  [ROCK 5C](https://armbian.com/boards/rock-5c),
  [Cubie A5E](https://armbian.com/boards/radxa-cubie-a5e).
- [Armbian inventory generator](https://github.com/armbian/armbian.github.io/blob/main/scripts/generate-armbian-images-json.sh),
  [Pi 5 artifact reuse](https://github.com/armbian/armbian.github.io/blob/main/release-targets/reusable.yml),
  and [official board definitions](https://github.com/armbian/build/tree/main/config/boards).
- [PhotonVision image modifier](https://github.com/PhotonVision/photon-image-modifier)
  and the [requested fork](https://github.com/Another-Person1/photon-image-modifier)
  informed the whole-image/chroot/service approach. No PhotonVision installer or
  board-specific binary payload is copied or executed.
- [Official CPython source](https://github.com/python/cpython) and
  [NumPy 1.26.4](https://pypi.org/project/numpy/1.26.4/).
