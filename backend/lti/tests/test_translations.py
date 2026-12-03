"""
Tests of the French and German translations of the backend.

Docs does not compile the catalogs of the packages it installs, so the
package ships its ``.mo`` files: they must translate every entry of the
``.po`` files they are compiled from.
"""

import gettext
import re
from pathlib import Path

from django.utils import translation

import pytest

from lti.apps import LtiConfig
from lti.enums import LtiLinkMode
from lti.permissions import LtiPermission

LOCALE_DIR = Path(__file__).resolve().parent.parent / "locale"
LANGUAGES = ("fr", "de")

_ENTRY = re.compile(r'^msgid ((?:".*"\n)+)msgstr ((?:".*"\n?)+)', re.MULTILINE)


def _po_entries(path):
    """Return the ``{msgid: msgstr}`` of a ``.po`` file, header excluded."""
    entries = {}
    for match in _ENTRY.finditer(path.read_text(encoding="utf-8")):
        msgid, msgstr = (
            "".join(re.findall(r'"(.*)"', group)).replace('\\"', '"')
            for group in match.groups()
        )
        if msgid:
            entries[msgid] = msgstr
    return entries


@pytest.mark.parametrize("language", LANGUAGES)
def test_every_entry_is_translated(language):
    """No entry of a catalog is left without a translation."""
    entries = _po_entries(LOCALE_DIR / language / "LC_MESSAGES" / "django.po")
    assert entries
    assert [msgid for msgid, msgstr in entries.items() if not msgstr] == []


@pytest.mark.parametrize("language", LANGUAGES)
def test_the_compiled_catalog_is_up_to_date(language):
    """The shipped ``.mo`` file holds every translation of its ``.po`` file."""
    folder = LOCALE_DIR / language / "LC_MESSAGES"
    with (folder / "django.mo").open("rb") as file:
        compiled = gettext.GNUTranslations(file)
    for msgid, msgstr in _po_entries(folder / "django.po").items():
        assert compiled.gettext(msgid) == msgstr, msgid


@pytest.mark.parametrize(
    "language,mode,application,refusal",
    [
        (
            "fr",
            "Collaboratif",
            "Intégration d'outil LTI 1.3",
            "L'accès par une session LTI est limité au document lancé.",
        ),
        (
            "de",
            "Gemeinsam",
            "LTI-1.3-Tool-Integration",
            "Der Zugriff über eine LTI-Sitzung ist auf das gestartete Dokument "
            "beschränkt.",
        ),
    ],
)
def test_django_serves_the_translations(language, mode, application, refusal):
    """Django finds the catalogs of the application once it is installed."""
    with translation.override(language):
        assert str(LtiLinkMode.COLLABORATIVE.label) == mode
        assert str(LtiConfig.verbose_name) == application
        assert str(LtiPermission.message) == refusal
