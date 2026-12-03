"""
Configuration of the LTI application, installed by Docs as a third-party
application.

``configure`` adds to the Docs configuration the settings of the application,
read from the environment like every other setting, its rate limits and its
middlewares.
"""

from configurations import values
from lasuite.configuration.values import SecretFileValue

# The ghost secret keys the HMAC that names every ghost user, whose sub the
# API exposes: a short one could be guessed from them.
GHOST_SUB_SECRET_MIN_LENGTH = 40


def _settings():
    """
    Return the settings of the application, read from the environment.

    Built outside of a configuration class, each value is read at once.
    """
    return {
        # RSA private key (PEM) signing the LTI 1.3 tokens of this tool
        # (deep-linking responses), whose public key is served on
        # /api/v1.0/lti/jwks/. Read through the docker-secret pattern:
        # LTI_TOOL_PRIVATE_KEY_FILE (a mounted file) or LTI_TOOL_PRIVATE_KEY.
        "LTI_TOOL_PRIVATE_KEY": SecretFileValue(
            None, environ_name="LTI_TOOL_PRIVATE_KEY", environ_prefix=None
        ),
        # Secret keying the HMAC that turns LMS-internal ids into ghost user
        # ``sub`` values. Must be stable for the lifetime of the platform's
        # ghosts: rotating it turns every existing ghost into a new user. Never
        # ``SECRET_KEY``, whose rotation must not orphan ghosts.
        "LTI_GHOST_SUB_SECRET": SecretFileValue(
            None, environ_name="LTI_GHOST_SUB_SECRET", environ_prefix=None
        ),
        # JSON list of platform configurations (issuer, client_id, jwks_url,
        # ...) read by ``SettingsPlatformProvider`` (see ``lti/platforms.py``),
        # the default provider, from LTI_PLATFORMS or LTI_PLATFORMS_FILE. Unset,
        # no platform is resolvable.
        "LTI_PLATFORMS": SecretFileValue(
            None, environ_name="LTI_PLATFORMS", environ_prefix=None
        ),
        # Dotted path to the ``PlatformProvider`` subclass resolving the
        # platforms: an operator can plug in a custom provider.
        "LTI_PLATFORM_PROVIDER": values.Value(
            "lti.platforms.SettingsPlatformProvider",
            environ_name="LTI_PLATFORM_PROVIDER",
            environ_prefix=None,
        ),
        # Number of days a *pending* ``LtiLink`` row (recorded by deep linking,
        # before the LMS has assigned the activity its ``resource_link_id``)
        # stays valid. Older pending rows are ignored by launch resolution and
        # can be deleted from the admin.
        "LTI_PENDING_LINK_TTL_DAYS": values.IntegerValue(
            30, environ_name="LTI_PENDING_LINK_TTL_DAYS", environ_prefix=None
        ),
        # Space-separated list of origins allowed to frame the Docs pages of
        # the LTI flow, rendered as their ``frame-ancestors`` CSP directive.
        # Unset, it is the origins (issuer and authorization endpoint) of the
        # platform of the session, or of every configured platform without
        # one: set it only when the LMS pages are served from another origin.
        "LTI_FRAME_ANCESTORS": values.Value(
            None, environ_name="LTI_FRAME_ANCESTORS", environ_prefix=None
        ),
    }


# The rate limits of the endpoints of the application, by DRF throttle scope:
# their default and the environment variable overriding it.
THROTTLE_RATES = {
    # Per client address: a whole campus can share one address, so the login
    # and launch need room for a class opening an activity at once.
    "lti_launch": ("600/minute", "LTI_LAUNCH_THROTTLE_RATE"),
    # Per user: deep linking creates documents and pending activities.
    "lti_deep_link": ("60/minute", "LTI_DEEP_LINK_THROTTLE_RATE"),
}


def configure(configuration):
    """
    Add the settings, rate limits and middleware of the application to
    ``configuration``, the Docs configuration class.
    """
    for name, value in _settings().items():
        setattr(configuration, name, value)

    secret = configuration.LTI_GHOST_SUB_SECRET
    if not secret:
        raise ValueError("LTI_GHOST_SUB_SECRET must be configured for LTI.")
    if len(str(secret)) < GHOST_SUB_SECRET_MIN_LENGTH or not str(secret).isascii():
        raise ValueError(
            "LTI_GHOST_SUB_SECRET must be at least "
            f"{GHOST_SUB_SECRET_MIN_LENGTH} ASCII characters long."
        )

    rates = configuration.REST_FRAMEWORK["DEFAULT_THROTTLE_RATES"]
    for scope, (default, environ_name) in THROTTLE_RATES.items():
        rates[scope] = values.Value(
            default, environ_name=environ_name, environ_prefix=None
        )

    # The request-scoped LTI context middleware resolves the `lti_context`
    # session dict, after the authentication.
    context = "lti.middleware.LtiContextMiddleware"
    if context not in configuration.MIDDLEWARE:
        configuration.MIDDLEWARE.append(context)
