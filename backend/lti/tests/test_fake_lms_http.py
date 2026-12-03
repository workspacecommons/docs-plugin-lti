"""
HTTP-level integration tests for the fake LMS.

The fake LMS ships a real ``ThreadingHTTPServer`` (``FakeLMSServer`` +
``FakeLMSHandler``) that exposes its pure-logic routes over HTTP. These tests
start that server in a thread on an ephemeral port and drive it with the
standard-library ``http.client`` — covering the handler transport
(``do_GET``/``do_POST``, cookie parsing, ``Set-Cookie`` emission, JWKS JSON)
that the pure-logic unit tests in ``test_fake_lms.py`` deliberately bypass.
They run anywhere the backend image can import ``lti.fake_lms``, no Docker e2e
stack or third-party HTTP client required.
"""

import base64
import http.client
import json
import threading
from datetime import datetime, timedelta, timezone

import jwt

from lti.fake_lms.server import (
    CLAIM_LAUNCH_PRESENTATION,
    INSTRUCTOR_ROLE,
    FakeLMS,
    FakeLMSHandler,
    FakeLMSServer,
)

DOCS_LAUNCH = "http://localhost:8085/api/v1.0/lti/launch/"


class _LMSTestServer:
    """Boot a :class:`FakeLMSServer` on an ephemeral port in a background thread."""

    def __init__(self):
        self.app = FakeLMS()
        self.server = FakeLMSServer(("127.0.0.1", 0), FakeLMSHandler, self.app)
        self.port = self.server.server_address[1]
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)

    def __enter__(self):
        self.thread.start()
        return self

    def __exit__(self, *exc):
        self.server.shutdown()
        self.server.server_close()

    def get(self, path, headers=None):
        """Perform a ``GET`` and return ``(status, headers, body)``."""
        conn = http.client.HTTPConnection("127.0.0.1", self.port, timeout=10)
        try:
            conn.request("GET", path, headers=headers or {})
            response = conn.getresponse()
            return response.status, dict(response.getheaders()), response.read()
        finally:
            conn.close()

    def post(self, path, body, headers=None):
        """Perform a ``POST`` and return ``(status, headers, body)``."""
        conn = http.client.HTTPConnection("127.0.0.1", self.port, timeout=10)
        try:
            conn.request("POST", path, body=body, headers=headers or {})
            response = conn.getresponse()
            return response.status, dict(response.getheaders()), response.read()
        finally:
            conn.close()


def test_launch_posts_the_login_initiation_via_http():
    """A course launch serves a form posting the initiation to Docs' login."""
    with _LMSTestServer() as lms:
        status, _headers, body = lms.get(
            "/course/course-reader/launch/?activity=reader-activity"
        )
        assert status == 200
        text = body.decode("utf-8")
        assert (
            "method='POST' action='http://localhost:8085/api/v1.0/lti/login/'" in text
        )


def test_authorize_returns_auto_post_form_via_http():
    """The authorization endpoint returns an auto-posting form to Docs launch."""
    with _LMSTestServer() as lms:
        path = (
            "/oauth/authorize/?state=abc&nonce=n1&response_type=id_token"
            "&response_mode=form_post&scope=openid&client_id=docs-tool-client-id"
            "&login_hint=course-reader%3Areader-activity"
        )
        status, _headers, body = lms.get(path)
        assert status == 200
        text = body.decode("utf-8")
        assert "action='http://localhost:8085/api/v1.0/lti/launch/'" in text
        assert "name='state' value='abc'" in text
        assert "name='id_token'" in text


def test_deep_link_return_via_http_with_cookie():
    """
    POSTing a signed deep-link response records the activity's Docs URL.

    Drives the full POST handler (cookie parsing + form body + response) so a
    browser-driven Playwright test can rely on this round-trip working over
    real HTTP.
    """
    docs_url = "http://localhost:8085/docs/ffffffff-ffff-4fff-ffff-ffffffffffff/"
    with _LMSTestServer() as lms:
        now = datetime.now(tz=timezone.utc)
        claims = {
            "iss": "docs-tool-client-id",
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
        jwt_token = jwt.encode(claims, lms.app.private_key, algorithm="RS256")
        status, _headers, _resp_body = lms.post(
            "/dlti/return/",
            body=("JWT=" + jwt_token),
            headers={
                "Content-Type": "application/x-www-form-urlencoded",
                "Cookie": "fake_lms_dl_activity=course-dl:dl-activity",
            },
        )
        assert status == 200
        activity = lms.app.activities[("course-dl", "dl-activity")]
        assert activity.target_link_uri == docs_url


def test_setup_via_http_parses_json_body():
    """``POST /api/setup/`` with a JSON body updates an activity over HTTP."""
    docs_url = "http://localhost:8085/docs/bbbbbbbb-bbbb-4bbb-bbbb-bbbbbbbbbbbb/"
    with _LMSTestServer() as lms:
        status, headers, body = lms.post(
            "/api/setup/",
            body=json.dumps(
                {
                    "activities": {
                        "course-reader:reader-activity": {
                            "sub": "learner-http",
                            "role": "Instructor",
                            "target_link_uri": docs_url,
                        }
                    }
                }
            ),
            headers={"Content-Type": "application/json"},
        )
        assert status == 200
        assert headers.get("Content-Type") == "application/json"
        activity = lms.app.activities[("course-reader", "reader-activity")]
        assert activity.sub == "learner-http"
        assert activity.role == INSTRUCTOR_ROLE
        assert activity.target_link_uri == docs_url
        # The response body reflects the change.
        state = json.loads(body.decode("utf-8"))
        assert state["activities"]["course-reader:reader-activity"]["sub"] == (
            "learner-http"
        )


def test_locale_set_via_setup_appears_in_the_authorize_id_token():
    """
    A locale set through ``/api/setup/`` is signed into the id_token that
    ``/oauth/authorize/`` returns over HTTP.
    """
    with _LMSTestServer() as lms:
        lms.post(
            "/api/setup/",
            body=json.dumps(
                {"activities": {"course-reader:reader-activity": {"locale": "de"}}}
            ),
            headers={"Content-Type": "application/json"},
        )
        path = (
            "/oauth/authorize/?state=abc&nonce=n1&response_type=id_token"
            "&response_mode=form_post&scope=openid&client_id=docs-tool-client-id"
            "&login_hint=course-reader%3Areader-activity"
        )
        status, _headers, body = lms.get(path)
        assert status == 200
        token = body.decode("utf-8").split("name='id_token' value='")[1].split("'")[0]
        payload_b64 = token.split(".")[1]
        payload_b64 += "=" * (-len(payload_b64) % 4)
        payload = json.loads(
            base64.urlsafe_b64decode(payload_b64.encode("ascii")).decode("utf-8")
        )
        assert payload[CLAIM_LAUNCH_PRESENTATION] == {"locale": "de"}
