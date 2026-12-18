"""
Tests of the activation endpoint.

The launch of a pasted Docs URL by a matched owner/administrator instructor
issues an activation token. ``POST activate/`` is a JSON API that consumes
that single-use token (``activity.activate``), re-checks the rights, creates
or re-points the ``LtiLink`` and finishes the launch like a normal one,
returning the document URL the launch finishes on.
"""

import json
from unittest import mock
from urllib.parse import parse_qs, urlparse

from django.core.cache import cache
from django.core.exceptions import ValidationError
from django.test import RequestFactory
from django.urls import reverse

import pytest
import responses

from core import embedding
from core import factories as core_factories
from core.tests.utils.jwt_helper import build_jwks

from lti.models import LtiLink
from lti.platforms import get_platform_provider
from lti.services import activity as activity_service
from lti.services.launch import (
    CLAIM_LAUNCH_PRESENTATION,
    NONCE_CACHE_PREFIX,
    NONCE_CACHE_TTL,
    STATE_CACHE_PREFIX,
    STATE_CACHE_TTL,
)
from lti.tests import fixtures
from lti.views import LAUNCH_LANGUAGE_SESSION_KEY

pytestmark = pytest.mark.django_db

INSTRUCTOR_ROLE = "http://purl.imsglobal.org/vocab/lis/v2/membership#Instructor"
_TARGET_CLAIM = "https://purl.imsglobal.org/spec/lti/claim/target_link_uri"


def _mapped_activation(client, make_platform, *, document, user, locale):
    """Activate a pasted-URL launch carrying ``locale``, end to end."""
    platform = make_platform(deployment_ids=["deployment-1"])
    cache.clear()
    nonce = "a-valid-nonce"
    state = "a-valid-state"
    cache.set(f"{NONCE_CACHE_PREFIX}{nonce}", nonce, NONCE_CACHE_TTL)
    cache.set(f"{STATE_CACHE_PREFIX}{state}", state, STATE_CACHE_TTL)
    jwks = responses.RequestsMock(assert_all_requests_are_fired=False)
    jwks.add(responses.GET, platform.jwks_url, json=build_jwks(fixtures.PUBLIC_KEY))
    extra = {} if locale is None else {CLAIM_LAUNCH_PRESENTATION: {"locale": locale}}
    token = fixtures.build_id_token(
        issuer=platform.issuer,
        audience=platform.client_id,
        nonce=nonce,
        deployment_id="deployment-1",
        lti_role=INSTRUCTOR_ROLE,
        **{_TARGET_CLAIM: f"https://testserver/docs/{document.pk}/"},
        **extra,
    )
    patch = mock.patch("lti.services.identity.resolve_user", return_value=user)
    with jwks, patch:
        response = client.post(
            reverse("lti:launch"), {"state": state, "id_token": token}
        )
    assert response.status_code == 303
    token = parse_qs(urlparse(response.url).fragment)["token"][0]
    response = _activate_post(
        client, token, "handout", HTTP_SEC_FETCH_SITE="same-origin"
    )
    assert response.status_code == 200
    return client


def test_pasted_url_with_mapped_locale_opens_embedded_session_in_that_language(
    client, make_platform
):
    """
    A pasted-URL launch in a mapped locale ends, once activated, with the
    embedded session in that language, and the stored value is consumed so it
    does not leak to an unrelated launch.
    """
    user = core_factories.UserFactory(language="fr-fr")
    document = core_factories.DocumentFactory(users=[(user, "owner")])

    client = _mapped_activation(
        client, make_platform, document=document, user=user, locale="de"
    )

    embedded = client.session[embedding.EMBEDDED_SESSION_KEY]
    assert embedded["language"] == "de-de"
    assert LAUNCH_LANGUAGE_SESSION_KEY not in client.session
    user.refresh_from_db()
    assert user.language == "fr-fr"


def test_pasted_url_without_mapped_locale_opens_embedded_session_without_language(
    client, make_platform
):
    """
    A pasted-URL launch with no mapped locale ends, once activated, with no
    language stored in the embedded session.
    """
    user = core_factories.UserFactory(language="fr-fr")
    document = core_factories.DocumentFactory(users=[(user, "owner")])

    client = _mapped_activation(
        client, make_platform, document=document, user=user, locale=None
    )

    embedded = client.session[embedding.EMBEDDED_SESSION_KEY]
    assert "language" not in embedded


def _screen_token(platform, user, document):
    """Run the launch resolution and return the activation token it issues."""
    request = RequestFactory().post(
        "/api/v1.0/lti/launch/", SERVER_NAME="docs.example.com"
    )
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
        _TARGET_CLAIM: f"https://docs.example.com/docs/{document.pk}/",
    }
    outcome = activity_service.resolve_resource_link_activity(
        request, claims, platform, user
    )
    assert outcome["status"] == "activation"
    return outcome["token"]


@pytest.fixture(name="owner_setup")
def owner_setup_fixture(make_platform):
    """A platform, an owner instructor and a document, plus a fresh token."""
    platform = make_platform(deployment_ids=["deployment-1"])
    user = core_factories.UserFactory()
    document = core_factories.DocumentFactory(users=[(user, "owner")])
    token = _screen_token(platform, user, document)
    return platform, user, document, token


def test_activate_creates_the_link_with_the_chosen_mode(owner_setup):
    """
    Activating creates the completed row with the chosen mode, ``url``
    source and the activating instructor, and refreshes the titles.
    """
    platform, user, document, token = owner_setup

    result = activity_service.activate(
        token, "handout", platform_provider=get_platform_provider()
    )

    assert result["user"] == user
    assert result["platform"].key == platform.key
    assert result["lti_role"] == INSTRUCTOR_ROLE
    link = LtiLink.objects.get()
    assert result["link"] == link
    assert link.document == document
    assert link.mode == "handout"
    assert link.source == "url"
    assert link.created_by == user
    assert link.resource_link_id == "resource-link-1"
    assert link.context_id == "context-1"
    assert link.context_title == "My course"
    assert link.resource_link_title == "My activity"
    assert link.last_launch_at is not None


def test_activate_token_is_single_use(owner_setup):
    """A token cannot be consumed twice."""
    _platform, _user, _document, token = owner_setup
    provider = get_platform_provider()

    assert activity_service.activate(token, "handout", platform_provider=provider)
    assert (
        activity_service.activate(token, "collaborative", platform_provider=provider)
        is None
    )
    assert LtiLink.objects.count() == 1


def test_activate_unknown_or_expired_token_is_refused(owner_setup):
    """
    An unknown token, and a token dropped from the cache (expiry), are
    refused and create nothing.
    """
    _platform, _user, _document, token = owner_setup
    provider = get_platform_provider()

    assert (
        activity_service.activate("nope", "handout", platform_provider=provider) is None
    )
    cache.delete(f"{activity_service.ACTIVATION_TOKEN_PREFIX}{token}")
    assert (
        activity_service.activate(token, "handout", platform_provider=provider) is None
    )
    assert not LtiLink.objects.exists()


@pytest.mark.parametrize("mode", [None, "", "owner", "HANDOUT", "individual"])
def test_activate_invalid_mode_is_refused(owner_setup, mode):
    """Only ``collaborative`` and ``handout`` are valid modes."""
    _platform, _user, _document, token = owner_setup

    assert (
        activity_service.activate(
            token, mode, platform_provider=get_platform_provider()
        )
        is None
    )
    assert not LtiLink.objects.exists()


def test_activate_rechecks_the_rights(owner_setup):
    """
    If the instructor lost the owner role since the screen was rendered,
    the activation is refused.
    """
    _platform, user, document, token = owner_setup
    document.accesses.filter(user=user).delete()

    assert (
        activity_service.activate(
            token, "handout", platform_provider=get_platform_provider()
        )
        is None
    )
    assert not LtiLink.objects.exists()


def test_activate_refused_when_the_document_was_deleted(owner_setup):
    """A document deleted since the screen was rendered cannot be activated."""
    _platform, _user, document, token = owner_setup
    document.soft_delete()

    assert (
        activity_service.activate(
            token, "handout", platform_provider=get_platform_provider()
        )
        is None
    )
    assert not LtiLink.objects.exists()


def test_activate_refused_when_the_platform_was_removed(owner_setup, settings):
    """
    A platform removed from the provider since the screen was rendered
    cannot be activated.
    """
    _platform, _user, _document, token = owner_setup
    settings.LTI_PLATFORMS = "[]"

    assert (
        activity_service.activate(
            token, "handout", platform_provider=get_platform_provider()
        )
        is None
    )
    assert not LtiLink.objects.exists()


def test_activate_refused_when_the_user_was_deleted(owner_setup):
    """
    The activation token is bound to the user who saw the screen: if that
    user row is deleted before the POST, the activation is refused and nothing
    is created (a token must never be usable once its target user is gone).
    """
    _platform, user, _document, token = owner_setup
    user.delete()

    assert (
        activity_service.activate(
            token, "handout", platform_provider=get_platform_provider()
        )
        is None
    )
    assert not LtiLink.objects.exists()


def test_activate_refused_when_the_user_was_deactivated(owner_setup):
    """A user deactivated since the activation screen was rendered cannot activate."""
    _platform, user, _document, token = owner_setup
    user.is_active = False
    user.save(update_fields=["is_active"])

    assert (
        activity_service.activate(
            token, "handout", platform_provider=get_platform_provider()
        )
        is None
    )
    assert not LtiLink.objects.exists()


def test_activate_refused_when_existing_link_is_inactive(make_platform, caplog):
    """
    An activation token cannot re-point an activity link switched off by an
    admin, and logs ``LINK_INACTIVE`` so administrators can diagnose it.
    """
    platform = make_platform(deployment_ids=["deployment-1"])
    user = core_factories.UserFactory()
    old_document = core_factories.DocumentFactory(users=[(user, "owner")])
    new_document = core_factories.DocumentFactory(users=[(user, "owner")])
    token = _screen_token(platform, user, old_document)
    activity_service.activate(
        token, "collaborative", platform_provider=get_platform_provider()
    )

    token = _screen_token(platform, user, new_document)
    link = LtiLink.objects.get()
    link.is_active = False
    link.save(update_fields=["is_active"])

    with caplog.at_level("WARNING", logger="lti.services.logging"):
        assert (
            activity_service.activate(
                token, "handout", platform_provider=get_platform_provider()
            )
            is None
        )
    link.refresh_from_db()
    assert link.document == old_document
    assert not link.is_active
    assert "LINK_INACTIVE" in caplog.text


def test_activate_recovers_from_concurrent_validation_error_and_checks_is_active(
    make_platform, caplog
):
    """
    Concurrent first activations colliding in ``BaseModel.full_clean()``
    recover the winning row and still refuse it if an admin switched it off.
    """
    platform = make_platform(deployment_ids=["deployment-1"])
    user = core_factories.UserFactory()
    document = core_factories.DocumentFactory(users=[(user, "owner")])
    token = _screen_token(platform, user, document)
    switched_off = LtiLink.objects.create(
        platform_key=platform.key,
        deployment_id="deployment-1",
        resource_link_id="resource-link-1",
        document=document,
        mode="collaborative",
        source="url",
        created_by=user,
        is_active=False,
    )
    assert switched_off.pk

    real_qs = LtiLink.objects.select_for_update()
    with (
        mock.patch.object(
            type(real_qs), "get_or_create", side_effect=ValidationError("duplicate")
        ) as mock_goc,
        caplog.at_level("WARNING", logger="lti.services.logging"),
    ):
        result = activity_service.activate(
            token, "handout", platform_provider=get_platform_provider()
        )

    mock_goc.assert_called_once()
    assert result is None
    assert "LINK_INACTIVE" in caplog.text
    switched_off.refresh_from_db()
    assert switched_off.mode == "collaborative"


def test_consume_activation_token_requires_atomic_delete(owner_setup):
    """A concurrent caller whose ``cache.delete`` loses the race gets ``None``."""
    _platform, _user, _document, token = owner_setup
    with mock.patch.object(activity_service.cache, "delete", return_value=False):
        assert activity_service.consume_activation_token(token) is None


def test_activate_administrator_is_accepted(make_platform):
    """An administrator (not only an owner) can activate."""
    platform = make_platform(deployment_ids=["deployment-1"])
    user = core_factories.UserFactory()
    document = core_factories.DocumentFactory(users=[(user, "administrator")])
    token = _screen_token(platform, user, document)

    result = activity_service.activate(
        token, "collaborative", platform_provider=get_platform_provider()
    )

    assert result["link"].mode == "collaborative"


def test_activate_re_points_an_existing_row(make_platform):
    """
    The activation of an activity that already has a row re-points it
    instead of creating a second one.
    """
    platform = make_platform(deployment_ids=["deployment-1"])
    user = core_factories.UserFactory()
    old_document = core_factories.DocumentFactory(users=[(user, "owner")])
    new_document = core_factories.DocumentFactory(users=[(user, "owner")])
    token = _screen_token(platform, user, old_document)
    activity_service.activate(
        token, "collaborative", platform_provider=get_platform_provider()
    )

    token = _screen_token(platform, user, new_document)
    activity_service.activate(
        token, "handout", platform_provider=get_platform_provider()
    )

    link = LtiLink.objects.get()
    assert link.document == new_document
    assert link.mode == "handout"


def _activate_post(client, token, mode, **extra):
    """POST the activation body as JSON, the way the plugin page does."""
    return client.post(
        reverse("lti:activate"),
        data=json.dumps({"token": token, "mode": mode}),
        content_type="application/json",
        **extra,
    )


def test_activate_view_finishes_the_launch(client, owner_setup):
    """
    ``POST activate/`` activates, logs the instructor in, opens the
    LTI session and returns the document URL to open.
    """
    platform, user, document, token = owner_setup

    response = _activate_post(client, token, "handout")

    assert response.status_code == 200
    assert set(response.json()) == {"redirect"}
    redirect_url = response.json()["redirect"]
    assert redirect_url.startswith("/embedded/enter/#code=")
    assert redirect_url.endswith(f"&next=/docs/{document.pk}/")
    link = LtiLink.objects.get()
    assert link.mode == "handout"
    assert client.session["_auth_user_id"] == str(user.pk)
    context = client.session["lti_context"]
    assert context["link_id"] == str(link.id)
    assert context["document_id"] == str(document.pk)
    assert context["platform_key"] == platform.key
    assert context["lti_role"] == INSTRUCTOR_ROLE


def test_activate_view_second_post_is_refused(client, owner_setup):
    """Replaying the same POST gets the "open the activity again" body."""
    _platform, _user, _document, token = owner_setup
    _activate_post(client, token, "handout")

    response = _activate_post(client, token, "collaborative")

    assert response.status_code == 400
    assert response.json() == {"reason": "activation-invalid"}
    assert LtiLink.objects.get().mode == "handout"


@pytest.mark.parametrize(
    "data", [{}, {"mode": "handout"}, {"token": "nope", "mode": "handout"}]
)
def test_activate_view_without_a_valid_token_is_refused(client, data):
    """
    A missing or unknown token is refused with ``activation-invalid`` and no
    session is opened.
    """
    response = client.post(
        reverse("lti:activate"),
        data=json.dumps(data),
        content_type="application/json",
    )

    assert response.status_code == 400
    assert response.json() == {"reason": "activation-invalid"}
    assert "lti_context" not in client.session
    assert not LtiLink.objects.exists()


@pytest.mark.parametrize(
    "raw_body", [b"{not json", b"", b"[1, 2, 3]", b'"just a string"']
)
def test_activate_view_refuses_a_body_that_cannot_yield_a_token(
    client, owner_setup, raw_body
):
    """
    A body that is not a JSON object with a ``token`` (malformed JSON, an
    empty body, a JSON array or scalar) is refused with ``activation-invalid``
    and consumes nothing.
    """
    _platform, _user, _document, token = owner_setup

    response = client.post(
        reverse("lti:activate"),
        data=raw_body,
        content_type="application/json",
    )

    assert response.status_code == 400
    assert response.json() == {"reason": "activation-invalid"}
    assert "lti_context" not in client.session
    assert not LtiLink.objects.exists()
    assert activity_service.activate(
        token, "handout", platform_provider=get_platform_provider()
    )


def test_activate_view_invalid_mode_is_refused(client, owner_setup):
    """An invalid mode is refused: nothing is created, no session."""
    _platform, _user, _document, token = owner_setup

    response = _activate_post(client, token, "x")

    assert response.status_code == 400
    assert response.json() == {"reason": "activation-invalid"}
    assert "lti_context" not in client.session
    assert not LtiLink.objects.exists()


def test_activate_view_only_accepts_post(client):
    """The endpoint is POST-only."""
    assert client.get(reverse("lti:activate")).status_code == 405


@pytest.mark.parametrize("site", ["cross-site", "same-site"])
def test_activate_view_refuses_a_post_from_another_site(client, owner_setup, site):
    """
    Login CSRF: another site posting the attacker's own token would log the
    victim's browser in as the attacker. The browser marks such a POST, and a
    form cannot send JSON: both are refused before the token is consumed.
    """
    _platform, _user, _document, token = owner_setup

    response = _activate_post(client, token, "handout", HTTP_SEC_FETCH_SITE=site)

    assert response.status_code == 400
    assert response.json() == {"reason": "activation-invalid"}
    assert "_auth_user_id" not in client.session
    assert not LtiLink.objects.exists()
    response = client.post(reverse("lti:activate"), {"token": token, "mode": "handout"})
    assert response.status_code == 400
    assert not LtiLink.objects.exists()
    assert activity_service.activate(
        token, "handout", platform_provider=get_platform_provider()
    )


@pytest.mark.parametrize(
    "body",
    [
        {"mode": ["handout"]},
        {"mode": {"nested": "handout"}},
        {"token": ["not-a-string"], "mode": "handout"},
        {"token": {"nested": "t"}, "mode": "handout"},
        {"token": "\ud800", "mode": "handout"},
        {"token": "bad\x00tok", "mode": "handout"},
    ],
)
def test_activate_view_refuses_unhashable_mode_and_invalid_token_values(
    client, owner_setup, body
):
    """Non-string, surrogate, or NUL mode/token JSON values answer 400 rather than 500."""
    _platform, _user, _document, token = owner_setup
    payload = {"token": token, **body}

    response = client.post(
        reverse("lti:activate"),
        data=json.dumps(payload),
        content_type="application/json",
    )

    assert response.status_code == 400
    assert response.json() == {"reason": "activation-invalid"}
    assert not LtiLink.objects.exists()


def test_activate_view_accepts_the_screen_of_docs(client, owner_setup):
    """The activation screen is a Docs page: its POST is same-origin."""
    _platform, user, _document, token = owner_setup

    response = _activate_post(
        client, token, "handout", HTTP_SEC_FETCH_SITE="same-origin"
    )

    assert response.status_code == 200
    assert "redirect" in response.json()
    assert client.session["_auth_user_id"] == str(user.pk)
