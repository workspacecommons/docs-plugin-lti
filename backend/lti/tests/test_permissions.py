"""
API-level tests for ``lti.permissions.LtiPermission``.

Enumerates, against the real route table (``core/urls.py`` + the
``ExtraPermissionsMixin``-equipped viewsets in ``core/api/viewsets.py``),
every endpoint, which is either:

- **sharing refusal**: the sharing-management/ask-for-access viewsets,
  user search, and the document-listing/creation/link-configuration actions
  on ``DocumentViewSet``. These must 403 for *any* ``lti_context`` session,
  matched or ghost, and be unaffected for a normal session.
- **document confinement**: document detail/sub-document endpoints, which
  must 403 unless the target lies within the launched document's subtree
  (carried as ``document_id`` in the session context).

Also covers the ``media_auth`` subrequest's subtree check and the
``UserViewSet`` object-permission exception that lets an LTI session update
its own profile.
"""
# pylint: disable=too-many-lines

from io import BytesIO
from types import SimpleNamespace
from uuid import uuid4

from django.core.files.storage import default_storage
from django.db import transaction

import pytest
from rest_framework.test import APIClient

from core import factories as core_factories
from core.choices import RoleChoices
from core.enums import DocumentAttachmentStatus

from lti.enums import LtiLinkMode
from lti.factories import LtiLinkFactory
from lti.permissions import LtiPermission
from lti.services.roles import LtiContext, set_lti_context

pytestmark = pytest.mark.django_db

INSTRUCTOR_ROLE = "http://purl.imsglobal.org/vocab/lis/v2/membership#Instructor"
LEARNER_ROLE = "http://purl.imsglobal.org/vocab/lis/v2/membership#Learner"


def _login_with_lti_context(client, user, link, lti_role=INSTRUCTOR_ROLE):
    """
    Log a user in and attach a valid ``lti_context`` to their session.

    Session shape: ``{platform_key, link_id, document_id, lti_role,
    expires_at}`` (the mode lives on the link, not in the session). The
    resulting session is picked up end-to-end by the real
    ``LtiContextMiddleware`` on every subsequent request made with
    ``client``, exactly as a real launch would leave it.
    """
    client.force_login(user)
    session = client.session
    session["lti_context"] = {
        "platform_key": link.platform_key,
        "link_id": str(link.id),
        "document_id": str(link.document_id),
        "lti_role": lti_role,
        "expires_at": "",
    }
    session.save()
    return client


def _make_target(make_platform, document=None):
    """
    Create a completed ``LtiLink`` bound to a freshly registered platform.

    ``LtiPermission`` resolves the calling platform
    through the configured provider by ``platform_key`` and fails closed on
    an unknown key, so every test needs a matching registered platform. With
    the launched document comes from a completed ``LtiLink``.
    """
    platform = make_platform()
    if document is None:
        document = core_factories.DocumentFactory()
    return LtiLinkFactory(platform_key=platform.key, document=document)


@pytest.mark.parametrize(
    "url_path",
    ["accesses", "invitations", "ask-for-access"],
)
def test_sharing_management_endpoints_denied_for_lti_session(url_path, make_platform):
    """
    Accesses, invitations and ask-for-access are 403 for any LTI session,
    even for a request targeting the link's own document (in-subtree).
    """
    link = _make_target(make_platform)
    user = core_factories.UserFactory()
    client = _login_with_lti_context(APIClient(), user, link)

    response = client.get(f"/api/v1.0/documents/{link.document_id!s}/{url_path}/")

    assert response.status_code == 403


@pytest.mark.parametrize(
    "url_path",
    ["accesses", "invitations", "ask-for-access"],
)
def test_sharing_management_endpoints_unaffected_for_normal_session(url_path):
    """The same endpoints behave normally (200) for a non-LTI session."""
    document = core_factories.DocumentFactory()
    user = core_factories.UserFactory()
    core_factories.UserDocumentAccessFactory(document=document, user=user, role="owner")

    client = APIClient()
    client.force_login(user)

    response = client.get(f"/api/v1.0/documents/{document.id!s}/{url_path}/")

    assert response.status_code == 200


def test_sharing_refusal_also_denies_ghost_sessions(make_platform):
    """
    A ghost (unmatched) LTI session is denied exactly like a matched one:
    sharing refusal applies regardless of identity mode.
    """
    link = _make_target(make_platform)
    # A "ghost" user is just a plain core.User from the permission layer's
    # point of view -- it carries no DocumentAccess rows of its own.
    ghost = core_factories.UserFactory(email="")
    client = _login_with_lti_context(APIClient(), ghost, link, lti_role=LEARNER_ROLE)

    response = client.get(f"/api/v1.0/documents/{link.document_id!s}/accesses/")

    assert response.status_code == 403


def test_user_search_denied_for_lti_session(make_platform):
    """User search (``UserViewSet.list``) is 403 for an LTI session."""
    link = _make_target(make_platform)
    user = core_factories.UserFactory()
    client = _login_with_lti_context(APIClient(), user, link)

    response = client.get("/api/v1.0/users/?q=someone")

    assert response.status_code == 403


def test_user_search_unaffected_for_normal_session():
    """User search behaves normally (200) for a non-LTI session."""
    user = core_factories.UserFactory()
    client = APIClient()
    client.force_login(user)

    response = client.get("/api/v1.0/users/?q=someone")

    assert response.status_code == 200


def test_user_can_update_own_profile_under_lti_session(make_platform):
    """
    An LTI session may still update its own user object: the LtiPermission's
    ``has_object_permission`` defers to ``IsSelf`` for ``UserViewSet``
    objects rather than denying outright.
    """
    link = _make_target(make_platform)
    user = core_factories.UserFactory(language="en-us")
    client = _login_with_lti_context(APIClient(), user, link)

    response = client.patch(
        f"/api/v1.0/users/{user.id!s}/", {"language": "fr-fr"}, format="json"
    )

    assert response.status_code == 200


@pytest.mark.parametrize(
    "method,url_path",
    [
        ("get", "/api/v1.0/documents/"),
        ("post", "/api/v1.0/documents/"),
        ("get", "/api/v1.0/documents/all/"),
        ("get", "/api/v1.0/documents/search/?q=hello"),
        ("get", "/api/v1.0/documents/trashbin/"),
        ("get", "/api/v1.0/documents/favorites/"),
    ],
)
def test_document_listing_actions_denied_for_lti_session(
    method, url_path, make_platform
):
    """
    The root list/create, ``all``, ``search``, ``trashbin`` and ``favorites``
    actions are all 403 for an LTI session (sharing refusal).
    """
    link = _make_target(make_platform)
    user = core_factories.UserFactory()
    client = _login_with_lti_context(APIClient(), user, link)

    response = getattr(client, method)(
        url_path, {"title": "x"} if method == "post" else None
    )

    assert response.status_code == 403


@pytest.mark.parametrize(
    "method,url_path",
    [
        ("get", "/api/v1.0/documents/"),
        ("get", "/api/v1.0/documents/all/"),
        ("get", "/api/v1.0/documents/search/?q=hello"),
        ("get", "/api/v1.0/documents/trashbin/"),
        ("get", "/api/v1.0/documents/favorites/"),
    ],
)
def test_document_listing_actions_unaffected_for_normal_session(method, url_path):
    """The same read-only actions behave normally (200) without an LTI session."""
    user = core_factories.UserFactory()
    client = APIClient()
    client.force_login(user)

    response = getattr(client, method)(url_path)

    assert response.status_code == 200


def test_link_configuration_denied_for_lti_session(make_platform):
    """``link-configuration`` (PUT) is 403 for an LTI session, even in-subtree."""
    link = _make_target(make_platform)
    user = core_factories.UserFactory()
    client = _login_with_lti_context(APIClient(), user, link)

    response = client.put(
        f"/api/v1.0/documents/{link.document_id!s}/link-configuration/",
        {"link_reach": "public", "link_role": "reader"},
        format="json",
    )

    assert response.status_code == 403


def test_link_configuration_unaffected_for_normal_session():
    """``link-configuration`` behaves normally for an owner without LTI."""
    document = core_factories.DocumentFactory()
    user = core_factories.UserFactory()
    core_factories.UserDocumentAccessFactory(document=document, user=user, role="owner")

    client = APIClient()
    client.force_login(user)

    response = client.put(
        f"/api/v1.0/documents/{document.id!s}/link-configuration/",
        {"link_reach": "public", "link_role": "reader"},
        format="json",
    )

    assert response.status_code == 200


def test_document_retrieve_allowed_inside_subtree(make_platform):
    """Retrieving the link's own document is allowed (within subtree)."""
    link = _make_target(
        make_platform, document=core_factories.DocumentFactory(link_reach="restricted")
    )
    user = core_factories.UserFactory()
    client = _login_with_lti_context(APIClient(), user, link, lti_role=LEARNER_ROLE)

    response = client.get(f"/api/v1.0/documents/{link.document_id!s}/")

    assert response.status_code == 200


def test_document_retrieve_allowed_on_subdocument(make_platform):
    """Retrieving a sub-document of the link's root is allowed."""
    link = _make_target(
        make_platform, document=core_factories.DocumentFactory(link_reach="restricted")
    )
    child = core_factories.DocumentFactory(
        parent=link.document, link_reach="restricted"
    )
    user = core_factories.UserFactory()
    client = _login_with_lti_context(APIClient(), user, link, lti_role=LEARNER_ROLE)

    response = client.get(f"/api/v1.0/documents/{child.id!s}/")

    assert response.status_code == 200


def test_document_retrieve_denied_outside_subtree(make_platform):
    """Retrieving a document outside the link's subtree is 403, even if public."""
    link = _make_target(make_platform)
    other_document = core_factories.DocumentFactory(
        link_reach="public", link_role="editor"
    )
    user = core_factories.UserFactory()
    client = _login_with_lti_context(APIClient(), user, link, lti_role=INSTRUCTOR_ROLE)

    response = client.get(f"/api/v1.0/documents/{other_document.id!s}/")

    assert response.status_code == 403


def test_document_retrieve_outside_subtree_unaffected_for_normal_session():
    """Without an LTI session, the same public document is readable normally."""
    other_document = core_factories.DocumentFactory(
        link_reach="public", link_role="editor"
    )
    user = core_factories.UserFactory()
    client = APIClient()
    client.force_login(user)

    response = client.get(f"/api/v1.0/documents/{other_document.id!s}/")

    assert response.status_code == 200


def test_document_tree_denied_outside_subtree(make_platform):
    """The ``tree`` detail action is confined like ``retrieve``."""
    link = _make_target(make_platform)
    other_document = core_factories.DocumentFactory(
        link_reach="public", link_role="editor"
    )
    user = core_factories.UserFactory()
    client = _login_with_lti_context(APIClient(), user, link, lti_role=INSTRUCTOR_ROLE)

    response = client.get(f"/api/v1.0/documents/{other_document.id!s}/tree/")

    assert response.status_code == 403


def test_learner_gets_the_tree_from_the_launched_document(make_platform):
    """
    A learner whose only access is the one the session grants gets the
    tree of a sub-document from the launched document down: the parent of
    the launched document never appears, even when the learner can read it
    otherwise (a real Moodle launch got a 403 here).
    """
    parent = core_factories.DocumentFactory(link_reach="public")
    document = core_factories.DocumentFactory(parent=parent, link_reach="restricted")
    child = core_factories.DocumentFactory(parent=document, link_reach="restricted")
    link = _make_target(make_platform, document=document)
    user = core_factories.UserFactory()
    client = _login_with_lti_context(APIClient(), user, link, lti_role=LEARNER_ROLE)

    response = client.get(f"/api/v1.0/documents/{child.id!s}/tree/")

    assert response.status_code == 200
    tree = response.json()
    assert tree["id"] == str(document.id)
    assert [c["id"] for c in tree["children"]] == [str(child.id)]
    assert client.get(f"/api/v1.0/documents/{child.id!s}/").status_code == 200


def test_threads_list_denied_outside_subtree(make_platform):
    """Listing threads on a document outside the subtree is 403."""
    link = _make_target(make_platform)
    other_document = core_factories.DocumentFactory(
        link_reach="public", link_role="editor"
    )
    user = core_factories.UserFactory()
    client = _login_with_lti_context(APIClient(), user, link, lti_role=INSTRUCTOR_ROLE)

    response = client.get(f"/api/v1.0/documents/{other_document.id!s}/threads/")

    assert response.status_code == 403


def test_threads_list_allowed_inside_subtree(make_platform):
    """Listing threads on the link's own document is allowed."""
    link = _make_target(
        make_platform, document=core_factories.DocumentFactory(link_reach="restricted")
    )
    user = core_factories.UserFactory()
    client = _login_with_lti_context(APIClient(), user, link, lti_role=INSTRUCTOR_ROLE)

    response = client.get(f"/api/v1.0/documents/{link.document_id!s}/threads/")

    assert response.status_code == 200


def test_threads_list_outside_subtree_unaffected_for_normal_session():
    """Without an LTI session, listing threads on a public document works."""
    document = core_factories.DocumentFactory(link_reach="public", link_role="editor")
    user = core_factories.UserFactory()
    client = APIClient()
    client.force_login(user)

    response = client.get(f"/api/v1.0/documents/{document.id!s}/threads/")

    assert response.status_code == 200


def test_comments_list_denied_outside_subtree(make_platform):
    """Listing comments (nested two levels) is confined the same way."""
    link = _make_target(make_platform)
    other_document = core_factories.DocumentFactory(
        link_reach="public", link_role="editor"
    )
    thread = core_factories.ThreadFactory(document=other_document)
    user = core_factories.UserFactory()
    client = _login_with_lti_context(APIClient(), user, link, lti_role=INSTRUCTOR_ROLE)

    response = client.get(
        f"/api/v1.0/documents/{other_document.id!s}/threads/{thread.id!s}/comments/"
    )

    assert response.status_code == 403


def test_comments_list_allowed_inside_subtree(make_platform):
    """Listing comments on a thread of the link's own document is allowed."""
    link = _make_target(
        make_platform, document=core_factories.DocumentFactory(link_reach="restricted")
    )
    thread = core_factories.ThreadFactory(document=link.document)
    user = core_factories.UserFactory()
    client = _login_with_lti_context(APIClient(), user, link, lti_role=INSTRUCTOR_ROLE)

    response = client.get(
        f"/api/v1.0/documents/{link.document_id!s}/threads/{thread.id!s}/comments/"
    )

    assert response.status_code == 200


def test_comment_writes_allowed_to_learner_of_collaborative_link(make_platform):
    """
    A learner of a collaborative link has no document access row: the access
    granted by the request must be enough to create a thread, then update and
    delete its own comment and thread.
    """
    link = _make_target(
        make_platform, document=core_factories.DocumentFactory(link_reach="restricted")
    )
    user = core_factories.UserFactory()
    client = _login_with_lti_context(APIClient(), user, link, lti_role=LEARNER_ROLE)
    url = f"/api/v1.0/documents/{link.document_id!s}/threads/"

    response = client.post(url, {"body": "question"})
    assert response.status_code == 201
    thread_id = response.json()["id"]
    comment_id = response.json()["comments"][0]["id"]

    response = client.patch(
        f"{url}{thread_id}/comments/{comment_id}/", {"body": "reworded question"}
    )
    assert response.status_code == 200

    response = client.delete(f"{url}{thread_id}/")
    assert response.status_code == 204


def test_comment_creation_denied_to_learner_of_handout_link(make_platform):
    """A learner of a handout link only reads: creating a thread is refused."""
    link = _make_target(
        make_platform, document=core_factories.DocumentFactory(link_reach="restricted")
    )
    link.mode = LtiLinkMode.HANDOUT
    link.save()
    user = core_factories.UserFactory()
    client = _login_with_lti_context(APIClient(), user, link, lti_role=LEARNER_ROLE)

    response = client.post(
        f"/api/v1.0/documents/{link.document_id!s}/threads/", {"body": "question"}
    )

    assert response.status_code == 403


def _put_attachment(document_id):
    """
    Create a ready attachment object in storage for ``document_id`` and
    return its storage key.
    """
    filename = f"{uuid4()!s}.jpg"
    key = f"{document_id!s}/attachments/{filename:s}"
    default_storage.connection.meta.client.put_object(
        Bucket=default_storage.bucket_name,
        Key=key,
        Body=BytesIO(b"my prose"),
        ContentType="text/plain",
        Metadata={"status": DocumentAttachmentStatus.READY},
    )
    return key


def test_media_auth_allowed_inside_subtree(make_platform):
    """
    A media_auth subrequest for an attachment within the link's subtree is
    let through by LtiPermission (the document is also made public so the
    action's own business logic does not separately refuse it -- isolating
    what this permission layer decides).
    """
    link = _make_target(
        make_platform,
        document=core_factories.DocumentFactory(
            link_reach="public", link_role="editor"
        ),
    )
    child = core_factories.DocumentFactory(
        id=uuid4(),
        parent=link.document,
        link_reach="public",
        link_role="editor",
    )
    key = _put_attachment(child.id)
    child.attachments = [key]
    child.save()

    user = core_factories.UserFactory()
    client = _login_with_lti_context(APIClient(), user, link, lti_role=LEARNER_ROLE)

    original_url = f"http://localhost/media/{key:s}"
    response = client.get(
        "/api/v1.0/documents/media-auth/", HTTP_X_ORIGINAL_URL=original_url
    )

    assert response.status_code == 200


def test_media_auth_denied_outside_subtree(make_platform):
    """
    A media_auth subrequest for an attachment of a public document outside
    the link's subtree is refused by LtiPermission, even though the same
    request would succeed without an LTI session (see the test below).
    """
    link = _make_target(make_platform)
    other_document = core_factories.DocumentFactory(
        id=uuid4(), link_reach="public", link_role="editor"
    )
    key = _put_attachment(other_document.id)
    other_document.attachments = [key]
    other_document.save()

    user = core_factories.UserFactory()
    client = _login_with_lti_context(APIClient(), user, link, lti_role=LEARNER_ROLE)

    original_url = f"http://localhost/media/{key:s}"
    response = client.get(
        "/api/v1.0/documents/media-auth/", HTTP_X_ORIGINAL_URL=original_url
    )

    assert response.status_code == 403


def test_media_auth_outside_subtree_unaffected_for_normal_session():
    """Without an LTI session, the same public document's attachment is served."""
    document = core_factories.DocumentFactory(
        id=uuid4(), link_reach="public", link_role="editor"
    )
    key = _put_attachment(document.id)
    document.attachments = [key]
    document.save()

    original_url = f"http://localhost/media/{key:s}"
    response = APIClient().get(
        "/api/v1.0/documents/media-auth/", HTTP_X_ORIGINAL_URL=original_url
    )

    assert response.status_code == 200


def test_media_auth_grants_restricted_attachment_inside_subtree(make_platform):
    """
    An LTI learner whose only access is the one the session grants (no
    DocumentAccess row, restricted document) can view an attachment declared
    on the link's own document.
    """
    link = _make_target(
        make_platform, document=core_factories.DocumentFactory(link_reach="restricted")
    )
    user = core_factories.UserFactory()
    client = _login_with_lti_context(APIClient(), user, link, lti_role=LEARNER_ROLE)

    key = _put_attachment(link.document_id)
    link.document.attachments = [key]
    link.document.save()

    original_url = f"http://localhost/media/{key:s}"
    response = client.get(
        "/api/v1.0/documents/media-auth/", HTTP_X_ORIGINAL_URL=original_url
    )

    assert response.status_code == 200
    assert "AWS4-HMAC-SHA256 Credential=" in response["Authorization"]


def test_media_auth_grants_restricted_attachment_on_subdocument(make_platform):
    """
    The granted access is honoured for an attachment declared on a *child* of
    the link's document (within the subtree), even though the child is
    restricted and the learner holds no DocumentAccess row anywhere in the
    tree.
    """
    link = _make_target(
        make_platform, document=core_factories.DocumentFactory(link_reach="restricted")
    )
    child = core_factories.DocumentFactory(
        id=uuid4(), parent=link.document, link_reach="restricted"
    )
    user = core_factories.UserFactory()
    client = _login_with_lti_context(APIClient(), user, link, lti_role=LEARNER_ROLE)

    key = _put_attachment(child.id)
    child.attachments = [key]
    child.save()

    original_url = f"http://localhost/media/{key:s}"
    response = client.get(
        "/api/v1.0/documents/media-auth/", HTTP_X_ORIGINAL_URL=original_url
    )

    assert response.status_code == 200
    assert "AWS4-HMAC-SHA256 Credential=" in response["Authorization"]


def test_media_auth_denies_restricted_attachment_outside_subtree(
    make_platform,
):
    """
    An attachment on a restricted document *outside* the link's subtree
    is still denied for an LTI learner: the session only grants an access on
    the link's document and its descendants.
    """
    link = _make_target(
        make_platform, document=core_factories.DocumentFactory(link_reach="restricted")
    )
    other_document = core_factories.DocumentFactory(id=uuid4(), link_reach="restricted")
    user = core_factories.UserFactory()
    client = _login_with_lti_context(APIClient(), user, link, lti_role=LEARNER_ROLE)

    key = _put_attachment(other_document.id)
    other_document.attachments = [key]
    other_document.save()

    original_url = f"http://localhost/media/{key:s}"
    response = client.get(
        "/api/v1.0/documents/media-auth/", HTTP_X_ORIGINAL_URL=original_url
    )

    assert response.status_code == 403


def test_media_auth_denies_learner_without_lti_context(make_platform):
    """
    Regression: an authenticated user with an LTI-enabled deployment but
    *no* LTI context on the session (a plain user) is still denied on a
    restricted document's attachment: without an LTI context, no access is
    granted.
    """
    link = _make_target(
        make_platform, document=core_factories.DocumentFactory(link_reach="restricted")
    )
    user = core_factories.UserFactory()

    client = APIClient()
    client.force_login(user)

    key = _put_attachment(link.document_id)
    link.document.attachments = [key]
    link.document.save()

    original_url = f"http://localhost/media/{key:s}"
    response = client.get(
        "/api/v1.0/documents/media-auth/", HTTP_X_ORIGINAL_URL=original_url
    )

    assert response.status_code == 403
    assert "Authorization" not in response


def test_media_auth_grants_restricted_attachment_for_instructor(make_platform):
    """
    The same grant applies to an LTI *instructor* session (not just a
    learner): the granted role is capped below owner/administrator, but any
    granted role is enough for ``media_auth`` to serve the attachment.
    """
    link = _make_target(
        make_platform, document=core_factories.DocumentFactory(link_reach="restricted")
    )
    user = core_factories.UserFactory()
    client = _login_with_lti_context(APIClient(), user, link, lti_role=INSTRUCTOR_ROLE)

    key = _put_attachment(link.document_id)
    link.document.attachments = [key]
    link.document.save()

    original_url = f"http://localhost/media/{key:s}"
    response = client.get(
        "/api/v1.0/documents/media-auth/", HTTP_X_ORIGINAL_URL=original_url
    )

    assert response.status_code == 200
    assert "AWS4-HMAC-SHA256 Credential=" in response["Authorization"]


# -- The permission class on its own: paths a request cannot easily reach -----


# Fixed on purpose: test ids must be the same in every pytest-xdist worker.
UNKNOWN_DOCUMENT_ID = "6f1c2a52-8f0e-4d8e-9a55-3f5d2b7c9e10"


def _permission_and_request(launched_document_id):
    """
    An ``LtiPermission`` and a request whose user carries an LTI context for
    ``launched_document_id`` (which may be a bad value on purpose).
    """
    user = core_factories.UserFactory()
    set_lti_context(
        user,
        LtiContext(
            platform_key="platform",
            link_id=str(uuid4()),
            document_id=launched_document_id,
            lti_role=INSTRUCTOR_ROLE,
            expires_at="",
        ),
    )
    return LtiPermission(), SimpleNamespace(user=user, META={})


def _view(name, action=None, **kwargs):
    """
    A stand-in for a viewset: the permission only reads its class name, its
    action and its URL kwargs.
    """
    return type(name, (), {"action": action, "kwargs": kwargs})()


def test_object_permission_confines_thread_and_comment_objects():
    """
    A thread or a comment is reachable only through a document of the
    launched subtree, whichever way the object reaches its document.
    """
    launched = core_factories.DocumentFactory()
    child = core_factories.DocumentFactory(parent=launched)
    outside = core_factories.DocumentFactory()
    permission, request = _permission_and_request(str(launched.pk))
    thread_view, comment_view = _view("ThreadViewSet"), _view("CommentViewSet")

    def thread(document):
        return SimpleNamespace(document=document)

    def comment(document):
        return SimpleNamespace(thread=thread(document))

    assert permission.has_object_permission(request, thread_view, thread(child))
    assert permission.has_object_permission(request, comment_view, comment(launched))
    assert not permission.has_object_permission(request, thread_view, thread(outside))
    assert not permission.has_object_permission(request, comment_view, comment(outside))


@pytest.mark.parametrize("launched_document_id", [UNKNOWN_DOCUMENT_ID, "not-a-uuid"])
def test_a_launched_document_that_cannot_be_resolved_fails_closed(
    launched_document_id,
):
    """
    A context pointing at a missing or malformed document grants nothing,
    and the lookup is not repeated for the next check of the same request.
    """
    permission, request = _permission_and_request(launched_document_id)
    view = _view("DocumentViewSet")
    document = core_factories.DocumentFactory()

    assert not permission.has_object_permission(request, view, document)
    assert not permission.has_object_permission(request, view, document)


@pytest.mark.parametrize("resource_id", [UNKNOWN_DOCUMENT_ID, "not-a-uuid"])
def test_nested_viewsets_refuse_an_unknown_or_malformed_parent_document(resource_id):
    """
    The parent document of a thread or a comment must exist and lie in the
    launched subtree; anything else is refused, not waved through.
    """
    launched = core_factories.DocumentFactory()
    permission, request = _permission_and_request(str(launched.pk))

    for name in ("ThreadViewSet", "CommentViewSet"):
        view = _view(name, action="list", resource_id=resource_id)
        assert not permission.has_permission(request, view)

    # No parent in the URL: nothing to confine at this level.
    assert permission.has_permission(request, _view("ThreadViewSet", action="list"))


@pytest.mark.parametrize(
    "original_url",
    [
        None,
        "",
        "http://[::1",  # urlparse refuses it
        "/media/not-an-attachment-url",
        f"/media/{UNKNOWN_DOCUMENT_ID}/attachments/{UNKNOWN_DOCUMENT_ID}.png",  # no such document
    ],
)
def test_media_auth_defers_when_the_attachment_cannot_be_located(
    settings, original_url
):
    """
    If the original-URL header is missing or does not designate an existing
    document, the permission leaves the decision to media_auth itself, which
    refuses what it cannot place; it never grants access on its own.
    """
    permission, request = _permission_and_request(
        str(core_factories.DocumentFactory().pk)
    )
    if original_url is not None:
        request.META[settings.MEDIA_AUTH_ORIGINAL_URL_HEADER] = original_url

    assert permission.has_permission(
        request, _view("DocumentViewSet", action="media_auth")
    )


@pytest.mark.parametrize(
    "cause", ["link-deactivated", "document-deleted", "platform-removed", "expired"]
)
def test_invalid_context_logs_the_session_out(make_platform, settings, cause):
    """
    Once its context is no longer valid, an LTI session cannot reach
    anything: not the rest of the user's account, not even the launched
    document. It must never fall back to an unconfined Docs session.
    """
    user = core_factories.UserFactory()
    private = core_factories.DocumentFactory(
        link_reach="restricted", users=[(user, "owner")]
    )
    link = _make_target(make_platform)
    client = _login_with_lti_context(APIClient(), user, link)
    if cause == "link-deactivated":
        link.is_active = False
        link.save()
    elif cause == "document-deleted":
        link.document.soft_delete()
    elif cause == "platform-removed":
        settings.LTI_PLATFORMS = "[]"
    else:
        session = client.session
        session["lti_context"]["expires_at"] = "2020-01-01T00:00:00+00:00"
        session.save()

    assert client.get(f"/api/v1.0/documents/{private.pk}/").status_code == 401
    listing = client.get("/api/v1.0/documents/")  # anonymous: an empty list
    assert listing.status_code == 200
    assert listing.json()["results"] == []
    assert client.post("/api/v1.0/documents/", {"title": "x"}).status_code == 401
    assert client.get("/api/v1.0/users/me/").status_code == 401
    assert "_auth_user_id" not in client.session
    assert "lti_context" not in client.session


def test_duplicate_and_cross_subtree_move_are_refused():
    """
    An LTI session cannot duplicate the launched root, duplicate a sub-document
    without ``children_create`` on its parent (which would call ``add_root``),
    or move outside its subtree.
    """
    launched = core_factories.DocumentFactory()
    child = core_factories.DocumentFactory(parent=launched)
    sibling_child = core_factories.DocumentFactory(parent=launched)
    outside = core_factories.DocumentFactory()
    permission, request = _permission_and_request(str(launched.pk))

    # Duplicating the launched root is always refused (both permission layers).
    dup_root_view = _view("DocumentViewSet", action="duplicate", pk=str(launched.pk))
    dup_child_view = _view("DocumentViewSet", action="duplicate", pk=str(child.pk))
    assert not permission.has_permission(request, dup_root_view)
    assert not permission.has_object_permission(request, dup_root_view, launched)
    # Without children_create on the parent (e.g. handout reader), duplicating
    # a sub-document falls back to Document.add_root() and is refused.
    request.user.grant_access(launched, RoleChoices.READER)
    assert not permission.has_permission(request, dup_child_view)
    assert not permission.has_object_permission(request, dup_child_view, child)
    # With children_create on the parent (editor/instructor), duplicating a
    # sub-document lands inside the launched subtree and is allowed.
    request.user.grant_access(launched, RoleChoices.EDITOR)
    assert permission.has_permission(request, dup_child_view)
    assert permission.has_object_permission(request, dup_child_view, child)
    assert not permission.has_permission(request, dup_root_view)
    assert not permission.has_object_permission(request, dup_root_view, launched)

    request.data = {"target_document_id": str(outside.pk), "position": "first-child"}
    assert not permission.has_permission(
        request, _view("DocumentViewSet", action="move", pk=str(child.pk))
    )
    # DRF UUIDField also accepts integer-encoded UUIDs; they must still be refused.
    request.data = {"target_document_id": outside.pk.int, "position": "first-child"}
    assert not permission.has_permission(
        request, _view("DocumentViewSet", action="move", pk=str(child.pk))
    )
    request.data = {"target_document_id": str(launched.pk), "position": "left"}
    assert not permission.has_permission(
        request, _view("DocumentViewSet", action="move", pk=str(child.pk))
    )
    # Non-canonical UUID representations (hex / uppercase) must resolve to the same root.
    request.data = {"target_document_id": launched.pk.hex, "position": "left"}
    assert not permission.has_permission(
        request, _view("DocumentViewSet", action="move", pk=str(child.pk))
    )
    request.data = {"target_document_id": str(launched.pk).upper(), "position": "right"}
    assert not permission.has_permission(
        request, _view("DocumentViewSet", action="move", pk=str(child.pk))
    )
    # Payloads without a parseable target UUID defer to MoveDocumentSerializer (400)
    # for sub-documents, while moving the launched root is still refused outright.
    for malformed in ([], {}, {"target_document_id": "not-a-uuid"}):
        request.data = malformed
        assert permission.has_permission(
            request, _view("DocumentViewSet", action="move", pk=str(child.pk))
        )
        assert not permission.has_permission(
            request, _view("DocumentViewSet", action="move", pk=str(launched.pk))
        )
    request.data = {"target_document_id": str(launched.pk), "position": ["first-child"]}
    assert not permission.has_permission(
        request, _view("DocumentViewSet", action="move", pk=str(child.pk))
    )
    request.data = {"target_document_id": str(launched.pk), "position": {"bad": 1}}
    assert not permission.has_permission(
        request, _view("DocumentViewSet", action="move", pk=str(child.pk))
    )
    request.data = {"target_document_id": str(child.pk), "position": "first-child"}
    assert not permission.has_permission(
        request, _view("DocumentViewSet", action="move", pk=str(launched.pk))
    )
    assert not permission.has_permission(
        request, _view("DocumentViewSet", action="move", pk=launched.pk.hex)
    )
    request.data = {"target_document_id": str(launched.pk), "position": "first-child"}
    assert permission.has_permission(
        request, _view("DocumentViewSet", action="move", pk=str(child.pk))
    )
    request.data = {"target_document_id": str(launched.pk)}
    assert permission.has_permission(
        request, _view("DocumentViewSet", action="move", pk=str(child.pk))
    )
    request.data = {"target_document_id": str(sibling_child.pk), "position": "left"}
    assert permission.has_permission(
        request, _view("DocumentViewSet", action="move", pk=str(child.pk))
    )


def test_move_object_permission_rechecks_target_after_concurrent_move():
    """
    If the move target is moved outside the launched subtree between
    ``has_permission`` and ``has_object_permission`` (inside the move
    transaction), ``has_object_permission`` locks and refuses it.
    """
    launched = core_factories.DocumentFactory()
    child = core_factories.DocumentFactory(parent=launched)
    target = core_factories.DocumentFactory(parent=launched)
    outside = core_factories.DocumentFactory()
    permission, request = _permission_and_request(str(launched.pk))
    request.data = {"target_document_id": str(target.pk), "position": "first-child"}
    view = _view("DocumentViewSet", action="move", pk=str(child.pk))

    assert permission.has_permission(request, view)

    # Simulate a concurrent move taking ``target`` outside ``launched``.
    target.move(outside, pos="first-child")
    target.refresh_from_db()

    with transaction.atomic():
        assert not permission.has_object_permission(request, view, child)


def test_move_object_permission_refuses_stale_source_path():
    """
    If ``source`` was concurrently renumbered after ``get_object()`` loaded it,
    ``has_object_permission`` refuses the stale instance even inside the subtree.
    """
    launched = core_factories.DocumentFactory()
    child = core_factories.DocumentFactory(parent=launched)
    target = core_factories.DocumentFactory(parent=launched)
    other_child = core_factories.DocumentFactory(parent=launched)
    permission, request = _permission_and_request(str(launched.pk))
    request.data = {"target_document_id": str(target.pk), "position": "first-child"}
    view = _view("DocumentViewSet", action="move", pk=str(child.pk))

    stale_child = type(child).objects.get(pk=child.pk)
    child.move(other_child, pos="first-child")

    with transaction.atomic():
        assert not permission.has_object_permission(request, view, stale_child)


def test_move_endpoint_returns_400_on_malformed_payload_and_403_outside_subtree(
    make_platform,
):
    """Malformed move payloads still reach MoveDocumentSerializer (400), while escapes 403."""
    launched = core_factories.DocumentFactory(link_reach="restricted")
    child = core_factories.DocumentFactory(parent=launched, link_reach="restricted")
    outside = core_factories.DocumentFactory(link_reach="restricted")
    user = core_factories.UserFactory()
    core_factories.UserDocumentAccessFactory(
        document=launched, user=user, role=RoleChoices.OWNER
    )
    core_factories.UserDocumentAccessFactory(
        document=outside, user=user, role=RoleChoices.OWNER
    )
    link = _make_target(make_platform, document=launched)
    client = _login_with_lti_context(APIClient(), user, link, lti_role=INSTRUCTOR_ROLE)
    move_url = f"/api/v1.0/documents/{child.pk}/move/"

    for bad_payload in ({}, [], {"target_document_id": "not-a-uuid"}):
        assert client.post(move_url, bad_payload, format="json").status_code == 400

    for escape_payload in (
        {"target_document_id": str(outside.pk), "position": "first-child"},
        {"target_document_id": outside.pk.int, "position": "first-child"},
        {"target_document_id": str(launched.pk), "position": "left"},
    ):
        assert client.post(move_url, escape_payload, format="json").status_code == 403
