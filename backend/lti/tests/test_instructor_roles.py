"""
Instructor roles of a launch: the whole ``roles`` claim counts.

The ``roles`` claim of an LTI launch is a *list* and the standard does not
order it: a user holding ``[Learner, Instructor]`` is an instructor. These
tests pin the single rule (``lti.enums.is_instructor_role``), how the role of a
launch is chosen from the list, and the effect on a real launch (activation
and effective document role), in both orders.
"""

from unittest import mock

from django.test import RequestFactory
from django.urls import reverse

import pytest

from core import factories as core_factories
from core.choices import RoleChoices

from lti.enums import INSTRUCTOR_ROLES, is_instructor_role
from lti.factories import LtiLinkFactory
from lti.services import activity as activity_service
from lti.services.launch import CLAIM_ROLES, effective_lti_role
from lti.services.roles import map_lti_role_to_choices
from lti.tests import fixtures
from lti.tests.test_launch import _mock_platform_jwks, _prime_launch

pytestmark = pytest.mark.django_db

MEMBERSHIP = "http://purl.imsglobal.org/vocab/lis/v2/membership"
INSTITUTION = "http://purl.imsglobal.org/vocab/lis/v2/institution/person"
SYSTEM = "http://purl.imsglobal.org/vocab/lis/v2/system/person"
LEARNER = f"{MEMBERSHIP}#Learner"
INSTRUCTOR = f"{MEMBERSHIP}#Instructor"
TARGET_CLAIM = "https://purl.imsglobal.org/spec/lti/claim/target_link_uri"


@pytest.mark.parametrize(
    "role",
    [
        f"{MEMBERSHIP}#Instructor",
        f"{MEMBERSHIP}#TeachingAssistant",
        f"{MEMBERSHIP}#ContentDeveloper",
        f"{MEMBERSHIP}#Mentor",
        f"{MEMBERSHIP}#Administrator",
        f"{INSTITUTION}#Instructor",
        f"{INSTITUTION}#Administrator",
        f"{SYSTEM}#Administrator",
        # Sub-roles of an instructor / administrator principal role.
        f"{MEMBERSHIP}/Instructor#TeachingAssistant",
        f"{MEMBERSHIP}/Instructor#Grader",
        f"{MEMBERSHIP}/Administrator#Administrator",
        # Bare short names, still allowed for context roles.
        "Instructor",
        "TeachingAssistant",
        "Administrator",
    ],
)
def test_instructor_like_roles(role):
    """The course staff and the administrators are instructors."""
    assert is_instructor_role(role) is True


@pytest.mark.parametrize(
    "role",
    [
        LEARNER,
        f"{MEMBERSHIP}#Member",
        f"{MEMBERSHIP}#Manager",
        f"{MEMBERSHIP}#Officer",
        f"{MEMBERSHIP}/Learner#Learner",
        f"{MEMBERSHIP}/Learner#Instructor",  # a learner sub-role, not an instructor
        f"{INSTITUTION}#Student",
        f"{INSTITUTION}#Faculty",
        f"{SYSTEM}#User",
        "Learner",
        "Student",
        # Not a role at all.
        "",
        None,
        42,
        ["Instructor"],
        # Right name on the wrong vocabulary: never trusted.
        "http://example.com/vocab#Instructor",
        "http://example.com/membership#Administrator",
    ],
)
def test_other_roles_are_not_instructors(role):
    """Learners, unknown values and non-strings are not instructors."""
    assert is_instructor_role(role) is False


def test_every_listed_role_is_recognised():
    """The published set and the predicate agree."""
    assert all(is_instructor_role(role) for role in INSTRUCTOR_ROLES)
    assert LEARNER not in INSTRUCTOR_ROLES


@pytest.mark.parametrize(
    ("administrator_role", "mode"),
    [
        (f"{MEMBERSHIP}#Administrator", "handout"),
        (f"{INSTITUTION}#Administrator", "handout"),
        (f"{SYSTEM}#Administrator", "handout"),
    ],
)
def test_administrators_edit_even_a_handout(administrator_role, mode):
    """An administrator is an instructor: editor on a handout learners only read."""
    assert map_lti_role_to_choices(administrator_role, mode) == RoleChoices.EDITOR
    assert map_lti_role_to_choices(LEARNER, mode) == RoleChoices.READER


@pytest.mark.parametrize(
    ("roles", "expected"),
    [
        # An instructor-like role wins, whatever its position.
        ([LEARNER, INSTRUCTOR], INSTRUCTOR),
        ([INSTRUCTOR, LEARNER], INSTRUCTOR),
        ([LEARNER, f"{MEMBERSHIP}#Member", INSTRUCTOR], INSTRUCTOR),
        ([LEARNER, f"{INSTITUTION}#Administrator"], f"{INSTITUTION}#Administrator"),
        # Several instructor-like roles: the first of them.
        (
            [LEARNER, f"{MEMBERSHIP}#Mentor", INSTRUCTOR],
            f"{MEMBERSHIP}#Mentor",
        ),
        # No instructor-like role: the first role is kept.
        ([LEARNER], LEARNER),
        ([LEARNER, f"{MEMBERSHIP}#Member"], LEARNER),
        # A single role sent as a string instead of a list.
        (INSTRUCTOR, INSTRUCTOR),
        (LEARNER, LEARNER),
        # Junk entries are ignored.
        ([None, 3, "", LEARNER, INSTRUCTOR], INSTRUCTOR),
        ([None, 3, ""], ""),
        # Nothing usable.
        ([], ""),
        ("", ""),
        (None, ""),
        (7, ""),
        ({"role": INSTRUCTOR}, ""),
    ],
)
def test_effective_role_looks_at_the_whole_roles_claim(roles, expected):
    """The role of the launch is chosen from the whole list."""
    assert effective_lti_role({CLAIM_ROLES: roles}) == expected


def test_effective_role_without_a_roles_claim():
    """A missing claim gives no role."""
    assert effective_lti_role({}) == ""


ROLE_ORDERS = {
    "instructor-first": [INSTRUCTOR, LEARNER],
    "instructor-last": [LEARNER, INSTRUCTOR],
}


def _request():
    return RequestFactory().post(
        "/api/v1.0/lti/launch/", SERVER_NAME="docs.example.com"
    )


def _claims(roles, **extra):
    return {
        "https://purl.imsglobal.org/spec/lti/claim/deployment_id": "deployment-1",
        "https://purl.imsglobal.org/spec/lti/claim/resource_link": {"id": "rl-1"},
        CLAIM_ROLES: roles,
        **extra,
    }


@pytest.mark.parametrize("roles", ROLE_ORDERS.values(), ids=ROLE_ORDERS.keys())
def test_instructor_author_of_a_pending_row_activates_it_in_either_order(
    make_platform, roles
):
    """
    The selecting instructor activates their deep-linking row whether the
    LMS lists their instructor role first or last.
    """
    platform = make_platform(deployment_ids=["deployment-1"])
    user = core_factories.UserFactory()
    document = core_factories.DocumentFactory()
    pending = LtiLinkFactory(
        pending=True,
        platform_key=platform.key,
        deployment_id="deployment-1",
        document=document,
        created_by=user,
    )
    target = f"https://docs.example.com/docs/{document.pk}/"

    outcome = activity_service.resolve_resource_link_activity(
        _request(), _claims(roles, **{TARGET_CLAIM: target}), platform, user
    )

    assert outcome["status"] == "resolved"
    assert outcome["link"].pk == pending.pk
    assert not outcome["link"].is_pending


@pytest.mark.parametrize("roles", ROLE_ORDERS.values(), ids=ROLE_ORDERS.keys())
def test_owner_instructor_gets_the_activation_screen_in_either_order(
    make_platform, roles
):
    """
    A matched owner holding both roles is offered the activation screen
    (a learner would be told to wait).
    """
    platform = make_platform(deployment_ids=["deployment-1"])
    user = core_factories.UserFactory()
    document = core_factories.DocumentFactory(users=[(user, "owner")])
    target = f"https://docs.example.com/docs/{document.pk}/"

    outcome = activity_service.resolve_resource_link_activity(
        _request(), _claims(roles, **{TARGET_CLAIM: target}), platform, user
    )

    assert outcome["status"] == "activation"


def test_learner_only_is_still_told_to_wait(make_platform):
    """Without any instructor-like role the owner's launch is a learner's."""
    platform = make_platform(deployment_ids=["deployment-1"])
    user = core_factories.UserFactory()
    document = core_factories.DocumentFactory(users=[(user, "owner")])
    target = f"https://docs.example.com/docs/{document.pk}/"

    outcome = activity_service.resolve_resource_link_activity(
        _request(),
        _claims([LEARNER, f"{MEMBERSHIP}#Member"], **{TARGET_CLAIM: target}),
        platform,
        user,
    )

    assert outcome == {"status": "waiting"}


def _launch_and_read_the_document(client, make_platform, roles, mode):
    """
    Run a whole launch with ``roles`` on an activity in ``mode``, then read
    the launched document with the session it opened.

    Returns ``(launch response, document API response)``: the second goes
    through the LTI middleware and the role resolver, so its ``abilities``
    are what the user can really do in the editor.
    """
    platform = make_platform(deployment_ids=["deployment-1"])
    # The factory draws the link reach at random: pin a restricted document so
    # the only source of rights is the LTI role under test.
    document = core_factories.DocumentFactory(link_reach="restricted")
    LtiLinkFactory(
        platform_key=platform.key,
        deployment_id="deployment-1",
        resource_link_id="resource-link-1",
        document=document,
        mode=mode,
    )
    user = core_factories.UserFactory()
    _prime_launch(nonce="a-valid-nonce", state="a-valid-state")
    token = fixtures.build_id_token(
        issuer=platform.issuer,
        audience=platform.client_id,
        nonce="a-valid-nonce",
        deployment_id="deployment-1",
        **{CLAIM_ROLES: roles},
    )
    patch = mock.patch("lti.services.identity.resolve_user", return_value=user)

    with _mock_platform_jwks(platform), patch:
        launch = client.post(
            reverse("lti:launch"), {"state": "a-valid-state", "id_token": token}
        )

    assert launch.status_code == 302
    assert f"&next=/docs/{document.pk}/" in launch.url
    return launch, client.get(f"/api/v1.0/documents/{document.pk}/")


@pytest.mark.parametrize("roles", ROLE_ORDERS.values(), ids=ROLE_ORDERS.keys())
def test_launch_with_both_roles_edits_a_handout(client, make_platform, roles):
    """
    Through the whole launch: holding the instructor role, whatever its
    position in the list, a user edits a *handout* that learners only read.
    """
    _launch, document = _launch_and_read_the_document(
        client, make_platform, roles, "handout"
    )

    assert client.session["lti_context"]["lti_role"] == INSTRUCTOR
    assert document.status_code == 200
    abilities = document.json()["abilities"]
    assert abilities["partial_update"] is True
    assert abilities["destroy"] is False  # never more than editor through LTI


def test_learner_only_list_reads_a_handout(client, make_platform):
    """The counterpart: a learner-only list stays a reader on a handout."""
    _launch, document = _launch_and_read_the_document(
        client, make_platform, [LEARNER, f"{MEMBERSHIP}#Member"], "handout"
    )

    assert client.session["lti_context"]["lti_role"] == LEARNER
    assert document.status_code == 200
    assert document.json()["abilities"]["partial_update"] is False


@pytest.mark.parametrize(
    "administrator", [f"{MEMBERSHIP}#Administrator", f"{INSTITUTION}#Administrator"]
)
def test_an_administrator_of_the_lms_edits_a_handout(
    client, make_platform, administrator
):
    """The administrators of the course or of the institution are instructors."""
    _launch, document = _launch_and_read_the_document(
        client, make_platform, [LEARNER, administrator], "handout"
    )

    assert client.session["lti_context"]["lti_role"] == administrator
    assert document.json()["abilities"]["partial_update"] is True
