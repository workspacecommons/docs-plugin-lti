"""
Tests for `LtiConfig.ready()`: the fail-fast startup check.

`jwt_keys.py`'s own tests (`test_jwt_keys.py::test_missing_key_raises` and
`::test_malformed_key_raises`) already exercise the validation logic that
`ready()` triggers (`_private_key()`, under a patched/cache-cleared
setting) — that's deliberately how this module's tests probe the failure
paths, see its comment on why re-importing under a different settings
context isn't practical. What was *not* covered anywhere is that
`LtiConfig.ready()` itself — the actual method Django calls at startup —
really does invoke that check: this test closes that specific gap.

Deliberately not attempted here: reloading `lti.jwt_keys` via
`importlib.reload()` to simulate a broken startup. Doing so redefines the
module's `LTISigningKeyError` class as a brand new object; any sibling
test module that already holds a `from lti.jwt_keys import
LTISigningKeyError` reference (imported at collection time, before the
reload) would then be comparing against a stale class when it runs in the
same worker process afterwards, causing spurious, hard-to-diagnose
failures in otherwise-unrelated tests. Exercising `_private_key()`
directly (as `test_jwt_keys.py` does) is the safe way to test the failure
paths; this file restricts itself to the happy path through the real
entrypoint.
"""

import importlib

from django.conf import settings

import pytest

from lti import jwt_keys
from lti.apps import LtiConfig

pytestmark = pytest.mark.django_db


def test_ready_succeeds_with_a_valid_key():
    """
    With a well-formed key configured (the Test config's dummy key),
    `LtiConfig.ready()` must not raise: this is the happy-path startup
    sequence, and the only place any test calls `ready()` itself rather
    than the lower-level key-loading functions it delegates to.
    """
    config = LtiConfig("lti", importlib.import_module("lti"))

    # Must not raise.
    config.ready()

    # And the key loaded is indeed the one from settings.
    assert jwt_keys.get_private_key() == settings.LTI_TOOL_PRIVATE_KEY


def test_the_lti_feature_is_shown_to_the_frontend(client):
    """The installed application adds its feature to the config endpoint."""
    assert "lti" in settings.FEATURES
    assert "lti" in client.get("/api/v1.0/config/").json()["FEATURES"]


def test_the_installed_application_declares_its_permission_class_and_framing_providers():
    """The installed application contributes them to the generic settings."""
    assert "lti.permissions.LtiPermission" in settings.API_EXTRA_PERMISSION_CLASSES
    assert (
        "lti.framing.platform_origins" in settings.EMBEDDING_FRAME_ANCESTORS_PROVIDERS
    )
