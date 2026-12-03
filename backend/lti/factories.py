"""
Factories for the LTI application.

Provides ``platform_entry`` / ``platform_from_entry`` helpers used by
``lti/tests/conftest.py`` to build the :class:`Platform` dataclass
configuration a test needs, plus :class:`LtiLinkFactory` (and its pending
trait) for the single model.
"""

import itertools
import json

from factory import Sequence, SubFactory, Trait
from factory.django import DjangoModelFactory

from core import factories as core_factories

from lti.enums import LtiLinkMode
from lti.models import LtiLink
from lti.platforms import SettingsPlatformProvider

# Unique numbering for generated platform keys / URLs across a test session.
_platform_counter = itertools.count()


def platform_entry(**overrides):
    """
    Return a JSON-dict describing an LTI platform (for ``LTI_PLATFORMS``).

    Produces a dict shaped exactly like the platform objects the
    :class:`lti.platforms.SettingsPlatformProvider` validates, so setting
    ``settings.LTI_PLATFORMS = json.dumps([platform_entry(...)])`` yields a
    provider that recognises this platform. Every generated field is unique
    per call so several platforms can be configured in one test.
    """
    number = next(_platform_counter)
    entry = {
        "key": f"platform-{number}",
        "name": f"Platform {number}",
        "issuer": f"https://lms-{number}.example.com",
        "client_id": f"client-{number}",
        "deployment_ids": ["deployment-3", "deployment-7"],
        "auth_login_url": f"https://lms-{number}.example.com/oidc/login",
        "auth_token_url": f"https://lms-{number}.example.com/oidc/token",
        "jwks_url": f"https://lms-{number}.example.com/oidc/jwks",
        "auto_match_user": False,
        "ghost_user_per_context": True,
        "service_account_email": "",
    }
    entry.update(overrides)
    return entry


def platform_from_entry(entry):
    """
    Build the :class:`Platform` dataclass for a ``platform_entry(...)`` dict.

    Wraps the entry through :class:`lti.platforms.SettingsPlatformProvider` so
    the same validation the provider performs is exercised, and returns the
    single :class:`Platform` it yields.
    """
    provider = SettingsPlatformProvider(raw=json.dumps([entry]))
    return provider.list_platforms()[0]


class LtiLinkFactory(DjangoModelFactory):
    """
    Factory for :class:`LtiLink`.

    Each generated row gets its own ``platform_key``/``deployment_id``/``resource_link_id``
    (via :class:`~factory.Sequence`) so the conditional unique constraint can
    never collide across rows. Tests that need a specific activity triple (to
    match a real launch) pass ``platform_key``/``deployment_id``/``resource_link_id``
    explicitly to the factory.
    """

    class Meta:
        model = LtiLink

    document = SubFactory(core_factories.DocumentFactory)
    created_by = SubFactory(core_factories.UserFactory)
    mode = LtiLinkMode.COLLABORATIVE
    source = "deep_link"
    is_active = True
    platform_key = Sequence(lambda n: f"lti-platform-{n}")
    deployment_id = Sequence(lambda n: f"deployment-{n}")
    resource_link_id = Sequence(lambda n: f"resource-link-{n}")
    context_title = "Context title"
    resource_link_title = "Resource link title"

    class Params:
        """Factory traits: ``pending`` produces a pending deep-linked row."""

        pending = Trait(resource_link_id=None)
