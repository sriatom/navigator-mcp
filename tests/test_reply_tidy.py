"""navigator-reply tidy_reply: the replies a small local model wrote on 2026-12-13 show properly in chat."""
import importlib.util
import json
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location("navigator_reply", ROOT / "integrations/hermes/navigator-reply/__init__.py")
R = importlib.util.module_from_spec(spec)
spec.loader.exec_module(R)

TABLE = ("| Inventory | Devices Enabled | Credentials |\n|---|---|---|\n| EVPN_DCI_CVP | 0/0 | - |\n"
         "| EVPN_LAB | 22/23 | CLAB_DEFAULT, **9 PRODUCTION** |")


def test_envelope_with_markdown_table():
    raw = json.dumps({"action": "slack_response", "content": "[CHART] Here are your inventories:\n\n" + TABLE})
    out = R.tidy_reply(raw)
    assert out.startswith("Here are your inventories:") and "slack_response" not in out and "[CHART]" not in out
    assert "```\nInventory     Devices Enabled  Credentials" in out
    assert "\nEVPN_LAB      22/23            CLAB_DEFAULT, 9 PRODUCTION\n" in out and "**" not in out
    assert out.rstrip().endswith("```") and "|" not in out


def test_fence_label_and_box_table_kept():
    raw = "```text\nAvailable Inventories:\n┌──────┐\n│ PALAB1 │\n└──────┘\n```\nMost active: PALAB1"
    out = R.tidy_reply(raw)
    assert out.startswith("```\nAvailable Inventories:") and "┌──────┐" in out and "```text" not in out


def test_good_replies_untouched():
    for ok in ("All 11 inventories are listed.", "```\ncode\n```", '{"name": "x", "ip": "1.2.3.4"}',
               "Use `show ip bgp summary` here.", "a | b in text"):
        assert R.tidy_reply(ok) is None


def test_hook_combines_with_fake_result_strip():
    raw = json.dumps({"action": "slack_response", "content": "Done:\n" + TABLE})
    assert R.on_transform_llm_output(response_text=raw, session_id="s").startswith("Done:")
    assert R.on_transform_llm_output(response_text="plain answer", session_id="s") is None
