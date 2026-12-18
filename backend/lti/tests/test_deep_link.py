"""
Tests for Deep Linking in Docs (create / use existing / duplicate).

Covers the three new/modified surfaces:

- ``lti.services.deep_link``: extracting the ``deep_linking_settings`` claim,
  storing/reading it server-side in the session, and signing the
  ``LtiDeepLinkingResponse`` JWT.
- the ``LtiDeepLinkingRequest`` branch of ``LaunchView._process_launch``
  (``_process_deep_link``): logs the user in, stores the settings, redirects
  to the picker, never leaks the return URL to the client.
- the deep-link API (``lti/api/deep_link.py``): ``GET …/deep-link/documents/``
  (matched users only, owner/administrator root documents) and
  ``POST …/deep-link/`` (``create``/``use``/``duplicate``), gated on an
  active deep-link session, returning a response JWT verifiable with the
  tool's JWKS whose one content item points at the document's original Docs
  URL and whose selection is recorded as a pending :class:`~lti.models.LtiLink`
  row.
"""
# pylint: disable=too-many-lines

import json
import re
import uuid
from datetime import timedelta
from unittest import mock
from urllib.parse import parse_qs, urlparse

from django.core.cache import cache
from django.urls import reverse
from django.utils import timezone

import jwt
import pytest
import responses
from rest_framework.test import APIClient

from core import embedding
from core import factories as core_factories
from core.choices import RoleChoices
from core.factories import YDOC_HELLO_WORLD_UPDATE
from core.models import Document, DocumentAccess
from core.tests.utils.jwt_helper import build_jwks

from lti import jwt_keys
from lti.factories import LtiLinkFactory
from lti.models import LtiLink
from lti.services import identity
from lti.services.deep_link import (
    DEEP_LINK_SESSION_KEY,
    build_deep_link_response,
    extract_deep_link_settings,
    get_deep_link_settings,
    is_deep_link_session,
    store_deep_link_settings,
)
from lti.services.launch import (
    CLAIM_LAUNCH_PRESENTATION,
    CLAIM_TARGET_LINK_URI,
    NONCE_CACHE_PREFIX,
    NONCE_CACHE_TTL,
    STATE_CACHE_PREFIX,
    STATE_CACHE_TTL,
)
from lti.tests import fixtures
from lti.views import LAUNCH_LANGUAGE_SESSION_KEY

pytestmark = pytest.mark.django_db

DEEP_LINKING_MESSAGE_TYPE = "LtiDeepLinkingRequest"
CLAIM_DEEP_LINKING_SETTINGS = (
    "https://purl.imsglobal.org/spec/lti-dl/claim/deep_linking_settings"
)
INSTRUCTOR_ROLE = "http://purl.imsglobal.org/vocab/lis/v2/membership#Instructor"


@pytest.fixture(autouse=True)
def _clear_cache():
    """Keep nonce/state cache isolated between tests (single-use semantics)."""
    cache.clear()
    yield
    cache.clear()


@pytest.fixture(autouse=True, name="mock_yhub")
def mock_yhub_fixture():
    """``duplicate`` seeds content through YHubService: fake it out."""
    with mock.patch("core.services.documents.YHubService") as mock_service:
        mock_service.return_value.get_ydoc.return_value = YDOC_HELLO_WORLD_UPDATE
        yield mock_service


def _tool_public_key():
    """Return the PyJWT RSA public key object matching the tool signing key."""
    jwk = jwt_keys.get_jwk()
    return jwt.algorithms.RSAAlgorithm.from_jwk(json.dumps(jwk))


def _deep_link_settings_claim(
    return_url="https://lms.example.com/deep_link_return", accept_multiple=False
):
    """Build a minimal valid ``deep_linking_settings`` claim."""
    return {
        "deep_link_return_url": return_url,
        "data": "opaque-platform-data",
        "accept_multiple": accept_multiple,
    }


def _mock_platform_jwks(platform, public_key=fixtures.PUBLIC_KEY):
    """Serve the platform's JWKS endpoint for its unique ``jwks_url``."""
    jwks = responses.RequestsMock(assert_all_requests_are_fired=False)
    jwks.add(responses.GET, platform.jwks_url, json=build_jwks(public_key))
    return jwks


def _prime_launch(*, nonce, state):
    """Prepare a valid launch: stored nonce + server-side state."""
    cache.set(f"{NONCE_CACHE_PREFIX}{nonce}", nonce, NONCE_CACHE_TTL)
    cache.set(f"{STATE_CACHE_PREFIX}{state}", state, STATE_CACHE_TTL)


def _launch_request(client, token, state="state"):
    """POST an id_token to the launch endpoint with the given state."""
    return client.post(reverse("lti:launch"), {"state": state, "id_token": token})


def _set_deep_link_session(  # noqa: PLR0913  # pylint: disable=too-many-arguments
    client,
    user,
    platform,
    *,
    return_url="https://lms.example.com/deep_link_return",
    data="opaque-platform-data",
    sub="lms-sub-1",
    nonce="nonce-1",
    deployment_id="deployment-1",
):
    """
    Force-login ``user`` and attach an active deep-link session.

    Mirrors the session-construction pattern already used by
    ``test_permissions.py`` for ``lti_context``: builds the dict
    ``store_deep_link_settings`` would have produced from a real launch,
    without driving the full id_token round-trip, so API-focused tests stay
    fast and precise about what they vary.
    """
    client.force_login(user)
    session = client.session
    session[DEEP_LINK_SESSION_KEY] = {
        "return_url": return_url,
        "data": data,
        "accept_multiple": False,
        "platform_key": platform.key,
        "iss": platform.client_id,
        "aud": platform.issuer,
        "sub": sub,
        "nonce": nonce,
        "deployment_id": deployment_id,
        "expires_at": (timezone.now() + timedelta(hours=12)).isoformat(),
    }
    session.save()
    return client


def _make_ghost(platform, sub="ghost-lms-sub"):
    """Resolve (create) a ghost user for ``platform`` via the real resolver."""
    claims = {"sub": sub, "name": "Ghost Learner"}
    return identity.resolve_user(platform, claims)


class TestExtractDeepLinkSettings:
    """``extract_deep_link_settings``: pulling settings out of the claims."""

    @pytest.mark.parametrize("accept_multiple", [False, True])
    def test_returns_return_url_data_and_accept_multiple(self, accept_multiple):
        """Returns return url data and accept multiple."""
        claims = {
            CLAIM_DEEP_LINKING_SETTINGS: _deep_link_settings_claim(
                accept_multiple=accept_multiple
            )
        }

        settings_dict = extract_deep_link_settings(claims)

        assert settings_dict == {
            "return_url": "https://lms.example.com/deep_link_return",
            "data": "opaque-platform-data",
            "accept_multiple": accept_multiple,
        }

    def test_missing_claim_raises(self):
        """Missing claim raises."""
        with pytest.raises(ValueError, match="deep_linking_settings"):
            extract_deep_link_settings({})

    def test_claim_not_a_dict_raises(self):
        """Claim not a dict raises."""
        claims = {CLAIM_DEEP_LINKING_SETTINGS: "not-a-dict"}
        with pytest.raises(ValueError, match="deep_linking_settings"):
            extract_deep_link_settings(claims)

    def test_missing_return_url_raises(self):
        """Missing return url raises."""
        claims = {CLAIM_DEEP_LINKING_SETTINGS: {"data": "x", "accept_multiple": True}}
        with pytest.raises(ValueError, match="deep_link_return_url"):
            extract_deep_link_settings(claims)


class _FakeRequest:
    """A minimal stand-in for ``HttpRequest`` carrying a plain-dict session."""

    def __init__(self, session=None):
        """Init  ."""
        self.session = session if session is not None else {}


class TestDeepLinkSessionStorage:
    """``store_deep_link_settings`` / ``get_deep_link_settings`` round trip."""

    def test_round_trip_returns_the_stored_settings(self):
        """Round trip returns the stored settings."""
        request = _FakeRequest()
        store_deep_link_settings(
            request.session,
            {"return_url": "https://x.example.com/ret", "data": "d"},
        )

        settings_dict = get_deep_link_settings(request)

        assert settings_dict["return_url"] == "https://x.example.com/ret"
        assert settings_dict["data"] == "d"
        assert settings_dict["expires_at"]

    def test_no_settings_stored_returns_none(self):
        """No settings stored returns none."""
        request = _FakeRequest()
        assert get_deep_link_settings(request) is None
        assert is_deep_link_session(request) is False

    def test_expired_settings_return_none_and_keep_confinement_key(self):
        """Expired settings return none while leaving the confinement key in session."""
        request = _FakeRequest()
        request.session[DEEP_LINK_SESSION_KEY] = {
            "return_url": "https://x.example.com/ret",
            "expires_at": (timezone.now() - timedelta(hours=1)).isoformat(),
        }

        assert get_deep_link_settings(request) is None
        assert DEEP_LINK_SESSION_KEY in request.session


class _FakeDLRequest:
    """A minimal request stand-in with a real host, for ``build_absolute_uri``."""

    def build_absolute_uri(self, path):
        """Build absolute uri."""
        return f"https://docs.example.com{path}"


class TestBuildDeepLinkResponse:
    """``build_deep_link_response``: signing the ``LtiDeepLinkingResponse``."""

    def _settings(self, platform_key="platform-1"):
        """Settings."""
        return {
            "return_url": "https://lms.example.com/deep_link_return",
            "data": "opaque-platform-data",
            "platform_key": platform_key,
            "iss": "tool-client-id",
            "aud": "https://lms.example.com",
            "sub": "lms-sub-1",
            "nonce": "nonce-1",
            "deployment_id": "deployment-1",
        }

    def test_returns_the_configured_return_url(self):
        """Returns the configured return url."""
        document = core_factories.DocumentFactory()
        user = core_factories.UserFactory()
        _, return_url = build_deep_link_response(
            request=_FakeDLRequest(),
            deep_link_settings=self._settings(),
            document=document,
            mode="collaborative",
            title="My activity",
            user=user,
        )
        assert return_url == "https://lms.example.com/deep_link_return"

    def test_jwt_is_verifiable_with_the_tool_jwks(self):
        """Jwt is verifiable with the tool jwks."""
        document = core_factories.DocumentFactory()
        user = core_factories.UserFactory()
        token, _ = build_deep_link_response(
            request=_FakeDLRequest(),
            deep_link_settings=self._settings(),
            document=document,
            mode="collaborative",
            title="My activity",
            user=user,
        )

        decoded = jwt.decode(
            token,
            key=_tool_public_key(),
            algorithms=["RS256"],
            audience="https://lms.example.com",
        )

        # The platform finds our key in the JWKS by this identifier.
        assert jwt.get_unverified_header(token)["kid"] == jwt_keys.get_kid()
        assert decoded["iss"] == "tool-client-id"
        assert decoded["exp"] - decoded["iat"] == 3600
        assert decoded["sub"] == "lms-sub-1"
        assert decoded["nonce"] == "nonce-1"
        assert (
            decoded["https://purl.imsglobal.org/spec/lti/claim/message_type"]
            == "LtiDeepLinkingResponse"
        )
        assert decoded["https://purl.imsglobal.org/spec/lti/claim/version"] == "1.3.0"
        assert (
            decoded["https://purl.imsglobal.org/spec/lti/claim/deployment_id"]
            == "deployment-1"
        )
        assert (
            decoded[CLAIM_DEEP_LINKING_SETTINGS]["deep_link_return_url"]
            == "https://lms.example.com/deep_link_return"
        )

        content_items = decoded[
            "https://purl.imsglobal.org/spec/lti-dl/claim/content_items"
        ]
        assert len(content_items) == 1
        item = content_items[0]
        assert item["type"] == "ltiResourceLink"
        assert item["title"] == "My activity"
        # No custom parameter -- the item points at the document's
        # original Docs URL, parsed by the launch to find the pending row.
        assert "custom" not in item
        assert item["url"] == f"https://docs.example.com/docs/{document.pk}/"
        # The platform's opaque data is echoed inside the signed JWT.
        assert (
            decoded["https://purl.imsglobal.org/spec/lti-dl/claim/data"]
            == "opaque-platform-data"
        )

    def test_data_claim_is_omitted_when_the_request_had_none(self):
        """Data claim is omitted when the request had none."""
        document = core_factories.DocumentFactory()
        user = core_factories.UserFactory()
        settings_dict = {**self._settings(), "data": None}
        token, _ = build_deep_link_response(
            request=_FakeDLRequest(),
            deep_link_settings=settings_dict,
            document=document,
            mode="handout",
            title="My activity",
            user=user,
        )
        decoded = jwt.decode(
            token,
            key=_tool_public_key(),
            algorithms=["RS256"],
            audience="https://lms.example.com",
        )
        assert "https://purl.imsglobal.org/spec/lti-dl/claim/data" not in decoded

    def test_records_a_pending_lti_link(self):
        """Records a pending lti link for the selecting user and document."""
        document = core_factories.DocumentFactory()
        user = core_factories.UserFactory()
        build_deep_link_response(
            request=_FakeDLRequest(),
            deep_link_settings={
                **self._settings(platform_key="platform-42"),
                "context_title": "c" * 300,
            },
            document=document,
            mode="handout",
            title="My activity",
            user=user,
        )

        link = LtiLink.objects.get(
            platform_key="platform-42",
            deployment_id="deployment-1",
            document=document,
        )
        assert link.is_pending
        assert link.mode == "handout"
        assert link.source == "deep_link"
        assert link.created_by_id == user.id
        assert link.context_title == "c" * 255

    def test_reselection_replaces_the_previous_pending_row(self):
        """A second selection by the same user/key updates the pending row."""
        document = core_factories.DocumentFactory()
        other_document = core_factories.DocumentFactory()
        user = core_factories.UserFactory()
        build_deep_link_response(
            request=_FakeDLRequest(),
            deep_link_settings=self._settings(platform_key="platform-7"),
            document=document,
            mode="collaborative",
            title="x",
            user=user,
        )
        # Neither the pending row of another deployment nor a completed row
        # of the same user is a previous selection.
        kept = [
            LtiLinkFactory(
                pending=True,
                platform_key="platform-7",
                deployment_id="deployment-2",
                created_by=user,
            ),
            LtiLinkFactory(
                platform_key="platform-7",
                deployment_id="deployment-1",
                resource_link_id="resource-link-1",
                created_by=user,
            ),
        ]
        build_deep_link_response(
            request=_FakeDLRequest(),
            deep_link_settings=self._settings(platform_key="platform-7"),
            document=other_document,
            mode="handout",
            title="x",
            user=user,
        )
        assert LtiLink.objects.filter(pk__in=[link.pk for link in kept]).count() == 2

        links = LtiLink.objects.filter(
            platform_key="platform-7",
            deployment_id="deployment-1",
            created_by=user,
            resource_link_id__isnull=True,
        )
        assert links.count() == 1
        assert links.first().document_id == other_document.id
        assert links.first().mode == "handout"


class TestDeepLinkingLaunch:
    """The ``LtiDeepLinkingRequest`` branch of ``LaunchView``."""

    def _happy_deep_linking_launch(self, client, make_platform, **overrides):
        """Happy deep linking launch."""
        platform = make_platform(deployment_ids=["deployment-1"])
        jwks = _mock_platform_jwks(platform)
        nonce = "dl-nonce"
        state = "dl-state"
        _prime_launch(nonce=nonce, state=state)
        token = fixtures.build_id_token(
            issuer=platform.issuer,
            audience=platform.client_id,
            nonce=nonce,
            deployment_id="deployment-1",
            message_type=DEEP_LINKING_MESSAGE_TYPE,
            **{CLAIM_DEEP_LINKING_SETTINGS: _deep_link_settings_claim()},
            **overrides,
        )
        with jwks:
            response = _launch_request(client, token, state=state)
        return response, platform

    def test_logs_user_in_and_redirects_to_the_deep_link_page(
        self, client, make_platform
    ):
        """Logs user in and redirects to the deep link page."""
        response, _platform = self._happy_deep_linking_launch(client, make_platform)

        assert response.status_code == 302
        assert response.url == "/apps/lti/deep-link/"
        # The session stays valid for the next requests, not just set.
        me = client.get("/api/v1.0/users/me/")
        assert me.status_code == 200
        assert me.json()["id"] == client.session["_auth_user_id"]

    def test_mapped_locale_renders_the_deep_link_picker_in_that_language(
        self, client, make_platform
    ):
        """The deep-link picker session takes the LMS launch locale too."""
        response, _platform = self._happy_deep_linking_launch(
            client,
            make_platform,
            **{CLAIM_LAUNCH_PRESENTATION: {"locale": "de"}},
        )

        assert response.status_code == 302
        embedded = client.session[embedding.EMBEDDED_SESSION_KEY]
        assert embedded["language"] == "de-de"

    def test_stores_settings_server_side_without_leaking_the_return_url(
        self, client, make_platform
    ):
        """Stores settings server side without leaking the return url."""
        response, platform = self._happy_deep_linking_launch(client, make_platform)

        # The return URL / echoed data never travel in the redirect response.
        assert "deep_link_return" not in response.url
        assert b"opaque-platform-data" not in response.content

        stored = client.session[DEEP_LINK_SESSION_KEY]
        assert stored["return_url"] == "https://lms.example.com/deep_link_return"
        assert stored["data"] == "opaque-platform-data"
        assert stored["platform_key"] == platform.key
        # What the signed response must echo back to the platform.
        assert (stored["iss"], stored["aud"], stored["sub"], stored["nonce"]) == (
            platform.client_id,
            platform.issuer,
            "lti-user-1",
            "dl-nonce",
        )
        assert stored["deployment_id"] == "deployment-1"

    def test_missing_deep_linking_settings_claim_redirects_to_the_error_page(
        self, client, make_platform
    ):
        """A missing deep linking settings claim is redirected to the error page."""
        platform = make_platform(deployment_ids=["deployment-1"])
        jwks = _mock_platform_jwks(platform)
        _prime_launch(nonce="n", state="state")
        token = fixtures.build_id_token(
            issuer=platform.issuer,
            audience=platform.client_id,
            nonce="n",
            deployment_id="deployment-1",
            message_type=DEEP_LINKING_MESSAGE_TYPE,
        )
        with jwks:
            response = _launch_request(client, token)

        assert response.status_code == 303
        assert response.url == "/apps/lti/error/?reason=invalid"

    def test_deep_linking_settings_without_return_url_redirects_to_the_error_page(
        self, client, make_platform
    ):
        """Deep linking settings without a return url redirect to the error page."""
        platform = make_platform(deployment_ids=["deployment-1"])
        jwks = _mock_platform_jwks(platform)
        _prime_launch(nonce="n", state="state")
        token = fixtures.build_id_token(
            issuer=platform.issuer,
            audience=platform.client_id,
            nonce="n",
            deployment_id="deployment-1",
            message_type=DEEP_LINKING_MESSAGE_TYPE,
            **{CLAIM_DEEP_LINKING_SETTINGS: {"data": "d"}},
        )
        with jwks:
            response = _launch_request(client, token)

        assert response.status_code == 303
        assert response.url == "/apps/lti/error/?reason=invalid"


class TestDeepLinkSessionConfinement:
    """
    A deep-linking session reaches the deep-link API and its own profile
    only: the platform says who the user is, so the rest of the account must
    stay out of reach (an LMS sending another user's email would otherwise
    get that whole Docs account).
    """

    @pytest.fixture(name="victim")
    def victim_fixture(self, make_platform):
        """A matched user with a private document, in a deep-linking session."""
        platform = make_platform()
        user = core_factories.UserFactory()
        document = core_factories.DocumentFactory(
            link_reach="restricted", users=[(user, RoleChoices.OWNER)]
        )
        client = _set_deep_link_session(APIClient(), user, platform)
        return client, user, document

    @pytest.mark.parametrize(
        ("method", "path"),
        [
            ("get", "/api/v1.0/documents/"),
            ("get", "/api/v1.0/documents/{doc}/"),
            ("patch", "/api/v1.0/documents/{doc}/"),
            ("delete", "/api/v1.0/documents/{doc}/"),
            ("post", "/api/v1.0/documents/"),
            ("get", "/api/v1.0/documents/{doc}/accesses/"),
            ("post", "/api/v1.0/documents/{doc}/invitations/"),
            ("get", "/api/v1.0/documents/{doc}/threads/"),
            ("get", "/api/v1.0/users/?q=someone"),
        ],
    )
    def test_the_rest_of_the_api_is_refused(self, victim, method, path):
        """Listing, reading, changing or sharing the user's documents is refused."""
        client, _user, document = victim

        response = getattr(client, method)(path.format(doc=document.pk))

        assert response.status_code == 403
        document.refresh_from_db()
        assert document.deleted_at is None

    def test_own_profile_and_deep_link_api_stay_available(self, victim):
        """The deep-link page still knows its user and lists the documents."""
        client, user, document = victim

        me = client.get("/api/v1.0/users/me/")
        documents = client.get(reverse("lti:deep-link-documents"))

        assert me.status_code == 200
        assert me.json()["id"] == str(user.pk)
        assert documents.status_code == 200
        assert [d["id"] for d in documents.data["results"]] == [str(document.pk)]

    def test_expired_settings_stay_confined(self, victim):
        """Expired deep-link settings do not turn the session into a full one."""
        client, _user, document = victim
        session = client.session
        session[DEEP_LINK_SESSION_KEY]["expires_at"] = "2020-01-01T00:00:00+00:00"
        session.save()

        # Even after hitting the deep-link API (403), the session stays confined.
        assert client.get(reverse("lti:deep-link-documents")).status_code == 403
        assert client.get(f"/api/v1.0/documents/{document.pk}/").status_code == 403

    def test_a_regular_session_is_not_affected(self):
        """Without deep-link settings, the same user reads their document."""
        user = core_factories.UserFactory()
        document = core_factories.DocumentFactory(
            link_reach="restricted", users=[(user, RoleChoices.OWNER)]
        )
        client = APIClient()
        client.force_login(user)

        assert client.get(f"/api/v1.0/documents/{document.pk}/").status_code == 200

    def test_new_tab_handoff_clears_existing_deep_link_session(self, make_platform):
        """
        Exchanging a new-tab hand-off code in a first-party tab that still holds
        an earlier deep-link picker session clears ``lti_deep_link`` instead of
        signing the user out on the next request.
        """
        platform = make_platform(deployment_ids=["deployment-1"])
        user = core_factories.UserFactory()
        document = core_factories.DocumentFactory(
            link_reach="restricted", users=[(user, RoleChoices.OWNER)]
        )
        other_doc = core_factories.DocumentFactory(
            link_reach="restricted", users=[(user, RoleChoices.OWNER)]
        )
        link = LtiLinkFactory(
            platform_key=platform.key,
            deployment_id="deployment-1",
            resource_link_id="resource-link-1",
            document=document,
            created_by=user,
        )
        tab, frame = APIClient(), APIClient()

        # First-party tab opens the deep-link content picker.
        picker_nonce, picker_state = uuid.uuid4().hex, uuid.uuid4().hex
        _prime_launch(nonce=picker_nonce, state=picker_state)
        picker_token = fixtures.build_id_token(
            issuer=platform.issuer,
            audience=platform.client_id,
            nonce=picker_nonce,
            deployment_id="deployment-1",
            lti_role=INSTRUCTOR_ROLE,
            message_type=DEEP_LINKING_MESSAGE_TYPE,
            **{CLAIM_DEEP_LINKING_SETTINGS: _deep_link_settings_claim()},
        )
        with (
            _mock_platform_jwks(platform),
            mock.patch("lti.services.identity.resolve_user", return_value=user),
        ):
            assert (
                _launch_request(tab, picker_token, state=picker_state).status_code
                == 302
            )
        assert DEEP_LINK_SESSION_KEY in tab.session

        # LMS iframe launches the activity and produces a new-tab hand-off code.
        launch_nonce, launch_state = uuid.uuid4().hex, uuid.uuid4().hex
        _prime_launch(nonce=launch_nonce, state=launch_state)
        launch_token = fixtures.build_id_token(
            issuer=platform.issuer,
            audience=platform.client_id,
            nonce=launch_nonce,
            deployment_id="deployment-1",
            lti_role=INSTRUCTOR_ROLE,
            **{CLAIM_TARGET_LINK_URI: f"http://testserver/docs/{document.pk}/"},
        )
        with (
            _mock_platform_jwks(platform),
            mock.patch("lti.services.identity.resolve_user", return_value=user),
        ):
            response = _launch_request(frame, launch_token, state=launch_state)
        assert response.status_code == 302

        code = parse_qs(urlparse(response.url).fragment)["code"][0]
        exchange = tab.post(
            "/api/v1.0/embedded/session/", {"code": code}, format="json"
        )
        assert exchange.status_code == 200
        assert tab.get(f"/api/v1.0/documents/{document.pk}/").status_code == 200
        assert tab.get(f"/api/v1.0/documents/{other_doc.pk}/").status_code == 403
        assert DEEP_LINK_SESSION_KEY not in tab.session
        assert tab.session["lti_context"]["link_id"] == str(link.pk)
        assert tab.session["lti_context"]["document_id"] == str(document.pk)
        assert tab.session["lti_context"]["platform_key"] == platform.key

    def test_deep_link_launch_keeps_pending_activation_language(self, make_platform):
        """
        Opening a content picker does not erase a launch language stored on the
        session by a still-open activation screen.
        """
        platform = make_platform(deployment_ids=["deployment-1"])
        user = core_factories.UserFactory()
        client = APIClient()
        session = client.session
        session[LAUNCH_LANGUAGE_SESSION_KEY] = "de-de"
        session.save()

        nonce, state = uuid.uuid4().hex, uuid.uuid4().hex
        _prime_launch(nonce=nonce, state=state)
        token = fixtures.build_id_token(
            issuer=platform.issuer,
            audience=platform.client_id,
            nonce=nonce,
            deployment_id="deployment-1",
            lti_role=INSTRUCTOR_ROLE,
            message_type=DEEP_LINKING_MESSAGE_TYPE,
            **{CLAIM_DEEP_LINKING_SETTINGS: _deep_link_settings_claim()},
        )
        with (
            _mock_platform_jwks(platform),
            mock.patch("lti.services.identity.resolve_user", return_value=user),
        ):
            response = _launch_request(client, token, state=state)
        assert response.status_code == 302
        assert client.session.get(LAUNCH_LANGUAGE_SESSION_KEY) == "de-de"


class TestDeepLinkDocumentsEndpoint:
    """``GET /api/v1.0/lti/deep-link/documents/``."""

    def _url(self, query=""):
        """Url."""
        url = reverse("lti:deep-link-documents")
        return f"{url}?{query}" if query else url

    def test_requires_an_active_deep_link_session(self, make_platform):
        """A plain session (no deep-link settings) is refused, even logged in."""
        make_platform()
        user = core_factories.UserFactory()
        client = APIClient()
        client.force_login(user)
        # No deep-link session key set at all.

        response = client.get(self._url())

        assert response.status_code == 403

    def test_anonymous_request_is_refused(self):
        """Anonymous request is refused."""
        client = APIClient()
        response = client.get(self._url())
        assert response.status_code in (401, 403)

    def test_lists_only_root_documents_owned_or_administrated_by_the_user(
        self, make_platform
    ):
        """Lists only root documents owned or administrated by the user."""
        platform = make_platform()
        user = core_factories.UserFactory()
        owned_root = core_factories.DocumentFactory(
            title="Owned root", users=[(user, RoleChoices.OWNER)]
        )
        core_factories.DocumentFactory(
            title="Administrated root", users=[(user, RoleChoices.ADMIN)]
        )
        # Not returned: editor-only role, a non-root document, and a document
        # the user has no access to at all.
        core_factories.DocumentFactory(
            title="Editor-only root", users=[(user, RoleChoices.EDITOR)]
        )
        core_factories.DocumentFactory(
            title="Owned child", parent=owned_root, users=[(user, RoleChoices.OWNER)]
        )
        core_factories.DocumentFactory(
            title="Someone else's root",
            users=[(core_factories.UserFactory(), RoleChoices.OWNER)],
        )
        client = _set_deep_link_session(APIClient(), user, platform)

        response = client.get(self._url())

        assert response.status_code == 200
        titles = {item["title"] for item in response.data["results"]}
        assert titles == {"Owned root", "Administrated root"}

    def test_filters_by_title_query(self, make_platform):
        """Filters by title query."""
        platform = make_platform()
        user = core_factories.UserFactory()
        core_factories.DocumentFactory(
            title="Biology 101", users=[(user, RoleChoices.OWNER)]
        )
        core_factories.DocumentFactory(
            title="Chemistry 101", users=[(user, RoleChoices.OWNER)]
        )
        client = _set_deep_link_session(APIClient(), user, platform)

        response = client.get(self._url("q=Bio"))

        assert response.status_code == 200
        titles = [item["title"] for item in response.data["results"]]
        assert titles == ["Biology 101"]

    def test_filters_by_title_ignoring_case_and_accents(self, make_platform):
        """``title`` narrows the list like the document list of Docs does."""
        platform = make_platform()
        user = core_factories.UserFactory()
        core_factories.DocumentFactory(
            title="Théorème de Pythagore", users=[(user, RoleChoices.OWNER)]
        )
        core_factories.DocumentFactory(
            title="Thalès", users=[(user, RoleChoices.OWNER)]
        )
        client = _set_deep_link_session(APIClient(), user, platform)

        response = client.get(self._url("title=theoreme"))

        titles = [item["title"] for item in response.data["results"]]
        assert titles == ["Théorème de Pythagore"]

    def test_most_recently_updated_first_and_paginated(self, make_platform):
        """
        The list is ordered like the "recent" list of Docs and comes in
        pages, so a teacher with many documents can load more of them.
        """
        platform = make_platform()
        user = core_factories.UserFactory()
        documents = [
            core_factories.DocumentFactory(
                title=f"Course {i}", users=[(user, RoleChoices.OWNER)]
            )
            for i in range(3)
        ]
        documents[0].save()  # the most recently updated
        client = _set_deep_link_session(APIClient(), user, platform)

        first = client.get(self._url("page_size=2")).data
        second = client.get(self._url("page_size=2&page=2")).data

        assert first["count"] == 3
        assert [item["title"] for item in first["results"]] == [
            "Course 0",
            "Course 2",
        ]
        assert first["next"]
        assert [item["title"] for item in second["results"]] == ["Course 1"]
        assert second["next"] is None

    def test_documents_are_serialized_like_the_document_list(self, make_platform):
        """Each result carries what the document list of Docs displays."""
        platform = make_platform()
        user = core_factories.UserFactory()
        core_factories.DocumentFactory(
            title="Course", link_reach="public", users=[(user, RoleChoices.OWNER)]
        )
        client = _set_deep_link_session(APIClient(), user, platform)

        item = client.get(self._url()).data["results"][0]

        assert item["title"] == "Course"
        assert item["link_reach"] == "public"
        assert item["user_role"] == RoleChoices.OWNER
        assert item["is_favorite"] is False
        for field in ("id", "updated_at", "abilities", "nb_accesses_direct"):
            assert field in item

    def test_ghost_user_gets_an_empty_list(self, make_platform):
        """Ghost user gets an empty list."""
        platform = make_platform()
        ghost = _make_ghost(platform)
        # A document exists, but ghosts own nothing by construction.
        core_factories.DocumentFactory(title="Someone's root")
        client = _set_deep_link_session(APIClient(), ghost, platform)

        response = client.get(self._url())

        assert response.status_code == 200
        assert response.data["results"] == []
        assert response.data["count"] == 0

    def test_excludes_soft_deleted_documents(self, make_platform):
        """Excludes soft deleted documents."""
        platform = make_platform()
        user = core_factories.UserFactory()
        document = core_factories.DocumentFactory(
            title="Deleted root", users=[(user, RoleChoices.OWNER)]
        )
        document.soft_delete()
        client = _set_deep_link_session(APIClient(), user, platform)

        response = client.get(self._url())

        assert response.data["results"] == []


class TestDeepLinkCreateView:
    """``POST /api/v1.0/lti/deep-link/``: create / use / duplicate."""

    def _url(self):
        """Url."""
        return reverse("lti:deep-link")

    def _verify_response_jwt(self, response, platform):
        """
        Decode+verify the response JWT and return its one content item.

        ``resolved`` is ``{document_id, mode}``: the document id is parsed
        from the item's ``url`` and the mode is read off the pending
        :class:`~lti.models.LtiLink` row the selection just recorded.
        """
        assert response.status_code == 200
        decoded = jwt.decode(
            response.data["jwt"],
            key=_tool_public_key(),
            algorithms=["RS256"],
            audience=platform.issuer,
        )
        content_items = decoded[
            "https://purl.imsglobal.org/spec/lti-dl/claim/content_items"
        ]
        assert len(content_items) == 1
        item = content_items[0]
        match = re.search(r"/docs/(?P<id>[0-9a-f-]{36})/?$", item["url"])
        assert match, item["url"]
        document_id = match.group("id")
        link = LtiLink.objects.get(
            platform_key=platform.key,
            document_id=document_id,
            resource_link_id__isnull=True,
        )
        return item, {"document_id": document_id, "mode": link.mode}

    def test_requires_an_active_deep_link_session(self, make_platform):
        """Requires an active deep link session."""
        make_platform()
        user = core_factories.UserFactory()
        client = APIClient()
        client.force_login(user)

        response = client.post(self._url(), {"action": "create"}, format="json")

        assert response.status_code == 403

    def test_create_action_creates_a_new_document_owned_by_the_user(
        self, make_platform
    ):
        """Create action creates a new document owned by the user."""
        platform = make_platform()
        user = core_factories.UserFactory()
        client = _set_deep_link_session(APIClient(), user, platform)

        response = client.post(
            self._url(),
            {"action": "create", "title": "New activity", "mode": "collaborative"},
            format="json",
        )

        item, resolved = self._verify_response_jwt(response, platform)
        assert item["title"] == "New activity"
        assert resolved["mode"] == "collaborative"

        document = Document.objects.get(pk=resolved["document_id"])
        assert (document.depth, document.title, document.creator) == (
            1,
            "New activity",
            user,
        )
        access = DocumentAccess.objects.get(document=document, user=user)
        assert access.role == RoleChoices.OWNER

    def test_create_action_defaults_title_to_the_platform_name_when_blank(
        self, make_platform
    ):
        """Create action defaults title to the platform name when blank."""
        platform = make_platform(name="Awesome LMS")
        user = core_factories.UserFactory()
        client = _set_deep_link_session(APIClient(), user, platform)

        response = client.post(self._url(), {"action": "create"}, format="json")

        item, _resolved = self._verify_response_jwt(response, platform)
        assert item["title"] == "Awesome LMS"

    def test_create_action_for_ghost_without_service_account_is_refused(
        self, make_platform
    ):
        """Create action for ghost without service account is refused."""
        platform = make_platform(service_account_email="")
        ghost = _make_ghost(platform)
        client = _set_deep_link_session(APIClient(), ghost, platform)

        response = client.post(
            self._url(), {"action": "create", "title": "X"}, format="json"
        )

        assert response.status_code == 403

    def test_create_action_for_ghost_with_service_account_is_owned_by_the_service_account(
        self, make_platform
    ):
        """Create action for ghost with service account is owned by the service account."""
        service_account = core_factories.UserFactory(email="svc@example.com")
        platform = make_platform(service_account_email="svc@example.com")
        ghost = _make_ghost(platform)
        client = _set_deep_link_session(APIClient(), ghost, platform)

        response = client.post(
            self._url(), {"action": "create", "title": "X"}, format="json"
        )

        _item, resolved = self._verify_response_jwt(response, platform)

        document = Document.objects.get(pk=resolved["document_id"])
        accesses = DocumentAccess.objects.filter(document=document)
        assert set(accesses.values_list("user_id", flat=True)) == {service_account.id}

    def test_use_action_returns_the_chosen_owned_document_without_duplicating(
        self, make_platform
    ):
        """Use action returns the chosen owned document without duplicating."""
        platform = make_platform()
        user = core_factories.UserFactory()
        document = core_factories.DocumentFactory(
            title="Existing", users=[(user, RoleChoices.OWNER)]
        )
        client = _set_deep_link_session(APIClient(), user, platform)

        before_count = Document.objects.count()
        response = client.post(
            self._url(),
            {"action": "use", "document_id": str(document.id)},
            format="json",
        )

        item, resolved = self._verify_response_jwt(response, platform)
        assert resolved["document_id"] == str(document.id)
        assert item["title"] == "Existing"
        assert Document.objects.count() == before_count

    def test_use_action_refused_for_a_document_the_user_does_not_own(
        self, make_platform
    ):
        """Use action refused for a document the user does not own."""
        platform = make_platform()
        user = core_factories.UserFactory()
        other_document = core_factories.DocumentFactory(title="Not mine")
        client = _set_deep_link_session(APIClient(), user, platform)

        response = client.post(
            self._url(),
            {"action": "use", "document_id": str(other_document.id)},
            format="json",
        )

        assert response.status_code in (400, 403)

    def test_use_action_requires_a_document_id(self, make_platform):
        """Use action requires a document id."""
        platform = make_platform()
        user = core_factories.UserFactory()
        client = _set_deep_link_session(APIClient(), user, platform)

        response = client.post(self._url(), {"action": "use"}, format="json")

        assert response.status_code == 400

    def test_use_action_refused_for_ghost_user(self, make_platform):
        """Use action refused for ghost user."""
        platform = make_platform()
        ghost = _make_ghost(platform)
        document = core_factories.DocumentFactory(title="Some root")
        client = _set_deep_link_session(APIClient(), ghost, platform)

        response = client.post(
            self._url(),
            {"action": "use", "document_id": str(document.id)},
            format="json",
        )

        assert response.status_code == 403

    @pytest.mark.parametrize("action", ["use", "duplicate"])
    def test_use_and_duplicate_refuse_an_unknown_document(self, make_platform, action):
        """A document id that does not exist is a validation error."""
        platform = make_platform()
        client = _set_deep_link_session(
            APIClient(), core_factories.UserFactory(), platform
        )

        response = client.post(
            self._url(),
            {"action": action, "document_id": str(uuid.uuid4())},
            format="json",
        )

        assert response.status_code == 400
        assert "document_id" in response.json()

    def test_duplicate_action_makes_the_service_account_an_owner_too(
        self, make_platform, settings
    ):
        """
        The platform keeps the copy after the instructor is gone: its
        service account owns the duplicate next to the instructor.
        """
        settings.DUPLICATE_CHILDREN_FEATURE_ENABLED = True
        service = core_factories.UserFactory(email="svc@example.com")
        platform = make_platform(service_account_email="svc@example.com")
        user = core_factories.UserFactory()
        source = core_factories.DocumentFactory(users=[(user, RoleChoices.OWNER)])
        client = _set_deep_link_session(APIClient(), user, platform)

        response = client.post(
            self._url(),
            {"action": "duplicate", "document_id": str(source.id)},
            format="json",
        )

        _item, resolved = self._verify_response_jwt(response, platform)
        duplicated = Document.objects.get(pk=resolved["document_id"])
        roles = dict(
            DocumentAccess.objects.filter(document=duplicated).values_list(
                "user_id", "role"
            )
        )
        assert roles == {user.id: RoleChoices.OWNER, service.id: RoleChoices.OWNER}

    def test_duplicate_action_copies_with_descendants_and_no_accesses(
        self, make_platform, settings
    ):
        """Duplicate action copies with descendants and no accesses."""
        settings.DUPLICATE_CHILDREN_FEATURE_ENABLED = True
        platform = make_platform()
        user = core_factories.UserFactory()
        source = core_factories.DocumentFactory(
            title="Source", users=[(user, RoleChoices.OWNER)]
        )
        core_factories.DocumentFactory(title="A child", parent=source)
        other_user = core_factories.UserFactory()
        core_factories.UserDocumentAccessFactory(
            document=source, user=other_user, role=RoleChoices.READER
        )
        client = _set_deep_link_session(APIClient(), user, platform)

        response = client.post(
            self._url(),
            {"action": "duplicate", "document_id": str(source.id)},
            format="json",
        )

        _item, resolved = self._verify_response_jwt(response, platform)

        duplicated = Document.objects.get(pk=resolved["document_id"])
        assert duplicated.id != source.id
        assert duplicated.duplicated_from_id == source.id
        # with_descendants=True: the child was duplicated too.
        assert duplicated.get_children().count() == 1
        # with_accesses=False: only the caller ends up with access, the
        # reader from the source document is not carried over.
        accesses = DocumentAccess.objects.filter(document=duplicated)
        assert set(accesses.values_list("user_id", flat=True)) == {user.id}

    def test_duplicate_action_refused_for_ghost_without_service_account(
        self, make_platform
    ):
        """Duplicate action refused for ghost without service account."""
        platform = make_platform(service_account_email="")
        ghost = _make_ghost(platform)
        source = core_factories.DocumentFactory(title="Source")
        client = _set_deep_link_session(APIClient(), ghost, platform)

        response = client.post(
            self._url(),
            {"action": "duplicate", "document_id": str(source.id)},
            format="json",
        )

        # A ghost is refused by the ownership check before the service
        # account is even considered (ghosts own nothing).
        assert response.status_code == 403

    def test_duplicate_action_refused_for_ghost_even_with_service_account(
        self, make_platform
    ):
        """
        A ghost can never use or duplicate an existing document, so it can
        never become the owner of a duplicate, even when a service account is
        configured (ghosts can only create).
        """
        core_factories.UserFactory(email="svc@example.com")
        platform = make_platform(service_account_email="svc@example.com")
        ghost = _make_ghost(platform)
        source = core_factories.DocumentFactory(title="Source")
        client = _set_deep_link_session(APIClient(), ghost, platform)
        documents_before = Document.objects.count()

        response = client.post(
            self._url(),
            {"action": "duplicate", "document_id": str(source.id)},
            format="json",
        )

        assert response.status_code == 403
        assert Document.objects.count() == documents_before
        assert not DocumentAccess.objects.filter(user=ghost).exists()

    def test_invalid_action_is_rejected(self, make_platform):
        """Invalid action is rejected."""
        platform = make_platform()
        user = core_factories.UserFactory()
        client = _set_deep_link_session(APIClient(), user, platform)

        response = client.post(self._url(), {"action": "delete"}, format="json")

        assert response.status_code == 400

    def test_unknown_platform_key_is_refused(self, make_platform):
        """Unknown platform key is refused."""
        platform = make_platform()
        user = core_factories.UserFactory()
        client = _set_deep_link_session(APIClient(), user, platform)
        # Corrupt the stored platform_key after the session was set, as if
        # the platform had since been removed from LTI_PLATFORMS.
        session = client.session
        session[DEEP_LINK_SESSION_KEY]["platform_key"] = "no-such-platform"
        session.save()

        response = client.post(
            self._url(), {"action": "create", "title": "X"}, format="json"
        )

        assert response.status_code == 403

    def test_full_pending_row_content_for_each_action(self, make_platform, settings):
        """
        Every deep-link action (create/use/duplicate) records a pending
        ``LtiLink`` with the full expected field content:
        platform_key, deployment_id, mode, source=deep_link, created_by,
        no resource_link_id.
        """
        settings.DUPLICATE_CHILDREN_FEATURE_ENABLED = True
        platform = make_platform()
        user = core_factories.UserFactory()
        source = core_factories.DocumentFactory(
            title="Source", users=[(user, RoleChoices.OWNER)]
        )

        actions = [
            (
                {"action": "create", "title": "New", "mode": "handout"},
                "create",
                "handout",
            ),
            (
                {
                    "action": "use",
                    "document_id": str(source.id),
                    "mode": "collaborative",
                },
                "use",
                "collaborative",
            ),
            (
                {
                    "action": "duplicate",
                    "document_id": str(source.id),
                    "mode": "handout",
                },
                "duplicate",
                "handout",
            ),
        ]

        for payload, _action, mode in actions:
            client = _set_deep_link_session(APIClient(), user, platform)
            response = client.post(self._url(), payload, format="json")
            _item, resolved = self._verify_response_jwt(response, platform)

            pending = LtiLink.objects.get(
                platform_key=platform.key,
                deployment_id="deployment-1",
                document_id=resolved["document_id"],
                resource_link_id__isnull=True,
                created_by=user,
            )
            assert pending.is_pending
            assert pending.mode == mode
            assert pending.source == "deep_link"
            assert pending.created_by_id == user.id
            # A fresh deep-link selection replaces the previous pending row;
            # at any time only the latest selection survives.
            assert (
                LtiLink.objects.filter(
                    platform_key=platform.key,
                    deployment_id="deployment-1",
                    resource_link_id__isnull=True,
                    created_by=user,
                ).count()
                == 1
            )

    def test_ghost_pending_row_has_full_field_content(self, make_platform):
        """
        A ghost user's deep-link create also records a well-formed pending
        row: source=deep_link, created_by=the ghost, with the
        chosen mode.
        """
        core_factories.UserFactory(email="svc@example.com")
        platform = make_platform(service_account_email="svc@example.com")
        ghost = _make_ghost(platform)
        client = _set_deep_link_session(APIClient(), ghost, platform)

        response = client.post(
            self._url(),
            {"action": "create", "title": "X", "mode": "handout"},
            format="json",
        )
        _item, resolved = self._verify_response_jwt(response, platform)

        document = Document.objects.get(pk=resolved["document_id"])
        pending = LtiLink.objects.get(
            platform_key=platform.key,
            deployment_id="deployment-1",
            document=document,
            resource_link_id__isnull=True,
            created_by=ghost,
        )
        assert pending.is_pending
        assert pending.mode == "handout"
        assert pending.source == "deep_link"
        assert pending.created_by_id == ghost.id


class TestDeepLinkEndToEnd:
    """
    End-to-end: deep-link selection then a resource-link launch.

    Exercises the flow across the two surfaces that the individual unit
    tests exercise separately: an instructor selecting an activity through the
    deep-link API records a pending :class:`~lti.models.LtiLink`; the activity's
    first resource-link launch then consumes it (resolving to the selected
    document with the selected mode), or -- when a different, non-instructor
    user launches first -- serves the "waiting for your instructor" page and
    leaves the pending row untouched.
    """

    def _document_id_from_response(self, response, platform):
        """Decode the deep-link response JWT and return the item document id."""
        decoded = jwt.decode(
            response.data["jwt"],
            key=_tool_public_key(),
            algorithms=["RS256"],
            audience=platform.issuer,
        )
        content_items = decoded[
            "https://purl.imsglobal.org/spec/lti-dl/claim/content_items"
        ]
        assert len(content_items) == 1
        item = content_items[0]
        match = re.search(r"/docs/(?P<id>[0-9a-f-]{36})/?$", item["url"])
        assert match, item["url"]
        return match.group("id")

    def _launch_activity(  # noqa: PLR0913  # pylint: disable=too-many-arguments
        self,
        client,
        platform,
        *,
        user,
        document_id,
        lti_role,
        nonce="e2e-nonce",
        state="e2e-state",
        sub="lms-sub-1",
    ):
        """
        POST a signed resource-link launch resolving ``user`` on ``document_id``.

        Mocks ``identity.resolve_user`` to return ``user`` so the test controls
        which Docs account the launch attaches -- the same pattern
        ``test_launch.py`` uses for its happy-path launches. The id_token
        carries a ``target_link_uri`` naming the document on Docs' own origin
        (the test client host), so the launch resolution finds the pending row.
        """
        jwks = _mock_platform_jwks(platform)
        _prime_launch(nonce=nonce, state=state)
        token = fixtures.build_id_token(
            issuer=platform.issuer,
            audience=platform.client_id,
            nonce=nonce,
            deployment_id="deployment-1",
            lti_role=lti_role,
            sub=sub,
            **{
                "https://purl.imsglobal.org/spec/lti/claim/target_link_uri": (
                    f"http://testserver/docs/{document_id}/"
                ),
                "https://purl.imsglobal.org/spec/lti/claim/context": {
                    "id": "context-1",
                    "title": "My course",
                },
                "https://purl.imsglobal.org/spec/lti/claim/resource_link": {
                    "id": "resource-link-1",
                    "title": "My activity",
                },
            },
        )
        patch = mock.patch("lti.services.identity.resolve_user", return_value=user)
        with jwks, patch:
            return _launch_request(client, token, state=state)

    def test_instructor_deep_link_then_first_launch_completes_the_row(
        self, client, make_platform
    ):
        """
        Instructor deep-link create, then their first resource-link launch,
        completes the pending row.
        """
        platform = make_platform(deployment_ids=["deployment-1"])
        instructor = core_factories.UserFactory()

        # 1. The instructor selects an activity through the deep-link API.
        dl_client = _set_deep_link_session(APIClient(), instructor, platform)
        response = dl_client.post(
            reverse("lti:deep-link"),
            {"action": "create", "title": "New activity", "mode": "handout"},
            format="json",
        )
        assert response.status_code == 200
        document_id = self._document_id_from_response(response, platform)

        pending = LtiLink.objects.get(
            platform_key=platform.key,
            deployment_id="deployment-1",
            document_id=document_id,
            resource_link_id__isnull=True,
            created_by=instructor,
        )
        assert pending.is_pending
        assert pending.mode == "handout"
        assert pending.source == "deep_link"

        # 2. The same instructor launches the activity (targeting the original
        # Docs URL recorded as the content-item ``url``).
        launch_response = self._launch_activity(
            client,
            platform,
            user=instructor,
            document_id=document_id,
            lti_role=INSTRUCTOR_ROLE,
        )

        # The launch succeeds and redirects to the launched document.
        assert launch_response.status_code == 302
        assert f"&next=/docs/{document_id}/" in launch_response.url

        # The pending row is consumed: it now carries the LMS resource_link_id
        # and the selected mode.
        link = LtiLink.objects.get(
            platform_key=platform.key,
            deployment_id="deployment-1",
            resource_link_id="resource-link-1",
        )
        assert str(link.document_id) == document_id
        assert link.mode == "handout"
        assert link.source == "deep_link"
        assert (link.context_id, link.context_title, link.resource_link_title) == (
            "context-1",
            "My course",
            "My activity",
        )
        assert link.created_by_id == instructor.id
        assert not link.is_pending
        # The launch attached the LTI session context to the requesting client.
        assert "lti_context" in client.session
        assert client.session["lti_context"]["link_id"] == str(link.id)

    def test_learner_launching_instructors_pending_row_gets_waiting_page(
        self, client, make_platform
    ):
        """
        A learner launching an activity whose instructor has not yet opened
        it is sent to the "waiting for your instructor" plugin page; the
        pending row is left pending for the instructor to activate.
        """
        platform = make_platform(deployment_ids=["deployment-1"])
        instructor = core_factories.UserFactory()

        # 1. The instructor deep-link selects an activity (a pending row).
        dl_client = _set_deep_link_session(APIClient(), instructor, platform)
        response = dl_client.post(
            reverse("lti:deep-link"),
            {"action": "create", "title": "New activity", "mode": "collaborative"},
            format="json",
        )
        assert response.status_code == 200
        document_id = self._document_id_from_response(response, platform)

        pending = LtiLink.objects.get(
            platform_key=platform.key,
            document_id=document_id,
            resource_link_id__isnull=True,
            created_by=instructor,
        )
        assert pending.is_pending
        assert pending.mode == "collaborative"

        # 2. A learner launches first -- a different, non-instructor account.
        learner = core_factories.UserFactory()
        launch_response = self._launch_activity(
            client,
            platform,
            user=learner,
            document_id=document_id,
            lti_role=fixtures.LEARNER_ROLE,
            nonce="learner-nonce",
            state="learner-state",
            sub="learner-lms-sub",
        )

        # The learner is sent to the frameable "waiting" plugin page (303),
        # not the document, and is not attached an LTI session.
        assert launch_response.status_code == 303
        assert launch_response.url == "/apps/lti/waiting/"
        assert "lti_context" not in client.session

        # The pending row survives untouched: it is still pending, still bound
        # to the instructor who selected it.
        pending.refresh_from_db()
        assert pending.resource_link_id is None
        assert pending.is_pending
        assert pending.created_by_id == instructor.id

    def test_instructor_pending_row_persists_until_their_own_launch(
        self, client, make_platform
    ):
        """
        The pending row created by a deep-link selection is not completed
        by another instructor's launch either -- only by the selecting
        instructor's own first launch.
        """
        platform = make_platform(deployment_ids=["deployment-1"])
        selecting_instructor = core_factories.UserFactory()
        other_instructor = core_factories.UserFactory()

        # 1. One instructor deep-link selects an activity.
        dl_client = _set_deep_link_session(APIClient(), selecting_instructor, platform)
        response = dl_client.post(
            reverse("lti:deep-link"),
            {"action": "create", "title": "Course 101", "mode": "handout"},
            format="json",
        )
        assert response.status_code == 200
        document_id = self._document_id_from_response(response, platform)

        # 2. A different instructor launches first -- their pending-row author
        # check (created_by match) fails, so they fall to the refused branch.
        launch_response = self._launch_activity(
            client,
            platform,
            user=other_instructor,
            document_id=document_id,
            lti_role=INSTRUCTOR_ROLE,
            nonce="other-instructor-nonce",
            state="other-instructor-state",
            sub="other-lms-sub",
        )
        # A non-owner matched instructor with no usable row is refused.
        assert launch_response.status_code == 303
        assert launch_response.url == "/apps/lti/error/?reason=activation-refused"

        # The pending row is untouched: still pending, still bound to the
        # selecting instructor.
        pending = LtiLink.objects.get(
            platform_key=platform.key,
            deployment_id="deployment-1",
            document_id=document_id,
            resource_link_id__isnull=True,
            created_by=selecting_instructor,
        )
        assert pending.is_pending
