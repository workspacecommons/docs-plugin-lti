"""
Admin configuration for the LTI application.

Registers :class:`LtiLink`: the single model of the ``lti``
app, one row per LMS activity. Platform configuration still comes from a
provider (``LTI_PLATFORMS`` setting), not from the database; there is no
``LtiPlatform`` model.

The admin is deliberately narrow: every field is read-only except
``is_active`` and ``mode``. Pending rows (``resource_link_id`` null) are
deletable and shown with a dedicated filter.
"""

from django.contrib import admin
from django.utils.translation import gettext_lazy as _

from lti.models import LtiLink


class PendingListFilter(admin.SimpleListFilter):
    """
    Filter on whether a row is pending (``resource_link_id`` is null).

    ``pending`` is a model property, not a field, so it cannot be named
    directly in ``list_filter``; this is the standard Django way to filter on
    a derived condition.
    """

    title = _("pending")
    parameter_name = "pending"

    def lookups(self, request, model_admin):
        """Lookups."""
        return (("yes", _("Yes")), ("no", _("No")))

    def queryset(self, request, queryset):
        """Queryset."""
        if self.value() == "yes":
            return queryset.filter(resource_link_id__isnull=True)
        if self.value() == "no":
            return queryset.filter(resource_link_id__isnull=False)
        return queryset


@admin.register(LtiLink)
class LtiLinkAdmin(admin.ModelAdmin):
    """Admin for :class:`LtiLink`."""

    list_display = (
        "document",
        "platform_key",
        "context_title",
        "resource_link_title",
        "mode",
        "source",
        "pending",
        "is_active",
        "last_launch_at",
    )
    list_filter = ("platform_key", "mode", "source", "is_active", PendingListFilter)
    search_fields = (
        "document__title",
        "platform_key",
        "context_title",
        "resource_link_title",
        "resource_link_id",
        "context_id",
        "document__id",
    )

    def pending(self, obj):
        """Whether the row is pending (no resource_link_id yet)."""
        return obj.is_pending

    pending.boolean = True
    pending.short_description = _("Pending")

    def has_add_permission(self, request):
        """
        LtiLink rows are created by deep linking or launch activation.

        Their document/mode/source/created_by fields are all read-only here
        and the unique-constraint semantics are enforced by the launch
        resolution logic, so manual creation in the admin is not offered.
        """
        return False

    def get_readonly_fields(self, request, obj=None):
        """
        Every field read-only except ``is_active`` and ``mode``.

        The mode is changed by a new content selection (applied at the
        selector's next launch) or by a Docs admin editing this field. The
        other fields (document, source, created_by, context/link titles,
        last_launch_at) are set by the launch/deep-linking flow.
        """
        return [
            "document",
            "platform_key",
            "deployment_id",
            "resource_link_id",
            "source",
            "created_by",
            "context_id",
            "context_title",
            "resource_link_title",
            "last_launch_at",
            "id",
            "created_at",
            "updated_at",
        ]
