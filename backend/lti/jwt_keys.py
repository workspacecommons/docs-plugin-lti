"""
LTI tool JWT signing key management.

Loads the tool's RSA private key from ``settings.LTI_TOOL_PRIVATE_KEY`` via
PyJWT's ``RSAAlgorithm``, and exposes the public JWK (for the JWKS endpoint,
for the JWKS endpoint) plus a stable ``kid`` derived from the key material (RFC 7638
thumbprint, the same scheme the rest of the project uses for its service
keys — see ``core.services.jwt_services``).

The key is validated at import time: the ``lti`` application is only
installed when Docs installs it, so a missing or malformed key in a deployed
environment fails fast at startup rather than on the first LTI request.
"""

import functools
import hashlib
import json

from django.conf import settings

import jwt

ALGORITHM = "RS256"

# JWK fields that belong to the private key and must never be published in
# the JWKS document.
_PRIVATE_FIELDS = frozenset(("d", "p", "q", "dp", "dq", "qi", "oth", "key_ops"))


class LTISigningKeyError(Exception):
    """Raised when the LTI tool signing key is missing or invalid."""


def _rsa_algorithm():
    """Return the PyJWT RS256 algorithm instance."""
    return jwt.get_algorithm_by_name(ALGORITHM)


@functools.cache
def _private_key():
    """
    Return the configured PEM private key, validated.

    The returned value is the raw PEM string, which is what ``jwt.encode``
    needs to sign LTI tokens (login/launch, deep-linking response).
    Validation happens here so a missing or malformed key surfaces as soon as
    the ``lti`` application starts, not on the first request that signs.
    """
    private_key = settings.LTI_TOOL_PRIVATE_KEY
    if not private_key:
        raise LTISigningKeyError(
            "LTI_TOOL_PRIVATE_KEY must be configured when LTI is enabled."
        )
    try:
        _rsa_algorithm().prepare_key(private_key)
    except (jwt.PyJWTError, TypeError, ValueError) as err:
        raise LTISigningKeyError(
            "LTI_TOOL_PRIVATE_KEY is not a valid RSA private key."
        ) from err
    return private_key


@functools.cache
def _public_jwk():
    """
    Return the public JWK of the configured key, as a dict.

    The private components of the key (d, p, q, ...) are stripped: this is
    the document advertised on the JWKS endpoint.
    """
    rsa = _rsa_algorithm()
    jwk = rsa.to_jwk(rsa.prepare_key(_private_key()), as_dict=True)
    return {k: v for k, v in jwk.items() if k not in _PRIVATE_FIELDS}


def get_private_key():
    """Return the PEM-encoded RSA private key used to sign LTI tokens."""
    return _private_key()


def get_jwk():
    """Return the public JWK of the signing key, for the JWKS document."""
    return _public_jwk()


def get_kid():
    """
    Return the stable identifier of the signing key.

    The kid is the RFC 7638 thumbprint of the public key: a content-addressed
    identifier that changes only when the key itself rotates, and that any
    JWKS consumer can recompute independently to match the header of our
    tokens.
    """
    jwk = _public_jwk()
    canonical = json.dumps(
        {"e": jwk["e"], "kty": "RSA", "n": jwk["n"]},
        sort_keys=True,
        separators=(",", ":"),
    )
    digest = hashlib.sha256(canonical.encode("utf-8")).digest()
    return jwt.utils.base64url_encode(digest).decode("ascii")


# Fail fast: validate the key the moment the module is imported. The ``lti``
# application is only loaded when Docs installs it, so this check
# runs on startup in exactly the configurations that need the key.
_ = _private_key()
