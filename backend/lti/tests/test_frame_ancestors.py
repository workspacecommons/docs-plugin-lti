"""
Tests for framing of the LTI backend responses.

The LMS embeds Docs' LTI endpoints in a cross-origin iframe, so their
responses must NOT send ``X-Frame-Options: DENY`` (the global default,
applied by ``XFrameOptionsMiddleware`` everywhere else) and must instead
carry a ``Content-Security-Policy: frame-ancestors`` directive naming the
origins of the platform of the session, or of every configured platform
without one, unless ``LTI_FRAME_ANCESTORS`` names them explicitly. Every
other CSP directive stays at its global (locked-down) value.

Covers ``LoginView``, ``LaunchView`` and ``ActivateView`` (``lti/views.py``)
and ``DeepLinkApiView`` (``lti/api/deep_link.py``, exercised through its
``DeepLinkDocumentsView`` subclass), what Docs answers the frontend server
for a page without a session, plus the non-regression that an ordinary
endpoint keeps ``X-Frame-Options: DENY`` and ``frame-ancestors 'none'``.
"""

from django.test import RequestFactory
from django.urls import reverse

import pytest
from rest_framework.test import APIClient

from core import embedding

from lti.framing import platform_origins, session_origins

pytestmark = pytest.mark.django_db


def _request(session=None):
    """Return a request holding ``session``."""
    request = RequestFactory().get("/")
    request.session = session or {}
    return request


def _csp_directives(response):
    """Return the response's CSP header split into a set of directives."""
    header = response.headers.get("Content-Security-Policy", "")
    return {directive.strip() for directive in header.split(";") if directive.strip()}


@pytest.fixture(name="two_platforms")
def two_platforms_fixture(make_platform):
    """Two platforms, one of which has its login endpoint on another host."""
    return [
        make_platform(
            issuer="https://moodle.example.org",
            auth_login_url="https://moodle.example.org/mod/lti/auth.php",
        ),
        make_platform(
            issuer="https://studip.example.org",
            auth_login_url="https://auth.example.org:8443/lti/login",
        ),
    ]


class TestFrameAncestors:
    """The origins allowed to frame the LTI pages."""

    def test_derived_from_the_platforms(self, two_platforms):
        """
        Without a session, they are the issuer and login endpoint origins of
        every platform, each once; a session is framed by those of its
        platform only.
        """
        _moodle, studip = two_platforms

        assert platform_origins(_request()) == [
            "https://moodle.example.org",
            "https://studip.example.org",
            "https://auth.example.org:8443",
        ]
        assert session_origins(studip) == [
            "https://studip.example.org",
            "https://auth.example.org:8443",
        ]

    def test_no_platform_means_no_framing(self, settings):
        """Without any platform, nothing may frame the LTI pages."""
        settings.LTI_PLATFORMS = "[]"

        assert embedding.frame_ancestors(_request()) == ["'none'"]

    def test_explicit_setting_wins(self, settings, two_platforms):
        """``LTI_FRAME_ANCESTORS`` replaces the derived origins."""
        settings.LTI_FRAME_ANCESTORS = "https://lms.example.com https://other.org"

        expected = ["https://lms.example.com", "https://other.org"]
        assert platform_origins(_request()) == expected
        assert session_origins(two_platforms[0]) == expected

    def test_a_platform_added_is_taken_into_account_at_once(
        self, client, make_platform
    ):
        """The directive is computed for each response, not at start-up."""
        make_platform(issuer="https://first.example.org")
        first = _csp_directives(client.get(reverse("lti:login")))
        make_platform(issuer="https://second.example.org")
        second = _csp_directives(client.get(reverse("lti:login")))

        assert not any("second.example.org" in d for d in first)
        assert any(
            d.startswith("frame-ancestors") and "https://second.example.org" in d
            for d in second
        )


class TestLoginViewFraming:
    """The login must be frameable by the LMS."""

    def test_response_has_no_x_frame_options(self, client):
        """The login response is exempted from the clickjacking middleware."""
        # No iss/client_id: short-circuits to a plain 400, a cheap way to
        # exercise the decorated ``dispatch`` without a registered platform.
        response = client.get(reverse("lti:login"))

        assert response.status_code == 400
        assert "X-Frame-Options" not in response.headers

    def test_response_lets_the_platforms_frame_it(self, client, two_platforms):
        """Only the platforms' origins may frame it."""
        del two_platforms
        response = client.get(reverse("lti:login"))

        assert (
            "frame-ancestors https://moodle.example.org https://studip.example.org "
            "https://auth.example.org:8443"
        ) in _csp_directives(response)

    def test_other_csp_directives_stay_locked_down(self, client):
        """
        Only ``frame-ancestors`` and the nonce'd inline script of the
        postMessage page are relaxed; the rest keeps the deny-all policy
        configured in ``CONTENT_SECURITY_POLICY['DIRECTIVES']``.
        """
        response = client.get(reverse("lti:login"))

        directives = _csp_directives(response)
        assert "default-src 'none'" in directives
        assert "form-action 'none'" in directives
        assert "connect-src 'none'" in directives
        assert not any(d.startswith("script-src *") for d in directives)
        assert "unsafe-inline" not in " ".join(directives)


@pytest.mark.parametrize(("name", "status"), [("launch", 303), ("activate", 400)])
def test_launch_and_activation_are_framed_by_the_platforms(
    client, two_platforms, name, status
):
    """
    Even a refusal is exempted from ``X-Frame-Options`` and carries the
    platforms' origins. The launch refusal is a redirect to the error page;
    the activation refusal stays a bare 400.
    """
    del two_platforms
    response = client.post(reverse(f"lti:{name}"), {})

    assert response.status_code == status
    assert "X-Frame-Options" not in response.headers
    assert any(
        d.startswith("frame-ancestors https://moodle.example.org")
        for d in _csp_directives(response)
    )


def test_deep_link_api_is_framed_by_the_platforms(two_platforms):
    """``DeepLinkApiView`` subclasses are frameable, refusals included."""
    del two_platforms
    response = APIClient().get(reverse("lti:deep-link-documents"))

    assert response.status_code in (401, 403)
    assert "X-Frame-Options" not in response.headers
    assert any(
        d.startswith("frame-ancestors https://moodle.example.org")
        for d in _csp_directives(response)
    )


def test_non_lti_endpoints_keep_deny_and_none(client):
    """``/api/v1.0/config/`` still gets the global locked-down policy."""
    response = client.get("/api/v1.0/config/")

    assert response.status_code == 200
    assert response.headers.get("X-Frame-Options") == "DENY"
    assert "frame-ancestors 'none'" in _csp_directives(response)


def test_the_frontend_server_lets_the_platforms_frame_a_page_without_session(
    client, two_platforms
):
    """
    Docs answers the frontend server with every platform for a page without
    an embedded session: the entry page must be shown in their iframe even
    when the browser dropped the session cookie.
    """
    del two_platforms

    response = client.get(reverse("embedded-frame-ancestors"))

    assert response["X-Frame-Ancestors"] == (
        "https://moodle.example.org https://studip.example.org "
        "https://auth.example.org:8443"
    )
