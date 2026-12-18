"""
Unit tests for LTI user resolution.

Covers ``lti.services.identity.resolve_user`` against the identity
rules: mode-False ghosts are always deterministic structured ``sub`` users;
auto-match uses the single active matching user and otherwise falls back to
the ghost; Docs never creates real users through LTI.
"""

import re
from unittest import mock

from django.contrib.auth import get_user_model
from django.test import override_settings

import pytest

from core.factories import UserFactory

from lti.services.identity import (
    GHOST_SUB_PREFIX,
    _key,
    ghost_sub,
    ghost_users_for_context,
    ghost_users_for_platform,
    resolve_user,
)
from lti.services.launch import CLAIM_CONTEXT, LaunchError

# ``^lti:<platform uuid>:<context uuid|->:<user uuid>$`` per the
# OVERRIDE's documented format.
_GHOST_SUB_RE = re.compile(r"^lti:[0-9a-f-]{36}:([0-9a-f-]{36}|-):[0-9a-f-]{36}$")

User = get_user_model()

pytestmark = pytest.mark.django_db

# A ghost ``sub`` is ``lti:<36>:<36>:<36>`` (3 UUID-length parts after "lti").
_SUB_PARTS = 3


def _claims(
    sub="lti-user-1",
    email="learner@example.com",
    full_name="Jo Lerner",
    context_id="context-1",
):
    """Build an id_token payload dict shaped like ``verify_id_token`` returns."""
    claims = {
        "sub": sub,
        "email": email,
        "name": full_name,
        CLAIM_CONTEXT: {"id": context_id},
    }
    return claims


def _assert_ghost_sub_structure(user, platform, context_id, lti_sub):
    """Assert ``user`` is a ghost with the exact expected structured sub."""
    expected = ghost_sub(platform, context_id, lti_sub)
    assert user.sub == expected
    parts = user.sub.split(":")
    assert len(parts) == _SUB_PARTS + 1  # "lti" + 3 UUID-ish parts
    assert user.sub.startswith(GHOST_SUB_PREFIX)
    assert user.email is None
    assert user.full_name == "Jo Lerner"
    assert not user.has_usable_password()


def test_mode_false_launch_creates_ghost_with_structured_sub(make_platform):
    """A mode-False launch resolves to a deterministic structured-sub ghost."""
    platform = make_platform(auto_match_user=False)
    claims = _claims(sub="lms-user-A", context_id="course-1")
    user = resolve_user(platform, claims)
    _assert_ghost_sub_structure(user, platform, "course-1", "lms-user-A")


def test_repeated_launches_same_lti_sub_return_same_user(make_platform):
    """Re-launches by the same LMS subject resolve to the same ghost."""
    platform = make_platform(auto_match_user=False)
    claims = _claims(sub="lms-user-A", context_id="course-1")
    assert resolve_user(platform, claims).id == resolve_user(platform, claims).id


def test_same_lti_sub_in_two_contexts_yields_two_users_when_per_context(make_platform):
    """With per-context ghosts, one LMS subject maps to two ghosts (two courses)."""
    platform = make_platform(auto_match_user=False)  # per_context default True
    user_a = resolve_user(platform, _claims(sub="lms-user-A", context_id="course-1"))
    user_b = resolve_user(platform, _claims(sub="lms-user-A", context_id="course-2"))
    assert user_a.id != user_b.id
    assert user_a.sub != user_b.sub


def test_same_lti_sub_in_two_contexts_yields_one_user_when_platform_level(
    make_platform,
):
    """With platform-level ghosts, one LMS subject maps to a single ghost."""
    platform = make_platform(auto_match_user=False, ghost_user_per_context=False)
    user_a = resolve_user(platform, _claims(sub="lms-user-A", context_id="course-1"))
    user_b = resolve_user(platform, _claims(sub="lms-user-A", context_id="course-2"))
    assert user_a.id == user_b.id


def test_launch_without_context_uses_platform_level_ghost(make_platform):
    """With no context claim, even per-context platforms share one ghost/sub."""
    platform = make_platform(auto_match_user=False)  # per_context True
    claims = _claims(context_id=None)
    del claims[CLAIM_CONTEXT]
    user_a = resolve_user(platform, claims)
    user_b = resolve_user(platform, claims)
    assert user_a.id == user_b.id
    # The context key must be the literal "-" (no course to scope by).
    assert (
        user_a.sub == f"{GHOST_SUB_PREFIX}{_key(platform, 'platform', platform.key)}:-:"
        f"{_key(platform, 'user', claims['sub'])}"
    )


def test_two_platforms_same_lti_sub_yield_distinct_users(make_platform):
    """The same LMS subject on two platforms resolves to distinct ghosts."""
    platform_a = make_platform(auto_match_user=False)
    platform_b = make_platform(auto_match_user=False)
    user_a = resolve_user(platform_a, _claims(sub="lms-user-A", context_id="c"))
    user_b = resolve_user(platform_b, _claims(sub="lms-user-A", context_id="c"))
    assert user_a.id != user_b.id
    assert user_a.sub != user_b.sub


def test_ghost_fields_are_blank_email_and_unusable_password(make_platform):
    """
    A ghost must never be loggable via password/SSO and carry no email, and
    gets no onboarding.
    """
    platform = make_platform(auto_match_user=False)
    user = resolve_user(platform, _claims(sub="lms-user-A"))
    assert user.email is None
    assert not user.has_usable_password()
    assert user.is_active is True
    assert user.is_first_connection is False


def test_ghost_users_for_platform_only_matches_this_platform(make_platform):
    """``ghost_users_for_platform`` returns only this platform's ghosts."""
    platform_a = make_platform(auto_match_user=False)
    platform_b = make_platform(auto_match_user=False)
    ghost_a = resolve_user(platform_a, _claims(sub="lms-u", context_id="c1"))
    resolve_user(platform_b, _claims(sub="lms-u", context_id="c1"))
    ids = set(ghost_users_for_platform(platform_a).values_list("id", flat=True))
    assert ids == {ghost_a.id}


def test_ghost_users_for_context_scoped_by_context(make_platform):
    """``ghost_users_for_context`` separates ghosts of distinct courses."""
    platform = make_platform(auto_match_user=False)
    resolve_user(platform, _claims(sub="lms-u", context_id="c1"))
    resolve_user(platform, _claims(sub="lms-u", context_id="c2"))
    c1 = set(ghost_users_for_context(platform, "c1").values_list("id", flat=True))
    c2 = set(ghost_users_for_context(platform, "c2").values_list("id", flat=True))
    assert c1 and c2 and c1.isdisjoint(c2)
    assert len(c1) == len(c2) == 1


def test_ghost_sub_changes_when_secret_changes(make_platform):
    """Rotating ``LTI_GHOST_SUB_SECRET`` yields a different ghost sub."""
    platform = make_platform(auto_match_user=False)
    sub_before = ghost_sub(platform, "course-1", "lms-user-A")
    with override_settings(LTI_GHOST_SUB_SECRET="a-completely-different-secret"):
        sub_after = ghost_sub(platform, "course-1", "lms-user-A")
    assert sub_before != sub_after


def test_ghost_sub_is_hmac_not_hash_of_input(make_platform):
    """The raw LMS id/email must not appear in the sub (it is HMAC-ed)."""
    platform = make_platform(auto_match_user=False)
    sub = ghost_sub(platform, "course-1", "lms-user-A")
    assert "lms-user-A" not in sub
    assert "course-1" not in sub


def test_ghost_sub_is_deterministic(make_platform):
    """Equal inputs yield equal subs; differing inputs yield differing subs."""
    platform = make_platform(auto_match_user=False)
    assert ghost_sub(platform, "c1", "u1") == ghost_sub(platform, "c1", "u1")
    # ... but differs when any input differs.
    assert ghost_sub(platform, "c1", "u1") != ghost_sub(platform, "c2", "u1")
    assert ghost_sub(platform, "c1", "u1") != ghost_sub(platform, "c1", "u2")


def test_auto_match_by_email_success(make_platform):
    """Auto-match links the launch to the existing user by email."""
    platform = make_platform(auto_match_user=True)
    existing = UserFactory(email="learner@example.com")
    user = resolve_user(
        platform, _claims(sub="lms-user-A", email="learner@example.com")
    )
    assert user.id == existing.id


def test_auto_match_never_uses_the_lms_sub(make_platform):
    """
    The LMS ``sub`` is the LMS's own id: a Docs user whose ``sub`` happens
    to be equal is not matched, only the email counts.
    """
    platform = make_platform(auto_match_user=True)
    homonym = UserFactory(sub="lms-user-A")
    claims = _claims(sub="lms-user-A")
    del claims["email"]
    user = resolve_user(platform, claims)
    assert user.id != homonym.id
    _assert_ghost_sub_structure(user, platform, "context-1", "lms-user-A")


@pytest.mark.parametrize("email", ["", "   ", ["learner@example.com"], 42])
def test_auto_match_ignores_an_unusable_email_claim(make_platform, email):
    """An empty or non-string ``email`` claim matches nobody."""
    platform = make_platform(auto_match_user=True)
    UserFactory(email="learner@example.com")
    user = resolve_user(platform, _claims(sub="lms-u", email=email))
    _assert_ghost_sub_structure(user, platform, "context-1", "lms-u")


@pytest.mark.parametrize("email", ["learner@example.com", "  learner@example.com "])
def test_auto_match_email_case_insensitive(make_platform, email):
    """Email matching is case-insensitive and ignores surrounding spaces."""
    platform = make_platform(auto_match_user=True)
    existing = UserFactory(email="Learner@Example.COM")
    user = resolve_user(platform, _claims(email=email))
    assert user.id == existing.id


def test_auto_match_ignores_inactive_match(make_platform):
    """
    An inactive matching user is not a usable match → falls to ghost.

    This is distinct from a zero-match: a matching but deactivated record
    must NOT spawn a brand-new real user, it falls through to a ghost: exactly one
    active user must match.
    """
    platform = make_platform(auto_match_user=True)
    inactive = UserFactory(email="learner@example.com", is_active=False)
    user = resolve_user(platform, _claims(sub="lms-u", email="learner@example.com"))
    _assert_ghost_sub_structure(user, platform, "context-1", "lms-u")
    assert user.id != inactive.id


def test_auto_match_zero_matches_with_claim_present_falls_back_to_ghost(make_platform):
    """
    zero matches while the claim is present resolves to the ghost;
    no real user is created and no user gets the LMS email.
    """
    platform = make_platform(auto_match_user=True)
    users_before = User.objects.count()
    user = resolve_user(platform, _claims(sub="lms-u", email="new@example.com"))
    _assert_ghost_sub_structure(user, platform, "context-1", "lms-u")
    assert user.email is None
    assert User.objects.count() == users_before + 1
    assert not User.objects.filter(email__iexact="new@example.com").exists()


def test_auto_match_zero_matches_with_claim_missing_falls_back_to_ghost(make_platform):
    """A missing match claim (no value) resolves to a ghost, not a real user."""
    platform = make_platform(auto_match_user=True)
    claims = _claims(sub="lms-u")
    del claims["email"]
    user = resolve_user(platform, claims)
    _assert_ghost_sub_structure(user, platform, "context-1", "lms-u")


def test_auto_match_multiple_matches_falls_back_to_ghost(make_platform):
    """Several users sharing the claim value → ghost."""
    platform = make_platform(auto_match_user=True)
    UserFactory(email="dup@example.com")
    UserFactory(email="dup@example.com")
    user = resolve_user(platform, _claims(sub="lms-u", email="dup@example.com"))
    _assert_ghost_sub_structure(user, platform, "context-1", "lms-u")


def test_auto_match_ghost_fallback_is_deterministic_structured_sub(make_platform):
    """
    the auto-match fallback ghost uses the exact same
    structured HMAC sub as a mode-False ghost (no LtiIdentity model).
    """
    platform = make_platform(auto_match_user=True)
    UserFactory(email="dup@example.com")
    UserFactory(email="dup@example.com")
    user = resolve_user(platform, _claims(sub="lms-u", email="dup@example.com"))
    expected = ghost_sub(platform, "context-1", "lms-u")
    assert user.sub == expected


def test_create_race_recovers_with_integrity_error(make_platform):
    """
    A create collision (two launches resolving the same ghost at once) must
    be recovered by re-fetching, never by raising a duplicate-key error or
    by creating a second user.
    """
    platform = make_platform(auto_match_user=False)
    claims = _claims(sub="lms-u", context_id="c1")
    sub = ghost_sub(platform, "c1", "lms-u")
    # Pre-existing row, as if a concurrent transaction committed between the
    # filter() pre-check and this create(): the pre-check below is made to
    # "see nothing" so the create path is exercised.
    existing = UserFactory(sub=sub, email=None)

    real_filter = User.objects.filter

    def filter_that_sees_nothing(*args, **kwargs):
        # Simulate the pre-check racing ahead of the concurrent commit.
        return real_filter(*args, **kwargs).none()

    with mock.patch.object(User.objects, "filter", filter_that_sees_nothing):
        user = resolve_user(platform, claims)

    assert user.id == existing.id
    assert User.objects.filter(sub=sub).count() == 1


def test_ghost_without_sub_claim_raises(make_platform):
    """Resolving a ghost without a ``sub`` claim is an error, not silent."""
    platform = make_platform(auto_match_user=False)
    claims = {"email": "x@example.com"}
    with pytest.raises(ValueError, match="sub"):
        resolve_user(platform, claims)


def test_ghost_sub_matches_documented_regex(make_platform):
    """
    The ghost ``sub`` must match the documented structured format exactly:
    ``lti:<platform uuid>:<context uuid|->:<user uuid>``.
    """
    platform = make_platform(auto_match_user=False)
    sub = ghost_sub(platform, "course-1", "lms-user-A")
    assert _GHOST_SUB_RE.match(sub), sub


def test_ghost_sub_without_context_matches_documented_regex(make_platform):
    """The platform-level (no-context) ghost sub also matches the regex."""
    platform = make_platform(auto_match_user=False)
    sub = ghost_sub(platform, None, "lms-user-A")
    assert _GHOST_SUB_RE.match(sub), sub
    assert sub.split(":")[2] == "-"


def test_ghost_sub_is_at_most_255_chars(make_platform):
    """The structured sub must fit the ``core.User.sub`` field's max_length."""
    platform = make_platform(auto_match_user=False)
    sub = ghost_sub(platform, "course-1", "lms-user-A")
    assert len(sub) <= 255


def test_ghost_user_passes_full_clean_validation(make_platform):
    """
    A ghost's structured ``sub`` must pass ``core.User``'s own
    ``sub_validator`` (ASCII-only) via ``full_clean()`` — not merely "looks
    right", but actually valid per the model's own validators.
    """
    platform = make_platform(auto_match_user=False)
    user = resolve_user(platform, _claims(sub="lms-user-A", context_id="course-1"))
    user.full_clean()  # must not raise


def test_resolved_users_never_have_a_none_sub(make_platform):
    """
    Every resolution branch (ghost, auto-match-fallback-ghost) must leave
    ``sub`` set: the OIDC backend updates existing
    users via ``filter(sub=user.sub)``, so a ``None`` sub would make that
    user permanently unreachable by SSO.
    """
    ghost_platform = make_platform(auto_match_user=False)
    ghost = resolve_user(ghost_platform, _claims(sub="lms-u1"))
    assert ghost.sub is not None

    fallback_platform = make_platform(auto_match_user=True)
    UserFactory(email="dup2@example.com")
    UserFactory(email="dup2@example.com")
    fallback_ghost = resolve_user(
        fallback_platform, _claims(sub="lms-u2", email="dup2@example.com")
    )
    assert fallback_ghost.sub is not None


def test_ghost_users_for_context_on_a_platform_scoped_to_no_course(make_platform):
    """
    When ghosts are not per course, the ghosts of "a context" are the
    platform-level ghosts, whatever the context asked for.
    """
    platform = make_platform(ghost_user_per_context=False)
    ghost = resolve_user(platform, _claims(sub="lms-u"))

    assert list(ghost_users_for_context(platform, "any-context")) == [ghost]
    assert list(ghost_users_for_context(platform, "")) == [ghost]


def _lis_claims(person_sourcedid, **kwargs):
    """Return the claims of a launch carrying ``lis.person_sourcedid``."""
    return {
        **_claims(**kwargs),
        "https://purl.imsglobal.org/spec/lti/claim/lis": {
            "person_sourcedid": person_sourcedid
        },
    }


def test_auto_match_person_sourcedid_on_sub(make_platform):
    """``lis.person_sourcedid`` can be matched on the Docs ``sub``."""
    platform = make_platform(
        auto_match_user=True,
        match_claim="lis.person_sourcedid",
        match_user_field="sub",
    )
    UserFactory(email="learner@example.com")
    user = UserFactory(sub="P-12345", email="other@example.com")
    assert resolve_user(platform, _lis_claims(" P-12345 ")).id == user.id


def test_auto_match_person_sourcedid_on_email(make_platform):
    """The claim and the user field are chosen independently."""
    platform = make_platform(auto_match_user=True, match_claim="lis.person_sourcedid")
    user = UserFactory(email="jo@example.org")
    assert resolve_user(platform, _lis_claims("Jo@Example.org")).id == user.id


def test_auto_match_email_claim_on_sub(make_platform):
    """The email claim can be matched on the Docs ``sub``."""
    platform = make_platform(auto_match_user=True, match_user_field="sub")
    user = UserFactory(sub="learner@example.com", email=None)
    assert resolve_user(platform, _claims()).id == user.id


def test_auto_match_sub_is_case_sensitive(make_platform):
    """A ``sub`` only matches exactly."""
    platform = make_platform(
        auto_match_user=True,
        match_claim="lis.person_sourcedid",
        match_user_field="sub",
    )
    user = UserFactory(sub="P-abc")
    resolved = resolve_user(platform, _lis_claims("P-ABC"))
    assert resolved.id != user.id
    assert resolved.sub.startswith(GHOST_SUB_PREFIX)


@pytest.mark.parametrize(
    "lis",
    [
        None,
        "P-12345",
        {},
        {"person_sourcedid": ""},
        {"person_sourcedid": "  "},
        {"person_sourcedid": 12345},
    ],
)
def test_auto_match_ignores_an_unusable_person_sourcedid(make_platform, lis):
    """Without a usable claim, the launch does not fall back to the email."""
    platform = make_platform(
        auto_match_user=True,
        match_claim="lis.person_sourcedid",
        match_user_field="sub",
    )
    UserFactory(sub="12345", email="learner@example.com")
    claims = {**_claims(), "https://purl.imsglobal.org/spec/lti/claim/lis": lis}
    assert resolve_user(platform, claims).sub.startswith(GHOST_SUB_PREFIX)


def test_auto_match_never_opens_a_ghost(make_platform):
    """A claim holding the ``sub`` of a ghost does not open its account."""
    platform = make_platform(
        auto_match_user=True,
        match_claim="lis.person_sourcedid",
        match_user_field="sub",
    )
    ghost = resolve_user(platform, _claims(sub="lms-user-A"))
    resolved = resolve_user(platform, _lis_claims(ghost.sub, sub="lms-user-B"))
    assert resolved.id != ghost.id


def test_non_ascii_subject_and_context_resolve_ghost_deterministically(make_platform):
    """Non-ASCII LMS subjects and context ids hash cleanly with UTF-8."""
    platform = make_platform(auto_match_user=False)
    claims = _claims(sub="élève-éàü", context_id="cours-日本語")
    first = resolve_user(platform, claims)
    second = resolve_user(platform, claims)
    assert first.id == second.id
    assert _GHOST_SUB_RE.match(first.sub), first.sub


def test_inactive_existing_ghost_raises_launch_error(make_platform):
    """A ghost deactivated by an administrator is refused instead of logged in."""
    platform = make_platform(auto_match_user=False)
    claims = _claims(sub="deactivated-ghost", context_id="course-1")
    ghost = resolve_user(platform, claims)
    ghost.is_active = False
    ghost.save(update_fields=["is_active"])

    with pytest.raises(LaunchError) as exc_info:
        resolve_user(platform, claims)
    assert exc_info.value.reason.name == "INVALID_CLAIMS"


@pytest.mark.parametrize(
    ("raw_name", "expected_name"),
    [
        ("A" * 150, "A" * 100),
        ("\ud800", ""),
        ("bad\x00name", ""),
        (["not-a-string"], ""),
    ],
)
def test_ghost_name_is_bounded_and_sanitized(make_platform, raw_name, expected_name):
    """Overlong, non-string, surrogate, or NUL ``name`` claims never fail ghost creation."""
    platform = make_platform(auto_match_user=False)
    user = resolve_user(
        platform,
        _claims(
            sub=f"ghost-{expected_name}-{type(raw_name).__name__}", full_name=raw_name
        ),
    )
    assert user.full_name == expected_name
