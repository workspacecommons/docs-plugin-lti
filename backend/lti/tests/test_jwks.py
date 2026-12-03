"""
Tests for the LTI tool JWKS endpoint (``GET /api/v1.0/lti/jwks/``).

Covers:

- the route is mounted under the API version prefix, reachable as
  ``/api/v1.0/lti/jwks/``;
- the response is an RFC 7517 JWKS document: a ``keys`` array whose single
  entry is the public RSA JWK (``kty``/``n``/``e``) with a stable ``kid``;
- the published public key actually verifies a token signed with
  ``LTI_TOOL_PRIVATE_KEY`` (the whole point of publishing the key) and the
  ``kid`` in the response matches the header of those tokens;
- the endpoint is intentionally unauthenticated (public), like every other
  JWKS in the project — consumers verifying our signatures must fetch the
  public key without credentials.
"""

import json

from django.urls import reverse

import jwt as pyjwt
import pytest
from rest_framework.test import APIClient

from lti import jwt_keys

pytestmark = pytest.mark.django_db


def _jwks_url():
    return reverse("lti:jwks")


def test_jwks_returns_a_single_public_rsa_jwk_with_stable_kid():
    """
    A GET returns an RFC 7517 JWKS with exactly one public RSA JWK and its
    ``kid`` set.
    """
    response = APIClient().get(_jwks_url())

    assert response.status_code == 200

    keys = response.json()["keys"]
    assert len(keys) == 1
    jwk = keys[0]

    assert jwk["kty"] == "RSA"
    assert set(jwk) >= {"kty", "n", "e", "kid"}
    # Private key components must never leak into the JWKS.
    assert not any(field in jwk for field in ("d", "p", "q", "dp", "dq", "qi", "oth"))
    assert jwk["kid"] == jwt_keys.get_kid()


def test_jwks_kid_is_stable_across_requests():
    """Repeated fetches return the same kid (content-addressed thumbprint)."""
    client = APIClient()
    first = client.get(_jwks_url()).json()["keys"][0]["kid"]
    second = client.get(_jwks_url()).json()["keys"][0]["kid"]

    assert first == second == jwt_keys.get_kid()


def test_jwks_key_verifies_a_tool_signed_token():
    """
    A token signed with the private key is verifiable with the JWKS.

    This is the practical guarantee an LMS relies on: fetch the JWKS, select
    the key by the token header's ``kid``, and verify the signature.
    """
    token = pyjwt.encode(
        {"sub": "test-sub"},
        jwt_keys.get_private_key(),
        algorithm="RS256",
        headers={"kid": jwt_keys.get_kid()},
    )
    header = pyjwt.get_unverified_header(token)
    assert header["kid"] == jwt_keys.get_kid()

    response = APIClient().get(_jwks_url())
    keys = response.json()["keys"]

    matched = [jwk for jwk in keys if jwk["kid"] == header["kid"]]
    assert len(matched) == 1

    public_key = pyjwt.algorithms.RSAAlgorithm.from_jwk(json.dumps(matched[0]))
    decoded = pyjwt.decode(token, key=public_key, algorithms=["RS256"])
    assert decoded["sub"] == "test-sub"


def test_jwks_is_public_and_unauthenticated():
    """No credentials are required to read the JWKS (public key material)."""
    client = APIClient()
    response = client.get(_jwks_url())

    assert response.status_code == 200
