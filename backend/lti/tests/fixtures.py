"""
Shared signing fixtures for LTI tests.

A single implementation of the RSA keypair + JWKS + signed ``id_token``
factory used by every LTI test, mirroring the helpers in
``core/tests/utils/jwt_helper``. A lightweight fake-LMS service runs on
top of this same signing implementation so the pytest suite and the e2e
tooling stay in sync (single source of truth for signing).
"""

from datetime import datetime, timedelta, timezone

import jwt

from core.tests.utils.jwt_helper import generate_key_pair, key_id

LEARNER_ROLE = "http://purl.imsglobal.org/vocab/lis/v2/membership#Learner"

PRIVATE_KEY, PUBLIC_KEY = generate_key_pair()


def build_id_token(  # noqa: PLR0913  # pylint: disable=too-many-arguments
    *,
    issuer,
    audience,
    nonce,
    deployment_id,
    resource_link_id="resource-link-1",
    context_id="context-1",
    lti_role=LEARNER_ROLE,
    sub="lti-user-1",
    version="1.3.0",
    message_type="LtiResourceLinkRequest",
    exp_seconds=300,
    private_key=PRIVATE_KEY,
    public_key=PUBLIC_KEY,
    drop_claims=(),
    **extra_claims,
):
    """
    Build and RS256-sign an LTI 1.3 ``id_token`` for a resource-link launch.

    The header names the signing key the way the platform's JWKS publishes it,
    matching ``core.services.jwt_services.JWKSClient``'s lookup-by-``kid``.
    Callers can override any default and inject extra claims; ``exp``/``iat``
    are always derived from ``issuer``'s clock and ``exp_seconds`` (a negative
    value yields an already-expired token for expiry tests). ``drop_claims``
    removes claims, to test tokens that lack a required one.
    """
    now = datetime.now(tz=timezone.utc)
    payload = {
        "iss": issuer,
        "aud": audience,
        "sub": sub,
        "exp": now + timedelta(seconds=exp_seconds),
        "iat": now,
        "nonce": nonce,
        "https://purl.imsglobal.org/spec/lti/claim/deployment_id": deployment_id,
        "https://purl.imsglobal.org/spec/lti/claim/message_type": message_type,
        "https://purl.imsglobal.org/spec/lti/claim/version": version,
        "https://purl.imsglobal.org/spec/lti/claim/resource_link": {
            "id": resource_link_id,
        },
        "https://purl.imsglobal.org/spec/lti/claim/context": {"id": context_id},
        "https://purl.imsglobal.org/spec/lti/claim/roles": [lti_role],
        **extra_claims,
    }
    for name in drop_claims:
        del payload[name]
    return jwt.encode(
        payload,
        private_key,
        algorithm="RS256",
        headers={"kid": key_id(public_key)},
    )
