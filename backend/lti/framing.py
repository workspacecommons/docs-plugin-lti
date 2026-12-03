"""
Framing of the LTI pages by the platforms.

The LMS shows the LTI pages in an iframe. Each LTI session is an embedded
session of Docs (``core.embedding``), framed by the origins of the platform
that launched it: those of its issuer and of its authorization endpoint,
unless ``LTI_FRAME_ANCESTORS`` names the allowed origins explicitly. Without
a session, every configured platform may frame them (``platform_origins``,
an ``EMBEDDING_FRAME_ANCESTORS_PROVIDERS`` of Docs): the launch itself, or the
"open in a new tab" fallback when the browser drops the session cookie. The
platforms are read on each response, so that a platform added or removed is
taken into account without a restart.

The responses of the LTI views are exempted from ``X-Frame-Options: DENY``
and send that ``frame-ancestors`` directive instead.
"""

from functools import wraps

from django.conf import settings
from django.views.decorators.clickjacking import xframe_options_exempt

from csp.decorators import csp_replace

from core import embedding

from lti.platforms import get_platform_provider
from lti.utils import url_origin


def _origins(platforms):
    """Return the origins of the issuer and login endpoint of ``platforms``."""
    if settings.LTI_FRAME_ANCESTORS:
        return settings.LTI_FRAME_ANCESTORS.split()
    origins = []
    for platform in platforms:
        for url in (platform.issuer, platform.auth_login_url):
            origin = url_origin(url)
            if origin and origin not in origins:
                origins.append(origin)
    return origins


def session_origins(platform):
    """Return the origins allowed to frame a session launched by ``platform``."""
    return _origins([platform])


def platform_origins(request):  # pylint: disable=unused-argument
    """
    Return the origins allowed to frame a page without a session: those of
    every configured platform.
    """
    return _origins(get_platform_provider().list_platforms())


def framed_by_platforms(directives=None):
    """
    Let the platforms frame the responses of a view.

    ``directives`` are other CSP directives to replace on these responses;
    every directive not named keeps its global, locked-down value.
    """

    def decorator(view):
        @wraps(view)
        def wrapped(request, *args, **kwargs):
            config = {
                "frame-ancestors": embedding.frame_ancestors(request),
                **(directives or {}),
            }
            return csp_replace(config)(view)(request, *args, **kwargs)

        return xframe_options_exempt(wrapped)

    return decorator
