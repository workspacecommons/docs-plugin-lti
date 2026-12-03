"""
Fake LTI LMS HTTP service.

Implements the platform side of the LTI 1.3 tool integration so a Playwright
browser test can exercise the real Docs flow against a second origin:

- ``GET /`` — an LMS home page listing courses;
- ``GET /course/<course_id>/`` — a course page whose activities embed the
  Docs launched document in an iframe (from the Docs origin), or link to the
  deep-link picker;
- ``GET /course/<course_id>/view/?activity=<id>[&storage=1]`` — a page that
  embeds the activity's launch in an iframe (Docs framed from another origin),
  with the IMS storage frame when ``storage=1``;
- ``GET /course/<course_id>/launch/?activity=<id>`` — start an activity: it
  auto-posts the Docs ``/api/v1.0/lti/login/`` OIDC initiation (a form POST, as Moodle does),
  carrying ``iss``, ``client_id``, ``login_hint`` and (when the activity opts
  in) ``lti_storage_target``;
- ``GET /course/<course_id>/dl/launch/?activity=<id>`` — start the deep-link
  flow for an activity: sets an LMS cookie recording which activity is being
  configured, then auto-posts the Docs ``/api/v1.0/lti/login/`` initiation with
  ``lti_message_hint=LtiDeepLinkingRequest``, so the authorization endpoint
  signs an ``LtiDeepLinkingRequest`` id_token;
- ``GET /oauth/authorize/`` — the platform authorization endpoint that the
  Docs login redirects to: checks the request as Moodle does (``id_token``
  response in a ``form_post``, ``openid`` scope, client id, nonce), signs an
  ``id_token`` with the platform key and
  returns an HTML page that auto-POSTs it back to the Docs launch endpoint
  (the OIDC ``form_post`` response);
- ``GET /jwks`` — the platform public JWKS the Docs backend fetches to verify
  id_tokens;
- ``POST /dlti/return/`` — the IMS LTI Deep Linking response return URL the
  Docs frontend auto-posts the signed ``LtiDeepLinkingResponse`` to; the fake
  LMS records the returned content item's ``url`` (the **original Docs URL**,
  LMS records the returned content item's ``url`` (the **original Docs URL**,
  instructor launch of the same (or a copied) activity carries that URL as its
  ``target_link_uri``.

The model: there is no ``docs_ref``/``docs_mode`` custom parameter. A
deep-link response's content item ``url`` is what becomes the activity's
launch ``target_link_uri``; the mode lives on the ``LtiLink`` row the Docs
backend records (from the deep-link selection or the pasted-URL activation
screen).

Scenarios are driven by per-activity configuration (``sub``, LTI role,
``target_link_uri`` and a ``pasted_url`` flag) so a single fake LMS covers the
whole set of scenarios without a dedicated mock server per test.
"""

from __future__ import annotations

import base64
import binascii
import html
import http.cookies
import json
import os
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, quote, unquote, urlsplit

from lti.fake_lms import signing

INSTRUCTOR_ROLE = "http://purl.imsglobal.org/vocab/lis/v2/membership#Instructor"
LEARNER_ROLE = "http://purl.imsglobal.org/vocab/lis/v2/membership#Learner"

# ``build_id_token`` is the fixtures' implementation re-exported from the
# signing helper so the e2e and pytest suites share one signer.
build_id_token = signing.build_id_token

# Namespaced LTI claims the fake LMS must carry in id_tokens.
CLAIM_TARGET_LINK_URI = "https://purl.imsglobal.org/spec/lti/claim/target_link_uri"
CLAIM_MESSAGE_TYPE = "https://purl.imsglobal.org/spec/lti/claim/message_type"
CLAIM_DEEP_LINKING_SETTINGS = (
    "https://purl.imsglobal.org/spec/lti-dl/claim/deep_linking_settings"
)
CLAIM_LAUNCH_PRESENTATION = (
    "https://purl.imsglobal.org/spec/lti/claim/launch_presentation"
)
# Docs' own origin (the tool), from the Docs gateway nginx (routes
# /lti/ to the backend and the frontend). Overridable so local runs can use
# another host.
DOCS_ORIGIN = os.environ.get("FAKE_LMS_DOCS_ORIGIN", "http://localhost:8085").rstrip(
    "/"
)

# Where the Docs frontend auto-posts the signed deep-link response. Host from
# the browser's point of view (the fake LMS origin), NOT the docker-internal
# name.
DEEP_LINK_RETURN_URL = os.environ.get(
    "FAKE_LMS_DEEP_LINK_RETURN_URL", "http://localhost:8084/dlti/return/"
)

# LMS cookie recording which activity a deep-link flow is configuring, so the
# ``/dlti/return/`` POST (sent in the same browser session, cross-origin to
# Docs but same-origin to the LMS) knows which activity to update.
_DL_COOKIE = "fake_lms_dl_activity"
_MESSAGE_TYPES = {"LtiResourceLinkRequest", "LtiDeepLinkingRequest"}
# Name of the storage frame (``lti_storage_target``) of the IMS client-side
# postMessages: the tool posts to ``window.parent.frames[name]``.
STORAGE_FRAME_NAME = "fake-lms-storage"
# Document of that frame: stores ``key``/``value`` pairs in memory and answers
# ``lti.put_data`` / ``lti.get_data`` as the IMS spec describes.
_STORAGE_FRAME_DOC = (
    "<script>var store={};window.addEventListener('message',function(e){"
    "var m=e.data;if(!m||!m.subject)return;"
    "if(m.subject==='lti.put_data'){store[m.key]=m.value;"
    "e.source.postMessage({subject:'lti.put_data.response',"
    "message_id:m.message_id,key:m.key,value:m.value},'*');}"
    "else if(m.subject==='lti.get_data'){"
    "e.source.postMessage({subject:'lti.get_data.response',"
    "message_id:m.message_id,key:m.key,value:store[m.key]},'*');}"
    "});</script>"
)


class Activity:  # pylint: disable=too-many-instance-attributes
    """
    Configuration for one LTI activity on a course.

    :param sub: the LMS subject (``sub`` claim) of the user on this activity.
    :param role: the LTI role URI of the user (instructor or learner).
    :param context_id: the LMS course/context id shared by a copied activity.
    :param target_link_uri: the Docs URL this activity launches. Learned from
        a deep-link return, or set directly for a pasted-URL activity.
    :param email: the user's ``email`` claim, when the LMS shares it. The
        e2e platform matches users on it: a known Docs email gives a matched
        user, no email gives a course-scoped ghost.
    :param roles: an explicit ``roles`` claim, as a list of ``"Instructor"`` /
        ``"Learner"`` names, in that order. The claim is a list a user may hold
        several roles in, in any order (``["Learner", "Instructor"]``); when
        unset the single ``role`` is sent.
    :param locale: the ``launch_presentation.locale`` BCP 47 tag (``de``,
        ``fr-FR``) the LMS sends with the launch; ``None`` omits the claim.
    :param pasted_url: whether the ``target_link_uri`` was pasted by an
        instructor (drives the activation-screen scenario) rather than
        returned by deep linking.
    """

    def __init__(  # noqa: PLR0913  # pylint: disable=too-many-arguments
        self,
        *,
        sub,
        role=LEARNER_ROLE,
        context_id="course-1",
        target_link_uri=None,
        pasted_url=False,
        email=None,
        roles=None,
        locale=None,
    ):
        self.roles = roles
        self.email = email
        self.sub = sub
        self.role = role
        self.context_id = context_id
        self.target_link_uri = target_link_uri
        self.pasted_url = pasted_url
        self.locale = locale

    @property
    def configured(self) -> bool:
        """Whether this activity has a Docs URL to launch (content selected)."""
        return bool(self.target_link_uri)

    def to_dict(self) -> dict:
        """Return a JSON-serialisable description of this activity."""
        return {
            "sub": self.sub,
            "email": self.email,
            "roles": self.roles,
            "role": "Instructor" if self.role.endswith("#Instructor") else "Learner",
            "context_id": self.context_id,
            "configured": self.configured,
            "pasted_url": self.pasted_url,
            "target_link_uri": self.target_link_uri,
            "locale": self.locale,
        }


class FakeLMS:  # pylint: disable=too-many-instance-attributes
    """
    In-memory fake LMS with a platform keypair and per-activity state.

    The platform signs id_tokens with its own (platform) RSA key, exposed on
    ``/jwks`` so the Docs backend can verify them. Activity URLs (the Docs
    URL to launch) are either learned from a deep-link response or set
    directly for a pasted-URL scenario.
    """

    PLATFORM_KEY = "fake-lms"
    PLATFORM_NAME = "Fake LMS"
    ISSUER = "http://fake-lms:8084"
    CLIENT_ID = "docs-tool-client-id"
    DEPLOYMENT_IDS = ["deployment-1"]

    def __init__(self):
        self.private_key, self.public_key = signing.generate_key_pair()
        # Per-(course, activity) configuration. A "copied" activity is a
        # second course entry pointing at the same Docs URL but with its own
        # ``resource_link_id`` (course-copy scenario).
        self.activities = {
            ("course-reader", "reader-activity"): Activity(
                sub="learner-reader", role=LEARNER_ROLE, context_id="course-reader"
            ),
            ("course-editor", "editor-activity"): Activity(
                sub="learner-editor", role=LEARNER_ROLE, context_id="course-editor"
            ),
            # Its own activity for the postMessage storage scenario, so that it
            # does not race the editor scenario on a shared activity.
            ("course-storage", "storage-activity"): Activity(
                sub="learner-storage", role=LEARNER_ROLE, context_id="course-storage"
            ),
            ("course-collab", "shared-activity"): Activity(
                sub="learner-collab-a", role=LEARNER_ROLE, context_id="course-collab"
            ),
            # A second entry sharing the collaborative URL so the "two users
            # collaborating" scenario has two distinct learner subjects (both
            # learners get the same collaborative mode from the first link).
            ("course-collab", "shared-activity-b"): Activity(
                sub="learner-collab-b", role=LEARNER_ROLE, context_id="course-collab"
            ),
            ("course-instructor", "instructor-activity"): Activity(
                sub="instructor-1",
                role=INSTRUCTOR_ROLE,
                context_id="course-instructor",
            ),
            # The deep-linking target activity: its Docs URL is learned from
            # the deep-link return (initially unconfigured).
            ("course-dl", "dl-activity"): Activity(
                sub="instructor-1",
                role=INSTRUCTOR_ROLE,
                context_id="course-dl",
            ),
            # A second deep-linking target, for the waiting page in another
            # language (its own course, so it never meets the one above).
            ("course-waiting-locale", "waiting-activity"): Activity(
                sub="instructor-waiting-locale",
                role=INSTRUCTOR_ROLE,
                context_id="course-waiting-locale",
            ),
            # A copied course whose activity will share the deep-linked URL
            # (course-copy scenario). Its resource_link_id differs.
            ("course-copy", "copied-activity"): Activity(
                sub="learner-copy", role=LEARNER_ROLE, context_id="course-copy"
            ),
        }
        # The bunch of "learner" interactions on the collaborative activity is
        # a second user so the "two users collaborating" scenario has two subs.
        self.auth_login_url = "http://localhost:8084/oauth/authorize/"
        self.auth_token_url = f"{self.ISSUER}/oauth/token/"
        self.jwks_url = "http://fake-lms:8084/jwks"
        # Forces on the next launch, so a test can exercise tampering or the
        # activation screen deterministically without changing state.
        self.forced_sub = None
        # Cookies of the current request (set by the handler before routing),
        # read by routes that need them (deep-link return).
        self.cookies = {}

    # ------------------------------------------------------------------
    # HTTP routing (called by the handler; pure logic, no I/O)
    # ------------------------------------------------------------------

    def handle_get(self, path, query, cookies=None) -> _Response:
        """Route a GET request and return its response."""
        self.cookies = cookies or {}
        parts = _split_path(path)
        if not parts:
            return self.home()
        if parts[0] == "course":
            return self._course_get(parts, query)
        if parts == ["oauth", "authorize"]:
            return self.authorize(query)
        if parts == ["jwks"]:
            return self.jwks()
        if parts == ["api", "state"]:
            return self.state()
        return _Response(404, "<h1>404 Not Found</h1>")

    def handle_post(self, path, body, cookies=None) -> _Response:
        """
        Route a POST request and return its response.

        ``body`` is the already-parsed payload: ``parse_qs`` form data for the
        ``/dlti/return/`` form post, or a decoded JSON dict for the test
        ``/api/setup/`` endpoint (the handler picks).
        """
        self.cookies = cookies or {}
        parts = _split_path(path)
        if parts == ["dlti", "return"]:
            return self.deep_link_return(body)
        if parts == ["api", "setup"]:
            return self.setup(body)
        return _Response(404, "<h1>404 Not Found</h1>")

    def _course_get(self, parts, query) -> _Response:
        """Serve a course page or the course launch/deep-link initiation."""
        if len(parts) < 2:
            return _Response(404, "<h1>404 Not Found</h1>")
        course_id = parts[1]
        if len(parts) == 2:
            return self.course_page(course_id)
        if parts[2] == "launch":
            return self.course_launch(course_id, query)
        if parts[2] == "view":
            return self.course_view(course_id, query)
        if parts[2] == "dl":
            return self.course_deep_link(course_id, query)
        return _Response(404, "<h1>404 Not Found</h1>")

    # ------------------------------------------------------------------
    # Test control / introspection (used by the e2e Playwright spec)
    # ------------------------------------------------------------------

    def setup(self, data) -> _Response:
        """
        Configure activities for a test (e2e ``/api/setup/``).

        Accepts a JSON object:

        - ``activities``: a mapping of ``"course:activity"`` to a partial
          config with any of ``sub``, ``role`` (``"Instructor"``/
          ``"Learner"``), ``roles`` (a list of role names, in order),
          ``email``, ``target_link_uri`` and ``pasted_url``. Only the
          given keys are changed; the rest keep their current value.
        - ``add_activities``: a list of full configs for brand-new activities
          (each with ``course``, ``id``, ``sub``, ``role``, ``context_id``),
          used when a scenario needs an LMS subject the static set does not
          cover.

        Returns ``200`` with the resulting full state so a test can assert on
        what was recorded. This endpoint is dev/test-only; it is not reachable
        from the Docs tool and carries no user data.
        """
        updates = data.get("activities") or {}
        for key, config in updates.items():
            activity = self.activities.get(self._parse_key(key))
            if activity is None:
                continue
            self._apply_activity_config(activity, config)
        for config in data.get("add_activities") or []:
            course = config.get("course")
            activity_id = config.get("id")
            if not course or not activity_id:
                continue
            role = (config.get("role") or "Learner").lower()
            self.activities[(course, activity_id)] = Activity(
                sub=config.get("sub") or f"lti-{course}-{activity_id}",
                role=INSTRUCTOR_ROLE if role == "instructor" else LEARNER_ROLE,
                context_id=config.get("context_id") or course,
                target_link_uri=config.get("target_link_uri"),
                pasted_url=bool(config.get("pasted_url")),
            )
        return _Response(200, json.dumps(self.state_data()), "application/json")

    def state(self) -> _Response:
        """Return the current LMS state as JSON (e2e ``GET /api/state/``)."""
        return _Response(200, json.dumps(self.state_data()), "application/json")

    def state_data(self) -> dict:
        """Return a JSON-serialisable view of the whole LMS state."""
        return {
            "issuer": self.ISSUER,
            "auth_login_url": self.auth_login_url,
            "activities": {
                f"{course}:{activity_id}": activity.to_dict()
                for (course, activity_id), activity in sorted(self.activities.items())
            },
        }

    @staticmethod
    def _parse_key(key):
        """Return the ``(course, activity)`` tuple for a ``"course:activity"`` key."""
        parts = key.split(":")
        if len(parts) != 2 or not all(parts):
            return None
        return (parts[0], parts[1])

    @staticmethod
    def _apply_activity_config(activity, config):
        """Apply a partial config to an existing :class:`Activity`."""
        if "sub" in config and config["sub"] is not None:
            activity.sub = config["sub"]
        if "role" in config:
            role = str(config["role"]).lower() or "learner"
            activity.role = INSTRUCTOR_ROLE if role == "instructor" else LEARNER_ROLE
        if "email" in config:
            activity.email = config["email"] or None
        if "roles" in config:
            activity.roles = list(config["roles"] or []) or None
        if "target_link_uri" in config:
            activity.target_link_uri = config["target_link_uri"] or None
        if "pasted_url" in config:
            activity.pasted_url = bool(config["pasted_url"])
        if "locale" in config:
            activity.locale = config["locale"] or None

    # ------------------------------------------------------------------
    # Platform configuration (the ``LTI_PLATFORMS`` entry built from this)
    # ------------------------------------------------------------------

    def platform_config(self) -> dict:
        """Return this platform's ``LTI_PLATFORMS`` entry (for the settings)."""
        return {
            "key": self.PLATFORM_KEY,
            "name": self.PLATFORM_NAME,
            "issuer": self.ISSUER,
            "client_id": self.CLIENT_ID,
            "deployment_ids": self.DEPLOYMENT_IDS,
            "auth_login_url": self.auth_login_url,
            "auth_token_url": self.auth_token_url,
            "jwks_url": self.jwks_url,
            "auto_match_user": True,
            "ghost_user_per_context": True,
        }

    # ------------------------------------------------------------------
    # Course / launch / deep-link helpers
    # ------------------------------------------------------------------

    def _activity(self, course_id, activity_id):
        """Return an Activity, or None when the (course, activity) is unknown."""
        return self.activities.get((course_id, activity_id))

    def login_initiation(
        self, course_id, activity_id, *, storage_target=False, deep_link=False
    ) -> "_Response":
        """
        Start the Docs login for an activity, as Moodle does: a page that
        auto-posts the initiation to Docs' ``/api/v1.0/lti/login/``.

        Carries ``iss``, ``client_id`` and an opaque ``login_hint`` resolved
        back by the authorization endpoint. ``lti_storage_target`` is sent
        when the caller opts into the IMS client-side postMessage path, and
        ``lti_message_hint=LtiDeepLinkingRequest`` for the deep-linking flow:
        Docs forwards the hint to the authorization endpoint, which then signs
        a deep-linking request instead of a resource-link launch.
        """
        params = {
            "iss": self.ISSUER,
            "client_id": self.CLIENT_ID,
            "login_hint": f"{course_id}:{activity_id}",
        }
        if storage_target:
            params["lti_storage_target"] = STORAGE_FRAME_NAME
        if deep_link:
            params["lti_message_hint"] = "LtiDeepLinkingRequest"
        return _auto_post(f"{DOCS_ORIGIN}/api/v1.0/lti/login/", params)

    # ------------------------------------------------------------------
    # id_token signing (delegates to the shared fixtures signer)
    # ------------------------------------------------------------------

    def build_launch_id_token(
        self,
        *,
        nonce,
        login_hint,
        audience,
        exp_seconds=300,
        message_type="LtiResourceLinkRequest",
    ):
        """
        Sign an id_token for a launch/direct launch of ``login_hint``.

        The activity is resolved from ``login_hint`` (``course:activity``),
        carrying its LTI role, subject, context and (once configured) its Docs
        URL as the ``target_link_uri``. Overrides let a test exercise
        tampering and fixed-subject scenarios.
        """
        course_id, _, activity_id = login_hint.partition(":")
        activity = self._activity(course_id, activity_id)
        resource_link_id = f"{course_id}:{activity_id}"
        sub = self.forced_sub or (activity.sub if activity else "lti-user")
        lti_role = activity.role if activity else LEARNER_ROLE
        context_id = activity.context_id if activity else "course-1"

        extra = {}
        if activity is not None and activity.email:
            extra["email"] = activity.email
        if activity is not None and activity.roles:
            extra["https://purl.imsglobal.org/spec/lti/claim/roles"] = [
                INSTRUCTOR_ROLE if name.lower() == "instructor" else LEARNER_ROLE
                for name in activity.roles
            ]
        if activity is not None and activity.target_link_uri:
            extra[CLAIM_TARGET_LINK_URI] = activity.target_link_uri
        if activity is not None and activity.locale:
            extra[CLAIM_LAUNCH_PRESENTATION] = {"locale": activity.locale}
        if message_type == "LtiDeepLinkingRequest":
            # What every real LMS sends with a deep-linking request: where the
            # signed response must be posted back, and what it may contain.
            extra[CLAIM_DEEP_LINKING_SETTINGS] = {
                "deep_link_return_url": DEEP_LINK_RETURN_URL,
                "accept_types": ["ltiResourceLink"],
                "accept_presentation_document_targets": ["iframe", "window"],
                "accept_multiple": False,
                "auto_create": True,
                "data": f"fake-lms:{course_id}:{activity_id}",
            }

        return build_id_token(
            issuer=self.ISSUER,
            audience=audience,
            nonce=nonce,
            deployment_id=self.DEPLOYMENT_IDS[0],
            resource_link_id=resource_link_id,
            context_id=context_id,
            lti_role=lti_role,
            sub=sub,
            exp_seconds=exp_seconds,
            message_type=message_type,
            private_key=self.private_key,
            public_key=self.public_key,
            **extra,
        )

    # ------------------------------------------------------------------
    # Deep-link response handling
    # ------------------------------------------------------------------

    def record_deep_link_return(self, jwt_token, activity_key):
        """
        Parse an ``LtiDeepLinkingResponse`` JWT and store its item URL.

        The content item's ``url`` (the original Docs URL) becomes the
        activity's ``target_link_uri``; there is no ``docs_ref``/``docs_mode``.
        The URL is stored for ``activity_key`` (from the LMS cookie); a copied
        activity must be pointed at the same URL by the platform (the LMS
        copies the activity), so callers that need a copy update it too.

        Returns the recorded URL on success, or ``None`` for an unknown or
        malformed JWT.
        """
        try:
            payload_b64 = jwt_token.split(".")[1]
            payload_b64 += "=" * (-len(payload_b64) % 4)
            payload = json.loads(
                base64.urlsafe_b64decode(payload_b64.encode("ascii")).decode("utf-8")
            )
            item = payload[
                "https://purl.imsglobal.org/spec/lti-dl/claim/content_items"
            ][0]
            url = item["url"]
        except (
            IndexError,
            KeyError,
            TypeError,
            ValueError,
            binascii.Error,
            json.JSONDecodeError,
        ):
            return None
        if not url:
            return None
        activity = self._activity(*activity_key)
        if activity is not None:
            activity.target_link_uri = url
            activity.pasted_url = False
        return url

    # ------------------------------------------------------------------
    # Route implementations
    # ------------------------------------------------------------------

    def home(self) -> _Response:
        """Render the LMS home page listing the configured courses."""
        courses = sorted({cid for (cid, _aid) in self.activities})
        links = "".join(
            f"<li><a href='/course/{html.escape(course_id)}/'>{html.escape(course_id)}</a></li>"
            for course_id in courses
        )
        return _Response(
            200,
            _page(
                "Fake LMS",
                f"<h1>Fake LMS</h1><ul>{links}</ul>",
            ),
        )

    def course_page(self, course_id) -> _Response:
        """Render a course page listing its activities and their launchers."""
        activities = [(cid, aid) for (cid, aid) in self.activities if cid == course_id]
        items = []
        for _cid, aid in activities:
            launch_url = (
                f"/course/{html.escape(course_id)}/launch/?activity={html.escape(aid)}"
            )
            view_url = (
                f"/course/{html.escape(course_id)}/view/?activity={html.escape(aid)}"
            )
            dl_url = f"/course/{html.escape(course_id)}/dl/launch/?activity={html.escape(aid)}"
            items.append(
                f"<li>{html.escape(aid)} — "
                f"<a href='{launch_url}'>Launch</a> | "
                f"<a href='{view_url}'>View (embedded)</a> | "
                f"<a href='{dl_url}'>Configure (deep link)</a></li>"
            )
        listing = "".join(items) or "<li>No activities</li>"
        return _Response(
            200,
            _page(
                f"Course {course_id}",
                f"<h1>Course {html.escape(course_id)}</h1><ul>{listing}</ul>",
            ),
        )

    def course_launch(self, course_id, query) -> _Response:
        """Start an activity: auto-post the Docs login initiation."""
        activity_id = (query.get("activity") or ["reader-activity"])[0]
        activity = self._activity(course_id, activity_id)
        if activity is None:
            return _Response(404, "<h1>Unknown activity</h1>")
        return self.login_initiation(
            course_id,
            activity_id,
            storage_target=(query.get("storage") or [""])[0] == "1",
        )

    def course_view(self, course_id, query) -> _Response:
        """
        Embed an activity's Docs launch in an iframe, like a real LMS page.

        The iframe loads this LMS's own ``launch`` route (which auto-posts into
        the Docs login), so Docs runs framed from another origin. With
        ``storage=1`` the launch carries ``lti_storage_target`` and the page
        also hosts the named storage frame implementing the IMS client-side
        postMessages (``lti.put_data`` / ``lti.get_data``).
        """
        activity_id = (query.get("activity") or ["reader-activity"])[0]
        if self._activity(course_id, activity_id) is None:
            return _Response(404, "<h1>Unknown activity</h1>")
        storage = (query.get("storage") or [""])[0] == "1"
        src = f"/course/{quote(course_id)}/launch/?activity={quote(activity_id)}" + (
            "&storage=1" if storage else ""
        )
        storage_frame = (
            f"<iframe name='{STORAGE_FRAME_NAME}' style='display:none' "
            f'srcdoc="{html.escape(_STORAGE_FRAME_DOC, quote=True)}"></iframe>'
            if storage
            else ""
        )
        return _Response(
            200,
            _page(
                f"Course {course_id}",
                f"<h1>Course {html.escape(course_id)}</h1>{storage_frame}"
                f"<iframe name='docs' src='{html.escape(src, quote=True)}' "
                "style='width:100%;height:80vh;border:1px solid #888'></iframe>",
            ),
        )

    def course_deep_link(self, course_id, query) -> _Response:
        """
        Start the deep-link flow for an activity.

        Sets an LMS cookie recording which activity is being configured, then
        auto-posts the Docs ``/api/v1.0/lti/login/`` initiation. The signed id_token has
        ``message_type=LtiDeepLinkingRequest`` and carries the activity's
        (as-yet-unset) ``target_link_uri`` — Docs stores the deep-link
        settings server-side and sends the instructor to its picker.
        """
        activity_id = (query.get("activity") or ["dl-activity"])[0]
        activity = self._activity(course_id, activity_id)
        if activity is None:
            return _Response(404, "<h1>Unknown activity</h1>")

        response = self.login_initiation(course_id, activity_id, deep_link=True)
        response.set_cookie(_DL_COOKIE, f"{course_id}:{activity_id}")
        return response

    def authorize(self, query) -> _Response:
        """
        Sign an id_token for an activity and auto-post it to the launch URL.

        Receives the OIDC parameters the Docs login redirect carries
        (``state``, ``nonce``, ``redirect_uri`` and ``login_hint``). Signs the
        ``id_token`` with the platform key and returns an auto-submitting form
        that POSTs it to the Docs launch endpoint (the LTI ``form_post``
        response). ``message_type`` is honoured so a deep-link login_hint
        produces an ``LtiDeepLinkingRequest``.
        """
        state = (query.get("state") or [""])[0]
        nonce = (query.get("nonce") or [""])[0]
        redirect_uri = (
            query.get("redirect_uri") or [f"{DOCS_ORIGIN}/api/v1.0/lti/launch/"]
        )[0]
        problem = self._authorization_problem(query)
        if problem:
            # Like Moodle: the error goes back to the tool instead of a token.
            return _auto_post(
                redirect_uri,
                {
                    "error": "invalid_request",
                    "error_description": problem,
                    "state": state,
                },
            )
        login_hint = (query.get("login_hint") or ["course-reader:reader-activity"])[0]
        # Docs forwards ``lti_message_hint`` from the login initiation; a real
        # LMS uses it the same way to know which message to sign.
        message_type = (
            query.get("lti_message_hint") or query.get("message_type") or [""]
        )[0]
        if message_type not in _MESSAGE_TYPES:
            message_type = "LtiResourceLinkRequest"
        exp_seconds = int((query.get("exp_seconds") or ["300"])[0])

        id_token = self.build_launch_id_token(
            nonce=nonce,
            login_hint=login_hint,
            audience=self.CLIENT_ID,
            exp_seconds=exp_seconds,
            message_type=message_type,
        )
        return _auto_post(redirect_uri, {"id_token": id_token, "state": state})

    def _authorization_problem(self, query):
        """
        Return why an authorization request is refused, or None.

        Checks what LTI 1.3 requires of the request, as Moodle does: an
        ``id_token`` response posted back (``form_post``), the ``openid``
        scope, this platform's client id and a nonce.
        """

        def value(name):
            return (query.get(name) or [""])[0]

        if value("response_type") != "id_token":
            return "Invalid response_type"
        if value("response_mode") != "form_post":
            return "Invalid response_mode"
        if "openid" not in value("scope").split():
            return "Invalid scope"
        if value("client_id") != self.CLIENT_ID:
            return "Unknown client_id"
        if not value("nonce"):
            return "Missing nonce"
        return None

    def jwks(self) -> _Response:
        """Publish the platform public JWKS for the Docs backend to verify."""
        data = signing.build_jwks(self.public_key)
        return _Response(200, json.dumps(data), "application/json")

    def deep_link_return(self, form) -> _Response:
        """
        Receive the Docs deep-link response JWT and record its item URL.

        The ``fake_lms_dl_activity`` cookie (set by :meth:`course_deep_link`)
        names the activity being configured; its content item ``url`` becomes
        that activity's ``target_link_uri``.
        """
        jwt_token = (form.get("JWT") or form.get("jwt") or [""])[0]
        activity_key = self.cookies.get(_DL_COOKIE)
        if not jwt_token or not activity_key or not self._parse_dl_cookie(activity_key):
            return _Response(400, "<h1>Bad deep-link response</h1>")
        key = self._parse_dl_cookie(activity_key)
        if self.record_deep_link_return(jwt_token, key) is None:
            return _Response(400, "<h1>Bad deep-link response</h1>")
        return _Response(
            200,
            _page(
                "Activity added",
                "<h1>Activity added</h1><p>The Docs activity is now in the course.</p>",
            ),
        )

    @staticmethod
    def _parse_dl_cookie(value):
        """Return the ``(course, activity)`` tuple encoded in ``value``, or None."""
        parts = value.split(":")
        if len(parts) != 2 or not all(parts):
            return None
        return (parts[0], parts[1])


class _Response:
    """A tiny ``(status, headers, body)`` triple for handler responses."""

    def __init__(self, status=200, body="", content_type="text/html; charset=utf-8"):
        self.status = status
        self.headers = {"Content-Type": content_type}
        self.body = body
        self.cookies = []

    def set_cookie(self, name, value):
        """Add a ``Set-Cookie`` header to this response."""
        self.cookies.append(f"{name}={value}; Path=/; SameSite=Lax")

    def headers_with_cookies(self):
        """Return the headers dict plus any accumulated ``Set-Cookie`` headers."""
        headers = dict(self.headers)
        if self.cookies:
            headers["Set-Cookie"] = "; ".join(self.cookies)
        return headers


class FakeLMSHandler(BaseHTTPRequestHandler):
    """
    HTTP handler routing the fake LMS endpoints to :class:`FakeLMS`.

    Parses the request (query params for GET, form body for POST, cookies
    from the ``Cookie`` header) and delegates to a ``FakeLMS`` route method
    that returns a :class:`_Response`. Transport concerns (status line,
    headers, body bytes) stay in the handler; the application object is pure
    logic.
    """

    # pylint: disable=invalid-name

    server_version = "FakeLMS/1.0"

    @property
    def app(self) -> FakeLMS:
        """The application hosted by this server."""
        return self.server.app  # type: ignore[attr-defined]

    # ------------------------------------------------------------------
    # HTTP verbs
    # ------------------------------------------------------------------

    def do_GET(self):
        """Handle GET requests."""
        parsed = urlsplit(self.path)
        query = parse_qs(parsed.query)
        response = self.app.handle_get(parsed.path, query, cookies=self._cookies())
        self._write(response)

    def do_POST(self):
        """
        Handle POST requests (deep-link return, test setup).

        The deep-link return auto-posts a form (``parse_qs``). The test
        setup endpoint sends a JSON body; parse it into a dict when the
        request says so, otherwise fall back to form parsing.
        """
        parsed = urlsplit(self.path)
        content_length = int(self.headers.get("Content-Length", "0"))
        body = self.rfile.read(content_length).decode("utf-8")
        if "application/json" in self.headers.get("Content-Type", ""):
            try:
                payload = json.loads(body) if body else {}
            except json.JSONDecodeError:
                payload = {}
        else:
            payload = parse_qs(body)
        response = self.app.handle_post(parsed.path, payload, cookies=self._cookies())
        self._write(response)

    # ------------------------------------------------------------------
    # Transport
    # ------------------------------------------------------------------

    def _cookies(self):
        """Parse the request's ``Cookie`` header into a dict, or ``{}``."""
        raw = self.headers.get("Cookie")
        if not raw:
            return {}
        try:
            jar = http.cookies.SimpleCookie(raw)
        except http.cookies.CookieError:
            return {}
        return {name: morsel.value for name, morsel in jar.items()}

    def _write(self, response: _Response):
        body = (
            response.body.encode("utf-8")
            if isinstance(response.body, str)
            else response.body
        )
        self.send_response(response.status)
        for name, value in response.headers_with_cookies().items():
            self.send_header(name, value)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)


class FakeLMSServer(ThreadingHTTPServer):
    """A threading HTTP server hosting a :class:`FakeLMS` application."""

    def __init__(self, server_address, handler, app):
        super().__init__(server_address, handler)
        self.app = app


def _split_path(path):
    """Split a URL path into non-empty segments, URL-decoded."""
    return [unquote(segment) for segment in path.strip("/").split("/") if segment]


def _page(title, body):
    """Wrap a body fragment in a minimal standalone LMS page."""
    return (
        "<!doctype html><html><head><meta charset='utf-8'>"
        f"<title>{html.escape(title)}</title></head><body>{body}</body></html>"
    )


def _auto_post(action, fields):
    """Return an auto-submitting HTML form POSTing ``fields`` to ``action``."""
    inputs = "".join(
        f"<input type='hidden' name='{html.escape(name)}' value='{html.escape(value)}'>"
        for name, value in fields.items()
    )
    body = (
        "<!doctype html><html><head><meta charset='utf-8'>"
        "<title>LTI redirect</title></head><body>"
        f"<form id='lti-form' method='POST' action='{html.escape(action)}'>{inputs}</form>"
        "<script>document.getElementById('lti-form').submit();</script>"
        "</body></html>"
    )
    return _Response(200, body)


def main():  # pragma: no cover - exercised via the compose entrypoint
    """Run the fake LMS on the configured host/port."""
    host = os.environ.get("FAKE_LMS_HOST", "0.0.0.0")  # noqa: S104 dev e2e only
    port = int(os.environ.get("FAKE_LMS_PORT", "8084"))
    app = FakeLMS()
    server = FakeLMSServer((host, port), FakeLMSHandler, app)
    server.serve_forever()


if __name__ == "__main__":
    main()
