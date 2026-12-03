"""
Tests of the configuration of the LTI application (``lti.conf.configure``),
which Docs calls when it installs it as a third-party application.

``configure`` is exercised on a fake configuration class, whose lists it
edits in place, rather than on the global settings the other tests run with.
"""

from unittest import mock

from django.conf import settings
from django.core.exceptions import ImproperlyConfigured

import pytest

from impress.settings import Base
from lti import conf
from lti.apps import LtiConfig

GHOST_SUB_SECRET = "a-ghost-sub-secret-long-enough-for-the-check"
CONTEXT_MIDDLEWARE = "lti.middleware.LtiContextMiddleware"


def _configuration():
    """Return a fake Docs configuration class."""
    return type(
        "Configuration",
        (),
        {
            "MIDDLEWARE": list(Base.MIDDLEWARE),
            "REST_FRAMEWORK": {"DEFAULT_THROTTLE_RATES": {}},
        },
    )


def test_configure_adds_the_settings_rates_and_middleware(monkeypatch):
    """
    The settings of the application are read from the environment, its rate
    limits and middleware added, and its middleware registered once.
    """
    monkeypatch.setenv("LTI_GHOST_SUB_SECRET", GHOST_SUB_SECRET)
    monkeypatch.setenv("LTI_LAUNCH_THROTTLE_RATE", "5/minute")
    configuration = _configuration()

    conf.configure(configuration)
    conf.configure(configuration)

    # pylint: disable=no-member
    assert configuration.LTI_GHOST_SUB_SECRET == GHOST_SUB_SECRET
    assert configuration.LTI_PENDING_LINK_TTL_DAYS == 30
    assert configuration.LTI_PLATFORMS is None
    # pylint: enable=no-member
    assert configuration.REST_FRAMEWORK["DEFAULT_THROTTLE_RATES"] == {
        "lti_launch": "5/minute",
        "lti_deep_link": "60/minute",
    }
    assert configuration.MIDDLEWARE.count(CONTEXT_MIDDLEWARE) == 1


@pytest.mark.parametrize(
    "secret",
    [None, "x" * 39, "short", "é" * 40],
    ids=["missing", "39-chars", "short", "not-ascii"],
)
def test_configure_requires_a_40_ascii_characters_ghost_secret(monkeypatch, secret):
    """The ghost sub secret must be at least 40 ASCII characters."""
    if secret is None:
        monkeypatch.delenv("LTI_GHOST_SUB_SECRET", raising=False)
        monkeypatch.delenv("LTI_GHOST_SUB_SECRET_FILE", raising=False)
    else:
        monkeypatch.setenv("LTI_GHOST_SUB_SECRET", secret)

    with pytest.raises(ValueError, match="LTI_GHOST_SUB_SECRET"):
        conf.configure(_configuration())

    monkeypatch.setenv("LTI_GHOST_SUB_SECRET", "x" * 40)
    conf.configure(_configuration())


def test_the_installed_configuration_is_wired():
    """The settings Docs runs with, the application installed, are wired."""
    assert "lti" in settings.INSTALLED_APPS
    assert CONTEXT_MIDDLEWARE in settings.MIDDLEWARE
    assert CONTEXT_MIDDLEWARE not in Base.MIDDLEWARE


def test_ready_builds_the_platform_provider():
    """A malformed platform configuration fails at startup, not on a launch."""
    app_config = LtiConfig("lti", __import__("lti"))
    with mock.patch(
        "lti.platforms.get_platform_provider",
        side_effect=ImproperlyConfigured("boom"),
    ):
        with pytest.raises(ImproperlyConfigured, match="boom"):
            app_config.ready()
