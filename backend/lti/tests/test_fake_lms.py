"""
Unit tests for the fake LMS used by the end-to-end suite.

The fake LMS is pure Python (no Django ORM), so these tests run anywhere the
backend image can import ``lti.fake_lms``. They exercise the flows the
Playwright suite drives over HTTP: login initiation URLs, signed id_tokens
carrying an activity's Docs URL as ``target_link_uri``, the deep-link return
recording an item URL (with **no** ``docs_ref``/``docs_mode``), and the
route-through of a pasted-URL activity.
"""

import base64
import html
import json
import re
from datetime import datetime, timedelta, timezone

import jwt
import pytest

from lti.fake_lms.server import (
    CLAIM_LAUNCH_PRESENTATION,
    CLAIM_MESSAGE_TYPE,
    CLAIM_TARGET_LINK_URI,
    INSTRUCTOR_ROLE,
    LEARNER_ROLE,
    FakeLMS,
)

# The Docs launch endpoint the fake LMS posts id_tokens back to (via form_post).
LAUNCH_URL = "http://localhost:8085/api/v1.0/lti/launch/"


def _payload(jwt_token):
    """Decode (without verifying) the payload dictionary of ``jwt_token``."""
    payload_b64 = jwt_token.split(".")[1]
    payload_b64 += "=" * (-len(payload_b64) % 4)
    return json.loads(
        base64.urlsafe_b64decode(payload_b64.encode("ascii")).decode("utf-8")
    )


def test_configured_activity_carries_docs_url_as_target_link_uri():
    """Once a deep-link URL is recorded, launches embed it."""
    app = FakeLMS()
    docs_url = "http://localhost:8085/docs/aaaaaaaa-aaaa-aaaa-aaaa-aaaaaaaaaaaa/"
    app.activities[("course-dl", "dl-activity")].target_link_uri = docs_url
    token = app.build_launch_id_token(
        nonce="n", login_hint="course-dl:dl-activity", audience=app.CLIENT_ID
    )
    payload = _payload(token)
    assert payload[CLAIM_TARGET_LINK_URI] == docs_url


def test_pasted_url_activity_carries_docs_url_and_activation_flag():
    """A pasted-URL activity embeds its Docs URL without a deep-link round-trip."""
    app = FakeLMS()
    docs_url = "http://localhost:8085/docs/cccccccc-cccc-4ccc-cccc-cccccccccccc/"
    activity = app.activities[("course-instructor", "instructor-activity")]
    activity.target_link_uri = docs_url
    activity.pasted_url = True
    token = app.build_launch_id_token(
        nonce="n",
        login_hint="course-instructor:instructor-activity",
        audience=app.CLIENT_ID,
    )
    payload = _payload(token)
    assert payload[CLAIM_TARGET_LINK_URI] == docs_url
    assert INSTRUCTOR_ROLE in payload["https://purl.imsglobal.org/spec/lti/claim/roles"]


def test_deep_link_return_parses_item_url_and_no_docs_ref():
    """
    ``/dlti/return/`` parses the response JWT and stores the item ``url``.

    There is no ``docs_ref``/``docs_mode`` custom parameter — the
    content item's ``url`` (the original Docs URL) is what the activity
    launches.
    """
    # Build the signed response the way the Docs deep-link API does (PyJWT,
    # same ``jwt.encode`` path as ``lti.services.deep_link``): a
    # ``LtiDeepLinkingResponse`` JWT carrying one content item whose ``url``
    # is the original Docs URL.
    docs_url = "http://localhost:8085/docs/dddddddd-dddd-4ddd-dddd-dddddddddddd/"
    app = FakeLMS()
    now = datetime.now(tz=timezone.utc)
    claims = {
        "iss": app.CLIENT_ID,
        "aud": "http://fake-lms:8084",
        "sub": "instructor-1",
        "exp": now + timedelta(seconds=300),
        "iat": now,
        "nonce": "deep-link-nonce",
        "https://purl.imsglobal.org/spec/lti/claim/message_type": (
            "LtiDeepLinkingResponse"
        ),
        "https://purl.imsglobal.org/spec/lti-dl/claim/content_items": [
            {"type": "ltiResourceLink", "url": docs_url, "title": "My Doc"}
        ],
    }
    jwt_token = jwt.encode(claims, app.private_key, algorithm="RS256")

    recorded = app.record_deep_link_return(jwt_token, ("course-dl", "dl-activity"))
    assert recorded == docs_url
    activity = app.activities[("course-dl", "dl-activity")]
    assert activity.target_link_uri == docs_url
    assert activity.pasted_url is False


def test_deep_link_return_rejects_malformed_jwt():
    """An unparseable deep-link response leaves the activity unconfigured."""
    app = FakeLMS()
    assert (
        app.record_deep_link_return("not-a-jwt", ("course-dl", "dl-activity")) is None
    )
    assert app.activities[("course-dl", "dl-activity")].target_link_uri is None


def test_deep_link_return_uses_dl_cookie_to_pick_activity():
    """
    The ``fake_lms_dl_activity`` cookie picks the activity to configure.

    Drives the POST route (handler cookies + ``deep_link_return``) so the
    cookie -> (course, activity) round-trip is exercised, not just the
    ``record_deep_link_return`` helper.
    """
    docs_url = "http://localhost:8085/docs/eeeeeeee-eeee-4eee-eeee-eeeeeeeeeeee/"
    app = FakeLMS()
    now = datetime.now(tz=timezone.utc)
    claims = {
        "iss": app.CLIENT_ID,
        "aud": "http://fake-lms:8084",
        "sub": "instructor-1",
        "exp": now + timedelta(seconds=300),
        "iat": now,
        "https://purl.imsglobal.org/spec/lti/claim/message_type": (
            "LtiDeepLinkingResponse"
        ),
        "https://purl.imsglobal.org/spec/lti-dl/claim/content_items": [
            {"type": "ltiResourceLink", "url": docs_url, "title": "My Doc"}
        ],
    }
    jwt_token = jwt.encode(claims, app.private_key, algorithm="RS256")

    response = app.handle_post(
        "/dlti/return/",
        {"JWT": [jwt_token]},
        cookies={"fake_lms_dl_activity": "course-dl:dl-activity"},
    )
    assert response.status == 200
    activity = app.activities[("course-dl", "dl-activity")]
    assert activity.target_link_uri == docs_url

    # An unknown cookie maps to no activity and is refused.
    response = app.handle_post(
        "/dlti/return/",
        {"JWT": [jwt_token]},
        cookies={"fake_lms_dl_activity": "malformed"},
    )
    assert response.status == 400


def _form(response):
    """Return the action and the fields of an auto-posting page."""
    action = re.search(r"action='([^']*)'", response.body).group(1)
    fields = dict(re.findall(r"name='([^']*)' value='([^']*)'", response.body))
    return html.unescape(action), {k: html.unescape(v) for k, v in fields.items()}


def _authorize_query(**extra):
    """An authorization request as Docs sends it, plus ``extra``."""
    return {
        "response_type": ["id_token"],
        "response_mode": ["form_post"],
        "scope": ["openid"],
        "client_id": [FakeLMS.CLIENT_ID],
        "state": ["s"],
        "nonce": ["n"],
        "redirect_uri": ["http://localhost:8085/api/v1.0/lti/launch/"],
        "login_hint": ["course-reader:reader-activity"],
        **extra,
    }


def test_course_launch_posts_the_docs_login_initiation():
    """
    ``/course/<id>/launch/`` auto-posts the initiation to Docs'
    ``/lti/login/``, a form POST as Moodle sends it.
    """
    app = FakeLMS()
    response = app.handle_get(
        "/course/course-reader/launch/", {"activity": ["reader-activity"]}
    )
    assert response.status == 200
    assert "method='POST'" in response.body
    action, fields = _form(response)
    assert action == "http://localhost:8085/api/v1.0/lti/login/"
    assert fields["login_hint"] == "course-reader:reader-activity"
    assert fields["iss"] == FakeLMS.ISSUER
    assert fields["client_id"] == FakeLMS.CLIENT_ID


def test_course_deep_link_posts_and_sets_dl_cookie():
    """The deep-link flow posts Docs' login and records the activity cookie."""
    app = FakeLMS()
    response = app.handle_get(
        "/course/course-dl/dl/launch/", {"activity": ["dl-activity"]}
    )
    assert _form(response)[0] == "http://localhost:8085/api/v1.0/lti/login/"
    assert any(
        "fake_lms_dl_activity=course-dl:dl-activity" in header
        for header in response.cookies
    )


def test_authorize_returns_auto_post_form_to_docs_launch():
    """The authorization endpoint auto-posts the signed id_token to Docs' launch."""
    app = FakeLMS()
    response = app.handle_get(
        "/oauth/authorize/", _authorize_query(state=["s3cret"], nonce=["nonce-1"])
    )
    assert response.status == 200
    body = response.body
    # The form must POST to the Docs launch endpoint and carry a state + id_token.
    assert "action='http://localhost:8085/api/v1.0/lti/launch/'" in body
    assert "name='state' value='s3cret'" in body
    assert "name='id_token'" in body


def test_authorize_produces_deep_link_request_token_when_requested():
    """``message_type=LtiDeepLinkingRequest`` yields a deep-link signed token."""
    app = FakeLMS()
    response = app.handle_get(
        "/oauth/authorize/",
        _authorize_query(
            login_hint=["course-dl:dl-activity"],
            message_type=["LtiDeepLinkingRequest"],
        ),
    )
    # Recover the id_token from the auto-post form and check its claim.
    body = response.body
    # id_token value is a dotted JWT with no html-special chars except the dots.
    token = body.split("name='id_token' value='")[1].split("'")[0]
    payload = _payload(token)
    assert payload[CLAIM_MESSAGE_TYPE] == "LtiDeepLinkingRequest"


@pytest.mark.parametrize(
    ("param", "value", "reason"),
    [
        ("response_mode", [], "Invalid response_mode"),
        ("response_mode", ["query"], "Invalid response_mode"),
        ("response_type", ["code"], "Invalid response_type"),
        ("scope", ["profile"], "Invalid scope"),
        ("client_id", ["someone-else"], "Unknown client_id"),
        ("nonce", [], "Missing nonce"),
    ],
)
def test_authorize_refuses_a_request_moodle_would_refuse(param, value, reason):
    """
    Like Moodle, an incomplete authorization request gets an error posted
    back to the tool, never a signed token.
    """
    app = FakeLMS()
    response = app.handle_get("/oauth/authorize/", _authorize_query(**{param: value}))

    action, fields = _form(response)
    assert action == "http://localhost:8085/api/v1.0/lti/launch/"
    assert fields == {
        "error": "invalid_request",
        "error_description": reason,
        "state": "s",
    }


def test_jwks_endpoint_publishes_platform_public_key():
    """``GET /jwks`` returns a JSON JWKS with the platform public key (by kid)."""
    app = FakeLMS()
    response = app.handle_get("/jwks", {})
    assert response.status == 200
    assert response.headers["Content-Type"] == "application/json"
    data = json.loads(response.body)
    keys = data["keys"]
    assert len(keys) == 1
    assert keys[0]["kty"] == "RSA"
    assert "kid" in keys[0]


def test_deep_link_login_carries_the_message_hint():
    """
    The deep-link login forwards ``lti_message_hint`` to Docs, as a real LMS
    does, and a resource-link launch does not.
    """
    app = FakeLMS()
    dl = app.handle_get("/course/course-dl/dl/launch/", {"activity": ["dl-activity"]})
    launch = app.handle_get(
        "/course/course-reader/launch/", {"activity": ["reader-activity"]}
    )

    assert _form(dl)[1]["lti_message_hint"] == "LtiDeepLinkingRequest"
    assert "lti_message_hint" not in _form(launch)[1]


def test_authorize_reads_the_message_hint_forwarded_by_docs():
    """
    Docs sends ``lti_message_hint`` back to the authorize endpoint (not
    ``message_type``): it selects the signed message type.
    """
    app = FakeLMS()

    def message_type(**extra):
        response = app.handle_get(
            "/oauth/authorize/",
            _authorize_query(login_hint=["course-dl:dl-activity"], **extra),
        )
        token = response.body.split("name='id_token' value='")[1].split("'")[0]
        return _payload(token)[CLAIM_MESSAGE_TYPE]

    assert (
        message_type(lti_message_hint=["LtiDeepLinkingRequest"])
        == "LtiDeepLinkingRequest"
    )
    assert message_type() == "LtiResourceLinkRequest"
    # An unknown hint never reaches the signer.
    assert message_type(lti_message_hint=["bogus"]) == "LtiResourceLinkRequest"


def test_course_launch_with_storage_sends_the_storage_target():
    """``storage=1`` makes the login initiation carry ``lti_storage_target``."""
    app = FakeLMS()
    plain = app.handle_get(
        "/course/course-reader/launch/", {"activity": ["reader-activity"]}
    )
    storage = app.handle_get(
        "/course/course-reader/launch/",
        {"activity": ["reader-activity"], "storage": ["1"]},
    )

    assert "lti_storage_target" not in _form(plain)[1]
    assert _form(storage)[1]["lti_storage_target"] == "fake-lms-storage"


def test_course_view_embeds_the_docs_launch_in_an_iframe():
    """
    The view page frames the LMS launch route, i.e. Docs from another
    origin, and has no storage frame unless asked.
    """
    app = FakeLMS()
    response = app.handle_get(
        "/course/course-reader/view/", {"activity": ["reader-activity"]}
    )

    assert response.status == 200
    assert "<iframe name='docs'" in response.body
    assert "/course/course-reader/launch/?activity=reader-activity" in response.body
    assert "fake-lms-storage" not in response.body


def test_course_view_with_storage_hosts_the_ims_storage_frame():
    """
    ``storage=1`` adds the named storage frame answering the IMS
    ``lti.put_data`` / ``lti.get_data`` messages with ``key`` / ``value``.
    """
    app = FakeLMS()
    response = app.handle_get(
        "/course/course-reader/view/",
        {"activity": ["reader-activity"], "storage": ["1"]},
    )

    assert "name='fake-lms-storage'" in response.body
    assert "launch/?activity=reader-activity&amp;storage=1" in response.body
    for subject in ("lti.put_data", "lti.get_data"):
        assert subject in response.body
        assert f"{subject}.response" in response.body


def test_state_endpoint_reports_whole_lms_state():
    """``GET /api/state/`` returns issuer, auth URL and each activity's config."""
    app = FakeLMS()
    response = app.handle_get("/api/state/", {})
    assert response.status == 200
    assert response.headers["Content-Type"] == "application/json"
    state = json.loads(response.body)
    assert state["issuer"] == app.ISSUER
    assert state["auth_login_url"] == app.auth_login_url
    assert "activities" in state
    # Every configured activity key is present and serialisable.
    assert len(state["activities"]) == len(app.activities)
    for key, value in state["activities"].items():
        # Each key is ``<course>:<activity>`` (colon separator).
        assert ":" in key
        assert key.count(":") == 1
        assert set(value) >= {"sub", "role", "context_id", "configured"}


def test_setup_applies_partial_config_to_an_existing_activity():
    """``/api/setup/`` mutates only the given keys of an existing activity."""
    app = FakeLMS()
    activity = app.activities[("course-reader", "reader-activity")]
    activity.target_link_uri = "http://localhost:8085/docs/abc/"
    response = app.handle_post(
        "/api/setup/",
        {
            "activities": {
                "course-reader:reader-activity": {
                    "sub": "learner-reader-swapped",
                    "role": "Instructor",
                }
            }
        },
    )
    assert response.status == 200
    # Partial config: sub and role changed, URL and pasted_url untouched.
    assert activity.sub == "learner-reader-swapped"
    assert activity.role == INSTRUCTOR_ROLE
    assert activity.target_link_uri == "http://localhost:8085/docs/abc/"
    assert activity.pasted_url is False
    state = json.loads(response.body)
    assert state["activities"]["course-reader:reader-activity"]["role"] == "Instructor"


def test_setup_add_activities_creates_new_activities():
    """The ``add_activities`` block creates brand-new course activities."""
    app = FakeLMS()
    response = app.handle_post(
        "/api/setup/",
        {
            "add_activities": [
                {"course": "course-new", "id": "new-activity", "sub": "s1"},
                {
                    "course": "course-new",
                    "id": "instr-activity",
                    "role": "Instructor",
                    "context_id": "course-new",
                    "target_link_uri": "http://localhost:8085/docs/x/",
                },
            ]
        },
    )
    assert response.status == 200
    learner = app.activities[("course-new", "new-activity")]
    assert learner.sub == "s1"
    assert learner.role == LEARNER_ROLE
    assert learner.context_id == "course-new"
    instr = app.activities[("course-new", "instr-activity")]
    assert instr.role == INSTRUCTOR_ROLE
    assert instr.target_link_uri == "http://localhost:8085/docs/x/"
    # Returned state includes the new activities.
    state = json.loads(response.body)
    assert "course-new:new-activity" in state["activities"]


def test_deep_linking_request_carries_the_deep_linking_settings():
    """
    A deep-linking request has the ``deep_linking_settings`` claim a real LMS
    sends (return URL, accepted types); a resource-link launch does not.
    """
    app = FakeLMS()

    def payload(message_type):
        token = app.build_launch_id_token(
            nonce="n",
            login_hint="course-dl:dl-activity",
            audience=app.CLIENT_ID,
            message_type=message_type,
        )
        return _payload(token)

    settings = payload("LtiDeepLinkingRequest")[
        "https://purl.imsglobal.org/spec/lti-dl/claim/deep_linking_settings"
    ]
    assert settings["deep_link_return_url"].endswith("/dlti/return/")
    assert "ltiResourceLink" in settings["accept_types"]
    assert (
        "https://purl.imsglobal.org/spec/lti-dl/claim/deep_linking_settings"
        not in payload("LtiResourceLinkRequest")
    )


def test_activity_email_is_sent_as_the_email_claim_and_can_be_changed():
    """
    An activity with an email sends it as the ``email`` claim (a matched
    user in the e2e platform); clearing it again gives a ghost-style launch.
    """
    app = FakeLMS()
    app.handle_post(
        "/api/setup/",
        {"activities": {"course-dl:dl-activity": {"email": "teacher@example.com"}}},
    )

    def claims():
        token = app.build_launch_id_token(
            nonce="n", login_hint="course-dl:dl-activity", audience=app.CLIENT_ID
        )
        return _payload(token)

    assert claims()["email"] == "teacher@example.com"
    assert app.activities[("course-dl", "dl-activity")].to_dict()["email"] == (
        "teacher@example.com"
    )
    app.handle_post(
        "/api/setup/", {"activities": {"course-dl:dl-activity": {"email": None}}}
    )
    assert "email" not in claims()
    assert app.platform_config()["auto_match_user"] is True


def test_activity_roles_list_is_sent_in_order():
    """
    ``roles`` sends the claim as a list in the given order (an instructor
    listed after a learner role is valid LTI); without it the single role is
    sent.
    """
    app = FakeLMS()
    roles_claim = "https://purl.imsglobal.org/spec/lti/claim/roles"

    def roles():
        token = app.build_launch_id_token(
            nonce="n", login_hint="course-dl:dl-activity", audience=app.CLIENT_ID
        )
        return _payload(token)[roles_claim]

    single = roles()
    app.handle_post(
        "/api/setup/",
        {"activities": {"course-dl:dl-activity": {"roles": ["Learner", "Instructor"]}}},
    )

    assert len(single) == 1
    assert [role.rsplit("#", 1)[1] for role in roles()] == ["Learner", "Instructor"]
    assert app.activities[("course-dl", "dl-activity")].to_dict()["roles"] == [
        "Learner",
        "Instructor",
    ]
    app.handle_post(
        "/api/setup/", {"activities": {"course-dl:dl-activity": {"roles": []}}}
    )
    assert roles() == single


def test_activity_locale_is_sent_as_launch_presentation_claim():
    """
    An activity with a locale signs it as ``launch_presentation.locale``,
    and the claim is omitted without one.
    """
    app = FakeLMS()
    app.handle_post(
        "/api/setup/", {"activities": {"course-dl:dl-activity": {"locale": "de"}}}
    )

    def claims():
        token = app.build_launch_id_token(
            nonce="n", login_hint="course-dl:dl-activity", audience=app.CLIENT_ID
        )
        return _payload(token)

    assert claims()[CLAIM_LAUNCH_PRESENTATION] == {"locale": "de"}
    app.handle_post(
        "/api/setup/",
        {"activities": {"course-dl:dl-activity": {"locale": None}}},
    )
    assert CLAIM_LAUNCH_PRESENTATION not in claims()


def test_setup_sets_and_clears_locale_leaving_other_config_untouched():
    """
    ``/api/setup/`` sets and clears ``locale`` on an activity without
    changing its other configuration, and ``/api/state/`` round-trips it.
    """
    app = FakeLMS()
    activity = app.activities[("course-reader", "reader-activity")]
    activity.target_link_uri = "http://localhost:8085/docs/abc/"

    response = app.handle_post(
        "/api/setup/",
        {"activities": {"course-reader:reader-activity": {"locale": "fr-FR"}}},
    )
    assert response.status == 200
    assert activity.locale == "fr-FR"
    assert activity.target_link_uri == "http://localhost:8085/docs/abc/"
    assert activity.pasted_url is False
    state = json.loads(response.body)
    assert state["activities"]["course-reader:reader-activity"]["locale"] == "fr-FR"

    state = json.loads(app.handle_get("/api/state/", {}).body)
    assert state["activities"]["course-reader:reader-activity"]["locale"] == "fr-FR"

    app.handle_post(
        "/api/setup/",
        {"activities": {"course-reader:reader-activity": {"locale": None}}},
    )
    assert activity.locale is None
    state = json.loads(app.handle_get("/api/state/", {}).body)
    assert state["activities"]["course-reader:reader-activity"]["locale"] is None
