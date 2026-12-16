"""
DRF permission layer confining LTI sessions to the launched document.

Any session carrying an ``lti_context`` (see ``lti.middleware.LtiContextMiddleware``
and ``lti.services.roles``) is confined by this permission class to the
document subtree of the launched document (the context carries
``document_id`` alongside the resolved ``LtiLink``'s id), and refused entirely
from sharing-management and document-listing endpoints.

A session opened by a deep-linking launch carries no ``lti_context`` (no
activity yet) but is confined as well: it may only reach its own profile,
the deep-link API being served by views outside these viewsets.

Two distinct rules for a session carrying an ``lti_context``:

1. **Sharing refusal**: certain endpoints are forbidden for *any* session
   carrying an ``lti_context`` — matched (non-ghost) or ghost, editor or
   reader. These are the sharing-management endpoints (accesses, invitations,
   ask-for-access, link-configuration) and the document/user listing and
   creation surfaces (root list/create, all, search, trashbin, favorites,
   user search). An LTI session is meant to be confined to the launched
   document; it must not browse, share, or reconfigure anything.

2. **Document confinement**: document detail and sub-document endpoints are
   forbidden unless the target document's path is within the launched
   document's subtree.

The class is a no-op when the user carries no ``lti_context``, so adding it
to a viewset's permission list changes nothing for normal (non-LTI) sessions,
nor for the server-to-server endpoints (``content_updated``,
``create_for_owner``) whose authentication never yields an ``lti_context``
user.
"""

from collections.abc import Mapping
from urllib.parse import urlparse

from django.conf import settings
from django.core.exceptions import ValidationError
from django.utils.translation import gettext_lazy as _

from rest_framework import permissions

from core.enums import MEDIA_STORAGE_URL_PATTERN
from core.models import Document

from lti.services.deep_link import DEEP_LINK_SESSION_KEY
from lti.services.roles import get_lti_context

# Viewset module/class names whose *every* endpoint is forbidden for an LTI
# session. These are the sharing-management and ask-for-access surfaces (the
# ``accesses`` / ``invitations`` sharing-refusal viewsets).
_DENY_ALL_VIEWSETS = {
    "DocumentAccessViewSet",
    "InvitationViewset",
    "DocumentAskForAccessViewSet",
}

# DocumentViewSet actions forbidden for *any* LTI session: the root document
# list/create, the document-listing actions, and ``link_configuration``
# (sharing refusal). Everything else on the viewset is either subtree-gated
# (a detail action carrying a document ``pk``) or handled specially
# (``media_auth``).
_DENY_DOCUMENT_ACTIONS = {
    "list",
    "create",
    "duplicate",
    "all",
    "search",
    "trashbin",
    "favorite_list",
    "link_configuration",
}

# Move positions that place the moved document *inside* target_document_id
# rather than beside it as a sibling (required when target is the launched root).
_CHILD_MOVE_POSITIONS = frozenset({"first-child", "last-child"})

# Sentinel distinguishing "document not yet resolved" from "resolved to None"
# in LtiPermission._resolve_document's per-request memoization.
_UNSET = object()


class LtiPermission(permissions.BasePermission):
    """
    Confine LTI sessions to the launched document's subtree.

    No-op when the request carries no LTI context. When it does:

    - ``has_permission`` refuses sharing-management, user-search, and
      document-listing endpoints outright (sharing refusal), checks that
      any detail action's target document (from the URL ``pk``) lies within
      the launched document's subtree, and checks the parent document of the
      nested viewsets (threads, comments) via ``resource_id``.
    - ``has_object_permission`` checks that the object belongs to a document
      within the launched document's subtree.

    The launched document (from ``lti_context.document_id``) is memoized on
    the instance so ``has_permission`` and ``has_object_permission`` (both
    run in a single request for object actions) issue the lookup at most
    once.
    """

    message = _("Access through an LTI session is restricted to the launched document.")

    def __init__(self):
        """Initialise the per-request document cache."""
        super().__init__()
        self._lti_document = _UNSET

    def has_permission(self, request, view):
        """Refuse out-of-scope viewsets/actions for LTI sessions."""
        context = get_lti_context(request.user)
        if context is None:
            return self._deep_link_session_allows(request, view)

        viewset_name = type(view).__name__

        # Sharing refusal: the sharing-management/ask-for-access viewsets, user
        # search, document-listing/creation actions and ``link-configuration``
        # are wholly off-limits for any LTI session.
        is_sharing_refusal = (
            viewset_name in _DENY_ALL_VIEWSETS
            or (viewset_name == "UserViewSet" and view.action == "list")
            or (
                viewset_name == "DocumentViewSet"
                and view.action in _DENY_DOCUMENT_ACTIONS
            )
        )
        if is_sharing_refusal:
            return False

        # media_auth (detail=False, document in the Nginx original-URL header
        # rather than the path): refuse when the attachment's document lies
        # outside the LTI subtree. When the header/document cannot be
        # resolved, defer (return True) and let the action decide.
        if viewset_name == "DocumentViewSet" and view.action == "media_auth":
            return self._media_auth_in_subtree(request, context)

        # For DocumentViewSet detail actions, the target document id is in the
        # URL as ``pk``. This covers ``tree`` and any action that reads the
        # document directly rather than through ``get_object()`` (where object
        # permission would otherwise run).
        if (
            viewset_name == "DocumentViewSet"
            and view.action is not None
            and "pk" in view.kwargs
        ):
            return self._document_id_in_subtree(view.kwargs["pk"], context) and (
                view.action != "move"
                or self._move_stays_in_subtree(request, view, context)
            )

        # For the nested viewsets (threads, comments) the parent document id
        # is in the URL as ``resource_id``. Refuse when that document lies
        # outside the LTI subtree.
        if viewset_name in ("ThreadViewSet", "CommentViewSet"):
            resource_id = view.kwargs.get("resource_id")
            if resource_id:
                return self._document_id_in_subtree(resource_id, context)

        return True

    def has_object_permission(self, request, view, obj):
        """Refuse objects outside the LTI launched document's subtree."""
        context = get_lti_context(request.user)
        if context is None:
            return True

        viewset_name = type(view).__name__

        # Objects belonging to the document-based viewsets: confine to the
        # subtree. The document object differs per viewset (Document itself,
        # Thread.document, Comment.thread.document).
        if viewset_name in ("DocumentViewSet", "ThreadViewSet", "CommentViewSet"):
            if viewset_name == "DocumentViewSet":
                document = obj
            elif viewset_name == "ThreadViewSet":
                document = obj.document
            else:
                document = obj.thread.document
            return self._document_in_subtree(document, context)

        # UserViewSet objects are the requesting user themself (IsSelf still
        # gates it): LTI sessions may update their own profile fields. Every
        # other viewset (including the sharing-management ones, already refused
        # in has_permission) is refused defensively.
        return viewset_name == "UserViewSet"

    # ------------------------------------------------------------------
    # Helpers
    # ------------------------------------------------------------------

    @staticmethod
    def _deep_link_session_allows(request, view):
        """
        Return whether a request without an LTI context may go on.

        A deep-linking session only needs the deep-link API, which these
        viewsets do not serve, and its own profile: the rest of the API would
        hand the whole account to whoever the platform says the user is.
        Expired settings stay confined too. Any other session is not an LTI
        one and is left alone.
        """
        if DEEP_LINK_SESSION_KEY not in getattr(request, "session", {}):
            return True
        return type(view).__name__ == "UserViewSet" and view.action != "list"

    def _resolve_document(self, context):
        """
        Resolve the launched Document of an LtiContext (memoized), or None.

        Returns None when the document id is missing or malformed — such a
        case must fail closed.
        """
        if self._lti_document is not _UNSET:
            return self._lti_document
        try:
            document = Document.objects.only("path").get(pk=context.document_id)
        except Document.DoesNotExist, ValidationError, ValueError:
            self._lti_document = None
            return None
        self._lti_document = document
        return document

    def _document_in_subtree(self, document, context):
        """Return True when ``document.path`` is inside the launched document's subtree."""
        launched = self._resolve_document(context)
        if launched is None:
            return False
        return document.path.startswith(launched.path)

    def _move_stays_in_subtree(self, request, view, context):
        """Keep DocumentViewSet.move destinations inside the launched subtree."""
        launched = self._resolve_document(context)
        if launched is None:
            return False
        try:
            source = Document.objects.only("path").get(pk=view.kwargs["pk"])
        except Document.DoesNotExist, ValidationError, ValueError:
            return False
        if source.pk == launched.pk:
            return False
        data = getattr(request, "data", None)
        if not isinstance(data, Mapping):
            return False
        target_id = data.get("target_document_id")
        if not target_id:
            return False
        try:
            target = Document.objects.only("path").get(pk=target_id)
        except Document.DoesNotExist, ValidationError, ValueError:
            return False
        if not self._document_in_subtree(target, context):
            return False
        if target.pk == launched.pk:
            position = data["position"] if "position" in data else "first-child"
            return isinstance(position, str) and position in _CHILD_MOVE_POSITIONS
        return True

    def _document_id_in_subtree(self, document_id, context):
        """Resolve a document by id and test subtree membership; fail closed."""
        try:
            document = Document.objects.only("path").get(pk=document_id)
        except Document.DoesNotExist, ValidationError, ValueError:
            return False
        return self._document_in_subtree(document, context)

    def _media_auth_in_subtree(self, request, context):
        """
        Return True when a media_auth subrequest's document is in the subtree.

        ``media_auth`` is detail=False and holds the target document id in the
        Nginx original-URL header, not in the request path. If the header or
        the document id cannot be resolved, defer (return True) and let the
        action's own logic decide — it 403s on missing/malformed headers.
        """
        original_url = request.META.get(settings.MEDIA_AUTH_ORIGINAL_URL_HEADER)
        if not original_url:
            return True

        try:
            match = MEDIA_STORAGE_URL_PATTERN.search(urlparse(original_url).path)
            if match is None:
                return True
            document_id = match.groupdict()["pk"]
        except ValueError, AttributeError, KeyError:
            return True

        try:
            document = Document.objects.only("path").get(pk=document_id)
        except Document.DoesNotExist, ValidationError, ValueError:
            return True

        return self._document_in_subtree(document, context)
