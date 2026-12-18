"""
LTI 1.3 launch handshake: id_token verification.

This service owns the cryptographic and claim-level verification of an
LTI 1.3 ``id_token`` on the ``POST /api/v1.0/lti/launch/`` path:

- identifies the :class:`~lti.platforms.Platform` from the token's
  ``iss``/``aud`` claims (read without trusting the signature, enough to pick
  the platform whose JWKS to verify against),
- verifies the signature with the project's existing
  :class:`~core.services.jwt_services.JWKSClient` (fetch/cache, one re-fetch
  on an unknown ``kid`` then fail -- no bespoke JWKS handling reimplemented),
- verifies the LTI claims (``iss``/``aud``/``azp``, ``exp``/``iat``, single-use
  ``nonce``, ``deployment_id`` membership, ``message_type``/``version`` and
  the claims required for an ``LtiResourceLinkRequest``).

Resolving the launched activity itself (the ``LtiLink`` row, the pending-row
activation, and the activation screen for a pasted Docs URL)
lives in :mod:`lti.services.activity`, which this module does not import (it
is imported the other way around, by the view) to keep JWT verification free
of model/DB concerns.

The view keeps orchestration (state cookie check, user login, session
plumbing, response) thin and delegates all verification to this module.
"""

import logging

from django.core.cache import cache

import jwt

from core.services.jwt_services import JWKSClient, JWKSError

from lti.enums import LaunchReason, is_instructor_role
from lti.platforms import get_platform_provider
from lti.services.deep_link import extract_deep_link_settings

logger = logging.getLogger(__name__)

# Time-To-Live of a pending login's state / nonce cache entry, in seconds
# (5 minutes).
LAUNCH_STATE_TTL = 5 * 60

NONCE_CACHE_PREFIX = "lti:nonce:"
NONCE_CACHE_TTL = LAUNCH_STATE_TTL

# Server-side storage for the ``state`` binding. Two complementary
# entries, both single-use where it matters and both keyed by the ``state``
# value so the launch can look them up from the ``state`` the platform echoes:
#
# - ``STATE_CACHE_PREFIX + state`` holds the state server-side and is the
#   **fallback** path — used when the login request carried no
#   ``lti_storage_target`` (the LMS does not support IMS client-side
#   postMessage storage). It is consumed (single-use) at launch.
# - ``STORAGE_TARGET_CACHE_PREFIX + state`` records the ``lti_storage_target``
#   the LMS sent at login for a postMessage-path login, so the launch response
#   knows which target to call ``lti.get_data`` on to recover the state the
#   Tool stored client-side.
STATE_CACHE_PREFIX = "lti:state:"
STATE_CACHE_TTL = LAUNCH_STATE_TTL
STORAGE_TARGET_CACHE_PREFIX = "lti:storage_target:"

LTI_VERSION = "1.3.0"
RESOURCE_LINK_MESSAGE_TYPE = "LtiResourceLinkRequest"
# Deep Linking: an LMS instructs Docs to offer the instructor a
# document picker/creator. ``verify_id_token`` accepts this message type in
# addition to ``LtiResourceLinkRequest``; the launch view branches on it.
DEEP_LINKING_MESSAGE_TYPE = "LtiDeepLinkingRequest"

# Namespaced LTI 1.3 claims.
CLAIM_DEPLOYMENT_ID = "https://purl.imsglobal.org/spec/lti/claim/deployment_id"
CLAIM_MESSAGE_TYPE = "https://purl.imsglobal.org/spec/lti/claim/message_type"
CLAIM_VERSION = "https://purl.imsglobal.org/spec/lti/claim/version"
CLAIM_RESOURCE_LINK = "https://purl.imsglobal.org/spec/lti/claim/resource_link"
CLAIM_CONTEXT = "https://purl.imsglobal.org/spec/lti/claim/context"
CLAIM_ROLES = "https://purl.imsglobal.org/spec/lti/claim/roles"
# The URL the LMS launches: Docs' own activity-resolution logic
# parses it to find which Docs document a pasted-URL/first-ever launch
# names, instead of a Docs-signed ``custom.docs_ref`` (removed, superseded by
# ``LtiLink``). ``custom.docs_ref``/``custom.docs_mode``, if an LMS still
# sends them (a stale cached activity), are ignored -- the mode and document
# live only on the ``LtiLink``.
CLAIM_TARGET_LINK_URI = "https://purl.imsglobal.org/spec/lti/claim/target_link_uri"
# The claim the LMS uses to tell the tool the learner's language: a BCP 47
# tag (``locale``) such as ``fr-FR`` or ``de``.
CLAIM_LAUNCH_PRESENTATION = (
    "https://purl.imsglobal.org/spec/lti/claim/launch_presentation"
)

# Clock-skew leeway (seconds) tolerated when checking exp/iat. Small, kept so
# a healthy platform a few seconds off does not fail the launch.
JWT_LEEWAY = 5


class LaunchError(Exception):
    """
    Raised when an LTI launch must be refused, carrying a stable reason.

    :param reason: a :class:`LaunchReason` value describing the failure.
    :param platform_id: the id of the platform the launch claimed (when known),
        for structured logging; never the raw id_token or full claims.
    """

    def __init__(self, reason, platform_id=None):
        self.reason = reason
        self.platform_id = platform_id
        super().__init__(f"LTI launch refused, reason={reason}")


def store_nonce(nonce):
    """Persist a single-use nonce in the cache for the launch window."""
    cache.set(f"{NONCE_CACHE_PREFIX}{nonce}", nonce, NONCE_CACHE_TTL)


def store_state(state):
    """
    Persist a state server-side for the launch window (fallback path).

    Single-use: the entry is deleted (``consume_state``) on the first launch
    that echoes it. Demand no success acknowledgment — the cache insertion is
    atomic under ``django.core.cache``.
    """
    cache.set(f"{STATE_CACHE_PREFIX}{state}", state, STATE_CACHE_TTL)


def consume_state(state):
    """
    Delete a server-side state and report whether it had been issued.

    Deletes on read so a replayed ``state`` (the same value POSTed twice) is
    refused on the second attempt — exactly the single-use semantics as
    :func:`consume_nonce`.
    """
    return bool(cache.delete(f"{STATE_CACHE_PREFIX}{state}"))


def store_storage_target(state, target, origin):
    """
    Record the ``lti_storage_target`` bound to a postMessage-path state.

    The LMS sends ``lti_storage_target`` only on the OIDC login initiation; the
    launch POST does not repeat it. Storing it server-side keyed by ``state``
    lets the launch response recover the target it must call
    ``lti.get_data`` on to get the state back from the client-side storage,
    with the ``origin`` of the platform's authorization endpoint: the only
    origin the messages may be sent to, and accepted from.
    """
    cache.set(
        f"{STORAGE_TARGET_CACHE_PREFIX}{state}",
        {"target": target, "origin": origin},
        STATE_CACHE_TTL,
    )


def get_storage_target(state):
    """
    Return the ``{target, origin}`` bound to a state, or ``None``.

    ``None`` (entry absent or expired) means the launch is either on the
    server-side fallback path (state itself is in the cache) or a forged/expired
    state — the view must decide which before trusting it.
    """
    return cache.get(f"{STORAGE_TARGET_CACHE_PREFIX}{state}")


def consume_storage_target(state):
    """
    Delete a postMessage-path state and report whether it had been issued.

    Used by the postMessage second pass: the server only accepts a ``state``
    that Docs itself issued at login for the postMessage path, once. The
    client-side ``lti.get_data`` comparison binds it to the browser; this
    check makes sure a request forged directly against the launch endpoint
    cannot skip the binding with an arbitrary or replayed state.
    """
    return bool(cache.delete(f"{STORAGE_TARGET_CACHE_PREFIX}{state}"))


def consume_nonce(nonce):
    """
    Delete a single-use nonce and report whether it had been issued.

    Deleting on read is what makes a replayed nonce detectable: the second
    launch carrying the same nonce finds nothing left and is refused.
    """
    # ``cache.delete`` reports whether the key existed, so checking and
    # consuming happen in one atomic operation (no get-then-delete race).
    return bool(cache.delete(f"{NONCE_CACHE_PREFIX}{nonce}"))


def decode_unverified_id_token(id_token):
    """
    Decode an id_token's claims without trusting its signature.

    Needed to identify which platform the token claims to come from (its
    ``iss``/``aud``) before verifying the signature against that platform's
    JWKS. Never used to accept a launch on its own.
    """
    try:
        return jwt.decode(id_token, options={"verify_signature": False})
    except jwt.PyJWTError as err:
        raise LaunchError(LaunchReason.BAD_SIGNATURE) from err


def find_platform(claims):
    """
    Return the active platform claimed by an id_token, else refuse.

    The token's ``iss`` names the platform and its ``aud`` (or ``azp`` when
    present) names the tool's ``client_id`` on that platform.
    """
    issuer = claims.get("iss")
    aud = claims.get("aud")
    azp = claims.get("azp")
    client_ids = (
        [azp] if azp else (aud if isinstance(aud, list) else [aud] if aud else [])
    )

    if not issuer or not client_ids:
        raise LaunchError(LaunchReason.PLATFORM_NOT_FOUND)

    platform = None
    for client_id in client_ids:
        platform = get_platform_provider().get_platform(issuer, client_id)
        if platform is not None:
            break
    if platform is None:
        raise LaunchError(LaunchReason.PLATFORM_NOT_FOUND)
    return platform


def verify_id_token(id_token, platform):
    """
    Verify an id_token against a platform and return its trusted claims.

    Verifies signature (via the platform's JWKS, one re-fetch on unknown
    ``kid``), then the LTI claims for a resource-link launch. Raises
    :class:`LaunchError` on any failure; on success returns the verified
    claims dict.
    """
    # Signature verification: fetch/cache the platform JWKS, look the key up
    # by kid (one re-fetch on an unknown kid, then fail) and decode.
    try:
        signing_key = JWKSClient(platform.jwks_url).get_signing_key(id_token)
        claims = jwt.decode(
            id_token,
            signing_key.key,
            algorithms=["RS256"],
            audience=platform.client_id,
            leeway=JWT_LEEWAY,
            options={
                "verify_aud": True,
                "verify_exp": True,
                "verify_iat": True,
                # LTI 1.3 requires them: a token without an expiry would
                # stay valid forever.
                "require": ["exp", "iat", "iss", "aud", "sub"],
            },
        )
    except JWKSError as err:
        raise LaunchError(
            LaunchReason.BAD_SIGNATURE, platform_id=str(platform.key)
        ) from err
    except jwt.ExpiredSignatureError as err:
        raise LaunchError(
            LaunchReason.INVALID_CLAIMS, platform_id=str(platform.key)
        ) from err
    except jwt.PyJWTError as err:
        raise LaunchError(
            LaunchReason.INVALID_CLAIMS, platform_id=str(platform.key)
        ) from err

    # If `aud` is an array, LTI 1.3 requires `azp` to be present and equal to
    # the tool's client_id. jwt.decode already enforces the audience; tighten
    # the azp rule explicitly so a multi-audience token cannot be abused.
    aud = claims.get("aud")
    azp = claims.get("azp")
    if isinstance(aud, list):
        if not azp or azp != platform.client_id:
            raise LaunchError(
                LaunchReason.INVALID_CLAIMS, platform_id=str(platform.key)
            )

    # Single-use nonce: it was stored by the login view for this launch and
    # is deleted here on first use (replay is refused).
    nonce = claims.get("nonce")
    if not is_valid_utf8_str(nonce) or not nonce:
        raise LaunchError(LaunchReason.NONCE_MISSING, platform_id=str(platform.key))
    if not consume_nonce(nonce):
        raise LaunchError(LaunchReason.NONCE_REUSED, platform_id=str(platform.key))

    # Message type and version.
    message_type = claims.get(CLAIM_MESSAGE_TYPE)
    if message_type not in (RESOURCE_LINK_MESSAGE_TYPE, DEEP_LINKING_MESSAGE_TYPE):
        raise LaunchError(
            LaunchReason.UNSUPPORTED_MESSAGE_TYPE, platform_id=str(platform.key)
        )
    if claims.get(CLAIM_VERSION) != LTI_VERSION:
        raise LaunchError(LaunchReason.INVALID_CLAIMS, platform_id=str(platform.key))

    # Deployment membership (multi-tenant per platform).
    if claims.get(CLAIM_DEPLOYMENT_ID) not in platform.deployment_ids:
        raise LaunchError(
            LaunchReason.UNKNOWN_DEPLOYMENT, platform_id=str(platform.key)
        )

    # Claims required for the message type (kept in a helper so the
    # message-type branching does not blow up this function's cyclomatic
    # complexity): both a resource-link launch and a deep-linking request need
    # a subject and roles; the resource-link launch additionally needs the
    # launched link id, the deep-linking request a usable return URL.
    _verify_message_claims(claims, platform, message_type)

    return claims


# Maximum length of ``LtiLink.resource_link_id`` (matches the model CharField).
_MAX_RESOURCE_LINK_ID_LENGTH = 255


def is_valid_utf8_str(value):
    """Return whether ``value`` is a ``str`` without NUL bytes that encodes as UTF-8."""
    if not isinstance(value, str) or "\x00" in value:
        return False
    try:
        value.encode()
    except UnicodeEncodeError:
        return False
    return True


def _verify_message_claims(claims, platform, message_type):
    """
    Validate the subject/roles and message-type-specific claims.

    Raises :class:`LaunchError` (``INVALID_CLAIMS`` for a missing/malformed
    subject, context, resource link, or roles, or ``DEEP_LINK_SETTINGS_MISSING``
    when a deep-linking request carries no usable ``deep_link_return_url``).
    """
    sub = claims.get("sub")
    if not is_valid_utf8_str(sub) or not sub or not effective_lti_role(claims):
        raise LaunchError(LaunchReason.INVALID_CLAIMS, platform_id=str(platform.key))

    context = claims.get(CLAIM_CONTEXT)
    if context is not None:
        if not isinstance(context, dict):
            raise LaunchError(
                LaunchReason.INVALID_CLAIMS, platform_id=str(platform.key)
            )
        context_id = context.get("id")
        if context_id is not None and not is_valid_utf8_str(context_id):
            raise LaunchError(
                LaunchReason.INVALID_CLAIMS, platform_id=str(platform.key)
            )

    if message_type == RESOURCE_LINK_MESSAGE_TYPE:
        resource_link = claims.get(CLAIM_RESOURCE_LINK)
        resource_link_id = (
            resource_link.get("id") if isinstance(resource_link, dict) else None
        )
        if (
            not is_valid_utf8_str(resource_link_id)
            or not resource_link_id
            or len(resource_link_id) > _MAX_RESOURCE_LINK_ID_LENGTH
        ):
            raise LaunchError(
                LaunchReason.INVALID_CLAIMS, platform_id=str(platform.key)
            )
        return

    # Deep linking: the settings claim must carry a usable return URL so
    # the launch can route to the picker and later post the response.
    try:
        extract_deep_link_settings(claims)
    except ValueError as err:
        raise LaunchError(
            LaunchReason.DEEP_LINK_SETTINGS_MISSING,
            platform_id=str(platform.key),
        ) from err


def effective_lti_role(claims):
    """
    Return the role of the launch that counts, from the whole ``roles`` claim.

    The claim is a *list*: a user may hold several roles and the standard
    does not order them (``[Learner, Instructor]`` is as valid as the reverse).
    An instructor-like role wins whatever its position; otherwise the first
    role is kept, or an empty string when there is none. The session stores
    this single role; ``lti.services.roles`` maps it back to a ``RoleChoices``
    value per request.
    """
    roles = claims.get(CLAIM_ROLES)
    if isinstance(roles, str):
        roles = [roles]
    if not isinstance(roles, list):
        return ""
    roles = [role for role in roles if is_valid_utf8_str(role) and role]
    for role in roles:
        if is_instructor_role(role):
            return role
    return roles[0] if roles else ""
