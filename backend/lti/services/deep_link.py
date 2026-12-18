"""
LTI 1.3 Deep Linking.

When an LMS wants an instructor to pick or create a Docs activity inside the
LMS, it sends an ``LtiDeepLinkingRequest`` launch. This module owns the
server-side half of deep linking:

- extracting and persisting the deep-linking settings (``deep_link_return_url``,
  ``data`` and friends) from the request id_token so they cannot be tampered
  with by a malicious client, and keyed by the Django session so the frontend
  deep-link page can reach them through the authenticated API;
- building the signed ``LtiDeepLinkingResponse`` JWT the frontend auto-posts
  back to the LMS: one ``ltiResourceLink`` content item pointing at the
  document's **original Docs URL** (``url``), recording a *pending*
  :class:`~lti.models.LtiLink` row that the activity's first
  instructor launch activates.

The deep-linking settings are deliberately kept **server-side** in the session:
the only thing that travels to the browser is the session cookie (partitioned,
same origin as the API), never the ``deep_link_return_url`` or the echoed
``data``, so a tampered client cannot redirect the response to another URL or
forge the echoed ``data``.
"""

import logging
from datetime import timedelta

from django.utils import timezone

import jwt

from lti.jwt_keys import get_kid, get_private_key
from lti.models import LtiLink

logger = logging.getLogger(__name__)

# Name of the session key holding the deep-link settings of the current
# session, set by the launch view when it receives an ``LtiDeepLinkingRequest``
# and read by the deep-link API endpoints.
DEEP_LINK_SESSION_KEY = "lti_deep_link"

# Time-to-live of a deep-link session, in hours. Matches the LTI session
# context TTL so an instructor can finish picking a document within the same
# window as any launched activity.
DEEP_LINK_SESSION_TTL_HOURS = 12

# Namespaced LTI 1.3 claims involved in deep linking. Defined here (and in
# ``lti.services.launch``, which validates the request message type) so this
# module is self-contained and ``launch`` can import from it without a cycle:
# the response JWT must echo the same claim names the request carries.
CLAIM_DEEP_LINKING_SETTINGS = (
    "https://purl.imsglobal.org/spec/lti-dl/claim/deep_linking_settings"
)
CLAIM_CONTENT_ITEMS = "https://purl.imsglobal.org/spec/lti-dl/claim/content_items"
CLAIM_MESSAGE_TYPE = "https://purl.imsglobal.org/spec/lti/claim/message_type"
CLAIM_VERSION = "https://purl.imsglobal.org/spec/lti/claim/version"
CLAIM_DEPLOYMENT_ID = "https://purl.imsglobal.org/spec/lti/claim/deployment_id"
# The platform's opaque ``data`` must be echoed in the signed response (IMS
# LTI Deep Linking 2.0), so the platform can tie it to the flow it initiated.
CLAIM_DL_DATA = "https://purl.imsglobal.org/spec/lti-dl/claim/data"
DEEP_LINKING_RESPONSE = "LtiDeepLinkingResponse"
LTI_VERSION = "1.3.0"

# Signing algorithm for the deep-linking response JWT (same as login/launch).
ALGORITHM = "RS256"


def _is_valid_utf8_str(value):
    """Return whether ``value`` is a ``str`` without NUL bytes that encodes as UTF-8."""
    if not isinstance(value, str) or "\x00" in value:
        return False
    try:
        value.encode()
    except UnicodeEncodeError:
        return False
    return True


def extract_deep_link_settings(claims):
    """
    Return the deep-linking settings of an ``LtiDeepLinkingRequest``.

    :param claims: the verified id_token claims.
    :returns: a dict containing the settings to persist chronologically
        (``return_url``, ``data``, ``accept_multiple``).
    :raises ValueError: when the ``deep_linking_settings`` claim is missing or
        does not carry a usable ``deep_link_return_url``.
    """
    raw = claims.get(CLAIM_DEEP_LINKING_SETTINGS)
    if not isinstance(raw, dict):
        raise ValueError("deep_linking_settings claim is missing or malformed")
    return_url = raw.get("deep_link_return_url")
    if not _is_valid_utf8_str(return_url) or not return_url:
        raise ValueError("deep_linking_settings has no usable deep_link_return_url")
    data = raw.get("data")
    if isinstance(data, str) and not _is_valid_utf8_str(data):
        raise ValueError("deep_linking_settings has invalid data")
    return {
        "return_url": return_url,
        "data": data,
        "accept_multiple": bool(raw.get("accept_multiple", False)),
    }


def store_deep_link_settings(session, settings_dict):
    """
    Persist deep-linking settings in the Django session.

    ``settings_dict`` is the dict returned by :func:`extract_deep_link_settings`
    (``return_url``, ``data``, ``accept_multiple``). The entry expires with the
    session itself; no separate TTL is enforced beyond the LTI session window.
    """
    session[DEEP_LINK_SESSION_KEY] = {
        **settings_dict,
        "expires_at": (
            timezone.now() + timedelta(hours=DEEP_LINK_SESSION_TTL_HOURS)
        ).isoformat(),
    }


def get_deep_link_settings(request):
    """
    Return the deep-link settings of the current session, or ``None``.

    Returns ``None`` when the session holds no settings (the launch was not a
    deep-linking request for this session) or when the settings have expired.
    The caller (a deep-link API view) refuses such a request.
    """
    settings_dict = request.session.get(DEEP_LINK_SESSION_KEY)
    if not settings_dict:
        return None
    expires_at = settings_dict.get("expires_at")
    if expires_at and timezone.now() > timezone.datetime.fromisoformat(expires_at):
        request.session.pop(DEEP_LINK_SESSION_KEY, None)
        return None
    return settings_dict


def is_deep_link_session(request):
    """Return whether the current session carries active deep-link settings."""
    return get_deep_link_settings(request) is not None


def build_deep_link_response(  # noqa: PLR0913  # pylint: disable=too-many-arguments
    *,
    request,
    deep_link_settings,
    document,
    mode,
    title,
    user,
):
    """
    Build and sign an ``LtiDeepLinkingResponse`` JWT.

    Records a *pending* :class:`~lti.models.LtiLink` row: the
    deep-linking selector picks/creates/duplicates a document, but the LMS has
    not yet assigned this activity its ``resource_link_id``, so the row is
    stored with ``resource_link_id`` null and activated by the activity's
    first instructor launch. The content item points at the document's
    **original Docs URL** (``url``), which is what the LMS launches; an LTI
    launch parses that URL's document id to find the pending row again.

    :param deep_link_settings: the settings dict from
        :func:`extract_deep_link_settings` (which must also carry the ``nonce``,
        ``deployment_id`` and ``platform_key`` stored by the launch view).
    :param document: the :class:`~core.models.Document` the content item points
        to.
    :param mode: the activity mode (``collaborative`` / ``handout``).
    :param title: the content item title.
    :param user: the :class:`~core.models.User` who selected the activity; kept
        as ``LtiLink.created_by`` so launch resolution can match pending rows
        to the selecting user.
    :param request: the current request, used to build the document's
        absolute Docs URL (the launch parses that URL's path, so it must be
        on Docs' own origin -- ``request.build_absolute_uri``).
    :returns: the ``(jwt_token, return_url)`` pair: the signed JWT to be POSTed
        as the ``JWT`` form parameter to ``return_url``.
    """
    platform_key = deep_link_settings["platform_key"]
    deployment_id = deep_link_settings.get("deployment_id")
    document_id = document.pk

    # Discard any existing pending row for the same user/platform/deployment
    # before creating, so a re-selection -- even of a different document --
    # replaces the previous one rather than piling up duplicate pending rows
    # that would all race to activate on the first launch.
    LtiLink.objects.filter(
        platform_key=platform_key,
        deployment_id=deployment_id,
        resource_link_id__isnull=True,
        created_by=user,
    ).delete()
    LtiLink.objects.create(
        platform_key=platform_key,
        deployment_id=deployment_id,
        document_id=document_id,
        mode=mode,
        source="deep_link",
        created_by=user,
        context_title=deep_link_settings.get("context_title", "")[:255],
    )

    now = timezone.now()
    payload = {
        # ``iss`` is Tool's client_id; ``aud`` the platform's issuer (standard
        # JWT addressing: the issuer names itself, the audience who it speaks to).
        "iss": deep_link_settings.get("iss", platform_key),
        "aud": deep_link_settings.get("aud"),
        "sub": deep_link_settings.get("sub"),
        "iat": int(now.timestamp()),
        "exp": int((now + timedelta(hours=1)).timestamp()),
        "nonce": deep_link_settings.get("nonce"),
        CLAIM_MESSAGE_TYPE: DEEP_LINKING_RESPONSE,
        CLAIM_VERSION: LTI_VERSION,
        CLAIM_DEPLOYMENT_ID: deployment_id,
        CLAIM_DEEP_LINKING_SETTINGS: {
            "deep_link_return_url": deep_link_settings["return_url"],
        },
        CLAIM_CONTENT_ITEMS: [
            {
                "type": "ltiResourceLink",
                "title": title,
                # the activity points at the document's original Docs
                # URL (no signed ``custom.docs_ref`` / ``docs_mode`` parameter);
                # the launch parses this path to find the pending row again.
                "url": request.build_absolute_uri(f"/docs/{document_id}/"),
            }
        ],
    }

    if deep_link_settings.get("data") is not None:
        payload[CLAIM_DL_DATA] = deep_link_settings["data"]

    jwt_token = jwt.encode(
        payload,
        get_private_key(),
        algorithm=ALGORITHM,
        headers={"kid": get_kid()},
    )
    return jwt_token, deep_link_settings["return_url"]
