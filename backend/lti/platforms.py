"""
LMS platforms from a provider.

There is deliberately no ``LtiPlatform`` model in the ``lti`` app: platform
configuration comes from a provider selected by the ``LTI_PLATFORM_PROVIDER``
setting. By default :class:`SettingsPlatformProvider` reads the
``LTI_PLATFORMS`` setting (a JSON list, loaded through the docker-secret
pattern via :class:`lasuite.configuration.values.SecretFileValue`). A future
provider may read a secured configuration store instead; it only has to
implement the three-function interface below.

This is the single source of truth for what a "platform" is:
:class:`Platform` is a frozen dataclass, so any consumer (login, launch,
identity, role resolution, permissions) treats it as immutable configuration.
An unknown or removed platform key fails closed: lookups return ``None`` and
the caller refuses the request.
"""

from __future__ import annotations

import functools
import json
from dataclasses import dataclass, field
from typing import Protocol

from django.conf import settings
from django.core.exceptions import ImproperlyConfigured
from django.core.signals import setting_changed
from django.dispatch import receiver
from django.utils.module_loading import import_string

# The claims of a launch a platform can match its users on: the path of each in
# the id_token.
MATCH_CLAIMS = {
    "email": ("email",),
    "lis.person_sourcedid": (
        "https://purl.imsglobal.org/spec/lti/claim/lis",
        "person_sourcedid",
    ),
}

# The fields of the Docs user that claim can be compared with. They are a closed
# list: matching opens a session as the user found, so it must only rely on a
# field which identifies one person and which users cannot edit.
MATCH_USER_FIELDS = ("email", "sub")


@dataclass(frozen=True)
class Platform:  # pylint: disable=too-many-instance-attributes
    """
    An LTI 1.3 platform, as configured through a provider.

    Carries the OIDC/OAuth2 settings needed for the login/launch handshake
    and the user-resolution policy applied on each launch. Immutable: all
    consumers treat instances as configuration, never as mutable state.
    """

    key: str
    name: str
    issuer: str
    client_id: str
    deployment_ids: list[str] = field(default_factory=list)
    auth_login_url: str = ""
    auth_token_url: str = ""
    jwks_url: str = ""
    auto_match_user: bool = False
    ghost_user_per_context: bool = True
    service_account_email: str = ""
    match_claim: str = "email"
    match_user_field: str = "email"

    def __post_init__(self):
        """Refuse an unknown claim or user field, whatever the provider."""
        for name, allowed in (
            ("match_claim", tuple(MATCH_CLAIMS)),
            ("match_user_field", MATCH_USER_FIELDS),
        ):
            if getattr(self, name) not in allowed:
                raise ImproperlyConfigured(
                    f"LTI platform {self.key!r}: {name} must be one of "
                    f"{', '.join(allowed)}."
                )


class PlatformProvider(Protocol):
    """Interface every platform provider must implement."""

    def get_platform(self, issuer: str, client_id: str) -> Platform | None:
        """Return the active platform for an iss/client_id pair, or None."""
        ...

    def get_platform_by_key(self, key: str) -> Platform | None:
        """Return the platform with the given key, or None."""
        ...

    def list_platforms(self) -> list[Platform]:
        """Return every configured platform."""
        ...


class SettingsPlatformProvider:
    """
    Read platforms from the ``LTI_PLATFORMS`` setting.

    ``LTI_PLATFORMS`` is a JSON list of platform dicts, each with the fields of
    :class:`Platform` (``key``, ``name``, ``issuer``, ``client_id``,
    ``deployment_ids``, ``auth_login_url``, ``auth_token_url``, ``jwks_url``,
    ``auto_match_user``, ``match_claim``, ``match_user_field``,
    ``ghost_user_per_context``, ``service_account_email``).
    """

    def __init__(self, raw: str | None = None):
        """Build the provider from ``raw`` (a JSON string) or settings."""
        raw = raw if raw is not None else settings.LTI_PLATFORMS
        self._platforms = _load_platforms(raw)

    def get_platform(self, issuer, client_id):
        """Return the active platform matching an iss/client_id pair."""
        for platform in self._platforms:
            if platform.issuer == issuer and platform.client_id == client_id:
                return platform
        return None

    def get_platform_by_key(self, key):
        """Return the platform with the given key, or None."""
        for platform in self._platforms:
            if platform.key == key:
                return platform
        return None

    def list_platforms(self):
        """Return every configured platform."""
        return list(self._platforms)


def _load_platforms(raw: str) -> list[Platform]:
    """
    Parse and validate a JSON list of platform dicts into Platform objects.

    Raises ``ImproperlyConfigured`` when the value is not valid JSON, not a
    list, or contains an entry that fails validation: required keys, unique
    ``key``, https URLs outside Development/Test.
    """
    if raw is None:
        # LTI_PLATFORMS left unset: no platform is resolvable (launches are
        # refused as coming from an unknown platform).
        return []
    try:
        data = json.loads(raw)
    except (json.JSONDecodeError, TypeError) as err:
        raise ImproperlyConfigured(
            "LTI_PLATFORMS must be a JSON list of platform objects."
        ) from err

    if not isinstance(data, list):
        raise ImproperlyConfigured("LTI_PLATFORMS must be a JSON list.")

    platforms = []
    seen_keys = set()
    for index, entry in enumerate(data):
        if not isinstance(entry, dict):
            raise ImproperlyConfigured(
                f"LTI_PLATFORMS entry {index} must be an object."
            )
        platform = _validate_platform_entry(entry, index, seen_keys)
        platforms.append(platform)
    return platforms


def _validate_platform_entry(entry, index, seen_keys) -> Platform:
    """Validate one platform dict and return its :class:`Platform`."""
    required = (
        "key",
        "name",
        "issuer",
        "client_id",
        "auth_login_url",
        "jwks_url",
    )
    missing = [key for key in required if key not in entry or not entry.get(key)]
    if missing:
        raise ImproperlyConfigured(
            f"LTI_PLATFORMS entry {index} is missing required key(s): "
            f"{', '.join(missing)}"
        )

    key = entry["key"]
    if key in seen_keys:
        raise ImproperlyConfigured(f"LTI_PLATFORMS has duplicate platform key: {key!r}")
    seen_keys.add(key)

    deployment_ids = entry.get("deployment_ids", [])
    if not isinstance(deployment_ids, list) or not all(
        isinstance(item, str) for item in deployment_ids
    ):
        raise ImproperlyConfigured(
            f"LTI_PLATFORMS platform {key!r}: deployment_ids must be a list of strings."
        )

    # https URLs outside Development/Test configurations.
    if settings.ENVIRONMENT not in ("development", "test", "build"):
        for url_key in ("auth_login_url", "auth_token_url", "jwks_url"):
            url = entry.get(url_key)
            if url and not url.startswith("https://"):
                raise ImproperlyConfigured(
                    f"LTI_PLATFORMS platform {key!r}: {url_key} must be "
                    f"an https URL in this environment."
                )

    return Platform(
        key=key,
        name=entry["name"],
        issuer=entry["issuer"],
        client_id=entry["client_id"],
        deployment_ids=deployment_ids,
        auth_login_url=entry.get("auth_login_url", ""),
        auth_token_url=entry.get("auth_token_url", ""),
        jwks_url=entry.get("jwks_url", ""),
        auto_match_user=bool(entry.get("auto_match_user", False)),
        ghost_user_per_context=bool(entry.get("ghost_user_per_context", True)),
        service_account_email=entry.get("service_account_email", ""),
        match_claim=entry.get("match_claim", "email"),
        match_user_field=entry.get("match_user_field", "email"),
    )


@functools.cache
def get_platform_provider() -> PlatformProvider:
    """
    Return the configured platform provider instance.

    The dotted path is read from ``LTI_PLATFORM_PROVIDER`` (defaults to the
    built-in :class:`SettingsPlatformProvider`). A missing or unimportable
    path fails fast.

    The provider is built once, so ``LTI_PLATFORMS`` is not parsed again on
    every request, and built again when a setting it reads changes.
    """
    path = settings.LTI_PLATFORM_PROVIDER or "lti.platforms.SettingsPlatformProvider"
    try:
        provider_class = import_string(path)
    except ImportError as err:
        raise ImproperlyConfigured(
            f"LTI_PLATFORM_PROVIDER {path!r} cannot be imported."
        ) from err
    return provider_class()


@receiver(setting_changed)
def _reset_platform_provider(*, setting, **kwargs):
    """Drop the cached provider when a setting it reads changes (tests)."""
    del kwargs
    if setting.startswith("LTI_") or setting == "ENVIRONMENT":
        get_platform_provider.cache_clear()


def validate_lti_platforms_config():
    """
    Validate the LTI platform configuration at startup.

    Called at startup, from ``LtiConfig.ready``:
    builds the configured provider (which may raise ``ImproperlyConfigured``
    for a malformed ``LTI_PLATFORMS`` value), so a bad configuration fails
    at startup rather than at the first launch.
    """
    get_platform_provider()
