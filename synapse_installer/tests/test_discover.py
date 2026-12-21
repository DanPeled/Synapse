# SPDX-FileCopyrightText: 2026 Dan Peled
#
# SPDX-License-Identifier: GPL-3.0-or-later

import itertools
import json
import socket

import synapse_installer.discover as discover_mod
from synapse_installer.discover import _parseResponse, discoverDevices


def _noDirectLinks(monkeypatch):
    monkeypatch.setattr(discover_mod, "iterIPv4Interfaces", lambda: [])


def test_parse_response_valid():
    payload = json.dumps(
        {
            "ip": "10.0.0.5",
            "hostname": "robot",
            "nickname": "shooter",
            "username": "pi",
            "version": "1.2.3",
            "team_number": 1234,
        }
    ).encode()

    device = _parseResponse(payload, ("10.0.0.5", 45454))

    assert device is not None
    assert device.nickname == "shooter"
    assert device.hostname == "robot"
    assert device.ip == "10.0.0.5"
    assert device.username == "pi"
    assert device.version == "1.2.3"
    assert device.teamNumber == 1234


def test_parse_response_uses_sender_ip():
    payload = json.dumps({"hostname": "robot"}).encode()

    device = _parseResponse(payload, ("10.0.0.9", 45454))

    assert device is not None
    assert device.ip == "10.0.0.9"
    assert device.nickname == "robot"


def test_parse_response_invalid_json():
    assert _parseResponse(b"not json", ("10.0.0.5", 45454)) is None


def test_parse_response_non_dict():
    assert _parseResponse(b"[]", ("10.0.0.5", 45454)) is None


def test_parse_response_invalid_ip():
    payload = json.dumps({"ip": "not-an-ip"}).encode()

    assert _parseResponse(payload, ("10.0.0.5", 45454)) is None


def test_parse_response_bad_team_number():
    payload = json.dumps({"ip": "10.0.0.5", "team_number": "nope"}).encode()

    device = _parseResponse(payload, ("10.0.0.5", 45454))

    assert device is not None
    assert device.teamNumber == 0


class FakeSocket:
    def __init__(self, responses):
        self.responses = list(responses)
        self.sent = []
        self.closed = False
        self.options = []

    def setsockopt(self, *args):
        self.options.append(args)

    def settimeout(self, timeout):
        self.timeout = timeout

    def bind(self, address):
        self.bound = address

    def sendto(self, data, address):
        self.sent.append((data, address))

    def recvfrom(self, size):
        if self.responses:
            return self.responses.pop(0)
        raise socket.timeout

    def close(self):
        self.closed = True


def test_discover_devices(monkeypatch):
    _noDirectLinks(monkeypatch)
    response = json.dumps(
        {"ip": "10.0.0.5", "hostname": "robot", "nickname": "robot"}
    ).encode()
    fake = FakeSocket([(response, ("10.0.0.5", 45454))])

    monkeypatch.setattr(discover_mod.socket, "socket", lambda *a, **k: fake)
    counter = itertools.count(0, 0.1)
    monkeypatch.setattr(discover_mod.time, "monotonic", lambda: next(counter))

    devices = discoverDevices(timeout=2.0)

    assert len(devices) == 1
    assert devices[0].ip == "10.0.0.5"
    assert fake.sent == [(b"PING_DISCOVERY", ("255.255.255.255", 45454))]
    assert fake.closed is True


def test_discover_devices_deduplicates(monkeypatch):
    _noDirectLinks(monkeypatch)
    response = json.dumps({"ip": "10.0.0.5", "nickname": "robot"}).encode()
    fake = FakeSocket(
        [
            (response, ("10.0.0.5", 45454)),
            (response, ("10.0.0.5", 45454)),
        ]
    )

    monkeypatch.setattr(discover_mod.socket, "socket", lambda *a, **k: fake)
    counter = itertools.count(0, 0.1)
    monkeypatch.setattr(discover_mod.time, "monotonic", lambda: next(counter))

    assert len(discoverDevices(timeout=2.0)) == 1


def test_discover_devices_send_failure(monkeypatch):
    _noDirectLinks(monkeypatch)

    class FailingSocket(FakeSocket):
        def sendto(self, data, address):
            raise OSError("network down")

    fake = FailingSocket([])

    monkeypatch.setattr(discover_mod.socket, "socket", lambda *a, **k: fake)

    assert discoverDevices() == []
    assert fake.closed is True


def test_parse_response_link_local_uses_source_ip():
    payload = json.dumps(
        {
            "ip": "10.0.0.5",
            "addresses": ["10.0.0.5", "169.254.2.10"],
            "hostname": "robot",
            "directLink": True,
        }
    ).encode()

    device = _parseResponse(payload, ("169.254.2.10", 45454))

    assert device is not None
    assert device.ip == "169.254.2.10"
    assert device.isDirectLink is True
    assert device.addresses == ["10.0.0.5", "169.254.2.10"]


def test_parse_response_prefers_same_subnet_address():
    payload = json.dumps(
        {
            "ip": "10.72.176.5",
            "addresses": ["10.72.176.5", "192.168.1.10"],
            "hostname": "robot",
        }
    ).encode()

    device = _parseResponse(payload, ("192.168.1.20", 45454))

    assert device is not None
    assert device.ip == "192.168.1.10"


def test_discover_devices_broadcasts_on_direct_links(monkeypatch):
    # Every IPv4 interface gets a bound socket with a subnet-directed
    # broadcast: the link-local direct-Ethernet interface AND the USB-C
    # gadget interface (10.12.194.0/28), which is not link-local.
    monkeypatch.setattr(
        discover_mod,
        "iterIPv4Interfaces",
        lambda: [
            ("eth0", "192.168.1.50", "255.255.255.0"),
            ("usb0", "169.254.2.100", "255.255.0.0"),
            ("rndis0", "10.12.194.6", "255.255.255.240"),
        ],
    )
    fake = FakeSocket([])

    monkeypatch.setattr(discover_mod.socket, "socket", lambda *a, **k: fake)
    counter = itertools.count(0, 0.1)
    monkeypatch.setattr(discover_mod.time, "monotonic", lambda: next(counter))

    discoverDevices(timeout=2.0)

    assert (b"PING_DISCOVERY", ("255.255.255.255", 45454)) in fake.sent
    assert (b"PING_DISCOVERY", ("192.168.1.255", 45454)) in fake.sent
    assert (b"PING_DISCOVERY", ("169.254.255.255", 45454)) in fake.sent
    assert (b"PING_DISCOVERY", ("10.12.194.15", 45454)) in fake.sent


def test_parse_response_picks_gadget_address_matching_reply_source():
    # The USB-C gadget link is 10.12.194.0/28 (not link-local): the reply
    # comes from the device's 10.12.194.1 and the installer must pick that
    # address out of the advertised list.
    payload = json.dumps(
        {
            "ip": "10.72.176.5",
            "addresses": ["10.72.176.5", "192.168.1.10", "10.12.194.1"],
            "hostname": "robot",
            "directLink": True,
        }
    ).encode()

    device = _parseResponse(payload, ("10.12.194.1", 45454))

    assert device is not None
    assert device.ip == "10.12.194.1"
    assert device.isDirectLink is True
    assert "10.12.194.1" in device.addresses


def test_parse_response_prefers_exact_reply_source_over_same_16():
    # Two advertised addresses share the /16 with the reply source; the exact
    # one (the gadget address) must win.
    payload = json.dumps(
        {
            "ip": "10.12.34.5",
            "addresses": ["10.12.34.5", "10.12.194.1"],
            "hostname": "robot",
        }
    ).encode()

    device = _parseResponse(payload, ("10.12.194.1", 45454))

    assert device is not None
    assert device.ip == "10.12.194.1"


def test_parse_response_direct_ethernet_link_local_fallback():
    # Direct Ethernet with no DHCP server: the image tries 169.254.194.1
    # first on its built-in Ethernet, and the reply source is link-local.
    payload = json.dumps(
        {
            "ip": "10.0.0.5",
            "addresses": ["10.0.0.5", "169.254.194.1"],
            "hostname": "robot",
            "directLink": True,
        }
    ).encode()

    device = _parseResponse(payload, ("169.254.194.1", 45454))

    assert device is not None
    assert device.ip == "169.254.194.1"
    assert device.isDirectLink is True


def test_discover_devices_skips_interfaces_that_fail_to_bind(monkeypatch):
    # A stale interface address can make bind() raise OSError; discovery must
    # skip that target (and close the half-made socket) and still use the
    # remaining interfaces.
    monkeypatch.setattr(
        discover_mod,
        "iterIPv4Interfaces",
        lambda: [
            ("bad0", "10.99.99.1", "255.255.255.0"),
            ("usb0", "10.12.194.6", "255.255.255.240"),
        ],
    )
    response = json.dumps(
        {"ip": "10.12.194.1", "addresses": ["10.12.194.1"], "nickname": "robot"}
    ).encode()

    class Sock(FakeSocket):
        def bind(self, address):
            if address[0] == "10.99.99.1":
                raise OSError(10049, "The specified address is not valid")
            super().bind(address)

    made = []

    def factory(*a, **k):
        sock = Sock([(response, ("10.12.194.1", 45454))])
        made.append(sock)
        return sock

    monkeypatch.setattr(discover_mod.socket, "socket", factory)
    counter = itertools.count(0, 0.1)
    monkeypatch.setattr(discover_mod.time, "monotonic", lambda: next(counter))

    devices = discoverDevices(timeout=2.0)

    assert len(devices) == 1
    assert devices[0].ip == "10.12.194.1"
    sent = [target for sock in made for (_data, target) in sock.sent]
    assert ("10.12.194.15", 45454) in sent
    assert ("10.99.99.255", 45454) not in sent
    bad = [sock for sock in made if sock.sent == [] and sock.closed]
    assert bad, "the socket that failed to bind must be closed"


def test_discover_devices_survives_connection_reset(monkeypatch):
    # Windows raises ConnectionResetError (WSAECONNRESET, an OSError that is
    # not socket.timeout) on a UDP socket after an ICMP port-unreachable;
    # discovery must keep listening and still return the device.
    _noDirectLinks(monkeypatch)
    response = json.dumps({"ip": "10.0.0.5", "nickname": "robot"}).encode()

    class ResetSocket(FakeSocket):
        reset_done = False

        def recvfrom(self, size):
            if not self.reset_done:
                self.reset_done = True
                raise ConnectionResetError(10054, "An existing connection was forcibly closed")
            return super().recvfrom(size)

    fake = ResetSocket([(response, ("10.0.0.5", 45454))])
    monkeypatch.setattr(discover_mod.socket, "socket", lambda *a, **k: fake)
    counter = itertools.count(0, 0.1)
    monkeypatch.setattr(discover_mod.time, "monotonic", lambda: next(counter))

    devices = discoverDevices(timeout=2.0)

    assert len(devices) == 1
    assert devices[0].ip == "10.0.0.5"
