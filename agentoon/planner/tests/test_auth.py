"""Password hashing + token helpers."""
from __future__ import annotations

from agentoon.planner.services.auth import (
    hash_password,
    new_csrf_token,
    new_session_token,
    token_hash,
    verify_password,
)


def test_password_roundtrip():
    h = hash_password("correct horse battery staple")
    assert h.startswith("scrypt$")
    assert verify_password("correct horse battery staple", h) is True
    assert verify_password("wrong", h) is False


def test_password_salts_differ():
    assert hash_password("same") != hash_password("same")  # random salt


def test_verify_handles_garbage():
    assert verify_password("x", None) is False
    assert verify_password("x", "not-a-hash") is False


def test_token_hash_is_sha256_hex():
    tok = new_session_token()
    th = token_hash(tok)
    assert len(th) == 64 and th == token_hash(tok)
    assert new_csrf_token() != new_csrf_token()
