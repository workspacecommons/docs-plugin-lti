"""
LTI role computation and per-request LTI context handling.

Provides:
- ``LtiContext``: a plain per-request object attached to ``request.user``.
- ``get_lti_context`` / ``set_lti_context``: the single choke-point by which
  the rest of the code reads/attaches the LTI context off a user, so a
  future bearer-token-derived context (V2) only has to change these functions.
- ``map_lti_role_to_choices``: maps an LTI 1.3 role URI and the activity mode
  to a ``RoleChoices`` value, capped below owner/administrator.

The session context carries the ``LtiLink`` id, not the
mode: ``{platform_key, link_id, document_id, lti_role, expires_at}``. The
mode lives only on the link and is read on each request, so an admin's mode
change applies immediately. The middleware grants the request a role on the
link's document and its descendants (``User.grant_access``); for
learners that role depends on the activity mode (collaborative ⇒ editor,
handout ⇒ reader).
"""

import logging
from dataclasses import dataclass

from core.choices import RoleChoices

from lti.enums import LtiLinkMode, is_instructor_role

logger = logging.getLogger(__name__)


@dataclass
class LtiContext:
    """
    The per-request LTI context attached to ``request.user``.

    A plain object carrying the same fields stored in the session under
    ``request.session["lti_context"]``:
    ``{platform_key, link_id, document_id, lti_role, expires_at}``. The mode
    is deliberately not carried here: it is read off the ``LtiLink`` on each
    request, so a Docs-admin mode change applies at once. Never persisted on
    the model; lives for a single request only.
    """

    platform_key: str
    link_id: str
    document_id: str
    lti_role: str
    expires_at: str


def get_lti_context(user):
    """
    Return the LTI context attached to ``user`` for this request, or ``None``.

    Attached by :class:`lti.middleware.LtiContextMiddleware` from the session
    dict for the duration of one request. This is the one function the rest
    of the code uses to read the LTI
    context off a user, so a future bearer-token-derived context (V2) only
    has to change this single function.
    """
    return getattr(user, "lti_context", None)


def set_lti_context(user, context):
    """Attach an ``LtiContext`` to ``user`` for the duration of this request only."""
    user.lti_context = context


def map_lti_role_to_choices(lti_role, mode):
    """
    Map an LTI 1.3 role URI + activity mode to a ``RoleChoices`` value.

    Instructor-like roles map to ``EDITOR`` — the highest role an LTI launch
    can grant, deliberately capped below ``ADMIN``/``OWNER`` (the effective
    role is later folded via ``RoleChoices.max`` with any DB-derived role).
    Learner and any unknown role map to ``EDITOR`` for a ``collaborative``
    activity (every participant edits the same copy) and ``READER`` for a
    ``handout`` activity (read-only for learners).
    """
    if is_instructor_role(lti_role):
        return RoleChoices.EDITOR
    if mode == LtiLinkMode.COLLABORATIVE:
        return RoleChoices.EDITOR
    return RoleChoices.READER
