"""
Tests for the IMS client-side postMessages ``state`` binding path.

``test_launch.py`` already covers the server-side fallback (state/nonce held
in the cache, no ``lti_storage_target``). This file covers the other path:
a login request carrying ``lti_storage_target`` renders the
``lti/login_postmessage.html`` page (which stores the ``state`` via
``lti.put_data`` before navigating to the platform), and a launch ``state``
bound to a storage target renders ``lti/launch_postmessage.html`` (which
reads the state back via ``lti.get_data`` and, on a match, re-submits with
the ``lti_state_source=postmessage`` marker so the launch is processed).

Since the actual ``lti.put_data``/``lti.get_data`` postMessage round-trip
only happens in a real browser, these tests exercise the two Django-rendered
pages and the view logic around them (storage-target persistence, which page
gets rendered, and how the second pass is recognised), not the client-side
JavaScript itself.
"""

import re
from unittest import mock
from urllib.parse import parse_qs, urlparse

from django.core.cache import cache
from django.urls import reverse

import pytest
import responses

from core import embedding
from core.factories import DocumentFactory, UserFactory
from core.tests.utils.jwt_helper import build_jwks, generate_key_pair

from lti.factories import LtiLinkFactory
from lti.services.launch import (
    CLAIM_LAUNCH_PRESENTATION,
    NONCE_CACHE_PREFIX,
    NONCE_CACHE_TTL,
    STATE_CACHE_PREFIX,
    STORAGE_TARGET_CACHE_PREFIX,
    get_storage_target,
    store_storage_target,
)
from lti.tests import fixtures
from lti.utils import url_origin
from lti.views import _POSTMESSAGE_STATE_FIELD, POSTMESSAGE_STATE_SOURCE

pytestmark = pytest.mark.django_db

LMS_ORIGIN = "https://lms.example.com"


@pytest.fixture(autouse=True)
def _clear_cache():
    """Keep nonce/state/storage-target cache isolated between tests."""
    cache.clear()
    yield
    cache.clear()


def _mock_platform_jwks(platform, public_key=fixtures.PUBLIC_KEY):
    jwks = responses.RequestsMock(assert_all_requests_are_fired=False)
    jwks.add(responses.GET, platform.jwks_url, json=build_jwks(public_key))
    return jwks


class TestLoginInitiationPostMessage:
    """The login when the request carries ``lti_storage_target``."""

    @pytest.mark.parametrize("method", ["get", "post"])
    def test_renders_postmessage_page_instead_of_redirecting(
        self, client, make_platform, method
    ):
        """A storage-target login renders the IMS put_data page, not a 302."""
        platform = make_platform()
        response = getattr(client, method)(
            reverse("lti:login"),
            {
                "iss": platform.issuer,
                "client_id": platform.client_id,
                "login_hint": "hint",
                "lti_storage_target": "post_message_forwarding",
            },
        )

        assert response.status_code == 200
        self._assert_renders_login_postmessage_template(response)
        content = response.content.decode()
        assert "lti.put_data" in content
        assert "post_message_forwarding" in content
        # Replies of the platform are matched to the request by this id.
        assert re.search(r'id="lti-login-message-id"[^>]*>"[\w-]+"<', content)
        assert platform.auth_login_url in content
        # IMS client-side postMessages format: key/value posted to the frame
        # named by ``lti_storage_target``, never ``data`` posted to the parent.
        assert "key: storageKey" in content
        assert "value: state" in content
        assert "window.parent.frames[target]" in content
        assert "data: state" not in content
        # The login continues in the frame that started it: navigating the top
        # window would replace the whole LMS page.
        assert "window.top" not in content
        assert "window.location.href = authUrl" in content

    def test_inline_script_is_allowed_only_through_a_nonce(self, client, make_platform):
        """
        The default CSP is ``script-src 'none'``: the page's one inline script
        carries a nonce, which the policy allows, so it actually runs.
        """
        platform = make_platform()
        response = client.post(
            reverse("lti:login"),
            {
                "iss": platform.issuer,
                "client_id": platform.client_id,
                "login_hint": "hint",
                "lti_storage_target": "post_message_forwarding",
            },
        )

        policy = response["Content-Security-Policy"]
        nonce = re.search(r"script-src 'nonce-([^']+)'", policy).group(1)
        assert f'<script nonce="{nonce}">' in response.content.decode()
        # Nothing else is relaxed: no unsafe-inline, connections stay closed.
        assert "unsafe-inline" not in policy
        assert "connect-src 'none'" in policy

    @staticmethod
    def _assert_renders_login_postmessage_template(response):
        template_names = [t.name for t in response.templates]
        assert "lti/login_postmessage.html" in template_names

    def test_stores_storage_target_keyed_by_state_not_state_cache(
        self, client, make_platform
    ):
        """
        The state is bound to the storage target, not the fallback cache.

        The postMessage path never touches ``STATE_CACHE_PREFIX`` (that would
        make the fallback and postMessage paths ambiguous at launch); it only
        records which ``lti_storage_target`` the state is paired with.
        """
        platform = make_platform()
        response = client.post(
            reverse("lti:login"),
            {
                "iss": platform.issuer,
                "client_id": platform.client_id,
                "login_hint": "hint",
                "lti_storage_target": "post_message_forwarding",
            },
        )

        state = response.context["state"]
        assert cache.get(f"{STORAGE_TARGET_CACHE_PREFIX}{state}") == {
            "target": "post_message_forwarding",
            "origin": url_origin(platform.auth_login_url),
        }
        assert cache.get(f"{STATE_CACHE_PREFIX}{state}") is None

    def test_messages_only_go_to_the_platform_origin(self, client, make_platform):
        """
        The state is posted to, and only accepted from, the origin of the
        platform's authorization endpoint, never to any origin (``"*"``).
        """
        platform = make_platform(
            auth_login_url="https://lms.example.com:8443/mod/lti/auth.php"
        )

        response = client.post(
            reverse("lti:login"),
            {
                "iss": platform.issuer,
                "client_id": platform.client_id,
                "login_hint": "hint",
                "lti_storage_target": "post_message_forwarding",
            },
        )

        content = response.content.decode()
        assert response.context["platform_origin"] == "https://lms.example.com:8443"
        assert '"https://lms.example.com:8443"' in content
        assert "event.origin === platformOrigin" in content
        assert '"*"' not in content

    def test_platform_without_an_http_origin_uses_the_server_state(
        self, client, make_platform
    ):
        """
        Without an origin to address the messages to, the login does not
        use the client-side storage and keeps the state on the server.
        """
        platform = make_platform()

        with mock.patch("lti.views.url_origin", return_value=None):
            response = client.post(
                reverse("lti:login"),
                {
                    "iss": platform.issuer,
                    "client_id": platform.client_id,
                    "login_hint": "hint",
                    "lti_storage_target": "post_message_forwarding",
                },
            )

        assert response.status_code == 302
        state = parse_qs(urlparse(response.url).query)["state"][0]
        assert cache.get(f"{STATE_CACHE_PREFIX}{state}") is not None
        assert get_storage_target(state) is None

    def test_no_state_cookie_is_set(self, client, make_platform):
        """The state cookie is not set on either path."""
        platform = make_platform()
        response = client.post(
            reverse("lti:login"),
            {
                "iss": platform.issuer,
                "client_id": platform.client_id,
                "login_hint": "hint",
                "lti_storage_target": "post_message_forwarding",
            },
        )

        assert not response.cookies.get("lti_state")

    def test_nonce_is_still_stored_server_side(self, client, make_platform):
        """The single-use nonce storage is unaffected by the storage-target path."""
        platform = make_platform()
        response = client.post(
            reverse("lti:login"),
            {
                "iss": platform.issuer,
                "client_id": platform.client_id,
                "login_hint": "hint",
                "lti_storage_target": "post_message_forwarding",
            },
        )

        auth_url = response.context["auth_login_url"]
        nonce = auth_url.split("nonce=")[1].split("&")[0]
        assert cache.get(f"{NONCE_CACHE_PREFIX}{nonce}") == nonce

    def test_unknown_platform_still_returns_400(self, client):
        """An unresolvable platform is refused before the storage-target branch."""
        response = client.post(
            reverse("lti:login"),
            {
                "iss": "https://unknown.example.com",
                "client_id": "whatever",
                "login_hint": "hint",
                "lti_storage_target": "post_message_forwarding",
            },
        )

        assert response.status_code == 400


class TestLaunchPostMessageFirstPass:
    """The launch first pass: renders the ``lti.get_data`` page."""

    def test_renders_launch_postmessage_page(self, client, make_platform):
        """A state bound to a storage target renders the get_data page."""
        platform = make_platform(deployment_ids=["deployment-1"])
        store_storage_target("a-state", "post_message_forwarding", LMS_ORIGIN)
        cache.set(f"{NONCE_CACHE_PREFIX}n", "n", NONCE_CACHE_TTL)
        token = fixtures.build_id_token(
            issuer=platform.issuer,
            audience=platform.client_id,
            nonce="n",
            deployment_id="deployment-1",
        )

        response = client.post(
            reverse("lti:launch"), {"state": "a-state", "id_token": token}
        )

        assert response.status_code == 200
        template_names = [t.name for t in response.templates]
        assert "lti/launch_postmessage.html" in template_names
        content = response.content.decode()
        assert "lti.get_data" in content
        assert "key: storageKey" in content
        assert "msg.value" in content
        assert "window.parent.frames[target]" in content
        assert "msg.data" not in content
        assert "post_message_forwarding" in content
        assert f'"{LMS_ORIGIN}"' in content
        assert "event.origin === platformOrigin" in content
        assert '"*"' not in content

    def test_first_pass_does_not_log_the_user_in(self, client, make_platform):
        """The first pass only serves the page; no session is created yet."""
        platform = make_platform(deployment_ids=["deployment-1"])
        store_storage_target("a-state", "post_message_forwarding", LMS_ORIGIN)
        cache.set(f"{NONCE_CACHE_PREFIX}n", "n", NONCE_CACHE_TTL)
        token = fixtures.build_id_token(
            issuer=platform.issuer,
            audience=platform.client_id,
            nonce="n",
            deployment_id="deployment-1",
        )

        client.post(reverse("lti:launch"), {"state": "a-state", "id_token": token})

        assert "_auth_user_id" not in client.session

    def test_first_pass_does_not_require_a_verifiable_id_token_yet(
        self, client, make_platform
    ):
        """
        The first pass just echoes the id_token into the page; it is not
        verified until the second pass re-submits it with the marker. Any
        state bound to a known storage target renders the page regardless of
        whether the id_token is well-formed.
        """
        make_platform(deployment_ids=["deployment-1"])
        store_storage_target("a-state", "post_message_forwarding", LMS_ORIGIN)

        response = client.post(
            reverse("lti:launch"),
            {"state": "a-state", "id_token": "not-a-jwt-at-all"},
        )

        assert response.status_code == 200
        template_names = [t.name for t in response.templates]
        assert "lti/launch_postmessage.html" in template_names

    def test_unknown_state_with_no_storage_target_is_refused(self, client):
        """
        A state bound to nothing (no fallback entry, no storage target) is
        a state mismatch, same as the fallback path.
        """
        response = client.post(
            reverse("lti:launch"),
            {"state": "never-issued", "id_token": "whatever"},
        )

        assert response.status_code == 303
        assert response.url == "/apps/lti/error/?reason=expired"

    def test_expired_storage_target_is_treated_as_unknown_state(self, client):
        """
        Once the storage-target cache entry expires/is evicted, the state
        is indistinguishable from one that was never issued.
        """
        cache.delete(f"{STORAGE_TARGET_CACHE_PREFIX}expired-state")
        assert get_storage_target("expired-state") is None

        response = client.post(
            reverse("lti:launch"),
            {"state": "expired-state", "id_token": "whatever"},
        )

        assert response.status_code == 303
        assert response.url == "/apps/lti/error/?reason=expired"


class TestLaunchPostMessageSecondPass:
    """The launch second pass: the ``lti_state_source=postmessage`` marker."""

    def _happy_second_pass(
        self, client, make_platform, state="a-state", register_state=True, **overrides
    ):
        platform = make_platform(deployment_ids=["deployment-1"])
        jwks = _mock_platform_jwks(platform)
        document = DocumentFactory()
        user = UserFactory()
        nonce = "a-valid-nonce"
        cache.set(f"{NONCE_CACHE_PREFIX}{nonce}", nonce, NONCE_CACHE_TTL)
        if register_state and state:
            store_storage_target(state, "_parent", LMS_ORIGIN)
        LtiLinkFactory(
            platform_key=platform.key,
            deployment_id="deployment-1",
            resource_link_id=overrides.get("resource_link_id", "resource-link-1"),
            document=document,
        )
        token = fixtures.build_id_token(
            issuer=platform.issuer,
            audience=platform.client_id,
            nonce=nonce,
            deployment_id="deployment-1",
            **overrides,
        )
        patch = mock.patch("lti.services.identity.resolve_user", return_value=user)
        with jwks, patch as resolve_user:
            response = client.post(
                reverse("lti:launch"),
                {
                    "state": state,
                    "id_token": token,
                    _POSTMESSAGE_STATE_FIELD: POSTMESSAGE_STATE_SOURCE,
                },
            )
        return response, platform, document, user, resolve_user

    def test_marker_processes_the_launch_directly(self, client, make_platform):
        """
        The second pass logs the user in and redirects, same as the
        server-side fallback happy path.
        """
        response, platform, document, user, resolve_user = self._happy_second_pass(
            client, make_platform
        )

        assert response.status_code == 302
        parsed = urlparse(response.url)
        assert parsed.path == "/embedded/enter/"
        assert parse_qs(parsed.fragment)["next"] == [f"/docs/{document.pk}/"]
        assert parse_qs(parsed.fragment).get("code")
        resolve_user.assert_called_once()
        assert client.session["_auth_user_id"] == str(user.id)
        assert client.session["lti_context"]["platform_key"] == platform.key

    def test_marker_second_pass_stores_the_mapped_launch_language(
        self, client, make_platform
    ):
        """The postMessage second pass threads the mapped locale too."""
        response, *_ = self._happy_second_pass(
            client,
            make_platform,
            **{CLAIM_LAUNCH_PRESENTATION: {"locale": "de"}},
        )

        assert response.status_code == 302
        embedded = client.session[embedding.EMBEDDED_SESSION_KEY]
        assert embedded["language"] == "de-de"

    def test_marker_requires_a_state_issued_for_the_postmessage_path(
        self, client, make_platform
    ):
        """
        A second pass forged directly against the endpoint, with the marker
        but an unbound or missing ``state``, is refused: the server only
        accepts a ``state`` it issued at login for the postMessage path.
        """
        response, *_ = self._happy_second_pass(
            client, make_platform, state="totally-unbound-state", register_state=False
        )
        assert response.status_code == 303
        assert response.url == "/apps/lti/error/?reason=expired"

        cache.clear()
        response_without_state, *_ = self._happy_second_pass(
            client, make_platform, state="", register_state=False
        )
        assert response_without_state.status_code == 303
        assert response_without_state.url == "/apps/lti/error/?reason=expired"

    def test_marker_state_is_single_use(self, client, make_platform):
        """
        The postMessage state is consumed by the second pass: replaying the
        same state is refused.
        """
        response, *_ = self._happy_second_pass(client, make_platform)
        assert response.status_code == 302
        assert get_storage_target("a-state") is None

    def test_marker_still_enforces_id_token_verification(self, client, make_platform):
        """
        With an issued state, the id_token checks still apply on the
        second pass: a bad signature is refused.
        """
        other_private, other_public = generate_key_pair()
        platform = make_platform(deployment_ids=["deployment-1"])
        cache.set(f"{NONCE_CACHE_PREFIX}n", "n", NONCE_CACHE_TTL)
        token = fixtures.build_id_token(
            issuer=platform.issuer,
            audience=platform.client_id,
            nonce="n",
            deployment_id="deployment-1",
            private_key=other_private,
            public_key=other_public,
        )
        store_storage_target("issued-state", "_parent", LMS_ORIGIN)
        with _mock_platform_jwks(platform):
            response = client.post(
                reverse("lti:launch"),
                {
                    "state": "issued-state",
                    "id_token": token,
                    _POSTMESSAGE_STATE_FIELD: POSTMESSAGE_STATE_SOURCE,
                },
            )

        assert response.status_code == 303
        assert response.url == "/apps/lti/error/?reason=invalid"

    def test_marker_still_enforces_single_use_nonce(self, client, make_platform):
        """Replaying the same nonce through the marker path is still refused."""
        platform = make_platform(deployment_ids=["deployment-1"])
        document = DocumentFactory()
        user = UserFactory()
        nonce = "reusable-nonce"
        cache.set(f"{NONCE_CACHE_PREFIX}{nonce}", nonce, NONCE_CACHE_TTL)
        LtiLinkFactory(
            platform_key=platform.key,
            deployment_id="deployment-1",
            resource_link_id="resource-link-1",
            document=document,
        )
        token = fixtures.build_id_token(
            issuer=platform.issuer,
            audience=platform.client_id,
            nonce=nonce,
            deployment_id="deployment-1",
        )
        store_storage_target("s1", "_parent", LMS_ORIGIN)
        store_storage_target("s2", "_parent", LMS_ORIGIN)
        patch = mock.patch("lti.services.identity.resolve_user", return_value=user)
        with _mock_platform_jwks(platform), patch:
            first = client.post(
                reverse("lti:launch"),
                {
                    "state": "s1",
                    "id_token": token,
                    _POSTMESSAGE_STATE_FIELD: POSTMESSAGE_STATE_SOURCE,
                },
            )
            second = client.post(
                reverse("lti:launch"),
                {
                    "state": "s2",
                    "id_token": token,
                    _POSTMESSAGE_STATE_FIELD: POSTMESSAGE_STATE_SOURCE,
                },
            )

        assert first.status_code == 302
        assert second.status_code == 303
        assert second.url == "/apps/lti/error/?reason=expired"

    def test_wrong_marker_value_is_not_treated_as_second_pass(
        self, client, make_platform
    ):
        """
        A near-miss marker value falls through to the normal state checks
        (and is refused, since no matching state/storage-target exists).
        """
        platform = make_platform(deployment_ids=["deployment-1"])
        cache.set(f"{NONCE_CACHE_PREFIX}n", "n", NONCE_CACHE_TTL)
        token = fixtures.build_id_token(
            issuer=platform.issuer,
            audience=platform.client_id,
            nonce="n",
            deployment_id="deployment-1",
        )

        response = client.post(
            reverse("lti:launch"),
            {
                "state": "unbound",
                "id_token": token,
                _POSTMESSAGE_STATE_FIELD: "not-the-right-marker",
            },
        )

        assert response.status_code == 303
        assert response.url == "/apps/lti/error/?reason=expired"


class TestFullPostMessageRoundTrip:
    """An end-to-end-ish test wiring the login response into the launch."""

    def test_login_then_launch_first_pass_then_marker_second_pass(
        self, client, make_platform
    ):
        """
        Simulates the three HTTP legs a real browser would drive: login
        (storage-target path) -> launch first pass (renders get_data page,
        using the state the login response produced) -> launch second pass
        (the marker, as the get_data page would re-submit after a successful
        client-side match).
        """
        platform = make_platform(deployment_ids=["deployment-1"])
        document = DocumentFactory()
        user = UserFactory()

        login_response = client.post(
            reverse("lti:login"),
            {
                "iss": platform.issuer,
                "client_id": platform.client_id,
                "login_hint": "hint",
                "lti_storage_target": "post_message_forwarding",
            },
        )
        state = login_response.context["state"]
        auth_url = login_response.context["auth_login_url"]
        nonce = auth_url.split("nonce=")[1].split("&")[0]

        LtiLinkFactory(
            platform_key=platform.key,
            deployment_id="deployment-1",
            resource_link_id="resource-link-1",
            document=document,
        )
        token = fixtures.build_id_token(
            issuer=platform.issuer,
            audience=platform.client_id,
            nonce=nonce,
            deployment_id="deployment-1",
        )

        first_pass = client.post(
            reverse("lti:launch"), {"state": state, "id_token": token}
        )
        assert first_pass.status_code == 200
        assert "lti/launch_postmessage.html" in [t.name for t in first_pass.templates]

        patch = mock.patch("lti.services.identity.resolve_user", return_value=user)
        with _mock_platform_jwks(platform), patch:
            second_pass = client.post(
                reverse("lti:launch"),
                {
                    "state": state,
                    "id_token": token,
                    _POSTMESSAGE_STATE_FIELD: POSTMESSAGE_STATE_SOURCE,
                },
            )

        assert second_pass.status_code == 302
        parsed = urlparse(second_pass.url)
        assert parsed.path == "/embedded/enter/"
        assert parse_qs(parsed.fragment)["next"] == [f"/docs/{document.pk}/"]
        assert parse_qs(parsed.fragment).get("code")
        assert client.session["_auth_user_id"] == str(user.id)
