"""
Request-scoped LTI middleware, registered when the application is installed
(see ``lti.conf``).

:class:`LtiContextMiddleware` attaches the per-request ``LtiContext`` to
``request.user`` from an ``lti_context`` session dict with the shape:
``{platform_key, link_id, document_id, lti_role, expires_at}``. It resolves
the platform through the configured provider and the launched ``LtiLink``
(must still exist, be active, and point at ``document_id`` -- a Docs-admin
deactivation or re-pointing stops an open session at the next request), and
checks the context is not expired. It also sets the access the session grants
(``User.grant_access``): the launched document and its descendants, with the
role given by the LTI role and the current mode of the activity. A session
whose context is no longer valid is logged out: it was only ever entitled to
the launched document, and keeping it authenticated without its confinement
would open the rest of Docs to it.

The cookies of an LTI session are partitioned by Docs itself, the session
being an embedded session (``core.embedding``).
"""

import logging
from datetime import datetime

from django.contrib.auth import logout
from django.core.exceptions import ValidationError
from django.utils import timezone
from django.utils.deprecation import MiddlewareMixin

from lti.models import LtiLink
from lti.platforms import get_platform_provider
from lti.services.deep_link import DEEP_LINK_SESSION_KEY
from lti.services.roles import LtiContext, map_lti_role_to_choices, set_lti_context

logger = logging.getLogger(__name__)


def _lti_context_expired(expires_at):
    """
    Return True when ``expires_at`` (ISO string) is in the past or invalid.

    An empty ``expires_at`` means "no explicit LTI expiry" — the session TTL
    is the only guard. A non-empty but malformed, or a past, timestamp fails
    closed so the context is never attached from a stale session.
    """
    if not expires_at:
        return False
    try:
        return timezone.now() >= datetime.fromisoformat(expires_at)
    except (TypeError, ValueError) as _:
        return True


class LtiContextMiddleware(MiddlewareMixin):
    """
    Resolve the ``lti_context`` session dict into a per-request ``LtiContext``
    attached to ``request.user``.

    Requires ``request.user`` to be set (must run after
    ``AuthenticationMiddleware``) and ``request.session`` to exist (must run
    after ``SessionMiddleware``). If the platform is no longer configured, the
    link was deactivated or re-pointed, the launched document is gone or the
    context has expired, the session is logged out.
    """

    def process_request(self, request):
        """
        Attach the LTI context of the session and the access it grants, or
        end an invalid session.
        """
        if not request.user.is_authenticated:
            return
        has_lti_context = "lti_context" in request.session
        has_deep_link = request.session.get(DEEP_LINK_SESSION_KEY) is not None
        if not has_lti_context and not has_deep_link:
            return
        if has_lti_context and has_deep_link:
            logger.info(
                "LTI session of user %s ended: conflicting resource-link and deep-link keys",
                request.user.pk,
            )
            logout(request)
            return
        if has_lti_context and DEEP_LINK_SESSION_KEY in request.session:
            # Remove the ``None`` tombstone written by the new-tab hand-off so
            # it does not linger in the first-party session.
            request.session.pop(DEEP_LINK_SESSION_KEY, None)
        if (
            not request.user.is_active
            or request.user.is_staff
            or request.user.is_superuser
        ):
            reason = (
                "user account is inactive"
                if not request.user.is_active
                else "staff/superuser accounts are not allowed"
            )
            logger.info("LTI session of user %s ended: %s", request.user.pk, reason)
            logout(request)
            return
        if not has_lti_context:
            return
        session_context = request.session["lti_context"]
        link = _valid_session_link(session_context)
        if link is None:
            logger.info(
                "LTI session of user %s ended: invalid context", request.user.pk
            )
            logout(request)
            return
        context = LtiContext(
            platform_key=session_context["platform_key"],
            link_id=str(session_context["link_id"]),
            document_id=str(session_context["document_id"]),
            lti_role=session_context.get("lti_role", ""),
            expires_at=session_context.get("expires_at", ""),
        )
        set_lti_context(request.user, context)
        # The launched document and its descendants, with the role the LTI
        # role and the current mode of the activity give (core honours it in
        # roles, abilities, readable documents and the tree).
        request.user.grant_access(
            link.document, map_lti_role_to_choices(context.lti_role, link.mode)
        )


def _session_context_has_required_keys(session_context):
    """Return whether the raw session dict carries the keys we need at all."""
    return bool(
        session_context
        and session_context.get("link_id")
        and session_context.get("document_id")
        and session_context.get("platform_key")
    )


def _resolve_session_link(session_context):
    """
    Resolve the session's ``LtiLink``, or ``None`` when it fails closed.

    The platform must still be provided (an unknown/removed key fails
    closed), and the link must still exist.
    """
    platform_key = session_context["platform_key"]
    if get_platform_provider().get_platform_by_key(platform_key) is None:
        logger.debug("LTI context ignored, unknown platform key: %s", platform_key)
        return None
    try:
        return LtiLink.objects.select_related("document").get(
            pk=session_context["link_id"]
        )
    except (LtiLink.DoesNotExist, ValidationError, ValueError) as error:
        logger.debug("LTI context ignored, invalid link id: %s", error)
        return None


def _valid_session_link(session_context):
    """
    Return the launched ``LtiLink`` of a trusted session context, or None.

    It needs a link id, a document id and a platform key; the platform must
    still be provided (an unknown/removed key fails closed); the launched
    link must still exist, be active, and still point at that document id
    (an admin deactivation or a re-pointing re-selection stops an open
    session here, at the next request); and the context must not be expired.
    """
    if not _session_context_has_required_keys(session_context):
        return None
    link = _resolve_session_link(session_context)
    if link is None or not link.is_active:
        return None
    if str(link.document_id) != str(session_context["document_id"]):
        return None
    document = link.document
    if document.deleted_at is not None or document.ancestors_deleted_at is not None:
        return None
    if _lti_context_expired(session_context.get("expires_at")):
        return None
    return link
