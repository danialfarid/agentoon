"""Google SSO auto-join gating (the security-critical hd-claim rule)."""
from __future__ import annotations

from agentoon.planner.auth_api import google_auto_join_ok


def test_auto_join_requires_hd_and_verified_and_policy():
    assert google_auto_join_ok("acme.com", True, "auto_join") is True


def test_consumer_gmail_never_auto_joins():
    # no hd claim (personal Gmail) -> never auto-join a corporate team
    assert google_auto_join_ok(None, True, "auto_join") is False
    assert google_auto_join_ok("", True, "auto_join") is False


def test_unverified_email_blocked():
    assert google_auto_join_ok("acme.com", False, "auto_join") is False


def test_offer_policy_does_not_auto_join():
    assert google_auto_join_ok("acme.com", True, "offer") is False
