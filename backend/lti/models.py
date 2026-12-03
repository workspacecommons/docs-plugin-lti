"""
Models for the LTI 1.3 tool integration.

One model, :class:`LtiLink`, one row per LMS activity.
Platform configuration comes from a provider selected by the
``LTI_PLATFORM_PROVIDER`` setting (see ``lti.platforms``), never from the
database.

An ``LtiLink`` binds an LMS activity (``(platform_key, deployment_id,
resource_link_id)``) to a Docs document and an activity mode. A row with a
``null`` ``resource_link_id`` is *pending*: it records a deep-linking content
selection (or a pasted URL awaiting activation) before the LMS has assigned the
activity its ``resource_link_id``. Pending rows expire after
``LTI_PENDING_LINK_TTL_DAYS`` days and are ignored by launch resolution.
"""

from django.conf import settings
from django.db import models
from django.db.models import Q
from django.utils import timezone
from django.utils.translation import gettext_lazy as _

from core.models import BaseModel, Document, User

from lti.enums import LtiLinkMode


class LtiLink(BaseModel):
    """
    One LMS activity bound to a Docs document and mode.

    The ``(platform_key, deployment_id, resource_link_id)`` triple uniquely
    identifies an LTI activity on an LMS; the conditional uniqueness keeps
    pending rows (``resource_link_id`` null) unconstrained so several pending
    selections can coexist for one platform/deployment.
    """

    platform_key = models.CharField(
        _("platform key"), max_length=255, help_text=_("key of the LTI platform")
    )
    deployment_id = models.CharField(
        _("deployment id"),
        max_length=255,
        help_text=_("deployment id of the platform that registered this tool"),
    )
    resource_link_id = models.CharField(
        _("resource link id"),
        max_length=255,
        null=True,
        blank=True,
        help_text=_(
            "LMS identifier of the activity; null while the row is pending "
            "(deep-linked, awaiting activation)"
        ),
    )
    document = models.ForeignKey(
        Document,
        on_delete=models.CASCADE,
        related_name="lti_links",
        verbose_name=_("document"),
        help_text=_("the Docs document this activity opens"),
    )
    mode = models.CharField(
        _("mode"),
        max_length=20,
        choices=LtiLinkMode.choices,
        default=LtiLinkMode.COLLABORATIVE,
        help_text=_("activity display mode (collaborative / handout)"),
    )
    source = models.CharField(
        _("source"),
        max_length=20,
        choices=[("deep_link", _("Deep link")), ("url", _("Pasted URL"))],
        help_text=_("how the activity was set up (deep linking or a pasted URL)"),
    )
    created_by = models.ForeignKey(
        User,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="lti_links_created",
        verbose_name=_("created by"),
        help_text=_("the user who selected/activated this activity"),
    )
    is_active = models.BooleanField(
        _("active"),
        default=True,
        help_text=_(
            "admin switch to deactivate a row; open sessions stop at next request"
        ),
    )
    context_id = models.CharField(
        _("context id"), max_length=255, blank=True, default=""
    )
    context_title = models.CharField(
        _("context title"), max_length=255, blank=True, default=""
    )
    resource_link_title = models.CharField(
        _("resource link title"), max_length=255, blank=True, default=""
    )
    last_launch_at = models.DateTimeField(_("last launch at"), null=True, blank=True)

    class Meta:
        verbose_name = _("LTI link")
        verbose_name_plural = _("LTI links")
        constraints = [
            models.UniqueConstraint(
                fields=["platform_key", "deployment_id", "resource_link_id"],
                condition=Q(resource_link_id__isnull=False),
                name="uniq_lti_link_platform_deployment_resource",
            ),
        ]
        indexes = [
            # Pending lookups: given a platform/deployment/document/created_by
            # find the pending row the selecting user left behind.
            models.Index(
                fields=[
                    "platform_key",
                    "deployment_id",
                    "document",
                    "created_by",
                ],
                name="lti_link_pending_lookup_idx",
            ),
            # Retrieving a completed row by its activity triple plus document.
            models.Index(
                fields=["platform_key", "deployment_id", "resource_link_id"],
                name="lti_link_activity_triple_idx",
            ),
        ]

    def __str__(self):
        """Human-friendly identifier."""
        if self.resource_link_id:
            target = self.resource_link_id
        else:
            target = _("(pending)")
        if self.document_id:
            return f"{self.platform_key} / {self.document_id} / {target}"
        return f"{self.platform_key} / {target}"

    @property
    def is_pending(self) -> bool:
        """Whether this row is pending (no resource_link_id assigned yet)."""
        return self.resource_link_id is None

    @property
    def is_expired(self) -> bool:
        """Whether a pending row has outlived ``LTI_PENDING_LINK_TTL_DAYS``."""
        if not self.is_pending:
            return False
        ttl_days = settings.LTI_PENDING_LINK_TTL_DAYS
        cutoff = timezone.now() - timezone.timedelta(days=ttl_days)
        return self.created_at < cutoff

    def refresh_titles(self, context_title="", resource_link_title=""):
        """Refresh the display titles and last_launch_at (truncated to 255)."""
        self.context_title = (context_title or "")[:255]
        self.resource_link_title = (resource_link_title or "")[:255]
        self.last_launch_at = timezone.now()
