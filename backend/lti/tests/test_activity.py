"""
Unit tests for ``lti.services.activity``.

Focuses on the ``LtiLink`` resolution edge cases of the activity resolution that the
happy-path launch tests do not exercise directly:

- an expired pending row is ignored by the launching author;
- a pending row authored by another user does not authorise that user;
- a ghost instructor activates its own pending row, but cannot use the
  activation screen (only matched owner/administrators can);
- a new selection on an existing activity re-points the completed row at the
  selector's next launch;
- a stray ``docs_mode``/``docs_ref`` claim is ignored -- the mode is read
  from the link, never from the token;
- titles / ``last_launch_at`` are refreshed when a completed row is reused.
"""

from datetime import timedelta
from unittest import mock

from django.conf import settings
from django.db import IntegrityError
from django.test import RequestFactory
from django.utils import timezone

import pytest

from core import factories as core_factories

from lti.enums import LtiLinkMode
from lti.factories import LtiLinkFactory
from lti.models import LtiLink
from lti.services import activity as activity_service
from lti.services.identity import is_ghost_user
from lti.services.launch import LaunchError

pytestmark = pytest.mark.django_db

INSTRUCTOR_ROLE = "http://purl.imsglobal.org/vocab/lis/v2/membership#Instructor"
LEARNER_ROLE = "http://purl.imsglobal.org/vocab/lis/v2/membership#Learner"

_TARGET_CLAIM = "https://purl.imsglobal.org/spec/lti/claim/target_link_uri"
_CTX_CLAIM = "https://purl.imsglobal.org/spec/lti/claim/context"


def _request():
    """A request whose host is Docs' own origin (for target parsing)."""
    return RequestFactory().post(
        "/api/v1.0/lti/launch/", SERVER_NAME="docs.example.com"
    )


def _claims(**overrides):
    """Minimal verified claims for a resource-link launch."""
    claims = {
        "https://purl.imsglobal.org/spec/lti/claim/deployment_id": "deployment-1",
        "https://purl.imsglobal.org/spec/lti/claim/resource_link": {
            "id": "resource-link-1",
            "title": "My activity",
        },
        _CTX_CLAIM: {"id": "context-1", "title": "My course"},
        "https://purl.imsglobal.org/spec/lti/claim/roles": [INSTRUCTOR_ROLE],
    }
    claims.update(overrides)
    return claims


def _ghost_user():
    """Build a user that ``is_ghost_user`` recognizes (``sub`` starts ``lti:``)."""
    return core_factories.UserFactory(sub="lti:deterministic-ghost-sub")


def test_expired_pending_row_is_ignored(make_platform):
    """
    A pending row older than the TTL is ignored by its author, even a
    matched instructor owner. The launch falls through to the rights page.
    """
    platform = make_platform(deployment_ids=["deployment-1"])
    document = core_factories.DocumentFactory()
    user = core_factories.UserFactory()
    pending = LtiLinkFactory(
        pending=True,
        platform_key=platform.key,
        deployment_id="deployment-1",
        document=document,
        mode="handout",
        created_by=user,
    )
    # Force the pending row into the past, past the TTL.
    LtiLink.objects.filter(pk=pending.pk).update(
        created_at=timezone.now()
        - timedelta(days=settings.LTI_PENDING_LINK_TTL_DAYS + 1)
    )
    target = f"https://docs.example.com/docs/{document.pk}/"

    outcome = activity_service.resolve_resource_link_activity(
        _request(),
        _claims(
            **{
                _TARGET_CLAIM: target,
                "https://purl.imsglobal.org/spec/lti/claim/roles": [INSTRUCTOR_ROLE],
            }
        ),
        platform,
        user,
    )

    # The expired row must not have been consumed: the pending row is still pending.
    pending.refresh_from_db()
    assert pending.resource_link_id is None
    # The author is not an owner of the target document, so the rights page.
    assert outcome == {"status": "refused"}


def test_another_users_pending_row_does_not_authorise(make_platform):
    """
    A learner launching against a document whose pending row belongs to
    another user gets the waiting page; that other user's pending row is left
    untouched.
    """
    platform = make_platform(deployment_ids=["deployment-1"])
    document = core_factories.DocumentFactory()
    author = core_factories.UserFactory()
    learner = core_factories.UserFactory()
    pending = LtiLinkFactory(
        pending=True,
        platform_key=platform.key,
        deployment_id="deployment-1",
        document=document,
        mode="handout",
        created_by=author,
    )
    target = f"https://docs.example.com/docs/{document.pk}/"

    outcome = activity_service.resolve_resource_link_activity(
        _request(),
        _claims(
            **{
                _TARGET_CLAIM: target,
                "https://purl.imsglobal.org/spec/lti/claim/roles": [LEARNER_ROLE],
            }
        ),
        platform,
        learner,
    )

    assert outcome == {"status": "waiting"}
    pending.refresh_from_db()
    assert pending.resource_link_id is None
    assert pending.created_by_id == author.id


def test_ghost_instructor_activates_its_own_pending_row(make_platform):
    """
    A ghost instructor who authored a pending row for the target document
    activates it (ghosts are included in step 1 of the resolution).
    """
    platform = make_platform(deployment_ids=["deployment-1"])
    document = core_factories.DocumentFactory()
    ghost = _ghost_user()
    assert is_ghost_user(ghost)
    LtiLinkFactory(
        pending=True,
        platform_key=platform.key,
        deployment_id="deployment-1",
        document=document,
        mode="handout",
        created_by=ghost,
    )
    target = f"https://docs.example.com/docs/{document.pk}/"

    outcome = activity_service.resolve_resource_link_activity(
        _request(),
        _claims(
            **{
                _TARGET_CLAIM: target,
                "https://purl.imsglobal.org/spec/lti/claim/roles": [INSTRUCTOR_ROLE],
            }
        ),
        platform,
        ghost,
    )

    assert outcome["status"] == "resolved"
    assert outcome["mode"] == "handout"
    link = outcome["link"]
    link.refresh_from_db()
    assert link.resource_link_id == "resource-link-1"
    # The completed row is the same underlying row (completed in place).
    assert link.created_by_id == ghost.id


def test_ghost_instructor_without_pending_row_is_refused(make_platform):
    """
    A ghost instructor launching a pasted Docs URL with no pending row gets
    the rights page (a ghost can never use the activation screen, which is
    restricted to matched owner/administrator instructors).
    """
    platform = make_platform(deployment_ids=["deployment-1"])
    document = core_factories.DocumentFactory(
        users=[(core_factories.UserFactory(), "owner")]
    )
    ghost = _ghost_user()
    target = f"https://docs.example.com/docs/{document.pk}/"

    outcome = activity_service.resolve_resource_link_activity(
        _request(),
        _claims(
            **{
                _TARGET_CLAIM: target,
                "https://purl.imsglobal.org/spec/lti/claim/roles": [INSTRUCTOR_ROLE],
            }
        ),
        platform,
        ghost,
    )

    assert outcome == {"status": "refused"}


def test_new_selection_repoints_existing_activity_at_next_launch(make_platform):
    """
    A fresh content selection on an already-completed activity updates the
    activity's document/mode at the selector's next launch (a pending row is
    used to re-point the existing completed row).
    """
    platform = make_platform(deployment_ids=["deployment-1"])
    instructor = core_factories.UserFactory()
    old_document = core_factories.DocumentFactory()
    new_document = core_factories.DocumentFactory()
    existing = LtiLinkFactory(
        platform_key=platform.key,
        deployment_id="deployment-1",
        resource_link_id="resource-link-1",
        document=old_document,
        mode="collaborative",
        created_by=instructor,
    )
    # The instructor made a new selection (deep link) on the same activity:
    # a pending row pointing at the new document with the new mode.
    pending = LtiLinkFactory(
        pending=True,
        platform_key=platform.key,
        deployment_id="deployment-1",
        document=new_document,
        mode="handout",
        source="deep_link",
        created_by=instructor,
    )
    target = f"https://docs.example.com/docs/{new_document.pk}/"

    outcome = activity_service.resolve_resource_link_activity(
        _request(),
        _claims(
            **{
                _TARGET_CLAIM: target,
                "https://purl.imsglobal.org/spec/lti/claim/roles": [INSTRUCTOR_ROLE],
            }
        ),
        platform,
        instructor,
    )

    assert outcome["status"] == "resolved"
    link = outcome["link"]
    link.refresh_from_db()
    assert link.pk == existing.pk  # the completed row was re-pointed, not duplicated
    assert link.document_id == new_document.pk
    assert link.mode == "handout"
    assert (link.context_id, link.context_title, link.resource_link_title) == (
        "context-1",
        "My course",
        "My activity",
    )
    # The pending row is consumed (deleted when the existing row is re-pointed).
    assert not LtiLink.objects.filter(pk=pending.pk).exists()


def test_a_link_of_another_deployment_is_not_this_activity(make_platform):
    """The same resource link id in another deployment is another activity."""
    platform = make_platform(deployment_ids=["deployment-1", "deployment-2"])
    LtiLinkFactory(
        platform_key=platform.key,
        deployment_id="deployment-2",
        resource_link_id="resource-link-1",
        mode="handout",
    )
    learner = core_factories.UserFactory()

    outcome = activity_service.resolve_resource_link_activity(
        _request(),
        _claims(**{"https://purl.imsglobal.org/spec/lti/claim/roles": [LEARNER_ROLE]}),
        platform,
        learner,
    )

    assert outcome["status"] != "resolved"


def test_stray_docs_mode_claim_is_ignored(make_platform):
    """
    A stale ``docs_mode`` claim from the LMS must not override the mode that
    lives on the ``LtiLink`` (the link is the single source of truth).
    """
    platform = make_platform(deployment_ids=["deployment-1"])
    document = core_factories.DocumentFactory()
    link = LtiLinkFactory(
        platform_key=platform.key,
        deployment_id="deployment-1",
        resource_link_id="resource-link-1",
        document=document,
        mode="handout",
    )
    user = core_factories.UserFactory()

    # Send a docs_mode that differs from the link's stored handout mode.
    outcome = activity_service.resolve_resource_link_activity(
        _request(),
        _claims(
            **{
                "https://purl.imsglobal.org/spec/lti/claim/custom": {
                    "docs_mode": "collaborative"
                }
            }
        ),
        platform,
        user,
    )

    assert outcome == {"status": "resolved", "link": link, "mode": "handout"}


def test_completed_row_reuse_refreshes_titles_and_last_launch(make_platform):
    """
    Reusing a completed row refreshes the context/title fields and
    ``last_launch_at`` (truncated to 255).
    """
    platform = make_platform(deployment_ids=["deployment-1"])
    document = core_factories.DocumentFactory()
    link = LtiLinkFactory(
        platform_key=platform.key,
        deployment_id="deployment-1",
        resource_link_id="resource-link-1",
        document=document,
        mode="handout",
    )
    user = core_factories.UserFactory()
    long_title = "z" * 500
    claims = _claims(
        **{
            _CTX_CLAIM: {"id": "context-9", "title": long_title},
            "https://purl.imsglobal.org/spec/lti/claim/resource_link": {
                "id": "resource-link-1",
                "title": "Renamed activity",
            },
        }
    )

    outcome = activity_service.resolve_resource_link_activity(
        _request(), claims, platform, user
    )

    assert outcome["status"] == "resolved"
    link.refresh_from_db()
    assert link.context_id == "context-9"
    assert link.context_title == long_title[:255]
    assert link.resource_link_title == "Renamed activity"
    assert link.last_launch_at is not None


def test_document_missing_on_completed_row_raises(make_platform):
    """
    A completed row pointing at a soft-deleted document refuses the launch
    with ``DOCUMENT_MISSING``.
    """
    platform = make_platform(deployment_ids=["deployment-1"])
    document = core_factories.DocumentFactory()
    link = LtiLinkFactory(
        platform_key=platform.key,
        deployment_id="deployment-1",
        resource_link_id="resource-link-1",
        document=document,
    )
    user = core_factories.UserFactory()
    link.document.soft_delete()

    with pytest.raises(LaunchError) as exc_info:
        activity_service.resolve_resource_link_activity(
            _request(), _claims(), platform, user
        )
    assert exc_info.value.reason.name == "DOCUMENT_MISSING"


def test_owner_instructor_activation_screen(make_platform):
    """
    A matched instructor who owns the target document is offered the
    activation screen with the collaborative mode pre-selected.
    """
    platform = make_platform(deployment_ids=["deployment-1"])
    user = core_factories.UserFactory()
    document = core_factories.DocumentFactory(users=[(user, "owner")])
    target = f"https://docs.example.com/docs/{document.pk}/"

    outcome = activity_service.resolve_resource_link_activity(
        _request(),
        _claims(**{_TARGET_CLAIM: target}),
        platform,
        user,
    )

    assert outcome["status"] == "activation"
    assert outcome["document"] == document
    assert outcome["mode"] == LtiLinkMode.COLLABORATIVE
    assert outcome["token"]


def test_activation_screen_for_repointing_preselects_existing_mode(make_platform):
    """
    When the target names a different document from the activity's current
    one, the activation screen pre-selects the existing row's mode (not the
    default collaborative), so the instructor changing the target keeps the
    current display mode unless they change it explicitly.
    """
    platform = make_platform(deployment_ids=["deployment-1"])
    user = core_factories.UserFactory()
    old_document = core_factories.DocumentFactory()
    new_document = core_factories.DocumentFactory(users=[(user, "owner")])
    LtiLinkFactory(
        platform_key=platform.key,
        deployment_id="deployment-1",
        resource_link_id="resource-link-1",
        document=old_document,
        mode="handout",
    )
    target = f"https://docs.example.com/docs/{new_document.pk}/"

    outcome = activity_service.resolve_resource_link_activity(
        _request(),
        _claims(**{_TARGET_CLAIM: target}),
        platform,
        user,
    )

    assert outcome["status"] == "activation"
    assert outcome["document"] == new_document
    # The existing link's handout mode is pre-selected, not the default.
    assert outcome["mode"] == LtiLinkMode.HANDOUT
    assert outcome["token"]


def test_deactivated_link_is_not_revived_by_a_new_selection(make_platform):
    """
    The author of a pending row cannot re-point (and consume the pending
    selection into) an activity an administrator deactivated: the launch is
    refused and the pending row is kept.
    """
    platform = make_platform(deployment_ids=["deployment-1"])
    user = core_factories.UserFactory()
    old_document = core_factories.DocumentFactory()
    new_document = core_factories.DocumentFactory()
    LtiLinkFactory(
        platform_key=platform.key,
        deployment_id="deployment-1",
        resource_link_id="resource-link-1",
        document=old_document,
        is_active=False,
    )
    pending = LtiLinkFactory(
        pending=True,
        platform_key=platform.key,
        deployment_id="deployment-1",
        document=new_document,
        created_by=user,
    )
    target = f"https://docs.example.com/docs/{new_document.pk}/"

    with pytest.raises(LaunchError) as exc_info:
        activity_service.resolve_resource_link_activity(
            _request(), _claims(**{_TARGET_CLAIM: target}), platform, user
        )

    assert exc_info.value.reason.name == "LINK_INACTIVE"
    assert LtiLink.objects.filter(pk=pending.pk).exists()


def test_concurrent_completion_of_the_same_activity_reuses_the_winner(make_platform):
    """
    If another launch completed the same activity between the lookup and the
    save, the unique constraint refuses the second row: the launch carries on
    with the row that won instead of failing.
    """
    platform = make_platform(deployment_ids=["deployment-1"])
    user = core_factories.UserFactory()
    document = core_factories.DocumentFactory()
    pending = LtiLinkFactory(
        pending=True,
        platform_key=platform.key,
        deployment_id="deployment-1",
        document=document,
        created_by=user,
    )
    winner = LtiLinkFactory(
        platform_key=platform.key,
        deployment_id="deployment-1",
        resource_link_id="resource-link-1",
    )

    with mock.patch.object(LtiLink, "save", side_effect=IntegrityError):
        link = activity_service._activate_pending(  # pylint: disable=protected-access
            existing_link=None,
            pending_link=pending,
            resource_link_id="resource-link-1",
            titles=("context-1", "My course", "My activity"),
        )

    assert link == winner


def test_launch_without_a_resource_link_id_has_no_activity(make_platform):
    """With no resource link id there is no row to look up, whatever the user."""
    platform = make_platform(deployment_ids=["deployment-1"])
    claims = _claims(**{"https://purl.imsglobal.org/spec/lti/claim/resource_link": {}})

    outcome = activity_service.resolve_resource_link_activity(
        _request(), claims, platform, core_factories.UserFactory()
    )

    assert outcome == {"status": "not_configured"}
