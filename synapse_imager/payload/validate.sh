#!/usr/bin/env bash
set -euo pipefail
cd /home/synapse/Synapse
runuser -u synapse -- /home/synapse/.venv/bin/python - <<'PY'
import importlib.util
from pathlib import Path
import cv2, cscore, ntcore, robotpy_apriltag, wpimath
from periphery import GPIO, SPI, PWM, Serial
from synapse.core.synapse import Synapse
spec = importlib.util.find_spec('synapse_ui')
assert spec and spec.origin, 'Packaged web UI not discoverable'
assert (Path(spec.origin).parent / 'dashboard.html').is_file(), 'Web UI not built'
assert cv2.aruco.getPredefinedDictionary(cv2.aruco.DICT_APRILTAG_36h11).bytesList.size
print('Synapse, native ARM64 vision dependencies, and packaged UI validated')
PY
# Re-check after install.sh removed the build toolchain: nothing Synapse
# needs may have gone with it.
/home/synapse/.venv/bin/python -m pip check
/home/synapse/.venv/bin/python /tmp/synapse-build/tls_policy.py audit --system
/opt/synapse-python/bin/python3.12 -c 'import ssl, sqlite3, bz2, lzma, zlib, ctypes, readline, venv'
python3 /tmp/synapse-build/runtime_libraries.py check /opt/synapse-python
test -x /usr/lib/systemd/systemd-networkd-wait-online
python3 /tmp/synapse-build/hardware.py validate
# Check the installed policy without changing the build host's network.
helper=/usr/lib/synapse-image/static-ip
test -x "$helper"
runuser -u synapse -- sudo -n -l "$helper" set eth0 10.12.34.11/24
runuser -u synapse -- sudo -n -l "$helper" clear eth0
netplan generate
# The direct-link drop-in in /etc/systemd/network targets this generated name.
test -f /run/systemd/network/10-netplan-zz-synapse-ethernet.network
grep -Eqx 'LinkLocalAddressing=(yes|ipv4)' /run/systemd/network/10-netplan-zz-synapse-ethernet.network
test -f /etc/systemd/network/10-netplan-zz-synapse-ethernet.network.d/50-synapse-direct-link.conf
/home/synapse/.venv/bin/python /tmp/synapse-build/smoke.py
systemctl is-enabled synapse-runtime.service synapse-firstboot.service ssh.service avahi-daemon.service synapse-usb-ethernet.service systemd-networkd.service
systemd-analyze verify /etc/systemd/system/synapse-runtime.service /etc/systemd/system/synapse-firstboot.service /etc/systemd/system/synapse-usb-ethernet.service
test ! -s /etc/machine-id
test ! -e /var/lib/synapse/identity-initialized
test -f /home/synapse/Synapse/config/settings.yml
test -f /etc/armbian-release
# Default credentials are set, and Armbian's interactive first-login wizard and
# its root console autologin are gone.
for account in root synapse; do
    [[ $(passwd -S "$account" | awk '{print $2}') == P ]] || { echo "No usable password for $account" >&2; exit 1; }
    # The documented password must be the one installed: hash it with the
    # stored hash's own settings (libcrypt via Perl handles yescrypt).
    hash=$(getent shadow "$account" | cut -d: -f2)
    [[ $(perl -e 'print crypt($ARGV[0], $ARGV[1])' "$account" "$hash") == "$hash" ]] || {
        echo "Default password for $account is not $account" >&2; exit 1;
    }
done
test ! -e /root/.not_logged_in_yet
test ! -e /etc/systemd/system/getty@.service.d/override.conf
test ! -e /etc/systemd/system/getty@tty1.service.d/override.conf
test ! -e /etc/systemd/system/serial-getty@.service.d/override.conf
test ! -e /etc/systemd/system/serial-getty@ttyGS0.service.d/override.conf
# The effective sshd configuration accepts the documented password logins.
# Host keys are generated per device at first boot, so test with a throwaway key.
sshd_check=$(mktemp -d)
ssh-keygen -q -t ed25519 -N '' -f "$sshd_check/key"
mkdir -p /run/sshd
sshd_effective=$(sshd -T -h "$sshd_check/key")
rm -rf -- "$sshd_check"
grep -qx 'permitrootlogin yes' <<< "$sshd_effective"
grep -qx 'passwordauthentication yes' <<< "$sshd_effective"
# Locale and timezone are preset instead of asked for at first login.
[[ $(cat /etc/default/locale) == LANG=C.UTF-8 ]]
[[ $(readlink /etc/localtime) == /usr/share/zoneinfo/Etc/UTC ]]
test -e /etc/localtime
[[ $(cat /etc/timezone) == Etc/UTC ]]
# No "cannot set locale" warning, independent of the build host's environment.
[[ -z $(env -i LANG=C.UTF-8 locale 2>&1 >/dev/null) ]]
command -v rfkill >/dev/null
