"""config_check: a generated change file checked against the project's device configs (no model)."""
import pytest

from navigator_engineer import config_check as C

OLD = """!Command: show running-config
version 10.4(5)
hostname LAB-CORE-{x}
feature interface-vlan
feature hsrp
vlan 3102
  name Mgmt
spanning-tree vlan 3102 priority 8192

interface Vlan3102
  description Mgmt
  no shutdown
  ip address 198.18.2.{ip}/24
  hsrp version 2
  hsrp 3102
    preempt
    ip 198.18.2.250
"""
NEW = """!Command: show running-config
version 10.4(5)
hostname LAB-SAN-NEX-{x}
feature interface-vlan
feature hsrp
vlan 3102
  name Mgmt_SAN
"""


@pytest.fixture
def devs(tmp_path):
    p = tmp_path / "JOB"
    (p / "CONFIG").mkdir(parents=True)
    for x, ip in (("A", 251), ("B", 252)):
        (p / "CONFIG" / f"core-{x}.txt").write_text(
            f"LAB-CORE-{x}# show run\nshow vlan\n" + OLD.format(x=x, ip=ip) + f"LAB-CORE-{x}# show clock\n12:00\n")
        (p / "CONFIG" / f"san-{x}.txt").write_text(NEW.format(x=x))
    (p / "OUT").mkdir()
    (p / "OUT" / "ignored.txt").write_text("hostname NOT-A-DEVICE\n")
    return C.load_sources(p)


def sec(host, body):
    return f"{'=' * 40}\n {host}\n{'=' * 40}\nconfigure terminal\n{body}\n"


GOOD = (sec("LAB-CORE-A", "no interface Vlan3102\nspanning-tree vlan 3102 priority 16384")
        + sec("LAB-CORE-B", "no interface Vlan3102\nspanning-tree vlan 3102 priority 20480")
        + sec("LAB-SAN-NEX-A", "spanning-tree vlan 3102 priority 4096\ninterface Vlan3102\n  no shutdown\n"
                               "  ip address 198.18.2.251/24\n  hsrp version 2\n  hsrp 3102\n    preempt\n"
                               "    priority 120\n    ip 198.18.2.250")
        + sec("LAB-SAN-NEX-B", "spanning-tree vlan 3102 priority 8192\ninterface Vlan3102\n  no shutdown\n"
                               "  ip address 198.18.2.252/24\n  hsrp version 2\n  hsrp 3102\n    preempt\n"
                               "    ip 198.18.2.250"))
EXPECT = {"hostnames": ["LAB-CORE-A", "LAB-CORE-B", "LAB-SAN-NEX-A", "LAB-SAN-NEX-B"], "keep_addresses": True,
          "root": {"vlans": [3102], "primary": ["LAB-SAN-NEX-A"], "secondary": ["LAB-SAN-NEX-B"]}}


def rules(res, level="fail"):
    return sorted({x["rule"] for x in res["findings"] if x["level"] == level})


def test_sources_come_from_captures_and_skip_out(devs):
    assert sorted(devs) == ["LAB-CORE-A", "LAB-CORE-B", "LAB-SAN-NEX-A", "LAB-SAN-NEX-B"]
    a = devs["LAB-CORE-A"]
    assert a.platform == "nxos" and a.stp == {3102: 8192} and a.vlans[3102] == "Mgmt"
    assert "show clock" not in a.config and "show vlan" not in a.config
    assert a.addresses() == {"198.18.2.251": "Vlan3102"}


def test_a_correct_move_passes(devs):
    res = C.check(GOOD, devs, EXPECT)
    assert res["status"] == "pass", C.report(res)


def test_the_demo2_mistakes_are_caught(devs):
    bad = (sec("LAB-CORE-A", "no interface Vlan3102") + sec("LAB-CORE-B", "no interface Vlan3102")
           + sec("SAN-NEX-A", "vlan 3102\n  name Other\n  spanning-tree priority 4096\n"
                              "spanning-tree vlan 3102 priority 120\ninterface Vlan3102\n"
                              "  ip address 198.18.2.251/24\n  standby 3102 ip 198.18.2.250\n  hsrp 3102\n"
                              "    ip 198.18.9.250"))
    res = C.check(bad, devs, EXPECT)
    msgs = "\n".join(x["message"] for x in res["findings"])
    assert rules(res) == ["expect", "header", "hsrp", "platform", "stp"], C.report(res)
    assert "use the hostname LAB-SAN-NEX-A" in msgs
    assert "multiple of 4096" in msgs and "is not NX-OS" in msgs
    assert "needs 'hsrp version 2'" in msgs and "outside 198.18.2.0/24" in msgs
    assert "'standby 3102 ip 198.18.2.250' is IOS" in msgs
    assert "renames 'Mgmt_SAN' to 'Other'" in msgs and "198.18.9.250 is in no source config" in msgs
    assert "no section for LAB-SAN-NEX-B" in msgs and "198.18.2.252 is configured nowhere" in msgs


def test_adding_before_removing_duplicates_the_address(devs):
    swapped = sec("LAB-SAN-NEX-A", "interface Vlan3102\n  ip address 198.18.2.251/24") + \
        sec("LAB-CORE-A", "no interface Vlan3102")
    res = C.check(swapped, devs)
    assert any(x["rule"] == "steps" and "198.18.2.251 is on LAB-CORE-A Vlan3102 and LAB-SAN-NEX-A Vlan3102"
                         in x["message"] for x in res["findings"]), C.report(res)


def test_root_needs_the_old_root_raised(devs):
    keep_old = GOOD.replace("priority 16384", "priority 8192").replace("priority 20480", "priority 8192")
    res = C.check(keep_old, devs, EXPECT)
    assert "should be the secondary root but has priority 8192" in C.report(res)


def test_a_note_in_the_header_still_finds_the_device(devs):
    res = C.check(sec("LAB-CORE-A (source)", "no interface Vlan3102"), devs)
    assert "use the hostname LAB-CORE-A" in C.report(res)


def test_no_sections(devs):
    with pytest.raises(C.CheckError, match="no device sections"):
        C.check("interface Vlan1\n", devs)
