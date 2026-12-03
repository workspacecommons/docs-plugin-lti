"""
Tests for ``lti/jwt_keys.py``.

Covers key loading (happy path + failure paths when the key is missing or
malformed), the public-JWK shape, the stability of the ``kid``, and the
ability to actually sign a token with the configured private key.
"""

import hashlib
import json

from django.conf import settings

import jwt as pyjwt
import pytest

from lti import jwt_keys
from lti.jwt_keys import LTISigningKeyError

# The tests below poke at the module's private cached accessors
# (``_private_key`` / ``_public_jwk``) so they can simulate a missing or
# malformed key; the fixtures/truths under test are intentionally private.
# pylint: disable=protected-access


@pytest.fixture(autouse=True)
def _clear_key_caches():
    """
    Start (and end) each test with fresh key caches.

    ``functools.cache`` on ``jwt_keys._private_key`` / ``_public_jwk`` holds a
    single value captured from ``settings.LTI_TOOL_PRIVATE_KEY`` on first use;
    tests that mutate the setting must see a fresh read, not a stale cache
    entry from a sibling test.
    """
    jwt_keys._private_key.cache_clear()
    jwt_keys._public_jwk.cache_clear()
    yield
    jwt_keys._private_key.cache_clear()
    jwt_keys._public_jwk.cache_clear()


def test_private_key_matches_settings():
    """get_private_key() returns the configured PEM key."""
    assert jwt_keys.get_private_key() == settings.LTI_TOOL_PRIVATE_KEY


def test_jwk_exposes_only_public_fields():
    """The public JWK must not leak private key components."""
    jwk = jwt_keys.get_jwk()
    assert jwk["kty"] == "RSA"
    assert set(jwk) == {"kty", "n", "e"}
    assert not any(
        field in jwk for field in ("d", "p", "q", "dp", "dq", "qi", "oth", "key_ops")
    )


def test_kid_is_stable_across_calls():
    """Repeated calls must return the same kid (content-addressed)."""
    assert jwt_keys.get_kid() == jwt_keys.get_kid()


def test_kid_is_rfc7638_thumbprint_of_jwk():
    """The kid is independently derivable from the public key components."""
    jwk = jwt_keys.get_jwk()
    canonical = json.dumps(
        {"e": jwk["e"], "kty": "RSA", "n": jwk["n"]},
        sort_keys=True,
        separators=(",", ":"),
    )
    digest = hashlib.sha256(canonical.encode("utf-8")).digest()
    expected = pyjwt.utils.base64url_encode(digest).decode("ascii")
    assert jwt_keys.get_kid() == expected


def test_missing_key_raises(settings):  # pylint: disable=redefined-outer-name
    """A missing LTI_TOOL_PRIVATE_KEY must raise (fail fast at startup)."""
    settings.LTI_TOOL_PRIVATE_KEY = None
    with pytest.raises(LTISigningKeyError, match="must be configured"):
        jwt_keys._private_key()


def test_empty_key_raises(settings):  # pylint: disable=redefined-outer-name
    """An empty LTI_TOOL_PRIVATE_KEY value must also be treated as missing."""
    settings.LTI_TOOL_PRIVATE_KEY = ""
    with pytest.raises(LTISigningKeyError, match="must be configured"):
        jwt_keys._private_key()


def test_malformed_key_raises(settings):  # pylint: disable=redefined-outer-name
    """A non-PEM value for LTI_TOOL_PRIVATE_KEY must be rejected."""
    settings.LTI_TOOL_PRIVATE_KEY = "not a PEM private key"
    with pytest.raises(LTISigningKeyError, match="not a valid RSA private key"):
        jwt_keys._private_key()


def test_can_sign_token_with_key():
    """The private key must actually be able to sign an RS256 JWT."""
    token = pyjwt.encode(
        {"sub": "test"},
        jwt_keys.get_private_key(),
        algorithm="RS256",
    )
    assert token
    header = pyjwt.get_unverified_header(token)
    assert header["alg"] == "RS256"
