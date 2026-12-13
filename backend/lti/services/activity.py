"""
Launch-time resolution of the ``LtiLink`` for a resource-link launch.

The Docs-signed activity reference (``custom.docs_ref``) is replaced by a
``custom.docs_ref``) with a persisted :class:`~lti.models.LtiLink` row per LMS
activity. This module implements the activity resolution algorithm:

1. A valid *pending* row (created by deep linking, or awaiting activation)
   authored by the launching (instructor) user for the document named by the
   launch's ``target_link_uri`` is consumed: it becomes (or re-points) the
   completed row for this activity's ``(platform_key, deployment_id,
   resource_link_id)`` key.
2. Else a completed row already resolves the activity (by that key) and its
   document matches the target (or there is no usable target to compare
   against) -- used as is.
3. Else, when the launch names a target document (a pasted Docs URL) on which
   the launching user -- matched, not a ghost -- is owner or administrator,
   and the LTI role is instructor-like: the *activation screen* lets them
   pick a mode and create/re-point the row.
4. Else, when there is a row or a usable target but the caller may not
   activate it: "waiting for your instructor" (learner) or a rights
   explanation (an unauthorised instructor).
5. Else (no row, no usable target at all): "activity not configured".

``custom.docs_ref``/``custom.docs_mode``, if an LMS sends them, are ignored.
"""

import logging
import re
import secrets
from urllib.parse import urlparse

from django.core.cache import cache
from django.core.exceptions import ValidationError
from django.db import IntegrityError, transaction

from core.choices import RoleChoices
from core.models import Document, User

from lti.enums import LaunchReason, LtiLinkMode, is_instructor_role
from lti.models import LtiLink
from lti.services.identity import is_ghost_user
from lti.services.launch import (
    CLAIM_CONTEXT,
    CLAIM_DEPLOYMENT_ID,
    CLAIM_RESOURCE_LINK,
    CLAIM_TARGET_LINK_URI,
    LaunchError,
    effective_lti_role,
)
from lti.services.logging import log_launch_outcome

logger = logging.getLogger(__name__)

# ``Docs' own origin, path /docs/<uuid>/`` -- anything
# else in ``target_link_uri`` is not a Docs document reference and is ignored.
_TARGET_PATH_RE = re.compile(
    r"^/docs/(?P<id>[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12})/?$"
)

# Single-use activation token (the activation screen's credential): cached
# for 10 minutes, bound to the user who saw the screen.
ACTIVATION_TOKEN_PREFIX = "lti:activation:"  # noqa: S105 -- cache key prefix, not a secret
ACTIVATION_TOKEN_TTL = 10 * 60
_TOKEN_ENTROPY_BYTES = 32

_ACTIVITY_MODES = {LtiLinkMode.COLLABORATIVE, LtiLinkMode.HANDOUT}


def parse_target_document_id(target_link_uri, request):
    """
    Return the Docs document id named by ``target_link_uri``, or ``None``.

    Only a ``target_link_uri`` on Docs' own origin (the request's host) with
    path ``/docs/<uuid>/`` is usable; anything else
    (foreign origin, malformed URL, unrelated path) is ignored.
    """
    if not target_link_uri:
        return None
    try:
        parsed = urlparse(target_link_uri)
    except ValueError:
        return None
    if parsed.netloc != request.get_host():
        return None
    match = _TARGET_PATH_RE.match(parsed.path)
    if not match:
        return None
    return match.group("id")


def _document_or_none(document_id):
    """Return the existing, non-deleted ``Document`` for ``document_id``, or ``None``."""
    if not document_id:
        return None
    try:
        return Document.objects.get(
            pk=document_id,
            deleted_at__isnull=True,
            ancestors_deleted_at__isnull=True,
        )
    except (Document.DoesNotExist, ValidationError, ValueError):
        return None


def _store_activation_token(**payload):
    """Cache ``payload`` under a fresh single-use token; return the token."""
    token = secrets.token_urlsafe(_TOKEN_ENTROPY_BYTES)
    cache.set(f"{ACTIVATION_TOKEN_PREFIX}{token}", payload, ACTIVATION_TOKEN_TTL)
    return token


def consume_activation_token(token):
    """Delete and return the activation payload bound to ``token``, or ``None``."""
    key = f"{ACTIVATION_TOKEN_PREFIX}{token}"
    payload = cache.get(key)
    if payload is None:
        return None
    cache.delete(key)
    return payload


def _activate_pending(*, existing_link, pending_link, resource_link_id, titles):
    """
    Consume ``pending_link``, completing or re-pointing the activity's row.

    When a completed row already exists for this activity's key, it is
    re-pointed to the pending selection's document/mode and the pending row
    is discarded; otherwise the pending row itself is completed in place
    (given its ``resource_link_id``). A concurrent completion of the same key
    (``IntegrityError`` on the unique constraint) is handled by re-fetching
    the row another request just created.
    """
    context_id, context_title, resource_link_title = titles
    if existing_link is not None:
        existing_link.document_id = pending_link.document_id
        existing_link.mode = pending_link.mode
        existing_link.source = pending_link.source
        existing_link.created_by_id = pending_link.created_by_id
        existing_link.context_id = context_id
        existing_link.refresh_titles(context_title, resource_link_title)
        existing_link.save()
        pending_link.delete()
        return existing_link

    pending_link.resource_link_id = resource_link_id
    pending_link.context_id = context_id
    pending_link.refresh_titles(context_title, resource_link_title)
    try:
        pending_link.save()
    except IntegrityError:
        return LtiLink.objects.get(
            platform_key=pending_link.platform_key,
            deployment_id=pending_link.deployment_id,
            resource_link_id=resource_link_id,
        )
    return pending_link


def resolve_resource_link_activity(request, claims, platform, user):  # pylint: disable=too-many-locals
    """
    Resolve the activity of a resource-link launch.

    Returns a dict describing the outcome, always carrying a ``"status"``
    key:

    - ``{"status": "resolved", "link": LtiLink, "mode": str}``: the launch
      proceeds, logging in as ``user`` on ``link.document``.
    - ``{"status": "activation", "token": str, "document": Document,
      "mode": str}``: show the activation screen (``mode`` pre-selected).
    - ``{"status": "waiting"}``: "waiting for your instructor" (learner).
    - ``{"status": "refused"}``: rights explanation (unauthorised instructor).
    - ``{"status": "not_configured"}``: no row, no usable target at all.

    Raises :class:`~lti.services.launch.LaunchError` (``LINK_INACTIVE``,
    ``DOCUMENT_MISSING``) for the terminal failures that are refused
    generically rather than rendered as a frameable page.
    """
    deployment_id = claims.get(CLAIM_DEPLOYMENT_ID)
    resource_link = claims.get(CLAIM_RESOURCE_LINK) or {}
    resource_link_id = resource_link.get("id")
    resource_link_title = (resource_link.get("title") or "")[:255]
    context_claim = claims.get(CLAIM_CONTEXT) or {}
    context_id = (context_claim.get("id") or "")[:255]
    context_title = (context_claim.get("title") or context_claim.get("label") or "")[
        :255
    ]
    titles = (context_id, context_title, resource_link_title)
    lti_role = effective_lti_role(claims)
    is_instructor = is_instructor_role(lti_role)

    target_link_uri = claims.get(CLAIM_TARGET_LINK_URI)
    target_document_id = parse_target_document_id(target_link_uri, request)
    target_document = _document_or_none(target_document_id)

    existing_link = None
    if resource_link_id:
        existing_link = LtiLink.objects.filter(
            platform_key=platform.key,
            deployment_id=deployment_id,
            resource_link_id=resource_link_id,
        ).first()

    # Step 1: the author of a valid pending row for the target document
    # consumes it (ghosts included -- a ghost instructor may still select
    # content through deep linking).
    pending_link = None
    if is_instructor and target_document is not None:
        pending_link = (
            LtiLink.objects.filter(
                platform_key=platform.key,
                deployment_id=deployment_id,
                document_id=target_document.pk,
                resource_link_id__isnull=True,
                is_active=True,
                created_by=user,
            )
            .order_by("-created_at")
            .first()
        )
        if pending_link is not None and pending_link.is_expired:
            pending_link = None

    if pending_link is not None:
        # A deactivated activity stays deactivated: do not consume the
        # pending selection into a link the admin switched off.
        if existing_link is not None and not existing_link.is_active:
            raise LaunchError(LaunchReason.LINK_INACTIVE, platform_id=str(platform.key))
        link = _activate_pending(
            existing_link=existing_link,
            pending_link=pending_link,
            resource_link_id=resource_link_id,
            titles=titles,
        )
        log_launch_outcome(
            LaunchReason.LINK_ACTIVATED,
            platform_key=platform.key,
            link_id=str(link.id),
        )
        return {"status": "resolved", "link": link, "mode": link.mode}

    # Step 2: a completed row for the key, matching the target (or no usable
    # target to compare against).
    if existing_link is not None:
        if not existing_link.is_active:
            raise LaunchError(LaunchReason.LINK_INACTIVE, platform_id=str(platform.key))
        if target_document is None or existing_link.document_id == target_document.pk:
            document = _document_or_none(existing_link.document_id)
            if document is None:
                raise LaunchError(
                    LaunchReason.DOCUMENT_MISSING, platform_id=str(platform.key)
                )
            existing_link.context_id = context_id
            existing_link.refresh_titles(context_title, resource_link_title)
            existing_link.save(
                update_fields=[
                    "context_id",
                    "context_title",
                    "resource_link_title",
                    "last_launch_at",
                ]
            )
            return {
                "status": "resolved",
                "link": existing_link,
                "mode": existing_link.mode,
            }

    # Step 3: the activation screen, for a matched instructor who owns or
    # administers the target document.
    if (
        target_document is not None
        and is_instructor
        and not is_ghost_user(user)
        and target_document.get_role(user) in (RoleChoices.OWNER, RoleChoices.ADMIN)
    ):
        pre_mode = existing_link.mode if existing_link else LtiLinkMode.COLLABORATIVE
        token = _store_activation_token(
            platform_key=platform.key,
            deployment_id=deployment_id,
            resource_link_id=resource_link_id,
            document_id=str(target_document.pk),
            context_id=context_id,
            context_title=context_title,
            resource_link_title=resource_link_title,
            user_id=str(user.id),
            lti_role=lti_role,
        )
        return {
            "status": "activation",
            "token": token,
            "document": target_document,
            "mode": pre_mode,
        }

    # Steps 4/5: not authorised to activate (waiting / refused), or nothing
    # at all to activate (not configured).
    if existing_link is not None or target_document is not None:
        return {"status": "refused" if is_instructor else "waiting"}
    return {"status": "not_configured"}


def _resolve_activation_rights(payload, mode, platform_provider):
    """
    Resolve and re-validate an activation payload's rights.

    Returns ``(platform, user, document)`` on success, or ``None`` when the
    mode is invalid or the platform/user/document/rights do not hold.
    """
    if mode not in _ACTIVITY_MODES:
        return None

    platform = platform_provider.get_platform_by_key(payload["platform_key"])
    if platform is None:
        return None
    try:
        user = User.objects.get(pk=payload["user_id"])
    except (User.DoesNotExist, ValidationError, ValueError):
        return None

    document = _document_or_none(payload["document_id"])
    if (
        document is None
        or not user.is_active
        or is_ghost_user(user)
        or document.get_role(user) not in (RoleChoices.OWNER, RoleChoices.ADMIN)
    ):
        return None

    return platform, user, document


def activate(token, mode, *, platform_provider):
    """
    Consume an activation token, create/re-point the ``LtiLink`` row.

    Resolves the platform and user from the token's own payload (rather than
    requiring the caller to have resolved them first, which would need the
    payload anyway), re-checks the rights at consumption time (the role may
    have changed since the activation screen was rendered): the user must
    still be a matched (non-ghost) owner/administrator of the target
    document, and the mode must be a valid V1 activity mode.

    Returns ``{"link", "platform", "user", "lti_role"}`` on success, or
    ``None`` when the token is unknown/expired/already used, the platform or
    user no longer resolve, or the rights no longer hold.
    """
    payload = consume_activation_token(token)
    if payload is None:
        return None

    rights = _resolve_activation_rights(payload, mode, platform_provider)
    if rights is None:
        return None
    platform, user, document = rights

    with transaction.atomic():
        existing = (
            LtiLink.objects.select_for_update()
            .filter(
                platform_key=payload["platform_key"],
                deployment_id=payload["deployment_id"],
                resource_link_id=payload["resource_link_id"],
            )
            .first()
        )
        if existing is not None and not existing.is_active:
            return None
        link, _created = LtiLink.objects.update_or_create(
            platform_key=payload["platform_key"],
            deployment_id=payload["deployment_id"],
            resource_link_id=payload["resource_link_id"],
            defaults={
                "document": document,
                "mode": mode,
                "source": "url",
                "created_by": user,
                "context_id": payload.get("context_id", ""),
            },
        )
        link.refresh_titles(
            payload.get("context_title", ""), payload.get("resource_link_title", "")
        )
        link.save()
    log_launch_outcome(
        LaunchReason.LINK_ACTIVATED,
        platform_key=platform.key,
        link_id=str(link.id),
    )
    return {
        "link": link,
        "platform": platform,
        "user": user,
        "lti_role": payload["lti_role"],
    }
