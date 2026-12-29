# SPDX-FileCopyrightText: 2026 Dan Peled
#
# SPDX-License-Identifier: GPL-3.0-or-later
"""Cross-platform detection of direct USB/Ethernet links to a coprocessor.

Synapse images provide two kinds of direct link, and this module detects the
host side of both:

- USB-C Ethernet gadget (boards with a device-mode USB-C port): the image's
  configfs gadget gives the coprocessor 10.12.194.1/28 and runs a DHCP server
  on that link, so the host gets an address in 10.12.194.0/28 automatically.
  This is NOT link-local addressing.
- Direct Ethernet cable (any board): with no DHCP server, both ends pick an
  IPv4 link-local address (169.254.0.0/16); the image tries 169.254.194.1
  first on its built-in Ethernet.

Interfaces are enumerated with ``psutil`` (which supports Windows, macOS, and
Linux). The ``Platform`` class from ``synapse_core`` is used to make platform
decisions instead of ad-hoc ``os.name`` checks.
"""

from __future__ import annotations

import ipaddress
from dataclasses import dataclass
from typing import Dict, Iterable, List, Optional

import psutil
from synapse.hardware.metrics import Platform

LINK_LOCAL_NETWORK = ipaddress.IPv4Network("169.254.0.0/16")

# Subnet the Synapse image assigns to its USB-C Ethernet gadget
# (10.12.194.1/28 with a DHCP server on the link; see
# synapse_imager/payload/network/05-synapse-usb-gadget.network).
GADGET_NETWORK = ipaddress.IPv4Network("10.12.194.0/28")

# Interface name hints used only for labeling/diagnostics. Detection is based
# on the actual link-local address, not on the name.
USB_INTERFACE_HINTS = (
    "usb",
    "rndis",
    "ecm",
    "ncm",
    "enx",  # Linux USB Ethernet (MAC-based names)
    "ethernet",
)


@dataclass(frozen=True)
class DirectLinkInterface:
    """A host network interface that can reach a direct-connected device."""

    name: str
    address: str
    netmask: str
    isUsb: bool

    @property
    def network(self) -> ipaddress.IPv4Network:
        return ipaddress.IPv4Network(f"{self.address}/{self.netmask}", strict=False)


def _isLinkLocal(address: str) -> bool:
    try:
        return ipaddress.IPv4Address(address) in LINK_LOCAL_NETWORK
    except ipaddress.AddressValueError:
        return False


def _inNetwork(address: str, network: ipaddress.IPv4Network) -> bool:
    try:
        return ipaddress.IPv4Address(address) in network
    except ipaddress.AddressValueError:
        return False


def _isDirectLinkAddress(address: str) -> bool:
    """Whether an address belongs to a Synapse direct link.

    Direct links are either IPv4 link-local (direct Ethernet cable) or on the
    image's USB-C gadget subnet (10.12.194.0/28, served by DHCP on the link).
    """
    return _isLinkLocal(address) or _inNetwork(address, GADGET_NETWORK)


def _isUsbInterface(name: str, platform: type[Platform]) -> bool:
    """Best-effort classification, refined by OS-specific naming conventions."""
    lower = name.lower()
    if platform.isWindows():
        # Windows names USB adapters "Ethernet 2", "Local Area Connection", etc.
        return any(hint in lower for hint in ("ethernet", "usb", "rndis"))
    if platform.isMac():
        # macOS uses enX for all Ethernet; USB adapters also report as enX.
        return lower.startswith("en")
    return any(hint in lower for hint in USB_INTERFACE_HINTS)


def _iterAddresses() -> Iterable[tuple[str, str, str]]:
    """Yield (interface name, IPv4 address, netmask) from psutil."""
    for name, addresses in psutil.net_if_addrs().items():
        for address in addresses:
            # psutil uses a platform-specific constant for AF_INET; comparing
            # by name avoids importing socket constants that differ per OS.
            if getattr(address.family, "name", str(address.family)) == "AF_INET":
                netmask = address.netmask or "255.255.0.0"
                yield name, str(address.address), str(netmask)


def iterIPv4Interfaces() -> Iterable[tuple[str, str, str]]:
    """Yield (name, IPv4 address, netmask) for every non-loopback IPv4 interface.

    Discovery pings are sent out of every IPv4 interface, because a direct
    link (USB-C gadget at 10.12.194.0/28, or link-local direct Ethernet) has
    no default route on the host and would never see the global broadcast.
    """
    for name, address, netmask in _iterAddresses():
        if address.startswith("127."):
            continue
        yield name, address, netmask


def findDirectLinkInterfaces() -> List[DirectLinkInterface]:
    """Return host interfaces on a Synapse direct link.

    These have an IPv4 link-local address (direct Ethernet cable) or an
    address on the image's USB-C gadget subnet (10.12.194.0/28).
    """
    results: Dict[str, DirectLinkInterface] = {}
    for name, address, netmask in _iterAddresses():
        if not _isDirectLinkAddress(address):
            continue
        results[name] = DirectLinkInterface(
            name=name,
            address=address,
            netmask=netmask,
            isUsb=_isUsbInterface(name, Platform) or _inNetwork(address, GADGET_NETWORK),
        )
    return list(results.values())


def hasDirectLink() -> bool:
    """Whether any host interface is configured for direct-link networking."""
    return bool(findDirectLinkInterfaces())


def describeHostNetwork() -> str:
    """Return a short human-readable summary for diagnostics."""
    interfaces = findDirectLinkInterfaces()
    osName = Platform.getOSType().value
    if not interfaces:
        return f"{osName}: no direct-link interfaces detected"
    parts = [
        f"{item.name} ({item.address}, {'USB' if item.isUsb else 'Ethernet'})"
        for item in interfaces
    ]
    return f"{osName}: " + ", ".join(parts)


def pickPreferredInterface(
    interfaces: Optional[List[DirectLinkInterface]] = None,
) -> Optional[DirectLinkInterface]:
    """Prefer a USB interface, then any link-local interface."""
    candidates = interfaces if interfaces is not None else findDirectLinkInterfaces()
    for interface in candidates:
        if interface.isUsb:
            return interface
    return candidates[0] if candidates else None
