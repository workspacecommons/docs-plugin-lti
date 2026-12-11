"""
Tests for the LTI platform provider.

Covers the frozen ``Platform`` dataclass, the default
``SettingsPlatformProvider`` that reads and validates ``LTI_PLATFORMS``
(required keys, unique ``key``, https URLs outside development and test) and
``get_platform_provider()`` honouring a custom ``LTI_PLATFORM_PROVIDER``.
"""

import json

from django.core.exceptions import ImproperlyConfigured

import pytest

from lti.enums import LtiLinkMode
from lti.platforms import (
    Platform,
    SettingsPlatformProvider,
    get_platform_provider,
    validate_lti_platforms_config,
)
from lti.utils import url_origin

MINIMAL_PLATFORM = {
    "key": "moodle-1",
    "name": "Moodle test instance",
    "issuer": "https://moodle.example.org",
    "client_id": "abc123",
    "auth_login_url": "https://moodle.example.org/mod/lti/auth.php",
    "jwks_url": "https://moodle.example.org/mod/lti/certs.php",
}


def _raw(*platforms):
    return json.dumps(list(platforms))


def test_platform_defaults():
    """Default field values documented in platforms.py."""
    platform = Platform(key="k", name="n", issuer="i", client_id="c")
    assert not platform.deployment_ids
    assert platform.auth_login_url == ""
    assert platform.auth_token_url == ""
    assert platform.jwks_url == ""
    assert platform.auto_match_user is False
    assert platform.ghost_user_per_context is True
    assert platform.service_account_email == ""


def test_parses_minimal_valid_entry():
    """A minimal entry parses into a `Platform` carrying every default."""
    platforms = SettingsPlatformProvider(raw=_raw(MINIMAL_PLATFORM)).list_platforms()

    assert platforms == [Platform(**MINIMAL_PLATFORM)]


def test_get_platform_by_issuer_and_client_id():
    """`get_platform` matches on the (issuer, client_id) pair."""
    provider = SettingsPlatformProvider(raw=_raw(MINIMAL_PLATFORM))
    found = provider.get_platform("https://moodle.example.org", "abc123")
    assert found is not None
    assert found.key == "moodle-1"


def test_get_platform_unknown_pair_returns_none():
    """An (issuer, client_id) pair matching no configured platform -> None."""
    provider = SettingsPlatformProvider(raw=_raw(MINIMAL_PLATFORM))
    assert provider.get_platform("https://unknown.example.org", "abc123") is None
    assert provider.get_platform("https://moodle.example.org", "wrong-client") is None


def test_get_platform_by_key():
    """`get_platform_by_key` matches on the configured `key`."""
    provider = SettingsPlatformProvider(raw=_raw(MINIMAL_PLATFORM))
    assert (
        provider.get_platform_by_key("moodle-1").issuer == "https://moodle.example.org"
    )


@pytest.mark.parametrize("empty", [False, True], ids=["omitted", "empty"])
@pytest.mark.parametrize(
    "missing_key", ["key", "name", "issuer", "client_id", "auth_login_url", "jwks_url"]
)
def test_missing_required_key_raises(missing_key, empty):
    """Each required key is required: omitted or empty, it refuses to load."""
    entry = dict(MINIMAL_PLATFORM)
    if empty:
        entry[missing_key] = ""
    else:
        del entry[missing_key]

    with pytest.raises(
        ImproperlyConfigured, match=rf"missing required key\(s\): {missing_key}"
    ):
        SettingsPlatformProvider(raw=_raw(entry))


def test_duplicate_key_raises():
    """Two entries sharing the same `key` are refused (unique key required)."""
    dup = {**MINIMAL_PLATFORM, "client_id": "other-client"}
    with pytest.raises(ImproperlyConfigured, match="duplicate"):
        SettingsPlatformProvider(raw=_raw(MINIMAL_PLATFORM, dup))


@pytest.mark.parametrize(
    "raw, cause",
    [
        ("{not json", "JSON list"),
        (json.dumps({"not": "a list"}), "JSON list"),
        (json.dumps(["just-a-string"]), r"entry 0 must be an object"),
        (
            _raw(MINIMAL_PLATFORM, {"key": "second"}),
            r"entry 1 is missing required key\(s\): name, issuer, client_id",
        ),
        (_raw({**MINIMAL_PLATFORM, "deployment_ids": "not-a-list"}), "deployment_ids"),
        (_raw({**MINIMAL_PLATFORM, "deployment_ids": [1, 2]}), "deployment_ids"),
    ],
    ids=[
        "not-json",
        "not-a-list",
        "not-an-object",
        "missing-keys",
        "ids-string",
        "ids-ints",
    ],
)
def test_malformed_configuration_is_refused_with_its_cause(raw, cause):
    """The error names the rule that refused the value and the entry at fault."""
    with pytest.raises(ImproperlyConfigured, match=cause):
        SettingsPlatformProvider(raw=raw)


@pytest.mark.parametrize("url_key", ["auth_login_url", "auth_token_url", "jwks_url"])
def test_http_url_outside_dev_test_rejected(settings_, url_key):
    """Each platform endpoint must be https outside development/test/build."""
    settings_.ENVIRONMENT = "production"
    entry = {**MINIMAL_PLATFORM, url_key: "http://moodle.example.org/endpoint"}

    with pytest.raises(ImproperlyConfigured, match=url_key):
        SettingsPlatformProvider(raw=_raw(entry))


@pytest.mark.parametrize("environment", ["development", "test", "build"])
def test_http_url_is_accepted_in_dev_test_and_build(settings_, environment):
    """Local environments may point at a platform served over plain http."""
    settings_.ENVIRONMENT = environment
    entry = {**MINIMAL_PLATFORM, "auth_token_url": "http://moodle.example.org/token"}

    assert SettingsPlatformProvider(raw=_raw(entry)).list_platforms()


def test_https_urls_are_accepted_in_production(settings_):
    """
    The https rule only refuses plain http: a compliant entry loads, and an
    optional endpoint left empty is not checked.
    """
    settings_.ENVIRONMENT = "production"
    entry = {**MINIMAL_PLATFORM, "auth_token_url": ""}

    provider = SettingsPlatformProvider(raw=_raw(entry))

    assert [platform.key for platform in provider.list_platforms()] == [
        MINIMAL_PLATFORM["key"]
    ]


def test_unset_platforms_setting_means_no_platform(settings_):
    """Without LTI_PLATFORMS no platform resolves: every launch is refused."""
    settings_.LTI_PLATFORMS = None

    assert not SettingsPlatformProvider().list_platforms()


def test_booleans_and_optional_fields_round_trip():
    """
    Every optional field of the JSON entry reaches the `Platform`.
    """
    entry = {
        **MINIMAL_PLATFORM,
        "deployment_ids": ["1", "2"],
        "auth_token_url": "https://moodle.example.org/mod/lti/token.php",
        "auto_match_user": True,
        "ghost_user_per_context": False,
        "service_account_email": "svc@example.org",
    }

    platforms = SettingsPlatformProvider(raw=_raw(entry)).list_platforms()

    assert platforms == [Platform(**entry)]


def test_match_claim_and_user_field_default_to_email():
    """A platform matches the email claim with the email of the users."""
    platform = SettingsPlatformProvider(_raw(MINIMAL_PLATFORM)).list_platforms()[0]
    assert (platform.match_claim, platform.match_user_field) == ("email", "email")


def test_match_claim_and_user_field_are_read():
    """The claim and the user field of the matching come from the entry."""
    raw = _raw(
        {
            **MINIMAL_PLATFORM,
            "match_claim": "lis.person_sourcedid",
            "match_user_field": "sub",
        }
    )
    platform = SettingsPlatformProvider(raw).list_platforms()[0]
    assert platform.match_claim == "lis.person_sourcedid"
    assert platform.match_user_field == "sub"


@pytest.mark.parametrize(
    "name,value",
    [
        ("match_claim", "name"),
        ("match_claim", None),
        ("match_user_field", "full_name"),
        ("match_user_field", ""),
    ],
)
def test_unknown_match_claim_or_user_field_is_refused(name, value):
    """Only the listed claims and user fields can be matched."""
    with pytest.raises(ImproperlyConfigured, match=f"{name} must be one of"):
        SettingsPlatformProvider(_raw({**MINIMAL_PLATFORM, name: value}))


def test_get_platform_provider_honours_custom_dotted_path(settings_):
    """`LTI_PLATFORM_PROVIDER` selects an arbitrary importable provider."""
    settings_.LTI_PLATFORM_PROVIDER = "lti.tests.test_platforms.StaticTestProvider"
    provider = get_platform_provider()
    assert isinstance(provider, StaticTestProvider)
    assert provider.list_platforms() == []


def test_get_platform_provider_defaults_to_the_settings_provider(settings_):
    """Without `LTI_PLATFORM_PROVIDER`, platforms come from `LTI_PLATFORMS`."""
    settings_.LTI_PLATFORM_PROVIDER = ""
    settings_.LTI_PLATFORMS = _raw(MINIMAL_PLATFORM)

    provider = get_platform_provider()

    assert isinstance(provider, SettingsPlatformProvider)
    assert [platform.key for platform in provider.list_platforms()] == ["moodle-1"]


def test_get_platform_provider_is_built_once(settings_):
    """The provider, and so the parsed `LTI_PLATFORMS`, is reused across calls."""
    settings_.LTI_PLATFORM_PROVIDER = ""
    settings_.LTI_PLATFORMS = _raw(MINIMAL_PLATFORM)

    assert get_platform_provider() is get_platform_provider()


@pytest.mark.parametrize("setting", ["LTI_PLATFORMS", "ENVIRONMENT"])
def test_get_platform_provider_is_rebuilt_when_a_setting_changes(settings_, setting):
    """A change of a setting the provider reads gives a new provider."""
    settings_.LTI_PLATFORM_PROVIDER = ""
    settings_.LTI_PLATFORMS = _raw(MINIMAL_PLATFORM)
    provider = get_platform_provider()

    if setting == "LTI_PLATFORMS":
        settings_.LTI_PLATFORMS = _raw({**MINIMAL_PLATFORM, "key": "moodle-2"})
    else:
        settings_.ENVIRONMENT = "test"

    rebuilt = get_platform_provider()
    assert rebuilt is not provider
    expected = "moodle-2" if setting == "LTI_PLATFORMS" else "moodle-1"
    assert [platform.key for platform in rebuilt.list_platforms()] == [expected]


def test_get_platform_provider_follows_a_custom_provider_change(settings_):
    """Selecting another provider class takes effect at the next call."""
    settings_.LTI_PLATFORM_PROVIDER = ""
    settings_.LTI_PLATFORMS = _raw(MINIMAL_PLATFORM)
    assert isinstance(get_platform_provider(), SettingsPlatformProvider)

    settings_.LTI_PLATFORM_PROVIDER = "lti.tests.test_platforms.StaticTestProvider"

    assert isinstance(get_platform_provider(), StaticTestProvider)


def test_link_modes_are_collaborative_and_handout():
    """An activity is either collaborative or a handout: no other mode."""
    assert set(LtiLinkMode.values) == {"collaborative", "handout"}


def test_get_platform_provider_unimportable_path_raises(settings_):
    """An unimportable `LTI_PLATFORM_PROVIDER` dotted path fails fast."""
    settings_.LTI_PLATFORM_PROVIDER = "lti.tests.test_platforms.DoesNotExist"
    with pytest.raises(ImproperlyConfigured, match="cannot be imported"):
        get_platform_provider()


def test_validate_lti_platforms_config_raises_on_bad_config(settings_):
    """`validate_lti_platforms_config` is the fail-fast startup hook."""
    settings_.LTI_PLATFORM_PROVIDER = ""
    settings_.LTI_PLATFORMS = json.dumps({"not": "a list"})
    with pytest.raises(ImproperlyConfigured):
        validate_lti_platforms_config()


class StaticTestProvider:
    """
    Trivial provider used only by
    `test_get_platform_provider_honours_custom_dotted_path`.
    """

    def get_platform(self, issuer, client_id):
        """Always report no match (unused by the test that uses this provider)."""
        del issuer, client_id

    def get_platform_by_key(self, key):
        """Always report no match (unused by the test that uses this provider)."""
        del key

    def list_platforms(self):
        """Always report no configured platform."""
        return []


@pytest.fixture(name="settings_")
def settings_fixture(settings):  # pylint: disable=redefined-outer-name
    """
    Alias of pytest-django's `settings` fixture (the Docs convention:
    prefer this fixture over `django.test.override_settings`), named
    `settings_` to avoid shadowing the `django.conf.settings` import used
    directly by the `test_settings_has_no_lti_*` tests above in the same
    module.
    """
    return settings


@pytest.mark.parametrize(
    ("url", "origin"),
    [
        ("https://lms.example.org/mod/lti/auth.php?x=1", "https://lms.example.org"),
        ("https://LMS.example.org:8443/auth", "https://lms.example.org:8443"),
        ("http://localhost:8084/oauth/authorize/", "http://localhost:8084"),
        ("https://user:pass@lms.example.org/", "https://lms.example.org"),
        ("ftp://lms.example.org/", None),
        ("lms-auth", None),
        ("", None),
        (None, None),
    ],
)
def test_url_origin(url, origin):
    """The origin of an http(s) URL, without path, query or credentials."""
    assert url_origin(url) == origin
