"""
Unit tests for ``lti.middleware.LtiContextMiddleware``.

Covers the shape ``{platform_key, link_id, document_id, lti_role,
expires_at}`` -- the mode lives on the ``LtiLink``, not in the session):
- Attaching a context to request.user from a session dict.
- Logging the session out (failing closed) when the platform is no longer
  configured.
- Failing closed when the link no longer exists, is inactive, or no longer
  points at the session's document id.
- Failing closed when the launched document no longer exists/is deleted.
- Failing closed on an expired context.
- Failing closed when the document id or link id is missing or malformed.
- Ignoring unauthenticated users.
- Not attaching anything when the session has no lti_context.
"""

from datetime import timedelta

from django.contrib.auth.models import AnonymousUser
from django.contrib.sessions.backends.cache import SessionStore
from django.test import RequestFactory
from django.utils import timezone

import pytest

from core import factories as core_factories

from lti.factories import LtiLinkFactory
from lti.middleware import LtiContextMiddleware
from lti.services.deep_link import DEEP_LINK_SESSION_KEY
from lti.services.roles import get_lti_context

pytestmark = pytest.mark.django_db

INSTRUCTOR_ROLE = "http://purl.imsglobal.org/vocab/lis/v2/membership#Instructor"


def _make_request(user, session_context=None):
    """Build a request suitable for the middleware."""
    request = RequestFactory().get("/")
    request.user = user
    request.session = SessionStore()
    if session_context:
        request.session["lti_context"] = session_context
    return request


def _process(request):
    """Run the middleware on a request and return it."""
    LtiContextMiddleware(lambda req: None).process_request(request)
    return request


def _assert_logged_out(request):
    """
    The middleware attached nothing and ended the session: the user is
    anonymous again and the session no longer carries the LTI context.
    """
    assert isinstance(request.user, AnonymousUser)
    assert get_lti_context(request.user) is None
    assert "lti_context" not in request.session


def _session_context(link, **overrides):
    """Build a valid session lti_context dict for the given link."""
    context = {
        "platform_key": overrides.pop("platform_key", "some-platform"),
        "lti_role": INSTRUCTOR_ROLE,
        "expires_at": "",
    }
    context["link_id"] = str(link.pk)
    context["document_id"] = str(link.document_id)
    context.update(overrides)
    return context


def test_middleware_attaches_context_for_valid_platform_and_link(make_platform):
    """
    An authenticated user with a valid session context gets it attached.

    The middleware resolves the platform through the
    configured provider by ``platform_key`` and the ``LtiLink`` by
    ``link_id``, checking it is active and still points at ``document_id``.
    """
    platform = make_platform()
    link = LtiLinkFactory(platform_key=platform.key)
    user = core_factories.UserFactory()
    expires_at = (timezone.now() + timedelta(hours=1)).isoformat()
    request = _make_request(
        user, _session_context(link, platform_key=platform.key, expires_at=expires_at)
    )
    _process(request)

    context = get_lti_context(request.user)
    assert context is not None
    assert context.expires_at == expires_at
    assert context.platform_key == platform.key
    assert context.link_id == str(link.pk)
    assert context.document_id == str(link.document_id)
    assert context.lti_role == INSTRUCTOR_ROLE


def test_middleware_no_context_without_session_key():
    """A request without an lti_context session entry attaches nothing."""
    user = core_factories.UserFactory()
    request = _make_request(user, None)
    _process(request)
    assert get_lti_context(request.user) is None


def test_middleware_ignores_anonymous_user(make_platform):
    """Anonymous users never get a context, even with a session dict."""
    platform = make_platform()
    link = LtiLinkFactory(platform_key=platform.key)
    request = _make_request(
        AnonymousUser(), _session_context(link, platform_key=platform.key)
    )
    _process(request)
    assert get_lti_context(request.user) is None


def test_middleware_fails_closed_when_platform_unknown():
    """
    A platform_key not (or no longer) configured in the provider results
    in no attached context (fail-closed behaviour: an
    unconfigured/removed key is the platform-equivalent of inactive).
    """
    link = LtiLinkFactory(platform_key="never-registered-platform")
    user = core_factories.UserFactory()
    request = _make_request(
        user, _session_context(link, platform_key="never-registered-platform")
    )
    _process(request)
    _assert_logged_out(request)


def test_middleware_fails_closed_when_link_missing(make_platform):
    """A session referencing a non-existent link attaches nothing."""
    platform = make_platform()
    user = core_factories.UserFactory()
    context = {
        "platform_key": platform.key,
        "link_id": "00000000-0000-0000-0000-000000000000",
        "document_id": "00000000-0000-0000-0000-000000000000",
        "lti_role": INSTRUCTOR_ROLE,
        "expires_at": "",
    }
    request = _make_request(user, context)
    _process(request)
    _assert_logged_out(request)


def test_middleware_fails_closed_when_link_inactive(make_platform):
    """
    An inactive link attaches nothing (an admin deactivation stops a
    session at the next request).
    """
    platform = make_platform()
    link = LtiLinkFactory(platform_key=platform.key, is_active=False)
    user = core_factories.UserFactory()
    request = _make_request(user, _session_context(link, platform_key=platform.key))
    _process(request)
    _assert_logged_out(request)


def test_middleware_fails_closed_when_link_repointed(make_platform):
    """
    A session whose link has been re-pointed to another document fails
    closed: the session's own ``document_id`` no longer matches.
    """
    platform = make_platform()
    link = LtiLinkFactory(platform_key=platform.key)
    stale_document_id = str(core_factories.DocumentFactory().pk)
    user = core_factories.UserFactory()
    context = _session_context(link, platform_key=platform.key)
    context["document_id"] = stale_document_id
    request = _make_request(user, context)
    _process(request)
    _assert_logged_out(request)


def test_middleware_fails_closed_when_document_deleted(make_platform):
    """
    A session whose link points at a soft-deleted document attaches
    nothing.
    """
    platform = make_platform()
    link = LtiLinkFactory(platform_key=platform.key)
    link.document.soft_delete()
    user = core_factories.UserFactory()
    request = _make_request(user, _session_context(link, platform_key=platform.key))
    _process(request)
    _assert_logged_out(request)


def test_middleware_fails_closed_on_expired_context(make_platform):
    """An expired context attaches nothing."""
    platform = make_platform()
    link = LtiLinkFactory(platform_key=platform.key)
    user = core_factories.UserFactory()
    request = _make_request(
        user,
        _session_context(
            link, platform_key=platform.key, expires_at="2020-01-01T00:00:00+00:00"
        ),
    )
    _process(request)
    _assert_logged_out(request)


def test_middleware_attaches_future_context(make_platform):
    """A future expiry allows the context to be attached."""
    platform = make_platform()
    link = LtiLinkFactory(platform_key=platform.key)
    user = core_factories.UserFactory()
    request = _make_request(
        user,
        _session_context(
            link, platform_key=platform.key, expires_at="2099-12-31T23:59:59+00:00"
        ),
    )
    _process(request)
    assert get_lti_context(request.user) is not None


def test_middleware_fails_closed_on_missing_expires_at_field(make_platform):
    """No context is attached when expires_at is malformed."""
    platform = make_platform()
    link = LtiLinkFactory(platform_key=platform.key)
    user = core_factories.UserFactory()
    request = _make_request(
        user, _session_context(link, platform_key=platform.key, expires_at="not-a-date")
    )
    _process(request)
    _assert_logged_out(request)


def test_middleware_fails_closed_when_platform_key_missing(make_platform):
    """A session missing platform_key entirely attaches nothing."""
    platform = make_platform()
    link = LtiLinkFactory(platform_key=platform.key)
    user = core_factories.UserFactory()
    context = _session_context(link, platform_key=platform.key)
    del context["platform_key"]
    request = _make_request(user, context)
    _process(request)
    _assert_logged_out(request)


def test_middleware_malformed_link_id_fails_closed(make_platform):
    """A non-UUID ``link_id`` (tampered session) attaches no context."""
    platform = make_platform()
    user = core_factories.UserFactory()
    context = {
        "platform_key": platform.key,
        "link_id": "not-a-uuid",
        "document_id": "00000000-0000-0000-0000-000000000000",
        "lti_role": INSTRUCTOR_ROLE,
        "expires_at": "",
    }
    request = _make_request(user, context)
    _process(request)
    _assert_logged_out(request)


@pytest.mark.parametrize(
    ("is_staff", "is_superuser"),
    [
        (True, False),
        (False, True),
        (True, True),
    ],
)
def test_middleware_logs_out_staff_and_superuser_lti_sessions_without_mutating_user(
    make_platform, is_staff, is_superuser
):
    """LTI sessions belonging to staff/superuser accounts are ended without mutating flags."""
    platform = make_platform()
    link = LtiLinkFactory(platform_key=platform.key)
    admin_user = core_factories.UserFactory(
        is_staff=is_staff, is_superuser=is_superuser
    )
    request = _make_request(
        admin_user, _session_context(link, platform_key=platform.key)
    )
    _process(request)
    _assert_logged_out(request)
    # The User instance was never mutated (a subsequent save() cannot demote them).
    assert admin_user.is_staff is is_staff
    assert admin_user.is_superuser is is_superuser
    admin_user.save()
    admin_user.refresh_from_db()
    assert admin_user.is_staff is is_staff
    assert admin_user.is_superuser is is_superuser

    deep_link_user = core_factories.UserFactory(
        is_staff=is_staff, is_superuser=is_superuser
    )
    dl_request = _make_request(deep_link_user, None)
    dl_request.session[DEEP_LINK_SESSION_KEY] = {
        "return_url": "https://lms.example.com/ret"
    }
    _process(dl_request)
    _assert_logged_out(dl_request)
    assert DEEP_LINK_SESSION_KEY not in dl_request.session
    assert deep_link_user.is_staff is is_staff
    assert deep_link_user.is_superuser is is_superuser


def test_middleware_logs_out_session_carrying_both_lti_keys(make_platform):
    """A session holding both lti_context and deep-link keys fails closed."""
    platform = make_platform()
    link = LtiLinkFactory(platform_key=platform.key)
    user = core_factories.UserFactory()
    request = _make_request(user, _session_context(link, platform_key=platform.key))
    request.session[DEEP_LINK_SESSION_KEY] = {
        "return_url": "https://lms.example.com/ret"
    }
    _process(request)
    _assert_logged_out(request)
    assert DEEP_LINK_SESSION_KEY not in request.session


def test_middleware_clears_handoff_none_deep_link_tombstone(make_platform):
    """
    A hand-off writes ``DEEP_LINK_SESSION_KEY: None`` to clear an older picker
    session in the first-party tab; the middleware attaches ``lti_context`` and
    drops the ``None`` tombstone rather than treating it as a dual-key conflict.
    """
    platform = make_platform()
    link = LtiLinkFactory(platform_key=platform.key)
    user = core_factories.UserFactory()
    request = _make_request(user, _session_context(link, platform_key=platform.key))
    request.session[DEEP_LINK_SESSION_KEY] = None
    _process(request)
    context = get_lti_context(request.user)
    assert context is not None
    assert context.document_id == str(link.document_id)
    assert DEEP_LINK_SESSION_KEY not in request.session


def test_middleware_logs_out_none_lti_context_and_inactive_user(make_platform):
    """A ``None`` ``lti_context`` or an inactive user still fails closed."""
    user = core_factories.UserFactory()
    none_request = _make_request(user, None)
    none_request.session["lti_context"] = None
    _process(none_request)
    _assert_logged_out(none_request)

    platform = make_platform()
    link = LtiLinkFactory(platform_key=platform.key)
    inactive = core_factories.UserFactory(is_active=False)
    inactive_request = _make_request(
        inactive, _session_context(link, platform_key=platform.key)
    )
    _process(inactive_request)
    _assert_logged_out(inactive_request)


def test_middleware_leaves_regular_staff_session_untouched():
    """Ordinary non-LTI sessions of staff/superuser accounts are never affected."""
    admin_user = core_factories.UserFactory(is_staff=True, is_superuser=True)
    request = _make_request(admin_user, None)
    _process(request)
    assert request.user == admin_user
    assert request.user.is_staff is True
    assert request.user.is_superuser is True
