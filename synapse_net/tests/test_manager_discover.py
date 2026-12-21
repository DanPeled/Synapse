# SPDX-FileCopyrightText: 2026 Dan Peled
#
# SPDX-License-Identifier: GPL-3.0-or-later

"""Tests for the direct-link-aware UDP discovery responder."""

from unittest.mock import patch

from synapse_net.manager_discover import chooseReplyAddress


def test_choose_reply_address_prefers_link_local_on_direct_link():
    addresses = ["10.0.0.5", "169.254.2.10"]
    with patch("synapse_net.manager_discover.getIP", return_value="10.0.0.5"):
        assert chooseReplyAddress("169.254.2.100", addresses) == "169.254.2.10"


def test_choose_reply_address_prefers_same_subnet():
    addresses = ["10.0.0.5", "192.168.1.10"]
    with patch("synapse_net.manager_discover.getIP", return_value="10.0.0.5"):
        assert chooseReplyAddress("192.168.1.20", addresses) == "192.168.1.10"


def test_choose_reply_address_falls_back_to_getip():
    with patch("synapse_net.manager_discover.getIP", return_value="10.0.0.5"):
        assert chooseReplyAddress("", ["10.0.0.5"]) == "10.0.0.5"


def test_build_response_includes_all_addresses():
    from synapse_net.manager_discover import UDPDeviceResponder

    with (
        patch("synapse_net.manager_discover.socket.socket"),
        patch(
            "synapse_net.manager_discover._localIPv4Addresses",
            return_value=["10.0.0.5", "169.254.2.10"],
        ),
        patch("synapse_net.manager_discover.getIP", return_value="10.0.0.5"),
    ):
        responder = UDPDeviceResponder("robot", "pi", 1234, "1.0")
        response = responder.buildResponse("169.254.2.100")

    assert response["ip"] == "169.254.2.10"
    assert response["addresses"] == ["10.0.0.5", "169.254.2.10"]
    assert response["nickname"] == "robot"
    assert response["directLink"] is True


def test_choose_reply_address_prefers_gadget_subnet_address():
    # The USB-C gadget link is 10.12.194.0/28 (not link-local): a reply to a
    # host on that link must use the device's 10.12.194.1.
    addresses = ["10.0.0.5", "10.12.194.1"]
    with patch("synapse_net.manager_discover.getIP", return_value="10.0.0.5"):
        assert chooseReplyAddress("10.12.194.6", addresses) == "10.12.194.1"


def test_build_response_advertises_gadget_address():
    from synapse_net.manager_discover import UDPDeviceResponder

    with (
        patch("synapse_net.manager_discover.socket.socket"),
        patch(
            "synapse_net.manager_discover._localIPv4Addresses",
            return_value=["10.0.0.5", "10.12.194.1"],
        ),
        patch("synapse_net.manager_discover.getIP", return_value="10.0.0.5"),
    ):
        responder = UDPDeviceResponder("robot", "pi", 1234, "1.0")
        response = responder.buildResponse("10.12.194.6")
        lan_response = responder.buildResponse("10.0.0.20")

    assert response["ip"] == "10.12.194.1"
    assert response["addresses"] == ["10.0.0.5", "10.12.194.1"]
    assert response["directLink"] is True
    assert lan_response["ip"] == "10.0.0.5"
    assert lan_response["directLink"] is False


def test_build_response_direct_ethernet_link_local():
    # Direct Ethernet fallback: the image tries 169.254.194.1 first on its
    # built-in Ethernet; a reply to a link-local host uses that address.
    from synapse_net.manager_discover import UDPDeviceResponder

    with (
        patch("synapse_net.manager_discover.socket.socket"),
        patch(
            "synapse_net.manager_discover._localIPv4Addresses",
            return_value=["10.0.0.5", "169.254.194.1"],
        ),
        patch("synapse_net.manager_discover.getIP", return_value="10.0.0.5"),
    ):
        responder = UDPDeviceResponder("robot", "pi", 1234, "1.0")
        response = responder.buildResponse("169.254.7.7")

    assert response["ip"] == "169.254.194.1"
    assert "169.254.194.1" in response["addresses"]
    assert response["directLink"] is True


def test_build_response_direct_link_false_on_robot_network():
    # A board that supports a USB gadget is NOT a direct link when the ping
    # arrives over the robot/field network.
    from synapse_net.manager_discover import UDPDeviceResponder

    with (
        patch("synapse_net.manager_discover.socket.socket"),
        patch(
            "synapse_net.manager_discover._localIPv4Addresses",
            return_value=["10.0.0.5", "10.12.194.1"],
        ),
        patch("synapse_net.manager_discover.getIP", return_value="10.0.0.5"),
    ):
        responder = UDPDeviceResponder("robot", "pi", 1234, "1.0")
        response = responder.buildResponse("192.168.1.20")

    assert response["ip"] == "10.0.0.5"
    assert response["directLink"] is False
