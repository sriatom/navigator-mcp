"""A slow prompt after SSH login (netmiko ReadTimeout, PAN-OS K4) is retried, then reported as a DeviceError,
never as a bare exception that skips a change's all-or-nothing handling."""
import pytest
from netmiko.exceptions import ReadTimeout

from rudder_devices import adapter_base
from rudder_devices.adapter_base import DeviceError, _netmiko_connect


class S:
    timeout, ssh_strict, known_hosts = 30, False, None


DEV, CRED = {"DEVICE_ADDR": "192.0.2.1"}, {"USERNAME": "u", "PASSWORD": "p"}


def _handler(fails):
    calls = []

    def connect(**params):
        calls.append(1)
        if len(calls) <= fails:
            raise ReadTimeout("Pattern not detected")
        return "conn"
    return connect, calls


def test_slow_prompt_retried(monkeypatch):
    connect, calls = _handler(fails=2)
    monkeypatch.setattr("netmiko.ConnectHandler", connect)
    monkeypatch.setattr(adapter_base, "_login_sleep", lambda s: None)
    assert _netmiko_connect(DEV, CRED, "paloalto_panos", S()) == "conn"
    assert len(calls) == 3


def test_slow_prompt_gives_device_error(monkeypatch):
    connect, calls = _handler(fails=99)
    monkeypatch.setattr("netmiko.ConnectHandler", connect)
    monkeypatch.setattr(adapter_base, "_login_sleep", lambda s: None)
    with pytest.raises(DeviceError) as e:
        _netmiko_connect(DEV, CRED, "paloalto_panos", S())
    assert e.value.kind == "timeout" and len(calls) == adapter_base.LOGIN_ATTEMPTS
