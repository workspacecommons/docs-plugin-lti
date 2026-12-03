"""
LTI 1.3 Deep Linking API.

Two API endpoints, both mounted under ``/api/v1.0/lti/`` and both reachable
only while the session carries a deep-link session (set by the launch view
when it receives an ``LtiDeepLinkingRequest``) **and** an authenticated user
(the user launched into Docs by that deep-link request):

- ``GET /lti/deep-link/documents/?q=``: the root documents an instructor may
  pick or duplicate in the deep-link picker. Only root documents where the
  user is ``owner``/``administrator`` are returned, filtered by title
  substring; an LTI ghost user (``sub`` starting with ``lti:``) gets an empty
  list because it has no document ownership.
- ``POST /lti/deep-link/``: performs one of ``create`` / ``use`` /
  ``duplicate`` and returns the signed ``LtiDeepLinkingResponse`` JWT plus the
  return URL the frontend auto-posts to the LMS.

Both endpoints share the deep-link-session gate inherited from
:class:`DeepLinkApiView` so a call without an active deep-link session is
refused.
"""

import logging

from django.contrib.auth import get_user_model
from django.db import transaction
from django.utils.decorators import method_decorator
from django.utils.translation import gettext_lazy as _

from rest_framework import permissions, serializers
from rest_framework.exceptions import PermissionDenied, ValidationError
from rest_framework.response import Response
from rest_framework.views import APIView

from core.api.filters import DocumentFilter
from core.api.serializers import ListDocumentSerializer
from core.api.viewsets import Pagination
from core.choices import PRIVILEGED_ROLES, RoleChoices
from core.models import Document, DocumentAccess
from core.services.documents import duplicate_document
from core.utils.treebeard import create_tree_node_with_retry

from lti.enums import LaunchReason
from lti.framing import framed_by_platforms
from lti.platforms import get_platform_provider
from lti.services.deep_link import build_deep_link_response, get_deep_link_settings
from lti.services.identity import GHOST_SUB_PREFIX

logger = logging.getLogger(__name__)

User = get_user_model()


def is_ghost_user(user):
    """Return whether ``user`` is an LTI ghost (sub ``lti:...``, no email)."""
    return bool(getattr(user, "sub", "").startswith(GHOST_SUB_PREFIX))


# The deep-link responses are part of the LTI flow shown inside the LMS iframe.
@method_decorator(framed_by_platforms(), name="dispatch")
class DeepLinkApiView(APIView):
    """Base view refusing any request without an active deep-link session."""

    permission_classes = [permissions.IsAuthenticated]
    throttle_scope = "lti_deep_link"

    def get_deep_link(self, request):
        """Return the active deep-link settings, or refuse the request."""
        deep_link = get_deep_link_settings(request)
        if deep_link is None:
            logger.warning(
                "LTI deep-link refused, reason=%s",
                LaunchReason.DEEP_LINK_SESSION_MISSING,
            )
            raise PermissionDenied(
                _("No active deep-linking session for this request.")
            )
        return deep_link


class DeepLinkDocumentsView(DeepLinkApiView):
    """``GET /lti/deep-link/documents/`` — root documents an instructor can use."""

    def get(self, request):
        """
        Return the root documents the user owns or administrates.

        Matched users only: a ghost user owns nothing, so it gets an empty
        list. Results are the root documents (``depth == 1``) where the user
        holds ``owner`` or ``administrator``, most recently updated first,
        paginated and serialized like the document list of Docs so the picker
        can show them the same way. ``title`` (or ``q``) narrows them down,
        ignoring case and accents.
        """
        self.get_deep_link(request)
        paginator = Pagination()
        if is_ghost_user(request.user):
            queryset = Document.objects.none()
        else:
            owned_ids = (
                DocumentAccess.objects.filter(
                    user=request.user,
                    document__depth=1,
                    role__in=PRIVILEGED_ROLES,
                )
                .order_by()
                .values_list("document_id", flat=True)
            )
            queryset = DocumentFilter(
                request.GET,
                queryset=Document.objects.filter(
                    pk__in=owned_ids,
                    depth=1,
                    deleted_at__isnull=True,
                    ancestors_deleted_at__isnull=True,
                ),
            ).qs
            queryset = (
                queryset.annotate_user_roles(request.user)
                .annotate_user_has_link_trace(request.user)
                .annotate_is_favorite(request.user)
                .order_by("-updated_at")
            )

        page = paginator.paginate_queryset(queryset, request, view=self)
        serializer = ListDocumentSerializer(
            page, many=True, context={"request": request}
        )
        return paginator.get_paginated_response(serializer.data)


# pylint: disable=abstract-method
class DeepLinkSerializer(serializers.Serializer):
    """Validate a deep-link create/use/duplicate action payload."""

    # The action to perform on ``document_id``.
    action = serializers.ChoiceField(choices=["create", "use", "duplicate"])
    # Doc title for ``create``; the content-item title for ``use``/``duplicate``.
    # Capped at the Document.title max length (255).
    title = serializers.CharField(max_length=255, required=False, allow_blank=True)
    # Activity mode (``collaborative`` / ``handout``); the two V1 modes.
    mode = serializers.ChoiceField(
        choices=["collaborative", "handout"], required=False, default="collaborative"
    )
    # Document id for ``use`` / ``duplicate`` (must be ``None`` for ``create``).
    document_id = serializers.UUIDField(required=False, allow_null=True)


class DeepLinkCreateView(DeepLinkApiView):
    """``POST /lti/deep-link/`` — create / use / duplicate a document."""

    serializer_class = DeepLinkSerializer

    def post(self, request):
        """
        Handle a deep-link action and return the signed response.

        Sets one ``ltiResourceLink`` content item pointing at the document's
        original Docs URL (``url``) and records a *pending*
        :class:`~lti.models.LtiLink` row, signed as an
        ``LtiDeepLinkingResponse`` JWT the frontend auto-posts to the LMS
        return URL.
        """
        deep_link = self.get_deep_link(request)
        serializer = self.serializer_class(data=request.data)
        serializer.is_valid(raise_exception=True)

        platform = get_platform_provider().get_platform_by_key(
            deep_link.get("platform_key")
        )
        if platform is None:
            logger.warning(
                "LTI deep-link refused, reason=%s",
                LaunchReason.PLATFORM_NOT_FOUND,
            )
            raise PermissionDenied(_("Unknown platform for this deep-link session."))

        data = serializer.validated_data
        action = data["action"]
        mode = data["mode"]
        document_id = data.get("document_id")
        requested_title = data.get("title")

        if action == "create":
            title = requested_title or platform.name
            document = self._create_document(request, platform, title)
        elif action == "use":
            document = self._use_document(request, document_id)
            title = requested_title or document.title or platform.name
        else:  # duplicate
            source = self._resolve_platform_document(request, document_id)
            document = self._duplicate_document(request, platform, source)
            title = requested_title or document.title or platform.name

        deep_link_response = deep_link.copy()
        deep_link_response["context_title"] = deep_link.get("context_title", "")
        jwt_token, return_url = build_deep_link_response(
            request=request,
            deep_link_settings=deep_link_response,
            document=document,
            mode=mode,
            title=title,
            user=request.user,
        )
        # ``data`` travels inside the signed JWT (lti-dl data claim), never as
        # a separate unsigned field.
        return Response({"jwt": jwt_token, "return_url": return_url})

    # ------------------------------------------------------------------
    # Action helpers
    # ------------------------------------------------------------------

    def _resolve_platform_document(self, request, document_id):
        """
        Return a root document the user may use/duplicate, or refuse.

        Only root documents where the user is ``owner``/``administrator`` are
        eligible (matched users only — a ghost already received an empty picker
        list, so attempting ``use``/``duplicate`` is refused outright).
        """
        if is_ghost_user(request.user):
            logger.warning(
                "LTI deep-link refused, reason=%s",
                LaunchReason.DEEP_LINK_DOCUMENT_REFUSED,
            )
            raise PermissionDenied(
                _("Ghost users cannot use or duplicate an existing document.")
            )
        if document_id is None:
            raise ValidationError(
                {"document_id": [_("A document is required for this action.")]}
            )
        try:
            document = Document.objects.get(
                pk=document_id,
                depth=1,
                deleted_at__isnull=True,
                ancestors_deleted_at__isnull=True,
            )
        except Document.DoesNotExist:
            raise ValidationError(
                {"document_id": [_("This document does not exist.")]}
            ) from None
        owned = DocumentAccess.objects.filter(
            document=document,
            user=request.user,
            role__in=PRIVILEGED_ROLES,
        ).exists()
        if not owned:
            logger.warning(
                "LTI deep-link refused, reason=%s",
                LaunchReason.DEEP_LINK_DOCUMENT_REFUSED,
            )
            raise PermissionDenied(_("You do not own this document."))
        return document

    def _service_account_user(self, platform):
        """Return the active user with the platform service-account email, or None."""
        if not platform.service_account_email:
            return None
        return (
            User.objects.filter(email__iexact=platform.service_account_email)
            .filter(is_active=True)
            .first()
        )

    def _owner_users(self, request, platform):
        """
        Return the Users to grant ``owner`` on a created document.

        Always the matched user themself; when the platform configures a
        service account email, that account is also made an owner so the
        platform keeps the document after the launching user is gone. A ghost
        user (no real account) is never on the owner list — a service account
        is then required to own the created document.
        """
        owners = []
        service_user = self._service_account_user(platform)
        if service_user is not None:
            owners.append(service_user)

        if not is_ghost_user(request.user):
            owners.append(request.user)
        elif not owners:
            logger.warning(
                "LTI deep-link refused, reason=%s",
                LaunchReason.DEEP_LINK_NO_SERVICE_ACCOUNT,
            )
            raise PermissionDenied(
                _(
                    "A service account is required to create a document for a ghost user."
                )
            )
        # The launching user and the service account could be the same person
        # in a misconfiguration; keep the owner set unique (DocumentAccess has
        # a (user, document) uniqueness constraint).
        return list({owner.id: owner for owner in owners}.values())

    def _create_document(self, request, platform, title):
        """Create a new root document owned by the matched user + service account."""
        owners = self._owner_users(request, platform)

        with transaction.atomic():
            document = create_tree_node_with_retry(
                lambda: Document.add_root(creator=request.user, title=title)
            )
            DocumentAccess.objects.bulk_create(
                DocumentAccess(document=document, user=owner, role=RoleChoices.OWNER)
                for owner in owners
            )
        logger.info(
            "LTI deep-link created document_id=%s user_id=%s",
            document.id,
            request.user.id,
        )
        return document

    def _use_document(self, request, document_id):
        """Return an existing document the user owns (no duplication)."""
        return self._resolve_platform_document(request, document_id)

    def _duplicate_document(self, request, platform, source_document):
        """
        Duplicate a document the user owns, with descendants, no accesses.

        ``with_descendants=True, with_accesses=False``. The matched user
        is already made ``owner`` of the root duplicate by the core
        duplication service; the platform service account (when configured) is
        granted the same role, mirroring :meth:`_create_document`'s owner set.
        """
        # Fails a ghost without a service account before duplicating.
        self._owner_users(request, platform)

        duplicated = duplicate_document(
            source_document=source_document,
            user=request.user,
            with_descendants=True,
            with_accesses=False,
        )

        service_user = self._service_account_user(platform)
        if service_user is not None and service_user != request.user:
            DocumentAccess.objects.get_or_create(
                document=duplicated,
                user=service_user,
                defaults={"role": RoleChoices.OWNER},
            )

        logger.info(
            "LTI deep-link duplicated document_id=%s from=%s user_id=%s",
            duplicated.id,
            source_document.id,
            request.user.id,
        )
        return duplicated
