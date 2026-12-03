"""
Shared pytest fixtures for the LTI test suite.

The platform provider is selected by ``LTI_PLATFORM_PROVIDER`` (reading
``LTI_PLATFORMS`` by default): tests that need a resolvable platform
configure ``settings.LTI_PLATFORMS``.
The ``make_platform`` fixture below is the canonical way to do that: it builds
a :class:`lti.platforms.Platform` dataclass, registers the matching JSON entry
in ``settings.LTI_PLATFORMS`` (so ``get_platform_provider()`` resolves it),
and returns the ``Platform``.
"""

import json

import pytest

from lti.factories import platform_entry, platform_from_entry


@pytest.fixture
def make_platform(settings):
    """
    Build and register LTI platforms in ``settings.LTI_PLATFORMS``.

    Returns a callable ``make_platform(**overrides) -> Platform``. Multiple
    calls accumulate: each new platform augments the existing
    ``LTI_PLATFORMS`` configuration, so one test can configure several
    platforms and the provider sees them all.
    """
    entries = []

    def _make_platform(**overrides):
        entry = platform_entry(**overrides)
        entries.append(entry)
        settings.LTI_PLATFORMS = json.dumps(entries)
        return platform_from_entry(entry)

    return _make_platform
