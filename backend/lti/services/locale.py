"""
Mapping of an LTI ``launch_presentation.locale`` to a Docs interface language.

The LMS sends a BCP 47 tag (``fr-FR``, ``de``) while Docs' ``settings.LANGUAGES``
codes are lowercase with a hyphen separator (``fr-fr``, ``de-de``). The mapping
is a pure function so it can be unit-tested without a Docs checkout.
"""


def map_locale_to_language(locale, languages):
    """
    Map an LTI locale to one of the given ``languages`` codes, else ``None``.

    ``languages`` is ``settings.LANGUAGES`` (a sequence of ``(code, name)``
    tuples). ``locale`` is matched case-insensitively against a language code
    first; when it matches none, the locale's primary subtag is matched
    against the primary subtag of each language code. ``None`` is returned for
    a falsy locale or when neither rule matches, and a code is only ever
    returned when it is one of the given ``languages``.
    """
    if not isinstance(locale, str) or not locale:
        return None

    lowered_locale = locale.lower()
    for code, _name in languages:
        if lowered_locale == code.lower():
            return code

    primary_subtag = lowered_locale.split("-", 1)[0]
    for code, _name in languages:
        if code.split("-", 1)[0] == primary_subtag:
            return code

    return None
