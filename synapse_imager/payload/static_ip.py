#!/usr/bin/python3 -I
# SPDX-License-Identifier: GPL-3.0-or-later

"""Manage the appliance's single secondary IPv4 address as root."""

import ipaddress
import re
import subprocess
import sys
import tempfile
from pathlib import Path

CONFIG = Path("/etc/netplan/90-synapse-static.yaml")


def configuration(args: list[str]) -> bytes | None:
    match args:
        case ["clear", interface]:
            cidr = None
        case ["set", interface, cidr]:
            pass
        case _:
            raise ValueError("Expected set INTERFACE IPv4/PREFIX or clear INTERFACE")

    if len(interface) > 15 or not re.fullmatch(
        r"(?:eth|en|usb|wl)[a-zA-Z0-9_-]+", interface
    ):
        raise ValueError("Invalid network interface")
    if cidr is None:
        return None
    address = ipaddress.IPv4Interface(cidr)
    if str(address) != cidr or address.network.prefixlen == 0:
        raise ValueError("Expected an IPv4 address with prefix length 1-32")
    ip = address.ip
    if ip.is_loopback or ip.is_multicast or ip.is_unspecified or ip.is_link_local or ip.is_reserved:
        raise ValueError("Invalid static IP")
    if address.network.prefixlen <= 30 and ip in (
        address.network.network_address,
        address.network.broadcast_address,
    ):
        raise ValueError("Expected a host address")
    return f"""network:
  version: 2
  ethernets:
    {interface}:
      dhcp4: true
      dhcp6: true
      link-local: [ipv4, ipv6]
      optional: true
      addresses: [{address}]
""".encode()


def replace_config(data: bytes | None) -> None:
    if data is None:
        CONFIG.unlink(missing_ok=True)
        return
    with tempfile.NamedTemporaryFile(dir=CONFIG.parent, delete=False) as stream:
        stream.write(data)
    Path(stream.name).replace(CONFIG)


def main(args: list[str]) -> None:
    import fcntl

    data = configuration(args)
    with open("/run/synapse-static-ip.lock", "a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        apply(data)


def apply(data: bytes | None) -> None:
    previous = CONFIG.read_bytes() if CONFIG.exists() else None
    replace_config(data)
    try:
        subprocess.run(["/usr/sbin/netplan", "apply"], check=True)
    except (OSError, subprocess.CalledProcessError):
        replace_config(previous)
        subprocess.run(["/usr/sbin/netplan", "apply"], check=False)
        raise


if __name__ == "__main__":
    main(sys.argv[1:])
