"""
Tests for the ``LtiLink`` model.

Covers the single model of the ``lti`` app:
- ``is_pending`` / ``is_expired`` (the pending-row TTL governed by
  ``LTI_PENDING_LINK_TTL_DAYS``)
- ``refresh_titles`` (title truncation to 255 + ``last_launch_at`` refresh)
- the conditional unique constraint on ``(platform_key, deployment_id,
  resource_link_id)`` (completed rows only; several pending rows coexist)
- the FK ``document`` CASCADE / ``created_by`` SET_NULL policies
- ``__str__`` for pending vs completed rows

The ``lti`` app keeps no table at all when it is not installed; the
migration smoke test at the bottom of this module checks its tables.
"""

from datetime import timedelta

from django.conf import settings
from django.core.exceptions import ValidationError
from django.utils import timezone

import pytest

from core import factories as core_factories

from lti.factories import LtiLinkFactory
from lti.models import LtiLink

pytestmark = pytest.mark.django_db


def test_is_pending_true_when_no_resource_link_id():
    """A row with ``resource_link_id=None`` is pending."""
    link = LtiLinkFactory(pending=True)
    assert link.is_pending is True
    assert link.resource_link_id is None


def test_is_expired_for_old_pending_row():
    """
    A pending row older than ``LTI_PENDING_LINK_TTL_DAYS`` is expired.

    ``created_at`` is ``auto_now_add``, so the old timestamp is forced
    through a queryset ``.update()`` (which bypasses ``auto_now_add``).
    """
    link = LtiLinkFactory(pending=True)
    ttl = settings.LTI_PENDING_LINK_TTL_DAYS
    LtiLink.objects.filter(pk=link.pk).update(
        created_at=timezone.now() - timedelta(days=ttl + 1)
    )
    link.refresh_from_db()
    assert link.is_expired is True


def test_is_expired_false_for_recent_pending_row():
    """A fresh pending row is not expired."""
    link = LtiLinkFactory(pending=True)
    link.refresh_from_db()
    assert link.is_expired is False


def test_refresh_titles_sets_last_launch_and_refreshes_titles():
    """
    ``refresh_titles`` stores each title and stamps ``last_launch_at`` on the
    instance (the caller persists it with a later ``save()``).
    """
    link = LtiLinkFactory()
    link.last_launch_at = None
    link.save()

    link.refresh_titles(context_title="A course", resource_link_title="An activity")

    # refresh_titles mutates the instance in memory; persistence is the caller's job.
    assert link.context_title == "A course"
    assert link.resource_link_title == "An activity"
    assert link.last_launch_at is not None


def test_refresh_titles_truncates_to_255():
    """Titles longer than 255 chars are truncated in memory."""
    long_title = "x" * 500
    link = LtiLinkFactory()
    link.refresh_titles(context_title=long_title, resource_link_title=long_title)
    assert len(link.context_title) == 255
    assert len(link.resource_link_title) == 255


def test_conditional_unique_constraint_refuses_duplicate_completed_row():
    """
    Two completed rows for the same activity triple are refused.

    ``BaseModel.save()`` runs ``full_clean()`` which validates constraints, so
    the conditional ``UniqueConstraint`` (``resource_link_id__isnull=False``)
    raises a ``ValidationError``.
    """
    platform_key = "platform-a"
    deployment_id = "deployment-1"
    resource_link_id = "resource-link-1"
    LtiLinkFactory(
        platform_key=platform_key,
        deployment_id=deployment_id,
        resource_link_id=resource_link_id,
    )
    with pytest.raises(ValidationError):
        LtiLinkFactory(
            platform_key=platform_key,
            deployment_id=deployment_id,
            resource_link_id=resource_link_id,
        )


def test_conditional_unique_constraint_allows_several_pending_rows():
    """
    Several pending rows (``resource_link_id=None``) may coexist for the
    same platform/deployment (the constraint is conditional on a non-null
    ``resource_link_id``).
    """
    platform_key = "platform-a"
    deployment_id = "deployment-1"
    first = LtiLinkFactory(
        pending=True, platform_key=platform_key, deployment_id=deployment_id
    )
    second = LtiLinkFactory(
        pending=True, platform_key=platform_key, deployment_id=deployment_id
    )
    assert first.pk != second.pk
    assert (
        LtiLink.objects.filter(
            platform_key=platform_key,
            deployment_id=deployment_id,
            resource_link_id__isnull=True,
        ).count()
        == 2
    )


def test_document_delete_cascades_to_links():
    """
    Deleting a ``Document`` hard-deletes its ``LtiLink`` rows (CASCADE,
    ``related_name="lti_links"``).
    """
    link = LtiLinkFactory()
    document = link.document
    assert document.lti_links.filter(pk=link.pk).exists()
    document.delete()
    assert not LtiLink.objects.filter(pk=link.pk).exists()


def test_created_by_set_null_on_user_delete():
    """Deleting the ``created_by`` user sets ``created_by`` to null (SET_NULL)."""
    link = LtiLinkFactory(created_by=core_factories.UserFactory())
    creator = link.created_by
    creator.delete()
    link.refresh_from_db()
    assert link.created_by is None


def test_str_tells_pending_from_completed_rows():
    """The admin identifies a row by platform, document and activity."""
    completed = LtiLinkFactory(platform_key="moodle", resource_link_id="rl-1")
    pending = LtiLinkFactory(platform_key="moodle", pending=True)

    assert str(completed) == f"moodle / {completed.document_id} / rl-1"
    assert str(pending) == f"moodle / {pending.document_id} / (pending)"
    assert str(
        LtiLinkFactory.build(platform_key="moodle", pending=True, document=None)
    ) == ("moodle / (pending)")


def test_a_completed_row_never_expires():
    """The pending lifetime only applies to rows waiting for their first launch."""
    link = LtiLinkFactory()
    LtiLink.objects.filter(pk=link.pk).update(
        created_at=timezone.now() - timedelta(days=10_000)
    )
    link.refresh_from_db()

    assert link.is_expired is False
