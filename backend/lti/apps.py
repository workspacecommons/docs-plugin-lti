"""
Configuration for the LTI application.

Import-boundary rule (one-directional): ``lti`` may import from ``core``,
but nothing under ``core/`` may import ``lti``. ``core`` only reads the
access a request grants (``User.get_granted_access``) and runs the extra
permission classes of ``API_EXTRA_PERMISSION_CLASSES``, so it never
references ``lti`` by name. This invariant is enforced in CI by the
"Check that core never imports lti" step of the ``lint-back`` job in
``.github/workflows/impress.yml`` (a ``grep`` over ``core/`` inside
``src/backend/``); keep that check in sync if the layout changes.
"""

from django.apps import AppConfig
from django.utils.translation import gettext_lazy as _


class LtiConfig(AppConfig):
    """Application config for the LTI tool integration."""

    name = "lti"
    verbose_name = _("LTI 1.3 tool integration")
    # Confines an LTI session to the document of its link and refuses the
    # sharing-management and document-listing endpoints (see core.apps).
    api_permission_classes = ["lti.permissions.LtiPermission"]
    # Without a session, every configured platform may frame the LTI pages.
    frame_ancestors_providers = ["lti.framing.platform_origins"]

    def ready(self):
        """
        Validate the LTI environment at startup.

        Importing ``lti.jwt_keys`` validates the configured signing key
        (``settings.LTI_TOOL_PRIVATE_KEY``) and fails fast when it is missing
        or malformed, rather than surfacing only on the first signing
        request, and builds the platform provider. This runs only when Docs
        installs the application.
        """
        # Imported for its side effect: validates the LTI signing key at
        # startup so a missing/malformed key fails fast (see jwt_keys.py).
        # pylint: disable=import-outside-toplevel,unused-import
        from lti import jwt_keys  # noqa: PLC0415
        from lti.platforms import get_platform_provider  # noqa: PLC0415

        # Builds the configured platform provider, which fails fast on a
        # malformed LTI_PLATFORMS or LTI_PLATFORM_PROVIDER.
        get_platform_provider()
