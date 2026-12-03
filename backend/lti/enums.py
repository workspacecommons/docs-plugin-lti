"""
The enumerations of the LTI application.

- :class:`LtiLinkMode`: the display mode of an activity.
- :class:`LaunchReason`: the structured reason codes of the login and launch
  outcomes. Every login-initiation failure and launch rejection logs one, so
  the outcome is machine-greppable without parsing prose, and both the login
  and launch views log a stable value.
"""

from enum import StrEnum

from django.db.models import TextChoices
from django.utils.translation import gettext_lazy as _


class LtiLinkMode(TextChoices):
    """
    Display modes of an LTI activity.

    - ``collaborative``: learners edit the document together;
    - ``handout``: learners read the document, instructors edit it.
    """

    COLLABORATIVE = "collaborative", _("Collaborative")
    HANDOUT = "handout", _("Handout")


class LaunchReason(StrEnum):
    """Stable reason codes attached to every LTI login/launch outcome."""

    # Login initiation could not resolve the issuer/client pair to an active
    # platform.
    LOGIN_PLATFORM_NOT_FOUND = "LOGIN_PLATFORM_NOT_FOUND"
    # Login initiation succeeded and the browser was sent to the platform's
    # authorization URL. The ``path`` field on the same log line records
    # whether the ``state`` is stored via IMS client-side postMessages
    # (``path=postmessage``) or server-side (``path=server``).
    LOGIN_OK = "LOGIN_OK"
    # The `state` posted back at launch does not match any issued state
    # (the login-CSRF binding, either the server-side cache fallback or
    # the IMS postMessage storage).
    STATE_MISMATCH = "STATE_MISMATCH"
    # The id_token's iss/aud could not be matched to a configured platform.
    PLATFORM_NOT_FOUND = "PLATFORM_NOT_FOUND"
    PLATFORM_INACTIVE = "PLATFORM_INACTIVE"
    # The id_token failed signature verification against the platform JWKS.
    BAD_SIGNATURE = "BAD_SIGNATURE"
    # The id_token failed a claim check (iss/aud/azp, exp/iat, version,
    # message-type-required claims).
    INVALID_CLAIMS = "INVALID_CLAIMS"
    # The nonce was already consumed (replay) — deleted on first use.
    NONCE_REUSED = "NONCE_REUSED"
    # The nonce was never issued (missing from the cache).
    NONCE_MISSING = "NONCE_MISSING"
    UNKNOWN_DEPLOYMENT = "UNKNOWN_DEPLOYMENT"
    UNSUPPORTED_MESSAGE_TYPE = "UNSUPPORTED_MESSAGE_TYPE"
    # A launch carrying an LtiDeepLinkingRequest whose deep-linking settings
    # claim is missing or does not contain a usable ``deep_link_return_url``.
    DEEP_LINK_SETTINGS_MISSING = "DEEP_LINK_SETTINGS_MISSING"
    # A deep-link API call was refused because it carried no active deep-link
    # session (no settings were stored by a preceding LtiDeepLinkingRequest
    # launch for this session).
    DEEP_LINK_SESSION_MISSING = "DEEP_LINK_SESSION_MISSING"
    # A deep-link API action referenced a document the deep-link session is
    # not allowed to use (owner/administrator list only, matched users only).
    DEEP_LINK_DOCUMENT_REFUSED = "DEEP_LINK_DOCUMENT_REFUSED"
    # A deep-link ``create``/``duplicate`` action was requested by a ghost
    # user but the platform provides no service account email, so no owner
    # could be set on the document.
    DEEP_LINK_NO_SERVICE_ACCOUNT = "DEEP_LINK_NO_SERVICE_ACCOUNT"
    LINK_NOT_FOUND = "LINK_NOT_FOUND"
    LINK_INACTIVE = "LINK_INACTIVE"
    # The launch carries no activity contextualised on the Docs side: no
    # ``LtiLink`` row (completed or pending) could be resolved for the
    # platform/deployment/resource-link in the id_token and no pending row set
    # up by deep linking could be claimed.
    LINK_NOT_CONFIGURED = "LINK_NOT_CONFIGURED"
    # The launch matched a *pending* LtiLink (recorded by deep linking before
    # the LMS assigned a resource_link_id); the document is known but the
    # activity needs an instructor to open it once so it becomes active.
    LINK_PENDING_ACTIVATION = "LINK_PENDING_ACTIVATION"
    # A pending LtiLink matches, but the caller is a learner: activation is an
    # instructor action (a launch by a non-instructor of a pending row is
    # refused with the waiting-for-instructor response).
    LINK_ACTIVATION_REFUSED = "LINK_ACTIVATION_REFUSED"
    # A pending LtiLink was activated by an instructor launch: the row gained
    # its resource_link_id and became the live activity link, and the launch
    # proceeds.
    LINK_ACTIVATED = "LINK_ACTIVATED"
    # The document named by the resolved LtiLink no longer exists or is
    # deleted.
    DOCUMENT_MISSING = "DOCUMENT_MISSING"
    LAUNCH_OK = "LAUNCH_OK"
    # New-tab hand-off exchange.
    HANDOFF_OK = "HANDOFF_OK"
    # The hand-off code was missing, unknown, expired, or single-use-already-
    # consumed; or its bound user no longer exists.
    HANDOFF_REJECTED = "HANDOFF_REJECTED"


_MEMBERSHIP = "http://purl.imsglobal.org/vocab/lis/v2/membership"
_INSTITUTION = "http://purl.imsglobal.org/vocab/lis/v2/institution/person"
_SYSTEM = "http://purl.imsglobal.org/vocab/lis/v2/system/person"

# LTI 1.3 role URIs that make a launching user an *instructor* of the activity
# (edit rights in every mode, may activate an activity): the course
# (membership) roles of the teaching staff, and the administrators of the
# course, of the institution and of the platform. Anything else (Learner,
# Member, Observer, unknown values...) is a learner.
INSTRUCTOR_ROLES = frozenset(
    {
        f"{_MEMBERSHIP}#Instructor",
        f"{_MEMBERSHIP}#TeachingAssistant",
        f"{_MEMBERSHIP}#ContentDeveloper",
        f"{_MEMBERSHIP}#Mentor",
        f"{_MEMBERSHIP}#Administrator",
        f"{_INSTITUTION}#Instructor",
        f"{_INSTITUTION}#Administrator",
        f"{_SYSTEM}#Administrator",
    }
)

# Principal roles whose *sub-roles* (``membership/Instructor#TeachingAssistant``)
# are instructors too.
_INSTRUCTOR_PRINCIPALS = frozenset({"Instructor", "Administrator"})


def is_instructor_role(role):
    """
    Return whether one LTI role value is an instructor-like role.

    Accepts the full URI form, a sub-role of an instructor/administrator
    principal role (``.../membership/Instructor#TeachingAssistant``) and the
    bare short name (``Instructor``) that LTI 1.3 still allows for context
    roles. Anything that is not a string is not an instructor.
    """
    if not isinstance(role, str) or not role:
        return False
    if "://" not in role:
        role = f"{_MEMBERSHIP}#{role}"
    if role in INSTRUCTOR_ROLES:
        return True
    base, _, _name = role.partition("#")
    prefix, _, principal = base.rpartition("/")
    return prefix == f"{_MEMBERSHIP}" and principal in _INSTRUCTOR_PRINCIPALS
