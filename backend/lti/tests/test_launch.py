"""
Tests for LTI 1.3 login initiation + launch handshake.

Covers both views:

- ``login/`` (GET/POST): validates the platform, stores a single-use
  nonce and a ``state``, then redirects to the platform login URL (or renders
  the IMS postMessage page when ``lti_storage_target`` is sent);
  refuses an unknown/inactive platform with a generic 400.
- ``launch/`` (POST): ``state`` binding (server-side fallback / IMS
  postMessage), id_token verification (signature, aud, exp, single-use
  nonce, unknown kid, inactive/missing platform), ``LtiLink`` activity
  resolution: completed row, pending-row activation, the
  activation screen, deleted document), user login + session context on the
  happy path, and the failure paths.
"""

# pylint: disable=too-many-lines

from datetime import datetime, timedelta
from unittest import mock
from urllib.parse import parse_qs, urlparse, urlsplit

from django.contrib.auth import get_user_model
from django.core.cache import cache
from django.test import Client, RequestFactory
from django.urls import reverse
from django.utils import timezone

import pytest
import responses

from core import embedding
from core.factories import DocumentFactory, UserFactory
from core.tests.utils.jwt_helper import build_jwks, generate_key_pair

from lti.enums import LaunchReason
from lti.factories import LtiLinkFactory
from lti.models import LtiLink
from lti.services import activity as activity_service
from lti.services.launch import (
    CLAIM_LAUNCH_PRESENTATION,
    NONCE_CACHE_PREFIX,
    NONCE_CACHE_TTL,
    STATE_CACHE_PREFIX,
    STATE_CACHE_TTL,
)
from lti.tests import fixtures
from lti.views import LaunchView

INSTRUCTOR_ROLE = "http://purl.imsglobal.org/vocab/lis/v2/membership#Instructor"
LEARNER_ROLE = fixtures.LEARNER_ROLE

_TARGET_CLAIM = "https://purl.imsglobal.org/spec/lti/claim/target_link_uri"

pytestmark = pytest.mark.django_db

User = get_user_model()


@pytest.fixture(autouse=True)
def _clear_cache():
    """Keep nonce/state cache isolated between tests (single-use semantics)."""
    cache.clear()
    yield
    cache.clear()


def _prime_launch(*, nonce, state):
    """
    Prepare a valid launch: stored nonce + server-side state.

    Simulates the login-initiation side of the server-side fallback path
    without driving the redirect round-trip, so each launch test controls the
    exact nonce/state values. The state is placed in the server-side
    is placed in the server-side cache (as the login view now does).
    """
    cache.set(f"{NONCE_CACHE_PREFIX}{nonce}", nonce, NONCE_CACHE_TTL)
    cache.set(f"{STATE_CACHE_PREFIX}{state}", state, STATE_CACHE_TTL)


def _mock_platform_jwks(platform, public_key=fixtures.PUBLIC_KEY):
    """Serve the platform's JWKS endpoint for its unique ``jwks_url``."""
    jwks = responses.RequestsMock(assert_all_requests_are_fired=False)
    jwks.add(responses.GET, platform.jwks_url, json=build_jwks(public_key))
    return jwks


def _login(client, issuer, client_id, login_hint="hint"):
    """Call the login initiation endpoint for token/state extraction tests."""
    return client.post(
        reverse("lti:login"),
        {"iss": issuer, "client_id": client_id, "login_hint": login_hint},
    )


class TestLoginInitiation:
    """The login endpoint."""

    def test_redirects_to_platform_with_oidc_params(self, client, make_platform):
        """
        A valid platform (server-side fallback) yields a 302 with OIDC
        params and persists the state server-side (no state cookie).
        """
        platform = make_platform()
        response = _login(client, platform.issuer, platform.client_id)

        assert response.status_code == 302
        location = response.url
        assert location.startswith(platform.auth_login_url + "?")
        assert "response_type=id_token" in location
        # LTI 1.3 requires it, and Moodle refuses a request without it.
        assert "response_mode=form_post" in location
        assert f"client_id={platform.client_id}" in location
        assert "scope=openid" in location
        # The platform must answer without prompting the user, in the frame.
        assert "prompt=none" in location
        assert "login_hint=hint" in location
        assert "state=" in location
        assert "nonce=" in location

        # No state cookie: the state is persisted
        # server-side (single-use, 5-minute TTL) so the launch can look it up
        # from the echoed value.
        assert not response.cookies.get("lti_state")
        state = parse_qs(urlparse(location).query)["state"][0]
        assert cache.get(f"{STATE_CACHE_PREFIX}{state}") == state

    def test_platform_can_post_the_initiation_cross_site(self, make_platform):
        """
        Moodle starts the login with a form posted from its own site: no
        CSRF token can come with it. Nothing is logged in by this step (the
        launch binds the state and nonce it issues), so it is accepted.
        """
        platform = make_platform()
        client = Client(enforce_csrf_checks=True)

        response = client.post(
            reverse("lti:login"),
            {
                "iss": platform.issuer,
                "client_id": platform.client_id,
                "login_hint": "hint",
                "target_link_uri": "https://docs.example.com/api/v1.0/lti/launch/",
            },
        )

        assert response.status_code == 302
        query = parse_qs(urlparse(response.url).query)
        assert query["response_mode"] == ["form_post"]
        assert query["login_hint"] == ["hint"]
        assert "_auth_user_id" not in client.session

    def test_stores_single_use_nonce(self, client, make_platform):
        """The login view persists the nonce it redirects with."""
        platform = make_platform()
        response = _login(client, platform.issuer, platform.client_id)

        nonce = None
        query = parse_qs(urlparse(response.url).query)
        nonce = query.get("nonce", [None])[0]
        assert nonce
        assert cache.get(f"{NONCE_CACHE_PREFIX}{nonce}") == nonce

    def test_unknown_platform_returns_400(self, client, make_platform):
        """An issuer that resolves to no active platform is refused."""
        platform = make_platform()
        response = _login(client, "https://unknown.example.com", platform.client_id)

        assert response.status_code == 400

    def test_unconfigured_platform_returns_400(self, client):
        """
        A platform not (or no longer) configured in the provider is not a
        valid login target: removing a platform from the configuration is
        how it is disabled, and it fails closed like an unknown issuer.
        """
        response = _login(
            client, "https://never-configured.example.com", "some-client-id"
        )

        assert response.status_code == 400

    @pytest.mark.parametrize("method", ["get", "post"])
    def test_lti_message_hint_is_forwarded(self, client, make_platform, method):
        """The hints of the platform are echoed in the redirect params."""
        platform = make_platform()
        response = getattr(client, method)(
            reverse("lti:login"),
            {
                "iss": platform.issuer,
                "client_id": platform.client_id,
                "login_hint": "hint",
                "lti_message_hint": "deep-linking",
            },
        )

        assert "login_hint=hint" in response.url
        assert "lti_message_hint=deep-linking" in response.url

    @pytest.mark.parametrize("method", ["get", "post"])
    def test_caller_supplied_redirect_uri_is_ignored(
        self, client, method, make_platform
    ):
        """
        The OIDC redirect_uri is always Docs' own launch URL.

        A caller-supplied redirect_uri could make the platform post the
        signed id_token (name, email, roles) to an attacker's endpoint.
        """
        platform = make_platform()
        response = getattr(client, method)(
            reverse("lti:login"),
            {
                "iss": platform.issuer,
                "client_id": platform.client_id,
                "login_hint": "hint",
                "redirect_uri": "https://evil.example.com/callback",
            },
        )

        query = parse_qs(urlparse(response.url).query)
        assert query["redirect_uri"][0] == request_build_launch_url(response)


def request_build_launch_url(response):
    """Return the default (reverse('lti:launch')) absolute URL for assertions."""
    return response.wsgi_request.build_absolute_uri(reverse("lti:launch"))


def _launch_request(client, token, state="state"):
    """POST an id_token to the launch endpoint with the given state."""
    return client.post(reverse("lti:launch"), {"state": state, "id_token": token})


_GERMAN_LOCALE = {CLAIM_LAUNCH_PRESENTATION: {"locale": "de"}}


class TestLaunchHandshake:
    """The launch endpoint."""

    def _happy_launch(self, client, make_platform, **overrides):
        """
        Run a fully-valid launch; return (response, platform, document, user, patch).

               Creates a real ``Document`` and a completed ``LtiLink`` for it
        matching the id_token's default
               ``resource_link_id``/``deployment_id``, so the launch resolves the
               activity through the link. ``overrides`` are forwarded to
               ``build_id_token``.
        """
        platform = make_platform(deployment_ids=["deployment-1"])
        jwks = _mock_platform_jwks(platform)
        document = DocumentFactory()
        user = UserFactory()
        LtiLinkFactory(
            platform_key=platform.key,
            deployment_id="deployment-1",
            resource_link_id=overrides.get("resource_link_id", "resource-link-1"),
            document=document,
            mode="collaborative",
        )
        nonce = "a-valid-nonce"
        state = "a-valid-state"
        _prime_launch(nonce=nonce, state=state)
        token = fixtures.build_id_token(
            issuer=platform.issuer,
            audience=platform.client_id,
            nonce=nonce,
            deployment_id="deployment-1",
            **overrides,
        )
        patch = mock.patch("lti.services.identity.resolve_user", return_value=user)
        with jwks, patch as resolve_user:
            response = _launch_request(client, token, state=state)
        return response, platform, document, user, resolve_user

    def test_inactive_link_redirects_to_the_error_page(self, client, make_platform):
        """A deactivated activity redirects to the error page and opens no session."""
        platform = make_platform(deployment_ids=["deployment-1"])
        jwks = _mock_platform_jwks(platform)
        LtiLinkFactory(
            platform_key=platform.key,
            deployment_id="deployment-1",
            resource_link_id="resource-link-1",
            document=DocumentFactory(),
            is_active=False,
        )
        _prime_launch(nonce="a-valid-nonce", state="a-valid-state")
        token = fixtures.build_id_token(
            issuer=platform.issuer,
            audience=platform.client_id,
            nonce="a-valid-nonce",
            deployment_id="deployment-1",
        )
        patch = mock.patch(
            "lti.services.identity.resolve_user", return_value=UserFactory()
        )

        with jwks, patch:
            response = _launch_request(client, token, state="a-valid-state")

        assert response.status_code == 303
        assert response.url == "/apps/lti/error/?reason=invalid"
        assert "lti_context" not in client.session

    def test_activation_outcome_redirects_with_locked_down_csp(
        self, client, make_platform
    ):
        """
        The activation outcome is a locked-down 303 to the activate page.

        The launch view's framing decorator still applies its directives to
        the redirect (``form-action 'self'`` and the locked-down defaults);
        there is no form on this response, so the ``form-action`` no longer
        guards an activation POST.
        """
        platform = make_platform(deployment_ids=["deployment-1"])
        owner = UserFactory()
        # A title with spaces and an ampersand (arbitrary user-controlled text)
        # to check the fragment is %-encoded, not ``+``-encoded.
        document = DocumentFactory(
            title="My report 2026 & (draft)", users=[(owner, "owner")]
        )
        jwks = _mock_platform_jwks(platform)
        _prime_launch(nonce="a-valid-nonce", state="a-valid-state")
        token = fixtures.build_id_token(
            issuer=platform.issuer,
            audience=platform.client_id,
            nonce="a-valid-nonce",
            deployment_id="deployment-1",
            lti_role="http://purl.imsglobal.org/vocab/lis/v2/membership#Instructor",
            **{
                "https://purl.imsglobal.org/spec/lti/claim/target_link_uri": (
                    f"http://testserver/docs/{document.pk}/"
                )
            },
        )
        patch = mock.patch("lti.services.identity.resolve_user", return_value=owner)

        with jwks, patch:
            response = _launch_request(client, token, state="a-valid-state")

        assert response.status_code == 303
        parsed = urlparse(response.url)
        assert parsed.path == "/apps/lti/activate/"
        # Spaces and punctuation are %-escaped so the frontend's
        # ``decodeURIComponent`` round-trips them (``+`` would come back as
        # a literal plus).
        assert "My%20report%202026%20%26%20%28draft%29" in parsed.fragment
        fragment = parse_qs(parsed.fragment)
        assert fragment["token"]
        assert fragment["document_title"] == ["My report 2026 & (draft)"]
        assert fragment["mode"] == ["collaborative"]
        policy = response["Content-Security-Policy"]
        assert "form-action 'self'" in policy
        assert "default-src 'none'" in policy
        # No inline script on the redirect: scripts stay blocked (default-src).
        assert "unsafe-inline" not in policy
        assert "script-src *" not in policy

    def test_happy_path_logs_in_and_redirects(self, client, make_platform):
        """A valid launch logs the user in, stores the context, redirects."""
        response, platform, document, user, resolve_user = self._happy_launch(
            client, make_platform
        )

        assert response.status_code == 302
        # The launch redirect carries the single-use hand-off code so the
        # landing page can offer the new-tab fallback when the probe fails.
        parsed = urlparse(response.url)
        assert parsed.path == "/embedded/enter/"
        assert parse_qs(parsed.fragment)["next"] == [f"/docs/{document.pk}/"]
        handoff_code = parse_qs(parsed.fragment).get("code", [""])[0]
        assert handoff_code
        # The new tab gets the same LTI context as this session.
        handoff = embedding.exchange_handoff(handoff_code)
        assert handoff["session_data"]["lti_context"] == client.session["lti_context"]

        # User was "resolved" through the stub interface and logged in.
        resolve_user.assert_called_once()
        assert client.session["_auth_user_id"] == str(user.id)

        # The session context the middleware consumes is stored
        # (shape: no mode -- it is read off the link).
        session_context = client.session["lti_context"]
        assert session_context["platform_key"] == platform.key
        assert session_context["document_id"] == str(document.pk)
        assert session_context["link_id"]
        assert session_context["lti_role"] == fixtures.LEARNER_ROLE
        assert session_context["expires_at"]

    def test_session_context_expiry_is_12h_from_now(self, client, make_platform):
        """
        The stored expires_at is a fresh 12-hour window, not the id_token exp.

        The LTI session outlives the short-lived id_token.
        """
        before = timezone.now()
        self._happy_launch(client, make_platform)
        after = timezone.now()

        expires = client.session["lti_context"]["expires_at"]
        as_datetime = datetime.fromisoformat(expires)
        assert (
            before + timedelta(hours=12) <= as_datetime <= after + timedelta(hours=12)
        )

    def test_state_mismatch_redirects_to_the_error_page(self, client, make_platform):
        """
        A posted state that was never issued (nor postMessage-bound) is
        refused as a state mismatch (login CSRF) and sent to the error page.
        """
        platform = make_platform(deployment_ids=["deployment-1"])
        _prime_launch(nonce="n", state="issued-state")
        with _mock_platform_jwks(platform):
            response = _launch_request(client, "not-a-token", state="other-state")

        assert response.status_code == 303
        assert response.url == "/apps/lti/error/?reason=expired"

    def test_bad_signature_redirects_to_the_error_page(self, client, make_platform):
        """A token signed by a key not in the platform JWKS is refused."""
        other_private, other_public = generate_key_pair()
        platform = make_platform(deployment_ids=["deployment-1"])
        _prime_launch(nonce="n", state="state")
        token = fixtures.build_id_token(
            issuer=platform.issuer,
            audience=platform.client_id,
            nonce="n",
            deployment_id="deployment-1",
            private_key=other_private,
            public_key=other_public,
        )
        with _mock_platform_jwks(platform):
            response = _launch_request(client, token)

        assert response.status_code == 303
        assert response.url == "/apps/lti/error/?reason=invalid"

    def test_wrong_aud_redirects_to_the_error_page(self, client, make_platform):
        """A token issued for another client_id (aud) cannot be matched."""
        platform = make_platform(deployment_ids=["deployment-1"])
        _prime_launch(nonce="n", state="state")
        token = fixtures.build_id_token(
            issuer=platform.issuer,
            audience="some-other-client",
            nonce="n",
            deployment_id="deployment-1",
        )
        with _mock_platform_jwks(platform):
            response = _launch_request(client, token)

        assert response.status_code == 303
        assert response.url == "/apps/lti/error/?reason=platform"

    @pytest.mark.parametrize(
        "exp_seconds, refused",
        [(-100, True), (-3, False)],
        ids=["expired", "within-leeway"],
    )
    def test_expired_token_redirects_to_the_error_page(
        self, client, make_platform, exp_seconds, refused
    ):
        """
        An id_token whose exp is in the past is refused, unless the clock
        of the platform is only a few seconds ahead of ours.
        """
        platform = make_platform(deployment_ids=["deployment-1"])
        _prime_launch(nonce="n", state="state")
        token = fixtures.build_id_token(
            issuer=platform.issuer,
            audience=platform.client_id,
            nonce="n",
            deployment_id="deployment-1",
            exp_seconds=exp_seconds,
        )
        with _mock_platform_jwks(platform):
            response = _launch_request(client, token)

        assert response.status_code == 303
        assert ("reason=invalid" in response.url) is refused

    @pytest.mark.parametrize("claim", ["exp", "iat", "sub"])
    def test_token_without_a_required_claim_returns_400(
        self, client, make_platform, claim
    ):
        """
        A signed id_token lacking a claim LTI 1.3 requires is refused: a
        token without ``exp`` would otherwise never expire.
        """
        platform = make_platform(deployment_ids=["deployment-1"])
        _prime_launch(nonce="n", state="state")
        token = fixtures.build_id_token(
            issuer=platform.issuer,
            audience=platform.client_id,
            nonce="n",
            deployment_id="deployment-1",
            drop_claims=[claim],
        )
        with _mock_platform_jwks(platform):
            response = _launch_request(client, token)

        assert response.status_code == 303
        assert response.url == "/apps/lti/error/?reason=invalid"
        assert "_auth_user_id" not in client.session

    def test_nonce_replay_is_rejected(self, client, make_platform):
        """Consuming the same nonce twice refuses the second launch."""
        platform = make_platform(deployment_ids=["deployment-1"])
        jwks = _mock_platform_jwks(platform)
        document = DocumentFactory()
        user = UserFactory()
        nonce = "single-use-nonce"
        LtiLinkFactory(
            platform_key=platform.key,
            deployment_id="deployment-1",
            resource_link_id="resource-link-1",
            document=document,
        )
        _prime_launch(nonce=nonce, state="state-1")
        token = fixtures.build_id_token(
            issuer=platform.issuer,
            audience=platform.client_id,
            nonce=nonce,
            deployment_id="deployment-1",
        )
        patch = mock.patch("lti.services.identity.resolve_user", return_value=user)
        with jwks, patch:
            first = _launch_request(client, token, state="state-1")
            # Prime a *fresh* state so the second launch passes the (single-use)
            # state binding and reaches the nonce check, which must refuse the
            # replayed nonce.
            cache.set(f"{STATE_CACHE_PREFIX}state-2", "state-2", STATE_CACHE_TTL)
            second = _launch_request(client, token, state="state-2")

        assert first.status_code == 302
        assert second.status_code == 303
        assert second.url == "/apps/lti/error/?reason=expired"

    def test_unknown_kid_refetches_then_fails(self, client, make_platform):
        """A token naming a key nobody published triggers a refetch then fails."""
        other_private, other_public = generate_key_pair()
        platform = make_platform(deployment_ids=["deployment-1"])
        _prime_launch(nonce="n", state="state")
        token = fixtures.build_id_token(
            issuer=platform.issuer,
            audience=platform.client_id,
            nonce="n",
            deployment_id="deployment-1",
            private_key=other_private,
            public_key=other_public,
        )
        jwks = _mock_platform_jwks(platform)  # serves fixtures.PUBLIC_KEY
        with jwks:
            response = _launch_request(client, token)
            calls = len(jwks.calls)

        assert response.status_code == 303
        assert response.url == "/apps/lti/error/?reason=invalid"
        # The first fetch filled the cache; the second was the unknown-kid
        # refetch of the cooldown window, after which it failed.
        assert calls == 2

    def test_unconfigured_platform_redirects_to_the_error_page(self, client):
        """
        A platform not (or no longer) configured in the provider refuses
        the launch (see the login-initiation test above). The token is
        signed with Docs' own test key pair
        but the issuer/client_id simply resolve to no configured platform.
        """
        _prime_launch(nonce="n", state="state")
        token = fixtures.build_id_token(
            issuer="https://never-configured.example.com",
            audience="some-client-id",
            nonce="n",
            deployment_id="deployment-1",
        )
        response = _launch_request(client, token)

        assert response.status_code == 303
        assert response.url == "/apps/lti/error/?reason=platform"

    def test_completed_link_to_deleted_document_redirects_to_the_error_page(
        self, client, make_platform
    ):
        """
        A completed link naming a soft-deleted document refuses the launch.

        The equivalent fail-closed case of a signed reference
        pointing at a gone document is a completed ``LtiLink`` whose document
        has since been deleted.
        """
        platform = make_platform(deployment_ids=["deployment-1"])
        document = DocumentFactory()
        document.soft_delete()
        LtiLinkFactory(
            platform_key=platform.key,
            deployment_id="deployment-1",
            resource_link_id="resource-link-1",
            document=document,
        )
        _prime_launch(nonce="n", state="state")
        token = fixtures.build_id_token(
            issuer=platform.issuer,
            audience=platform.client_id,
            nonce="n",
            deployment_id="deployment-1",
        )
        with _mock_platform_jwks(platform):
            response = _launch_request(client, token)

        assert response.status_code == 303
        assert response.url == "/apps/lti/error/?reason=invalid"

    def test_launch_with_no_link_and_no_target_is_not_configured(
        self, client, make_platform
    ):
        """
        A launch with no completed/pending link and no usable target has
        no document to open: it redirects to the "not configured" error
        page, not a generic failure -- it is a known, frameable outcome, not
        a protocol failure.
        """
        platform = make_platform(deployment_ids=["deployment-1"])
        _prime_launch(nonce="n", state="state")
        token = fixtures.build_id_token(
            issuer=platform.issuer,
            audience=platform.client_id,
            nonce="n",
            deployment_id="deployment-1",
        )
        with _mock_platform_jwks(platform):
            response = _launch_request(client, token)

        assert response.status_code == 303
        assert response.url == "/apps/lti/error/?reason=not-configured"


class TestPastedUrlLaunch:
    """A launch whose target is the Docs URL an instructor pasted in the LMS."""

    def _pasted_url_launch(  # pylint: disable=too-many-arguments
        self,
        client,
        make_platform,
        *,
        document,
        user,
        lti_role=INSTRUCTOR_ROLE,
        **extra_claims,
    ):
        """
        Full HTTP launch whose target_link_uri is a pasted Docs URL.

        Builds a signed id_token naming ``document`` on Docs' own origin
        (the test client's ``testserver`` host), primes the server-side
        nonce/state, and mocks ``identity.resolve_user`` to return ``user``.
        Returns the HTTP response; the caller asserts the outcome (activation
        page, waiting page, refused page...).
        """
        platform = make_platform(deployment_ids=["deployment-1"])
        jwks = _mock_platform_jwks(platform)
        nonce = "a-valid-nonce"
        state = "a-valid-state"
        _prime_launch(nonce=nonce, state=state)
        target = f"https://testserver/docs/{document.pk}/"
        token = fixtures.build_id_token(
            issuer=platform.issuer,
            audience=platform.client_id,
            nonce=nonce,
            deployment_id="deployment-1",
            lti_role=lti_role,
            **{_TARGET_CLAIM: target},
            **extra_claims,
        )
        patch = mock.patch("lti.services.identity.resolve_user", return_value=user)
        with jwks, patch:
            response = _launch_request(client, token, state=state)
        return response

    def test_owner_instructor_pasted_url_gets_activation_page(
        self, client, make_platform
    ):
        """
        A matched owner instructor launching a pasted Docs URL is sent to the
        activate plugin page with the token, title and mode in the fragment.
        """
        user = UserFactory()
        document = DocumentFactory(users=[(user, "owner")])

        response = self._pasted_url_launch(
            client, make_platform, document=document, user=user
        )

        assert response.status_code == 303
        parsed = urlparse(response.url)
        assert parsed.path == "/apps/lti/activate/"
        fragment = parse_qs(parsed.fragment)
        assert fragment["token"]
        assert fragment["document_title"] == [document.title]
        assert fragment["mode"] == ["collaborative"]
        # No session yet: login happens only after the activation POST.
        assert "lti_context" not in client.session

    def test_administrator_instructor_pasted_url_gets_activation_page(
        self, client, make_platform
    ):
        """An administrator (not only an owner) instructor may activate."""
        user = UserFactory()
        document = DocumentFactory(users=[(user, "administrator")])

        response = self._pasted_url_launch(
            client, make_platform, document=document, user=user
        )

        assert response.status_code == 303
        parsed = urlparse(response.url)
        assert parsed.path == "/apps/lti/activate/"
        fragment = parse_qs(parsed.fragment)
        assert fragment["document_title"] == [document.title]
        assert fragment["mode"] == ["collaborative"]

    def test_inherited_owner_instructor_pasted_url_gets_activation_page(
        self, client, make_platform
    ):
        """
        An owner role inherited from an ancestor document (via
        ``Document.get_role``) entitles the instructor to activate.
        """
        user = UserFactory()
        parent = DocumentFactory(users=[(user, "owner")])
        child = DocumentFactory(parent=parent)

        response = self._pasted_url_launch(
            client, make_platform, document=child, user=user
        )

        assert response.status_code == 303
        parsed = urlparse(response.url)
        assert parsed.path == "/apps/lti/activate/"
        assert parse_qs(parsed.fragment)["document_title"] == [child.title]

    def test_editor_instructor_pasted_url_gets_refused_page(
        self, client, make_platform
    ):
        """
        A matched instructor who only edits the target document may not
        activate: checked against owner/administrator only.
        """
        user = UserFactory()
        document = DocumentFactory(users=[(user, "editor")])

        response = self._pasted_url_launch(
            client, make_platform, document=document, user=user
        )

        assert response.status_code == 303
        assert response.url == "/apps/lti/error/?reason=activation-refused"

    def test_ghost_instructor_pasted_url_gets_refused_page(self, client, make_platform):
        """
        A ghost instructor (even owning the document) may not use the
        activation screen: it is restricted to matched users.
        """
        user = UserFactory(sub="lti:deterministic-ghost-sub")
        document = DocumentFactory(users=[(user, "owner")])

        response = self._pasted_url_launch(
            client, make_platform, document=document, user=user
        )

        assert response.status_code == 303
        assert response.url == "/apps/lti/error/?reason=activation-refused"

    def test_learner_pasted_url_gets_waiting_page(self, client, make_platform):
        """
        A learner launching a pasted Docs URL is sent to the waiting plugin
        page, never the activation screen.
        """
        user = UserFactory()
        document = DocumentFactory(users=[(user, "owner")])

        response = self._pasted_url_launch(
            client,
            make_platform,
            document=document,
            user=user,
            lti_role=LEARNER_ROLE,
        )

        assert response.status_code == 303
        assert response.url == "/apps/lti/waiting/"

    def test_the_waiting_page_gets_it(self, client, make_platform):
        """A learner waiting for the instructor reads the page in German."""
        user = UserFactory()
        document = DocumentFactory(users=[(user, "owner")])

        response = self._pasted_url_launch(
            client,
            make_platform,
            document=document,
            user=user,
            lti_role=LEARNER_ROLE,
            **_GERMAN_LOCALE,
        )

        assert response.url.startswith("/apps/lti/waiting/?lang=de")

    def test_the_activation_page_gets_it(self, client, make_platform):
        """The activation screen reads the language from its fragment."""
        user = UserFactory()
        document = DocumentFactory(users=[(user, "owner")])

        response = self._pasted_url_launch(
            client, make_platform, document=document, user=user, **_GERMAN_LOCALE
        )

        fragment = parse_qs(urlsplit(response.url).fragment)
        assert fragment["lang"][0].startswith("de")

    def test_a_refused_activation_gets_it(self, client, make_platform):
        """The error page of an activation the user may not make is in German."""
        user = UserFactory()
        document = DocumentFactory(users=[(user, "editor")])

        response = self._pasted_url_launch(
            client, make_platform, document=document, user=user, **_GERMAN_LOCALE
        )

        assert response.url.startswith(
            "/apps/lti/error/?reason=activation-refused&lang=de"
        )


class TestLaunchLocale:
    """The ``launch_presentation.locale`` of a resource-link launch."""

    def test_mapped_locale_sets_the_embedded_session_language(
        self, client, make_platform
    ):
        """
        A mapped ``launch_presentation.locale`` renders the embedded session
        in that Docs language, for any user, without touching the profile.
        """
        platform = make_platform(deployment_ids=["deployment-1"])
        document = DocumentFactory()
        user = UserFactory(language="fr-fr")
        LtiLinkFactory(
            platform_key=platform.key,
            deployment_id="deployment-1",
            resource_link_id="resource-link-1",
            document=document,
            mode="collaborative",
        )
        _prime_launch(nonce="a-valid-nonce", state="a-valid-state")
        token = fixtures.build_id_token(
            issuer=platform.issuer,
            audience=platform.client_id,
            nonce="a-valid-nonce",
            deployment_id="deployment-1",
            **{CLAIM_LAUNCH_PRESENTATION: {"locale": "de"}},
        )
        patch = mock.patch("lti.services.identity.resolve_user", return_value=user)

        with _mock_platform_jwks(platform), patch:
            response = _launch_request(client, token, state="a-valid-state")

        assert response.status_code == 302
        embedded = client.session[embedding.EMBEDDED_SESSION_KEY]
        assert embedded["language"] == "de-de"

        # The new-tab fallback reconstructs the same session: the hand-off
        # payload carries the embedded marker, language included.
        handoff_code = parse_qs(urlparse(response.url).fragment)["code"][0]
        payload = embedding.exchange_handoff(handoff_code)
        assert payload["session_data"][embedding.EMBEDDED_SESSION_KEY]["language"] == (
            "de-de"
        )

        # The launch never writes the user's own language setting.
        user.refresh_from_db()
        assert user.language == "fr-fr"

    def test_mapped_locale_sets_the_embedded_language_for_a_ghost_user(
        self, client, make_platform
    ):
        """A ghost user gets the same embedded language as a matched user."""
        platform = make_platform(deployment_ids=["deployment-1"], auto_match_user=True)
        document = DocumentFactory()
        LtiLinkFactory(
            platform_key=platform.key,
            deployment_id="deployment-1",
            resource_link_id="resource-link-1",
            document=document,
            mode="collaborative",
        )
        _prime_launch(nonce="a-valid-nonce", state="a-valid-state")
        token = fixtures.build_id_token(
            issuer=platform.issuer,
            audience=platform.client_id,
            nonce="a-valid-nonce",
            deployment_id="deployment-1",
            **{CLAIM_LAUNCH_PRESENTATION: {"locale": "de"}},
        )

        with _mock_platform_jwks(platform):
            response = _launch_request(client, token, state="a-valid-state")

        assert response.status_code == 302
        embedded = client.session[embedding.EMBEDDED_SESSION_KEY]
        assert embedded["language"] == "de-de"
        user = User.objects.get(pk=client.session["_auth_user_id"])
        assert user.sub.startswith("lti:")
        assert user.language is None

    def test_unmapped_or_absent_locale_stores_no_language_and_leaves_profile(
        self, client, make_platform
    ):
        """
        No locale, or one mapping to no Docs language, keeps the default
        embedded session and the profile language.
        """
        cases = (None, "zh-CN")
        for index, locale in enumerate(cases):
            platform = make_platform(deployment_ids=["deployment-1"])
            document = DocumentFactory()
            user = UserFactory(language="fr-fr")
            LtiLinkFactory(
                platform_key=platform.key,
                deployment_id="deployment-1",
                resource_link_id="resource-link-1",
                document=document,
                mode="collaborative",
            )
            nonce = f"nonce-{index}"
            state = f"state-{index}"
            _prime_launch(nonce=nonce, state=state)
            extra = (
                {CLAIM_LAUNCH_PRESENTATION: {"locale": locale}}
                if locale is not None
                else {}
            )
            token = fixtures.build_id_token(
                issuer=platform.issuer,
                audience=platform.client_id,
                nonce=nonce,
                deployment_id="deployment-1",
                **extra,
            )
            patch = mock.patch("lti.services.identity.resolve_user", return_value=user)

            with _mock_platform_jwks(platform), patch:
                response = _launch_request(client, token, state=state)

            assert response.status_code == 302
            embedded = client.session[embedding.EMBEDDED_SESSION_KEY]
            assert "language" not in embedded
            user.refresh_from_db()
            assert user.language == "fr-fr"


class TestLaunchClaimValidation:
    """
    Claim-level rejection cases for the launch endpoint.

    Split from :class:`TestLaunchHandshake` purely to keep each test class
    under the project's pylint ``max-public-methods`` limit; these all still
    exercise the same ``LaunchView``/``verify_id_token`` path.
    """

    def test_missing_id_token_redirects_to_the_error_page(self, client):
        """A launch posted without an id_token at all is refused."""
        response = client.post(reverse("lti:launch"), {"state": "state"})

        assert response.status_code == 303
        assert response.url == "/apps/lti/error/?reason=invalid"

    def test_missing_state_redirects_to_the_error_page(self, client, make_platform):
        """
        A state never issued (no server-side entry, not postMessage-bound)
        is refused as a state mismatch (login CSRF).
        """
        platform = make_platform(deployment_ids=["deployment-1"])
        token = fixtures.build_id_token(
            issuer=platform.issuer,
            audience=platform.client_id,
            nonce="n",
            deployment_id="deployment-1",
        )
        with _mock_platform_jwks(platform):
            response = _launch_request(client, token, state="state")

        assert response.status_code == 303
        assert response.url == "/apps/lti/error/?reason=expired"

    def test_unknown_deployment_redirects_to_the_error_page(
        self, client, make_platform
    ):
        """A deployment_id not in the platform's allow-list is refused."""
        platform = make_platform(deployment_ids=["deployment-1"])
        _prime_launch(nonce="n", state="state")
        token = fixtures.build_id_token(
            issuer=platform.issuer,
            audience=platform.client_id,
            nonce="n",
            deployment_id="some-other-deployment",
        )
        with _mock_platform_jwks(platform):
            response = _launch_request(client, token)

        assert response.status_code == 303
        assert response.url == "/apps/lti/error/?reason=invalid"

    def test_unsupported_message_type_redirects_to_the_error_page(
        self, client, make_platform
    ):
        """
        A message_type other than LtiResourceLinkRequest (and, since
        LtiDeepLinkingRequest) is refused.
        """
        platform = make_platform(deployment_ids=["deployment-1"])
        _prime_launch(nonce="n", state="state")
        token = fixtures.build_id_token(
            issuer=platform.issuer,
            audience=platform.client_id,
            nonce="n",
            deployment_id="deployment-1",
            message_type="LtiSubmitToolSettingsRequest",
        )
        with _mock_platform_jwks(platform):
            response = _launch_request(client, token)

        assert response.status_code == 303
        assert response.url == "/apps/lti/error/?reason=invalid"

    def test_wrong_version_redirects_to_the_error_page(self, client, make_platform):
        """A version other than 1.3.0 is refused."""
        platform = make_platform(deployment_ids=["deployment-1"])
        _prime_launch(nonce="n", state="state")
        token = fixtures.build_id_token(
            issuer=platform.issuer,
            audience=platform.client_id,
            nonce="n",
            deployment_id="deployment-1",
            version="1.1.0",
        )
        with _mock_platform_jwks(platform):
            response = _launch_request(client, token)

        assert response.status_code == 303
        assert response.url == "/apps/lti/error/?reason=invalid"

    def test_missing_nonce_claim_redirects_to_the_error_page(
        self, client, make_platform
    ):
        """A token carrying no nonce claim at all is refused (not a replay)."""
        platform = make_platform(deployment_ids=["deployment-1"])
        _prime_launch(nonce="n", state="state")
        token = fixtures.build_id_token(
            issuer=platform.issuer,
            audience=platform.client_id,
            nonce=None,
            deployment_id="deployment-1",
        )
        with _mock_platform_jwks(platform):
            response = _launch_request(client, token)

        assert response.status_code == 303
        assert response.url == "/apps/lti/error/?reason=expired"

    def test_missing_sub_claim_redirects_to_the_error_page(self, client, make_platform):
        """A resource-link launch without a sub claim is refused."""
        platform = make_platform(deployment_ids=["deployment-1"])
        _prime_launch(nonce="n", state="state")
        token = fixtures.build_id_token(
            issuer=platform.issuer,
            audience=platform.client_id,
            nonce="n",
            deployment_id="deployment-1",
            sub=None,
        )
        with _mock_platform_jwks(platform):
            response = _launch_request(client, token)

        assert response.status_code == 303
        assert response.url == "/apps/lti/error/?reason=invalid"

    def test_missing_resource_link_id_redirects_to_the_error_page(
        self, client, make_platform
    ):
        """A resource-link launch missing the resource_link.id claim is refused."""
        platform = make_platform(deployment_ids=["deployment-1"])
        _prime_launch(nonce="n", state="state")
        token = fixtures.build_id_token(
            issuer=platform.issuer,
            audience=platform.client_id,
            nonce="n",
            deployment_id="deployment-1",
            **{"https://purl.imsglobal.org/spec/lti/claim/resource_link": {"id": ""}},
        )
        with _mock_platform_jwks(platform):
            response = _launch_request(client, token)

        assert response.status_code == 303
        assert response.url == "/apps/lti/error/?reason=invalid"

    def test_missing_roles_claim_redirects_to_the_error_page(
        self, client, make_platform
    ):
        """A resource-link launch without a roles claim is refused."""
        platform = make_platform(deployment_ids=["deployment-1"])
        _prime_launch(nonce="n", state="state")
        token = fixtures.build_id_token(
            issuer=platform.issuer,
            audience=platform.client_id,
            nonce="n",
            deployment_id="deployment-1",
            **{"https://purl.imsglobal.org/spec/lti/claim/roles": []},
        )
        with _mock_platform_jwks(platform):
            response = _launch_request(client, token)

        assert response.status_code == 303
        assert response.url == "/apps/lti/error/?reason=invalid"

    def test_malformed_token_redirects_to_the_error_page(self, client):
        """A string that isn't even a well-formed JWT is refused, not a 500."""
        _prime_launch(nonce="n", state="state")

        response = _launch_request(client, "not-a-jwt-at-all", state="state")

        assert response.status_code == 303
        assert response.url == "/apps/lti/error/?reason=invalid"

    def test_unknown_issuer_redirects_to_the_error_page(self, client, make_platform):
        """An id_token whose iss matches no configured platform is refused."""
        platform = make_platform(deployment_ids=["deployment-1"])
        _prime_launch(nonce="n", state="state")
        token = fixtures.build_id_token(
            issuer="https://unregistered.example.com",
            audience=platform.client_id,
            nonce="n",
            deployment_id="deployment-1",
        )

        response = _launch_request(client, token, state="state")

        assert response.status_code == 303
        assert response.url == "/apps/lti/error/?reason=platform"


class TestLaunchAudience:
    """The audience rules of the ``id_token`` that are not about the signature."""

    def test_token_without_an_audience_is_refused(self, client, make_platform):
        """A token that names no audience cannot be matched to a platform."""
        platform = make_platform(deployment_ids=["deployment-1"])
        _prime_launch(nonce="n", state="state")
        token = fixtures.build_id_token(
            issuer=platform.issuer,
            audience=None,
            nonce="n",
            deployment_id="deployment-1",
        )
        with _mock_platform_jwks(platform):
            response = _launch_request(client, token)

        assert response.status_code == 303
        assert response.url == "/apps/lti/error/?reason=platform"

    def test_audience_list_with_the_tool_as_authorized_party_is_accepted(
        self, client, make_platform
    ):
        """The counterpart: several audiences are fine when ``azp`` is this tool."""
        platform = make_platform(deployment_ids=["deployment-1"])
        document = DocumentFactory()
        LtiLinkFactory(
            platform_key=platform.key,
            deployment_id="deployment-1",
            resource_link_id="resource-link-1",
            document=document,
        )
        _prime_launch(nonce="n", state="state")
        token = fixtures.build_id_token(
            issuer=platform.issuer,
            audience=[platform.client_id, "another-tool"],
            azp=platform.client_id,
            nonce="n",
            deployment_id="deployment-1",
        )
        patch = mock.patch(
            "lti.services.identity.resolve_user", return_value=UserFactory()
        )
        with _mock_platform_jwks(platform), patch:
            response = _launch_request(client, token)

        assert response.status_code == 302

    @pytest.mark.parametrize(
        ("azp", "reason"), [({}, "invalid"), ({"azp": "another-tool"}, "platform")]
    )
    def test_audience_list_requires_the_tool_as_authorized_party(
        self, client, make_platform, azp, reason
    ):
        """
        With several audiences, ``azp`` must be present and be this tool:
        another tool's token cannot be replayed here. A missing ``azp``
        fails the claim check; an ``azp`` naming another tool cannot even
        be matched to this platform.
        """
        platform = make_platform(deployment_ids=["deployment-1"])
        _prime_launch(nonce="n", state="state")
        token = fixtures.build_id_token(
            issuer=platform.issuer,
            audience=[platform.client_id, "another-tool"],
            nonce="n",
            deployment_id="deployment-1",
            **azp,
        )
        with _mock_platform_jwks(platform):
            response = _launch_request(client, token)

        assert response.status_code == 303
        assert response.url == f"/apps/lti/error/?reason={reason}"


def test_every_launch_refusal_maps_to_a_user_facing_kind_on_the_error_redirect():
    """
    Each refusal redirects to the error page with its allow-listed kind,
    never the internal reason code.
    """
    view = LaunchView()
    request = RequestFactory().post("/api/v1.0/lti/launch/")
    expected = {
        LaunchReason.STATE_MISMATCH: "expired",
        LaunchReason.NONCE_REUSED: "expired",
        LaunchReason.NONCE_MISSING: "expired",
        LaunchReason.PLATFORM_NOT_FOUND: "platform",
        LaunchReason.PLATFORM_INACTIVE: "platform",
        LaunchReason.LINK_INACTIVE: "invalid",
        LaunchReason.DOCUMENT_MISSING: "invalid",
    }

    for reason, kind in expected.items():
        response = view._refuse(request, reason)  # pylint: disable=protected-access
        assert response.status_code == 303
        assert response.url == f"/apps/lti/error/?reason={kind}"
        assert reason not in response.url

    # A refusal with no explicit entry falls back to ``invalid`` rather than
    # leaking the internal code.
    fallback = view._refuse(  # pylint: disable=protected-access
        request, LaunchReason.BAD_SIGNATURE
    )
    assert fallback.status_code == 303
    assert fallback.url == "/apps/lti/error/?reason=invalid"
    assert LaunchReason.BAD_SIGNATURE not in fallback.url


class TestParseTargetDocumentId:
    """``lti.services.activity.parse_target_document_id``: direct unit tests."""

    def test_docs_path_on_request_host_is_parsed(self):
        """A /docs/<uuid>/ URL on the request's own host resolves."""
        document = DocumentFactory()
        request = RequestFactory().post(
            "/api/v1.0/lti/launch/", SERVER_NAME="docs.example.com"
        )
        target_link_uri = f"https://docs.example.com/docs/{document.pk}/"

        assert activity_service.parse_target_document_id(
            target_link_uri, request
        ) == str(document.pk)

    def test_foreign_origin_is_ignored(self):
        """A target_link_uri on another origin is not usable."""
        document = DocumentFactory()
        request = RequestFactory().post(
            "/api/v1.0/lti/launch/", SERVER_NAME="docs.example.com"
        )
        target_link_uri = f"https://evil.example.com/docs/{document.pk}/"

        assert (
            activity_service.parse_target_document_id(target_link_uri, request) is None
        )

    def test_malformed_uri_is_ignored(self):
        """An unparseable target_link_uri is not usable."""
        request = RequestFactory().post(
            "/api/v1.0/lti/launch/", SERVER_NAME="docs.example.com"
        )
        assert (
            activity_service.parse_target_document_id("not a uri at all://", request)
            is None
        )

    def test_uri_urlparse_rejects_is_ignored(self):
        """A target_link_uri that urlparse itself refuses is not usable."""
        request = RequestFactory().post(
            "/api/v1.0/lti/launch/", SERVER_NAME="docs.example.com"
        )

        assert (
            activity_service.parse_target_document_id("http://[::1/docs/", request)
            is None
        )

    def test_unrelated_path_is_ignored(self):
        """A path that is not a Docs document reference is not usable."""
        request = RequestFactory().post(
            "/api/v1.0/lti/launch/", SERVER_NAME="docs.example.com"
        )
        target_link_uri = "https://docs.example.com/some/other/page/"

        assert (
            activity_service.parse_target_document_id(target_link_uri, request) is None
        )

    def test_none_is_ignored(self):
        """No target_link_uri claim at all is not usable."""
        request = RequestFactory().post(
            "/api/v1.0/lti/launch/", SERVER_NAME="docs.example.com"
        )
        assert activity_service.parse_target_document_id(None, request) is None


class TestResolveResourceLinkActivity:
    """
    ``activity.resolve_resource_link_activity``: direct unit tests.

    These exercise the resolution algorithm without the full
    JWT verification round trip; ``fixtures.build_id_token``'s verified-claim
    shape is reused for realism but no signature is checked here.
    """

    def _request(self):
        """Request."""
        return RequestFactory().post(
            "/api/v1.0/lti/launch/", SERVER_NAME="docs.example.com"
        )

    def _claims(self, **overrides):
        """Minimal verified claims for a resource-link launch."""
        claims = {
            "https://purl.imsglobal.org/spec/lti/claim/deployment_id": "deployment-1",
            "https://purl.imsglobal.org/spec/lti/claim/resource_link": {
                "id": "resource-link-1",
                "title": "My activity",
            },
            "https://purl.imsglobal.org/spec/lti/claim/context": {
                "id": "context-1",
                "title": "My course",
            },
            "https://purl.imsglobal.org/spec/lti/claim/roles": [INSTRUCTOR_ROLE],
        }
        claims.update(overrides)
        return claims

    def test_completed_link_is_used(self, make_platform):
        """A completed link for the key is used as is."""
        platform = make_platform(deployment_ids=["deployment-1"])
        document = DocumentFactory()
        link = LtiLinkFactory(
            platform_key=platform.key,
            deployment_id="deployment-1",
            resource_link_id="resource-link-1",
            document=document,
            mode="handout",
        )
        user = UserFactory()

        outcome = activity_service.resolve_resource_link_activity(
            self._request(), self._claims(), platform, user
        )

        assert outcome == {"status": "resolved", "link": link, "mode": "handout"}

    def test_learner_with_no_link_is_waiting(self, make_platform):
        """
        A learner launching an activity with no row at all: not configured
        (there is no target either in this case) -- the "waiting" page only
        applies once there IS something to wait for (a target or a row).
        """
        platform = make_platform(deployment_ids=["deployment-1"])
        document = DocumentFactory()
        user = UserFactory()
        target = f"https://docs.example.com/docs/{document.pk}/"

        outcome = activity_service.resolve_resource_link_activity(
            self._request(),
            self._claims(
                **{
                    "https://purl.imsglobal.org/spec/lti/claim/target_link_uri": target,
                    "https://purl.imsglobal.org/spec/lti/claim/roles": [LEARNER_ROLE],
                }
            ),
            platform,
            user,
        )

        assert outcome == {"status": "waiting"}

    def test_non_owner_matched_instructor_is_refused(self, make_platform):
        """A matched instructor with no owner/administrator role is refused."""
        platform = make_platform(deployment_ids=["deployment-1"])
        user = UserFactory()
        document = DocumentFactory()
        target = f"https://docs.example.com/docs/{document.pk}/"

        outcome = activity_service.resolve_resource_link_activity(
            self._request(),
            self._claims(
                **{
                    "https://purl.imsglobal.org/spec/lti/claim/target_link_uri": target,
                }
            ),
            platform,
            user,
        )

        assert outcome == {"status": "refused"}

    def test_pending_row_is_activated_by_its_author(self, make_platform):
        """The author of a pending row for the target document activates it."""
        platform = make_platform(deployment_ids=["deployment-1"])
        document = DocumentFactory()
        user = UserFactory()
        pending = LtiLinkFactory(
            pending=True,
            platform_key=platform.key,
            deployment_id="deployment-1",
            document=document,
            mode="handout",
            created_by=user,
        )
        target = f"https://docs.example.com/docs/{document.pk}/"

        outcome = activity_service.resolve_resource_link_activity(
            self._request(),
            self._claims(
                **{
                    "https://purl.imsglobal.org/spec/lti/claim/target_link_uri": target,
                }
            ),
            platform,
            user,
        )

        assert outcome["status"] == "resolved"
        assert outcome["mode"] == "handout"
        link = outcome["link"]
        link.refresh_from_db()
        assert link.resource_link_id == "resource-link-1"
        assert link.document_id == document.id
        assert (
            not LtiLink.objects.filter(pk=pending.pk).exists() or link.pk == pending.pk
        )


@pytest.mark.parametrize(
    "email_claim", [{}, {"email": None}, {"email": ""}], ids=["absent", "null", "empty"]
)
def test_matching_platform_without_email_launches_as_a_ghost(
    client, make_platform, email_claim
):
    """
    Moodle only sends the email when the tool is set to share it: a launch
    without one on a matching platform still succeeds, as a ghost, and
    leaves the Docs accounts alone.
    """
    platform = make_platform(deployment_ids=["deployment-1"], auto_match_user=True)
    document = DocumentFactory()
    LtiLinkFactory(
        platform_key=platform.key,
        deployment_id="deployment-1",
        resource_link_id="resource-link-1",
        document=document,
        mode="collaborative",
    )
    account = UserFactory(email="learner@example.com")
    _prime_launch(nonce="a-valid-nonce", state="a-valid-state")
    token = fixtures.build_id_token(
        issuer=platform.issuer,
        audience=platform.client_id,
        nonce="a-valid-nonce",
        deployment_id="deployment-1",
        **email_claim,
    )

    with _mock_platform_jwks(platform):
        response = _launch_request(client, token, state="a-valid-state")

    assert response.status_code == 302
    assert f"&next=/docs/{document.pk}/" in response.url
    user = User.objects.get(pk=client.session["_auth_user_id"])
    assert user.sub.startswith("lti:")
    assert user.email is None
    assert user.pk != account.pk
    assert client.session["lti_context"]["document_id"] == str(document.pk)


class TestRefusedLaunchLanguage:
    """The error page of a refused launch is worded in the launch language."""

    def test_the_error_page_gets_the_mapped_locale(self, client, make_platform):
        """
        A refused launch whose token carries a locale sends it, mapped to a
        Docs language, to the error page: no embedded session holds it.
        """
        other_private, other_public = generate_key_pair()
        platform = make_platform(deployment_ids=["deployment-1"])
        _prime_launch(nonce="n", state="state")
        token = fixtures.build_id_token(
            issuer=platform.issuer,
            audience=platform.client_id,
            nonce="n",
            deployment_id="deployment-1",
            private_key=other_private,
            public_key=other_public,
            **{CLAIM_LAUNCH_PRESENTATION: {"locale": "de-DE"}},
        )
        with _mock_platform_jwks(platform):
            response = _launch_request(client, token)

        assert response.status_code == 303
        assert response.url.startswith("/apps/lti/error/?reason=invalid&lang=de")

    def test_an_unknown_locale_adds_no_language(self, client, make_platform):
        """A locale Docs does not offer leaves the error page in its default."""
        other_private, other_public = generate_key_pair()
        platform = make_platform(deployment_ids=["deployment-1"])
        _prime_launch(nonce="n", state="state")
        token = fixtures.build_id_token(
            issuer=platform.issuer,
            audience=platform.client_id,
            nonce="n",
            deployment_id="deployment-1",
            private_key=other_private,
            public_key=other_public,
            **{CLAIM_LAUNCH_PRESENTATION: {"locale": "xx-XX"}},
        )
        with _mock_platform_jwks(platform):
            response = _launch_request(client, token)

        assert response.url == "/apps/lti/error/?reason=invalid"

    @pytest.mark.parametrize("presentation", ["de-DE", ["de-DE"], 42])
    def test_non_dict_launch_presentation_does_not_crash(
        self, client, make_platform, presentation
    ):
        """
        A non-object ``launch_presentation`` claim is ignored on both verified
        and refused launches.
        """
        platform = make_platform(deployment_ids=["deployment-1"])
        document = DocumentFactory()
        LtiLinkFactory(
            platform_key=platform.key,
            deployment_id="deployment-1",
            resource_link_id="resource-link-1",
            document=document,
        )
        _prime_launch(nonce="n-ok", state="s-ok")
        valid_token = fixtures.build_id_token(
            issuer=platform.issuer,
            audience=platform.client_id,
            nonce="n-ok",
            deployment_id="deployment-1",
            **{CLAIM_LAUNCH_PRESENTATION: presentation},
        )
        with _mock_platform_jwks(platform):
            verified_response = _launch_request(client, valid_token, state="s-ok")
        assert verified_response.status_code == 302

        other_private, other_public = generate_key_pair()
        _prime_launch(nonce="n", state="state")
        token = fixtures.build_id_token(
            issuer=platform.issuer,
            audience=platform.client_id,
            nonce="n",
            deployment_id="deployment-1",
            private_key=other_private,
            public_key=other_public,
            **{CLAIM_LAUNCH_PRESENTATION: presentation},
        )
        with _mock_platform_jwks(platform):
            response = _launch_request(client, token)

        assert response.status_code == 303
        assert response.url == "/apps/lti/error/?reason=invalid"


@pytest.mark.parametrize(
    ("bad_claims", "expected"),
    [
        ({"sub": "\ud800"}, ("INVALID_CLAIMS", "invalid")),
        ({"sub": "user\x00name"}, ("INVALID_CLAIMS", "invalid")),
        (
            {"https://purl.imsglobal.org/spec/lti/claim/context": "not-an-object"},
            ("INVALID_CLAIMS", "invalid"),
        ),
        (
            {"https://purl.imsglobal.org/spec/lti/claim/context": {"id": "\ud800"}},
            ("INVALID_CLAIMS", "invalid"),
        ),
        (
            {
                "https://purl.imsglobal.org/spec/lti/claim/resource_link": {
                    "id": "r" * 256
                }
            },
            ("INVALID_CLAIMS", "invalid"),
        ),
        (
            {
                "https://purl.imsglobal.org/spec/lti/claim/resource_link": {
                    "id": "rl\x001"
                }
            },
            ("INVALID_CLAIMS", "invalid"),
        ),
        (
            {"https://purl.imsglobal.org/spec/lti/claim/roles": {"bad": 1}},
            ("INVALID_CLAIMS", "invalid"),
        ),
        (
            {"https://purl.imsglobal.org/spec/lti/claim/roles": [123]},
            ("INVALID_CLAIMS", "invalid"),
        ),
        (
            {"https://purl.imsglobal.org/spec/lti/claim/roles": ["\ud800"]},
            ("INVALID_CLAIMS", "invalid"),
        ),
        (
            {"https://purl.imsglobal.org/spec/lti/claim/roles": ["Learner\x00"]},
            ("INVALID_CLAIMS", "invalid"),
        ),
        ({"nonce": "\ud800"}, ("NONCE_MISSING", "expired")),
    ],
    ids=[
        "surrogate-sub",
        "nul-sub",
        "non-dict-context",
        "surrogate-context-id",
        "long-rl-id",
        "nul-rl-id",
        "dict-roles",
        "int-roles",
        "surrogate-roles",
        "nul-roles",
        "surrogate-nonce",
    ],
)
def test_malformed_claims_are_refused_with_expected_reason(
    client, make_platform, caplog, bad_claims, expected
):
    """Surrogates, NUL bytes, malformed context/roles, and >255-char ids refuse cleanly."""
    expected_reason, expected_url_reason = expected
    platform = make_platform(deployment_ids=["deployment-1"])
    nonce = bad_claims.get("nonce", "n-bad")
    _prime_launch(nonce="n-bad", state="s-bad")
    token = fixtures.build_id_token(
        issuer=platform.issuer,
        audience=platform.client_id,
        nonce=nonce,
        deployment_id="deployment-1",
        **{k: v for k, v in bad_claims.items() if k != "nonce"},
    )
    with (
        _mock_platform_jwks(platform),
        caplog.at_level("WARNING", logger="lti.services.logging"),
    ):
        response = _launch_request(client, token, state="s-bad")

    assert response.status_code == 303
    assert response.url == f"/apps/lti/error/?reason={expected_url_reason}"
    assert expected_reason in caplog.text


def test_inactive_ghost_launch_redirects_to_error_page(client, make_platform):
    """Launching as a deactivated ghost redirects to the error page instead of 500."""
    platform = make_platform(deployment_ids=["deployment-1"], auto_match_user=False)
    document = DocumentFactory()
    LtiLinkFactory(
        platform_key=platform.key,
        deployment_id="deployment-1",
        resource_link_id="resource-link-1",
        document=document,
    )
    _prime_launch(nonce="n-1", state="s-1")
    token_1 = fixtures.build_id_token(
        issuer=platform.issuer,
        audience=platform.client_id,
        nonce="n-1",
        deployment_id="deployment-1",
        sub="ghost-to-deactivate",
    )
    with _mock_platform_jwks(platform):
        first = _launch_request(client, token_1, state="s-1")
    assert first.status_code == 302
    ghost = User.objects.get(pk=client.session["_auth_user_id"])
    ghost.is_active = False
    ghost.save(update_fields=["is_active"])

    _prime_launch(nonce="n-2", state="s-2")
    token_2 = fixtures.build_id_token(
        issuer=platform.issuer,
        audience=platform.client_id,
        nonce="n-2",
        deployment_id="deployment-1",
        sub="ghost-to-deactivate",
    )
    with _mock_platform_jwks(platform):
        second = _launch_request(client, token_2, state="s-2")

    assert second.status_code == 303
    assert second.url == "/apps/lti/error/?reason=invalid"
