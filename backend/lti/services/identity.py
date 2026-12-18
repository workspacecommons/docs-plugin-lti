"""
LTI user resolution.

``resolve_user`` is the single entry point by which the LTI launch view turns
an id_token into a Docs user. It implements the identity rules:

- ``auto_match_user=True``: match an existing Docs user whose
  ``match_user_field`` holds the value of the ``match_claim`` of the launch
  (both ``email`` by default). Exactly one active match is used; anything else
  (no match, several matches, an inactive match or a missing claim) falls back
  to a ghost resolved exactly like mode False. Docs never creates real users
  through LTI.
- ``auto_match_user=False``: a ghost user found or created by a deterministic,
  structured ``sub`` (HMAC-SHA256 keyed with ``LTI_GHOST_SUB_SECRET``).
"""

import hashlib
import hmac
import logging
import uuid

from django.conf import settings
from django.contrib.auth import get_user_model
from django.contrib.auth.hashers import make_password
from django.core.exceptions import ValidationError
from django.db import IntegrityError, transaction

from lti.enums import LaunchReason
from lti.platforms import MATCH_CLAIMS
from lti.services.launch import CLAIM_CONTEXT, LaunchError, is_valid_utf8_str

logger = logging.getLogger(__name__)

User = get_user_model()

# Prefix of a ghost user's deterministic ``sub``.
GHOST_SUB_PREFIX = "lti:"

# ``"lti:<platform_key>:"`` where platform_key is the HMAC key of the
# platform's configured ``key`` (a UUID string, 36 chars).
_PLATFORM_SUB_PREFIX = f"{GHOST_SUB_PREFIX}{{}}:"

# Ghost users get no email and an unusable password: they authenticate only
# through the LTI session, never through a password or SSO.
_GHOST_PASSWORD = make_password(None)


# Matches Docs' ``core.User.full_name`` CharField max_length.
_MAX_GHOST_FULL_NAME_LENGTH = 100


def _key(platform, kind, value):
    """
    Return a deterministic HMAC-SHA256 keyed UUID string.

    This is the building block of ghost ``sub`` values. It is NOT plain
    ``uuid5``: the ``sub`` is exposed by the API, so it must not be
    recomputable by guessing an email or a raw LMS id. It is NOT keyed with
    ``SECRET_KEY``: rotating ``SECRET_KEY`` would turn every existing ghost
    into a new user, so a dedicated secret (``LTI_GHOST_SUB_SECRET``) is used.
    """
    digest = hmac.new(
        settings.LTI_GHOST_SUB_SECRET.encode(),
        f"{platform.key}:{kind}:{value}".encode(),
        hashlib.sha256,
    ).digest()
    return str(uuid.UUID(bytes=digest[:16]))


def _platform_key(platform):
    """
    Return the HMAC key standing for the platform in ghost ``sub`` values.

    The platform's configured ``key`` is a free-form slug since platforms come
    from a provider; hashing it keeps the documented UUID-shaped
    ``sub`` format and does not expose the configuration key.
    """
    return _key(platform, "platform", platform.key)


def ghost_sub(platform, context_id, lti_sub):
    """
    Build the deterministic structured ``sub`` of a ghost user.

    Format: ``lti:<platform_id>:<context_key|->:<user_key>`` where
    ``context_key`` is the HMAC key over the context when
    ``ghost_user_per_context`` is true and a context id is present, else the
    literal ``-``; ``user_key`` is the HMAC key over the LMS subject.
    """
    if context_id and platform.ghost_user_per_context:
        context_key = _key(platform, "context", context_id)
    else:
        context_key = "-"
    user_key = _key(platform, "user", lti_sub)
    return f"{GHOST_SUB_PREFIX}{_platform_key(platform)}:{context_key}:{user_key}"


def ghost_users_for_platform(platform):
    """Return a queryset of the ghost users bound to a platform."""
    return User.objects.filter(
        sub__startswith=_PLATFORM_SUB_PREFIX.format(_platform_key(platform))
    )


def ghost_users_for_context(platform, context_id):
    """Return a queryset of the ghost users bound to a (platform, context)."""
    if context_id and platform.ghost_user_per_context:
        context_key = _key(platform, "context", context_id)
    else:
        context_key = "-"
    return User.objects.filter(
        sub__startswith=(
            f"{_PLATFORM_SUB_PREFIX.format(_platform_key(platform))}{context_key}:"
        )
    )


def is_ghost_user(user):
    """
    Return whether ``user`` is an LTI ghost user (deterministic ``sub``).

    Ghost users are the only ones whose ``sub`` starts with the ``lti:``
    prefix (see :func:`ghost_sub`); every other user (matched Docs accounts,
    OIDC-provisioned accounts) has a different ``sub`` shape. Used by launch
    resolution to decide whether a caller may activate a
    pending link or a pasted-URL activity: only a matched (non-ghost) user
    can be an owner/administrator of a Docs document.
    """
    return bool(user.sub) and user.sub.startswith(GHOST_SUB_PREFIX)


def resolve_user(platform, claims):
    """
    Resolve the Docs user of an LTI launch.

    - ``auto_match_user=False``: always the ghost user found/created by the
      deterministic structured ``sub``.
    - ``auto_match_user=True``: the existing Docs user if exactly one active
      user matches the launch on the claim and field of the platform;
      otherwise (no match, several matches, an inactive match or a missing
      claim) the ghost user. Docs never creates real users through LTI.
    """
    if platform.auto_match_user:
        user = _match_existing_user(platform, claims)
        if user is not None:
            return user
    return _get_or_create_ghost(platform, claims)


def _claim_value(claims, path):
    """
    Return the string found at ``path`` in the claims, stripped.

    None when the claim is missing, empty or not a string.
    """
    value = claims
    for name in path:
        if not isinstance(value, dict):
            return None
        value = value.get(name)
    if not is_valid_utf8_str(value):
        return None
    return value.strip() or None


def _match_existing_user(platform, claims):
    """
    Return the single active user matching the launch, or None.

    The ``match_claim`` of the platform is compared with the
    ``match_user_field`` of the Docs users: ignoring case for an email, exactly
    for any other field. Ghosts are never matched. A missing or non-string
    claim, no match, several matches or an inactive match all return None.
    """
    value = _claim_value(claims, MATCH_CLAIMS[platform.match_claim])
    if value is None:
        return None
    field = platform.match_user_field
    lookup = "iexact" if field == "email" else "exact"
    candidates = list(
        User.objects.filter(**{f"{field}__{lookup}": value}).exclude(
            sub__startswith=GHOST_SUB_PREFIX
        )[:2]
    )
    if len(candidates) != 1 or not candidates[0].is_active:
        return None
    return candidates[0]


def _get_or_create_ghost(platform, claims):
    """
    Find or create the deterministic ghost user of an LTI launch.

    The ``sub`` is built from the platform, the context (course) and the LMS
    subject via ``ghost_sub``, so re-launches by the same LMS subject in the
    same course resolve to the same ghost. The create race is handled with an
    ``IntegrityError`` → re-fetch.
    """
    lti_sub = claims.get("sub")
    if not is_valid_utf8_str(lti_sub) or not lti_sub:
        raise ValueError("Cannot resolve a ghost user without a `sub` claim.")
    context = claims.get(CLAIM_CONTEXT)
    raw_context_id = context.get("id") if isinstance(context, dict) else None
    context_id = raw_context_id if is_valid_utf8_str(raw_context_id) else None
    sub = ghost_sub(platform, context_id, lti_sub)

    user = User.objects.filter(sub=sub).first()
    if user is not None:
        if not user.is_active:
            raise LaunchError(
                LaunchReason.INVALID_CLAIMS, platform_id=str(platform.key)
            )
        return user

    raw_name = claims.get("name")
    full_name = (
        raw_name[:_MAX_GHOST_FULL_NAME_LENGTH] if is_valid_utf8_str(raw_name) else ""
    )
    try:
        with transaction.atomic():
            user = User.objects.create(
                sub=sub,
                email=None,
                full_name=full_name,
                password=_GHOST_PASSWORD,
                # A learning platform user is not discovering Docs: no
                # onboarding.
                is_first_connection=False,
            )
    except (IntegrityError, ValidationError) as err:
        # A concurrent launch created the same ghost; return it. The re-fetch
        # happens after the aborted transaction has rolled back.
        try:
            user = User.objects.get(sub=sub)
        except User.DoesNotExist:
            raise err from None
        if not user.is_active:
            raise LaunchError(
                LaunchReason.INVALID_CLAIMS, platform_id=str(platform.key)
            ) from None
    return user
