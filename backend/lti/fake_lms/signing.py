"""
Shared LTI signing helpers for the fake LMS.

The fake LMS signs ``id_token``s with the exact same code path as the pytest
fixtures so the e2e suite and the unit suite stay in lock-step. ``build_id_token``
is re-exported from ``lti.tests.fixtures`` — the single source of truth the
fixture's docstring names for the e2e wiring — which itself builds on
``core.tests.utils.jwt_helper`` for the platform keypair helpers.

This module exists so ``lti.fake_lms`` can generate a platform keypair and
sign tokens the same way the unit fixtures do, without reimplementing any of
the JWT/JWK logic.
"""

from core.tests.utils.jwt_helper import build_jwks, generate_key_pair

from lti.tests.fixtures import build_id_token

__all__ = ["build_id_token", "build_jwks", "generate_key_pair"]
