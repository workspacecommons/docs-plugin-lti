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
from django.utils import timezone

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
    is_valid_utf8_str,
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


def _claim_str(mapping, key):
    """Return a clean UTF-8 string claim value from ``mapping``, or ``""``."""
    value = mapping.get(key) if isinstance(mapping, dict) else None
    return value if is_valid_utf8_str(value) else ""


def parse_target_document_id(target_link_uri, request):
    """
    Return the Docs document id named by ``target_link_uri``, or ``None``.

    Only a ``target_link_uri`` on Docs' own origin (the request's host) with
    path ``/docs/<uuid>/`` is usable; anything else
    (foreign origin, malformed URL, unrelated path) is ignored.
    """
    if not is_valid_utf8_str(target_link_uri) or not target_link_uri:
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
    """Atomically delete and return the activation payload bound to ``token``, or ``None``."""
    key = f"{ACTIVATION_TOKEN_PREFIX}{token}"
    payload = cache.get(key)
    if payload is None or not cache.delete(key):
        return None
    return payload


def _repoint_existing_from_pending(existing_link, pending_link, titles):
    """Atomically re-point ``existing_link`` from ``pending_link`` under PK-ordered locks."""
    context_id, context_title, resource_link_title = titles
    ids = sorted({existing_link.pk, pending_link.pk})
    locked = {
        row.pk: row
        for row in LtiLink.objects.select_for_update().filter(pk__in=ids).order_by("pk")
    }
    locked_existing = locked.get(existing_link.pk)
    locked_pending = locked.get(pending_link.pk)
    if (locked_existing is not None and not locked_existing.is_active) or (
        locked_pending is not None and not locked_pending.is_active
    ):
        raise LaunchError(
            LaunchReason.LINK_INACTIVE,
            platform_id=str(pending_link.platform_key),
        )
    if (
        locked_existing is None
        or locked_pending is None
        or locked_pending.resource_link_id is not None
    ):
        return None
    locked_existing.document_id = locked_pending.document_id
    locked_existing.mode = locked_pending.mode
    locked_existing.source = locked_pending.source
    locked_existing.created_by_id = locked_pending.created_by_id
    locked_existing.context_id = context_id
    locked_existing.refresh_titles(context_title, resource_link_title)
    locked_existing.save()
    locked_pending.delete()
    return locked_existing


def _activate_pending(*, existing_link, pending_link, resource_link_id, titles):
    """
    Consume ``pending_link``, completing or re-pointing the activity's row.

    Locks the participating rows inside a single transaction so an intervening
    admin deactivation (``is_active=False``) is never overwritten back to
    ``True`` and a pending row cannot be double-consumed by two concurrent
    launches for different ``resource_link_id`` values. A concurrent completion
    of the same activity triple (``IntegrityError`` or ``ValidationError`` from
    ``BaseModel.full_clean()``) recovers the winning row while respecting its
    ``is_active`` state.
    """
    context_id, context_title, resource_link_title = titles
    with transaction.atomic():
        if existing_link is not None:
            return _repoint_existing_from_pending(existing_link, pending_link, titles)

        locked_pending = (
            LtiLink.objects.select_for_update().filter(pk=pending_link.pk).first()
        )
        if locked_pending is not None and not locked_pending.is_active:
            raise LaunchError(
                LaunchReason.LINK_INACTIVE,
                platform_id=str(pending_link.platform_key),
            )
        if locked_pending is None or locked_pending.resource_link_id is not None:
            return None

        locked_pending.resource_link_id = resource_link_id
        locked_pending.context_id = context_id
        locked_pending.refresh_titles(context_title, resource_link_title)
        try:
            with transaction.atomic():
                locked_pending.save()
        except (IntegrityError, ValidationError):
            winning = (
                LtiLink.objects.select_for_update()
                .filter(
                    platform_key=locked_pending.platform_key,
                    deployment_id=locked_pending.deployment_id,
                    resource_link_id=resource_link_id,
                )
                .first()
            )
            if winning is None:
                raise
            if not winning.is_active:
                raise LaunchError(
                    LaunchReason.LINK_INACTIVE,
                    platform_id=str(locked_pending.platform_key),
                ) from None
            return winning
        return locked_pending


def _find_pending_link(platform, deployment_id, target_document, user, existing_link):
    """
    Return the launching instructor's usable pending ``LtiLink``, or ``None``.

    Refuses with ``LINK_INACTIVE`` when an administrator switched off the
    pending selection unless an active completed row already resolves this
    exact target document.
    """
    pending_link = (
        LtiLink.objects.filter(
            platform_key=platform.key,
            deployment_id=deployment_id,
            document_id=target_document.pk,
            resource_link_id__isnull=True,
            created_by=user,
        )
        .order_by("-created_at")
        .first()
    )
    if pending_link is None or pending_link.is_expired:
        return None
    if not pending_link.is_active:
        if (
            existing_link is None
            or not existing_link.is_active
            or existing_link.document_id != target_document.pk
        ):
            raise LaunchError(LaunchReason.LINK_INACTIVE, platform_id=str(platform.key))
        return None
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
    raw_resource_link = claims.get(CLAIM_RESOURCE_LINK)
    resource_link = raw_resource_link if isinstance(raw_resource_link, dict) else {}
    resource_link_id = _claim_str(resource_link, "id") or None
    resource_link_title = _claim_str(resource_link, "title")[:255]
    raw_context = claims.get(CLAIM_CONTEXT)
    context_claim = raw_context if isinstance(raw_context, dict) else {}
    context_id = _claim_str(context_claim, "id")[:255]
    context_title = (
        _claim_str(context_claim, "title") or _claim_str(context_claim, "label")
    )[:255]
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
    pending_link = (
        _find_pending_link(
            platform, deployment_id, target_document, user, existing_link
        )
        if is_instructor and target_document is not None
        else None
    )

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
        if link is not None:
            log_launch_outcome(
                LaunchReason.LINK_ACTIVATED,
                platform_key=platform.key,
                link_id=str(link.id),
            )
            return {"status": "resolved", "link": link, "mode": link.mode}
        # Another concurrent launch consumed or deleted the pending row;
        # refresh ``existing_link`` so step 2 sees the committed state.
        if resource_link_id:
            existing_link = LtiLink.objects.filter(
                platform_key=platform.key,
                deployment_id=deployment_id,
                resource_link_id=resource_link_id,
            ).first()

    # Step 2: a completed row for the key, matching the target (or no usable
    # target to compare against).
    if existing_link is not None:
        if not existing_link.is_active:
            raise LaunchError(LaunchReason.LINK_INACTIVE, platform_id=str(platform.key))
        if target_document_id is not None and target_document is None:
            raise LaunchError(
                LaunchReason.DOCUMENT_MISSING, platform_id=str(platform.key)
            )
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
    if not isinstance(mode, str) or mode not in _ACTIVITY_MODES:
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

    lookup = {
        "platform_key": payload["platform_key"],
        "deployment_id": payload["deployment_id"],
        "resource_link_id": payload["resource_link_id"],
    }
    context_title = payload.get("context_title", "")
    resource_link_title = payload.get("resource_link_title", "")
    with transaction.atomic():
        try:
            with transaction.atomic():
                link, created = LtiLink.objects.select_for_update().get_or_create(
                    **lookup,
                    defaults={
                        "document": document,
                        "mode": mode,
                        "source": "url",
                        "created_by": user,
                        "context_id": payload.get("context_id", ""),
                        "context_title": (context_title or "")[:255],
                        "resource_link_title": (resource_link_title or "")[:255],
                        "last_launch_at": timezone.now(),
                    },
                )
        except (IntegrityError, ValidationError):
            link = LtiLink.objects.select_for_update().filter(**lookup).first()
            if link is None:
                raise
            created = False

        if not link.is_active:
            log_launch_outcome(
                LaunchReason.LINK_INACTIVE,
                platform_key=platform.key,
                link_id=str(link.id),
                level=logging.WARNING,
            )
            return None

        if not created:
            link.document = document
            link.mode = mode
            link.source = "url"
            link.created_by = user
            link.context_id = payload.get("context_id", "")
            link.refresh_titles(context_title, resource_link_title)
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
