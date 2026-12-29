# SPDX-License-Identifier: GPL-3.0-or-later

import subprocess
from unittest.mock import patch

import pytest

from synapse_imager.payload import static_ip


def test_static_ip_set_clear_and_rollback(tmp_path, monkeypatch):
    config = tmp_path / "90-synapse-static.yaml"
    monkeypatch.setattr(static_ip, "CONFIG", config)
    with patch.object(subprocess, "run") as run:
        static_ip.apply(static_ip.configuration(["set", "end0", "10.12.34.11/24"]))
        run.assert_called_once_with(["/usr/sbin/netplan", "apply"], check=True)
        original = config.read_bytes()
        assert b"end0:" in original
        assert b"addresses: [10.12.34.11/24]" in original
        assert b"dhcp4: true" in original
        assert b"link-local: [ipv4, ipv6]" in original
        assert b"optional: true" in original

        run.side_effect = [subprocess.CalledProcessError(1, "netplan"), None]
        with pytest.raises(subprocess.CalledProcessError):
            static_ip.apply(static_ip.configuration(["set", "eth0", "10.12.34.12/24"]))
        assert config.read_bytes() == original
        assert run.call_count == 3
        run.side_effect = None
        static_ip.apply(static_ip.configuration(["clear", "end0"]))
        assert not config.exists()


@pytest.mark.parametrize(
    "args",
    [
        ["apply"],
        ["clear", "lo"],
        ["clear", "eth0.extra"],
        ["set", "eth0", "10.12.34.11/33"],
        ["set", "eth0", "127.0.0.1/8"],
        ["set", "eth0", "10.12.34.11/24", "extra"],
    ],
)
def test_reject_invalid_static_ip_requests(args):
    with pytest.raises(ValueError):
        static_ip.configuration(args)
