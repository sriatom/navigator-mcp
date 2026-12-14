"""A LOGIN credential made without its password (PENDING): valid to reference, refused when served, and no longer
pending once the host sets the password."""
from __future__ import annotations

import pytest
from test_p2 import cfg, run, vault_get, vault_mod_create_key  # noqa: F401  (fixtures and helpers)

from atlas_inventory import credentials, interview as iv, vault as vault_mod
from conftest import SECRET


def test_pending_login_needs_only_a_username(vault):  # noqa: F811
    vault_mod_create_key()
    did, pv = run("credential_new", {"TAG": "OFFLINE_ACME", "TYPE": "LOGIN", "USERNAME": "ops",
                                     "PENDING": "yes", "DESCRIPTION": "from an offline kit"})
    assert not pv["errors"], pv["errors"]
    iv.commit(cfg(), did, pv["commit_code"], host=True)
    assert "OFFLINE_ACME" in credentials.tags(vault / "CREDENTIALS.yml")
    with pytest.raises(vault_mod.VaultError, match="no password yet"):
        vault_get("OFFLINE_ACME")
    # a record may use it now
    did, pv = run("record_add", {"DEVICE_NAME": "LEAF77", "DEVICE_ADDR": "198.19.0.77", "OS": "arista_eos",
                                 "CREDENTIAL": "OFFLINE_ACME", "PRODUCTION": "no"}, inventory_name="FAB")
    assert not pv["errors"], pv["errors"]
    # the host sets the password: PENDING is cleared and the credential is served
    d = iv.start(cfg(), "credential_update", host=True, tag="OFFLINE_ACME")
    iv.set_secret(cfg(), d["id"], "LOGIN_PASSWORD", SECRET)
    pv = iv.preview(cfg(), d["id"], host=True)
    assert not pv["errors"] and any("PENDING cleared" in s for s in pv["summary"])
    iv.commit(cfg(), d["id"], pv["commit_code"], host=True)
    assert vault_get("OFFLINE_ACME") == {"USERNAME": "ops", "LOGIN_PASSWORD": SECRET}


def test_login_without_password_still_refused_when_not_pending(vault):  # noqa: F811
    with pytest.raises(iv.InterviewError, match="LOGIN_PASSWORD"):
        run("credential_new", {"TAG": "HALF", "TYPE": "LOGIN", "USERNAME": "ops"})
