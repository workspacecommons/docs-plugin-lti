"""
Unit tests for ``lti.services.roles``.

Covers (the mode lives on the ``LtiLink``, read on each request):
- ``LtiContext`` / ``get_lti_context`` / ``set_lti_context`` plumbing.
- ``map_lti_role_to_choices`` role mapping, capped below owner/administrator
  and mode-dependent for learners (collaborative ⇒ editor, handout ⇒ reader).
- the access the LTI middleware grants: on the launched document and its
  descendants only, with the role the LTI role and the mode (read off the
  link on each request) give, combined with a stored access by keeping the
  highest.
"""

from django.contrib.sessions.backends.cache import SessionStore
from django.test import RequestFactory

import pytest

from core import factories as core_factories
from core.choices import RoleChoices
from core.models import DocumentAccess, User

from lti.factories import LtiLinkFactory
from lti.middleware import LtiContextMiddleware
from lti.services.roles import (
    LtiContext,
    get_lti_context,
    map_lti_role_to_choices,
    set_lti_context,
)

pytestmark = pytest.mark.django_db

INSTRUCTOR_ROLE = "http://purl.imsglobal.org/vocab/lis/v2/membership#Instructor"
LEARNER_ROLE = "http://purl.imsglobal.org/vocab/lis/v2/membership#Learner"
COLLABORATIVE_MODE = "collaborative"
HANDOUT_MODE = "handout"


def test_get_lti_context_defaults_to_none():
    """A user with no attached context yields None."""
    user = core_factories.UserFactory()
    assert get_lti_context(user) is None


def test_set_and_get_lti_context_roundtrip():
    """set_lti_context attaches the context and get_lti_context reads it back."""
    user = core_factories.UserFactory()
    context = LtiContext(
        platform_key="platform-1",
        link_id="link-1",
        document_id="doc-1",
        lti_role=INSTRUCTOR_ROLE,
        expires_at="2026-12-31T23:59:59+00:00",
    )
    set_lti_context(user, context)
    assert get_lti_context(user) is context


def test_lti_context_is_not_persisted_on_the_model():
    """
    The context is a per-request attribute only: a fresh instance fetched from
    the database (as a new request would receive) carries no context.
    """
    user = core_factories.UserFactory()
    set_lti_context(user, LtiContext("p", "l", "d", LEARNER_ROLE, ""))

    fresh_user = User.objects.get(pk=user.pk)
    assert fresh_user is not user
    assert get_lti_context(fresh_user) is None


def test_map_instructor_role_caps_at_editor():
    """An instructor-like role maps to EDITOR, never above."""
    assert map_lti_role_to_choices(INSTRUCTOR_ROLE, COLLABORATIVE_MODE) == (
        RoleChoices.EDITOR
    )
    assert map_lti_role_to_choices(INSTRUCTOR_ROLE, HANDOUT_MODE) == RoleChoices.EDITOR


@pytest.mark.parametrize(
    "role",
    [
        "http://purl.imsglobal.org/vocab/lis/v2/membership#TeachingAssistant",
        "http://purl.imsglobal.org/vocab/lis/v2/membership#ContentDeveloper",
        "http://purl.imsglobal.org/vocab/lis/v2/membership#Mentor",
    ],
)
def test_map_instructor_like_roles_cap_at_editor(role):
    """All instructor-like roles map to EDITOR regardless of mode."""
    assert map_lti_role_to_choices(role, COLLABORATIVE_MODE) == RoleChoices.EDITOR
    assert map_lti_role_to_choices(role, HANDOUT_MODE) == RoleChoices.EDITOR


def test_map_learner_role_to_editor_in_collaborative():
    """A learner in a collaborative activity maps to EDITOR."""
    assert map_lti_role_to_choices(LEARNER_ROLE, COLLABORATIVE_MODE) == (
        RoleChoices.EDITOR
    )


def test_map_learner_role_to_reader_in_handout():
    """A learner in a handout activity maps to READER."""
    assert map_lti_role_to_choices(LEARNER_ROLE, HANDOUT_MODE) == RoleChoices.READER


def test_map_unknown_role_to_reader_in_handout():
    """Any unknown/legacy role maps to the least-privilege reader in handout."""
    assert map_lti_role_to_choices("some/unknown/role", HANDOUT_MODE) == (
        RoleChoices.READER
    )


def test_map_unknown_role_to_editor_in_collaborative():
    """Any unknown/legacy role maps to editor in a collaborative activity."""
    assert map_lti_role_to_choices("some/unknown/role", COLLABORATIVE_MODE) == (
        RoleChoices.EDITOR
    )


def _granted(link, lti_role=INSTRUCTOR_ROLE):
    """
    Run the LTI middleware on a session launched on ``link`` and return the
    user of the request, which carries the granted access.
    """
    request = RequestFactory().get("/")
    request.user = core_factories.UserFactory()
    request.session = SessionStore()
    request.session["lti_context"] = {
        "platform_key": link.platform_key,
        "link_id": str(link.pk),
        "document_id": str(link.document_id),
        "lti_role": lti_role,
        "expires_at": "",
    }
    LtiContextMiddleware(lambda req: None).process_request(request)
    return request.user


@pytest.mark.parametrize(
    ("lti_role", "mode", "role"),
    [
        (INSTRUCTOR_ROLE, COLLABORATIVE_MODE, RoleChoices.EDITOR),
        (INSTRUCTOR_ROLE, HANDOUT_MODE, RoleChoices.EDITOR),
        (LEARNER_ROLE, COLLABORATIVE_MODE, RoleChoices.EDITOR),
        (LEARNER_ROLE, HANDOUT_MODE, RoleChoices.READER),
    ],
)
def test_session_grants_its_role_on_the_launched_document(
    make_platform, lti_role, mode, role
):
    """
    The access is on the launched document, with the role the LTI role and
    the mode give; never more than editor.
    """
    platform = make_platform()
    link = LtiLinkFactory(platform_key=platform.key, mode=mode)

    granted = _granted(link, lti_role).get_granted_access()

    assert granted.document == link.document
    assert granted.role == role


def test_mode_is_read_from_the_link_on_each_request(make_platform):
    """Changing the mode of the activity applies at the next request."""
    platform = make_platform()
    link = LtiLinkFactory(platform_key=platform.key, mode=COLLABORATIVE_MODE)
    assert _granted(link, LEARNER_ROLE).get_granted_access().role == RoleChoices.EDITOR

    link.mode = HANDOUT_MODE
    link.save()

    assert _granted(link, LEARNER_ROLE).get_granted_access().role == RoleChoices.READER


def test_granted_role_covers_the_subtree_only(make_platform):
    """
    Through ``Document.get_role``: the launched document and its
    descendants, nothing outside.
    """
    platform = make_platform()
    link = LtiLinkFactory(platform_key=platform.key)
    child = core_factories.DocumentFactory(parent=link.document)
    other = core_factories.DocumentFactory()

    user = _granted(link)

    assert link.document.get_role(user) == RoleChoices.EDITOR
    assert child.get_role(user) == RoleChoices.EDITOR
    assert other.get_role(user) is None


@pytest.mark.parametrize(
    ("lti_role", "mode", "stored", "expected"),
    [
        (INSTRUCTOR_ROLE, COLLABORATIVE_MODE, RoleChoices.READER, RoleChoices.EDITOR),
        (LEARNER_ROLE, HANDOUT_MODE, RoleChoices.OWNER, RoleChoices.OWNER),
    ],
)
def test_granted_role_and_stored_access_keep_the_highest(
    make_platform, lti_role, mode, stored, expected
):
    """A stored access and the LTI role combine: the highest wins."""
    platform = make_platform()
    link = LtiLinkFactory(platform_key=platform.key, mode=mode)
    user = _granted(link, lti_role)
    DocumentAccess.objects.create(document=link.document, user=user, role=stored)

    assert link.document.get_role(user) == expected
