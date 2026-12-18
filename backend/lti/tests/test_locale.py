"""
Unit tests for ``lti.services.locale.map_locale_to_language``.

The function is pure and works on a ``settings.LANGUAGES``-shaped sequence of
``(code, name)`` tuples, so the tests pass a literal tuple and need no Docs
checkout.
"""

from lti.services.locale import map_locale_to_language

LANGUAGES = [
    ("en-us", "English"),
    ("fr-fr", "French"),
    ("de-de", "German"),
    ("nl-nl", "Dutch"),
]


def test_exact_case_insensitive_match():
    """A locale equal to a language code modulo case maps to that code."""
    assert map_locale_to_language("fr-FR", LANGUAGES) == "fr-fr"
    assert map_locale_to_language("DE-de", LANGUAGES) == "de-de"


def test_already_matching_lowercase_code():
    """A locale already equal to a language code maps to itself."""
    assert map_locale_to_language("fr-fr", LANGUAGES) == "fr-fr"


def test_primary_subtag_fallback():
    """A locale whose primary subtag matches a code maps to that code."""
    assert map_locale_to_language("fr", LANGUAGES) == "fr-fr"
    assert map_locale_to_language("de", LANGUAGES) == "de-de"
    assert map_locale_to_language("en", LANGUAGES) == "en-us"


def test_no_match_returns_none():
    """A locale matching no language code, exact or subtag, yields None."""
    assert map_locale_to_language("zh-CN", LANGUAGES) is None
    assert map_locale_to_language("", LANGUAGES) is None
    assert map_locale_to_language(None, LANGUAGES) is None
    assert map_locale_to_language(42, LANGUAGES) is None
    assert map_locale_to_language(["fr"], LANGUAGES) is None
