"""
Tests for the ``LtiLink`` admin.

The admin is deliberately narrow: ``has_add_permission`` is disabled and
every field is read-only except ``is_active`` and ``mode``; pending rows are
shown through a dedicated filter and are deletable.
"""

import pytest

from lti.admin import LtiLinkAdmin, PendingListFilter
from lti.factories import LtiLinkFactory
from lti.models import LtiLink

pytestmark = pytest.mark.django_db


def test_has_add_permission_is_false():
    """Rows are created by deep linking / launch activation, never manually."""
    admin = LtiLinkAdmin(model=LtiLink, admin_site=None)
    assert admin.has_add_permission(request=None) is False


def test_only_mode_and_is_active_are_editable():
    """Every field is read-only except ``mode`` and ``is_active``."""
    admin = LtiLinkAdmin(model=LtiLink, admin_site=None)
    readonly = set(admin.get_readonly_fields(request=None))
    editable = {"mode", "is_active"}
    all_fields = {
        "document",
        "platform_key",
        "deployment_id",
        "resource_link_id",
        "mode",
        "source",
        "created_by",
        "is_active",
        "context_id",
        "context_title",
        "resource_link_title",
        "last_launch_at",
        "id",
        "created_at",
        "updated_at",
    }
    # Nothing is editable outside the allow-list, and the allow-list fields
    # really are editable (not accidentally in readonly).
    assert readonly == all_fields - editable
    assert not readonly & editable


def test_list_filter_includes_platform_mode_source_active_pending():
    """The admin exposes filters for platform, mode, source, active, pending."""
    admin = LtiLinkAdmin(model=LtiLink, admin_site=None)
    assert set(admin.list_filter) == {
        "platform_key",
        "mode",
        "source",
        "is_active",
        PendingListFilter,
    }


def test_search_fields_include_titles_and_ids():
    """Search covers title/id fields used when locating an activity."""
    admin = LtiLinkAdmin(model=LtiLink, admin_site=None)
    search = set(admin.search_fields)
    for field in (
        "document__title",
        "platform_key",
        "context_title",
        "resource_link_title",
        "resource_link_id",
        "context_id",
        "document__id",
    ):
        assert field in search


def test_pending_list_filter_offers_the_values_it_filters_on():
    """Each choice of the filter keeps the pending rows or the completed ones."""
    completed = LtiLinkFactory()  # resource_link_id set
    pending = LtiLinkFactory(pending=True)  # resource_link_id None

    def rows(params):
        pending_filter = PendingListFilter(
            request=None, params=params, model=LtiLink, model_admin=None
        )
        return pending_filter, set(
            pending_filter.queryset(
                request=None, queryset=LtiLink.objects.all()
            ).values_list("pk", flat=True)
        )

    offered = [value for value, _label in rows({})[0].lookups(None, None)]

    assert {value: rows({"pending": [value]})[1] for value in offered} == {
        "yes": {pending.pk},
        "no": {completed.pk},
    }


def test_pending_list_filter_without_param_returns_all():
    """With no ``pending`` parameter the filter is a no-op."""
    completed = LtiLinkFactory()
    pending = LtiLinkFactory(pending=True)

    queryset = PendingListFilter(
        request=None, params={}, model=LtiLink, model_admin=None
    ).queryset(request=None, queryset=LtiLink.objects.all())

    ids = set(queryset.values_list("pk", flat=True))
    assert {completed.pk, pending.pk} <= ids


def test_pending_row_is_deletable():
    """A pending row can be deleted like any other (no custom delete logic)."""
    link = LtiLinkFactory(pending=True)
    assert LtiLink.objects.filter(pk=link.pk).exists()
    link.delete()
    assert not LtiLink.objects.filter(pk=link.pk).exists()


def test_pending_column_tells_pending_from_completed_rows():
    """The list shows whether a row is still waiting for its first launch."""
    admin = LtiLinkAdmin(model=LtiLink, admin_site=None)

    assert admin.pending(LtiLinkFactory(pending=True)) is True
    assert admin.pending(LtiLinkFactory()) is False
