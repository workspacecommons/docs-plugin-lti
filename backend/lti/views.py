"""
LTI 1.3 login initiation and launch views.

Mounted under ``/api/v1.0/lti/`` when the application is installed:

- ``login/`` (GET/POST): the OIDC third-party login initiation. It
  validates ``iss``/``client_id``/``login_hint`` against an active platform,
  stores a single-use ``nonce`` in the cache and a fresh ``state``, then
  sends the browser to the platform's authorization login URL.
- ``launch/`` (POST): the platform's cross-site ``form_post`` back to
  Docs. It binds the posted ``state`` back to the one issued at login (the
  login-CSRF check — LTI launches carry no Django CSRF token, hence
  ``@csrf_exempt``), verifies the id_token, resolves the link and user, calls
  Django ``login()``, stores the ``lti_context`` in the session (consumed by
  the LTI middleware) and redirects to the document.

The ``state`` binding has two paths, chosen by the presence of the
IMS ``lti_storage_target`` login parameter:

- When the LMS sends ``lti_storage_target``, Docs uses IMS *LTI Client Side
  postMessages* storage. The login response renders a page that stores the
  ``state`` in the platform window via ``lti.put_data`` before navigating to
  the platform; the launch response renders a page that reads it back via
  ``lti.get_data`` and re-submits the id_token once the client-side state
  matches the one the platform echoed.
- Otherwise Docs uses the server-side fallback: the ``state`` is held in the
  cache (single-use, 5 minutes). Its residual risk is a weakened login-CSRF
  check — see the note below and ``documentation/lti/known-limitations``.

Every launch failure 303-redirects to the frontend ``error`` plugin page with
a user-facing ``reason`` kind and logs a structured reason code, never the raw
id_token or full claims.
"""

import json
import logging
import secrets
from datetime import timedelta
from urllib.parse import quote, urlencode

from django.conf import settings
from django.contrib.auth import login
from django.http import HttpResponse, HttpResponseRedirect, JsonResponse
from django.shortcuts import redirect, render
from django.urls import reverse
from django.utils import timezone
from django.utils.decorators import method_decorator
from django.views import View
from django.views.decorators.csrf import csrf_exempt

from csp.constants import NONCE, SELF

from core import embedding
from core.api.embedding import is_cross_site

from lti.enums import LaunchReason
from lti.framing import framed_by_platforms, session_origins
from lti.platforms import get_platform_provider
from lti.services import activity as activity_service
from lti.services import identity
from lti.services.deep_link import (
    DEEP_LINK_SESSION_KEY,
    extract_deep_link_settings,
    store_deep_link_settings,
)
from lti.services.launch import (
    CLAIM_LAUNCH_PRESENTATION,
    CLAIM_MESSAGE_TYPE,
    DEEP_LINKING_MESSAGE_TYPE,
    LaunchError,
    consume_state,
    consume_storage_target,
    decode_unverified_id_token,
    effective_lti_role,
    find_platform,
    get_storage_target,
    store_nonce,
    store_state,
    store_storage_target,
    verify_id_token,
)
from lti.services.locale import map_locale_to_language
from lti.services.logging import log_launch_outcome
from lti.throttling import ThrottledViewMixin
from lti.utils import url_origin

logger = logging.getLogger(__name__)


_ENTROPY_BYTES = 32

# Marker posted back by the launch ``lti.get_data`` page once it has
# recovered the client-side state and matched it against the state the
# platform echoed. Its presence tells the launch view this is the second pass
# (postMessage storage) and that the state check was done client-side.
POSTMESSAGE_STATE_SOURCE = "postmessage"

# Name of the hidden form field the postMessage launch page re-submits to
# mark the second pass.
_POSTMESSAGE_STATE_FIELD = "lti_state_source"

# Time-To-Live of the LTI session context, in hours.
_LTI_CONTEXT_TTL_HOURS = 12

# Where the resolving launch stores the mapped language for the activation
# finish (``ActivateView``) to read back: it has no id_token of its own.
LAUNCH_LANGUAGE_SESSION_KEY = "lti_launch_language"

# The entry page of Docs for an embedded session, where a launch sends the
# browser (see core.embedding), and the pages of the frontend plugin of the
# application.
EMBEDDED_ENTRY_PATH = "/embedded/enter/"
DEEP_LINK_PICKER_PATH = "/apps/lti/deep-link/"
ACTIVATE_PAGE_PATH = "/apps/lti/activate/"
WAITING_PAGE_PATH = "/apps/lti/waiting/"
ERROR_PAGE_PATH = "/apps/lti/error/"

# User-facing kinds the frontend ``error`` plugin page understands, drawn from
# the internal ``LaunchReason``. The raw reason code never reaches the URL --
# only the allow-listed kind does. A refusal that has no explicit entry falls
# back to ``invalid`` rather than leaking the internal code.
_ERROR_PAGE_REASON = {
    LaunchReason.STATE_MISMATCH: "expired",
    LaunchReason.NONCE_REUSED: "expired",
    LaunchReason.NONCE_MISSING: "expired",
    LaunchReason.PLATFORM_NOT_FOUND: "platform",
    LaunchReason.PLATFORM_INACTIVE: "platform",
    LaunchReason.LINK_INACTIVE: "invalid",
    LaunchReason.DOCUMENT_MISSING: "invalid",
}


def _mapped_launch_language(verified):
    """
    Return the Docs language of a launch's ``launch_presentation.locale``.

    Reads the BCP 47 ``locale`` the LMS sent in the verified claims and maps
    it to one of ``settings.LANGUAGES`` codes (see
    :func:`lti.services.locale.map_locale_to_language`), for the embedded
    session to render in the LMS language. ``None`` when the claim is absent
    or maps to no language, so Docs keeps its default/profile behaviour.
    """
    locale = (verified.get(CLAIM_LAUNCH_PRESENTATION) or {}).get("locale")
    return map_locale_to_language(locale, settings.LANGUAGES)


def _page_url(path, language, **params):
    """
    Return ``path`` with ``params`` and, when there is one, the ``lang``.

    The plugin pages that run outside an embedded session (the waiting and
    error pages) get the language of the launch in their query string, as no
    session holds it for them.
    """
    if language:
        params["lang"] = language
    return f"{path}?{urlencode(params)}" if params else path


def _refused_launch_language(request):
    """
    Return the Docs language of a refused launch, to word its error page.

    A refused launch has no embedded session to carry the language, so the
    error page gets it in its query string. The token is not verified (it may
    be why the launch was refused): its locale only picks the language of a
    static message, and is mapped to one of ``settings.LANGUAGES`` codes, so
    nothing else can reach the page. ``None`` when there is no readable token
    or it has no usable locale.
    """
    try:
        claims = decode_unverified_id_token(request.POST.get("id_token", ""))
    except LaunchError:
        return None
    return _mapped_launch_language(claims)


# Sentinel distinguishing "the caller passes no language" (the activation
# path, which has no id_token to read a locale from) from an explicit
# ``None`` (a locale that maps to no Docs language). Only the former falls
# back to the value the resolving launch stored on the session.
_CALLER_HAS_NO_LANGUAGE = object()


def finish_resource_link_launch(  # noqa: PLR0913,PLR0917  # pylint: disable=too-many-arguments,too-many-positional-arguments
    request,
    user,
    platform,
    link,
    lti_role,
    language=_CALLER_HAS_NO_LANGUAGE,
):
    """
    Log ``user`` in, store the ``lti_context`` and redirect to the document.

    Shared by the normal resource-link launch (:class:`LaunchView`, a resolved
    ``LtiLink``) and the activation screen's ``POST activate/``
    (:class:`ActivateView`) once it has created/re-pointed the row -- both
    finish the launch exactly the same way. A module-level function (not a
    method) so neither view needs to reach into the other's private members.

    ``language`` is the mapped Docs language when the call comes from a
    resolved resource-link launch. The activation path passes nothing (it has
    no id_token), so the language the resolving launch stored on the session
    is read back and consumed here.
    """
    if language is _CALLER_HAS_NO_LANGUAGE:
        language = request.session.pop(LAUNCH_LANGUAGE_SESSION_KEY, None)
    login(request, user, backend="django.contrib.auth.backends.ModelBackend")
    request.session.pop(DEEP_LINK_SESSION_KEY, None)
    request.session["lti_context"] = {
        "platform_key": platform.key,
        "link_id": str(link.id),
        "document_id": str(link.document_id),
        "lti_role": lti_role,
        # The LTI session outlives the id_token: a fresh 12-hour window,
        # refreshed on every launch. The mode is not stored here; it
        # is read off the link on each request.
        "expires_at": (
            timezone.now() + timedelta(hours=_LTI_CONTEXT_TTL_HOURS)
        ).isoformat(),
    }
    embedding.embed_session(
        request.session, session_origins(platform), language=language
    )
    log_launch_outcome(
        LaunchReason.LAUNCH_OK,
        platform_key=platform.key,
        link_id=str(link.id),
    )
    # New-tab fallback: a browser that does not keep the partitioned session
    # cookie (typically Safari) cannot read the session from the LMS iframe.
    # A single-use hand-off code lets the entry page open it in a new tab.
    handoff_code = embedding.create_handoff(
        user,
        {
            "lti_context": request.session["lti_context"],
            embedding.EMBEDDED_SESSION_KEY: request.session[
                embedding.EMBEDDED_SESSION_KEY
            ],
        },
    )
    # In the fragment, which the browser never sends: the code stays out of
    # server and proxy logs. The entry page then opens the document page.
    return redirect(
        f"{EMBEDDED_ENTRY_PATH}#code={handoff_code}&next=/docs/{link.document_id}/"
    )


# The platform starts the login with a cross-site GET or POST (Moodle posts a
# form), which cannot carry a CSRF token. Nothing is logged in and the session
# is left alone here: it only issues the state and nonce that the launch then
# checks, and a GET, which Django never checks, does the same.
@method_decorator(csrf_exempt, name="dispatch")
@method_decorator(framed_by_platforms({"script-src": [NONCE]}), name="dispatch")
class LoginView(ThrottledViewMixin, View):
    """OIDC third-party login initiation (GET/POST)."""

    throttle_scope = "lti_launch"

    def get(self, request):
        """Initiate the LTI login on a GET request."""
        return self._initiate(request)

    def post(self, request):
        """Initiate the LTI login on a POST request."""
        return self._initiate(request)

    def _initiate(self, request):
        """
        Validate the platform then send the browser to its login URL.

        The ``state`` binding follows one of two paths:

        - IMS client-side postMessages when the LMS sent ``lti_storage_target``:
          the response is a page that stores the ``state`` in the platform
          window (``lti.put_data``) and then navigates to the authorization
          URL, so the state check survives the LMS iframe even with
          third-party cookies blocked.
        - Server-side fallback otherwise: the ``state`` is held in the cache
          (single-use, 5 minutes) and the response is a plain 302.

        Either way the single-use ``nonce`` is always stored server-side
        (it is verified against the id_token at launch).
        """
        iss = request.GET.get("iss") or request.POST.get("iss")
        client_id = request.GET.get("client_id") or request.POST.get("client_id")
        login_hint = request.GET.get("login_hint") or request.POST.get("login_hint")

        platform = get_platform_provider().get_platform(iss, client_id)
        if platform is None:
            logger.warning(
                "LTI login refused, reason=%s",
                LaunchReason.LOGIN_PLATFORM_NOT_FOUND,
            )
            return HttpResponse(status=400)

        # A fresh single-use nonce (verified at launch) and a state value
        # (echoed back at launch, the login-CSRF binding).
        nonce = secrets.token_urlsafe(_ENTROPY_BYTES)
        state = secrets.token_urlsafe(_ENTROPY_BYTES)
        store_nonce(nonce)

        # Never trust a caller-supplied redirect_uri: the id_token (with the
        # user's name, email and roles) must only ever be posted back to Docs.
        redirect_uri = request.build_absolute_uri(reverse("lti:launch"))
        params = {
            "response_type": "id_token",
            # Required by LTI 1.3: the id_token comes back in a form post.
            "response_mode": "form_post",
            "client_id": platform.client_id,
            "redirect_uri": redirect_uri,
            "scope": "openid",
            "login_hint": login_hint,
            "state": state,
            "nonce": nonce,
            "prompt": "none",
        }
        lti_message_hint = request.GET.get("lti_message_hint") or request.POST.get(
            "lti_message_hint"
        )
        if lti_message_hint:
            params["lti_message_hint"] = lti_message_hint
        auth_url = f"{platform.auth_login_url}?{urlencode(params)}"

        lti_storage_target = request.GET.get("lti_storage_target") or request.POST.get(
            "lti_storage_target"
        )
        # The messages only go to, and are only accepted from, the origin of
        # the platform's authorization endpoint (IMS client-side
        # postMessages): without one, fall back to the server-side state.
        platform_origin = url_origin(platform.auth_login_url)
        if lti_storage_target and platform_origin:
            # IMS client-side postMessages path. Remember which storage
            # target the LMS paired with this state so the launch response can
            # call ``lti.get_data`` on the right target.
            store_storage_target(state, lti_storage_target, platform_origin)
            logger.info(
                "LTI login ok, reason=%s path=postmessage platform_id=%s",
                LaunchReason.LOGIN_OK,
                platform.key,
            )
            return render(
                request,
                "lti/login_postmessage.html",
                {
                    "auth_login_url": auth_url,
                    "state": state,
                    "lti_storage_target": lti_storage_target,
                    "platform_origin": platform_origin,
                    "message_id": secrets.token_urlsafe(_ENTROPY_BYTES),
                    "csp_nonce": request.csp_nonce,
                },
            )

        # Server-side fallback: hold the state in the cache instead of
        # a cookie. The residual risk is a weaker login-CSRF check: the state
        # leaves Docs in the redirect URL, so anyone who observes it could
        # replay it within the 5-minute window (the signed id_token + nonce
        # still bind the actual launch). Documented in
        # ``documentation/lti/known-limitations``.
        store_state(state)
        logger.info(
            "LTI login ok, reason=%s path=server platform_id=%s",
            LaunchReason.LOGIN_OK,
            platform.key,
        )
        return redirect(auth_url)


@method_decorator(csrf_exempt, name="dispatch")
@method_decorator(
    framed_by_platforms(
        {
            # The postMessage page runs one inline script (with a nonce) and
            # re-submits the launch to Docs; the activation screen is a form
            # posting to Docs itself. Nothing else is relaxed.
            "script-src": [NONCE],
            "form-action": [SELF],
        }
    ),
    name="dispatch",
)
class LaunchView(ThrottledViewMixin, View):
    """Handle the platform's cross-site ``form_post`` back to Docs."""

    throttle_scope = "lti_launch"

    def post(self, request):
        """
        Bind the state, then verify the launch and redirect to the document.

        The ``state`` binding decides between the server-side fallback
        and the postMessage path:

        - A re-submission from the ``lti.get_data`` launch page carries the
          ``lti_state_source`` marker: the browser compared the stored and
          echoed states client-side, and the server additionally requires the
          ``state`` to be one it issued for the postMessage path (consumed,
          single-use) before proceeding.
        - A ``state`` present in the server-side cache is the fallback path:
          it is consumed (single-use) and the launch proceeds.
        - A ``state`` recorded in the storage-target cache is the postMessage
          first pass: Docs renders the ``lti.get_data`` launch page.
        - Anything else is a forged/expired/missing state and is refused.
        """
        id_token = request.POST.get("id_token")
        if not id_token:
            return self._refuse(request, LaunchReason.BAD_SIGNATURE)

        posted_state = request.POST.get("state")

        # PostMessage second pass: the launch page recovered the client-side
        # state, matched it against the echoed one, and re-submitted.
        if request.POST.get(_POSTMESSAGE_STATE_FIELD) == POSTMESSAGE_STATE_SOURCE:
            if not (posted_state and consume_storage_target(posted_state)):
                return self._refuse(request, LaunchReason.STATE_MISMATCH)
            logger.info("LTI launch state ok, path=postmessage")
            return self._process_launch(request, id_token)

        # Server-side fallback: the echoed state must be one we stored (and
        # not already consumed).
        if posted_state and consume_state(posted_state):
            logger.info("LTI launch state ok, path=server")
            return self._process_launch(request, id_token)

        # PostMessage first pass: serve the page that reads the state back via
        # ``lti.get_data``. The storage target tells it which target to query.
        storage_target = get_storage_target(posted_state) if posted_state else None
        if storage_target:
            logger.info("LTI launch state pending, path=postmessage")
            return render(
                request,
                "lti/launch_postmessage.html",
                {
                    "id_token": id_token,
                    "state": posted_state,
                    "lti_storage_target": storage_target["target"],
                    "platform_origin": storage_target["origin"],
                    "message_id": secrets.token_urlsafe(_ENTROPY_BYTES),
                    "launch_url": request.build_absolute_uri(reverse("lti:launch")),
                    "csp_nonce": request.csp_nonce,
                },
            )

        return self._refuse(request, LaunchReason.STATE_MISMATCH)

    def _process_launch(self, request, id_token):
        """
        Verify an id_token, branch on its message type and continue.

        Shared by both the server-side fallback and the postMessage second
        pass; the ``state`` binding itself is handled by :meth:`post` before
        this runs, so the only remaining requirement is a valid signed
        id_token (whose ``nonce`` is single-use) resolving to an active
        platform.

        Two message types are accepted:

        - ``LtiResourceLinkRequest``: resolve the Docs activity reference and
          open the launched document (the existing flow, extracted into
          :meth:`_process_resource_link_launch`).
        - ``LtiDeepLinkingRequest``: store the deep-linking settings server-side
          and send the (logged-in) instructor to the deep-link picker
          (:meth:`_process_deep_link`).
        """
        try:
            claims = decode_unverified_id_token(id_token)
            platform = find_platform(claims)
            verified = verify_id_token(id_token, platform)
        except LaunchError as error:
            return self._refuse(
                request,
                error.reason,
                platform_id=error.platform_id,
            )

        message_type = verified.get(CLAIM_MESSAGE_TYPE)
        if message_type == DEEP_LINKING_MESSAGE_TYPE:
            return self._process_deep_link(request, platform, verified)
        return self._process_resource_link_launch(request, platform, verified)

    def _process_resource_link_launch(self, request, platform, verified):
        """
        Resolve the launched activity and log the user in, then redirect.

        The ``LtiResourceLinkRequest`` path: resolve the
        launch's ``LtiLink`` (completed row, pending-row activation, the
        activation screen for a pasted URL, or a "waiting"/"refused"/"not
        configured" page), resolve/attach the Docs user, store the
        ``lti_context`` and redirect to the document (with the new-tab hand-off
        fallback for browsers that drop the partitioned cookie).
        """
        user = identity.resolve_user(platform, verified)
        lti_role = effective_lti_role(verified)

        try:
            outcome = activity_service.resolve_resource_link_activity(
                request, verified, platform, user
            )
        except LaunchError as error:
            return self._refuse(
                request,
                error.reason,
                platform_id=error.platform_id,
            )

        status = outcome["status"]
        if status == "resolved":
            return finish_resource_link_launch(
                request,
                user,
                platform,
                outcome["link"],
                lti_role,
                language=_mapped_launch_language(verified),
            )
        if status == "activation":
            log_launch_outcome(
                LaunchReason.LINK_PENDING_ACTIVATION,
                platform_key=platform.key,
            )
            # The activation finish (``ActivateView``) has no id_token to read
            # the locale from; carry the mapped language on the session so the
            # activated pasted-URL session renders in the same language, and in
            # the fragment so the activation page itself is worded in it.
            language = _mapped_launch_language(verified)
            request.session[LAUNCH_LANGUAGE_SESSION_KEY] = language
            # The activation token and the (arbitrary) document title travel in
            # the fragment, never the query string, so they stay out of server
            # and proxy logs; the frontend page reads and decodes them. The
            # title is URL-encoded with %-escapes so spaces round-trip through
            # the browser and ``decodeURIComponent``.
            return HttpResponseRedirect(
                f"{ACTIVATE_PAGE_PATH}#{
                    urlencode(
                        {
                            'token': outcome['token'],
                            'document_title': outcome['document'].title or '',
                            'mode': outcome['mode'],
                            **({'lang': language} if language else {}),
                        },
                        quote_via=quote,
                    )
                }",
                status=303,
            )
        if status == "waiting":
            log_launch_outcome(
                LaunchReason.LINK_PENDING_ACTIVATION,
                platform_key=platform.key,
            )
            # A 303 (not 302) so the frontend page is fetched with GET after
            # the launch POST, matching the deep-link and embedded-entry pages.
            return HttpResponseRedirect(
                _page_url(WAITING_PAGE_PATH, _mapped_launch_language(verified)),
                status=303,
            )
        if status == "refused":
            log_launch_outcome(
                LaunchReason.LINK_ACTIVATION_REFUSED,
                platform_key=platform.key,
                level=logging.WARNING,
            )
            return HttpResponseRedirect(
                _page_url(
                    ERROR_PAGE_PATH,
                    _mapped_launch_language(verified),
                    reason="activation-refused",
                ),
                status=303,
            )
        log_launch_outcome(
            LaunchReason.LINK_NOT_CONFIGURED,
            platform_key=platform.key,
            level=logging.WARNING,
        )
        return HttpResponseRedirect(
            _page_url(
                ERROR_PAGE_PATH,
                _mapped_launch_language(verified),
                reason="not-configured",
            ),
            status=303,
        )

    def _process_deep_link(self, request, platform, verified):
        """
        Handle an ``LtiDeepLinkingRequest``: store settings, log in, redirect.

        The deep-linking path. The settings (return URL, echoed
        ``data``, and the token fields echoed in the response) are stored in
        the session, never exposed to the client, and the user is logged in so
        the frontend deep-link page can call the deep-link API as that user.
        The instructor is then sent to the deep-link picker, the frontend page
        of the ``lti`` plugin.
        """
        user = identity.resolve_user(platform, verified)
        login(request, user, backend="django.contrib.auth.backends.ModelBackend")
        request.session.pop("lti_context", None)
        request.session.pop(LAUNCH_LANGUAGE_SESSION_KEY, None)

        settings_dict = extract_deep_link_settings(verified)
        # Retain the token fields the response JWT must echo, so the signed
        # response can be built later without re-reading an id_token.
        settings_dict.update(
            {
                "platform_key": platform.key,
                "iss": platform.client_id,
                "aud": platform.issuer,
                "sub": verified.get("sub"),
                "nonce": verified.get("nonce"),
                "deployment_id": verified.get(
                    "https://purl.imsglobal.org/spec/lti/claim/deployment_id"
                ),
            }
        )
        store_deep_link_settings(request.session, settings_dict)
        embedding.embed_session(
            request.session,
            session_origins(platform),
            language=_mapped_launch_language(verified),
        )

        log_launch_outcome(
            LaunchReason.LAUNCH_OK,
            platform_key=platform.key,
        )
        return redirect(DEEP_LINK_PICKER_PATH)

    def _refuse(self, request, reason, platform_id=None):
        """Log a structured reason and redirect to the error plugin page."""
        log_launch_outcome(
            reason,
            platform_key=platform_id or "",
            level=logging.WARNING,
        )
        return HttpResponseRedirect(
            _page_url(
                ERROR_PAGE_PATH,
                _refused_launch_language(request),
                reason=_ERROR_PAGE_REASON.get(reason, "invalid"),
            ),
            status=303,
        )


@method_decorator(csrf_exempt, name="dispatch")
@method_decorator(framed_by_platforms(), name="dispatch")
class ActivateView(ThrottledViewMixin, View):
    """
    ``POST activate/``: consume an activation token as a JSON API.

    The frontend ``activate`` plugin page POSTs a JSON body with the single-
    use token it received in its fragment plus the chosen ``mode``. The token
    itself is the credential (bound to the user who saw the screen, 10-minute
    TTL, single-use) -- there is no login yet at this point, hence
    ``csrf_exempt``, matching ``LaunchView``'s own rationale. Rights are
    re-checked here (the role may have changed since the screen was
    rendered): an unknown/expired/already-used token, an invalid mode, rights
    that no longer hold or a POST sent by another site all answer ``400``
    with the same ``activation-invalid`` reason, which the page turns into
    "open the activity again" (the endpoint only reads JSON, which a plain
    HTML form cannot send, and still refuses cross-site POSTs first, as
    documented in ``docs/architecture``).

    On success, the row is created/re-pointed and the launch finishes exactly
    like a normal resource-link launch (login, ``lti_context``, hand-off code)
    -- shared with ``LaunchView`` through :func:`finish_resource_link_launch`
    -- and the view returns the document URL that launch finishes on as
    ``{"redirect": <url>}``, which the page then opens.
    """

    throttle_scope = "lti_launch"

    def post(self, request):
        """Consume the token, re-check rights, activate, finish the launch."""
        # A form of another site can send neither a JSON body nor, in a
        # recent browser, a same-origin request.
        if is_cross_site(request) or request.content_type != "application/json":
            logger.warning(
                "LTI activation refused, reason=%s not_from_docs=true",
                LaunchReason.LINK_ACTIVATION_REFUSED,
            )
            return JsonResponse({"reason": "activation-invalid"}, status=400)
        try:
            body = json.loads(request.body)
        except json.JSONDecodeError, UnicodeDecodeError:
            body = None
        token = body.get("token") if isinstance(body, dict) else None
        mode = body.get("mode") if isinstance(body, dict) else None
        result = (
            activity_service.activate(
                token, mode, platform_provider=get_platform_provider()
            )
            if token
            else None
        )
        if result is None:
            logger.warning(
                "LTI activation refused, reason=%s",
                LaunchReason.LINK_ACTIVATION_REFUSED,
            )
            return JsonResponse({"reason": "activation-invalid"}, status=400)

        response = finish_resource_link_launch(
            request,
            result["user"],
            result["platform"],
            result["link"],
            result["lti_role"],
        )
        return JsonResponse({"redirect": response.url})
